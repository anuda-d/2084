# Architecture

**One runtime for 2084**

Both scenarios share one scheduler, one decision boundary and one append-only history per run.
The [active goal](../plans/single-simulation-runtime/GOAL.md) defines the behavior covered by the regression suite.

[Repository map](#repository-map) · [Mara's harness](#where-maraharness-fits) · [Decision flow](#one-simulation-loop)

## One decision at the counter

The two scenarios ask different questions on the same runtime.

- In [first_day](../../scenarios/first_day.py), Mara can read the ration schedule, remember incompatible versions, speak and keep a diary.
  The default [FocalPolicy](../../policies/focal_policy.py) scripts her response.
  Before a model chooses, [an existing pressure threshold](../../simulation/agents/understanding.py) can already select a public stance for its input.
- In [autonomous_day](../../scenarios/autonomous_day.py), the world keeps time, other people act and testimony can reach Mara.
  Her available actions cover travel, work, household activity and waiting.
  She cannot use the ration office, diary or public speech in that scenario.

The scripted first day at seed 42 shows why the timing of delivery matters.

| Tick | World and official record | Evidence available to Mara | Scripted behavior |
| ---: | --- | --- | --- |
| 8 | The schedule says three packets this week. | She receives the first version. | She requests three. |
| 9 | The office hands over two packets. | Her household is one short. | She waits. |
| 10 | The office changes the same week's schedule to two. | She hears the clerk insist on three before she sees the revision. | She checks the schedule again. |
| 11 | Both versions remain in history. | She receives the revised two alongside the remembered three. | She publicly repeats two. |
| 18 | A physical diary entry is complete at home. | Her entry cites the earlier schedule. | She reads it back. |

Receiving two could mean a shortage.
The two schedules conflict over what the office promised for the same week.
These timings describe a scripted route.

## One simulation loop

The design is a **modular monolith with ports and adapters**.
One Python process advances simulated time and calls the rules registered by the scenario.
A port is a small contract the simulation needs, such as choosing one action.
The harness implements that contract for Mara, and its client can ask a model or replay a recorded choice.

```mermaid
flowchart TD
    W["World, institutions and other actors"] -->|publish, hand over, resolve| E["Append-only event log"]
    E -->|access, location, delay| O["Observation delivered to one person"]
    O --> M["Her own memories and conflicting claims"]
    M --> V["AgentView with local options and obligations"]
    V -->|choose| H["MaraHarness or comparison policy"]
    H -->|one ActionAttempt| R["World checks evidence, access, time and cost"]
    R -->|reject or complete| W
    E --> I["Read-only inspector and timing analysis"]
    V --> T["Mara's terminal view"]
```

The accelerated clock advances to the next due event even while Mara is busy.
At the same simulated minute, process scheduled world activity, action completions, observation deliveries, understanding updates, then eligible decisions.
Resolve each attempt against the current world, recording rejection or scheduling its effects and the next result.
Other people can finish work while Mara checks the record.

| Who owns the fact? | What that means at the counter |
| --- | --- |
| World | Holds stock, access, people, locations, clocks, obligations, objects and action outcomes. |
| Institution | Keeps each earlier schedule intact when it authorizes a replacement. |
| Delivery rules | Determine whether the clerk hears Mara or learns about her challenge from a witness. |
| Actor state | Retains the source and period of each delivered version even when the actor says something different in public. |
| Decision policy | Chooses one attempted action from the actor's restricted view. |
| Observer | Shows Mara's experience in the terminal and reconstructs the full run in a separate inspector. |

### How time advances

The [dispatcher](../../simulation/runtime/dispatcher.py) releases the next due phase from the [agenda](../../simulation/runtime/scheduling.py).
Its [eligibility rules](../../simulation/runtime/eligibility.py) merge simultaneous reasons to wake an actor.
Work is ordered by simulated time, causal phase and stable item ID.

- The [ration run](../../simulation/engine.py) schedules the next tick after committing a focal snapshot.
  `step()` asks the dispatcher for one more tick and `run(max_ticks=N)` supplies an absolute upper bound.
  A busy actor can choose again after completion.
  The scripted route finishes at tick 28, and other paths can use the full 30 ticks.
  A configured office broadcast still accompanies the office's scheduled activity.
- The [accelerated run](../../simulation/daily_life.py) jumps over quiet spans, wakes eligible actors and closes at minute 1,440.
  Work due at the boundary can finish there.
  New decisions must start before it.
  The model budget is 128 decisions for a configured actor, including scheduled retries after safe failures.

### How news reaches Mara

At 08:30 the transit authority changes tram service.
The [transit rules](../../simulation/world/transit.py) record the change and check who can receive it at a workplace terminal.
Ilan can cite that observation in an attempted statement.
The world validates his source and checks that he can address the recipient.
When the statement reaches Mara one minute later, the world checks their locations again.
If she has left, she misses it.

Successful [delivery](../../simulation/delivery.py) writes a source-linked observation to the log and to the recipient.
[Actor memory](../../simulation/agents/__init__.py) can then derive a trace and an interpreted claim.
Eligible actors receive their own restricted views.
If Mara attempts a trip, the world checks her route and schedules a completion.
That completion changes her location and produces an action result.
The [normal view](../../observer/day_terminal.py) can show her arrival.
The [inspector](../../observer/day_inspector.py) can also trace the service change, what Ilan received and which decisions ran.

## Where MaraHarness fits

```text
AgentView -> MaraHarness.choose(view) -> ActionAttempt -> world resolution
                     |
                     +-> private decision record -> audit and replay
```

[MaraHarness](../../policies/mara/harness.py) delegates one choice to [ModelFocalPolicy](../../policies/mara/choice.py).
That policy bounds and serializes the view, asks a decision client, parses the answer and records private evidence.
For a live call the [request composer](../../policies/mara/request.py) combines her [versioned profile](../../characters/mara/profile-v0.md), [decision skill](../../characters/mara/skills/choose-next-action-v0.md) and that view.
The simulation retains Mara's memory between calls, decides when to ask and resolves every attempt.
A failed model call yields a marked safe wait.
Both scenarios can also accept a plain policy implementing `choose(view)`.
The simulation checks that the attempt belongs to the eligible actor before the world records it.
A policy that supplies private evidence hands over one bounded decision record separately.
The [decision journal](../../simulation/agents/journal.py) links the choice to validation and its eventual outcome.
The terminal and objective history receive the public attempt and world result.

### The character boundary

The versioned profile and skill belong in the character directory.
The harness supplies the current view and translates one choice into an attempt.
The owner has reserved Mara's personality, fears and initial feelings for a later decision.
Keep the existing authored inputs, restricted view and scripted comparison behavior during this refactor.

## Repository map

```text
scenarios/                     World setup, schedules, policy wiring and commands
  first_day.py                 Ration office, clerk, record changes and diary
  autonomous_day.py            Daily obligations, coworker, tram service and wake times
  autonomous_day_audit.py      Private bundle creation and offline reproduction
simulation/
  runtime/                     Clock, ordered work, actor eligibility and dispatch
  world/                       Resources, official versions, institutions and actions
    ration_day.py              Consultation, speech, travel, work, allocation and diary
    routine.py                 Travel, work, rest and household consequences
    transit.py                 Service announcements, local access and testimony
  agents/                      Memory, belief, restricted inputs and policy contracts
  events.py                    Append-only events and addressed observations
  delivery.py                  Commit the visible facts to the recipient and log
  actions.py                   Attempts, pending work, results and parameter contracts
  engine.py                    Ration scenario phases, step, run and focal snapshots
  daily_life.py                Accelerated actor choices and run state
  day_evidence.py              Link completed dispatches to observer evidence
characters/mara/               Versioned profile and reusable action skill
policies/
  mara/                        Harness, bounded context, client port and response schema
  clients/                     Ollama, recorded playback and scripted comparison
  supporting_policy.py         Decisions from coworkers' and clerks' restricted views
  institution_policy.py        Authored office choices
observer/
  terminal.py, day_terminal.py Focal output
  inspector.py, day_inspector.py   World history and private inspection
  measures.py                  Model context counts
tests/                         Scenario and boundary checks
scripts/                       Local verification
experiments/                   Historical prototypes
```

The scenario chooses the cast, geography, schedule and concrete adapters.
The simulation depends on policy contracts and owns every consequence.
To change travel costs, edit the relevant world rule.
To change what a person can know, follow the observation channel and its source links.
To change the model provider, supply a decision client to the harness at scenario setup.

### SOLID in this codebase

| Principle | Enforce it here |
| --- | --- |
| Single responsibility | The clock orders work, the office resolves claims, delivery selects recipients and the observer renders results. |
| Open/closed | Add a new policy through the choice contract by wiring it into a scenario. |
| Liskov substitution | Use the same contract tests and world validation for live, replay and scripted policies. |
| Interface segregation | Keep `DecisionPolicy.choose(AgentView) -> ActionAttempt` separate from optional `DecisionRecordSource.take_decision_record()`. |
| Dependency inversion | The runtime asks a `DecisionPolicy` for an attempt and the model policy asks a `ModelDecisionClient` for one structured choice. |

## Observing a decision

A policy can return one attempted action for the eligible actor.
At a transit stop, Mara can wait or travel to the workplace.
The model's saved choice vocabulary still recognizes household activity, with availability set to false.
This keeps previously recorded inputs reproducible while the world enforces access.

In the normal view the observer learns only what Mara can experience.
The inspector can follow an attempt back to the exact observations available when she chose and forward to the world response.
Timing analysis belongs in the observer if the project pursues the broader product question.
The simulation supplies the evidence and leaves its interpretation open.

## What to keep and what to cut

The two settings retain their distinct events, access checks, actions and authored comparisons.
Each adapter schedules work with the dispatcher.
A new encounter supplies initial state, work handlers and eligible actors.

Use [the event log](../../simulation/events.py) to establish what happened.
Use [official versions](../../simulation/world/official_record.py) to establish what someone could read at the time.
Use delivered observations to establish what they learned.
The scripted counter route and the existing public conformity threshold demonstrate authored behavior.
The question of when Mara will independently doubt or resist an order remains open.

## Current implementation map

The [repository map](#repository-map) and the [scenario commands](../../README.md) cover the running code.
The [runtime goal](../plans/single-simulation-runtime/GOAL.md) lists the acceptance criteria.
The [runtime contracts](../../tests/test_runtime_contracts.py) exercise both entry points and enforce dependency direction.

<details>
<summary>Earlier design proposals, implemented boundaries, scenario details and open questions</summary>

## Proposed Deepening Direction

The possible deeper architecture is described in detail in [The Lie and Doublethink: Proposed Architecture](../plans/LIE_AND_DOUBLETHINK_ARCHITECTURE.md).
It is a proposal, not a description of currently implemented modules.
The completed bounded Official Record goal established the initial-publication, narrow public-consultation, and authorized rewrite seams described above.
The completed bounded Agent Understanding goal added source-linked memory traces, explicit official-version conflict, one contextual public stance, and one diary-cued resurfacing transition.
The completed Model-Backed Focal Character goal connected only Mara to a model while preserving those state boundaries.

- **Official Record** currently owns the institution's narrow mutable public projection and authorized rewrite; broader suppression and fabrication remain proposed operations.
- **Agent Understanding** currently owns the bounded source-linked memory, interpreted-claim conflict, contextual stance, and resurfacing evidence; confidence change, inhibition, and decay remain proposed deepening.
- **Claim and Provenance** may be extracted only after Official Record and Agent Understanding create two real uses for shared claim identity, comparison, and lineage.
- **Observation Delivery** would own channel, reach, access, delay, recipients, and source attribution when events or official artifacts become agent-specific observations.

`EventLog` remains the append-only evidence of what actually occurred.
Official Record sits beside it; it never replaces or edits it.

## State Boundaries to Preserve

### Objective world state

Facts that are true in the simulation: time, locations, physical objects, resource quantities, actions that occurred, institutional operations, and other consequential conditions.

Objective history should not be overwritten when an official record changes.
A revised public account is a new world event, not a retroactive mutation of the simulation's actual past.

### Observations

Information delivered to a particular agent through perception, conversation, broadcasts, documents, or other channels.

An observation should have a source and arrival time.
Being present near an event does not necessarily mean an agent noticed or understood it.

### Agent understanding

What an agent currently retains or concludes.
Memories and beliefs may have confidence, provenance, age, and context.
They can be wrong without changing the world state.

For initially supported contradictions, beliefs should use structured claims whose conflict is explicit.
The system should not depend on an AI reliably discovering every contradiction in arbitrary prose.

The bounded Agent Understanding path can select a context-specific public stance and later resurface an earlier claim through accessible diary evidence.
Those transitions retain provenance in development evidence.
More general inhibition, graded accessibility, and decay remain future work.
Public expression remains a separate attempted action rather than a belief field silently overwritten by the institution.

### Public expression and action

What an agent says, performs, or attempts.
This may differ from private belief because of fear, habit, strategy, social pressure, or uncertainty.

An attempted action does not create its own outcome.
The world resolves whether it is possible and what follows.

### Institutional knowledge and official records

Reports, sensor observations, evidence, suspicions, queues, decisions, and public claims available to institutions.

Institutions act only on information they can access and process.
Their official records may contradict world truth, private memory, or one another without gaining special authority over objective state.

The implemented institution's current public projection may move from one immutable version to a later one.
Possible future suppression or fabrication operations would still need to create new objective events rather than edit history.
Uncontrolled physical copies, private records, observations, and agent memories may change only through valid world actions or delivery paths.

### Observer presentation

The projection shown to the person watching the simulation.
The normal projection should be centered on the focal character and should not leak hidden NPC state, unseen events, or institutional secrets.

A separate omniscient inspector may expose underlying state for development, explanation, and replay.
It should be visibly distinct from the normal experience.

## Focal Character and Wider World

The focal character uses the same basic world rules as other agents.
Their special role is presentational: the observer follows them more closely and may inspect a readable summary of their state.

Time advancement should also update:

- other agents' locations, schedules, and actions;
- institutional broadcasts and operations;
- reports, investigations, and processing delays;
- relationships, rumors, resources, and pressures;
- events that can occur or resolve without the focal character.

The world does not need unlimited background simulation.
Only systems capable of affecting decisions or consequences need to advance.

## Decisions and Resolution

Decision-making and world resolution should remain separate responsibilities.

A decision process may consider:

- current needs and aims;
- available legal or physically possible actions;
- observations, memories, beliefs, and confidence;
- relationships and perceived risk;
- time, location, resources, and current pressures;
- public expectations and private preferences.

The decision process may recommend an action and give a concise, user-facing explanation.
It may not invent observations, alter hidden state, or declare success.

Resolution validates the attempt, applies costs and time, handles conflicts, and produces consequences.
Important resolutions should preserve enough evidence to explain what happened.

### Model-backed focal policy

The implemented AI boundary begins with the focal character.
In explicit model mode, a versioned Mara profile, one reusable decision skill, and a fresh restricted state are sent to one local Ollama model.
Its valid structured output becomes Mara's attempted action, rather than commentary on a choice made elsewhere.
The scripted focal policy remains a separate default and is never a failure fallback.

Persistent identity, embodied state, delivered observations, source-linked understanding, aims, obligations, holdings, accessible objects, and prior outcomes remain explicit agent or world state.
The model receives only the restricted agent view.
It cannot inspect the development inspector or hidden state, mutate the world, or declare success; existing world resolution remains authoritative.

Live model output is not assumed deterministic.
Inspector-only decision records therefore retain the restricted input, profile/skill identities, non-secret model configuration identity, sanitized structured response, attempted action, validation, and resolved outcome.
Recorded-decision playback applies those choices through the same parser and resolver without another live call.
Prompt text, endpoint addressing, raw provider failures, and hidden provider chain-of-thought stay out of objective history and normal presentation.
Mara's concise `decision_reason` is intentionally retained as an attributed action explanation and rendered in the normal `Reason:` line.

The completed 24-hour goal added four long-run guardrails to this boundary.
The dynamic restricted JSON is measured exactly in UTF-8 and the Ollama adapter refuses inputs above 48 KiB before transport.
Prior attempts and results use a 16-entry recent window with explicit total and omitted counts.
The complete private decision-record collection uses canonical compact JSON measurement, cannot retain more than 8 MiB, and reports current and peak sizes only in the omniscient inspector.
Delivered observations and each source-linked understanding collection now use a 64-entry recent projection with explicit total, included, and omitted counts.
A model request is allowed only when that projection is complete and every retained belief, trace, claim, and contextual stance still has its source closure in the request.
If it is not, Mara records an explicit safe failure before any provider call rather than silently asking a model to act on a partial continuity view.
Canonical agent evidence remains unchanged.

The autonomous-day composition owns one finite classification table covering every kind its Mara resolver accepts.
Travel is represented after its immediate result by canonical location and reachable destinations; wait and scheduled rest create no persistent state; work and household can fulfill one named obligation.
The resolver vocabulary and this table are independently declared and tested for set equality, so a new action kind cannot silently bypass a continuity classification.
These scenario meanings do not leak into the generic model policy.

For a persistent consequence not fully explained by the recent window, the world adds a bounded continuity requirement.
Each requirement freezes the exact actor-safe attempt and result, their source identities and history row, a finite reason, the canonical state field and value it explains, and its clearing lifecycle.
Completing the first workplace work or household time removes that obligation and retains the exact pair through every safe failure until one selected decision receives it while the obligation remains fulfilled.
The model cannot author or clear the requirement.
Missing, substituted, mismatched, duplicate, or more than eight active requirements make the projection incomplete before any provider call.
Later voluntary repeats create no requirement; rejection changes no canonical state and remains available through bounded recent and latest-by-kind history.
The omniscient growth evidence reports peak active and included requirement counts without exposing their private material.
The dispatcher separately enforces 128 decision-handler invocations for a marked model-bounded actor.
Its default offline composition does not configure Mara's model policy, while an injected `MaraHarness` can exercise the same restricted boundary in tests and replay.

An exception during `Simulation.step()` creates sanitized inspector-only runtime-failure evidence naming the failed tick and last committed snapshot.
The append-only log may retain a partial failed-tick tail; the simulation is then terminal, cannot report completion, and rejects every later step before mutation.
This is an explicit failure boundary, not rollback or restart.

## Contradictory Reality

A small doublethink-inspired system can begin with a source-linked claim and memory trace containing:

- the proposition or subject;
- the asserted value;
- the source;
- when it was observed or asserted;
- the agent's confidence;
- the context in which it is accepted, repeated, or acted upon;
- explicit links to known conflicting claims.

This permits an agent to remember one ration amount, repeat another at work, and remain uncertain in private without collapsing all three into a single loyalty score.

The bounded slice already records one contextual public stance, explicit retrieval accessibility, and one diary-cued resurfacing transition.
Possible deeper changes include graded accessibility, repetition effects, motivated reinterpretation, compartmentalization, inhibition, memory decay, and cognitive strain.
These should be introduced one at a time, retained as inspectable transitions, and tied to visible behavior.
A conflict must not trigger automatic memory deletion.

## Bounded Institutions

Surveillance and enforcement should be modeled as processes rather than omniscient powers.
A possible path is:

1. an action occurs;
2. a sensor or person may observe it;
3. an observation may become a report;
4. the institution receives incomplete evidence;
5. limited capacity determines what is processed;
6. an authorized response may follow;
7. other agents observe some version of that response and update their beliefs.

Not every step needs to exist in the first implementation.
The invariant is that institutions cannot act from private state or information they never obtained.

Official-record operations follow the same rule: a role must have authority and access to a known target, processing may consume time or capacity, and a record change does not itself broadcast the result.
The current delivery logic in `Simulation` separately determines who encounters the new projection; a standalone Observation Delivery module has not been extracted.

## Physical Objects and the Diary

Physical objects should have only the properties required for current interactions: identity, type, location, possession, and relevant state.

The current diary is one such object.
Reading and writing require physical access and consume their configured simulation duration.
Entries preserve a structured claim, its source observations, and start and completion ticks from Mara's limited perspective.

The diary does not need discovery AI, hiding mechanics, evidence rules, memory bonuses, or complex editing initially.
Its object identity leaves room for those consequences if later behavior justifies them.

## Records, Replay, and Explanation

The normal experience need not look like a study dashboard, but the simulation should retain:

- a configuration and random seed for each run;
- an append-only event history;
- observation deliveries and their sources;
- belief or confidence changes that affect decisions;
- attempted actions and resolved outcomes;
- institutional inputs and decisions;
- enough state to reproduce or inspect a surprising sequence.

These records are development infrastructure.
They help distinguish emergence from scripting and detect impossible knowledge, inconsistent state, or fabricated consequences.

The current slice exports detached JSON-compatible configuration, events, observations, and belief transitions through `history_data()`.
Equal scripted runs produce identical ordered history.
`MaraHarness` is the public composition facade for model-backed Mara: it accepts only an `AgentView`, delegates one choice through the existing collaborators, and returns one `ActionAttempt`.
It is not a simulation runtime or persistent mind.
Separately, `MaraHarness.from_recorded_archive(...)` accepts private decision records sealed with a caller-held verification key and reproduces equal ordered world history through the same policy, parser, and resolver without another model call.
A changed archive fails before replay can apply it, provided that key remains trusted.
This is programmatic full-run reproduction, not a portable persistence format, checkpoint system, user-facing replay command, proof of record provenance against a party that controls the key, or a claim that equal live configuration produces equal samples.

## Implemented Scenarios

The first-day scenario contains:

- one focal character with a deterministic scripted default and an explicit local model-backed decision mode;
- two supporting characters with small deterministic policies;
- a home, workplace, and allocation office connected by a travel graph;
- one institution with a structured initial ration-schedule publication, one authored authorized rewrite, and no scheduled generic broadcast in the current scenario;
- a workplace obligation and a three-unit household allocation need;
- a three-packet published entitlement, a separate two-packet physical handover, and a later two-packet published entitlement encountered through reconsultation;
- a basic physical diary;
- autonomous step advancement, action durations, and a filtered focal view.

The ration scenario is a scripted feasibility example.
Its starting need, route, publication and rewrite timing, hidden resource commitment, pressure value, conformity threshold, policy priorities, and action durations are authored.
The policies choose from delivered information, but the resulting day should not be presented as an emergent plot.

The accelerated autonomous-day scenario contains:

- one exact 1,440-minute runtime with explicit scheduled-world, action-completion, observation-delivery, understanding-update, and decision phases;
- one focal character whose offline default has no configured decision policy and who can instead use the explicit scripted social comparison, an injected or recorded client, or the explicit Ollama-backed `MaraHarness`;
- one deterministic supporting-character workplace shift and one independent transit-service change;
- authored travel, workplace work, household activity, rest, and wait opportunities resolved by the world;
- bounded decision-input, evidence-retention, invocation-count, retry-cadence, and exact-boundary failure controls;
- focal-safe simulated-time output with compact quiet spans and a separate omniscient causal inspector; and
- one private live-run audit writer that performs exact-model preflight, captures source-state evidence and artifact hashes, checks privacy, and runs provider-free recorded replay; and
- one standalone verifier that checks the stored bundle's filesystem safety, schemas, hashes, provenance fields, and recorded verdict without replaying decisions again.

This composition proves bounded full-day execution and causal continuity.
It does not provide a general schedule model, a dynamic social world, or a general provider-free Mara policy beyond the explicitly authored social comparison.

## Current Technical Limits

- The first model integration is deliberately narrow: only Mara can use one explicitly selected `qwen3:4b-instruct` model through one local Ollama adapter and one structured decision skill.
  Supporting agents and institutions remain deterministic, and there is no provider framework, tool-using agent runtime, generic skill resolver, or opaque provider memory.
- Live model sampling may vary.
  Offline deterministic-client tests and recorded-decision playback prove the boundary and resulting world history, not deterministic or believable live behavior.
- The scripted focal comparison is tailored to this first day.
  The model skill does not encode that route, but it is still bounded to Mara and the current eight-action vocabulary rather than a general planner, need system, or schedule model.
- `Simulation` is a single large coordinator whose action-specific resolution branches will need separation if the action vocabulary grows.
- Model-selected action parameters have shared per-kind shape contracts, while action, event, and observation payloads still use generic immutable mappings rather than dedicated data types for every kind.
- The shared world model uses simple per-agent integer holdings and one institution.
  The first-day scenario has three locations, three agents, and one diary; the autonomous-day scenario has three locations, two agents, and no diary.
  Neither scenario models physical resource lots, transfer logistics, use, or storage.
- Belief creation recognizes one structured allocation proposition with fixed confidence values.
  There is no memory decay or general inference.
- Institutional reports and processing capacity are represented conceptually, but the current institution only applies the scheduled initial publication and one authored authorized rewrite.
  The generic office broadcast path remains, but the current scenario does not configure it.
- Official Record currently supports one structured initial ration-schedule publication, a location-gated consultation of version one, and an authorized same-period rewrite that retains lineage and moves the current pointer to version two.
  The consultation resolver recognizes accepted rewrite evidence, and the autonomous focal path later reconsults through configured access to receive version two without changing the retained version-one observation.
  Focused evidence also covers unauthorized and stale-target rejection without changing the current projection.
- The allocation resolver records the two-unit physical handover as a separate, resource-identified objective consequence.
  Its later delivered outcome updates focal holdings without changing the published ration schedule.
- Agent Understanding is deliberately bounded.
  Its data types live in `simulation/agents/understanding.py`, but transition logic remains coordinated by `RationUnderstanding` and there is no memory decay, general inference, or model-authored canonical understanding.
- Claim and Provenance has not been extracted, and observation payloads still repeat proposition, value, source, and revision fields as mappings.
- There is no Observation Delivery module: reach, delay, co-location, and recipient selection remain centralized in `Simulation`.
- Scenarios preserve seed metadata and replay deterministic decisions.
- The normal observer is terminal-only and read-only.
  There is no graphical UI, pause control, intervention, service layer, or always-running world.

## Open Architecture Questions

- Which state must update every step, and which can update only when relevant?
- What is the smallest useful action vocabulary?
- Which authority, access, time, or capacity limit would justify a later Official Record experiment beyond the completed rewrite?
- Should the first follow-up operation explore one suppressed reference or one fabricated artifact?
- When do Official Record and Agent Understanding justify extracting Claim and Provenance?
- Which delivery channel first needs stale or missed official versions?
- How much independent NPC behavior is required to make the world feel alive?
- What additional explanation evidence, if any, would remain agent-safe as the action vocabulary grows beyond the current concise attributed reason?
- How should pauses, playback speed, and optional intervention affect time?
- What needs to be deterministic or seeded for replay?
- When should a new mechanism be removed rather than expanded?
- Which responsibilities should leave `Simulation` first as additional actions and world systems are introduced?
- When does history need durable persistence or executable replay rather than deterministic in-memory evidence?

</details>
