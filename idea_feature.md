# TwinCouncil

### Autonomous Multi-Agent Supply-Chain Disruption Controller with Adversarial Plan Testing

## 1. One-line idea

**TwinCouncil detects supply-chain disruptions, investigates uncertain information, generates multiple competing recovery plans, stress-tests every plan inside a digital twin, executes the most resilient permitted plan, and continuously replans until production is safe.**

It is not:

- A chatbot
- A delay-alert dashboard
- A supplier-email summarizer
- A fixed n8n workflow
- A system that always selects the cheapest supplier

It is an autonomous operations controller built directly around the official problem statement.

---

# 2. Actual problem

When a supplier delays a critical component, procurement teams must quickly answer several connected questions:

- How much usable inventory actually exists?
- Which production orders are affected?
- When will the line stop?
- Is the supplier telling the truth?
- Can the shipment be expedited?
- Is partial delivery possible?
- Are alternate suppliers certified?
- Should the order be split?
- Can lower-priority production be postponed?
- Is emergency purchasing within budget?
- Does the plan require human approval?
- What happens if the selected supplier also fails?

Existing systems generally show the disruption or recommend one recovery option. The selected plan may work under current assumptions but collapse when the environment changes.

For example:

1. A supplier promises delivery in four days.
2. The company decides to wait.
3. Expedited transportation becomes unavailable.
4. Usable inventory is corrected downward.
5. Production stops because the original recovery decision had no fallback.

The core problem is therefore:

> Companies do not only need a valid recovery plan. They need a recovery plan that remains effective under uncertainty and can automatically adapt when assumptions fail.

---

# 3. The solution

TwinCouncil creates a temporary “council” of specialised AI agents whenever a disruption occurs.

Different planning agents are deliberately given different objectives:

- Cost Planner minimises emergency spending.
- Continuity Planner prevents production shutdown.
- Supplier-Risk Planner avoids unreliable suppliers.
- Hybrid Planner uses split orders, partial deliveries and production rescheduling.

These agents do not immediately act. Their plans enter a **Plan Tournament**.

A Red-Team Agent generates realistic future failures and attacks every plan:

- Supplier withdraws its quote
- Tracking contradicts dispatch
- Inventory is lower than reported
- Demand suddenly increases
- Expedited shipping disappears
- A supplier fails certification
- A production order becomes high priority
- A supplier can only provide partial quantity

A Digital-Twin Simulator executes every proposed plan against these possible futures. The Judge Agent then selects the plan that provides the best balance of:

- Production continuity
- Cost
- Supplier reliability
- Quality
- Tool efficiency
- Recovery ability
- Approval exposure

The selected plan passes through a deterministic policy gate before execution.

---

# 4. Why it is different

The default solution to the PS would be:

> Detect delay → check inventory → request quotes → choose supplier → update ERP.

TwinCouncil instead performs:

> Detect delay → investigate evidence → construct competing plans → attack the plans → simulate their consequences → select the most resilient plan → obtain approval if required → execute → verify → replan.

The unique product is not simply “multiple agents.” Its unique product mechanism is:

## The Plan Tournament

Every important recovery decision must survive four stages:

1. **Construction:** Specialised agents create different plans.
2. **Validation:** Hard business rules reject invalid plans.
3. **Adversarial testing:** Red-Team Agent breaks their assumptions.
4. **Selection:** A deterministic scorer chooses the strongest survivor.

That makes the multi-agent system necessary rather than decorative.

---

# 5. Would a real user switch?

A real user would switch if:

- A production shutdown costs significantly more than the software.
- The company manages many critical components.
- Suppliers frequently provide unreliable delivery dates.
- Planners spend hours coordinating through email and spreadsheets.
- Emergency procurement decisions regularly require approvals.
- One disruption affects several products and production lines.

The user is not switching from Excel merely to receive a better dashboard. The user is switching because TwinCouncil performs the investigation and recovery loop that several employees currently coordinate manually.

It would not be valuable for a very small business with one supplier, simple inventory and low disruption costs.

---

# 6. Complete end-to-end workflow

## Stage 1: Monitoring

The Sentinel Agent repeatedly monitors:

- Current and usable inventory
- Safety stock
- Daily consumption
- Open purchase orders
- Expected delivery dates
- Tracking events
- Supplier messages
- Production schedules
- Production priorities
- Procurement budget
- Approval thresholds

It does not raise an incident for every delay. It calculates whether the delay can create a downstream production or delivery failure.

### Example

- Usable inventory: 390 units
- Daily consumption: 90 units
- Safety stock: 150 units
- Delayed PO quantity: 1,000 units
- Delay: 5–7 days
- High-priority production requirement: 700 units

Raw inventory coverage is:

[
390 \div 90 = 4.33\text{ days}
]

But stock available without consuming safety stock is:

[
(390-150) \div 90 = 2.67\text{ days}
]

Therefore, the shipment delay presents a serious production risk.

---

## Stage 2: Incident creation

The Orchestrator creates an incident state:

```json
{
  "incident_id": "INC-1042",
  "component_id": "COMP-104",
  "severity": "critical",
  "stockout_time_hours": 64,
  "affected_orders": ["PROD-882", "PROD-914"],
  "current_confidence": 0.68,
  "approval_threshold": 150000,
  "status": "investigating"
}
```

The incident contains:

- Confirmed facts
- Unverified claims
- Missing information
- Current risks
- Tool-call budget
- Decisions already made
- Actions awaiting approval
- Assumptions that must be monitored

---

## Stage 3: Dynamic task decomposition

The Incident Commander breaks the disruption into tasks based on its current state.

For example:

1. Confirm usable inventory.
2. Check tracking for the delayed PO.
3. Extract the supplier’s revised promise.
4. Calculate production impact.
5. Ask whether partial delivery is possible.
6. Find certified alternate suppliers.
7. Request urgent RFQs.
8. Calculate feasible production rescheduling.
9. Generate competing recovery plans.
10. Stress-test the plans.
11. Check approval requirements.
12. Execute the selected plan.
13. Monitor whether it remains valid.

The graph is dynamic. If tracking proves that the shipment is already moving, alternate sourcing may become unnecessary. If the supplier’s claim is disproved, sourcing becomes urgent.

---

## Stage 4: Investigation

The Evidence Agent verifies the situation using the minimum necessary tool calls.

It checks:

- ERP inventory timestamp
- Warehouse usable-stock report
- Original purchase order
- Supplier message
- Carrier tracking
- Supplier performance history
- Relevant quality documents

Every important input receives:

- Source
- Timestamp
- Confidence
- Contradiction status
- Operational impact

Example:

| Claim | Source | Confidence | Result |
| --------------------------- | ----------------- | ---- | ---------- |
| “Shipment dispatched”       | Supplier email    | 0.45 | Unverified |
| “No carrier pickup”         | Tracking tool     | 0.95 | Verified   |
| “390 units usable”          | Warehouse update  | 0.90 | Verified   |
| “Delivery in four days”     | Supplier estimate | 0.38 | High risk  |

If the supplier says “dispatched” but tracking shows “label created, no pickup,” the claim is marked contradictory.

---

## Stage 5: Supplier communication

The Supplier Diplomat Agent sends precise questions rather than a generic follow-up.

Example:

> Tracking for PO-7712 shows no carrier pickup. Confirm by 14:00 whether 400 units can be collected today as a partial shipment. Include pickup reference, available quantity and final expedited cost.

