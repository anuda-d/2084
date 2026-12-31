"""Observation channels specific to the ration office."""

from __future__ import annotations

from dataclasses import dataclass, field

from simulation.delivery import deliver
from simulation.events import Event, EventLog, Observation
from simulation.world import WorldState
from simulation.world.ration_rules import SimulationRules


@dataclass
class RationDelivery:
    """Project completed actions to witnesses and deliver delayed outcomes."""

    world: WorldState
    rules: SimulationRules
    log: EventLog
    queued: list[dict[str, object]] = field(default_factory=list)

    def completed(self, completed_events: tuple[Event, ...]) -> tuple[Observation, ...]:
        delivered: list[Observation] = []
        for event in completed_events:
            if event.actor_id is None:
                continue
            if event.kind == "travel_completed":
                source = "direct movement"
                details = {
                    "evidence_kind": "arrival",
                    "origin": event.details["origin"],
                    "destination": event.details["destination"],
                }
            elif event.kind == "work_completed":
                source = "direct work"
                details = {
                    "evidence_kind": "work_completed",
                    "location": event.details["location"],
                }
            elif event.kind == "diary_write_completed":
                source = "direct diary writing"
                details = {
                    "evidence_kind": "diary_write_completed",
                    "entry_id": event.details["entry_id"],
                    "proposition": event.details["proposition"],
                    "asserted_value": event.details["asserted_value"],
                    "source_observation_ids": event.details["source_observation_ids"],
                    "started_tick": event.details["started_tick"],
                    "completed_tick": event.details["completed_tick"],
                }
            elif event.kind == "diary_read_completed":
                source = "direct diary reading"
                details = {
                    "evidence_kind": "diary_read_completed",
                    "entry_id": event.details["entry_id"],
                    "proposition": event.details["proposition"],
                    "asserted_value": event.details["asserted_value"],
                    "source_observation_ids": event.details["source_observation_ids"],
                    "started_tick": event.details["started_tick"],
                    "completed_tick": event.details["completed_tick"],
                    "read_tick": event.details["read_tick"],
                }
            else:
                continue
            observation = deliver(
                self.log,
                self.world.agents[event.actor_id],
                event_id=event.event_id,
                source=source,
                delivery_tick=self.world.tick,
                details=details,
            )
            delivered.append(observation)
            if event.kind == "work_completed":
                actor_location = self.world.agents[event.actor_id].location
                for observer_id, observer in self.world.agents.items():
                    if (
                        observer_id == event.actor_id
                        or observer.location != actor_location
                    ):
                        continue
                    visible = deliver(
                        self.log,
                        self.world.agents[observer_id],
                        event_id=event.event_id,
                        source="visible workplace activity",
                        delivery_tick=self.world.tick,
                        details={
                            "evidence_kind": "visible_supporting_action",
                            "actor_id": event.actor_id,
                            "action_kind": "work",
                        },
                    )
                    delivered.append(visible)
            if (
                event.kind == "travel_completed"
                and event.details["destination"] == self.rules.allocation_location
                and not any(
                    observation.details.get("evidence_kind") == "direct_resource_claim"
                    for observation in self.world.agents[event.actor_id].observations
                )
            ):
                visible_resource_event = self.log.record(
                    tick=self.world.tick,
                    kind="resource_amount_seen",
                    actor_id=event.actor_id,
                    caused_by=(event.event_id,),
                    details={
                        "resource": self.rules.resource_id,
                        "visible_units": self.world.resource.total_units,
                    },
                )
                direct = deliver(
                    self.log,
                    self.world.agents[event.actor_id],
                    event_id=visible_resource_event.event_id,
                    source="direct sight at the allocation counter",
                    delivery_tick=self.world.tick,
                    details={
                        "evidence_kind": "direct_resource_claim",
                        "proposition": self.rules.resource_proposition,
                        "asserted_value": self.world.resource.total_units,
                    },
                )
                delivered.append(direct)
        return tuple(delivered)

    def due(self) -> tuple[Observation, ...]:
        due = [item for item in self.queued if item["delivery_tick"] == self.world.tick]
        self.queued = [
            item for item in self.queued if item["delivery_tick"] != self.world.tick
        ]
        delivered: list[Observation] = []
        for item in due:
            observation = deliver(
                self.log,
                self.world.agents[item["agent_id"]],
                event_id=item["event_id"],
                source=item["source"],
                delivery_tick=item["delivery_tick"],
                details=item["details"],
            )
            if observation.details.get("evidence_kind") == "allocation_outcome":
                resource_id = item["resource_id"]
                holdings = self.world.agents[observation.agent_id].resource_holdings
                holdings[resource_id] = (
                    holdings.get(resource_id, 0) + observation.details["granted_units"]
                )
            delivered.append(observation)
        return tuple(delivered)
