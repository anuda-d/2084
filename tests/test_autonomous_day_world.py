import json
import io
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from unittest.mock import patch

from policies.mara.harness import MaraHarness
from policies.clients.ollama import OllamaDecisionClient
from simulation.world.routine import (
    AUTONOMOUS_DAY_MARA_ACTION_CONTINUITY_RULES,
    AUTONOMOUS_DAY_MARA_RESOLVER_KINDS,
    autonomous_day_mara_valid_actions,
)
from scenarios.autonomous_day import ILAN_ID, MARA_ID, build_autonomous_day, main
from observer.day_terminal import _focal_update_sort_key, render_autonomous_day
from observer.day_inspector import autonomous_day_inspector_data
from policies.clients.recorded import RecordedDecisionArchive, RecordedDecisionError
from policies.mara.context import model_input_from_view
from simulation.actions import ActionAttempt, ActionResult
from simulation.agents import (
    MAX_RESTRICTED_DECISION_INPUT_BYTES,
    ActionContinuityRequirement,
    MAX_RETAINED_PRIVATE_DECISION_RECORD_BYTES,
)
from simulation.runtime.eligibility import DecisionTrigger, DecisionTriggerKind
from simulation.runtime.scheduling import ScheduledWork, TemporalPhase
from simulation.runtime.time import SimulatedTime


class _SequenceClient:
    def __init__(self, *responses):
        self._responses = responses
        self.inputs = []

    def choose(self, model_input):
        self.inputs.append(model_input)
        response = self._responses[len(self.inputs) - 1]
        if isinstance(response, BaseException):
            raise response
        return response


class _IlanAttemptPolicy:
    def __init__(self, choose):
        self._choose = choose

    def choose(self, view):
        return self._choose(view)


