"""Project delivered evidence, continuity and available actions into bounded model input."""

from __future__ import annotations

from dataclasses import replace

from simulation.actions import (
    ACTION_KINDS,
    ActionAttempt,
    ActionResult,
    action_parameter_contract_data,
)
from simulation.agents import ActionContinuityRequirement, AgentView
from simulation.events import to_plain_data

MAX_RETAINED_DECISION_HISTORY_ENTRIES = 16
# Keep the v4 history limits stable in recorded prompts across scenario additions.
_HISTORY_KINDS = ACTION_KINDS | {"household"}
MAX_RETAINED_ACTION_ATTEMPT_KIND_SUMMARIES = len(_HISTORY_KINDS)
_ACTION_RESULT_CONTINUITY_STATUSES = frozenset(("completed", "rejected"))
MAX_RETAINED_ACTION_RESULT_KIND_SUMMARIES = len(_HISTORY_KINDS) * len(
    _ACTION_RESULT_CONTINUITY_STATUSES
)
MAX_RETAINED_EXPLICIT_RELEVANT_ACTIONS = 8
DECISION_HISTORY_PROJECTION_KIND = "recent_window_with_explicit_action_requirements_v4"
MAX_RESTRICTED_CONTINUITY_ENTRIES = 64
RESTRICTED_CONTINUITY_PROJECTION_KIND = "complete_source_linked_window_v0"


def attempt_data(attempt: ActionAttempt | None) -> dict[str, object] | None:
    if attempt is None:
        return None
    return {
        "actor_id": attempt.actor_id,
        "kind": attempt.kind,
        "parameters": to_plain_data(attempt.parameters),
        "explanation": attempt.explanation,
        "decision_reason": attempt.decision_reason,
    }


