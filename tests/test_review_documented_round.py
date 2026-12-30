"""A095: exercise the shipped example against real offline parsing and defaults.

No installed Hermes, accounts, host operations, grants or mock adapters.
Run in a disposable copy using unittest discovery with test_review46_4*.py.
"""
import json
from pathlib import Path
import re
import unittest

from autopilot import tool_schemas, tool_rounds


class DocumentedRound(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(__file__).resolve().parents[1] / "docs/hermes-tools/README.md"
        blocks = re.findall(r"^```json\s*\n(.*?)\n```\s*$",
                            source.read_text(encoding="utf-8"), flags=re.M | re.S)
        examples = [json.loads(block) for block in blocks]
        cls.message, = [v for v in examples if v.get("role") == "assistant"]
        cls.reply, = [v for v in examples if v.get("role") == "tool"]
        cls.catalog = [{"type": "function", "function": {
            "name": "read_fixture",
            "parameters": {"type": "object",
                           "properties": {"path": {"type": "string"}},
                           "required": ["path"], "additionalProperties": False},
        }}]

    def test_published_pair_has_one_schema_checked_correlated_call(self):
        item, = tool_schemas.validate_message(self.message, self.catalog, enabled=True)
        wire = item.as_dict()
        self.assertEqual(self.reply["tool_call_id"], wire["id"])
        self.assertEqual(wire["function"]["name"], "read_fixture")
        self.assertEqual(json.loads(wire["function"]["arguments"]), {"path": "sample.txt"})
        self.assertEqual(self.reply["content"], "sample data")

    def test_published_call_still_needs_opt_in_and_port(self):
        with self.assertRaises(tool_schemas.ToolRefused):
            tool_schemas.validate_message(self.message, self.catalog)
        rounds = tool_rounds.ToolRounds("doc_session", "doc_request")
        with self.assertRaises(tool_rounds.RoundRefused):
            rounds.step(self.message)
        self.assertEqual((rounds.rounds, rounds.state, rounds.history), (0, "NEEDS_INPUT", []))
        self.assertIsNone(rounds.pending)
        with self.assertRaises(tool_rounds.RoundRefused):
            tool_rounds.ToolRounds("doc_session", "doc_request", enabled=True)

    def test_documented_example_as_prose_is_a_final_text_turn(self):
        prose = {"role": "assistant", "content": json.dumps(self.message)}
        self.assertEqual(tool_schemas.validate_message(prose, self.catalog), ())
        rounds = tool_rounds.ToolRounds("doc_session", "doc_request")
        self.assertEqual(rounds.step(prose), [prose])
        self.assertEqual((rounds.rounds, rounds.state), (0, "FINISHED"))

    def test_documented_call_is_not_new_if_its_id_is_already_recorded(self):
        with self.assertRaises(tool_schemas.ToolReplay):
            tool_schemas.validate_message(self.message, self.catalog, enabled=True,
                                  seen_ids=(self.reply["tool_call_id"],))


if __name__ == "__main__":
    unittest.main()
