"""NiceGUI 自然语言电路设计工作台。页面只展示会话与结果，不包含电路规则。"""
from __future__ import annotations

import json
import os
import subprocess
from html import escape
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse
from nicegui import app, run, ui

from chat_store import ROOT, ChatStore
from conversation import ConversationAgent, is_clarification_reply
from launch_gui import source_version
from pcb_explanation import load_annotations
from pcb_pipeline import (ARTIFACTS as PCB_ARTIFACTS, build as build_pcb,
                          check_report as check_pcb_report, latest_drc_failure)

SOURCE_VERSION = source_version()
store = ChatStore()
agent = ConversationAgent(store)


@app.get("/workbench-health")
def health():
    return {"application": "kicad-agent-workbench", "status": "ready", "source_version": SOURCE_VERSION}


@app.get("/artifact/{chat_id}/{version_id}/{kind}")
def artifact(chat_id: str, version_id: str, kind: str):
    try:
        chat = store.load(chat_id)
        version = next(v for v in chat["versions"] if v["id"] == version_id)
        if kind == "preview":
            paths = version.get("previews", [])
            if not paths:
                raise ValueError
            path = store.artifact(paths[0])
            media = "image/svg+xml"
        elif kind == "pcb-failure-drc":
            schematic = store.artifact(version["schematic"])
            path = latest_drc_failure(schematic.parent / "pcb")
            if path is None:
                raise ValueError
            path = store.artifact(path)
            media = "application/json"
        elif kind in PCB_ARTIFACTS:
            filename, media = PCB_ARTIFACTS[kind]
            schematic = store.artifact(version["schematic"])
            path = store.artifact(schematic.parent / "pcb" / filename)
        elif kind == "team-review":
            path = store.artifact(version["team_report"])
            media = "application/json"
        elif kind in {"design", "schematic", "netlist", "erc"}:
            path = store.artifact(version["report" if kind == "erc" else kind])
            media = {"design": "application/json", "schematic": "application/octet-stream",
                     "netlist": "text/plain", "erc": "application/json"}[kind]
        else:
            raise ValueError
    except (ValueError, KeyError, StopIteration, OSError):
        raise HTTPException(status_code=404, detail="产物不存在") from None
    inline = kind in {"preview", "pcb-preview"}
    return FileResponse(path, media_type=media, filename=None if inline else path.name,
                        content_disposition_type="inline" if inline else "attachment")


