"""Run the opt-in team workflow with fixed replies and real local KiCad."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    requirement = (ROOT / "fixtures/team/requirement.txt").read_text(encoding="utf-8").strip()
    process = subprocess.run(
        [sys.executable, "-X", "utf8", str(ROOT / "agent.py"), "design", requirement,
         "--team", "--provider", "fixture"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
    )
    print(process.stdout, end="")
    if process.returncode:
        print(process.stderr, file=sys.stderr)
        raise SystemExit(process.returncode)
    run_line = next(line for line in process.stdout.splitlines() if line.startswith("实验记录: "))
    run = ROOT / run_line.split(":", 1)[1].strip()
    design = json.loads((run / "design.json").read_text(encoding="utf-8"))
    report = json.loads((run / "team-review.json").read_text(encoding="utf-8"))
    assert next(item for item in design["bom"] if item["ref"] == "R1")["value"] == "330R"
    assert [item["status"] for item in report["reviews"]] == ["revise", "accepted"]
    assert (run / "design.kicad_sch").is_file()
    assert (run / "design.net").is_file()
    assert json.loads((run / "design-erc.json").read_text(encoding="utf-8"))
    print(f"Team workflow, repair, independent review, netlist and ERC passed: {run}")


if __name__ == "__main__":
    main()
