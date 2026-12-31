"""Render only the focal actor's public updates."""

from __future__ import annotations

from collections.abc import Mapping

from simulation.daily_life import AutonomousDay
from simulation.runtime.dispatcher import DayRunSummary
from simulation.runtime.scheduling import TemporalPhase
from simulation.runtime.time import SimulatedTime


def _focal_update_sort_key(
    update: tuple[SimulatedTime, int, int, str],
) -> tuple[int, int, int]:
    """Order visible ties by runtime phase, then committed source order."""

    visible_time, causal_phase, causal_order, _ = update
    return (visible_time.total_minutes, causal_phase, causal_order)


def _focal_service_interval_suffix(details: Mapping[str, object]) -> str:
    """Render an explicitly delivered finite transit-claim referent when present."""

    service_interval_id = details.get("service_interval_id")
    if not isinstance(service_interval_id, str) or not service_interval_id:
        return ""
    return f" for service interval {service_interval_id}"


def render_autonomous_day(
    day: AutonomousDay,
    summary: DayRunSummary,
    *,
    policy_disclosure: str | None = None,
) -> str:
    """Render only focal-safe evidence from the narrow successor day."""

    lines = [
        "2084 — AUTONOMOUS DAY",
        "Normal observer: focal-character knowledge only",
    ]
    if policy_disclosure is not None:
        lines.append(policy_disclosure)
    lines.extend(("", f"Start: {summary.start.label} | Mara at Home"))
    focal_updates: list[tuple[SimulatedTime, int, int, str]] = []
    completed_activity_labels = {
        "household_time_completed": "Mara completed household time.",
        "rest_completed": "Mara completed a rest period.",
        "work_completed": "Mara completed workplace work.",
        "wait_completed": "Mara finished waiting.",
    }
    attempted_activity_labels = {
        "household": "Mara attempted household activity.",
        "travel": "Mara attempted to travel.",
        "wait": "Mara attempted to wait.",
        "work": "Mara attempted workplace work.",
    }
    event_kinds_by_id = {event.event_id: event.kind for event in day.events}
    events_by_id = {event.event_id: event for event in day.events}
    event_order_by_id = {
        event.event_id: index for index, event in enumerate(day.events)
    }
    observation_order_by_id = {
        observation.observation_id: index
        for index, observation in enumerate(day.observations)
    }
    for event in day.events:
        if event.actor_id != day.focal_id or event.kind != "action_attempted":
            continue
        activity_label = attempted_activity_labels.get(
            event.details.get("action_kind")
        )
        if activity_label is None:
            continue
        attempted_at = SimulatedTime(event.tick)
        focal_updates.append(
            (
                attempted_at,
                int(TemporalPhase.DECISION),
                event_order_by_id[event.event_id],
                f"{attempted_at.label} | {activity_label}",
            )
        )
    for result in day.world.agents[day.focal_id].action_results:
        outcome = events_by_id[result.outcome_event_id]
        outcome_kind = event_kinds_by_id.get(result.outcome_event_id)
        if outcome_kind == "travel_completed":
            destination = outcome.details.get("destination")
            activity_label = (
                f"Mara arrived at {destination.title()}."
                if isinstance(destination, str) and destination
                else "Mara completed travel."
            )
        else:
            activity_label = completed_activity_labels.get(outcome_kind)
        if result.status != "completed" or activity_label is None:
            continue
        completed_at = SimulatedTime(result.resolved_tick)
        committed_phase = day.focal_result_phase(result)
        focal_updates.append(
            (
                completed_at,
                int(committed_phase),
                event_order_by_id[result.outcome_event_id],
                f"{completed_at.label} | {activity_label}",
            )
        )
    for observation in day.world.agents[day.focal_id].observations:
        delivered_at = SimulatedTime(observation.delivery_tick)
        if observation.details.get("evidence_kind") == "transit_service_status":
            focal_updates.append(
                (
                    delivered_at,
                    int(TemporalPhase.OBSERVATION_DELIVERY),
                    observation_order_by_id[observation.observation_id],
                    f"{delivered_at.label} | Home transit bulletin: "
                    f"{observation.details['route']} service is "
                    f"{observation.details['current_status']}.",
                )
            )
        elif observation.details.get("evidence_kind") == "official_transit_claim":
            focal_updates.append(
                (
                    delivered_at,
                    int(TemporalPhase.OBSERVATION_DELIVERY),
                    observation_order_by_id[observation.observation_id],
                    f"{delivered_at.label} | Official transit notice: "
                    f"{observation.details['route']} service is "
                    f"{observation.details['asserted_status']}"
                    f"{_focal_service_interval_suffix(observation.details)}.",
                )
            )
        elif observation.details.get("evidence_kind") == "social_testimony":
            interval_suffix = _focal_service_interval_suffix(observation.details)
            focal_updates.append(
                (
                    delivered_at,
                    int(TemporalPhase.OBSERVATION_DELIVERY),
                    observation_order_by_id[observation.observation_id],
                    f'{delivered_at.label} | Ilan told Mara in person: "'
                    f'{observation.details["proposition"].capitalize()}."'
                    + (f"{interval_suffix}." if interval_suffix else ""),
                )
            )
        elif observation.details.get("evidence_kind") == "obligation_outcome":
            focal_updates.append(
                (
                    delivered_at,
                    int(TemporalPhase.OBSERVATION_DELIVERY),
                    observation_order_by_id[observation.observation_id],
                    f"{delivered_at.label} | Mara learned that "
                    f"{observation.details['obligation']} was missed.",
                )
            )
    current_visible_time = summary.start
    for delivered_at, _, _, update in sorted(
        focal_updates,
        key=_focal_update_sort_key,
    ):
        if delivered_at > current_visible_time:
            lines.append(
                f"{current_visible_time.label}–{delivered_at.label} | No focal updates."
            )
        lines.append(update)
        current_visible_time = delivered_at
    if current_visible_time < summary.current:
        lines.append(
            f"{current_visible_time.label}–{summary.current.label} | No focal updates."
        )
    if summary.runtime_failure is not None:
        lines.append(
            "Run status: stopped without completing the day at "
            f"{summary.current.label}."
        )
    lines.extend(
        [
            f"End: {summary.current.label}",
            "Exact 24-hour boundary reached: "
            + ("yes" if summary.reached_end_boundary else "no"),
        ]
    )
    return "\n".join(lines) + "\n"
