"""Source-linked beliefs, claims and contextual expression for the ration scenario."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

from simulation.agents import AgentState
from simulation.agents.beliefs import (
    BeliefTransition,
    belief_from_claim_observation,
    link_conflicts,
)
from simulation.agents.understanding import (
    StanceTransition,
    select_private_diary_stance,
    select_public_counter_stance,
)
from simulation.events import Observation


@dataclass
class RationUnderstanding:
    """Interpret the day's delivered evidence in its public or private context."""

    agents: Mapping[str, AgentState]
    focal_agent_id: str
    counter_location: str
    conformity_threshold: float
    belief_transitions: list[BeliefTransition] = field(default_factory=list)
    stance_transitions: list[StanceTransition] = field(default_factory=list)
    _belief_counts: dict[str, int] = field(default_factory=dict)
    _memory_trace_counts: dict[str, int] = field(default_factory=dict)
    _interpreted_claim_counts: dict[str, int] = field(default_factory=dict)

    def update(self, observations: tuple[Observation, ...], tick: int) -> None:
        self._update_beliefs(observations)
        self._update_understanding(observations)
        self._update_contextual_stance(tick)

    def _update_beliefs(self, observations: tuple[Observation, ...]) -> None:
        for observation in observations:
            count = self._belief_counts.get(observation.agent_id, 0) + 1
            belief = belief_from_claim_observation(
                observation,
                belief_id=f"belief-{observation.agent_id}-{count:03d}",
            )
            if belief is None:
                continue
            self._belief_counts[observation.agent_id] = count
            beliefs = self.agents[observation.agent_id].beliefs
            belief = link_conflicts(beliefs, belief)
            beliefs.append(belief)
            self.belief_transitions.append(
                BeliefTransition(
                    transition_id=(
                        f"belief-transition-{len(self.belief_transitions) + 1:04d}"
                    ),
                    agent_id=observation.agent_id,
                    tick=observation.delivery_tick,
                    source_observation_id=observation.observation_id,
                    belief_id=belief.belief_id,
                    proposition=belief.proposition,
                    asserted_value=belief.asserted_value,
                    confidence=belief.confidence,
                    context=belief.context,
                    conflicts_with=belief.conflicts_with,
                )
            )

    def _update_understanding(self, observations: tuple[Observation, ...]) -> None:
        for observation in observations:
            if observation.agent_id != self.focal_agent_id:
                continue
            agent = self.agents[observation.agent_id]
            trace_count = self._memory_trace_counts.get(observation.agent_id, 0) + 1
            claim_count = (
                self._interpreted_claim_counts.get(observation.agent_id, 0) + 1
            )
            interpreted = agent.remember(
                observation,
                trace_id=f"memory-trace-{observation.agent_id}-{trace_count:03d}",
                claim_id=f"interpreted-claim-{observation.agent_id}-{claim_count:03d}",
            )
            if interpreted is None:
                continue
            _, new_claim = interpreted
            self._memory_trace_counts[observation.agent_id] = trace_count
            if new_claim is not None:
                self._interpreted_claim_counts[observation.agent_id] = claim_count

    def _update_contextual_stance(self, tick: int) -> None:
        focal = self.agents[self.focal_agent_id]
        previous = focal.contextual_stance
        selected = select_private_diary_stance(
            claims=focal.interpreted_claims,
            traces=focal.memory_traces,
            observations=tuple(focal.observations),
        )
        diary_was_read = any(
            observation.details.get("evidence_kind") == "diary_read_completed"
            for observation in focal.observations
        )
        if selected is None and not diary_was_read:
            selected = select_public_counter_stance(
                location=focal.location,
                counter_location=self.counter_location,
                pressure_threshold=self.conformity_threshold,
                claims=focal.interpreted_claims,
                traces=focal.memory_traces,
                observations=tuple(focal.observations),
            )
        if selected == previous:
            return
        focal.contextual_stance = selected
        source_stance = selected if selected is not None else previous
        if source_stance is None:
            return
        self.stance_transitions.append(
            StanceTransition(
                transition_id=(
                    f"stance-transition-{len(self.stance_transitions) + 1:04d}"
                ),
                agent_id=focal.agent_id,
                tick=tick,
                context=source_stance.context,
                active=selected is not None,
                proposition=source_stance.proposition,
                asserted_value=source_stance.asserted_value,
                source_claim_id=source_stance.source_claim_id,
                source_trace_id=source_stance.source_trace_id,
                source_observation_ids=source_stance.source_observation_ids,
                pressure_observation_id=source_stance.pressure_observation_id,
                stance_selected_tick=source_stance.selected_tick,
            )
        )
