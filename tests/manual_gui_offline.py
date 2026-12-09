"""与 gui_offline_server.py 配合的浏览器验收；不发送网络模型请求。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from chat_store import ROOT, ChatStore


def main():
    from playwright.sync_api import sync_playwright
    store = ChatStore(ROOT / "out/gui-offline/chats")
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1600, "height": 1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto("http://127.0.0.1:8081")
        page.get_by_role("button", name="＋ 新建会话", exact=True).click()
        for message, action in [("你好", "reply"), ("创建离线测试设计", "design"),
                                ("修改离线测试设计", "revise"), ("检查离线测试设计", "check")]:
            page.locator("textarea").fill(message)
            page.get_by_role("button", name="发送", exact=True).click()
            page.wait_for_timeout(1000)
            for _ in range(90):
                chat = store.load(store.list()[0]["id"])
                if chat["status"] != "running" and chat["turns"][-1]["action"] == action:
                    break
                page.wait_for_timeout(500)
            assert chat["status"] == "idle", chat["turns"][-1]
            assert chat["turns"][-1]["action"] == action
            print(action, "passed", flush=True)
            page.wait_for_timeout(200)
        version = store.current(chat)
        assert len(chat["versions"]) == 2
        for kind in ("design", "schematic", "netlist", "erc", "preview"):
            response = page.request.get(f"http://127.0.0.1:8081/artifact/{chat['id']}/{version['id']}/{kind}")
            assert response.status == 200, (kind, response.status)
        page.locator(".q-select").click()
        page.get_by_role("option").filter(has_text="版本 1").click()
        page.wait_for_timeout(300)
        chat = store.load(chat["id"])
        assert chat["current_version"] == chat["versions"][0]["id"]
        page.get_by_role("tab", name="检查", exact=True).click()
        page.get_by_text("ERC 警告与详细记录", exact=True).wait_for()
        page.get_by_role("tab", name="原理图", exact=True).click()
        page.locator("iframe").wait_for()
        assert page.frame_locator("iframe").locator("svg").count() == 1
        page.reload()
        page.get_by_role("button", name="发送", exact=True).wait_for()
        assert "R1" in page.locator("body").inner_text()
        page.screenshot(path=str(ROOT / "out/gui-offline/workbench.png"))
        # 会话切换不能把另一会话消息追加到当前页面。
        page.get_by_role("button", name="＋ 新建会话", exact=True).click()
        page.wait_for_timeout(400)
        assert "修改完成" not in page.locator("body").inner_text()
        page.locator("textarea").fill("模拟生成失败")
        page.get_by_role("button", name="发送", exact=True).click()
        page.get_by_text("本轮失败与重试详情", exact=True).wait_for()
        page.get_by_role("button", name="打开本轮记录目录", exact=True).wait_for()
        for text in ("晶振连接错误", "JSON 语法错误", "尚未生成通过检查的原理图"):
            assert text in page.locator("body").inner_text(), text
        page.screenshot(path=str(ROOT / "out/gui-offline/failure.png"))
        assert not errors, errors
        result = {"ok": True, "mode": "offline mock; not model proof", "browser_errors": errors,
                  "checks": ["chat", "design rendering", "revision version", "check result", "downloads",
                             "SVG preview", "version selection", "reload", "new chat", "failure diagnostics"]}
        (ROOT / "out/gui-offline/result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(result)
        browser.close()


if __name__ == "__main__":
    main()
