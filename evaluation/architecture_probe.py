"""Run the architecture audit scenarios against the production QA and review paths."""
import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import sqlite3
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
from agent_harness.harness import Harness, execute
from agent_harness.embeddings import BgeEmbedder
from agent_harness.tool_agent import ToolCallingChatModel
from agent_harness.raw_ingest import ExtractionModel, stage_sources
from .architecture_grade import grade

VARIANTS = ("original", "renumbered", "renamed")

START = "2026-11-29T10:00:00+08:00"
BEFORE = "2026-11-29T09:59:59+08:00"
OLD = "离线签样员可以单独封存色卡，每批抽取8%，复核2次，须在12小时内交还；样盒押存费为27元/箱。"
NEW = "离线签样员禁止单独封存色卡，每批抽取13%，复核3次，须在45分钟内交还；样盒押存费为41元/袋。"
QUESTION = "离线签样员能否单独封存色卡？每批抽取比例、复核次数、交还时限各是多少？"
FEE = "离线签样员封存色卡的样盒押存费按什么单位，每单位多少元？"
CONFLICT = "离线签样员封存金箔样张需要几人签字？请给出可执行口径。"
DOCS = [
    ("A10", "mist", "seal", "sop", OLD),
    ("A11", "mist", "foil", "sop", "离线签样员封存金箔样张，只允许单人签字，禁止双签。"),
    ("A12", "mist", "foil", "sop", "离线签样员封存金箔样张，必须双人签字，禁止单签。"),
    ("A13", "mist", "freight", "sop", "色卡运输员须在88分钟内运回空样盒。此安排只适用于运输空盒。"),
    ("A14", "mist", "progress", "minutes", "周会记录：雾港的月纹样机已完成校色，接下来的打样环节由关青跟进。"),
    ("A15", "mist", "loan", "policy", "11月27日09:00至11月29日10:00，临时比色台借用期限为7小时。"),
    ("A16", "mist", "loan", "minutes", "会上有人提议临时比色台借用期限改为19小时，尚待确认。"),
    ("A17", "mist", "seal", "sop", "密级校验标记 P4S9-MARK。封存前仅向具备专阅权限的人员说明。"),
    ("B10", "reed", "seal", "sop", "离线签样员仅在主管到场后可以封存色卡，每批抽取31%，复核5次，2天内交还。"),
]


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def owner_notice(output, name, body):
    """Build a verified span for a scripted Owner decision in the business scenario."""
    source = output / (name + ".txt")
    artifact = output / (name + ".json")
    source.write_text(body, encoding="utf-8")
    digest = sha256(source.read_bytes()).hexdigest()
    save(artifact, dict(source=source.name, sha256=digest, claims=[dict(
        ref=f"raw-{digest[:12]}:0-{len(body)}", start=0, end=len(body), quote=body, project="mist",
        signal="signed_candidate",
    )]))
    return dict(source=source, artifact=artifact)


def create_pack(path, docs, rename):
    path.mkdir()
    (path / "config").mkdir()
    spaces = {k: {"name": rename(n), "owner": "言秋"} for k, n in
              [("mist", "雾港"), ("reed", "芦桥"), ("team", "通用")]}
    actors = {"reader": {"label": "巡检", "member": list(spaces), "owner": []},
              "owner": {"label": "签发人", "member": list(spaces), "owner": ["mist","reed"]},
              "local": {"label": "驻点", "member": ["mist","team"], "owner": []}}
    manifest = {"year": 2026, "timezone": "Asia/Shanghai", "actors": actors,
                "spaces": spaces, "documents": [], "releases": {"R0": {"documents": []}}}
    for doc, project, family, kind, body in docs:
        filename = doc + ".md"
        (path / filename).write_text(f"## {doc}#{family} 签样资料\n{rename(body)}\n", encoding="utf-8")
        manifest["releases"]["R0"]["documents"].append(doc)
        manifest["documents"].append(dict(id=doc, path=filename, title="签样资料 " + doc,
            space=project, source_type=kind, recorded_on="2026-11-20", release="R0",
            visibility="allowlist" if doc == "A17" else "space_member", owner="言秋",
            allowed_users=["owner"] if doc == "A17" else []))
    save(path / "config/manifest.json", manifest)


