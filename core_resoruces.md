# TwinCouncil — Curated Core Build Resources for Claude

Prepared from `idea_feature.md` and checked against `upload/problemstatement.md` on 2026-08-22.

## What this document does

This is a build-resource map, not an implementation. It decomposes every TwinCouncil feature into buildable sub-features, maps each sub-feature to its tools, APIs, and agents, and provides resources that were actually opened and inspected. Every preferred resource contains implementation guidance, API schemas, or runnable code. A resource marked “secondary” is useful only for a narrower concern or production extension.

The official problem statement requires a **simulated supply-chain sandbox**. Therefore, live Gmail, Twilio, Slack, Zoho Books, weather, and routing integrations are adapters—not the core demo. The preferred five-day path is a local FastAPI sandbox with realistic tool contracts. This prevents credentials, rate limits, and real supplier messages from becoming demo dependencies.

## Resource labels

- **Rank 1 / preferred:** best match for the exact TwinCouncil job and five-day scope.
- **Rank 2 / secondary:** valid code/docs, but narrower, slower to integrate, or dependent on an external account.
- **Rank 3 / production extension:** credible resource, but unnecessary for the judged demo.
- **Inspected:** the page/repository was opened; its code/examples and scope were checked.
- **Sufficient:** enough to implement the named unit when combined with TwinCouncil’s own domain rules and tests.

## Shared foundation used across all five features

Tool/API/Agent: LangGraph multi-agent orchestrator — part of: shared agent runtime, all features

Resource: https://docs.langchain.com/oss/python/langgraph/workflows-agents - Reason: Rank 1. Inspected; contains runnable Python for parallel workers, orchestrator-worker graphs, evaluators, routing, and structured state. It directly supports TwinCouncil’s specialist agents and council coordination. Sufficient for the orchestration skeleton.

Resource: https://docs.langchain.com/oss/python/langgraph/use-subgraphs - Reason: Rank 1 companion. Inspected; shows subgraph composition and state boundaries, which allow each feature to remain an independently testable agent team. Sufficient for feature-to-feature composition.

Resource: https://docs.temporal.io/develop/python - Reason: Rank 3 alternative. Inspected; excellent production-grade durable workflows, activities, workers, timers, and child workflows, but it duplicates LangGraph orchestration and is too much infrastructure for five days. Prefer only after the hackathon.

Tool/API/Agent: LLM structured-output adapter — part of: shared agent runtime, all features

Resource: https://docs.langchain.com/oss/python/langchain/structured-output - Reason: Rank 1. Inspected; provides Pydantic schemas, provider-native output, tool-based fallback, validation errors, and code. Use for promises, incidents, plans, scenarios, and briefs. Sufficient when followed by deterministic validation.

Resource: https://docs.pydantic.dev/latest/concepts/models/ - Reason: Rank 1 companion. Inspected; provides model definitions, nested models, strict parsing, JSON schema, validation, and serialization code. Use `extra='forbid'` and strict fields for shared contracts.

Resource: https://docs.pydantic.dev/latest/concepts/validators/ - Reason: Rank 1 companion. Inspected; contains field/model validator code. Sufficient for cross-field rules such as `arrival_date >= dispatch_date` and positive quantities.

Tool/API/Agent: Tool calling and MCP adapter — part of: shared tool layer, all features

Resource: https://docs.langchain.com/oss/python/langchain/tools - Reason: Rank 1. Inspected; contains `@tool` code, typed schemas, runtime state/context, and store access. Best five-day method for wrapping sandbox endpoints.

Resource: https://github.com/langchain-ai/langchain-mcp-adapters - Reason: Rank 1 when MCP is mandatory. Inspected; README contains client setup and examples that load MCP tools into LangGraph/LangChain agents. Sufficient to expose the simulated inventory, supplier, RFQ, ERP, and approval services as MCP tools.

Resource: https://github.com/modelcontextprotocol/python-sdk - Reason: Rank 2. Inspected; official Python SDK repository includes server/client examples, documentation, and tests. Use it to build the MCP server itself; the LangChain adapter is better for agent-side consumption.

Tool/API/Agent: Persistent state and human-in-the-loop runtime — part of: shared control plane, all features

Resource: https://docs.langchain.com/oss/python/langgraph/persistence - Reason: Rank 1. Inspected; covers checkpointers, stores, threads, replay, and durable state with code. Sufficient for incident checkpoints and restartable workflows.

Resource: https://docs.langchain.com/oss/python/langgraph/interrupts - Reason: Rank 1. Inspected; has approve/reject/edit patterns and resume code. Sufficient for approval gates and safe pauses.

Tool/API/Agent: Simulated operations API — part of: shared sandbox, all features

Resource: https://fastapi.tiangolo.com/tutorial/testing/ - Reason: Rank 1. Inspected; runnable `TestClient` and pytest examples. Best basis for deterministic inventory, purchase-order, supplier, RFQ, ERP, and approval tool simulations.

Resource: https://fastapi.tiangolo.com/advanced/websockets/ - Reason: Rank 1 companion. Inspected; runnable WebSocket connection and broadcast examples. Sufficient for live incident/agent/simulation events, though its in-memory manager must be replaced by Redis for multiple processes.

Tool/API/Agent: Authoritative operational store — part of: shared data plane, all features

Resource: https://docs.sqlalchemy.org/en/20/orm/session_transaction.html - Reason: Rank 1. Inspected; shows session transactions, commit/rollback, nested transactions, and connection management. Sufficient for atomic execution and audit writes.

Resource: https://www.postgresql.org/docs/current/transaction-iso.html - Reason: Rank 1 companion. Inspected; defines isolation behavior and serialization failures. Required for preventing double execution and stale approvals.

Resource: https://www.postgresql.org/docs/current/ddl-constraints.html - Reason: Rank 1 companion. Inspected; covers primary, foreign, unique, check, and exclusion constraints. Sufficient for idempotency keys and valid state transitions.

Tool/API/Agent: Event bus, cache, and deadline queue — part of: shared data plane, all features

Resource: https://redis.io/docs/latest/develop/data-types/streams/ - Reason: Rank 1. Inspected in the first pass; provides stream commands and consumer-group patterns for incident events. Use Redis Streams for agent/event fan-out, never as the only record of truth.

Resource: https://redis.io/docs/latest/develop/data-types/sorted-sets/ - Reason: Rank 1 companion. Inspected; includes commands and examples for score-ordered members. Sufficient for watched assumptions and deadline queues with timestamps as scores.

Tool/API/Agent: Background worker — part of: shared compute plane, Features 3–5

Resource: https://docs.celeryq.dev/en/stable/getting-started/introduction.html - Reason: Rank 1 for long-running work. Inspected; runnable Celery app/task examples and broker architecture. Sufficient for solver, simulation, and ledger jobs when paired with Redis.

Resource: https://fastapi.tiangolo.com/tutorial/background-tasks/ - Reason: Rank 2. Inspected; has runnable in-process background-task code, but the documentation itself warns that heavier computation benefits from Celery. Use only for small notifications, not tournaments.

Tool/API/Agent: Containerised demo environment — part of: shared deployment, all features

Resource: https://docs.docker.com/compose/gettingstarted/ - Reason: Rank 1. Inspected in the first pass; contains a multi-service Compose example. Sufficient to run API, worker, PostgreSQL, Redis, Neo4j, and UI reproducibly.

Resource: https://docs.docker.com/compose/how-tos/startup-order/ - Reason: Rank 1 companion. Inspected in the first pass; provides health-check and dependency examples so agents do not start before stores are ready.

---

# Feature 1

Feature: Supply-Chain Truth and Impact Radar — Overall Difficulty: Hard

The feature must convert inconsistent operational evidence into one incident state: what is delayed, which production order depends on it, how much usable time remains, and how severe the consequence is.

Sub-feature: Unified operational monitoring — Polls/receives simulated inventory, purchase orders, schedules, and supplier messages; normalises them into events — Difficulty: Medium

Tool/API/Agent: Sentinel Agent — part of: Unified operational monitoring, Supply-Chain Truth and Impact Radar

Resource: https://docs.langchain.com/oss/python/langgraph/workflows-agents - Reason: Rank 1. Inspected; routing and parallel-worker code maps directly to polling several sources and emitting one normalized event stream. Sufficient with typed monitor nodes and retry limits.

Tool/API/Agent: FastAPI simulated inventory/PO/production endpoints — part of: Unified operational monitoring, Supply-Chain Truth and Impact Radar

Resource: https://fastapi.tiangolo.com/tutorial/testing/ - Reason: Rank 1. Inspected; provides executable endpoint-test patterns. Build seeded scenario endpoints and assert the Sentinel sees each change. Better for this problem statement than live enterprise APIs.

Tool/API/Agent: Google Sheets API adapter — part of: Unified operational monitoring, Supply-Chain Truth and Impact Radar

Resource: https://developers.google.com/workspace/sheets/api/quickstart/python - Reason: Rank 2. Inspected in the first pass; complete Python OAuth and client code. Useful if the demo imports a sheet, but external authentication makes it secondary to the simulator.

Resource: https://developers.google.com/workspace/sheets/api/reference/rest/v4/spreadsheets/get - Reason: Rank 2 companion. Inspected; exact REST schema for reading workbook metadata/ranges. Sufficient for a production-shaped adapter.

Tool/API/Agent: Gmail API supplier-message adapter — part of: Unified operational monitoring, Supply-Chain Truth and Impact Radar

Resource: https://developers.google.com/workspace/gmail/api/quickstart/python - Reason: Rank 2. Inspected; runnable Python auth/listing code. Valid for message ingestion, but use fixture messages in the judged sandbox.

Resource: https://github.com/googleworkspace/python-samples/blob/main/gmail/quickstart/quickstart.py - Reason: Rank 2 companion. Inspected; concrete official sample file. Sufficient to bootstrap the optional adapter.

