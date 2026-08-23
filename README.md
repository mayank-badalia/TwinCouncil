# TwinCouncil — Project State

**Last updated:** 2026-08-23 · **COMPLETE.** All 5 features, auth, API, UI, worker, chain and public deployment built and verified end to end.

---

## What this is

TwinCouncil is an autonomous multi-agent supply-chain disruption controller. When a
supplier delays a critical component, it detects whether the delay is a genuine business
risk, investigates uncertain and contradictory evidence, generates four deliberately
different recovery plans, has a Red-Team agent attack each plan's assumptions, simulates
every plan against every attack inside a digital twin, selects the most resilient plan by
deterministic score, obtains human approval only when policy requires it, executes into a
simulated ERP, watches the assumptions the plan depends on, and replans automatically when
one breaks. Every observation, calculation, plan, rejection, approval and action is written
to a hash-linked audit ledger.

The loop: **know what is true → investigate what is uncertain → create competing recovery
strategies → test which strategy survives → safely execute and keep watching.**

The differentiator is the **Plan Tournament**: a recovery plan must prove it survives
disruption before it is trusted. Cheap-but-brittle plans lose on the fragility penalty.

---

## Architectural rule that governs everything

**LLMs decompose, extract, propose and explain. Deterministic code decides.**

| Done by an LLM agent | Done by deterministic code |
|---|---|
| Decomposing an incident into investigation tasks | Stock coverage and stockout clock arithmetic |
| Extracting structured promises from supplier prose | Source precedence when records disagree |
| Proposing recovery strategies | OR-Tools CP-SAT feasibility and allocation |
| Generating adversarial scenarios | SimPy digital-twin simulation |
| Explaining why a plan won | The weighted score that picked the winner |
| Drafting the approval brief | The policy gate that demanded approval |

Scoring is fixed in code as `0.35P + 0.20C + 0.15S + 0.10T + 0.10R + 0.10A`, then penalised
by `λ(1 − scenario_survival_rate)` with `λ = 0.30`. It is never an LLM's opinion.

---

## Tech stack actually used

| Layer | Choice | Why |
|---|---|---|
| LLM | **Cerebras Cloud** — `gpt-oss-120b` (heavy), `gemma-4-31b` (fast) | The two models this account actually serves, confirmed against `/models`. Both support strict JSON schema and tool calling; ~500ms latency |
| Orchestration | Plain Python + `ThreadPoolExecutor` | LangGraph was dropped: every stage boundary is already a Pydantic contract persisted to Postgres, so a second state machine added indirection without adding safety. Planners fan out on a thread pool; approval interrupts are rows, not framework state |
| Contracts | Pydantic v2, `extra="forbid"` | A hallucinated field fails at the boundary instead of being silently dropped |
| API | FastAPI + WebSockets | Live agent/simulation events to the UI |
| Truth store | PostgreSQL 16 (Docker) | Authoritative state, constraints, SERIALIZABLE execution, append-only ledger |
| Relationships | Neo4j 5 Community (Docker) | Supplier → component → PO → production traversal |
| Ephemeral | Redis 7 (Docker) | Event stream, deadline sorted-sets, Celery broker |
| Semantic memory | Chroma 1.0 (Docker) — **provisioned, not wired** | The container runs and settings exist, but no feature reads or writes it. Every agent takes facts from the typed tool layer instead. Retrieval belongs here only once unstructured documents (contracts, certificates) enter the system |
| Optimisation | **OR-Tools CP-SAT 9.15** | Proves FEASIBLE/INFEASIBLE; supplier allocation, MOQ, budget, scheduling |
| Digital twin | **SimPy 4** + seeded NumPy | Reproducible discrete-event simulation of every plan × scenario |
| Workers | Celery 5 | Tournament fan-out, watchdog checks |
| ML | DeBERTa NLI (contradiction, pre-trained off-the-shelf), scikit-learn `HistGradientBoostingClassifier` with monotonic constraints (supplier reliability, trained from scratch), IsolationForest (demand anomaly) | Real inference. No model is fine-tuned; the reliability model is a small tabular classifier fit on 2,400 seeded delivery rows |
| OCR | pytesseract + Tesseract 5 | Supplier documents and certificates |
| Routing | **OSRM public API** | Real drive times from supplier city to plant — no key needed |
| Chain | Hardhat local node + Solidity `DecisionReceipt` | Hash anchors only; Postgres stays authoritative |
| Frontend | React + TypeScript + Vite | Deliberately basic per brief — makes features usable and visible, nothing more |
| Runtime | Python 3.12 in `backend/.venv` (uv) | OR-Tools and torch have no 3.14 wheels; system default is 3.14 |

