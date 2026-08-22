# TwinCouncil — Workflow

What happens, in what order, from a supplier's delay to a monitored recovery.
Every figure below is from a real run against the seeded environment.

---

## The loop in one line

> Know what is true → investigate what is uncertain → create competing recovery
> strategies → test which strategy survives → safely execute and keep watching.

---

## End to end

```mermaid
sequenceDiagram
    participant S as Sentinel
    participant T as Truth Engine
    participant I as Investigation
    participant C as Council
    participant R as Red-Team + Twin
    participant J as Judge
    participant P as Policy
    participant H as Human
    participant E as Execution
    participant W as Watchdog

    S->>T: delayed order detected
    T->>T: reconcile ERP vs warehouse, tracking vs supplier claim
    T->>I: verified incident, 50h to buffer breach
    I->>I: score questions by decision impact
    I->>C: quotes, partial offer, supplier position
    C->>C: 4 isolated planners; CP-SAT proves feasibility
    C->>R: 4 certified, genuinely different plans
    R->>R: mine assumptions, attack them, simulate
    R->>J: 684 runs across one frozen scenario set
    J->>P: winner by weighted score less fragility penalty
    P->>H: above threshold — approval brief
    H->>E: approved, with a recorded reason
    E->>W: 5/5 actions committed
    W->>W: 8 assumptions now monitored
    W-->>S: breach → scoped replan
```

---

## Stage by stage

### 1. Detection — Feature 1

The Sentinel scans components with a delayed inbound order. It does **not**
raise an incident for every delay: a healthy component with ten days of cover
returns *"no production is at risk — monitoring only"*.

For COMP-104 the picture is different, and the Truth Engine is what makes it
visible:

| Claim | Source | Age | Confidence | Verdict |
|---|---|---|---|---|
| 800 units usable | ERP | 26h | 0.31 | **stale** |
| 390 units usable | warehouse | 40min | 0.95 | **verified** |
| "shipment dispatched" | supplier email | 5h | 0.32 | **contradicted** |
| no carrier pickup | tracking | 2h | 0.89 | **verified** |

Believing the ERP would report 7.2 days of cover. The operative figure is 390,
and the real numbers follow:

```
raw coverage       = 390 / 114        = 3.41 days
safe coverage      = (390 − 150) / 114 = 2.10 days   ← the figure that matters
buffer breached in = 50.4 hours
must source        = 710 units
```

Consumption is 114/day rather than the configured 90 because an IsolationForest
found a genuine +28% demand spike in the 120-day history and the clock was
accelerated accordingly.

Severity is a rule score over six factors, not a model's opinion. Six reasons
produce **CRITICAL**, and the Incident Commander opens three parallel
investigation workstreams.

### 2. Investigation — Feature 2

A value-of-information loop, scored in Python:

```
value = P(answer surprises us) × (how much the plan would change) / cost
```

On a real run it scored four questions and asked three:

| Question | Value | Asked |
|---|---|---|
| Can SUP-21 release a partial shipment today? | 0.261 | yes |
| Which qualified suppliers can cover 710 units? | 0.164 | yes |
| What will SUP-21 commit to under challenge? | 0.150 | yes |
| Has PO-7712 moved since the last check? | 0.015 | **declined** |

The last was declined because the contradiction is already established —
re-asking spends budget and advances nothing.

The evidence-backed challenge is the signature move. Confronted with the
carrier record, SUP-21 **admits** the consignment was never collected and
revises to 567 units in 7 days. Confidence correctly *falls* from 80% to 73%:
the situation is worse than believed.

Quotes arrive in three native shapes and are normalised before comparison —
`INR 12,743 per 100 pcs` becomes `INR 127.43/unit` (not 12,743), `USD 1.52`
becomes `INR 132.85`. An unrecognised currency is **refused**, never guessed.

Seven of nine suppliers are rejected before any RFQ is sent, each with a
recorded reason — including the two cheapest, for missing IATF-16949.

