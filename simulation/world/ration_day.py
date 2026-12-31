"""World access and resolution rules for the ration-office scenario."""

from __future__ import annotations

from dataclasses import dataclass, field

from simulation.actions import (
    ACTION_KINDS,
    ActionAttempt,
    ActionResult,
    PendingAction,
    unexpected_parameter_error,
)
from simulation.agents import AgentView, validate_private_decision_record_retention
from simulation.agents.journal import DecisionJournal
from simulation.events import Event, EventLog
from simulation.world import DiaryEntry, PhysicalDiary, WorldState
from simulation.world.ration_delivery import RationDelivery
from simulation.world.ration_rules import SimulationRules


@dataclass
class RationDayActions:
    """Validate attempts and commit their immediate or scheduled consequences."""

    world: WorldState
    rules: SimulationRules
    log: EventLog
    journal: DecisionJournal
    delivery: RationDelivery
    pending: dict[str, PendingAction] = field(default_factory=dict)
    results: list[ActionResult] = field(default_factory=list)
    _action_count: int = 0

    def accessible_diary(self, agent_id: str) -> PhysicalDiary | None:
        agent = self.world.agents[agent_id]
        return next(
            (
                diary
                for diary in self.world.diaries.values()
                if diary.possessor_id == agent_id
                or (diary.possessor_id is None and diary.location == agent.location)
            ),
            None,
        )

    def agent_view(self, agent_id: str) -> AgentView:
        """Project the actor's current access and delivered experience."""
        if agent_id not in self.world.agents:
            raise ValueError(f"unknown agent_id: {agent_id}")
        agent = self.world.agents[agent_id]
        diary = self.accessible_diary(agent_id)
        return AgentView.from_actor(
            agent,
            tick=self.world.tick,
            accessible_diary_id=diary.object_id if diary is not None else None,
            accessible_diary_entries=diary.known_entries() if diary is not None else (),
            consultable_official_record_ids=(
                (self.rules.official_record_artifact_id,)
                if agent.location == self.rules.official_record_access_location
                and self.rules.official_record_artifact_id
                == self.world.institution.official_record.artifact_id
                else ()
            ),
            reachable_destinations=tuple(
                self.world.travel_graph.get(agent.location, ())
            ),
            work_action_available=agent.location == self.rules.work_location,
            allocation_action_available=(
                agent.location == self.rules.allocation_location
            ),
            valid_actions=tuple(sorted(ACTION_KINDS)),
        )

    def _record_rejection(
        self, *, attempted: Event, actor_id: str, reason: str
    ) -> Event:
        rejected = self.log.record(
            tick=self.world.tick,
            kind="action_rejected",
            actor_id=actor_id,
            action_id=attempted.action_id,
            caused_by=(attempted.event_id,),
            details={"reason": reason},
        )
        self._append_action_result(
            ActionResult(
                action_id=attempted.action_id or "",
                attempt_event_id=attempted.event_id,
                outcome_event_id=rejected.event_id,
                actor_id=actor_id,
                action_kind=attempted.details["action_kind"],
                status="rejected",
                resolved_tick=self.world.tick,
                reason=reason,
            )
        )
        return rejected

    def _append_action_result(self, result: ActionResult) -> None:
        self.results.append(result)
        actor = self.world.agents.get(result.actor_id)
        if actor is not None:
            actor.action_results.append(result)
        self.journal.resolve(result)

    def _record_completion(
        self, *, attempted: Event, outcome: Event, actor_id: str, action_kind: str
    ) -> None:
        self._append_action_result(
            ActionResult(
                action_id=attempted.action_id or "",
                attempt_event_id=attempted.event_id,
                outcome_event_id=outcome.event_id,
                actor_id=actor_id,
                action_kind=action_kind,
                status="completed",
                resolved_tick=self.world.tick,
            )
        )

    def _validate_speak(self, actor_id: str, attempt: ActionAttempt) -> str | None:
        proposition = attempt.parameters.get("proposition")
        if not isinstance(proposition, str) or not proposition.strip():
            return "speak requires a non-empty proposition"
        asserted_value = attempt.parameters.get("asserted_value")
        if not isinstance(asserted_value, int) or isinstance(asserted_value, bool):
            return "speak requires an integer asserted_value"
        evidence_ids = attempt.parameters.get("evidence_observation_ids")
        if (
            not isinstance(evidence_ids, (tuple, list))
            or not evidence_ids
            or any(not isinstance(item, str) or not item for item in evidence_ids)
        ):
            return "speak requires delivered evidence observation identifiers"
        if len(set(evidence_ids)) != len(evidence_ids):
            return "speak evidence observation identifiers must be unique"
        actor = self.world.agents[actor_id]
        delivered_ids = {
            observation.observation_id for observation in actor.observations
        }
        if not set(evidence_ids).issubset(delivered_ids):
            return "speak evidence must have been delivered to the actor"
        private_belief_id = attempt.parameters.get("private_belief_id")
        if private_belief_id is not None:
            belief = next(
                (
                    belief
                    for belief in actor.beliefs
                    if belief.belief_id == private_belief_id
                ),
                None,
            )
            if belief is None or belief.proposition != proposition:
                return "speak private belief must belong to the actor and proposition"
        pressure = attempt.parameters.get("pressure")
        if pressure is not None:
            if (
                not isinstance(pressure, (int, float))
                or isinstance(pressure, bool)
                or not 0 < pressure <= 1
            ):
                return "speak pressure must be greater than zero and at most one"
            pressure_reason = attempt.parameters.get("pressure_reason")
            if not isinstance(pressure_reason, str) or not pressure_reason.strip():
                return "speak pressure requires a non-empty reason"
        return None

    def _evidence_id_error(
        self,
        *,
        actor_id: str,
        value: object,
        label: str,
        required: bool,
    ) -> str | None:
        if value is None and not required:
            return None
        if (
            not isinstance(value, (tuple, list))
            or (required and not value)
            or any(not isinstance(item, str) or not item for item in value)
        ):
            return f"{label} must contain observation identifiers"
        if len(set(value)) != len(value):
            return f"{label} observation identifiers must be unique"
        delivered_ids = {
            observation.observation_id
            for observation in self.world.agents[actor_id].observations
        }
        if not set(value).issubset(delivered_ids):
            return f"{label} must have been delivered to the actor"
        return None

    def _validate_diary_write(
        self, actor_id: str, attempt: ActionAttempt
    ) -> str | None:
        proposition = attempt.parameters.get("proposition")
        if not isinstance(proposition, str) or not proposition.strip():
            return "diary write requires a non-empty proposition"
        asserted_value = attempt.parameters.get("asserted_value")
        if not isinstance(asserted_value, int) or isinstance(asserted_value, bool):
            return "diary write requires an integer asserted_value"
        evidence_ids = attempt.parameters.get("source_observation_ids")
        evidence_error = self._evidence_id_error(
            actor_id=actor_id,
            value=evidence_ids,
            label="diary sources",
            required=True,
        )
        if evidence_error is not None:
            return evidence_error
        actor = self.world.agents[actor_id]
        matches_belief = any(
            belief.proposition == proposition
            and belief.asserted_value == asserted_value
            and belief.source_observation_ids == tuple(evidence_ids)
            for belief in actor.beliefs
        )
        matching_trace = next(
            (
                trace
                for trace in actor.memory_traces
                if trace.proposition == proposition
                and trace.asserted_value == asserted_value
                and (trace.source_observation_id,) == tuple(evidence_ids)
            ),
            None,
        )
        matches_interpreted_claim = matching_trace is not None and any(
            claim.claim_id == matching_trace.interpreted_claim_id
            and claim.proposition == proposition
            and claim.asserted_value == asserted_value
            for claim in actor.interpreted_claims
        )
        if not matches_belief and not matches_interpreted_claim:
            return "diary perspective must match actor understanding and its sources"
        return None

    def resolve_attempt(self, attempt: ActionAttempt) -> Event:
        """Record and validate an attempt; consequences remain a separate event."""
        self._action_count += 1
        action_id = f"action-{self._action_count:04d}"
        attempted = self.log.record(
            tick=self.world.tick,
            kind="action_attempted",
            actor_id=attempt.actor_id,
            action_id=action_id,
            details={
                "action_kind": attempt.kind,
                "decision_explanation": attempt.decision_reason or attempt.explanation,
                **dict(attempt.parameters),
            },
        )
        actor = self.world.agents.get(attempt.actor_id)
        if actor is None:
            self._record_rejection(
                attempted=attempted,
                actor_id=attempt.actor_id,
                reason="action actor is not registered in the world",
            )
            return attempted
        actor.last_attempt = attempt
        actor.action_history.append(attempt)
        if attempt.kind not in ACTION_KINDS:
            self._record_rejection(
                attempted=attempted,
                actor_id=attempt.actor_id,
                reason="action kind is not available in this simulation",
            )
            return attempted
        parameter_error = unexpected_parameter_error(attempt.kind, attempt.parameters)
        if parameter_error is not None:
            self._record_rejection(
                attempted=attempted,
                actor_id=attempt.actor_id,
                reason=parameter_error,
            )
            return attempted
        if attempt.actor_id in self.pending:
            self._record_rejection(
                attempted=attempted,
                actor_id=attempt.actor_id,
                reason="another action is already in progress",
            )
            return attempted
        match attempt.kind:
            case "travel":
                self._travel(attempt, attempted)
            case "consult_official_record":
                self._consult_official_record(attempt, attempted)
            case "request_allocation":
                self._request_allocation(attempt, attempted)
            case "speak":
                self._speak(attempt, attempted)
            case "write_diary":
                self._write_diary(attempt, attempted)
            case "read_diary":
                self._read_diary(attempt, attempted)
            case "wait":
                self._wait(attempt, attempted)
            case "work":
                self._work(attempt, attempted)
        return attempted

    def _travel(self, attempt: ActionAttempt, attempted: Event) -> None:
        actor = self.world.agents[attempt.actor_id]
        action_id = attempted.action_id or ""
        destination = attempt.parameters.get("destination")
        if not isinstance(destination, str) or not self.world.can_travel(
            actor.location, destination
        ):
            self._record_rejection(
                attempted=attempted,
                actor_id=attempt.actor_id,
                reason="destination is not reachable from the current location",
            )
            return
        self.pending[attempt.actor_id] = PendingAction(
            action_id=action_id,
            attempt_event_id=attempted.event_id,
            attempt=attempt,
            started_tick=self.world.tick,
            completes_tick=self.world.tick + self.rules.travel_duration_ticks,
        )

    def _consult_official_record(
        self, attempt: ActionAttempt, attempted: Event
    ) -> None:
        actor = self.world.agents[attempt.actor_id]
        action_id = attempted.action_id or ""
        artifact_id = attempt.parameters.get("artifact_id")
        record = self.world.institution.official_record
        if actor.location != self.rules.official_record_access_location:
            self._record_rejection(
                attempted=attempted,
                actor_id=attempt.actor_id,
                reason=(
                    "consult_official_record requires presence at "
                    + self.rules.official_record_access_location
                ),
            )
        elif (
            artifact_id != self.rules.official_record_artifact_id
            or artifact_id != record.artifact_id
        ):
            self._record_rejection(
                attempted=attempted,
                actor_id=attempt.actor_id,
                reason="official record artifact is not available for consultation",
            )
        elif record.current_version is None:
            self._record_rejection(
                attempted=attempted,
                actor_id=attempt.actor_id,
                reason="official record has no current published version",
            )
        else:
            version = record.current_version
            publication_event = next(
                (
                    event
                    for event in reversed(self.log.events)
                    if event.kind
                    in {"official_record_published", "official_record_rewritten"}
                    and event.details.get("artifact_id") == version.artifact_id
                    and event.details.get("version_id") == version.version_id
                ),
                None,
            )
            if publication_event is None:
                self._record_rejection(
                    attempted=attempted,
                    actor_id=attempt.actor_id,
                    reason="official record version has no publication evidence",
                )
            else:
                consultation = self.log.record(
                    tick=self.world.tick,
                    kind="official_record_consulted",
                    actor_id=attempt.actor_id,
                    action_id=action_id,
                    caused_by=(attempted.event_id, publication_event.event_id),
                    details={
                        "artifact_id": version.artifact_id,
                        "version_id": version.version_id,
                        "period_id": version.period_id,
                        "entitlement_packets": version.entitlement_packets,
                        "previous_version_id": version.previous_version_id,
                        "publication_event_id": publication_event.event_id,
                    },
                )
                self._record_completion(
                    attempted=attempted,
                    outcome=consultation,
                    actor_id=attempt.actor_id,
                    action_kind=attempt.kind,
                )
                self.delivery.queued.append(
                    {
                        "delivery_tick": self.world.tick + 1,
                        "agent_id": attempt.actor_id,
                        "event_id": consultation.event_id,
                        "source": self.world.institution.display_name
                        + " public record",
                        "details": {
                            "evidence_kind": "official_record_version",
                            "artifact_id": version.artifact_id,
                            "version_id": version.version_id,
                            "period_id": version.period_id,
                            "proposition": "weekly_household_ration_entitlement_packets",
                            "asserted_value": version.entitlement_packets,
                            "previous_version_id": version.previous_version_id,
                            "publication_event_id": publication_event.event_id,
                        },
                    }
                )

    def _request_allocation(self, attempt: ActionAttempt, attempted: Event) -> None:
        actor = self.world.agents[attempt.actor_id]
        action_id = attempted.action_id or ""
        if actor.location != self.rules.allocation_location:
            self._record_rejection(
                attempted=attempted,
                actor_id=attempt.actor_id,
                reason=(
                    "request_allocation requires presence at "
                    + self.rules.allocation_location
                ),
            )
        else:
            requested = attempt.parameters.get("requested_units")
            evidence_error = self._evidence_id_error(
                actor_id=attempt.actor_id,
                value=attempt.parameters.get("evidence_observation_ids"),
                label="request evidence",
                required=False,
            )
            if evidence_error is not None:
                self._record_rejection(
                    attempted=attempted,
                    actor_id=attempt.actor_id,
                    reason=evidence_error,
                )
            elif (
                not isinstance(requested, int)
                or isinstance(requested, bool)
                or requested <= 0
            ):
                self._record_rejection(
                    attempted=attempted,
                    actor_id=attempt.actor_id,
                    reason="requested_units must be a positive integer",
                )
            else:
                available_before = self.world.resource.allocatable_units
                granted = min(requested, available_before)
                self.world.resource.granted_units += granted
                outcome = self.log.record(
                    tick=self.world.tick,
                    kind="allocation_resolved",
                    actor_id=self.world.institution.institution_id,
                    action_id=action_id,
                    caused_by=(attempted.event_id,),
                    details={
                        "resource_id": self.rules.resource_id,
                        "requested_units": requested,
                        "granted_units": granted,
                        "unfilled_units": requested - granted,
                        "objective_allocatable_before": available_before,
                        "committed_units": self.world.resource.committed_units,
                        "recipient_id": attempt.actor_id,
                    },
                )
                self._record_completion(
                    attempted=attempted,
                    outcome=outcome,
                    actor_id=attempt.actor_id,
                    action_kind=attempt.kind,
                )
                self.delivery.queued.append(
                    {
                        "delivery_tick": self.world.tick + 1,
                        "agent_id": attempt.actor_id,
                        "event_id": outcome.event_id,
                        "source": "allocation counter handover",
                        "resource_id": self.rules.resource_id,
                        "details": {
                            "evidence_kind": "allocation_outcome",
                            "resource_id": self.rules.resource_id,
                            "granted_units": granted,
                            "unfilled_units": requested - granted,
                        },
                    }
                )
                for observer_id, observer in self.world.agents.items():
                    if (
                        observer_id == attempt.actor_id
                        or observer.location != actor.location
                    ):
                        continue
                    self.delivery.queued.append(
                        {
                            "delivery_tick": self.world.tick + 1,
                            "agent_id": observer_id,
                            "event_id": attempted.event_id,
                            "source": "visible allocation-counter activity",
                            "details": {
                                "evidence_kind": "visible_allocation_request",
                                "actor_id": attempt.actor_id,
                                "requested_units": requested,
                            },
                        }
                    )

    def _speak(self, attempt: ActionAttempt, attempted: Event) -> None:
        actor = self.world.agents[attempt.actor_id]
        action_id = attempted.action_id or ""
        validation_error = self._validate_speak(attempt.actor_id, attempt)
        if validation_error is not None:
            self._record_rejection(
                attempted=attempted,
                actor_id=attempt.actor_id,
                reason=validation_error,
            )
        else:
            evidence_ids = attempt.parameters["evidence_observation_ids"]
            statement = self.log.record(
                tick=self.world.tick,
                kind="public_statement_made",
                actor_id=attempt.actor_id,
                action_id=action_id,
                caused_by=(attempted.event_id,),
                details={
                    "proposition": attempt.parameters.get("proposition"),
                    "asserted_value": attempt.parameters.get("asserted_value"),
                    "private_belief_id": attempt.parameters.get("private_belief_id"),
                    "evidence_observation_ids": tuple(evidence_ids),
                    "pressure_reason": attempt.parameters.get("pressure_reason"),
                },
            )
            self._record_completion(
                attempted=attempted,
                outcome=statement,
                actor_id=attempt.actor_id,
                action_kind=attempt.kind,
            )
            for observer_id, observer in self.world.agents.items():
                if (
                    observer_id == attempt.actor_id
                    or observer.location != actor.location
                ):
                    continue
                pressure_level = attempt.parameters.get("pressure")
                is_pressure = (
                    isinstance(pressure_level, (int, float))
                    and not isinstance(pressure_level, bool)
                    and pressure_level > 0
                )
                perceived_details = {
                    "evidence_kind": (
                        "social_pressure" if is_pressure else "public_statement"
                    ),
                    "actor_id": attempt.actor_id,
                    "proposition": attempt.parameters.get("proposition"),
                    "asserted_value": attempt.parameters.get("asserted_value"),
                }
                if is_pressure:
                    perceived_details.update(
                        {
                            "pressure": pressure_level,
                            "reason": attempt.parameters.get("pressure_reason"),
                        }
                    )
                self.delivery.queued.append(
                    {
                        "delivery_tick": self.world.tick + 1,
                        "agent_id": observer_id,
                        "event_id": statement.event_id,
                        "source": actor.display_name,
                        "details": perceived_details,
                    }
                )

    def _write_diary(self, attempt: ActionAttempt, attempted: Event) -> None:
        actor = self.world.agents[attempt.actor_id]
        action_id = attempted.action_id or ""
        object_id = attempt.parameters.get("object_id")
        diary = (
            self.world.diaries.get(object_id) if isinstance(object_id, str) else None
        )
        if diary is None or self.accessible_diary(actor.agent_id) is not diary:
            self._record_rejection(
                attempted=attempted,
                actor_id=attempt.actor_id,
                reason="write_diary requires physical access to the diary",
            )
        elif (
            validation_error := self._validate_diary_write(attempt.actor_id, attempt)
        ) is not None:
            self._record_rejection(
                attempted=attempted,
                actor_id=attempt.actor_id,
                reason=validation_error,
            )
        else:
            self.pending[attempt.actor_id] = PendingAction(
                action_id=action_id,
                attempt_event_id=attempted.event_id,
                attempt=attempt,
                started_tick=self.world.tick,
                completes_tick=self.world.tick + self.rules.diary_write_duration_ticks,
            )

    def _read_diary(self, attempt: ActionAttempt, attempted: Event) -> None:
        actor = self.world.agents[attempt.actor_id]
        action_id = attempted.action_id or ""
        object_id = attempt.parameters.get("object_id")
        diary = (
            self.world.diaries.get(object_id) if isinstance(object_id, str) else None
        )
        entry_id = attempt.parameters.get("entry_id")
        retained_entry = (
            next((entry for entry in diary.entries if entry.entry_id == entry_id), None)
            if diary is not None
            else None
        )
        if diary is None or self.accessible_diary(actor.agent_id) is not diary:
            reason = "read_diary requires physical access to the diary"
        elif retained_entry is None:
            reason = "read_diary requires an existing entry"
        else:
            reason = None
        if reason is not None:
            self._record_rejection(
                attempted=attempted,
                actor_id=attempt.actor_id,
                reason=reason,
            )
        else:
            self.pending[attempt.actor_id] = PendingAction(
                action_id=action_id,
                attempt_event_id=attempted.event_id,
                attempt=attempt,
                started_tick=self.world.tick,
                completes_tick=self.world.tick + self.rules.diary_read_duration_ticks,
            )

    def _wait(self, attempt: ActionAttempt, attempted: Event) -> None:
        actor = self.world.agents[attempt.actor_id]
        action_id = attempted.action_id or ""
        outcome = self.log.record(
            tick=self.world.tick,
            kind="wait_completed",
            actor_id=attempt.actor_id,
            action_id=action_id,
            caused_by=(attempted.event_id,),
            details={"location": actor.location},
        )
        self._record_completion(
            attempted=attempted,
            outcome=outcome,
            actor_id=attempt.actor_id,
            action_kind=attempt.kind,
        )

    def _work(self, attempt: ActionAttempt, attempted: Event) -> None:
        actor = self.world.agents[attempt.actor_id]
        action_id = attempted.action_id or ""
        if actor.location != self.rules.work_location:
            self._record_rejection(
                attempted=attempted,
                actor_id=attempt.actor_id,
                reason="work requires presence at " + self.rules.work_location,
            )
        else:
            self.pending[attempt.actor_id] = PendingAction(
                action_id=action_id,
                attempt_event_id=attempted.event_id,
                attempt=attempt,
                started_tick=self.world.tick,
                completes_tick=self.world.tick + self.rules.work_duration_ticks,
            )

    def complete_due_actions(self) -> tuple[Event, ...]:
        completed: list[Event] = []
        due = sorted(
            (
                pending
                for pending in self.pending.values()
                if pending.completes_tick <= self.world.tick
            ),
            key=lambda pending: pending.action_id,
        )
        for pending in due:
            actor = self.world.agents[pending.attempt.actor_id]
            result = ActionResult(
                action_id=pending.action_id,
                attempt_event_id=pending.attempt_event_id,
                outcome_event_id=f"event-{len(self.log.events) + 1:04d}",
                actor_id=actor.agent_id,
                action_kind=pending.attempt.kind,
                status="completed",
                resolved_tick=self.world.tick,
            )
            validate_private_decision_record_retention(
                self.journal.resolved_with(result)
            )
            if pending.attempt.kind == "travel":
                origin = actor.location
                destination = pending.attempt.parameters["destination"]
                actor.location = destination
                completed.append(
                    self.log.record(
                        tick=self.world.tick,
                        kind="travel_completed",
                        actor_id=actor.agent_id,
                        action_id=pending.action_id,
                        caused_by=(pending.attempt_event_id,),
                        details={"origin": origin, "destination": destination},
                    )
                )
            elif pending.attempt.kind == "work":
                completed.append(
                    self.log.record(
                        tick=self.world.tick,
                        kind="work_completed",
                        actor_id=actor.agent_id,
                        action_id=pending.action_id,
                        caused_by=(pending.attempt_event_id,),
                        details={"location": actor.location},
                    )
                )
            elif pending.attempt.kind == "write_diary":
                diary = self.world.diaries[pending.attempt.parameters["object_id"]]
                entry = DiaryEntry(
                    entry_id=f"entry-{len(diary.entries) + 1:04d}",
                    author_id=actor.agent_id,
                    proposition=pending.attempt.parameters["proposition"],
                    asserted_value=pending.attempt.parameters["asserted_value"],
                    source_observation_ids=tuple(
                        pending.attempt.parameters["source_observation_ids"]
                    ),
                    started_tick=pending.started_tick,
                    completed_tick=self.world.tick,
                )
                diary.entries = diary.entries + (entry,)
                completed.append(
                    self.log.record(
                        tick=self.world.tick,
                        kind="diary_write_completed",
                        actor_id=actor.agent_id,
                        action_id=pending.action_id,
                        caused_by=(pending.attempt_event_id,),
                        details={
                            "object_id": diary.object_id,
                            "entry_id": entry.entry_id,
                            "proposition": entry.proposition,
                            "asserted_value": entry.asserted_value,
                            "source_observation_ids": entry.source_observation_ids,
                            "started_tick": entry.started_tick,
                            "completed_tick": entry.completed_tick,
                        },
                    )
                )
            elif pending.attempt.kind == "read_diary":
                diary = self.world.diaries[pending.attempt.parameters["object_id"]]
                entry = next(
                    entry
                    for entry in diary.entries
                    if entry.entry_id == pending.attempt.parameters["entry_id"]
                )
                completed.append(
                    self.log.record(
                        tick=self.world.tick,
                        kind="diary_read_completed",
                        actor_id=actor.agent_id,
                        action_id=pending.action_id,
                        caused_by=(pending.attempt_event_id,),
                        details={
                            "object_id": diary.object_id,
                            "entry_id": entry.entry_id,
                            "proposition": entry.proposition,
                            "asserted_value": entry.asserted_value,
                            "source_observation_ids": entry.source_observation_ids,
                            "started_tick": entry.started_tick,
                            "completed_tick": entry.completed_tick,
                            "read_tick": self.world.tick,
                        },
                    )
                )
            outcome = completed[-1]
            if outcome.event_id != result.outcome_event_id:
                raise RuntimeError("predicted completion event identity changed")
            self._append_action_result(result)
            del self.pending[actor.agent_id]
        return tuple(completed)
