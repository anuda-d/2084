"""Travel, rest, work and household rules for the accelerated day."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from simulation.actions import (
    ActionAttempt,
    ActionResult,
    PendingAction,
    action_parameter_shape_error,
)
from simulation.agents import (
    ActionContinuityRequirement,
    AgentState,
    AgentView,
)
from simulation.events import Event, EventLog
from simulation.runtime.dispatcher import DayWorkContext, DayWorkHandler
from simulation.runtime.eligibility import (
    DecisionTrigger,
    DecisionTriggerKind,
    EligibleDecision,
)
from simulation.runtime.scheduling import ScheduledWork, TemporalPhase
from simulation.world import WorldState

_MARA_TRAVEL_COMPLETION = "autonomous_day_mara_travel_completion"
_MARA_REST_COMPLETION = "autonomous_day_mara_rest_completion"
_MARA_WORK_COMPLETION = "autonomous_day_mara_work_completion"
_MARA_HOUSEHOLD_COMPLETION = "autonomous_day_mara_household_completion"


@dataclass(frozen=True)
class MaraActionContinuityRule:
    """Scenario-owned classification for one action's lasting context."""

    retention: Literal[
        "canonical_current_state",
        "recent_result_only",
        "fulfilled_obligation_requirement",
    ]
    obligation: str | None = None

    def __post_init__(self) -> None:
        requires_obligation = self.retention == "fulfilled_obligation_requirement"
        if requires_obligation != (self.obligation is not None):
            raise ValueError(
                "only fulfilled-obligation continuity rules name an obligation"
            )


@dataclass(frozen=True)
class Activity:
    duration_minutes: int
    handler: str
    item_suffix: str
    event_kind: str
    location: str | None = None
    rejection: str | None = None

    def available_at(self, location: str) -> bool:
        return self.location is None or self.location == location


_ACTIVITIES = {
    "travel": Activity(
        30,
        _MARA_TRAVEL_COMPLETION,
        "completion",
        "travel_completed",
    ),
    "wait": Activity(
        60,
        _MARA_REST_COMPLETION,
        "rest-completion",
        "rest_completed",
    ),
    "work": Activity(
        120,
        _MARA_WORK_COMPLETION,
        "work-completion",
        "work_completed",
        "workplace",
        "work requires Mara to be at the workplace",
    ),
    "household": Activity(
        60,
        _MARA_HOUSEHOLD_COMPLETION,
        "household-completion",
        "household_time_completed",
        "home",
        "household activity requires Mara to be at home",
    ),
}
AUTONOMOUS_DAY_MARA_RESOLVER_KINDS = frozenset(_ACTIVITIES)


# The classification must cover the resolver's independently declared finite
# vocabulary. A regression test keeps the sets equal as either side evolves.
AUTONOMOUS_DAY_MARA_ACTION_CONTINUITY_RULES = {
    "travel": MaraActionContinuityRule("canonical_current_state"),
    "work": MaraActionContinuityRule(
        "fulfilled_obligation_requirement",
        obligation="workplace shift",
    ),
    "household": MaraActionContinuityRule(
        "fulfilled_obligation_requirement",
        obligation="household time",
    ),
    "wait": MaraActionContinuityRule("recent_result_only"),
}


def _supported_actions(location: str) -> tuple[str, ...]:
    """Keep the ordered choice vocabulary stable when replaying saved inputs."""

    # Vocabulary order is part of the restricted choice and playback contract.
    return (
        ("travel", "work", "wait")
        if location == "workplace"
        else ("household", "travel", "wait")
    )


def autonomous_day_mara_valid_actions(location: str) -> tuple[str, ...]:
    """Offer a plain policy only the activities that local access permits."""
    return tuple(
        kind
        for kind in _supported_actions(location)
        if _ACTIVITIES[kind].available_at(location)
    )


