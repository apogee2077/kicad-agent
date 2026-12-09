"""手动验收本机 GUI（真实 API，需显式 --live）。不属于离线自动测试。

先 python gui.py，再 python tests/manual_gui_acceptance.py --live。
需额外 pip install playwright；优先使用已安装的 Edge。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from chat_store import ROOT, ChatStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="允许使用 .env 模型进行真实浏览器验收")
    args = parser.parse_args()
    if not args.live:
        parser.error("本脚本会消耗真实模型额度，请显式添加 --live")
    from playwright.sync_api import sync_playwright
    store = ChatStore()
    output = ROOT / "out/gui-acceptance"
    output.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto("http://127.0.0.1:8080")
        page.get_by_role("button", name="＋ 新建会话", exact=True).click()

        def send(message, expected):
            textarea = page.locator("textarea")
            textarea.fill(message)
            page.get_by_role("button", name="发送", exact=True).click()
            deadline = time.monotonic() + 1200
            chat = None
            while time.monotonic() < deadline:
                candidates = [c for c in store.list() if c["title"] == "请说明你能做哪些电路设计工作，暂时不要生成设计。"[:26]]
                if candidates:
                    chat = store.load(candidates[0]["id"])
                    if chat["messages"] and any(m["role"] == "user" and m["content"] == message
                                                for m in chat["messages"]):
                        if chat["status"] != "running":
                            break
                page.wait_for_timeout(500)
            assert chat is not None, "没有保存会话"
            assert chat["status"] == "idle", chat["turns"][-1].get("error")
            action = chat["turns"][-1]["action"]
            assert action == expected, (action, expected)
            page.get_by_role("button", name="发送", exact=True).wait_for(state="visible")
            deadline = time.monotonic() + 5
            while not textarea.is_enabled() and time.monotonic() < deadline:
                page.wait_for_timeout(100)
            print(json.dumps({"action": action, "turns": len(chat["turns"]),
                              "versions": len(chat["versions"]), "stage": chat["stage"]}, ensure_ascii=False), flush=True)
            return chat

        chat = send("请说明你能做哪些电路设计工作，暂时不要生成设计。", "reply")
        chat = send("请设计 ATmega328P-P 最小系统：外部稳压5V、16MHz晶振和两个负载电容、复位上拉与按键、"
                    "VCC/AVCC及AREF去耦、Connector:AVR-ISP-6接口、四针UART接口。"
                    "不需要USB转串口、稳压器或LED。ISP必须按ATmega328P-P的PB3/MOSI、PB4/MISO、PB5/SCK连接。", "design")
        original = store.current(chat)
        original_data = json.loads(Path(original["design"]).read_text(encoding="utf-8"))
        resistors = [x for x in original_data["bom"] if x["ref"].startswith("R")]
        assert len(resistors) == 1, "本任务应只有一个复位上拉电阻"
        ref = resistors[0]["ref"]
        chat = send(f"把复位上拉电阻 {ref} 改成 4.7k，其他器件参数和连接保持不变。", "revise")
        modified = store.current(chat)
        revised = json.loads(Path(modified["design"]).read_text(encoding="utf-8"))
        target = next(x for x in revised["bom"] if x["ref"] == ref)
        assert target["value"] != resistors[0]["value"], "参数未改变"
        for old, new in zip(original_data["bom"], revised["bom"], strict=True):
            if old["ref"] == ref:
                assert {k: v for k, v in old.items() if k != "value"} == {k: v for k, v in new.items() if k != "value"}
            else:
                assert old == new, (old, new)
        assert original_data["nets"] == revised["nets"], "修改改动了连接"
        chat = send("为什么复位引脚需要上拉电阻？根据当前设计简要说明，不要修改。", "reply")
        assert len(chat["versions"]) == 2
        page.screenshot(path=str(output / "workbench.png"), full_page=True)
        for kind in ("design", "schematic", "netlist", "erc", "preview"):
            response = page.request.get(f"http://127.0.0.1:8080/artifact/{chat['id']}/{modified['id']}/{kind}")
            assert response.status == 200, (kind, response.status)
        page.reload()
        page.get_by_role("button", name="发送", exact=True).wait_for()
        assert "复位" in page.locator("body").inner_text()
        write = {"chat_id": chat["id"], "versions": len(chat["versions"]), "errors": errors,
                 "before": original["id"], "after": modified["id"], "resistor": ref,
                 "value": target["value"], "checks": "browser routing, conversation history, design, revise, explanation, downloads, reload"}
        (output / "result.json").write_text(json.dumps(write, ensure_ascii=False, indent=2), encoding="utf-8")
        assert not errors, errors
        print(json.dumps(write, ensure_ascii=False), flush=True)
        browser.close()


if __name__ == "__main__":
    main()