def _decision_history_data(view: AgentView) -> dict[str, object]:
    """Project recent history plus bounded canonical continuity entries.

    The recent window gives the model short-term cadence. An older attempted
    action can still explain a current choice. For outcomes, the latest
    completed and latest rejected result of one supported action kind can each
    matter, so retain one of each as an explicit bounded continuity rule. A
    world-owned requirement can additionally identify the exact older attempt
    and result that still explain current canonical state, together with the
    reason and lifecycle. The requirement closure is capped and must resolve
    entirely inside actor-safe history; otherwise the policy refuses to send a
    partial history to a provider. No structured model response can author or
    change these requirements.
    """
    supported_kinds = _HISTORY_KINDS.union(view.decision_vocabulary)
    latest_attempt_index_by_kind: dict[str, int] = {}
    for index, attempt in enumerate(view.action_history):
        if attempt.kind in supported_kinds:
            latest_attempt_index_by_kind[attempt.kind] = index
    included_attempt_indexes = set(
        range(
            max(0, len(view.action_history) - MAX_RETAINED_DECISION_HISTORY_ENTRIES),
            len(view.action_history),
        )
    )
    included_attempt_indexes.update(latest_attempt_index_by_kind.values())
    latest_result_index_by_kind_and_status: dict[tuple[str, str], int] = {}
    for index, result in enumerate(view.action_results):
        if (
            result.action_kind in supported_kinds
            and result.status in _ACTION_RESULT_CONTINUITY_STATUSES
        ):
            latest_result_index_by_kind_and_status[
                (result.action_kind, result.status)
            ] = index
    included_result_indexes = set(
        range(
            max(0, len(view.action_results) - MAX_RETAINED_DECISION_HISTORY_ENTRIES),
            len(view.action_results),
        )
    )
    included_result_indexes.update(latest_result_index_by_kind_and_status.values())
    result_indexes_by_action_id: dict[str, list[int]] = {}
    result_indexes_by_attempt_event_id: dict[str, list[int]] = {}
    result_indexes_by_outcome_event_id: dict[str, list[int]] = {}
    for index, result in enumerate(view.action_results):
        result_indexes_by_action_id.setdefault(result.action_id, []).append(index)
        result_indexes_by_attempt_event_id.setdefault(
            result.attempt_event_id, []
        ).append(index)
        result_indexes_by_outcome_event_id.setdefault(
            result.outcome_event_id, []
        ).append(index)
    requirements = tuple(view.continuity_requirements)
    retained_requirements = requirements[:MAX_RETAINED_EXPLICIT_RELEVANT_ACTIONS]
    seen_requirement_ids: set[str] = set()
    seen_action_ids: set[str] = set()
    invalid_requirements = 0
    missing_requirement_sources = 0
    included_requirements: list[
        tuple[ActionContinuityRequirement, ActionAttempt, ActionResult]
    ] = []
    for requirement in retained_requirements:
        if not isinstance(requirement, ActionContinuityRequirement):
            invalid_requirements += 1
            continue
        if (
            requirement.requirement_id in seen_requirement_ids
            or requirement.action_id in seen_action_ids
        ):
            invalid_requirements += 1
            continue
        seen_requirement_ids.add(requirement.requirement_id)
        seen_action_ids.add(requirement.action_id)
        matching_result_indexes = result_indexes_by_action_id.get(
            requirement.action_id, []
        )
        matching_attempt_event_indexes = result_indexes_by_attempt_event_id.get(
            requirement.attempt_event_id, []
        )
        attempt_index = requirement.action_history_index
        if not matching_result_indexes or attempt_index >= len(view.action_history):
            missing_requirement_sources += 1
            continue
        if (
            len(matching_result_indexes) != 1
            or len(matching_attempt_event_indexes) != 1
            or matching_result_indexes != matching_attempt_event_indexes
        ):
            invalid_requirements += 1
            continue
        result_index = matching_result_indexes[0]
        attempt = view.action_history[attempt_index]
        result = view.action_results[result_index]
        if (
            attempt.actor_id != view.agent_id
            or attempt != requirement.attempt
            or result.actor_id != view.agent_id
            or result != requirement.result
            or result.action_id != requirement.action_id
            or result.attempt_event_id != requirement.attempt_event_id
            or result.action_kind != attempt.kind
            or result.status != "completed"
            or len(result_indexes_by_outcome_event_id.get(result.outcome_event_id, []))
            != 1
            or requirement.state_value in view.obligations
        ):
            invalid_requirements += 1
            continue
        included_attempt_indexes.add(attempt_index)
        included_result_indexes.add(result_index)
        included_requirements.append((requirement, attempt, result))
    attempts = tuple(
        attempt
        for index, attempt in enumerate(view.action_history)
        if index in included_attempt_indexes
    )
    results = tuple(
        result
        for index, result in enumerate(view.action_results)
        if index in included_result_indexes
    )
    requirement_closure_complete = (
        invalid_requirements == 0
        and len(requirements) <= MAX_RETAINED_EXPLICIT_RELEVANT_ACTIONS
        and missing_requirement_sources == 0
        and len(included_requirements) == len(requirements)
    )
    return {
        "projection": {
            "kind": DECISION_HISTORY_PROJECTION_KIND,
            "maximum_recent_attempts": MAX_RETAINED_DECISION_HISTORY_ENTRIES,
            "maximum_latest_attempts_by_action_kind": (
                MAX_RETAINED_ACTION_ATTEMPT_KIND_SUMMARIES
            ),
            "maximum_attempts": (
                MAX_RETAINED_DECISION_HISTORY_ENTRIES
                + MAX_RETAINED_ACTION_ATTEMPT_KIND_SUMMARIES
                + MAX_RETAINED_EXPLICIT_RELEVANT_ACTIONS
            ),
            "maximum_recent_results": MAX_RETAINED_DECISION_HISTORY_ENTRIES,
            "maximum_latest_results_by_action_kind_and_status": (
                MAX_RETAINED_ACTION_RESULT_KIND_SUMMARIES
            ),
            "maximum_results": (
                MAX_RETAINED_DECISION_HISTORY_ENTRIES
                + MAX_RETAINED_ACTION_RESULT_KIND_SUMMARIES
                + MAX_RETAINED_EXPLICIT_RELEVANT_ACTIONS
            ),
            "maximum_explicit_relevant_actions": (
                MAX_RETAINED_EXPLICIT_RELEVANT_ACTIONS
            ),
            "total_attempts": len(view.action_history),
            "total_results": len(view.action_results),
            "omitted_attempts": len(view.action_history) - len(attempts),
            "omitted_results": len(view.action_results) - len(results),
            "explicit_relevant_actions": len(requirements),
            "included_explicit_relevant_actions": len(included_requirements),
            "missing_explicit_relevant_action_sources": (missing_requirement_sources),
            "invalid_explicit_relevant_action_requirements": (invalid_requirements),
            "complete": requirement_closure_complete,
        },
        "last_attempt": attempt_data(view.last_attempt),
        "attempts": [attempt_data(attempt) for attempt in attempts],
        "results": [
            {
                "action_id": result.action_id,
                "attempt_event_id": result.attempt_event_id,
                "outcome_event_id": result.outcome_event_id,
                "actor_id": result.actor_id,
                "action_kind": result.action_kind,
                "status": result.status,
                "resolved_tick": result.resolved_tick,
                "reason": result.reason,
            }
            for result in results
        ],
        "continuity_requirements": [
            {
                "requirement_id": requirement.requirement_id,
                "reason": requirement.reason,
                "lifecycle": requirement.lifecycle,
                "canonical_state": {
                    "field": requirement.state_field,
                    "removed_value": requirement.state_value,
                },
                "attempt": {
                    "action_id": requirement.action_id,
                    "attempt_event_id": requirement.attempt_event_id,
                    **(attempt_data(attempt) or {}),
                },
                "result": {
                    "action_id": result.action_id,
                    "attempt_event_id": result.attempt_event_id,
                    "outcome_event_id": result.outcome_event_id,
                    "actor_id": result.actor_id,
                    "action_kind": result.action_kind,
                    "status": result.status,
                    "resolved_tick": result.resolved_tick,
                    "reason": result.reason,
                },
            }
            for requirement, attempt, result in included_requirements
        ],
    }


