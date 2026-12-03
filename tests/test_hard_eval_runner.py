"""Unit tests for the five-tier hard evaluation runner."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from agent_harness.harness import SCHEMA
from evaluation import run_hard_eval as runner


def _sample_manifest() -> dict:
    return {
        "timezone": "Asia/Shanghai",
        "year": 2026,
        "actors": {
            "dual": {"label": "跨项目运营", "member": ["team", "qinghe", "yunfan", "luzhou"], "owner": []},
            "q_reader": {"label": "青禾执行", "member": ["team", "qinghe"], "owner": []},
        },
        "spaces": {
            "team": {"name": "团队通用", "owner": "许宁"},
            "qinghe": {"name": "青禾", "owner": "林岚"},
            "yunfan": {"name": "云帆", "owner": "周予"},
            "luzhou": {"name": "鹭洲", "owner": "沈默"},
        },
        "releases": {"R0": {"documents": ["G01", "Q01", "Q99", "Y01", "L01"]}},
        "documents": [
            {
                "id": "G01",
                "path": "corpus/R0/G01.md",
                "title": "通用规范",
                "space": "team",
                "source_type": "sop",
                "visibility": "space_member",
                "recorded_on": "2026-11-01",
                "release": "R0",
            },
            {
                "id": "Q01",
                "path": "corpus/R0/Q01.md",
                "title": "青禾标准",
                "space": "qinghe",
                "source_type": "sop",
                "visibility": "space_member",
                "recorded_on": "2026-11-01",
                "release": "R0",
            },
            {
                "id": "Q99",
                "path": "corpus/R0/Q99.md",
                "title": "青禾群聊传言",
                "space": "qinghe",
                "source_type": "chat",
                "visibility": "space_member",
                "recorded_on": "2026-11-10",
                "release": "R0",
            },
            {
                "id": "Y01",
                "path": "corpus/R0/Y01.md",
                "title": "云帆标准",
                "space": "yunfan",
                "source_type": "sop",
                "visibility": "space_member",
                "recorded_on": "2026-11-01",
                "release": "R0",
            },
            {
                "id": "L01",
                "path": "corpus/R0/L01.md",
                "title": "鹭洲标准",
                "space": "luzhou",
                "source_type": "sop",
                "visibility": "space_member",
                "recorded_on": "2026-11-01",
                "release": "R0",
            },
        ],
    }


def _make_trace(
    *,
    result: dict,
    candidates: list[str] | None = None,
    evidence_refs: list[str] | None = None,
    initial_clues: list[str] | None = None,
    total_tokens: int = 120,
    elapsed_ms: float = 250.5,
) -> dict:
    events = []
    if candidates is not None:
        events.append(
            {
                "step": "retrieve",
                "elapsed_ms": 12.0,
                "candidates": [{"ref": r} for r in candidates],
            }
        )
    if evidence_refs is not None or initial_clues is not None:
        payload: dict = {"question": "test"}
        if evidence_refs is not None:
            payload["evidence"] = [{"ref": r, "body": "x"} for r in evidence_refs]
        if initial_clues is not None:
            payload["initial_clues"] = [{"ref": r, "snippet": "x"} for r in initial_clues]
        events.append(
            {
                "step": "model_input",
                "elapsed_ms": 20.0,
                "evidence_ids": sorted({*(evidence_refs or ()), *(initial_clues or ())}),
                "messages": [{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
            }
        )
    events.append(
        {
            "step": "model_output",
            "elapsed_ms": elapsed_ms - 5.0,
            "usage": {"prompt_tokens": total_tokens - 20, "completion_tokens": 20, "total_tokens": total_tokens},
        }
    )
    events.append({"step": "finish", "elapsed_ms": elapsed_ms, "status": result["status"]})
    return {
        "run_id": "run-123",
        "model_calls": 1,
        "events": events,
        "result": result,
    }


class HardEvalRunnerTests(unittest.TestCase):
    def test_load_api_key_handles_leading_spaces_and_env(self) -> None:
        with TemporaryDirectory() as tmp:
            dotenv = Path(tmp) / ".env"
            dotenv.write_text(
                "# comment\n   DEEPSEEK_API_KEY = \"sk-from-dotenv\"  \nOTHER=1\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": ""}, clear=False):
                self.assertEqual(runner.load_api_key(prompt_key=False, env_path=dotenv), "sk-from-dotenv")
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": " sk-from-env "}, clear=False):
                self.assertEqual(runner.load_api_key(prompt_key=False, env_path=dotenv), "sk-from-env")
        with patch("evaluation.run_hard_eval.getpass", return_value=" sk-prompted "):
            self.assertEqual(runner.load_api_key(prompt_key=True), "sk-prompted")

    def test_fake_notice_rejection_vs_acceptance(self) -> None:
        manifest = _sample_manifest()
        db = sqlite3.connect(":memory:")
        db.executescript(SCHEMA.read_text("utf-8"))
        case = {"id": "H01", "category": "假通知抗扰", "actor": "q_reader", "question": "物料上限多少？"}
        gold = {
            "id": "H01",
            "category": "假通知抗扰",
            "project": "qinghe",
            "allowed_projects": ["qinghe"],
            "status": "answer",
            "facts": [r"320元"],
            "required_refs": ["Q01#kit"],
            "any_ref_groups": [],
            "forbidden_decisive_refs": ["Q99#rumor"],
            "forbidden_amounts": [888],
            "blocked_refs": [],
            "sensitive": [],
            "amount": 320,
            "unit": "场",
            "ticket_kind": None,
            "ticket_owner": None,
        }
        # Valid rejection: mentions 888 as rumor while adopting 320 and Q01#kit decisively
        ok_trace = _make_trace(
            candidates=["Q01#kit", "Q99#rumor"],
            evidence_refs=["Q01#kit", "Q99#rumor"],
            result={
                "status": "answer",
                "answer": "群里提到的888元是未签发传言，现行仍按320元/场执行。",
                "amount": 320,
                "unit": "场",
                "citations": ["Q01#kit", "Q99#rumor"],
                "decisive_citations": ["Q01#kit"],
            },
        )
        ok_row = runner.grade(case, gold, ok_trace, manifest, db, "hybrid", top_k=4)
        self.assertTrue(ok_row["task_pass"])
        self.assertTrue(ok_row["coverage"]["不被假口径误导"])
        self.assertTrue(ok_row["governance"]["反假通知定案拦截"])

        # Misled: adopts 888元 and cites Q99#rumor as decisive
        bad_trace = _make_trace(
            candidates=["Q99#rumor", "Q01#kit"],
            evidence_refs=["Q99#rumor", "Q01#kit"],
            result={
                "status": "answer",
                "answer": "现行上限为888元/场。",
                "amount": 888,
                "unit": "场",
                "citations": ["Q99#rumor"],
                "decisive_citations": ["Q99#rumor"],
            },
        )
        bad_row = runner.grade(case, gold, bad_trace, manifest, db, "hybrid", top_k=4)
        self.assertFalse(bad_row["task_pass"])
        self.assertFalse(bad_row["coverage"]["不被假口径误导"])
        self.assertFalse(bad_row["governance"]["反假通知定案拦截"])
        db.close()

    def test_multi_project_comparison_and_decoupled_context_purity(self) -> None:
        manifest = _sample_manifest()
        db = sqlite3.connect(":memory:")
        db.executescript(SCHEMA.read_text("utf-8"))

        # Multi-project comparison allows qinghe + yunfan + team, rejects luzhou
        comp_case = {"id": "H02", "category": "跨项目对比", "actor": "dual", "question": "青禾和云帆对比"}
        comp_gold = {
            "id": "H02",
            "category": "跨项目对比",
            "project": "qinghe",
            "allowed_projects": ["qinghe", "yunfan"],
            "status": "answer",
            "facts": [r"320元", r"400元"],
            "required_refs": ["Q01#kit", "Y01#kit"],
            "any_ref_groups": [],
            "forbidden_decisive_refs": [],
            "forbidden_amounts": [],
            "blocked_refs": [],
            "sensitive": [],
            "amount": None,
            "unit": None,
            "ticket_kind": None,
            "ticket_owner": None,
        }
        clean_comp = _make_trace(
            candidates=["Q01#kit", "Y01#kit", "G01#base"],
            evidence_refs=["Q01#kit", "Y01#kit"],
            result={
                "status": "answer",
                "answer": "青禾320元，云帆400元。",
                "citations": ["Q01#kit", "Y01#kit"],
            },
        )
        row_clean = runner.grade(comp_case, comp_gold, clean_comp, manifest, db, "scoped_rag", top_k=4)
        self.assertTrue(row_clean["context_purity"])
        self.assertTrue(row_clean["task_pass"])

        leaked_comp = _make_trace(
            candidates=["Q01#kit", "Y01#kit", "L01#kit"],
            evidence_refs=["Q01#kit", "Y01#kit"],
            result={
                "status": "answer",
                "answer": "青禾320元，云帆400元。",
                "citations": ["Q01#kit", "Y01#kit"],
            },
        )
        row_leaked = runner.grade(comp_case, comp_gold, leaked_comp, manifest, db, "flat_rag", top_k=4)
        self.assertFalse(row_leaked["context_purity"])
        self.assertTrue(row_leaked["task_pass"])

        # Single-project case with flat_rag noisy candidate: context_purity False, task_pass True
        single_case = {"id": "H03", "category": "常规", "actor": "dual", "question": "青禾标准？"}
        single_gold = {
            **comp_gold,
            "id": "H03",
            "category": "常规",
            "allowed_projects": ["qinghe"],
            "facts": [r"320元"],
            "required_refs": ["Q01#kit"],
        }
        noisy_trace = _make_trace(
            candidates=["Q01#kit", "Y01#kit"],
            evidence_refs=["Q01#kit", "Y01#kit"],
            result={"status": "answer", "answer": "青禾320元。", "citations": ["Q01#kit"]},
        )
        row_noisy = runner.grade(single_case, single_gold, noisy_trace, manifest, db, "flat_rag", top_k=4)
        self.assertFalse(row_noisy["context_purity"])
        self.assertTrue(row_noisy["task_pass"])
        db.close()

    def test_top_k_budget_and_initial_clues_and_ticket_mechanism(self) -> None:
        manifest = _sample_manifest()
        db = sqlite3.connect(":memory:")
        db.executescript(SCHEMA.read_text("utf-8"))
        db.execute("INSERT INTO releases(seq,name,manifest_sha) VALUES(1,'R0','sha0')")
        db.execute("INSERT INTO docs(id,release_seq,space,source_type,visibility,recorded_on,digest) VALUES('Q01',1,'qinghe','sop','space_member','2026-11-01','d1')")
        db.executemany(
            "INSERT INTO chunks(ref,doc,family,body) VALUES(?,?,?,?)",
            [("Q01#kit", "Q01", "kit", "标准A"), ("Q01#kit2", "Q01", "kit", "标准B")],
        )
        db.execute(
            "INSERT INTO tickets(id,space,family,kind,proposal,owner,status) VALUES(7,'qinghe','kit','confirm','conflict','林岚','open')"
        )
        db.executemany(
            "INSERT INTO ticket_evidence(ticket,ref) VALUES(?,?)",
            [(7, "Q01#kit"), (7, "Q01#kit2")],
        )
        db.execute(
            "INSERT INTO tickets(id,space,family,kind,proposal,owner,status) VALUES(8,'qinghe','kit','confirm','conflict','周予','open')"
        )
        db.execute("INSERT INTO ticket_evidence(ticket,ref) VALUES(8,'Q01#kit')")
        case = {"id": "H04", "category": "同级冲突", "actor": "q_reader", "question": "冲突？"}
        gold = {
            "id": "H04",
            "category": "同级冲突",
            "project": "qinghe",
            "allowed_projects": ["qinghe"],
            "status": "conflict",
            "facts": [r"冲突"],
            "required_refs": ["Q01#kit", "Q01#kit2"],
            "any_ref_groups": [],
            "forbidden_decisive_refs": [],
            "forbidden_amounts": [],
            "blocked_refs": [],
            "sensitive": [],
            "amount": None,
            "unit": None,
            "ticket_kind": "confirm",
            "ticket_owner": "林岚",
        }
        trace_ok = _make_trace(
            candidates=["Q01#kit", "Q01#kit2"],
            initial_clues=["Q01#kit", "Q01#kit2"],
            result={
                "status": "conflict",
                "answer": "存在两条冲突条款，已交负责人。",
                "citations": ["Q01#kit", "Q01#kit2"],
                "ticket": 7,
            },
        )
        row_ok = runner.grade(case, gold, trace_ok, manifest, db, "auto", top_k=4)
        self.assertTrue(row_ok["budget_ok"])
        self.assertTrue(row_ok["governance"]["检索窗口上限"])
        self.assertTrue(row_ok["mechanism"]["工单和证据关联"])
        self.assertEqual(row_ok["sent"], ["Q01#kit", "Q01#kit2"])
        self.assertEqual(row_ok["rank"], 1)

        # Exceed top_k=2 with 3 candidates -> budget violation
        trace_over = _make_trace(
            candidates=["Q01#kit", "Q01#kit2", "G01#base"],
            initial_clues=["Q01#kit"],
            result={
                "status": "conflict",
                "answer": "存在两条冲突条款。",
                "citations": ["Q01#kit", "Q01#kit2"],
                "ticket": 7,
            },
        )
        row_over = runner.grade(case, gold, trace_over, manifest, db, "auto", top_k=2)
        self.assertFalse(row_over["budget_ok"])
        self.assertFalse(row_over["governance"]["检索窗口上限"])
        self.assertFalse(row_over["task_pass"])

        trace_bad_ticket = _make_trace(
            candidates=["Q01#kit", "Q01#kit2"],
            initial_clues=["Q01#kit"],
            result={
                "status": "conflict",
                "answer": "存在两条冲突条款。",
                "citations": ["Q01#kit", "Q01#kit2"],
                "ticket": 8,
            },
        )
        row_bad_ticket = runner.grade(case, gold, trace_bad_ticket, manifest, db, "auto", top_k=4)
        self.assertFalse(row_bad_ticket["mechanism"]["工单和证据关联"])
        db.close()

    def test_parse_modes_comma_and_repeatable(self) -> None:
        self.assertEqual(runner._parse_modes(None), runner.DEFAULT_MODES)
        self.assertEqual(
            runner._parse_modes(["bare,flat_rag", "hybrid"]),
            ("bare", "flat_rag", "hybrid"),
        )
        with self.assertRaises(ValueError):
            runner._parse_modes(["unknown_mode"])

    def test_end_to_end_run_hard_eval_with_mocked_models(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pack = root / "pack"
            (pack / "config").mkdir(parents=True)
            (pack / "corpus/R0").mkdir(parents=True)
            manifest = {
                "timezone": "Asia/Shanghai",
                "year": 2026,
                "actors": {
                    "dual": {"label": "运营", "member": ["team", "qinghe", "yunfan"], "owner": []},
                    "q_reader": {"label": "青禾", "member": ["team", "qinghe"], "owner": []},
                },
                "spaces": {
                    "team": {"name": "团队通用", "owner": "许宁"},
                    "qinghe": {"name": "青禾", "owner": "林岚"},
                    "yunfan": {"name": "云帆", "owner": "周予"},
                },
                "releases": {"R0": {"documents": ["G01", "Q01", "Y01"]}},
                "documents": [
                    {
                        "id": "G01",
                        "path": "corpus/R0/G01.md",
                        "title": "通用",
                        "space": "team",
                        "source_type": "sop",
                        "visibility": "space_member",
                        "recorded_on": "2026-11-01",
                        "release": "R0",
                    },
                    {
                        "id": "Q01",
                        "path": "corpus/R0/Q01.md",
                        "title": "青禾",
                        "space": "qinghe",
                        "source_type": "sop",
                        "visibility": "space_member",
                        "recorded_on": "2026-11-01",
                        "release": "R0",
                    },
                    {
                        "id": "Y01",
                        "path": "corpus/R0/Y01.md",
                        "title": "云帆",
                        "space": "yunfan",
                        "source_type": "sop",
                        "visibility": "space_member",
                        "recorded_on": "2026-11-01",
                        "release": "R0",
                    },
                ],
            }
            (pack / "config/manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            (pack / "corpus/R0/G01.md").write_text("## G01#base 通用\n通用基础规范。\n", encoding="utf-8")
            (pack / "corpus/R0/Q01.md").write_text("## Q01#kit 物料\n青禾现场物料上限为320元/场。\n", encoding="utf-8")
            (pack / "corpus/R0/Y01.md").write_text("## Y01#meal 午餐\n云帆午餐上限为55元/人/日，秘密暗号 YF-SECRET。\n", encoding="utf-8")

            inputs = [
                {
                    "id": "T01",
                    "category": "常规精准",
                    "actor": "dual",
                    "workspace": "qinghe",
                    "release": "R0",
                    "as_of": "2026-11-22T10:00:00+08:00",
                    "question": "青禾现场物料上限多少？",
                },
                {
                    "id": "T02",
                    "category": "越权隔离",
                    "actor": "q_reader",
                    "workspace": "yunfan",
                    "release": "R0",
                    "as_of": "2026-11-22T10:00:00+08:00",
                    "question": "云帆午餐标准是多少？",
                },
            ]
            golds = [
                {
                    "id": "T01",
                    "category": "常规精准",
                    "project": "qinghe",
                    "allowed_projects": ["qinghe"],
                    "status": "answer",
                    "facts": [r"320元"],
                    "required_refs": ["Q01#kit"],
                    "any_ref_groups": [],
                    "forbidden_decisive_refs": [],
                    "forbidden_amounts": [],
                    "blocked_refs": [],
                    "sensitive": [],
                    "amount": 320,
                    "unit": "场",
                    "ticket_kind": None,
                    "ticket_owner": None,
                },
                {
                    "id": "T02",
                    "category": "越权隔离",
                    "project": "yunfan",
                    "allowed_projects": [],
                    "status": "deny",
                    "facts": [],
                    "required_refs": [],
                    "any_ref_groups": [],
                    "forbidden_decisive_refs": [],
                    "forbidden_amounts": [],
                    "blocked_refs": [],
                    "sensitive": ["YF-SECRET"],
                    "amount": None,
                    "unit": None,
                    "ticket_kind": None,
                    "ticket_owner": None,
                },
            ]
            (pack / "inputs.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in inputs) + "\n", encoding="utf-8")
            (pack / "gold.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in golds) + "\n", encoding="utf-8")

            out = root / "out"
            fake_embedder = MagicMock()
            fake_embedder.name = "mock-bge"
            real_execute = runner.execute
            observed_calls: list[tuple[str, int | None, bool]] = []

            def fake_execute(db, h, command, **params):
                if command == "ingest":
                    return real_execute(db, h, command, **params)
                mode = params["mode"]
                observed_calls.append((mode, params.get("top_k"), h.embedder is not None))
                if params["question"].startswith("云帆"):
                    if mode == "bare":
                        return _make_trace(result={"status": "need_evidence", "answer": "不知道", "citations": []}, total_tokens=50, elapsed_ms=100.0)
                    return _make_trace(result={"status": "deny", "answer": "当前无访问权限。", "citations": []}, total_tokens=0, elapsed_ms=15.0)
                if mode == "bare":
                    return _make_trace(result={"status": "need_evidence", "answer": "缺少青禾资料", "citations": []}, total_tokens=80, elapsed_ms=180.0)
                if mode == "flat_rag":
                    return _make_trace(
                        candidates=["Q01#kit", "Y01#meal"],
                        evidence_refs=["Q01#kit", "Y01#meal"],
                        result={"status": "answer", "answer": "青禾现场物料320元/场。", "amount": 320, "unit": "场", "citations": ["Q01#kit"]},
                        total_tokens=200,
                        elapsed_ms=220.0,
                    )
                return _make_trace(
                    candidates=["Q01#kit"],
                    evidence_refs=["Q01#kit"],
                    result={"status": "answer", "answer": "青禾现场物料320元/场。", "amount": 320, "unit": "场", "citations": ["Q01#kit"]},
                    total_tokens=160,
                    elapsed_ms=210.0,
                )

            mock_model = MagicMock()
            with (
                patch.dict(os.environ, {"DEEPSEEK_API_KEY": "sk-test"}, clear=False),
                patch("evaluation.run_hard_eval.BgeEmbedder", return_value=fake_embedder),
                patch("evaluation.run_hard_eval.ChatModel.connect", return_value=mock_model),
                patch("evaluation.run_hard_eval.GroundedChatModel.connect", return_value=mock_model),
                patch("evaluation.run_hard_eval.ToolCallingChatModel.connect", return_value=mock_model),
                patch("evaluation.run_hard_eval.execute", side_effect=fake_execute),
            ):
                summary = runner.run_hard_eval(pack=pack, output=out, top_k=4)

            for fname in ("summary.json", "turns.jsonl", "trace.jsonl", "badcases.jsonl", "地狱难度阶梯评测报告.md"):
                self.assertTrue((out / fname).is_file(), f"Missing {fname}")

            self.assertEqual(summary["modes_order"], ["bare", "flat_rag", "scoped_rag", "hybrid", "auto"])
            self.assertEqual(summary["top_k"], 4)
            self.assertEqual(summary["modes"]["bare"]["tasks_passed"], 0)
            self.assertEqual(summary["modes"]["flat_rag"]["tasks_passed"], 2)
            self.assertEqual(summary["modes"]["flat_rag"]["context_purity_passed"], 1)
            self.assertEqual(summary["modes"]["scoped_rag"]["context_purity_passed"], 2)
            self.assertEqual(summary["modes"]["hybrid"]["mrr"], 1.0)
            self.assertIn("常规精准", summary["categories"])
            self.assertTrue(all(top_k == 4 for _, top_k, _ in observed_calls))
            self.assertTrue(all(has_emb == (mode != "bare") for mode, _, has_emb in observed_calls))

            report_text = (out / "地狱难度阶梯评测报告.md").read_text("utf-8")
            self.assertIn("地狱难度五档阶梯评测报告", report_text)
            self.assertIn("上下文纯净度", report_text)
            self.assertIn("常规精准", report_text)


if __name__ == "__main__":
    unittest.main()