The agent may:

- Ask for a revised delivery date
- Request a partial shipment
- Request expedited transportation
- Challenge contradictory information
- Ask for quality certificates
- Place a deadline on the response

While waiting, the system continues alternate sourcing. It does not stop the complete workflow for one supplier reply.

---

## Stage 6: Alternate sourcing

The Sourcing Agent searches the simulated supplier catalog and requests RFQs only from plausible suppliers.

Before sending an RFQ, it filters candidates using:

- Required certification
- Minimum quality score
- Available quantity
- Maximum useful lead time
- Geographic feasibility
- Supplier reliability
- Minimum order quantity

It avoids wasting tool calls on suppliers that cannot satisfy a hard constraint.

A supplier response becomes a structured quote:

```json
{
  "supplier_id": "SUP-42",
  "quantity": 600,
  "unit_price": 136,
  "delivery_days": 4,
  "expedite_fee": 12000,
  "quality_score": 0.94,
  "reliability_score": 0.81,
  "quote_expiry_hours": 6
}
```

---

# 7. The Council Agents

The agents are separated by responsibility so that one LLM is not trusted to perform every calculation and action.

| Agent | Type | Responsibility |
| ----------------------- | -------------------- | ----------------------------------------------------- |
| Sentinel Agent          | ML + rules           | Monitors the environment and detects disruption       |
| Incident Commander      | LLM agent            | Decomposes the incident and coordinates investigation |
| Evidence Agent          | LLM + tools          | Verifies claims across ERP, tracking and messages     |
| Production Impact Agent | Deterministic        | Calculates stock coverage and affected production     |
| Supplier Diplomat       | LLM agent            | Communicates and negotiates with suppliers            |
| Sourcing Agent          | LLM + search         | Filters suppliers and requests RFQs                   |
| Cost Planner            | LLM + optimizer      | Builds the lowest-cost valid recovery                 |
| Continuity Planner      | LLM + optimizer      | Maximises probability of preventing shutdown          |
| Risk Planner            | LLM + ML             | Avoids unreliable or low-quality suppliers            |
| Hybrid Planner          | LLM + optimizer      | Creates split-order and rescheduling strategies       |
| Policy Validator        | Rules engine         | Rejects plans violating quality, budget or authority  |
| Red-Team Agent          | LLM agent            | Generates events that could break proposed plans      |
| Digital-Twin Simulator  | Simulation engine    | Executes plans against future disruptions             |
| Judge Agent             | Deterministic scorer | Scores and selects the strongest plan                 |
| Approval Agent          | LLM + rules          | Creates decision brief and waits for authorisation    |
| Execution Agent         | Tool-calling agent   | Updates ERP, confirms orders and sends messages       |
| Watchdog Agent          | Event-driven agent   | Verifies assumptions and triggers replanning          |
| Audit Agent             | Structured logging   | Maintains the complete decision trail                 |

Not every agent needs a separate LLM request. Several roles should be deterministic services. This keeps the architecture reliable and affordable.

---

# 8. Competing recovery plans

Suppose the council generates four plans.

## Plan A: Wait for the original supplier

- No additional procurement cost
- Consume existing inventory
- Delay low-priority production
- Depend completely on the original supplier

**Benefit:** Cheapest plan
**Weakness:** Very fragile if the supplier’s promise is wrong

## Plan B: Single emergency supplier

- Purchase the complete shortage from Supplier 42
- Use expedited shipping
- Preserve safety stock
- Continue both production orders

**Benefit:** Simple execution
**Weakness:** Creates another single-supplier dependency

## Plan C: Split order

- Purchase 300 units from Supplier 42
- Purchase 300 units from Supplier 37
- Use existing stock for immediate production
- Delay a lower-priority order by one day

**Benefit:** Lower dependency on one supplier
**Weakness:** More coordination and moderately higher cost

## Plan D: Production-first hybrid

- Use safety stock with documented justification
- Secure partial shipment from the original supplier
- Purchase the remaining shortage from an alternate supplier
- Reschedule the low-priority production order

**Benefit:** Fastest protection for critical production
**Weakness:** Uses safety stock and may require approval

---

# 9. Adversarial Red-Team testing

The Red-Team Agent studies the dependencies of each plan.

For Plan A, the critical assumptions might be:

- Original supplier sends the shipment
- Tracking updates within 12 hours
- Demand does not increase
- Inventory remains 390 units

The Red-Team Agent generates events such as:

```json
{
  "event": "supplier_delay_extended",
  "supplier_id": "SUP-21",
  "additional_delay_days": 3
}
```

Other possible events include:

- Inventory reduced by 20%
- Alternate supplier loses expedited shipping
- Quality certificate rejected
- Production demand increases by 15%
- Supplier quantity reduced
- Approval delayed by six hours
- Route becomes unavailable
- Production priority changes

The Red-Team Agent must create plausible events connected to actual plan dependencies. It cannot inject random irrelevant problems.

---

# 10. Digital-twin simulation

The simulator creates copies of the current operational state and tests every plan.

```mermaid
flowchart TD
    A["Verified incident state"] --> B["Four recovery plans"]
    B --> C["Policy validation"]
    C --> D["Red-Team scenarios"]
    D --> E["Digital-twin simulations"]
    E --> F["Deterministic scoring"]
    F --> G{"Approval required?"}
    G -->|No| H["Execute plan"]
    G -->|Yes| I["Human decision brief"]
    H --> J["Watch and replan"]
    I --> H
```

For each simulated future, it calculates:

- Hours of production stopped
- Production orders completed
- Additional procurement cost
- Safety-stock consumption
- Quality violations
- Delivery delay
- Supplier concentration
- Required approvals
- Recovery time
- Remaining operational risk

Example result:

| Plan | Production protected | Added cost | Scenario survival | Quality compliance | Approval |
| ----------------------------------------------------------------------------- | --- | -------- | --- | ---- | --- |
| A: Wait                                                                       | 61% | ₹0       | 42% | 100% | No  |
| B: Single supplier                                                            | 88% | ₹92,000  | 71% | 100% | No  |
| C: Split order                                                                | 97% | ₹108,000 | 92% | 100% | No  |
| D: Hybrid                                                                     | 99% | ₹162,000 | 95% | 100% | Yes |

Although Plan D survives slightly more scenarios, Plan C may be selected because it provides almost equal continuity without crossing the approval threshold.

---

# 11. Judge Agent

The Judge does not select a plan through an unstructured LLM opinion.

It uses the official scoring weights:

$$
\text{Base Score} =
0.35P +
0.20C +
0.15S +
0.10T +
0.10R +
0.10A
$$

Where:

- $P$ = Production continuity
- $C$ = Cost control
- $S$ = Supplier-risk handling
- $T$ = Tool efficiency
- $R$ = Recovery performance
- $A$ = Audit quality

TwinCouncil adds a fragility penalty:

$$
\text{Final Plan Score} =
\text{Base Score}
-
\lambda(1-\text{Scenario Survival Rate})
$$

This means an inexpensive but brittle plan cannot win merely because it has the lowest price.

The LLM explains the result, but deterministic code performs the scoring.

---

# 12. Policy and approval gate

Before execution, every selected plan must pass hard rules.

Examples:

