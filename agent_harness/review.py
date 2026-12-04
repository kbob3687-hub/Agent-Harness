"""Owner review and transactional publication of verified raw-source candidates."""

from datetime import datetime
import hashlib
import json
import re

from .evidence import validated_conditions
from .source_authority import SIGNED_SOURCES
from .raw_ingest import MAX_FILE_BYTES, PENDING
from .rule_text import FAMILY


def _is_owner(h, actor, project):
    return project in h.m["actors"].get(actor, {}).get("owner", [])


def _deny(h, trace):
    trace.log("authorize", decision="deny")
    return trace.finish(h.db, status="deny", answer="当前没有该项目操作权限。")


def import_artifact(h, trace, actor, workspace, source, artifact):
    if workspace not in h.m["actors"].get(actor, {}).get("member", []):
        return _deny(h, trace)
    with source.open("rb") as stream:
        raw = stream.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("原文件超过接入大小限制")
    text = raw.decode("utf-8-sig")
    digest = hashlib.sha256(raw).hexdigest()
    staged = json.loads(artifact.read_text("utf-8"))
    if (
        not isinstance(staged, dict)
        or staged.get("sha256") != digest
        or staged.get("source") != source.name
    ):
        raise ValueError("原文与抽取产物哈希或文件名不符")
    return _import_claims(h, trace, actor, workspace, source.name, text, digest, staged["claims"])


def _import_claims(h, trace, actor, workspace, source, text, digest, claims, feishu_change=None):
    ids = []
    for item in claims:
        start, end, quote = item.get("start"), item.get("end"), item.get("quote")
        if not (
            type(start) is int
            and type(end) is int
            and 0 <= start < end <= len(text)
            and text[start:end] == quote
            and item.get("ref") == f"raw-{digest[:12]}:{start}-{end}"
        ):
            raise ValueError("候选位置或摘录与原文不符")
        if item.get("project") not in (None, workspace):
            raise ValueError("候选项目与指定工作区不符，请核实材料归属")
        row = h.db.execute(
            """INSERT INTO raw_candidates(space,source,digest,start_offset,end_offset,quote,extraction,imported_by)
               VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(space,digest,start_offset,end_offset) DO NOTHING RETURNING id""",
            (
                workspace,
                source,
                digest,
                start,
                end,
                quote,
                json.dumps(item, ensure_ascii=False),
                actor,
            ),
        ).fetchone()
        if row is None:
            row = h.db.execute(
                "SELECT id FROM raw_candidates WHERE space=? AND digest=? AND start_offset=? AND end_offset=?",
                (workspace, digest, start, end),
            ).fetchone()
        candidate = row["id"]
        if feishu_change is not None:
            h.db.execute(
                """INSERT INTO feishu_review_sources(change_id,candidate) VALUES(?,?)
                   ON CONFLICT(change_id,candidate) DO NOTHING""",
                (feishu_change, candidate),
            )
        ids.append(candidate)
    trace.log("verified_import", candidate_ids=ids, source_sha256=digest)
    return trace.finish(h.db, status="imported", candidates=ids)


def list_candidates(h, trace, actor, workspace=None):
    spaces = h.m["actors"].get(actor, {}).get("member", [])
    if not spaces or (workspace and workspace not in spaces):
        return _deny(h, trace)
    selected = [workspace] if workspace else spaces
    marks = ",".join("?" for _ in selected)
    candidates = []
    for row in h.db.execute(
        f"SELECT * FROM raw_candidates WHERE space IN ({marks}) ORDER BY id", selected
    ):
        item = dict(row)
        for key in ("extraction", "approval"):
            if item[key] is not None:
                item[key] = json.loads(item[key])
        if item["extraction"].get("signal") == "user_feedback":
            if not _is_owner(h, actor, item["space"]):
                continue
            feedback = h.db.execute("SELECT regression FROM feishu_feedback WHERE candidate=?",
                                    (item["id"],)).fetchone()
            if feedback and feedback["regression"]:
                item["regression"] = json.loads(feedback["regression"])
        candidates.append(item)
    # The audit event stores ids and state, and the caller gets the reviewed content.
    trace.finish(
        h.db, status="listed", candidate_ids=[item["id"] for item in candidates]
    )
    trace.data["result"]["candidates"] = candidates
    return trace.data


def _owned_candidate(h, actor, candidate):
    row = h.db.execute(
        "SELECT * FROM raw_candidates WHERE id=?", (candidate,)
    ).fetchone()
    return row if row and _is_owner(h, actor, row["space"]) else None


