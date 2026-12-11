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
        for label in ("设计对话", "BOM 器件", "引脚连接", "校验与审查",
                      "原理图预览", "PCB / DRC", "解释与设计要点"):
            page.get_by_role("button", name=label, exact=True).wait_for()
        page.get_by_role("button", name="＋ 新建会话", exact=True).click()
        page.get_by_text("从一张空白原理图开始", exact=True).wait_for()
        page.screenshot(path=str(ROOT / "out/gui-offline/workbench-empty.png"))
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
            if action == "reply":
                assert page.locator(".cy-empty").count() == 0
                assert page.locator(".cy-message-prompt").count() == 1
                assert page.locator(".cy-message-clarification").count() == 1
                assert page.get_by_text("AGENT // CLARIFICATION", exact=True).count() == 1
                assert page.locator(".cy-message-user").count() == 1
                assert page.locator(".cy-message-agent").count() == 1
                prompt_color = page.locator(".cy-message-prompt").evaluate(
                    "element => getComputedStyle(element).getPropertyValue('--message-kind').trim()")
                question_color = page.locator(".cy-message-clarification").evaluate(
                    "element => getComputedStyle(element).getPropertyValue('--message-kind').trim()")
                user_background = page.locator(".cy-message-user").evaluate(
                    "element => getComputedStyle(element).backgroundImage")
                agent_background = page.locator(".cy-message-agent").evaluate(
                    "element => getComputedStyle(element).backgroundImage")
                assert prompt_color == "#00e5ff" and question_color == "#ffbd4a"
                assert user_background != agent_background
            if action == "design":
                design_chat_id = chat["id"]
                assert page.locator(".cy-message-result").count() == 1
                assert page.get_by_text("AGENT // RESULT", exact=True).count() == 1
                result_color = page.locator(".cy-message-result").evaluate(
                    "element => getComputedStyle(element).getPropertyValue('--message-kind').trim()")
                assert result_color == "#7cff68"
            print(action, "passed", flush=True)
            page.wait_for_timeout(200)
        assert page.locator(".cy-message").count() >= 6
        assert page.locator(".q-message-text").count() == 0
        assert page.locator(".cy-composer").count() == 1
        version = store.current(chat)
        assert len(chat["versions"]) == 2
        for kind in ("design", "schematic", "netlist", "erc", "preview"):
            response = page.request.get(f"http://127.0.0.1:8081/artifact/{chat['id']}/{version['id']}/{kind}")
            assert response.status == 200, (kind, response.status)
        for label, tab in (("BOM 器件", "BOM"), ("引脚连接", "连接"),
                           ("校验与审查", "检查"), ("原理图预览", "原理图"),
                           ("PCB / DRC", "PCB"), ("解释与设计要点", "解释")):
            page.get_by_role("button", name=label, exact=True).click()
            page.get_by_role("tab", name=tab, exact=True).wait_for()
        page.get_by_role("button", name="前往 PCB", exact=True).wait_for()
        page.get_by_role("button", name="前往 PCB", exact=True).click()
        page.get_by_role("button", name="生成 PCB", exact=True).wait_for()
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
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(250)
        assert page.locator(".cy-shell").evaluate(
            "(element) => getComputedStyle(element).display") == "flex"
        assert page.locator("body").evaluate(
            "(element) => element.scrollWidth <= window.innerWidth + 2")
        page.screenshot(path=str(ROOT / "out/gui-offline/workbench-mobile.png"))
        page.set_viewport_size({"width": 1600, "height": 1000})
        page.wait_for_timeout(250)
        page.screenshot(path=str(ROOT / "out/gui-offline/workbench.png"))
        # 会话切换不能把另一会话消息追加到当前页面。
        page.get_by_role("button", name="＋ 新建会话", exact=True).click()
        page.wait_for_timeout(400)
        assert "修改完成" not in page.locator("body").inner_text()
        page.locator("textarea").fill("模拟生成失败")
        page.get_by_role("button", name="发送", exact=True).click()
        page.get_by_text("本轮失败与重试详情", exact=True).wait_for()
        assert page.locator(".cy-message-error").count() == 1
        assert page.get_by_text("AGENT // ERROR", exact=True).count() == 1
        error_color = page.locator(".cy-message-error").evaluate(
            "element => getComputedStyle(element).getPropertyValue('--message-kind').trim()")
        assert error_color == "#ff5577"
        page.get_by_role("button", name="打开本轮记录目录", exact=True).wait_for()
        for text in ("晶振连接错误", "JSON 语法错误", "尚未生成通过检查的原理图"):
            assert text in page.locator("body").inner_text(), text
        page.screenshot(path=str(ROOT / "out/gui-offline/failure.png"))
        page.get_by_role("button", name="＋ 新建会话", exact=True).click()
        page.get_by_text("多 Agent 协作生成", exact=True).click()
        page.locator("textarea").fill("协作生成离线测试")
        page.get_by_role("button", name="发送", exact=True).click()
        page.get_by_text("多 Agent 审查已通过", exact=False).wait_for(timeout=120_000)
        page.get_by_role("tab", name="检查", exact=True).click()
        page.get_by_text("多 Agent 审查", exact=True).click()
        page.get_by_text("修订后复审通过", exact=True).wait_for()
        url = page.get_by_text("下载审查记录", exact=True).get_attribute("href")
        response = page.request.get(f"http://127.0.0.1:8081{url}")
        assert response.status == 200
        assert [review["status"] for review in response.json()["reviews"]] == ["revise", "accepted"]
        design_chat = store.load(design_chat_id)
        failed_report = {
            "violations": [{
                "severity": "error",
                "type": "drill_out_of_range",
                "description": "Pad drill is below the configured minimum",
                "items": [{"description": "U1 的PTH 焊盘 19 [/GND]"}],
            }],
            "unconnected_items": [],
            "schematic_parity": [],
        }
        for design_version in design_chat["versions"]:
            schematic_dir = Path(design_version["schematic"]).parent
            failed_attempt = schematic_dir / ".pcb-attempt-browser-diagnostic"
            failed_attempt.mkdir(exist_ok=True)
            (failed_attempt / "result.json").write_text(json.dumps({"ok": False}), encoding="utf-8")
            (failed_attempt / "drc.json").write_text(json.dumps(failed_report), encoding="utf-8")
        chat_items = store.list()
        chat_index = next(index for index, item in enumerate(chat_items) if item["id"] == design_chat_id)
        title_index = sum(item["title"] == design_chat["title"] for item in chat_items[:chat_index])
        page.locator(".cy-side .q-btn").filter(has_text=design_chat["title"]).nth(title_index).click()
        page.get_by_role("tab", name="PCB", exact=True).click()
        page.get_by_text("1 个器件镀通孔小于默认 0.30 mm 限制（U1）", exact=False).wait_for()
        diagnostic_url = page.get_by_text("下载 DRC 诊断", exact=True).get_attribute("href")
        diagnostic_response = page.request.get(f"http://127.0.0.1:8081{diagnostic_url}")
        assert diagnostic_response.status == 200
        assert diagnostic_response.json()["violations"][0]["type"] == "drill_out_of_range"
        assert not errors, errors
        result = {"ok": True, "mode": "offline mock; not model proof", "browser_errors": errors,
                  "checks": ["chat", "custom message cards", "responsive mobile layout", "design rendering",
                             "revision version", "check result", "downloads",
                             "SVG preview", "version selection", "reload", "new chat", "failure diagnostics",
                             "team opt-in", "team repair and review download",
                             "readable PCB DRC failure diagnosis and report download"]}
        (ROOT / "out/gui-offline/result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(result)
        browser.close()


if __name__ == "__main__":
    main()
