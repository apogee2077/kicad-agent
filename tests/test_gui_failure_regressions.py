"""2026-12-08 真实 GUI 失败的回归；不联网，不修补模型电路后冒充成功。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent
import launch_gui
import workbench_worker
from blocks import expand_circuit_blocks
from chat_store import ROOT, write_json
from correction_context import CorrectionContext
from device_rules import check_device_topology, check_regulator_selection, port_functions
from pipeline import load_model_json
from pipeline import parse_connections
from providers import OpenAICompatProvider
from power_flags import derive_erc_power_flags
from schema import BomStage, ConnectionStage
from symbol_search import _terms_for, search


class FailureRegressions(unittest.TestCase):
    def test_launcher_does_not_reuse_a_workbench_with_stale_code(self):
        for version in (None, "older-version"):
            with self.subTest(version=version), \
                    patch("launch_gui.json.load", return_value={
                        "application": "kicad-agent-workbench", "source_version": version,
                    }), patch("launch_gui.build_opener"), patch("launch_gui.webbrowser.open") as browser, \
                    patch("launch_gui.subprocess.call") as start, patch.object(sys, "stderr"):
                self.assertEqual(launch_gui.main(), 1)
                browser.assert_not_called()
                start.assert_not_called()

    def test_launcher_reuses_current_workbench(self):
        with patch("launch_gui.json.load", return_value={
            "application": "kicad-agent-workbench", "source_version": launch_gui.source_version(),
        }), patch("launch_gui.build_opener"), patch("launch_gui.webbrowser.open") as browser, \
                patch("launch_gui.subprocess.call") as start:
            self.assertEqual(launch_gui.main(), 0)
            browser.assert_called_once_with("http://127.0.0.1:8080")
            start.assert_not_called()

    def test_usb_connection_response_must_contain_the_whole_board(self):
        with self.assertRaisesRegex(ValueError, "顶层必须是一个对象"):
            parse_connections('[{"description":"USB", "nets":{"J1.1":"+5V"}}]')
        with self.assertRaisesRegex(ValueError, "缺少顶层 pin_nets"):
            parse_connections('{"description":"USB", "interface":{"power_in":"+5V"}}')
        with self.assertRaisesRegex(ValueError, "应放在 pin_nets"):
            parse_connections('{"nets":{"J1.1":"+5V","U1.7":"+5V"}}')
        conn = parse_connections('{"pin_nets":{"J1.1":"+5V","U1.7":"+5V"}}')
        self.assertEqual(conn.nets[0].nodes, ["J1.1", "U1.7"])

    def test_locked_progress_file_does_not_abort_worker_check(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "out") as directory:
            task = Path(directory) / "task.json"
            sample = ROOT / "samples/success/2026-12-08-arduino-reference"
            write_json(task, {"action": "check", "context": {"current": {
                "design": str(sample / "design.json"), "schematic": str(sample / "design.kicad_sch")}}})
            with patch.object(workbench_worker, "write_json", side_effect=PermissionError("locked")), \
                    patch.object(sys, "stderr"), patch.object(agent, "parse_design") as parse, \
                    patch("generate.verify_schematic_connectivity") as connectivity, \
                    patch("erc.run_erc", return_value=[]) as erc, \
                    patch.object(workbench_worker, "violations", return_value=(0, 0)):
                result = workbench_worker.execute(task)
            self.assertTrue(result["ok"])
            parse.assert_called_once()
            connectivity.assert_called_once()
            erc.assert_called_once()

    def test_windows_atomic_replace_retries_transient_access_denied(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "out") as directory:
            path = Path(directory) / "progress.json"
            write_json(path, {"stage": "BOM"})
            real_replace = Path.replace
            busy = PermissionError("locked")
            busy.winerror = 5
            replacements = Mock(side_effect=[busy, path])

            def replace(source, destination):
                replacements(destination)
                return real_replace(source, destination)

            with patch.object(Path, "replace", replace), patch("chat_store.time.sleep"):
                write_json(path, {"stage": "connections"})
            self.assertEqual(replacements.call_count, 2)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"stage": "connections"})
            self.assertEqual(list(Path(directory).iterdir()), [path])

    def test_usb_download_recommends_data_connectors(self):
        index = {"Connector": [("USB_C_Receptacle_PowerOnly_6P", "USB Type-C", 7),
                               ("USB_B_Micro", "USB Micro-B", 6)]}
        matches = search(_terms_for("板载 USB 下载与供电"), index=index, limit=1)
        self.assertEqual(matches[0][1], "USB_B_Micro")

    def test_ch340_data_and_atmega_uart_connections(self):
        data = {"bom": [
            {"ref": "U1", "lib": "MCU_Microchip_ATmega", "symbol": "ATmega328P-A"},
            {"ref": "U2", "lib": "Interface_USB", "symbol": "CH340G"},
            {"ref": "J1", "lib": "Connector", "symbol": "USB_B_Micro"},
        ], "nets": [
            {"name": "A", "nodes": ["J1.3", "U2.5"]},
            {"name": "B", "nodes": ["J1.2", "U2.6"]},
            {"name": "C", "nodes": ["U2.2", "U1.30"]},
            {"name": "D", "nodes": ["U2.3", "U1.31"]},
        ]}
        pins = {"U1": {"30": "PD0", "31": "PD1"}, "U2": {"2": "TXD", "3": "RXD", "5": "UD+", "6": "UD-"},
                "J1": {"2": "D-", "3": "D+"}}
        self.assertEqual(check_device_topology(data, pins), [])
        data["nets"][0]["nodes"], data["nets"][1]["nodes"] = ["J1.2", "U2.5"], ["J1.3", "U2.6"]
        data["nets"][2]["nodes"], data["nets"][3]["nodes"] = ["U2.2", "U1.31"], ["U2.3", "U1.30"]
        errors = check_device_topology(data, pins)
        self.assertEqual(sum("USB 数据极性错误" in error for error in errors), 2)
        self.assertEqual(sum("UART 方向错误" in error for error in errors), 2)
        pins["J1"] = {"2": "GND", "3": "VBUS"}
        data["nets"].pop()
        data["nets"][0]["nodes"].remove("U2.5")
        errors = check_device_topology(data, pins)
        self.assertEqual(sum("USB 数据接口错误" in error for error in errors), 2)
        self.assertTrue(any("USB 数据连接错误" in error for error in errors))

    def test_bad_array_closing_has_actionable_feedback_and_is_not_silently_repaired(self):
        with self.assertRaisesRegex(ValueError, "assertions 是数组"):
            load_model_json('{"assertions": [{"kind": "same_net", "pins": ["U1.1", "R1.1"]}\n}, "no_connect": []}')
        with self.assertRaisesRegex(ValueError, "JSON 键重复"):
            load_model_json('{"pin_nets":{"U1.1":"VCC","U1.1":"GND"}}')

    def test_led_shares_existing_gpio_net_and_generates_real_reference_assertion(self):
        bom = BomStage(bom=[{"ref": "U1", "lib": "MCU_Microchip_ATmega", "symbol": "ATmega328P-A"}])
        conn = ConnectionStage(nets=[{"name": "PB0", "nodes": ["U1.12", "J3.6"]},
                                     {"name": "GND", "nodes": ["U1.3", "J1.2"]}],
                               circuit_blocks=[{"type": "led", "gpio": "U1.12"}])
        _, expanded = expand_circuit_blocks(bom, conn)
        owners = [n for n in expanded.nets if "U1.12" in n.nodes]
        self.assertEqual(len(owners), 1)
        self.assertEqual(owners[0].name, "PB0")
        self.assertIn("R1.1", owners[0].nodes)
        self.assertEqual(expanded.assertions[-1]["through"], "R1")
        self.assertEqual(expanded.assertions[-1]["to"], "D1.2")
        self.assertFalse(conn.assertions)  # 原输入不修改。

    def test_device_rules_reject_short_clock_missing_crystal_and_wrong_spi_on_tqfp(self):
        data = {"bom": [{"ref": "U1", "lib": "MCU_Microchip_ATmega", "symbol": "ATmega328P-A"},
                        {"ref": "Y1", "lib": "Device", "symbol": "Crystal"},
                        {"ref": "J3", "lib": "Connector_Generic", "symbol": "Conn_01x06", "value": "ICSP"}],
                "nets": [{"name": "XTAL", "nodes": ["U1.7", "U1.8"]},
                         {"name": "PB0", "nodes": ["U1.12", "J3.6"]}]}
        pins = {"U1": {"7": "XTAL1/PB6", "8": "XTAL2/PB7", "12": "PB0", "15": "PB3", "16": "PB4", "17": "PB5"}}
        errors = check_device_topology(data, pins)
        self.assertTrue(any("晶振连接错误" in x for x in errors))
        self.assertTrue(any("XTAL1" in x for x in errors))
        self.assertEqual(len([x for x in errors if "ISP" in x]), 3)
        self.assertEqual(port_functions("MCU_Microchip_ATmega", "ATmega328P-A", pins["U1"])["15"], "MOSI")
        data["nets"] = [{"name": "A", "nodes": ["U1.7", "Y1.1"]}, {"name": "B", "nodes": ["U1.8", "Y1.2"]}]
        data["nets"] += [{"name": p, "nodes": [f"U1.{m}", f"J3.{j}"]}
                         for p, m, j in [("MOSI", 15, 4), ("MISO", 16, 1), ("SCK", 17, 3)]]
        self.assertEqual(check_device_topology(data, pins), [])

    def test_json_mode_is_sent_and_can_be_explicitly_disabled(self):
        for flag, enabled in (("true", True), ("false", False)):
            with patch.dict(os.environ, {"LLM_JSON_MODE": flag}):
                provider = OpenAICompatProvider(api_key="test-only")
                create = Mock(return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{}'))]))
                provider._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
                provider.complete("output JSON", "test", step="connections")
                self.assertEqual("response_format" in create.call_args.kwargs, enabled)

    def test_retry_retains_semantic_error_when_latest_error_is_syntax(self):
        context = CorrectionContext()
        context.add_validation_attempt(["晶振漏接"])
        context.add_validation_attempt(["JSON 语法错误"])
        self.assertIn("晶振漏接", context.feedback())
        failure = agent.GenerationFailure("connections", 5, context.validation_issues_history)
        self.assertEqual(failure.details["attempts"], 5)
        self.assertIn("5 次尝试", str(failure))

    def test_led_model_assertion_cannot_point_at_existing_reset_resistor(self):
        bom = BomStage(bom=[
            {"ref": "U1", "lib": "MCU_Microchip_ATmega", "symbol": "ATmega328P-A"},
            {"ref": "R1", "lib": "Device", "symbol": "R", "value": "10k"},
        ])
        conn = ConnectionStage(nets=[
            {"name": "+5V", "nodes": ["U1.4", "R1.1"]},
            {"name": "RESET", "nodes": ["U1.29", "R1.2"]},
            {"name": "GND", "nodes": ["U1.3", "U1.5"]},
            {"name": "PB0", "nodes": ["U1.12", "J1.1"]},
        ], circuit_blocks=[{"type": "led", "gpio": "U1.12"}], assertions=[
            {"kind": "series", "from": "U1.12", "through": "R1", "to": "D1.2"},
        ])
        expanded_bom, expanded = expand_circuit_blocks(bom, conn)
        self.assertEqual([(x.ref, x.symbol) for x in expanded_bom.bom if x.ref.startswith(("R", "D"))],
                         [("R1", "R"), ("R2", "R"), ("D1", "LED")])
        self.assertEqual([x for x in expanded.assertions if x["kind"] == "series"], [
            {"kind": "series", "from": "U1.12", "through": "R2", "to": "D1.2"}])
        self.assertEqual(conn.assertions[0]["through"], "R1")

    def test_output_power_rail_never_gets_conflicting_flag(self):
        bom = BomStage(bom=[
            {"ref": "U1", "lib": "MCU_Microchip_ATmega", "symbol": "ATmega328P-A"},
            {"ref": "U2", "lib": "Regulator_Linear", "symbol": "AMS1117"},
            {"ref": "J1", "lib": "Connector_Generic", "symbol": "Conn_01x02"},
        ])
        conn = ConnectionStage(nets=[
            {"name": "+5V", "nodes": ["U2.2", "U1.4", "U1.18"]},
            {"name": "VIN", "nodes": ["J1.1", "U2.3"]},
            {"name": "GND", "nodes": ["U1.3", "J1.2"]},
        ], erc_power_flags=["+5V", "VIN", "GND"])
        self.assertEqual(derive_erc_power_flags(bom, conn), ["VIN", "GND"])

    def test_fixed_regulator_value_cannot_hide_adjustable_symbol(self):
        item = {"ref": "U2", "lib": "Regulator_Linear", "symbol": "AMS1117", "value": "AMS1117-5.0"}
        self.assertTrue(check_regulator_selection([item]))
        data = {"bom": [item], "nets": [{"name": "OUT", "nodes": ["U2.2", "J1.1"]}]}
        self.assertTrue(any("调节脚悬空" in x for x in check_device_topology(data, {"U2": {"1": "ADJ"}})))
        item["symbol"] = "AMS1117-5.0"
        self.assertEqual(check_regulator_selection([item]), [])

    def test_unrelated_series_assertion_is_never_discarded_by_led_block(self):
        bom = BomStage(bom=[{"ref": "U1", "lib": "MCU_Microchip_ATmega", "symbol": "ATmega328P-A"}])
        assertion = {"kind": "series", "from": "U1.12", "through": "R7", "to": "J2.1"}
        conn = ConnectionStage(nets=[{"name": "GND", "nodes": ["U1.3", "J1.2"]}],
                               circuit_blocks=[{"type": "led", "gpio": "U1.12"}], assertions=[assertion])
        _, expanded = expand_circuit_blocks(bom, conn)
        self.assertIn(assertion, expanded.assertions)


if __name__ == "__main__":
    unittest.main()