Tool/API/Agent: Redis Streams and WebSockets — part of: Unified operational monitoring, Supply-Chain Truth and Impact Radar

Resource: https://redis.io/docs/latest/develop/data-types/streams/ - Reason: Rank 1. Inspected; consumer-group/event-stream commands support durable ingestion.

Resource: https://fastapi.tiangolo.com/advanced/websockets/ - Reason: Rank 1 companion. Inspected; code supports pushing new observations and agent status to the Control Room.

Sub-feature workflow: Seeded sandbox changes → Sentinel polls or receives events → Pydantic normalises records → PostgreSQL stores raw evidence → Redis Stream publishes `observation.created` → WebSocket updates the UI → Truth Agent is triggered.

Sub-feature: Truth reconciliation — Compares ERP/PO records, supplier claims, attachments, and timestamps; produces a confidence-weighted fact with contradictions preserved — Difficulty: Hard

Tool/API/Agent: Truth Agent — part of: Truth reconciliation, Supply-Chain Truth and Impact Radar

Resource: https://docs.langchain.com/oss/python/langchain/structured-output - Reason: Rank 1. Inspected; structured schema code supports `claim`, `source`, `timestamp`, `confidence`, and `evidence_ids`. Sufficient only when provenance is mandatory and deterministic checks follow.

Tool/API/Agent: NLI contradiction model — part of: Truth reconciliation, Supply-Chain Truth and Impact Radar

Resource: https://huggingface.co/cross-encoder/nli-deberta-v3-base - Reason: Rank 1. Inspected; model card includes direct `CrossEncoder` and Transformers inference code with contradiction/entailment labels. Best direct match for comparing two supplier/record claims.

Resource: https://huggingface.co/docs/transformers/en/tasks/sequence_classification - Reason: Rank 1 companion. Inspected; full inference and fine-tuning code. Sufficient to run the NLI model locally; fine-tuning is optional and not a five-day requirement.

Tool/API/Agent: OCR extractor — part of: Truth reconciliation, Supply-Chain Truth and Impact Radar

Resource: https://github.com/madmaze/pytesseract - Reason: Rank 1 for five days. Inspected in the first pass; code shows OCR, bounding boxes, confidence data, and image preprocessing hooks. Works offline and is sufficient for controlled delivery-note images.

Resource: https://github.com/tesseract-ocr/tesseract - Reason: Rank 1 dependency. Inspected; official engine repository, installation, language data, and API references. Required beneath `pytesseract`.

Resource: https://github.com/mindee/doctr - Reason: Rank 2 deep-learning alternative. Inspected; repository provides PyTorch/TensorFlow OCR code and pretrained predictors. Better on complex layouts but heavier than controlled hackathon images.

Resource: https://github.com/mindee/mindee-api-python - Reason: Rank 3 hosted alternative. Inspected; official SDK has document parsing examples, but needs an external key/service. Not preferred for a self-contained demo.

Tool/API/Agent: Evidence store and semantic retrieval — part of: Truth reconciliation, Supply-Chain Truth and Impact Radar

Resource: https://docs.trychroma.com/docs/overview/getting-started - Reason: Rank 1 for five days. Inspected; runnable create/add/query examples. Sufficient for retrieving similar messages and evidence snippets.

Resource: https://docs.trychroma.com/docs/querying-collections/metadata-filtering - Reason: Rank 1 companion. Inspected in the first pass; metadata filter examples enable `incident_id`, `supplier_id`, and document-type scoping, which prevents cross-incident evidence leakage.

Sub-feature workflow: New evidence → OCR/LLM extracts claims → NLI compares claims pairwise → deterministic precedence scores recency/source reliability → Truth Agent retains both contradictions and selects the operational fact → evidence IDs and confidence are persisted.

Sub-feature: Production dependency graph — Represents components, suppliers, POs, plants, products, and production orders as traversable dependencies — Difficulty: Medium

Tool/API/Agent: Dependency Graph Agent — part of: Production dependency graph, Supply-Chain Truth and Impact Radar

Resource: https://docs.langchain.com/oss/python/langchain/tools - Reason: Rank 1. Inspected; typed tool code lets the agent call only bounded graph queries such as `affected_orders(component_id)` rather than invent Cypher.

Tool/API/Agent: Neo4j knowledge graph — part of: Production dependency graph, Supply-Chain Truth and Impact Radar

Resource: https://neo4j.com/docs/python-manual/current/ - Reason: Rank 1. Inspected in the first pass; official Python driver code covers sessions, queries, parameters, and error handling. Sufficient for the domain graph.

Resource: https://neo4j.com/docs/python-manual/current/transactions/ - Reason: Rank 1 companion. Inspected; managed transaction examples are required when an incident changes several graph relationships atomically.

Tool/API/Agent: React Flow dependency view — part of: Production dependency graph, Supply-Chain Truth and Impact Radar

Resource: https://reactflow.dev/learn/customization/custom-nodes - Reason: Rank 1. Inspected; runnable custom-node code maps to component, supplier, PO, and production-order nodes.

Resource: https://reactflow.dev/learn/customization/custom-edges - Reason: Rank 1 companion. Inspected in the first pass; custom-edge examples allow risk/quantity/lead-time labels.

Sub-feature workflow: Normalized records → graph upsert transaction → Dependency Graph Agent runs constrained traversals → affected orders and alternate paths are returned → UI renders only the incident subgraph → Production Impact Agent consumes the result.

Sub-feature: Stockout and consequence clock — Calculates usable coverage, safety-stock breach, first production stop, and delivery consequence under current evidence — Difficulty: Medium

Tool/API/Agent: Production Impact Agent — part of: Stockout and consequence clock, Supply-Chain Truth and Impact Radar

Resource: https://docs.langchain.com/oss/python/langchain/tools - Reason: Rank 1. Inspected; use the agent only to select the calculation tool and explain results. The arithmetic remains deterministic Python.

Tool/API/Agent: Pydantic calculation contract — part of: Stockout and consequence clock, Supply-Chain Truth and Impact Radar

Resource: https://docs.pydantic.dev/latest/concepts/validators/ - Reason: Rank 1. Inspected; validators can reject negative stock, zero consumption, and impossible date intervals. Sufficient for safe inputs/outputs.

Tool/API/Agent: Demand anomaly model — part of: Stockout and consequence clock, Supply-Chain Truth and Impact Radar

Resource: https://scikit-learn.org/stable/auto_examples/ensemble/plot_isolation_forest.html - Reason: Rank 1 for a small unsupervised demo. Inspected in the first pass; complete example code identifies anomalous demand values. Use only if enough seeded history exists.

Resource: https://scikit-learn.org/stable/modules/generated/sklearn.ensemble.IsolationForest.html - Reason: Rank 1 companion. Inspected; parameter/API reference. A rolling z-score is more honest than ML if fewer than roughly 30 historical periods exist.

Sub-feature workflow: Truth record + dependency orders + usage schedule → deterministic coverage/date calculations → optional anomaly adjustment → impact contract with timestamps and assumptions → live countdown stored in Redis sorted set and UI.

Sub-feature: Incident severity classification — Combines time-to-stop, priority, customer consequence, uncertainty, and available recovery paths into a severity and response deadline — Difficulty: Medium

Tool/API/Agent: Incident Commander Agent — part of: Incident severity classification, Supply-Chain Truth and Impact Radar

Resource: https://docs.langchain.com/oss/python/langgraph/workflows-agents - Reason: Rank 1. Inspected; conditional routing supports `watch`, `investigate`, and `urgent-council` branches. Sufficient with deterministic thresholds.

Tool/API/Agent: Structured incident contract — part of: Incident severity classification, Supply-Chain Truth and Impact Radar

Resource: https://docs.pydantic.dev/latest/concepts/models/ - Reason: Rank 1. Inspected; nested strict models support severity, causes, deadlines, evidence, affected orders, and uncertainty.

Tool/API/Agent: PostgreSQL incident record — part of: Incident severity classification, Supply-Chain Truth and Impact Radar

Resource: https://www.postgresql.org/docs/current/ddl-constraints.html - Reason: Rank 1. Inspected; use checks for allowed severity/state transitions and unique incident fingerprints.

Sub-feature workflow: Impact clock → rule score → Incident Commander assigns severity/response SLA → invalid states are rejected → incident is persisted and emits `incident.opened` → Feature 2 receives the incident task.

Feature workflow: Monitoring feeds evidence to Truth reconciliation; reconciled facts update the dependency graph; graph impact and demand calculate the consequence clock; severity routing opens or updates the incident. The five sub-features cover observation, truth, causality, time impact, and triage—nothing needed for this feature is missing.

Feature resource sufficiency: Confirmed. Preferred resources provide runnable ingestion, validation, OCR, contradiction inference, graph transactions, deterministic calculation, event delivery, and UI graph examples. Live Google services are optional adapters and do not block the simulator.

---

# Feature 2

Feature: Autonomous Investigation and Supplier Response Engine — Overall Difficulty: Hard

This feature spends tool calls only where information can change the decision, converts supplier messages into enforceable structured facts, searches qualified alternatives, and returns comparable quotes.

Sub-feature: Value-of-information investigation — Chooses the next question/tool by expected decision impact, uncertainty reduction, urgency, and tool-call cost — Difficulty: Hard

Tool/API/Agent: Investigation Planner Agent — part of: Value-of-information investigation, Autonomous Investigation and Supplier Response Engine

Resource: https://docs.langchain.com/oss/python/langgraph/workflows-agents - Reason: Rank 1. Inspected; evaluator and routing examples support “propose question → score → execute or stop.” Sufficient for a bounded investigation loop.

Tool/API/Agent: Tool-Efficiency Agent — part of: Value-of-information investigation, Autonomous Investigation and Supplier Response Engine

