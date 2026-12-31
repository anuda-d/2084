"""Deterministic comparison for runs without a model."""

from simulation.actions import ActionAttempt
from simulation.agents import AgentView


class CounterPolicy:
    """Ask about a change only when two different board readings are available."""

    def choose(self, view: AgentView) -> ActionAttempt:
        readings = [
            observation.details["asserted_value"]
            for observation in view.observations
            if observation.details.get("evidence_kind") == "official_record_version"
        ]
        if len(set(readings)) > 1:
            return ActionAttempt(
                actor_id=view.agent_id,
                kind="say",
                parameters={"words": f"Wasn’t it {readings[-1]} packets before?"},
                explanation="Ask about the earlier reading.",
            )
        return ActionAttempt(
            actor_id=view.agent_id, kind="leave", explanation="Leave without speaking."
        )
