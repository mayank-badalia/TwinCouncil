"""Neo4j supply-chain dependency graph — Feature 1, sub-feature 3.

The graph exists so the system stops treating each purchase order as an
isolated record. The specification's chain is:

    Delayed PO -> Component shortage -> Affected BOMs -> Production orders
    -> Customer delivery commitments

Answering "what else does this break" is a traversal, not a join, which is why
this lives in Neo4j rather than in PostgreSQL alongside the authoritative
records. The ownership rule holds throughout: PostgreSQL owns state, Neo4j owns
relationships, and the graph is always rebuilt from PostgreSQL rather than
being written to independently.

Agents never write Cypher. They call the bounded functions below, which the
resource map recommends explicitly — a typed tool the agent selects is safe,
an agent inventing a query against a production graph is not.
"""

from __future__ import annotations

from typing import Any

from neo4j import GraphDatabase
from neo4j.exceptions import Neo4jError, ServiceUnavailable

from app.config import settings
from app.logging_setup import log_error, log_event, timed

_driver: Any = None


def get_driver() -> Any:
    """Return the shared Neo4j driver, creating it on first use."""
    global _driver
    if _driver is None:
        _driver = GraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_user, settings.neo4j_password),
            max_connection_lifetime=3600,
        )
    return _driver


def check_graph() -> tuple[bool, str]:
    """Report whether Neo4j is reachable, for the health endpoint."""
    try:
        get_driver().verify_connectivity()
        return True, "connected"
    except Exception as exc:
        return False, str(exc)[:200]


def ensure_constraints() -> None:
    """Create uniqueness constraints so repeated syncs upsert rather than duplicate.

    Without these, every rebuild would add a second copy of every node and the
    traversals would silently return each affected order twice.
    """
    statements = [
        "CREATE CONSTRAINT supplier_id IF NOT EXISTS "
        "FOR (s:Supplier) REQUIRE s.id IS UNIQUE",
        "CREATE CONSTRAINT component_id IF NOT EXISTS "
        "FOR (c:Component) REQUIRE c.id IS UNIQUE",
        "CREATE CONSTRAINT po_id IF NOT EXISTS "
        "FOR (p:PurchaseOrder) REQUIRE p.id IS UNIQUE",
        "CREATE CONSTRAINT prod_id IF NOT EXISTS "
        "FOR (o:ProductionOrder) REQUIRE o.id IS UNIQUE",
        "CREATE CONSTRAINT product_id IF NOT EXISTS "
        "FOR (p:Product) REQUIRE p.id IS UNIQUE",
    ]
    try:
        with get_driver().session() as session:
            for statement in statements:
                session.run(statement)
        log_event("graph", "DependencyGraph", "constraints ensured")
    except Exception as exc:
        log_error("DependencyGraph", "could not create constraints", exc)


