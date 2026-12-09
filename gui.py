"""NiceGUI 自然语言电路设计工作台。页面只展示会话与结果，不包含电路规则。"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse
from nicegui import app, run, ui

from chat_store import ROOT, ChatStore
from conversation import ConversationAgent
from pcb_pipeline import ARTIFACTS as PCB_ARTIFACTS, build as build_pcb

store = ChatStore()
agent = ConversationAgent(store)


@app.get("/workbench-health")
def health():
    return {"application": "kicad-agent-workbench", "status": "ready"}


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
        elif kind in PCB_ARTIFACTS:
            filename, media = PCB_ARTIFACTS[kind]
            schematic = store.artifact(version["schematic"])
            path = store.artifact(schematic.parent / "pcb" / filename)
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


@ui.page("/")
def main_page():
    ui.colors(primary="#2563eb", secondary="#475569", accent="#14b8a6")
    state = {"chat_id": None, "version_id": None, "rendered_count": 0,
             "list_signature": None, "pending": False, "rendered_status": None, "pcb_running": set()}
    ui.add_css(".nicegui-content { padding: 0; } .q-table td { white-space: normal; } "
               ".q-message-text { overflow-wrap: anywhere; } "
               ".q-table__container { max-width: 100%; }")
    with ui.row().classes("w-full h-screen no-wrap gap-0 bg-slate-50"):
        with ui.column().classes("w-52 xl:w-64 shrink-0 bg-slate-900 text-white p-4 h-full"):
            ui.label("KICAD AGENT").classes("text-h5 font-bold")
            ui.label("自然语言电路设计工作台").classes("text-sm text-slate-400 mb-3")
            ui.button("＋ 新建会话", on_click=lambda: new_chat()).props(
                "outline color=white icon=add").classes("w-full")
            chat_list = ui.column().classes("w-full gap-1 mt-4 overflow-auto")
            ui.separator().classes("bg-slate-700 mt-auto")
            ui.label("模型密钥读取自本机 .env，不会显示在界面。").classes("text-xs text-slate-400")
        with ui.column().classes("min-w-0 flex-1 h-full gap-0"):
            with ui.row().classes("w-full items-center px-5 py-3 bg-white border-b"):
                header = ui.label("新建会话").classes("text-subtitle1 font-medium")
                status = ui.badge("准备就绪", color="grey")
            messages = ui.column().classes("w-full flex-1 overflow-auto p-5 gap-4")
            with ui.row().classes("w-full p-4 bg-white border-t items-end no-wrap"):
                composer = ui.textarea(placeholder="描述你想设计的电路，也可以继续补充条件或修改现有设计…") \
                    .props("outlined autogrow rows=2 maxlength=16000").classes("flex-1")
                send_button = ui.button("发送", icon="send").props("color=primary")
            ui.label("Enter 换行 · Ctrl+Enter 发送").classes("text-xs text-slate-400 px-4 pb-2 bg-white w-full")
        with ui.column().classes("w-[23rem] xl:w-[28rem] shrink-0 h-full bg-white border-l p-4 overflow-auto"):
            ui.label("设计工作区").classes("text-h6")
            version_label = ui.label("还没有设计版本").classes("text-sm text-slate-500")
            version_select = ui.select([], label="历史版本").classes("w-full")
            artifact_actions = ui.row().classes("w-full flex-wrap")
            with ui.tabs().classes("w-full") as result_tabs:
                bom_tab = ui.tab("BOM")
                nets_tab = ui.tab("连接")
                checks_tab = ui.tab("检查")
                preview_tab = ui.tab("原理图")
                pcb_tab = ui.tab("PCB")
            with ui.tab_panels(result_tabs, value=bom_tab).classes("w-full"):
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

    def render_chats():
        items = store.list()
        signature = [(c["id"], c["title"], c["status"]) for c in items]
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

    def render_chat(chat: dict):
        previous_status = state["rendered_status"]
        state["chat_id"] = chat["id"]
        header.set_text(chat["title"])
        status.set_text(chat["stage"] if chat["status"] in {"running", "interrupted", "failed"} else "准备就绪")
        status.props(f"color={'orange' if chat['status'] == 'running' else 'red' if chat['status'] in {'failed','interrupted'} else 'grey'}")
        enabled = chat["status"] != "running" and not state["pending"]
        composer.set_enabled(enabled)
        send_button.set_enabled(enabled)
        count = min(state["rendered_count"], len(chat["messages"]))
        with messages:
            for msg in chat["messages"][count:]:
                with ui.chat_message(name="你" if msg["role"] == "user" else "Agent",
                                     sent=msg["role"] == "user"):
                    ui.markdown(msg["content"]).classes("max-w-none")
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
        with artifact_actions:
            ui.button("打开原理图", icon="open_in_new", on_click=lambda p=version["schematic"]: open_local(p)) \
                .props("outline")
            ui.button("打开输出目录", icon="folder_open", on_click=lambda p=version["schematic"]: open_folder(p)) \
                .props("outline")
            for kind, text in (("design", "下载 JSON"), ("netlist", "下载网表"), ("erc", "下载 ERC")):
                ui.link(text, f"{base}/{kind}").classes("text-sm self-center")
        previews = version.get("previews", [])
        if previews:
            preview.set_content(f'<iframe title="KiCad 原理图预览" src="{base}/preview" '
                                'sandbox="" class="w-full h-[38rem] border rounded bg-white"></iframe>')
        show_pcb(version, design, base)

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
                ui.image(f"{base}/pcb-preview").classes("w-full").props("alt='KiCad PCB 预览'")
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
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            ui.notify(str(exc), type="negative", multi_line=True, timeout=12000)
        finally:
            state["pcb_running"].discard(version_id)
            if state["version_id"] == version_id:
                show_pcb(version, design, base)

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

    async def send():
        if state["pending"]:
            return
        message = (composer.value or "").strip()
        if not message:
            ui.notify("先写下你的电路需求或问题。", type="warning")
            return
        if not state["chat_id"]:
            chat = store.create()
            state["rendered_count"] = 0
            state["chat_id"] = chat["id"]
            messages.clear()
        composer.value = ""
        state["pending"] = True
        submitted_chat = state["chat_id"]
        composer.set_enabled(False)
        send_button.set_enabled(False)
        try:
            chat = await run.io_bound(agent.send, submitted_chat, message)
            if state["chat_id"] == submitted_chat:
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
        with messages:
            ui.label("从一个电路想法开始").classes("text-h5 text-slate-700 mt-12")
            ui.label("描述用途、供电、器件或接口要求。Agent 会结合对话澄清条件、设计电路并执行检查。") \
                .classes("text-slate-500")
        render_chats()
    ui.timer(0.6, refresh)


if __name__ in {"__main__", "__mp_main__"}:
    store.recover()
    ui.run(title="KiCad Agent 工作台", host="127.0.0.1", port=8080,
           reload=False, show=True, storage_secret=os.urandom(32).hex(), language="zh-CN")
