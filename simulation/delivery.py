"""Commit an observation to the log and its sole recipient together."""

from collections.abc import Mapping

from simulation.agents import AgentState
from simulation.events import EventLog, Observation


def deliver(
    log: EventLog,
    actor: AgentState,
    *,
    event_id: str,
    source: str,
    delivery_tick: int,
    details: Mapping[str, object],
) -> Observation:
    """The caller checks access and supplies just the visible facts."""
    observation = log.deliver(
        agent_id=actor.agent_id,
        event_id=event_id,
        source=source,
        delivery_tick=delivery_tick,
        details=details,
    )
    actor.observations.append(observation)
    return observation
