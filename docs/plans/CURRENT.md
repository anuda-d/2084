# Current Development Index

Status: One Simulation Runtime is active under standing scheduled authorization.

## Active Work

- Active goal: One Simulation Runtime
- Goal: [Owner-approved architecture and completion criteria](single-simulation-runtime/GOAL.md)
- Shared implementation state: [Implementation evidence](single-simulation-runtime/IMPLEMENTATION_PLAN.md)
- Active work: R1-shared-progression
- Most recently completed goal:
  [First Accelerated-Day Social Thread](first-accelerated-day-social-thread/GOAL.md)
- Most recent completion evidence:
  [Implementation Plan](first-accelerated-day-social-thread/IMPLEMENTATION_PLAN.md)
- Earlier completed goal:
  [First Autonomous 24-Hour Living Day](first-autonomous-day/GOAL.md)
- Earlier completion evidence:
  [Implementation Plan](first-autonomous-day/IMPLEMENTATION_PLAN.md)
- Earlier completed goal:
  [Model-Backed Focal Character](model-backed-focal-character/GOAL.md)
- Earlier completion evidence:
  [Implementation Plan](model-backed-focal-character/IMPLEMENTATION_PLAN.md)

## Run State Snapshot

- Active goal id: single-simulation-runtime
- Owner authorization: standing
- Authorization scope: active goal
- Authorization source: owner
- Loop cadence: scheduled autonomous relay
- Current run: R1-shared-progression
- Incomplete run: R1-shared-progression
- Run status: exploration
- Pending owner decision: none
- Scheduled window: daily 18:00-23:00 America/Toronto
- Fresh-task relay: active
- Alignment due: no
- Standing implementation authority: active

## Goal Boundary

The owner approved one architecture goal to consolidate the two simulation paths and remove duplicate runtime logic.
Use the linked goal for scope, boundaries and acceptance evidence.
The owner reserved Mara's personality, fears and initial feelings for a later decision.
All earlier product goals remain complete.

## Scheduled Autonomy

The saved local project is 2084.
The exact automation is `autonomous-2084-development-loop` with saved ID `66c93472-a113-449d-a4b1-5fe9a9efcdd4`.
Verify its active status and this checkout as its sole local project target before selection and before relay.
The index and the shared implementation state must agree on every run field.

During an authorized window, each fresh task owns at most one bounded work unit.
Before selecting that unit and again before relay, inspect the exact
`autonomous-2084-development-loop` automation and stop unless its status is
active.
After a clean accepted commit before 23:00, that task writes the required
temporary handoff and may create one fresh successor task in the same saved
local project.
At or after 23:00, it finishes an already-started unit safely, writes the
handoff, and does not create a successor.

Hourly scheduled starts are recovery opportunities.
They atomically claim the durable checkout lock and no-op when another task owns
it.
The unscoped Codex task listing is not an ownership precondition because it can
hang and cannot reliably classify idle historical tasks.
Do not call `list_threads` as part of the no-overlap gate.
Ownership is never taken over or force-released by another task.

## Required Read Order

1. `AGENTS.md`;
2. this file;
3. the active goal when one exists;
4. its shared implementation state;
5. the latest temporary handoff when one exists;
6. current time and durable checkout ownership;
7. only enough relevant implementation and tests to select or resume one unit;
8. only the specification relevant to that unit.

If this index reports no active goal, stop after reading it unless the owner
explicitly requested a bounded administrative change.

Do not preload completed-goal records, historical experiments, the broader
architecture proposal, or unrelated specifications.
Read a main architecture document only when the active specification routes to
it or an invariant is unclear.

## Fresh-Task Boundary

One implementation task owns at most one work unit.
Every terminal unit state writes `2084-<active-goal-id>-handoff.md` in the
operating system temporary directory and records `No next unit selected`.
The current task never selects a second unit.
When relay is allowed, it creates a fresh task whose first action is to read
authoritative repository state and select or resume exactly one unit.

## Run Contract

- Before any subagent spawn or repository change, run
  `python3 scripts/autonomous_loop_lock.py acquire`.
  The command uses `CODEX_THREAD_ID` automatically.
- If the lock is held, inspect only the exact recorded owner with `read_thread`.
  An idle owner that asked for input still owns the checkout.
  Wake the same owner when its exact terminal state permits recovery, then stop
  the recovery task.
- Before every later mutation phase or resumed turn, run
  `python3 scripts/autonomous_loop_lock.py assert-owner`.
- Release ownership at every non-relaying terminal state or immediately before
  creating a relay successor.
- Select or resume only one smallest useful goal gap.
  Record the same value under `Current run` and `Incomplete run` before editing.
- If `Alignment due: yes`, select only whole-goal alignment and do not select an
  implementation unit.
- State one criterion, intended result, and evidence claim.
- Use one to three read-only `gpt-6.2-sol` explorers with extra high reasoning before implementation.
  Use `gpt-6.2-sol` with medium reasoning for implementation.
  The orchestrator is the sole writer.
- Run focused validation before `./scripts/check.sh`.
- Record candidate evidence before a fresh read-only `gpt-6.2-sol` review with extra high reasoning.
- Resolve every blocker.
  After a material correction, repeat validation and use a new fresh reviewer.
- Update implementation state with verified facts only.
  Never record a future task queue.
- Commit one coherent work unit.
- Write the compact redacted temporary handoff with `No next unit selected`.
- Before 23:00, a clean authorized scheduled task may assert and release its
  lock only after verifying that the exact automation is still active, enter
  handoff-only state, create exactly one fresh `gpt-6.2-sol` successor in this saved local project, wait once briefly to confirm dispatch, and stop.
  Use medium reasoning for implementation and extra high reasoning for planning and alignment.
- At or after 23:00, after any other terminal state, or while no goal has
  standing authorization, do not create a successor.
- Never push, merge, deploy, publish, destructively clean, modify `experiments/`,
  or absorb unrelated user work without explicit direction.

## Commands

- Autonomous-day offline run: `python3 -m scenarios.autonomous_day --seed 42`
- Full check: `./scripts/check.sh`
- Normal run: `python3 -m scenarios.first_day --seed 42 --ticks 30`
- Inspector: `python3 -m scenarios.first_day --seed 42 --ticks 30 --inspect`
- Repository state: `git status --short`
- Diff review: `git diff --check`

## Stop Condition

Stop on every terminal condition in the [development loop](../main/DEVELOPMENT_LOOP.md).
On completion, record final acceptance, close the active goal, synchronize the index and implementation state, and pause the exact automation.