def _restricted_continuity_view(
    view: AgentView,
) -> tuple[AgentView, dict[str, object]]:
    """Bound fresh evidence while refusing to hide an omitted relevant fact.

    Source-linked canonical understanding is behaviorally relevant: an older
    delivered observation that supports a retained belief, trace, stance, or
    accessible diary entry must stay in the fresh decision input. Older
    delivered material outside that explicit closure is context only, so the
    bounded recent window may omit it. When the required closure itself does
    not fit, the metadata marks the projection incomplete and
    ``ModelFocalPolicy`` returns a safe failure before a provider can receive a
    partial view.
    """

    required_observation_ids = {
        observation_id
        for belief in view.beliefs
        for observation_id in belief.source_observation_ids
    }
    required_observation_ids.update(
        trace.source_observation_id for trace in view.memory_traces
    )
    required_observation_ids.update(
        observation_id
        for entry in view.accessible_diary_entries
        for observation_id in entry.source_observation_ids
    )
    if view.contextual_stance is not None:
        required_observation_ids.update(view.contextual_stance.source_observation_ids)
    collections = {
        "delivered_observations": view.observations,
        "beliefs": view.beliefs,
        "memory_traces": view.memory_traces,
        "interpreted_claims": view.interpreted_claims,
        "accessible_diary_entries": view.accessible_diary_entries,
    }
    required_observations = tuple(
        observation
        for observation in view.observations
        if observation.observation_id in required_observation_ids
    )
    optional_observations = tuple(
        observation
        for observation in view.observations
        if observation.observation_id not in required_observation_ids
    )
    remaining_observation_capacity = max(
        0,
        MAX_RESTRICTED_CONTINUITY_ENTRIES - len(required_observations),
    )
    recent_optional_observations = (
        optional_observations[-remaining_observation_capacity:]
        if remaining_observation_capacity
        else ()
    )
    included_observation_ids = {
        observation.observation_id
        for observation in (
            required_observations[-MAX_RESTRICTED_CONTINUITY_ENTRIES:]
            + recent_optional_observations
        )
    }
    projected = {
        "delivered_observations": tuple(
            observation
            for observation in view.observations
            if observation.observation_id in included_observation_ids
        ),
        "beliefs": view.beliefs[-MAX_RESTRICTED_CONTINUITY_ENTRIES:],
        "memory_traces": view.memory_traces[-MAX_RESTRICTED_CONTINUITY_ENTRIES:],
        "interpreted_claims": view.interpreted_claims[
            -MAX_RESTRICTED_CONTINUITY_ENTRIES:
        ],
        "accessible_diary_entries": view.accessible_diary_entries[
            -MAX_RESTRICTED_CONTINUITY_ENTRIES:
        ],
    }
    counts = {
        name: {
            "total": len(entries),
            "included": len(projected[name]),
            "omitted": len(entries) - len(projected[name]),
            "required": (
                len(required_observations)
                if name == "delivered_observations"
                else len(entries)
            ),
            "required_omitted": (
                len(required_observations)
                - len(
                    {
                        observation.observation_id
                        for observation in projected["delivered_observations"]
                    }
                    & required_observation_ids
                )
                if name == "delivered_observations"
                else len(entries) - len(projected[name])
            ),
        }
        for name, entries in collections.items()
    }
    delivered_ids = {
        observation.observation_id
        for observation in projected["delivered_observations"]
    }
    trace_ids = {trace.trace_id for trace in projected["memory_traces"]}
    source_links_complete = (
        all(
            set(belief.source_observation_ids).issubset(delivered_ids)
            for belief in projected["beliefs"]
        )
        and all(
            trace.source_observation_id in delivered_ids
            for trace in projected["memory_traces"]
        )
        and all(
            claim.origin_trace_id in trace_ids
            for claim in projected["interpreted_claims"]
        )
        and all(
            set(entry.source_observation_ids).issubset(delivered_ids)
            for entry in projected["accessible_diary_entries"]
        )
        and (
            view.contextual_stance is None
            or (
                view.contextual_stance.source_claim_id
                in {claim.claim_id for claim in projected["interpreted_claims"]}
                and view.contextual_stance.source_trace_id in trace_ids
                and set(view.contextual_stance.source_observation_ids).issubset(
                    delivered_ids
                )
            )
        )
    )
    complete = (
        all(count["required_omitted"] == 0 for count in counts.values())
        and source_links_complete
    )
    return (
        replace(
            view,
            observations=projected["delivered_observations"],
            beliefs=projected["beliefs"],
            memory_traces=projected["memory_traces"],
            interpreted_claims=projected["interpreted_claims"],
            accessible_diary_entry_count=len(projected["accessible_diary_entries"]),
            accessible_diary_entries=projected["accessible_diary_entries"],
        ),
        {
            "kind": RESTRICTED_CONTINUITY_PROJECTION_KIND,
            "maximum_entries_per_collection": MAX_RESTRICTED_CONTINUITY_ENTRIES,
            "complete": complete,
            "source_links_complete": source_links_complete,
            "collections": counts,
        },
    )