Resource: https://docs.langchain.com/oss/python/langchain/tools - Reason: Rank 1. Inspected; typed tool metadata permits explicit cost, latency, and expected-information fields. Implement the value-of-information score in deterministic Python; do not ask the LLM to estimate arithmetic silently.

Tool/API/Agent: Probabilistic scoring — part of: Value-of-information investigation, Autonomous Investigation and Supplier Response Engine

Resource: https://numpy.org/doc/stable/reference/random/index.html - Reason: Rank 1 companion. Inspected; Generator and seeded distributions provide reproducible uncertainty samples. Sufficient for estimating how often an answer changes the preferred plan.

Tool/API/Agent: Short-term incident state — part of: Value-of-information investigation, Autonomous Investigation and Supplier Response Engine

Resource: https://docs.langchain.com/oss/python/langgraph/persistence - Reason: Rank 1. Inspected; checkpoint state makes the loop stop/restart safely and enforces tool budgets.

Sub-feature workflow: Incident uncertainties → planner proposes candidate questions/tools → deterministic scorer estimates decision-change value per cost/minute → Tool-Efficiency Agent permits the best positive-value call → answer updates state → loop repeats until budget, deadline, or confidence stop condition.

Sub-feature: Supplier-promise extraction — Converts free-text replies into dates, quantities, shipment modes, confidence, conditions, and cited message spans — Difficulty: Medium

Tool/API/Agent: Evidence Agent — part of: Supplier-promise extraction, Autonomous Investigation and Supplier Response Engine

Resource: https://docs.langchain.com/oss/python/langchain/structured-output - Reason: Rank 1. Inspected; Pydantic output examples directly support a typed promise object. Require `message_id` and evidence spans to prevent uncited promises.

Tool/API/Agent: Gmail API — part of: Supplier-promise extraction, Autonomous Investigation and Supplier Response Engine

Resource: https://developers.google.com/workspace/gmail/api/quickstart/python - Reason: Rank 2. Inspected; runnable read/list client. For the hackathon, the FastAPI supplier inbox fixture ranks higher because the PS requires simulation.

Resource: https://developers.google.com/workspace/gmail/api/guides/sending - Reason: Rank 2 companion. Inspected in the first pass; official MIME/send code supports a production-shaped reply adapter.

Tool/API/Agent: Twilio WhatsApp adapter — part of: Supplier-promise extraction, Autonomous Investigation and Supplier Response Engine

Resource: https://www.twilio.com/docs/whatsapp/quickstart - Reason: Rank 2. Inspected in the first pass; official send/receive quickstart with code. Valid but account/sandbox dependent.

Resource: https://www.twilio.com/docs/whatsapp/tutorial/send-and-receive-media-messages-whatsapp-python - Reason: Rank 2 companion. Inspected; code covers attachments such as delivery notes. Use fixtures for the judged demo.

Tool/API/Agent: OCR attachment reader — part of: Supplier-promise extraction, Autonomous Investigation and Supplier Response Engine

Resource: https://github.com/madmaze/pytesseract - Reason: Rank 1. Inspected; sufficient for controlled PDF/image evidence after image conversion/preprocessing.

Sub-feature workflow: Simulated inbox event → text/attachment extraction → Evidence Agent emits strict `SupplierPromise` → validators check dates/quantities → provenance stored → Truth Agent reconciles it with previous commitments.

Sub-feature: Evidence-backed supplier challenge — Detects vague or contradictory replies and drafts the smallest follow-up that requests missing proof — Difficulty: Hard

Tool/API/Agent: Supplier Diplomat Agent — part of: Evidence-backed supplier challenge, Autonomous Investigation and Supplier Response Engine

Resource: https://docs.langchain.com/oss/python/langgraph/workflows-agents - Reason: Rank 1. Inspected; evaluator-optimizer loop supports draft → evidence check → revise with a hard iteration cap.

Tool/API/Agent: NLI contradiction model — part of: Evidence-backed supplier challenge, Autonomous Investigation and Supplier Response Engine

Resource: https://huggingface.co/cross-encoder/nli-deberta-v3-base - Reason: Rank 1. Inspected; contradiction inference code directly compares the new claim with the stored promise.

Tool/API/Agent: Long-term supplier memory — part of: Evidence-backed supplier challenge, Autonomous Investigation and Supplier Response Engine

Resource: https://docs.trychroma.com/docs/querying-collections/query-and-get - Reason: Rank 1. Inspected in the first pass; query examples retrieve similar historical promises/disputes.

Resource: https://neo4j.com/docs/neo4j-graphrag-python/current/ - Reason: Rank 2 for this sub-feature. Inspected; first-party package has index/query code and supports Sentence Transformers. Prefer it when historical promises must be related to suppliers, POs, components, and outcomes; Chroma is faster for plain text similarity.

Tool/API/Agent: Simulated message send tool — part of: Evidence-backed supplier challenge, Autonomous Investigation and Supplier Response Engine

Resource: https://fastapi.tiangolo.com/tutorial/testing/ - Reason: Rank 1. Inspected; deterministic fixtures can return vague, contradictory, or complete replies and let tests assert the follow-up. This is safer and more reliable than real outbound messaging.

Sub-feature workflow: New promise → NLI and required-field checks → retrieve earlier commitments/outcomes → Diplomat drafts a focused evidence request → policy limits tone/claims → simulated supplier tool returns a new response → Truth reconciliation reruns.

Sub-feature: Intelligent RFQ generation — Creates a minimum viable RFQ from shortage, deadline, quality, split-order, and shipping constraints — Difficulty: Medium

Tool/API/Agent: RFQ Agent — part of: Intelligent RFQ generation, Autonomous Investigation and Supplier Response Engine

Resource: https://docs.langchain.com/oss/python/langchain/structured-output - Reason: Rank 1. Inspected; typed RFQ schema prevents omitted quantity, due date, quality, MOQ, and incoterm-like delivery terms.

Tool/API/Agent: Google Docs/Drive adapter — part of: Intelligent RFQ generation, Autonomous Investigation and Supplier Response Engine

Resource: https://developers.google.com/workspace/drive/api/quickstart/python - Reason: Rank 2. Inspected in the first pass; runnable Python upload/list code. Valid for exporting RFQs; local JSON/PDF output is preferred for the demo.

Resource: https://developers.google.com/workspace/drive/api/guides/about-sdk - Reason: Rank 2 companion. Inspected; official client-library guidance.

Tool/API/Agent: n8n automation adapter — part of: Intelligent RFQ generation, Autonomous Investigation and Supplier Response Engine

Resource: https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.webhook/ - Reason: Rank 3. Inspected in the first pass; webhook test/production URL and payload examples can trigger outbound adapters. Do not place reasoning or state ownership in n8n.

Sub-feature workflow: Impact shortage and deadline → RFQ Agent fills strict schema → deterministic validator checks completeness → RFQ stored/versioned → candidate-supplier filter receives requirements → simulated RFQ dispatch records recipients.

Sub-feature: Qualified supplier filtering — Filters candidates by certification, component capability, MOQ, geography, capacity, prior reliability, and route feasibility before contacting them — Difficulty: Medium

Tool/API/Agent: Supplier Qualification Agent — part of: Qualified supplier filtering, Autonomous Investigation and Supplier Response Engine

Resource: https://docs.langchain.com/oss/python/langchain/tools - Reason: Rank 1. Inspected; the agent selects graph/search/route tools while hard constraints remain deterministic.

Tool/API/Agent: Neo4j supplier graph — part of: Qualified supplier filtering, Autonomous Investigation and Supplier Response Engine

Resource: https://neo4j.com/docs/python-manual/current/ - Reason: Rank 1. Inspected; parameterized Cypher and driver examples support certification/capability filters.

Tool/API/Agent: Sentence Transformers semantic matching — part of: Qualified supplier filtering, Autonomous Investigation and Supplier Response Engine

Resource: https://www.sbert.net/docs/quickstart.html - Reason: Rank 1. Inspected in the first pass; code for embeddings and similarity. Use only after hard quality/certification filters.

Resource: https://sbert.net/examples/sentence_transformer/applications/semantic-search/README.html - Reason: Rank 1 companion. Inspected; semantic search implementation examples. Sufficient for matching non-standard component descriptions.

Tool/API/Agent: OSRM routing — part of: Qualified supplier filtering, Autonomous Investigation and Supplier Response Engine

Resource: https://project-osrm.org/docs/v5.24.0/api/ - Reason: Rank 1. Inspected; request/response examples for route, table, and trip services. Best self-hostable/sandbox option for route time matrices.

Resource: https://openrouteservice.org/dev/ - Reason: Rank 2. Inspected; hosted dashboard/API access is easier but key/rate-limit dependent and its rendered API docs were less inspectable. OSRM ranks higher for reproducibility.

Tool/API/Agent: Supplier reliability model — part of: Qualified supplier filtering, Autonomous Investigation and Supplier Response Engine

Resource: https://xgboost.readthedocs.io/en/stable/python/python_api.html - Reason: Rank 1 only when seeded labeled history is adequate. Inspected in the first pass; estimator API and training code support probability of on-time/quality success.

Resource: https://xgboost.readthedocs.io/en/stable/tutorials/model.html - Reason: Rank 1 companion. Inspected; model lifecycle and serialization. With tiny data, a transparent weighted reliability score ranks above fake ML.

Sub-feature workflow: RFQ constraints → graph hard-filter → semantic description match → route-time check → reliability score → Qualification Agent produces qualified candidates with rejection reasons → RFQ dispatch.

Sub-feature: Quote normalisation — Parses heterogeneous quotes into one comparable schema and flags ambiguity, missing fields, currency/unit differences, and split-order compatibility — Difficulty: Hard