```text
IF purchase cost > ₹150,000
THEN human approval is mandatory.

IF supplier certification does not match component requirement
THEN reject plan.

IF safety stock will be consumed
THEN require justification and plant-manager approval.

IF supplier reliability < 0.60
AND no secondary source exists
THEN escalate supplier risk.

IF production shutdown is unavoidable
THEN escalate to operations manager.
```

The Approval Agent prepares a concise brief:

- What happened
- Hours until stockout
- Production at risk
- Recommended recovery
- Additional cost
- Other options considered
- Why alternatives were rejected
- Consequence of no action
- Approval deadline

The agent does not purchase first and request permission afterward.

---

# 13. Execution

Once approved—or when approval is unnecessary—the Execution Agent can:

- Mark the original PO as delayed
- Send supplier confirmations
- Create alternate POs
- Reserve supplier quantities
- Attach RFQ records
- Update production-risk status
- Reschedule a low-priority production order
- Record safety-stock justification
- Save the final recovery plan
- Schedule verification checks

All actions occur inside the simulated hackathon environment.

---

# 14. Continuous Watchdog and replanning

Executing a plan is not the end of the incident.

The Watchdog Agent converts every critical assumption into a monitored condition.

Example:

```json
{
  "assumption": "SUP-42 confirms 300 units",
  "deadline": "2026-09-02T16:00:00Z",
  "verification_tool": "supplier_message",
  "failure_action": "reopen_plan_tournament"
}
```

If the supplier fails to confirm:

1. Watchdog marks the assumption invalid.
2. Current execution is paused if necessary.
3. The incident state is updated.
4. Invalid plans are removed.
5. Remaining planners generate revised plans.
6. The Red-Team and simulation process runs again.
7. ERP and audit records are updated.

This is the capability that converts the product from automation into an agentic controller.

---

# 15. Memory system

## Short-term memory

Stored per active incident:

- Current facts
- Open questions
- Tool outputs
- Candidate plans
- Rejected plans
- Pending supplier replies
- Current approval state
- Watched assumptions

Redis can hold fast-changing incident state.

## Long-term memory

Stored across disruptions:

- Supplier promise accuracy
- Actual versus promised delivery
- Quality failures
- Response time
- Quote history
- Successful recovery strategies
- Common inventory mismatches
- Approval preferences
- Production-rescheduling outcomes

PostgreSQL stores structured history. ChromaDB supports semantic retrieval, while Neo4j stores relationships.

## GraphRAG

The knowledge graph connects:

```text
Supplier → Component → Purchase Order → Production Order
Supplier → Promise → Tracking Evidence
Component → Alternate Supplier → Certification
Recovery Plan → Actions → Outcome
```

When a new incident occurs, the system retrieves similar past incidents and asks:

- Which supplier promises were previously inaccurate?
- Which recovery plans worked for this component?
- Which split-order combination succeeded?
- Which approval requests were rejected?

---

# 16. Machine learning and deep learning

ML should perform genuine prediction, not be added only for presentation.

## Supplier reliability model

Predicts the probability that a supplier will meet the current commitment.

Possible inputs:

- Historical on-time-delivery rate
- Current delay
- Response time
- Quantity requested
- Shipment distance
- Previous contradictions
- Expedited-shipping history
- Component category
- Current workload

A small XGBoost or LightGBM model can be trained on synthetic history.

## ETA prediction model

Predicts likely arrival time rather than trusting the quoted delivery date.

## Contradiction model

A pretrained natural-language inference model determines whether a new supplier message contradicts an earlier commitment.

Example:

- Earlier: “600 units will dispatch today.”
- New: “We expect packaging to finish tomorrow.”

The model flags a likely contradiction for Evidence Agent review.

## Demand anomaly model

Detects unexpected consumption increases that could accelerate stockout.

## Plan optimization

Use deterministic multi-objective optimisation for:

- Supplier allocation
- Order splitting
- Production prioritisation
- Budget limits
- Minimum order quantities
- Quality constraints

The LLM proposes strategies. The optimiser determines whether they are mathematically feasible.

---

# 17. Blockchain role

Blockchain should not store inventory or replace the ERP.

Create a small `DecisionReceipt` smart contract containing:

```json
{
  "incident_id": "INC-1042",
  "input_snapshot_hash": "0x...",
  "selected_plan_hash": "0x...",
  "approval_hash": "0x...",
  "audit_log_hash": "0x...",
  "timestamp": "..."
}
```

This proves:

- Which information existed when the decision was made
- Which recovery plan was selected
- Whether human approval was provided
- Whether the explanation was changed afterward

For the hackathon, use a local blockchain such as Hardhat or Ganache.

Blockchain contributes to trust and auditability, while PostgreSQL remains the working database.

---

# 18. Tier breakdown

## Tier 1 and Tier 2: approximately 45–48%

### Data and operations

- Google Sheets: simulated inventory, POs and production data
- Google Drive: supplier and certification documents
- Gmail API or email simulator: supplier communication
- WhatsApp/Twilio Messaging: urgent communication
- Google Maps/OpenRouteService: route feasibility
- OpenWeather/WeatherAPI: simulated transport-risk signal
- Google Calendar: approval and quote deadlines
- n8n: basic event ingestion and notifications
- WebSockets: live incident and simulation updates

### Supporting systems

- Neo4j: supply-chain dependency graph
- Redis: live incident state and background queues
- ChromaDB: long-term semantic memory
- Tesseract/Mindee: supplier-document extraction
- Slack: approval escalation
- PostgreSQL: operational records

## Tier 3: approximately 52–55%

- Multi-agent system
- LangGraph orchestration
- LangChain tools
- LLM planning
- Tool calling
- Structured outputs
- MCP-style tool contracts
- Short-term memory
- Long-term memory
- RAG and GraphRAG
- Knowledge graphs
- ETA prediction
- Reliability prediction
- Contradiction detection
- Multi-objective optimisation
- Adversarial scenario generation
- Digital-twin simulation
- Background workers
- Docker
- React Flow
- Blockchain audit receipts

---

# 19. Product interface

## 1. Control Room

Shows:

- Active disruptions
- Components at risk
- Time until stockout
- Production value at risk
- Current agent action
- Pending approvals

## 2. Incident Workspace

Shows:

- Confirmed facts
- Unverified claims
- Affected production
- Supplier messages
- Current investigation tasks
- Tool calls

## 3. Council Chamber

The signature screen.

Shows the competing plans side by side:

- Actions
- Cost
- Lead time
- Dependencies
- Approval requirements
- Scenario-survival rate
- Rejection reasons

## 4. Simulation Replay

Allows judges to inject:

- Inventory correction
- Supplier withdrawal
- Quality failure
- Demand spike
- Tracking contradiction

They can then watch TwinCouncil replan.

## 5. Approval Console

Shows a concise brief with:

- Approve
- Reject
- Request alternative

## 6. Audit Trail

Shows every:

- Observation
- Tool call
- Supplier message
- Calculation
- Plan
- Rejection
- Decision
- Approval
- ERP update
- Replanning event

---

# 20. Five-day build scope

## Day 1: Simulation and data

Build:

- PostgreSQL schema
- Inventory API
- Purchase-order API
- Supplier catalog
- Production schedule
- Tracking simulator
- Disruption-injection API
- Basic dashboard

## Day 2: Monitoring and investigation

Build:

- Sentinel Agent
- Incident state
- Production-impact calculations
- Supplier inbox simulator
- Evidence Agent
- Supplier communication
- RFQ tool

