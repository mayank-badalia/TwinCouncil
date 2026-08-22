# File Structure

Every meaningful file, what it is, and which feature it serves.

**Skeleton code note:** the build brief describes a `Features/` folder of
skeleton code. None was provided, and the user confirmed none would be. Every
file below was written from scratch against `idea_feature.md` and
`core_resoruces.md`. Where a *resource* from the resource map informed a file,
it is noted inline.

---

```
TwinCouncil/
├── idea_feature.md            Given spec: idea, workflow, 5 core features. Not edited.
├── core_resoruces.md          Given spec: sub-features, agents, ranked resources. Not edited.
│
├── CLAUDE.md                  Project state, stack, feature + testing status, how to run.
├── architecture.md            How the systems connect; store ownership; the one rule.
├── workflow.md                End-to-end and per-feature sequences, with real figures.
├── tech_stack.md              Every tool, why chosen, what it replaced, deviations.
├── file_structure.md          This file.
│
├── docker-compose.yml         Data plane: Postgres 5433, Redis 6380, Neo4j 7687, Chroma 8001.
│                              Health-gated so agents never start against a half-ready store.
├── .env / .env.example        Credentials. `.env` is git-ignored.
├── .gitignore
│
├── ops/
│   └── run.sh                 Brings everything up in dependency order.
│                              `--tunnel` publishes a public URL; `--stop` tears down.
│
├── backend/
│   ├── pyproject.toml         Python 3.12 pin + dependencies grouped by purpose.
│   ├── .venv/                 uv-managed virtualenv. Git-ignored.
│   │
│   └── app/
│       ├── main.py            FastAPI: auth, incidents, pipeline, council, tournament,
│       │                      approvals, watchdog, audit, disruption injection, WebSocket.
│       ├── config.py          Typed settings from .env; one source for every credential.
│       ├── logging_setup.py   The single choke point for all output — terminal + JSONL
│       │                      run log + Redis stream. Satisfies the "results in two
│       │                      places" rule.                              [shared]
│       │
│       ├── contracts/         Strict Pydantic contracts at every feature boundary.
│       │   ├── base.py        Envelope, enums, SOURCE_PRECEDENCE, canonical hashing.
│       │   │                  Drops computed fields on reload so contracts round-trip.
│       │   │                  [Resource: Pydantic models/validators, Rank 1]
│       │   ├── evidence.py    Observation, Claim, Contradiction, SupplierPromise. [F1, F2]
│       │   ├── incident.py    ProductionImpact (stockout clock), IncidentState.     [F1]
│       │   ├── sourcing.py    SupplierCandidate, RFQ, NormalizedQuote.              [F2]
│       │   ├── plan.py        RecoveryPlan and parts; FeasibilityCertificate.       [F3]
│       │   ├── tournament.py  Assumption, Scenario, SimulationOutcome, PlanScore.
│       │   │                  Holds SCORE_WEIGHTS and FRAGILITY_LAMBDA.             [F4]
│       │   └── governance.py  PolicyDecision, ApprovalBrief, ExecutionReport,
│       │                      WatchedAssumption, AuditEvent, DecisionReceipt.       [F5]
│       │
│       ├── db/
│       │   ├── models.py      25 tables. Sandbox (simulated ERP) + control plane,
│       │   │                  with check constraints enforcing invariants code must
│       │   │                  not be able to break.
│       │   │                  [Resource: PostgreSQL ddl-constraints, Rank 1]
│       │   ├── session.py     Engine, session_scope, serializable_scope with retry
│       │   │                  on error 40001. statement_timeout via connect_args —
│       │   │                  a connect-event handler left connections INTRANS and
│       │   │                  broke every SERIALIZABLE transaction.
│       │   │                  [Resource: SQLAlchemy session_transaction, Rank 1]
│       │   ├── seed.py        Builds the simulated supply chain: 10 suppliers with
│       │   │                  real Indian coordinates, 20 components, 20 POs, 5
│       │   │                  production orders, 60 capability rows, 400 historical
│       │   │                  deliveries, 120 days of consumption. Plants the
│       │   │                  stale-ERP, missing-pickup and vague-reply cases.
│       │   └── repo.py        Incident and evidence persistence; open-incident
│       │                      lookup so a monitoring loop dedupes.
│       │
│       ├── llm/
│       │   └── cerebras.py    The only path to a model. Strict JSON schema only,
│       │                      retry on rate limit / 5xx / timeout, and retry with
│       │                      the validation error fed back on a schema violation.
│       │                      [Resource: LangChain structured-output, Rank 1]
│       │
│       ├── sandbox/           The tool layer — every fact in, every action out.
│       │   ├── tools.py       10 read tools, 7 action tools, idempotency guard,
│       │   │                  TOOL_REGISTRY for dispatch by name.
│       │   ├── supplier_sim.py Deterministic supplier replies keyed to character:
│       │   │                  vague, committed, contradicted, certification refusal.
│       │   │                  Quotes in 3 native shapes so normalisation has work.
│       │   └── routing.py     Real OSRM road routes; lead-time feasibility check.
│       │                      [Resource: OSRM API, Rank 1]
│       │
│       ├── graph/
│       │   └── dependency_graph.py  Neo4j projection rebuilt from PostgreSQL.
│       │                      Bounded traversals only — agents never write Cypher.
│       │                      [Resource: Neo4j Python manual + transactions, Rank 1]
│       │
│       ├── ml/
│       │   ├── contradiction.py  DeBERTa NLI + the asserted/hedged/none classifier
│       │   │                  that stops a hedged intention being called a lie.
│       │   │                  [Resource: cross-encoder/nli-deberta-v3-base, Rank 1]
│       │   ├── reliability.py Supplier reliability. Trains a GBM, then REJECTS it
│       │   │                  when it fails to beat the majority-class baseline —
│       │   │                  which it does on this dataset. Falls back to a
│       │   │                  transparent weighted score.
│       │   └── demand.py      IsolationForest above 30 observations, rolling
│       │                      z-score below. [Resource: sklearn IsolationForest]
│       │
│       ├── auth/
│       │   └── accounts.py    Signup, login, JWT sessions, Argon2id, role-gated
│       │                      approvals, per-user activity trail.
│       │
│       ├── realtime/
│       │   └── stream.py      Redis stream → WebSocket relay. One reader serves
│       │                      all browsers; worker activity is visible too.
│       │
│       ├── worker/
│       │   └── tasks.py       Celery: watchdog sweep every 5 min, approval expiry
│       │                      every 10, plus the pipeline as a queued task.
│       │                      [Resource: Celery introduction + calling, Rank 1]
│       │
│       └── features/
│           ├── f1_radar/
│           │   ├── truth_engine.py  Source precedence x freshness; contradiction
│           │   │                  recording. Never discards the losing claim.
│           │   ├── impact.py      Stockout clock, severity rule score, response
│           │   │                  deadline, "is this even an incident" test.
│           │   ├── commander.py   LLM: routes and decomposes into investigation
│           │   │                  tasks; cannot re-judge severity or invent tools.
│           │   └── radar.py       Orchestrator; dedupes across monitoring passes.
│           │
│           ├── f2_investigation/
│           │   ├── evidence_agent.py  Promise extraction (refuses to infer a
│           │   │                  quantity) and the two challenge letters.
│           │   ├── sourcing.py    Qualification before contact, RFQ construction,
│           │   │                  quote normalisation, one clarification round.
│           │   └── investigator.py  The value-of-information loop.
│           │
│           ├── f3_council/
│           │   ├── optimiser.py   CP-SAT: allocation, MOQ, budget, cumulative
│           │   │                  timing, four objectives, infeasibility diagnosed
│           │   │                  in operational terms.
│           │   │                  [Resource: OR-Tools cp_solver, Rank 1]
│           │   ├── planners.py    The four isolated LLM planners; strategy shape
│           │   │                  only, never numbers. One repair cycle.
│           │   └── council.py     Plan Compiler, 8-check feasibility validator,
│           │                      Council Chair fan-out.
│           │
│           ├── f4_tournament/
│           │   ├── assumptions.py Structural + mined assumptions; unverifiable
│           │   │                  predicates dropped.
│           │   ├── redteam.py     Attack generation bounded by a relevance table
│           │   │                  and magnitude envelope; validator freezes one
│           │   │                  shared set.
│           │   ├── twin.py        SimPy digital twin, deep-cloned state per run,
│           │   │                  partial-failure model, readable event logs.
│           │   │                  [Resource: SimPy API + monitoring, Rank 1]
│           │   ├── scoring.py     Official weights, fragility penalty, Judge with
│           │   │                  the approval trade-off, Explanation Agent.
│           │   └── tournament.py  Orchestrator; persists runs for replay.
│           │
│           └── f5_governance/
│               ├── ledger.py      Append-only hash chain; verify detects both
│               │                  modification and deletion.
│               ├── policy.py      8 rules as data, prohibitions before approvals.
│               ├── approval.py    Decision brief; role-gated, expiry-checked,
│               │                  SERIALIZABLE decision recording.
│               ├── execution.py   Idempotent commands, Transaction Monitor halts
│               │                  dependents, reports irreversible commits.
│               ├── watchdog.py    Watches, deadline-aware breach detection,
│               │                  scoped replanning, coalesced per incident.
│               ├── receipts.py    Hardhat anchor of four hashes; degrades to
│               │                  off-chain with chain_error.
│               └── governor.py    Feature 5 orchestrator; stops at the approval
│                                  gate rather than blocking a worker on a human.
│
├── frontend/                  React 18 + TypeScript + Vite 6. Basic per the brief.
│   ├── package.json           vite.config.ts allows .trycloudflare.com hosts.
│   └── src/
│       ├── App.tsx            Shell: icon rail, header, stage chips, canvas,
│       │                      inspector, timeline. The older feature screens
│       │                      open as sheets from the rail rather than tabs.
│       ├── styles.css         Light design system. One colour per pipeline
│       │                      stage, reused by borders, chips and the minimap.
│       │                      The event feed stays a dark terminal — it is a log.
│       ├── lib/api.ts         Typed client + reconnecting WebSocket subscription.
│       ├── components/
│       │   ├── EventFeed.tsx     Live feed; follows the tail unless scrolled.
│       │   └── NodeInspector.tsx Right panel: Overview / Outputs / Activity,
│       │                         plus the per-agent Markdown report download.
│       └── pages/
│           ├── Workflow.tsx    The canvas. `usePipeline` merges stored state
│           │                   (what finished) with the live event stream (what
│           │                   is running) — neither alone is both correct and
│           │                   live. Also exports the execution timeline.
│           ├── Story.tsx       Seven-stage plain-English narrative.
│           └── …               Auth, ControlRoom, IncidentWorkspace,
│                               CouncilChamber, SimulationReplay,
│                               ApprovalConsole, AuditTrail.
│
├── chain/                     Hardhat 2.22 local node for decision receipts.
│   ├── hardhat.config.js      chainId 31337, instant mining.
│   ├── contracts/             (reserved — receipts currently anchor as calldata)
│   └── scripts/
│
└── artifacts/                 Evidence that the app works, kept for review.
    ├── logs/                  run-<timestamp>.jsonl per process start, plus
    │                          api.log, worker.log, vite.log, hardhat.log,
    │                          tunnel-*.log.
    ├── screenshots/           Browser captures from live testing.
    └── outputs/               Captured feature outputs per version.
```

---

## Files that carry a fix worth knowing about

| File | What it protects against |
|---|---|
| `contracts/base.py` | Computed fields breaking every contract's DB round trip |
| `db/session.py` | A connect handler leaving connections INTRANS, breaking SERIALIZABLE |
| `ml/reliability.py` | Shipping a model that inverted the supplier ranking |
| `ml/contradiction.py` | Accusing a supplier who only said "we should be able to" |
| `f2/sourcing.py` | Filtering on the stockout window and disqualifying every supplier |
| `f3/optimiser.py` | Treating demand as instantaneous, and abandoning delayed orders |
| `f3/council.py` | Allocating 950 units against 390 on hand |
| `f4/twin.py` | Plans needing approval failing every baseline run |
| `f5/watchdog.py` | Breaching an order before its deadline; one replan per breach |