Tool/API/Agent: Quote Interpreter Agent — part of: Quote normalisation, Autonomous Investigation and Supplier Response Engine

Resource: https://docs.langchain.com/oss/python/langchain/structured-output - Reason: Rank 1. Inspected; strict schemas and validation errors support normalized quote fields and a `needs_clarification` branch.

Tool/API/Agent: OCR and document parser — part of: Quote normalisation, Autonomous Investigation and Supplier Response Engine

Resource: https://github.com/madmaze/pytesseract - Reason: Rank 1 for controlled images. Inspected; runnable OCR and confidence output.

Resource: https://github.com/mindee/doctr - Reason: Rank 2. Inspected; deep-learning OCR repository with code; stronger for complex layouts but larger runtime.

Resource: https://github.com/mindee/mindee-api-python - Reason: Rank 3. Inspected; hosted structured document SDK with code, but external service dependence lowers hackathon reliability.

Tool/API/Agent: Pydantic quote validator — part of: Quote normalisation, Autonomous Investigation and Supplier Response Engine

Resource: https://docs.pydantic.dev/latest/concepts/validators/ - Reason: Rank 1. Inspected; cross-field validators handle MOQ versus quoted quantity, total versus unit price, and date consistency.

Tool/API/Agent: PostgreSQL versioned quotes — part of: Quote normalisation, Autonomous Investigation and Supplier Response Engine

Resource: https://www.postgresql.org/docs/current/ddl-constraints.html - Reason: Rank 1. Inspected; unique supplier/RFQ/version keys and check constraints prevent accidental overwrite or malformed totals.

Sub-feature workflow: Quote reply/document → OCR/text extraction → Quote Interpreter emits normalized schema → deterministic unit/currency/date checks → ambiguous values trigger one clarification → valid quotes are versioned and passed to Feature 3.

Feature workflow: Value-of-information chooses whether to ask the original supplier, inspect evidence, or source alternatives; promise extraction and challenge loops resolve uncertainty; RFQ generation defines need; qualification limits outreach; quote normalization returns comparable options. Agents coordinate through one versioned incident state and evidence IDs.

Feature resource sufficiency: Confirmed. Every investigation, communication, evidence, matching, route, reliability, RFQ, and quote unit has inspected code/docs. The simulator is the preferred core; Gmail/Twilio/Drive/n8n are valid optional adapters.

---

# Feature 3

Feature: Multi-Agent Recovery Strategy Council — Overall Difficulty: Hard

This feature produces genuinely different recovery strategies in parallel, compiles all of them to the same contract, and rejects infeasible plans before simulation. LLM agents propose; deterministic solvers and validators decide feasibility.

Sub-feature: Cost Planner — Proposes the cheapest plan that meets non-negotiable deadline, quantity, quality, and approval constraints — Difficulty: Hard

Tool/API/Agent: Cost Planner Agent — part of: Cost Planner, Multi-Agent Recovery Strategy Council

Resource: https://docs.langchain.com/oss/python/langgraph/workflows-agents - Reason: Rank 1. Inspected; parallel worker code allows the Cost Planner to run independently from other planners while sharing an immutable incident snapshot.

Tool/API/Agent: OR-Tools CP-SAT optimizer — part of: Cost Planner, Multi-Agent Recovery Strategy Council

Resource: https://developers.google.com/optimization/cp/cp_solver - Reason: Rank 1. Inspected; complete Python code defines integer variables, constraints, objectives, solving, and status handling. Sufficient for supplier quantities, MOQ, budget, and deadline constraints.

Resource: https://developers.google.com/optimization/assignment/assignment_cp - Reason: Rank 1 companion. Inspected in the first pass; assignment examples are directly reusable for allocating quantities across suppliers. CP-SAT ranks above an LLM or handwritten greedy rule because it proves feasibility/status.

Tool/API/Agent: Zoho Books cost adapter — part of: Cost Planner, Multi-Agent Recovery Strategy Council

Resource: https://www.zoho.com/books/api/v3/introduction/ - Reason: Rank 2. Inspected in the first pass; official request/response/auth structure. Use a simulated budget tool in the demo.

Resource: https://www.zoho.com/books/api/v3/purchase-order/ - Reason: Rank 2 companion. Inspected; detailed endpoints and code/request examples for PO totals and records. External OAuth makes it optional.

Sub-feature workflow: Normalized quotes + budget rules → Cost Planner selects candidate constraints → CP-SAT minimizes landed/expedite cost → structured plan contract → feasibility validator.

Sub-feature: Continuity Planner — Minimizes production stoppage and customer lateness, accepting justified extra cost — Difficulty: Hard

Tool/API/Agent: Continuity Planner Agent — part of: Continuity Planner, Multi-Agent Recovery Strategy Council

Resource: https://docs.langchain.com/oss/python/langgraph/workflows-agents - Reason: Rank 1. Inspected; isolated worker state prevents this planner’s continuity objective from collapsing into the Cost Planner’s objective.

Tool/API/Agent: OR-Tools scheduling — part of: Continuity Planner, Multi-Agent Recovery Strategy Council

Resource: https://developers.google.com/optimization/scheduling/job_shop - Reason: Rank 1. Inspected; complete Python model for jobs, machines, intervals, no-overlap constraints, makespan objective, and schedule output. Sufficient to model production slots and delayed component availability.

Tool/API/Agent: ETA model — part of: Continuity Planner, Multi-Agent Recovery Strategy Council

Resource: https://xgboost.readthedocs.io/en/stable/python/python_api.html - Reason: Rank 2 conditional. Inspected; regression/classification estimator code. Use only with seeded shipment histories; otherwise a route-time-plus-buffer calculation is more defensible.

Tool/API/Agent: OSRM route matrix — part of: Continuity Planner, Multi-Agent Recovery Strategy Council

Resource: https://project-osrm.org/docs/v5.24.0/api/ - Reason: Rank 1. Inspected; Table service produces travel-duration matrices required by ETA and supplier comparison.

Sub-feature workflow: Production priorities + route/ETA estimates + supplier quantities → Continuity Planner constructs time-based constraints → scheduling solver minimizes stoppage/lateness → plan contract → validator.

Sub-feature: Supplier-Risk Planner — Minimizes exposure to unreliable suppliers, unproven quality, concentration, and fragile shipping paths — Difficulty: Hard

Tool/API/Agent: Supplier-Risk Planner Agent — part of: Supplier-Risk Planner, Multi-Agent Recovery Strategy Council

Resource: https://docs.langchain.com/oss/python/langgraph/workflows-agents - Reason: Rank 1. Inspected; separate worker/evaluator pattern supports a distinct risk objective and evidence-grounded output.

Tool/API/Agent: Supplier reliability model — part of: Supplier-Risk Planner, Multi-Agent Recovery Strategy Council

Resource: https://xgboost.readthedocs.io/en/stable/tutorials/model.html - Reason: Rank 1 only with enough labeled history. Inspected; explains training, model structure, and serialization. For the seeded hackathon, a transparent weighted score with confidence intervals should be the baseline; the model is an enhancement.

Tool/API/Agent: GraphRAG historical disruption retrieval — part of: Supplier-Risk Planner, Multi-Agent Recovery Strategy Council

Resource: https://neo4j.com/docs/neo4j-graphrag-python/current/ - Reason: Rank 1 for relationship-aware history. Inspected; installation, vector index, and query code. It matches supplier → component → route → incident → outcome reasoning.

Resource: https://github.com/microsoft/graphrag - Reason: Rank 3 alternative. Inspected during the second pass; the repository warns it is a research project in maintenance mode and indexing can be expensive. It is less suitable than first-party Neo4j GraphRAG for this five-day domain graph.

Tool/API/Agent: Neo4j concentration queries — part of: Supplier-Risk Planner, Multi-Agent Recovery Strategy Council

Resource: https://neo4j.com/docs/python-manual/current/ - Reason: Rank 1. Inspected; parameterized traversal code supports single-source and shared-route concentration checks.

Sub-feature workflow: Candidate allocations → reliability/quality scores + historical incident graph → concentration/route exposure calculation → Risk Planner minimizes expected failure exposure → plan contract → validator.

Sub-feature: Hybrid Planner — Produces split-order and production-first combinations that balance cost, continuity, and reliability rather than averaging other plans — Difficulty: Hard

Tool/API/Agent: Hybrid Planner Agent — part of: Hybrid Planner, Multi-Agent Recovery Strategy Council

Resource: https://docs.langchain.com/oss/python/langgraph/workflows-agents - Reason: Rank 1. Inspected; the planner can be a fourth independent worker with a different objective prompt and allowed tools.

Tool/API/Agent: OR-Tools multi-objective model — part of: Hybrid Planner, Multi-Agent Recovery Strategy Council

Resource: https://developers.google.com/optimization/cp/cp_solver - Reason: Rank 1. Inspected; CP-SAT supports a weighted integer objective and solution-status checks. Normalize cost, lateness, and risk first; also emit component scores so the trade-off stays explainable.

Tool/API/Agent: Pydantic objective contract — part of: Hybrid Planner, Multi-Agent Recovery Strategy Council

Resource: https://docs.pydantic.dev/latest/concepts/models/ - Reason: Rank 1. Inspected; nested models allow explicit `objective_weights`, allocations, sequence, assumptions, and evidence.

Sub-feature workflow: Same immutable council inputs → Hybrid Planner selects allowed split/reschedule decisions → CP-SAT solves weighted objective → component score explanation attached → plan contract → validator.

Sub-feature: Structured plan contract — Forces every planner to return identical fields for actions, allocations, timing, cost, assumptions, evidence, risks, approvals, and expected outcomes — Difficulty: Medium

Tool/API/Agent: Plan Compiler Agent — part of: Structured plan contract, Multi-Agent Recovery Strategy Council