def render_annotated_pcb(url, aspect, annotations):
    palette = {"电源": "#71edbe", "主控": "#c2a8ff", "接口": "#6df0ff",
               "控制": "#ffcc76", "信号": "#ff9fcb", "器件": "#d3e7f3"}
    by_ref = {item.ref: item for item in annotations}
    markers = {}
    for item in annotations:
        x, y = item.anchor
        candidates = [(x + dx, y + dy) for dx, dy in
                      ((4, -4), (-4, -4), (4, 4), (-4, 4), (0, -8), (0, 8), (0, 0))]
        usable = [(a, b) for a, b in candidates if 6 <= a <= 94 and 5 <= b <= 95]
        markers[item.ref] = next(((a, b) for a, b in usable
                                  if all(abs(a - c) >= 9 or abs(b - d) >= 7 for c, d in markers.values())),
                                 usable[0] if usable else (max(6, min(x, 94)), max(5, min(y, 95))))

    selected = next(iter(by_ref), None)
    views = []

    def show_detail(panel, item):
        panel.clear()
        if item is None:
            return
        color = palette[item.category]
        with panel, ui.column().classes("pcb-detail w-full gap-1 p-3").style(f"--pin-color:{color}"):
            ui.label(f"{item.ref} · {item.category}").classes("font-semibold text-lg").style(f"color:{color}")
            ui.label(f"{item.value} · {item.symbol}" if item.value != item.symbol else item.value) \
                .classes("text-sm font-semibold break-all")
            ui.label(item.note).classes("text-sm")
            x, y = item.position
            ui.label(f"距板框左上角 X {x:.2f} mm / Y {y:.2f} mm").classes("text-xs cy-muted")
            ui.label(f"封装 {item.footprint}").classes("text-xs cy-muted break-all")
            if item.pins:
                rows = "".join("<tr>" + "".join(f"<td>{escape(value or '—')}</td>" for value in row)
                               + "</tr>" for row in item.pins)
                ui.html('<table class="pcb-pin-table w-full text-xs"><thead><tr><th>引脚</th><th>功能</th>'
                        '<th>网络</th><th>同网端点</th></tr></thead><tbody>' + rows + '</tbody></table>',
                        sanitize=False).classes("w-full")

    def update_view(view):
        leader, buttons, detail = view
        for ref, button in buttons.items():
            if ref == selected:
                button.classes(add="pcb-pin-selected")
            else:
                button.classes(remove="pcb-pin-selected")
            button.props(f"aria-pressed={'true' if ref == selected else 'false'}")
        item = by_ref.get(selected)
        if item is not None:
            x, y = item.anchor
            a, b = markers[item.ref]
            color = palette[item.category]
            leader.set_content(f'<svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">'
                               f'<path d="M{x:.3f} {y:.3f} L{a:.3f} {b:.3f}" stroke="{color}" '
                               f'vector-effect="non-scaling-stroke" stroke-width="2"/>'
                               f'<circle cx="{x:.3f}" cy="{y:.3f}" r="0.9" fill="{color}"/></svg>')
        show_detail(detail, item)

    def select(ref):
        nonlocal selected
        selected = ref
        for view in views:
            update_view(view)

    def make_board(detail, on_zoom=None):
        if aspect is None:
            image = ui.image(url).props('fit=contain alt="PCB 实际板图"').classes("w-full")
            if on_zoom is not None:
                image.classes("cursor-zoom-in").on("click", on_zoom)
            return image
        with ui.element("div").classes("pcb-annotated").style(f"--board-aspect:{aspect:.6f};--zoom:1") as stage:
            ui.image(url).props('fit=fill alt="PCB 实际板图"').classes("w-full")
            if on_zoom is not None:
                ui.button(on_click=on_zoom).props('flat aria-label="放大 PCB"').classes("pcb-zoom-trigger cursor-zoom-in")
            leader = ui.html("", sanitize=False).classes("pcb-leader")
            buttons = {}
            for ref, (x, y) in markers.items():
                item = by_ref[ref]
                button = ui.button(ref, on_click=lambda ref=ref: select(ref)).props(
                    f'flat dense no-caps aria-label="查看 {escape(ref, quote=True)} 批注"').classes("pcb-pin")
                button.style(f"left:{x:.3f}%;top:{y:.3f}%;--pin-color:{palette[item.category]}")
                button.tooltip(f"{item.ref} · {item.category} · {item.value}")
                buttons[ref] = button
        view = (leader, buttons, detail)
        views.append(view)
        update_view(view)
        return stage

    zoom = 100

    def change_zoom(delta=None):
        nonlocal zoom
        zoom = 100 if delta is None else min(300, max(100, zoom + delta))
        zoom_text.set_text(f"{zoom}%")
        zoom_out.set_enabled(zoom > 100)
        zoom_in.set_enabled(zoom < 300)
        if aspect is None:
            large_board.style(replace=f"width:{zoom}%")
        else:
            large_board.style(add=f"--zoom:{zoom / 100}")

    def locate(event):
        ref = event.value
        if ref not in by_ref:
            return
        select(ref)
        marker = views[0][1][ref].html_id
        ui.run_javascript(f"""(() => {{
            const marker = document.getElementById('{marker}');
            const viewport = marker?.closest('.pcb-viewport');
            if (!viewport) return;
            const target = marker.getBoundingClientRect();
            const area = viewport.getBoundingClientRect();
            viewport.scrollBy({{
                left: target.left + target.width / 2 - area.left - area.width / 2,
                top: target.top + target.height / 2 - area.top - area.height / 2,
                behavior: 'smooth'
            }});
        }})()""")

    with ui.dialog() as dialog, ui.card().classes("pcb-dialog text-white"):
        with ui.row().classes("w-full items-center gap-2"):
            ui.label("PCB 批注大图").classes("text-lg font-semibold cy-title mr-auto")
            zoom_out = ui.button(icon="remove", on_click=lambda: change_zoom(-25)).props(
                'flat dense aria-label="缩小"')
            zoom_text = ui.label("100%").classes("text-sm")
            zoom_in = ui.button(icon="add", on_click=lambda: change_zoom(25)).props('flat dense aria-label="放大"')
            ui.button("适应窗口", on_click=change_zoom).props("flat dense no-caps")
            ui.button(icon="close", on_click=dialog.close).props('flat dense aria-label="关闭大图"')
            zoom_out.disable()
        with ui.element("div").classes("pcb-dialog-body"):
            with ui.element("div").classes("pcb-viewport"):
                board_container = ui.element("div").classes("w-full h-full")
            with ui.column().classes("pcb-details-scroll gap-2"):
                if by_ref:
                    picker = ui.select({ref: f"{ref} · {item.category} · {item.value}" for ref, item in by_ref.items()},
                                       label="定位器件", on_change=locate)
                    picker.props("dark outlined dense").classes("w-full")
                modal_detail = ui.column().classes("w-full")
            with board_container:
                large_board = make_board(modal_detail)
    with ui.row().classes("w-full items-center justify-between gap-2"):
        if annotations:
            ui.label(f"{len(annotations)} 个器件批注").classes("text-sm cy-muted")
        ui.button("打开大图", icon="zoom_in", on_click=dialog.open).props("outline dense no-caps").classes("cy-neon px-2")
    board_container = ui.element("div").classes("w-full")
    inline_detail = ui.column().classes("w-full")
    with board_container:
        make_board(inline_detail, dialog.open)


