"""连接建模、工具故障和实验留档的回归；不调用真实模型。"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import agent
import erc
import generate
import validate_design
from pipeline import ConnectionTopologyError, apply_revision, parse_bom, parse_connections
from device_rules import SRD_FORM_C_FOOTPRINT, check_component_selection, check_reference_design, port_functions
from run_log import RunLog
from symbol_lib import PinInfo
from schema import Design


class ConnectionTests(unittest.TestCase):
    def test_preserves_singleton_error_context_and_normalizes_unambiguous_assertion(self):
        payload = {"pin_nets": {"J1.1": "SOURCE", "R1.1": "SOURCE", "R1.2": "FILTER_OUT"}}
        with self.assertRaisesRegex(ConnectionTopologyError, r"FILTER_OUT（R1\.2）"):
            parse_connections(json.dumps(payload))
        payload["pin_nets"]["C1.1"] = "FILTER_OUT"
        payload["assertions"] = [{"kind": "not_in_net", "pins": ["R1.2"], "net": "SOURCE"}]
        self.assertEqual(parse_connections(json.dumps(payload)).assertions,
                         [{"kind": "not_in_net", "pin": "R1.2", "net": "SOURCE"}])
        payload["assertions"][0]["pins"].append("C1.1")
        self.assertNotIn("pin", parse_connections(json.dumps(payload)).assertions[0])

    def test_connection_retry_replans_once_and_stays_within_original_budget(self):
        issues = iter(["topology-a", "bad JSON", "topology-b", "topology-c", "topology-d"])
        provider = SimpleNamespace(complete=lambda *a, **kw: next(issues))

        def parse(raw):
            if raw.startswith("topology-"):
                raise ConnectionTopologyError(raw)
            raise ValueError(raw)

        replan = Mock(return_value=("new system", "new BOM", parse))
        with patch.object(agent, "print", create=True), self.assertRaises(agent.GenerationFailure) as failure:
            agent.call_with_retry(provider, "connections", "system", "old BOM", parse,
                                  replan_bom=replan)
        replan.assert_called_once_with(("topology-a", "topology-b"))
        self.assertEqual([issue["attempt"] for issue in failure.exception.details["issues"]], [1, 2, 3, 4, 5])
    def test_bom_accepts_component_lists_and_rejects_unrelated_arrays(self):
        resistor = {"ref": "R1", "lib": "Device", "symbol": "R", "value": "10k",
                    "footprint": "Resistor_SMD:R_0603_1608Metric"}
        bom = {"bom": [resistor]}
        for response in (bom, [bom], [resistor], {**bom, "pin_nets": {"R1.1": "VCC"}, "no_connect": ["R1.1"]}):
            self.assertEqual(parse_bom(json.dumps(response)), parse_bom(json.dumps(bom)))
        for response in ([], [bom, bom], [resistor, {"pin_nets": {}}], [{"id": "REQ-1"}],
                         {"pin_nets": {}}, {**bom, "action": "check"}, [resistor, resistor]):
            with self.subTest(response=response), self.assertRaises(ValueError):
                parse_bom(json.dumps(response))

    def test_full_design_with_explicit_circuit_blocks_validates(self):
        # 两个基类曾使用同名的字段/模型校验方法，完整 JSON 显式带 circuit_blocks 时会崩溃。
        fixture = Path(__file__).resolve().parent.parent / "fixtures/revise.json"
        payload = json.loads(fixture.read_text(encoding="utf-8"))
        payload["circuit_blocks"] = []
        self.assertTrue(Design.model_validate(payload).bom)
        payload["blocks"] = {"bad": ["UNKNOWN99"]}
        with self.assertRaises(ValueError):
            Design.model_validate(payload)

    def test_pin_assignments_group_and_keep_legacy(self):
        canonical = {"nets": [{"name": "+5V", "nodes": ["U1.7", "C1.1"]},
                               {"name": "GND", "nodes": ["U1.8", "C1.2"]}]}
        mapped = {"pin_nets": {"U1.7": "+5V", "C1.1": "+5V", "U1.8": "GND", "C1.2": "GND"}}
        self.assertEqual(parse_connections(json.dumps(mapped)), parse_connections(json.dumps(canonical)))

    def test_duplicate_pin_key_cannot_be_overwritten(self):
        with self.assertRaisesRegex(ValueError, "JSON 键重复"):
            parse_connections('{"pin_nets":{"U1.7":"+5V","U1.7":"GND"}}')
        with self.assertRaisesRegex(ValueError, "多个 JSON 值"):
            parse_connections('{"pin_nets":{"J1.1":"IN","R1.1":"IN"}}\n{"pin_nets":{}}')

    def test_single_wrapped_connection_only(self):
        mapped = {"pin_nets": {"J1.1": "IN", "R1.1": "IN"}}
        self.assertEqual(parse_connections(json.dumps([mapped])), parse_connections(json.dumps(mapped)))
        for reply in ([mapped, mapped], [{"bom": []}], {**mapped, "bom": []}):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                parse_connections(json.dumps(reply))

    def test_connection_envelopes_still_validate_the_inner_payload(self):
        for mapped in ({"pin_nets": {"J1.1": "IN", "R1.1": "IN"}},
                       {"nets": [{"name": "OUT", "nodes": ["U1.1", "C1.1"]}]}):
            serialized = json.dumps(mapped)
            expected = parse_connections(serialized)
            for wrapper in ({"text": serialized},
                            {"id": "call_1", "type": "function",
                             "function": {"name": "unconfigured", "arguments": serialized}}):
                self.assertEqual(parse_connections(json.dumps([wrapper])), expected)
        for serialized in ('{"pin_nets":{"J1.1":"IN","J1.1":"OUT"}}',
                           '{"command":"unrelated"}', '[{"pin_nets":{}}]',
                           '{"pin_nets":{"J99.1":"OUT"}}'):
            with self.subTest(serialized=serialized), self.assertRaises(ValueError):
                parse_connections(json.dumps([{"text": serialized}]))

    def test_conflicts_and_unknown_pins_are_not_discarded(self):
        payloads = [
            {"pin_nets": {"U1.1": "A", "R1.1": "A"}, "no_connect": ["U1.1"]},
            {"pin_nets": {"GND": "A", "R1.1": "A"}},
            {"pin_nets": {"R1.1": "A", "R1.2": "A"}, "nets": [{"name": "B", "nodes": ["R1.1", "R1.2"]}]},
            {"pin_nets": {"R1.1": "", "R1.2": "A"}},
        ]
        for payload in payloads:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                parse_connections(json.dumps(payload))


class RevisionTests(unittest.TestCase):
    def test_operation_lists_add_and_wire_a_component_using_the_same_patch(self):
        original = {
            "bom": [{"ref": "R1", "lib": "Device", "symbol": "R", "value": "1k"}],
            "nets": [{"name": "SIG", "nodes": ["R1.1", "R1.2"]}],
            "blocks": {"filter": ["R1"]},
        }
        fields = {"lib": "Device", "symbol": "C", "value": "100nF",
                  "footprint": "Capacitor_SMD:C_0603_1608Metric"}
        expected = {"components": {"C1": fields}, "pin_nets": {"C1.1": "SIG", "C1.2": None},
                    "blocks": {"filter": ["R1", "C1"]}}
        semantic = [
            {"op": "add_component", "ref": "C1", **fields, "block": "filter"},
            {"op": "connect_pin", "pin": "C1.1", "net": "SIG"},
            {"op": "connect", "ref": "C1", "pin": "2", "net": None},
        ]
        path_edits = [
            {"op": "add", "path": "/components/C1", "value": fields},
            {"op": "add", "path": "/pin_nets/C1.1", "value": "SIG"},
            {"op": "add", "path": "/pin_nets/C1.2", "value": None},
            {"op": "add", "path": "/blocks/filter/-", "value": "C1"},
        ]
        with patch("pipeline.load_symbol"), patch("pipeline.symbol_pins", return_value={"1": "~", "2": "~"}):
            target = apply_revision(original, json.dumps(expected))
            for reply in (semantic, path_edits):
                self.assertEqual(apply_revision(original, json.dumps(reply)), target)
                for invalid in (reply[:-2], [*reply, reply[1]], [*reply, {"op": "remove", "path": "/nets"}]):
                    with self.assertRaises(ValueError):
                        apply_revision(original, json.dumps(invalid))
        self.assertEqual(original["blocks"], {"filter": ["R1"]})

    def test_captured_revision_shapes_still_use_the_component_patch(self):
        original = {"bom": [{"ref": "R1", "lib": "Device", "symbol": "R", "value": "1k"}], "nets": []}
        entry = {"ref": "R1", "lib": "Device", "symbol": "R", "value": "4.7k"}
        replacement = {"op": "replace", "path": "/bom/0/value", "value": "4.7k"}
        set_operation = {"op": "set", "ref": "R1", "field": "value", "value": "4.7k"}
        for reply in ([entry], [replacement], [set_operation],
                      [{"components": {"R1": {"value": "4.7k"}}}]):
            with self.subTest(reply=reply):
                self.assertEqual(apply_revision(original, json.dumps(reply)).bom[0].value, "4.7k")
        for reply in ([entry, entry], [replacement, replacement], [set_operation, set_operation],
                      [{**set_operation, "ref": "R99"}], [{**set_operation, "field": "invalid"}],
                      [{**entry, "symbol": "C"}],
                      [{"id": "REQ-1", "requirement": "5V", "acceptance": "read BOM"}]):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                apply_revision(original, json.dumps(reply))

    def test_complete_component_snapshot_is_normalized_and_checked(self):
        original = {
            "bom": [
                {"ref": "J1", "lib": "Connector_Generic", "symbol": "Conn_01x02",
                 "value": "Power", "footprint": "Connector:Header", "rotation": 0},
                {"ref": "R1", "lib": "Device", "symbol": "R", "value": "1k",
                 "footprint": "Resistor:R", "rotation": 0},
            ],
            "nets": [{"name": "+5V", "nodes": ["J1.1", "R1.1"]},
                     {"name": "GND", "nodes": ["J1.2", "R1.2"]}],
        }
        snapshot = [
            {"ref": "R1", "lib_id": "Device:R", "value": "4.7k",
             "footprint": "Resistor:R", "rotation": 0,
             "pins": {"1": {"net": "+5V"}, "2": {"net": "GND"}}},
            {"ref": "C1", "lib_id": "Device:C", "value": "100nF",
             "footprint": "Capacitor:C", "rotation": 0,
             "pins": {"1": {"net": "+5V"}, "2": {"net": "GND"}}},
        ]
        with patch("pipeline.load_symbol"), patch("pipeline.symbol_pins", return_value={"1": "~", "2": "~"}):
            updated = apply_revision(original, json.dumps(snapshot))
        self.assertEqual({part.ref for part in updated.bom}, {"J1", "R1", "C1"})
        self.assertEqual(next(part.value for part in updated.bom if part.ref == "R1"), "4.7k")
        self.assertEqual({node for net in updated.nets for node in net.nodes},
                         {"J1.1", "J1.2", "R1.1", "R1.2", "C1.1", "C1.2"})

    def test_srd_footprint_requires_matching_symbol_pin_numbers(self):
        part = {"ref": "K1", "lib": "Relay", "symbol": "Relay_SPDT", "footprint": SRD_FORM_C_FOOTPRINT}
        self.assertIn("SANYOU_SRD_Form_C", check_component_selection([part])[0])
        self.assertEqual(check_component_selection([{**part, "symbol": "SANYOU_SRD_Form_C"}]), [])

    def test_srd_bom_normalizes_captured_missing_footprint_before_connecting(self):
        part = {"ref": "K1", "lib": "Relay", "symbol": "Relay_SPDT", "value": "SRD-05VDC-SL-C",
                "footprint": "Relay_THT:Relay_SPDT_Songle_SRD"}
        with patch("agent.load_symbol") as lookup:
            relay = agent.parse_bom_checked(json.dumps({"bom": [part]})).bom[0]
        lookup.assert_called_once_with("Relay", "SANYOU_SRD_Form_C")
        self.assertEqual(relay.footprint, SRD_FORM_C_FOOTPRINT)
        self.assertEqual(relay.value, part["value"])

    def test_replacing_connector_removes_obsolete_pin_and_preserves_other_nets(self):
        original = {
            "bom": [{"ref": "J1", "lib": "Connector_Generic", "symbol": "Conn_01x03"},
                    {"ref": "R1", "lib": "Device", "symbol": "R", "value": "10k"}],
            "nets": [{"name": "IN", "nodes": ["J1.3", "R1.1"]},
                     {"name": "OUT", "nodes": ["J1.2", "R1.2"]}],
            "no_connect": ["J1.1"],
        }
        edit = {"components": {"J1": {"symbol": "Conn_01x02"}}, "pin_nets": {"J1.1": "IN"}}
        with patch("pipeline.load_symbol"), patch("pipeline.symbol_pins", return_value={"1": "~", "2": "~"}):
            revised = apply_revision(original, json.dumps(edit))
            self.assertEqual({n.name: set(n.nodes) for n in revised.nets},
                             {"IN": {"J1.1", "R1.1"}, "OUT": {"J1.2", "R1.2"}})
            self.assertFalse(revised.no_connect)
            edit["pin_nets"]["J1.3"] = "IN"
            with self.assertRaisesRegex(ValueError, r"J1\.3"):
                apply_revision(original, json.dumps(edit))
        self.assertIn("J1.3", original["nets"][0]["nodes"])

    def test_adding_component_requires_valid_reference_and_complete_connections(self):
        fixture = Path(__file__).resolve().parent.parent / "fixtures/revise.json"
        design = json.loads(fixture.read_text(encoding="utf-8"))
        addition = {"components": {"C99": {"lib": "Device", "symbol": "C", "value": "100nF",
                                               "footprint": "Capacitor_SMD:C_0805_2012Metric"}}}
        with patch("pipeline.load_symbol"), patch("pipeline.symbol_pins", return_value={"1": "~", "2": "~"}):
            with self.assertRaisesRegex(ValueError, "新增器件必须显式连接"):
                apply_revision(design, json.dumps(addition))
            addition["pin_nets"] = {"C99.1": "+5V", "C99.2": "GND"}
            updated = apply_revision(design, json.dumps(addition))
            self.assertIn("C99.1", {node for net in updated.nets for node in net.nodes})
            self.assertIn("C99", {item.ref for item in updated.bom})
            row = {"ref": "C99", **addition["components"]["C99"]}
            wrapped = {**row, "pins": {"1": {"net": "+5V"}, "2": {"net": "GND"}}}
            self.assertEqual(apply_revision(design, json.dumps([wrapped])), updated)
            with self.assertRaisesRegex(ValueError, "新增器件 C99 缺少接线"):
                apply_revision(design, json.dumps([row]))
            with self.assertRaisesRegex(ValueError, "新增器件必须显式连接"):
                apply_revision(design, json.dumps([{**row, "pins": {"1": {"net": "+5V"}}}]))


class ErcTests(unittest.TestCase):
    def run_report(self, directory, data, rc=0):
        sch = Path(directory) / "test.kicad_sch"
        sch.touch()
        retained = Path(directory) / "retained.json"

        def subprocess_result(argv, **kwargs):
            Path(argv[argv.index("-o") + 1]).write_text(json.dumps(data), encoding="utf-8")
            return SimpleNamespace(returncode=rc, stderr="tool failed", stdout="")

        with patch.object(erc, "kicad_cli", return_value=Path("kicad-cli")), \
                patch.object(erc.subprocess, "run", side_effect=subprocess_result):
            result = erc.run_erc(sch, report_path=retained)
        return result, retained

    def test_reports_retained_and_only_errors_block(self):
        report = {"sheets": [{"violations": [
            {"severity": "warning", "type": "footprint_link_issues", "description": "warning"},
            {"severity": "error", "type": "pin_not_connected", "description": "unconnected"},
        ]}]}
        with tempfile.TemporaryDirectory() as directory:
            errors, retained = self.run_report(directory, report)
            self.assertEqual(len(errors), 1)
            self.assertIn("pin_not_connected", errors[0])
            self.assertEqual(json.loads(retained.read_text(encoding="utf-8")), report)

    def test_nonzero_exit_with_report_is_tool_failure(self):
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(erc.ErcExecutionError):
            self.run_report(directory, {"sheets": [{"violations": []}]}, rc=1)

    def test_malformed_reports_cannot_pass(self):
        for report in ({}, {"sheets": []}, {"sheets": [{}]},
                       {"sheets": [{"violations": [{"severity": "mystery"}]}]}):
            with tempfile.TemporaryDirectory() as directory, self.subTest(report=report), \
                    self.assertRaises(erc.ErcExecutionError):
                self.run_report(directory, report)

    def test_erc_failure_does_not_retry_or_accept_design(self):
        fixture = Path(__file__).resolve().parent.parent / "fixtures/revise.json"
        provider = SimpleNamespace(name="fake", complete=lambda *a, **kw: fixture.read_text(encoding="utf-8"))
        with patch.object(agent, "check_design", return_value=([], [], {})), \
                patch.object(agent, "check_assertions", return_value=[]), \
                patch.object(erc, "erc_for_design", side_effect=erc.ErcExecutionError("offline")) as tool:
            with self.assertRaises(erc.ErcExecutionError):
                agent.call_with_retry(provider, "revise", "system", "request", agent.parse_design)
            self.assertEqual(tool.call_count, 1)

    def test_candidate_netlist_mismatch_reaches_retry_before_delivery(self):
        fixture = Path(__file__).resolve().parent.parent / "fixtures/revise.json"
        replies = []
        provider = SimpleNamespace(complete=lambda system, user, **kw:
                                   replies.append(user) or fixture.read_text(encoding="utf-8"))
        with patch.object(agent, "check_design", return_value=([], [], {})), \
                patch.object(agent, "check_assertions", return_value=[]), \
                patch.object(erc, "erc_for_design", side_effect=[generate.NetlistMismatch("网表缺少 R1.1"), []]) as tool:
            design = agent.call_with_retry(provider, "revise", "system", "request", agent.parse_design)
        self.assertTrue(design.bom)
        self.assertIn("网表缺少 R1.1", replies[1])
        self.assertTrue(all(call.kwargs["verify_connectivity"] for call in tool.call_args_list))

    def test_netlist_export_cannot_reuse_a_stale_file(self):
        with tempfile.TemporaryDirectory() as directory:
            schematic = Path(directory) / "test.kicad_sch"
            netlist = schematic.with_suffix(".net")
            netlist.write_text("(export (nets))", encoding="utf-8")
            with patch.object(generate, "kicad_cli", return_value=Path("kicad-cli")), \
                    patch.object(generate.subprocess, "run", return_value=SimpleNamespace(returncode=0, stderr="", stdout="")), \
                    self.assertRaises(generate.NetlistExecutionError):
                generate.verify_schematic_connectivity({"nets": []}, schematic, netlist)
            self.assertEqual(netlist.read_text(encoding="utf-8"), "(export (nets))")

    def test_final_erc_failure_preserves_previous_output_files(self):
        fixture = Path(__file__).resolve().parent.parent / "fixtures/revise.json"
        design = Design.model_validate_json(fixture.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = RunLog("design", "test", SimpleNamespace(name="fixture"), root=root)
            previous = [root / name for name in ("saved.json", "saved.kicad_sch", "saved.net")]
            for path in previous:
                path.write_text("previous", encoding="utf-8")

            def generate_candidate(_, path):
                path.write_text("new schematic", encoding="utf-8")
                path.with_suffix(".net").write_text("new netlist", encoding="utf-8")

            with patch.object(validate_design, "validate", return_value=0), \
                    patch.object(agent, "generate_schematic", side_effect=generate_candidate), \
                    patch.object(erc, "run_erc", return_value=["电源冲突"]):
                self.assertEqual(agent._finish(design, previous[0], previous[1], run=run, use_erc=True), 1)
            self.assertEqual([path.read_text(encoding="utf-8") for path in previous], ["previous"] * 3)
            self.assertTrue((run.path / "design.kicad_sch").is_file())

    def test_erc_unavailable_requires_explicit_skip(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = SimpleNamespace(name="fake")
            run = RunLog("design", "test", provider, root=Path(directory))
            args = argparse.Namespace(command="design", no_erc=False)
            with patch.object(agent, "RunLog", return_value=run), patch.object(erc, "available", return_value=False):
                with self.assertRaises(erc.ErcExecutionError):
                    agent._start_run(args, provider, "test")
            self.assertEqual(run.data["erc"], "unavailable")
            args.no_erc = True
            with patch.object(agent, "RunLog", return_value=run):
                _, enabled = agent._start_run(args, provider, "test")
            self.assertFalse(enabled)
            self.assertEqual(run.data["erc"], "skipped_explicitly")


class RunLogTests(unittest.TestCase):
    def test_all_attempts_retained_and_secret_redacted(self):
        replies = iter(["invalid output SECRET", "valid output"])
        provider = SimpleNamespace(name="fake", api_key="SECRET", complete=lambda *a, **kw: next(replies))

        def parse(raw):
            if "invalid" in raw:
                raise ValueError("bad connection SECRET")
            return raw

        with tempfile.TemporaryDirectory() as directory:
            run = RunLog("design", "request SECRET", provider, root=Path(directory))
            result = agent.call_with_retry(provider, "connections", "system", "request", parse, run=run)
            run.finish(0)
            self.assertEqual(result, "valid output")
            self.assertEqual([a["status"] for a in run.data["attempts"]], ["rejected", "accepted"])
            self.assertTrue((run.path / "connections-01/response.txt").exists())
            self.assertTrue((run.path / "connections-02/response.txt").exists())
            retry = json.loads((run.path / "connections-02/request.json").read_text(encoding="utf-8"))
            self.assertIn("上次回答缺少可用的接线对象", retry["user"])
            self.assertNotIn("invalid output", retry["user"])
            for path in run.path.rglob("*"):
                if path.is_file():
                    self.assertNotIn("SECRET", path.read_text(encoding="utf-8"))
            another = RunLog("design", "request", provider, root=Path(directory))
            self.assertNotEqual(run.path, another.path)


class BypassedComponentTests(unittest.TestCase):
    def test_capacitor_bypass_is_blocked_without_assertions(self):
        self.assert_bypass("C", "100nF", True)

    def test_normal_resistor_bypass_blocks_zero_ohm_only_warns(self):
        self.assert_bypass("R", "10k", True)
        self.assert_bypass("R", "0R", False)

    def assert_bypass(self, symbol, value, should_block):
        data = {"bom": [{"ref": "C1", "lib": "Device", "symbol": symbol, "value": value}],
                "nets": [{"name": "SIGNAL", "nodes": ["C1.1", "C1.2"]}]}
        pins = {"1": PinInfo("1", "~", "passive"), "2": PinInfo("2", "~", "passive")}
        with patch.object(validate_design, "load_symbol"), \
                patch.object(validate_design, "symbol_pins", return_value={"1": "~", "2": "~"}), \
                patch.object(validate_design, "symbol_pin_details", return_value=pins):
            errors, warnings, _ = validate_design.check_design(data)
        self.assertEqual(bool(errors), should_block, errors)
        self.assertTrue(any("二端器件被短接" in e for e in [*errors, *warnings]))


class ReferenceContractTests(unittest.TestCase):
    def reference(self):
        bom = [{"ref": "U1", "lib": "MCU_Microchip_ATmega", "symbol": "ATmega328P-P"},
               {"ref": "J1", "lib": "Connector", "symbol": "AVR-ISP-6"},
               {"ref": "J2", "lib": "Connector_Generic", "symbol": "Conn_01x04"},
               {"ref": "R1", "lib": "Device", "symbol": "R"},
               {"ref": "SW1", "lib": "Switch", "symbol": "SW_Push"},
               {"ref": "Y1", "lib": "Device", "symbol": "Crystal_GND2"}]
        bom += [{"ref": f"C{i}", "lib": "Device", "symbol": "C"} for i in range(1, 6)]
        groups = {
            "VCC": ["U1.7", "U1.20", "J1.2", "J2.1", "R1.1", "C3.1", "C4.1"],
            "GND": ["U1.8", "U1.22", "J1.6", "J2.2", "C1.2", "C2.2", "C3.2", "C4.2", "C5.2", "SW1.2", "Y1.3"],
            "RESET": ["U1.1", "J1.5", "R1.2", "SW1.1"],
            "XTAL1": ["U1.9", "Y1.1", "C1.1"], "XTAL2": ["U1.10", "Y1.2", "C2.1"],
            "AREF": ["U1.21", "C5.1"], "MOSI": ["U1.17", "J1.4"],
            "MISO": ["U1.18", "J1.1"], "SCK": ["U1.19", "J1.3"],
            "TX": ["U1.3", "J2.3"], "RX": ["U1.2", "J2.4"],
        }
        data = {"meta": {"validation_profile": "atmega328p_minimal"}, "bom": bom,
                "nets": [{"name": k, "nodes": v} for k, v in groups.items()]}
        pins = {"U1": {"1": "~{RESET}/PC6", "2": "PD0", "3": "PD1", "7": "VCC", "8": "GND",
                       "9": "XTAL1/PB6", "10": "XTAL2/PB7", "14": "PB0", "15": "PB1", "16": "PB2",
                       "17": "PB3", "18": "PB4", "19": "PB5", "20": "AVCC", "21": "AREF", "22": "GND"}}
        return data, pins

    def test_real_spi_port_roles_not_self_reported_assertions(self):
        data, pins = self.reference()
        self.assertEqual(check_reference_design(data, pins), [])
        replacement = {"U1.17": "U1.14", "U1.18": "U1.15", "U1.19": "U1.16"}
        for net in data["nets"]:
            net["nodes"] = [replacement.get(p, p) for p in net["nodes"]]
        errors = check_reference_design(data, pins)
        self.assertEqual(len(errors), 3, errors)
        self.assertTrue(all("ISP" in error for error in errors))

    def test_missing_function_is_not_hidden_by_no_connect(self):
        data, pins = self.reference()
        data["no_connect"] = ["U1.21"]
        data["nets"] = [n for n in data["nets"] if n["name"] != "AREF"]
        self.assertTrue(any("AREF" in e for e in check_reference_design(data, pins)))

    def test_revise_cannot_remove_profile(self):
        fixture = Path(__file__).resolve().parent.parent / "fixtures/revise.json"
        with self.assertRaisesRegex(ValueError, "保留 meta.validation_profile"):
            agent.parse_design(fixture.read_text(encoding="utf-8"), use_erc=False,
                               required_profile="atmega328p_minimal")

    def test_datasheet_roles_follow_current_package_pin_table(self):
        # 相同端口在另一个封装脚号下也按真实符号映射，不硬编码 DIP 17。
        roles = port_functions("MCU_Microchip_ATmega", "ATmega328P-P", {"X": "PB3", "14": "PB0"})
        self.assertEqual(roles, {"X": "MOSI"})


if __name__ == "__main__":
    unittest.main()
