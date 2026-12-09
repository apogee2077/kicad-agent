"""浏览器验收专用离线服务器，绝不发送真实模型请求；不是产品入口。"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gui
from chat_store import ROOT, ChatStore
from conversation import ConversationAgent


class OfflineProvider:
    model = "offline-browser-test"

    def complete(self, system, user, *, step):
        payload = json.loads(user)
        message = payload["user_message"]
        action = {"创建离线测试设计": "design", "修改离线测试设计": "revise", "检查离线测试设计": "check",
                  "模拟生成失败": "design"}.get(message, "reply")
        return json.dumps({"action": action, "reply": "离线浏览器测试回复；本次不调用真实模型。",
                           "instruction": message if action in {"design", "revise"} else ""}, ensure_ascii=False)


class OfflineTools:
    capabilities = {"design": "offline-test-only", "revise": "offline-test-only", "check": "offline-test-only"}

    def execute(self, action, instruction, context, directory, stage):
        from kicad_env import kicad_cli
        if instruction == "模拟生成失败":
            (directory / "process.log").write_text("offline failure: invalid crystal wiring and JSON", encoding="utf-8")
            return {"ok": False, "error": "模型输出未通过校验", "failure": {
                "category": "model_output_rejected", "step": "connections", "attempts": 5,
                "issues": [{"attempt": 1, "issues": ["晶振连接错误"]},
                           {"attempt": 5, "issues": ["JSON 语法错误"]}]}}
        if action == "check":
            return {"ok": True, "erc_errors": 0, "erc_warnings": 0}
        source = ROOT / "samples/success/2026-12-08-arduino-reference"
        for filename in ("design.json", "design.kicad_sch", "design.net", "design-erc.json"):
            shutil.copy2(source / filename, directory / filename)
        if action == "revise":
            path = directory / "design.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            next(x for x in data["bom"] if x["ref"] == "R1")["value"] = "4.7k"
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        preview = directory / "preview"
        preview.mkdir()
        subprocess.run([str(kicad_cli()), "sch", "export", "svg", "-o", str(preview),
                        str(directory / "design.kicad_sch")], check=True, capture_output=True)
        return {"ok": True, "design": str(directory / "design.json"),
                "schematic": str(directory / "design.kicad_sch"), "netlist": str(directory / "design.net"),
                "report": str(directory / "design-erc.json"), "previews": [str(p) for p in preview.glob("*.svg")],
                "components": 11, "nets": 11, "erc_errors": 0, "erc_warnings": 2}


if __name__ == "__main__":
    gui.store = ChatStore(ROOT / "out/gui-offline/chats")
    gui.agent = ConversationAgent(gui.store, OfflineProvider, OfflineTools())
    gui.ui.run(host="127.0.0.1", port=8081, title="OFFLINE TEST ONLY", reload=False, show=False)
