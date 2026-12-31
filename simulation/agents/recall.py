"""Retrieve prior experiences from one actor's delivered, remembered evidence."""

from __future__ import annotations

import re
from collections.abc import Iterator

from simulation.agents import AgentState
from simulation.events import Observation


def _experiences_before(actor: AgentState, tick: int) -> Iterator[Observation]:
    """Walk deliveries newest first, including separate traces of the same claim."""
    remembered = {trace.source_observation_id for trace in actor.memory_traces}
    for observation in reversed(actor.observations):
        if (
            observation.agent_id == actor.agent_id
            and observation.delivery_tick < tick
            and observation.observation_id in remembered
        ):
            yield observation


def automatic_recall(
    actor: AgentState, current: Observation, recent: Observation
) -> tuple[str, Observation | None]:
    """Prefer a previous encounter with this object over any place association."""
    object_id = current.details.get("object_id")
    location = current.details.get("location")
    place_match = None
    for experience in _experiences_before(actor, current.delivery_tick):
        if experience.observation_id == recent.observation_id:
            continue
        if object_id and experience.details.get("object_id") == object_id:
            return "object", experience
        if location and place_match is None and experience.details.get("location") == location:
            place_match = experience
    if place_match is not None:
        return "location", place_match
    return "none", None


def _keywords(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", text.casefold())) - {
        "a",
        "an",
        "at",
        "in",
        "of",
        "on",
        "the",
        "to",
        "was",
        "what",
    }


def search_memory(actor: AgentState, subject: str, *, before_tick: int) -> Observation | None:
    """Return the most recent experience sharing a subject keyword."""
    keywords = _keywords(subject)
    if not keywords:
        return None
    for experience in _experiences_before(actor, before_tick):
        words = _keywords(experience.source)
        for field in ("when", "text", "proposition", "location", "object_id"):
            value = experience.details.get(field)
            if isinstance(value, str):
                words.update(_keywords(value))
        if keywords.intersection(words):
            return experience
    return None