def _replacement(h, actor, workspace, family, at, chosen):
    if chosen is None:
        return None
    from .hybrid import _pool

    rows, _, _ = _pool(h, actor, h._release(), workspace, at)
    target = next((row for row in rows if row["ref"] == chosen and row["space"] == workspace
                   and row["family"] == family and row["source_type"] in SIGNED_SOURCES), None)
    if target is None:
        raise ValueError("目标必须是同项目同事项在该时点可读且有效的正式条款")
    return target


def approve(
    h,
    trace,
    actor,
    candidate,
    family,
    effective_from,
    rule_text=None,
    project=None,
    replaces=None,
    amount=None,
    unit=None,
    operation=None,
    conditions=None,
    source_type="sop",
    rule_value=None,
):
    from .harness import instant

    row = _owned_candidate(h, actor, candidate)
    if row is None or (project is not None and not _is_owner(h, actor, project)):
        return _deny(h, trace)
    if row["state"] in ("published", "rejected"):
        raise ValueError("该候选已发布或驳回，请创建新候选")
    workspace = project or row["space"]
    if workspace != row["space"] and h.db.execute(
        "SELECT 1 FROM feishu_review_sources WHERE candidate=?", (candidate,)
    ).fetchone():
        raise ValueError("飞书候选只能发布到原文档绑定的项目")
    if not isinstance(family, str) or not FAMILY.fullmatch(family) or family != family.strip():
        raise ValueError("事项名称须为 1 至 80 个文字、数字、空格、点、连字符或下划线")
    # Review supplies a full zoned timestamp even when extraction only found a date.
    at = instant(effective_from)
    original = json.loads(row["extraction"])
    operation = operation if operation is not None else ("replace" if replaces else "parallel")
    if (operation not in {"parallel", "replace", "withdraw"}
            or operation == "parallel" and replaces or operation != "parallel" and not replaces):
        raise ValueError("并行新增不填写目标，替代或撤回时必须指定目标条款")
    if source_type not in {*SIGNED_SOURCES, "minutes", "chat", "case"}:
        raise ValueError("无效的证据来源类型")
    if operation != "parallel" and source_type not in SIGNED_SOURCES:
        raise ValueError("替代或撤回仅适用于正式条款")
    if operation == "withdraw":
        body, amount, unit, conditions = "", None, None, {}
        rule_value = None
    else:
        if source_type in SIGNED_SOURCES and not rule_text and original.get("signal") != "signed_candidate":
            raise ValueError("提议与未分类材料须由 Owner 提供正式条款正文")
        body = (rule_text or row["quote"]).strip()
        if not body or len(body) > 2000 or source_type in SIGNED_SOURCES and PENDING.search(body):
            raise ValueError("请填写已确认的规则正文，保留原提议在溯源记录中")
        if (amount is None) != (unit is None):
            raise ValueError("金额与单位须同时填写")
        if rule_value is not None and (not isinstance(rule_value, str) or not rule_value.strip()
                                      or rule_value not in body):
            raise ValueError("事项取值须逐字出现在核准正文中")
        if amount is not None and (amount < 0 or not re.search(rf"(?<!\d){amount}\s*元", body)):
            raise ValueError("核准金额须在正式条款正文中出现")
    conditions = conditions if conditions is not None else {}
    validated_conditions(conditions, body)
    _replacement(h, actor, workspace, family, at, replaces)
    decision = dict(
        project=workspace,
        family=family,
        effective_from=at,
        body=body,
        amount=amount,
        unit=unit,
        replaces=replaces,
        operation=operation,
        conditions=conditions,
        source_type=source_type,
        rule_value=rule_value,
    )
    revision = row["revision"] + 1
    h.db.execute(
        """UPDATE raw_candidates SET state='approved',space=?,revision=?,approved_by=?,approval=?
           WHERE id=?""",
        (
            workspace,
            revision,
            actor,
            json.dumps(decision, ensure_ascii=False),
            candidate,
        ),
    )
    trace.log(
        "owner_approved",
        candidate=candidate,
        revision=revision,
        project=workspace,
        approved_fields=decision,
    )
    return trace.finish(
        h.db, status="approved", candidate=candidate, revision=revision, **decision
    )


