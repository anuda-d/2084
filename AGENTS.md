# 2084 contributor guide

- Start with [the current project scope](docs/plans/CURRENT.md) and the files relevant to the requested change.
- Follow the dependency boundaries in [Architecture](docs/main/ARCHITECTURE.md).
- Prefer ordinary Python functions, narrow protocols and a small, inspectable world.
- Preserve the user's changes and treat `experiments/` as historical evidence.
- Keep the owner's open character and worldbuilding questions open.
- For coding use `gpt-6.2-sol` with medium reasoning.
  For planning, exploration and review use `gpt-6.2-sol` with extra high reasoning.

## Simulation boundaries

- Keep `EventLog` append-only and record official revisions as new events.
- Deliver observations only through accessible channels.
  Keep world history, each person's memory and the observer's view distinct.
- Preserve source links when claims conflict.
  Public speech, private beliefs and remembered evidence can differ.
- Treat every policy choice as an attempt.
  The world validates it, applies costs and reports what happened.
- Keep Mara autonomous and preserve the separation between ordinary output and the inspector.

## Verification

Run focused checks and `./scripts/check.sh`.
For changes to the simulation, compare the normal and inspector paths for both commands in the [README](README.md).
Explain observable consequences, distinguish authored behavior from live choices and flag unresolved assumptions.
