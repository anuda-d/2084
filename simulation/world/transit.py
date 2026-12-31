"""Supporting work, transit news and testimony in the accelerated day."""

from __future__ import annotations

from dataclasses import dataclass, field

from simulation.actions import (
    ActionAttempt,
    ActionResult,
    PendingAction,
    action_parameter_shape_error,
)
from simulation.agents import TransitStatementView
from simulation.delivery import deliver
from simulation.events import Event, EventLog, Observation
from simulation.runtime.dispatcher import DayWorkContext, DayWorkHandler
from simulation.runtime.eligibility import (
    DecisionTrigger,
    DecisionTriggerKind,
    EligibleDecision,
)
from simulation.runtime.scheduling import ScheduledWork, TemporalPhase
from simulation.runtime.time import SimulatedTime
from simulation.world import WorldState

SUPPORTING_WORK_START = "autonomous_day_supporting_work_start"
_SUPPORTING_WORK_COMPLETION = "autonomous_day_supporting_work_completion"
INSTITUTIONAL_SERVICE_CHANGE = "autonomous_day_institutional_service_change"
_ILAN_TRANSIT_OBSERVATION_DELIVERY = "autonomous_day_ilan_transit_observation_delivery"
_ILAN_TESTIMONY_DELIVERY = "autonomous_day_ilan_testimony_delivery"
_MARA_TESTIMONY_UNDERSTANDING_UPDATE = (
    "autonomous_day_mara_testimony_understanding_update"
)
_TRANSIT_BULLETIN_DELIVERY = "autonomous_day_transit_bulletin_delivery"
_MARA_TRANSIT_UNDERSTANDING_UPDATE = "autonomous_day_mara_transit_understanding_update"
_ILAN_WORK_DURATION_MINUTES = 2 * 60
_ILAN_TRANSIT_OBSERVATION_LOCATIONS = frozenset({"workplace"})
_TRANSIT_BULLETIN_MINUTE = 11 * 60
_TRANSIT_BULLETIN_LOCATIONS = frozenset({"home"})


OFFICIAL_TRANSIT_NOTICE_PUBLICATION = "autonomous_day_official_transit_notice_publication"
_OFFICIAL_TRANSIT_NOTICE_DELIVERY = "autonomous_day_official_transit_notice_delivery"
_MARA_OFFICIAL_TRANSIT_UNDERSTANDING_UPDATE = (
    "autonomous_day_mara_official_transit_understanding_update"
)
INSTITUTIONAL_SERVICE_RECOVERY = "autonomous_day_institutional_service_recovery"

_TRANSIT_SERVICE_INTERVAL_ID = "day-0-workplace-home-evening"


