"""Ration office encounters, private recall and the clerk's hearing."""

from __future__ import annotations

from dataclasses import dataclass, replace

from simulation.actions import ActionAttempt, ActionResult, action_parameter_shape_error
from simulation.agents import AgentState, AgentView, RecallResult
from simulation.agents.recall import automatic_recall, search_memory
from simulation.delivery import deliver
from simulation.events import Event, Observation
from simulation.world import WorldState
from simulation.world.announcements import OfficeAnnouncements


@dataclass(frozen=True)
class CounterTurn:
    """Private evidence frozen before the policy acts."""

    view: AgentView
    cue: str
    recalled: Observation | None


class RationOffice:
    def __init__(
        self,
        world: WorldState,
        office: OfficeAnnouncements,
        mara: AgentState,
        clerk: AgentState,
        cues: bool,
    ) -> None:
        self.world = world
        self.announcements = office
        self.log = office.log
        self.mara = mara
        self.clerk = clerk
        self.cues = cues
        self.recent: Observation | None = None
        self.current: Observation | None = None
        self.lookup: Observation | None = None
        self.statement: Event | None = None

    def encounter(self, moment: str, *, radio: bool) -> Observation | None:
        """A visit reads the then-current version. A radio carries only its words."""
        self.announcements.apply()
        location = "home" if radio else "ration office"
        if self.mara.location != location:
            return None
        record = self.world.institution.official_record
        version = record.current_version
        if version is None:
            raise RuntimeError("ration board has no published schedule")
        publication = next(
            event
            for event in reversed(self.log.events)
            if event.kind in {"official_record_published", "official_record_rewritten"}
            and event.details["version_id"] == version.version_id
        )
        value = version.entitlement_packets
        words = (
            f"The weekly ration has been increased to {value} packets."
            if radio
            else f"Weekly ration: {value} packets."
        )
        source = "Radio announcement" if radio else "Ration board"
        event = self.log.record(
            tick=self.world.tick,
            kind="announcement_broadcast" if radio else "board_read",
            actor_id=self.world.institution.institution_id if radio else self.mara.agent_id,
            caused_by=(publication.event_id,),
            details={"location": location, "text": words},
        )
        observation = deliver(
            self.log,
            self.mara,
            event_id=event.event_id,
            source=source,
            delivery_tick=self.world.tick,
            details={
                "when": moment,
                "location": location,
                "object_id": "radio" if radio else record.artifact_id,
                "text": words,
                "evidence_kind": "social_testimony" if radio else "official_record_version",
                "proposition": "weekly ration",
                "period_id": version.period_id,
                "asserted_value": value,
            },
        )
        self.mara.remember(
            observation,
            trace_id=f"trace-{observation.observation_id}",
            claim_id=f"claim-{observation.observation_id}",
        )
        if radio:
            self.recent = observation
        return observation

    def turn(self, previous: CounterTurn | None) -> CounterTurn:
        if self.current is None or self.recent is None:
            raise RuntimeError("the counter scene requires a board and announcement")
        actions = ("say", "wait", "leave")
        cue, recalled = "disabled", None
        if previous is not None:
            cue, recalled = "lookup", self.lookup
        else:
            actions += ("recall",)
            if self.cues:
                cue, recalled = automatic_recall(self.mara, self.current, self.recent)

        # Never expose canonical conflict links or the unfiltered observation ledger.
        evidence = [self.current, self.recent]
        if previous is not None and previous.recalled is not None:
            evidence.append(previous.recalled)
        if recalled is not None and recalled not in evidence:
            evidence.append(recalled)
        actor = replace(
            self.mara,
            observations=evidence,
            memory_traces=(),
            interpreted_claims=(),
            contextual_stance=None,
            beliefs=[],
        )
        view = AgentView.from_actor(
            actor,
            tick=self.world.tick,
            reachable_destinations=(),
            valid_actions=actions,
            work_action_available=False,
        )
        if recalled is not None or cue == "lookup":
            view = replace(
                view,
                private_recall=RecallResult(
                    cue, recalled.observation_id if recalled is not None else None
                ),
            )
        return CounterTurn(view, cue, recalled)

    def resolve(self, attempt: ActionAttempt, turn: CounterTurn) -> ActionResult:
        action_id = f"counter-{self.world.tick}"
        attempted = self.log.record(
            tick=self.world.tick,
            kind="action_attempted",
            actor_id=self.mara.agent_id,
            action_id=action_id,
            details={"action_kind": attempt.kind},
        )
        self.mara.last_attempt = attempt
        self.mara.action_history.append(attempt)
        reason = action_parameter_shape_error(attempt.kind, attempt.parameters)
        if attempt.kind not in turn.view.valid_actions:
            reason = "action unavailable this turn"
        elif self.mara.location != "ration office":
            reason = "Mara is outside the office"
        details = {}
        if reason:
            details["reason"] = reason
        elif attempt.kind == "say":
            details["words"] = attempt.parameters["words"]
            details["location"] = self.mara.location
        elif attempt.kind == "leave":
            self.mara.location = "outside"
        elif attempt.kind == "recall":
            if self.recent is None:
                raise RuntimeError("missing recent announcement")
            self.lookup = search_memory(
                self.mara, attempt.parameters["subject"], before_tick=self.recent.delivery_tick
            )

        outcome = self.log.record(
            tick=self.world.tick,
            kind="action_rejected" if reason else f"{attempt.kind}_completed",
            actor_id=self.mara.agent_id,
            action_id=action_id,
            caused_by=(attempted.event_id,),
            details=details,
        )
        if attempt.kind == "say" and not reason:
            self.statement = outcome
        result = ActionResult(
            action_id=action_id,
            attempt_event_id=attempted.event_id,
            outcome_event_id=outcome.event_id,
            actor_id=self.mara.agent_id,
            action_kind=attempt.kind,
            status="rejected" if reason else "completed",
            resolved_tick=self.world.tick,
            reason=reason,
        )
        self.mara.action_results.append(result)
        return result

    def deliver_speech(self) -> None:
        if self.statement is None or self.clerk.location != self.statement.details["location"]:
            return
        deliver(
            self.log,
            self.clerk,
            event_id=self.statement.event_id,
            source=self.mara.display_name,
            delivery_tick=self.world.tick,
            details={"words": self.statement.details["words"]},
        )
