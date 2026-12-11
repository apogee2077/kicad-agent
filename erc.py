"""erc.py — 把 KiCad 自带的 ERC 拉进闭环，当作电气裁判。

为什么要用 ERC 而不是继续手写规则
--------------------------------
手写规则的问题是「只覆盖你想得到的」：引脚重复、漏接、地脚接错网，都是
先出过事故才补上的。而 ERC 是 KiCad 自带的、针对**所有**器件的电气规则
检查器，它一次覆盖悬空引脚、电源未驱动、多个电源输出冲突、引脚类型不兼容
等等——这些知识本来就不该由我们重新实现一遍。

关键事实：`erc` 在代码里**从来没有被调用过**。`out/light_alarm-erc.json`
是当初手工跑的一次性报告。也就是说校验链条上一直缺这一环，只是没人发现。

实测基线（KiCad 10.0.6）
------------------------
已知能用的两块板子，`--severity-error` 下都是 **0 条违规**：

    out/light_alarm.kicad_sch  -> 发现 0 条违规项
    out/design.kicad_sch       -> 发现 0 条违规项

所以它可以安全地当作门禁：好设计不会被误杀。

边界
----
ERC 判的是**电气合法性**，不是**功能正确性**。它不会告诉你"LED 该串电阻"，
也不会知道"GND 脚接到 +3V3"是错的（对 ERC 来说那只是一个有驱动的网络）。
前者靠断言，后者靠 pin_rules。三者互补，谁都替代不了谁。
"""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

from kicad_env import KiCadNotFound, kicad_cli

__all__ = ["available", "run_erc", "erc_for_design", "ErcExecutionError"]

#: 单次 ERC 的超时（秒）。大板的 ERC 会比小板慢，但一般远小于这个值。
TIMEOUT = 180


class ErcExecutionError(RuntimeError):
    """ERC 工具未执行成功；不能作为电路违规反馈给模型，也不能当成通过。"""


def available() -> bool:
    """KiCad 命令行是否可用（离线 fixture 模式下也能用，只要装了 KiCad）。"""
    try:
        kicad_cli()
    except KiCadNotFound:
        return False
    return True


def _violation_text(violation: dict) -> str:
    """把一条 violation 压成一行可读文本。"""
    kind = violation.get("type") or "erc"
    desc = (violation.get("description") or "").strip()
    items = [
        (item.get("description") or "").strip()
        for item in (violation.get("items") or [])
        if (item.get("description") or "").strip()
    ]
    where = "、".join(items[:3])
    if len(items) > 3:
        where += f" 等 {len(items)} 处"
    return f"[{kind}] {desc}" + (f"（{where}）" if where else "")


def run_erc(sch_path: str | Path, *, report_path: Path | None = None) -> list[str]:
    """对一张原理图跑 ERC，返回 error 级违规的可读列表。

    调用失败（KiCad 缺失、文件读不了）时抛 RuntimeError —— 因为「跑不了 ERC」
    和「ERC 通过」是两件事，不能混为一谈。
    """
    sch = Path(sch_path)
    if not sch.is_file():
        raise ErcExecutionError(f"ERC 输入文件不存在: {sch}")

    with tempfile.TemporaryDirectory(prefix="kicad_erc_") as tmp:
        report = Path(tmp) / "erc.json"
        try:
            proc = subprocess.run(
                [str(kicad_cli()), "sch", "erc", "--format", "json",
                 "--severity-all", "-o", str(report), str(sch)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=TIMEOUT,
            )
        except (OSError, subprocess.TimeoutExpired, KiCadNotFound) as exc:
            raise ErcExecutionError(f"ERC 无法执行: {exc}") from exc
        if report_path is not None and report.is_file():
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_bytes(report.read_bytes())
        if proc.returncode != 0:
            raise ErcExecutionError(
                f"ERC 执行失败 rc={proc.returncode}：{(proc.stderr or proc.stdout or '')[-800:]}"
            )
        if not report.is_file():
            raise ErcExecutionError(
                f"ERC 未生成报告 rc={proc.returncode}：{(proc.stderr or proc.stdout or '')[-800:]}"
            )
        try:
            data = json.loads(report.read_text(encoding="utf-8"))
        except (ValueError, OSError) as exc:
            raise ErcExecutionError(f"ERC 报告无法读取: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("sheets"), list) or not data["sheets"]:
            raise ErcExecutionError("ERC 报告缺少有效的 sheets，不能视为通过")

    out: list[str] = []
    for sheet in data.get("sheets") or []:
        if not isinstance(sheet, dict) or not isinstance(sheet.get("violations"), list):
            raise ErcExecutionError("ERC 报告的 sheet/violations 结构无效")
        for violation in sheet.get("violations") or []:
            if not isinstance(violation, dict) or violation.get("severity") not in ("error", "warning", "exclusion", "ignore"):
                raise ErcExecutionError("ERC 报告含无效或未知级别的违规记录")
            if (violation.get("severity") or "").lower() == "error":
                out.append(_violation_text(violation))
    return out


def erc_for_design(design: dict, *, report_path: Path | None = None,
                   verify_connectivity: bool = False) -> list[str]:
    """对同一张候选原理图运行 ERC，并可同时核对导出网表。"""
    from generate import verify_schematic_connectivity
    from sch_writer import build_schematic

    with tempfile.TemporaryDirectory(prefix="kicad_erc_design_") as tmp:
        try:
            sch, _warnings = build_schematic(design)
        except Exception as exc:
            raise ErcExecutionError(f"ERC 原理图生成失败: {exc}") from exc
        path = Path(tmp) / "erc_input.kicad_sch"
        path.write_text(sch.to_sexpr(), encoding="utf-8")
        violations = run_erc(path, report_path=report_path)
        if verify_connectivity and not violations:
            netlist = report_path.with_suffix(".net") if report_path else path.with_suffix(".net")
            verify_schematic_connectivity(design, path, netlist)
        return violations
