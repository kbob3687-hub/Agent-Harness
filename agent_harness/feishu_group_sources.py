"""Discover group sources under a configured Feishu folder using the bot identity."""

import logging
import os
from urllib.parse import urlsplit

from .feishu import FeishuClient, FeishuError, TOKEN, _index_baseline, _save_blocks, document_id


def discover(h, folder_url):
    root = urlsplit(folder_url)
    host = root.hostname or ""
    path = root.path.strip("/").split("/")
    if (root.scheme != "https" or not host.endswith((".feishu.cn", ".larksuite.com"))
            or len(path) != 3 or path[:2] != ["drive", "folder"] or not TOKEN.fullmatch(path[2])):
        raise ValueError("FEISHU_GROUP_SOURCE_FOLDER 需要飞书云空间文件夹链接")
    client = FeishuClient(os.getenv("FEISHU_APP_ID"), os.getenv("FEISHU_APP_SECRET"))
    existing = {row["id"]: row for row in h.db.execute("SELECT * FROM feishu_documents")}
    names = {space["name"]: key for key, space in h.m["spaces"].items()}
    visible = set()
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
            if item["type"] != "docx":
                continue
            bound = existing.get(token)
            title_matches = [key for label, key in names.items() if key != "team" and label in name]
            space = bound["space"] if bound else workspace or (
                title_matches[0] if len(title_matches) == 1 else "team"
            )
            url = item.get("url") or f"https://{host}/docx/{token}"
            try:
                if document_id(url) != token:
                    continue
                revision, title, observed, blocks = client.snapshot(token, bound["revision"] if bound else None)
            except (ValueError, FeishuError):
                logging.warning("跳过机器人当前无法读取的飞书资料")
                continue
            if bound is None:
                with h.db:
                    h.db.execute("BEGIN IMMEDIATE")
                    inserted = h.db.execute(
                        """INSERT INTO feishu_documents VALUES(?,?,?,?,?,?)
                           ON CONFLICT(id) DO NOTHING RETURNING id""",
                        (token, space, title, url, revision, observed),
                    ).fetchone()
                    if inserted:
                        _save_blocks(h.db, token, blocks)
                    bound = h.db.execute("SELECT * FROM feishu_documents WHERE id=?", (token,)).fetchone()
                    _index_baseline(h, bound)
            visible.add((token, bound["space"]))
    return visible
