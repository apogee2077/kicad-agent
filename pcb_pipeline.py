"""Build and check a two-layer PCB from a schematic using automatic or explicit placement."""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from kicad_env import kicad_cli, kicad_python

ROOT = Path(__file__).resolve().parent
ARTIFACTS = {
    "pcb": ("design.kicad_pcb", "application/octet-stream"),
    "pcb-preview": ("preview.svg", "image/svg+xml"),
    "drc": ("drc.json", "application/json"),
    "pcb-project": ("pcb-project.zip", "application/zip"),
}
PAD_DRILL_RULES = """(version 1)
(rule "Generated board: plated pad minimum drill"
    (condition "A.Type == 'Pad' && A.Pad_Type == 'Through-hole'")
    (constraint hole_size (min 0.20mm)))
"""


def resolve_router(explicit: Path | None = None) -> Path:
    configured = explicit or os.environ.get("FREEROUTING_CLI")
    if configured:
        result = Path(configured).expanduser().resolve()
    else:
        name = "freerouting-cli.exe" if os.name == "nt" else "freerouting-cli"
        found = shutil.which(name)
        result = Path(found).resolve() if found else ROOT / "out/pcb-tools" / name
    if not result.is_file():
        raise ValueError("找不到 Freerouting CLI。请设置 FREEROUTING_CLI 或传入 --router。")
    return result


def load_layout(path: Path) -> dict:
    layout = json.loads(path.read_text(encoding="utf-8"))

    def numbers(items, allowed_lengths):
        return (isinstance(items, list) and len(items) in allowed_lengths
                and all(type(n) in (float, int) and math.isfinite(n) for n in items))

    outline = layout["outline"]
    if not numbers(outline, (4,)) or outline[2] - outline[0] < 2 or outline[3] - outline[1] < 2:
        raise ValueError("板框需要四个有效坐标 [left, top, right, bottom]，宽高至少 2 mm。")
    placements = layout["placements"]
    if not isinstance(placements, dict) or not all(numbers(p, (3, 5)) for p in placements.values()):
        raise ValueError("摆位必须为 {位号: [x, y, 角度]}，可附加丝印位号的 [x, y]。")
    if not all(numbers(p, (2,)) for p in layout.get("holes", [])):
        raise ValueError("安装孔坐标必须为 [x, y]。")
    for item in layout.get("silk", []):
        if not isinstance(item, list) or len(item) != 3 or not isinstance(item[0], str) or not numbers(item[1:], (2,)):
            raise ValueError("丝印必须为 [文本, x, y]。")
    if "ground" in layout and not isinstance(layout["ground"], str):
        raise ValueError("铺铜网络必须使用 KiCad 网表中的名称。")
    return layout


def check_report(report: dict) -> dict:
    violations, unconnected, parity = (report[name] for name in
                                        ("violations", "unconnected_items", "schematic_parity"))
    if not all(isinstance(items, list) for items in (violations, unconnected, parity)):
        raise ValueError("KiCad DRC 报告格式异常。")
    # KiCad 8 omits this field even when the caller enables all severities.
    severities = report.get("included_severities")
    if severities is not None and not {"error", "warning", "exclusion"}.issubset(severities):
        raise ValueError("KiCad DRC 报告未包含完整检查级别。")
    errors = sum(item["severity"] == "error" for item in violations)
    warnings = sum(item["severity"] == "warning" for item in violations)
    exclusions = len(violations) - errors - warnings
    return {"ok": not (errors or exclusions or unconnected or parity),
            "errors": errors, "warnings": warnings, "exclusions": exclusions,
            "unconnected": len(unconnected), "schematic_parity": len(parity)}


def latest_drc_failure(output: Path) -> Path | None:
    """Find a completed failed DRC run for this PCB version, including older runs."""
    latest = None
    for attempt in output.parent.glob(f".{output.name}-attempt-*"):
        try:
            status = attempt / "result.json"
            report = attempt / ARTIFACTS["drc"][0]
            completed = status.stat().st_mtime_ns
            if ((latest is None or completed > latest[0]) and report.is_file()
                    and json.loads(status.read_text(encoding="utf-8")).get("ok") is False):
                latest = completed, report
        except (OSError, ValueError, AttributeError):
            continue
    return latest[1] if latest else None


