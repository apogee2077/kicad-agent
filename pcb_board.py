"""KiCad-side placement and Specctra import. Run with KiCad's Python."""
from __future__ import annotations

import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import pcbnew as pcb

from sexpr import child, children, parse_file, value_of


def point(x, y):
    return pcb.VECTOR2I(pcb.FromMM(x), pcb.FromMM(y))


def footprint(board, library_root, identifier, ref, value, placement):
    if not re.fullmatch(r"[\w.+,-]+:[\w.+,-]+", identifier):
        raise ValueError(f"{ref}: invalid or missing library footprint {identifier!r}")
    library, name = identifier.split(":")
    part = pcb.FootprintLoad(str(library_root / f"{library}.pretty"), name)
    if part is None:
        raise ValueError(f"{ref}: footprint {identifier} could not be loaded")
    part.SetFPIDAsString(identifier)
    part.SetReference(ref)
    part.SetValue(value)
    part.Value().SetVisible(False)
    part.SetOrientationDegrees(placement[2])
    part.SetPosition(point(*placement[:2]))
    if len(placement) == 5:
        part.Reference().SetPosition(point(*placement[3:]))
        part.Reference().SetTextAngle(pcb.EDA_ANGLE(0, pcb.DEGREES_T))
    board.Add(part)
    return part


def netlist_entries(netlist):
    tree = parse_file(str(netlist))
    components = child(tree, "components")
    networks = child(tree, "nets")
    if components is None or networks is None:
        raise ValueError("The schematic export lacks components or networks")
    included = [item for item in children(components, "comp")
                if not value_of(item, "ref").startswith("#")
                and not any(value_of(prop, "name") == "exclude_from_board"
                            for prop in children(item, "property"))]
    return included, children(networks, "net"), children(child(tree, "libparts") or [], "libpart")


def overlapping_pad_aliases(footprint_tree, declared_pins, connected_pins):
    """Find extra pad numbers printed on exactly the same land as a schematic pin."""
    groups = defaultdict(list)
    pads = children(footprint_tree, "pad")
    occurrences = Counter(pad[1] for pad in pads)
    for pad in pads:
        number, kind = pad[1:3]
        layers = child(pad, "layers") or []
        if not number or kind != "smd" or set(layers[1:]) != {"F.Cu", "F.Mask", "F.Paste"}:
            continue
        # Require identical position, shape, layers, and local pad settings.
        geometry = tuple(sorted(repr(item) for item in pad[2:]
                                if not isinstance(item, list) or item[0] not in {"uuid", "tstamp"}))
        groups[geometry].append(number)

    aliases = {}
    for numbers in groups.values():
        numbers = set(numbers)
        declared = numbers & declared_pins
        if len(declared) == 1:
            target = next(iter(declared))
            if target in connected_pins:
                # Repeated numbers may also label separate lands.
                aliases.update((number, target) for number in numbers - declared if occurrences[number] == 1)
    return aliases


