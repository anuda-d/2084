"""Mara's visit and a separate comparison of private evidence with delivered speech."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from simulation.events import Observation, to_plain_data

if TYPE_CHECKING:
    from simulation.ration_scene import RationScene


def _experience(observation: Observation) -> str:
    return (
        f"{observation.details['when']} | {observation.source}\n"
        f"  “{observation.details['text']}”"
    )


def _observation_data(observation: Observation) -> dict[str, object]:
    return {
        "observation_id": observation.observation_id,
        "event_id": observation.event_id,
        "delivery_tick": observation.delivery_tick,
        "source": observation.source,
        "details": to_plain_data(observation.details),
    }


def render_counter(scene: RationScene, *, inspect: bool, policy_name: str) -> str:
    """Compare the frozen decision views with the clerk's actual deliveries."""
    office = scene.office
    mara = office.mara
    lines = [
        "2084 | RATION OFFICE",
        "DEVELOPMENT INSPECTOR — OMNISCIENT"
        if inspect
        else "Normal observer: focal-character knowledge only",
        "Decision source: authored scripted comparison"
        if policy_name == "scripted"
        else "Decision source: local Ollama model",
        "",
    ]
    stored = {trace.source_observation_id for trace in mara.memory_traces}
    if inspect:
        lines.append("Stored in Mara’s memory")
    lines.extend(
        _experience(item)
        for item in mara.observations
        if not inspect or item.observation_id in stored
    )
    if (
        office.current is not None
        and office.clerk.location == office.current.details["location"]
    ):
        lines.append("  The clerk is nearby.")
    if scene.turns and not inspect:
        lines.append("")

    failures = {record.tick for record in scene.decision_records if record.status == "failed"}
    choices = []
    for index, turn in enumerate(scene.turns):
        attempt = mara.action_history[index]
        result = mara.action_results[index]
        failed = turn.view.tick in failures
        if inspect:
            lines.extend(
                ("", f"Evidence supplied before choice {index + 1} | Tick {turn.view.tick}")
            )
            for item in turn.view.observations:
                if item == office.current:
                    label = "In sight"
                elif item == office.recent:
                    label = "Recent"
                elif item == turn.recalled:
                    label = f"Recall ({turn.cue})"
                else:
                    label = "Retained from previous choice"
                lines.append(f"  {label} | {item.details['when']} | {item.details['text']}")
            if turn.recalled is None:
                lines.append(f"  Recall ({turn.cue}): no older memory retrieved")
            choices.append(
                {
                    "tick": turn.view.tick,
                    "cue": turn.cue,
                    "recalled_observation_id": (
                        turn.recalled.observation_id if turn.recalled else None
                    ),
                    "supplied_observation_ids": [
                        item.observation_id for item in turn.view.observations
                    ],
                    "action": attempt.kind,
                    "parameters": to_plain_data(attempt.parameters),
                    "outcome_event_id": result.outcome_event_id,
                    "status": result.status,
                    "model_failed": failed,
                }
            )
        if failed:
            lines.append("Model decision failed. Mara waits by default.")
        elif result.status == "rejected":
            lines.append(f"Action rejected: {attempt.kind}.")
        elif attempt.kind == "say":
            lines.append(f"Mara says: “{attempt.parameters['words']}”")
        elif attempt.kind == "leave":
            lines.append("Mara leaves the office without speaking.")
        elif attempt.kind == "recall":
            if inspect:
                lines.append(f"Private search: {attempt.parameters['subject']}")
            else:
                lines.append("Mara searches her memory privately.")
        elif attempt.kind == "wait":
            lines.append("Mara stays silent.")

    if inspect:
        heard = office.clerk.observations
        words = heard[-1].details["words"] if heard else None
        lines.append("")
        if scene.choice_pending:
            lines.append("Mara’s public choice is pending.")
        elif not scene.turns:
            lines.append("Mara has yet to arrive at the counter.")
        elif words is not None:
            lines.append(f"Clerk heard: “{words}”")
        elif office.statement is not None and office.statement.tick == scene.tick:
            lines.append("Clerk heard: delivery pending")
        else:
            lines.append("Clerk heard: nothing")
        evidence = {
            "tick": scene.tick,
            "official_record": scene.world.institution.official_record.to_data(),
            "stored_memories": [
                _observation_data(item)
                for item in mara.observations
                if item.observation_id in stored
            ],
            "turns": choices,
            "clerk_heard": words,
            "clerk_observations": [_observation_data(item) for item in heard],
            "events": [
                {
                    "event_id": event.event_id,
                    "tick": event.tick,
                    "kind": event.kind,
                    "actor_id": event.actor_id,
                    "action_id": event.action_id,
                    "caused_by": list(event.caused_by),
                    "details": to_plain_data(event.details),
                }
                for event in scene.events
            ],
        }
        lines.extend(("", json.dumps(evidence, ensure_ascii=False, indent=2)))
    return "\n".join(lines) + "\n"