@ui.page("/")
def main_page():
    ui.colors(primary="#00e5ff", secondary="#8a6cff", accent="#ff3d81",
              dark="#07111f", positive="#7cffc4", warning="#ffd166", negative="#ff5577")
    state = {"chat_id": None, "version_id": None, "rendered_count": 0,
             "list_signature": None, "pending": False, "rendered_status": None,
             "empty_rendered": False, "pcb_running": set()}
    ui.add_head_html("""
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Barlow+Semi+Condensed:wght@400;500;600;700&family=IBM+Plex+Mono:wght@400;500&display=swap');
    :root{--bg:#050a12;--line:#1d3854;--cyan:#00e5ff;--text:#e8f7ff;--muted:#88a4ba}
    *{scrollbar-color:#21435d #08111c;scrollbar-width:thin}
    body{margin:0;background:#050a12;color:var(--text);font-family:'Barlow Semi Condensed',sans-serif}
    .nicegui-content{padding:0;background:#050a12}.q-table td{white-space:normal}.q-tab-panels,.q-tab-panel{background:transparent!important;color:#a9c7d7}
    .q-table__container,.q-table__middle,.q-table__bottom{max-width:100%;background:transparent!important;color:#a9c7d7}.q-table__container{box-shadow:none}
    .q-table__bottom{border-top:1px solid #1d3854}.q-table__container .q-table tbody td{color:#d9f3ff}.q-table__bottom .q-table__control{color:#88a4ba}
    .cy-download{color:#83eaff!important;font-size:12px;padding:6px 8px;border:1px solid #173b52;border-radius:3px;text-decoration:none}.cy-download:hover{border-color:#00e5ff;background:#00e5ff0d}
    .q-table thead tr{background:#10243a;color:#9fd5e6;text-transform:uppercase;letter-spacing:.08em}.q-table tbody tr{background:#0b1626;color:#d9f3ff}.q-table tbody tr:nth-child(even){background:#101f33}
    .q-field__label{color:#83a9bd!important}.q-checkbox__label{color:#b9d2df}
    .q-expansion-item{border:1px solid #1d3854;border-radius:4px;background:#0b1626}
    .q-expansion-item__content{color:#c6dce8}.q-code{background:#050c14!important;border:1px solid #1d3854}
    .cy-shell{display:grid!important;grid-template-columns:228px minmax(380px,1fr) minmax(390px,470px);grid-template-rows:minmax(0,1fr);height:100vh;min-height:0;gap:0;overflow:hidden;background:radial-gradient(circle at 14% 0%,#00e5ff1c,transparent 34%),radial-gradient(circle at 88% 8%,#8a6cff1e,transparent 30%),linear-gradient(135deg,#050a12,#071321 52%,#09101d)}
    .cy-shell>.q-column{height:100%!important;min-height:0!important;max-height:100%;overflow:hidden}
    .cy-side{width:auto!important;min-width:0;background:linear-gradient(180deg,#071321,#08101c 80%,#050a12);border-right:1px solid #17324c;box-shadow:16px 0 44px #0004}
    .cy-main{min-width:0!important;min-height:0!important;max-height:100%;width:auto!important;background:#050a1278}.cy-work{width:auto!important;min-width:0!important;background:#08111eeb;border-left:1px solid #17324c}
    .cy-top{background:#07111fe8;border-bottom:1px solid #17324c;backdrop-filter:blur(14px)}
    .cy-brand{letter-spacing:.13em;text-shadow:0 0 15px #00e5ff77}.cy-kicker{color:#00e5ff;font-family:'IBM Plex Mono',monospace;font-size:10px;letter-spacing:.2em}.cy-muted{color:#88a4ba}.cy-title{color:#dffaff;letter-spacing:.08em}
    .cy-chat-scroll{min-height:0;overflow:auto;padding:28px clamp(18px,4vw,64px)!important;scroll-behavior:smooth}
    .cy-message{--message-kind:#9a86ff;width:min(100%,820px);border:1px solid #19364e;border-left:5px solid var(--message-kind);border-radius:4px 15px 15px 15px;background:linear-gradient(145deg,#0c1928,#0a1421);box-shadow:inset 4px 0 18px color-mix(in srgb,var(--message-kind) 17%,transparent),0 12px 35px #0003;position:relative}
    .cy-message-user{margin-left:auto;border-color:#126173;border-left-color:var(--message-kind);border-radius:15px 4px 15px 15px;background:linear-gradient(145deg,#10313a,#102330)}
    .cy-message-prompt{--message-kind:#00e5ff}.cy-message-result{--message-kind:#7cff68}.cy-message-clarification{--message-kind:#ffbd4a}.cy-message-error{--message-kind:#ff5577}.cy-message-response{--message-kind:#a78bfa}
    .cy-message-head{color:#80a1b7;font-family:'IBM Plex Mono',monospace;font-size:10px;letter-spacing:.09em}
    .cy-message-agent .cy-message-head{color:var(--message-kind)}.cy-message-user .cy-message-head{color:#72e6c1}
    .cy-message-body{color:#d8e9f3;font-size:15px;line-height:1.68}.cy-message-body p{margin:.3em 0 .8em}.cy-message-body pre{overflow:auto;padding:12px;background:#050c14;border:1px solid #1d3854;border-radius:6px}
    .cy-message-body code{font-family:'IBM Plex Mono',monospace;font-size:.9em}.cy-message-body table{border-collapse:collapse}.cy-message-body td,.cy-message-body th{padding:6px 9px;border:1px solid #28455b}
    .cy-empty{max-width:720px;margin:auto}.cy-empty-mark{width:80px;height:80px;border:1px solid #176078;background:radial-gradient(circle,#00e5ff1b,transparent 68%);box-shadow:0 0 38px #00e5ff22}
    .cy-prompt-chip{border:1px solid #1d455e;border-radius:3px;background:#0a1927;color:#a8d2e2;transition:.18s}.cy-prompt-chip:hover{border-color:#00e5ff;color:#eaffff;transform:translateY(-2px)}
    .cy-composer-wrap{padding:12px clamp(14px,3vw,40px) 6px;background:linear-gradient(0deg,#07111ff5,#07111fe8);border-top:1px solid #17324c}
    .cy-composer{border:1px solid #24516b;border-radius:5px;background:#091827;box-shadow:0 0 0 1px #00e5ff0b,0 12px 38px #0004}.cy-composer:focus-within{border-color:#00bcd4;box-shadow:0 0 0 2px #00e5ff1c,0 0 24px #00e5ff13}
    .cy-composer textarea{color:#e8f7ff!important;line-height:1.55!important}.cy-composer .q-field__control{background:transparent!important}.cy-composer .q-field__native{padding-top:15px!important}
    .cy-send{height:44px;min-width:46px;border:1px solid #00d4e9;background:linear-gradient(135deg,#00a9ba,#006c83);color:white;box-shadow:0 0 20px #00e5ff24}.cy-send:hover{box-shadow:0 0 26px #00e5ff66}
    .cy-nav{color:#a9c7d7;text-align:left;border:1px solid transparent}.cy-nav:hover{color:#fff;border-color:#26516d;background:#00e5ff0f}.cy-nav-active{color:#fff!important;border-color:#00e5ff!important;background:linear-gradient(90deg,#00e5ff20,transparent)!important;box-shadow:inset 3px 0 #00e5ff}
    .cy-neon{border:1px solid #00bcd4!important;color:#dffaff!important;background:#00e5ff12!important}.cy-neon:hover{box-shadow:0 0 18px #00e5ff48}
    .q-tab{color:#7295a9;min-height:38px}.q-tab--active{color:#00e5ff!important}.q-tab__indicator{background:#00e5ff!important;box-shadow:0 0 12px #00e5ff}
    .cy-input textarea,.cy-input input{color:#e8f7ff!important}.cy-input .q-field__control{background:#0a1a2be8}
    .pcb-annotated{position:relative;isolation:isolate;aspect-ratio:var(--board-aspect);background:#101b2b;border:1px solid #23536e;overflow:hidden}
    .pcb-annotated .q-img{height:100%;display:block}
    .pcb-annotated .pcb-zoom-trigger{position:absolute;inset:0;width:100%;border-radius:0}
    .pcb-annotated .q-img,.pcb-zoom-trigger,.pcb-leader{position:absolute;inset:0}
    .pcb-annotated .pcb-leader{pointer-events:none;width:100%;height:100%;z-index:2}
    .pcb-annotated .pcb-leader svg{display:block;width:100%;height:100%}
    .pcb-annotated .pcb-pin{position:absolute;transform:translate(-50%,-50%);z-index:3;min-height:23px;min-width:26px;padding:0 4px;color:var(--pin-color);background:#08121feb;border:1px solid currentColor;border-radius:3px;font:600 10px 'IBM Plex Mono',monospace}
    .pcb-annotated .pcb-pin-selected{z-index:4;background:var(--pin-color);color:#06101b;outline:1px solid var(--pin-color);outline-offset:2px}
    .pcb-detail{border:1px solid #20435d;border-left:3px solid var(--pin-color);background:#0b1a2b;min-width:0}
    .pcb-pin-table th,.pcb-pin-table td{text-align:left;vertical-align:top;padding:6px 8px;border-bottom:1px solid #24425c;overflow-wrap:anywhere}
    .pcb-pin-table th{color:#9bc5d9;font-weight:600;white-space:nowrap}.pcb-pin-table td:nth-child(3){color:#7cecf9}
    .pcb-dialog{width:min(96vw,1500px);max-width:none!important;height:92dvh;padding:12px;display:flex;flex-direction:column;flex-wrap:nowrap;gap:10px;background:#08111e;border:1px solid #255472}
    .pcb-dialog-body{width:100%;display:grid;grid-template-columns:minmax(0,1fr) minmax(300px,36%);gap:12px;flex:1;min-height:0}
    .pcb-viewport{container-type:size;display:block;overflow:auto;min-height:0;background:#050c14;border:1px solid #1d3854}
    .pcb-viewport .pcb-annotated{width:min(calc(100cqw * var(--zoom)),calc(100cqh * var(--board-aspect) * var(--zoom)));margin:auto}
    .pcb-details-scroll{min-height:0;overflow:auto;align-content:start}
    @media(max-width:700px){.pcb-dialog-body{grid-template-columns:1fr;grid-template-rows:minmax(0,1fr) minmax(0,43%)}.pcb-dialog{height:95dvh;width:97vw}}
    @media(max-width:1180px){.cy-shell{grid-template-columns:76px minmax(320px,1fr) minmax(340px,40vw)}.cy-brand,.cy-side .cy-kicker,.cy-side>div:nth-last-child(1),.cy-side .q-btn__content span{display:none}.cy-side{padding:12px 8px!important}.cy-nav{font-size:0!important;justify-content:center}.cy-nav .q-icon{font-size:22px}}
    @media(max-width:850px){.cy-shell{display:flex!important;flex-direction:column;height:100dvh;min-height:0}.cy-shell>.q-column{height:auto!important}.cy-side{display:none!important}.cy-main{flex:1 1 56vh!important;min-height:0!important}.cy-work{flex:0 0 44vh!important;max-height:44vh;border-left:0;border-top:1px solid #17324c}.cy-chat-scroll{padding:16px!important}.cy-top .cy-kicker{display:none}}
    @media(max-width:560px){.cy-work{flex-basis:42vh!important;max-height:42vh;padding:10px!important}.cy-message{width:96%}.cy-message-body{font-size:14px}.cy-empty h2{font-size:25px}.cy-top{padding:10px 12px!important}.cy-composer-wrap{padding:8px 10px 4px}.cy-composer textarea{font-size:14px}}
    </style>
    """)
    with ui.row().classes("cy-shell w-full h-screen no-wrap gap-0"):
        with ui.column().classes("cy-side w-56 xl:w-64 shrink-0 text-white p-4 h-full"):
            with ui.row().classes("items-center gap-2 mb-1"):
                ui.icon("memory", color="cyan").classes("text-2xl")
                ui.label("KICAD // AGENT").classes("text-lg font-bold cy-brand")
            ui.label("NEON CIRCUIT WORKBENCH").classes("cy-kicker mb-4")
            ui.button("＋ 新建会话", on_click=lambda: new_chat()).props(
                "outline color=white icon=add").classes("w-full cy-neon")
            ui.label("功能导航").classes("cy-kicker mt-5 mb-1")
            nav_buttons = {}
            for key, label, icon in (("chat", "设计对话", "chat"), ("bom", "BOM 器件", "inventory_2"),
                                     ("nets", "引脚连接", "account_tree"), ("checks", "校验与审查", "verified"),
                                     ("preview", "原理图预览", "schema"), ("pcb", "PCB / DRC", "developer_board"),
                                     ("explain", "解释与设计要点", "tips_and_updates")):
                nav_buttons[key] = ui.button(label, icon=icon).props("flat no-caps").classes("cy-nav w-full")
            ui.label("会话列表").classes("cy-kicker mt-5 mb-1")
            chat_list = ui.column().classes("w-full gap-1 overflow-auto")
            with ui.column().classes("mt-auto gap-2 pt-4"):
                ui.label("SYSTEM ONLINE").classes("cy-kicker")
                ui.label("模型密钥读取自本机 .env").classes("text-xs cy-muted")
                ui.label("KiCad ERC · 网表 · DRC").classes("text-xs cy-muted")
        with ui.column().classes("cy-main min-w-0 flex-1 h-full gap-0"):
            with ui.row().classes("cy-top w-full items-center justify-between px-5 py-3"):
                with ui.row().classes("items-center gap-3"):
                    ui.label("设计控制台").classes("text-xl font-semibold cy-title")
                    ui.label("LIVE DESIGN SESSION").classes("cy-kicker")
                with ui.row().classes("items-center gap-2"):
                    ui.badge("LOCAL", color="positive")
                    header = ui.label("新建会话").classes("text-sm cy-muted")
                    status = ui.badge("准备就绪", color="grey")
            messages = ui.column().classes("cy-chat-scroll w-full flex-1 gap-5")
            with ui.column().classes("cy-composer-wrap w-full gap-1"):
                with ui.row().classes("w-full items-end no-wrap gap-2"):
                    composer = ui.textarea(placeholder="输入电路需求、修改指令或检查问题…") \
                        .props("borderless autogrow rows=2 maxlength=16000").classes("cy-composer flex-1")
                    send_button = ui.button(icon="arrow_upward").props(
                        "aria-label=发送 round unelevated color=primary").classes("cy-send")
                with ui.row().classes("w-full items-center justify-between gap-2"):
                    team_mode = ui.checkbox("多 Agent 协作生成").classes("text-xs cy-muted")
                    with ui.row().classes("items-center justify-end gap-2"):
                        revise_button = ui.button("修改当前版本", icon="edit").props(
                            "outline dense no-caps").classes("cy-neon px-2")
                        revise_button.tooltip("按输入框里的要求修改选中的版本，校验通过后保存为新版本。")
                        revise_button.set_visibility(False)
                        direct_button = ui.button("直接生成原理图", icon="schema").props(
                            "outline dense no-caps").classes("cy-neon px-2")
                        direct_button.tooltip("将输入框中的完整需求用于新设计。")
                ui.label("CTRL+ENTER 发送 · ENTER 换行").classes("text-[10px] cy-muted px-1")
        with ui.column().classes("cy-work w-[25rem] xl:w-[31rem] shrink-0 h-full p-4 overflow-auto"):
            with ui.row().classes("items-center justify-between"):
                ui.label("设计工作区").classes("text-lg font-semibold cy-title")
                ui.label("ARTIFACTS").classes("cy-kicker")
            version_label = ui.label("还没有设计版本").classes("text-sm cy-muted")
            version_select = ui.select([], label="历史版本").props("dark outlined").classes("w-full cy-input mt-2")
            artifact_actions = ui.row().classes("w-full flex-wrap gap-1")
            with ui.tabs().classes("w-full") as result_tabs:
                bom_tab = ui.tab("BOM")
                nets_tab = ui.tab("连接")
                checks_tab = ui.tab("检查")
                preview_tab = ui.tab("原理图")
                pcb_tab = ui.tab("PCB")
                explain_tab = ui.tab("解释")
            with ui.tab_panels(result_tabs, value=bom_tab).classes("cy-panels w-full flex-1"):
                with ui.tab_panel(bom_tab).classes("p-0"):
                    component_table = ui.table(columns=[{"name": "ref", "label": "位号", "field": "ref"},
                                                        {"name": "symbol", "label": "器件", "field": "symbol"},
                                                        {"name": "value", "label": "参数", "field": "value"}],
                                               rows=[], row_key="ref").classes("w-full")
                with ui.tab_panel(nets_tab).classes("p-0"):
                    nets_table = ui.table(columns=[{"name": "name", "label": "网络", "field": "name"},
                                                  {"name": "nodes", "label": "引脚", "field": "nodes"}],
                                         rows=[], row_key="name").classes("w-full")
                with ui.tab_panel(checks_tab).classes("p-0"):
                    checks_label = ui.label("检查结果将在此显示。").classes("text-sm whitespace-pre-wrap")
                    check_details = ui.column().classes("w-full")
                with ui.tab_panel(preview_tab).classes("p-0"):
                    preview = ui.html("", sanitize=False).classes("w-full")
                with ui.tab_panel(pcb_tab).classes("p-0"):
                    pcb_panel = ui.column().classes("w-full")
                with ui.tab_panel(explain_tab).classes("p-0"):
                    explain_panel = ui.column().classes("w-full gap-3")

    for key, tab in (("bom", bom_tab), ("nets", nets_tab), ("checks", checks_tab),
                     ("preview", preview_tab), ("pcb", pcb_tab), ("explain", explain_tab)):
        nav_buttons[key].on_click(lambda tab=tab, key=key: select_navigation(key, tab))
    nav_buttons["chat"].on_click(lambda: ui.run_javascript(
        f"document.getElementById('{messages.html_id}')?.scrollTo({{top:0, behavior:'smooth'}})"))

    def select_navigation(key, tab):
        result_tabs.value = tab
        for nav_key, button in nav_buttons.items():
            button.classes(remove="cy-nav-active")
            if nav_key == key:
                button.classes(add="cy-nav-active")

    def render_chats():
        items = store.list()
        signature = (state["chat_id"], tuple((c["id"], c["title"], c["status"]) for c in items))
        if state["list_signature"] == signature:
            return
        state["list_signature"] = signature
        chat_list.clear()
        for item in items:
            title = item["title"][:34]
            with chat_list:
                button = ui.button(title, on_click=lambda cid=item["id"]: select_chat(cid)) \
                    .props("flat align=left color=white no-caps")
                if item["status"] == "running":
                    button.props("icon=sync")
                button.classes("w-full")
                if item["id"] == state["chat_id"]:
                    button.classes(add="cy-nav-active")

    def render_chat(chat: dict):
        previous_status = state["rendered_status"]
        state["chat_id"] = chat["id"]
        header.set_text(chat["title"])
        status.set_text(chat["stage"] if chat["status"] in {"running", "interrupted", "failed"} else "准备就绪")
        status.props(f"color={'orange' if chat['status'] == 'running' else 'red' if chat['status'] in {'failed','interrupted'} else 'grey'}")
        enabled = chat["status"] != "running" and not state["pending"]
        composer.set_enabled(enabled)
        send_button.set_enabled(enabled)
        direct_button.set_enabled(enabled)
        revise_button.set_visibility(store.current(chat) is not None)
        revise_button.set_enabled(enabled)
        team_mode.set_enabled(enabled)
        count = min(state["rendered_count"], len(chat["messages"]))
        if chat["messages"] and state["empty_rendered"]:
            messages.clear()
            state["empty_rendered"] = False
            state["rendered_count"] = 0
            count = 0
        if not chat["messages"] and not state["empty_rendered"]:
            with messages:
                with ui.column().classes("cy-empty w-full flex-1 justify-center items-center text-center gap-4"):
                    ui.html('<div class="cy-empty-mark flex items-center justify-center"><span style="font:32px IBM Plex Mono;color:#00e5ff">⌘</span></div>',
                            sanitize=False)
                    ui.label("从一张空白原理图开始").classes("text-3xl font-semibold cy-title")
                    ui.label("描述电路用途、供电和接口。Agent 会逐步生成 BOM、引脚连接，并运行 KiCad 检查。") \
                        .classes("text-sm cy-muted max-w-xl")
                    with ui.row().classes("justify-center flex-wrap gap-2 mt-2"):
                        for prompt in ("5V LED 指示灯", "RC 低通滤波器", "Arduino 最小系统"):
                            ui.button(prompt, on_click=lambda prompt=prompt: set_prompt(prompt)) \
                                .props("flat no-caps").classes("cy-prompt-chip")
            state["empty_rendered"] = True
        with messages:
            for msg in chat["messages"][count:]:
                user_message = msg["role"] == "user"
                kind = msg.get("kind")
                if kind not in {"prompt", "result", "clarification", "error", "response"}:
                    content = msg.get("content", "")
                    if user_message:
                        kind = "prompt"
                    elif content.startswith(("本轮未完成：", "本轮失败：")):
                        kind = "error"
                    elif is_clarification_reply(content):
                        kind = "clarification"
                    elif "生成完成，已保存为版本" in content or "修改完成，已保存为版本" in content or "当前版本检查完成" in content:
                        kind = "result"
                    else:
                        kind = "response"
                kind_labels = {"prompt": "YOU // PROMPT", "result": "AGENT // RESULT",
                               "clarification": "AGENT // CLARIFICATION", "error": "AGENT // ERROR",
                               "response": "AGENT // RESPONSE"}
                role_class = "cy-message-user" if user_message else "cy-message-agent"
                with ui.column().classes(f"cy-message cy-message-{kind} {role_class} p-4 gap-2"):
                    with ui.row().classes("items-center justify-between"):
                        ui.label(kind_labels[kind]).classes("cy-message-head")
                        ui.label(msg.get("time", "")[11:16] if msg.get("time") else "").classes("cy-message-head")
                    ui.markdown(msg["content"]).classes("cy-message-body max-w-none")
        state["rendered_count"] = len(chat["messages"])
        state["rendered_status"] = chat["status"]
        if count != state["rendered_count"]:
            ui.run_javascript(f"requestAnimationFrame(() => {{ const e = document.getElementById('{messages.html_id}'); "
                              "if (e) e.scrollTop = e.scrollHeight; });")
        versions = chat["versions"]
        version_select.options = {v["id"]: f"版本 {v['number']} · {v['instruction'][:34]}"
                                 for v in versions}
        version_select.update()
        current = store.current(chat)
        state["version_id"] = current["id"] if current else None
        version_select.value = state["version_id"]
        version_select.update()
        show_version(current, chat["id"])
        if chat["status"] == "failed" and chat["turns"]:
            show_failure(chat["turns"][-1])
            if previous_status != "failed":
                result_tabs.value = checks_tab
        render_chats()

    def set_prompt(prompt: str):
        composer.value = f"请帮我设计一个{prompt}，先确认必要的电气参数。"
        composer.run_method("focus")

    def show_failure(turn: dict):
        result = turn.get("result") or {}
        failure = result.get("failure") or {}
        if not failure and result.get("run"):
            # 老会话也能显示完整失败过程，保留原始 session/run 文件不改写。
            run_path = Path(result["run"]).resolve()
            if run_path.is_relative_to((ROOT / "out/runs").resolve()):
                try:
                    report = json.loads((run_path / "run.json").read_text(encoding="utf-8"))
                    failure = {"issues": [{"attempt": item["attempt"], "issues": [item["error"]]}
                                          for item in report.get("attempts", []) if item.get("error")]}
                except (OSError, ValueError):
                    pass
        checks_label.set_text("最新任务未通过，未生成新的可用设计。\n" + (turn.get("error") or "详见下方记录"))
        with check_details:
            with ui.expansion("本轮失败与重试详情", icon="error_outline", value=True).classes("w-full"):
                for entry in failure.get("issues", []):
                    ui.label(f"第 {entry['attempt']} 次尝试").classes("font-medium")
                    for issue in entry["issues"]:
                        ui.label(issue).classes("text-xs whitespace-pre-wrap break-all")
                log = Path(turn.get("directory", "")) / "process.log"
                try:
                    safe_log = store.artifact(log)
                    ui.button("打开本轮记录目录", icon="folder_open", on_click=lambda p=str(safe_log): open_folder(p)).props("outline")
                    with ui.expansion("工具进程日志").classes("w-full"):
                        ui.code(safe_log.read_text(encoding="utf-8", errors="replace")[-16000:]).classes("w-full")
                except (OSError, ValueError):
                    pass

    def show_version(version: dict | None, chat_id: str):
        artifact_actions.clear()
        check_details.clear()
        preview.set_content("")
        pcb_panel.clear()
        explain_panel.clear()
        if not version:
            version_label.set_text("还没有设计版本")
            component_table.rows = []
            nets_table.rows = []
            checks_label.set_text("自由描述需求、补充条件，或向 Agent 询问设计方案。")
            component_table.update()
            nets_table.update()
            return
        version_label.set_text(f"版本 {version['number']} · {version['instruction'][:100]}")
        try:
            design = json.loads(store.artifact(version["design"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            checks_label.set_text("该版本设计文件无法读取。")
            return
        component_table.rows = [{"ref": x["ref"], "symbol": x["symbol"], "value": x["value"]}
                                for x in design.get("bom", [])]
        nets_table.rows = [{"name": x["name"], "nodes": ", ".join(x["nodes"])}
                           for x in design.get("nets", [])]
        component_table.update()
        nets_table.update()
        checks_label.set_text(f"BOM {len(design.get('bom', []))} 个器件 · {len(design.get('nets', []))} 个网络\n"
                              f"ERC {version.get('erc_errors', '?')} 错误 / {version.get('erc_warnings', '?')} 警告\n"
                              f"网表连通性已通过；这不代表仿真或硬件实测通过。")
        with check_details:
            with ui.expansion("ERC 警告与详细记录", icon="fact_check").classes("w-full"):
                try:
                    report = json.loads(store.artifact(version["report"]).read_text(encoding="utf-8"))
                    entries = [v for sheet in report["sheets"] for v in sheet["violations"]]
                    if not entries:
                        ui.label("ERC 未发现违规。")
                    for item in entries:
                        ui.label(f"{item['severity']} · {item.get('description', item.get('type', ''))}") \
                            .classes("text-xs whitespace-pre-wrap")
                except (ValueError, KeyError, OSError):
                    ui.label("详细 ERC 记录无法读取。")
        base = f"/artifact/{chat_id}/{version['id']}"
        if version.get("team_report"):
            with check_details, ui.expansion("多 Agent 审查", icon="fact_check").classes("w-full"):
                try:
                    team_report = json.loads(store.artifact(version["team_report"]).read_text(encoding="utf-8"))
                    reviews = team_report["reviews"]
                    ui.label("首审通过" if len(reviews) == 1 else "修订后复审通过")
                    for review in reviews:
                        ui.label(f"第 {review['round']} 轮").classes("font-medium text-xs")
                        for finding in review["findings"]:
                            label = {"met": "满足", "unmet": "未满足", "uncertain": "待核实"}[finding["status"]]
                            ui.label(f"{finding['id']} · {label} · {finding['evidence']}").classes(
                                "text-xs whitespace-pre-wrap")
                        for issue in review["blocking_issues"]:
                            ui.label(issue).classes("text-xs whitespace-pre-wrap")
                        for advisory in review.get("advisories", []):
                            ui.label(f"审查建议 · {advisory}").classes("text-xs whitespace-pre-wrap")
                    ui.link("下载审查记录", f"{base}/team-review").classes("text-sm")
                except (ValueError, KeyError, OSError):
                    ui.label("审查记录无法读取。")
        with artifact_actions:
            ui.button("打开原理图", icon="open_in_new", on_click=lambda p=version["schematic"]: open_local(p)) \
                .props("outline")
            ui.button("打开输出目录", icon="folder_open", on_click=lambda p=version["schematic"]: open_folder(p)) \
                .props("outline")
            for kind, text in (("design", "JSON"), ("netlist", "网表"), ("erc", "ERC"), ("schematic", "原理图")):
                ui.link(text, f"{base}/{kind}").classes("cy-download")
        previews = version.get("previews", [])
        if previews:
            preview.set_content(f'<iframe title="KiCad 原理图预览" src="{base}/preview" '
                                'sandbox="" class="w-full h-[38rem] border rounded bg-white"></iframe>')
        show_pcb(version, design, base)
        show_explanation(version, design, base)

    def show_explanation(version: dict, design: dict, base: str):
        explain_panel.clear()
        with explain_panel:
            ui.label("PCB 批注").classes("text-xl font-semibold cy-title")
            try:
                output = store.artifact(version["schematic"]).parent / "pcb"
                board = store.artifact(output / PCB_ARTIFACTS["pcb"][0])
                preview_path = store.artifact(output / PCB_ARTIFACTS["pcb-preview"][0])
            except (KeyError, OSError, ValueError):
                ui.label("生成当前版本的 PCB 后，即可在实际板图上查看批注。").classes("text-sm cy-muted")
                ui.button("前往 PCB", icon="developer_board",
                          on_click=lambda: select_navigation("pcb", pcb_tab)).props("outline")
                return
            try:
                aspect, annotations = load_annotations(board, preview_path, store.artifact(version["netlist"]), design)
            except (KeyError, OSError, TypeError, ValueError):
                ui.label("当前仍可查看板图，批注坐标或网络数据无法读取。").classes("text-sm cy-muted")
                annotations, aspect = [], None
            render_annotated_pcb(f"{base}/pcb-preview", aspect, annotations)

    def show_pcb(version, design, base):
        pcb_panel.clear()
        try:
            schematic = store.artifact(version["schematic"])
        except (KeyError, OSError, ValueError):
            with pcb_panel:
                ui.label("该版本的原理图文件无法读取。")
            return
        output = schematic.parent / "pcb"
        version_id = version["id"]
        with pcb_panel:
            if output.is_dir():
                try:
                    result = json.loads(store.artifact(output / "result.json").read_text(encoding="utf-8"))
                    board = store.artifact(output / PCB_ARTIFACTS["pcb"][0])
                except (OSError, ValueError):
                    ui.label("该版本的 PCB 文件无法读取。")
                    return
                ui.label(f"DRC {result['errors']} 错误 / {result['warnings']} 警告 · "
                         f"{result['unconnected']} 未布通 · {result['schematic_parity']} 一致性问题")
                with ui.row().classes("items-center"):
                    ui.button("打开 PCB", icon="open_in_new", on_click=lambda: open_local(board)).props("outline")
                    ui.link("下载 PCB", f"{base}/pcb")
                ui.link("下载 DRC", f"{base}/drc")
                ui.link("PCB 工程包", f"{base}/pcb-project")
                ui.image(f"{base}/pcb-preview").classes("w-full").props("alt='KiCad PCB 预览'")
            elif (failure_report := latest_drc_failure(output)) is not None:
                try:
                    failure_summary = check_pcb_report(json.loads(
                        failure_report.read_text(encoding="utf-8")))
                    report = json.loads(failure_report.read_text(encoding="utf-8"))
                    drill_items = [item.get("description", "") for violation in report["violations"]
                                   if violation.get("type") == "drill_out_of_range"
                                   for item in violation.get("items", [])]
                    refs = sorted({item.split(" 的", 1)[0] for item in drill_items if " 的" in item})
                    is_pad_drill = bool(drill_items) and len(drill_items) == failure_summary["errors"]
                    detail = (f"{failure_summary['errors']} 个器件镀通孔小于默认 0.30 mm 限制"
                              + (f"（{', '.join(refs)}）" if refs else "")
                              if is_pad_drill else
                              f"DRC 有 {failure_summary['errors']} 个错误、"
                              f"{failure_summary['unconnected']} 个未布通项、"
                              f"{failure_summary['schematic_parity']} 个原理图一致性问题")
                    ui.label(f"PCB 检查未通过：{detail}。诊断目录已保留。").classes(
                        "text-sm whitespace-pre-wrap text-negative")
                    ui.link("下载 DRC 诊断", f"{base}/pcb-failure-drc")
                    ui.button("重试生成 PCB", icon="refresh", on_click=lambda: generate_pcb(
                        version, design, base, schematic, output)).props("outline")
                except (OSError, ValueError, KeyError, TypeError):
                    ui.label("PCB 检查未通过，DRC 诊断已保留，可下载后查看详情。").classes(
                        "text-sm text-negative")
                    ui.link("下载 DRC 诊断", f"{base}/pcb-failure-drc")
            elif version_id in state["pcb_running"]:
                with ui.row().classes("items-center"):
                    ui.spinner(size="sm")
                    ui.label("正在布线并运行 KiCad DRC")
            else:
                ui.button("生成 PCB", icon="developer_board", on_click=lambda: generate_pcb(
                    version, design, base, schematic, output)).props("outline")

    async def generate_pcb(version, design, base, schematic, output):
        version_id = version["id"]
        if version_id in state["pcb_running"]:
            return
        state["pcb_running"].add(version_id)
        show_pcb(version, design, base)
        try:
            await run.io_bound(build_pcb, schematic, None, output)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            ui.notify("PCB 未通过 DRC，详细错误已整理到 PCB 页，可下载检查报告。",
                      type="negative", multi_line=True, timeout=8000)
        finally:
            state["pcb_running"].discard(version_id)
            if state["version_id"] == version_id:
                show_pcb(version, design, base)
                show_explanation(version, design, base)

    def new_chat():
        if state["pending"]:
            ui.notify("本轮完成后再新建会话。", type="info")
            return
        select_chat(store.create()["id"])

    def select_chat(chat_id: str):
        if state["pending"] and state["chat_id"] != chat_id:
            ui.notify("本轮完成后再切换会话。", type="info")
            return
        if state["chat_id"] != chat_id:
            messages.clear()
            state["rendered_count"] = 0
            state["empty_rendered"] = False
        try:
            render_chat(store.load(chat_id))
        except Exception as exc:
            ui.notify(str(exc), type="negative")

    def select_version(event):
        if not state["chat_id"] or not event.value or event.value == state["version_id"]:
            return
        try:
            chat = agent.select_version(state["chat_id"], event.value)
            state["version_id"] = event.value
            show_version(store.current(chat), chat["id"])
            ui.notify("当前版本已切换；后续修改会以此版本为基础。")
        except Exception as exc:
            ui.notify(str(exc), type="warning")

    def open_local(path: str):
        path = str(store.artifact(path))
        try:
            if os.name == "nt":
                os.startfile(path)
            else:
                subprocess.Popen(["xdg-open", path])
        except (OSError, AttributeError) as exc:
            ui.notify(f"打开文件失败：{exc}", type="negative")

    def open_folder(path: str):
        resolved = store.artifact(path)
        folder = resolved.parent
        try:
            if os.name == "nt":
                os.startfile(str(folder))
            else:
                subprocess.Popen(["xdg-open", str(folder)])
        except (OSError, AttributeError) as exc:
            ui.notify(f"打开目录失败：{exc}", type="negative")

    version_select.on_value_change(select_version)

    async def send(*, direct_design=False, direct_revise=False):
        if state["pending"]:
            return
        message = (composer.value or "").strip()
        if not message:
            ui.notify("先写下你的电路需求或问题。", type="warning")
            return
        if not state["chat_id"]:
            chat = store.create()
            state["rendered_count"] = 0
            state["empty_rendered"] = False
            state["chat_id"] = chat["id"]
            messages.clear()
        composer.value = ""
        state["pending"] = True
        submitted_chat = state["chat_id"]
        composer.set_enabled(False)
        send_button.set_enabled(False)
        direct_button.set_enabled(False)
        revise_button.set_enabled(False)
        team_mode.set_enabled(False)
        try:
            chat = await run.io_bound(agent.send, submitted_chat, message, bool(team_mode.value),
                                      direct_design=direct_design, direct_revise=direct_revise)
            if state["chat_id"] == submitted_chat:
                turn = chat["turns"][-1]
                if turn.get("error_kind") == "route_output" or (direct_revise and turn["status"] == "failed"):
                    composer.value = message
                render_chat(chat)
        except Exception as exc:
            ui.notify(f"任务意外中断：{exc}", type="negative")
        finally:
            state["pending"] = False
            try:
                chat = store.load(state["chat_id"])
                render_chat(chat)
            except RuntimeError:
                pass

    send_button.on_click(send)

    async def send_direct_design():
        await send(direct_design=True)

    direct_button.on_click(send_direct_design)

    async def send_direct_revision():
        await send(direct_revise=True)

    revise_button.on_click(send_direct_revision)

    async def on_key(event):
        if event.args.get("key") == "Enter" and (event.args.get("ctrlKey") or event.args.get("metaKey")):
            await send()
    composer.on("keydown", on_key, args=["key", "ctrlKey", "metaKey"])

    def refresh():
        if not state["chat_id"]:
            render_chats()
            return
        try:
            chat = store.load(state["chat_id"])
            if chat["status"] == "running":
                status.set_text(chat["stage"])
            if (len(chat["messages"]) != state["rendered_count"]
                    or chat["status"] != state["rendered_status"]
                    or chat["current_version"] != state["version_id"]):
                render_chat(chat)
            render_chats()
        except (OSError, ValueError):
            pass

    existing = store.list()
    if existing:
        select_chat(existing[0]["id"])
    else:
        chat = store.create()
        render_chat(chat)
        render_chats()
    ui.timer(0.6, refresh)


if __name__ in {"__main__", "__mp_main__"}:
    store.recover()
    ui.run(title="KiCad Agent 工作台", host="127.0.0.1", port=8080,
           reload=False, show=True, storage_secret=os.urandom(32).hex(), language="zh-CN")
