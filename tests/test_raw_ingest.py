"""Verify draft extraction retains source evidence and unknowns."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from agent_harness.raw_ingest import _candidate, _windows, stage_sources


class RawIngestTests(unittest.TestCase):
    projects = {"qinghe": "青禾", "yunfan": "云帆"}

    def test_source_quote_is_required(self):
        self.assertIsNone(
            _candidate(
                {"quote": "青禾每场上限999元。"},
                "青禾每场上限360元。",
                0,
                self.projects,
                "0" * 64,
            )
        )

    def test_mixed_project_and_relative_date_remain_unresolved(self):
        quote = "孟齐：青禾与云帆拟明天执行统一口径，尚未确认。"
        source = "备注\n" + quote
        candidate = _candidate(
            dict(quote=quote, project="qinghe", speaker="孟齐", effective_text="明天"),
            source,
            10,
            self.projects,
            "0" * 64,
        )
        self.assertEqual(candidate["start"], 10 + source.index(quote))
        self.assertEqual(candidate["signal"], "pending_confirmation")
        self.assertEqual(candidate["speaker"], "孟齐")
        self.assertIsNone(candidate["project"])
        self.assertIsNone(candidate["effective_candidate"])
        self.assertEqual(candidate["review_status"], "needs_review")

    def test_signed_window_and_partial_status(self):
        quote = "林岚已签发青禾规则，自2026年11月29日 09:30开始执行。"
        text = "前文。" * 760 + "\n" + quote
        self.assertEqual(list(_windows(text))[-1][1][-len(quote) :], quote)
        projects = self.projects

        class Model:
            def extract(self, window, _):
                if quote not in window:
                    return None, {"error": "provider_error"}
                return {
                    "kind": "product_doc",
                    "claims": [
                        {
                            "quote": quote,
                            "project": "qinghe",
                            "speaker": "林岚",
                            "effective_text": "2026年11月29日 09:30",
                        }
                    ],
                }, {}

        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "原文.txt"
            source.write_bytes(text.encode("utf-8"))
            output = root / "review"
            rows = stage_sources([source], output, projects, Model())
            data = json.loads((output / rows[0]["artifact"]).read_text("utf-8"))
            self.assertEqual(data["extraction_status"], "partial")
            self.assertEqual(len(data["claims"]), 1)
            item = data["claims"][0]
            self.assertEqual(item["speaker"], "林岚")
            self.assertEqual(item["date_role"], "signed_candidate")
            self.assertEqual(item["effective_candidate"], "2026-11-29T09:30+08:00")
            self.assertEqual(text[item["start"] : item["end"]], item["quote"])
