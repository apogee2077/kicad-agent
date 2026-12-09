"""每次 CLI 运行的独立实验记录；不保存密钥或 HTTP 头。"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


class RunLog:
    def __init__(self, command: str, request: str, provider, *, root: Path = Path("out/runs")):
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        self.path = root / f"{stamp}-{command}-{uuid4().hex[:6]}"
        self.path.mkdir(parents=True)
        self.started = time.monotonic()
        self.secrets = tuple(s for s in [getattr(provider, "api_key", None)] if s)
        self.attempt_path: Path | None = None
        try:
            commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL).strip()
            dirty = bool(subprocess.check_output(["git", "status", "--porcelain"], text=True))
        except (OSError, subprocess.CalledProcessError):
            commit, dirty = None, None
        self.data = {
            "command": command, "request": request, "started_utc": stamp,
            "provider": provider.name, "model": getattr(provider, "model", None),
            "temperature": getattr(provider, "temperature", None),
            "json_mode": getattr(provider, "json_mode", None),
            "code_commit": commit, "working_tree_dirty": dirty,
            "status": "running", "erc": "not_run", "attempts": [], "checks": [],
        }
        self.flush()

    def redact(self, text: str) -> str:
        for secret in self.secrets:
            text = text.replace(secret, "[REDACTED]")
        return text

    def write_json(self, path: Path, data) -> None:
        path.write_text(self.redact(json.dumps(data, ensure_ascii=False, indent=2)), encoding="utf-8")

    def flush(self) -> None:
        self.write_json(self.path / "run.json", self.data)

    def start_attempt(self, step: str, attempt: int, system: str, user: str) -> None:
        self.attempt_path = self.path / f"{step}-{attempt:02d}"
        self.attempt_path.mkdir()
        self.write_json(self.attempt_path / "request.json", {"system": system, "user": user})
        self.data["attempts"].append({"step": step, "attempt": attempt, "status": "running"})
        self.flush()

    def response(self, raw: str) -> None:
        (self.attempt_path / "response.txt").write_text(self.redact(raw), encoding="utf-8")

    def end_attempt(self, status: str, seconds: float, error: str | None = None) -> None:
        result = self.data["attempts"][-1]
        result.update(status=status, seconds=round(seconds, 3), error=error)
        self.write_json(self.attempt_path / "result.json", result)
        self.flush()

    def check(self, name: str, status: str, **details) -> None:
        self.data["checks"].append({"name": name, "status": status, **details})
        if name == "erc":
            self.data["erc"] = status
        self.flush()

    def artifact(self, source: Path, name: str | None = None) -> None:
        destination = self.path / (name or source.name)
        if source.resolve() != destination.resolve():
            shutil.copy2(source, destination)

    def finish(self, rc: int, error: str | None = None) -> None:
        self.data.update(status="passed" if rc == 0 else "failed", exit_code=rc,
                         seconds=round(time.monotonic() - self.started, 3), error=error)
        self.flush()
