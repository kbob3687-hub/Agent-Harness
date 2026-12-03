"""Run and reload the local Feishu API and callback listener together."""

import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep


def load_dotenv(path: Path) -> dict[str, str]:
    """Load simple KEY=VALUE pairs from a local .env file."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text("utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def fingerprint(root):
    files = list((root / "agent_harness").rglob("*.py"))
    files.append(root / "agent_harness" / "schema.sql")
    files.extend(root.glob("*/config/*.json"))
    dotenv_path = root / ".env"
    files.append(dotenv_path)
    if site_projects := (os.getenv("AGENT_HARNESS_PROJECT_CONFIG") or load_dotenv(dotenv_path).get("AGENT_HARNESS_PROJECT_CONFIG")):
        cfg_path = Path(site_projects)
        files.append(cfg_path if cfg_path.is_absolute() else root / cfg_path)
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
    try:
        failures = 0
        while True:
            env = {**load_dotenv(root / ".env"), **os.environ}
            api_port = env.get("AGENT_HARNESS_PORT", "8000")
            env.setdefault("FEISHU_GROUP_QA_URL", f"http://127.0.0.1:{api_port}/api/ask")
            commands = [
                ["uvicorn", "agent_harness.web_api:app", "--host", "127.0.0.1", "--port", api_port],
                ["agent_harness", "feishu-listen"],
            ]
            version = fingerprint(root)
            children = []
            started_at = monotonic()
            failure = None
            try:
                for command in commands:
                    child = subprocess.Popen([sys.executable, "-u", "-m", *command], cwd=root, env=env)
                    children.append(child)
                while version == fingerprint(root):
                    exited = next((child for child in children if child.poll() is not None), None)
                    if exited is not None:
                        failure = f"子进程退出，退出码 {exited.returncode}"
                        break
                    sleep(1)
            except OSError as exc:
                failure = f"子进程启动失败（{type(exc).__name__}）"
            finally:
                stop(children)
            if failure:
                failures = 1 if monotonic() - started_at >= 30 else min(failures + 1, 6)
                delay = min(30, 2 ** (failures - 1))
                print(f"{failure}，{delay} 秒后重新启动问答 API 和飞书监听。", flush=True)
                sleep(delay)
            else:
                failures = 0
                print("检测到后端或配置变化，正在重新启动问答 API 和飞书监听。", flush=True)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