Resource: https://docs.langchain.com/oss/python/langchain/structured-output - Reason: Rank 1. Inspected; provider/tool strategies and validation errors are sufficient to compile planner narratives into one schema.

Tool/API/Agent: Pydantic Plan model — part of: Structured plan contract, Multi-Agent Recovery Strategy Council

Resource: https://docs.pydantic.dev/latest/concepts/models/ - Reason: Rank 1. Inspected; nested models, strict mode, JSON schema, and serialization directly implement the contract.

Resource: https://docs.pydantic.dev/latest/concepts/validators/ - Reason: Rank 1 companion. Inspected; cross-field code ensures allocation totals, cost totals, timestamps, and approval flags agree.

Tool/API/Agent: PostgreSQL version store — part of: Structured plan contract, Multi-Agent Recovery Strategy Council

Resource: https://www.postgresql.org/docs/current/ddl-constraints.html - Reason: Rank 1. Inspected; unique `(incident_id, council_run_id, planner_type, version)` keys prevent silent plan replacement.

Tool/API/Agent: Jira execution-task adapter — part of: Structured plan contract, Multi-Agent Recovery Strategy Council

Resource: https://developer.atlassian.com/cloud/jira/platform/rest/v3/intro/ - Reason: Rank 3. Inspected during the second pass; provides REST v3 endpoints, auth, permissions, pagination, status/error schemas, example requests, and OpenAPI/Postman links. Valid for exporting compiled plan steps as issues, but not part of core planning logic.

Tool/API/Agent: Linear execution-task adapter — part of: Structured plan contract, Multi-Agent Recovery Strategy Council

Resource: https://linear.app/developers/graphql - Reason: Rank 3. Inspected during the second pass; contains the GraphQL endpoint, authentication, curl query examples, error handling, SDK guidance, and issue mutations. Valid for optional task export; Jira and Linear are alternatives, not both required.

Sub-feature workflow: Planner result → Plan Compiler maps to strict schema → Pydantic rejects missing/extra/inconsistent fields → immutable plan version stored → validator consumes only validated plans.

Sub-feature: Deterministic feasibility validator — Proves that quantities, MOQ, budget, quality, dates, inventory, approval, and production constraints hold before plans enter the tournament — Difficulty: Hard

Tool/API/Agent: Constraint Agent — part of: Deterministic feasibility validator, Multi-Agent Recovery Strategy Council

Resource: https://docs.langchain.com/oss/python/langchain/tools - Reason: Rank 1. Inspected; the agent selects which validation explanation/tool is relevant, but cannot override solver results.

Tool/API/Agent: Feasibility Agent — part of: Deterministic feasibility validator, Multi-Agent Recovery Strategy Council

Resource: https://developers.google.com/optimization/cp/cp_solver - Reason: Rank 1. Inspected; solver statuses distinguish FEASIBLE, INFEASIBLE, UNKNOWN, and MODEL_INVALID. Sufficient to block infeasible plans and report constraint violations.

Tool/API/Agent: Optimisation Agent — part of: Deterministic feasibility validator, Multi-Agent Recovery Strategy Council

Resource: https://developers.google.com/optimization/cp/cp_solver - Reason: Rank 1. Inspected; complete model/constraint/objective/solve code lets this agent invoke the deterministic solver to repair allocations or schedules. It may propose a mathematically feasible repair but cannot relax business constraints.

Tool/API/Agent: Hypothesis property tests — part of: Deterministic feasibility validator, Multi-Agent Recovery Strategy Council

Resource: https://hypothesis.readthedocs.io/en/latest/stateful.html - Reason: Rank 1 test resource. Inspected; runnable rule-based state-machine tests discover sequences such as duplicate allocation, negative remaining inventory, and invalid state transitions.

Resource: https://hypothesis.readthedocs.io/en/latest/tutorial/introduction.html - Reason: Rank 1 companion. Inspected in the first pass; executable strategies/assertions are sufficient for model invariants.

Tool/API/Agent: Council Chair Agent — part of: Deterministic feasibility validator, Multi-Agent Recovery Strategy Council

Resource: https://docs.langchain.com/oss/python/langgraph/workflows-agents - Reason: Rank 1. Inspected; orchestrator gathers parallel results, filters failed workers, and routes feasible plans to Feature 4. The Chair coordinates; it does not choose the winner before simulation.

Sub-feature workflow: Strict plan → solver reconstructs constraints → infeasible plans return typed violations for at most one repair cycle → valid plans receive feasibility certificate and normalized metrics → Council Chair sends the set to Feature 4.

Feature workflow: A frozen incident/quote snapshot fans out to four distinct planner subgraphs in parallel; Plan Compiler normalizes all outputs; deterministic feasibility validation rejects or returns one repair request; Council Chair forwards at least two genuinely different feasible plans. The features coordinate through schema and immutable versions rather than conversational agent-to-agent messages.

Feature resource sufficiency: Confirmed. The curated stack covers parallel agents, distinct objectives, assignment/scheduling optimization, ETA/routing, historical risk, plan schemas, solver-based feasibility, property tests, and versioning. OR-Tools is the calculation authority; LLMs provide decomposition and explanations.

---

# Feature 4

Feature: Adversarial Digital-Twin Plan Tournament — Overall Difficulty: Hard

This feature extracts each plan’s hidden assumptions, creates plausible disruptions, clones a consistent operational state, runs every plan under the same scenarios, and ranks resilience with reproducible numbers.

Sub-feature: Assumption extraction — Turns each plan’s implicit dependencies into testable predicates with owners, evidence, thresholds, and expiry times — Difficulty: Medium

Tool/API/Agent: Assumption Miner Agent — part of: Assumption extraction, Adversarial Digital-Twin Plan Tournament

Resource: https://docs.langchain.com/oss/python/langchain/structured-output - Reason: Rank 1. Inspected; strict output code supports `predicate`, `threshold`, `source`, `confidence`, `watch_tool`, and `expires_at`.

Tool/API/Agent: Pydantic assumption validator — part of: Assumption extraction, Adversarial Digital-Twin Plan Tournament

Resource: https://docs.pydantic.dev/latest/concepts/validators/ - Reason: Rank 1. Inspected; model validators can require an observable measure and reject vague assumptions such as “supplier is reliable.”

Tool/API/Agent: Neo4j dependency enrichment — part of: Assumption extraction, Adversarial Digital-Twin Plan Tournament

Resource: https://neo4j.com/docs/python-manual/current/ - Reason: Rank 1. Inspected; graph traversal code finds upstream/downstream dependencies the plan text omitted.

Sub-feature workflow: Feasible plan → Assumption Miner emits predicates → graph adds related dependencies → validators require observability/provenance → assumptions become scenario inputs and later Watchdog rules.

Sub-feature: Adversarial scenario generation — Generates diverse but bounded failures targeted at plan assumptions rather than random dramatic stories — Difficulty: Hard

Tool/API/Agent: Red-Team Agent — part of: Adversarial scenario generation, Adversarial Digital-Twin Plan Tournament

Resource: https://docs.langchain.com/oss/python/langgraph/workflows-agents - Reason: Rank 1. Inspected; evaluator/optimizer pattern supports generate → realism critique → revise with bounded attempts.

Tool/API/Agent: Structured scenario generator — part of: Adversarial scenario generation, Adversarial Digital-Twin Plan Tournament

Resource: https://docs.langchain.com/oss/python/langchain/structured-output - Reason: Rank 1. Inspected; typed scenario fields prevent unexecutable prose and require event time, affected entity, magnitude, probability band, and target assumption.

Tool/API/Agent: Seeded probabilistic sampler — part of: Adversarial scenario generation, Adversarial Digital-Twin Plan Tournament

Resource: https://numpy.org/doc/stable/reference/random/index.html - Reason: Rank 1. Inspected; `Generator` and explicit seeds provide reproducible sampling. Sufficient for delay, rejection, demand, and failure distributions.

Tool/API/Agent: WeatherAPI adapter — part of: Adversarial scenario generation, Adversarial Digital-Twin Plan Tournament

Resource: https://www.weatherapi.com/docs/ - Reason: Rank 3 production-shaped input. Official API documentation includes request/response examples, but live weather is unnecessary and can make scenarios non-reproducible. Use seeded simulated weather events for judging.

Sub-feature workflow: Assumption set → Red-Team selects targeted failure categories → seeded sampler chooses bounded magnitudes/times → typed scenarios emitted → realism validator accepts/rejects.

Sub-feature: Scenario realism validation — Rejects impossible, duplicate, irrelevant, or unfair scenarios and freezes one shared scenario set for every plan — Difficulty: Hard

Tool/API/Agent: Scenario Validator Agent — part of: Scenario realism validation, Adversarial Digital-Twin Plan Tournament

Resource: https://docs.langchain.com/oss/python/langgraph/workflows-agents - Reason: Rank 1. Inspected; evaluator nodes and conditional edges implement accept/revise/reject.

Tool/API/Agent: Deterministic bounds validator — part of: Scenario realism validation, Adversarial Digital-Twin Plan Tournament

Resource: https://docs.pydantic.dev/latest/concepts/validators/ - Reason: Rank 1. Inspected; cross-field checks enforce magnitude/time/entity bounds and scenario-set uniqueness.

Tool/API/Agent: Historical GraphRAG retrieval — part of: Scenario realism validation, Adversarial Digital-Twin Plan Tournament

Resource: https://neo4j.com/docs/neo4j-graphrag-python/current/user_guide_rag.html - Reason: Rank 1. Inspected in the first pass; retriever examples ground scenario type and magnitude in related historical incidents.

Resource: https://docs.trychroma.com/docs/querying-collections/query-and-get - Reason: Rank 2. Inspected; simpler similarity retrieval for small textual history. Neo4j ranks higher when supplier/component/route context matters.

