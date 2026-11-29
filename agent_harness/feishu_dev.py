"""Run and reload the local Feishu API and callback listener together."""

import os
from pathlib import Path
import subprocess
import sys
from time import sleep


def fingerprint(root):
    files = list((root / "agent_harness").rglob("*.py"))
    files.append(root / "agent_harness" / "schema.sql")
    files.extend(root.glob("*/config/*.json"))
    return {path: path.stat().st_mtime_ns for path in files if path.is_file()}


def stop(children):
    for child in children:
        if child.poll() is None:
            child.terminate()
    for child in children:
        try:
            child.wait(timeout=6)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def main():
    root = Path(__file__).resolve().parent.parent
    api_port = os.getenv("AGENT_HARNESS_PORT", "8000")
    env = {**os.environ}
    env.setdefault("FEISHU_GROUP_QA_URL", f"http://127.0.0.1:{api_port}/api/ask")
    commands = [
        ["uvicorn", "agent_harness.web_api:app", "--host", "127.0.0.1", "--port", api_port],
        ["agent_harness", "feishu-listen"],
    ]
    try:
        while True:
            version = fingerprint(root)
            children = []
            try:
                for command in commands:
                    child = subprocess.Popen([sys.executable, "-u", "-m", *command], cwd=root, env=env)
                    children.append(child)
                while version == fingerprint(root):
                    for child in children:
                        if child.poll() is not None:
                            raise SystemExit(child.returncode or 1)
                    sleep(1)
            finally:
                stop(children)
            print("检测到后端文件变化，正在重新启动问答 API 和飞书监听。", flush=True)
            sleep(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
