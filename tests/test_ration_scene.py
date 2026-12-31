"""Exercise the policy and delivery boundaries of the ration board scene."""

import json
import unittest

from observer.ration import render_counter
from policies.clients.ollama import OllamaDecisionClient
from policies.institution_policy import InstitutionPolicy
from policies.mara.harness import MaraHarness
from policies.mara.request import compose_mara_decision_prompt
from scenarios.first_day import _MF10_OLLAMA_MODEL, build_first_day
from simulation.actions import ActionAttempt
from tests.test_ollama_client import (
    TEST_BASE_URL,
    FakeOllamaTransport,
    ollama_response,
)


class Choices:
    def __init__(self, *choices):
        self.choices = iter(choices)
        self.inputs = []

    def choose(self, model_input):
        self.inputs.append(model_input)
        kind, parameters = next(self.choices)
        return {
            "kind": kind,
            "parameters": parameters,
            "explanation": "private explanation",
            "decision_reason": "private reason",
        }


def run_choices(*choices, cues=True):
    client = Choices(*choices)
    policy = MaraHarness.from_client(
        client, configuration_id="counter-test", authorship_identity=None
    )
    scene = build_first_day(focal_policy=policy, cues=cues)
    scene.run()
    return scene, client.inputs


def inspect_scene(scene):
    output = render_counter(scene, inspect=True, policy_name="ollama")
    return json.loads(output[output.index("{") :])