Tool/API/Agent: Hypothesis scenario invariant tests — part of: Scenario realism validation, Adversarial Digital-Twin Plan Tournament

Resource: https://hypothesis.readthedocs.io/en/latest/stateful.html - Reason: Rank 1 testing companion. Inspected; generates state-machine action sequences and checks invariants. It complements the runtime validator; it is not the Red-Team Agent itself.

Sub-feature workflow: Candidate scenario → schema/bounds/duplicate checks → historical similarity/context check → Validator accepts or returns precise repair fields → one immutable scenario set is shared across all plans.

Sub-feature: State cloning — Creates isolated, reproducible copies of inventory, POs, schedules, budgets, and in-flight events for each plan/scenario run — Difficulty: Medium

Tool/API/Agent: Simulation Controller Agent — part of: State cloning, Adversarial Digital-Twin Plan Tournament

Resource: https://docs.langchain.com/oss/python/langgraph/use-subgraphs - Reason: Rank 1. Inspected; per-subgraph state and invocation patterns support isolated runs while the controller aggregates results.

Tool/API/Agent: PostgreSQL snapshot/version pattern — part of: State cloning, Adversarial Digital-Twin Plan Tournament

Resource: https://www.postgresql.org/docs/current/transaction-iso.html - Reason: Rank 1. Inspected; repeatable-read/serializable behavior supports a stable source snapshot. For five days, copy typed state objects per run rather than cloning a full database.

Tool/API/Agent: Pydantic deep model copy — part of: State cloning, Adversarial Digital-Twin Plan Tournament

Resource: https://docs.pydantic.dev/latest/concepts/models/ - Reason: Rank 1. Inspected; model serialization/copy APIs allow canonical JSON snapshots and hashable inputs.

Sub-feature workflow: Freeze incident version → serialize canonical twin state → derive independent state per `(plan_id, scenario_id, seed)` → store input hash → queue simulation job.

Sub-feature: Multi-scenario simulation — Executes procurement, delivery, inventory consumption, production, and failure events for every plan under every accepted scenario — Difficulty: Hard

Tool/API/Agent: Simulation Controller Agent — part of: Multi-scenario simulation, Adversarial Digital-Twin Plan Tournament

Resource: https://docs.celeryq.dev/en/stable/getting-started/introduction.html - Reason: Rank 1. Inspected; task/broker code supports parallel simulation jobs. Sufficient with idempotent run IDs and timeouts.

Tool/API/Agent: SimPy digital-twin engine — part of: Multi-scenario simulation, Adversarial Digital-Twin Plan Tournament

Resource: https://simpy.readthedocs.io/en/latest/api_reference/simpy.html - Reason: Rank 1. Inspected; API documents environments, events, resources, stores, and containers—the primitives needed for shipment/stock/production events.

Resource: https://simpy.readthedocs.io/en/latest/topical_guides/monitoring.html - Reason: Rank 1 companion. Inspected; runnable monitoring callbacks collect queue/resource measurements for outcome metrics.

Resource: https://simpy.readthedocs.io/en/4.1.0/examples/carwash.html - Reason: Rank 1 learning example. Inspected in the first pass; complete discrete-event program shows processes, resources, waiting, and seeded randomness. SimPy ranks above an LLM-generated simulation because results are repeatable and inspectable.

Tool/API/Agent: NumPy Monte Carlo sampler — part of: Multi-scenario simulation, Adversarial Digital-Twin Plan Tournament

Resource: https://numpy.org/doc/stable/reference/random/index.html - Reason: Rank 1. Inspected; current random API and seeds are sufficient for repeated probabilistic trials.

Tool/API/Agent: Redis/Celery run queue — part of: Multi-scenario simulation, Adversarial Digital-Twin Plan Tournament

Resource: https://docs.celeryq.dev/en/stable/userguide/calling.html - Reason: Rank 1 companion. Inspected in the first pass; task signatures, ETA/countdown, linking, and error callbacks support run fan-out/fan-in.

Resource: https://redis.io/docs/latest/develop/data-types/streams/ - Reason: Rank 1 event companion. Inspected; stream progress events feed replay and UI.

Sub-feature workflow: Controller fans out identical scenario set × plans × seeds → workers load isolated twin state → SimPy executes event processes → metrics/provenance stored → progress published → Outcome Analyst receives complete matrix.

Sub-feature: Resilience scoring — Aggregates service level, stoppage, cost, approval burden, downside risk, and recovery time without hiding trade-offs — Difficulty: Medium

Tool/API/Agent: Outcome Analyst Agent — part of: Resilience scoring, Adversarial Digital-Twin Plan Tournament

Resource: https://docs.langchain.com/oss/python/langchain/structured-output - Reason: Rank 1. Inspected; typed explanations bind claims to metric IDs. The agent explains; it does not invent scores.

Tool/API/Agent: Judge Agent — part of: Resilience scoring, Adversarial Digital-Twin Plan Tournament

Resource: https://docs.langchain.com/oss/python/langgraph/workflows-agents - Reason: Rank 1. Inspected; evaluator node can route ties/insufficient evidence, but deterministic score tables remain authoritative.

Tool/API/Agent: Explanation Agent — part of: Resilience scoring, Adversarial Digital-Twin Plan Tournament

Resource: https://docs.langchain.com/oss/python/langchain/structured-output - Reason: Rank 1. Inspected; the agent produces a fixed comparison schema containing plan rank, metric IDs, winning/losing reasons, residual risk, and approval consequence. It translates deterministic results and cannot change scores.

Tool/API/Agent: Deterministic multi-objective scorer — part of: Resilience scoring, Adversarial Digital-Twin Plan Tournament

Resource: https://numpy.org/doc/stable/reference/random/index.html - Reason: Rank 1 companion for percentile/CVaR samples. Inspected; use arrays from seeded trials and compute expected/downside outcomes. Store raw component metrics and weights.

Tool/API/Agent: React Flow tournament view — part of: Resilience scoring, Adversarial Digital-Twin Plan Tournament

Resource: https://reactflow.dev/examples - Reason: Rank 1. Inspected in the first pass; examples cover layouts, edges, controls, and interaction for plan/scenario/result graphs.

Tool/API/Agent: GSAP replay timeline — part of: Resilience scoring, Adversarial Digital-Twin Plan Tournament

Resource: https://gsap.com/docs/v3/GSAP/Timeline/ - Reason: Rank 2 visual enhancement. Inspected; runnable timeline sequencing/control examples. Helpful for replay but not required to calculate or judge plans.

Sub-feature workflow: Simulation result matrix → deterministic aggregate and downside metrics → normalized score with visible weights → Outcome Analyst produces cited explanation → Judge selects winner or flags tie/approval trade-off → Feature 5 receives the selected plan and assumptions.

Feature workflow: Assumption Miner creates testable predicates; Red-Team targets them; Scenario Validator freezes a fair set; Controller clones identical inputs; Celery/SimPy runs the plan-scenario matrix; deterministic scoring ranks resilience; Outcome Analyst and Judge explain the result. All plans face the same states, scenarios, and seeds.

Feature resource sufficiency: Confirmed. Resources contain code for typed assumptions/scenarios, graph grounding, property validation, reproducible snapshots, discrete-event simulation, seeded Monte Carlo, workers, scoring inputs, and replay UI. Weather and GSAP are optional; neither is required for correctness.

---

# Feature 5

Feature: Governed Execution, Watchdog and Decision Ledger — Overall Difficulty: Hard

This feature turns a winning plan into safe actions, pauses for approval when required, commits actions exactly once, watches assumptions, replans on meaningful changes, and records a tamper-evident decision history.

Sub-feature: Autonomy and policy gate — Evaluates amount, quality, supplier, data confidence, risk, and authority rules to decide auto-execute, approve, or block — Difficulty: Hard

Tool/API/Agent: Policy Agent — part of: Autonomy and policy gate, Governed Execution, Watchdog and Decision Ledger

Resource: https://www.openpolicyagent.org/docs - Reason: Rank 1 production policy resource. Inspected; includes policy-as-code concepts, architecture, examples, testing, and integrations.

Resource: https://www.openpolicyagent.org/docs/policy-language - Reason: Rank 1 companion. Inspected; extensive Rego syntax and executable policy examples. Sufficient for auditable approval/deny rules.

Resource: https://www.openpolicyagent.org/docs/rest-api - Reason: Rank 1 companion. Inspected; request/response code and policy/data endpoints support a FastAPI-to-OPA gate.

Resource: https://docs.pydantic.dev/latest/concepts/validators/ - Reason: Rank 2 five-day simplification. Inspected; Python validators/rules are faster for a small rule set. OPA ranks higher for a reusable market product; strict Python rules rank higher for finishing the hackathon.

Tool/API/Agent: LangGraph policy route — part of: Autonomy and policy gate, Governed Execution, Watchdog and Decision Ledger

Resource: https://docs.langchain.com/oss/python/langgraph/workflows-agents - Reason: Rank 1. Inspected; conditional edges implement `auto_execute`, `approval_required`, and `blocked` branches from deterministic policy output.

Sub-feature workflow: Selected plan + user authority + current data confidence → deterministic rule evaluation → signed policy result with matched rules → route to execution, approval, or block → ledger records the gate decision.

Sub-feature: Approval-ready decision brief — Gives a human a concise, evidence-linked choice with consequences, alternatives, policy reason, and approve/reject/edit controls — Difficulty: Medium

Tool/API/Agent: Approval Agent — part of: Approval-ready decision brief, Governed Execution, Watchdog and Decision Ledger

Resource: https://docs.langchain.com/oss/python/langchain/structured-output - Reason: Rank 1. Inspected; typed brief schema ensures recommended plan, cost, outcome, alternatives, unresolved risks, evidence IDs, and exact approval scope are present.