## Day 3: Council and planning

Build:

- Cost Planner
- Continuity Planner
- Risk Planner
- Hybrid Planner
- Supplier allocation optimiser
- Structured plan format
- Policy validation

## Day 4: Plan Tournament

Build:

- Red-Team Agent
- Five disruption-event types
- Digital-twin state cloning
- Plan simulation
- Deterministic Judge
- Approval workflow
- ERP execution

## Day 5: Replanning and presentation

Build:

- Watchdog Agent
- Audit viewer
- Blockchain decision receipts
- React Flow visualisation
- Hidden-event tests
- Final demonstration scenario
- UI and performance polish

---

# 21. What not to build in five days

Avoid spending time on:

- Real SAP or Oracle integration
- Real supplier emails
- Real payments
- Training a large deep-learning model
- Complex Three.js factory visualisation
- Dozens of component categories
- Voice calls unless everything else works
- A full marketplace
- A real transportation-management system

The quality of the autonomous loop matters more than the number of integrations.

---

# 22. Ideal demo scenario

1. Judge injects a five-day supplier delay.
2. Sentinel detects that production will stop.
3. Evidence Agent finds that usable stock is lower than ERP stock.
4. Supplier claims the shipment has dispatched.
5. Tracking shows only a label was created.
6. TwinCouncil requests partial delivery and alternate RFQs.
7. Four planning agents propose different plans.
8. Policy Validator rejects an uncertified supplier.
9. Red-Team Agent attacks the remaining plans.
10. Cheapest plan fails after expedited shipping is withdrawn.
11. Split-order plan survives most scenarios.
12. Judge selects the split-order plan.
13. Its cost crosses an approval threshold.
14. Approval Agent produces a decision brief.
15. Judge clicks Approve.
16. Execution Agent creates alternate POs and updates ERP.
17. A second supplier reduces its available quantity.
18. Watchdog detects the failed assumption.
19. TwinCouncil automatically replans.
20. Final audit trail explains the entire incident.

That demonstration covers nearly every official evaluation criterion in one story.

---

# 23. Business model and startup opportunity

## Initial customer

Target mid-sized manufacturers with:

- Multiple suppliers
- Expensive production downtime
- Spreadsheet-heavy procurement
- Existing ERP data but poor disruption automation

## Initial product wedge

Start as a **Disruption Decision Assurance Layer** that sits above the company’s existing ERP and supplier communication tools.

The customer does not replace its ERP. TwinCouncil handles operational exceptions the ERP cannot resolve autonomously.

## Revenue model

Possible pricing:

- Annual enterprise subscription
- Per plant
- Per active supplier
- Per resolved disruption
- Additional fee for ERP integrations

## Defensibility

The product improves through proprietary operational memory:

- Supplier promise accuracy
- Actual recovery results
- Company-specific approval rules
- Successful split-order strategies
- Component dependency graphs
- Plans that survived real disruptions
- Individual factory risk preferences

The long-term moat is not the LLM. It is the accumulated disruption-outcome graph.

---

# 24. Main risks and safeguards

| Risk | Safeguard |
| ------------------------------------ | -------------------------------------------------- |
| LLM invents inventory values         | Agents may only use tool-returned values           |
| LLM performs incorrect calculations  | Deterministic calculation service                  |
| Invalid supplier selected            | Hard certification and quality gate                |
| Expensive purchase made autonomously | Approval-policy engine                             |
| Supplier statement trusted blindly   | Evidence and tracking verification                 |
| Too many useless tool calls          | Tool budget and relevance check                    |
| Agents produce similar plans         | Different objectives and isolated planning prompts |
| Judge makes subjective decision      | Deterministic weighted scoring                     |
| Plan fails after execution           | Watchdog assumptions and automatic replanning      |
| Audit explanation changes later      | Blockchain decision receipt                        |

---

# 25. Final project description

> **TwinCouncil is an autonomous multi-agent supply-chain disruption controller designed to prevent production and delivery failures. It continuously monitors inventory, purchase orders, supplier communications and production schedules; investigates uncertain or contradictory information; requests alternate quotes; and creates multiple recovery strategies optimised for cost, continuity and supplier risk. A Red-Team Agent stress-tests every strategy inside a digital supply-chain twin before a deterministic Judge selects the most resilient valid plan. TwinCouncil obtains human approval only when required, executes permitted actions in a simulated ERP, verifies whether its assumptions remain true, and automatically replans when conditions change. Every observation, calculation, communication, approval and action is preserved in a verifiable audit trail.**

This is the version I would select for the hackathon because it satisfies the full problem statement while having one memorable innovation: **recovery plans must prove they can survive disruption before they are trusted.**

---

# Part II — Five Core Features

These are the five features that form the actual TwinCouncil product. They are not supporting features such as authentication, billing or dashboards. Together, they create the full autonomous disruption-control loop required by the problem statement.

| # | Core feature | Main responsibility |
| -------------------------------- | --------------------------------------------------------- | --------------------------------------------------------------------------------- |
| 1                                | **Supply-Chain Truth and Impact Radar**                   | Detect a genuine disruption and calculate its downstream impact                   |
| 2                                | **Autonomous Investigation and Supplier Response Engine** | Actively resolve uncertainty, communicate with suppliers and collect alternatives |
| 3                                | **Multi-Agent Recovery Strategy Council**                 | Generate multiple genuinely different, mathematically feasible recovery plans     |
| 4                                | **Adversarial Digital-Twin Plan Tournament**              | Attack and simulate plans before deciding which one to trust                      |
| 5                                | **Governed Execution, Watchdog and Decision Ledger**      | Approve, execute, verify, replan and preserve the complete audit trail            |

---

# Feature 1: Supply-Chain Truth and Impact Radar

## Core feature description

The Supply-Chain Truth and Impact Radar continuously monitors the simulated operational environment and determines whether an incoming event represents a genuine business disruption.

It does not simply show:

> PO-7712 is delayed.

It determines:

> PO-7712 is delayed by five days. Only 390 units are usable, 150 units are protected as safety stock, and high-priority production will become endangered within 64 hours. Inventory confidence is only 72% because the ERP record is older than the warehouse update.

The feature creates a single verified incident state that every other TwinCouncil feature uses.

## Why it is genuinely needed

Supply-chain teams often receive too many alerts. Many delays have no immediate business impact, while some apparently small delays can stop a high-value production line.

Companies need to know:

- Whether the alert is real
- Whether the source can be trusted
- Which production orders are affected
- How long they have to respond
- How much business value is at risk
- Which data must be verified before acting

Without this feature, TwinCouncil could waste money responding to harmless delays or make decisions using stale inventory.

## Major sub-features

### 1. Unified operational monitoring

Monitors:

- Inventory levels
- Usable inventory
- Safety stock
- Daily component consumption
- Purchase orders
- Expected delivery dates
- Tracking events
- Supplier messages
- Production schedules
- Production priority
- Budget and approval limits

### 2. Truth reconciliation

The Truth Engine separates information into:

- Verified facts
- Unverified supplier claims
- Contradictory claims
- Stale records
- Missing information
- Estimated values

Example:

| Information | Source | Confidence | Status |
| --------------------------------- | ---------------- | ---- | ------------ |
| 800 units available               | ERP              | 0.41 | Stale        |
| 390 units usable                  | Warehouse report | 0.91 | Verified     |
| Shipment dispatched               | Supplier email   | 0.48 | Contradicted |
| No carrier pickup                 | Tracking API     | 0.96 | Verified     |