@dataclass
class RoutineActions:
    """Resolve daily attempts, pending work and the actor's resulting obligations."""

    world: WorldState
    event_log: EventLog
    pending_actions: dict[str, PendingAction]
    focal_id: str
    on_validation: Callable[[Event, bool], None] | None = None
    on_result: Callable[[ActionResult], None] | None = None
    action_count: int = 0

    def mara_view(self) -> AgentView:
        """Construct the same agent-safe shape used at Mara's decision seam."""
        mara = self.world.agents[self.focal_id]
        valid_actions = autonomous_day_mara_valid_actions(mara.location)
        return AgentView.from_actor(
            mara,
            tick=self.world.tick,
            reachable_destinations=tuple(
                self.world.travel_graph.get(mara.location, ())
            ),
            work_action_available="work" in valid_actions,
            valid_actions=valid_actions,
            supported_actions=_supported_actions(mara.location),
            household_action_available="household" in valid_actions,
        )

    def handlers(self) -> dict[str, DayWorkHandler]:
        return {activity.handler: self.complete for activity in _ACTIVITIES.values()}

    def append_mara_result(
        self,
        *,
        action_id: str,
        attempt_event_id: str,
        action_kind: str,
        outcome: Event,
        status: str,
        reason: str | None = None,
    ) -> ActionResult:
        result = ActionResult(
            action_id=action_id,
            attempt_event_id=attempt_event_id,
            outcome_event_id=outcome.event_id,
            actor_id=self.focal_id,
            action_kind=action_kind,
            status=status,
            resolved_tick=outcome.tick,
            reason=reason,
        )
        self.world.agents[self.focal_id].action_results.append(result)
        if self.on_result is not None:
            self.on_result(result)
        return result

    def register_fulfilled_obligation_requirement(
        self,
        *,
        mara: AgentState,
        pending: PendingAction,
        result: ActionResult,
        obligation: str,
    ) -> None:
        rule = AUTONOMOUS_DAY_MARA_ACTION_CONTINUITY_RULES.get(pending.attempt.kind)
        if (
            rule is None
            or rule.retention != "fulfilled_obligation_requirement"
            or rule.obligation != obligation
            or result.status != "completed"
            or result.action_kind != pending.attempt.kind
            or result.action_id != pending.action_id
            or result.attempt_event_id != pending.attempt_event_id
        ):
            raise RuntimeError(
                "action does not match its fulfilled-obligation continuity rule"
            )
        if not mara.action_history or mara.action_history[-1] != pending.attempt:
            raise RuntimeError(
                "fulfilled obligation action is not the latest Mara attempt"
            )
        if any(
            requirement.action_id == result.action_id
            for requirement in mara.continuity_requirements
        ):
            raise RuntimeError("action already has a continuity requirement")
        mara.continuity_requirements = (
            *mara.continuity_requirements,
            ActionContinuityRequirement(
                requirement_id=f"continuity-{result.action_id}",
                action_id=result.action_id,
                attempt_event_id=result.attempt_event_id,
                action_history_index=len(mara.action_history) - 1,
                attempt=pending.attempt,
                result=result,
                reason="fulfilled_obligation",
                state_field="obligations",
                state_value=obligation,
                lifecycle="through_selected_decision",
            ),
        )

    def reject_mara_attempt(
        self,
        attempt: ActionAttempt,
        attempted: Event,
        reason: str,
    ) -> None:
        rejected = self.event_log.record(
            tick=attempted.tick,
            kind="action_rejected",
            actor_id=self.focal_id,
            action_id=attempted.action_id,
            caused_by=(attempted.event_id,),
            details={"reason": reason},
        )
        self.append_mara_result(
            action_id=attempted.action_id or "",
            attempt_event_id=attempted.event_id,
            action_kind=attempt.kind,
            outcome=rejected,
            status="rejected",
            reason=reason,
        )

    def _rejection_reason(self, mara: AgentState, attempt: ActionAttempt) -> str | None:
        activity = _ACTIVITIES.get(attempt.kind)
        if (
            activity is None
            or attempt.kind not in AUTONOMOUS_DAY_MARA_ACTION_CONTINUITY_RULES
        ):
            return "action is not available in the autonomous-day composition"
        if error := action_parameter_shape_error(attempt.kind, attempt.parameters):
            return error
        if not activity.available_at(mara.location):
            return activity.rejection
        if attempt.kind == "travel":
            destination = attempt.parameters.get("destination")
            if not isinstance(destination, str) or not self.world.can_travel(
                mara.location, destination
            ):
                return "travel destination is not reachable from Mara's location"
        return None

    def resolve_mara_attempt(
        self,
        attempt: ActionAttempt,
        context: DayWorkContext,
        decision: EligibleDecision,
        *,
        safe_failure: bool,
    ) -> None:
        if attempt.actor_id != self.focal_id:
            raise ValueError("Mara harness attempted an action for another actor")
        self.action_count += 1
        action_id = f"autonomous-day-mara-action-{self.action_count:04d}"
        attempted = self.event_log.record(
            tick=context.current.total_minutes,
            kind="action_attempted",
            actor_id=self.focal_id,
            action_id=action_id,
            details={
                "action_kind": attempt.kind,
                "decision_explanation": attempt.explanation,
            },
        )
        mara = self.world.agents[self.focal_id]
        mara.last_attempt = attempt
        mara.action_history.append(attempt)
        reason = self._rejection_reason(mara, attempt)
        if self.on_validation is not None:
            self.on_validation(attempted, reason is None)
        if reason is not None:
            self.reject_mara_attempt(attempt, attempted, reason)
            return

        scheduled_rest = (
            not safe_failure
            and any(
                trigger.kind is DecisionTriggerKind.SCHEDULED_WAKE
                for trigger in decision.triggers
            )
            and mara.location == "home"
        )
        if attempt.kind == "wait" and not scheduled_rest:
            completed = self.event_log.record(
                tick=context.current.total_minutes,
                kind="wait_completed",
                actor_id=self.focal_id,
                action_id=action_id,
                caused_by=(attempted.event_id,),
                details={"location": mara.location},
            )
            self.append_mara_result(
                action_id=action_id,
                attempt_event_id=attempted.event_id,
                action_kind=attempt.kind,
                outcome=completed,
                status="completed",
            )
            return

        activity = _ACTIVITIES[attempt.kind]
        completion_time = context.current.plus_minutes(activity.duration_minutes)
        self.pending_actions[self.focal_id] = PendingAction(
            action_id=action_id,
            attempt_event_id=attempted.event_id,
            attempt=attempt,
            started_tick=context.current.total_minutes,
            completes_tick=completion_time.total_minutes,
        )
        context.schedule(
            ScheduledWork(
                item_id=f"{action_id}-{activity.item_suffix}",
                due_time=completion_time,
                phase=TemporalPhase.ACTION_COMPLETION,
                kind=activity.handler,
            )
        )

    def complete(self, work: ScheduledWork, context: DayWorkContext) -> None:
        pending = self.pending_actions[self.focal_id]
        activity = _ACTIVITIES[pending.attempt.kind]
        mara = self.world.agents[self.focal_id]
        if (
            pending.completes_tick != context.current.total_minutes
            or work.kind != activity.handler
            or not activity.available_at(mara.location)
        ):
            raise RuntimeError("Mara activity was released in an invalid state")
        if pending.attempt.kind == "travel":
            destination = pending.attempt.parameters["destination"]
            if not isinstance(destination, str):
                raise RuntimeError("Mara travel is missing its destination")
            mara.location = destination
            details = {"destination": destination}
        else:
            details = {
                "location": mara.location,
                "duration_minutes": activity.duration_minutes,
            }
        del self.pending_actions[self.focal_id]
        completed = self.event_log.record(
            tick=context.current.total_minutes,
            kind=activity.event_kind,
            actor_id=self.focal_id,
            action_id=pending.action_id,
            caused_by=(pending.attempt_event_id,),
            details=details,
        )
        result = self.append_mara_result(
            action_id=pending.action_id,
            attempt_event_id=pending.attempt_event_id,
            action_kind=pending.attempt.kind,
            outcome=completed,
            status="completed",
        )
        rule = AUTONOMOUS_DAY_MARA_ACTION_CONTINUITY_RULES[pending.attempt.kind]
        if rule.obligation is not None and rule.obligation in mara.obligations:
            mara.obligations = tuple(
                item for item in mara.obligations if item != rule.obligation
            )
            self.register_fulfilled_obligation_requirement(
                mara=mara, pending=pending, result=result, obligation=rule.obligation
            )
        context.request_decision(
            actor_id=self.focal_id,
            due_time=context.current,
            trigger=DecisionTrigger(
                kind=DecisionTriggerKind.ACTION_RESULT,
                source_id=completed.event_id,
            ),
        )
