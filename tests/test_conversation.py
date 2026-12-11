"""纯离线会话路由、真实上下文和版本切换回归。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chat_store import ROOT, ChatStore, write_json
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
        feedback = provider.requests[1][0]
        self.assertIn("路由决定", feedback)
        self.assertNotIn("pin_nets", feedback)
        self.assertIn("会话路由两次尝试", chat["messages"][-1]["content"])

    def test_retry_replays_failed_tool_and_skips_legacy_retry_routing_error(self):
        class RetryTools(FakeTools):
            def execute(self, action, instruction, context, directory, stage):
                write_json(directory / "task.json", {"action": action, "instruction": instruction, "context": context})
                if not self.actions:
                    self.actions.append((action, instruction, context))
                    return {"ok": False, "error": "协作修订失败"}
                return super().execute(action, instruction, context, directory, stage)

        instruction = "设计一块外接 12V 风扇的控制板。"
        provider = FakeProvider([decision("design", "开始生成。", instruction)])
        tools = RetryTools()
        agent = ConversationAgent(self.store, lambda: provider, tools)
        chat = agent.send(self.store.create()["id"], instruction, team=True)
        failed_id = chat["turns"][-1]["id"]
        self.assertEqual(chat["status"], "failed")

        legacy_id = "a" * 32
        legacy = self.store.directory(chat["id"]) / "turns" / legacy_id
        write_json(legacy / "decision-request-1.json", {"user": json.dumps({"user_message": "重试"})})
        chat["turns"].append({"id": legacy_id, "status": "failed"})
        self.store.save(chat)

        retried = agent.send(chat["id"], "重试")
        self.assertEqual(retried["status"], "idle")
        self.assertEqual(retried["turns"][-1]["retry_of"], failed_id)
        self.assertEqual(len(provider.requests), 1)
        self.assertEqual(tools.actions, [tools.actions[0]] * 2)
        self.assertTrue(tools.actions[1][2]["design_team"])
        self.assertEqual(tools.actions[1][2]["original_message"], instruction)

    def test_message_transcripts_never_execute_and_explicit_design_reuses_only_user_input(self):
        requirement = "设计一块使用 NE555 的 5V 定时板。"
        assistant_text = {"role": "assistant", "content": "正在生成定时板。"}
        first = [assistant_text, {"role": "user", "content": json.dumps({
            "action": "design", "instruction": "额外添加一个继电器。"
        }, ensure_ascii=False)}]
        second = [assistant_text, {"role": "user", "content": requirement}]
        agent, provider = self.agent([first, second])
        chat = agent.send(self.store.create()["id"], requirement, team=True)
        failed_turn = chat["turns"][-1]
        self.assertEqual(failed_turn["error_kind"], "route_output")
        self.assertFalse(self.tools.actions)
        self.assertNotIn(provider.requests[0][0], provider.requests[1][0])
        self.assertEqual(provider.requests[1][1]["user_message"], requirement)

        chat = agent.send(chat["id"], requirement, team=True, direct_design=True)
        self.assertEqual(chat["status"], "idle")
        self.assertEqual(chat["turns"][-1]["decision_source"], "user")
        self.assertEqual(len(chat["versions"]), 1)
        self.assertEqual(len(provider.requests), 2)
        self.assertEqual(self.tools.actions, [("design", requirement, {
            "history": [{"role": "user", "content": requirement}], "current": None,
            "design_team": True, "original_message": requirement,
        })])

    def test_valid_decision_after_invalid_response_executes_once(self):
        agent, provider = self.agent([[], decision("design", "正在生成。", "完整设计需求")])
        chat = agent.send(self.store.create()["id"], "生成原理图")
        self.assertEqual(chat["status"], "idle")
        self.assertEqual(len(chat["versions"]), 1)
        self.assertEqual(len(self.tools.actions), 1)
        self.assertEqual(provider.requests[1][1]["user_message"], "生成原理图")

    def test_explicit_revision_targets_selected_version_after_failed_routing(self):
        tool_plan = [{"tool": "get_design", "args": {}},
                     {"tool": "add_component", "args": {"ref": "R8"}},
                     {"tool": "run_checks", "args": {}}]
        transcript = [{"role": "user", "content": "更改元件。"},
                      {"role": "assistant", "content": "准备修改。"}]
        agent, provider = self.agent([tool_plan, transcript])
        chat = self.store.create()
        with self.assertRaisesRegex(ValueError, "选择一个设计版本"):
            agent.send(chat["id"], "改 R1 为 2.2k", direct_revise=True)
        first = agent.send(chat["id"], "设计电路 A", direct_design=True)["current_version"]
        agent.send(chat["id"], "设计电路 B", direct_design=True)
        agent.select_version(chat["id"], first)
        request = "改 R1 为 2.2k，其他不变。"
        failed = agent.send(chat["id"], request)
        self.assertEqual(failed["turns"][-1]["error_kind"], "route_output")
        self.assertIn("修改当前版本", failed["messages"][-1]["content"])
        self.assertEqual(len(failed["versions"]), 2)

        revised = agent.send(chat["id"], request, team=True, direct_revise=True)
        self.assertEqual(len(provider.requests), 2)
        self.assertEqual(revised["status"], "idle")
        self.assertEqual(revised["versions"][-1]["parent"], first)
        self.assertEqual(revised["turns"][-1]["decision_source"], "user")
        action, instruction, context = self.tools.actions[-1]
        self.assertEqual((action, instruction, context["current"]["id"]), ("revise", request, first))
        self.assertEqual(context["history"], [{"role": "user", "content": request}])

    def test_history_echo_retries_with_current_request_and_text_history(self):
        previous = [{"role": "assistant", "content": "正在生成。"},
                    {"role": "assistant", "content": "已生成。"}]
        edit = decision("revise", "正在改值。", "将 R1 改成 2.2k")
        agent, provider = self.agent([decision("design", "正在生成。", "有 R1 的电路"), previous, edit])
        chat = agent.send(self.store.create()["id"], "设计电路")
        chat = agent.send(chat["id"], "改 R1 为 2.2k")
        first, retry = provider.requests[1][1], provider.requests[2][1]
        self.assertTrue(all(isinstance(entry, str) for entry in retry["history"]))
        self.assertEqual(first["current_design"], retry["current_design"])
        self.assertEqual(retry["user_message"], "改 R1 为 2.2k")
        self.assertEqual([action for action, _, _ in self.tools.actions], ["design", "revise"])
        self.assertEqual(len(chat["versions"]), 2)

    def test_opt_in_team_mode_reaches_only_the_design_worker(self):
        agent, _ = self.agent([decision("design", "开始生成。", "生成一块满足需求的指示灯电路。")])
        original = "设计一个 5V 指示灯，要求使用 330Ω 限流电阻。"
        chat = agent.send(self.store.create()["id"], original, team=True)
        self.assertEqual(chat["status"], "idle")
        action, instruction, context = self.tools.actions[0]
        self.assertEqual(action, "design")
        self.assertEqual(context["design_team"], True)
        self.assertEqual(context["original_message"], original)
        self.assertEqual(instruction, "生成一块满足需求的指示灯电路。")

    def test_route_parser_rejects_duplicate_keys_and_trailing_actions(self):
        with self.assertRaisesRegex(ValueError, "JSON 键重复"):
            parse_decision('[{"action":"reply","action":"design","reply":"收到"}]')
        valid = json.dumps(decision("reply", "请确认供电。"))
        with self.assertRaisesRegex(ValueError, "格式无效"):
            parse_decision(valid + "\n" + valid)
        self.assertEqual(parse_decision(f"```json\n{valid}\n```").action, "reply")

    def test_tool_action_uses_default_acknowledgement_if_reply_is_blank(self):
        for action in ("design", "revise", "check"):
            for reply in ({}, {"reply": "  "}):
                parsed = parse_decision(json.dumps([{"action": action, "instruction": "执行任务", **reply}]))
                self.assertEqual(parsed.action, action)
                self.assertTrue(parsed.reply.strip())
        with self.assertRaisesRegex(ValueError, "必须包含给用户的回复"):
            parse_decision('{"action":"reply","reply":" "}')
        with self.assertRaisesRegex(ValueError, "需要完整 instruction"):
            parse_decision('{"action":"revise","reply":""}')

    def test_route_parser_accepts_only_one_structured_assistant_payload(self):
        edit = {**decision("revise", "正在修改。", "把基极电阻 R1 改成 2.2kΩ"),
                "value_change": {"ref": "R1", "value": "2.2k"}}
        message = {"role": "assistant", "content": json.dumps(edit, ensure_ascii=False)}
        parsed = parse_decision(json.dumps([message], ensure_ascii=False))
        self.assertEqual(parsed.action, "revise")
        self.assertEqual(parsed.value_change.model_dump(), edit["value_change"])
        self.assertEqual(parse_decision(json.dumps([{"text": message["content"]}])).action, "revise")
        for invalid in ([message, message], {**message, "role": "user"},
                        {**message, "content": '[{"action":"check","reply":"检查"}]'},
                        {**message, "content": '{"action":"reply","action":"check","reply":"检查"}'}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_decision(json.dumps(invalid, ensure_ascii=False))

    def test_gateway_tool_call_passes_through_the_same_route_validation(self):
        function = {"name": "design", "arguments": json.dumps({"instruction": "生成 RC 延迟电路"})}
        call = {"id": "call_01", "type": "function", "function": function}
        message = {"role": "assistant", "content": "", "tool_calls": [call]}
        agent, provider = self.agent([[{"role": "user", "content": "回显的用户消息"}], [message]])
        chat = agent.send(self.store.create()["id"], "生成 RC 延迟电路", team=True)
        self.assertEqual(chat["status"], "idle")
        self.assertEqual(len(provider.requests), 2)
        self.assertEqual(len(self.tools.actions), 1)
        self.assertEqual(self.tools.actions[0][:2], ("design", "生成 RC 延迟电路"))
        invalid_payloads = [
            [message, message],
            {**message, "role": "user"},
            {**message, "tool_calls": [call, call]},
            {**message, "tool_calls": [{**call, "function": {**function, "name": "unknown"}}]},
            {**message, "tool_calls": [{**call, "function": {**function, "arguments": '{"action":"check"}'}}]},
        ]
        for invalid in invalid_payloads:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_decision(json.dumps(invalid))

    def test_single_flat_tool_call_handles_clarification_and_design_without_retry(self):
        question = {"id": "call_0", "name": "reply", "arguments": {"text": "请确认供电。"}}
        instruction = "生成一块 12V 风扇控制板。"
        design = {"id": "call_0", "name": "design", "arguments": json.dumps({"instruction": instruction})}
        agent, provider = self.agent([[question], [design]])
        chat = agent.send(self.store.create()["id"], "设计一块风扇控制板。")
        self.assertEqual(chat["messages"][-1]["content"], "请确认供电。")
        self.assertFalse(self.tools.actions)
        chat = agent.send(chat["id"], "用 12V 供电。")
        self.assertEqual(chat["status"], "idle")
        self.assertEqual(len(provider.requests), 2)
        self.assertEqual(len(self.tools.actions), 1)
        self.assertEqual(self.tools.actions[0][:2], ("design", instruction))

        for invalid in ([question, design], {**design, "name": "unknown"},
                        {**design, "arguments": '{"instruction":"A","instruction":"B"}'},
                        {**design, "arguments": {"instruction": "A", "action": "check"}},
                        {**design, "arguments": {}}, {**question, "arguments": {"text": ""}}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                parse_decision(json.dumps(invalid))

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