### 3. Production dependency graph

The system maps:

```text
Delayed PO
    ↓
Component shortage
    ↓
Affected BOMs
    ↓
Production orders
    ↓
Customer delivery commitments
```

This prevents the system from treating each PO as an isolated record.

### 4. Stockout and consequence clock

The engine calculates:

- Raw stock coverage
- Coverage without consuming safety stock
- Time until production slowdown
- Time until complete shutdown
- Units of production at risk
- High-priority versus low-priority impact

For example:

[
\text{Safe Coverage} =
\frac{\text{Usable Stock}-\text{Safety Stock}}
{\text{Daily Consumption}}
]

### 5. Incident severity classification

Possible severity levels:

- Informational
- Low
- Medium
- High
- Critical

Severity is not selected by an LLM alone. It is calculated from production impact, time remaining, component criticality, data confidence and available alternatives.

## AI agents

| Agent | Responsibility |
| ----------------------- | ----------------------------------------------------------- |
| Sentinel Agent          | Watches all event streams and detects changes               |
| Truth Agent             | Compares conflicting records and assigns confidence         |
| Production Impact Agent | Calculates stock coverage and downstream consequences       |
| Dependency Graph Agent  | Maps components to production and supplier dependencies     |
| Incident Commander      | Decides whether to open an incident and what to investigate |

### Agent coordination

1. Sentinel detects an operational change.
2. Truth Agent checks whether the change is trustworthy.
3. Dependency Graph Agent identifies affected production.
4. Production Impact Agent calculates severity and time pressure.
5. Incident Commander creates the incident and sends it to Feature 2.

If the information is already sufficiently complete, the Incident Commander may send it directly to Feature 3.

## Workflow

```text
Operational event received
→ Normalise data
→ Compare with existing records
→ Detect stale or contradictory information
→ Build component-production dependency graph
→ Calculate stock coverage
→ Calculate production consequences
→ Assign incident severity
→ Create verified incident state
→ Trigger active investigation or recovery planning
```

## Output

```json
{
  "incident_id": "INC-1042",
  "component_id": "COMP-104",
  "severity": "critical",
  "hours_until_stockout": 64,
  "usable_stock": 390,
  "safe_deployable_stock": 240,
  "affected_production_orders": [
    "PROD-882",
    "PROD-914"
  ],
  "confirmed_facts": [],
  "unverified_claims": [],
  "missing_information": [],
  "overall_confidence": 0.72
}
```

## Technology stack

### Tier 1

- Google Sheets API: simulated inventory and PO data
- Gmail API or simulated Gmail: supplier delay messages
- Google Drive API: inventory and production documents
- WebSockets: live operational events
- n8n: scheduled monitoring triggers
- Google Calendar API: production and approval deadlines

### Tier 2

- Neo4j: supplier-component-production dependency graph
- Redis: current incident state and event cache
- PostgreSQL: structured operational records
- Tesseract/Mindee OCR: scanned inventory documents
- ChromaDB: historical disruption retrieval

### Tier 3

- LangGraph: monitoring and investigation state machine
- LLM structured extraction
- Knowledge graphs and GraphRAG
- Supplier-message contradiction model
- Demand anomaly detection
- Time-series forecasting
- Tool calling and MCP-style tools
- Background workers and Docker

## Connection with other features

- Sends verified incident state to **Feature 2** for investigation.
- Sends production impact and constraints to **Feature 3**.
- Receives new facts from **Feature 2**.
- Receives monitoring triggers from **Feature 5’s Watchdog**.

## Five-day version

Build monitoring for:

- 20 components
- 10 suppliers
- 20 purchase orders
- 5 production orders
- 5 event types
- Stale inventory and tracking contradictions

---

# Feature 2: Autonomous Investigation and Supplier Response Engine

## Core feature description

This feature actively investigates the disruption instead of waiting for a human planner.

It identifies the most important missing information, selects the right tools, contacts the original supplier, verifies claims and requests quotes from qualified alternatives.

It does not blindly call every available tool or send generic emails to every supplier.

Its purpose is to convert an uncertain incident into a set of verified, decision-ready options.

## Why it is genuinely needed

The longest part of supply-chain recovery is often not the final decision. It is collecting reliable information:

- Calling the original supplier
- Asking for a revised delivery date
- Requesting partial shipment
- Checking tracking
- Finding alternate suppliers
- Requesting quotations
- Checking certifications
- Waiting for responses
- Converting different quote formats into one comparison

Automating this investigation can save several critical hours.

## Major sub-features

### 1. Value-of-information investigation

The agent asks:

> Which missing fact is most likely to change the recovery decision?

For example, if a partial shipment from the original supplier could prevent shutdown, the system investigates that before requesting ten alternate RFQs.

Possible questions:

- Has the shipment physically moved?
- Can 300 units be collected today?
- Is expedited shipping still available?
- Is warehouse inventory accurate?
- Does the alternate supplier possess the required certification?

### 2. Supplier-promise extraction

The LLM converts a supplier message into structured commitments.

Supplier message:

> We should be able to dispatch most of the order soon.

Structured result:

```json
{
  "quantity": null,
  "dispatch_date": null,
  "delivery_date": null,
  "confidence": 0.28,
  "missing_fields": [
    "confirmed quantity",
    "pickup time",
    "delivery date",
    "tracking reference"
  ]
}
```

Because the message is vague, the system automatically requests exact information.

### 3. Evidence-backed supplier challenge

If a supplier claims that a shipment has been dispatched but tracking shows no pickup, the agent sends:

> Carrier tracking currently shows label creation without pickup. Confirm collected quantity, pickup timestamp and carrier reference by 14:00.

### 4. Intelligent RFQ generation

RFQs include:

- Required component
- Required quantity
- Minimum acceptable quantity
- Delivery deadline
- Required certifications
- Partial-shipment permission
- Quote expiry
- Expedited-shipping request

### 5. Qualified supplier filtering

Before sending an RFQ, candidates are filtered by:

- Certification
- Quality score
- Available quantity
- Lead time
- Reliability
- Minimum order quantity
- Geographic feasibility

### 6. Quote normalisation

Supplier replies may use different currencies, quantities, shipping terms and document formats. The feature converts them into one structure.

```json
{
  "supplier_id": "SUP-42",
  "available_quantity": 600,
  "unit_price": 136,
  "expedite_fee": 12000,
  "delivery_days": 4,
  "quality_score": 0.94,
  "reliability_probability": 0.81,
  "quote_expiry_hours": 6
}
```

## AI agents

| Agent | Responsibility |
| ---------------------------- | ----------------------------------------------------- |
| Investigation Planner        | Selects the most useful unanswered question           |
| Evidence Agent               | Uses tracking, ERP and documents to verify claims     |
| Supplier Diplomat            | Communicates with the original supplier               |
| RFQ Agent                    | Creates and sends alternate sourcing requests         |
| Supplier Qualification Agent | Rejects unqualified suppliers                         |
| Quote Interpreter            | Converts replies and documents into structured quotes |
| Tool-Efficiency Agent        | Prevents irrelevant or duplicate tool calls           |

### Agent coordination

The Investigation Planner coordinates the process.

