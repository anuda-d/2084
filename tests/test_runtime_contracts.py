"""Composition contracts for the two runs and the restricted choice boundary."""

import ast
import unittest
from pathlib import Path
from unittest.mock import patch

from policies.mara.context import model_input_from_view
from scenarios.autonomous_day import ILAN_ID, MARA_ID, build_autonomous_day
from scenarios.first_day import CLERK_ID, FOCAL_AGENT_ID, build_first_day
from simulation.actions import ActionAttempt
from simulation.runtime.dispatcher import AcceleratedDayRuntime


class _Wait:
    def choose(self, view):
        return ActionAttempt(actor_id=view.agent_id, kind="wait", explanation="wait")


class _Impersonate:
    def __init__(self, target):
        self.target = target

    def choose(self, view):
        return ActionAttempt(
            actor_id=self.target,
            kind="travel",
            parameters={"destination": "workplace"},
            explanation="move another actor",
        )


class SharedRuntimeTests(unittest.TestCase):
    def test_both_entry_points_dispatch_on_the_same_runtime(self):
        dispatched = []
        dispatch = AcceleratedDayRuntime.dispatch_through

        def observe(runtime, limit):
            dispatched.append((runtime, limit))
            return dispatch(runtime, limit)

        with patch.object(AcceleratedDayRuntime, "dispatch_through", observe):
            first = build_first_day()
            first.step()
            first.run(max_ticks=4)
            day = build_autonomous_day()
            day.run()
        self.assertEqual([limit.total_minutes for _, limit in dispatched], [1, 4, 1440])
        self.assertIs(dispatched[0][0], dispatched[1][0])
        self.assertIs(dispatched[2][0], day.runtime)
        self.assertEqual(first.tick, 4)
        self.assertEqual(dispatched[0][0].current.total_minutes, 4)
        self.assertEqual(day.world.tick, 1440)

    def test_actor_cannot_submit_an_attempt_for_another_person(self):
        ration = build_first_day(focal_policy=_Impersonate(CLERK_ID))
        day = build_autonomous_day(mara_harness=_Impersonate(ILAN_ID))
        for run in (ration, day):
            with self.subTest(run=type(run).__name__):
                with self.assertRaisesRegex(ValueError, "another actor"):
                    run.run()
                self.assertFalse(
                    any(
                        event.kind == "action_attempted"
                        and event.details.get("decision_explanation")
                        == "move another actor"
                        for event in run.events
                    )
                )
                self.assertFalse(
                    any(
                        attempt.explanation == "move another actor"
                        for actor in run.world.agents.values()
                        for attempt in actor.action_history
                    )
                )

    def test_plain_policy_works_in_both_worlds_without_private_evidence(self):
        policy = _Wait()
        first = build_first_day(focal_policy=policy)
        first.run(max_ticks=3)
        day = build_autonomous_day(mara_harness=policy)
        summary = day.run()
        self.assertTrue(summary.reached_end_boundary)
        self.assertEqual(first.decision_records, ())
        self.assertEqual(day.private_decision_records, ())
        self.assertEqual(
            day.world.agents[MARA_ID].action_results[0].action_kind, "wait"
        )
        self.assertFalse(day.mara_harness_configured)

    def test_transit_stop_view_advertises_only_attempts_with_local_access(self):
        class Commute:
            def __init__(self):
                self.views = []

            def choose(self, view):
                self.views.append(view)
                if view.location == "transit_stop":
                    return _Wait().choose(view)
                destination = "workplace" if view.location == "home" else "transit_stop"
                return ActionAttempt(
                    actor_id=view.agent_id,
                    kind="travel",
                    parameters={"destination": destination},
                    explanation="take the connecting route",
                )

        policy = Commute()
        day = build_autonomous_day(mara_harness=policy)
        day.run()
        view = next(view for view in policy.views if view.location == "transit_stop")
        self.assertEqual(view.valid_actions, ("travel", "wait"))
        contract = model_input_from_view(view)["action_contract"]
        self.assertEqual(contract["currently_applicable_kinds"], ["travel", "wait"])
        self.assertEqual(contract["supported_kinds"], ["household", "travel", "wait"])
        self.assertFalse(view.household_action_available)
        self.assertFalse(view.work_action_available)
        self.assertEqual(view.reachable_destinations, ("workplace",))

    def test_world_checks_the_parameters_of_a_plain_policy_attempt(self):
        class InvalidWait:
            def choose(self, view):
                return ActionAttempt(
                    actor_id=view.agent_id,
                    kind="wait",
                    parameters={"grant_access": True},
                    explanation="test invalid parameters",
                )

        policy = InvalidWait()
        first = build_first_day(focal_policy=policy)
        first.run(max_ticks=3)
        day = build_autonomous_day(mara_harness=policy)
        day.run()
        results = (
            first.world.agents[FOCAL_AGENT_ID].action_results,
            day.world.agents[MARA_ID].action_results,
        )
        for history in results:
            self.assertEqual(history[0].status, "rejected")
            self.assertIn("unexpected parameters", history[0].reason)

    def test_recording_policy_cannot_apply_an_unrecorded_choice(self):
        class MissingEvidence(_Wait):
            def take_decision_record(self):
                return None

        day = build_autonomous_day(mara_harness=MissingEvidence())
        with self.assertRaisesRegex(RuntimeError, "no private decision record"):
            day.run()
        self.assertEqual(day.private_decision_records, ())
        self.assertEqual(day.world.agents[MARA_ID].action_history, [])
        self.assertFalse(any(event.actor_id == MARA_ID for event in day.events))

    def test_an_office_event_cannot_become_another_actors_memory(self):
        run = build_first_day()
        run.run(max_ticks=8)
        focal = run.world.agents[FOCAL_AGENT_ID]
        clerk = run.world.agents[CLERK_ID]
        source = focal.observations[-1]
        before = clerk.memory_traces
        with self.assertRaisesRegex(ValueError, "delivered"):
            clerk.remember(source, trace_id="foreign", claim_id="foreign")
        self.assertEqual(clerk.memory_traces, before)

    def test_simulation_dependencies_point_inward(self):
        core = Path(__file__).resolve().parents[1] / "simulation"
        for path in sorted(core.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    modules = [node.module or ""]
                elif isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                else:
                    continue
                for module in modules:
                    self.assertNotIn(
                        module.partition(".")[0],
                        {"policies", "observer", "scenarios"},
                        f"{path.name}:{node.lineno} imports {module}",
                    )
                    if path.parent.name == "runtime" and module.startswith(
                        "simulation."
                    ):
                        self.assertTrue(
                            module.startswith("simulation.runtime."),
                            f"Clock and dispatch depend on {module}",
                        )
