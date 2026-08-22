# TwinCouncil — Tech Stack

Every tool actually used, why it was chosen, and what it replaced. Where the
build deviated from the resource map, the reason is stated.

---

## Language model

| | |
|---|---|
| **Provider** | Cerebras Cloud (`api.cerebras.ai`) |
| **Models** | `gpt-oss-120b` (heavy), `gemma-4-31b` (fast) |
| **Why** | User-specified. Confirmed against `/models` — these are the two this account actually serves. Both support strict JSON schema *and* tool calling, at ~500ms. |
| **How used** | One client, `structured()` only, strict schema enforced |

**Strict schema mode is mandatory, not preferred.** Probing during the build
showed `gpt-oss-120b` returning `quantity: 1000` for a supplier message that
said only *"most of the order"* under loose JSON mode, and correctly returning
`null` for the same message under strict schema. Loose mode is not offered.

Schema violations are transient rather than systematic — the same prompt
validated on one call and failed on the next — so the client feeds the
validation error back and retries rather than abandoning the call.

---

## Orchestration and contracts

| Layer | Choice | Why |
|---|---|---|
| Contracts | **Pydantic v2**, `extra="forbid"` | A hallucinated field fails at the boundary instead of being silently dropped |
| Agent composition | Python + `ThreadPoolExecutor` | See deviation 1 |
| API | **FastAPI** + WebSockets | Live agent events to the browser; the relay reads Redis so worker activity is visible too |

---

## Calculation authorities

These decide; the models only propose.

| Engine | Version | Role |
|---|---|---|
| **OR-Tools CP-SAT** | 9.15 | Supplier allocation, MOQ, budget, cumulative timing. Returns OPTIMAL / INFEASIBLE — proof, not opinion |
| **SimPy** | 4.1 | Discrete-event digital twin. Reproducible from `(plan, scenario, seed)`, with a readable event log |
| **NumPy** | 2.x | Seeded sampling for scenario magnitudes and reliability draws |

CP-SAT is integer-only, which forces every unit and scale factor to be named
explicitly. That is a feature: a silent unit mismatch here would produce a
confidently wrong plan.

---

## Machine learning

| Model | Purpose | Status |
|---|---|---|
| `cross-encoder/nli-deberta-v3-base` | Contradiction detection between claims | **In use.** Correctly flags the spec's worked example |
| IsolationForest (scikit-learn) | Demand anomaly | **In use.** Found the seeded +28% spike in real 120-day history |
| GradientBoosting | Supplier reliability | **Trained and rejected** — see below |

### The rejected model

The reliability classifier scored **76% holdout accuracy against a 78%
majority-class baseline**, and inverted the ranking where it mattered: SUP-63
(true on-time 0.90) predicted 0.57, while SUP-21 — the supplier currently
failing us (0.62) — predicted 0.71.

The resource map anticipated exactly this: *"with tiny data, a transparent
weighted reliability score ranks above fake ML."* The model is rejected at
training time by an explicit quality gate, and a transparent weighted score is
used instead — **Spearman +1.000** against true reliability, every factor
exposed. Every prediction carries `basis: "weighted_score"` so nothing presents
a rejected model's output as fact.

Structured evidence is also checked *before* the NLI model runs. "The shipment
dispatched" versus a carrier feed showing no pickup is a fact comparison, not a
linguistic judgement, and deciding it with a neural network when a boolean is
available would be strictly worse.

---

## Data plane

| Store | Version | Owns |
|---|---|---|
| **PostgreSQL** | 16 | Authoritative state, 25 tables, hash-chained ledger |
| **Neo4j** | 5 Community | Supplier/component/PO/production relationships |
| **Redis** | 7 | Event stream, deadline sorted-sets, Celery broker |
| **Chroma** | 1.0 | Semantic memory over past incidents |
| **Hardhat** | 2.22 | Local chain; hash anchors only |

Ports are shifted (Postgres 5433, Redis 6380, Chroma 8001) to avoid colliding
with anything already running on the machine.

---

## External services

| Service | Key required | Status |
|---|---|---|
| **OSRM** (public) | none | **In use.** Real road routes — Kolkata 1,783km / 21.3h to Pune |
| **Cerebras** | yes | In use |
| Gmail API | yes | Adapter built, **disabled**. The simulated inbox is the problem statement's required path |
| Twilio / Slack | yes | Not wired; ranked optional by the resource map |

OSRM does real work: a supplier claiming 1-day delivery from Kolkata is
rejected because the drive alone is 21.3 hours plus handling.

---

## Frontend

| | |
|---|---|
| **Stack** | React 18 + TypeScript + Vite 6 |
| **Bundle** | 181 kB (55 kB gzipped) |
| **Scope** | Deliberately basic per the brief — six screens that make the features usable and visible, nothing more |

---

## Runtime

- **Python 3.12** in `backend/.venv` (uv-managed)
- **Node 26** for the UI and the chain
- **Docker** via colima for the data plane

---

## Deviations from the resource map, and why

**1. Plain Python orchestration rather than LangGraph.**
The resource map ranks LangGraph first, and it is the right call for a system
whose control flow the model decides. TwinCouncil's flow is fixed and known —
radar, investigate, council, tournament, govern — with the model contributing
*inside* steps rather than choosing between them. A graph framework would have
added a layer without removing one. The properties LangGraph was wanted for are
present directly: checkpointing via versioned `IncidentState` in PostgreSQL,
parallel workers via `ThreadPoolExecutor`, and the approval interrupt as a
governance state machine that returns rather than blocking a thread for four
hours.

**2. Python policy rules rather than OPA/Rego.**
The map ranks OPA higher for a reusable product and Python higher for finishing
in five days. The rule table is held as *data* — a list of predicates with ids,
outcomes and required roles — so moving to Rego later is a translation, not a
rewrite. Meanwhile every decision names the exact rule that caused it.

**3. Python 3.12, not the system 3.14.**
OR-Tools and torch publish no 3.14 wheels.

**4. Local Docker Compose + cloudflared, not Vercel.**
Decided with the user. The stack needs persistent workers, three databases,
long-running simulations and a local chain — none of which run on Vercel's
serverless functions.

**5. A single `evidence_records` table with a `kind` discriminator.**
Every consumer wants the same query: all evidence for an incident, citable by
id. Four tables would have meant four joins for one question.

**6. Supplier capability modelled explicitly.**
Inferring capability from historical purchase orders hid every supplier
qualified to make a component but with no past order for it — exactly the
alternate a disruption most needs to find. Real catalogues declare capability,
so the schema does too.

---

## What is real and what is simulated

**Real:** the LLM, all four databases, the chain, OR-Tools, SimPy, the NLI
model, IsolationForest, OSRM routing, Argon2 password hashing, JWT sessions.

**Simulated:** the supply-chain operational environment — suppliers,
components, purchase orders, production schedules, carrier scans, the supplier
inbox. This is required by the problem statement, which calls for a simulated
sandbox, and is what lets the demo produce a vague reply, a contradictory reply
and a certification refusal on demand.

**Generated and labelled as such:** the 400 historical deliveries the
reliability model trains on. They are sampled from each supplier's declared
true on-time rate, so a model trained on them learns a real signal — but they
are seeded data, and every figure derived from them carries that label.
