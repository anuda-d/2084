import unittest

from simulation.agents import AgentState
from simulation.agents.recall import automatic_recall, search_memory
from simulation.delivery import deliver
from simulation.events import EventLog


class RecallTests(unittest.TestCase):
    def setUp(self):
        self.log = EventLog()
        self.mara = AgentState("mara", "Mara", "resident", "home", "visit the office")

    def experience(self, tick, *, location, board=None, value=2, remember=True):
        event = self.log.record(tick=tick, kind="notice")
        details = {
            "evidence_kind": "official_record_version" if board else "social_testimony",
            "proposition": "weekly ration",
            "asserted_value": value,
            "text": f"Weekly ration: {value} packets.",
            "location": location,
        }
        if board:
            details["object_id"] = board
        observation = deliver(
            self.log,
            self.mara,
            event_id=event.event_id,
            source=board or "loudspeaker",
            delivery_tick=tick,
            details=details,
        )
        if remember:
            self.mara.remember(observation, trace_id=f"trace-{tick}", claim_id=f"claim-{tick}")
        return observation

    def test_last_same_object_wins_even_when_unchanged_and_in_another_room(self):
        self.experience(1, location="office", board="board", value=4)
        prior = self.experience(2, location="hall", board="board")
        self.experience(3, location="office", board="other")
        recent = self.experience(4, location="office")
        current = self.experience(5, location="office", board="board")

        self.assertEqual(automatic_recall(self.mara, current, recent), ("object", prior))

    def test_location_fallback_uses_delivery_place_and_excludes_recent_context(self):
        self.experience(1, location="office")
        prior = self.experience(2, location="office", board="other")
        recent = self.experience(3, location="office")
        current = self.experience(4, location="office", board="board")
        self.mara.location = "home"

        self.assertEqual(automatic_recall(self.mara, current, recent), ("location", prior))

    def test_cues_and_lookup_only_use_prior_remembered_experiences(self):
        self.experience(1, location="office", board="board", remember=False)
        recent = self.experience(2, location="office")
        current = self.experience(3, location="office", board="board")
        self.experience(4, location="office", board="board")

        self.assertEqual(automatic_recall(self.mara, current, recent), ("none", None))
        self.assertIsNone(search_memory(self.mara, "ration", before_tick=2))

    def test_search_uses_recent_matching_keywords_and_respects_the_cutoff(self):
        board = self.experience(1, location="office", board="ration_board", value=4)
        heard = self.experience(2, location="home")
        self.experience(3, location="office", board="ration_board")

        self.assertIs(search_memory(self.mara, "BOARD", before_tick=3), board)
        self.assertIs(search_memory(self.mara, "weekly ration", before_tick=3), heard)
        self.assertIs(search_memory(self.mara, "loudspeaker", before_tick=3), heard)
        self.assertIsNone(search_memory(self.mara, "the train", before_tick=3))
