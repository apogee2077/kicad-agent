"""工具注册表与隔离执行；新增工具无需改动 NiceGUI 页面。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from chat_store import ROOT, redact, write_json


class PipelineTools:
    capabilities = {
        "design": "自然语言生成 BOM、引脚连接、原理图，并运行结构、功能断言、网表比对、ERC",
        "revise": "结合当前设计和会话上下文修改，重新生成并执行相同检查",
        "check": "重新检查当前版本的结构、功能断言和原理图 ERC；不执行 PCB DRC 或仿真",
    }

    def __init__(self):
        self.handlers = {name: self._pipeline for name in self.capabilities}

    def execute(self, action, instruction, context, directory, stage):
        return self.handlers[action](action, instruction, context, directory, stage)

    def _pipeline(self, action, instruction, context, directory: Path, stage):
        task = directory / "task.json"
        write_json(task, {"action": action, "instruction": instruction, "context": context})
        result_path = directory / "worker-result.json"
        progress_path = directory / "progress.json"
        log_path = directory / "process.log"
        environment = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with log_path.open("w", encoding="utf-8") as log:
            process = subprocess.Popen([sys.executable, str(ROOT / "workbench_worker.py"), str(task)],
                                       cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                       env=environment, creationflags=flags)
            previous = ""
            deadline = time.monotonic() + 2400
            try:
                while process.poll() is None:
                    if time.monotonic() > deadline:
                        raise TimeoutError("设计任务超过 40 分钟，已停止；可查看本轮记录")
                    if progress_path.is_file():
                        try:
                            text = json.loads(progress_path.read_text(encoding="utf-8"))["stage"]
                            if text != previous:
                                stage(text)
                                previous = text
                        except (ValueError, OSError, KeyError):
                            pass
                    time.sleep(0.35)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=15)
        # 历史 CLI 的异常可能包含端点文本；统一脱敏后向界面提供。
        log_path.write_text(redact(log_path.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
        if not result_path.is_file():
            return {"ok": False, "error": f"工具进程退出（{process.returncode}），详见 process.log"}
        result = json.loads(result_path.read_text(encoding="utf-8"))
        if process.returncode != 0:
            result["ok"] = False
        return result
