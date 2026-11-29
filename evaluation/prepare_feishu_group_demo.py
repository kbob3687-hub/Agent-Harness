"""Build an isolated Feishu group index from verified, group-visible snapshots."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

from agent_harness.feishu import document_id
from agent_harness.harness import Harness, PACK, execute
from evaluation.verify_feishu_parallel import FIXTURE


def prepare(receipt, output):
    receipts = json.loads(receipt.read_text("utf-8"))
    base = json.loads((PACK / "config/manifest.json").read_text("utf-8"))
    media = json.loads((PACK / "config/source_media.json").read_text("utf-8"))
    base_sources = [doc for doc in base["documents"] if doc["id"] in ("Q01", "Y01")]
    sources = []
    for doc in base_sources + media:
        raw = (PACK / doc["path"]).read_text("utf-8")
        pieces = re.split(r"^## [A-Z]\d+#([a-z]+) ([^\n]+)\n", raw, flags=re.M)
        sources.append({
            **doc, "sections": [[family, heading, body.strip()]
                                for family, heading, body in zip(pieces[1::3], pieces[2::3], pieces[3::3],
                                                                 strict=True)],
        })
    for fixture in (FIXTURE, FIXTURE.with_name("feishu_parallel_pressure.json")):
        sources.extend(json.loads(fixture.read_text("utf-8"))["documents"])
    documents = []
    for doc in sources:
        if doc.get("visibility", "space_member") != "space_member":
            continue
        captured = receipts[doc["id"]]
        if not captured.get("content_verified") or captured["sections"] != doc["sections"]:
            raise ValueError(f"{doc['id']} 飞书段落与评测材料不一致")
        if not captured.get("group_view"):
            raise ValueError(f"{doc['id']} 尚未授权本群查看")
        document_id(captured["url"])
        relative = f"corpus/R0/{doc['id']}.md"
        text = [f"# {captured['title']}"]
        for family, heading, body in captured["sections"]:
            text.append(f"## {doc['id']}#{family} {heading}\n\n{body}")
        documents.append({
            "id": doc["id"], "title": captured["title"], "path": relative, "space": doc["space"],
            "owner": base["spaces"][doc["space"]]["owner"], "source_type": doc["source_type"],
            "recorded_on": doc.get("recorded_on", "2026-11-26"), "visibility": "space_member",
            "release": "R0", "feishu_url": captured["url"],
        })
        file = output / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("\n\n".join(text) + "\n", "utf-8")
    base["documents"] = documents
    base["releases"] = {"R0": {**base["releases"]["R0"], "documents": [doc["id"] for doc in documents]}}
    config = output / "config"
    config.mkdir(parents=True, exist_ok=True)
    (config / "manifest.json").write_text(json.dumps(base, ensure_ascii=False, indent=2), "utf-8")
    with closing(sqlite3.connect(output / "group.sqlite3")) as db:
        execute(db, Harness(db, pack=output), "ingest")
    print(f"Group index built with {len(documents)} verified sources.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    prepare(args.receipt, args.output)
