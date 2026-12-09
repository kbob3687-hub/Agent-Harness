"""Discover configured Feishu group sources using the bot identity."""

import logging
import os
from urllib.parse import urlsplit

from .feishu import FeishuClient, FeishuError, TOKEN, _index_baseline, _record_snapshot, _save_blocks, document_id
from .harness import write_transaction


def _folder_documents(client, folder_url, names):
    root = urlsplit(folder_url)
    host = root.hostname or ""
    path = root.path.strip("/").split("/")
    if (root.scheme != "https" or not host.endswith((".feishu.cn", ".larksuite.com"))
            or len(path) != 3 or path[:2] != ["drive", "folder"] or not TOKEN.fullmatch(path[2])):
        raise ValueError("FEISHU_GROUP_SOURCE_FOLDER 需要飞书云空间文件夹链接")
    folder_stack = [(path[2], None)]
    visited = set()
    while folder_stack:
        folder, workspace = folder_stack.pop()
        if folder in visited:
            continue
        visited.add(folder)
        for item in client.folder_files(folder):
            token, name = item["token"], item["name"]
            if not TOKEN.fullmatch(token):
                continue
            if item["type"] == "folder":
                folder_stack.append((token, names.get(name, workspace)))
                continue
            if item["type"] == "docx":
                url = item.get("url") or f"https://{host}/docx/{token}"
                yield token, url, name, workspace


def source_settings():
    links = tuple(url.strip() for url in os.getenv("FEISHU_GROUP_SOURCE_DOCS", "").split(",") if url.strip())
    return os.getenv("FEISHU_GROUP_SOURCE_FOLDER", "").strip(), links


def discover(h, folder_url="", *, document_urls=(), workspaces=None, unavailable_workspaces=None):
    client = FeishuClient(os.getenv("FEISHU_APP_ID"), os.getenv("FEISHU_APP_SECRET"))
    existing = {row["id"]: row for row in h.db.execute(
        """SELECT d.*,s.revision AS indexed_revision,a.source_type FROM feishu_documents d
           LEFT JOIN feishu_indexed_sources s ON s.document=d.id
           LEFT JOIN docs a ON a.id=s.indexed_doc"""
    )}
    names = {space["name"]: key for key, space in h.m["spaces"].items()}
    if document_urls:
        documents = {document_id(url): urlsplit(url)._replace(query="", fragment="").geturl()
                     for url in document_urls}
        entries = ((token, url, None, None) for token, url in documents.items())
    else:
        entries = _folder_documents(client, folder_url, names)
    visible = set()
    for token, url, name, workspace in entries:
        bound = existing.get(token)
        if workspaces is not None and bound and bound["space"] not in workspaces:
            continue
        try:
            if document_id(url) != token:
                continue
            revision, title, observed, blocks = client.snapshot(token, bound["revision"] if bound else None)
        except (ValueError, KeyError, TypeError, FeishuError) as exc:
            if isinstance(exc, FeishuError) and exc.retryable and unavailable_workspaces is not None:
                matches = [key for label, key in names.items() if label in (name or "")]
                unavailable_workspaces.add(bound["space"] if bound else workspace or
                                           (matches[0] if len(matches) == 1 else None))
            logging.warning("跳过机器人当前无法读取的飞书资料（%s）", type(exc).__name__)
            continue
        if bound is None:
            matches = [key for label, key in names.items() if label in (name or title)]
            space = workspace or (matches[0] if len(matches) == 1 else None)
            if space is None:
                logging.warning("跳过没有唯一项目归属的飞书资料")
                continue
            if workspaces is not None and space not in workspaces:
                continue
        if (bound is None or bound["indexed_revision"] is None or revision > bound["revision"]
                or (bound["source_type"] == "feishu_baseline" and bound["indexed_revision"] < bound["revision"])):
            with write_transaction(h.db):
                if bound is None:
                    inserted = h.db.execute(
                        """INSERT INTO feishu_documents VALUES(?,?,?,?,?,?)
                           ON CONFLICT(id) DO NOTHING RETURNING id""",
                        (token, space, title, url, revision, observed),
                    ).fetchone()
                    if inserted:
                        _save_blocks(h.db, token, blocks)
                bound = h.db.execute("SELECT * FROM feishu_documents WHERE id=?", (token,)).fetchone()
                _record_snapshot(h.db, bound, revision, title, observed, blocks)
                bound = h.db.execute("SELECT * FROM feishu_documents WHERE id=?", (token,)).fetchone()
                _index_baseline(h, bound, refresh=True)
        visible.add((token, bound["space"]))
    return visible
