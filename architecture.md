# TwinCouncil — Architecture

How the systems fit together, and why each boundary is where it is.

---

## The one rule that shapes everything

**LLMs decompose, extract, propose and explain. Deterministic code decides.**

Every architectural choice below follows from it. Where a mistake would be
expensive and a correct answer is computable, the answer is computed. Where the
problem is genuinely open-ended — what to investigate, what strategy to try,
what could go wrong — a language model contributes, inside a contract that
bounds what it can say.

| Done by an LLM agent | Done by deterministic code |
|---|---|
| Decomposing an incident into investigation tasks | Stock coverage and the stockout clock |
| Extracting structured promises from supplier prose | Source precedence when records disagree |
| Choosing the *shape* of a recovery strategy | OR-Tools CP-SAT allocation and feasibility |
| Generating adversarial scenarios | SimPy simulation of every plan × scenario |
| Explaining why a plan won | The weighted score that picked it |
| Drafting the approval brief | The policy gate that demanded approval |

An agent has no field in which to write a quantity it invented. The contracts
are the enforcement mechanism, not the prompts.

---

## System diagram

```mermaid
flowchart TB
    subgraph UI["React + TypeScript console"]
        CR[Control Room] --- IW[Incident Workspace]
        IW --- CC[Council Chamber]
        CC --- SR[Simulation Replay]
        SR --- AC[Approval Console]
        AC --- AT[Audit Trail]
    end

    UI <-->|REST| API[FastAPI]
    UI <-->|WebSocket| HUB[Event relay]

    subgraph FEATURES["Feature engines"]
        F1[F1 Truth and Impact Radar]
        F2[F2 Investigation and Supplier Response]
        F3[F3 Recovery Strategy Council]
        F4[F4 Adversarial Plan Tournament]
        F5[F5 Governed Execution and Watchdog]
    end

    API --> F1 --> F2 --> F3 --> F4 --> F5
    F5 -.->|breached assumption| F1
    F5 -.->|new constraint| F3
    F4 -.->|missing evidence| F2

    subgraph ENGINES["Calculation authorities"]
        ORT[OR-Tools CP-SAT]
        SIM[SimPy digital twin]
        NLI[DeBERTa NLI]
        REL[Reliability scorer]
    end

    F3 --> ORT
    F4 --> SIM
    F1 --> NLI
    F2 --> REL

    subgraph TOOLS["Tool layer — the only path to data"]
        RT[Read tools]
        AT2[Action tools]
        SIMB[Supplier simulator]
        OSRM[OSRM routing]
    end

    FEATURES --> TOOLS

    subgraph DATA["Data plane"]
        PG[(PostgreSQL<br/>authoritative state + ledger)]
        NEO[(Neo4j<br/>relationships)]
        RED[(Redis<br/>events + deadlines)]
        CHR[(Chroma<br/>provisioned, not wired)]
        CHAIN[(Hardhat<br/>hash anchors)]
    end

    TOOLS --> PG
    F1 --> NEO
    F5 --> CHAIN
    FEATURES -.->|log_event| RED --> HUB
    LLMC[Cerebras] --- FEATURES
```

---

## Store ownership

Each store owns exactly one thing. Overlap is where data goes stale in one
place and correct in another.

| Store | Owns | Never used for |
|---|---|---|
| **PostgreSQL** | Authoritative operational state, incidents, plans, the hash-chained ledger | Relationship traversal |
| **Neo4j** | Supplier → component → PO → production relationships, certification filters | Being written to directly; it is always a projection rebuilt from PostgreSQL |
| **Redis** | The live event stream, watched-assumption deadlines, Celery brokerage | Anything that must survive a flush |
| **Chroma** | Nothing today — the container runs but no feature reads or writes it. Reserved for retrieval over unstructured documents (contracts, certificates, past incident write-ups) once those enter the system | Facts an agent may act on |
| **Hardhat chain** | Hashes of the incident snapshot, plan, approval and audit head | Any operational data at all |