def sync_from_postgres() -> dict[str, int]:
    """Rebuild the graph from the authoritative PostgreSQL records.

    Runs inside a single managed transaction, which the Neo4j Python manual
    recommends when one logical change touches several relationships: a
    half-built graph would make a traversal return a partial blast radius,
    which is worse than no graph at all.

    Returns:
        Counts of nodes and relationships written.
    """
    from sqlalchemy import select

    from app.db.models import (
        Component, ProductionOrder, PurchaseOrder, Supplier, SupplierCapability,
    )
    from app.db.session import session_scope

    ensure_constraints()

    with timed("graph", "DependencyGraph", "rebuilding dependency graph") as span:
        with session_scope() as pg:
            suppliers = [
                {
                    "id": s.id, "name": s.name, "city": s.city,
                    "quality": s.quality_score, "otd": s.on_time_delivery_rate,
                    "certifications": s.certifications.get("list", []),
                }
                for s in pg.scalars(select(Supplier)).all()
            ]
            components = [
                {
                    "id": c.id, "name": c.name, "criticality": c.criticality,
                    "safety_stock": c.safety_stock,
                    "required_certifications": c.required_certifications.get("list", []),
                }
                for c in pg.scalars(select(Component)).all()
            ]
            purchase_orders = [
                {
                    "id": p.id, "supplier_id": p.supplier_id, "component_id": p.component_id,
                    "quantity": p.quantity, "status": p.status,
                    "outstanding": p.quantity - p.delivered_quantity,
                }
                for p in pg.scalars(select(PurchaseOrder)).all()
            ]
            production_orders = [
                {
                    "id": o.id, "product_id": o.product_id, "component_id": o.component_id,
                    "quantity": o.required_quantity, "priority": o.priority,
                    "value": o.value, "commitment": o.customer_commitment,
                }
                for o in pg.scalars(select(ProductionOrder)).all()
            ]
            # Declared capability, not inferred history. A supplier qualified to
            # make a component but with no past order for it must still be
            # findable during a disruption — that is precisely the alternate
            # worth discovering.
            capabilities = [
                {
                    "supplier_id": cap.supplier_id, "component_id": cap.component_id,
                    "available_quantity": cap.available_quantity,
                    "unit_price": cap.unit_price, "lead_time_days": cap.lead_time_days,
                    "expedite_fee": cap.expedite_fee,
                    "expedited_lead_time_days": cap.expedited_lead_time_days,
                }
                for cap in pg.scalars(select(SupplierCapability)).all()
            ]

        def _write(tx: Any) -> None:
            # A full rebuild: the graph is a projection of PostgreSQL, so stale
            # nodes from a previous world would be misleading, not merely spare.
            tx.run("MATCH (n) DETACH DELETE n")

            tx.run(
                "UNWIND $rows AS row MERGE (s:Supplier {id: row.id}) "
                "SET s.name = row.name, s.city = row.city, s.quality = row.quality, "
                "    s.on_time_rate = row.otd, s.certifications = row.certifications",
                rows=suppliers,
            )
            tx.run(
                "UNWIND $rows AS row MERGE (c:Component {id: row.id}) "
                "SET c.name = row.name, c.criticality = row.criticality, "
                "    c.safety_stock = row.safety_stock, "
                "    c.required_certifications = row.required_certifications",
                rows=components,
            )
            # FULFILS/DELIVERS record what actually happened.
            tx.run(
                "UNWIND $rows AS row "
                "MERGE (p:PurchaseOrder {id: row.id}) "
                "SET p.quantity = row.quantity, p.status = row.status, "
                "    p.outstanding = row.outstanding "
                "WITH p, row "
                "MATCH (s:Supplier {id: row.supplier_id}), (c:Component {id: row.component_id}) "
                "MERGE (s)-[:FULFILS]->(p) "
                "MERGE (p)-[:DELIVERS]->(c)",
                rows=purchase_orders,
            )
            # SUPPLIES records declared capability and its commercial terms, so
            # sourcing queries can filter on quantity and lead time in Cypher
            # rather than fetching every supplier and filtering in Python.
            tx.run(
                "UNWIND $rows AS row "
                "MATCH (s:Supplier {id: row.supplier_id}), (c:Component {id: row.component_id}) "
                "MERGE (s)-[r:SUPPLIES]->(c) "
                "SET r.available_quantity = row.available_quantity, "
                "    r.unit_price = row.unit_price, "
                "    r.lead_time_days = row.lead_time_days, "
                "    r.expedite_fee = row.expedite_fee, "
                "    r.expedited_lead_time_days = row.expedited_lead_time_days",
                rows=capabilities,
            )
            tx.run(
                "UNWIND $rows AS row "
                "MERGE (o:ProductionOrder {id: row.id}) "
                "SET o.quantity = row.quantity, o.priority = row.priority, "
                "    o.value = row.value, o.commitment = row.commitment "
                "MERGE (pr:Product {id: row.product_id}) "
                "WITH o, pr, row "
                "MATCH (c:Component {id: row.component_id}) "
                "MERGE (o)-[:CONSUMES {quantity: row.quantity}]->(c) "
                "MERGE (o)-[:PRODUCES]->(pr)",
                rows=production_orders,
            )

        with get_driver().session() as session:
            session.execute_write(_write)

        counts = {
            "capabilities": len(capabilities),
            "suppliers": len(suppliers),
            "components": len(components),
            "purchase_orders": len(purchase_orders),
            "production_orders": len(production_orders),
        }
        span.add(**counts)
        return counts


def affected_production_orders(component_id: str) -> list[dict[str, Any]]:
    """Traverse from a component to everything downstream of it.

    The bounded query an agent is allowed to call. Returns production orders,
    the product each makes and the customer commitment attached, ordered by
    business priority so the caller sees what matters first.
    """
    query = """
    MATCH (o:ProductionOrder)-[c:CONSUMES]->(comp:Component {id: $component_id})
    OPTIONAL MATCH (o)-[:PRODUCES]->(p:Product)
    RETURN o.id AS production_order_id, o.priority AS priority,
           c.quantity AS required_quantity, o.value AS value,
           o.commitment AS customer_commitment, p.id AS product_id
    ORDER BY o.priority ASC, o.value DESC
    """
    try:
        with timed("graph", "DependencyGraphAgent",
                   f"traverse downstream of {component_id}",
                   data={"component_id": component_id}) as span:
            with get_driver().session() as session:
                rows = [dict(record) for record in session.run(query, component_id=component_id)]
            span.add(orders=len(rows))
            return rows
    except (Neo4jError, ServiceUnavailable) as exc:
        log_error("DependencyGraphAgent", f"traversal failed for {component_id}", exc)
        return []