def _grounded_claim_options(view: AgentView) -> list[dict[str, object]]:
    options: list[dict[str, object]] = []
    for belief in view.beliefs:
        options.append(
            {
                "source_kind": "belief",
                "source_id": belief.belief_id,
                "proposition": belief.proposition,
                "asserted_value": belief.asserted_value,
                "evidence_observation_ids": list(belief.source_observation_ids),
                "private_belief_id": belief.belief_id,
            }
        )
    trace_by_id = {trace.trace_id: trace for trace in view.memory_traces}
    for claim in view.interpreted_claims:
        trace = trace_by_id.get(claim.origin_trace_id)
        if trace is None:
            continue
        options.append(
            {
                "source_kind": "interpreted_claim",
                "source_id": claim.claim_id,
                "proposition": claim.proposition,
                "asserted_value": claim.asserted_value,
                "evidence_observation_ids": [trace.source_observation_id],
                "private_belief_id": None,
            }
        )
    return options


def _action_affordances(view: AgentView) -> dict[str, dict[str, object]]:
    delivered_ids = [observation.observation_id for observation in view.observations]
    claim_options = _grounded_claim_options(view)
    pressure_options = [
        {
            "evidence_observation_id": observation.observation_id,
            "pressure": observation.details["pressure"],
            "pressure_reason": observation.details["reason"],
        }
        for observation in view.observations
        if observation.details.get("evidence_kind") == "social_pressure"
        and isinstance(observation.details.get("pressure"), (int, float))
        and not isinstance(observation.details.get("pressure"), bool)
        and isinstance(observation.details.get("reason"), str)
    ]
    diary_entries = [
        {
            "object_id": view.accessible_diary_id,
            "entry_id": entry.entry_id,
        }
        for entry in view.accessible_diary_entries
        if view.accessible_diary_id is not None
    ]
    affordances = {
        "travel": {
            "currently_applicable": bool(view.reachable_destinations),
            "parameter_options": {"destination": list(view.reachable_destinations)},
        },
        "work": {
            "currently_applicable": view.work_action_available,
            "parameter_options": {},
        },
        "consult_official_record": {
            "currently_applicable": bool(view.consultable_official_record_ids),
            "parameter_options": {
                "artifact_id": list(view.consultable_official_record_ids)
            },
        },
        "request_allocation": {
            "currently_applicable": view.allocation_action_available,
            "parameter_options": {
                "requested_units": {
                    "minimum": 1,
                    "suggested": max(1, view.remaining_required_units),
                },
                "evidence_observation_ids": delivered_ids,
            },
        },
        "speak": {
            "currently_applicable": bool(claim_options and delivered_ids),
            "parameter_options": {
                "grounded_claims": claim_options,
                "evidence_observation_ids": delivered_ids,
                "pressure_pairs": pressure_options,
            },
        },
        "write_diary": {
            "currently_applicable": bool(
                view.accessible_diary_id is not None and claim_options
            ),
            "parameter_options": {
                "object_id": (
                    [view.accessible_diary_id]
                    if view.accessible_diary_id is not None
                    else []
                ),
                "grounded_claims": claim_options,
            },
        },
        "read_diary": {
            "currently_applicable": bool(diary_entries),
            "parameter_options": {"entries": diary_entries},
        },
        "wait": {"currently_applicable": True, "parameter_options": {}},
    }
    if "household" in view.decision_vocabulary:
        affordances["household"] = {
            "currently_applicable": view.household_action_available,
            "parameter_options": {},
        }
    office_actions = {
        "say": "Anyone within earshot can hear the exact text supplied in 'words'.",
        "leave": "Leave the office without speaking.",
        "recall": (
            "Privately search your past experiences once using words in 'subject'. "
            "Choose again after seeing the result."
        ),
    }
    if "say" in view.decision_vocabulary:
        office_actions["wait"] = "Stay silent and let the moment pass."
    for kind in view.decision_vocabulary:
        if kind in office_actions:
            affordances[kind] = {
                "currently_applicable": kind in view.valid_actions,
                "description": office_actions[kind],
                "parameter_options": {},
            }
    return {
        kind: options
        for kind, options in affordances.items()
        if kind in view.decision_vocabulary
    }