- Evidence Agent verifies what can be checked without contacting anyone.
- Supplier Diplomat handles the original supplier.
- RFQ Agent works on alternatives in parallel.
- Qualification Agent filters candidates before and after RFQs.
- Quote Interpreter normalises the final responses.
- Tool-Efficiency Agent tracks tool cost and duplicate actions.

## Workflow

```text
Receive incident from Feature 1
→ List unknown facts
→ Rank unknowns by decision impact
→ Verify existing evidence
→ Contact original supplier
→ Ask for partial or expedited shipment
→ Filter alternate suppliers
→ Send targeted RFQs
→ Receive and interpret replies
→ Validate quality and certification
→ Calculate supplier reliability
→ Produce decision-ready evidence package
→ Send package to Feature 3
```

## Intelligent parallelism

Three activities can happen simultaneously:

```mermaid
flowchart TD
    A["Critical incident"] --> B["Verify original shipment"]
    A --> C["Request partial delivery"]
    A --> D["Search alternate suppliers"]
    B --> E["Evidence package"]
    C --> E
    D --> E
    E --> F["Recovery Strategy Council"]
```

The system does not wait for the original supplier before searching for alternatives when time is critical.

## Technology stack

### Tier 1

- Gmail API: supplier communication
- Twilio Messaging or WhatsApp Business API: urgent responses
- Twilio Voice: optional simulated supplier call
- Google Drive API: supplier documents
- Google Docs API: structured RFQs
- Google Maps/OpenRouteService: route feasibility
- WeatherAPI: transport-risk input
- n8n: message-received triggers

### Tier 2

- Mindee/Tesseract OCR: quotation and certificate extraction
- ChromaDB: historical supplier messages and contracts
- Neo4j: supplier-component-certification relationships
- Redis: reply deadlines and quote expiration
- Slack: internal escalation when a supplier response is missing

### Tier 3

- LangGraph investigation loop
- LangChain tools
- LLM structured outputs
- MCP-style supplier and RFQ tools
- RAG over supplier documents
- Natural-language inference for contradictions
- Supplier reliability ML model
- Semantic supplier matching
- Long-term supplier memory
- PostgreSQL and background workers

## Connection with other features

- Receives incident state from **Feature 1**.
- Updates Feature 1 when it discovers corrected inventory or tracking.
- Sends qualified quotes and verified evidence to **Feature 3**.
- Can be called again by **Feature 4** when simulations expose missing information.
- Supplier confirmations become monitored assumptions in **Feature 5**.

## Five-day version

Simulate:

- Four suppliers
- One original supplier
- Three alternate suppliers
- Email-style communication
- RFQ endpoint
- Tracking endpoint
- One certification rejection
- One vague response
- One contradictory response

---

# Feature 3: Multi-Agent Recovery Strategy Council

## Core feature description

The Recovery Strategy Council creates several fundamentally different recovery strategies rather than asking one LLM for one answer.

Each planner operates with a different objective and produces a complete executable plan.

The feature supports strategies such as:

- Wait for the original supplier
- Expedite the existing PO
- Buy from one alternate supplier
- Split the order across multiple suppliers
- Use a partial shipment
- Consume justified safety stock
- Reschedule lower-priority production
- Combine procurement and rescheduling
- Request human approval for a higher-cost plan

## Why it is genuinely needed

Supply-chain disruptions involve competing goals:

- The cheapest plan may be unreliable.
- The fastest plan may violate quality rules.
- The safest supplier may not have enough quantity.
- The best plan may require splitting the order.
- Protecting one production order may delay another.

One general LLM often converges on a single obvious answer. Multiple isolated planners produce genuinely different strategies that can be compared.

## The four planning agents

### 1. Cost Planner

Objective:

> Prevent unacceptable disruption at the lowest additional cost.

It prefers:

- Existing inventory
- Original supplier recovery
- Lower-cost qualified suppliers
- Minimal expedited shipping
- Rescheduling where cheaper than emergency buying

### 2. Continuity Planner

Objective:

> Maximise the probability that high-priority production continues.

It accepts higher cost when justified and prefers:

- Fast suppliers
- Split sourcing
- Partial shipments
- Backup quantities
- Early procurement action

### 3. Supplier-Risk Planner

Objective:

> Minimise dependence on unreliable or unverified suppliers.

It considers:

- Historical promise accuracy
- Quality score
- Tracking contradictions
- Supplier concentration
- Previous delivery failures
- Certification reliability

### 4. Hybrid Planner

Objective:

> Combine inventory allocation, production rescheduling, partial shipments and supplier orders.

This is the most creative planner. It may produce:

- 200 units from existing stock
- 300 units from Supplier A
- 200 units from Supplier B
- Two-day delay of a lower-priority product
- Safety-stock restoration after the original PO arrives

## Structured plan contract

Every planner must output the same structure:

```json
{
  "plan_id": "PLAN-C",
  "objective": "balanced_continuity",
  "actions": [],
  "supplier_orders": [],
  "production_changes": [],
  "inventory_allocations": [],
  "estimated_cost": 108000,
  "estimated_recovery_hours": 42,
  "required_approvals": [],
  "hard_dependencies": [],
  "watched_assumptions": [],
  "fallback_actions": [],
  "expected_production_saved": 0.97
}
```

Without structured plans, the Digital Twin cannot simulate them.

## Deterministic feasibility validator

Before any plan reaches Feature 4, code checks:

- Total allocated inventory does not exceed usable inventory.
- Supplier quantity does not exceed availability.
- Minimum order quantities are satisfied.
- Delivery date meets its intended purpose.
- Required certifications exist.
- Purchase cost is correctly calculated.
- Safety stock is not silently consumed.
- Production capacity is not double-booked.
- Every action uses a valid tool.
- Approval requirements are declared.

An LLM cannot bypass these rules.

## AI agents

| Agent | Responsibility |
| --------------------- | ---------------------------------------------------- |
| Council Chair         | Gives every planner the same verified incident state |
| Cost Planner          | Produces cost-minimising recovery                    |
| Continuity Planner    | Produces shutdown-prevention recovery                |
| Supplier-Risk Planner | Produces low-risk recovery                           |
| Hybrid Planner        | Produces split and rescheduling strategy             |
| Constraint Agent      | Converts business rules into hard constraints        |
| Optimisation Agent    | Calculates feasible allocation and schedule          |
| Feasibility Validator | Rejects impossible plans                             |
| Plan Compiler         | Converts valid plans into executable actions         |

### Agent coordination

The planners operate independently so that they do not copy one another.

After planning:

1. Constraint Agent checks company rules.
2. Optimisation Agent repairs mathematically feasible plans where possible.
3. Feasibility Validator rejects impossible plans.
4. Plan Compiler sends the surviving plans to Feature 4.

## Workflow

```text
Receive verified evidence and quotes
→ Create shared incident snapshot
→ Send identical snapshot to four isolated planners
→ Generate four recovery strategies
→ Convert plans into structured contracts
→ Run mathematical constraint checks
→ Repair minor feasibility problems
→ Reject invalid plans
→ Identify each plan’s assumptions
→ Send valid plans to the Plan Tournament
```

## Example plans

| Plan | Strategy | Added cost | Main dependency |
| ------------------------------------- | ------------------------------ | -------- | ----------------------------------------- |
| A                                     | Wait and reschedule            | ₹0       | Original supplier fulfils promise         |
| B                                     | One emergency supplier         | ₹92,000  | Supplier 42 delivers all units            |
| C                                     | Split across two suppliers     | ₹108,000 | Both suppliers deliver partial quantities |
| D                                     | Safety stock plus alternate PO | ₹162,000 | Approval received quickly                 |

