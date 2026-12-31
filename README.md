# 2084

**When will Mara start checking what the office tells her, and when will she risk contradicting it?**

2084 follows Mara through a world of shifting official records, limited information and public pressure.
Watch what she learns, what she checks in private, what she says in public and what each choice costs her.
Mara's personality and initial feelings are open design questions.

[See how the world works, where Mara's harness fits and the repository layout](docs/main/ARCHITECTURE.md)

The project takes thematic inspiration from George Orwell's *Nineteen Eighty-Four*, especially its treatment of lived experience, public behavior, and official accounts.

The two scenarios share [one dispatcher](simulation/runtime/dispatcher.py).
To start with the world, follow a [tram service change from the authority to Mara](docs/main/ARCHITECTURE.md#how-news-reaches-mara).

## Run the two scenarios

Both examples use Python 3 from the repository root with no third-party runtime dependencies.

### The ration counter

```bash
python3 -m scenarios.first_day --seed 42 --ticks 30
```

The schedule promises three ration packets for the week.
Mara receives two and later sees a revised schedule promising two for that same week.
The default policy scripts a 28-tick route in which Mara repeats two in public and preserves the earlier three in her diary.

Use the development inspector to compare the moment the office changes the record with the moment Mara learns about it.

```bash
python3 -m scenarios.first_day --seed 42 --ticks 30 --inspect
```

`first_day` also accepts the following options.

```text
--seed N                     Choose the world seed
--ticks N                    Limit the available ticks
--focal-policy scripted      Use the deterministic default
--focal-policy ollama        Use the explicit local model policy
--ollama-base-url URL        Supply a private numeric-IP Ollama origin
--ollama-model MODEL         Supply the required local model
--inspect                    Show the omniscient development view
```

### Accelerated autonomous day

By default the world advances for 24 simulated hours while Mara's decision policy is inactive.

```bash
python3 -m scenarios.autonomous_day --seed 42
```

The scripted comparison gives a colleague a chance to hear a transit announcement and tell Mara about it in person.

```bash
python3 -m scenarios.autonomous_day \
  --seed 42 \
  --focal-policy scripted
```

Add `--inspect` to follow the message from its source through delivery, Mara's attempt and the outcome the world records.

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
experiments/           Older prototypes retained as historical evidence
scripts/               Repository checks
```

Run the repository checks from the root.

```bash
./scripts/check.sh
```

## Read next

- [Core Construct](docs/main/CORE_CONSTRUCT.md) defines the intended experience and thematic boundaries.
- [Architecture](docs/main/ARCHITECTURE.md) traces a decision and maps the modules that implement it.
- [UI Architecture](docs/main/UI_ARCHITECTURE.md) records the terminal surfaces and future interface direction.
- [Current project scope](docs/plans/CURRENT.md) links the runtime goal and its acceptance checks.
- [Design References](docs/main/DESIGN_REFERENCES.md) documents transferable ideas and the boundaries against copying them wholesale.