The chain deliberately stores no state. Its only job is making the four hashes
checkable by someone who does not trust our database. PostgreSQL remains the
ledger, and the hash chain there is already tamper-evident on its own — the
anchor is a supporting demonstration on top.

---

## The tool layer

Every fact an agent may use enters through `app/sandbox/tools.py`, and every
action leaves through it. No agent holds a database session.

This is the structural form of the specification's first safeguard — *agents
may only use tool-returned values*. It also gives three properties for free:

- **Metering.** Each read is charged against the incident's tool budget, so the
  value-of-information loop can refuse a call whose expected value does not
  justify its cost.
- **Idempotency.** Every action takes a key unique in the database, so a retry
  returns the original result rather than placing a second order.
- **Auditability.** One choke point means every tool call is logged, timed and
  written to the ledger without each feature remembering to do it.

`TOOL_REGISTRY` maps names to callables, so the Execution Agent and the
Watchdog dispatch by name from a stored plan without importing any agent code.

---

## Contracts as the enforcement boundary

Every feature boundary is a strict Pydantic model with `extra="forbid"`.

That posture is deliberate, and it was validated during the build: probing the
models with loose JSON mode produced `quantity: 1000` for a supplier message
that only said *"most of the order"*. Under a strict schema the same message
returned `null`. A dropped field is how a hallucinated quantity becomes a real
purchase order, so unknown fields fail loudly instead.

Cross-field validators carry real business rules:

- `RecoveryPlan` rejects a declared cost below its own committed supplier lines
- `InventoryAllocation` rejects safety-stock use without written justification
- `Assumption` rejects a predicate with no observable measure
- `PlanScore` rejects a survival rate disagreeing with its own run counts

---

## Where the LLM sits

One provider (Cerebras), two models, one client. `app/llm/cerebras.py` is the
only path out.

- `gpt-oss-120b` — plan construction, adversarial scenarios, judging narrative
- `gemma-4-31b` — extraction, normalisation, short classification

Every call goes through `structured()`, which requires a Pydantic model and
enforces strict schema mode. Failures degrade rather than crash: a timeout,
rate limit or schema violation raises `LLMUnavailable`, and every caller has a
deterministic fallback. An incident must never hang because a model was slow.

---

## Concurrency and consistency

Three places need more than a default transaction:

- **Plan execution** runs at SERIALIZABLE isolation with retry on error 40001,
  so two workers cannot both execute the same plan.
- **The audit ledger** appends at SERIALIZABLE with `(incident_id, sequence)`
  unique, so two writers cannot fork the chain.
- **Approvals** are recorded at SERIALIZABLE, so two approvers racing on one
  brief cannot both succeed.

The four council planners run concurrently in a thread pool. Concurrency there
is not only for speed: it guarantees no planner can see another's output, which
is what keeps the four strategies genuinely independent.

---

## The replanning loop

What makes this a controller rather than a workflow.

```mermaid
flowchart LR
    EXEC[Plan executed] --> WATCH[Assumptions registered as watches]
    WATCH --> CHECK{Due check}
    CHECK -->|holding| WATCH
    CHECK -->|breached| SCOPE[Scope the replan]
    SCOPE -->|supply failed| F2[Reopen investigation]
    SCOPE -->|stock changed| F1[Reopen radar]
    SCOPE -->|demand changed| F3[Reopen council]
    F1 --> F3
    F2 --> F3
    F3 --> F4[Re-run tournament]
    F4 --> F5[Re-apply policy] --> EXEC
```

Scoping matters. A supplier failing to deliver does not invalidate the
inventory reading or the production schedule, so re-running everything would
spend time and tool budget the incident does not have. Several assumptions
breaking together is usually one underlying event, so a sweep triggers one
replan per incident, not one per breach.

---

## Live observability

Everything the system does passes through `log_event`, which fans out to three
sinks: the terminal, an append-only JSONL file per process start, and a Redis
stream. `app/realtime/stream.py` is the stream's only reader and relays it to
every connected browser.

Redis rather than an in-process list because the API and the Celery worker are
separate processes — a tournament running in a worker would otherwise be
invisible to the UI.
