"""Compose the supported ATmega328P board from checked KiCad symbols."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from device_rules import ATMEGA_SYMBOL, EXTERNAL_5V_PROFILE, EXTERNAL_USB_PROFILE, USB_5V_PROFILE
from schema import BomItem, BomStage, ConnectionStage
from symbol_lib import load_symbol, symbol_pins

VALUE = r"^[0-9]+(?:\.[0-9]+)?\s*[A-Za-zµμΩ]*$"


class ReferenceBoard(BaseModel):
    model_config = ConfigDict(extra="forbid")

    power: Literal["external_5v", "usb_micro_b_ch340c", "external_5v_usb_download"] = "external_5v"
    clock_load: str = Field(default="22pF", pattern=VALUE, max_length=24)
    reset_pullup: str = Field(default="10k", pattern=VALUE, max_length=24)
    reset_capacitor: str | None = Field(default=None, pattern=VALUE, max_length=24)
    power_led: bool = False
    reverse_protection: bool = False
    io_headers: bool = False


def make_board(plan: ReferenceBoard) -> tuple[BomStage, ConnectionStage]:
    parts: list[BomItem] = []
    blocks: dict[str, list[str]] = {}
    nets: dict[str, list[str]] = {}
    owners: dict[str, str] = {}

    def part(block, ref, lib, symbol, value, footprint):
        parts.append(BomItem(ref=ref, lib=lib, symbol=symbol, value=value, footprint=footprint))
        blocks.setdefault(block, []).append(ref)
        return symbol_pins(load_symbol(lib, symbol))

    def attach(net, *nodes):
        for node in nodes:
            if node in owners:
                raise ValueError(f"{node} 已属于 {owners[node]}，不能再分配至 {net}")
            owners[node] = net
            nets.setdefault(net, []).append(node)

    def capacitor(block, ref, value, first, second):
        part(block, ref, "Device", "C", value, "Capacitor_SMD:C_0603_1608Metric")
        attach(first, f"{ref}.1")
        attach(second, f"{ref}.2")

    usb_power = plan.power == "usb_micro_b_ch340c"
    external_usb = plan.power == "external_5v_usb_download"
    if usb_power and plan.reverse_protection:
        raise ValueError("USB 供电方案不支持额外串联反接保护二极管")
    supply = "VCC" if plan.reverse_protection else "+5V"
    pins = part("mcu", "U1", *ATMEGA_SYMBOL, "ATmega328P-PU", "Package_DIP:DIP-28_W7.62mm")
    functions = {"PC6": "RESET", "PD0": "MCU_RX", "PD1": "MCU_TX", "VCC": supply, "AVCC": supply,
                 "GND": "GND", "PB6": "XTAL1", "PB7": "XTAL2", "AREF": "AREF",
                 "PB3": "MOSI", "PB4": "MISO", "PB5": "SCK"}
    if plan.io_headers:
        functions.update({f"PC{i}": f"ADC{i}" for i in range(6)})
        functions.update({f"PD{i}": f"D{i}" for i in range(2, 8)})
        functions.update({f"PB{i}": f"D{i + 8}" for i in range(3)})
    for number, name in pins.items():
        net = next((functions[token] for token in re.split(r"[/~{}]+", name) if token in functions), None)
        if net:
            attach(net, f"U1.{number}")

    header = "Connector_PinHeader_2.54mm:PinHeader_1x"
    if usb_power or external_usb:
        bridge_supply = "USB_VBUS" if external_usb else supply
        usb_ref = "J4" if external_usb else "J3"
        usb = part("usb", usb_ref, "Connector", "USB_B_Micro", "10103594-0001LF",
                   "Connector_USB:USB_Micro-B_Amphenol_10103594-0001LF_Horizontal")
        bridge = part("usb", "U2", "Interface_USB", "CH340C", "CH340C", "Package_SO:SOIC-16_3.9x9.9mm_P1.27mm")
        usb_nets = {"VBUS": bridge_supply, "GND": "GND", "Shield": "GND", "D+": "USB_DP", "D-": "USB_DM"}
        bridge_nets = {"VCC": bridge_supply, "GND": "GND", "UD+": "USB_DP", "UD-": "USB_DM", "V3": "USB_V3",
                       "TXD": "CH_TX" if external_usb else "MCU_RX",
                       "RXD": "CH_RX" if external_usb else "MCU_TX",
                       "DTR": "CH_DTR" if external_usb else "USB_DTR"}
        for ref, pin_names, pin_nets in ((usb_ref, usb, usb_nets), ("U2", bridge, bridge_nets)):
            for number, name in pin_names.items():
                if net := pin_nets.get(name.strip("~{}")):
                    attach(net, f"{ref}.{number}")
        capacitor("usb", "C7", "100nF", "USB_V3", "GND")
        capacitor("usb", "C8", "100nF", bridge_supply, "GND")
        capacitor("usb", "C9", "4.7uF", bridge_supply, "GND")
        capacitor("usb", "C10", "100nF", "USB_DTR", "RESET")
        part("reset", "D3", "Device", "D", "1N4148W", "Diode_SMD:D_SOD-123")
        attach(supply, "D3.1")
        attach("RESET", "D3.2")
    if external_usb:
        translator = part("usb", "U3", "Logic_LevelTranslator", "TXU0304PW", "TXU0304PW",
                          "Package_SO:TSSOP-14_4.4x5mm_P0.65mm")
        # A-side CH340C and B-side AVR are independently powered. The TXU0304
        # places its outputs in high impedance when either rail is disconnected.
        translator_nets = {"V_{CCA}": "USB_VBUS", "V_{CCB}": supply, "OE": "USB_VBUS", "GND": "GND",
                           "A1": "CH_TX", "B1Y": "MCU_RX", "B4": "MCU_TX", "A4Y": "CH_RX",
                           "A2": "CH_DTR", "B2Y": "USB_DTR", "A3": "GND"}
        for number, name in translator.items():
            if name in translator_nets:
                attach(translator_nets[name], f"U3.{number}")
        capacitor("usb", "C11", "100nF", "USB_VBUS", "GND")
        capacitor("usb", "C12", "100nF", supply, "GND")
        for ref, net in (("R3", "MCU_RX"), ("R4", "USB_DTR")):
            part("usb", ref, "Device", "R", "47k", "Resistor_SMD:R_0603_1608Metric")
            attach(supply, f"{ref}.1")
            attach(net, f"{ref}.2")
    if not usb_power:
        part("power", "J3", "Connector_Generic", "Conn_01x02", "5V IN", header + "02_P2.54mm_Vertical")
        attach("GND", "J3.2")
        if plan.reverse_protection:
            part("power", "D1", "Device", "D_Schottky", "1N5819", "Diode_THT:D_DO-41_SOD81_P10.16mm_Horizontal")
            attach("VIN", "J3.1", "D1.2")
            attach(supply, "D1.1")
        else:
            attach(supply, "J3.1")
    capacitor("power", "C3", "100nF", supply, "GND")
    capacitor("power", "C4", "100nF", supply, "GND")
    capacitor("power", "C5", "100nF", "AREF", "GND")

    part("clock", "Y1", "Device", "Crystal", "16MHz", "Crystal:Crystal_HC49-U_Vertical")
    attach("XTAL1", "Y1.1")
    attach("XTAL2", "Y1.2")
    capacitor("clock", "C1", plan.clock_load, "XTAL1", "GND")
    capacitor("clock", "C2", plan.clock_load, "XTAL2", "GND")

    resistor = "Resistor_SMD:R_0603_1608Metric"
    part("reset", "R1", "Device", "R", plan.reset_pullup, resistor)
    part("reset", "SW1", "Switch", "SW_Push", "Reset", "Button_Switch_THT:SW_PUSH_6mm_H4.3mm")
    attach(supply, "R1.1")
    attach("RESET", "R1.2", "SW1.1")
    attach("GND", "SW1.2")
    if plan.reset_capacitor:
        capacitor("reset", "C6", plan.reset_capacitor, "RESET", "GND")

    isp = part("interfaces", "J1", "Connector", "AVR-ISP-6", "ISP",
               "Connector_PinHeader_2.54mm:PinHeader_2x03_P2.54mm_Vertical")
    isp_nets = {"MISO": "MISO", "MOSI": "MOSI", "SCK": "SCK", "RST": "RESET", "VCC": supply, "GND": "GND"}
    for number, name in isp.items():
        attach(isp_nets[name.strip("~{}")], f"J1.{number}")
    part("interfaces", "J2", "Connector_Generic", "Conn_01x04", "UART", header + "04_P2.54mm_Vertical")
    for number, net in enumerate(("MCU_TX", "MCU_RX", "GND", supply), start=1):
        attach(net, f"J2.{number}")

    if plan.io_headers:
        for ref, label, signals in (
            ("J5" if external_usb else "J4", "Analog A0-A5", tuple(f"ADC{i}" for i in range(6))),
            ("J6" if external_usb else "J5", "Digital D2-D7", tuple(f"D{i}" for i in range(2, 8))),
            ("J7" if external_usb else "J6", "Digital D8-D13", ("D8", "D9", "D10", "MOSI", "MISO", "SCK")),
        ):
            part("interfaces", ref, "Connector_Generic", "Conn_01x06", label, header + "06_P2.54mm_Vertical")
            for number, net in enumerate(signals, start=1):
                attach(net, f"{ref}.{number}")

    if plan.power_led:
        part("indicator", "R2", "Device", "R", "1k", resistor)
        part("indicator", "D2", "Device", "LED", "Red", "LED_THT:LED_D5.0mm")
        attach(supply, "R2.1")
        attach("LED_A", "R2.2", "D2.2")
        attach("GND", "D2.1")

    profile = EXTERNAL_USB_PROFILE if external_usb else USB_5V_PROFILE if usb_power else EXTERNAL_5V_PROFILE
    meta = {"name": "ATmega328P 最小系统", "validation_profile": profile}
    return BomStage(bom=parts, blocks=blocks, meta=meta), ConnectionStage(
        nets=[{"name": name, "nodes": nodes} for name, nodes in nets.items()])