def build(schematic: Path, layout_path: Path | None, output: Path, router: Path | None = None) -> dict:
    """Publish a complete PCB only after KiCad verifies its routing and schematic parity."""
    if schematic.suffix.lower() != ".kicad_sch" or not schematic.is_file():
        raise ValueError("请选择有效的 KiCad 原理图。")
    layout = load_layout(layout_path) if layout_path is not None else None
    router = resolve_router(router)
    cli = kicad_cli()
    python = kicad_python() or Path(sys.executable)
    footprints = Path(os.environ.get("KICAD_FOOTPRINTS_DIR") or
                      cli.parent.parent / "share/kicad/footprints").resolve()
    if not footprints.is_dir():
        raise ValueError("找不到 KiCad 封装库。请设置 KICAD_FOOTPRINTS_DIR。")

    output = output.resolve()
    if output.exists():
        raise ValueError(f"输出目录已存在：{output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    work = output.with_name(f".{output.name}-attempt-{uuid4().hex[:10]}")
    work.mkdir()
    source = work / "design.kicad_sch"
    shutil.copyfile(schematic, source)
    placed = work / "placed.kicad_pcb"
    board = work / ARTIFACTS["pcb"][0]
    rules = board.with_suffix(".kicad_dru")
    session = work / "routed.ses"
    netlist = work / "design.net"
    report_file = work / ARTIFACTS["drc"][0]
    preview = work / ARTIFACTS["pcb-preview"][0]
    layout_file = work / "layout.json"
    if layout is not None:
        layout_file.write_text(json.dumps(layout, ensure_ascii=False, indent=2), encoding="utf-8")

    def invoke(label, *command, timeout=90):
        with (work / f"{label}.log").open("wb") as log:
            env = {key: val for key, val in os.environ.items() if key.upper() != "LLM_API_KEY"}
            completed = subprocess.run([str(arg) for arg in command], cwd=work, env=env,
                                       stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
        if completed.returncode:
            detail = (work / f"{label}.log").read_text(encoding="utf-8", errors="replace")
            raise ValueError(f"{label} 执行失败 ({completed.returncode})\n{detail[-1400:]}")

    try:
        rules.write_text(PAD_DRILL_RULES, encoding="utf-8")
        invoke("netlist", cli, "sch", "export", "netlist", "--format", "kicadsexpr",
               "-o", netlist, source)
        worker = ROOT / "pcb_board.py"
        config = work / "router"
        config.mkdir()
        (config / "freerouting.json").write_text(json.dumps({
            "version": "2.6.0",
            "profile": {"id": str(uuid4()), "allow_telemetry": False, "allow_contact": False},
            "gui": {"enabled": False},
            "usage_and_diagnostic_data": {"disable_analytics": True},
            "api_server": {"enabled": False},
            "mcp_server": {"enabled": False},
        }), encoding="utf-8")
        spacings = (None,) if layout is not None else (3, 5, 8)
        attempts = []
        for index, spacing in enumerate(spacings, 1):
            if spacing is not None:
                invoke(f"layout-{index}", python, worker, "layout", netlist, layout_file, spacing, footprints)
            invoke(f"placement-{index}", python, worker, "place", netlist, layout_file, placed, footprints)
            session.unlink(missing_ok=True)
            # The Windows native launcher misdecodes non-ASCII absolute arguments.
            invoke(f"routing-{index}", router, "-de", placed.with_suffix(".dsn").name, "-do", session.name,
                   "-l", "en", "--user_data_path=router", "--router.autorouter.max_passes=15",
                   "--router.max_threads=1", timeout=180)
            if not session.is_file() or not session.stat().st_size:
                raise ValueError("Freerouting 未输出 SES 布线文件。")
            invoke(f"import-{index}", python, worker, "finish", placed, layout_file, board, session)
            invoke(f"drc-{index}", cli, "pcb", "drc", "--schematic-parity",
                   "--format", "json", "--severity-all", "-o", report_file, board)
            summary = check_report(json.loads(report_file.read_text(encoding="utf-8")))
            attempts.append({"spacing_mm": spacing, **summary})
            shutil.copyfile(report_file, work / f"drc-attempt-{index}.json")
            if summary["ok"]:
                break
            if summary["schematic_parity"]:
                break
        (work / "result.json").write_text(json.dumps({**summary, "attempts": attempts}, indent=2), encoding="utf-8")
        if not summary["ok"]:
            raise ValueError(f"DRC 未通过：{summary}")
        svg_help = subprocess.run([str(cli), "pcb", "export", "svg", "--help", str(board)],
                                  capture_output=True, check=True, timeout=30)
        svg_mode = ["--mode-single"] if b"--mode-single" in svg_help.stdout else []
        invoke("preview", cli, "pcb", "export", "svg", *svg_mode,
               "--page-size-mode", "2", "--exclude-drawing-sheet",
               "--layers", "B.Cu,F.Cu,F.SilkS,Edge.Cuts", "-o", preview, board)
        svg = preview.read_text(encoding="utf-8")
        preview.write_text(svg.replace("<svg\n", '<svg style="background:#101b2b"\n', 1),
                           encoding="utf-8")
        with ZipFile(work / ARTIFACTS["pcb-project"][0], "w", compression=ZIP_DEFLATED) as archive:
            for path in (board, source, rules, report_file, board.with_suffix(".kicad_pro")):
                if path.is_file():
                    archive.write(path, arcname=path.name)
        work.rename(output)
        return summary
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        raise ValueError(f"{error}\n本轮诊断目录：{work}") from error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("schematic", type=Path)
    parser.add_argument("layout", type=Path, nargs="?", help="Optional placement JSON; omit for automatic placement")
    parser.add_argument("output", type=Path)
    parser.add_argument("--router", type=Path, help="Path to the Freerouting CLI executable")
    args = parser.parse_args()
    try:
        summary = build(args.schematic, args.layout, args.output, args.router)
    except (ValueError, OSError, RuntimeError, KeyError, TypeError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
