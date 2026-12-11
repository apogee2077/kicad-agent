"""Repeatable course workflow with fixed model replies and real local KiCad tools."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent
from chat_store import ROOT, ChatStore, write_json
from conversation import ConversationAgent
from kicad_env import kicad_version
from pcb_pipeline import build
from workbench_worker import execute


def component(ref, lib, symbol, value, footprint):
    return dict(ref=ref, lib=lib, symbol=symbol, value=value, footprint=footprint)


def header(ref, pins):
    return component(ref, "Connector_Generic", f"Conn_01x{pins:02}", ref,
                     f"Connector_PinHeader_2.54mm:PinHeader_1x{pins:02}_P2.54mm_Vertical")


RC_BOM = [header("J1", 3), header("J2", 2),
          component("R1", "Device", "R", "10k", "Resistor_SMD:R_0805_2012Metric"),
          component("C1", "Device", "C", "100nF", "Capacitor_SMD:C_0805_2012Metric")]
RC_NETS = {"IN": ["J1.1", "R1.1"], "OUT": ["J2.1", "R1.2", "C1.1"],
           "GND": ["J1.2", "J2.2", "C1.2"]}
BRIDGE_BOM = [header("J1", 2), header("J2", 2)] + [
    component(f"D{i}", "Diode", "1N5819", "1N5819", "Diode_THT:D_DO-41_SOD81_P10.16mm_Horizontal")
    for i in range(1, 5)]
BRIDGE_NETS = {"AC1": ["J1.1", "D1.2", "D3.1"], "AC2": ["J1.2", "D2.2", "D4.1"],
               "DC+": ["J2.1", "D1.1", "D2.1"], "GND": ["J2.2", "D3.2", "D4.2"]}
BUFFER_BOM = [header("J1", 4), header("J2", 3),
              component("U1", "Amplifier_Operational", "LM358", "LM358", "Package_DIP:DIP-8_W7.62mm"),
              component("C1", "Device", "C", "100nF", "Capacitor_SMD:C_0805_2012Metric")]
BUFFER_NETS = {"A_IN": ["J1.1", "U1.3"], "B_IN": ["J1.2", "U1.5"],
               "A_OUT": ["U1.1", "U1.2", "J2.1"], "B_OUT": ["U1.7", "U1.6", "J2.2"],
               "+5V": ["J1.3", "U1.8", "C1.1"], "GND": ["J1.4", "U1.4", "C1.2", "J2.3"]}


class ReplayProvider:
    name = "offline-replay"
    model = "fixed-test-responses"

    def __init__(self, **replies):
        self.replies = {step: iter(items) for step, items in replies.items()}

    def complete(self, system, user, *, step):
        response = next(self.replies[step])
        return response if isinstance(response, str) else json.dumps(response, ensure_ascii=False)


class LocalTools:
    capabilities = {action: action for action in ("design", "revise", "check")}

    def __init__(self, provider):
        self.provider = provider

    def execute(self, action, instruction, context, directory, stage):
        task = directory / "task.json"
        write_json(task, dict(action=action, instruction=instruction, context=context))
        with patch.object(agent, "make_provider", return_value=self.provider):
            return execute(task)


def verify_version(version, nets):
    assert version["erc_errors"] == 0 and version["previews"], version
    assert all(Path(version[key]).is_file() for key in ("design", "schematic", "netlist", "report"))
    data = json.loads(Path(version["design"]).read_text(encoding="utf-8"))
    assert {n["name"]: set(n["nodes"]) for n in data["nets"]} == {
        name: set(nodes) for name, nodes in nets.items()}
    return data


def verify_board(root, task, bom, expected, pcb, revise=False):
    request = task if not revise else "做一个四器件无源 RC 低通：J1 三脚输入，J1.1 信号、J1.2 地，J2 两脚输出，10k 和 100nF。"
    moves = {"pin_nets": {"J1.1": None, "J1.3": "IN"}}
    patch_response = {"components": {"R1": {"value": "22k"}}, **moves}
    connections = {"pin_nets": {node: name for name, nodes in expected.items() for node in nodes}}
    if revise:
        connections["no_connect"] = ["J1.3"]
    revise_task = "把 J1 的输入信号挪到第 3 脚并把 R1 改成 22k。"
    bad_task = "把输入信号改接到 J1 的第 99 脚。"
    messages = [("design", request)]
    if revise:
        messages.extend([("revise", revise_task), ("revise", bad_task), ("check", "重新检查当前版本。")])
    router = ReplayProvider(conversation=[{"action": action, "reply": "开始处理。", "instruction": message}
                                         for action, message in messages])
    replies = ReplayProvider(bom=[{"bom": bom}], connections=[[{"bom": bom}], [connections]],
                             revise=[patch_response] + [{"pin_nets": {"J1.99": "IN"}}] * 5)
    store = ChatStore(root / "chats")
    app = ConversationAgent(store, lambda: router, LocalTools(replies))
    chat = app.send(store.create()["id"], request)
    assert chat["status"] == "idle", chat["turns"][-1]
    first = store.current(chat)
    before = verify_version(first, expected)
    evidence = {"request": request, "generated": first}
    if revise:
        chat = app.send(chat["id"], revise_task)
        assert chat["status"] == "idle" and len(chat["versions"]) == 2, chat["turns"][-1]
        second = store.current(chat)
        after = verify_version(second, {**expected, "IN": ["J1.3", "R1.1"]})
        assert second["parent"] == first["id"] and after["no_connect"] == ["J1.1"]
        assert after["bom"] == [dict(p, value="22k") if p["ref"] == "R1" else p for p in before["bom"]]
        assert json.loads(Path(first["design"]).read_text(encoding="utf-8")) == before
        chat = app.send(chat["id"], bad_task)
        failed = chat["turns"][-1]
        assert chat["status"] == "failed" and chat["current_version"] == second["id"] and len(chat["versions"]) == 2
        assert "J1.99" in failed["error"], failed
        chat = app.send(chat["id"], "重新检查当前版本。")
        assert chat["status"] == "idle" and chat["current_version"] == second["id"]
        check = chat["turns"][-1]["result"]
        assert check["connectivity"] == "passed"

        from generate import NetlistMismatch
        task = root / "mismatched-check" / "task.json"
        write_json(task, {"action": "check", "context": {"current": {**second, "schematic": first["schematic"]}}})
        try:
            execute(task)
        except NetlistMismatch as exc:
            assert all(value in str(exc) for value in ("J1.1", "J1.3", "R1", "22k", "10k")), exc
            mismatch = str(exc)
        else:
            raise AssertionError("Rechecking a stale schematic should fail")
        evidence.update(revised=second, rejected=failed["result"]["run"], check=check, stale_schematic_rejected=mismatch)
    if pcb:
        evidence["pcb"] = build(Path(store.current(chat)["schematic"]), None, root / "pcb")
        assert evidence["pcb"]["ok"], evidence
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pcb", action="store_true", help="Also run the optional Freerouting and DRC workflow")
    args = parser.parse_args()
    root = ROOT / "out/general-acceptance" / uuid4().hex[:8]
    rc = verify_board(root / "rc", "RC low-pass", RC_BOM, RC_NETS, args.pcb, revise=True)
    bridge = verify_board(root / "bridge", "设计低压交流输入的 1N5819 全桥整流板；只需四只二极管和输入输出端子，输出不滤波。",
                          BRIDGE_BOM, BRIDGE_NETS, args.pcb)
    buffer = verify_board(root / "buffer", "做一块 LM358 双路电压跟随器板，外部稳压 5V，100nF 电源去耦，输入和输出分别引出。",
                          BUFFER_BOM, BUFFER_NETS, args.pcb)
    write_json(root / "result.json", {"mode": "fixed model replies", "kicad": kicad_version(),
                                     "rc": rc, "bridge": bridge, "buffer": buffer})
    print(f"PASS: {root / 'result.json'}", flush=True)


if __name__ == "__main__":
    main()
