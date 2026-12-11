"""会话式 Agent：LLM 决策与工具执行分离，界面不参与电路判断。"""
from __future__ import annotations

import json
import re
import threading
import time
from typing import Literal
from uuid import uuid4

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, model_validator

from chat_store import ROOT, ChatStore, redact, timestamp, write_json
from pipeline import decode_model_reply, decode_unique_json
from providers import make_provider
from reference_board import ReferenceBoard, VALUE


class RouteOutputError(ValueError):
    """The router exhausted its format retry without a usable decision."""


RETRY_MESSAGE = re.compile(r"(?:重试(?:一下)?|再试一次)[。！!]*")


ROUTE_RETRY_PROMPT = """你为电路设计工作台选择一项操作。只输出一个以 { 开头、以 } 结束的 JSON 对象。
示例：{"action":"reply","reply":"请确认电源电压。","instruction":""}
判断 user_message，history 仅供参考，current_design 是当前版本的事实。
问题、讨论或缺少必要条件时选 reply，明确要求设计新电路时选 design。
有当前设计且明确要求修改时选 revise，要求重新检查时选 check。
design 或 revise 必须在 instruction 写出用户提出或确认的完整要求。
reply 写给用户。工具执行前使用将来时。用户只补充条件时，结合历史决定动作。
你只选择动作，不提出器件、接线或工具操作清单，也不复述输入或历史消息。
只有用户明确要求复现预设样板时，design 可带 reference_board。直接按示例字段返回决策。"""


def is_clarification_reply(content: str) -> bool:
    """识别路由阶段中确实在请求用户补充信息的回复。"""
    asks_for_input = re.search(
        r"(?:请问|请确认|请提供|请补充|请告诉|能否|是否|可以告诉|还需要|需要你|方便说明|告诉我)",
        content,
    )
    return bool(asks_for_input and re.search(r"[？?。]", content))


class ValueChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ref: str = Field(pattern=r"^[A-Z]{1,3}\d+$")
    value: str = Field(pattern=VALUE, max_length=24)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    action: Literal["reply", "design", "revise", "check"]
    reply: str = Field(default="", max_length=16000)
    instruction: str = Field(default="", max_length=24000)
    reference_board: ReferenceBoard | None = None
    value_change: ValueChange | None = None

    @model_validator(mode="after")
    def valid_instruction(self):
        if not self.reply.strip():
            if self.action == "reply":
                raise ValueError("对话或澄清必须包含给用户的回复")
            self.reply = {
                "design": "开始按本轮需求生成原理图。",
                "revise": "开始按本轮要求修改选中的设计版本。",
                "check": "开始重新检查选中的设计版本。",
            }[self.action]
        if self.action in ("design", "revise") and not self.instruction.strip():
            raise ValueError("生成/修改需要完整 instruction")
        if self.reference_board is not None and self.action != "design":
            raise ValueError("reference_board 只用于生成")
        if self.value_change is not None and self.action != "revise":
            raise ValueError("value_change 只用于修改")
        return self


def _decision_from_tool_call(action: str, arguments: dict) -> Decision:
    if action == "reply":
        if arguments.keys() != {"text"}:
            raise ValueError("路由回复仅接受 text 参数")
        return Decision.model_validate({"action": "reply", "reply": arguments["text"]})
    replies = {"design": "开始生成原理图。", "revise": "开始修改当前原理图。", "check": "开始检查当前原理图。"}
    if action not in replies:
        raise ValueError("路由工具动作无效")
    if not arguments.keys() <= {"instruction", "reference_board", "value_change"}:
        raise ValueError("路由工具调用包含无效的参数字段")
    return Decision.model_validate({"action": action, "reply": replies[action], **arguments})


def _parse_assistant_tool_call(payload: dict) -> Decision:
    calls = payload["tool_calls"]
    if (payload.keys() != {"role", "content", "tool_calls"} or payload["role"] != "assistant"
            or payload["content"] not in (None, "") or not isinstance(calls, list) or len(calls) != 1):
        raise ValueError("路由包装必须只包含助手的一次工具调用")
    call = calls[0]
    if (not isinstance(call, dict) or call.keys() != {"id", "type", "function"}
            or call["type"] != "function" or not isinstance(call["id"], str)):
        raise ValueError("路由工具调用的格式无效")
    function = call["function"]
    if not isinstance(function, dict) or function.keys() != {"name", "arguments"}:
        raise ValueError("路由工具调用缺少名称或参数")
    action = function["name"]
    if action not in ("design", "revise", "check") or not isinstance(function["arguments"], str):
        raise ValueError("路由只接受已注册的生成、修改和检查动作及其 JSON 参数")
    arguments = decode_unique_json(function["arguments"])
    if not isinstance(arguments, dict):
        raise ValueError("路由工具参数必须是一个 JSON 对象")
    return _decision_from_tool_call(action, arguments)


