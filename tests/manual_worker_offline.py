"""真实 KiCad + fixture 的工作台 worker 集成验收，不发送模型请求。"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dotenv import load_dotenv
from chat_store import ROOT, write_json
from providers import FixtureProvider


def main():
    import agent
    from workbench_worker import execute
    load_dotenv(ROOT / ".env")
    root = ROOT / "out/worker-offline"
    source = None
    original_call = agent.call_with_retry
    for action in ("design", "revise"):
        directory = root / action
        directory.mkdir(parents=True, exist_ok=True)
        task = directory / "task.json"
        write_json(task, {"action": action, "instruction": "fixture-only test", "context": {
            "history": [{"role": "user", "content": "offline integration test"}], "current": source}})
        with patch.object(agent, "make_provider", side_effect=lambda _: FixtureProvider(ROOT / "fixtures")), \
                patch.object(agent, "call_with_retry", original_call):
            result = execute(task)
        assert result["ok"], result
        assert result["previews"], result
        for name in ("design", "schematic", "netlist", "report"):
            assert Path(result[name]).is_file(), name
        source = result
        write_json(directory / "result.json", result)
        print(json.dumps({"action": action, "ok": True, "components": result["components"],
                          "erc_errors": result["erc_errors"], "erc_warnings": result["erc_warnings"]}), flush=True)


if __name__ == "__main__":
    main()