def publish(h, trace, actor, candidate, revision):
    from .harness import timestamp, tokens

    row = _owned_candidate(h, actor, candidate)
    if row is None:
        return _deny(h, trace)
    if row["state"] not in ("approved", "published") or row["revision"] != revision:
        raise ValueError("请先完成 Owner 审核，并指定当前审核版本")
    approved = json.loads(row["approval"])
    workspace, family, at = (
        approved[k] for k in ("project", "family", "effective_from")
    )
    if not _is_owner(h, actor, workspace) or not _is_owner(
        h, row["approved_by"], workspace
    ):
        return _deny(h, trace)
    release = f"H{candidate}"
    operation = approved.get("operation", "replace" if approved["replaces"] else "parallel")
    if row["state"] == "published":
        return trace.finish(
            h.db,
            status="published",
            release=release,
            ref=row["published_ref"],
            candidate=candidate,
            operation=operation,
            **({"withdrawn_ref": approved["replaces"]} if operation == "withdraw" else {}),
        )
    predecessor = approved["replaces"]
    target = _replacement(h, actor, workspace, family, at, predecessor)
    doc = f"U{candidate}"
    ref = f"{doc}#{family}"
    seq = h.db.execute(
        "INSERT INTO releases(name,manifest_sha) VALUES(?,?)",
        (release, h.manifest_hash),
    ).lastrowid
    if operation == "withdraw":
        ref = None
    else:
        visibility = target["visibility"] if target else "space_member"
        h.db.execute(
            "INSERT INTO docs VALUES(?,?,?,?,?,?,?)",
            (doc, seq, workspace, approved.get("source_type", "sop"), visibility, at[:10], row["digest"]),
        )
        if target:
            h.db.execute("INSERT INTO readers SELECT ?, actor FROM readers WHERE doc=?", (doc, target["doc"]))
        chunk = h.db.execute(
            "INSERT INTO chunks(ref,doc,family,body,amount,starts,replaces) VALUES(?,?,?,?,?,?,?)",
            (ref, doc, family, approved["body"], approved["amount"], at, predecessor),
        ).lastrowid
        h.db.execute("INSERT INTO search(rowid,tokens) VALUES(?,?)",
                     (chunk, " ".join(tokens(family + " " + row["source"] + " " + approved["body"]))))
        if approved.get("rule_value") is not None:
            h.db.execute("INSERT INTO clause_values VALUES(?,?)", (ref, approved["rule_value"]))
        h.db.execute("INSERT INTO rule_windows VALUES(?,?,?,?)", (ref, at, None, predecessor))
        if conditions := approved.get("conditions"):
            h.db.execute("INSERT INTO clause_conditions VALUES(?,?)",
                         (ref, validated_conditions(conditions, approved["body"])))
    if predecessor:
        h.db.execute("INSERT INTO knowledge_retirements VALUES(?,?,?,?,?)",
                     (predecessor, seq, at, operation, ref))
    h.db.execute(
        "UPDATE raw_candidates SET state='published',published_ref=? WHERE id=?",
        (ref, candidate),
    )
    h.db.execute(
        "UPDATE feishu_review_sources SET published_by=?,published_at=? WHERE candidate=?",
        (actor, timestamp(), candidate),
    )
    h._resolve_outdated(trace, release)
    from .feishu_feedback import replay_published_feedback

    regression = replay_published_feedback(h, candidate, release, ref, approved) if ref else None
    trace.log(
        "index_reviewed_rule",
        release=release,
        ref=ref,
        candidate=candidate,
        replaces=predecessor,
    )
    return trace.finish(
        h.db, status="published", release=release, ref=ref, candidate=candidate, operation=operation,
        **({"withdrawn_ref": predecessor} if operation == "withdraw" else {}),
        **({"regression": regression} if regression else {}),
    )