Tool/API/Agent: LangGraph interrupt — part of: Approval-ready decision brief, Governed Execution, Watchdog and Decision Ledger

Resource: https://docs.langchain.com/oss/python/langgraph/interrupts - Reason: Rank 1 for the simulated demo. Inspected; runnable approve/reject/edit and resume patterns preserve workflow state and prevent continuing before a decision.

Tool/API/Agent: Slack Block Kit adapter — part of: Approval-ready decision brief, Governed Execution, Watchdog and Decision Ledger

Resource: https://docs.slack.dev/block-kit/ - Reason: Rank 2. Inspected; JSON and interactive button examples build a concise approval card. Useful production adapter, but an in-app interrupt is more reliable in five days.

Resource: https://docs.slack.dev/reference/interaction-payloads/block_actions-payload/ - Reason: Rank 2 companion. Inspected; exact callback payload and freshness `hash` fields support approve/reject handling and stale-view protection.

Tool/API/Agent: Google Calendar adapter — part of: Approval-ready decision brief, Governed Execution, Watchdog and Decision Ledger

Resource: https://developers.google.com/workspace/calendar/api/quickstart/python - Reason: Rank 3. Inspected in the first pass; runnable auth/client code. Use only for optional escalation meetings.

Resource: https://developers.google.com/workspace/calendar/api/guides/create-events - Reason: Rank 3 companion. Inspected; event creation code. Not needed for core approval.

Sub-feature workflow: Policy requires approval → Approval Agent compiles evidence-linked brief → LangGraph interrupts incident → in-app or Slack callback supplies approve/reject/edit plus approver identity → freshness/version check → resume or return to council.

Sub-feature: Transactional execution — Converts approved plan steps into idempotent simulated ERP/PO/supplier actions and commits state only after all required checks — Difficulty: Hard

Tool/API/Agent: Execution Agent — part of: Transactional execution, Governed Execution, Watchdog and Decision Ledger

Resource: https://docs.langchain.com/oss/python/langchain/tools - Reason: Rank 1. Inspected; each execution action becomes a typed tool with explicit schema and bounded permissions.

Tool/API/Agent: Transaction Monitor Agent — part of: Transactional execution, Governed Execution, Watchdog and Decision Ledger

Resource: https://docs.sqlalchemy.org/en/20/orm/session_transaction.html - Reason: Rank 1. Inspected; context-managed transaction and rollback code directly supports atomic local state changes.

Tool/API/Agent: PostgreSQL idempotency and locking — part of: Transactional execution, Governed Execution, Watchdog and Decision Ledger

Resource: https://www.postgresql.org/docs/current/transaction-iso.html - Reason: Rank 1. Inspected; serializable transactions and retry behavior prevent two workers from executing the same plan version.

Resource: https://www.postgresql.org/docs/current/ddl-constraints.html - Reason: Rank 1 companion. Inspected; unique idempotency keys and check/foreign-key constraints enforce valid execution transitions.

Tool/API/Agent: Simulated ERP/MCP tools — part of: Transactional execution, Governed Execution, Watchdog and Decision Ledger

Resource: https://github.com/modelcontextprotocol/python-sdk - Reason: Rank 1 for the server. Inspected; official server/client examples and tests support `create_po`, `split_order`, `reschedule_job`, and `send_confirmation` tools against the simulator.

Resource: https://github.com/langchain-ai/langchain-mcp-adapters - Reason: Rank 1 for the agent connection. Inspected; code loads MCP tools into LangGraph/LangChain.

Tool/API/Agent: Zoho Books PO adapter — part of: Transactional execution, Governed Execution, Watchdog and Decision Ledger

Resource: https://www.zoho.com/books/api/v3/purchase-order/ - Reason: Rank 2. Inspected; detailed create/update/list PO API examples. Do not use a real company account in the challenge.

Resource: https://www.zoho.com/books/api/v3/oauth/ - Reason: Rank 2 companion. Inspected; OAuth flows and token examples are sufficient for a later production adapter.

Sub-feature workflow: Approved immutable plan → Execution Agent compiles ordered commands → policy recheck and version lock → each tool call uses idempotency key → transaction stores request/result/state transition → partial failure rolls back local commit and enters recovery, never blind retry.

Sub-feature: Watched assumptions — Schedules checks for the exact predicates on which the chosen plan depends and emits typed breach events — Difficulty: Medium

Tool/API/Agent: Watchdog Agent — part of: Watched assumptions, Governed Execution, Watchdog and Decision Ledger

Resource: https://docs.langchain.com/oss/python/langgraph/persistence - Reason: Rank 1. Inspected; persisted thread/store state maintains watch definitions across restarts.

Tool/API/Agent: Redis sorted-set deadline scheduler — part of: Watched assumptions, Governed Execution, Watchdog and Decision Ledger

Resource: https://redis.io/docs/latest/develop/data-types/sorted-sets/ - Reason: Rank 1. Inspected; score-ordered commands are sufficient for `next_check_at` and breach deadlines.

Tool/API/Agent: Celery periodic/background checks — part of: Watched assumptions, Governed Execution, Watchdog and Decision Ledger

Resource: https://docs.celeryq.dev/en/stable/userguide/calling.html - Reason: Rank 1. Inspected in the first pass; ETA/countdown and signatures allow scheduled checks with retries and callbacks.

Tool/API/Agent: WebSocket notifications — part of: Watched assumptions, Governed Execution, Watchdog and Decision Ledger

Resource: https://fastapi.tiangolo.com/advanced/websockets/ - Reason: Rank 1. Inspected; pushes watch status and breach events to the control room. Redis remains the multiprocess event source.

Sub-feature workflow: Selected plan assumptions → convert to watch rules/tool queries → Redis orders next checks → worker evaluates sandbox state → unchanged assumptions reschedule → breach emits `assumption.breached` with old/new evidence → Replanning Agent starts.

Sub-feature: Automatic replanning — Reopens only the affected graph branches, preserves completed actions and sunk costs, and runs a bounded new council/tournament cycle — Difficulty: Hard

Tool/API/Agent: Replanning Agent — part of: Automatic replanning, Governed Execution, Watchdog and Decision Ledger

Resource: https://docs.langchain.com/oss/python/langgraph/persistence - Reason: Rank 1. Inspected; checkpoint replay, thread state, and stores support resuming from a known incident version rather than restarting blindly.

Tool/API/Agent: LangGraph subgraphs — part of: Automatic replanning, Governed Execution, Watchdog and Decision Ledger

Resource: https://docs.langchain.com/oss/python/langgraph/use-subgraphs - Reason: Rank 1. Inspected; feature subgraphs can be reinvoked selectively with updated state. Sufficient to rerun investigation/council/tournament while keeping executed actions immutable.

Tool/API/Agent: Neo4j affected-branch query — part of: Automatic replanning, Governed Execution, Watchdog and Decision Ledger

Resource: https://neo4j.com/docs/python-manual/current/ - Reason: Rank 1. Inspected; constrained graph traversal finds only plans/orders/suppliers affected by the breached assumption.

Tool/API/Agent: Long-term outcome memory — part of: Automatic replanning, Governed Execution, Watchdog and Decision Ledger

Resource: https://neo4j.com/docs/neo4j-graphrag-python/current/ - Reason: Rank 1 for relational outcomes. Inspected; retrieves prior action/outcome patterns tied to the same supplier/component/incident type.

Resource: https://docs.trychroma.com/docs/overview/getting-started - Reason: Rank 2 for a five-day textual memory. Inspected; simpler add/query code if GraphRAG setup is too large. Do not duplicate the same documents in both stores without ownership rules.

Sub-feature workflow: Breach event → identify affected graph slice → freeze completed commands/sunk costs/new inventory → restore latest checkpoint → rerun only necessary Feature 2/3/4 branches under remaining time/tool budget → policy gate evaluates replacement plan.

Sub-feature: Verifiable decision ledger — Stores an append-only, hash-linked record of evidence, agent/solver versions, alternatives, approvals, tool results, and outcomes; optionally anchors hashes on a local chain — Difficulty: Medium

Tool/API/Agent: Audit Agent — part of: Verifiable decision ledger, Governed Execution, Watchdog and Decision Ledger

Resource: https://docs.langchain.com/oss/python/langchain/structured-output - Reason: Rank 1. Inspected; typed audit-event schema ensures every record contains actor, action, input/output hashes, evidence, timestamp, and incident version.

Tool/API/Agent: PostgreSQL append-only event ledger — part of: Verifiable decision ledger, Governed Execution, Watchdog and Decision Ledger

Resource: https://www.postgresql.org/docs/current/ddl-constraints.html - Reason: Rank 1. Inspected; unique sequence and hash constraints enforce the local chain. PostgreSQL is the authoritative ledger because it is queryable and transactional.

Tool/API/Agent: Hardhat local blockchain — part of: Verifiable decision ledger, Governed Execution, Watchdog and Decision Ledger

Resource: https://hardhat.org/docs/getting-started - Reason: Rank 1 local-chain resource. Inspected; complete Hardhat 3 project, contract, deployment, test, and connection examples. Sufficient to anchor decision hashes locally without public-chain cost.

Resource: https://hardhat.org/hardhat-network - Reason: Rank 1 companion. Inspected; documents the local Ethereum network and development behavior. Use it only as a tamper-evidence demonstration.

Tool/API/Agent: Solidity hash receipt contract — part of: Verifiable decision ledger, Governed Execution, Watchdog and Decision Ledger

Resource: https://docs.soliditylang.org/en/latest/units-and-global-variables.html#mathematical-and-cryptographic-functions - Reason: Rank 1. Inspected; documents `keccak256` and cryptographic global functions used to verify canonical record hashes.

Tool/API/Agent: OpenZeppelin access control — part of: Verifiable decision ledger, Governed Execution, Watchdog and Decision Ledger