### 3. The council — Feature 3

Four planners receive an identical frozen snapshot and cannot see each other's
work. Each chooses a strategy *shape*; CP-SAT computes the numbers.

| Planner | Cost | Concentration | Suppliers | Safety stock | Approval |
|---|---|---|---|---|---|
| hybrid | ₹64,200 | 53% | 2 | 145 units | plant_manager |
| cost | ₹91,800 | 100% | 1 | yes | plant_manager |
| supplier_risk | ₹1,09,450 | 42% | 3 | 0 | plant_manager |
| continuity | ₹1,88,800 | 44% | 3 | 0 | **procurement_manager** |

All four certified against eight deterministic checks. Continuity crosses the
₹1,50,000 threshold — the spec's Plan D behaviour, arising from its objective
rather than being scripted.

### 4. The tournament — Feature 4

29 assumptions mined, attacked, and simulated. **684 runs** in about 11 seconds.

| Plan | Base | Survival | Fragility | Final |
|---|---|---|---|---|
| **continuity** | 70.5 | **21%** | −23.7 | **46.9** |
| cost | 54.2 | 0% | −30.0 | 24.2 |
| hybrid | 47.5 | 12% | −26.3 | 21.1 |
| supplier_risk | 38.0 | 5% | −28.4 | 9.5 |

The fragility penalty is what decides it. Continuity is the most expensive plan
and wins anyway, because it bought redundancy: mean shortfall 53 units against
245–373 for the others.

Every survival rate is measured against the same frozen scenario set — if each
plan faced its own attacks the numbers would not be comparable.

### 5. Governance — Feature 5

The policy gate evaluates eight rules in order, prohibitions first:

| Verdict | Cause |
|---|---|
| **blocked** | uncertified supplier, or spend beyond the budget |
| **approval required** | above threshold, safety stock, ≥24h reschedule, fragile plan, unavoidable shutdown |
| **auto execute** | nothing fired |

A blocked plan is never presented for approval — nobody may authorise it.

The brief carries every field the specification lists, and reports honestly:
*"Only 21% of 171 tested futures survived… indicating high uncertainty."*

Approval is role-gated at SERIALIZABLE isolation. A plant_manager attempting a
procurement decision is refused by name and role. A second decision on a
settled brief is refused.

Execution then commits **5/5** actions idempotently. When something fails —
and it did during the build, when a plan tried to allocate 400 units against
390 on hand — the Transaction Monitor halts, skips dependents, and **reports
the irreversible purchase orders already committed rather than pretending to
roll them back**.

### 6. Watching and replanning — Feature 5

Eight assumptions become scheduled checks. A commitment is not breached until
it is *late*: an in-flight four-day order reading zero delivered on day one is
`holding`, not broken.

On breach the replan is scoped to the narrowest branch that can fix it:

| What broke | Reopens | Why |
|---|---|---|
| supplier delivery, tracking | investigation | need fresh quotes and a new supplier position |
| inventory | radar | impact and severity must be recalculated first |
| production schedule | council | evidence still holds; only plans need rebuilding |

Several assumptions breaking together is usually one event, so a sweep triggers
**one** replan per incident.

---

## What a judge does in the demo

1. **Control Room** → *Run Sentinel scan*. One CRITICAL incident opens; harmless
   delays are correctly ignored.
2. **Incident Workspace** → see 390 vs stale 800, both contradictions, the
   demand anomaly. Press *Run recovery pipeline*.
3. **Council Chamber** → four genuinely different certified plans.
4. **Simulation Replay** → the tournament, the fragility penalty, per-run twin
   event logs.
5. **Approval Console** → read the brief, approve. Execution commits.
6. **Audit Trail** → the hash-linked ledger and the on-chain receipt.
7. **Simulation Replay** → inject a disruption, run a watchdog sweep, watch it
   replan.

The live agent feed runs throughout, so every step above is visible as it
happens rather than only in its result.
