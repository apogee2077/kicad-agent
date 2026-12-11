"""GUI 的工具子进程；LLM 无法指定 shell 命令或输出路径。"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import traceback
from pathlib import Path

from dotenv import load_dotenv

from chat_store import ROOT, redact, write_json


def violations(path: Path) -> tuple[int, int]:
    report = json.loads(path.read_text(encoding="utf-8"))
    items = [v for s in report["sheets"] for v in s["violations"]]
    return (sum(v["severity"] == "error" for v in items),
            sum(v["severity"] == "warning" for v in items))


def execute(task_path: Path) -> dict:
    import agent
    import erc
    from kicad_env import kicad_cli

    directory = task_path.parent
    task = json.loads(task_path.read_text(encoding="utf-8"))
    action = task["action"]

    def stage(text):
        try:
            write_json(directory / "progress.json", {"stage": text})
        except OSError as exc:
            print(redact(f"无法更新工具进度：{exc}"), file=sys.stderr)

    if action == "check":
        from generate import verify_schematic_connectivity

        current = task["context"]["current"]
        source = Path(current["design"])
        schematic = Path(current["schematic"])
        design = agent.parse_design(source.read_text(encoding="utf-8"), use_erc=False)
        stage("正在对比当前原理图的导出网表")
        netlist = directory / "check.net"
        verify_schematic_connectivity(design.model_dump(), schematic, netlist)
        stage("正在运行 KiCad ERC")
        report = directory / "erc.json"
        errors = erc.run_erc(schematic, report_path=report)
        n_errors, warnings = violations(report)
        return {"ok": not errors, "error": "\n".join(errors), "erc_errors": n_errors,
                "erc_warnings": warnings, "report": str(report), "connectivity": "passed"}

    current = task["context"].get("current")
    model_context = {"history": task["context"].get("history", []),
                     "current_version": {key: current.get(key) for key in (
                         "id", "number", "instruction", "specification", "parent")} if current else None}
    args = argparse.Namespace(command=action, provider="openai", no_erc=False, profile=None,
                              save=str(directory / "design.json"), sch=str(directory / "design.kicad_sch"),
                              context=model_context, reference_board=task["context"].get("reference_board"),
                              value_change=task["context"].get("value_change"), progress=stage)
    args.team = action == "design" and task["context"].get("design_team") is True
    rc, error, failure = 2, None, None
    try:
        if action == "design":
            requirement = task["instruction"]
            original = task["context"].get("original_message") if args.team else None
            if original:
                previous_user_messages = [item["content"] for item in model_context["history"][:-1]
                                          if item["role"] == "user"]
                if previous_user_messages:
                    requirement = (f"用户本轮原文：{original}\n"
                                   f"前序用户消息：\n" + "\n".join(previous_user_messages))
                else:
                    requirement = original
            args.requirement = [requirement]
            if args.reference_board is not None:
                stage("正在组装最小系统器件与连接并执行校验")
            rc = agent.cmd_design(args)
        elif action == "revise":
            args.design = task["context"]["current"]["design"]
            args.instruction = task["instruction"]
            if args.value_change is not None:
                stage("正在更新指定器件值并重新出图")
            rc = agent.cmd_revise(args)
        else:
            raise ValueError(f"未注册的工具：{action}")
    except Exception as exc:
        error = redact(str(exc))
        failure = getattr(exc, "details", None)
        traceback.print_exc()
    finally:
        run = getattr(args, "run_log", None)
        if run:
            run.finish(rc, error)
    if rc:
        return {"ok": False, "error": error or f"生成/校验失败（{rc}），详见本轮日志",
                "failure": failure,
                "run": str(run.path.resolve()) if run else None}

    stage("校验完成，正在导出原理图预览")
    data = json.loads(Path(args.save).read_text(encoding="utf-8"))
    report = run.path / "design-erc.json"
    n_errors, warnings = violations(report)
    # 将完整 ERC 报告保存在会话目录，供 GUI 下载和查看。
    retained_report = directory / "erc.json"
    retained_report.write_bytes(report.read_bytes())
    team_artifacts = {}
    if args.team:
        team_report = directory / "team-review.json"
        team_report.write_bytes((run.path / "team-review.json").read_bytes())
        team_artifacts["team_report"] = str(team_report)
    preview_warning = None
    previews = []
    try:
        output = directory / "preview"
        output.mkdir(exist_ok=True)
        exported = subprocess.run([str(kicad_cli()), "sch", "export", "svg", "--output", str(output), args.sch],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
        if exported.returncode:
            raise RuntimeError(exported.stderr or exported.stdout)
        previews = [str(p) for p in sorted(output.glob("*.svg"))]
        if not previews:
            raise RuntimeError("KiCad 未产生 SVG")
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        preview_warning = redact(str(exc))
    return {"ok": True, "design": args.save, "schematic": args.sch,
            "netlist": str(Path(args.sch).with_suffix(".net")), "report": str(retained_report),
            "previews": previews, "preview_warning": preview_warning,
            "components": len(data["bom"]), "nets": len(data["nets"]),
            "erc_errors": n_errors, "erc_warnings": warnings,
            "unmatched": data.get("unmatched", []), "run": str(run.path.resolve()), **team_artifacts}


if __name__ == "__main__":
    load_dotenv(ROOT / ".env")
    task_path = Path(sys.argv[1]).resolve()
    try:
        result = execute(task_path)
    except Exception as exc:
        result = {"ok": False, "error": redact(f"{type(exc).__name__}: {exc}")}
        traceback.print_exc()
    write_json(task_path.parent / "worker-result.json", result)
    sys.exit(0 if result.get("ok") else 1)