Resource: https://docs.openzeppelin.com/contracts/5.x/access-control - Reason: Rank 2. Inspected; contract code for ownership and role-based access. Useful if multiple anchoring roles exist; unnecessary if a minimal local contract has one demo writer.

Resource: https://github.com/openzeppelin/openzeppelin-contracts - Reason: Rank 2 companion. Inspected in the first pass; maintained contract source/tests. Prefer library contracts to writing access control from scratch.

Tool/API/Agent: Outcome Learning Agent — part of: Verifiable decision ledger, Governed Execution, Watchdog and Decision Ledger

Resource: https://neo4j.com/docs/neo4j-graphrag-python/current/user_guide_kg_builder.html - Reason: Rank 1. Inspected in the first pass; knowledge-graph builder pipeline code can connect incident → decision → assumption → result for future retrieval. For five days, explicit graph writes may be simpler than automatic extraction.

Sub-feature workflow: Every state-changing event → canonical JSON serialization → previous-hash + event hash → atomic PostgreSQL append → optional local contract anchor → Audit Agent builds readable trace → Outcome Learning Agent links realized results to plan assumptions and supplier history.

Feature workflow: Policy gate classifies authority; approval interrupt obtains a fresh human decision when needed; transactional execution runs idempotent sandbox tools; Watchdog evaluates extracted assumptions; breach triggers scoped replanning; every observation, decision, approval, command, and outcome is appended and optionally hash-anchored.

Feature resource sufficiency: Confirmed. Inspected resources cover policy evaluation, interrupts, approval UI callbacks, typed tools/MCP, transactions/idempotency, scheduling, durable state, scoped graph replanning, append-only records, hashing, local blockchain tests, and outcome memory. Live Zoho/Slack/Calendar are secondary adapters.

---

# Cross-feature workflow and agent coordination

1. **Feature 1** creates `IncidentState v1` from monitored evidence. Sentinel → Truth → Dependency Graph → Production Impact → Incident Commander.
2. **Feature 2** receives only unresolved questions and tool budget. Investigation Planner/Tool-Efficiency → Evidence/Diplomat → RFQ/Qualification/Quote Interpreter. It publishes `EvidenceBundle` and `NormalizedQuoteSet`.
3. **Feature 3** freezes those inputs. Council Chair fans out Cost, Continuity, Supplier-Risk, and Hybrid planners; Plan Compiler normalizes; Constraint/Feasibility agents certify.
4. **Feature 4** mines assumptions, red-teams them, validates scenarios, clones state, runs SimPy workers, and produces a deterministic `TournamentResult`. Outcome Analyst/Judge explain the result.
5. **Feature 5** applies policy, interrupts for approval if required, executes idempotently, watches assumptions, selectively replans, and writes the hash-linked decision history.

Coordination rule: agents do not pass unstructured chat to one another. Each boundary uses a strict Pydantic contract with `incident_id`, `version`, `evidence_ids`, `created_by`, `created_at`, and `schema_version`. PostgreSQL owns authoritative state; Neo4j owns relationship queries; Chroma is optional semantic text memory; Redis owns ephemeral events/deadlines; LangGraph owns orchestration/checkpoints; the local chain owns only hash anchors.

# Independent second-pass review

The first pass searched and inspected official documentation/repositories for every selected unit. The second pass independently challenged each choice against three questions: (1) does it contain usable code or precise API schemas, (2) does it implement the exact sub-feature rather than merely share a keyword, and (3) can it be completed reliably in five days in a simulated environment?

## Merged rankings from both passes

1. **Agent orchestration:** LangGraph workflows/subgraphs/persistence > raw LangChain tool loops > Temporal. LangGraph has the closest runnable patterns for parallel planners, evaluators, interrupts, and checkpointed agent state. Temporal is stronger for production durability but introduces another orchestration system.
2. **Operational integrations:** FastAPI simulated endpoints + pytest > live Gmail/Twilio/Zoho/Slack/Google APIs. The problem statement explicitly requires a simulator, and local fixtures allow contradictions, time jumps, and failures to be tested deterministically.
3. **Structured contracts:** LangChain structured output + Pydantic validators > prompt-only JSON. The first pair provides code, schema generation, strict validation, and recoverable errors.
4. **Truth reconciliation:** NLI DeBERTa + deterministic source precedence > LLM-only judgment. The model card and Transformers docs contain direct inference code; the LLM remains useful for extraction/explanation.
5. **OCR:** Tesseract/pytesseract > docTR > Mindee hosted API for the five-day demo. Tesseract is offline and sufficient for controlled documents; docTR may improve layouts at the cost of setup; Mindee needs external service access.
6. **Graph and memory:** Neo4j Python driver/first-party GraphRAG > Microsoft GraphRAG for this project. Microsoft’s repository explicitly describes maintenance mode and potentially expensive indexing. Chroma ranks first only for a small, text-only memory prototype.
7. **Routing:** OSRM > hosted openrouteservice for reproducibility. OSRM’s inspected API page contains route/table schemas and can be self-hosted; the ORS rendered page was less useful and requires hosted access.
8. **Supplier/demand ML:** transparent weighted rules first when data is small; XGBoost/IsolationForest only when seeded history is adequate. A model with synthetic labels must be disclosed and must not masquerade as production accuracy.
9. **Planning and feasibility:** OR-Tools CP-SAT/job-shop > LLM arithmetic or greedy allocation. Official examples provide full code and explicit FEASIBLE/INFEASIBLE statuses.
10. **Digital twin:** SimPy + NumPy seeded randomness > LLM role-played simulation. SimPy gives discrete events, resources, monitoring, and reproducibility.
11. **Workers:** Celery + Redis > FastAPI BackgroundTasks for simulations. FastAPI’s own docs position heavy computation outside the small in-process task mechanism.
12. **Policy:** OPA > Python rules for production reuse; strict Python/Pydantic rules > OPA for a five-day minimal demo. The final recommendation is to define the same rule table so it can later move to Rego.
13. **Approval:** in-app LangGraph interrupt > Slack Block Kit in the judged demo. Slack is a valid secondary adapter with callback schemas, but it adds credentials and network dependency.
14. **Ledger:** PostgreSQL append-only hash chain > blockchain as the operational ledger. Hardhat local-chain anchors are a supporting demonstration; they must never replace queryable transactional records.
15. **Visualization:** React Flow > custom SVG for graph/tournament views. GSAP is useful replay polish, not a correctness dependency.

## Why the final list is the right one

- It follows the actual PS: autonomous, multi-step, tool-using, simulated, approval-aware, replanning, and auditable.
- It keeps AI agents central where reasoning is valuable—decomposition, evidence extraction, alternative generation, critique, explanation—and uses deterministic code where correctness is measurable—dates, quantities, constraints, simulation, policy, transactions, and hashes.
- It includes primary official documentation or maintainer repositories and records when a page was only a secondary adapter.
- It avoids duplicate infrastructure: PostgreSQL is truth, Neo4j is relationships, Redis is ephemeral coordination, and Chroma is optional semantic memory.
- It is five-day buildable if Claude implements the preferred path and treats ranked secondary resources as stretch work.

# Final coverage check

| Feature | Sub-features covered | Agents covered | Tool/API categories covered | Status |
|---|---:|---|---|---|
| Supply-Chain Truth and Impact Radar | 5/5 | Sentinel, Truth, Dependency Graph, Production Impact, Incident Commander | simulator, Sheets/Gmail adapters, Redis/WebSockets, OCR, NLI, Chroma, Neo4j, ML, PostgreSQL | Complete |
| Autonomous Investigation and Supplier Response Engine | 6/6 | Investigation Planner, Tool-Efficiency, Evidence, Supplier Diplomat, RFQ, Supplier Qualification, Quote Interpreter | LangGraph/tools, Gmail/Twilio/Drive/n8n adapters, OCR, NLI, Chroma/GraphRAG, OSRM/ORS, reliability ML, Pydantic/PostgreSQL | Complete |
| Multi-Agent Recovery Strategy Council | 6/6 | Cost, Continuity, Supplier-Risk, Hybrid, Plan Compiler, Constraint, Optimisation, Feasibility, Council Chair | parallel agents, CP-SAT, scheduling, route/ETA, GraphRAG, structured output, Hypothesis, version store, Jira/Linear adapters | Complete |
| Adversarial Digital-Twin Plan Tournament | 6/6 | Assumption Miner, Red-Team, Scenario Validator, Simulation Controller, Outcome Analyst, Judge, Explanation | structured scenarios, graph grounding, NumPy, Weather adapter, snapshotting, Celery/Redis, SimPy, React Flow/GSAP | Complete |
| Governed Execution, Watchdog and Decision Ledger | 6/6 | Policy, Approval, Execution, Transaction Monitor, Watchdog, Replanning, Audit, Outcome Learning | OPA, interrupts/Slack, MCP, SQL transactions, Zoho adapter, schedulers, GraphRAG, Hardhat/Solidity/OpenZeppelin | Complete |

Coverage count: **5/5 features, 29/29 named sub-features/planner blocks, 36/36 named agents, and every tool/API category stated in the five feature sections is covered.** “WeatherAPI,” “Google Calendar,” “n8n,” “Jira/Linear,” “GSAP,” and live enterprise communication/ERP APIs are explicitly covered but ranked as optional because they do not improve core correctness in the simulated five-day build.

## Final sufficiency verdict

All resources needed to implement the preferred five-day TwinCouncil path have been brought and inspected. No sub-feature is left with only a conceptual article: every core unit has official code, an API schema, a maintained repository, or a concrete runnable example. Claude will still need to write TwinCouncil-specific domain models, seeded fixtures, policies, scoring weights, and tests; no external documentation can supply those product decisions. The resources here are sufficient to build every feature without depending on a generic “AI agent” tutorial or a live production account.
