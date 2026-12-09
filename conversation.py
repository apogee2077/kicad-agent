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
from pipeline import decode_unique_json
from providers import make_provider
from reference_board import ReferenceBoard, VALUE


class ValueChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ref: str = Field(pattern=r"^[A-Z]{1,3}\d+$")
    value: str = Field(pattern=VALUE, max_length=24)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    action: Literal["reply", "design", "revise", "check"]
    reply: str = Field(min_length=1, max_length=16000)
    instruction: str = Field(default="", max_length=24000)
    reference_board: ReferenceBoard | None = None
    value_change: ValueChange | None = None

    @model_validator(mode="after")
    def valid_instruction(self):
        if self.action in ("design", "revise") and not self.instruction.strip():
            raise ValueError("生成/修改需要完整 instruction")
        if self.reference_board is not None and self.action != "design":
            raise ValueError("reference_board 只用于生成")
        if self.value_change is not None and self.action != "revise":
            raise ValueError("value_change 只用于修改")
        return self


def parse_decision(text: str) -> Decision:
    text = text.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.IGNORECASE | re.DOTALL)
    if fenced:
        text = fenced.group(1)
    try:
        payload = decode_unique_json(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"路由 JSON 第 {exc.lineno} 行第 {exc.colno} 列格式无效：{exc.msg}") from exc
    # 一些兼容端点会把单条决定包成数组。多个元素时不选择其中任何一个。
    if isinstance(payload, list) and len(payload) == 1:
        payload = payload[0]
    if not isinstance(payload, dict):
        raise ValueError("需要一条包含 action 和 reply 的路由决定，请输出一个 JSON 对象")
    return Decision.model_validate(payload)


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

    def send(self, chat_id: str, message: str) -> dict:
        message = message.strip()
        if not message or len(message) > 16000:
            raise ValueError("请输入 1～16000 字的消息")
        lock = self._lock(chat_id)
        if not lock.acquire(blocking=False):
            raise RuntimeError("该会话已有任务正在执行")
        try:
            return self._send(chat_id, message)
        finally:
            lock.release()

    def _send(self, chat_id: str, message: str) -> dict:
        chat = self.store.load(chat_id)
        started = time.monotonic()
        turn_id = uuid4().hex
        directory = self.store.directory(chat_id) / "turns" / turn_id
        directory.mkdir(parents=True)
        turn = {"id": turn_id, "status": "running", "action": None, "started": timestamp(),
                "directory": str(directory), "error": None}
        chat["turns"].append(turn)
        chat["messages"].append({"role": "user", "content": message, "time": timestamp()})
        if chat["title"] == "新会话":
            chat["title"] = message[:26]
        chat.update(status="running", stage="正在理解需求与会话上下文")
        self.store.save(chat)

        def stage(text: str):
            chat["stage"] = redact(text[:400])
            self.store.save(chat)

        def assistant(content: str):
            chat["messages"].append({"role": "assistant", "content": redact(content),
                                     "time": timestamp(), "turn_id": turn_id})
            self.store.save(chat)

        try:
            provider = self.provider_factory()  # GUI 始终真实调用；不自动退回 fixture。
            turn["model"] = getattr(provider, "model", None)
            current = self.store.current(chat)
            design = None
            if current:
                design = json.loads(self.store.artifact(current["design"]).read_text(encoding="utf-8"))
            # 保留最初需求，并将最近 30 条消息与当前完整设计交给模型。
            history = chat["messages"][:-1]
            recent = history[-30:]
            if len(history) > 30:
                recent = history[:1] + recent
            version_context = ({key: current.get(key) for key in (
                "id", "number", "instruction", "specification", "parent", "components", "nets",
                "erc_errors", "erc_warnings", "unmatched")} if current else None)
            context = {"history": recent, "user_message": message,
                       "current_version": version_context, "current_design": design,
                       "capabilities": self.tools.capabilities}
            system = (ROOT / "prompts/conversation.md").read_text(encoding="utf-8")
            user = json.dumps(context, ensure_ascii=False)
            decision = None
            # 路由 JSON 仅允许一次格式修复，原始响应均落盘。
            for attempt in range(2):
                write_json(directory / f"decision-request-{attempt + 1}.json", {"system": system, "user": user})
                raw = provider.complete(system, user, step="conversation")
                (directory / f"decision-response-{attempt + 1}.txt").write_text(redact(raw), encoding="utf-8")
                try:
                    decision = parse_decision(raw)
                    if decision.action in ("revise", "check") and current is None:
                        raise ValueError("没有当前设计，不能修改或检查；应澄清或创建新设计")
                    break
                except ValueError as exc:
                    if attempt:
                        raise ValueError(f"会话路由两次尝试均未通过校验：{exc}") from exc
                    user = json.dumps(
                        {**context, "routing_feedback": f"上次路由决定无效：{exc}\n请重新输出一条路由决定。"},
                        ensure_ascii=False,
                    )
            turn["action"] = decision.action
            write_json(directory / "decision.json", decision.model_dump())
            assistant(decision.reply)
            if decision.action != "reply":
                stage({"design": "正在生成 BOM 与引脚连接", "revise": "正在结合当前设计执行修改",
                       "check": "正在重新检查当前设计"}[decision.action])
                tool_context = {"history": recent + [{"role": "user", "content": message}],
                                "current": current}
                if (decision.reference_board is not None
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
                else:
                    text = (f"当前版本检查完成：结构与功能断言通过；ERC **{result['erc_errors']} 错误 / "
                            f"{result['erc_warnings']} 警告**。检查记录已保存。")
                if result.get("unmatched"):
                    text += "\n\n模型报告仍未满足的要求：\n" + "\n".join(f"- {x}" for x in result["unmatched"])
                if result.get("preview_warning"):
                    text += "\n\n预览导出失败，可使用 KiCad 打开原理图。"
                text += "\n\n这些检查不等于仿真或硬件实测。"
                assistant(text)
            turn["status"] = "passed"
            chat.update(status="idle", stage="本轮完成")
        except Exception as exc:
            error = redact(str(exc))
            turn.update(status="failed", error=error)
            chat.update(status="failed", stage="本轮未完成，可调整要求后重试")
            failure = turn.get("result", {}).get("failure") or {}
            if failure.get("category") == "model_output_rejected":
                labels = {"connections": "引脚连接生成", "bom": "元件清单生成", "revise": "设计修改"}
                summary = f"{labels.get(failure['step'], failure['step'])}经过 {failure['attempts']} 次尝试仍未通过校验。"
                issues = list(dict.fromkeys(issue for entry in failure.get("issues", []) for issue in entry["issues"]))
                detail = "\n\n本轮发现的问题：\n" + "\n".join(f"- {issue[:500]}" for issue in issues)
                assistant(f"本轮未完成：{summary}{detail}\n\n尚未生成通过检查的原理图。"
                          "详细记录可在右侧“检查”页查看，可以继续补充要求后重试。")
            else:
                assistant(f"本轮未完成：{error}\n\n已保留本轮记录，可以继续补充条件或重试。")
        finally:
            turn["seconds"] = round(time.monotonic() - started, 3)
            write_json(directory / "turn.json", turn)
            self.store.save(chat)
        return chat