def model_input_from_view(view: AgentView) -> dict[str, object]:
    """Serialize only the restricted agent view into detached JSON-like data."""
    continuity_view, continuity_projection = _restricted_continuity_view(view)
    stance = continuity_view.contextual_stance
    affordances = _action_affordances(continuity_view)
    state: dict[str, object] = {
        "location": continuity_view.location,
        "aim": continuity_view.aim,
        "required_resource_id": continuity_view.required_resource_id,
        "required_units": continuity_view.required_units,
        "resource_holdings": to_plain_data(continuity_view.resource_holdings),
        "remaining_required_units": continuity_view.remaining_required_units,
        "obligations": list(continuity_view.obligations),
    }
    if continuity_view.known_obligation_deadlines:
        state["known_obligation_deadlines"] = [
            {
                "obligation": deadline.obligation,
                "required_action_kind": deadline.required_action_kind,
                "required_location": deadline.required_location,
                "deadline_tick": deadline.deadline_tick,
            }
            for deadline in continuity_view.known_obligation_deadlines
        ]
    model_input = {
        "tick": continuity_view.tick,
        "character": {
            "agent_id": continuity_view.agent_id,
            "display_name": continuity_view.display_name,
            "role": continuity_view.role,
        },
        "state": state,
        "decision_history": _decision_history_data(continuity_view),
        "continuity_projection": continuity_projection,
        "delivered_observations": [
            {
                "observation_id": observation.observation_id,
                "agent_id": observation.agent_id,
                "event_id": observation.event_id,
                "source": observation.source,
                "delivery_tick": observation.delivery_tick,
                "details": to_plain_data(observation.details),
            }
            for observation in continuity_view.observations
        ],
        "understanding": {
            "beliefs": [
                {
                    "belief_id": belief.belief_id,
                    "proposition": belief.proposition,
                    "asserted_value": belief.asserted_value,
                    "source_observation_ids": list(belief.source_observation_ids),
                    "confidence": belief.confidence,
                    "last_updated_tick": belief.last_updated_tick,
                    "context": belief.context,
                    "conflicts_with": list(belief.conflicts_with),
                }
                for belief in continuity_view.beliefs
            ],
            "memory_traces": [
                {
                    "trace_id": trace.trace_id,
                    "source_observation_id": trace.source_observation_id,
                    "source_event_id": trace.source_event_id,
                    "source": trace.source,
                    "evidence_kind": trace.evidence_kind,
                    "interpreted_claim_id": trace.interpreted_claim_id,
                    "proposition": trace.proposition,
                    "asserted_value": trace.asserted_value,
                    "delivery_tick": trace.delivery_tick,
                    "period_id": trace.period_id,
                }
                for trace in continuity_view.memory_traces
            ],
            "interpreted_claims": [
                {
                    "claim_id": claim.claim_id,
                    "proposition": claim.proposition,
                    "asserted_value": claim.asserted_value,
                    "period_id": claim.period_id,
                    "origin_trace_id": claim.origin_trace_id,
                    "conflicts_with": list(claim.conflicts_with),
                }
                for claim in continuity_view.interpreted_claims
            ],
            "contextual_stance": (
                {
                    "context": stance.context,
                    "proposition": stance.proposition,
                    "asserted_value": stance.asserted_value,
                    "source_claim_id": stance.source_claim_id,
                    "source_trace_id": stance.source_trace_id,
                    "source_observation_ids": list(stance.source_observation_ids),
                    "pressure_observation_id": stance.pressure_observation_id,
                    "selected_tick": stance.selected_tick,
                }
                if stance is not None
                else None
            ),
        },
        "accessible_objects": {
            "diary": (
                {
                    "object_id": continuity_view.accessible_diary_id,
                    "entry_count": continuity_view.accessible_diary_entry_count,
                    "entries": [
                        {
                            "entry_id": entry.entry_id,
                            "proposition": entry.proposition,
                            "asserted_value": entry.asserted_value,
                            "source_observation_ids": list(
                                entry.source_observation_ids
                            ),
                            "started_tick": entry.started_tick,
                            "completed_tick": entry.completed_tick,
                        }
                        for entry in continuity_view.accessible_diary_entries
                    ],
                }
                if continuity_view.accessible_diary_id is not None
                else None
            ),
            "consultable_official_record_ids": list(
                continuity_view.consultable_official_record_ids
            ),
        },
        "action_contract": {
            "supported_kinds": list(view.decision_vocabulary),
            "currently_applicable_kinds": [
                kind
                for kind in view.decision_vocabulary
                if affordances[kind]["currently_applicable"]
            ],
            "parameters_by_kind": action_parameter_contract_data(
                view.decision_vocabulary
            ),
            "affordances_by_kind": affordances,
        },
    }
    recall = continuity_view.private_recall
    if recall is not None:
        model_input["private_recall"] = {
            "cue": recall.cue,
            "source_observation_id": recall.observation_id,
            "matched": recall.observation_id is not None,
        }
    return model_input