class AutonomousDayWorldTests(unittest.TestCase):
    def test_action_continuity_table_covers_the_resolver_vocabulary(self):
        rules = AUTONOMOUS_DAY_MARA_ACTION_CONTINUITY_RULES

        self.assertEqual(set(rules), set(AUTONOMOUS_DAY_MARA_RESOLVER_KINDS))
        self.assertEqual(
            set(autonomous_day_mara_valid_actions("home"))
            | set(autonomous_day_mara_valid_actions("workplace")),
            set(AUTONOMOUS_DAY_MARA_RESOLVER_KINDS),
        )
        self.assertEqual(rules["travel"].retention, "canonical_current_state")
        self.assertEqual(rules["wait"].retention, "recent_result_only")
        self.assertEqual(
            {
                kind: rule.obligation
                for kind, rule in rules.items()
                if rule.retention == "fulfilled_obligation_requirement"
            },
            {
                "work": "workplace shift",
                "household": "household time",
            },
        )

    def test_inspector_reports_sanitized_model_decision_status_sequence(self):
        client = _SequenceClient(
            TimeoutError("private provider detail"),
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after retry",
                "decision_reason": "the morning remains quiet",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the bulletin",
                "decision_reason": "no immediate action is needed",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="inspector-decision-status-sequence-test",
            ),
        )

        inspector = autonomous_day_inspector_data(day, day.run())
        model_path = inspector["model_path"]

        self.assertEqual(
            model_path["decision_status_sequence"],
            [
                {
                    "tick": 420,
                    "status": "failed",
                    "failure_kind": "timeout",
                    "provider_call_attempted": True,
                    "validation_status": "accepted",
                    "resolution_status": "completed",
                    "resolved_tick": 420,
                    "dispatch": {"sequence": 1, "phase": "decision"},
                },
                {
                    "tick": 450,
                    "status": "selected",
                    "failure_kind": None,
                    "provider_call_attempted": True,
                    "validation_status": "accepted",
                    "resolution_status": "completed",
                    "resolved_tick": 450,
                    "dispatch": {"sequence": 2, "phase": "decision"},
                },
                {
                    "tick": 660,
                    "status": "selected",
                    "failure_kind": None,
                    "provider_call_attempted": True,
                    "validation_status": "accepted",
                    "resolution_status": "completed",
                    "resolved_tick": 660,
                    "dispatch": {"sequence": 10, "phase": "decision"},
                },
            ],
        )
        self.assertTrue(
            all(
                set(entry) == {
                    "tick",
                    "status",
                    "failure_kind",
                    "provider_call_attempted",
                    "validation_status",
                    "resolution_status",
                    "resolved_tick",
                    "dispatch",
                }
                for entry in model_path["decision_status_sequence"]
            )
        )
        runtime_decisions = [
            work
            for work in inspector["runtime"]["executed_work"]
            if work["kind"] == "decision_eligibility"
            and work["item_id"].endswith(f":{MARA_ID}")
        ]
        self.assertEqual(
            [entry["dispatch"] for entry in model_path["decision_status_sequence"]],
            [
                {"sequence": work["sequence"], "phase": work["phase"]}
                for work in runtime_decisions
            ],
        )
        serialized_status_sequence = json.dumps(
            model_path["decision_status_sequence"]
        )
        self.assertNotIn("private provider detail", serialized_status_sequence)
        self.assertNotIn("pause after retry", serialized_status_sequence)

        failed_dispatch_day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                _SequenceClient(
                    {
                        "kind": "wait",
                        "parameters": {},
                        "explanation": "pause before the forced failure",
                        "decision_reason": "the morning is quiet",
                    }
                ),
                configuration_id="inspector-uncommitted-decision-test",
            ),
        )
        original_handler = failed_dispatch_day.runtime._decision_handler
        self.assertIsNotNone(original_handler)

        def fail_after_private_decision(decision, context):
            original_handler(decision, context)
            raise RuntimeError("private decision dispatch failure")

        failed_dispatch_day.runtime._decision_handler = fail_after_private_decision
        with self.assertRaisesRegex(RuntimeError, "private decision dispatch failure"):
            failed_dispatch_day.run()
        failed_sequence = autonomous_day_inspector_data(
            failed_dispatch_day,
            failed_dispatch_day.runtime.summary(),
        )["model_path"]["decision_status_sequence"]
        self.assertEqual(len(failed_sequence), 1)
        self.assertIsNone(failed_sequence[0]["dispatch"])
        self.assertNotIn("private decision dispatch failure", json.dumps(failed_sequence))

        def incomplete_projection(view):
            model_input = model_input_from_view(view)
            continuity_projection = dict(model_input["continuity_projection"])
            continuity_projection["complete"] = False
            return {
                **model_input,
                "continuity_projection": continuity_projection,
            }

        with patch(
            "policies.mara.choice.model_input_from_view",
            side_effect=incomplete_projection,
        ):
            pre_client_day = build_autonomous_day(
                seed=42,
                mara_harness=MaraHarness.from_client(
                    _SequenceClient(),
                    configuration_id="inspector-pre-client-status-sequence-test",
                ),
            )
            pre_client_sequence = autonomous_day_inspector_data(
                pre_client_day,
                pre_client_day.run(),
            )["model_path"]["decision_status_sequence"]

        self.assertTrue(pre_client_sequence)
        self.assertTrue(
            all(
                entry["status"] == "failed"
                and entry["failure_kind"] == "continuity_projection_incomplete"
                and not entry["provider_call_attempted"]
                for entry in pre_client_sequence
            )
        )

    def test_inspector_action_results_follow_objective_event_order(self):
        client = _SequenceClient(
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause before the scheduled shift",
                "decision_reason": "the morning is quiet",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after resting",
                "decision_reason": "the completed rest needs no response",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the second wait",
                "decision_reason": "there is no immediate change",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="inspector-objective-result-order-test",
            ),
        )

        inspector = autonomous_day_inspector_data(day, day.run())
        results = inspector["history"]["action_results"]
        event_order = {
            event["event_id"]: index
            for index, event in enumerate(inspector["history"]["events"])
        }

        self.assertEqual(
            [result["actor_id"] for result in results],
            [MARA_ID, MARA_ID, ILAN_ID, ILAN_ID, MARA_ID],
        )
        self.assertEqual(
            [event_order[result["outcome_event_id"]] for result in results],
            sorted(event_order[result["outcome_event_id"]] for result in results),
        )

    def test_inspector_places_objective_tail_from_failed_dispatch(self):
        day = build_autonomous_day(seed=42)

        def record_then_commit(work, context):
            day._event_log.record(
                tick=context.current.total_minutes,
                kind="test_committed_objective_event",
                actor_id=None,
                action_id=None,
                details={"source": "committed"},
            )

        def record_then_fail(work, context):
            day._event_log.record(
                tick=context.current.total_minutes,
                kind="test_uncommitted_objective_event",
                actor_id=None,
                action_id=None,
                details={"source": "test"},
            )
            raise RuntimeError("private-failure-marker")

        day.runtime._handlers["test_committed_handler"] = record_then_commit
        day.runtime._handlers["test_uncommitted_handler"] = record_then_fail
        due_time = SimulatedTime(15)
        day.runtime.schedule(
            ScheduledWork(
                "committed-first-work-id",
                due_time,
                TemporalPhase.SCHEDULED_WORLD,
                "test_committed_handler",
            )
        )
        day.runtime.schedule(
            ScheduledWork(
                "private-uncommitted-work-id",
                due_time,
                TemporalPhase.SCHEDULED_WORLD,
                "test_uncommitted_handler",
            )
        )

        with self.assertRaisesRegex(RuntimeError, "private-failure-marker"):
            day.run()

        inspector = autonomous_day_inspector_data(day, day.runtime.summary())
        self.assertEqual(inspector["runtime"]["executed_work_count"], 1)
        self.assertEqual(
            inspector["runtime"]["runtime_failure"]["failed_dispatch"],
            {
                "due_time": due_time.to_data(),
                "phase": "scheduled_world",
                "sequence": 2,
            },
        )
        self.assertEqual(
            inspector["history"]["events"],
            [
                {
                    "event_id": "event-0001",
                    "tick": 15,
                    "kind": "test_committed_objective_event",
                    "actor_id": None,
                    "action_id": None,
                    "caused_by": [],
                    "details": {"source": "committed"},
                    "dispatch": {
                        "sequence": 1,
                        "phase": "scheduled_world",
                    },
                },
                {
                    "event_id": "event-0002",
                    "tick": 15,
                    "kind": "test_uncommitted_objective_event",
                    "actor_id": None,
                    "action_id": None,
                    "caused_by": [],
                    "details": {"source": "test"},
                    "dispatch": None,
                }
            ],
        )
        self.assertEqual(
            inspector["history"]["uncommitted_objective_tail"],
            {
                "events": [inspector["history"]["events"][1]],
                "observations": [],
                "action_results": [],
            },
        )
        rendered = json.dumps(inspector)
        self.assertNotIn("private-failure-marker", rendered)
        self.assertNotIn("private-uncommitted-work-id", rendered)
        self.assertNotIn("private-second", rendered)
        self.assertNotIn("test_uncommitted_handler", rendered)

    def test_inspector_exposes_consumed_decisions_and_understanding_transitions(
        self,
    ):
        client = _SequenceClient(
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "rest before the workday",
                "decision_reason": "the morning is quiet",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after resting",
                "decision_reason": "rest is complete",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after the bulletin",
                "decision_reason": "the bulletin needs no action",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="inspector-causal-evidence-test",
            ),
        )

        inspector = autonomous_day_inspector_data(day, day.run())

        self.assertEqual(
            inspector["runtime"]["consumed_decisions"],
            [
                {
                    "actor_id": MARA_ID,
                    "due_time": SimulatedTime(420).to_data(),
                    "scheduled_work_id": "decision:420:mara-vale",
                    "triggers": [
                        {
                            "kind": "scheduled_wake",
                            "source_id": "autonomous-day-mara-morning-wake",
                        }
                    ],
                },
                {
                    "actor_id": MARA_ID,
                    "due_time": SimulatedTime(480).to_data(),
                    "scheduled_work_id": "decision:480:mara-vale",
                    "triggers": [
                        {
                            "kind": "action_result",
                            "source_id": "event-0003",
                        }
                    ],
                },
                {
                    "actor_id": ILAN_ID,
                    "due_time": SimulatedTime(510).to_data(),
                    "scheduled_work_id": "decision:510:ilan-reed",
                    "triggers": [
                        {
                            "kind": "observation_delivered",
                            "source_id": "observation-0001",
                        }
                    ],
                },
                {
                    "actor_id": MARA_ID,
                    "due_time": SimulatedTime(660).to_data(),
                    "scheduled_work_id": "decision:660:mara-vale",
                    "triggers": [
                        {
                            "kind": "observation_delivered",
                            "source_id": "observation-0002",
                        }
                    ],
                },
            ],
        )
        observation = next(
            item
            for item in inspector["history"]["observations"]
            if item["agent_id"] == MARA_ID
        )
        self.assertEqual(
            inspector["history"]["understanding_transitions"],
            [
                {
                    "agent_id": MARA_ID,
                    "tick": 660,
                    "source_observation_id": observation["observation_id"],
                    "source_event_id": observation["event_id"],
                    "trace_id": f"trace-{observation['observation_id']}",
                    "claim_id": f"claim-{observation['observation_id']}",
                    "claim_created": True,
                    "dispatch": {
                        "sequence": 10,
                        "phase": "understanding_update",
                    },
                }
            ],
        )
        inspector["history"]["understanding_transitions"][0]["claim_id"] = (
            "forged-claim"
        )
        self.assertEqual(
            autonomous_day_inspector_data(day, day.run())["history"][
                "understanding_transitions"
            ][0]["claim_id"],
            f"claim-{observation['observation_id']}",
        )
        self.assertNotIn("model_input", json.dumps(inspector))
        self.assertNotIn("private_decision_records", json.dumps(inspector))

    def test_inspector_links_committed_objective_history_to_runtime_dispatches(self):
        day = build_autonomous_day(seed=42)

        inspector = autonomous_day_inspector_data(day, day.run())

        self.assertEqual(
            [event["dispatch"] for event in inspector["history"]["events"]],
            [
                {"sequence": 1, "phase": "scheduled_world"},
                {"sequence": 2, "phase": "scheduled_world"},
                {"sequence": 4, "phase": "decision"},
                {"sequence": 4, "phase": "decision"},
                {"sequence": 5, "phase": "action_completion"},
            ],
        )
        self.assertEqual(
            inspector["history"]["observations"][0]["dispatch"],
            {"sequence": 3, "phase": "observation_delivery"},
        )
        self.assertEqual(
            inspector["history"]["observations"][1]["dispatch"],
            {"sequence": 6, "phase": "observation_delivery"},
        )
        self.assertEqual(
            inspector["history"]["action_results"][0]["dispatch"],
            {"sequence": 4, "phase": "decision"},
        )
        self.assertEqual(
            inspector["history"]["action_results"][1]["dispatch"],
            {"sequence": 5, "phase": "action_completion"},
        )
        self.assertEqual(
            inspector["history"]["understanding_transitions"][0]["dispatch"],
            {"sequence": 7, "phase": "understanding_update"},
        )

    def test_harness_choice_becomes_private_evidence_and_resolved_wait(self):
        client = _SequenceClient(
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause at home before the morning shift",
                "decision_reason": "the available information supports waiting",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after completing a rest period",
                "decision_reason": "the completed rest leaves no immediate task",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after reading the home bulletin",
                "decision_reason": "the delivery does not require immediate travel",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="deterministic-autonomous-day-test",
            ),
        )
        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        self.assertEqual(len(client.inputs), 3)
        self.assertEqual(
            client.inputs[0]["action_contract"]["supported_kinds"],
            ["household", "travel", "wait"],
        )
        self.assertEqual(
            client.inputs[0]["action_contract"]["currently_applicable_kinds"],
            ["household", "travel", "wait"],
        )
        self.assertEqual(
            [event.kind for event in day.events if event.actor_id == MARA_ID],
            [
                "action_attempted",
                "rest_completed",
                "action_attempted",
                "wait_completed",
                "action_attempted",
                "wait_completed",
            ],
        )
        mara = day.world.agents[MARA_ID]
        self.assertEqual(
            [attempt.kind for attempt in mara.action_history],
            ["wait", "wait", "wait"],
        )
        self.assertEqual(
            [result.status for result in mara.action_results],
            ["completed", "completed", "completed"],
        )
        self.assertEqual(
            [record.status for record in day.private_decision_records],
            ["selected", "selected", "selected"],
        )
        self.assertTrue(
            all(
                record.validation_status == "accepted"
                and record.resolution_status == "completed"
                and record.action_id is not None
                and record.outcome_event_id is not None
                for record in day.private_decision_records
            )
        )
        self.assertGreater(day.private_decision_records_bytes, 0)
        self.assertNotIn("institution_records", client.inputs[2])
        self.assertEqual(
            client.inputs[2]["delivered_observations"][0]["details"]["current_status"],
            "reduced",
        )
        model_path = autonomous_day_inspector_data(day, summary)["model_path"]
        self.assertEqual(
            {
                key: model_path[key]
                for key in (
                    "configured",
                    "exercised",
                    "decision_status_counts",
                    "provider_failure_count",
                )
            },
            {
                "configured": True,
                "exercised": True,
                "decision_status_counts": {"selected": 3},
                "provider_failure_count": 0,
            },
        )
        self.assertEqual(
            model_path["growth"],
            {
                "peak_restricted_input_bytes": max(
                    record.model_input_bytes
                    for record in day.private_decision_records
                ),
                "maximum_restricted_input_bytes": (
                    MAX_RESTRICTED_DECISION_INPUT_BYTES
                ),
                "retained_private_record_count": 3,
                "peak_retained_private_record_bytes": (
                    day.peak_retained_private_decision_records_bytes
                ),
                "maximum_retained_private_record_bytes": (
                    MAX_RETAINED_PRIVATE_DECISION_RECORD_BYTES
                ),
                "peak_context_counts": {
                    "decision_history": {
                        "attempts_included": 2,
                        "results_included": 2,
                        "continuity_requirements_included": 0,
                        "active_continuity_requirements": 0,
                        "total_attempts": 2,
                        "total_results": 2,
                        "omitted_attempts": 0,
                        "omitted_results": 0,
                    },
                    "peak_delivered_observation_count": 1,
                    "understanding": {
                        "beliefs": 0,
                        "memory_traces": 1,
                        "interpreted_claims": 1,
                        "contextual_stance_present": 0,
                    },
                },
            },
        )
        self.assertGreater(
            model_path["growth"]["peak_retained_private_record_bytes"],
            day.private_decision_records_bytes - 1,
        )
        self.assertNotIn("model_input", model_path["growth"])
        self.assertNotIn("private_decision_records", model_path["growth"])
        self.assertNotIn("delivered_observations", model_path["growth"])
        self.assertNotIn("model_input", model_path)
        self.assertNotIn("private_decision_records", model_path)

    def test_completed_rest_dispatches_later_action_result_decision(self):
        client = _SequenceClient(
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "rest at home before leaving",
                "decision_reason": "the scheduled wake allows a quiet interval",
            },
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "leave home after resting",
                "decision_reason": "the workplace is reachable after rest",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after arriving",
                "decision_reason": "arrival creates a new decision opportunity",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after hearing Ilan",
                "decision_reason": "the testimony creates a fresh choice",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="deterministic-autonomous-day-rest-test",
            ),
        )
        dispatched = []
        original_handler = day.runtime._decision_handler
        self.assertIsNotNone(original_handler)

        def capture_decision(decision, context):
            if decision.actor_id == MARA_ID:
                dispatched.append(decision)
            original_handler(decision, context)

        day.runtime._decision_handler = capture_decision

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        rest_completed = next(
            event for event in day.events if event.kind == "rest_completed"
        )
        self.assertEqual(rest_completed.tick, 480)
        self.assertEqual(rest_completed.details["duration_minutes"], 60)
        self.assertEqual(rest_completed.caused_by, ("event-0001",))
        self.assertEqual(client.inputs[1]["tick"], 480)
        self.assertEqual(client.inputs[1]["state"]["location"], "home")
        self.assertEqual(
            dispatched[1].triggers,
            (
                DecisionTrigger(
                    kind=DecisionTriggerKind.ACTION_RESULT,
                    source_id=rest_completed.event_id,
                ),
            ),
        )
        self.assertEqual(
            [
                (item.phase, item.kind)
                for item in summary.executed_work
                if item.due_time.total_minutes == 480
            ],
            [
                ("scheduled_world", "autonomous_day_supporting_work_start"),
                ("action_completion", "autonomous_day_mara_rest_completion"),
                ("decision", "decision_eligibility"),
            ],
        )

    def test_safe_failure_wait_does_not_become_rest(self):
        client = _SequenceClient(
            TimeoutError("unavailable provider"),
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the retry succeeds",
                "decision_reason": "there is no immediate movement to make",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after reading the home bulletin",
                "decision_reason": "the delivered status does not require travel",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="deterministic-autonomous-day-failure-test",
            ),
        )
        dispatched = []
        original_handler = day.runtime._decision_handler
        self.assertIsNotNone(original_handler)

        def capture_decision(decision, context):
            if decision.actor_id == MARA_ID:
                dispatched.append(decision)
            original_handler(decision, context)

        day.runtime._decision_handler = capture_decision

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        self.assertEqual(len(client.inputs), 3)
        self.assertEqual([model_input["tick"] for model_input in client.inputs], [420, 450, 660])
        self.assertEqual(
            [event.kind for event in day.events if event.actor_id == MARA_ID],
            [
                "action_attempted",
                "wait_completed",
                "action_attempted",
                "wait_completed",
                "action_attempted",
                "wait_completed",
            ],
        )
        self.assertFalse(any(event.kind == "rest_completed" for event in day.events))
        self.assertEqual(
            [record.status for record in day.private_decision_records],
            ["failed", "selected", "selected"],
        )
        self.assertEqual(
            autonomous_day_inspector_data(day, summary)["model_path"][
                "decision_status_counts"
            ],
            {"failed": 1, "selected": 2},
        )
        self.assertEqual(
            autonomous_day_inspector_data(day, summary)["model_path"][
                "provider_failure_count"
            ],
            1,
        )
        self.assertEqual(
            dispatched[1].triggers,
            (
                DecisionTrigger(
                    kind=DecisionTriggerKind.SAFE_FAILURE_RETRY,
                    source_id="model-decision-mara-vale-0420",
                ),
            ),
        )
        self.assertEqual(
            summary.to_data()["decision_counts_by_actor"],
            {ILAN_ID: 1, MARA_ID: 3},
        )

    def test_inspector_provider_failure_count_excludes_pre_client_failures(self):
        def incomplete_projection(view):
            model_input = model_input_from_view(view)
            continuity_projection = dict(model_input["continuity_projection"])
            continuity_projection["complete"] = False
            model_input["continuity_projection"] = continuity_projection
            return model_input

        client = _SequenceClient(
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "this response must not be used",
                "decision_reason": "continuity failure precedes this client",
            }
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="deterministic-autonomous-day-pre-client-failure",
            ),
        )

        with patch(
            "policies.mara.choice.model_input_from_view",
            side_effect=incomplete_projection,
        ):
            summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        self.assertEqual(client.inputs, [])
        self.assertTrue(day.private_decision_records)
        self.assertTrue(
            all(
                record.status == "failed"
                and not record.provider_call_attempted
                and record.failure_kind == "continuity_projection_incomplete"
                for record in day.private_decision_records
            )
        )
        model_path = autonomous_day_inspector_data(day, summary)["model_path"]
        self.assertGreater(model_path["decision_status_counts"]["failed"], 0)
        self.assertEqual(model_path["provider_failure_count"], 0)

        integrity_key = b"autonomous-day-pre-client-failure"
        archive = RecordedDecisionArchive.seal(
            day.private_decision_records,
            integrity_key=integrity_key,
        )
        replay = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_recorded_archive(
                archive,
                integrity_key=integrity_key,
            ),
        )
        with patch(
            "policies.mara.choice.model_input_from_view",
            side_effect=incomplete_projection,
        ):
            replay_summary = replay.run()

        self.assertTrue(replay_summary.reached_end_boundary)
        self.assertEqual(
            [
                record.provider_call_attempted
                for record in replay.private_decision_records
            ],
            [
                record.provider_call_attempted
                for record in day.private_decision_records
            ],
        )
        self.assertEqual(
            autonomous_day_inspector_data(replay, replay_summary)["model_path"][
                "provider_failure_count"
            ],
            0,
        )

    def test_inspector_provider_failure_count_excludes_oversized_ollama_input(self):
        class _TransportMustNotBeCalled:
            def post_json(self, **_call):
                raise AssertionError("oversized input must not reach transport")

        client = OllamaDecisionClient(
            base_url="http://10.255.255.1:11434",
            model="qwen3:4b-instruct",
            transport=_TransportMustNotBeCalled(),
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id=client.configuration_id,
                authorship_identity=client.authorship_identity,
            ),
        )
        day.world.agents[MARA_ID].aim = "x" * MAX_RESTRICTED_DECISION_INPUT_BYTES

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        model_path = autonomous_day_inspector_data(day, summary)["model_path"]
        self.assertGreater(model_path["decision_status_counts"]["failed"], 0)
        self.assertEqual(model_path["provider_failure_count"], 0)
        self.assertTrue(
            all(
                record.failure_kind == "restricted_input_too_large"
                and not record.provider_call_attempted
                for record in day.private_decision_records
            )
        )

    def test_completed_travel_dispatches_action_result_decision(self):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "leave home for the workplace",
                "decision_reason": "the authored work obligation is nearby",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after arriving at the workplace",
                "decision_reason": "arrival creates a new decision opportunity",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after hearing Ilan",
                "decision_reason": "the testimony creates a fresh choice",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="deterministic-autonomous-day-test",
            ),
        )
        dispatched = []
        original_handler = day.runtime._decision_handler
        self.assertIsNotNone(original_handler)

        def capture_decision(decision, context):
            if decision.actor_id == MARA_ID:
                dispatched.append(decision)
            original_handler(decision, context)

        day.runtime._decision_handler = capture_decision

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        self.assertEqual(len(client.inputs), 3)
        self.assertEqual(client.inputs[1]["tick"], 450)
        self.assertEqual(client.inputs[1]["state"]["location"], "workplace")
        self.assertEqual(day.world.agents[MARA_ID].location, "workplace")
        self.assertEqual(
            [
                observation.details["evidence_kind"]
                for observation in day.world.agents[MARA_ID].observations
            ],
            ["social_testimony"],
        )
        self.assertEqual(
            [
                event.kind
                for event in day.events
                if event.actor_id == MARA_ID and event.tick <= 450
            ],
            [
                "action_attempted",
                "travel_completed",
                "action_attempted",
                "wait_completed",
            ],
        )
        travel_completed = next(
            event for event in day.events if event.kind == "travel_completed"
        )
        action_result_work = next(
            item
            for item in summary.executed_work
            if item.due_time.total_minutes == 450
            and item.kind == "decision_eligibility"
        )
        self.assertEqual(travel_completed.tick, 450)
        self.assertEqual(action_result_work.phase, "decision")
        self.assertEqual(
            [
                result.action_kind
                for result in day.world.agents[MARA_ID].action_results
                if result.resolved_tick <= 450
            ],
            ["travel", "wait"],
        )
        self.assertEqual(
            len(
                [
                    decision
                    for decision in dispatched
                    if decision.due_time <= SimulatedTime(450)
                ]
            ),
            2,
        )
        self.assertEqual(
            dispatched[1].triggers,
            (
                DecisionTrigger(
                    kind=DecisionTriggerKind.ACTION_RESULT,
                    source_id=travel_completed.event_id,
                ),
            ),
        )
        self.assertEqual(
            summary.to_data()["decision_counts_by_actor"],
            {ILAN_ID: 1, MARA_ID: 3},
        )

    def test_workplace_work_completes_after_model_selected_travel(self):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "leave home for the morning shift",
                "decision_reason": "the workplace obligation is reachable",
            },
            {
                "kind": "work",
                "parameters": {},
                "explanation": "begin the available ledger shift",
                "decision_reason": "arriving at the workplace makes work possible",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the shift concludes",
                "decision_reason": "the completed work creates no further obligation",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="deterministic-autonomous-day-work-test",
            ),
        )
        dispatched = []
        original_handler = day.runtime._decision_handler
        self.assertIsNotNone(original_handler)

        def capture_decision(decision, context):
            if decision.actor_id == MARA_ID:
                dispatched.append(decision)
            original_handler(decision, context)

        day.runtime._decision_handler = capture_decision

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        self.assertEqual([model_input["tick"] for model_input in client.inputs], [420, 450, 570])
        self.assertEqual(
            client.inputs[1]["action_contract"]["supported_kinds"],
            ["travel", "work", "wait"],
        )
        self.assertEqual(
            client.inputs[1]["action_contract"]["currently_applicable_kinds"],
            ["travel", "work", "wait"],
        )
        work_completed = next(
            event
            for event in day.events
            if event.kind == "work_completed" and event.actor_id == MARA_ID
        )
        self.assertEqual(work_completed.tick, 570)
        self.assertEqual(work_completed.details["duration_minutes"], 120)
        self.assertEqual(
            [result.action_kind for result in day.world.agents[MARA_ID].action_results],
            ["travel", "work", "wait"],
        )
        self.assertEqual(
            dispatched[2].triggers,
            (
                DecisionTrigger(
                    kind=DecisionTriggerKind.ACTION_RESULT,
                    source_id=work_completed.event_id,
                ),
            ),
        )

    def test_completed_work_requirement_carries_exact_action_then_clears(
        self,
    ):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "leave home for the morning shift",
                "decision_reason": "the workplace obligation is reachable",
            },
            {
                "kind": "work",
                "parameters": {},
                "explanation": "complete the available workplace shift",
                "decision_reason": "arriving at the workplace makes work possible",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the completed shift",
                "decision_reason": "the fulfilled shift needs no immediate action",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="autonomous-day-work-result-relevance-test",
            ),
        )

        day.run()

        work_result = next(
            result
            for result in day.world.agents[MARA_ID].action_results
            if result.action_kind == "work"
        )
        following_input = client.inputs[2]
        following_history = following_input["decision_history"]

        self.assertEqual(
            following_input["state"]["obligations"],
            ["household time"],
        )
        self.assertEqual(
            day.world.agents[MARA_ID].continuity_requirements,
            (),
        )
        self.assertEqual(
            following_history["projection"]["explicit_relevant_actions"],
            1,
        )
        self.assertEqual(
            following_history["projection"]["included_explicit_relevant_actions"],
            1,
        )
        self.assertIn(
            work_result.action_id,
            [result["action_id"] for result in following_history["results"]],
        )
        requirement = following_history["continuity_requirements"][0]
        self.assertEqual(requirement["reason"], "fulfilled_obligation")
        self.assertEqual(
            requirement["lifecycle"], "through_selected_decision"
        )
        self.assertEqual(requirement["attempt"]["action_id"], work_result.action_id)
        self.assertEqual(requirement["attempt"]["kind"], "work")
        self.assertEqual(requirement["result"]["action_id"], work_result.action_id)
        self.assertEqual(
            requirement["canonical_state"],
            {"field": "obligations", "removed_value": "workplace shift"},
        )

    def test_completed_work_requirement_survives_failure_retry_then_clears(self):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "leave home for the morning shift",
                "decision_reason": "the workplace obligation is reachable",
            },
            {
                "kind": "work",
                "parameters": {},
                "explanation": "complete the available workplace shift",
                "decision_reason": "arriving at the workplace makes work possible",
            },
            TimeoutError("provider unavailable after the fulfillment result"),
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the retry",
                "decision_reason": "the fulfilled shift needs no immediate action",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="autonomous-day-work-result-retry-relevance-test",
            ),
        )

        day.run()

        work_result = next(
            result
            for result in day.world.agents[MARA_ID].action_results
            if result.action_kind == "work"
        )
        for model_input in (client.inputs[2], client.inputs[3]):
            history = model_input["decision_history"]
            projection = history["projection"]
            self.assertEqual(projection["explicit_relevant_actions"], 1)
            self.assertEqual(projection["included_explicit_relevant_actions"], 1)
            self.assertIn(
                work_result.action_id,
                [
                    result["action_id"]
                    for result in history["results"]
                ],
            )
            self.assertEqual(
                history["continuity_requirements"][0]["attempt"]["action_id"],
                work_result.action_id,
            )
            self.assertEqual(
                history["continuity_requirements"][0]["result"]["action_id"],
                work_result.action_id,
            )
        self.assertEqual(
            day.world.agents[MARA_ID].continuity_requirements,
            (),
        )

    def test_repeated_work_after_fulfillment_does_not_add_a_relevance_requirement(self):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "leave home for the morning shift",
                "decision_reason": "the workplace obligation is reachable",
            },
            {
                "kind": "work",
                "parameters": {},
                "explanation": "complete the available workplace shift",
                "decision_reason": "arriving at the workplace makes work possible",
            },
            {
                "kind": "work",
                "parameters": {},
                "explanation": "continue working after the shift",
                "decision_reason": "work remains physically available",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the additional work",
                "decision_reason": "no further obligation changed",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="autonomous-day-repeated-work-relevance-test",
            ),
        )

        day.run()

        work_results = [
            result
            for result in day.world.agents[MARA_ID].action_results
            if result.action_kind == "work"
        ]
        consumed_history = client.inputs[2]["decision_history"]
        following_history = client.inputs[3]["decision_history"]

        self.assertEqual(len(work_results), 2)
        self.assertEqual(
            day.world.agents[MARA_ID].continuity_requirements,
            (),
        )
        self.assertEqual(
            consumed_history["projection"]["explicit_relevant_actions"],
            1,
        )
        self.assertIn(
            work_results[0].action_id,
            [result["action_id"] for result in consumed_history["results"]],
        )
        self.assertEqual(
            following_history["projection"]["explicit_relevant_actions"],
            0,
        )

    def test_completed_household_requirement_carries_exact_action_then_clears(
        self,
    ):
        client = _SequenceClient(
            {
                "kind": "household",
                "parameters": {},
                "explanation": "complete the household obligation at home",
                "decision_reason": "household time is available at home",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the household activity",
                "decision_reason": "the household obligation is fulfilled",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the bulletin",
                "decision_reason": "no new obligation is available",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="autonomous-day-household-result-relevance-test",
            ),
        )

        day.run()

        household_result = next(
            result
            for result in day.world.agents[MARA_ID].action_results
            if result.action_kind == "household"
        )
        following_input = client.inputs[1]
        following_history = following_input["decision_history"]

        self.assertEqual(following_input["state"]["obligations"], ["workplace shift"])
        self.assertEqual(
            day.world.agents[MARA_ID].continuity_requirements,
            (),
        )
        self.assertEqual(
            following_history["projection"]["explicit_relevant_actions"],
            1,
        )
        self.assertEqual(
            following_history["projection"]["included_explicit_relevant_actions"],
            1,
        )
        self.assertIn(
            household_result.action_id,
            [result["action_id"] for result in following_history["results"]],
        )
        requirement = following_history["continuity_requirements"][0]
        self.assertEqual(requirement["attempt"]["action_id"], household_result.action_id)
        self.assertEqual(requirement["attempt"]["kind"], "household")
        self.assertEqual(
            requirement["result"]["action_id"], household_result.action_id
        )
        self.assertEqual(
            requirement["canonical_state"],
            {"field": "obligations", "removed_value": "household time"},
        )

    def test_repeated_household_after_fulfillment_does_not_add_a_relevance_requirement(
        self,
    ):
        client = _SequenceClient(
            {
                "kind": "household",
                "parameters": {},
                "explanation": "complete the household obligation at home",
                "decision_reason": "household time is available at home",
            },
            {
                "kind": "household",
                "parameters": {},
                "explanation": "continue household activity after it is fulfilled",
                "decision_reason": "household activity remains physically available",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the additional household activity",
                "decision_reason": "no further obligation changed",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the bulletin",
                "decision_reason": "no new obligation is available",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="autonomous-day-repeated-household-relevance-test",
            ),
        )

        day.run()

        household_results = [
            result
            for result in day.world.agents[MARA_ID].action_results
            if result.action_kind == "household"
        ]
        consumed_history = client.inputs[1]["decision_history"]
        following_history = client.inputs[2]["decision_history"]

        self.assertEqual(len(household_results), 2)
        self.assertEqual(
            day.world.agents[MARA_ID].continuity_requirements,
            (),
        )
        self.assertEqual(
            consumed_history["projection"]["explicit_relevant_actions"],
            1,
        )
        self.assertEqual(
            consumed_history["projection"]["included_explicit_relevant_actions"],
            1,
        )
        self.assertIn(
            household_results[0].action_id,
            [result["action_id"] for result in consumed_history["results"]],
        )
        self.assertEqual(
            following_history["projection"]["explicit_relevant_actions"],
            0,
        )
        print("focused AD-7 continuity verification passed")

    def test_model_action_completing_at_day_end_does_not_dispatch_again(self):
        class _RepeatingHouseholdClient:
            def __init__(self):
                self.inputs = []

            def choose(self, model_input):
                self.inputs.append(model_input)
                return {
                    "kind": "household",
                    "parameters": {},
                    "explanation": "continue ordinary household activity",
                    "decision_reason": "household activity remains available",
                }

        client = _RepeatingHouseholdClient()
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="exact-boundary-action-completion-test",
            ),
        )

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        self.assertIsNone(summary.runtime_failure)
        self.assertEqual(day.world.tick, 1440)
        self.assertEqual(
            day.world.agents[MARA_ID].action_results[-1].resolved_tick,
            1440,
        )
        self.assertNotIn(1440, [model_input["tick"] for model_input in client.inputs])
        self.assertNotIn(
            1440,
            [record.tick for record in day.private_decision_records],
        )

    def test_home_household_activity_completes_after_model_selection(self):
        client = _SequenceClient(
            {
                "kind": "household",
                "parameters": {},
                "explanation": "complete a basic task at home",
                "decision_reason": "household time is available before leaving",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the household task",
                "decision_reason": "the completed task needs no immediate follow-up",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after the accessible bulletin",
                "decision_reason": "the delivered status needs no immediate action",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="deterministic-autonomous-day-household-test",
            ),
        )
        dispatched = []
        original_handler = day.runtime._decision_handler
        self.assertIsNotNone(original_handler)

        def capture_decision(decision, context):
            if decision.actor_id == MARA_ID:
                dispatched.append(decision)
            original_handler(decision, context)

        day.runtime._decision_handler = capture_decision
        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        self.assertEqual([model_input["tick"] for model_input in client.inputs], [420, 480, 660])
        self.assertEqual(
            client.inputs[0]["action_contract"]["supported_kinds"],
            ["household", "travel", "wait"],
        )
        household_completed = next(
            event for event in day.events if event.kind == "household_time_completed"
        )
        self.assertEqual(household_completed.tick, 480)
        self.assertEqual(household_completed.details["duration_minutes"], 60)
        self.assertEqual(
            [result.action_kind for result in day.world.agents[MARA_ID].action_results],
            ["household", "wait", "wait"],
        )
        self.assertEqual(
            dispatched[1].triggers,
            (
                DecisionTrigger(
                    kind=DecisionTriggerKind.ACTION_RESULT,
                    source_id=household_completed.event_id,
                ),
            ),
        )
        normal_output = render_autonomous_day(day, summary)
        self.assertIn("Day 0 08:00 | Mara completed household time.", normal_output)
        self.assertNotIn("decision_reason", normal_output)
        self.assertNotIn("Ilan", normal_output)
        self.assertNotIn("event-", normal_output)

    def test_opt_in_deadline_outcomes_require_matching_completed_activity(self):
        cases = (
            (
                "household",
                (
                    {
                        "kind": "household",
                        "parameters": {},
                        "explanation": "complete household time at home",
                        "decision_reason": "household time is available here",
                    },
                    {
                        "kind": "wait",
                        "parameters": {},
                        "explanation": "pause after household time",
                        "decision_reason": "the activity completed",
                    },
                    {
                        "kind": "wait",
                        "parameters": {},
                        "explanation": "pause after the bulletin",
                        "decision_reason": "the observation adds no action",
                    },
                ),
                "household time",
                "household",
                "home",
                480,
                630,
            ),
            (
                "work",
                (
                    {
                        "kind": "travel",
                        "parameters": {"destination": "workplace"},
                        "explanation": "travel to the workplace",
                        "decision_reason": "the workplace is reachable",
                    },
                    {
                        "kind": "work",
                        "parameters": {},
                        "explanation": "complete the workplace shift",
                        "decision_reason": "work is available here",
                    },
                    {
                        "kind": "wait",
                        "parameters": {},
                        "explanation": "pause after work",
                        "decision_reason": "the shift completed",
                    },
                ),
                "workplace shift",
                "work",
                "workplace",
                570,
                631,
            ),
        )

        for (
            name,
            responses,
            obligation,
            action_kind,
            location,
            completion_tick,
            deadline_tick,
        ) in cases:
            with self.subTest(activity=name):
                day = build_autonomous_day(
                    seed=42,
                    mara_harness=MaraHarness.from_client(
                        _SequenceClient(*responses),
                        configuration_id=f"deadline-obligation-{name}-test",
                    ),
                    include_deadline_governed_obligation_outcomes=True,
                )

                summary = day.run()

                self.assertTrue(summary.reached_end_boundary)
                activity = next(
                    event
                    for event in day.events
                    if event.actor_id == MARA_ID
                    and event.kind
                    == (
                        "work_completed"
                        if action_kind == "work"
                        else "household_time_completed"
                    )
                )
                fulfilled = next(
                    event
                    for event in day.events
                    if event.kind == "obligation_fulfilled"
                    and event.details["obligation"] == obligation
                )
                self.assertEqual(activity.tick, completion_tick)
                self.assertEqual(fulfilled.tick, completion_tick)
                self.assertEqual(fulfilled.action_id, activity.action_id)
                self.assertEqual(fulfilled.caused_by, (activity.event_id,))
                self.assertEqual(
                    dict(fulfilled.details),
                    {
                        "obligation": obligation,
                        "required_action_kind": action_kind,
                        "required_location": location,
                        "deadline_tick": deadline_tick,
                        "location_at_resolution": location,
                    },
                )
                self.assertNotIn(obligation, day.world.agents[MARA_ID].obligations)

    def test_deadline_miss_precedes_activity_completing_at_exact_boundary(self):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the workplace is reachable",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait for the transit accounts",
                "decision_reason": "no work begins yet",
            },
            {
                "kind": "work",
                "parameters": {},
                "explanation": "begin workplace work after the testimony",
                "decision_reason": "work remains available",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the physical work completes",
                "decision_reason": "the action result arrived",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="deadline-exact-boundary-test",
            ),
            include_deadline_governed_obligation_outcomes=True,
        )

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        missed = next(
            event
            for event in day.events
            if event.kind == "obligation_missed"
            and event.details["obligation"] == "workplace shift"
        )
        work_completed = next(
            event
            for event in day.events
            if event.kind == "work_completed" and event.actor_id == MARA_ID
        )
        self.assertEqual(missed.tick, 631)
        self.assertEqual(work_completed.tick, 631)
        self.assertLess(
            day.events.index(missed),
            day.events.index(work_completed),
        )
        self.assertEqual(missed.action_id, None)
        self.assertEqual(missed.caused_by, ())
        self.assertEqual(
            dict(missed.details),
            {
                "obligation": "workplace shift",
                "required_action_kind": "work",
                "required_location": "workplace",
                "deadline_tick": 631,
                "location_at_resolution": "workplace",
            },
        )
        self.assertIn("workplace shift", day.world.agents[MARA_ID].obligations)
        self.assertFalse(
            any(
                event.kind == "obligation_fulfilled"
                and event.details["obligation"] == "workplace shift"
                for event in day.events
            )
        )

    def test_arrival_alone_does_not_fulfill_deadline_governed_household_time(self):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the workplace is reachable",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait for the transit accounts",
                "decision_reason": "no activity begins yet",
            },
            {
                "kind": "travel",
                "parameters": {"destination": "home"},
                "explanation": "return home after the testimony",
                "decision_reason": "home is reachable",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after arriving home",
                "decision_reason": "arrival is not household activity",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the bulletin",
                "decision_reason": "the observation adds no action",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="deadline-arrival-alone-test",
            ),
            include_deadline_governed_obligation_outcomes=True,
        )

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        home_arrival = next(
            event
            for event in day.events
            if event.kind == "travel_completed"
            and event.details["destination"] == "home"
        )
        household_missed = next(
            event
            for event in day.events
            if event.kind == "obligation_missed"
            and event.details["obligation"] == "household time"
        )
        self.assertEqual(home_arrival.tick, 541)
        self.assertEqual(household_missed.tick, 630)
        self.assertEqual(household_missed.details["location_at_resolution"], "home")
        self.assertFalse(
            any(
                event.kind == "obligation_fulfilled"
                and event.details["obligation"] == "household time"
                for event in day.events
            )
        )
        self.assertIn("household time", day.world.agents[MARA_ID].obligations)

    def test_service_dependent_homeward_travel_changes_household_outcome(self):
        responses = (
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the workplace is reachable",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after arriving at the workplace",
                "decision_reason": "the transit accounts have not arrived",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after the official notice",
                "decision_reason": "the conflicting account is not yet delivered",
            },
            {
                "kind": "travel",
                "parameters": {"destination": "home"},
                "explanation": "return home after Ilan's testimony",
                "decision_reason": "home remains reachable",
            },
            {
                "kind": "household",
                "parameters": {},
                "explanation": "complete household time on arrival",
                "decision_reason": "household time is available at home",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after household activity",
                "decision_reason": "the immediate activity is complete",
            },
        )

        def run_comparison(recovery_minute):
            client = _SequenceClient(*responses)
            day = build_autonomous_day(
                seed=42,
                mara_harness=MaraHarness.from_client(
                    client,
                    configuration_id=(
                        "service-dependent-homeward-travel-"
                        f"{recovery_minute or 'reduced'}"
                    ),
                ),
                include_conflicting_transit_accounts=True,
                include_deadline_governed_obligation_outcomes=True,
                include_service_dependent_travel=True,
                homeward_travel_service_recovery_minute=recovery_minute,
            )
            return day, day.run(), client

        normal_day, normal_summary, normal_client = run_comparison(511)
        reduced_day, reduced_summary, reduced_client = run_comparison(None)

        self.assertTrue(normal_summary.reached_end_boundary)
        self.assertTrue(reduced_summary.reached_end_boundary)
        self.assertEqual(
            [
                (
                    observation.details["evidence_kind"],
                    observation.details["route"],
                    observation.details["service_interval_id"],
                    observation.details["asserted_status"],
                )
                for observation in normal_day.world.agents[MARA_ID].observations
            ],
            [
                (
                    observation.details["evidence_kind"],
                    observation.details["route"],
                    observation.details["service_interval_id"],
                    observation.details["asserted_status"],
                )
                for observation in reduced_day.world.agents[MARA_ID].observations
            ],
        )
        self.assertEqual(
            [
                (attempt.kind, dict(attempt.parameters))
                for attempt in normal_day.world.agents[MARA_ID].action_history
            ],
            [
                (attempt.kind, dict(attempt.parameters))
                for attempt in reduced_day.world.agents[MARA_ID].action_history
            ],
        )
        for client in (normal_client, reduced_client):
            testimony_input = client.inputs[3]
            self.assertEqual(testimony_input["tick"], 511)
            self.assertEqual(testimony_input["state"]["location"], "workplace")
            self.assertEqual(
                [
                    observation["details"]["asserted_status"]
                    for observation in testimony_input["delivered_observations"]
                ],
                ["normal", "reduced"],
            )
            self.assertNotIn("institution_records", testimony_input)
            self.assertNotIn("service_status_at_departure", json.dumps(testimony_input))

        def homeward_travel(day):
            return next(
                event
                for event in day.events
                if event.kind == "travel_completed"
                and event.details["destination"] == "home"
            )

        normal_homeward = homeward_travel(normal_day)
        reduced_homeward = homeward_travel(reduced_day)
        self.assertEqual(
            (normal_homeward.tick, dict(normal_homeward.details)),
            (
                541,
                {
                    "destination": "home",
                    "duration_minutes": 30,
                    "service_status_at_departure": "normal",
                },
            ),
        )
        self.assertEqual(
            (reduced_homeward.tick, dict(reduced_homeward.details)),
            (
                571,
                {
                    "destination": "home",
                    "duration_minutes": 60,
                    "service_status_at_departure": "reduced",
                },
            ),
        )

        def household_outcome(day):
            return next(
                event
                for event in day.events
                if event.kind in {"obligation_fulfilled", "obligation_missed"}
                and event.details["obligation"] == "household time"
            )

        self.assertEqual(household_outcome(normal_day).kind, "obligation_fulfilled")
        self.assertEqual(household_outcome(normal_day).tick, 601)
        self.assertEqual(household_outcome(reduced_day).kind, "obligation_missed")
        self.assertEqual(household_outcome(reduced_day).tick, 630)

    def test_conflict_informed_choices_have_distinct_known_deadline_outcomes(self):
        prefix = (
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the workplace is reachable",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after arriving at the workplace",
                "decision_reason": "the transit accounts have not arrived",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after the official notice",
                "decision_reason": "the conflicting account is not yet delivered",
            },
        )
        branches = {
            "work": (
                {
                    "kind": "work",
                    "parameters": {},
                    "explanation": "complete the workplace shift",
                    "decision_reason": "the known shift deadline is reachable",
                },
                {
                    "kind": "wait",
                    "parameters": {},
                    "explanation": "pause after workplace work",
                    "decision_reason": "the immediate activity is complete",
                },
            ),
            "home": (
                {
                    "kind": "travel",
                    "parameters": {"destination": "home"},
                    "explanation": "return home for household time",
                    "decision_reason": "household time remains reachable",
                },
                {
                    "kind": "household",
                    "parameters": {},
                    "explanation": "complete household time at home",
                    "decision_reason": "the known household deadline is reachable",
                },
                {
                    "kind": "wait",
                    "parameters": {},
                    "explanation": "pause after household time",
                    "decision_reason": "the immediate activity is complete",
                },
            ),
        }

        def run_branch(name):
            client = _SequenceClient(*prefix, *branches[name])
            day = build_autonomous_day(
                seed=42,
                mara_harness=MaraHarness.from_client(
                    client,
                    configuration_id=f"consequential-choice-tradeoff-{name}",
                ),
                include_conflicting_transit_accounts=True,
                include_deadline_governed_obligation_outcomes=True,
                include_consequential_choice_tradeoff_timing=True,
            )
            return day, day.run(), client

        work_day, work_summary, work_client = run_branch("work")
        home_day, home_summary, home_client = run_branch("home")

        self.assertTrue(work_summary.reached_end_boundary)
        self.assertTrue(home_summary.reached_end_boundary)
        expected_deadlines = [
            {
                "obligation": "workplace shift",
                "required_action_kind": "work",
                "required_location": "workplace",
                "deadline_tick": 632,
            },
            {
                "obligation": "household time",
                "required_action_kind": "household",
                "required_location": "home",
                "deadline_tick": 632,
            },
        ]
        for client in (work_client, home_client):
            choice_input = client.inputs[3]
            self.assertEqual(choice_input["tick"], 511)
            self.assertEqual(choice_input["state"]["location"], "workplace")
            self.assertEqual(
                choice_input["state"]["obligations"],
                ["workplace shift", "household time"],
            )
            self.assertEqual(
                choice_input["state"]["known_obligation_deadlines"],
                expected_deadlines,
            )
            self.assertEqual(
                choice_input["action_contract"]["currently_applicable_kinds"],
                ["travel", "work", "wait"],
            )
            self.assertEqual(
                choice_input["action_contract"]["affordances_by_kind"]["travel"]
                ["parameter_options"]["destination"],
                ["home", "transit_stop"],
            )
            claims = choice_input["understanding"]["interpreted_claims"]
            self.assertEqual(len(claims), 2)
            self.assertEqual(
                {claim["asserted_value"] for claim in claims},
                {0, 1},
            )
            self.assertTrue(all(claim["conflicts_with"] for claim in claims))

        def outcome_kinds(day):
            return {
                event.details["obligation"]: event.kind
                for event in day.events
                if event.kind in {"obligation_fulfilled", "obligation_missed"}
            }

        self.assertEqual(
            outcome_kinds(work_day),
            {
                "workplace shift": "obligation_fulfilled",
                "household time": "obligation_missed",
            },
        )
        self.assertEqual(
            outcome_kinds(home_day),
            {
                "workplace shift": "obligation_missed",
                "household time": "obligation_fulfilled",
            },
        )
        work_completion = next(
            event
            for event in work_day.events
            if event.kind == "work_completed" and event.actor_id == MARA_ID
        )
        household_completion = next(
            event
            for event in home_day.events
            if event.kind == "household_time_completed"
        )
        self.assertEqual(work_completion.tick, 631)
        self.assertEqual(household_completion.tick, 601)

    def test_tradeoff_timing_requires_deadline_outcomes(self):
        with self.assertRaisesRegex(ValueError, "requires deadline outcomes"):
            build_autonomous_day(include_consequential_choice_tradeoff_timing=True)

    def test_opt_in_conflict_opportunity_retains_deliveries_before_unforced_choice(
        self,
    ):
        prefix = (
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the workplace is reachable",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after arriving at the workplace",
                "decision_reason": "the transit accounts have not arrived",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after the official notice",
                "decision_reason": "the source-backed account may still arrive",
            },
        )
        branches = {
            "work": (
                {
                    "kind": "work",
                    "parameters": {},
                    "explanation": "complete the workplace shift",
                    "decision_reason": "the known shift deadline is reachable",
                },
                {
                    "kind": "wait",
                    "parameters": {},
                    "explanation": "pause after workplace work",
                    "decision_reason": "the immediate activity is complete",
                },
                {
                    "kind": "wait",
                    "parameters": {},
                    "explanation": "pause after the missed obligation",
                    "decision_reason": "the delivered result needs no forced reply",
                },
            ),
            "travel": (
                {
                    "kind": "travel",
                    "parameters": {"destination": "home"},
                    "explanation": "return home for household time",
                    "decision_reason": "household time remains reachable",
                },
                {
                    "kind": "household",
                    "parameters": {},
                    "explanation": "complete household time at home",
                    "decision_reason": "the known household deadline is reachable",
                },
                {
                    "kind": "wait",
                    "parameters": {},
                    "explanation": "pause after household time",
                    "decision_reason": "the immediate activity is complete",
                },
                {
                    "kind": "wait",
                    "parameters": {},
                    "explanation": "pause after the missed obligation",
                    "decision_reason": "the delivered result needs no forced reply",
                },
            ),
        }

        def run_branch(name):
            client = _SequenceClient(*prefix, *branches[name])
            day = build_autonomous_day(
                seed=42,
                mara_harness=MaraHarness.from_client(
                    client,
                    configuration_id=f"conflict-opportunity-{name}",
                ),
                include_conflicting_transit_accounts=True,
                include_deadline_governed_obligation_outcomes=True,
                include_obligation_outcome_delivery=True,
                include_consequential_choice_tradeoff_timing=True,
                include_conflict_opportunity_timing=True,
                include_service_dependent_travel=True,
            )
            return day, day.run(), client

        results = {name: run_branch(name) for name in branches}
        for day, summary, client in results.values():
            self.assertTrue(summary.reached_end_boundary)
            transit_change = next(
                event
                for event in day.events
                if event.kind == "transit_service_changed"
            )
            self.assertEqual(transit_change.tick, 480)

            decision = next(
                decision
                for decision in summary.consumed_decisions
                if decision.actor_id == MARA_ID
                and decision.due_time.total_minutes == 481
            )
            transit_observations = [
                observation
                for observation in day.world.agents[MARA_ID].observations
                if observation.details.get("evidence_kind")
                in {"official_transit_claim", "social_testimony"}
            ]
            self.assertEqual(len(transit_observations), 2)
            self.assertEqual(
                {
                    (
                        observation.details["evidence_kind"],
                        observation.delivery_tick,
                    )
                    for observation in transit_observations
                },
                {
                    ("official_transit_claim", 480),
                    ("social_testimony", 481),
                },
            )

            transitions = [
                transition
                for transition in day.understanding_transitions
                if transition["tick"] in {480, 481}
            ]
            self.assertEqual(
                {transition["source_observation_id"] for transition in transitions},
                {
                    observation.observation_id
                    for observation in transit_observations
                },
            )
            decision_work = next(
                work
                for work in summary.executed_work
                if work.item_id == decision.scheduled_work_id
            )
            understanding_work = [
                work
                for work in summary.executed_work
                if work.due_time.total_minutes in {480, 481}
                and work.phase == "understanding_update"
            ]
            self.assertEqual(len(understanding_work), 2)
            self.assertLess(
                max(work.sequence for work in understanding_work),
                decision_work.sequence,
            )

            choice_input = client.inputs[3]
            self.assertEqual(choice_input["tick"], 481)
            self.assertEqual(choice_input["state"]["location"], "workplace")
            self.assertEqual(
                choice_input["action_contract"]["currently_applicable_kinds"],
                ["travel", "work", "wait"],
            )
            self.assertEqual(
                choice_input["action_contract"]["affordances_by_kind"]["travel"]
                ["parameter_options"]["destination"],
                ["home", "transit_stop"],
            )
            claims = choice_input["understanding"]["interpreted_claims"]
            self.assertEqual(
                {claim["asserted_value"] for claim in claims},
                {0, 1},
            )
            self.assertEqual(
                {claim["proposition"] for claim in claims},
                {
                    "workplace-home tram service is normal",
                    "workplace-home tram service is reduced",
                },
            )
            self.assertTrue(all(claim["conflicts_with"] for claim in claims))

        selected_kinds = {}
        for name, (day, _, _) in results.items():
            record = next(
                record
                for record in day.private_decision_records
                if record.tick == 481
            )
            selected_kinds[name] = record.attempted_action_kind
            self.assertEqual(record.status, "selected")
            self.assertEqual(record.validation_status, "accepted")
            attempted = next(
                event
                for event in day.events
                if event.tick == 481
                and event.kind == "action_attempted"
                and event.actor_id == MARA_ID
            )
            self.assertEqual(
                attempted.details["action_kind"],
                record.attempted_action_kind,
            )
        self.assertEqual(selected_kinds, {"work": "work", "travel": "travel"})

    def test_conflict_opportunity_reaches_next_decision_after_arrival_at_source_minute(
        self,
    ):
        wait = {
            "kind": "wait",
            "parameters": {},
            "explanation": "leave time for the immediate situation",
            "decision_reason": "no further ordinary activity is selected",
        }
        client = _SequenceClient(
            TimeoutError("model response unavailable"),
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the workplace is reachable",
            },
            {
                "kind": "travel",
                "parameters": {"destination": "home"},
                "explanation": "travel home after the official notice",
                "decision_reason": "home is reachable",
            },
            {
                "kind": "household",
                "parameters": {},
                "explanation": "complete household time after the accounts arrive",
                "decision_reason": "household time remains possible",
            },
            *(wait for _ in range(40)),
        )
        day = build_autonomous_day(
            seed=48,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="conflict-opportunity-arrival-retention",
            ),
            include_conflicting_transit_accounts=True,
            include_deadline_governed_obligation_outcomes=True,
            include_obligation_outcome_delivery=True,
            include_consequential_choice_tradeoff_timing=True,
            include_conflict_opportunity_timing=True,
            include_service_dependent_travel=True,
        )
        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        self.assertEqual(
            next(
                event.tick
                for event in day.events
                if event.kind == "transit_service_changed"
            ),
            480,
        )
        self.assertEqual(
            [observation.delivery_tick for observation in day.world.agents[ILAN_ID].observations],
            [480],
        )
        social = [
            observation
            for observation in day.world.agents[MARA_ID].observations
            if observation.details.get("evidence_kind") == "social_testimony"
        ]
        self.assertEqual([observation.delivery_tick for observation in social], [481])

        arrival_record = next(
            record
            for record in day.private_decision_records
            if record.tick == 480
        )
        self.assertEqual(arrival_record.attempted_action_kind, "travel")
        self.assertEqual(arrival_record.resolved_tick, 540)
        conflict_input = client.inputs[3]
        self.assertEqual(conflict_input["tick"], 540)
        self.assertEqual(conflict_input["state"]["location"], "home")
        claims = conflict_input["understanding"]["interpreted_claims"]
        self.assertEqual({claim["asserted_value"] for claim in claims}, {0, 1})
        self.assertTrue(all(claim["conflicts_with"] for claim in claims))
        follow_up_record = next(
            record
            for record in day.private_decision_records
            if record.tick == 540
        )
        self.assertEqual(follow_up_record.attempted_action_kind, "household")
        self.assertEqual(follow_up_record.validation_status, "accepted")

        outcomes = {
            event.details["obligation"]: event.kind
            for event in day.events
            if event.kind in {"obligation_fulfilled", "obligation_missed"}
        }
        self.assertEqual(
            outcomes,
            {
                "household time": "obligation_fulfilled",
                "workplace shift": "obligation_missed",
            },
        )

    def test_conflict_opportunity_timing_preserves_source_and_physical_access_boundaries(
        self,
    ):
        common = {
            "include_conflicting_transit_accounts": True,
            "include_deadline_governed_obligation_outcomes": True,
            "include_consequential_choice_tradeoff_timing": True,
            "include_conflict_opportunity_timing": True,
            "include_service_dependent_travel": True,
        }
        withheld_client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the workplace is reachable",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after arriving",
                "decision_reason": "no account has arrived",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after the official notice",
                "decision_reason": "only the official account was delivered",
            },
        )
        withheld = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                withheld_client,
                configuration_id="conflict-opportunity-source-withheld",
            ),
            include_ilan_transit_source_delivery=False,
            **common,
        )
        withheld_summary = withheld.run()

        absent_client = _SequenceClient(
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "remain at home through the morning",
                "decision_reason": "no travel is required by the policy",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait at home",
                "decision_reason": "no transit account was delivered here",
            },
        )
        absent = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                absent_client,
                configuration_id="conflict-opportunity-workplace-absent",
            ),
            **common,
        )
        absent_summary = absent.run()

        self.assertTrue(withheld_summary.reached_end_boundary)
        self.assertTrue(absent_summary.reached_end_boundary)
        for day in (withheld, absent):
            transit_change = next(
                event
                for event in day.events
                if event.kind == "transit_service_changed"
            )
            self.assertEqual(transit_change.tick, 480)
            self.assertTrue(
                any(
                    event.kind == "official_transit_notice_published"
                    and event.tick == 480
                    for event in day.events
                )
            )

        self.assertEqual(withheld.world.agents[ILAN_ID].observations, [])
        self.assertFalse(
            any(event.kind == "statement_completed" for event in withheld.events)
        )
        withheld_input = next(
            model_input
            for model_input in withheld_client.inputs
            if model_input["tick"] == 480
        )
        self.assertEqual(
            [
                claim["asserted_value"]
                for claim in withheld_input["understanding"][
                    "interpreted_claims"
                ]
            ],
            [0],
        )
        self.assertNotIn("reduced", json.dumps(withheld_input))

        self.assertEqual(len(absent.world.agents[ILAN_ID].observations), 1)
        self.assertFalse(
            any(event.kind == "statement_completed" for event in absent.events)
        )
        self.assertFalse(
            any(
                observation.details.get("evidence_kind")
                in {"official_transit_claim", "social_testimony"}
                for observation in absent.world.agents[MARA_ID].observations
            )
        )
        absent_input = next(
            model_input
            for model_input in absent_client.inputs
            if model_input["tick"] == 480
        )
        self.assertEqual(absent_input["state"]["location"], "home")
        self.assertEqual(
            absent_input["understanding"]["interpreted_claims"],
            [],
        )
        self.assertNotIn("reduced", json.dumps(absent_input))
        absent_record = next(
            record
            for record in absent.private_decision_records
            if record.tick == 480
        )
        self.assertEqual(absent_record.attempted_action_kind, "wait")
        self.assertEqual(absent_record.validation_status, "accepted")

    def test_obligation_outcome_delivery_requires_deadline_outcomes(self):
        with self.assertRaisesRegex(ValueError, "requires deadline outcomes"):
            build_autonomous_day(include_obligation_outcome_delivery=True)

    def test_delivered_missed_obligation_preserves_conflict_for_follow_through(self):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the workplace is reachable",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after arriving at the workplace",
                "decision_reason": "the transit accounts have not arrived",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after the official notice",
                "decision_reason": "the conflicting account is not yet delivered",
            },
            {
                "kind": "work",
                "parameters": {},
                "explanation": "complete the workplace shift",
                "decision_reason": "the known shift deadline is reachable",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after workplace work",
                "decision_reason": "the immediate activity is complete",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after learning the household result",
                "decision_reason": "the missed household time is now known",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="consequential-choice-follow-through-test",
            ),
            include_conflicting_transit_accounts=True,
            include_deadline_governed_obligation_outcomes=True,
            include_obligation_outcome_delivery=True,
            include_consequential_choice_tradeoff_timing=True,
        )

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        missed = next(
            event
            for event in day.events
            if event.kind == "obligation_missed"
            and event.details["obligation"] == "household time"
        )
        outcome_observation = next(
            observation
            for observation in day.world.agents[MARA_ID].observations
            if observation.details.get("evidence_kind") == "obligation_outcome"
        )
        self.assertEqual(outcome_observation.event_id, missed.event_id)
        self.assertEqual(outcome_observation.delivery_tick, 632)
        self.assertEqual(
            dict(outcome_observation.details),
            {
                "evidence_kind": "obligation_outcome",
                "obligation": "household time",
                "outcome": "missed",
                "deadline_tick": 632,
                "required_action_kind": "household",
                "required_location": "home",
            },
        )

        follow_through = client.inputs[-1]
        self.assertEqual(follow_through["tick"], 632)
        self.assertIn(
            {
                "observation_id": outcome_observation.observation_id,
                "agent_id": MARA_ID,
                "event_id": missed.event_id,
                "source": "Mara's personal obligation schedule",
                "delivery_tick": 632,
                "details": dict(outcome_observation.details),
            },
            follow_through["delivered_observations"],
        )
        self.assertEqual(
            follow_through["state"]["obligations"], ["household time"]
        )
        claims = follow_through["understanding"]["interpreted_claims"]
        self.assertEqual({claim["asserted_value"] for claim in claims}, {0, 1})
        self.assertTrue(all(claim["conflicts_with"] for claim in claims))
        private_input = json.dumps(follow_through, sort_keys=True)
        self.assertNotIn("institution_records", follow_through)
        self.assertNotIn("current_status", private_input)
        self.assertNotIn("service_status_at_departure", private_input)

        delivered_decision = next(
            decision
            for decision in summary.consumed_decisions
            if decision.actor_id == MARA_ID
            and decision.due_time == SimulatedTime(632)
        )
        self.assertEqual(
            delivered_decision.triggers,
            (
                DecisionTrigger(
                    kind=DecisionTriggerKind.OBSERVATION_DELIVERED,
                    source_id=outcome_observation.observation_id,
                ),
            ),
        )
        normal_output = render_autonomous_day(day, summary)
        self.assertIn(
            "Day 0 10:32 | Mara learned that household time was missed.",
            normal_output,
        )

    def test_transit_evidence_reaches_memory_without_interrupting_work_or_household(self):
        class BusyPolicy:
            def __init__(self):
                self.views = []

            def choose(self, view):
                self.views.append(view)
                kind, parameters = {
                    420: ("travel", {"destination": "workplace"}),
                    450: ("work", {}),
                    570: ("travel", {"destination": "home"}),
                    600: ("wait", {}),
                    630: ("household", {}),
                }.get(view.tick, ("wait", {}))
                return ActionAttempt(
                    actor_id=view.agent_id, kind=kind, parameters=parameters, explanation=kind,
                )

        for conflicting in (True, False):
            with self.subTest(conflicting=conflicting):
                policy = BusyPolicy()
                day = build_autonomous_day(
                    mara_harness=policy, include_conflicting_transit_accounts=conflicting
                )
                if not conflicting:
                    day.runtime.request_decision(
                        actor_id=MARA_ID,
                        due_time=SimulatedTime(630),
                        trigger=DecisionTrigger(DecisionTriggerKind.SCHEDULED_WAKE, "home-activity"),
                    )
                day.run()
                views = {view.tick: view for view in policy.views}
                if not conflicting:
                    self.assertNotIn(660, views)
                    self.assertIn(660, [trace.delivery_tick for trace in views[690].memory_traces])
                self.assertEqual(
                    [view.tick for view in policy.views if 450 <= view.tick <= 570],
                    [450, 570],
                )
                received = [trace.delivery_tick for trace in views[570].memory_traces]
                self.assertIn(511, received)
                if conflicting:
                    self.assertIn(480, received)

    def test_obligation_outcome_delivery_does_not_interrupt_pending_activity(self):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the workplace is reachable",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after arriving at the workplace",
                "decision_reason": "the transit accounts have not arrived",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after the official notice",
                "decision_reason": "the conflicting account is not yet delivered",
            },
            {
                "kind": "work",
                "parameters": {},
                "explanation": "begin workplace work before its deadline",
                "decision_reason": "the workplace obligation remains current",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the world resolves the work",
                "decision_reason": "the delivered consequence can inform a pause",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="obligation-outcome-pending-activity-test",
            ),
            include_conflicting_transit_accounts=True,
            include_deadline_governed_obligation_outcomes=True,
            include_obligation_outcome_delivery=True,
        )

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        household_observation = next(
            observation
            for observation in day.world.agents[MARA_ID].observations
            if observation.details.get("evidence_kind") == "obligation_outcome"
            and observation.details["obligation"] == "household time"
        )
        self.assertEqual(household_observation.delivery_tick, 630)
        self.assertNotIn(630, [model_input["tick"] for model_input in client.inputs])
        self.assertEqual(client.inputs[-1]["tick"], 631)
        self.assertIn(
            household_observation.observation_id,
            {
                observation["observation_id"]
                for observation in client.inputs[-1]["delivered_observations"]
            },
        )
        self.assertFalse(
            any(
                decision.actor_id == MARA_ID
                and decision.due_time == SimulatedTime(630)
                for decision in summary.consumed_decisions
            )
        )

    def test_service_change_during_travel_does_not_retime_departure_snapshot(self):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the workplace is reachable",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after arriving at the workplace",
                "decision_reason": "the transit accounts have not arrived",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after the official notice",
                "decision_reason": "the conflicting account is not yet delivered",
            },
            {
                "kind": "travel",
                "parameters": {"destination": "home"},
                "explanation": "return home after Ilan's testimony",
                "decision_reason": "home remains reachable",
            },
            {
                "kind": "household",
                "parameters": {},
                "explanation": "complete household time on arrival",
                "decision_reason": "household time is available at home",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after household activity",
                "decision_reason": "the immediate activity is complete",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="pending-travel-service-recovery-test",
            ),
            include_conflicting_transit_accounts=True,
            include_deadline_governed_obligation_outcomes=True,
            include_service_dependent_travel=True,
            homeward_travel_service_recovery_minute=520,
        )

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        homeward = next(
            event
            for event in day.events
            if event.kind == "travel_completed"
            and event.details["destination"] == "home"
        )
        recovery = next(
            event
            for event in day.events
            if event.kind == "transit_service_changed" and event.tick == 520
        )
        self.assertEqual(
            dict(recovery.details),
            {
                "route": "workplace-home",
                "prior_status": "reduced",
                "current_status": "normal",
                "service_interval_id": "day-0-workplace-home-evening",
            },
        )
        self.assertEqual(homeward.tick, 571)
        self.assertEqual(homeward.details["duration_minutes"], 60)
        self.assertEqual(homeward.details["service_status_at_departure"], "reduced")
        self.assertNotIn(520, [model_input["tick"] for model_input in client.inputs])
        self.assertEqual(len(day.world.agents[MARA_ID].observations), 2)

    def test_normal_output_preserves_same_minute_focal_causal_order(self):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "leave home for the workplace",
                "decision_reason": "the workplace is reachable",
            },
            {
                "kind": "work",
                "parameters": {},
                "explanation": "complete the workplace obligation",
                "decision_reason": "work is available here",
            },
            {
                "kind": "travel",
                "parameters": {"destination": "home"},
                "explanation": "return home after work",
                "decision_reason": "home is reachable",
            },
            {
                "kind": "household",
                "parameters": {},
                "explanation": "complete household time at home",
                "decision_reason": "household time is available here",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the completed activity",
                "decision_reason": "no immediate action is needed",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="deterministic-autonomous-day-order-test",
            ),
        )

        summary = day.run()
        normal_output = render_autonomous_day(day, summary)

        household_update = "Day 0 11:00 | Mara completed household time."
        bulletin_update = "Day 0 11:00 | Home transit bulletin"
        self.assertIn(household_update, normal_output)
        self.assertIn(bulletin_update, normal_output)
        self.assertLess(normal_output.index(household_update), normal_output.index(bulletin_update))

        inspector = autonomous_day_inspector_data(day, summary)
        household_result = next(
            result
            for result in inspector["history"]["action_results"]
            if result["action_kind"] == "household"
        )
        bulletin = next(
            observation
            for observation in inspector["history"]["observations"]
            if observation["agent_id"] == MARA_ID
            and observation["details"]["evidence_kind"]
            == "transit_service_status"
        )
        self.assertEqual(household_result["resolved_tick"], bulletin["delivery_tick"])
        self.assertEqual(
            household_result["dispatch"]["phase"], "action_completion"
        )
        self.assertEqual(bulletin["dispatch"]["phase"], "observation_delivery")
        self.assertLess(
            household_result["dispatch"]["sequence"],
            bulletin["dispatch"]["sequence"],
        )

    def test_focal_update_sorting_uses_causal_phase_not_input_position(self):
        simultaneous_updates = [
            (
                SimulatedTime(660),
                int(TemporalPhase.OBSERVATION_DELIVERY),
                0,
                "delivery",
            ),
            (
                SimulatedTime(660),
                int(TemporalPhase.ACTION_COMPLETION),
                99,
                "completion",
            ),
        ]

        ordered_labels = [
            update[-1]
            for update in sorted(simultaneous_updates, key=_focal_update_sort_key)
        ]

        self.assertEqual(ordered_labels, ["completion", "delivery"])

    def test_two_equal_seed_model_days_match_complete_evidence_and_growth_limits(
        self,
    ):
        responses = (
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "leave home for the workplace",
                "decision_reason": "the workplace is reachable",
            },
            {
                "kind": "work",
                "parameters": {},
                "explanation": "complete the workplace obligation",
                "decision_reason": "work is available at the workplace",
            },
            {
                "kind": "travel",
                "parameters": {"destination": "home"},
                "explanation": "return home after workplace work",
                "decision_reason": "home is reachable from the workplace",
            },
            {
                "kind": "household",
                "parameters": {},
                "explanation": "complete household time at home",
                "decision_reason": "household time is available at home",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the completed household activity",
                "decision_reason": "no immediate action is required",
            },
        )
        first_client = _SequenceClient(*responses)
        second_client = _SequenceClient(*responses)
        first = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                first_client,
                configuration_id="deterministic-autonomous-day-offline-proof",
            ),
        )
        second = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                second_client,
                configuration_id="deterministic-autonomous-day-offline-proof",
            ),
        )

        first_summary = first.run()
        second_summary = second.run()

        self.assertTrue(first_summary.reached_end_boundary)
        self.assertTrue(second_summary.reached_end_boundary)
        self.assertEqual(len(first_client.inputs), 5)
        self.assertEqual(second_client.inputs, first_client.inputs)
        requirement_counts = [
            model_input["decision_history"]["projection"][
                "explicit_relevant_actions"
            ]
            for model_input in first_client.inputs
        ]
        self.assertEqual(requirement_counts, [0, 0, 1, 0, 1])
        self.assertTrue(
            all(
                model_input["decision_history"]["projection"]["complete"]
                for model_input in first_client.inputs
            )
        )
        self.assertEqual(first.world.agents[MARA_ID].continuity_requirements, ())
        self.assertEqual(second.world.agents[MARA_ID].continuity_requirements, ())
        growth = autonomous_day_inspector_data(first, first_summary)["model_path"][
            "growth"
        ]
        self.assertEqual(
            growth["peak_context_counts"]["decision_history"][
                "active_continuity_requirements"
            ],
            1,
        )
        self.assertEqual(
            growth["peak_context_counts"]["decision_history"][
                "continuity_requirements_included"
            ],
            1,
        )
        self.assertEqual(second_summary.to_data(), first_summary.to_data())
        self.assertEqual(second.events, first.events)
        self.assertEqual(second.observations, first.observations)
        self.assertEqual(
            second.private_decision_records,
            first.private_decision_records,
        )
        self.assertEqual(
            autonomous_day_inspector_data(second, second_summary),
            autonomous_day_inspector_data(first, first_summary),
        )
        self.assertEqual(
            first_summary.to_data()["decision_counts_by_actor"][MARA_ID],
            len(first.private_decision_records),
        )
        self.assertLessEqual(
            len(first.private_decision_records),
            128,
        )
        self.assertTrue(
            all(
                record.model_input_bytes <= MAX_RESTRICTED_DECISION_INPUT_BYTES
                for record in first.private_decision_records
            )
        )
        self.assertLessEqual(
            first.peak_retained_private_decision_records_bytes,
            MAX_RETAINED_PRIVATE_DECISION_RECORD_BYTES,
        )
        print("deterministic full-day model growth verification passed")

    def test_scheduled_wake_dispatches_one_restricted_mara_decision(self):
        dispatched = []
        day = build_autonomous_day(
            seed=42,
            on_mara_decision=lambda decision, view: dispatched.append(
                (decision, view)
            ),
        )

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        self.assertEqual(len(dispatched), 2)
        decision, view = dispatched[0]
        self.assertEqual(decision.actor_id, MARA_ID)
        self.assertEqual(decision.due_time.total_minutes, 7 * 60)
        self.assertEqual(
            decision.triggers[0].kind,
            DecisionTriggerKind.SCHEDULED_WAKE,
        )
        self.assertEqual(
            decision.triggers[0].source_id,
            "autonomous-day-mara-morning-wake",
        )
        self.assertEqual(view.tick, 7 * 60)
        self.assertEqual(view.agent_id, MARA_ID)
        self.assertEqual(view.location, "home")
        self.assertEqual(view.observations, ())
        self.assertEqual(view.reachable_destinations, ("workplace",))
        self.assertFalse(hasattr(view, "institution"))
        self.assertFalse(hasattr(view, "world"))
        self.assertEqual(
            [item.kind for item in summary.executed_work[:1]],
            ["decision_eligibility"],
        )
        self.assertEqual(
            summary.to_data()["decision_counts_by_actor"],
            {ILAN_ID: 1, MARA_ID: 2},
        )

    def test_successor_mara_view_copies_world_owned_continuity_requirements(self):
        dispatched = []
        day = build_autonomous_day(
            seed=42,
            on_mara_decision=lambda decision, view: dispatched.append(
                (decision, view)
            ),
        )
        prior_attempt = ActionAttempt(
            actor_id=MARA_ID,
            kind="work",
            parameters={},
            explanation="complete a prior shift",
        )
        prior_result = ActionResult(
            action_id="action-mara-prior-work",
            attempt_event_id="event-mara-prior-work-attempt",
            outcome_event_id="event-mara-prior-work-result",
            actor_id=MARA_ID,
            action_kind="work",
            status="completed",
            resolved_tick=1,
        )
        mara = day.world.agents[MARA_ID]
        mara.action_history.append(prior_attempt)
        mara.action_results.append(prior_result)
        mara.continuity_requirements = (
            ActionContinuityRequirement(
                requirement_id="continuity-action-mara-prior-work",
                action_id=prior_result.action_id,
                attempt_event_id=prior_result.attempt_event_id,
                action_history_index=0,
                attempt=prior_attempt,
                result=prior_result,
                reason="fulfilled_obligation",
                state_field="obligations",
                state_value="workplace shift",
                lifecycle="through_selected_decision",
            ),
        )

        day.run()

        self.assertEqual(
            dispatched[0][1].continuity_requirements,
            mara.continuity_requirements,
        )

    def test_accessible_bulletin_dispatches_one_restricted_mara_decision(self):
        dispatched = []
        day = build_autonomous_day(
            seed=42,
            on_mara_decision=lambda decision, view: dispatched.append(
                (decision, view)
            ),
        )

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        self.assertEqual(len(dispatched), 2)
        decision, view = dispatched[1]
        bulletin = next(
            observation
            for observation in day.observations
            if observation.agent_id == MARA_ID
        )
        self.assertEqual(decision.actor_id, MARA_ID)
        self.assertEqual(decision.due_time.total_minutes, bulletin.delivery_tick)
        self.assertEqual(
            decision.triggers[0].kind,
            DecisionTriggerKind.OBSERVATION_DELIVERED,
        )
        self.assertEqual(decision.triggers[0].source_id, bulletin.observation_id)
        self.assertEqual(view.tick, bulletin.delivery_tick)
        self.assertEqual(view.agent_id, MARA_ID)
        self.assertEqual(view.observations, (bulletin,))
        self.assertFalse(hasattr(view, "institution"))
        self.assertFalse(hasattr(view, "world"))
        model_input = model_input_from_view(view)
        self.assertEqual(
            model_input["delivered_observations"][0]["observation_id"],
            bulletin.observation_id,
        )
        self.assertNotIn("institution_records", model_input)
        self.assertEqual(
            [item.kind for item in summary.executed_work[-3:]],
            [
                "autonomous_day_transit_bulletin_delivery",
                "autonomous_day_mara_transit_understanding_update",
                "decision_eligibility",
            ],
        )
        self.assertEqual(
            summary.to_data()["decision_counts_by_actor"],
            {ILAN_ID: 1, MARA_ID: 2},
        )

    def test_home_transit_bulletin_updates_source_linked_understanding_before_decision(
        self,
    ):
        dispatched = []
        day = build_autonomous_day(
            seed=42,
            on_mara_decision=lambda decision, view: dispatched.append(
                (decision, view)
            ),
        )

        summary = day.run()

        bulletin = next(
            observation
            for observation in day.observations
            if observation.agent_id == MARA_ID
        )
        decision, view = dispatched[1]
        self.assertEqual(decision.due_time.total_minutes, 660)
        self.assertEqual(len(view.memory_traces), 1)
        trace = view.memory_traces[0]
        self.assertEqual(trace.source_observation_id, bulletin.observation_id)
        self.assertEqual(trace.source_event_id, bulletin.event_id)
        self.assertEqual(trace.delivery_tick, bulletin.delivery_tick)
        self.assertEqual(trace.proposition, "workplace-home tram service is reduced")
        self.assertEqual(len(view.interpreted_claims), 1)
        claim = view.interpreted_claims[0]
        self.assertEqual(claim.claim_id, trace.interpreted_claim_id)
        self.assertEqual(claim.origin_trace_id, trace.trace_id)
        self.assertEqual(
            [item.kind for item in summary.executed_work[-3:]],
            [
                "autonomous_day_transit_bulletin_delivery",
                "autonomous_day_mara_transit_understanding_update",
                "decision_eligibility",
            ],
        )

        mara = day.world.agents[MARA_ID]
        self.assertEqual(mara.memory_traces, view.memory_traces)
        self.assertEqual(mara.interpreted_claims, view.interpreted_claims)

    def test_inaccessible_transit_bulletin_adds_no_decision_beyond_testimony(self):
        dispatched = []
        day = build_autonomous_day(
            seed=42,
            on_mara_decision=lambda decision, view: dispatched.append(
                (decision, view)
            ),
        )
        day.world.agents[MARA_ID].location = "workplace"

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        self.assertEqual(len(dispatched), 2)
        self.assertEqual(
            dispatched[0][0].triggers[0].kind,
            DecisionTriggerKind.SCHEDULED_WAKE,
        )
        self.assertEqual(
            dispatched[1][0].triggers[0].kind,
            DecisionTriggerKind.OBSERVATION_DELIVERED,
        )
        self.assertEqual(
            [
                observation.details["evidence_kind"]
                for observation in day.observations
                if observation.agent_id == MARA_ID
            ],
            ["social_testimony"],
        )
        self.assertEqual(
            summary.to_data()["decision_counts_by_actor"],
            {ILAN_ID: 1, MARA_ID: 2},
        )

    def test_background_consequence_reaches_mara_only_through_home_bulletin(self):
        day = build_autonomous_day(seed=42)

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        self.assertTrue(day.runtime.is_complete)
        self.assertEqual(summary.current.total_minutes, 1440)
        self.assertEqual(day.world.tick, 1440)
        self.assertEqual(
            [(event.tick, event.kind, event.actor_id) for event in day.events],
            [
                (480, "action_attempted", ILAN_ID),
                (510, "transit_service_changed", "district-transit-authority"),
                (510, "action_attempted", ILAN_ID),
                (510, "wait_completed", ILAN_ID),
                (600, "work_completed", ILAN_ID),
            ],
        )
        work_attempted, transit_change, social_attempted, waited, completed = day.events
        self.assertEqual(completed.caused_by, (work_attempted.event_id,))
        self.assertEqual(completed.action_id, work_attempted.action_id)
        self.assertEqual(waited.caused_by, (social_attempted.event_id,))
        self.assertEqual(waited.action_id, social_attempted.action_id)
        self.assertEqual(transit_change.details["prior_status"], "normal")
        self.assertEqual(transit_change.details["current_status"], "reduced")
        self.assertEqual(day.world.institution.records["tram_service"], "reduced")

        ilan = day.world.agents[ILAN_ID]
        self.assertEqual(
            [attempt.kind for attempt in ilan.action_history],
            ["work", "wait"],
        )
        self.assertEqual(
            [result.action_kind for result in ilan.action_results],
            ["wait", "work"],
        )
        self.assertEqual(
            [result.status for result in ilan.action_results],
            ["completed", "completed"],
        )
        self.assertEqual(day.pending_action_count, 0)

        mara = day.world.agents[MARA_ID]
        self.assertEqual(mara.location, "home")
        self.assertEqual(mara.action_history, [])
        self.assertEqual(mara.action_results, [])
        self.assertEqual(len(mara.observations), 1)
        self.assertEqual(
            tuple(mara.observations),
            tuple(
                observation
                for observation in day.observations
                if observation.agent_id == MARA_ID
            ),
        )
        bulletin = mara.observations[0]
        self.assertEqual(bulletin.event_id, transit_change.event_id)
        self.assertEqual(bulletin.delivery_tick, 660)
        self.assertEqual(bulletin.source, "home transit bulletin receiver")
        self.assertEqual(bulletin.details["evidence_kind"], "transit_service_status")
        self.assertEqual(bulletin.details["current_status"], "reduced")
        self.assertEqual(
            summary.to_data()["decision_counts_by_actor"],
            {ILAN_ID: 1, MARA_ID: 0},
        )

    def test_transit_change_delivers_source_linked_evidence_only_to_ilan(self):
        day = build_autonomous_day(seed=42)

        summary = day.run()

        transit_change = next(
            event for event in day.events if event.kind == "transit_service_changed"
        )
        ilan = day.world.agents[ILAN_ID]
        self.assertEqual(len(ilan.observations), 1)
        observation = ilan.observations[0]
        self.assertEqual(observation.agent_id, ILAN_ID)
        self.assertEqual(observation.event_id, transit_change.event_id)
        self.assertEqual(observation.delivery_tick, transit_change.tick)
        self.assertEqual(observation.source, "workplace transit service terminal")
        self.assertEqual(
            dict(observation.details),
            {
                "evidence_kind": "transit_service_status",
                "route": "workplace-home",
                "current_status": "reduced",
                "proposition": "workplace-home tram service is reduced",
                "asserted_value": 1,
            },
        )
        self.assertIn(observation, day.observations)
        self.assertNotIn(observation, day.world.agents[MARA_ID].observations)

        inspector = autonomous_day_inspector_data(day, summary)
        inspector_observation = next(
            item
            for item in inspector["history"]["observations"]
            if item["observation_id"] == observation.observation_id
        )
        self.assertEqual(
            inspector_observation["dispatch"],
            {"sequence": 3, "phase": "observation_delivery"},
        )

    def test_official_transit_publication_stays_undelivered_without_access(self):
        day = build_autonomous_day(
            seed=42,
            include_conflicting_transit_accounts=True,
        )

        summary = day.run()

        published = next(
            event
            for event in day.events
            if event.kind == "official_transit_notice_published"
        )
        self.assertEqual(published.tick, 480)
        self.assertEqual(
            dict(published.details),
            {
                "artifact_id": "district-transit-notices",
                "version_id": "district-transit-notice-day-0-evening-v1",
                "route": "workplace-home",
                "service_interval_id": "day-0-workplace-home-evening",
                "asserted_status": "normal",
                "proposition": "workplace-home tram service is normal",
                "asserted_value": 0,
            },
        )
        record = day.world.institution.official_record
        self.assertEqual(
            record.transit_notice_versions[0].version_id,
            published.details["version_id"],
        )
        mara = day.world.agents[MARA_ID]
        self.assertEqual(mara.observations, [])
        self.assertEqual(mara.memory_traces, ())
        self.assertEqual(mara.interpreted_claims, ())
        self.assertEqual(day.world.institution.records["tram_service"], "reduced")
        self.assertFalse(
            any(
                observation.agent_id == MARA_ID
                and observation.event_id == published.event_id
                for observation in day.observations
            )
        )
        self.assertEqual(
            summary.to_data()["decision_counts_by_actor"],
            {ILAN_ID: 1, MARA_ID: 0},
        )

    def test_configured_transit_accounts_retain_one_same_interval_conflict(self):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the shift is due",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait at the workplace",
                "decision_reason": "arrival needs no further action",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "read the official notice",
                "decision_reason": "the official account is now available",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "consider Ilan's account",
                "decision_reason": "the testimony conflicts with the notice",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="configured-transit-conflict-test",
            ),
            include_conflicting_transit_accounts=True,
        )

        summary = day.run()

        mara = day.world.agents[MARA_ID]
        official, testimony = mara.observations
        self.assertEqual(
            [observation.details["evidence_kind"] for observation in mara.observations],
            ["official_transit_claim", "social_testimony"],
        )
        self.assertEqual(
            [observation.details["service_interval_id"] for observation in mara.observations],
            ["day-0-workplace-home-evening"] * 2,
        )
        self.assertEqual(
            [observation.details["asserted_status"] for observation in mara.observations],
            ["normal", "reduced"],
        )
        self.assertEqual(
            [trace.source_observation_id for trace in mara.memory_traces],
            [official.observation_id, testimony.observation_id],
        )
        official_claim, testimony_claim = mara.interpreted_claims
        self.assertEqual(
            official_claim.conflicts_with,
            (testimony_claim.claim_id,),
        )
        self.assertEqual(
            testimony_claim.conflicts_with,
            (official_claim.claim_id,),
        )
        self.assertEqual(
            official_claim.transit_service_claim,
            testimony_claim.transit_service_claim.__class__(
                route="workplace-home",
                service_interval_id="day-0-workplace-home-evening",
                asserted_status="normal",
            ),
        )
        self.assertEqual(
            testimony_claim.transit_service_claim.asserted_status,
            "reduced",
        )
        ilan_source = day.world.agents[ILAN_ID].observations[0]
        final_input = client.inputs[-1]
        self.assertNotIn(ilan_source.observation_id, json.dumps(final_input))
        self.assertNotIn(ilan_source.event_id, json.dumps(final_input))
        self.assertNotIn("institution_records", final_input)
        self.assertIn(
            "Day 0 08:00 | Official transit notice: workplace-home service is "
            "normal for service interval day-0-workplace-home-evening.",
            render_autonomous_day(day, summary),
        )
        self.assertEqual(
            summary.to_data()["decision_counts_by_actor"],
            {ILAN_ID: 1, MARA_ID: 4},
        )

    def test_source_withholding_removes_only_downstream_conflict_knowledge(self):
        def responses(source_delivery):
            initial_responses = (
                {
                    "kind": "travel",
                    "parameters": {"destination": "workplace"},
                    "explanation": "travel to the workplace",
                    "decision_reason": "the workplace is reachable",
                },
                {
                    "kind": "wait",
                    "parameters": {},
                    "explanation": "wait after arriving at the workplace",
                    "decision_reason": "the transit accounts have not arrived",
                },
                {
                    "kind": "wait",
                    "parameters": {},
                    "explanation": "wait after the official notice",
                    "decision_reason": (
                        "the conflicting account is not yet delivered"
                        if source_delivery
                        else "the official notice adds no immediate action"
                    ),
                },
            )
            if not source_delivery:
                return initial_responses + (
                    {
                        "kind": "wait",
                        "parameters": {},
                        "explanation": "wait after the obligation result",
                        "decision_reason": "the known obligation needs no immediate action",
                    },
                )
            return initial_responses + (
                {
                    "kind": "wait",
                    "parameters": {},
                    "explanation": "wait after considering the testimony",
                    "decision_reason": "the available accounts remain unresolved",
                },
                {
                    "kind": "wait",
                    "parameters": {},
                    "explanation": "wait after the obligation result",
                    "decision_reason": "the missed obligation is now known",
                },
            )

        scenario_kwargs = {
            "include_conflicting_transit_accounts": True,
            "include_deadline_governed_obligation_outcomes": True,
            "include_obligation_outcome_delivery": True,
            "include_consequential_choice_tradeoff_timing": True,
            "include_service_dependent_travel": True,
        }

        def run_comparison(source_delivery):
            client = _SequenceClient(*responses(source_delivery))
            day = build_autonomous_day(
                seed=42,
                mara_harness=MaraHarness.from_client(
                    client,
                    configuration_id=(
                        "consequential-choice-source-"
                        f"{'present' if source_delivery else 'withheld'}"
                    ),
                ),
                include_ilan_transit_source_delivery=source_delivery,
                **scenario_kwargs,
            )
            return day, day.run(), client

        source_day, source_summary, source_client = run_comparison(True)
        withheld_day, withheld_summary, withheld_client = run_comparison(False)

        self.assertTrue(source_summary.reached_end_boundary)
        self.assertTrue(withheld_summary.reached_end_boundary)

        def event_projection(day, kind):
            event = next(event for event in day.events if event.kind == kind)
            return (event.tick, event.actor_id, event.details)

        self.assertEqual(
            event_projection(source_day, "transit_service_changed"),
            event_projection(withheld_day, "transit_service_changed"),
        )
        self.assertEqual(
            event_projection(source_day, "official_transit_notice_published"),
            event_projection(withheld_day, "official_transit_notice_published"),
        )
        self.assertEqual(
            source_day.world.institution.records["tram_service"],
            withheld_day.world.institution.records["tram_service"],
        )
        self.assertEqual(source_day.world.institution.records["tram_service"], "reduced")

        def official_observation(day):
            return next(
                observation
                for observation in day.world.agents[MARA_ID].observations
                if observation.details.get("evidence_kind") == "official_transit_claim"
            )

        source_official = official_observation(source_day)
        withheld_official = official_observation(withheld_day)
        self.assertEqual(
            (source_official.event_id, source_official.source, source_official.details),
            (
                withheld_official.event_id,
                withheld_official.source,
                withheld_official.details,
            ),
        )

        source_ilan_observation = source_day.world.agents[ILAN_ID].observations[0]
        self.assertEqual(
            source_ilan_observation.details["evidence_kind"],
            "transit_service_status",
        )
        self.assertEqual(withheld_day.world.agents[ILAN_ID].observations, [])
        self.assertTrue(
            any(
                event.kind == "statement_completed" and event.actor_id == ILAN_ID
                for event in source_day.events
            )
        )
        self.assertFalse(
            any(
                event.kind == "statement_completed" and event.actor_id == ILAN_ID
                for event in withheld_day.events
            )
        )
        self.assertTrue(
            any(
                decision.actor_id == ILAN_ID
                for decision in source_summary.consumed_decisions
            )
        )
        self.assertFalse(
            any(
                decision.actor_id == ILAN_ID
                for decision in withheld_summary.consumed_decisions
            )
        )

        source_claims = source_day.world.agents[MARA_ID].interpreted_claims
        withheld_claims = withheld_day.world.agents[MARA_ID].interpreted_claims
        self.assertEqual(len(source_claims), 2)
        self.assertEqual(len(withheld_claims), 1)
        self.assertTrue(all(claim.conflicts_with for claim in source_claims))
        self.assertEqual(withheld_claims[0].conflicts_with, ())
        self.assertEqual(
            [claim.transit_service_claim.asserted_status for claim in source_claims],
            ["normal", "reduced"],
        )
        self.assertEqual(
            withheld_claims[0].transit_service_claim.asserted_status,
            "normal",
        )
        self.assertTrue(
            any(
                observation.details.get("evidence_kind") == "social_testimony"
                for observation in source_day.world.agents[MARA_ID].observations
            )
        )
        self.assertFalse(
            any(
                observation.details.get("evidence_kind") == "social_testimony"
                for observation in withheld_day.world.agents[MARA_ID].observations
            )
        )
        self.assertTrue(
            any(
                transition["source_observation_id"]
                != source_official.observation_id
                for transition in source_day.understanding_transitions
            )
        )
        self.assertEqual(
            list(withheld_day.understanding_transitions),
            [
                transition
                for transition in withheld_day.understanding_transitions
                if transition["source_observation_id"]
                == withheld_official.observation_id
            ],
        )

        source_conflict_input = next(
            model_input
            for model_input in source_client.inputs
            if model_input["tick"] == 511
        )
        self.assertEqual(
            len(source_conflict_input["understanding"]["interpreted_claims"]),
            2,
        )
        self.assertFalse(
            any(model_input["tick"] == 511 for model_input in withheld_client.inputs)
        )
        withheld_inputs = json.dumps(withheld_client.inputs)
        self.assertNotIn("transit_service_status", withheld_inputs)
        self.assertNotIn("social_testimony", withheld_inputs)
        self.assertNotIn("workplace transit service terminal", withheld_inputs)
        self.assertNotIn('"asserted_status": "reduced"', withheld_inputs)
        self.assertNotIn("testimony", withheld_inputs)
        self.assertNotIn("conflicting", withheld_inputs)
        self.assertNotIn("unresolved", withheld_inputs)
        self.assertFalse(
            withheld_day._replay_build_options[
                "include_ilan_transit_source_delivery"
            ]
        )
        integrity_key = b"consequential-choice-source-withheld-replay"
        archive = RecordedDecisionArchive.seal(
            withheld_day.private_decision_records,
            integrity_key=integrity_key,
        )
        source_call_count = len(withheld_client.inputs)
        replay = build_autonomous_day(
            seed=withheld_day.world.seed,
            mara_harness=MaraHarness.from_recorded_archive(
                archive,
                integrity_key=integrity_key,
            ),
            **withheld_day.replay_build_options,
        )
        replay_summary = replay.run()

        self.assertEqual(len(withheld_client.inputs), source_call_count)
        self.assertEqual(replay_summary.to_data(), withheld_summary.to_data())
        self.assertEqual(replay.events, withheld_day.events)
        self.assertEqual(replay.observations, withheld_day.observations)

    def test_withheld_ilan_source_observation_stops_social_chain(self):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the shift is due",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait at the workplace",
                "decision_reason": "arrival needs no further action",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="withheld-ilan-source-observation-test",
            ),
        )
        delivery_kind = "autonomous_day_ilan_transit_observation_delivery"
        original_delivery = day.runtime._handlers[delivery_kind]

        def withhold_source_observation(work, context):
            ilan = day.world.agents[ILAN_ID]
            original_location = ilan.location
            try:
                ilan.location = "home"
                original_delivery(work, context)
            finally:
                ilan.location = original_location

        day.runtime._handlers[delivery_kind] = withhold_source_observation

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        self.assertEqual(day.world.tick, 1440)
        self.assertTrue(
            any(event.kind == "transit_service_changed" for event in day.events)
        )
        source_delivery = next(
            work for work in summary.executed_work if work.kind == delivery_kind
        )
        self.assertEqual(source_delivery.due_time, SimulatedTime(510))
        self.assertEqual(source_delivery.phase, "observation_delivery")
        ilan = day.world.agents[ILAN_ID]
        self.assertEqual(ilan.observations, [])
        self.assertFalse(
            any(observation.agent_id == ILAN_ID for observation in day.observations)
        )
        inspector = autonomous_day_inspector_data(day, summary)
        self.assertFalse(
            any(
                observation["agent_id"] == ILAN_ID
                for observation in inspector["history"]["observations"]
            )
        )
        self.assertEqual(
            [attempt.kind for attempt in ilan.action_history],
            ["work"],
        )
        self.assertEqual(
            [result.action_kind for result in ilan.action_results],
            ["work"],
        )
        self.assertFalse(
            any(
                decision.actor_id == ILAN_ID
                for decision in summary.consumed_decisions
            )
        )
        self.assertFalse(
            any(event.kind == "statement_completed" for event in day.events)
        )
        self.assertFalse(
            any(
                observation.details.get("evidence_kind") == "social_testimony"
                for observation in day.world.agents[MARA_ID].observations
            )
        )
        self.assertEqual(day.understanding_transitions, ())
        self.assertEqual(day.world.agents[MARA_ID].memory_traces, ())
        self.assertEqual(day.world.agents[MARA_ID].interpreted_claims, ())
        self.assertFalse(
            any(
                work.kind == "autonomous_day_ilan_testimony_delivery"
                for work in summary.executed_work
            )
        )
        self.assertEqual(len(client.inputs), 2)
        self.assertEqual(
            summary.to_data()["decision_counts_by_actor"].get(ILAN_ID, 0),
            0,
        )

    def test_ilan_observation_triggers_restricted_deterministic_choice(self):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the shift is due",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait at the workplace",
                "decision_reason": "arrival needs no further action",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after hearing Ilan",
                "decision_reason": "the testimony creates a fresh choice",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="ilan-restricted-choice-test",
            ),
        )

        summary = day.run()

        ilan_observation = day.world.agents[ILAN_ID].observations[0]
        ilan_decisions = [
            decision
            for decision in summary.consumed_decisions
            if decision.actor_id == ILAN_ID
        ]
        self.assertEqual(len(ilan_decisions), 1)
        self.assertEqual(ilan_decisions[0].due_time, SimulatedTime(510))
        self.assertEqual(
            ilan_decisions[0].triggers,
            (
                DecisionTrigger(
                    kind=DecisionTriggerKind.OBSERVATION_DELIVERED,
                    source_id=ilan_observation.observation_id,
                ),
            ),
        )
        attempted = next(
            event
            for event in day.events
            if event.actor_id == ILAN_ID
            and event.kind == "action_attempted"
            and event.details["action_kind"] == "speak"
        )
        completed = next(
            event
            for event in day.events
            if event.actor_id == ILAN_ID and event.kind == "statement_completed"
        )
        self.assertEqual(completed.action_id, attempted.action_id)
        self.assertEqual(completed.caused_by, (attempted.event_id,))
        self.assertEqual(completed.details["recipient_id"], MARA_ID)
        self.assertEqual(
            completed.details["evidence_observation_id"],
            ilan_observation.observation_id,
        )
        self.assertEqual(
            completed.details["source_event_id"],
            ilan_observation.event_id,
        )
        statement_result = next(
            result
            for result in day.world.agents[ILAN_ID].action_results
            if result.action_kind == "speak"
        )
        self.assertEqual(statement_result.status, "completed")
        self.assertEqual(
            summary.to_data()["decision_counts_by_actor"],
            {ILAN_ID: 1, MARA_ID: 3},
        )
        self.assertEqual(len(day.world.agents[MARA_ID].observations), 1)
        self.assertEqual(
            day.world.agents[MARA_ID].observations[0].details["evidence_kind"],
            "social_testimony",
        )
        self.assertEqual(len(day.understanding_transitions), 1)
        normal_output = render_autonomous_day(day, summary)
        self.assertIn(
            'Day 0 08:31 | Ilan told Mara in person: "'
            'Workplace-home tram service is reduced."',
            normal_output,
        )
        for hidden in (
            "statement_completed",
            ilan_observation.observation_id,
            ilan_observation.event_id,
        ):
            self.assertNotIn(hidden, normal_output)

    def test_valid_ilan_statement_delivers_one_source_linked_testimony(self):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the shift is due",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait at the workplace",
                "decision_reason": "arrival needs no further action",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after hearing Ilan",
                "decision_reason": "the testimony creates a fresh choice",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="ilan-testimony-delivery-test",
            ),
        )

        summary = day.run()

        statement = next(
            event
            for event in day.events
            if event.actor_id == ILAN_ID and event.kind == "statement_completed"
        )
        mara = day.world.agents[MARA_ID]
        self.assertEqual(len(mara.observations), 1)
        testimony = mara.observations[0]
        self.assertEqual(testimony.agent_id, MARA_ID)
        self.assertEqual(testimony.event_id, statement.event_id)
        self.assertEqual(testimony.source, "Ilan Reed in person")
        self.assertEqual(testimony.delivery_tick, 511)
        self.assertEqual(
            dict(testimony.details),
            {
                "evidence_kind": "social_testimony",
                "proposition": "workplace-home tram service is reduced",
                "asserted_value": 1,
            },
        )
        self.assertEqual(statement.tick, 510)
        self.assertEqual(len(day.understanding_transitions), 1)
        self.assertEqual(
            summary.to_data()["decision_counts_by_actor"],
            {ILAN_ID: 1, MARA_ID: 3},
        )

        inspector = autonomous_day_inspector_data(day, summary)
        inspector_statement = next(
            event
            for event in inspector["history"]["events"]
            if event["event_id"] == statement.event_id
        )
        inspector_testimony = next(
            observation
            for observation in inspector["history"]["observations"]
            if observation["observation_id"] == testimony.observation_id
        )
        self.assertEqual(inspector_statement["dispatch"]["phase"], "decision")
        self.assertEqual(
            inspector_testimony["dispatch"]["phase"],
            "observation_delivery",
        )
        self.assertEqual(
            inspector_testimony["dispatch"]["sequence"],
            inspector_statement["dispatch"]["sequence"] + 1,
        )

    def test_delivered_testimony_updates_understanding_before_bounded_mara_decision(
        self,
    ):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the shift is due",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait at the workplace",
                "decision_reason": "arrival needs no further action",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after hearing Ilan",
                "decision_reason": "the testimony creates a fresh choice",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="testimony-decision-integration-test",
            ),
        )

        summary = day.run()

        testimony = next(
            observation
            for observation in day.world.agents[MARA_ID].observations
            if observation.details.get("evidence_kind") == "social_testimony"
        )
        testimony_decision = next(
            decision
            for decision in summary.consumed_decisions
            if decision.actor_id == MARA_ID
            and decision.due_time == SimulatedTime(511)
        )
        self.assertEqual(
            testimony_decision.triggers,
            (
                DecisionTrigger(
                    kind=DecisionTriggerKind.OBSERVATION_DELIVERED,
                    source_id=testimony.observation_id,
                ),
            ),
        )
        self.assertEqual(
            [
                work.kind
                for work in summary.executed_work
                if work.due_time == SimulatedTime(511)
            ],
            [
                "autonomous_day_ilan_testimony_delivery",
                "autonomous_day_mara_testimony_understanding_update",
                "decision_eligibility",
            ],
        )

        self.assertEqual(len(client.inputs), 3)
        model_input = client.inputs[2]
        self.assertEqual(model_input["tick"], 511)
        self.assertEqual(
            [
                observation["observation_id"]
                for observation in model_input["delivered_observations"]
            ],
            [testimony.observation_id],
        )
        trace = model_input["understanding"]["memory_traces"][0]
        self.assertEqual(trace["source_observation_id"], testimony.observation_id)
        self.assertEqual(trace["source_event_id"], testimony.event_id)
        self.assertEqual(trace["evidence_kind"], "social_testimony")
        self.assertEqual(
            model_input["understanding"]["interpreted_claims"][0][
                "origin_trace_id"
            ],
            trace["trace_id"],
        )
        ilan_source_observation = day.world.agents[ILAN_ID].observations[0]
        self.assertNotIn(
            ilan_source_observation.observation_id,
            json.dumps(model_input),
        )
        self.assertNotIn(ilan_source_observation.event_id, json.dumps(model_input))
        self.assertNotIn("institution_records", model_input)

        mara = day.world.agents[MARA_ID]
        self.assertEqual(mara.action_history[-1].kind, "wait")
        self.assertEqual(mara.action_results[-1].action_kind, "wait")
        self.assertEqual(mara.action_results[-1].status, "completed")
        outcome = next(
            event
            for event in day.events
            if event.event_id == mara.action_results[-1].outcome_event_id
        )
        self.assertEqual(outcome.kind, "wait_completed")
        self.assertEqual(outcome.tick, 511)

    def test_testimony_preserves_pending_work_until_its_next_decision(self):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the shift is due",
            },
            {
                "kind": "work",
                "parameters": {},
                "explanation": "begin the workplace shift",
                "decision_reason": "the work obligation remains",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after completing work",
                "decision_reason": "the testimony is now part of the next choice",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="testimony-pending-work-test",
            ),
        )

        summary = day.run()

        testimony = next(
            observation
            for observation in day.world.agents[MARA_ID].observations
            if observation.details.get("evidence_kind") == "social_testimony"
        )
        self.assertEqual(
            [
                work.kind
                for work in summary.executed_work
                if work.due_time == SimulatedTime(511)
            ],
            [
                "autonomous_day_ilan_testimony_delivery",
                "autonomous_day_mara_testimony_understanding_update",
            ],
        )
        self.assertFalse(
            any(
                decision.actor_id == MARA_ID
                and decision.due_time == SimulatedTime(511)
                for decision in summary.consumed_decisions
            )
        )
        work_result = next(
            result
            for result in day.world.agents[MARA_ID].action_results
            if result.action_kind == "work"
        )
        self.assertEqual(work_result.status, "completed")
        self.assertEqual(work_result.resolved_tick, 570)
        self.assertEqual(
            [attempt.kind for attempt in day.world.agents[MARA_ID].action_history],
            ["travel", "work", "wait"],
        )

        self.assertEqual(len(client.inputs), 3)
        post_work_input = client.inputs[2]
        self.assertEqual(post_work_input["tick"], 570)
        self.assertEqual(
            [
                observation["observation_id"]
                for observation in post_work_input["delivered_observations"]
            ],
            [testimony.observation_id],
        )
        self.assertEqual(
            post_work_input["understanding"]["memory_traces"][0][
                "source_observation_id"
            ],
            testimony.observation_id,
        )

    def test_ilan_statement_without_physical_access_delivers_no_testimony(self):
        def forced_statement(view):
            evidence = view.observations[-1]
            return ActionAttempt(
                actor_id=ILAN_ID,
                kind="speak",
                parameters={
                    "proposition": evidence.details["proposition"],
                    "asserted_value": evidence.details["asserted_value"],
                    "evidence_observation_ids": (evidence.observation_id,),
                },
                explanation="attempt a statement without physical access",
            )

        day = build_autonomous_day(
            seed=42,
            ilan_transit_policy=_IlanAttemptPolicy(forced_statement),
        )

        summary = day.run()

        statement_result = next(
            result
            for result in day.world.agents[ILAN_ID].action_results
            if result.action_kind == "speak"
        )
        self.assertEqual(statement_result.status, "rejected")
        self.assertEqual(
            statement_result.reason,
            "statement lacks owned evidence or physical access",
        )
        self.assertFalse(
            any(event.kind == "statement_completed" for event in day.events)
        )
        self.assertFalse(
            any(
                observation.details.get("evidence_kind") == "social_testimony"
                for observation in day.world.agents[MARA_ID].observations
            )
        )
        self.assertFalse(
            any(
                work.kind == "autonomous_day_ilan_testimony_delivery"
                for work in summary.executed_work
            )
        )

    def test_ilan_testimony_delivery_rechecks_physical_access(self):
        client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the shift is due",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait at the workplace",
                "decision_reason": "arrival needs no further action",
            },
        )
        day = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="ilan-testimony-access-recheck-test",
            ),
        )
        delivery_kind = "autonomous_day_ilan_testimony_delivery"
        original_delivery = day.runtime._handlers[delivery_kind]

        def remove_access_before_delivery(work, context):
            day.world.agents[MARA_ID].location = "transit_stop"
            original_delivery(work, context)

        day.runtime._handlers[delivery_kind] = remove_access_before_delivery

        summary = day.run()

        statement = next(
            event
            for event in day.events
            if event.actor_id == ILAN_ID and event.kind == "statement_completed"
        )
        self.assertEqual(statement.tick, 510)
        testimony_dispatch = next(
            work for work in summary.executed_work if work.kind == delivery_kind
        )
        self.assertEqual(testimony_dispatch.due_time, SimulatedTime(511))
        self.assertEqual(testimony_dispatch.phase, "observation_delivery")
        self.assertFalse(
            any(
                observation.details.get("evidence_kind") == "social_testimony"
                for observation in day.world.agents[MARA_ID].observations
            )
        )
        self.assertEqual(day.understanding_transitions, ())
        self.assertEqual(day.world.agents[MARA_ID].memory_traces, ())
        self.assertEqual(day.world.agents[MARA_ID].interpreted_claims, ())
        self.assertEqual(len(client.inputs), 2)
        self.assertEqual(
            summary.to_data()["decision_counts_by_actor"],
            {ILAN_ID: 1, MARA_ID: 2},
        )

    def test_invalid_ilan_statement_evidence_is_rejected_without_delivery(self):
        def statement_attempt(view, variant):
            transit = next(
                observation
                for observation in reversed(view.observations)
                if observation.details.get("evidence_kind")
                == "transit_service_status"
            )
            cited_id = transit.observation_id
            asserted_value = transit.details["asserted_value"]
            if variant == "missing":
                evidence_ids = ()
            elif variant == "forged":
                evidence_ids = ("observation-forged",)
            elif variant == "mismatched":
                evidence_ids = (cited_id,)
                asserted_value = 0
            elif variant == "boolean_assertion":
                evidence_ids = (cited_id,)
                asserted_value = True
            elif variant == "float_assertion":
                evidence_ids = (cited_id,)
                asserted_value = 1.0
            elif variant == "substituted":
                evidence_ids = (view.observations[0].observation_id,)
            else:
                raise AssertionError(f"unknown test variant: {variant}")
            return ActionAttempt(
                actor_id=ILAN_ID,
                kind="speak",
                parameters={
                    "proposition": transit.details["proposition"],
                    "asserted_value": asserted_value,
                    "evidence_observation_ids": evidence_ids,
                },
                explanation="attempt the configured transit statement",
            )

        for variant in (
            "missing",
            "forged",
            "mismatched",
            "boolean_assertion",
            "float_assertion",
            "substituted",
        ):
            with self.subTest(variant=variant):
                client = _SequenceClient(
                    {
                        "kind": "travel",
                        "parameters": {"destination": "workplace"},
                        "explanation": "travel to the workplace",
                        "decision_reason": "the shift is due",
                    },
                    {
                        "kind": "wait",
                        "parameters": {},
                        "explanation": "wait at the workplace",
                        "decision_reason": "arrival needs no further action",
                    },
                )
                day = build_autonomous_day(
                    seed=42,
                    mara_harness=MaraHarness.from_client(
                        client,
                        configuration_id=f"invalid-ilan-evidence-{variant}",
                    ),
                    ilan_transit_policy=_IlanAttemptPolicy(
                        lambda view, selected=variant: statement_attempt(
                            view,
                            selected,
                        )
                    ),
                )
                if variant == "substituted":
                    unrelated = day._event_log.record(
                        tick=0,
                        kind="unrelated_workplace_notice",
                        actor_id="workplace-ledger-office",
                    )
                    substituted = day._event_log.deliver(
                        agent_id=ILAN_ID,
                        event_id=unrelated.event_id,
                        source="workplace transit service terminal",
                        delivery_tick=0,
                        details={
                            "evidence_kind": "transit_service_status",
                            "route": "workplace-home",
                            "current_status": "reduced",
                            "proposition": (
                                "workplace-home tram service is reduced"
                            ),
                            "asserted_value": 1,
                        },
                    )
                    day.world.agents[ILAN_ID].observations.append(substituted)

                summary = day.run()

                statement_result = next(
                    result
                    for result in day.world.agents[ILAN_ID].action_results
                    if result.action_kind == "speak"
                )
                self.assertEqual(statement_result.status, "rejected")
                self.assertEqual(
                    statement_result.reason,
                    (
                        "invalid Ilan social action parameters"
                        if variant
                        in {"missing", "boolean_assertion", "float_assertion"}
                        else "statement lacks owned evidence or physical access"
                    ),
                )
                self.assertFalse(
                    any(event.kind == "statement_completed" for event in day.events)
                )
                self.assertEqual(day.world.agents[MARA_ID].observations, [])
                self.assertEqual(day.understanding_transitions, ())
                self.assertEqual(day.world.agents[MARA_ID].memory_traces, ())
                self.assertEqual(day.world.agents[MARA_ID].interpreted_claims, ())
                self.assertEqual(len(client.inputs), 2)
                self.assertFalse(
                    any(
                        decision.actor_id == MARA_ID
                        and decision.due_time == SimulatedTime(511)
                        for decision in summary.consumed_decisions
                    )
                )

    def test_ilan_social_action_contract_rejects_out_of_scope_parameters(self):
        def injected_attempt(view, variant):
            if variant in {"valid_wait", "parameterized_wait"}:
                return ActionAttempt(
                    actor_id=ILAN_ID,
                    kind="wait",
                    parameters=(
                        {} if variant == "valid_wait" else {"unexpected": 1}
                    ),
                    explanation="attempt the configured wait",
                )
            evidence = view.observations[-1]
            parameters = {
                "proposition": evidence.details["proposition"],
                "asserted_value": evidence.details["asserted_value"],
                "evidence_observation_ids": (evidence.observation_id,),
            }
            if variant == "private_belief":
                parameters["private_belief_id"] = "forged-supporting-belief"
            elif variant == "pressure":
                parameters.update(
                    {
                        "pressure": 0.5,
                        "pressure_reason": "out-of-scope test pressure",
                    }
                )
            elif variant == "pressure_reason":
                parameters["pressure_reason"] = "out-of-scope test pressure"
            else:
                raise AssertionError(f"unknown test variant: {variant}")
            return ActionAttempt(
                actor_id=ILAN_ID,
                kind="speak",
                parameters=parameters,
                explanation="attempt generic speak semantics",
            )

        for variant in (
            "private_belief",
            "pressure",
            "pressure_reason",
            "parameterized_wait",
            "valid_wait",
        ):
            with self.subTest(variant=variant):
                client = _SequenceClient(
                    {
                        "kind": "travel",
                        "parameters": {"destination": "workplace"},
                        "explanation": "travel to the workplace",
                        "decision_reason": "the shift is due",
                    },
                    {
                        "kind": "wait",
                        "parameters": {},
                        "explanation": "wait at the workplace",
                        "decision_reason": "arrival needs no further action",
                    },
                )
                day = build_autonomous_day(
                    seed=42,
                    mara_harness=MaraHarness.from_client(
                        client,
                        configuration_id=f"ilan-action-contract-{variant}",
                    ),
                    ilan_transit_policy=_IlanAttemptPolicy(
                        lambda view, selected=variant: injected_attempt(
                            view,
                            selected,
                        )
                    ),
                )

                day.run()

                action_kind = (
                    "wait"
                    if variant in {"parameterized_wait", "valid_wait"}
                    else "speak"
                )
                social_result = next(
                    result
                    for result in day.world.agents[ILAN_ID].action_results
                    if result.action_kind == action_kind
                )
                self.assertEqual(
                    social_result.status,
                    "completed" if variant == "valid_wait" else "rejected",
                )
                self.assertEqual(
                    social_result.reason,
                    None
                    if variant == "valid_wait"
                    else "invalid Ilan social action parameters",
                )
                self.assertFalse(
                    any(event.kind == "statement_completed" for event in day.events)
                )
                social_wait_completed = [
                    event
                    for event in day.events
                    if event.kind == "wait_completed"
                    and event.actor_id == ILAN_ID
                ]
                self.assertEqual(
                    len(social_wait_completed),
                    1 if variant == "valid_wait" else 0,
                )

    def test_world_time_is_authoritative_during_successor_dispatch(self):
        day = build_autonomous_day(seed=42)
        observed: list[tuple[str, int, int]] = []
        original_record = day._event_log.record
        original_deliver = day._event_log.deliver

        def record(**values):
            observed.append(("event", values["tick"], day.world.tick))
            return original_record(**values)

        def deliver(**values):
            observed.append(
                ("observation", values["delivery_tick"], day.world.tick)
            )
            return original_deliver(**values)

        day._event_log.record = record
        day._event_log.deliver = deliver

        day.runtime.run()

        self.assertEqual(
            observed,
            [
                ("event", 480, 480),
                ("event", 510, 510),
                ("observation", 510, 510),
                ("event", 510, 510),
                ("event", 510, 510),
                ("event", 600, 600),
                ("observation", 660, 660),
            ],
        )
        self.assertEqual(day.world.tick, 1440)

    def test_transit_change_remains_undelivered_without_channel_access(self):
        day = build_autonomous_day(seed=42)
        day.world.agents[MARA_ID].location = "workplace"

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        self.assertEqual(day.world.tick, 1440)
        self.assertEqual(len(day.events), 5)
        self.assertEqual(day.world.institution.records["tram_service"], "reduced")
        self.assertEqual(
            [
                observation.details["evidence_kind"]
                for observation in day.observations
                if observation.agent_id == MARA_ID
            ],
            ["social_testimony"],
        )
        self.assertEqual(
            [
                observation.details["evidence_kind"]
                for observation in day.world.agents[MARA_ID].observations
            ],
            ["social_testimony"],
        )
        self.assertEqual(
            summary.to_data()["decision_counts_by_actor"],
            {ILAN_ID: 1, MARA_ID: 0},
        )

    def test_equal_seed_builds_equal_ordered_world_evidence(self):
        first = build_autonomous_day(seed=7)
        second = build_autonomous_day(seed=7)

        first_summary = first.run().to_data()
        second_summary = second.run().to_data()

        self.assertEqual(first.events, second.events)
        self.assertEqual(first.observations, second.observations)
        self.assertEqual(first_summary, second_summary)
        self.assertEqual(first.world.institution.records, second.world.institution.records)
        self.assertEqual(
            first.world.agents[ILAN_ID].action_results,
            second.world.agents[ILAN_ID].action_results,
        )

    def test_recorded_decisions_replay_complete_autonomous_day_without_provider_calls(
        self,
    ):
        source_client = _SequenceClient(
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "rest at home after the scheduled wake",
                "decision_reason": "the morning begins with time to rest",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the completed rest",
                "decision_reason": "no further action is required immediately",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the accessible bulletin",
                "decision_reason": "the bulletin changes no immediate action",
            },
        )
        source = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                source_client,
                configuration_id="deterministic-autonomous-day-replay-source",
            ),
        )
        source_summary = source.run()
        source_record_count = len(source.private_decision_records)
        integrity_key = b"autonomous-day-replay-integrity-v1"
        archive = RecordedDecisionArchive.seal(
            source.private_decision_records,
            integrity_key=integrity_key,
        )

        replay = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_recorded_archive(
                archive,
                integrity_key=integrity_key,
            ),
        )
        replay_summary = replay.run()

        self.assertTrue(source_summary.reached_end_boundary)
        self.assertTrue(replay_summary.reached_end_boundary)
        self.assertEqual(len(source_client.inputs), source_record_count)
        self.assertEqual(replay_summary.to_data(), source_summary.to_data())
        self.assertEqual(replay.events, source.events)
        self.assertEqual(replay.observations, source.observations)
        self.assertEqual(
            autonomous_day_inspector_data(replay, replay_summary)["objective_state"],
            autonomous_day_inspector_data(source, source_summary)["objective_state"],
        )
        self.assertEqual(
            [record.model_input for record in replay.private_decision_records],
            [record.model_input for record in source.private_decision_records],
        )

    def test_social_thread_inspector_and_recorded_replay_reconstruct_exact_chain(
        self,
    ):
        source_client = _SequenceClient(
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the workplace obligation is due",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait at the workplace",
                "decision_reason": "arrival needs no further action",
            },
            {
                "kind": "travel",
                "parameters": {"destination": "home"},
                "explanation": "return home after hearing Ilan",
                "decision_reason": "the testimony creates a travel choice",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait at home",
                "decision_reason": "arrival needs no further action",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after the home bulletin",
                "decision_reason": "the bulletin needs no further action",
            },
        )
        source = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                source_client,
                configuration_id="social-thread-recorded-replay-source",
            ),
        )

        source_summary = source.run()
        source_inspector = autonomous_day_inspector_data(source, source_summary)
        events = source_inspector["history"]["events"]
        observations = source_inspector["history"]["observations"]
        results = source_inspector["history"]["action_results"]
        transit_change = next(
            event for event in events if event["kind"] == "transit_service_changed"
        )
        ilan_source = next(
            observation
            for observation in observations
            if observation["agent_id"] == ILAN_ID
        )
        statement_attempt = next(
            event
            for event in events
            if event["actor_id"] == ILAN_ID
            and event["kind"] == "action_attempted"
            and event["details"]["action_kind"] == "speak"
        )
        statement = next(
            event
            for event in events
            if event["actor_id"] == ILAN_ID
            and event["kind"] == "statement_completed"
        )
        statement_result = next(
            result
            for result in results
            if result["actor_id"] == ILAN_ID
            and result["action_kind"] == "speak"
        )
        testimony = next(
            observation
            for observation in observations
            if observation["agent_id"] == MARA_ID
            and observation["details"].get("evidence_kind")
            == "social_testimony"
        )
        transition = next(
            item
            for item in source_inspector["history"]["understanding_transitions"]
            if item["source_observation_id"] == testimony["observation_id"]
        )
        mara_response = next(
            event
            for event in events
            if event["actor_id"] == MARA_ID
            and event["kind"] == "action_attempted"
            and event["tick"] == 511
        )
        mara_consequence = next(
            event
            for event in events
            if event["actor_id"] == MARA_ID
            and event["kind"] == "travel_completed"
            and event["caused_by"] == [mara_response["event_id"]]
        )
        mara_result = next(
            result
            for result in results
            if result["action_id"] == mara_response["action_id"]
        )

        self.assertEqual(ilan_source["event_id"], transit_change["event_id"])
        self.assertEqual(statement["caused_by"], [statement_attempt["event_id"]])
        self.assertEqual(
            statement["details"]["evidence_observation_id"],
            ilan_source["observation_id"],
        )
        self.assertEqual(statement_result["status"], "completed")
        self.assertEqual(
            statement_result["attempt_event_id"], statement_attempt["event_id"]
        )
        self.assertEqual(statement_result["outcome_event_id"], statement["event_id"])
        self.assertEqual(testimony["event_id"], statement["event_id"])
        self.assertEqual(testimony["delivery_tick"], 511)
        self.assertEqual(transition["tick"], 511)
        self.assertEqual(mara_response["details"]["action_kind"], "travel")
        self.assertEqual(mara_consequence["tick"], 541)
        self.assertEqual(mara_consequence["details"]["destination"], "home")
        self.assertEqual(mara_result["status"], "completed")
        self.assertEqual(
            mara_result["attempt_event_id"], mara_response["event_id"]
        )
        self.assertEqual(
            mara_result["outcome_event_id"], mara_consequence["event_id"]
        )
        decisions = source_inspector["runtime"]["consumed_decisions"]
        ilan_decision = next(
            decision
            for decision in decisions
            if decision["actor_id"] == ILAN_ID
            and decision["due_time"]["total_minutes"] == 510
        )
        mara_decision = next(
            decision
            for decision in decisions
            if decision["actor_id"] == MARA_ID
            and decision["due_time"]["total_minutes"] == 511
        )
        self.assertEqual(
            ilan_decision["triggers"][0]["source_id"],
            ilan_source["observation_id"],
        )
        self.assertEqual(
            mara_decision["triggers"][0]["source_id"],
            testimony["observation_id"],
        )
        executed_by_item_id = {
            work["item_id"]: work
            for work in source_inspector["runtime"]["executed_work"]
        }
        ilan_decision_dispatch = executed_by_item_id[
            ilan_decision["scheduled_work_id"]
        ]
        mara_decision_dispatch = executed_by_item_id[
            mara_decision["scheduled_work_id"]
        ]
        self.assertEqual(
            [
                (
                    work["sequence"],
                    work["due_time"]["total_minutes"],
                    work["phase"],
                    work["kind"],
                )
                for work in source_inspector["runtime"]["executed_work"]
                if 5 <= work["sequence"] <= 11
            ],
            [
                (5, 510, "scheduled_world", "autonomous_day_institutional_service_change"),
                (
                    6,
                    510,
                    "observation_delivery",
                    "autonomous_day_ilan_transit_observation_delivery",
                ),
                (7, 510, "decision", "decision_eligibility"),
                (
                    8,
                    511,
                    "observation_delivery",
                    "autonomous_day_ilan_testimony_delivery",
                ),
                (
                    9,
                    511,
                    "understanding_update",
                    "autonomous_day_mara_testimony_understanding_update",
                ),
                (10, 511, "decision", "decision_eligibility"),
                (
                    11,
                    541,
                    "action_completion",
                    "autonomous_day_mara_travel_completion",
                ),
            ],
        )
        self.assertEqual(transit_change["dispatch"]["sequence"], 5)
        self.assertEqual(ilan_source["dispatch"]["sequence"], 6)
        self.assertEqual(ilan_decision_dispatch["sequence"], 7)
        ilan_artifact_dispatch = {"sequence": 7, "phase": "decision"}
        self.assertEqual(statement_attempt["dispatch"], ilan_artifact_dispatch)
        self.assertEqual(statement["dispatch"], ilan_artifact_dispatch)
        self.assertEqual(statement_result["dispatch"], ilan_artifact_dispatch)
        self.assertLess(events.index(statement_attempt), events.index(statement))
        self.assertEqual(testimony["dispatch"]["sequence"], 8)
        self.assertEqual(transition["dispatch"]["sequence"], 9)
        self.assertEqual(mara_decision_dispatch["sequence"], 10)
        mara_artifact_dispatch = {"sequence": 10, "phase": "decision"}
        self.assertEqual(mara_response["dispatch"], mara_artifact_dispatch)
        self.assertEqual(mara_consequence["dispatch"]["sequence"], 11)
        self.assertEqual(mara_result["dispatch"]["sequence"], 11)
        testimony_decision_status = next(
            item
            for item in source_inspector["model_path"]["decision_status_sequence"]
            if item["tick"] == 511
        )
        self.assertEqual(testimony_decision_status["status"], "selected")
        self.assertEqual(testimony_decision_status["validation_status"], "accepted")
        self.assertEqual(testimony_decision_status["resolution_status"], "completed")
        self.assertEqual(testimony_decision_status["resolved_tick"], 541)
        self.assertEqual(
            testimony_decision_status["dispatch"], mara_artifact_dispatch
        )

        source_call_count = len(source_client.inputs)
        integrity_key = b"social-thread-replay-integrity-v1"
        archive = RecordedDecisionArchive.seal(
            source.private_decision_records,
            integrity_key=integrity_key,
        )
        replay = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_recorded_archive(
                archive,
                integrity_key=integrity_key,
            ),
        )
        replay_summary = replay.run()
        replay_inspector = autonomous_day_inspector_data(replay, replay_summary)

        self.assertEqual(len(source_client.inputs), source_call_count)
        self.assertEqual(replay_summary.to_data(), source_summary.to_data())
        self.assertEqual(replay.events, source.events)
        self.assertEqual(replay.observations, source.observations)
        self.assertEqual(
            replay_inspector["objective_state"],
            source_inspector["objective_state"],
        )
        self.assertEqual(replay_inspector["history"], source_inspector["history"])
        self.assertEqual(
            replay_inspector["model_path"]["decision_status_sequence"],
            source_inspector["model_path"]["decision_status_sequence"],
        )

    def test_consequential_choice_inspector_and_recorded_replay_reconstruct_exact_chain(
        self,
    ):
        responses = (
            {
                "kind": "travel",
                "parameters": {"destination": "workplace"},
                "explanation": "travel to the workplace",
                "decision_reason": "the workplace is reachable",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after arriving at the workplace",
                "decision_reason": "the transit accounts have not arrived",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "wait after the official notice",
                "decision_reason": "the conflicting account is not yet delivered",
            },
            {
                "kind": "work",
                "parameters": {},
                "explanation": "complete the workplace shift",
                "decision_reason": "the known shift deadline is reachable",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after workplace work",
                "decision_reason": "the immediate activity is complete",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after learning the household result",
                "decision_reason": "the missed household time is now known",
            },
        )
        scenario_kwargs = {
            "include_conflicting_transit_accounts": True,
            "include_deadline_governed_obligation_outcomes": True,
            "include_obligation_outcome_delivery": True,
            "include_consequential_choice_tradeoff_timing": True,
        }
        source_client = _SequenceClient(*responses)
        source = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                source_client,
                configuration_id="consequential-choice-recorded-replay-source",
            ),
            **scenario_kwargs,
        )

        source_summary = source.run()
        source_inspector = autonomous_day_inspector_data(source, source_summary)
        events = source_inspector["history"]["events"]
        observations = source_inspector["history"]["observations"]
        results = source_inspector["history"]["action_results"]
        transitions = source_inspector["history"]["understanding_transitions"]
        official_publication = next(
            event
            for event in events
            if event["kind"] == "official_transit_notice_published"
        )
        transit_change = next(
            event
            for event in events
            if event["kind"] == "transit_service_changed"
        )
        official_observation = next(
            observation
            for observation in observations
            if observation["agent_id"] == MARA_ID
            and observation["details"].get("evidence_kind")
            == "official_transit_claim"
        )
        ilan_source = next(
            observation
            for observation in observations
            if observation["agent_id"] == ILAN_ID
            and observation["details"].get("evidence_kind")
            == "transit_service_status"
        )
        statement = next(
            event
            for event in events
            if event["actor_id"] == ILAN_ID
            and event["kind"] == "statement_completed"
        )
        testimony = next(
            observation
            for observation in observations
            if observation["agent_id"] == MARA_ID
            and observation["details"].get("evidence_kind") == "social_testimony"
        )
        official_transition = next(
            transition
            for transition in transitions
            if transition["source_observation_id"]
            == official_observation["observation_id"]
        )
        testimony_transition = next(
            transition
            for transition in transitions
            if transition["source_observation_id"] == testimony["observation_id"]
        )
        choice = next(
            event
            for event in events
            if event["actor_id"] == MARA_ID
            and event["kind"] == "action_attempted"
            and event["tick"] == 511
        )
        work_completion = next(
            event
            for event in events
            if event["actor_id"] == MARA_ID
            and event["kind"] == "work_completed"
        )
        household_miss = next(
            event
            for event in events
            if event["kind"] == "obligation_missed"
            and event["details"]["obligation"] == "household time"
        )
        outcome_observation = next(
            observation
            for observation in observations
            if observation["agent_id"] == MARA_ID
            and observation["details"].get("evidence_kind")
            == "obligation_outcome"
        )
        follow_through = next(
            decision
            for decision in source_inspector["runtime"]["consumed_decisions"]
            if decision["actor_id"] == MARA_ID
            and decision["due_time"]["total_minutes"] == 632
        )
        ilan_decision = next(
            decision
            for decision in source_inspector["runtime"]["consumed_decisions"]
            if decision["actor_id"] == ILAN_ID
            and decision["due_time"]["total_minutes"] == 510
        )
        executed_work = source_inspector["runtime"]["executed_work"]
        work_by_item_id = {work["item_id"]: work for work in executed_work}
        follow_through_dispatch = work_by_item_id[follow_through["scheduled_work_id"]]
        ilan_decision_dispatch = work_by_item_id[ilan_decision["scheduled_work_id"]]

        self.assertTrue(source_summary.reached_end_boundary)
        self.assertEqual(official_observation["event_id"], official_publication["event_id"])
        self.assertEqual(official_transition["tick"], 480)
        self.assertEqual(official_publication["dispatch"]["sequence"], 4)
        self.assertEqual(official_observation["dispatch"]["sequence"], 6)
        self.assertEqual(official_transition["dispatch"]["sequence"], 7)
        self.assertEqual(ilan_source["event_id"], transit_change["event_id"])
        self.assertEqual(transit_change["tick"], 510)
        self.assertEqual(ilan_source["delivery_tick"], 510)
        self.assertEqual(
            ilan_source["observation_id"],
            statement["details"]["evidence_observation_id"],
        )
        self.assertEqual(
            ilan_decision["triggers"][0]["source_id"],
            ilan_source["observation_id"],
        )
        self.assertEqual(testimony["event_id"], statement["event_id"])
        self.assertEqual(testimony_transition["tick"], 511)
        self.assertEqual(transit_change["dispatch"]["sequence"], 9)
        self.assertEqual(ilan_source["dispatch"]["sequence"], 10)
        self.assertEqual(ilan_decision_dispatch["sequence"], 11)
        self.assertEqual(ilan_decision_dispatch["phase"], "decision")
        self.assertEqual(statement["dispatch"], {"sequence": 11, "phase": "decision"})
        self.assertEqual(testimony["dispatch"]["sequence"], 12)
        self.assertEqual(testimony_transition["dispatch"]["sequence"], 13)
        self.assertEqual(
            [
                observation["details"]["asserted_status"]
                for observation in (official_observation, testimony)
            ],
            ["normal", "reduced"],
        )
        self.assertEqual(
            {
                observation["details"]["route"]
                for observation in (official_observation, testimony)
            },
            {"workplace-home"},
        )
        self.assertEqual(
            {
                observation["details"]["service_interval_id"]
                for observation in (official_observation, testimony)
            },
            {"day-0-workplace-home-evening"},
        )
        claims = source.world.agents[MARA_ID].interpreted_claims
        self.assertEqual(len(claims), 2)
        self.assertEqual(claims[0].conflicts_with, (claims[1].claim_id,))
        self.assertEqual(claims[1].conflicts_with, (claims[0].claim_id,))
        self.assertEqual(choice["details"]["action_kind"], "work")
        self.assertEqual(choice["dispatch"]["sequence"], 14)
        self.assertEqual(work_completion["caused_by"], [choice["event_id"]])
        self.assertEqual(work_completion["tick"], 631)
        self.assertEqual(household_miss["tick"], 632)
        self.assertEqual(outcome_observation["event_id"], household_miss["event_id"])
        self.assertEqual(outcome_observation["delivery_tick"], 632)
        self.assertEqual(household_miss["dispatch"]["sequence"], 18)
        self.assertEqual(outcome_observation["dispatch"]["sequence"], 20)
        self.assertEqual(follow_through_dispatch["sequence"], 21)
        self.assertEqual(follow_through_dispatch["phase"], "decision")
        self.assertEqual(
            follow_through["triggers"][0]["source_id"],
            outcome_observation["observation_id"],
        )
        work_result = next(
            result for result in results if result["action_id"] == choice["action_id"]
        )
        self.assertEqual(work_result["status"], "completed")
        self.assertEqual(work_result["outcome_event_id"], work_completion["event_id"])

        source_call_count = len(source_client.inputs)
        integrity_key = b"consequential-choice-replay-integrity-v1"
        archive = RecordedDecisionArchive.seal(
            source.private_decision_records,
            integrity_key=integrity_key,
        )
        replay = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_recorded_archive(
                archive,
                integrity_key=integrity_key,
            ),
            **scenario_kwargs,
        )
        replay_summary = replay.run()
        replay_inspector = autonomous_day_inspector_data(replay, replay_summary)

        self.assertTrue(replay_summary.reached_end_boundary)
        self.assertEqual(len(source_client.inputs), source_call_count)
        self.assertEqual(replay_summary.to_data(), source_summary.to_data())
        self.assertEqual(replay.events, source.events)
        self.assertEqual(replay.observations, source.observations)
        self.assertEqual(
            replay.world.agents[MARA_ID].memory_traces,
            source.world.agents[MARA_ID].memory_traces,
        )
        self.assertEqual(
            replay.world.agents[MARA_ID].interpreted_claims,
            source.world.agents[MARA_ID].interpreted_claims,
        )
        self.assertEqual(
            replay.world.agents[MARA_ID].obligations,
            source.world.agents[MARA_ID].obligations,
        )
        for field in ("runtime", "counts", "objective_state", "history"):
            self.assertEqual(replay_inspector[field], source_inspector[field])
        self.assertEqual(
            replay_inspector["model_path"]["decision_status_sequence"],
            source_inspector["model_path"]["decision_status_sequence"],
        )
        self.assertEqual(
            [record.model_input for record in replay.private_decision_records],
            [record.model_input for record in source.private_decision_records],
        )

    def test_recorded_safe_failure_decisions_replay_complete_autonomous_day_without_provider_calls(
        self,
    ):
        source_client = _SequenceClient(
            TimeoutError("provider unavailable"),
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the recorded retry",
                "decision_reason": "the retry made no immediate task available",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the accessible bulletin",
                "decision_reason": "the bulletin changes no immediate action",
            },
        )
        source = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                source_client,
                configuration_id="deterministic-autonomous-day-replay-failure-source",
            ),
        )
        source_summary = source.run()
        source_call_count = len(source_client.inputs)
        integrity_key = b"autonomous-day-replay-failure-integrity-v1"
        archive = RecordedDecisionArchive.seal(
            source.private_decision_records,
            integrity_key=integrity_key,
        )

        replay = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_recorded_archive(
                archive,
                integrity_key=integrity_key,
            ),
        )
        replay_summary = replay.run()

        self.assertTrue(source_summary.reached_end_boundary)
        self.assertTrue(replay_summary.reached_end_boundary)
        self.assertEqual(source_call_count, len(source.private_decision_records))
        self.assertEqual(len(source_client.inputs), source_call_count)
        self.assertEqual(replay_summary.to_data(), source_summary.to_data())
        self.assertEqual(replay.events, source.events)
        self.assertEqual(replay.observations, source.observations)
        replay_inspector = autonomous_day_inspector_data(replay, replay_summary)
        source_inspector = autonomous_day_inspector_data(source, source_summary)
        self.assertEqual(
            replay_inspector["objective_state"],
            source_inspector["objective_state"],
        )
        self.assertEqual(
            replay_inspector["history"]["action_results"],
            source_inspector["history"]["action_results"],
        )
        self.assertEqual(
            [record.model_input for record in replay.private_decision_records],
            [record.model_input for record in source.private_decision_records],
        )
        self.assertEqual(
            [
                (record.status, record.failure_kind, record.failure_type)
                for record in replay.private_decision_records
            ],
            [
                (record.status, record.failure_kind, record.failure_type)
                for record in source.private_decision_records
            ],
        )
        self.assertEqual(
            [
                (record.status, record.failure_kind, record.failure_type)
                for record in source.private_decision_records
            ],
            [
                ("failed", "timeout", "TimeoutError"),
                ("selected", None, None),
                ("selected", None, None),
            ],
        )
        replay_model_path = replay_inspector["model_path"]
        source_model_path = source_inspector["model_path"]
        self.assertEqual(
            {
                key: replay_model_path[key]
                for key in ("exercised", "decision_status_counts", "provider_failure_count")
            },
            {
                key: source_model_path[key]
                for key in ("exercised", "decision_status_counts", "provider_failure_count")
            },
        )

    def test_sealed_recording_rejects_a_self_consistent_selected_action_edit(self):
        source = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                _SequenceClient(
                    {
                        "kind": "wait",
                        "parameters": {},
                        "explanation": "rest after the scheduled wake",
                        "decision_reason": "the morning is quiet",
                    },
                    {
                        "kind": "wait",
                        "parameters": {},
                        "explanation": "pause after completing rest",
                        "decision_reason": "no immediate action is needed",
                    },
                    {
                        "kind": "wait",
                        "parameters": {},
                        "explanation": "pause after the accessible bulletin",
                        "decision_reason": "the bulletin changes no immediate action",
                    },
                ),
                configuration_id="deterministic-autonomous-day-integrity-source",
            ),
        )
        source.run()
        integrity_key = b"autonomous-day-recording-edit-detection-v1"
        archive = RecordedDecisionArchive.seal(
            source.private_decision_records,
            integrity_key=integrity_key,
        )
        selected_index = next(
            index
            for index, record in enumerate(archive.records)
            if record.status == "selected"
        )
        selected_record = archive.records[selected_index]
        altered_response = dict(selected_record.structured_response)
        altered_response["explanation"] = "a changed but schema-valid explanation"
        altered_attempt = dict(selected_record.attempted_action)
        altered_attempt["explanation"] = altered_response["explanation"]
        altered_records = list(archive.records)
        altered_records[selected_index] = replace(
            selected_record,
            structured_response=altered_response,
            attempted_action=altered_attempt,
        )
        altered_archive = replace(archive, records=tuple(altered_records))

        with self.assertRaisesRegex(
            RecordedDecisionError,
            "archive integrity mismatch",
        ):
            MaraHarness.from_recorded_archive(
                altered_archive,
                integrity_key=integrity_key,
            )

    def test_late_reachable_travel_is_rejected_without_crossing_day_boundary(self):
        class _ReachableTravelClient:
            def __init__(self):
                self.inputs = []

            def choose(self, model_input):
                self.inputs.append(model_input)
                destinations = model_input["action_contract"][
                    "affordances_by_kind"
                ]["travel"]["parameter_options"]["destination"]
                return {
                    "kind": "travel",
                    "parameters": {"destination": destinations[0]},
                    "explanation": "travel to a reachable destination",
                    "decision_reason": "the destination is currently reachable",
                }

        client = _ReachableTravelClient()
        day = build_autonomous_day(
            seed=44,
            mara_harness=MaraHarness.from_client(
                client,
                configuration_id="late-reachable-travel-boundary-test",
            ),
            include_conflicting_transit_accounts=True,
            include_deadline_governed_obligation_outcomes=True,
            include_obligation_outcome_delivery=True,
            include_consequential_choice_tradeoff_timing=True,
            include_service_dependent_travel=True,
        )

        summary = day.run()

        self.assertTrue(summary.reached_end_boundary)
        self.assertIsNone(summary.runtime_failure)
        self.assertEqual(summary.current, SimulatedTime(1440))
        self.assertEqual(day.pending_action_count, 0)
        self.assertTrue(
            all(work.due_time <= summary.end for work in summary.executed_work)
        )
        self.assertEqual(client.inputs[-1]["tick"], 1410)
        final_attempt, final_rejection = day.events[-2:]
        self.assertEqual(final_attempt.kind, "action_attempted")
        self.assertEqual(final_attempt.tick, 1410)
        self.assertEqual(final_rejection.kind, "action_rejected")
        self.assertEqual(final_rejection.tick, 1410)
        self.assertEqual(final_rejection.caused_by, (final_attempt.event_id,))
        self.assertEqual(
            final_rejection.details["reason"],
            "action cannot complete before the day boundary",
        )
        final_result = day.world.agents[MARA_ID].action_results[-1]
        self.assertEqual(final_result.action_id, final_attempt.action_id)
        self.assertEqual(final_result.action_kind, "travel")
        self.assertEqual(final_result.status, "rejected")
        self.assertEqual(final_result.resolved_tick, 1410)
        final_decision = day.private_decision_records[-1]
        self.assertEqual(final_decision.validation_status, "rejected")
        self.assertEqual(final_decision.resolution_status, "rejected")
        self.assertEqual(final_decision.resolved_tick, 1410)

    def test_recorded_autonomous_day_failure_is_explicit_for_altered_or_exhausted_evidence(
        self,
    ):
        source_client = _SequenceClient(
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "rest at home after the scheduled wake",
                "decision_reason": "the morning begins with time to rest",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the completed rest",
                "decision_reason": "no further action is required immediately",
            },
            {
                "kind": "wait",
                "parameters": {},
                "explanation": "pause after the accessible bulletin",
                "decision_reason": "the bulletin changes no immediate action",
            },
        )
        source = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_client(
                source_client,
                configuration_id="deterministic-autonomous-day-replay-failure-source",
            ),
        )
        source.run()

        altered_input = dict(source.private_decision_records[0].model_input)
        altered_input["tick"] = 421
        altered_records = (
            replace(source.private_decision_records[0], model_input=altered_input),
            *source.private_decision_records[1:],
        )
        altered_integrity_key = b"autonomous-day-input-mismatch-integrity-v1"
        altered = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_recorded_archive(
                RecordedDecisionArchive.seal(
                    altered_records,
                    integrity_key=altered_integrity_key,
                ),
                integrity_key=altered_integrity_key,
            ),
        )
        with self.assertRaisesRegex(RecordedDecisionError, "input mismatch"):
            altered.run()
        self.assertFalse(altered.runtime.is_complete)
        altered_summary = altered.runtime.summary()
        self.assertEqual(
            altered_summary.runtime_failure.failure_type,
            "RecordedDecisionError",
        )
        normal_output = render_autonomous_day(altered, altered_summary)
        self.assertIn(
            "Run status: stopped without completing the day at Day 0 07:00.",
            normal_output,
        )
        self.assertIn("Exact 24-hour boundary reached: no", normal_output)
        self.assertNotIn("RecordedDecisionError", normal_output)
        self.assertNotIn("input mismatch", normal_output)
        inspector_data = autonomous_day_inspector_data(altered, altered_summary)
        self.assertEqual(
            inspector_data["runtime"]["runtime_failure"],
            {
                "failure_type": "RecordedDecisionError",
                "last_committed_time": {
                    "total_minutes": 0,
                    "day_index": 0,
                    "hour": 0,
                    "minute": 0,
                    "label": "Day 0 00:00",
                },
                "failed_time": {
                    "total_minutes": 420,
                    "day_index": 0,
                    "hour": 7,
                    "minute": 0,
                    "label": "Day 0 07:00",
                },
                "committed_work_count": 0,
                "released_uncommitted_count": 1,
                "pending_work_count": 2,
                "failed_dispatch": {
                    "due_time": {
                        "total_minutes": 420,
                        "day_index": 0,
                        "hour": 7,
                        "minute": 0,
                        "label": "Day 0 07:00",
                    },
                    "phase": "decision",
                    "sequence": 1,
                },
            },
        )
        self.assertNotIn("input mismatch", json.dumps(inspector_data))
        command_output = io.StringIO()
        with patch(
            "scenarios.autonomous_day.build_autonomous_day", return_value=altered
        ), redirect_stdout(command_output):
            self.assertEqual(main(["--seed", "42"]), 1)
        self.assertIn(
            "Run status: stopped without completing the day at Day 0 07:00.",
            command_output.getvalue(),
        )
        self.assertNotIn("RecordedDecisionError", command_output.getvalue())
        self.assertNotIn("input mismatch", command_output.getvalue())

        end_failed = build_autonomous_day(seed=42)

        def fail_at_end(work, context):
            raise RuntimeError("private-end-failure")

        end_failed.runtime._handlers["test_end_failure"] = fail_at_end
        end_failed.runtime.schedule(
            ScheduledWork(
                "test-end-failure",
                end_failed.runtime.end,
                TemporalPhase.SCHEDULED_WORLD,
                "test_end_failure",
            )
        )
        with self.assertRaisesRegex(RuntimeError, "private-end-failure"):
            end_failed.run()
        end_failure_output = render_autonomous_day(
            end_failed,
            end_failed.runtime.summary(),
        )
        self.assertIn(
            "Run status: stopped without completing the day at Day 1 00:00.",
            end_failure_output,
        )
        self.assertNotIn("before the day boundary", end_failure_output)

        exhausted_integrity_key = b"autonomous-day-exhausted-integrity-v1"
        exhausted = build_autonomous_day(
            seed=42,
            mara_harness=MaraHarness.from_recorded_archive(
                RecordedDecisionArchive.seal(
                    source.private_decision_records[:1],
                    integrity_key=exhausted_integrity_key,
                ),
                integrity_key=exhausted_integrity_key,
            ),
        )
        with self.assertRaisesRegex(RecordedDecisionError, "exhausted"):
            exhausted.run()
        self.assertFalse(exhausted.runtime.is_complete)
        self.assertEqual(
            exhausted.runtime.summary().runtime_failure.failure_type,
            "RecordedDecisionError",
        )


if __name__ == "__main__":
    unittest.main()
