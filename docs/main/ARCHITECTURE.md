# Architecture

**One runtime for 2084**

Both scenarios share one scheduler, one decision boundary and one append-only history per run.
The [active goal](../plans/single-simulation-runtime/GOAL.md) defines the behavior covered by the regression suite.

[Repository map](#repository-map) · [Mara's harness](#where-maraharness-fits) · [Decision flow](#one-simulation-loop)

## One decision at the counter

[first_day](../../scenarios/first_day.py) studies the difference between private recall and public speech.
The [scene spec](../plans/ration-memory.md) defines the comparison.

| Encounter | Delivered experience | Effect |
| --- | --- | --- |
| Monday | Mara reads four on the board. | She retains a trace of the reading. |
| Tuesday | The radio announces an increase to two. | This recent experience accompanies Wednesday’s decision. |
| Wednesday | The same board shows two. | Its identity cues Monday’s reading, with location as a fallback. |

[Recall](../../simulation/agents/recall.py) considers only this person's remembered deliveries.
A [restricted view](../../simulation/world/ration_office.py) supplies the current reading, recent announcement and selected earlier experience.
The model receives no preselected public stance.
A private subject search costs one tick and allows one follow-up choice.
Speech reaches a nearby clerk on the next tick through a separate delivery.
The inspector reconstructs what the clerk heard from the recipient's observations.

[CounterPolicy](../../policies/counter.py) is the authored comparison.
It asks about differing board values and otherwise leaves.
With Ollama, Mara chooses whether to speak, wait, leave or privately retrieve evidence.
The comparison shows which evidence was supplied to the decision.
It cannot establish Mara’s motive.

In [autonomous_day](../../scenarios/autonomous_day.py), the clock advances while other people work and news travels.
Mara can travel, work, do household tasks and wait.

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

- The [ration run](../../simulation/ration_scene.py) schedules three encounters on the shared dispatcher.
  Ticks represent scene beats, with a first choice at tick 3, an optional follow-up at tick 4 and final possible hearing at tick 5.
  `step()` advances to the next scheduled instant and `run(max_ticks=N)` applies an absolute bound.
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
  first_day.py                 Ration board, announcement and private recall
  autonomous_day.py            Daily obligations, coworker, tram service and wake times
  autonomous_day_audit.py      Private bundle creation and offline reproduction
simulation/
  runtime/                     Clock, ordered work, actor eligibility and dispatch
  world/                       Resources, official versions, institutions and actions
    ration_office.py           Local evidence, private search and delivered speech
    routine.py                 Travel, work, rest and household consequences
    transit.py                 Service announcements, local access and testimony
  agents/                      Memory, belief, restricted inputs and policy contracts
  events.py                    Append-only events and addressed observations
  delivery.py                  Commit the visible facts to the recipient and log
  actions.py                   Attempts, pending work, results and parameter contracts
  ration_scene.py              Ration encounters and decisions
  daily_life.py                Accelerated actor choices and run state
  day_evidence.py              Link completed dispatches to observer evidence
characters/mara/               Versioned profile and reusable action skill
policies/
  mara/                        Harness, bounded context, client port and response schema
  clients/                     Ollama, recorded playback and scripted comparison
  supporting_policy.py         Decisions from coworkers' and clerks' restricted views
  institution_policy.py        Authored office choices
observer/
  ration.py                    Ration transcript and private evidence comparison
  day_terminal.py              Day transcript
  day_inspector.py             Omniscient day evidence
  measures.py                  Model context counts
tests/                         Scenario and boundary checks
scripts/                       Local verification
```

The scenario chooses the cast, geography, schedule and concrete adapters.
The simulation depends on policy contracts and owns every consequence.
To change travel costs, edit the relevant world rule.
To change what a person can know, follow the observation channel and its source links.
To change the model provider, supply a decision client to the harness at scenario setup.

The local Ollama client constrains scalar choices to options already available in the restricted view.
The world validates every attempted action, including recorded and scripted ones.
The accelerated day retains the departure service status for travel, resolves still-open deadlines before same-minute completions and delivers personal outcomes only through a configured channel.

## Consequential choices in the accelerated day

The default accelerated composition schedules Ilan's workplace shift from minute 480 to 600 and an independent transit change at 510.
Only workplace-terminal access delivers the source to Ilan.
His immutable decision view contains his delivered evidence, current trigger, actor-safe state, valid actions, and world-supplied addressability.
His deterministic policy chooses a cited statement or ordinary wait.
The world requires the exact triggering Ilan-owned observation, valid source/channel/parameters, and matching finite claim.
An accepted statement schedules next-minute testimony; delivery independently rechecks workplace co-location before Mara gains an observation.
Committed delivery precedes understanding and an eligible Mara decision.
A home-bulletin path at minute 660 separately requires physical receiver access.

Mara's ordinary world-owned opportunities include travel, 120-minute work, 60-minute household activity, and a scheduled-home wait resolved as 60-minute rest.
The consequential-choice scenario's opt-in notice, tradeoff deadlines, service-dependent travel, access-gated timing, and information counterfactuals are documented in the [implementation record](../plans/first-consequential-choice/IMPLEMENTATION_PLAN.md).
Those authored options preserve the option-absent regressions and are retained in replay configuration.
They create opportunities, not a required dramatic or live-model outcome.

The earlier ration route lives in [a regression fixture](../../tests/legacy_first_day.py).
The question of when Mara will independently doubt or resist an order remains open.
