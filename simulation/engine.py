"""Ration-day wiring, phase adapters and the public step and run entry points."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from simulation.actions import ActionAttempt, ActionResult
from simulation.agents import (
    MAX_RETAINED_PRIVATE_DECISION_RECORD_BYTES,
    AgentView,
    DecisionPolicy,
    DiaryEntryKnowledge,
    PolicyDecisionRecord,
    choose_for_actor,
)
from simulation.agents.beliefs import Belief
from simulation.agents.journal import DecisionJournal
from simulation.agents.ration_understanding import RationUnderstanding
from simulation.events import (
    Event,
    EventLog,
    Observation,
    freeze_mapping,
    to_plain_data,
)
from simulation.runtime.dispatcher import AcceleratedDayRuntime, DayWorkContext
from simulation.runtime.eligibility import (
    DecisionTrigger,
    DecisionTriggerKind,
    EligibleDecision,
)
from simulation.runtime.scheduling import ScheduledWork, TemporalPhase
from simulation.runtime.time import SimulatedTime
from simulation.world import WorldState
from simulation.world.announcements import OfficeAnnouncements
from simulation.world.institutions import InstitutionDecisionPolicy
from simulation.world.ration_day import RationDayActions
from simulation.world.ration_delivery import RationDelivery
from simulation.world.ration_rules import SimulationRules


@dataclass(frozen=True)
class FocalSnapshot:
    tick: int
    location: str
    aim: str
    required_units: int
    held_units: int
    remaining_required_units: int
    current_action: str
    explanation: str
    new_observations: tuple[Observation, ...]
    new_action_results: tuple[ActionResult, ...]
    beliefs: tuple[Belief, ...]
    accessible_diary_entry_count: int
    diary_entries: tuple[DiaryEntryKnowledge, ...]


@dataclass(frozen=True)
class SimulationRuntimeFailureEvidence:
    """Private run-state evidence for one terminal failed advancement."""

    failure_type: str
    last_committed_tick: int
    failed_tick: int
    committed_snapshot_count: int
    event_count_at_failure: int
    observation_count_at_failure: int
    action_result_count_at_failure: int

    def to_data(self) -> dict[str, object]:
        return {
            "failure_type": self.failure_type,
            "last_committed_tick": self.last_committed_tick,
            "failed_tick": self.failed_tick,
            "committed_snapshot_count": self.committed_snapshot_count,
            "event_count_at_failure": self.event_count_at_failure,
            "observation_count_at_failure": self.observation_count_at_failure,
            "action_result_count_at_failure": self.action_result_count_at_failure,
        }


@dataclass
class _TickFrame:
    """Transient outputs shared only by phases at a single scenario tick."""

    delivered: tuple[Observation, ...]
    completed: tuple[Event, ...] = ()
    focal_attempt: ActionAttempt | None = None


class Simulation:
    """Advance objective state, agents, and a restricted focal projection one tick."""

    def __init__(
        self,
        *,
        world: WorldState,
        policies: Mapping[str, DecisionPolicy],
        institution_policy: InstitutionDecisionPolicy,
        rules: SimulationRules,
        focal_agent_id: str,
        max_ticks: int,
        completion_tick: int,
        scenario_configuration: Mapping[str, object],
    ) -> None:
        self.world = world
        self._policies = dict(policies)
        self.rules = rules
        self.focal_agent_id = focal_agent_id
        self.max_ticks = max_ticks
        self.completion_tick = completion_tick
        self.scenario_configuration = freeze_mapping(scenario_configuration)
        self._initial_tick = world.tick
        self._event_log = EventLog()
        self._journal = DecisionJournal(
            (
                rules.work_location,
                rules.allocation_location,
                rules.resource_id,
                rules.resource_proposition,
                rules.official_record_access_location,
                rules.official_record_artifact_id,
            )
        )
        self._snapshots: list[FocalSnapshot] = []
        self._delivery = RationDelivery(world, rules, self._event_log)
        self._actions = RationDayActions(
            world, rules, self._event_log, self._journal, self._delivery
        )
        self._office = OfficeAnnouncements(world, self._event_log, institution_policy)
        self._understanding = RationUnderstanding(
            world.agents,
            focal_agent_id,
            rules.allocation_location,
            rules.public_conformity_threshold,
        )
        self._runtime_failure: SimulationRuntimeFailureEvidence | None = None

        self._phases = {
            TemporalPhase.SCHEDULED_WORLD: self._apply_world_activity,
            TemporalPhase.ACTION_COMPLETION: self._finish_actions,
            TemporalPhase.OBSERVATION_DELIVERY: self._deliver_observations,
            TemporalPhase.UNDERSTANDING_UPDATE: self._prepare_decisions,
            TemporalPhase.PROJECTION: self._commit_snapshot,
        }
        self._runtime = AcceleratedDayRuntime(
            start=SimulatedTime(self.tick),
            # Ration decisions include the last playable tick. The agenda's
            # exclusive decision boundary is the next instant after that tick.
            duration_minutes=max_ticks - self.tick + 1,
            handlers={phase.name: handler for phase, handler in self._phases.items()},
            decision_handler=self._dispatch_decision,
        )
        self._schedule_tick(self._runtime.current.plus_minutes(1))

    @property
    def tick(self) -> int:
        return self.world.tick

    @property
    def events(self) -> tuple[Event, ...]:
        return self._event_log.events

    def observations_for(self, agent_id: str) -> tuple[Observation, ...]:
        return tuple(self.world.agents[agent_id].observations)

    @property
    def snapshots(self) -> tuple[FocalSnapshot, ...]:
        return tuple(self._snapshots)

    @property
    def decision_records(self) -> tuple[PolicyDecisionRecord, ...]:
        """Return inspector-only decision evidence, separate from objective history."""
        return self._journal.records

    @property
    def private_decision_records_bytes(self) -> int:
        return self._journal.retained_bytes

    @property
    def peak_private_decision_records_bytes(self) -> int:
        return self._journal.peak_bytes

    @property
    def maximum_private_decision_records_bytes(self) -> int:
        return MAX_RETAINED_PRIVATE_DECISION_RECORD_BYTES

    @property
    def runtime_failure(self) -> SimulationRuntimeFailureEvidence | None:
        return self._runtime_failure

    @property
    def is_complete(self) -> bool:
        if self._runtime_failure is not None:
            return False
        focal_work_completions = sum(
            1
            for event in self.events
            if event.kind == "work_completed" and event.actor_id == self.focal_agent_id
        )
        diary_was_read = any(
            event.kind == "diary_read_completed"
            and event.actor_id == self.focal_agent_id
            for event in self.events
        )
        archive_was_rechecked = any(
            event.kind == "official_record_consulted"
            and event.actor_id == self.focal_agent_id
            and any(
                read.kind == "diary_read_completed"
                and read.actor_id == self.focal_agent_id
                and read.tick < event.tick
                for read in self.events
            )
            for event in self.events
        )
        return (
            self.tick >= self.completion_tick
            and focal_work_completions >= 2
            and diary_was_read
            and archive_was_rechecked
        )

    def snapshot_at(self, tick: int) -> FocalSnapshot:
        if tick <= 0 or tick > len(self._snapshots):
            raise ValueError("snapshot tick has not been produced")
        return self._snapshots[tick - 1]

    def agent_view(self, agent_id: str) -> AgentView:
        return self._actions.agent_view(agent_id)

    def resolve_attempt(self, attempt: ActionAttempt) -> Event:
        return self._actions.resolve_attempt(attempt)

    def step(self) -> FocalSnapshot:
        if self._runtime_failure is not None:
            raise RuntimeError("simulation stopped after a runtime failure")
        if self.is_complete:
            raise RuntimeError("simulation scenario is complete")
        if self.tick >= self.max_ticks:
            raise RuntimeError("simulation has reached its configured tick limit")
        self._dispatch_through(self.tick + 1)
        return self._snapshots[-1]

    def run(self, max_ticks: int = 30) -> tuple[FocalSnapshot, ...]:
        if (
            not isinstance(max_ticks, int)
            or isinstance(max_ticks, bool)
            or max_ticks <= 0
        ):
            raise ValueError("max_ticks must be a positive integer")
        if self._runtime_failure is not None:
            raise RuntimeError("simulation stopped after a runtime failure")
        stop_tick = min(max_ticks, self.max_ticks)
        if self.tick < stop_tick and not self.is_complete:
            self._dispatch_through(stop_tick)
        return self.snapshots

    def _dispatch_through(self, limit: int) -> None:
        try:
            self._runtime.dispatch_through(SimulatedTime(limit))
        except Exception as error:
            self._runtime_failure = SimulationRuntimeFailureEvidence(
                failure_type=type(error).__name__,
                last_committed_tick=(
                    self._snapshots[-1].tick if self._snapshots else self._initial_tick
                ),
                failed_tick=self.tick,
                committed_snapshot_count=len(self._snapshots),
                event_count_at_failure=len(self.events),
                observation_count_at_failure=len(self._event_log.observations),
                action_result_count_at_failure=len(self._actions.results),
            )
            raise

    def _schedule_tick(self, due_time: SimulatedTime) -> None:
        # One short-scenario tick occupies a single agenda instant.
        # Understanding requests decisions only for actors free after completion.
        for phase in self._phases:
            self._runtime.schedule(
                ScheduledWork(
                    item_id=f"{phase.name}:{due_time.total_minutes}",
                    due_time=due_time,
                    phase=phase,
                    kind=phase.name,
                )
            )

    def _apply_world_activity(
        self, work: ScheduledWork, context: DayWorkContext
    ) -> None:
        self.world.tick = context.current.total_minutes
        self._frame = _TickFrame(delivered=self._office.apply())

    def _finish_actions(self, work: ScheduledWork, context: DayWorkContext) -> None:
        self._frame.completed = self._actions.complete_due_actions()

    def _deliver_observations(
        self, work: ScheduledWork, context: DayWorkContext
    ) -> None:
        self._frame.delivered += (
            self._delivery.completed(self._frame.completed) + self._delivery.due()
        )

    def _prepare_decisions(self, work: ScheduledWork, context: DayWorkContext) -> None:
        self._understanding.update(self._frame.delivered, self.tick)
        wake = DecisionTrigger(DecisionTriggerKind.SCHEDULED_WAKE, work.item_id)
        for agent_id in self._policies:
            if agent_id not in self._actions.pending:
                context.request_decision(
                    actor_id=agent_id, due_time=context.current, trigger=wake
                )

    def _dispatch_decision(
        self, decision: EligibleDecision, context: DayWorkContext
    ) -> None:
        agent_id = decision.actor_id
        if agent_id in self._actions.pending:
            return
        attempt, decision_record = choose_for_actor(
            self._policies[agent_id], self.agent_view(agent_id)
        )
        if decision_record is not None:
            self._journal.preflight(decision_record, attempt)
        attempted_event = self.resolve_attempt(attempt)
        if decision_record is not None:
            result = next(
                (
                    item
                    for item in reversed(self._actions.results)
                    if item.action_id == attempted_event.action_id
                ),
                None,
            )
            decision_record = decision_record.linked_to(
                attempt_event_id=attempted_event.event_id,
                action_id=attempted_event.action_id or "",
                validation_status=(
                    "rejected"
                    if result is not None and result.status == "rejected"
                    else "accepted"
                ),
            )
            if result is not None:
                decision_record = decision_record.resolved_with(result)
            self._journal.retain((*self.decision_records, decision_record))
        if agent_id == self.focal_agent_id:
            self._frame.focal_attempt = attempt

    def _commit_snapshot(self, work: ScheduledWork, context: DayWorkContext) -> None:
        focal_attempt = self._frame.focal_attempt
        focal = self.world.agents[self.focal_agent_id]
        focal_held_units = (
            focal.resource_holdings.get(focal.required_resource_id, 0)
            if focal.required_resource_id is not None
            else 0
        )
        accessible_diary = self._actions.accessible_diary(self.focal_agent_id)
        diary_entries = (
            accessible_diary.known_entries() if accessible_diary is not None else ()
        )
        if focal_attempt is None:
            pending = self._actions.pending.get(self.focal_agent_id)
            current_action = pending.attempt.explanation if pending else "wait"
            explanation = (
                (pending.attempt.decision_reason or pending.attempt.explanation)
                if pending
                else "No new action selected."
            )
        else:
            current_action = focal_attempt.explanation
            explanation = focal_attempt.decision_reason or focal_attempt.explanation
        snapshot = FocalSnapshot(
            tick=self.tick,
            location=focal.location,
            aim=focal.aim,
            required_units=focal.required_units,
            held_units=focal_held_units,
            remaining_required_units=max(0, focal.required_units - focal_held_units),
            current_action=current_action,
            explanation=explanation,
            new_observations=tuple(
                observation
                for observation in self._frame.delivered
                if observation.agent_id == self.focal_agent_id
            ),
            new_action_results=tuple(
                result
                for result in focal.action_results
                if result.resolved_tick == self.tick
            ),
            beliefs=tuple(focal.beliefs),
            accessible_diary_entry_count=(
                len(accessible_diary.entries) if accessible_diary is not None else 0
            ),
            diary_entries=diary_entries,
        )
        self._snapshots.append(snapshot)
        if not self.is_complete and self.tick < self.max_ticks:
            self._schedule_tick(context.current.plus_minutes(1))

    def history_data(self) -> dict[str, object]:
        """Return complete omniscient replay evidence as JSON-compatible data."""
        action_results = sorted(
            self._actions.results, key=lambda result: result.action_id
        )
        return {
            "configuration": {
                "seed": self.world.seed,
                "max_ticks": self.max_ticks,
                "completion_tick": self.completion_tick,
                "focal_agent_id": self.focal_agent_id,
                "scenario": to_plain_data(self.scenario_configuration),
            },
            "official_record": self.world.institution.official_record.to_data(),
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
                for event in self._event_log.events
            ],
            "observations": [
                {
                    "observation_id": observation.observation_id,
                    "agent_id": observation.agent_id,
                    "event_id": observation.event_id,
                    "source": observation.source,
                    "delivery_tick": observation.delivery_tick,
                    "details": to_plain_data(observation.details),
                }
                for observation in self._event_log.observations
            ],
            "action_results": [
                {
                    "action_id": result.action_id,
                    "attempt_event_id": result.attempt_event_id,
                    "outcome_event_id": result.outcome_event_id,
                    "actor_id": result.actor_id,
                    "action_kind": result.action_kind,
                    "status": result.status,
                    "resolved_tick": result.resolved_tick,
                    "reason": result.reason,
                }
                for result in action_results
            ],
            "agent_resource_holdings": {
                agent_id: dict(agent.resource_holdings)
                for agent_id, agent in self.world.agents.items()
            },
            "belief_transitions": [
                {
                    "transition_id": transition.transition_id,
                    "agent_id": transition.agent_id,
                    "tick": transition.tick,
                    "source_observation_id": transition.source_observation_id,
                    "belief_id": transition.belief_id,
                    "proposition": transition.proposition,
                    "asserted_value": transition.asserted_value,
                    "confidence": transition.confidence,
                    "context": transition.context,
                    "conflicts_with": list(transition.conflicts_with),
                }
                for transition in self._understanding.belief_transitions
            ],
            "stance_transitions": [
                {
                    "transition_id": transition.transition_id,
                    "agent_id": transition.agent_id,
                    "tick": transition.tick,
                    "context": transition.context,
                    "active": transition.active,
                    "proposition": transition.proposition,
                    "asserted_value": transition.asserted_value,
                    "source_claim_id": transition.source_claim_id,
                    "source_trace_id": transition.source_trace_id,
                    "source_observation_ids": list(transition.source_observation_ids),
                    "pressure_observation_id": (transition.pressure_observation_id),
                    "stance_selected_tick": transition.stance_selected_tick,
                }
                for transition in self._understanding.stance_transitions
            ],
            "agent_understanding": {
                agent_id: {
                    "memory_traces": [
                        {
                            "trace_id": trace.trace_id,
                            "source_observation_id": trace.source_observation_id,
                            "source_event_id": trace.source_event_id,
                            "source": trace.source,
                            "evidence_kind": trace.evidence_kind,
                            "interpreted_claim_id": trace.interpreted_claim_id,
                            "proposition": trace.proposition,
                            "asserted_value": trace.asserted_value,
                            "delivery_tick": trace.delivery_tick,
                            "period_id": trace.period_id,
                        }
                        for trace in agent.memory_traces
                    ],
                    "interpreted_claims": [
                        {
                            "claim_id": claim.claim_id,
                            "proposition": claim.proposition,
                            "asserted_value": claim.asserted_value,
                            "period_id": claim.period_id,
                            "origin_trace_id": claim.origin_trace_id,
                            "conflicts_with": list(claim.conflicts_with),
                        }
                        for claim in agent.interpreted_claims
                    ],
                    "contextual_stance": (
                        {
                            "context": agent.contextual_stance.context,
                            "proposition": agent.contextual_stance.proposition,
                            "asserted_value": agent.contextual_stance.asserted_value,
                            "source_claim_id": agent.contextual_stance.source_claim_id,
                            "source_trace_id": agent.contextual_stance.source_trace_id,
                            "source_observation_ids": list(
                                agent.contextual_stance.source_observation_ids
                            ),
                            "pressure_observation_id": (
                                agent.contextual_stance.pressure_observation_id
                            ),
                            "selected_tick": agent.contextual_stance.selected_tick,
                        }
                        if agent.contextual_stance is not None
                        else None
                    ),
                }
                for agent_id, agent in self.world.agents.items()
            },
        }

    def inspector_state(self) -> dict[str, object]:
        return {
            "tick": self.tick,
            "seed": self.world.seed,
            "agent_locations": {
                agent_id: agent.location
                for agent_id, agent in self.world.agents.items()
            },
            "agent_resource_holdings": {
                agent_id: dict(agent.resource_holdings)
                for agent_id, agent in self.world.agents.items()
            },
            "objective_resources": {
                "total_units": self.world.resource.total_units,
                "committed_units": self.world.resource.committed_units,
                "granted_units": self.world.resource.granted_units,
                "allocatable_units": self.world.resource.allocatable_units,
            },
            "diaries": {
                diary_id: {
                    "location": diary.location,
                    "possessor_id": diary.possessor_id,
                    "entries": [
                        {
                            "entry_id": entry.entry_id,
                            "author_id": entry.author_id,
                            "proposition": entry.proposition,
                            "asserted_value": entry.asserted_value,
                            "source_observation_ids": list(
                                entry.source_observation_ids
                            ),
                            "started_tick": entry.started_tick,
                            "completed_tick": entry.completed_tick,
                        }
                        for entry in diary.entries
                    ],
                }
                for diary_id, diary in self.world.diaries.items()
            },
        }