@dataclass
class TransitService:
    """Apply service changes, local delivery and source-checked public statements."""

    world: WorldState
    event_log: EventLog
    pending_actions: dict[str, PendingAction]
    understanding_transitions: list[dict[str, object]]
    focal_id: str
    coworker_id: str
    focal_active: bool
    include_conflicting_transit_accounts: bool = False
    include_ilan_transit_source_delivery: bool = True
    official_transit_notice_events: dict[str, Event] = field(default_factory=dict)
    transit_change_events: dict[str, Event] = field(default_factory=dict)
    ilan_statement_events: dict[str, Event] = field(default_factory=dict)
    delivered_observations: dict[str, Observation] = field(default_factory=dict)

    def ilan_transit_view(self, decision: EligibleDecision) -> TransitStatementView:
        ilan = self.world.agents[self.coworker_id]
        mara = self.world.agents[self.focal_id]
        addressable_actor_ids = (
            (self.focal_id,) if ilan.location == mara.location == "workplace" else ()
        )
        return TransitStatementView(
            tick=self.world.tick,
            agent_id=ilan.agent_id,
            location=ilan.location,
            observations=tuple(ilan.observations),
            action_results=tuple(ilan.action_results),
            triggers=decision.triggers,
            addressable_actor_ids=addressable_actor_ids,
            valid_actions=("speak", "wait"),
        )

    def handlers(self) -> dict[str, DayWorkHandler]:
        return {
            SUPPORTING_WORK_START: self.start_supporting_work,
            _SUPPORTING_WORK_COMPLETION: self.complete_supporting_work,
            INSTITUTIONAL_SERVICE_CHANGE: self.change_transit_service,
            INSTITUTIONAL_SERVICE_RECOVERY: self.restore_transit_service,
            OFFICIAL_TRANSIT_NOTICE_PUBLICATION: self.publish_official_transit_notice,
            _OFFICIAL_TRANSIT_NOTICE_DELIVERY: self.deliver_official_transit_notice,
            _MARA_OFFICIAL_TRANSIT_UNDERSTANDING_UPDATE: self.update_mara_understanding,
            _ILAN_TRANSIT_OBSERVATION_DELIVERY: self.deliver_ilan_transit_observation,
            _ILAN_TESTIMONY_DELIVERY: self.deliver_ilan_testimony,
            _MARA_TESTIMONY_UNDERSTANDING_UPDATE: self.update_mara_understanding,
            _TRANSIT_BULLETIN_DELIVERY: self.deliver_transit_bulletin,
            _MARA_TRANSIT_UNDERSTANDING_UPDATE: self.update_mara_understanding,
        }

    def resolve_ilan_transit_attempt(
        self,
        attempt: ActionAttempt,
        decision: EligibleDecision,
        context: DayWorkContext,
    ) -> None:
        if attempt.actor_id != self.coworker_id:
            raise ValueError("Ilan policy attempted an action for another actor")
        ilan = self.world.agents[self.coworker_id]
        action_id = "autonomous-day-ilan-social-action-0001"
        details: dict[str, object] = {
            "action_kind": attempt.kind,
            "decision_explanation": attempt.explanation,
        }
        if attempt.kind == "speak":
            details.update(
                {
                    "recipient_id": self.focal_id,
                    "proposition": attempt.parameters.get("proposition"),
                    "asserted_value": attempt.parameters.get("asserted_value"),
                    "evidence_observation_ids": attempt.parameters.get(
                        "evidence_observation_ids"
                    ),
                }
            )
        attempted = self.event_log.record(
            tick=context.current.total_minutes,
            kind="action_attempted",
            actor_id=self.coworker_id,
            action_id=action_id,
            details=details,
        )
        ilan.last_attempt = attempt
        ilan.action_history.append(attempt)

        def reject_attempt(reason: str) -> None:
            rejected = self.event_log.record(
                tick=context.current.total_minutes,
                kind="action_rejected",
                actor_id=self.coworker_id,
                action_id=action_id,
                caused_by=(attempted.event_id,),
                details={"reason": reason},
            )
            ilan.action_results.append(
                ActionResult(
                    action_id=action_id,
                    attempt_event_id=attempted.event_id,
                    outcome_event_id=rejected.event_id,
                    actor_id=self.coworker_id,
                    action_kind=attempt.kind,
                    status="rejected",
                    resolved_tick=context.current.total_minutes,
                    reason=reason,
                )
            )

        if attempt.kind == "wait":
            if attempt.parameters:
                reject_attempt("invalid Ilan social action parameters")
                return
            completed = self.event_log.record(
                tick=context.current.total_minutes,
                kind="wait_completed",
                actor_id=self.coworker_id,
                action_id=action_id,
                caused_by=(attempted.event_id,),
                details={"location": ilan.location},
            )
            ilan.action_results.append(
                ActionResult(
                    action_id=action_id,
                    attempt_event_id=attempted.event_id,
                    outcome_event_id=completed.event_id,
                    actor_id=self.coworker_id,
                    action_kind=attempt.kind,
                    status="completed",
                    resolved_tick=context.current.total_minutes,
                )
            )
            return

        if attempt.kind != "speak":
            reject_attempt("unsupported Ilan social action kind")
            return
        if (
            set(attempt.parameters)
            != {
                "proposition",
                "asserted_value",
                "evidence_observation_ids",
            }
            or action_parameter_shape_error("speak", attempt.parameters) is not None
        ):
            reject_attempt("invalid Ilan social action parameters")
            return

        evidence_ids = attempt.parameters.get("evidence_observation_ids")
        evidence = (
            next(
                (
                    observation
                    for observation in ilan.observations
                    if observation.observation_id == evidence_ids[0]
                ),
                None,
            )
            if isinstance(evidence_ids, tuple) and len(evidence_ids) == 1
            else None
        )
        source_event = self.transit_change_events.get(
            "ilan-workplace-transit-observation-delivery"
        )
        evidence_triggered_decision = (
            evidence is not None
            and len(decision.triggers) == 1
            and decision.triggers[0].kind is DecisionTriggerKind.OBSERVATION_DELIVERED
            and decision.triggers[0].source_id == evidence.observation_id
        )
        mara = self.world.agents[self.focal_id]
        transit_claim_matches = evidence is not None and (
            evidence.details.get("service_interval_id")
            == _TRANSIT_SERVICE_INTERVAL_ID
            and evidence.details.get("asserted_status")
            == evidence.details.get("current_status")
            and evidence.details.get("proposition")
            == f"workplace-home tram service is {evidence.details.get('current_status')}"
            and evidence.details.get("asserted_value")
            == (1 if evidence.details.get("current_status") == "reduced" else 0)
        )
        valid = (
            evidence is not None
            and evidence_triggered_decision
            and evidence.agent_id == self.coworker_id
            and evidence.source == "workplace transit service terminal"
            and source_event is not None
            and evidence.event_id == source_event.event_id
            and source_event.kind == "transit_service_changed"
            and source_event.actor_id == self.world.institution.institution_id
            and evidence.details.get("evidence_kind")
            == "transit_service_status"
            and evidence.details.get("route") == "workplace-home"
            and evidence.details.get("current_status") in {"normal", "reduced"}
            and evidence.details.get("current_status")
            == source_event.details.get("current_status")
            and (
                transit_claim_matches
                if self.include_conflicting_transit_accounts
                else evidence.details.get("proposition")
                == "workplace-home tram service is reduced"
                and evidence.details.get("asserted_value") == 1
            )
            and attempt.parameters.get("proposition")
            == evidence.details.get("proposition")
            and attempt.parameters.get("asserted_value")
            == evidence.details.get("asserted_value")
            and ilan.location == mara.location == "workplace"
        )
        if not valid:
            reject_attempt(
                "statement lacks owned evidence or physical access"
            )
            return

        completed_details: dict[str, object] = {
            "recipient_id": self.focal_id,
            "proposition": attempt.parameters["proposition"],
            "asserted_value": attempt.parameters["asserted_value"],
            "evidence_observation_id": evidence.observation_id,
            "source_event_id": evidence.event_id,
        }
        if self.include_conflicting_transit_accounts:
            completed_details.update(
                {
                    "route": evidence.details["route"],
                    "service_interval_id": evidence.details[
                        "service_interval_id"
                    ],
                    "asserted_status": evidence.details["asserted_status"],
                }
            )
        completed = self.event_log.record(
            tick=context.current.total_minutes,
            kind="statement_completed",
            actor_id=self.coworker_id,
            action_id=action_id,
            caused_by=(attempted.event_id,),
            details=completed_details,
        )
        ilan.action_results.append(
            ActionResult(
                action_id=action_id,
                attempt_event_id=attempted.event_id,
                outcome_event_id=completed.event_id,
                actor_id=self.coworker_id,
                action_kind=attempt.kind,
                status="completed",
                resolved_tick=context.current.total_minutes,
            )
        )
        testimony_item_id = f"mara-testimony-delivery-{completed.event_id}"
        self.ilan_statement_events[testimony_item_id] = completed
        context.schedule(
            ScheduledWork(
                item_id=testimony_item_id,
                due_time=context.current.plus_minutes(1),
                phase=TemporalPhase.OBSERVATION_DELIVERY,
                kind=_ILAN_TESTIMONY_DELIVERY,
            )
        )

    def deliver_ilan_testimony(
        self,
        work: ScheduledWork,
        context: DayWorkContext,
    ) -> None:
        if work.due_time != context.current:
            raise RuntimeError("Ilan testimony released at the wrong time")
        statement = self.ilan_statement_events[work.item_id]
        if (
            statement.kind != "statement_completed"
            or statement.actor_id != self.coworker_id
            or statement.details.get("recipient_id") != self.focal_id
        ):
            raise RuntimeError("Ilan testimony source statement is invalid")
        ilan = self.world.agents[self.coworker_id]
        mara = self.world.agents[self.focal_id]
        if ilan.location != mara.location or ilan.location != "workplace":
            return
        testimony_details: dict[str, object] = {
            "evidence_kind": "social_testimony",
            "proposition": statement.details["proposition"],
            "asserted_value": statement.details["asserted_value"],
        }
        if self.include_conflicting_transit_accounts:
            testimony_details.update(
                {
                    "route": statement.details["route"],
                    "service_interval_id": statement.details[
                        "service_interval_id"
                    ],
                    "asserted_status": statement.details["asserted_status"],
                }
            )
        observation = deliver(
            self.event_log, mara,
            event_id=statement.event_id,
            source=f"{ilan.display_name} in person",
            delivery_tick=context.current.total_minutes,
            details=testimony_details,
        )
        self._schedule_understanding(
            observation,
            context,
            _MARA_TESTIMONY_UNDERSTANDING_UPDATE,
        )

    def start_supporting_work(
        self,
        work: ScheduledWork,
        context: DayWorkContext,
    ) -> None:
        if work.due_time != context.current:
            raise RuntimeError("supporting work released at the wrong time")
        actor = self.world.agents[self.coworker_id]
        if actor.location != "workplace":
            raise RuntimeError("Ilan's scheduled work requires workplace presence")
        if actor.agent_id in self.pending_actions:
            raise RuntimeError("Ilan already has an action in progress")

        attempt = ActionAttempt(
            actor_id=actor.agent_id,
            kind="work",
            explanation="complete the scheduled morning ledger shift",
        )
        action_id = "autonomous-day-action-0001"
        attempted = self.event_log.record(
            tick=context.current.total_minutes,
            kind="action_attempted",
            actor_id=actor.agent_id,
            action_id=action_id,
            details={
                "action_kind": attempt.kind,
                "decision_explanation": attempt.explanation,
            },
        )
        actor.last_attempt = attempt
        actor.action_history.append(attempt)
        completion_time = context.current.plus_minutes(_ILAN_WORK_DURATION_MINUTES)
        self.pending_actions[actor.agent_id] = PendingAction(
            action_id=action_id,
            attempt_event_id=attempted.event_id,
            attempt=attempt,
            started_tick=context.current.total_minutes,
            completes_tick=completion_time.total_minutes,
        )
        context.schedule(
            ScheduledWork(
                item_id="ilan-morning-ledger-shift-completion",
                due_time=completion_time,
                phase=TemporalPhase.ACTION_COMPLETION,
                kind=_SUPPORTING_WORK_COMPLETION,
            )
        )

    def complete_supporting_work(
        self,
        work: ScheduledWork,
        context: DayWorkContext,
    ) -> None:
        if work.due_time != context.current:
            raise RuntimeError("supporting completion released at the wrong time")
        pending = self.pending_actions.pop(self.coworker_id)
        if pending.completes_tick != context.current.total_minutes:
            raise RuntimeError("supporting work released at the wrong time")
        completed = self.event_log.record(
            tick=context.current.total_minutes,
            kind="work_completed",
            actor_id=self.coworker_id,
            action_id=pending.action_id,
            caused_by=(pending.attempt_event_id,),
            details={"location": self.world.agents[self.coworker_id].location},
        )
        self.world.agents[self.coworker_id].action_results.append(
            ActionResult(
                action_id=pending.action_id,
                attempt_event_id=pending.attempt_event_id,
                outcome_event_id=completed.event_id,
                actor_id=self.coworker_id,
                action_kind=pending.attempt.kind,
                status="completed",
                resolved_tick=context.current.total_minutes,
            )
        )

    def change_transit_service(
        self,
        work: ScheduledWork,
        context: DayWorkContext,
    ) -> None:
        if work.due_time != context.current:
            raise RuntimeError("institutional work released at the wrong time")
        prior_status = self.world.institution.records["tram_service"]
        self.world.institution.records["tram_service"] = "reduced"
        changed_details: dict[str, object] = {
            "route": "workplace-home",
            "prior_status": prior_status,
            "current_status": "reduced",
        }
        if self.include_conflicting_transit_accounts:
            changed_details["service_interval_id"] = _TRANSIT_SERVICE_INTERVAL_ID
        changed = self.event_log.record(
            tick=context.current.total_minutes,
            kind="transit_service_changed",
            actor_id=self.world.institution.institution_id,
            details=changed_details,
        )
        if self.include_ilan_transit_source_delivery:
            ilan_delivery_item_id = "ilan-workplace-transit-observation-delivery"
            self.transit_change_events[ilan_delivery_item_id] = changed
            context.schedule(
                ScheduledWork(
                    item_id=ilan_delivery_item_id,
                    due_time=context.current,
                    phase=TemporalPhase.OBSERVATION_DELIVERY,
                    kind=_ILAN_TRANSIT_OBSERVATION_DELIVERY,
                )
            )
        if not self.include_conflicting_transit_accounts:
            mara_delivery_item_id = "home-transit-bulletin-delivery"
            self.transit_change_events[mara_delivery_item_id] = changed
            context.schedule(
                ScheduledWork(
                    item_id=mara_delivery_item_id,
                    due_time=SimulatedTime(_TRANSIT_BULLETIN_MINUTE),
                    phase=TemporalPhase.OBSERVATION_DELIVERY,
                    kind=_TRANSIT_BULLETIN_DELIVERY,
                )
            )

    def restore_transit_service(
        self,
        work: ScheduledWork,
        context: DayWorkContext,
    ) -> None:
        """Record an objective recovery without delivering new knowledge."""

        if work.due_time != context.current:
            raise RuntimeError("transit recovery released at the wrong time")
        prior_status = self.world.institution.records["tram_service"]
        if prior_status != "reduced":
            raise RuntimeError("transit recovery requires reduced service")
        self.world.institution.records["tram_service"] = "normal"
        changed_details: dict[str, object] = {
            "route": "workplace-home",
            "prior_status": prior_status,
            "current_status": "normal",
        }
        if self.include_conflicting_transit_accounts:
            changed_details["service_interval_id"] = _TRANSIT_SERVICE_INTERVAL_ID
        self.event_log.record(
            tick=context.current.total_minutes,
            kind="transit_service_changed",
            actor_id=self.world.institution.institution_id,
            details=changed_details,
        )

    def publish_official_transit_notice(
        self,
        work: ScheduledWork,
        context: DayWorkContext,
    ) -> None:
        if work.due_time != context.current:
            raise RuntimeError("official transit notice released at the wrong time")
        record = self.world.institution.official_record
        notice = record.publish_transit_notice(
            version_id="district-transit-notice-day-0-evening-v1",
            artifact_id=record.artifact_id,
            route_id="workplace-home",
            service_interval_id=_TRANSIT_SERVICE_INTERVAL_ID,
            asserted_status="normal",
        )
        published = self.event_log.record(
            tick=context.current.total_minutes,
            kind="official_transit_notice_published",
            actor_id=self.world.institution.institution_id,
            details={
                "artifact_id": notice.artifact_id,
                "version_id": notice.version_id,
                "route": notice.route_id,
                "service_interval_id": notice.service_interval_id,
                "asserted_status": notice.asserted_status,
                "proposition": "workplace-home tram service is normal",
                "asserted_value": 0,
            },
        )
        delivery_item_id = "workplace-official-transit-notice-delivery"
        self.official_transit_notice_events[delivery_item_id] = published
        context.schedule(
            ScheduledWork(
                item_id=delivery_item_id,
                due_time=context.current,
                phase=TemporalPhase.OBSERVATION_DELIVERY,
                kind=_OFFICIAL_TRANSIT_NOTICE_DELIVERY,
            )
        )

    def deliver_official_transit_notice(
        self,
        work: ScheduledWork,
        context: DayWorkContext,
    ) -> None:
        if work.due_time != context.current:
            raise RuntimeError("official transit notice delivery released at the wrong time")
        mara = self.world.agents[self.focal_id]
        if mara.location != "workplace":
            return
        published = self.official_transit_notice_events.pop(work.item_id)
        observation = deliver(
            self.event_log, mara,
            event_id=published.event_id,
            source="workplace transit notice board",
            delivery_tick=context.current.total_minutes,
            details={
                "evidence_kind": "official_transit_claim",
                "artifact_id": published.details["artifact_id"],
                "version_id": published.details["version_id"],
                "route": published.details["route"],
                "service_interval_id": published.details["service_interval_id"],
                "asserted_status": published.details["asserted_status"],
                "proposition": published.details["proposition"],
                "asserted_value": published.details["asserted_value"],
            },
        )
        self._schedule_understanding(
            observation,
            context,
            _MARA_OFFICIAL_TRANSIT_UNDERSTANDING_UPDATE,
        )

    def deliver_ilan_transit_observation(
        self,
        work: ScheduledWork,
        context: DayWorkContext,
    ) -> None:
        if work.due_time != context.current:
            raise RuntimeError("Ilan transit observation released at the wrong time")
        ilan = self.world.agents[self.coworker_id]
        if ilan.location not in _ILAN_TRANSIT_OBSERVATION_LOCATIONS:
            return
        source_event = self.transit_change_events[work.item_id]
        details: dict[str, object] = {
            "evidence_kind": "transit_service_status",
            "route": "workplace-home",
            "current_status": source_event.details["current_status"],
            "proposition": (
                "workplace-home tram service is "
                f"{source_event.details['current_status']}"
            ),
            "asserted_value": (
                1 if source_event.details["current_status"] == "reduced" else 0
            ),
        }
        if self.include_conflicting_transit_accounts:
            details.update(
                {
                    "service_interval_id": _TRANSIT_SERVICE_INTERVAL_ID,
                    "asserted_status": source_event.details["current_status"],
                }
            )
        observation = deliver(
            self.event_log, ilan,
            event_id=source_event.event_id,
            source="workplace transit service terminal",
            delivery_tick=context.current.total_minutes,
            details=details,
        )
        context.request_decision(
            actor_id=ilan.agent_id,
            due_time=context.current,
            trigger=DecisionTrigger(
                kind=DecisionTriggerKind.OBSERVATION_DELIVERED,
                source_id=observation.observation_id,
            ),
        )

    def deliver_transit_bulletin(
        self,
        work: ScheduledWork,
        context: DayWorkContext,
    ) -> None:
        if work.due_time != context.current:
            raise RuntimeError("bulletin delivery released at the wrong time")
        mara = self.world.agents[self.focal_id]
        if mara.location not in _TRANSIT_BULLETIN_LOCATIONS:
            return
        source_event = self.transit_change_events[work.item_id]
        observation = deliver(
            self.event_log,
            mara,
            event_id=source_event.event_id,
            source="home transit bulletin receiver",
            delivery_tick=context.current.total_minutes,
            details={
                "evidence_kind": "transit_service_status",
                "route": "workplace-home",
                "current_status": source_event.details["current_status"],
                "proposition": "workplace-home tram service is reduced",
                "asserted_value": 1,
            },
        )
        self._schedule_understanding(
            observation,
            context,
            _MARA_TRANSIT_UNDERSTANDING_UPDATE,
        )

    def _schedule_understanding(
        self,
        observation: Observation,
        context: DayWorkContext,
        kind: str,
    ) -> None:
        item_id = f"mara-understanding-{observation.observation_id}"
        self.delivered_observations[item_id] = observation
        context.schedule(
            ScheduledWork(
                item_id=item_id,
                due_time=context.current,
                phase=TemporalPhase.UNDERSTANDING_UPDATE,
                kind=kind,
            )
        )
        # Busy actors retain evidence until the pending action releases them.
        if self.focal_active and observation.agent_id not in self.pending_actions:
            context.request_decision(
                actor_id=observation.agent_id,
                due_time=context.current,
                trigger=DecisionTrigger(
                    kind=DecisionTriggerKind.OBSERVATION_DELIVERED,
                    source_id=observation.observation_id,
                ),
            )

    def update_mara_understanding(
        self,
        work: ScheduledWork,
        context: DayWorkContext,
    ) -> None:
        if work.due_time != context.current:
            raise RuntimeError("understanding released at the wrong time")
        observation = self.delivered_observations.pop(work.item_id)
        mara = self.world.agents[self.focal_id]
        derived = mara.remember(
            observation,
            trace_id=f"trace-{observation.observation_id}",
            claim_id=f"claim-{observation.observation_id}",
        )
        if derived is None:
            raise RuntimeError("delivered evidence did not support understanding")
        trace, new_claim = derived
        self.understanding_transitions.append(
            {
                "agent_id": mara.agent_id,
                "tick": context.current.total_minutes,
                "source_observation_id": observation.observation_id,
                "source_event_id": observation.event_id,
                "trace_id": trace.trace_id,
                "claim_id": trace.interpreted_claim_id,
                "claim_created": new_claim is not None,
            }
        )
