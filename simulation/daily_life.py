"""One accelerated run and its actor decision ports."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from simulation.actions import ActionResult, PendingAction
from simulation.agents import (
    AgentView,
    DecisionPolicy,
    DecisionRecordSource,
    PolicyDecisionRecord,
    TransitStatementDecisionPolicy,
    choose_for_actor,
)
from simulation.day_evidence import DayEvidence
from simulation.events import Event, EventLog, Observation
from simulation.runtime.dispatcher import (
    AcceleratedDayRuntime,
    DayRunSummary,
    DayWorkContext,
)
from simulation.runtime.eligibility import EligibleDecision
from simulation.runtime.scheduling import TemporalPhase
from simulation.world import WorldState
from simulation.world.routine import RoutineActions
from simulation.world.transit import TransitService

MaraDecisionCallback = Callable[[EligibleDecision, AgentView], None]


@dataclass
class AutonomousDay:
    """One world, event history, and accelerated-day executor."""

    world: WorldState
    runtime: AcceleratedDayRuntime
    _event_log: EventLog
    _pending_actions: dict[str, PendingAction]
    evidence: DayEvidence
    focal_id: str
    _mara_harness_configured: bool
    _mara_provider_kind: str | None
    _replay_build_options: Mapping[str, object]

    @property
    def events(self) -> tuple[Event, ...]:
        return self._event_log.events

    @property
    def observations(self) -> tuple[Observation, ...]:
        return self._event_log.observations

    @property
    def pending_action_count(self) -> int:
        return len(self._pending_actions)

    @property
    def private_decision_records(self) -> tuple[PolicyDecisionRecord, ...]:
        """Return inspector-only model evidence, never objective history."""
        return self.evidence.journal.records

    @property
    def private_decision_records_bytes(self) -> int:
        return self.evidence.journal.retained_bytes

    @property
    def peak_retained_private_decision_records_bytes(self) -> int:
        """Return the largest retained private-evidence footprint this run saw."""
        return self.evidence.journal.peak_bytes

    @property
    def mara_harness_configured(self) -> bool:
        return self._mara_harness_configured

    @property
    def mara_provider_kind(self) -> str | None:
        return self._mara_provider_kind

    @property
    def replay_build_options(self) -> dict[str, object]:
        """Return the authored inputs required to replay this exact day."""

        return dict(self._replay_build_options)

    @property
    def understanding_transitions(self) -> tuple[dict[str, object], ...]:
        """Return inspector-only records of canonical understanding changes."""
        return tuple(self.evidence.understanding_transitions)

    def focal_result_phase(self, result: ActionResult) -> TemporalPhase:
        """Give presentation the phase of a visible consequence at a tied instant."""
        if result.actor_id != self.focal_id:
            raise ValueError("result does not belong to the focal actor")
        dispatch = self.evidence.committed_objective_dispatches.get(
            ("action_result", result.action_id)
        )
        if dispatch is None:
            return TemporalPhase.ACTION_COMPLETION
        return TemporalPhase[str(dispatch["phase"]).upper()]

    def run(self) -> DayRunSummary:
        return self.runtime.run()


@dataclass
class DayDecisions:
    """Pass one restricted view to the eligible actor and resolve its attempt."""

    world: WorldState
    evidence: DayEvidence
    routine: RoutineActions
    transit: TransitService
    focal_id: str
    coworker_id: str
    mara_policy: DecisionPolicy | None
    ilan_policy: TransitStatementDecisionPolicy
    on_mara_decision: MaraDecisionCallback | None

    def dispatch_actor_decision(
        self,
        decision: EligibleDecision,
        context: DayWorkContext,
    ) -> None:
        if decision.actor_id == self.coworker_id:
            attempt = self.ilan_policy.choose(self.transit.ilan_transit_view(decision))
            self.transit.resolve_ilan_transit_attempt(attempt, decision, context)
            return
        if decision.actor_id != self.focal_id:
            raise RuntimeError("autonomous day has no decision policy for actor")
        if self.on_mara_decision is not None:
            self.on_mara_decision(decision, self.routine.mara_view())
            return
        if self.mara_policy is None:
            raise RuntimeError("Mara decision was requested without a callback")
        view = self.routine.mara_view()
        attempt, record = choose_for_actor(self.mara_policy, view)
        if record is None and isinstance(self.mara_policy, DecisionRecordSource):
            raise RuntimeError("Mara harness produced no private decision record")
        if record is not None:
            self.evidence.retain_choice(decision, attempt, record)
        failed = record is not None and record.status == "failed"
        self.routine.resolve_mara_attempt(
            attempt, context, decision, safe_failure=failed
        )
        if record is not None and failed:
            context.request_safe_failure_retry(
                actor_id=self.focal_id,
                failure_id=record.decision_id,
            )
            return
        consumed_requirement_ids = {
            requirement.requirement_id for requirement in view.continuity_requirements
        }
        mara = self.world.agents[self.focal_id]
        mara.continuity_requirements = tuple(
            requirement
            for requirement in mara.continuity_requirements
            if requirement.requirement_id not in consumed_requirement_ids
            or requirement.state_value in mara.obligations
        )
