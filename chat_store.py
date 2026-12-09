"""本地会话和不可变设计版本；只向 GUI 暴露受控的产物路径。"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parent


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def redact(text: str) -> str:
    secret = os.environ.get("LLM_API_KEY")
    return text.replace(secret, "[REDACTED]") if secret else text


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(redact(json.dumps(data, ensure_ascii=False, indent=2)), encoding="utf-8")
        # Windows readers can briefly hold the destination without sharing delete access.
        for delay in (0.02, 0.05, 0.1, None):
            try:
                temporary.replace(path)
                break
            except PermissionError as exc:
                if delay is None or getattr(exc, "winerror", None) not in (5, 32, 33):
                    raise
                time.sleep(delay)
    finally:
        temporary.unlink(missing_ok=True)


class ChatStore:
    def __init__(self, root: Path | None = None):
        self.root = (root or ROOT / "out/chats").resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def directory(self, chat_id: str) -> Path:
        if not re.fullmatch(r"[a-f0-9]{32}", chat_id):
            raise ValueError("无效的会话编号")
        return self.root / chat_id

    def create(self) -> dict:
        now = timestamp()
        chat = {"id": uuid4().hex, "title": "新会话", "created": now, "updated": now,
                "messages": [], "versions": [], "current_version": None,
                "turns": [], "status": "idle", "stage": "准备就绪"}
        self.save(chat)
        return chat

    def save(self, chat: dict) -> None:
        with self._lock:
            chat["updated"] = timestamp()
            write_json(self.directory(chat["id"]) / "session.json", chat)

    def load(self, chat_id: str) -> dict:
        with self._lock:
            return json.loads((self.directory(chat_id) / "session.json").read_text(encoding="utf-8"))

    def list(self) -> list[dict]:
        chats = []
        with self._lock:
            for path in self.root.glob("*/session.json"):
                try:
                    chat = self.load(path.parent.name)
                    chats.append({k: chat[k] for k in ("id", "title", "updated", "status")})
                except (OSError, ValueError, KeyError):
                    continue
        return sorted(chats, key=lambda c: c["updated"], reverse=True)

    def artifact(self, path: str | Path) -> Path:
        resolved = Path(path).resolve()
        if not resolved.is_relative_to(self.root) or not resolved.is_file():
            raise ValueError("产物不存在或不属于会话目录")
        return resolved

    def current(self, chat: dict) -> dict | None:
        return next((v for v in chat["versions"] if v["id"] == chat["current_version"]), None)

    def select_version(self, chat_id: str, version_id: str) -> dict:
        with self._lock:
            chat = self.load(chat_id)
            if chat["status"] == "running":
                raise RuntimeError("当前任务结束后才能切换版本")
            if not any(v["id"] == version_id for v in chat["versions"]):
                raise ValueError("版本不存在")
            chat["current_version"] = version_id
            self.save(chat)
            return chat

    def recover(self) -> None:
        """服务重启后，不把上一次中断的任务永久显示为运行中。"""
        for entry in self.list():
            if entry["status"] == "running":
                chat = self.load(entry["id"])
                chat.update(status="interrupted", stage="上次任务因服务关闭中断，可重新发送要求")
                if chat["turns"] and chat["turns"][-1]["status"] == "running":
                    chat["turns"][-1]["status"] = "interrupted"
                chat["messages"].append({"role": "assistant", "content": chat["stage"], "time": timestamp()})
                self.save(chat)
