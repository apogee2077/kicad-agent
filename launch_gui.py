"""双击入口：已有本项目服务时直接打开，否则启动 GUI。"""
from __future__ import annotations

import json
import subprocess
import sys
import webbrowser
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from chat_store import ROOT


def main() -> int:
    url = "http://127.0.0.1:8080"
    opener = build_opener(ProxyHandler({}))
    try:
        with opener.open(url + "/workbench-health", timeout=2) as response:
            ready = json.load(response).get("application") == "kicad-agent-workbench"
    except (URLError, OSError, ValueError):
        ready = False
    if ready:
        webbrowser.open(url)
        return 0
    return subprocess.call([sys.executable, str(ROOT / "gui.py")], cwd=ROOT)


if __name__ == "__main__":
    sys.exit(main())
