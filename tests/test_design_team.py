"""Handoff parsing and audit rules for the opt-in three-agent workflow."""
from __future__ import annotations

import sys
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from design_team import Analysis, Review, check_header_repair, header_gpio_map, parse_handoff
from chat_store import ROOT, ChatStore
from schema import Design
import gui


class DesignTeamTests(unittest.TestCase):
    def test_analysis_accepts_a_single_wrapped_result(self):
        payload = {"requirements": [{"id": "REQ-1", "requirement": "5V input",
                                     "acceptance": "Check the power net"}]}
        parsed = parse_handoff([payload], Analysis)
        self.assertEqual(parsed.requirements[0].id, "REQ-1")
        self.assertEqual(parsed.questions, [])

    def test_review_accepts_findings_array_and_defaults_blockers(self):
        payload = [{"id": "REQ-1", "status": "unmet", "evidence": "R1 is 220R"}]
        parsed = parse_handoff({"findings": payload}, Review)
        self.assertEqual(parsed.findings[0].status, "unmet")
        self.assertEqual(parsed.blocking_issues, [])

    def test_review_rejects_extra_fields_and_unknown_requirement_ids(self):
        with self.assertRaises(ValueError):
            parse_handoff({"findings": [], "extra": "ignore"}, Review)
        with self.assertRaises(ValueError):
            parse_handoff({"findings": [{"id": "REQ-0", "status": "met", "evidence": "ok"}]}, Review)

    def test_review_rejects_a_verdict_contradiction_inside_evidence(self):
        payload = {"findings": [{"id": "REQ-1", "status": "unmet",
                                 "evidence": "接线计算实际满足要求，状态修正为 met。"}]}
        with self.assertRaisesRegex(ValueError, "审查结论只写在 status"):
            parse_handoff(payload, Review)

    def test_review_keeps_long_evidence_and_the_actual_finding_status(self):
        evidence = "已逐项检查接口引脚。" * 90 + "还需换成指定的符号。"
        parsed = parse_handoff({"findings": [{"id": "REQ-13", "status": "unmet",
                                             "evidence": evidence}]}, Review)
        self.assertEqual(parsed.findings[0].evidence, evidence)
        self.assertEqual(parsed.findings[0].status, "unmet")

    def test_header_repair_cannot_fill_positions_by_repeating_an_existing_gpio(self):
        def candidate(last_pin):
            return Design.model_validate({
                "bom": [
                    {"ref": "U3", "lib": "MCU", "symbol": "Controller"},
                    {"ref": "J7", "lib": "Connector_Generic", "symbol": "Conn_01x02"},
                    {"ref": "J8", "lib": "Connector_Generic", "symbol": "Conn_01x02"},
                ],
                "nets": [
                    {"name": "SIGNAL_A", "nodes": ["U3.1", "J7.1"]
                     + (["J7.2"] if last_pin == "duplicate" else [])},
                    {"name": "SIGNAL_B", "nodes": ["U3.2", "J8.1"]
                     + (["J7.2"] if last_pin == "new" else [])},
                    {"name": "GND", "nodes": ["U3.3", "J8.2"]
                     + (["J7.2"] if last_pin == "ground" else [])},
                ],
            })

        with patch("design_team.load_symbol"), patch("design_team.symbol_pins", return_value={
                "1": "GPIO2", "2": "IO17/UART", "3": "GND"}):
            original = candidate("ground")
            self.assertEqual(header_gpio_map(original)["J7"], {"1": "U3.1"})
            with self.assertRaisesRegex(ValueError, r"J7\.2 → U3\.1"):
                check_header_repair(original, candidate("duplicate"))
            check_header_repair(original, candidate("new"))

    def test_saved_review_is_available_from_the_gui_artifact_route(self):
        (ROOT / "out").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / "out") as directory:
            store = ChatStore(Path(directory))
            chat = store.create()
            report = store.directory(chat["id"]) / "team-review.json"
            report.write_text(json.dumps({"reviews": []}), encoding="utf-8")
            version_id = "b" * 32
            chat["versions"].append({"id": version_id, "team_report": str(report)})
            store.save(chat)
            with patch.object(gui, "store", store):
                response = gui.artifact(chat["id"], version_id, "team-review")
            self.assertEqual(Path(response.path), report)


if __name__ == "__main__":
    unittest.main()
