# TwinCouncil — Final Submission

**Team:** null pointers · **Live MVP:** https://twincouncil.vercel.app
**Code:** https://github.com/mayank-badalia/TwinCouncil

---

## 1. Problem Statement in Short

A supplier delays a critical component. Procurement now has hours to work out how much stock is
genuinely usable, which production orders break, when the line stops, whether the supplier is
telling the truth, which alternates are certified, and whether the spend needs sign-off.

The real challenge is not producing *a* recovery plan. A plan that looks correct today quietly
depends on assumptions — a promised date, an expedite slot, a stock figure. When one breaks, the
plan fails with no fallback and nobody notices until the line stops.

## 2. Understanding of the Problem Statement

We targeted the gap between a plan being **valid** and a plan being **survivable**.

- **The inputs disagree.** ERP says 800 units (26 hours stale); a warehouse cycle count says 390
  usable (40 minutes old). Believing the wrong one moves the stockout clock from 7.2 days to 2.67.
- **Suppliers hedge more than they lie.** "We should be able to dispatch most of the order soon"
  carries no quantity and no date. Reading that as a commitment counts units we have not got.
- **One recommendation hides the trade-off.** Cheapest, fastest and safest are different plans.

So the problem we solve is: **produce a recovery plan that is proven possible, tested against
failure, and monitored after execution so it repairs itself when an assumption breaks.**

## 3. Idea Summary

TwinCouncil convenes a council of specialised agents and makes competing plans compete. Four
planners get deliberately *conflicting* objectives, so four genuinely different plans appear. A
Red-Team agent invents realistic disasters aimed at each plan's own assumptions, and every plan is
simulated against every disaster hundreds of times in a digital twin. A plan wins only if it
survives — a fragility penalty means the cheapest plan usually loses.

---

## 4. The 24 Agents and How They Work

**9 are AI agents** (LLM-driven). The other 15 are solvers, ML models, tool lookups and one human
gate. Governing rule: **LLMs decompose, extract, propose and explain — deterministic code decides.**

**Stage 1 · Truth & Impact — 5 agents.** *Sentinel* screens open POs and raises an incident only if
a delay actually threatens production. *Truth Engine* resolves conflicting records by source
precedence and freshness, and runs a **DeBERTa NLI model** to catch that the supplier's dispatch
claim contradicts the courier's "no pickup scan". *Dependency Graph* traverses Neo4j for the 3
production orders at risk. *Impact Clock* computes 64 hours to stoppage and a 710-unit shortfall,
separating spendable stock from protected reserve. **AI:** *Incident Commander* decides what to
investigate next.

**Stage 2 · Investigation — 5 agents.** *Investigation Planner* scores each open question by
value-of-information ÷ cost and visibly declines low-value checks (it used 7 of 25 permitted tool
calls). **AI:** *Evidence Agent* extracts firm commitments from supplier email and returns `null`
rather than inventing a quantity; *Supplier Diplomat* confronts the supplier with the courier
record and a deadline. *Supplier Qualification* rules out uncertified and unreachable suppliers
using **real OSRM road distances**. *Quote Interpreter* normalises quotes (₹/100pcs and USD → ₹/unit)
and predicts delivery reliability with a gradient-boosted model.

**Stage 3 · Recovery Council — 5 agents.** **AI:** *Cost*, *Continuity*, *Supplier-Risk* and
*Hybrid* planners run concurrently on one frozen snapshot, each optimising a different objective.
*Feasibility Solver* then proves each plan with **OR-Tools CP-SAT** — stock, budget, minimum order
quantities, arrival timing — and applies 8 validation checks. A planner cannot talk past this.

**Stage 4 · Plan Tournament — 4 agents.** **AI:** *Assumption Miner* writes down every promise a
plan silently relies on; *Red-Team* invents disasters aimed at those promises, filtered by a
validator that rejects the far-fetched. *Digital Twin* (**SimPy**) runs every plan against every
disaster hundreds of times with identical conditions. *Judge* scores by a fixed formula and applies
the fragility penalty.

**Stage 5 · Execution — 5 agents.** *Policy Gate* checks 8 rules — some spends need a named role,
an uncertified supplier is refused outright. *Approval Brief* writes a one-minute brief and waits;
nothing is bought first. *Execution* commits transactionally and halts rather than continuing on
failure. *Watchdog* re-checks every assumption and re-opens the council on breach. *Audit Ledger*
seals each step into a hash-linked chain, anchored on-chain.

