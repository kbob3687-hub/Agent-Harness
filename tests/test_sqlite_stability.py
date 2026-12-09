from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from agent_harness import web_api
from agent_harness.harness import Harness, execute


class DatabaseTests(unittest.TestCase):
    def test_project_comparison_uses_one_reader_snapshot(self):
        for mode, vector in (("scoped_rag", False), ("scoped_rag", True), ("hybrid", True)):
            with self.subTest(mode=mode, vector=vector), TemporaryDirectory() as tmp:
                path = Path(tmp) / "comparison.db"
                with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(path, timeout=0)) as writer:
                    model = Mock(structured_claims=True)
                    embedder = Mock(name="fixture") if vector else None
                    h = Harness(db, model=model, embedder=embedder)
                    execute(db, h, "ingest")
                    seq = h._release()["seq"]
                    projects = ["qinghe", "yunfan"]
                    bodies = ["核验甲项目交接单。", "核验乙项目交接单。"]
                    with db:
                        for idx, (space, body) in enumerate(zip(projects, bodies), 1):
                            doc = f"P{idx}00"
                            ref = f"{doc}#demo"
                            db.execute("INSERT INTO docs VALUES(?,?,?,'sop','allowlist','2026-11-01','hash')",
                                       (doc, seq, space))
                            chunk = db.execute("INSERT INTO chunks(ref,doc,family,body) VALUES(?,?,'demo',?)",
                                               (ref, doc, body))
                            db.execute("INSERT INTO search(rowid,tokens) VALUES(?, '核验')", (chunk.lastrowid,))
                            db.execute("INSERT INTO rule_windows VALUES(?,'2026-11-01',NULL,NULL)", (ref,))
                        db.execute("INSERT INTO readers VALUES('P100','dual')")

                    def score(query, texts):
                        self.assertFalse(db.in_transaction)
                        return [float(any(body in text for body in bodies)) for text in texts]

                    if vector:
                        embedder.name = "fixture"
                        embedder.scores.side_effect = score

                    received = []

                    def record(trace, context, evidence, *args):
                        self.assertFalse(db.in_transaction)
                        self.assertTrue(context["comparison_mode"])
                        received.append({(row["ref"], row["body"]) for row in evidence
                                         if row["ref"] in ("P100#demo", "P200#demo")})
                        return dict(status="need_evidence", answer="缺少依据", citations=[]), None

                    model.generate.side_effect = record
                    readable = h._readable
                    swapped = False

                    def swap_before_second_project(actor, release_seq, project=None, **kwargs):
                        nonlocal swapped
                        if project == projects[1] and not swapped:
                            with writer:
                                writer.execute("DELETE FROM readers WHERE doc='P100' AND actor='dual'")
                                writer.execute("INSERT INTO readers VALUES('P200','dual')")
                            swapped = True
                        return readable(actor, release_seq, project, **kwargs)

                    names = [h.m["spaces"][p]["name"] for p in projects]
                    query = dict(mode=mode, actor="dual", workspace=projects[0],
                                 question=f"对比{names[0]}和{names[1]}的核验要求", as_of="2026-11-22T10:00:00+08:00",
                                 top_k=100)
                    with patch.object(h, "_readable", side_effect=swap_before_second_project):
                        execute(db, h, "ask", **query)
                    self.assertTrue(swapped)
                    self.assertEqual(received, [{("P100#demo", bodies[0])}])
                    received.clear()
                    execute(db, h, "ask", **query)
                    self.assertEqual(received, [{("P200#demo", bodies[1])}])

    def test_schema_transaction_finishes_in_autocommit(self):
        with TemporaryDirectory() as tmp:
            for path in (":memory:", Path(tmp) / "schema.db"):
                with self.subTest(path=path), closing(sqlite3.connect(path, autocommit=True)) as db:
                    with patch.object(Harness, "_migrate_feishu_tables", side_effect=ValueError("migration failed")):
                        with self.assertRaisesRegex(ValueError, "migration failed"):
                            Harness(db)
                    self.assertFalse(db.in_transaction)
                    self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='releases'").fetchone())
                    Harness(db)
                    self.assertFalse(db.in_transaction)
                    self.assertIsNone(db.execute("SELECT seq FROM releases").fetchone())
                    if path != ":memory:":
                        with closing(sqlite3.connect(path, timeout=0)) as writer:
                            writer.execute("BEGIN IMMEDIATE")
                            self.assertIsNone(writer.execute("SELECT seq FROM releases").fetchone())

    def test_initialization_preserves_populated_temp_schema(self):
        with closing(sqlite3.connect(":memory:", autocommit=True)) as db:
            db.execute("PRAGMA temp_store=FILE")
            db.execute("CREATE TEMP TABLE caller_data(value)")
            db.execute("INSERT INTO caller_data VALUES(42)")
            Harness(db)
            self.assertEqual(db.execute("SELECT value FROM temp.caller_data").fetchone()[0], 42)
            self.assertEqual(db.execute("PRAGMA temp_store").fetchone()[0], 1)

    def test_independent_writer_commits_during_online_inference(self):
        for options in ({"isolation_level": None}, {"autocommit": True}, {}):
            with self.subTest(options=options), TemporaryDirectory() as tmp:
                path = Path(tmp) / "inference.db"
                with closing(sqlite3.connect(path, **options)) as db, closing(sqlite3.connect(path, timeout=0)) as writer:
                    model = Mock()
                    harness = Harness(db, model=model)
                    execute(db, harness, "ingest")

                    def generate(*args):
                        with writer:
                            writer.execute("INSERT INTO readers VALUES('Q01','concurrent_writer')")
                        return dict(status="need_evidence", answer="缺少依据", citations=[]), None

                    model.generate.side_effect = generate
                    result = execute(db, harness, "ask", mode="bare", actor="dual", workspace="qinghe",
                                     question="采购最高额度？", as_of="2026-11-22T10:00:00+08:00")
                    self.assertIsNotNone(writer.execute("SELECT 1 FROM runs WHERE id=?", (result["run_id"],)).fetchone())
                    self.assertIsNotNone(db.execute("SELECT 1 FROM readers WHERE actor='concurrent_writer'").fetchone())

    def test_baseline_rankings_share_candidates_across_concurrent_reader_grant(self):
        for mode in ("flat_rag", "scoped_rag"):
            with self.subTest(mode=mode), TemporaryDirectory() as tmp:
                path = Path(tmp) / "readers.db"
                with closing(sqlite3.connect(path)) as db, closing(sqlite3.connect(path, timeout=0)) as writer:
                    model = Mock()
                    embedder = Mock()
                    embedder.name = "test"
                    embedder.scores.side_effect = lambda query, bodies: [0.0] * len(bodies)
                    harness = Harness(db, model=model, embedder=embedder)
                    execute(db, harness, "ingest")
                    rank = harness._rank

                    def grant_then_rank(*args, **kwargs):
                        with writer:
                            writer.execute("INSERT INTO readers VALUES('Q07','dual')")
                        return rank(*args, **kwargs)

                    def answer(trace, context, evidence):
                        self.assertFalse(db.in_transaction)
                        refs = [row["ref"] for row in evidence]
                        return dict(status="answer", citations=refs, answer="见所引条款。"), None

                    model.generate.side_effect = answer
                    query = dict(mode=mode, actor="dual", workspace="qinghe", question="竹影七号",
                                 as_of="2026-11-22T10:00:00+08:00")
                    with patch.object(harness, "_rank", side_effect=grant_then_rank):
                        first = execute(db, harness, "ask", **query)
                    self.assertEqual(first["result"]["status"], "answer")
                    self.assertTrue(first["result"]["citations"])
                    self.assertNotIn("Q07#audit", first["result"]["citations"])
                    self.assertIsNotNone(writer.execute("SELECT 1 FROM runs WHERE id=?", (first["run_id"],)).fetchone())
                    second = execute(db, harness, "ask", **query)
                    self.assertIn("Q07#audit", second["result"]["citations"])

    def test_online_ask_keeps_caller_transaction_on_failure_and_success(self):
        with closing(sqlite3.connect(":memory:")) as db:
            model = Mock(structured_claims=False)
            h = Harness(db, model=model)
            execute(db, h, "ingest")
            query = dict(actor="dual", workspace="qinghe", question="青禾采购限额是多少？",
                         as_of="2026-11-22T10:00:00+08:00")
            for mode in ("bare", "scoped_bm25"):
                with self.subTest(mode=mode):
                    db.execute("INSERT INTO readers VALUES('Q01','caller')")
                    model.generate.side_effect = RuntimeError("inference failed")
                    with self.assertRaisesRegex(RuntimeError, "inference failed"):
                        execute(db, h, "ask", mode=mode, **query)
                    self.assertTrue(db.in_transaction)
                    self.assertIsNotNone(db.execute("SELECT 1 FROM readers WHERE actor='caller'").fetchone())
                    db.rollback()
                    self.assertIsNone(db.execute("SELECT 1 FROM readers WHERE actor='caller'").fetchone())

            db.execute("BEGIN")
            model.generate.side_effect = None
            model.generate.return_value = (dict(status="need_evidence", answer="缺少依据", citations=[]), None)
            run = execute(db, h, "ask", mode="bare", **query)
            db.rollback()
            self.assertIsNone(db.execute("SELECT 1 FROM runs WHERE id=?", (run["run_id"],)).fetchone())

    def test_foreign_keys_required_in_existing_transaction(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "initialized.db"
            with closing(sqlite3.connect(path)) as db:
                Harness(db)
            with closing(sqlite3.connect(path)) as db:
                db.execute("PRAGMA foreign_keys=OFF")
                db.execute("INSERT INTO releases VALUES(1,'pending','digest')")
                with self.assertRaisesRegex(sqlite3.OperationalError, "foreign_keys"):
                    Harness(db)
                self.assertTrue(db.in_transaction)
                db.rollback()
                self.assertIsNone(db.execute("SELECT 1 FROM releases").fetchone())
                Harness(db)
                db.execute("BEGIN")
                Harness(db)
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute("INSERT INTO readers VALUES('missing','actor')")

    def test_read_endpoints_during_write_do_no_ddl_or_dml(self):
        with TemporaryDirectory() as tmp, patch.object(web_api, "DB_PATH", Path(tmp) / "web.db"):
            web_api.get_meta(None)
            statements = []
            connect = sqlite3.connect

            def observed_connect(*args, **kwargs):
                db = connect(*args, **kwargs)
                db.set_trace_callback(statements.append)
                return db

            with closing(connect(web_api.DB_PATH)) as writer, patch.object(sqlite3, "connect", observed_connect):
                writer.execute("BEGIN IMMEDIATE")
                web_api.get_meta(None)
                web_api.get_knowledge("dual", workspace="qinghe")
                web_api.get_tickets()
                web_api.get_governance_health()
            for sql in statements:
                self.assertNotIn(sql.lstrip().split()[0].upper(),
                                 {"BEGIN", "CREATE", "INSERT", "UPDATE", "DELETE", "ALTER"}, sql)

    def test_wal_and_concurrent_requests_preserve_permissions_and_traces(self):
        with TemporaryDirectory() as tmp, patch.object(web_api, "DB_PATH", Path(tmp) / "asks.db"):
            def worker(i):
                # Exercise concurrent bootstrap as well as the steady-state connection path.
                with closing(web_api._ensure_db()) as db:
                    h = Harness(db)
                    for key, expected in [("journal_mode", "wal"), ("synchronous", 1),
                                          ("foreign_keys", 1), ("temp_store", 2), ("busy_timeout", 10000)]:
                        self.assertEqual(db.execute(f"PRAGMA {key}").fetchone()[0], expected)
                    actor = "q_reader" if i % 2 else "y_reader"
                    trace = execute(db, h, "ask", mode="template", actor=actor, workspace="qinghe",
                                    question="青禾普通场次的现场物料采购按现行规则每场上限多少？",
                                    as_of="2026-11-22T10:00:00+08:00")
                    result = trace["result"]
                    if i % 2:
                        self.assertEqual((result["status"], result["amount"]), ("answer", 300))
                    else:
                        self.assertEqual((result["status"], result["citations"]), ("deny", []))
                    return trace["run_id"]

            with ThreadPoolExecutor(max_workers=12) as pool:
                runs = set(pool.map(worker, range(48)))
            with closing(sqlite3.connect(web_api.DB_PATH)) as db:
                self.assertEqual(runs, {row[0] for row in db.execute("SELECT id FROM runs WHERE operation='ask'")})
                self.assertEqual(db.execute("SELECT count(*) FROM runs WHERE operation='ingest'").fetchone()[0], 1)

    def test_separate_database_paths_replaced_file_and_memory_databases(self):
        with TemporaryDirectory() as tmp:
            first, second = (Path(tmp) / name for name in ("a.db", "b.db"))
            with patch.object(web_api, "DB_PATH", first), closing(web_api._ensure_db()) as db:
                result = execute(db, Harness(db), "ask", actor="dual", workspace="qinghe", question="交通规则",
                                 mode="template", as_of="2026-11-22T10:00:00+08:00")
            for path in (second, first):
                if path == first:
                    path.unlink()
                with patch.object(web_api, "DB_PATH", path), closing(web_api._ensure_db()) as db:
                    self.assertIsNone(db.execute("SELECT id FROM runs WHERE id=?", (result["run_id"],)).fetchone())
                    self.assertEqual(web_api.get_meta(None)["releases"][0]["name"], "R0")
            with closing(sqlite3.connect(":memory:")) as one, closing(sqlite3.connect(":memory:")) as two:
                execute(one, Harness(one), "ingest")
                Harness(two)
                self.assertEqual(two.execute("PRAGMA journal_mode").fetchone()[0], "memory")
                self.assertIsNone(two.execute("SELECT seq FROM releases").fetchone())

    def test_batch_titles_keep_manifest_feishu_raw_and_rollback_priority(self):
        with closing(sqlite3.connect(":memory:")) as db:
            h = Harness(db)
            execute(db, h, "ingest")
            seq = h._release()["seq"]
            for doc in ("F1", "U1"):
                db.execute("INSERT INTO docs VALUES(?,?,'qinghe','sop','space_member','2026-11-01','hash')",
                           (doc, seq))
            db.execute("INSERT INTO feishu_documents VALUES('f','qinghe','current','url',2,'now')")
            db.execute("INSERT INTO feishu_source_versions VALUES('f','F1',1,'version title','url')")
            db.execute("INSERT INTO chunks(ref,doc,family,body) VALUES('U1#a','U1','f','body')")
            db.execute("""INSERT INTO raw_candidates(id,space,source,digest,start_offset,end_offset,quote,
                          extraction,imported_by,published_ref) VALUES(1,'qinghe','raw.txt','d',0,1,'q','{}','a','U1#a')""")
            statements = []
            db.set_trace_callback(statements.append)
            self.assertEqual(h.doc_titles(["Q01", "F1", "U1", "RB1", "F1", "missing"]), {
                "Q01": h.docs["Q01"]["title"], "F1": "version title", "U1": "raw.txt",
                "RB1": "回退恢复 · raw.txt", "missing": "missing",
            })
            self.assertEqual(len(statements), 1)

    def test_pack_metadata_cache_invalidation_and_instance_isolation(self):
        with TemporaryDirectory() as tmp, closing(sqlite3.connect(":memory:")) as db:
            pack = Path(tmp)
            config = pack / "config"
            config.mkdir()
            manifest = dict(documents=[], actors={}, spaces={}, releases={"R0": {"documents": []}})
            (config / "manifest.json").write_text(json.dumps(manifest))
            projects = config / "feishu_projects.json"
            projects.write_text('{"spaces":{"a":{"name":"A"}}}')
            with patch("agent_harness.harness.json.loads", wraps=json.loads) as loads:
                first = Harness(db, pack)
                first.m["spaces"].clear()
                self.assertIn("a", Harness(db, pack).m["spaces"])
                self.assertEqual(loads.call_count, 2)
                projects.write_text('{"spaces":{"b":{"name":"New project"}}}')
                self.assertEqual(set(Harness(db, pack).m["spaces"]), {"b"})
                self.assertEqual(loads.call_count, 4)