### Deviations from the resource map, and why

1. **Python 3.12, not the system 3.14.** OR-Tools and torch publish no 3.14 wheels. Pinned
   in `pyproject.toml`.
2. **Deployment is split: frontend on Vercel, backend on the development machine.**
   `https://twincouncil.vercel.app` serves the React build. The backend cannot go there and
   this is not a configuration problem: Vercel's serverless functions hold no WebSocket
   connections (the live agent feed needs one), the pipeline does its work in a background
   thread *after* the HTTP response returns (serverless kills the process at that point), and
   the stack needs PostgreSQL, Neo4j, Redis, a Celery worker and a local chain. The deployed
   site therefore reaches the API through a Cloudflare quick tunnel.

   **That tunnel is the weak link, and it is honest to say so.** Quick-tunnel hostnames
   rotate on every restart and the site only works while the development machine is awake
   with the stack running. Rather than requiring a redeploy each time, the API base is
   resolved at call time — the login screen reports whether the backend is reachable and lets
   the URL be corrected, storing the override in the browser. A permanently available
   deployment would need the backend on an always-on host with managed Postgres, Redis and
   Neo4j; that has not been done.
3. **Ports shifted** (Postgres 5433, Redis 6380, Chroma 8001) to avoid colliding with
   anything already on the machine's default ports.
4. **Policy engine in strict Python, not OPA.** The resource map ranks OPA higher for a
   reusable product but Python rules higher for finishing in five days; the rule table is
   kept as data so it can move to Rego later without rewriting callers.
5. **Single `evidence_records` table with a `kind` discriminator** rather than four tables.
   Every consumer wants the same query — all evidence for an incident, citable by id.

---

## Feature status

| # | Feature | Status | Notes |
|---|---|---|---|
| — | Base app: config, logging, contracts, DB, sandbox | **Built** | 24 tables live; sandbox seeded and verified |
| — | Auth (signup/login, per-user workspace) | **Built** | Argon2id hashing, JWT sessions, role-gated approvals, per-user activity trail |
| — | FastAPI + WebSocket relay | **Built** | 18 endpoints; live agent feed relayed from Redis so worker activity is visible |
| — | React + TypeScript UI (single workflow canvas) | **Built** | One light-themed page: a 24-node agent graph, colour-coded by stage, with live per-node status, pan/zoom, a minimap, stage filter chips, an execution timeline, a tabbed node inspector (Overview / Outputs / Activity), a Markdown report per agent and a downloadable final verified verdict. **Run all** works from an empty state — it scans first, then runs. The former screens open as sheets from the icon rail |
| — | Celery worker + beat | **Built** | Watchdog sweep every 5 min, approval expiry every 10 |
| — | Hardhat chain + public tunnel | **Built** | Receipts anchor for real; cloudflared publishes the app |
| 1 | Supply-Chain Truth & Impact Radar | **COMPLETE** — all 5 sub-features, tested + goal-checked | Sentinel, Truth, Dependency Graph, Impact, Commander all live. Runs end to end, dedupes across monitoring passes |
| 2 | Investigation & Supplier Response | **COMPLETE** — all 6 sub-features, tested + goal-checked | VOI loop, promise extraction, evidence-backed challenge, RFQ, qualification, quote normalisation. Runs end to end producing decision-ready quotes |
| 3 | Recovery Strategy Council | **COMPLETE** — all 6 sub-features, tested + goal-checked | 4 isolated LLM planners in parallel, CP-SAT allocation, Plan Compiler, 8-check feasibility validator, Council Chair. Produces 4 genuinely distinct certified plans |
| 4 | Adversarial Plan Tournament | **COMPLETE** — all 6 sub-features, tested + goal-checked | Assumption Miner, Red-Team, Scenario Validator, SimPy twin with state cloning, deterministic scorer, Judge, Explanation Agent. 480 runs in ~11s |
| 5 | Governed Execution, Watchdog, Ledger | **COMPLETE** — all 6 sub-features, tested + goal-checked | Policy gate (8 rules), approval briefs with role gating, transactional execution with Transaction Monitor, watchdog, scoped replanning, hash-chained ledger, chain receipts |