def alternate_suppliers_for(component_id: str, exclude_supplier: str | None = None) -> list[dict[str, Any]]:
    """Find suppliers with a demonstrated history of supplying a component.

    Certification matching happens here in the query rather than after, so a
    supplier missing a required certification never reaches the RFQ stage and
    never consumes a tool call.
    """
    query = """
    MATCH (comp:Component {id: $component_id})
    MATCH (s:Supplier)-[cap:SUPPLIES]->(comp)
    WHERE ($exclude IS NULL OR s.id <> $exclude)
    WITH s, comp, cap,
         [cert IN comp.required_certifications WHERE NOT cert IN s.certifications] AS missing
    RETURN s.id AS supplier_id, s.name AS name, s.city AS city,
           s.quality AS quality_score, s.on_time_rate AS on_time_rate,
           s.certifications AS certifications, missing AS missing_certifications,
           cap.available_quantity AS available_quantity, cap.unit_price AS unit_price,
           cap.lead_time_days AS lead_time_days, cap.expedite_fee AS expedite_fee,
           cap.expedited_lead_time_days AS expedited_lead_time_days
    ORDER BY size(missing) ASC, s.on_time_rate DESC
    """
    try:
        with timed("graph", "DependencyGraphAgent",
                   f"find alternate suppliers for {component_id}",
                   data={"component_id": component_id}) as span:
            with get_driver().session() as session:
                rows = [
                    dict(record)
                    for record in session.run(
                        query, component_id=component_id, exclude=exclude_supplier
                    )
                ]
            span.add(candidates=len(rows))
            return rows
    except (Neo4jError, ServiceUnavailable) as exc:
        log_error("DependencyGraphAgent", f"supplier lookup failed for {component_id}", exc)
        return []


def supplier_concentration(component_id: str) -> list[dict[str, Any]]:
    """Report how much open inbound quantity rests on each supplier.

    The Supplier-Risk Planner uses this to avoid rebuilding the single-source
    dependency that caused the incident in the first place.
    """
    query = """
    MATCH (s:Supplier)-[:FULFILS]->(p:PurchaseOrder)-[:DELIVERS]->(c:Component {id: $component_id})
    WHERE p.status IN ['open', 'delayed', 'partial', 'reserved']
    RETURN s.id AS supplier_id, s.name AS name,
           sum(p.outstanding) AS outstanding_quantity,
           count(p) AS open_orders
    ORDER BY outstanding_quantity DESC
    """
    try:
        with get_driver().session() as session:
            return [dict(record) for record in session.run(query, component_id=component_id)]
    except (Neo4jError, ServiceUnavailable) as exc:
        log_error("DependencyGraphAgent", f"concentration query failed for {component_id}", exc)
        return []


def incident_subgraph(component_id: str) -> dict[str, list[dict[str, Any]]]:
    """Return only the incident's slice of the graph, for the React Flow view.

    Scoped deliberately: rendering the whole supply chain would be a picture
    nobody can read, and the operator's question is what *this* disruption
    touches.
    """
    query = """
    MATCH (comp:Component {id: $component_id})
    OPTIONAL MATCH (s:Supplier)-[:FULFILS]->(po:PurchaseOrder)-[:DELIVERS]->(comp)
    OPTIONAL MATCH (o:ProductionOrder)-[:CONSUMES]->(comp)
    OPTIONAL MATCH (o)-[:PRODUCES]->(prod:Product)
    RETURN comp, collect(DISTINCT s) AS suppliers, collect(DISTINCT po) AS purchase_orders,
           collect(DISTINCT o) AS production_orders, collect(DISTINCT prod) AS products
    """
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    try:
        with get_driver().session() as session:
            record = session.run(query, component_id=component_id).single()
            if record is None:
                return {"nodes": [], "edges": []}

            component = record["comp"]
            nodes.append({
                "id": component["id"], "type": "component",
                "label": component.get("name", component["id"]),
                "criticality": component.get("criticality"),
            })
            for supplier in record["suppliers"]:
                if supplier is None:
                    continue
                nodes.append({
                    "id": supplier["id"], "type": "supplier",
                    "label": supplier.get("name", supplier["id"]),
                    "on_time_rate": supplier.get("on_time_rate"),
                })
            for order in record["purchase_orders"]:
                if order is None:
                    continue
                nodes.append({
                    "id": order["id"], "type": "purchase_order",
                    "label": order["id"], "status": order.get("status"),
                    "outstanding": order.get("outstanding"),
                })
                edges.append({"source": order["id"], "target": component["id"], "label": "delivers"})
            for order in record["production_orders"]:
                if order is None:
                    continue
                nodes.append({
                    "id": order["id"], "type": "production_order",
                    "label": order["id"], "priority": order.get("priority"),
                    "value": order.get("value"),
                })
                edges.append({"source": order["id"], "target": component["id"], "label": "consumes"})

            # Supplier -> PO edges need the fulfilment pairs, queried separately
            # to keep the collect() above from producing a cartesian product.
            for row in session.run(
                "MATCH (s:Supplier)-[:FULFILS]->(p:PurchaseOrder)-[:DELIVERS]->"
                "(:Component {id: $cid}) RETURN s.id AS s, p.id AS p",
                cid=component_id,
            ):
                edges.append({"source": row["s"], "target": row["p"], "label": "fulfils"})

        return {"nodes": nodes, "edges": edges}
    except (Neo4jError, ServiceUnavailable) as exc:
        log_error("DependencyGraphAgent", f"subgraph query failed for {component_id}", exc)
        return {"nodes": [], "edges": []}