def rollback(h, trace, actor, candidate, effective_from=None):
    from .harness import TZ, instant, tokens

    row = _owned_candidate(h, actor, candidate)
    if row is None:
        return _deny(h, trace)
    if row["state"] != "published" or not row["published_ref"]:
        raise ValueError("只有已发布的规则候选才支持回退")
    approved = json.loads(row["approval"])
    workspace = approved["project"]
    if not _is_owner(h, actor, workspace):
        return _deny(h, trace)
    operation = approved.get("operation", "replace" if approved.get("replaces") else "parallel")
    if operation == "withdraw":
        raise ValueError("撤回操作暂不支持自动回退，请重新导入材料发布")
    published_ref = row["published_ref"]
    if h.db.execute(
        "SELECT 1 FROM knowledge_retirements WHERE ref=? AND reason='rollback' LIMIT 1",
        (published_ref,),
    ).fetchone():
        raise ValueError("该次发布已执行过回退。")
    now_at = instant(datetime.now(TZ).isoformat())
    if effective_from is not None:
        at = instant(effective_from)
        if at < approved["effective_from"]:
            raise ValueError("回退生效时刻不能早于原发布生效时刻")
    else:
        at = max(now_at, approved["effective_from"])

    release = f"RB{candidate}"
    if h.db.execute("SELECT 1 FROM releases WHERE name=?", (release,)).fetchone():
        raise ValueError("该次发布已执行过回退。")
    seq = h.db.execute(
        "INSERT INTO releases(name,manifest_sha) VALUES(?,?)",
        (release, h.manifest_hash),
    ).lastrowid

    predecessor = approved.get("replaces")
    restored_ref = None
    if predecessor:
        old = h.db.execute(
            """SELECT c.doc, c.family, c.body, c.amount, d.space, d.source_type, d.visibility, d.digest,
                      coalesce(a.conditions, '{}') AS conditions
               FROM chunks c JOIN docs d ON d.id=c.doc
               LEFT JOIN clause_conditions a ON a.ref=c.ref
               WHERE c.ref=?""",
            (predecessor,),
        ).fetchone()
        if old is None:
            raise ValueError("找不到待恢复的原条款")
        doc = release
        restored_ref = f"{doc}#{old['family']}"
        h.db.execute(
            "INSERT INTO docs VALUES(?,?,?,?,?,?,?)",
            (doc, seq, old["space"], old["source_type"], old["visibility"], at[:10], old["digest"]),
        )
        h.db.execute(
            "INSERT INTO readers SELECT ?, actor FROM readers WHERE doc=?",
            (doc, old["doc"]),
        )
        chunk = h.db.execute(
            "INSERT INTO chunks(ref,doc,family,body,amount,starts,replaces) VALUES(?,?,?,?,?,?,?)",
            (restored_ref, doc, old["family"], old["body"], old["amount"], at, published_ref),
        ).lastrowid
        h.db.execute(
            "INSERT INTO search(rowid,tokens) VALUES(?,?)",
            (chunk, " ".join(tokens(row["source"] + old["body"]))),
        )
        h.db.execute("INSERT INTO rule_windows VALUES(?,?,?,?)", (restored_ref, at, None, published_ref))
        h.db.execute("INSERT INTO clause_values SELECT ?,value FROM clause_values WHERE ref=?",
                     (restored_ref, predecessor))
        conditions = json.loads(old["conditions"])
        if conditions:
            h.db.execute(
                "INSERT INTO clause_conditions VALUES(?,?)",
                (restored_ref, validated_conditions(conditions, old["body"])),
            )
    h.db.execute(
        "INSERT INTO knowledge_retirements VALUES(?,?,?,?,?)",
        (published_ref, seq, at, "rollback", restored_ref),
    )
    trace.log(
        "rollback_reviewed_rule",
        release=release,
        candidate=candidate,
        rolled_back_ref=published_ref,
        restored_ref=restored_ref,
        effective_from=at,
    )
    return trace.finish(
        h.db,
        status="rolled_back",
        release=release,
        candidate=candidate,
        rolled_back_ref=published_ref,
        restored_ref=restored_ref,
        effective_from=at,
    )


def sources_for(db, refs):
    sources = []
    for ref in refs:
        row = db.execute(
            """SELECT source,digest,start_offset,end_offset,quote,approved_by FROM raw_candidates
               WHERE published_ref=?""",
            (ref,),
        ).fetchone()
        if row:
            source = dict(
                ref=ref,
                source=row["source"],
                sha256=row["digest"],
                start=row["start_offset"],
                end=row["end_offset"],
                quote=row["quote"],
                approved_by=row["approved_by"],
            )
            origins = db.execute(
                """SELECT d.url,c.block_id,b.to_revision,s.published_by,s.published_at
                   FROM raw_candidates r JOIN feishu_review_sources s ON s.candidate=r.id
                   JOIN feishu_changes c ON c.id=s.change_id JOIN feishu_batches b ON b.id=c.batch
                   JOIN feishu_documents d ON d.id=b.document WHERE r.published_ref=?""",
                (ref,),
            ).fetchall()
            if origins:
                source["feishu"] = [dict(origin) for origin in origins]
            sources.append(source)
    return sources