def parse_decision(text: str) -> Decision:
    try:
        payload = decode_model_reply(text)
        # 一些兼容端点会把单条决定包成数组。多个元素时不选择其中任何一个。
        if isinstance(payload, list) and len(payload) == 1:
            payload = payload[0]
        if not isinstance(payload, dict):
            raise ValueError("需要一条包含 action 和 reply 的路由决定，请输出一个 JSON 对象")
        if "tool_calls" in payload:
            return _parse_assistant_tool_call(payload)
        if payload.keys() == {"id", "name", "arguments"}:
            call_id, action, arguments = payload["id"], payload["name"], payload["arguments"]
            if not isinstance(call_id, str) or not call_id.strip() or not isinstance(action, str):
                raise ValueError("路由工具调用缺少有效的编号或动作")
            if isinstance(arguments, str):
                arguments = decode_unique_json(arguments)
            if not isinstance(arguments, dict):
                raise ValueError("路由工具参数必须是一个 JSON 对象")
            return _decision_from_tool_call(action, arguments)
        return Decision.model_validate(payload)
    except json.JSONDecodeError as exc:
        raise ValueError(f"路由 JSON 第 {exc.lineno} 行第 {exc.colno} 列格式无效：{exc.msg}") from exc


class ConversationAgent:
    def __init__(self, store: ChatStore | None = None, provider_factory=None, tools=None):
        load_dotenv(ROOT / ".env")
        self.store = store or ChatStore()
        self.provider_factory = provider_factory or (lambda: make_provider("openai"))
        if tools is None:
            from workbench_tools import PipelineTools
            tools = PipelineTools()
        self.tools = tools
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def _lock(self, chat_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(chat_id, threading.Lock())

    def busy(self, chat_id: str) -> bool:
        return self._lock(chat_id).locked()

    def select_version(self, chat_id: str, version_id: str):
        lock = self._lock(chat_id)
        if not lock.acquire(blocking=False):
            raise RuntimeError("当前任务结束后才能切换版本")
        try:
            return self.store.select_version(chat_id, version_id)
        finally:
            lock.release()

    def send(self, chat_id: str, message: str, team: bool = False, *, direct_design: bool = False,
             direct_revise: bool = False) -> dict:
        message = message.strip()
        if not message or len(message) > 16000:
            raise ValueError("请输入 1～16000 字的消息")
        if direct_design and direct_revise:
            raise ValueError("每次提交只能选择生成或修改")
        lock = self._lock(chat_id)
        if not lock.acquire(blocking=False):
            raise RuntimeError("该会话已有任务正在执行")
        try:
            if direct_revise and self.store.current(self.store.load(chat_id)) is None:
                raise ValueError("请先生成或选择一个设计版本")
            return self._send(chat_id, message, team, direct_design, direct_revise)
        finally:
            lock.release()

    def _route(self, context: dict, directory, provider) -> Decision:
        system = (ROOT / "prompts/conversation.md").read_text(encoding="utf-8")
        for attempt in (1, 2):
            user = json.dumps(context, ensure_ascii=False)
            write_json(directory / f"decision-request-{attempt}.json", {"system": system, "user": user})
            raw = provider.complete(system, user, step="conversation")
            (directory / f"decision-response-{attempt}.txt").write_text(redact(raw), encoding="utf-8")
            try:
                decision = parse_decision(raw)
                if decision.action in ("revise", "check") and context["current_version"] is None:
                    raise ValueError("没有当前设计，不能修改或检查；应澄清或创建新设计")
                return decision
            except ValueError as exc:
                if attempt == 2:
                    raise RouteOutputError(f"会话路由两次尝试均未通过校验：{exc}") from exc
                context = {**context, "history": [
                    f"{'用户' if entry['role'] == 'user' else '助手'}：{entry['content']}"
                    for entry in context["history"]
                ]}
                system = ROUTE_RETRY_PROMPT + f"\n上次路由决定未通过校验：{exc}"

    def _retry_task(self, chat: dict, current: dict | None) -> tuple[str, dict] | None:
        for previous in reversed(chat["turns"][:-1]):
            if previous["status"] not in ("failed", "interrupted"):
                return None
            directory = self.store.directory(chat["id"]) / "turns" / previous["id"]
            task_file = directory / "task.json"
            if task_file.is_file():
                task = json.loads(task_file.read_text(encoding="utf-8"))
                if task["action"] in ("revise", "check"):
                    prior = task["context"].get("current")
                    if current is None or prior is None or current["id"] != prior["id"]:
                        raise ValueError("上次失败的任务针对另一个设计版本，请切回该版本后重试。")
                return previous["id"], task
            if previous.get("retry_requested"):
                continue
            # 兼容旧会话中「重试」本身又卡在路由的记录。
            request_file = directory / "decision-request-1.json"
            if not request_file.is_file():
                return None
            request = json.loads(request_file.read_text(encoding="utf-8"))
            if not RETRY_MESSAGE.fullmatch(json.loads(request["user"])["user_message"]):
                return None
        return None

    def _send(self, chat_id: str, message: str, team: bool, direct_design: bool, direct_revise: bool) -> dict:
        chat = self.store.load(chat_id)
        started = time.monotonic()
        turn_id = uuid4().hex
        directory = self.store.directory(chat_id) / "turns" / turn_id
        directory.mkdir(parents=True)
        turn = {"id": turn_id, "status": "running", "action": None, "started": timestamp(),
                "directory": str(directory), "error": None}
        if not (direct_design or direct_revise) and RETRY_MESSAGE.fullmatch(message):
            turn["retry_requested"] = True
        chat["turns"].append(turn)
        chat["messages"].append({"role": "user", "content": message, "time": timestamp(),
                                 "kind": "prompt"})
        if chat["title"] == "新会话":
            chat["title"] = message[:26]
        chat.update(status="running", stage="正在理解需求与会话上下文")
        self.store.save(chat)

        def stage(text: str):
            chat["stage"] = redact(text[:400])
            self.store.save(chat)

        def assistant(content: str, kind: str = "response"):
            chat["messages"].append({"role": "assistant", "content": redact(content),
                                     "time": timestamp(), "turn_id": turn_id, "kind": kind})
            self.store.save(chat)

        try:
            current = self.store.current(chat)
            # 保留最初需求，并将最近 30 条消息与当前完整设计交给模型。
            history = chat["messages"][:-1]
            recent = history[-30:]
            if len(history) > 30:
                recent = history[:1] + recent
            retry = self._retry_task(chat, current) if turn.get("retry_requested") else None
            if retry:
                turn["decision_source"] = "retry"
                turn["retry_of"], task = retry
                decision = Decision(action=task["action"], instruction=task["instruction"])
            elif direct_design:
                turn["decision_source"] = "user"
                recent, current = [], None
                decision = Decision(action="design", reply="开始按本轮需求生成原理图。", instruction=message)
            elif direct_revise:
                turn["decision_source"] = "user"
                recent = []
                decision = Decision(action="revise", instruction=message)
            else:
                provider = self.provider_factory()
                turn["model"] = getattr(provider, "model", None)
                design = json.loads(self.store.artifact(current["design"]).read_text(encoding="utf-8")) if current else None
                version_context = ({key: current.get(key) for key in (
                    "id", "number", "instruction", "specification", "parent", "components", "nets",
                    "erc_errors", "erc_warnings", "unmatched")} if current else None)
                context = {"user_message": message, "history": recent, "current_version": version_context,
                           "current_design": design, "capabilities": self.tools.capabilities}
                decision = self._route(context, directory, provider)
            turn["action"] = decision.action
            write_json(directory / "decision.json", decision.model_dump())
            reply_kind = "clarification" if decision.action == "reply" and is_clarification_reply(
                decision.reply) else "response"
            assistant(decision.reply, reply_kind)
            if decision.action != "reply":
                stage({"design": "正在生成 BOM 与引脚连接", "revise": "正在结合当前设计执行修改",
                       "check": "正在重新检查当前设计"}[decision.action])
                if retry:
                    tool_context = task["context"]
                else:
                    tool_context = {"history": recent + [{"role": "user", "content": message}],
                                    "current": current}
                    if team and decision.action == "design":
                        tool_context["design_team"] = True
                        tool_context["original_message"] = message
                    elif (decision.reference_board is not None
                            and re.search(r"(?:复现|重现|使用).{0,20}(?:预设|样板)", message)):
                        tool_context["reference_board"] = decision.reference_board.model_dump()
                    if decision.value_change is not None:
                        tool_context["value_change"] = decision.value_change.model_dump()
                result = self.tools.execute(decision.action, decision.instruction, tool_context, directory, stage)
                write_json(directory / "tool-result.json", result)
                turn["result"] = result
                if not result.get("ok"):
                    raise RuntimeError(result.get("error") or "工具执行失败，详见本轮记录")
                if decision.action in ("design", "revise"):
                    # 只有所有检查成功后才更新当前版本；失败文件留在该轮目录。
                    self.store.artifact(result["design"])
                    self.store.artifact(result["schematic"])
                    version = {"id": uuid4().hex, "number": len(chat["versions"]) + 1,
                               "created": timestamp(), "instruction": decision.instruction,
                               "parent": current["id"] if current and decision.action == "revise" else None,
                               "specification": (current.get("specification", "") + "\n修改：" + decision.instruction)
                               if current and decision.action == "revise" else decision.instruction,
                               **result}
                    chat["versions"].append(version)
                    chat["current_version"] = version["id"]
                    turn["version"] = version["id"]
                    verb = "生成" if decision.action == "design" else "修改"
                    text = (f"{verb}完成，已保存为版本 {version['number']}。\n\n"
                            f"器件 **{result['components']}** 个，网络 **{result['nets']}** 个；"
                            f"结构与功能断言、网表连通性比对通过；ERC **{result['erc_errors']} 错误 / "
                            f"{result['erc_warnings']} 警告**。\n\n可在右侧查看结果、打开 KiCad，或继续提出修改。")
                    if result.get("team_report"):
                        text += "\n\n多 Agent 审查已通过，可在“检查”页查看逐项依据。"
                else:
                    text = (f"当前版本检查完成：结构、功能断言和网表比对通过。ERC **{result['erc_errors']} 错误 / "
                            f"{result['erc_warnings']} 警告**。检查记录已保存。")
                if result.get("unmatched"):
                    text += "\n\n模型报告仍未满足的要求：\n" + "\n".join(f"- {x}" for x in result["unmatched"])
                if result.get("preview_warning"):
                    text += "\n\n预览导出失败，可使用 KiCad 打开原理图。"
                text += "\n\n这些检查不等于仿真或硬件实测。"
                assistant(text, "result")
            turn["status"] = "passed"
            chat.update(status="idle", stage="本轮完成")
        except Exception as exc:
            error = redact(str(exc))
            turn.update(status="failed", error=error)
            chat.update(status="failed", stage="本轮未完成，可调整要求后重试")
            failure = turn.get("result", {}).get("failure") or {}
            if isinstance(exc, RouteOutputError):
                turn["error_kind"] = "route_output"
                hint = ("要修改已有设计，可使用「修改当前版本」。" if self.store.current(chat) else
                        "如果输入是完整的新电路需求，可点击「直接生成原理图」。")
                assistant(f"本轮未完成：{error}\n\n本轮输入已保留。"
                          + hint, "error")
            elif failure.get("category") == "model_output_rejected":
                labels = {"connections": "引脚连接生成", "bom": "元件清单生成", "bom-replan": "元件清单复核", "revise": "设计修改",
                          "team-analysis": "需求分析", "team-review-1": "首次审查",
                          "team-repair": "协作修订", "team-review-2": "复审"}
                summary = f"{labels.get(failure['step'], failure['step'])}经过 {failure['attempts']} 次尝试仍未通过校验。"
                issues = list(dict.fromkeys(issue for entry in failure.get("issues", []) for issue in entry["issues"]))
                detail = "\n\n本轮发现的问题：\n" + "\n".join(f"- {issue[:500]}" for issue in issues)
                assistant(f"本轮未完成：{summary}{detail}\n\n尚未生成通过检查的原理图。"
                          "详细记录可在右侧“检查”页查看，可以继续补充要求后重试。", "error")
            else:
                assistant(f"本轮未完成：{error}\n\n已保留本轮记录，可以继续补充条件或重试。", "error")
        finally:
            turn["seconds"] = round(time.monotonic() - started, 3)
            write_json(directory / "turn.json", turn)
            self.store.save(chat)
        return chat
