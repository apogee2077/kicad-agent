"""Explicit live course acceptance with the production UI and a fresh store."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from chat_store import ROOT, ChatStore, write_json

PORT = 8082
URL = f"http://127.0.0.1:{PORT}"


def serve(directory, live, usb_only):
    from conversation import ConversationAgent
    from providers import make_provider
    from workbench_tools import PipelineTools
    import gui

    if live:
        provider = make_provider("openai")
        target = urlsplit(provider.base_url)
        if (target.scheme, target.netloc, target.path.rstrip("/"), target.query, target.fragment, provider.model) != (
            "https", "maas.qianwenaiapi.com", "/compatible-mode/v1", "", "", "qwen4-max"
        ):
            raise RuntimeError("Configured endpoint differs from the authorized acceptance endpoint")

    class OfflineUsbRouter:
        model = "offline-usb-router"

        def complete(self, system, user, *, step):
            if not json.loads(user)["history"]:
                return json.dumps({"action": "reply", "reply": "请确认供电方式和下载接口。"})
            # 复现 qwen4-max 返回单条决定数组的格式。
            return json.dumps([{"action": "design", "reply": "正在生成板载 USB 下载版。",
                                "instruction": "PDIP ATmega328P USB Micro-B + CH340C",
                                "reference_board": {"power": "usb_micro_b_ch340c"}}])

    class LocalUsbTools(PipelineTools):
        def execute(self, action, instruction, context, directory, stage):
            if action != "design" or (context.get("reference_board") or {}).get("power") != "usb_micro_b_ch340c":
                raise ValueError("USB 验收要求路由选择本地 USB 参考方案")
            return super().execute(action, instruction, context, directory, stage)

    gui.store = ChatStore(directory / "chats")
    gui.agent = ConversationAgent(gui.store, provider_factory=None if live else OfflineUsbRouter,
                                  tools=LocalUsbTools() if usb_only else None)
    gui.ui.run(host="127.0.0.1", port=PORT, title="KiCad Agent 课程验收", reload=False, show=False)


def check_relay_topology(design):
    from kiutils.utils import sexpr
    from device_rules import symbol_pin_functions
    from kicad_env import kicad_cli
    from symbol_lib import load_symbol, symbol_pins

    def part(lib, symbol):
        matches = [item for item in design["bom"] if (item["lib"], item["symbol"]) == (lib, symbol)]
        assert len(matches) == 1, (lib, symbol, matches)
        return matches[0]["ref"]

    relay, = [item for item in design["bom"] if item["lib"] == "Relay"]
    pins = symbol_pins(load_symbol(relay["lib"], relay["symbol"]))
    library, footprint = relay["footprint"].split(":", 1)
    root = Path(os.environ.get("KICAD_FOOTPRINTS_DIR") or kicad_cli().parent.parent / "share/kicad/footprints")
    footprint_path = root / f"{library}.pretty" / f"{footprint}.kicad_mod"
    pads = {str(item[1]) for item in sexpr.parse_sexp(footprint_path.read_text(encoding="utf-8"))
            if isinstance(item, list) and item[0] == "pad" and item[1]}
    assert set(pins) <= pads, (relay, pins, pads)
    functions = symbol_pin_functions(relay["lib"], relay["symbol"], pins) or pins
    assert sorted(functions.values()) == ["COIL", "COIL", "COM", "NC", "NO"], relay
    assert "05V" in relay["value"].upper() or "5V" in relay["value"].upper(), relay
    transistor = part("Transistor_BJT", "SS8050")
    diode, = [item["ref"] for item in design["bom"] if item["value"].upper() == "1N4148"]
    terminal = part("Connector_Generic", "Conn_01x03")
    power = part("Connector_Generic", "Conn_01x02")
    control = part("Connector_Generic", "Conn_01x01")
    led = part("Device", "LED")
    nets = {node: frozenset(net["nodes"]) for net in design["nets"] for node in net["nodes"]}
    supply, ground = nets[f"{power}.1"], nets[f"{power}.2"]
    collector = nets[f"{transistor}.3"]
    assert len({supply, ground, collector}) == 3
    assert f"{transistor}.2" in ground
    assert f"{diode}.1" in supply and f"{diode}.2" in collector
    assert {nets[f"{relay['ref']}.{number}"] for number, role in functions.items() if role == "COIL"} == {
        supply, collector}
    for terminal_pin, role in enumerate(("COM", "NO", "NC"), 1):
        relay_pin = next(number for number, function in functions.items() if function == role)
        assert nets[f"{relay['ref']}.{relay_pin}"] == {f"{relay['ref']}.{relay_pin}", f"{terminal}.{terminal_pin}"}
    resistors = [item for item in design["bom"] if item["lib"] == "Device" and item["symbol"] in {"R", "R_Small"}]
    base_nets = {nets[f"{control}.1"], nets[f"{transistor}.1"]}
    assert len(base_nets) == 2
    base, = [item for item in resistors if {nets[f"{item['ref']}.{pin}"] for pin in (1, 2)} == base_nets]
    anode, cathode = nets[f"{led}.2"], nets[f"{led}.1"]
    resistor_nets = [{nets[f"{item['ref']}.{pin}"] for pin in (1, 2)} for item in resistors]
    assert ((cathode == ground and anode != supply and {supply, anode} in resistor_nets)
            or (anode == supply and cathode != ground and {cathode, ground} in resistor_nets))
    return base


def check_arduino_external_topology(design):
    from device_rules import EXTERNAL_5V_PROFILE, check_reference_design
    from symbol_lib import load_symbol, symbol_pins

    bom = design["bom"]
    assert len(bom) == 12 and not design["unmatched"], bom
    assert all(item["lib"] not in {"Interface_USB", "Regulator_Linear"} and item["symbol"] != "LED"
               for item in bom), bom
    isp, = [part for part in bom if (part["lib"], part["symbol"]) == ("Connector", "AVR-ISP-6")
            or "ISP" in part["value"].upper()]
    # The named 2x3 header and AVR-ISP-6 symbol use the same six pin numbers.
    known_pins = {item["ref"]: symbol_pins(load_symbol(item["lib"], item["symbol"])) for item in bom}
    assert set(known_pins[isp["ref"]]) == {"1", "2", "3", "4", "5", "6"}
    normalized = {**design, "meta": {**design["meta"], "validation_profile": EXTERNAL_5V_PROFILE},
                  "bom": [{**item, "lib": "Connector", "symbol": "AVR-ISP-6"} if item is isp else item
                          for item in bom]}
    assert not (errors := check_reference_design(normalized, known_pins)), errors
    by_value = [part["value"].lower().replace("ω", "").replace(" ", "") for part in bom]
    assert by_value.count("22pf") == 2 and by_value.count("100nf") == 3
    assert "16mhz" in by_value and "10k" in by_value
    mcu = next(part["ref"] for part in bom if part["symbol"] == "ATmega328P-P")
    uart = next(part["ref"] for part in bom if part["symbol"] == "Conn_01x04")
    net_of = {node: net["name"] for net in design["nets"] for node in net["nodes"]}
    for pin, mcu_pin in (("1", "7"), ("2", "8"), ("3", "3"), ("4", "2")):
        assert net_of[f"{uart}.{pin}"] == net_of[f"{mcu}.{mcu_pin}"], (uart, pin)


def check_arduino_usb_topology(design):
    from device_rules import USB_5V_PROFILE, check_reference_design
    from symbol_lib import load_symbol, symbol_pins

    bom = design["bom"]
    assert not design["unmatched"], design["unmatched"]
    assert not any(part["lib"] == "Regulator_Linear" or part["symbol"] == "Conn_01x02" for part in bom), bom
    pins = {part["ref"]: symbol_pins(load_symbol(part["lib"], part["symbol"])) for part in bom}
    checked = {**design, "meta": {**design.get("meta", {}), "validation_profile": USB_5V_PROFILE}}
    assert not (problems := check_reference_design(checked, pins)), problems

    parts = {(part["lib"], part["symbol"]): part["ref"] for part in bom}
    mcu = parts["MCU_Microchip_ATmega", "ATmega328P-P"]
    ch340 = parts["Interface_USB", "CH340C"]
    net_of = {node: net["name"] for net in design["nets"] for node in net["nodes"]}
    ground, supply, reset = (net_of[f"{mcu}.{pin}"] for pin in (8, 7, 1))

    def value_between(value, symbols, left, right):
        return any(part["symbol"] in symbols and part["value"].strip().casefold() == value
                   and {net_of.get(f"{part['ref']}.{pin}") for pin in (1, 2)} == {left, right}
                   for part in bom)

    assert value_between("100nf", {"C", "C_Small"}, net_of[f"{ch340}.13"], reset)
    assert value_between("100nf", {"C", "C_Small"}, net_of[f"{ch340}.4"], ground)
    assert value_between("10k", {"R", "R_Small"}, reset, supply)
    for pin in (9, 10):
        assert value_between("22pf", {"C", "C_Small"}, net_of[f"{mcu}.{pin}"], ground)
    assert value_between("16mhz", {"Crystal", "Crystal_GND2"},
                         net_of[f"{mcu}.9"], net_of[f"{mcu}.10"])


def browser_check(directory, usb_only=False, live=False, team_case=None):
    from playwright.sync_api import sync_playwright

    store = ChatStore(directory / "chats")
    results = []
    errors = []
    result_file = directory / "result.json"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(URL)

        def new_chat():
            known = {chat["id"] for chat in store.list()}
            page.get_by_role("button", name="＋ 新建会话", exact=True).click()
            for _ in range(40):
                created = {chat["id"] for chat in store.list()} - known
                if len(created) == 1:
                    return created.pop()
                page.wait_for_timeout(100)
            raise AssertionError("Browser did not create a chat")

        def send(chat_id, message, action):
            turn_count = len(store.load(chat_id)["turns"])
            page.locator("textarea").fill(message)
            page.get_by_role("button", name="发送", exact=True).click()
            deadline = time.monotonic() + 330
            while time.monotonic() < deadline:
                chat = store.load(chat_id)
                if len(chat["turns"]) > turn_count and chat["status"] != "running":
                    turn = chat["turns"][-1]
                    assert chat["status"] == "idle" and turn["action"] == action, turn
                    return chat
                page.wait_for_timeout(350)
            raise AssertionError(f"Turn exceeded test budget: {chat_id}")

        def design_and_download(chat):
            version = store.current(chat)
            assert version and not version["erc_errors"], version
            for kind in ("design", "schematic", "netlist", "erc", "preview"):
                response = page.request.get(f"{URL}/artifact/{chat['id']}/{version['id']}/{kind}")
                assert response.ok and response.body(), (kind, response.status)
            return json.loads(Path(version["design"]).read_text(encoding="utf-8")), version

        def record(name, chat, version):
            run = json.loads((Path(version["run"]) / "run.json").read_text(encoding="utf-8"))
            results.append({"name": name, "chat_id": chat["id"], "schematic": version["schematic"],
                            "run": version["run"], "router_model": chat["turns"][-1]["model"],
                            "worker_provider": run["provider"], "worker_attempts": len(run["attempts"]),
                            "components": version["components"], "nets": version["nets"],
                            "erc_errors": version["erc_errors"], "erc_warnings": version["erc_warnings"]})
            write_json(result_file, {"checks": results, "browser_errors": errors})
            print(name, version["run"], flush=True)

        if team_case:
            tasks = json.loads((ROOT / "eval/tasks.json").read_text(encoding="utf-8-sig"))
            task = next(item for item in tasks if item["id"] == team_case)
            chat_id = new_chat()
            page.get_by_text("多 Agent 协作生成", exact=True).click()
            chat = send(chat_id, task["requirement"], "design")
            original, version = design_and_download(chat)
            page.get_by_role("tab", name="检查", exact=True).click()
            page.get_by_text("多 Agent 审查", exact=True).click()
            review = page.request.get(f"{URL}/artifact/{chat_id}/{version['id']}/team-review")
            assert review.ok and review.json()["status"] == "accepted"
            if team_case in {"T07", "T08"}:
                check_topology = check_arduino_external_topology if team_case == "T07" else check_arduino_usb_topology
                check_topology(original)
                record(f"{team_case}-team-design", chat, version)
                assert results[-1]["worker_provider"] == "openai"
                assert not errors, errors
                write_json(result_file, {"ok": True, "checks": results, "browser_errors": errors})
                return
            base = check_relay_topology(original)
            assert base["value"].lower().replace("ω", "").strip() in {"1k", "1k0", "1.0k", "1000"}, base
            record("T05-team-design", chat, version)
            assert results[-1]["worker_provider"] == "openai"
            chat = send(chat_id, task["revise"], "revise")
            revised, version = design_and_download(chat)
            new_base = check_relay_topology(revised)
            assert new_base["ref"] == base["ref"]
            assert new_base["value"].lower().replace("ω", "").strip() in {"2.2k", "2k2", "2200"}, new_base
            assert original["nets"] == revised["nets"]
            assert [item for item in original["bom"] if item["ref"] != base["ref"]] == [
                item for item in revised["bom"] if item["ref"] != base["ref"]]
            record("T05-revise", chat, version)
            chat = send(chat_id, "重新检查当前版本原理图。", "check")
            assert chat["current_version"] == version["id"] and len(chat["versions"]) == 2
            assert chat["turns"][-1]["result"]["erc_errors"] == 0
            results.append({"name": "T05-check", "chat_id": chat_id, **chat["turns"][-1]["result"]})
            assert not errors, errors
            write_json(result_file, {"ok": True, "checks": results, "browser_errors": errors})
            return

        if usb_only:
            chat_id = new_chat()
            initial = "请帮我设计一块 Arduino 最小系统板。" if live else "设计一块arduino最小系统板"
            confirmation = ("复现 USB 预设样板。整板从板上的 USB 口取电，也用同一个口通过板载 USB 转串口下载程序。"
                            if live else "复现 USB 预设样板，板载 USB 口取电并通过 USB 转串口下载。")
            send(chat_id, initial, "reply")
            chat = send(chat_id, confirmation, "design")
            assert len(chat["versions"]) == 1, chat["versions"]
            design, version = design_and_download(chat)
            assert version["erc_warnings"] == 0, version
            assert design["meta"]["validation_profile"] == "atmega328p_usb_5v_ch340c", design["meta"]
            for expected in ({"J3.1", "U1.7", "U1.20", "U2.16"}, {"J3.3", "U2.5"}, {"J3.2", "U2.6"},
                             {"U2.2", "U1.2"}, {"U2.3", "U1.3"}, {"U2.13", "C10.1"}, {"C10.2", "U1.1"}):
                assert any(expected <= set(net["nodes"]) for net in design["nets"]), expected
            record("arduino-usb-design", chat, version)
            assert not errors, errors
            write_json(result_file, {"ok": True, "checks": results, "browser_errors": errors})
            return

        for trial in (1, 2):
            chat_id = new_chat()
            if trial == 1:
                send(chat_id, "设计一块 Arduino 最小系统板。", "reply")
            chat = send(chat_id, "复现外部 5V 的 Arduino 预设样板。使用外部稳压 5V，PDIP-28，16MHz 晶振和手动复位，"
                        "标准 AVR ISP 和四针 UART。不需要板载 USB 转串口、稳压器、指示灯或反接保护。", "design")
            original, version = design_and_download(chat)
            assert original["meta"]["validation_profile"] == "atmega328p_external_5v"
            assert any({"J3.1", "U1.7", "U1.20"} <= set(net["nodes"]) for net in original["nets"])
            assert len(original["bom"]) == 12
            record(f"arduino-design-{trial}", chat, version)
            if trial == 1:
                chat = send(chat_id, "把 R1 的阻值改成 4.7k，其他保持不变。", "revise")
                revised, version = design_and_download(chat)
                next(item for item in original["bom"] if item["ref"] == "R1")["value"] = "4.7k"
                assert revised == original
                record("arduino-revise", chat, version)

        chat = send(new_chat(), "设计一个外部直流稳压 5V 的红色 LED 指示灯。用两针排针接入 +5V 和 GND，"
                    "一颗红色 LED 和 1kΩ 电阻串联。只要这三个器件，无需 MCU 或开关。", "design")
        design, version = design_and_download(chat)
        roles = {item["symbol"]: item["ref"] for item in design["bom"]}
        assert len(design["bom"]) == 3 and all(key in roles for key in ("Conn_01x02", "LED", "R")), roles
        assert next(item["value"] for item in design["bom"] if item["symbol"] == "R").lower().replace("ω", "") == "1k"
        assert len(design["nets"]) == 3 and not design["unmatched"], design
        ground = next(net["nodes"] for net in design["nets"] if net["name"] == "GND")
        assert f"{roles['LED']}.1" in ground and any(node.startswith(roles["Conn_01x02"] + ".") for node in ground)
        anode = next(net["nodes"] for net in design["nets"] if f"{roles['LED']}.2" in net["nodes"])
        assert any(node.startswith(roles["R"] + ".") for node in anode)
        record("led-llm-design", chat, version)
        assert results[-1]["worker_provider"] == "openai" and results[-1]["worker_attempts"] >= 2
        assert not errors, errors
        write_json(result_file, {"ok": True, "checks": results, "browser_errors": errors})
        browser.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--offline-usb", action="store_true")
    parser.add_argument("--serve", type=Path)
    parser.add_argument("--usb-only", action="store_true")
    parser.add_argument("--team-case", nargs="?", const="T05", choices=("T05", "T07", "T08"))
    args = parser.parse_args()
    if args.team_case and (not args.live or args.usb_only):
        parser.error("--team-case requires --live and runs separately from --usb-only")
    usb_only = args.usb_only or args.offline_usb
    if args.serve:
        serve(args.serve, args.live, usb_only)
        return
    directory = ROOT / "out/course-acceptance" / uuid4().hex[:8]
    directory.mkdir(parents=True)
    print(f"Acceptance: {directory}", flush=True)
    mode_arg = "--live" if args.live else "--offline-usb"
    command = [sys.executable, "-u", __file__, mode_arg, "--serve", str(directory)]
    if usb_only:
        command.append("--usb-only")
    with subprocess.Popen(command,
                          creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0) as server:
        try:
            for _ in range(50):
                if server.poll() is not None:
                    raise RuntimeError(f"Acceptance server exited with {server.returncode}")
                try:
                    with urlopen(f"{URL}/workbench-health", timeout=1):
                        break
                except OSError:
                    time.sleep(0.2)
            else:
                raise RuntimeError("Acceptance server did not start")
            browser_check(directory, usb_only=usb_only, live=args.live, team_case=args.team_case)
        finally:
            if server.poll() is None:
                server.terminate()
                server.wait(timeout=10)


if __name__ == "__main__":
    main()