**Scoring is never an LLM's opinion:**
`0.35·Production + 0.20·Cost + 0.15·SupplierRisk + 0.10·Time + 0.10·Reliability + 0.10·Approval`,
less `0.30 × (1 − survival)`.

## 5. Workflow

```
Sentinel → Truth Engine → Dependency Graph → Impact Clock → Incident Commander
   → Investigation Planner → Evidence → Diplomat → Qualification → Quotes
   → 4 Planners (parallel) → Feasibility Solver (CP-SAT proof)
   → Assumption Miner → Red-Team → Digital Twin (500+ runs) → Judge
   → Policy Gate → Approval Brief → [HUMAN] → Execution → Watchdog → Audit Ledger
                                                              └─ breach → back to Planners
```

## 6. Tech Stack

| Layer | Technology | Why |
|---|---|---|
| Reasoning | **Cerebras** `gpt-oss-120b`, `gemma-4-31b` | Strict JSON schema — under loose mode the model invented a quantity of 1000 from "most of the order" |
| Contracts | **Pydantic v2**, `extra="forbid"` | A hallucinated field fails at the boundary, not downstream |
| Optimisation | **OR-Tools CP-SAT** | Returns OPTIMAL/INFEASIBLE — proof, not opinion |
| Simulation | **SimPy** + seeded NumPy | Time-ordered events; one seed reproduces the tournament |
| ML | **DeBERTa NLI**, HistGradientBoosting, IsolationForest | Contradiction, supplier reliability, demand anomaly |
| State | **PostgreSQL 16** | SERIALIZABLE isolation + append-only hash-chained ledger |
| Graph | **Neo4j 5** | Multi-hop blast radius; a projection of Postgres, not the truth |
| Events | **Redis 7** | Live stream, watch deadlines, sweep lock |
| Chain / Routing | **Hardhat**, **OSRM** | Receipt hashes outside our own DB; real road distances |
| App | **FastAPI** + WebSockets, **React 18 + TypeScript + Vite**, Celery, Argon2id + JWT | Live agent feed; role-gated approvals |

Deliberately **not** used: LangGraph (each stage boundary is already a persisted Pydantic contract)
and RAG (the questions are arithmetic — a solver answers those, not retrieval).

## 7. MVP — Built and Running

**Delivered:** 24 agents across 5 features · 25 database tables · one-page workflow canvas with live
per-node status · click any node for its logs and a downloadable report · role-gated approval ·
downloadable final verified verdict · deployed frontend.

**Demo (≈15 seconds end-to-end):** press *Run all* → 24 nodes light up in sequence, 4 planners
visibly in parallel → 4 certified plans → **500+ simulations** → the cheapest plan rejected on
fragility → approval gate → ledger verified intact with an on-chain receipt. Then a **breach**: an
assumption is broken, the watchdog catches it, the council re-opens.

**Not in v1:** live ERP/Gmail connectors (adapters exist, switched off); vector store provisioned
but unwired; backend runs on the dev machine behind a tunnel.

**Why it proves the idea:** the tournament produces a *measurable* survival rate per plan — the
cheap plan survives ~14% of tested futures, the redundancy-buying plan ~20%. It rejects the cheap
option for a reason it can show.

## 8. Impact and Feasibility

**Impact.** In the reference incident it protects **₹44.3 lakh** of production a 64-hour stockout
would have halted, compressing a multi-hour investigation into seconds while leaving the spending
decision with an accountable person.

**Feasibility.** Built and running on free tiers. Every figure comes from a tool call or a solver,
and every action is written to an append-only chain — which is what procurement needs before
trusting automation with money.

| Risk | Handling |
|---|---|
| LLM invents a quantity | Strict schema + `extra="forbid"`; a hedged message yields *no* number |
| Plan looks fine but is impossible | CP-SAT must prove FEASIBLE before certification |
| Agent exceeds its authority | Policy gate blocks, or routes to the correct human role |

**Honest limitation.** Supplier reliability history is generated, not observed. A model trained on
it learns a real signal, but it is seeded data and is labelled as such wherever a derived figure
appears.