def auto_layout(netlist, library_root, spacing):
    """Place connected parts near one another using their real footprint bounds."""
    board = pcb.BOARD()
    entries, networks, _ = netlist_entries(netlist)
    sizes = {}
    for item in entries:
        ref = value_of(item, "ref")
        part = footprint(board, library_root, value_of(item, "footprint") or "", ref, "", [0, 0, 0])
        box = part.GetBoundingBox(False, False)
        sizes[ref] = tuple(pcb.ToMM(n) for n in (box.GetX(), box.GetY(), box.GetWidth(), box.GetHeight()))
    if not sizes:
        raise ValueError("Netlist contains no board components")
    neighbors = defaultdict(lambda: defaultdict(float))
    for net in networks:
        refs = sorted({value_of(node, "ref") for node in children(net, "node")} & sizes.keys())
        for ref in refs:
            for other in refs:
                if ref != other:
                    neighbors[ref][other] += 1 / len(refs)
    # Larger footprints establish the first placement. Prefer connected parts
    # for each subsequent placement and leave room for routing around courtyards.
    placed = {}
    remaining = set(sizes)
    gap = spacing
    while remaining:
        ref = max(remaining, key=lambda r: (sum(neighbors[r][a] for a in placed),
                                            sizes[r][2] * sizes[r][3], r))
        _, _, w, h = sizes[ref]
        xs = {0.0, *(x + width + gap for x, _, width, _ in placed.values())}
        ys = {0.0, *(y + height + gap for _, y, _, height in placed.values())}
        eligible = ((x, y) for x in sorted(xs) for y in sorted(ys)
                    if all(x + w + gap <= a + 1e-7 or a + bw + gap <= x + 1e-7
                           or y + h + gap <= b + 1e-7 or b + bh + gap <= y + 1e-7
                           for a, b, bw, bh in placed.values()))
        right = max((x + width for x, _, width, _ in placed.values()), default=0)
        bottom = max((y + height for _, y, _, height in placed.values()), default=0)

        def score(position):
            x, y = position
            width, height = max(right, x + w), max(bottom, y + h)
            wire = sum(neighbors[ref][r] * (abs(x + w / 2 - a - bw / 2) + abs(y + h / 2 - b - bh / 2))
                       for r, (a, b, bw, bh) in placed.items())
            return width + height + 0.2 * abs(width - height) + wire, y, x

        x, y = min(eligible, key=score)
        placed[ref] = (x, y, w, h)
        remaining.remove(ref)
    margin = 3
    origin = 30
    right = max(x + w for x, _, w, _ in placed.values())
    bottom = max(y + h for _, y, _, h in placed.values())
    placements = {}
    for ref, (x, y, w, _) in placed.items():
        offset_x, offset_y, _, _ = sizes[ref]
        placements[ref] = [origin + margin + x - offset_x, origin + margin + y - offset_y, 0,
                           origin + margin + x + w / 2, origin + margin + y - 0.85]
    result = {"outline": [origin, origin, origin + math.ceil(right + 2 * margin),
                          origin + math.ceil(bottom + 2 * margin)], "placements": placements}
    grounds = [value_of(net, "name") for net in networks if value_of(net, "name") in {"/GND", "GND"}]
    if len(grounds) == 1:
        result["ground"] = grounds[0]
    return result


def place(netlist, layout, library_root):
    board = pcb.BOARD()
    board.SetCopperLayerCount(2)
    left, top, right, bottom = layout["outline"]
    outline = pcb.PCB_SHAPE(board)
    outline.SetShape(pcb.SHAPE_T_RECT)
    outline.SetStart(point(left, top))
    outline.SetEnd(point(right, bottom))
    outline.SetLayer(pcb.Edge_Cuts)
    outline.SetWidth(pcb.FromMM(0.05))
    board.Add(outline)
    interior = pcb.BOX2I(point(left, top), point(right - left, bottom - top))
    included, networks, libparts = netlist_entries(netlist)
    placements = layout["placements"]
    refs = {value_of(item, "ref") for item in included}
    if not refs or refs != set(placements):
        raise ValueError(f"Placement mismatch. Missing: {sorted(refs - set(placements))}; "
                         f"not in schematic: {sorted(set(placements) - refs)}")
    declared_pins = {
        (value_of(symbol, "lib"), value_of(symbol, "part")): {
            value_of(pin, "num") for pin in children(child(symbol, "pins") or [], "pin")
        }
        for symbol in libparts
    }
    connected_pins = defaultdict(set)
    for network in networks:
        for node in children(network, "node"):
            connected_pins[value_of(node, "ref")].add(value_of(node, "pin"))

    parts = {}
    for item in included:
        ref = value_of(item, "ref")
        identifier = value_of(item, "footprint") or ""
        part = footprint(board, library_root, identifier,
                         ref, value_of(item, "value") or "", placements[ref])
        libsource = child(item, "libsource") or []
        pins = declared_pins.get((value_of(libsource, "lib"), value_of(libsource, "part")), set())
        pads = list(part.Pads())
        known_pins = pins | connected_pins[ref]
        if pins and any(pad.GetNumber() and pad.GetNumber() not in known_pins for pad in pads):
            library, name = identifier.split(":")
            footprint_tree = parse_file(str(library_root / f"{library}.pretty" / f"{name}.kicad_mod"))
            aliases = overlapping_pad_aliases(footprint_tree, known_pins, connected_pins[ref])
            for pad in pads:
                number = pad.GetNumber()
                if number in aliases:
                    pad.SetNumber(aliases[number])
                    print(f"{ref}: shared pad {number} uses schematic pin {aliases[number]}")
        sheet_path = value_of(child(item, "sheetpath") or [], "tstamps") or "/"
        symbol_id = (value_of(item, "tstamps") or "").split()
        if not symbol_id:
            raise ValueError(f"{ref}: missing source schematic UUID")
        part.SetPath(pcb.KIID_PATH(f"{sheet_path.rstrip('/')}/{symbol_id[0]}"))
        part.SetDNP(any(value_of(prop, "name") == "dnp" for prop in children(item, "property")))
        parts[ref] = part

    assigned = {}
    for network in networks:
        name = value_of(network, "name")
        if not name:
            raise ValueError("A schematic network has no name")
        nodes = [node for node in children(network, "node") if value_of(node, "ref") in parts]
        if not nodes:
            continue
        net = pcb.NETINFO_ITEM(board, name)
        board.Add(net)
        for node in nodes:
            ref, number = value_of(node, "ref"), value_of(node, "pin")
            pads = [pad for pad in parts[ref].Pads() if pad.GetNumber() == number]
            if not pads:
                raise ValueError(f"{ref}.{number}: no matching pad in {parts[ref].GetFPIDAsString()}")
            previous = assigned.setdefault((ref, number), name)
            if previous != name:
                raise ValueError(f"{ref}.{number} is assigned to {previous} and {name}")
            for pad in pads:
                pad.SetNet(net)

    for index, center in enumerate(layout.get("holes", []), 1):
        ref = f"H{index}"
        if ref in parts:
            raise ValueError(f"{ref}: mounting hole reference conflicts with the schematic")
        hole = footprint(board, library_root, "MountingHole:MountingHole_3.2mm_M3", ref, "M3", [*center, 0])
        hole.Reference().SetVisible(False)
        hole.SetBoardOnly(True)
        hole.SetExcludedFromBOM(True)
        hole.SetExcludedFromPosFiles(True)
    for part in board.GetFootprints():
        if not interior.Contains(part.GetBoundingBox(False, False)):
            raise ValueError(f"{part.GetReference()}: footprint extends beyond the board outline")
    for label, x, y in layout.get("silk", []):
        text = pcb.PCB_TEXT(board)
        text.SetText(label)
        text.SetPosition(point(x, y))
        text.SetTextSize(point(1, 1))
        text.SetTextThickness(pcb.FromMM(0.16))
        text.SetLayer(pcb.F_SilkS)
        board.Add(text)
    board.BuildConnectivity()
    return board


