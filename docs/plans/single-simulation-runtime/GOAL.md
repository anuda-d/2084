# One Simulation Runtime

Status: active; owner-approved goal for the architecture reset.

## Outcome

Both existing scenarios run as configurations of a single deterministic simulation runtime in one Python application.
World rules resolve attempted actions, people learn through observations, and a replaceable policy decides what to try.
Adding a scenario should require configuring a world and its participants without implementing another clock, decision loop or model integration.

The owner approved the runtime and module boundaries in [Architecture](../../main/ARCHITECTURE.md) under One simulation loop, Where MaraHarness fits, Target repository, SOLID, and What to keep and what to cut.
This specification controls scope.
The goal covers restructuring existing behavior and safe removal of duplicate production code.

## Acceptance criteria

- **R1. One runtime.** Both normal commands, inspectors, tests and recorded playback use one progression path for time, eligibility, scheduled work, completion, observations, understanding, choices and world resolution.
  A caller can still step the short scenario or run the full day to its exact boundary.
  Keep the documented first-day sequence and the accelerated day's causal order, limits, quiet spans, failure handling and completion semantics.
  A compatibility entry point delegates all simulation progression to the shared runtime.
- **R2. World authority.** World modules own locations, resources, institutions, records, physical objects, action rules and outcomes.
  Each shared rule has one implementation and each launch module supplies scenario configuration, actor wiring and initial conditions.
  Move embedded action resolution, view construction, rendering and measurement to their respective owners.
  Keep action options and validation consistent across both scenarios while preserving their different options and costs.
- **R3. Restricted knowledge.** Keep agent state, memory, delivered observations and restricted views distinct from objective truth, office projections and inspector evidence.
  Both scenarios share the rules for delivering accessible evidence, updating understanding and projecting the next view, with actor-specific access and source provenance.
  Existing ration and testimony histories retain their causal links and privacy boundaries.
- **R4. Replaceable policies.** The simulation owns the narrow policy and result contracts.
  Preserve MaraHarness as the one-choice adapter, versioned character material, strict parsing, recorded replay, explicit safe waits and the separate private record contract.
  Scripted comparison, supporting policies and live or replayed decisions pass through world validation with the same authority.
  Scenario composition supplies concrete policies and clients.
  The simulation core runs offline without importing scenario, observer, concrete policy or provider modules.
- **R5. Clean repository.** Match the approved responsibility map with small, cohesive Python modules and explicit dependency boundaries.
  Keep the two commands, focal view, inspector, audit verification, tests and existing documented entry points usable.
  Retire redundant runtime paths and dead abstractions as soon as replacement coverage proves parity.
  Document the actual layout and trace one world event through observation, choice, validation and consequence.
  Contract tests should identify a reversed dependency or a second production loop.

## Boundaries

Preserve append-only EventLog history and immutable record versions.
An official rewrite changes the public projection and requires a separate access-valid observation before affecting an actor's knowledge.
Only world resolution commits an attempted consequence.
A model failure remains distinguishable from a voluntary wait.
Keep private decision evidence bounded and separate from objective history and ordinary output.
Maintain provider-free verification and recorded reproduction.

Mara's personality, fears and initial emotional state are reserved for the owner.
Preserve the current versioned character profile, decision skill and decision behavior during this migration.
Keep the authored comparison available under its existing mode.
Character tuning, rebellion rules, new encounters, new consequences, behavior experiments and new player controls fall outside this architecture goal.
The diagram's ration example illustrates data flow.
The runtime must stay independent of any particular story or desired outcome.

Use the existing accelerated scheduler as the basis of the shared runtime.
Preserve scenario-specific time units at the entry points, equivalent deterministic behavior, delivery order, eligibility, rejection and safe termination.
Keep the current time horizon of each command.
Protect existing saved decision inputs, outputs, private evidence limits, actor access and replay semantics.
Preserve regression evidence, every relevant check and historical experiments.
Apply cleanup only to code and documentation that this refactor supersedes.
Keep unrelated working changes intact.

## Validation and completion

Follow the [development loop](../../main/DEVELOPMENT_LOOP.md) for ownership, bounded units, review, alignment, local commits and handoff.
Choose a single gap from current evidence and record its identifier in both run snapshots.
Use read-only exploration and fresh independent review.
Run focused contract and regression checks before `./scripts/check.sh`.
Exercise the normal and inspected first-day and accelerated-day commands, including the scripted social comparison, whenever their execution path changes.
For runtime work, compare ordered objective events, actor deliveries and outcomes with the baseline on equal restricted choices.
Test boundaries at completion and rejection, including exact day end, missing evidence, provider failure, privacy and offline replay.
Any scripted choice is regression evidence for the runtime.

Completion requires accepted evidence for R1 through R5, a single production runtime verified from both entry points, the full repository check, all applicable behavior checks, and clean independent whole-goal review.
Close the goal and pause the exact automation using the completion contract.