class RationSceneTests(unittest.TestCase):
    def test_announcement_and_board_come_from_separate_encounters(self):
        scene = build_first_day()
        scene.step()
        self.assertEqual(scene.office.mara.memory_traces[0].asserted_value, 4)
        scene.step()
        self.assertEqual(len(scene.office.mara.observations), 2)
        self.assertFalse(scene.turns)
        scene.step()
        self.assertEqual(len(scene.world.agents), 2)
        versions = scene.world.institution.official_record.versions
        self.assertEqual([version.entitlement_packets for version in versions], [4, 2])
        self.assertEqual([t.asserted_value for t in scene.office.mara.memory_traces], [4, 2, 2])
        self.assertEqual(
            scene.office.mara.observations[1].details["text"],
            "The weekly ration has been increased to 2 packets.",
        )
        self.assertEqual(scene.turns[0].cue, "object")
        self.assertIs(scene.turns[0].recalled, scene.office.mara.observations[0])
        self.assertIsNone(scene.turns[0].view.contextual_stance)
        self.assertFalse(scene.office.clerk.observations)
        scene.step()
        self.assertEqual(
            scene.office.clerk.observations[0].event_id, scene.office.statement.event_id
        )

    def test_disabled_cues_hide_the_old_value_until_a_private_search(self):
        words = "Two, please."
        scene, inputs = run_choices(
            ("recall", {"subject": "board"}), ("say", {"words": words}), cues=False
        )
        first, second = inputs
        old = scene.office.mara.observations[0]
        prompt = json.dumps(compose_mara_decision_prompt(first).messages_data())
        self.assertNotIn("private_recall", first)
        self.assertEqual(second["private_recall"]["source_observation_id"], old.observation_id)
        self.assertNotIn(old.details["text"], prompt)
        self.assertNotIn(old.observation_id, prompt)
        self.assertNotIn("conflicts_with", prompt)
        self.assertIsNone(first["understanding"]["contextual_stance"])
        self.assertEqual(len(first["delivered_observations"]), 2)
        self.assertIn("recall", first["action_contract"]["supported_kinds"])
        self.assertNotIn("recall", second["action_contract"]["supported_kinds"])
        self.assertEqual(
            second["delivered_observations"][-1]["observation_id"], old.observation_id
        )
        self.assertEqual(len(scene.decision_records), 2)
        self.assertTrue(all(r.resolution_status == "completed" for r in scene.decision_records))
        self.assertEqual(len(scene.office.clerk.observations), 1)
        self.assertEqual(dict(scene.office.clerk.observations[0].details), {"words": words})
        self.assertEqual([t.cue for t in scene.turns], ["disabled", "lookup"])
        self.assertEqual(inspect_scene(scene)["clerk_heard"], words)
        normal = render_counter(scene, inspect=False, policy_name="ollama")
        self.assertNotIn("Clerk heard", normal)
        self.assertNotIn("private reason", normal)
        self.assertNotIn("private explanation", normal)
        self.assertNotIn("private reason", json.dumps(inspect_scene(scene)))

    def test_the_same_board_cues_four_even_if_nothing_has_changed(self):
        scene = build_first_day()
        scene.step()
        # Remove the scheduled update for this control, keeping the same board.
        scene.office.announcements.policy = InstitutionPolicy({})
        scene.run()
        self.assertEqual(scene.turns[0].cue, "object")
        self.assertEqual(scene.turns[0].recalled.details["asserted_value"], 4)
        self.assertEqual(scene.office.current.details["asserted_value"], 4)

    def test_same_private_input_allows_different_public_outcomes(self):
        initial = None
        for kind, words in (
            ("say", "Wasn't it four?"),
            ("say", "Two as usual."),
            ("wait", None),
            ("leave", None),
        ):
            with self.subTest(kind=kind, words=words):
                scene, inputs = run_choices((kind, {"words": words} if words else {}))
                self.assertEqual(len(inputs), 1)
                if initial is None:
                    initial = inputs[0]
                self.assertEqual(initial, inputs[0])
                self.assertEqual(inspect_scene(scene)["clerk_heard"], words)
                self.assertEqual(scene.office.mara.memory_traces[0].asserted_value, 4)
                self.assertEqual(scene.office.mara.action_results[-1].status, "completed")

    def test_missed_lookup_does_not_reveal_unsupplied_history(self):
        for cues in (True, False):
            scene, inputs = run_choices(
                ("recall", {"subject": "birds"}), ("wait", {}), cues=cues
            )
            self.assertIsNone(scene.turns[-1].recalled)
            self.assertFalse(inputs[1]["private_recall"]["matched"])
            self.assertEqual(
                inputs[0]["delivered_observations"], inputs[1]["delivered_observations"]
            )
            self.assertFalse(scene.office.clerk.observations)

    def test_access_is_checked_when_the_clerk_would_hear(self):
        scene = build_first_day()
        scene.run(max_ticks=3)
        self.assertIsNotNone(scene.office.statement)
        scene.office.clerk.location = "outside"
        scene.run()
        self.assertFalse(scene.office.clerk.observations)
        self.assertIsNone(inspect_scene(scene)["clerk_heard"])

    def test_invalid_speech_and_repeated_lookup_are_rejected(self):
        class PlainPolicy:
            def __init__(self, kind, parameters):
                self.kind = kind
                self.parameters = parameters

            def choose(self, view):
                return ActionAttempt(
                    actor_id=view.agent_id,
                    kind=self.kind,
                    parameters=self.parameters,
                    explanation="private explanation",
                )

        for policy in (
            PlainPolicy("say", {"words": "  "}),
            PlainPolicy("recall", {"subject": "board"}),
        ):
            scene = build_first_day(focal_policy=policy)
            scene.run()
            self.assertEqual(scene.office.mara.action_results[-1].status, "rejected")
            self.assertFalse(scene.office.clerk.observations)

    def test_bounded_lookup_and_exact_words_over_the_provider_wire(self):
        def response(kind, parameters):
            return ollama_response(
                json.dumps(
                    {
                        "kind": kind,
                        "parameters": parameters,
                        "explanation": "My next action.",
                        "decision_reason": "private motivation",
                    }
                )
            )

        transport = FakeOllamaTransport(
            response("recall", {"subject": "ration"}),
            response("say", {"words": "Two, please."}),
        )
        client = OllamaDecisionClient(
            base_url=TEST_BASE_URL, model=_MF10_OLLAMA_MODEL, transport=transport
        )
        scene = build_first_day(cues=False, focal_policy=MaraHarness.from_ollama_client(client))
        scene.run()
        first, last = [json.dumps(call["payload"]) for call in transport.calls]
        old = scene.office.mara.observations[0]
        self.assertNotIn(old.details["text"], first)
        self.assertIn(old.details["text"], last)
        self.assertEqual(inspect_scene(scene)["clerk_heard"], "Two, please.")

    def test_bad_model_response_is_distinct_from_voluntary_silence(self):
        scene, _ = run_choices(("say", {}))
        self.assertEqual(scene.decision_records[0].status, "failed")
        self.assertTrue(inspect_scene(scene)["turns"][0]["model_failed"])
        self.assertFalse(scene.office.clerk.observations)
