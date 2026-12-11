"""Focused regressions for PCB rule handling and retained DRC diagnostics."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pcb_pipeline import PAD_DRILL_RULES, latest_drc_failure
from chat_store import ChatStore
import gui
from unittest.mock import patch


class PcbPipelineTests(unittest.TestCase):
    def test_generated_rule_covers_plated_component_pads_only(self):
        self.assertIn("A.Type == 'Pad'", PAD_DRILL_RULES)
        self.assertIn("A.Pad_Type == 'Through-hole'", PAD_DRILL_RULES)
        self.assertIn("(constraint hole_size (min 0.20mm))", PAD_DRILL_RULES)
        self.assertNotIn("A.Type == 'Via'", PAD_DRILL_RULES)

    def test_latest_failed_run_supplies_its_drc_report(self):
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder)
            output = parent / "pcb"
            attempts = [parent / ".pcb-attempt-old", parent / ".pcb-attempt-new"]
            for attempt in attempts:
                attempt.mkdir()
                result = attempt / "result.json"
                result.write_text('{"ok": false}', encoding="utf-8")
                (attempt / "drc.json").write_text(
                    json.dumps({"source": attempt.name}), encoding="utf-8")
            os.utime(attempts[0] / "result.json", ns=(1_000_000_000, 1_000_000_000))
            os.utime(attempts[1] / "result.json", ns=(2_000_000_000, 2_000_000_000))
            self.assertEqual(latest_drc_failure(output), attempts[1] / "drc.json")

    def test_successful_run_is_not_returned_as_a_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder)
            attempt = parent / ".pcb-attempt-success"
            attempt.mkdir()
            (attempt / "result.json").write_text('{"ok": true}', encoding="utf-8")
            (attempt / "drc.json").write_text("{}", encoding="utf-8")
            self.assertIsNone(latest_drc_failure(parent / "pcb"))

    def test_gui_can_download_the_failed_attempt_drc_report(self):
        with tempfile.TemporaryDirectory(dir=gui.ROOT / "out") as folder:
            store = ChatStore(Path(folder))
            chat = store.create()
            turn = store.directory(chat["id"]) / "turns" / ("c" * 32)
            turn.mkdir(parents=True)
            schematic = turn / "design.kicad_sch"
            schematic.write_text("(kicad_sch)", encoding="utf-8")
            attempt = turn / ".pcb-attempt-failed"
            attempt.mkdir()
            (attempt / "result.json").write_text('{"ok": false}', encoding="utf-8")
            report = attempt / "drc.json"
            report.write_text('{"violations":[],"unconnected_items":[],"schematic_parity":[]}',
                              encoding="utf-8")
            version_id = "d" * 32
            chat["versions"].append({"id": version_id, "schematic": str(schematic)})
            store.save(chat)
            with patch.object(gui, "store", store):
                response = gui.artifact(chat["id"], version_id, "pcb-failure-drc")
            self.assertEqual(Path(response.path), report)


if __name__ == "__main__":
    unittest.main()
