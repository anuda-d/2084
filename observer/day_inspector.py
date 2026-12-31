"""Read-only inspection and model context measurements for a completed or interrupted day."""

from __future__ import annotations

import json

from observer.measures import model_context_count_measurements
from simulation.agents import (
    MAX_RESTRICTED_DECISION_INPUT_BYTES,
    MAX_RETAINED_PRIVATE_DECISION_RECORD_BYTES,
)
from simulation.daily_life import AutonomousDay
from simulation.events import to_plain_data
from simulation.runtime.dispatcher import DayRunSummary


def autonomous_day_inspector_data(
    day: AutonomousDay,
    summary: DayRunSummary,
) -> dict[str, object]:
    """Return deterministic omniscient evidence for the accelerated day."""

    def committed_dispatch(
        artifact_kind: str,
        artifact_id: str,
    ) -> dict[str, object] | None:
        dispatch = day.evidence.committed_objective_dispatches.get(
            (artifact_kind, artifact_id)
        )
        return None if dispatch is None else dict(dispatch)

    events = [
        {
            "event_id": event.event_id,
            "tick": event.tick,
            "kind": event.kind,
            "actor_id": event.actor_id,
            "action_id": event.action_id,
            "caused_by": list(event.caused_by),
            "details": to_plain_data(event.details),
            "dispatch": committed_dispatch("event", event.event_id),
        }
        for event in day.events
    ]
    observations = [
        {
            "observation_id": observation.observation_id,
            "agent_id": observation.agent_id,
            "event_id": observation.event_id,
            "source": observation.source,
            "delivery_tick": observation.delivery_tick,
            "details": to_plain_data(observation.details),
            "dispatch": committed_dispatch(
                "observation",
                observation.observation_id,
            ),
        }
        for observation in day.observations
    ]
    event_order_by_id = {
        event.event_id: index for index, event in enumerate(day.events)
    }
    action_results = [
        {
            "action_id": result.action_id,
            "attempt_event_id": result.attempt_event_id,
            "outcome_event_id": result.outcome_event_id,
            "actor_id": result.actor_id,
            "action_kind": result.action_kind,
            "status": result.status,
            "resolved_tick": result.resolved_tick,
            "reason": result.reason,
            "dispatch": committed_dispatch("action_result", result.action_id),
        }
        for actor_id in sorted(day.world.agents)
        for result in day.world.agents[actor_id].action_results
    ]
    action_results.sort(
        key=lambda result: event_order_by_id[result["outcome_event_id"]]
    )
    uncommitted_objective_tail = None
    if summary.runtime_failure is not None:
        failed_dispatch = summary.runtime_failure.failed_dispatch
        if failed_dispatch is not None:
            checkpoint = day.evidence.dispatch_history_checkpoints.get(
                failed_dispatch.sequence
            )
            if checkpoint is not None:
                event_ids, observation_ids, action_ids, _ = checkpoint
                uncommitted_objective_tail = {
                    "events": [
                        event for event in events if event["event_id"] not in event_ids
                    ],
                    "observations": [
                        observation
                        for observation in observations
                        if observation["observation_id"] not in observation_ids
                    ],
                    "action_results": [
                        result
                        for result in action_results
                        if result["action_id"] not in action_ids
                    ],
                }
    model_growth = None
    if day.mara_harness_configured:
        model_growth = {
            "peak_restricted_input_bytes": max(
                (record.model_input_bytes for record in day.private_decision_records),
                default=0,
            ),
            "maximum_restricted_input_bytes": MAX_RESTRICTED_DECISION_INPUT_BYTES,
            "retained_private_record_count": len(day.private_decision_records),
            "peak_retained_private_record_bytes": (
                day.peak_retained_private_decision_records_bytes
            ),
            "maximum_retained_private_record_bytes": (
                MAX_RETAINED_PRIVATE_DECISION_RECORD_BYTES
            ),
            "peak_context_counts": model_context_count_measurements(
                day.private_decision_records
            ),
        }
    decision_status_sequence = None
    if day.mara_harness_configured:
        decision_status_sequence = [
            {
                "tick": record.tick,
                "status": record.status,
                "failure_kind": record.failure_kind,
                "provider_call_attempted": record.provider_call_attempted,
                "validation_status": record.validation_status,
                "resolution_status": record.resolution_status,
                "resolved_tick": record.resolved_tick,
                "dispatch": (
                    None
                    if (
                        dispatch
                        := day.evidence.committed_model_decision_dispatches.get(
                            record.decision_id
                        )
                    )
                    is None
                    else dict(dispatch)
                ),
            }
            for record in day.private_decision_records
        ]
    return {
        "runtime": summary.to_data(),
        "counts": {
            "events": len(events),
            "observations": len(observations),
            "action_results": len(action_results),
        },
        "model_path": {
            "configured": day.mara_harness_configured,
            "exercised": bool(day.private_decision_records),
            "decision_status_sequence": decision_status_sequence,
            "decision_status_counts": (
                {
                    status: sum(
                        record.status == status
                        for record in day.private_decision_records
                    )
                    for status in sorted(
                        {record.status for record in day.private_decision_records}
                    )
                }
                if day.mara_harness_configured
                else None
            ),
            "provider_failure_count": (
                sum(
                    record.status == "failed" and record.provider_call_attempted
                    for record in day.private_decision_records
                )
                if day.mara_harness_configured
                else None
            ),
            "growth": model_growth,
        },
        "objective_state": {
            "tick": day.world.tick,
            "seed": day.world.seed,
            "agent_locations": {
                actor_id: day.world.agents[actor_id].location
                for actor_id in sorted(day.world.agents)
            },
            "institution_records": to_plain_data(day.world.institution.records),
        },
        "history": {
            "events": events,
            "observations": observations,
            "action_results": action_results,
            "understanding_transitions": [
                {
                    **to_plain_data(transition),
                    "dispatch": committed_dispatch(
                        "understanding_transition",
                        str(transition["trace_id"]),
                    ),
                }
                for transition in day.understanding_transitions
            ],
            "uncommitted_objective_tail": uncommitted_objective_tail,
        },
    }


def render_autonomous_day_inspector(
    day: AutonomousDay,
    summary: DayRunSummary,
) -> str:
    return (
        "2084 AUTONOMOUS DAY INSPECTOR — OMNISCIENT\n"
        "Not part of the normal observer experience.\n"
        + json.dumps(
            autonomous_day_inspector_data(day, summary),
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
