"""双击入口：复用当前代码启动的工作台，或启动 GUI。"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import webbrowser
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from chat_store import ROOT


def source_version() -> str:
    """识别工作台启动时所用的项目代码与提示词。"""
    digest = hashlib.sha256()
    paths = sorted([*ROOT.glob("*.py"), *(ROOT / "prompts").glob("*.md")])
    for path in paths:
        digest.update(path.relative_to(ROOT).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def main() -> int:
    url = "http://127.0.0.1:8080"
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(url + "/workbench-health", timeout=2) as response:
            health = json.load(response)
    except (URLError, OSError, ValueError):
        health = None
    if isinstance(health, dict) and health.get("application") == "kicad-agent-workbench":
        if health.get("source_version") != source_version():
            print("8080 上的 KiCad Agent 使用旧版代码。请在原工作台启动窗口按 Ctrl+C，再双击 run.bat。",
                  file=sys.stderr)
            return 1
        webbrowser.open(url)
        return 0
    return subprocess.call([sys.executable, str(ROOT / "gui.py")], cwd=ROOT)


if __name__ == "__main__":
    sys.exit(main())
