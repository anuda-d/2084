"""Three encounters and a decision at the ration board."""

from __future__ import annotations

from simulation.agents import (
    AgentState,
    DecisionPolicy,
    DecisionRecordSource,
    PolicyDecisionRecord,
    choose_for_actor,
)
from simulation.agents.journal import DecisionJournal
from simulation.events import Event, EventLog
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
from simulation.world.ration_office import CounterTurn, RationOffice

VISITS = {
    1: ("Monday morning", "ration office"),
    2: ("Tuesday evening", "home"),
    3: ("Wednesday morning", "ration office"),
}
# One tick per encounter, then at most one private lookup and one speech delivery.
LAST_TICK = 5


class RationScene:
    def __init__(
        self,
        world: WorldState,
        schedule: InstitutionDecisionPolicy,
        mara: AgentState,
        clerk: AgentState,
        policy: DecisionPolicy,
        *,
        cues: bool,
    ):
        self.world = world
        self.policy = policy
        self.office = RationOffice(
            world, OfficeAnnouncements(world, EventLog(), schedule), mara, clerk, cues
        )
        self.turns: list[CounterTurn] = []
        self._journal = DecisionJournal(("ration office",))
        self.runtime = AcceleratedDayRuntime(
            start=SimulatedTime(0),
            duration_minutes=LAST_TICK + 1,
            handlers={"visit": self._visit, "hearing": self._hear},
            decision_handler=self._choose,
            on_time_advanced=self._advance,
        )
        for tick in VISITS:
            self.runtime.schedule(
                ScheduledWork(
                    f"visit-{tick}", SimulatedTime(tick), TemporalPhase.SCHEDULED_WORLD, "visit"
                )
            )

    @property
    def events(self) -> tuple[Event, ...]:
        return self.office.log.events

    @property
    def tick(self) -> int:
        return self.world.tick

    @property
    def decision_records(self) -> tuple[PolicyDecisionRecord, ...]:
        return self._journal.records

    @property
    def choice_pending(self) -> bool:
        return self.office.current is not None and (
            not self.turns or self.runtime.pending_decision_count > 0
        )

    def _advance(self, time: SimulatedTime) -> None:
        self.world.tick = time.total_minutes

    def step(self) -> None:
        if self.tick >= LAST_TICK:
            raise RuntimeError("ration scene is complete")
        self.run(max_ticks=self.tick + 1)

    def run(self, max_ticks: int = LAST_TICK) -> None:
        if not isinstance(max_ticks, int) or isinstance(max_ticks, bool) or max_ticks <= 0:
            raise ValueError("max_ticks must be a positive integer")
        limit = min(max_ticks, LAST_TICK)
        if self.tick < limit:
            self.runtime.dispatch_through(SimulatedTime(limit))

    def _visit(self, work: ScheduledWork, context: DayWorkContext) -> None:
        mara = self.office.mara
        moment, mara.location = VISITS[self.tick]
        observation = self.office.encounter(moment, radio=self.tick == 2)
        if self.tick == 3 and observation is not None:
            self.office.current = observation
            context.request_decision(
                actor_id=mara.agent_id,
                due_time=context.current,
                trigger=DecisionTrigger(
                    DecisionTriggerKind.OBSERVATION_DELIVERED, observation.observation_id
                ),
            )

    def _choose(self, decision: EligibleDecision, context: DayWorkContext) -> None:
        turn = self.office.turn(self.turns[-1] if self.turns else None)
        attempt, record = choose_for_actor(self.policy, turn.view)
        if record is None and isinstance(self.policy, DecisionRecordSource):
            raise RuntimeError("Mara policy produced no private decision record")
        if record is not None:
            self._journal.preflight(record, attempt)
        self.turns.append(turn)
        result = self.office.resolve(attempt, turn)
        if record is not None:
            linked = record.linked_to(
                attempt_event_id=result.attempt_event_id,
                action_id=result.action_id,
                validation_status="rejected" if result.status == "rejected" else "accepted",
            )
            self._journal.retain((*self.decision_records, linked.resolved_with(result)))
        if result.status == "rejected":
            return
        due = context.current.plus_minutes(1)
        if attempt.kind == "recall":
            context.request_decision(
                actor_id=decision.actor_id,
                due_time=due,
                trigger=DecisionTrigger(
                    DecisionTriggerKind.ACTION_RESULT, result.outcome_event_id
                ),
            )
        elif attempt.kind == "say":
            context.schedule(
                ScheduledWork(
                    "clerk-hearing", due, TemporalPhase.OBSERVATION_DELIVERY, "hearing"
                )
            )

    def _hear(self, work: ScheduledWork, context: DayWorkContext) -> None:
        self.office.deliver_speech()