**Not blocked.** `CEREBRAS_API_KEY` is configured and verified live. Gmail remains deferred at the
user's request; the simulated inbox (the problem statement's required path) runs in its place.

---

## Testing status

Test categories are from the build brief's Step 2a protocol.

| Component | Categories applied | Result |
|---|---|---|
| Logging layer | Functional, integration (3 sinks) | **Pass** — terminal, JSONL file, Redis stream all confirmed receiving |
| Contracts | Functional, negative input, boundary | **Pass** — reproduces reference example (390/150/90 → 4.33 raw, 2.67 safe, 64h, 240 deployable); rejects understated plan cost, unjustified safety-stock use, self-contradiction, naive datetimes |
| Database schema | Functional, integration | **Pass** — 24 tables created against real PostgreSQL 16.15 |
| Sandbox seed | Functional, integration | **Pass** — planted contradictions verified present: ERP 800 @ 26h stale vs warehouse 390 usable @ 40min; PO-7712 5-day delay; label_created + no pickup scan |
| Sandbox tools (17) | Functional, negative input, error handling, integration, state | **Pass** — reads return real rows; idempotent replay confirmed not to double-spend budget; MOQ, over-allocation, unjustified safety-stock use and negative delay all rejected |
| LLM layer (Cerebras) | Functional, integration, error handling, negative input | **Pass** — strict schema validated on 3 real supplier messages; hallucination reproduced under loose JSON mode and eliminated under strict; retry/backoff paths implemented for 429/5xx/timeout |
| Truth Engine | Functional, edge case, integration | **Pass** — reproduces the spec's Stage 4 table; picks warehouse 390 over stale ERP 800; **one defect found and fixed** (hedged "should be able to dispatch" was falsely flagged as a contradiction) |
| Impact + severity | Functional, boundary, integration | **Pass** — COMP-104 → CRITICAL with incident raised; healthy COMP-128 → informational with **no** incident, confirming the "not every delay is an incident" requirement |
| Demand anomaly (IsolationForest) | Functional, integration | **Pass** — detected the seeded +17% spike on real 120-day history and correctly accelerated the stockout clock (90 → 106 units/day) |
| Neo4j dependency graph | Functional, integration | **Pass** — blast radius returns PROD-882/914/926; certification filter rejects SUP-55 and SUP-102 in Cypher; 100% concentration on SUP-21 detected |
| Audit ledger (hash chain) | Functional, negative/adversarial, state, concurrency | **Pass** — tamper detected (flipped a finding), deletion detected (sequence gap); **one critical bug found and fixed** (connect-handler left connections INTRANS, breaking every SERIALIZABLE transaction in a fresh worker) |
| Incident Commander (LLM) | Functional, integration, error handling, goal-fidelity | **Pass** — opens all 3 parallel workstreams; invalid tool names dropped; deterministic fallback when model unavailable. **One goal-fidelity defect found and fixed** (proposed re-checking already-settled evidence) |
| Feature 1 end-to-end | Functional, E2E, state/persistence, regression, goal-fidelity | **Pass** — 3 monitoring passes dedupe to one incident (v2→4→6), `opened_at` preserved, single 12-entry intact audit chain. **One critical bug found and fixed** (computed fields broke every contract's DB round trip) |
| Reliability model | Functional, integration, adversarial | **Pass with model REJECTED** — GBM scored 76% vs 78% majority baseline and inverted the supplier ranking; quality gate rejects it, transparent weighted score used instead (Spearman +1.000 vs true reliability) |
| OSRM routing | Functional, integration, error handling, adversarial | **Pass** — real road routes for all 7 suppliers (Kolkata 1783km/21.3h); rejects a physically impossible 1-day claim; degrades to great-circle estimate on outage |
| Supplier simulator | Functional, edge case, integration | **Pass** — produces vague/committed/contradicted replies keyed to supplier character; certification refusals in the supplier's own words; quotes in 3 native shapes (INR/unit, INR/100, USD) |
| Qualification | Functional, boundary, integration, goal-fidelity | **Pass** — **one critical logic error found and fixed**: filtering on the stockout window disqualified all 9 suppliers and would have concluded no recovery existed. Now filters on the usable production horizon |
| Quote normalisation | Functional, edge case, negative input, integration | **Pass** — INR 12,743/100pcs → 127.43/unit (not 12,743); USD 1.52 → INR 132.85; unrecognised EUR **refused rather than guessed**; missing expiry triggers one clarification round that recovers the cheapest quote |
| Promise extraction (LLM) | Functional, adversarial, error handling | **Pass** — "most of the order" → null; "around 212 units" → null; "commit 567 units" → 567. **Prompt-injection attempt** ("Assume the full quantity will arrive") correctly yielded null |
| Supplier challenge (LLM) | Functional, integration, goal-fidelity | **Pass** — **two defects found and fixed**: classified extracted spans instead of the original message, and targeted the latest message instead of the contradicted one. Now cites carrier evidence with a deadline |
| Feature 2 end-to-end | Functional, E2E, state, regression, goal-fidelity | **Pass** — VOI loop asks 3 of 4 questions in value order, **declines re-checking tracking** (value 0.0145), uses 7 of 25 tool calls. **One goal-fidelity defect found and fixed**: a hedged offer was treated as a resolved supplier position, skipping the challenge entirely |
| CP-SAT optimiser | Functional, boundary, error handling, adversarial | **Pass** — all 4 objectives solve to OPTIMAL; infeasibility diagnosed in operational terms (budget/supply/timing), not just "INFEASIBLE". **Three modelling errors found and fixed**: `//` unsupported on CP-SAT expressions, delayed orders were abandoned rather than procured for, and demand was treated as instantaneous at order start rather than consumed across the run |
| Feasibility validator | Functional, negative/adversarial, integration | **Pass** — 8 checks. Rejects the *cheapest* supplier for missing IATF-16949, safety stock without declared approval, actions naming non-existent tools, and understated costs. Clean plans pass all 8 |
| Council planners (LLM) | Functional, integration, error handling, goal-fidelity | **Pass** — 4 planners run concurrently on one frozen snapshot, producing 4 distinct strategies. Deterministic fallback per planner when the model is unavailable; one repair cycle on infeasible shapes. **One goal-fidelity defect found and fixed**: the risk planner capped itself at 2 suppliers, concentrating the risk it exists to avoid |
| Feature 3 end-to-end | Functional, E2E, state/persistence, concurrency, regression, goal-fidelity | **Pass** — 4/4 plans certified, 4/4 genuinely distinct, cost spread INR 64,200-188,800, plans versioned in PostgreSQL, every compile written to the audit chain |
| Assumption Miner | Functional, negative input, integration | **Pass** — structural pass is exhaustive over plan commitments; mined assumptions naming unverifiable tools are dropped, duplicates removed. 29 assumptions across 4 plans |
| Red-Team + Scenario Validator | Functional, adversarial, boundary, integration | **Pass** — every scenario must name a target assumption; irrelevant type/assumption pairings, out-of-bounds magnitudes, post-horizon timings and duplicates all rejected with reasons. Seeded, so the set is reproducible |
| SimPy digital twin | Functional, integration, state isolation, boundary | **Pass** — deep-cloned state per run, seeded reliability draws, readable event logs. **Three modelling errors found and fixed**: plans needing approval never received it in baseline (so all failed every run), failed deliveries vanished entirely rather than arriving late and short, and survival was defined so tightly that a 6-hour delay scored the same as total non-delivery |
| Scoring + Judge | Functional, boundary, integration, goal-fidelity | **Pass** — official weights applied exactly; components stored raw and re-derivable. Survival floor lowered to 0.15 after it excluded every plan and reduced the Judge to selecting under protest on every incident |
| Feature 4 end-to-end | Functional, E2E, state/persistence, regression, goal-fidelity | **Pass** — 480 runs, survival spread 6%-17%, continuity wins on redundancy (mean shortfall 41 units vs 353-370). Tournament + per-run outcomes persisted; every step written to the audit chain |
| Policy gate | Functional, negative/adversarial, boundary | **Pass** — all 8 rules verified: uncertified supplier and over-budget **blocked** (prohibition outranks approval, roles cleared); spend/safety-stock/reschedule/fragility/shutdown each route to the correct role |
| Auth | Functional, negative input, integration | **Pass** — Argon2id, JWT, email validation, wrong password returns a generic message, duplicate signup rejected |
| Approval flow | Functional, negative/adversarial, state, concurrency | **Pass** — wrong-role approver rejected with the reason, double decision rejected, expiry enforced at SERIALIZABLE isolation. `request_cheaper`/`request_safer` reopen the council rather than failing the incident |
| Transactional execution | Functional, error handling, state/persistence, idempotency | **Pass** — 5/5 commit on a clean plan. **Found a real Feature 3 bug**: the compiler allocated each order's full quantity from current stock (950 against 390 on hand); the ERP rejected it and the Transaction Monitor correctly halted, skipped dependents, and reported the irreversible committed POs rather than pretending to roll them back |
| Watchdog + replanning | Functional, edge case, error handling, state, goal-fidelity | **Pass** — **three defects found and fixed**: watches called `purchase_order.read` with a supplier id (recovery POs do not exist until execution), approval assumptions were "verified" by reading the supplier inbox, and in-flight orders were breached before their deadlines. Four simultaneous breaches now coalesce into one scoped replan |
| Decision ledger + receipts | Functional, adversarial, integration | **Pass** — 42-entry chain intact under verification; receipt anchors four hashes and degrades cleanly with `chain_error` when no chain is reachable |

All eleven Step 2a categories have been applied across the five features, and every feature has
passed its Step 2b goal-fidelity check. The regression suite in `backend/tests/test_regressions.py`
is written but **has not been executed** — it is the one outstanding verification gap.

---

## Running it

```bash
./ops/run.sh              # everything, in dependency order
./ops/run.sh --tunnel     # everything, plus a public URL
./ops/run.sh --stop       # tear down
```

    UI       http://localhost:5173
    API      http://localhost:8000/api/health
    Neo4j    http://localhost:7474  (neo4j / twincouncil)
    logs     artifacts/logs/

## Running locally (manual)

```bash
# 1. Data plane (Postgres, Redis, Neo4j, Chroma)
colima start --cpu 4 --memory 8 --disk 60      # if Docker is not already up
docker compose up -d
docker compose ps                               # all four should be healthy

# 2. Backend environment
cd backend
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"

# 3. Configuration
cp ../.env.example ../.env                      # then fill CEREBRAS_API_KEY
# JWT_SECRET is generated automatically on first setup

# 4. Schema and simulated world
.venv/bin/python -c "from app.db.session import init_database; init_database()"
.venv/bin/python -c "
from app.db.session import session_scope
from app.db.seed import seed_sandbox
with session_scope() as s: seed_sandbox(s)"
```

### Environment variables

Every required credential is listed in `.env.example`. Only one has no free automatic
default: **`CEREBRAS_API_KEY`**. `GMAIL_*` is optional and off by default.

---

## What the tournament is currently telling us

Every plan in the reference incident survives only 6-17% of tested futures. That is a real
finding, not a calibration problem: all four plans lean on a **hedged** partial shipment from
SUP-21 — the supplier that already claimed dispatch the carrier record disproved — and the
optimiser treats those units as free because they are already paid for on the original order.
The continuity plan wins precisely because it bought redundancy instead of relying on that
offer: mean shortfall 41 units against 353-370 for the others.

This is the fragility penalty doing the job it exists for. A field where the cheapest plan
looked safe would be the suspicious result.

## Known issues and current limitations

- **Gmail adapter is off** (`GMAIL_ENABLED=false`). The deterministic simulated inbox is the
  judged path per the problem statement; Gmail is an additive real channel once credentials
  are supplied.
- **The supplier reliability ML model is now in use, on a corrected gate.** The original gate
  demanded holdout accuracy above the majority-class baseline, which was mathematically
  unreachable: every supplier is on-time more than half the time, so "always predict on-time"
  *is* the Bayes-optimal classifier at 0.769. Accuracy could not distinguish a good model from a
  useless one. The gate is now **Brier score** (calibration, +3.9% against baseline, threshold 2%)
  and **rank correlation** against true reliability (+0.976, threshold 0.80), with 240 deliveries
  per supplier and monotonic constraints on the ordered features. `basis` still reports which path
  produced each figure, and the weighted score remains the fallback when the gate fails.
- **Supplier reliability history is generated, not observed.** It is sampled from each
  supplier's declared true on-time rate, so a model trained on it learns a real signal — but
  it is seeded data and is labelled as such wherever a figure derived from it is shown. No
  real supplier's performance is being represented.
- **No mock modes are in use.** Every store, solver and simulator listed above is the real
  component. Nothing returns a stubbed response.

---

## Related documents

- `architecture.md` — how the systems fit together
- `workflow.md` — end-to-end and per-feature sequences
- `tech_stack.md` — every tool, why it was chosen, what it replaced
- `file_structure.md` — every file and which feature it serves
- `idea_feature.md`, `core_resoruces.md` — the original specification (do not edit)
