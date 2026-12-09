"""纯离线会话路由、真实上下文和版本切换回归。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chat_store import ROOT, ChatStore
from conversation import ConversationAgent, parse_decision


class FakeProvider:
    model = "offline-router-fixture"

    def __init__(self, decisions):
        self.decisions = iter(decisions)
        self.requests = []

    def complete(self, system, user, *, step):
        self.requests.append((system, json.loads(user)))
        return json.dumps(next(self.decisions), ensure_ascii=False)


class FakeTools:
    capabilities = {"design": "fake design", "revise": "fake revise", "check": "fake check"}

    def __init__(self):
        self.actions = []

    def execute(self, action, instruction, context, directory, stage):
        self.actions.append((action, instruction, context))
        design = directory / "design.json"
        schematic = directory / "design.kicad_sch"
        design.write_text(json.dumps({"bom": [], "nets": []}), encoding="utf-8")
        schematic.write_text("schematic", encoding="utf-8")
        return {"ok": True, "design": str(design), "schematic": str(schematic),
                "netlist": str(design), "report": str(design), "previews": [],
                "components": 0, "nets": 0, "erc_errors": 0, "erc_warnings": 0}


def decision(action, reply, instruction=""):
    return {"action": action, "reply": reply, "instruction": instruction}


class ConversationTests(unittest.TestCase):
    def setUp(self):
        (ROOT / "out").mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "out")
        self.store = ChatStore(Path(self.temp.name) / "chats")
        self.tools = FakeTools()

    def tearDown(self):
        self.temp.cleanup()

    def agent(self, decisions):
        provider = FakeProvider(decisions)
        return ConversationAgent(self.store, lambda: provider, self.tools), provider

    def test_question_does_not_invoke_design_tool(self):
        agent, _ = self.agent([decision("reply", "先根据负载电流选择限流电阻。")])
        chat = self.store.create()
        result = agent.send(chat["id"], "LED 限流电阻应该怎么选？")
        self.assertEqual(result["status"], "idle")
        self.assertEqual(self.tools.actions, [])
        self.assertEqual(result["messages"][-1]["content"], "先根据负载电流选择限流电阻。")

    def test_clarification_then_confirmed_usb_design(self):
        instruction = "设计 Arduino 最小系统板，由板载 USB 转串口供电与下载。"
        route = decision("design", "按确认的 USB 供电和下载要求生成。", instruction)
        route["reference_board"] = {"power": "usb_micro_b_ch340c"}
        agent, provider = self.agent([
            decision("reply", "请确认供电方式和是否要求板载 USB 下载。"),
            [route],
        ])
        initial = "设计一块 Arduino 最小系统板"
        confirmation = "板载 USB 转串口用于下载和供电。"
        chat = agent.send(self.store.create()["id"], initial)
        self.assertEqual(chat["status"], "idle")
        self.assertFalse(self.tools.actions)
        chat = agent.send(chat["id"], confirmation)
        self.assertEqual(len(chat["versions"]), 1)
        action, received, context = self.tools.actions[0]
        self.assertEqual((action, received), ("design", instruction))
        self.assertNotIn("reference_board", context)
        self.assertEqual(len(provider.requests), 2)
        second_request = provider.requests[1][1]
        self.assertEqual(second_request["history"][0]["content"], initial)
        self.assertEqual(second_request["user_message"], confirmation)

    def test_retry_uses_route_feedback_and_never_selects_between_actions(self):
        ambiguous = [decision("design", "生成 A", "A"), decision("design", "生成 B", "B")]
        role_message = [{"role": "assistant", "content": "开始生成。"}]
        agent, provider = self.agent([ambiguous, role_message])
        chat = agent.send(self.store.create()["id"], "生成原理图")
        self.assertEqual(chat["status"], "failed")
        self.assertFalse(self.tools.actions)
        self.assertIsNone(chat["turns"][-1]["action"])
        feedback = provider.requests[1][1]["routing_feedback"]
        self.assertIn("路由决定", feedback)
        self.assertNotIn("pin_nets", feedback)
        self.assertIn("会话路由两次尝试", chat["messages"][-1]["content"])

    def test_valid_decision_after_invalid_response_executes_once(self):
        agent, provider = self.agent([[], decision("design", "正在生成。", "完整设计需求")])
        chat = agent.send(self.store.create()["id"], "生成原理图")
        self.assertEqual(chat["status"], "idle")
        self.assertEqual(len(chat["versions"]), 1)
        self.assertEqual(len(self.tools.actions), 1)
        self.assertEqual(provider.requests[1][1]["user_message"], "生成原理图")

    def test_route_parser_rejects_duplicate_keys_and_trailing_actions(self):
        with self.assertRaisesRegex(ValueError, "JSON 键重复"):
            parse_decision('[{"action":"reply","action":"design","reply":"收到"}]')
        valid = json.dumps(decision("reply", "请确认供电。"))
        with self.assertRaisesRegex(ValueError, "格式无效"):
            parse_decision(valid + "\n" + valid)
        self.assertEqual(parse_decision(f"```json\n{valid}\n```").action, "reply")

    def test_checked_board_and_value_change_parameters_reach_the_tools(self):
        route = decision("design", "开始生成。", "外部 5V 的 ATmega328P 最小系统")
        route["reference_board"] = {}
        edit = decision("revise", "修改 R1。", "将 R1 改成 4.7k")
        edit["value_change"] = {"ref": "R1", "value": "4.7k"}
        agent, _ = self.agent([route, edit])
        chat = agent.send(self.store.create()["id"], "复现外部 5V 的 ATmega328P 预设样板")
        plan = self.tools.actions[0][2]["reference_board"]
        self.assertEqual(plan["reset_pullup"], "10k")
        self.assertFalse(plan["power_led"])
        agent.send(chat["id"], "将 R1 改成 4.7k")
        self.assertEqual(self.tools.actions[1][2]["value_change"], edit["value_change"])

    def test_free_form_design_then_follow_up_revision_has_full_history_and_current_version(self):
        agent, provider = self.agent([
            decision("design", "我会先按这些供电和传感器要求生成电路。", "设计 5V 供电的温湿度记录器，接 SHT31 和 OLED。"),
            decision("revise", "我会按你的要求修改并重新检查。", "把当前设计的 OLED 换成 I2C 128x64 SSD1306，其他保持不变。"),
        ])
        chat = self.store.create()
        first = agent.send(chat["id"], "设计一个温湿度记录器")
        first_version = first["current_version"]
        second = agent.send(chat["id"], "补充要求：使用 5V、SHT31 和 OLED")
        self.assertEqual(second["status"], "idle")
        self.assertEqual(len(second["versions"]), 2)
        self.assertEqual(self.tools.actions[0][0], "design")
        self.assertEqual(self.tools.actions[1][0], "revise")
        self.assertEqual(self.tools.actions[1][2]["current"]["id"], first_version)
        self.assertEqual(provider.requests[1][1]["history"][-1]["role"], "assistant")
        self.assertEqual(provider.requests[1][1]["current_version"]["id"], first_version)
        self.assertTrue(Path(second["versions"][1]["schematic"]).is_file())

    def test_failed_modification_preserves_existing_current_version(self):
        class FailedTool(FakeTools):
            def execute(self, action, instruction, context, directory, stage):
                if action == "design":
                    return super().execute(action, instruction, context, directory, stage)
                return {"ok": False, "error": "ERC failed"}

        provider = FakeProvider([decision("design", "开始生成。", "new design"),
                                 decision("revise", "开始修改。", "change R1")])
        agent = ConversationAgent(self.store, lambda: provider, FailedTool())
        chat = self.store.create()
        chat = agent.send(chat["id"], "设计一个电路")
        current = chat["current_version"]
        chat = agent.send(chat["id"], "修改电阻")
        self.assertEqual(chat["status"], "failed")
        self.assertEqual(chat["current_version"], current)
        self.assertEqual(len(chat["versions"]), 1)

    def test_version_rollback_rejects_running_and_bad_paths(self):
        agent, _ = self.agent([decision("design", "开始生成。", "first design")])
        chat = self.store.create()
        chat = agent.send(chat["id"], "设计一个电路")
        version = chat["versions"][0]
        with self.assertRaises(ValueError):
            self.store.artifact(Path(self.temp.name) / "outside.json")
        chat["status"] = "running"
        self.store.save(chat)
        with self.assertRaises(RuntimeError):
            agent.select_version(chat["id"], version["id"])

    def test_select_old_version_becomes_revision_parent(self):
        agent, provider = self.agent([
            decision("design", "生成。", "version one"),
            decision("revise", "修改。", "version two"),
            decision("revise", "从旧版继续。", "branch from version one"),
        ])
        chat = agent.send(self.store.create()["id"], "设计")
        original = chat["current_version"]
        chat = agent.send(chat["id"], "修改")
        agent.select_version(chat["id"], original)
        chat = agent.send(chat["id"], "回到最初版本再改")
        self.assertEqual(chat["versions"][-1]["parent"], original)
        self.assertEqual(provider.requests[-1][1]["current_version"]["id"], original)

    def test_missing_model_key_is_failure_not_a_fixture_design(self):
        def fail():
            raise RuntimeError("缺少 LLM_API_KEY")
        agent = ConversationAgent(self.store, fail, self.tools)
        chat = agent.send(self.store.create()["id"], "设计新电路")
        self.assertEqual(chat["status"], "failed")
        self.assertFalse(chat["versions"])
        self.assertIn("LLM_API_KEY", chat["messages"][-1]["content"])

    def test_restart_marks_unfinished_turn_interrupted(self):
        chat = self.store.create()
        chat.update(status="running", stage="running")
        chat["turns"].append({"status": "running"})
        self.store.save(chat)
        self.store.recover()
        restored = self.store.load(chat["id"])
        self.assertEqual(restored["status"], "interrupted")
        self.assertEqual(restored["turns"][-1]["status"], "interrupted")

    def test_tool_failure_explains_earlier_circuit_and_later_json_errors(self):
        class FailedTool(FakeTools):
            def execute(self, *args):
                return {"ok": False, "error": "last JSON error", "failure": {
                    "category": "model_output_rejected", "step": "connections", "attempts": 5,
                    "issues": [{"attempt": 1, "issues": ["晶振连接错误"]},
                               {"attempt": 5, "issues": ["JSON 语法错误"]}]}}
        provider = FakeProvider([decision("design", "开始生成。", "complete design")])
        agent = ConversationAgent(self.store, lambda: provider, FailedTool())
        chat = agent.send(self.store.create()["id"], "设计电路")
        content = chat["messages"][-1]["content"]
        for text in ("5 次尝试", "晶振连接错误", "JSON 语法错误", "尚未生成"):
            self.assertIn(text, content)
        self.assertNotIn("RuntimeError:", content)


if __name__ == "__main__":
    unittest.main()
