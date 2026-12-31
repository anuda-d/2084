# 2084

**What does Mara remember when she sees the board, and what does the clerk hear?**

Mara's personality and initial feelings are open design questions.

[See how the world works, where Mara's harness fits and the repository layout](docs/main/ARCHITECTURE.md)

The project takes thematic inspiration from George Orwell's *Nineteen Eighty-Four*, especially its treatment of lived experience, public behavior, and official accounts.

The two scenarios share [one dispatcher](simulation/runtime/dispatcher.py).
To start with the world, follow a [tram service change from the authority to Mara](docs/main/ARCHITECTURE.md#how-news-reaches-mara).

## Run the two scenarios

Both examples use Python 3 from the repository root with no third-party runtime dependencies.

### The ration board

On Monday Mara reads four packets on the board.
On Tuesday evening the radio announces an increase to two.
On Wednesday the same board shows two.
The clerk is nearby and asks nothing.

```bash
python3 -m scenarios.first_day
python3 -m scenarios.first_day --inspect
python3 -m scenarios.first_day --inspect --no-cues
```

The inspector shows which experiences Mara stored, which reached each decision and which words the clerk received.
With automatic recall enabled, the board brings back the previous reading.
With `--no-cues`, Mara still has yesterday’s announcement and can privately search her older experiences once.
A search costs a tick and gives her another choice.

The default is an authored offline comparison.
It asks about differing board readings and otherwise leaves quietly.
To let the model choose, use a running local Ollama server with the supported model.

```bash
python3 -m scenarios.first_day --inspect --focal-policy ollama \
  --ollama-base-url http://127.0.0.1:11434 --ollama-model qwen3:4b-instruct
```

See the [scene spec](docs/plans/ration-memory.md) for the memory rules and comparison.

`first_day` also accepts the following options.

```text
--seed N                     Set run metadata for this deterministic scene
--ticks N                    Stop after this tick (choice at 3, last possible delivery at 5)
--no-cues                    Disable automatic recall while keeping private search
--focal-policy scripted      Use the deterministic default
--focal-policy ollama        Use the explicit local model policy
--ollama-base-url URL        Supply a private numeric-IP Ollama origin
--ollama-model MODEL         Supply the required local model
--inspect                    Show the omniscient development view
```

### Accelerated day

The quiet offline composition reaches exactly `Day 1 00:00` without a model call:

```sh
python3 -m scenarios.autonomous_day --seed 42
```

The scripted comparison shows Ilan receiving transit information, telling Mara in person, and giving her an ordinary action opportunity:

```sh
python3 -m scenarios.autonomous_day --seed 42 --focal-policy scripted
```

The consequential-choice comparison adds incompatible official and personal accounts, competing work and household obligations, physical travel consequences, and a later decision:

```sh
python3 -m scenarios.autonomous_day --seed 42 --focal-policy scripted --consequential-choice
```

These scripted choices are authored evidence, not live or emergent behavior.
Add `--inspect` to either command for source-to-action causal links and final state.
The optional earlier conflict opportunity is:

```sh
python3 -m scenarios.autonomous_day --seed 42 --focal-policy scripted --consequential-choice --conflict-opportunity-timing
```

The timing option requires `--consequential-choice`.
It moves the objective service change to 08:00 and retains the separately published 08:00 official notice.
When Ilan has the source and Mara reaches the workplace at that minute, he can make a source-backed statement and its testimony reaches her at 08:01.
Mara retains the testimony while any ordinary action is pending and receives it at her next legitimate decision opportunity.
It neither guarantees that access nor selects a model response.
Omitting it preserves the original consequential-choice timing.
The [implementation record](docs/plans/first-consequential-choice/IMPLEMENTATION_PLAN.md) documents authored builder options, accepted comparisons, and historical live evidence.

## Local model mode

Both scenarios can ask a local model to choose for Mara through the same boundary.

```text
AgentView -> MaraHarness -> ActionAttempt -> world validation
```

`MaraHarness` receives only Mara's restricted state and returns one attempted action.
The simulation decides when to ask, which attempts are valid and what happens.

<details>
<summary><strong>Run with Ollama</strong></summary>

The live integration accepts exactly `qwen3:4b-instruct` through a local Ollama server.
Replace the example address with the numeric private-LAN origin that hosts Ollama.

```bash
python3 -m scenarios.autonomous_day \
  --seed 42 \
  --focal-policy ollama \
  --ollama-base-url http://192.168.1.50:11434 \
  --ollama-model qwen3:4b-instruct
```

The adapter accepts only a path-free HTTP origin on a private, loopback, or link-local numeric IP address.
It uses no credentials, provider history, retries, model pulls, redirects, proxies, or DNS.

A timeout, unavailable service, malformed response, or invalid choice becomes an explicit safe wait.
The simulation never substitutes the scripted policy after a provider failure.

Live choices may vary even at temperature zero.
Recorded decisions reproduce world behavior without making another provider call.

### Create a private audit bundle

Choose a fresh directory for the private files.

```bash
python3 -m scenarios.autonomous_day \
  --seed 42 \
  --focal-policy ollama \
  --ollama-base-url http://192.168.1.50:11434 \
  --ollama-model qwen3:4b-instruct \
  --audit-dir /private/tmp/2084-ad12-live
```

The run reserves the directory with owner-only permissions and writes a focal-safe transcript, sanitized inspector, private decision records, measured verdict, and artifact manifest.
The verifier checks source identity, model identity, causal links, privacy boundaries, growth limits, replay equality, permissions, hashes, and the exact 24-hour boundary.

Use the audit command to verify the same bundle later.

```bash
python3 -m scenarios.autonomous_day_audit /private/tmp/2084-ad12-live
```

</details>

## Repository map

```text
scenarios/             Runnable worlds and their command-line entry points
simulation/runtime/    The shared scheduler and clock
simulation/world/      Access, action resolution, objects and institutions
simulation/agents/     Restricted views, actor memory and decision contracts
policies/mara/         Mara's harness, context builder and choice validation
policies/clients/      Scripted, recorded and local model decision clients
characters/            Mara's versioned profile and reusable decision skill
observer/              The focal-safe terminal view and omniscient inspector
tests/                 Regression, boundary, privacy, replay, and audit evidence
docs/                  Product direction, architecture, and project scope
scripts/               Repository checks
```

Run the repository checks from the root.

```bash
./scripts/check.sh
```

## Read next

- [Core Construct](docs/main/CORE_CONSTRUCT.md) defines the intended experience and thematic boundaries.
- [Architecture](docs/main/ARCHITECTURE.md) traces a decision and maps the modules that implement it.
- [Current project scope](docs/plans/CURRENT.md) links the runtime goal and its acceptance checks.
