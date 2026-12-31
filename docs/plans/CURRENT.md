# Current project

## One Simulation Runtime

Both the short ration scenario and the accelerated day run on one deterministic scheduler.
Keep world resolution, observation delivery, actor memory, policy choice and presentation separate.
The [architecture](../main/ARCHITECTURE.md) describes those boundaries and the [refactor goal](single-simulation-runtime/GOAL.md) lists the behavior covered by the checks.

Mara's personality, fears and starting feelings remain open for the owner.
Use the existing character files as regression inputs.

The [ration memory spec](ration-memory.md) defines the current short scenario and its evidence boundary.

## Accelerated day evidence

[First Consequential Choice Under Conflicting Information](first-consequential-choice/GOAL.md) is complete.
Its [implementation record](first-consequential-choice/IMPLEMENTATION_PLAN.md) documents accepted behavior, authored inputs, failed live attempts, and historical live evidence.
All twelve completion criteria were accepted, and the final independent review passed on 2026-09-22.
The original accepted seed-49 private audit bundle is currently unavailable, so its recorded historical acceptance cannot be independently reverified from that bundle.

## Product references

The completed criteria describe implemented behavior and regression expectations.
Read the source, tests, and relevant [architecture](../main/ARCHITECTURE.md) boundary when changing that behavior.
Use [Core Construct](../main/CORE_CONSTRUCT.md) for product direction and reference limits, and [README](../../README.md) for commands.
Preserve limited knowledge, attempted-action authority, deterministic consequence, exact-day behavior, and the distinction between authored and live evidence.
An inconclusive experiment can expose a limitation without establishing the behavior being tested.
Preserve failed samples and report historical acceptance separately from current artifact availability.

Run `./scripts/check.sh` for provider-free repository validation.