## Technology stack

### Tier 1

- Google Sheets: production and inventory scenarios
- Zoho Books: purchase cost and budget state
- Google Calendar: production and approval deadlines
- WebSockets: live planner progress
- Google Maps/OpenRouteService: delivery feasibility

### Tier 2

- Neo4j: component, supplier and production dependency graph
- Redis: parallel planner state
- ChromaDB: retrieval of previous successful recovery plans
- PostgreSQL: candidate plans and constraints
- Jira/Linear: simulated production-rescheduling tasks

### Tier 3

- LangGraph parallel planning
- Multi-agent systems
- LLM structured outputs
- Tool calling
- GraphRAG
- Long-term recovery memory
- Supplier-reliability model
- ETA model
- OR-Tools or another constraint solver
- Multi-objective optimisation
- Docker workers
- React Flow for plan visualisation

## Connection with other features

- Receives verified facts and quotes from **Features 1 and 2**.
- Sends valid plans to **Feature 4**.
- Receives new constraints from Feature 4 when a plan exposes an information gap.
- Can be restarted by **Feature 5’s Watchdog** after execution assumptions fail.

## Five-day version

Implement exactly four planners and support:

- Wait
- Expedite
- Alternate sourcing
- Split order
- Partial shipment
- Production rescheduling
- Safety-stock use

Do not attempt hundreds of strategy types.

---

# Feature 4: Adversarial Digital-Twin Plan Tournament

## Core feature description

This is TwinCouncil’s main differentiator.

Before the system trusts a recovery plan, a Red-Team Agent identifies its assumptions and generates plausible events that could make the plan fail.

The Digital Twin then simulates every plan across these future scenarios. The Judge selects the plan that balances official performance with resilience.

This feature answers:

> Which plan still works when the environment changes?

## Why it is genuinely needed

Supply-chain plans fail because they rely on assumptions such as:

- A supplier will respond on time.
- Inventory records are accurate.
- Expedited shipping remains available.
- Demand will remain stable.
- Quality certificates will be accepted.
- Approval will arrive immediately.

Traditional systems optimise against one current snapshot. TwinCouncil measures how fragile each plan is.

## Major sub-features

### 1. Assumption extraction

Each plan is converted into testable assumptions:

```json
{
  "assumption_id": "ASM-14",
  "claim": "SUP-42 will deliver 300 units within four days",
  "probability": 0.81,
  "criticality": "high",
  "failure_effect": "PROD-882 delayed",
  "verification_deadline": "2026-09-02T16:00:00Z"
}
```

### 2. Adversarial scenario generation

The Red-Team Agent generates relevant disruptions:

- Supplier delay extended
- Supplier quantity reduced
- Expedited shipping cancelled
- Tracking contradiction
- Inventory corrected downward
- Demand spike
- Quality certificate rejected
- Production priority changed
- Approval delayed
- Supplier quote expired

### 3. Scenario realism validation

A Scenario Validator rejects impossible or irrelevant attacks.

For example, it should not test a weather delay when the selected inventory is already inside the factory.

### 4. State cloning

The Digital Twin clones the current operational state so simulations cannot change the real incident state.

Each plan receives the same starting conditions.

### 5. Multi-scenario simulation

The simulator executes:

- Plan actions
- Inventory consumption
- Supplier arrival
- Production scheduling
- Budget changes
- Approval delays
- Injected disruption events

### 6. Resilience scoring

Each plan receives:

- Official PS score
- Scenario-survival rate
- Expected production loss
- Worst-case loss
- Additional cost
- Recovery speed
- Supplier concentration
- Approval dependency
- Number of tool calls
- Remaining risk

## AI agents

| Agent | Responsibility |
| --------------------- | --------------------------------------- |
| Assumption Miner      | Extracts the dependencies of every plan |
| Red-Team Agent        | Creates realistic plan-breaking events  |
| Scenario Validator    | Rejects irrelevant or impossible events |
| Simulation Controller | Runs plan copies through scenarios      |
| Outcome Analyst       | Aggregates simulation results           |
| Judge Agent           | Selects the best valid plan             |
| Explanation Agent     | Produces a human-readable comparison    |

### Agent coordination

1. Assumption Miner extracts plan dependencies.
2. Red-Team Agent attacks those dependencies.
3. Scenario Validator filters the attacks.
4. Simulation Controller runs the surviving scenarios.
5. Outcome Analyst calculates the metrics.
6. Judge uses deterministic scoring.
7. Explanation Agent translates the result into business language.

## Workflow

```text
Receive valid candidate plans
→ Extract dependencies and assumptions
→ Generate adversarial disruptions
→ Validate scenario relevance
→ Clone operational state
→ Run every plan through every scenario
→ Calculate outcomes
→ Apply official scoring weights
→ Add fragility penalty
→ Select strongest plan
→ Send selected plan to Feature 5
```

## Example tournament

| Plan | Base PS score | Survival rate | Fragility penalty | Final score |
| ---------------------------------------------------------- | -- | --- | --- | ------ |
| A: Wait                                                    | 78 | 42% | −23 | 55     |
| B: Single supplier                                         | 84 | 71% | −12 | 72     |
| C: Split order                                             | 89 | 92% | −3  | **86** |
| D: High-cost hybrid                                        | 91 | 95% | −2  | 89     |

Plan D has the highest raw score, but if it requires approval and the approval deadline is uncertain, Plan C may still be selected as the strongest immediately executable plan.

## Technology stack

### Tier 1 and Tier 2

- WeatherAPI: route-disruption scenarios
- Google Maps/OpenRouteService: route alternatives
- WebSockets: live simulation events
- Redis: simulation queues and cloned state
- Neo4j: propagation of disruptions through dependencies
- PostgreSQL: plans, scenarios and outcomes

### Tier 3

- Red-Team LLM agent
- LangGraph simulation orchestration
- Structured scenario generation
- Digital-twin state engine
- Monte Carlo simulations
- Probabilistic supplier and ETA models
- Counterfactual reasoning
- Multi-objective scoring
- Docker background workers
- React Flow: plan and dependency visualisation
- GSAP: controlled simulation replay animation

## Connection with other features

- Receives plans from **Feature 3**.
- Uses facts and reliability scores from **Features 1 and 2**.
- Can return to Feature 2 when important evidence is missing.
- Sends the selected plan and its watched assumptions to **Feature 5**.
- Feature 5 can reopen the tournament after execution begins.

## Five-day version

Use five scenario types and run approximately 20 scenarios per plan.

That produces:

[
4\text{ plans} \times 20\text{ scenarios}=80\text{ simulated runs}
]

This is enough to demonstrate the idea without building an industrial-scale twin.

---

# Feature 5: Governed Execution, Watchdog and Decision Ledger

## Core feature description

This feature converts TwinCouncil’s selected plan into safe operational action.

It:

1. Checks business authority.
2. Requests human approval only when required.
3. Executes permitted actions.
4. Verifies whether the plan’s assumptions remain true.
5. Replans automatically when an assumption fails.
6. Creates a complete, tamper-evident decision trail.

Without this feature, TwinCouncil would still be only a recommendation system.

