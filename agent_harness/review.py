"""Owner review and transactional publication of verified raw-source candidates."""

import hashlib
import json
import re

from .raw_ingest import MAX_FILE_BYTES, PENDING


FAMILY = re.compile(r"[a-z]+")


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


def _replacement(h, workspace, family, at, chosen):
    release = h._release()
    active = h.db.execute(
        """SELECT c.ref FROM chunks c JOIN docs d ON d.id=c.doc JOIN rule_windows w ON w.ref=c.ref
           WHERE d.space=? AND c.family=? AND d.release_seq<=? AND d.source_type IN ('sop','policy')
             AND w.starts<=? AND (w.ends IS NULL OR ?<w.ends)
             AND NOT EXISTS (
               SELECT 1 FROM rule_windows n JOIN chunks nc ON nc.ref=n.ref JOIN docs nd ON nd.id=nc.doc
               WHERE n.replaces=c.ref AND nd.space=d.space AND nc.family=c.family
                 AND nd.release_seq<=? AND n.starts<=? AND (n.ends IS NULL OR ?<n.ends)
             ) ORDER BY c.ref""",
        (workspace, family, release["seq"], at, at, release["seq"], at, at),
    ).fetchall()
    refs = [row["ref"] for row in active]
    if chosen is not None:
        if chosen not in refs:
            raise ValueError("替代目标必须是同项目同事项在该时点有效的正式条款")
        return chosen
    if len(refs) > 1:
        raise ValueError("存在多条有效旧规则，请明确指定 --replaces")
    return refs[0] if refs else None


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
):
    from .harness import instant, UNITS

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
    if not FAMILY.fullmatch(family):
        raise ValueError("事项编码仅使用小写英文字母")
    # Review supplies a full zoned timestamp even when extraction only found a date.
    at = instant(effective_from)
    original = json.loads(row["extraction"])
    if not rule_text and original.get("signal") != "signed_candidate":
        raise ValueError("提议与未分类材料须由 Owner 提供正式条款正文")
    body = (rule_text or row["quote"]).strip()
    if not body or len(body) > 2000 or PENDING.search(body):
        raise ValueError("请填写已确认的规则正文，保留原提议在溯源记录中")
    if (amount is None) != (unit is None):
        raise ValueError("报销金额与单位须同时填写")
    if family in UNITS and (amount is None or unit != UNITS[family]):
        raise ValueError(f"{family} 的金额和单位必须填写，单位为 {UNITS[family]}")
    if amount is not None and (
        amount < 0 or not re.search(rf"(?<!\d){amount}\s*元", body)
    ):
        raise ValueError("核准金额须在正式条款正文中出现")
    predecessor = _replacement(h, workspace, family, at, replaces)
    decision = dict(
        project=workspace,
        family=family,
        effective_from=at,
        body=body,
        amount=amount,
        unit=unit,
        replaces=predecessor,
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
    if row["state"] == "published":
        return trace.finish(
            h.db,
            status="published",
            release=release,
            ref=row["published_ref"],
            candidate=candidate,
        )
    predecessor = _replacement(h, workspace, family, at, approved["replaces"])
    if predecessor != approved["replaces"]:
        raise ValueError("已有新规则改变替代关系，请重新审核")
    doc = f"U{candidate}"
    ref = f"{doc}#{family}"
    seq = h.db.execute(
        "INSERT INTO releases(name,manifest_sha) VALUES(?,?)",
        (release, h.manifest_hash),
    ).lastrowid
    h.db.execute(
        "INSERT INTO docs VALUES(?,?,?,?,?,?,?)",
        (doc, seq, workspace, "sop", "space_member", at[:10], row["digest"]),
    )
    chunk = h.db.execute(
        "INSERT INTO chunks(ref,doc,family,body,amount,starts,replaces) VALUES(?,?,?,?,?,?,?)",
        (ref, doc, family, approved["body"], approved["amount"], at, predecessor),
    ).lastrowid
    h.db.execute(
        "INSERT INTO search(rowid,tokens) VALUES(?,?)",
        (chunk, " ".join(tokens(row["source"] + approved["body"]))),
    )
    h.db.execute(
        "INSERT INTO rule_windows VALUES(?,?,?,?)", (ref, at, None, predecessor)
    )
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

    regression = replay_published_feedback(h, candidate, release, ref, approved)
    trace.log(
        "index_reviewed_rule",
        release=release,
        ref=ref,
        candidate=candidate,
        replaces=predecessor,
    )
    return trace.finish(
        h.db, status="published", release=release, ref=ref, candidate=candidate,
        **({"regression": regression} if regression else {}),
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
