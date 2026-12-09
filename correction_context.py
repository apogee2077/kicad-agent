"""Adapted from Circuitron's CorrectionContext (MIT).

Copyright (c) 2025 Shaurya Sethi
Upstream: Shaurya-Sethi/circuitron, commit 6e2be932deab505464b62e1981eec55c997e8859
Path: circuitron/correction_context.py; license: third_party/Circuitron-LICENSE

本项目改造：移除代理 SDK/CodeValidationOutput 依赖，以字符串反馈记录每步历史；
重复错误只提示，不提前终止，避免把相同类别但正在改进的电路过早拒绝。
磁盘留档由 run_log.py 负责。未移植上游基于代理文本接受 ERC warning 的行为。
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class CorrectionContext:
    validation_attempts: int = 0
    validation_issues_history: list[dict] = field(default_factory=list)

    def add_validation_attempt(self, issues: list[str]) -> None:
        self.validation_attempts += 1
        self.validation_issues_history.append({
            "attempt": self.validation_attempts, "issues": list(issues),
        })

    def repeated_failure(self) -> bool:
        history = self.validation_issues_history
        return len(history) >= 2 and history[-1]["issues"] == history[-2]["issues"]

    def feedback(self) -> str:
        if not self.validation_issues_history:
            return ""
        latest = self.validation_issues_history[-1]
        repeat = "\n同一问题已连续出现，请重新检查引脚归属与拓扑，不要只改网络名称。" if self.repeated_failure() else ""
        prior = list(dict.fromkeys(issue for entry in self.validation_issues_history[:-1]
                                   for issue in entry["issues"] if issue not in latest["issues"]))
        history = ("\n之前还发现过以下问题，修复语法后仍须逐项检查：\n" + "\n".join(prior[-3:])) if prior else ""
        return "\n".join(latest["issues"]) + repeat + history