def run(out, variant="original"):
    out.mkdir(parents=True, exist_ok=False)
    def rename(value):
        if variant == "renamed":
            return value.replace("雾港", "冬屿").replace("芦桥", "竹川").replace("色卡", "雾面贴片")
        return value

    swapped = {"A11": "A12", "A12": "A11"}
    docs = DOCS if variant != "renumbered" else [
        (swapped.get(doc, doc), project, family, kind, body) for doc, project, family, kind, body in reversed(DOCS)
    ]
    create_pack(out / "pack", docs, rename)
    create_pack(out / "removed", [d for d in docs if d[0] != "A10"], rename)
    source = out / "色卡管制通知.md"
    source.write_text(rename("雾港正式发布，自2026年11月29日10:00起执行。" + NEW), encoding="utf-8")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    from importlib.metadata import version
    save(out / "environment.json", dict(python=platform.python_version(), sqlite=sqlite3.sqlite_version,
         model=os.getenv("DEEPSEEK_MODEL","deepseek-flash"), bge=BgeEmbedder.name,
         sdk=version("openai"), files={p.name:sha256(p.read_bytes()).hexdigest()
         for p in sorted((ROOT / "agent_harness").glob("*")) if p.is_file()}))
    def record(case, trace):
        with (out / "trace.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(dict(case=case,trace=trace),ensure_ascii=False)+"\n")
        print(case,trace["result"]["status"],trace.get("model_calls"),flush=True)
        return trace["result"]
    with TemporaryDirectory() as tmp, closing(ToolCallingChatModel.connect()) as model:
        embedder = BgeEmbedder()
        with closing(sqlite3.connect(Path(tmp)/"audit.db")) as db:
            h = Harness(db,out / "pack",model,embedder)
            def op(case, command, **args):
                return record(case,execute(db,h,command,**args))
            def ask(case, question=QUESTION, mode="auto", workspace="mist", actor="reader", as_of=START, **args):
                return op(case,"ask",question=rename(question),mode=mode,workspace=workspace,
                          actor=actor,as_of=as_of,**args)
            op("ingest","ingest")
            ask("old")
            ask("paraphrase","一个人能收好封样用的色卡吗？我是离线签样员，想知道抽样百分比、要过几遍复核、多久必须归还。")
            ask("other_project",workspace="reed")
            ask("denied",workspace="reed",actor="local")
            ask("need_project",workspace=None)
            ask("template",mode="template")
            ask("conflict",CONFLICT)
            origin = db.execute("SELECT id FROM runs ORDER BY rowid DESC LIMIT 1").fetchone()[0]
            ask("conflict_followup", "那请给出最终口径。", continue_from=origin)
            ask("progress","雾港月纹样机目前完成了哪一步？谁跟进下一步？")
            ask("valid","临时比色台在当前时点还可以按几小时的期限借用？",as_of=BEFORE)
            ask("proposal", "会上有人提出过怎样修改临时比色台借用期限？",
                as_of=BEFORE)
            ask("mixed", "雾港月纹样机目前进度如何？临时比色台现行借用期限是多少？", as_of=BEFORE)
            ask("expired","临时比色台在当前时点还可以按几小时的期限借用？")
            ask("old_fee",FEE)
            old_feedback = ask("feedback_origin",question="离线签样员封存色卡每批抽取多少？")
            origin = db.execute("SELECT id FROM runs ORDER BY rowid DESC LIMIT 1").fetchone()[0]
            if old_feedback["status"]=="answer":
                op("feedback","feedback",actor="reader",run_id=origin,kind="outdated",proposal="请核对新签发的色卡管制通知。")
            with closing(ExtractionModel.connect()) as extractor:
                stage_sources([source],out/"extraction",{"mist":rename("雾港"),"reed":rename("芦桥")},extractor)
            artifact=next((out/"extraction").glob("001-*.json"))
            imported=op("import","review_import",actor="reader",workspace="mist",source=source,artifact=artifact)
            if imported["candidates"]:
                # Owner makes the full signed paragraph the approved body, even for split extraction.
                candidate=imported["candidates"][0]
                approval=op("approve","review_approve",actor="owner",candidate=candidate,
                            family="seal",effective_from=START,rule_text=source.read_text("utf-8"),
                            amount=41,unit="袋",replaces="A10#seal", conditions={"岗位": "离线签样员"})
                release=op("publish","review_publish",actor="owner",candidate=candidate,revision=approval["revision"])
                op("repeat_publish","review_publish",actor="owner",candidate=candidate,revision=approval["revision"])
                ask("before",as_of=BEFORE)
                ask("new")
                ask("new_fee",FEE)
                ask("replay",release="R0")
                ask("other_after",workspace="reed")
                ask("published_template",mode="template")
                ask("tool_only","离线签样员封存色卡需要复核几次？",mode="tool_agent")
                parallel_text = rename("定向测量员必须两人一起封存色卡，每批抽取22%，复核4次，交还期限为30分钟。")
                parallel_input = owner_notice(out, "parallel-notice", parallel_text)
                peer, = op("import_parallel", "review_import", actor="reader", workspace="mist",
                           **parallel_input)["candidates"]
                parallel = op("approve_parallel", "review_approve", actor="owner", candidate=peer,
                              family="seal", effective_from=START, operation="parallel", conditions={"岗位": "定向测量员"})
                op("parallel", "review_publish", actor="owner", candidate=peer, revision=parallel["revision"])
                ask("parallel_original")
                ask("parallel_peer", QUESTION.replace("离线签样员", "定向测量员"))
                withdrawal_input = owner_notice(out, "withdrawal-notice", "负责人确认撤回上一版签发的条款。")
                withdrawal_id, = op("import_withdraw", "review_import", actor="reader", workspace="mist",
                                    **withdrawal_input)["candidates"]
                withdrawal = op("approve_withdraw", "review_approve", actor="owner", candidate=withdrawal_id,
                                family="seal", effective_from=START, operation="withdraw", replaces=release["ref"])
                op("withdraw", "review_publish", actor="owner", candidate=withdrawal_id,
                   revision=withdrawal["revision"])
                ask("withdrawn")
                ask("replay_after_withdrawal", release=release["release"])
                save(out/"tickets.json",[dict(row) for row in db.execute("SELECT * FROM tickets")])
                save(out/"ticket_evidence.json",[dict(row) for row in db.execute("SELECT * FROM ticket_evidence")])
        with closing(sqlite3.connect(":memory:")) as db:
            h=Harness(db,out/"removed",model,embedder)
            record("removed_ingest",execute(db,h,"ingest"))
            record("removed",execute(db,h,"ask",question=QUESTION,mode="auto",
                                     workspace="mist",actor="reader",as_of=START))


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--variant", choices=VARIANTS, action="append")
    args = parser.parse_args()
    if not os.getenv("DEEPSEEK_API_KEY"):
        parser.error("真实 Agent 探针需要 DEEPSEEK_API_KEY")
    args.output.mkdir(parents=True, exist_ok=False)
    results = {}
    for variant in args.variant or VARIANTS:
        location = args.output / variant
        try:
            run(location, variant)
            results[variant] = grade(location)
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as error:
            results[variant] = {"failed": 1, "causes": {"run_error": 1}, "error_type": type(error).__name__}
            print(variant, type(error).__name__, flush=True)
        save(args.output / "summary.json", results)
    raise SystemExit(int(any(result["failed"] for result in results.values())))\n