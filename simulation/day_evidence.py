"""Dispatch provenance for a completed or interrupted day."""

from __future__ import annotations

from dataclasses import dataclass, field

from simulation.actions import ActionAttempt, ActionResult
from simulation.agents import PolicyDecisionRecord
from simulation.agents.journal import DecisionJournal
from simulation.events import Event, EventLog
from simulation.runtime.eligibility import EligibleDecision
from simulation.runtime.scheduling import ScheduledWork
from simulation.world import WorldState


@dataclass
class DayEvidence:
    """Link completed dispatches to their artifacts and bound private evidence."""

    world: WorldState
    event_log: EventLog
    journal: DecisionJournal
    understanding_transitions: list[dict[str, object]] = field(default_factory=list)
    dispatch_history_checkpoints: dict[
        int, tuple[frozenset[str], frozenset[str], frozenset[str], int]
    ] = field(default_factory=dict)
    committed_objective_dispatches: dict[tuple[str, str], dict[str, object]] = field(
        default_factory=dict
    )
    committed_model_decision_dispatches: dict[str, dict[str, object]] = field(
        default_factory=dict
    )
    decision_record_ids_by_scheduled_work_id: dict[str, str] = field(
        default_factory=dict
    )

    def retain_choice(
        self,
        decision: EligibleDecision,
        attempt: ActionAttempt,
        record: PolicyDecisionRecord,
    ) -> None:
        self.journal.preflight(record, attempt)
        self.journal.retain((*self.journal.records, record))
        self.decision_record_ids_by_scheduled_work_id[decision.scheduled_work_id] = (
            record.decision_id
        )

    def record_validation(self, attempted: Event, accepted: bool) -> None:
        record = self.journal.records[-1]
        self.journal.link_latest(
            record.linked_to(
                attempt_event_id=attempted.event_id,
                action_id=attempted.action_id or "",
                validation_status="accepted" if accepted else "rejected",
            )
        )

    def record_result(self, result: ActionResult) -> None:
        self.journal.resolve(result, required=True)

    def checkpoint_objective_history(
        self,
        sequence: int,
        work: ScheduledWork,
    ) -> None:
        """Remember the objective boundary before a dispatch may mutate it."""
        del work
        self.dispatch_history_checkpoints[sequence] = (
            frozenset(event.event_id for event in self.event_log.events),
            frozenset(
                observation.observation_id
                for observation in self.event_log.observations
            ),
            frozenset(
                result.action_id
                for actor in self.world.agents.values()
                for result in actor.action_results
            ),
            len(self.understanding_transitions),
        )

    def record_committed_objective_dispatch(
        self,
        sequence: int,
        work: ScheduledWork,
    ) -> None:
        """Link newly created objective evidence to its successful dispatch."""
        event_ids, observation_ids, action_ids, transition_count = (
            self.dispatch_history_checkpoints[sequence]
        )
        dispatch = {
            "sequence": sequence,
            "phase": work.phase.name.lower(),
        }
        new_artifacts = [
            *(
                ("event", event.event_id)
                for event in self.event_log.events
                if event.event_id not in event_ids
            ),
            *(
                ("observation", observation.observation_id)
                for observation in self.event_log.observations
                if observation.observation_id not in observation_ids
            ),
            *(
                ("action_result", result.action_id)
                for actor in self.world.agents.values()
                for result in actor.action_results
                if result.action_id not in action_ids
            ),
            *(
                ("understanding_transition", str(transition["trace_id"]))
                for transition in self.understanding_transitions[transition_count:]
            ),
        ]
        self.committed_objective_dispatches.update(
            {artifact: dispatch for artifact in new_artifacts}
        )
        decision_record_id = self.decision_record_ids_by_scheduled_work_id.get(
            work.item_id
        )
        if decision_record_id is not None:
            self.committed_model_decision_dispatches[decision_record_id] = dispatch