def finish(board, session, layout):
    if not pcb.ImportSpecctraSES(board, str(session)):
        raise ValueError("KiCad rejected the routing session")
    ground_name = layout.get("ground")
    if ground_name:
        ground = board.FindNet(ground_name)
        if ground is None:
            raise ValueError(f"Ground pour network {ground_name!r} does not exist")
        left, top, right, bottom = layout["outline"]
        inset = 0.55
        zone = pcb.ZONE(board)
        zone.SetLayer(pcb.B_Cu)
        zone.SetNet(ground)
        zone.SetLocalClearance(pcb.FromMM(0.30))
        zone.SetThermalReliefGap(pcb.FromMM(0.30))
        zone.SetThermalReliefSpokeWidth(pcb.FromMM(0.30))
        zone.SetPadConnection(pcb.ZONE_CONNECTION_THERMAL)
        polygon = zone.Outline()
        polygon.NewOutline()
        for x, y in ((left + inset, top + inset), (right - inset, top + inset),
                     (right - inset, bottom - inset), (left + inset, bottom - inset)):
            polygon.Append(point(x, y))
        board.Add(zone)
        board.BuildConnectivity()
        if not pcb.ZONE_FILLER(board).Fill(board.Zones()):
            raise ValueError("KiCad could not fill the ground zone")
    return board


def main():
    stage, source, layout_path, output, exchange = sys.argv[1:]
    if stage == "layout":
        layout = auto_layout(Path(source), Path(exchange), float(output))
        Path(layout_path).write_text(json.dumps(layout, indent=2), encoding="utf-8")
        return
    layout = json.loads(Path(layout_path).read_text(encoding="utf-8"))
    if stage == "place":
        board = place(Path(source), layout, Path(exchange))
    elif stage == "finish":
        board = finish(pcb.LoadBoard(source), Path(exchange), layout)
    else:
        raise ValueError(f"Unknown board stage {stage!r}")
    if not pcb.SaveBoard(output, board):
        raise ValueError(f"KiCad could not save {output}")
    if stage == "place" and not pcb.ExportSpecctraDSN(board, str(Path(output).with_suffix(".dsn"))):
        raise ValueError("KiCad could not export the Specctra design")


if __name__ == "__main__":
    main()
