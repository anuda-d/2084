"""Deterministic social comparison for the accelerated day."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class ScriptedSocialDecisionClient:
    """Transparent provider-free Mara choices for the social comparison."""

    wake_minute: int

    def choose(self, model_input: Mapping[str, object]) -> Mapping[str, object]:
        tick = model_input.get("tick")
        state = model_input.get("state")
        location = state.get("location") if isinstance(state, Mapping) else None
        observations = model_input.get("delivered_observations")
        heard_social_testimony = isinstance(observations, list) and any(
            isinstance(observation, Mapping)
            and isinstance(observation.get("details"), Mapping)
            and observation["details"].get("evidence_kind") == "social_testimony"
            for observation in observations
        )
        if tick == self.wake_minute and location == "home":
            return {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace for the morning shift",
                "decision_reason": "the workplace obligation is due",
            }
        if heard_social_testimony and location == "workplace":
            return {
                "kind": "travel",
                "parameters": {"destination": "home"},
                "explanation": "return home after hearing Ilan's transit warning",
                "decision_reason": "the delivered testimony creates a new travel choice",
            }
        return {
            "kind": "wait",
            "parameters": {},
            "explanation": "wait where the day can continue",
            "decision_reason": "no other immediate action is needed",
        }