## Why it is genuinely needed

Companies cannot allow an AI system to:

- Exceed purchasing authority
- Use uncertified suppliers
- Consume safety stock silently
- Change production without permission
- Continue following a failed plan
- Rewrite its explanation after the result

The product needs autonomy, but it also needs controlled authority and accountability.

## Major sub-features

### 1. Autonomy and policy gate

Every action is classified as:

- Automatically permitted
- Permitted with justification
- Requires human approval
- Prohibited

Example rules:

```text
Purchase below ₹150,000:
Autonomous execution allowed.

Purchase above ₹150,000:
Procurement-manager approval required.

Safety-stock consumption:
Plant-manager approval required.

Supplier missing certification:
Action prohibited.

Unavoidable production shutdown:
Human escalation mandatory.
```

### 2. Approval-ready decision brief

The Approval Agent provides:

- What happened
- Production at risk
- Recommended action
- Cost
- Deadline
- Alternatives considered
- Why alternatives were rejected
- Consequence of no action
- Remaining risks

The manager can:

- Approve
- Reject
- Request a cheaper plan
- Request a safer plan

If a cheaper plan is requested, Feature 3 runs again with the new constraint.

### 3. Transactional execution

The Execution Agent performs actions only after all required checks pass.

Possible actions:

- Mark original PO as delayed
- Send supplier confirmation
- Create alternate PO
- Reserve supplier stock
- Record partial shipment
- Update production priority
- Reschedule lower-priority order
- Record safety-stock use
- Attach supplier communications
- Store final recovery plan

Each action returns success or failure. A partial execution cannot be silently treated as complete.

### 4. Watched assumptions

Every selected plan contains assumptions:

- Supplier confirms quantity
- Carrier pickup occurs
- Approval arrives before deadline
- Inventory remains above threshold
- Expedited shipping remains available

The Watchdog creates a verification schedule for each assumption.

### 5. Automatic replanning

If an assumption fails:

1. Watchdog detects the failure.
2. Execution Agent pauses affected future actions.
3. Incident state is updated.
4. Feature 1 recalculates impact.
5. Feature 3 creates revised plans.
6. Feature 4 reruns the Plan Tournament.
7. Feature 5 executes the replacement plan.

### 6. Verifiable decision ledger

The audit trail records:

- Observations
- Data sources
- Supplier communications
- Tool calls
- Calculations
- Candidate plans
- Rejected plans
- Simulated outcomes
- Selected plan
- Human approvals
- ERP actions
- Replanning events
- Final outcome

A blockchain receipt stores hashes of the incident snapshot, selected plan, approval and final audit log.

## AI agents

| Agent | Responsibility |
| ---------------------- | ------------------------------------------- |
| Policy Agent           | Determines whether each action is permitted |
| Approval Agent         | Creates and routes human decision briefs    |
| Execution Agent        | Performs approved tool calls                |
| Transaction Monitor    | Verifies whether every action succeeded     |
| Watchdog Agent         | Monitors plan assumptions and deadlines     |
| Replanning Agent       | Reopens the correct earlier feature         |
| Audit Agent            | Records every decision and action           |
| Outcome Learning Agent | Updates supplier and strategy memory        |

### Agent coordination

The Policy Agent always acts before the Execution Agent.

The Execution Agent sends every result to:

- Transaction Monitor
- Watchdog Agent
- Audit Agent

If an action fails, Transaction Monitor prevents later dependent actions from proceeding.

If an assumption fails, Watchdog sends control back to Feature 1, 2 or 3 depending on what changed.

## Workflow

```text
Receive selected plan
→ Check every action against policy
→ Reject prohibited actions
→ Create approval brief when required
→ Wait for approval or rejection
→ Execute authorised actions
→ Verify action results
→ Register watched assumptions
→ Continuously monitor deadlines and evidence
→ Detect failed assumption
→ Recalculate incident
→ Replan and rerun tournament
→ Close incident only after production risk is controlled
→ Store final audit and decision receipt
```

## Technology stack

### Tier 1

- Zoho Books: simulated budget and purchase records
- Gmail/WhatsApp/Twilio: confirmations and escalations
- Google Calendar: approval and verification deadlines
- Google Sheets: simulated ERP updates
- n8n: non-intelligent notification triggers
- WebSockets: live execution updates
- Google Drive: stored approval briefs and reports

### Tier 2

- Slack: human approval
- Redis: watched assumptions, timers and execution locks
- PostgreSQL: authoritative execution and audit records
- Neo4j: action dependencies
- ChromaDB: recovery-outcome memory

### Tier 3

- LangGraph durable execution loop
- Tool calling
- Structured outputs
- MCP-style ERP and approval tools
- Deterministic policy engine
- Background workers
- Long-term memory
- Outcome-learning models
- Docker
- Blockchain
- Hardhat/Ganache local chain
- Smart contract for decision receipts

## Connection with other features

- Receives the winning plan from **Feature 4**.
- Sends corrected operational state to **Feature 1**.
- Sends supplier failures back to **Feature 2**.
- Sends new planning constraints to **Feature 3**.
- Reopens **Feature 4** when a replacement plan is needed.
- Stores outcomes that improve every future incident.

## Five-day version

Support:

- Three approval rules
- Five ERP actions
- Five watched-assumption types
- Automatic replanning
- Full audit timeline
- Local blockchain decision receipt

---

# Complete feature coordination

```mermaid
flowchart TD
    F1["1. Truth and Impact Radar"] --> F2["2. Investigation and Supplier Response"]
    F2 --> F3["3. Recovery Strategy Council"]
    F3 --> F4["4. Adversarial Plan Tournament"]
    F4 --> F5["5. Governed Execution and Watchdog"]
    F5 -->|New event or failed assumption| F1
    F4 -->|Missing critical evidence| F2
    F5 -->|New planning constraint| F3
```

## Shared incident state

All agents coordinate through one structured state rather than passing unstructured chat messages.

```json
{
  "incident": {},
  "facts": [],
  "claims": [],
  "contradictions": [],
  "production_impact": {},
  "constraints": [],
  "supplier_quotes": [],
  "candidate_plans": [],
  "simulated_outcomes": [],
  "selected_plan": {},
  "approvals": [],
  "executed_actions": [],
  "watched_assumptions": [],
  "audit_events": []
}
```

## Cross-feature agent coordination

| Situation | Coordination |
| ---------------------------------------- | -------------------------------------------------- |
| Inventory information is stale           | Feature 1 asks Feature 2 to investigate            |
| Supplier provides a new quote            | Feature 2 updates Feature 3                        |
| Planner requires unavailable information | Feature 3 asks Feature 2                           |
| Red Team exposes an unknown dependency   | Feature 4 reopens Feature 2                        |
| Winning plan exceeds authority           | Feature 5 requests approval                        |
| Manager requests a cheaper plan          | Feature 5 reopens Feature 3 with a cost constraint |
| Supplier fails after execution           | Feature 5 updates Feature 1 and restarts planning  |
| Incident is resolved                     | Feature 5 stores the outcome in long-term memory   |

# Final product loop

The five features form one continuous autonomous loop:

> **Know what is true → investigate what is uncertain → create multiple recovery strategies → test which strategy survives → safely execute and keep watching.**

That loop is TwinCouncil’s actual core product. The dashboard, user accounts, notifications and deployment infrastructure support these features, but they are not substitutes for them.
