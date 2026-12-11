# kicad-agent — AI Agent 电路板设计

> 自然语言 → BOM → 引脚级连接 → 真实 KiCad 原理图
>
> **截至 2026-12-10**：通用原理图生成、多 Agent 需求分析/设计/审查、交互修改、PCB 实验管线及 DRC 已实现。真实在线多 Agent 生成和 PCB 结果有分项记录。

---

## 1. 这是什么

课程大作业的第一段流水线：把一句自然语言需求，变成 KiCad 能打开的原理图。

本仓库把作业基础任务的**五步闭环**都实现了：

```
自然语言 ──(02 提示词)──> BOM ──(03 提示词 + 真实引脚表)──> 连接关系 JSON
                                                              │
                                                     (04) validate + 生成原理图
                                                              │
                                                     (05) 追问 → 改 JSON → 重生成
```

每一步都有程序化校验挡着，一共六道关卡（见 [5.1 校验分层](#51-校验分层v3)）：
结构校验（引脚存在性 / 短路 / 漏接）、引脚语义规则（地脚归属 / 电源极性）、
模型自述断言、KiCad ERC、网表连通性分区比对。模型输出不合规就把具体证据回灌重试。

---

## 1.1 课程交付材料

| 序号 | 材料 | 位置与状态 |
| --- | --- | --- |
| 01 | 代码仓库（含 README） | 本仓库含源码、环境要求、安装步骤和运行命令 |
| 02 | 设计报告 | [`docs/设计报告.md`](docs/设计报告.md)，仓库内的 Markdown 版，提交用 PDF 为 `设计报告.pdf` |
| 03 | 演示视频 | 提交用视频为 `KiCad演示视频.mp4`，随课程材料单独提交。仓库内提供[录制脚本](docs/演示视频脚本.md) |
| 04 | 答辩 PPT | [`AI_Agent电路板设计_答辩PPT_最终版.pptx`](AI_Agent电路板设计_答辩PPT_最终版.pptx)，8 页最终版；讲稿见 [`docs/答辩讲稿.md`](docs/答辩讲稿.md) |

过程材料：`docs/开发日志.md`（W1/W2/W3 全过程）、`docs/交接文档.md`（接手手册）、
[`docs/项目现状与材料索引.md`](docs/项目现状与材料索引.md)（材料状态与仓库同步范围）、
[`docs/后续计划.md`](docs/后续计划.md)（接手步骤与验收条件）、`samples/`（成功与失败案例存档）。

开源复用记录见 [`docs/GitHub开源复用调研.md`](docs/GitHub开源复用调研.md)：已改造 Circuitron
的修正历史结构（`correction_context.py`），保留 MIT 许可；其他候选尚未集成。

### 历史任务与本轮复现

```powershell
.venv\Scripts\python.exe agent.py design "设计 ATmega328P-P 最小系统：外部稳压5V、16MHz晶振和负载电容、复位上拉与按键、VCC/AVCC及AREF去耦、Connector:AVR-ISP-6接口、四针UART接口。不需要USB转串口、稳压器或LED。" --provider openai --profile atmega328p_minimal
# 将下面路径替换为上一条输出的本次运行路径
.venv\Scripts\python.exe agent.py revise out/runs/<运行编号>/design.json "将复位上拉电阻R1从10k改为4.7k，其他内容不变" --provider openai
```

每次 design/revise 默认输出到独立的 `out/runs/<运行编号>/`，包含 `run.json`、
每轮 `request.json` / `response.txt` / `result.json`、最终设计、原理图、网表和完整 ERC 报告。
`--save` / `--sch` 可另指定输出路径。默认 ERC 无法执行时中止；只有显式 `--no-erc` 才跳过。
模型使用 `pin_nets`（引脚 → 网络）输出，保存的设计仍为兼容旧文件的 `nets` 结构。

`atmega328p_minimal` 是明确范围的参考契约，独立检查 ISP、时钟、复位、去耦和 UART；
不会自动应用于其他拓扑。它不是仿真或硬件实测的替代品。

2026-12-08 材料整理时已复核本机环境、6 个测试脚本和 fixture 设计/修正流程。
后续编码阶段新增 16 个回归用例并完成 Arduino 真实生成与改值验收，详见报告第 4.5 节；
fixture 结果只验证程序链路，少量真实运行也不能推断复杂电路生成成功率。
ERC 检查原理图。PCB 样板另行运行 KiCad DRC、未布通检查和原理图一致性检查，进阶挑战的验收口径仍需课程方确认。

---

## 2. 环境要求

| 依赖 | 版本 | 说明 |
| --- | --- | --- |
| Python | 3.11+ | 工作台依赖 NiceGUI 4.1，本机使用 3.13.7 |
| KiCad | **10.0**（含 `kicad-cli`） | 主验收版本 10.0.8，另有 KiCad 8.0.9 兼容记录 |
| 操作系统 | Windows / macOS / Linux | 路径自动探测，见下 |

**不需要**手动改代码里的 KiCad 路径。`kicad_env.py` 的解析优先级：

1. 环境变量 `KICAD_ROOT`（显式指定，最高优先级）
2. PATH 上的 `kicad-cli`
3. 各平台常见安装目录（`Program Files` / `/Applications` / `/usr`）

装到非常规位置时才需要设置：

```powershell
# PowerShell
$env:KICAD_ROOT = 'D:\apps\KiCad\10.0'
```
```bash
# bash
export KICAD_ROOT=/opt/kicad
```

---

## 3. 快速开始（约 5 分钟）

```bash
git clone https://github.com/apogee2077/kicad-agent.git
cd kicad-agent
python -m venv .venv

# Windows
.venv\Scripts\python.exe -m pip install -r requirements.txt
# macOS / Linux
.venv/bin/python -m pip install -r requirements.txt
```

### 3.0 可视化对话工作台

Windows 下双击项目根目录的 **`run.bat`**，它会启动仅监听本机的 NiceGUI 工作台并打开浏览器。首次安装依赖后即可：

1. 像聊天一样描述电路，也可以先讨论元件、供电和接口；Agent 会决定先回答、询问缺失条件、生成、修改或重新检查。
2. 连续补充要求，无需手动挑选“Arduino 示例”或输入设计文件路径。成功生成后，右侧显示 BOM、网络、ERC 摘要和原理图 SVG 预览。
3. 在历史版本中切换基准，后续修改以所选版本为起点。每次运行和设计版本都保存到 `out/chats/`，原始模型交互与校验记录另见 `out/runs/`。
4. 点击“打开原理图”用本机 KiCad 查看；“下载 JSON / 网表 / ERC”用于检查产物。

LLM 始终使用本机 `.env` 的配置；缺少密钥时页面会报错，不会悄悄显示固定 fixture 结果。生成与修改继续调用已有校验管线。

命令行仍可单独运行（见下文），GUI 不会取代 Agent 工具入口。

#### 自动布局布线（进阶）

生成原理图后，在右侧「PCB」页点击「生成 PCB」。管线按封装尺寸、网络和间距自动摆位并尝试生成双层板。页面会显示线路预览和检查结果，可打开或下载 `.kicad_pcb` 与 DRC 报告。PCB 随原理图版本保存，改版后可以重新生成。

将 [Freerouting 2.6.0 CLI](https://github.com/freerouting/freerouting/releases/tag/v2.6.0) 放到 `out/pcb-tools/`，或设置 `FREEROUTING_CLI` 指向可执行文件。原理图中的每个上板器件需要有实际封装，所接引脚须对应焊盘。也可以用命令行生成双层板：

```powershell
.venv\Scripts\python.exe pcb_pipeline.py 路径\design.kicad_sch out/pcb/my-board
.venv\Scripts\python.exe pcb_pipeline.py 路径\design.kicad_sch 路径\layout.json out/pcb/manual-board
```

第二条命令可指定摆位文件，以 mm 定义矩形板框、位置、安装孔和丝印。PCB 管线从原理图重新导出网表，用封装焊盘号分配网络，经 DSN／SES 本地布线，再铺铜、运行 DRC 和原理图一致性检查。通过后发布到指定的新目录，失败诊断存于同级的尝试目录。自动摆位当前使用通用双层矩形板和默认规则。特殊板形、阻抗、走线长度等专项要求需明确设置并另行验收。

### 3.1 先自检环境

```powershell
.venv\Scripts\python.exe kicad_env.py
```

正常输出类似：

```
kicad-cli : D:\apps new\KiCad10.0\10.0\bin\kicad-cli.exe
版本      : 10.0.8
符号库    : D:\apps new\KiCad10.0\10.0\share\kicad\symbols
内置Python: D:\apps new\KiCad10.0\10.0\bin\python.exe
```

找不到 KiCad 时会直接告诉你该设哪个环境变量，不会抛一堆 traceback。

### 3.2 生成原理图并自动校验

```powershell
.venv\Scripts\python.exe spike_gen_sch.py
```

预期输出（末尾是关键）：

```
网表已生成: blinky.net（6390 字节，3 个网络）
  Net-(BT1-+)        BT1.1, R1.1
  Net-(BT1--)        BT1.2, D1.1
  Net-(D1-A)         D1.2, R1.2

连通性校验: PASS —— 3 个网络与预期完全一致
```

脚本不只是「生成个文件就完事」：它会调 `kicad-cli` 导出网表，把网表解析回来，
跟硬编码的期望连接逐条比对，**连错就返回非 0**。这样接进 CI 或 Agent 反馈闭环
都能直接当判据用。

产物在 `out/`：`blinky.kicad_sch`（KiCad 可直接打开）、`blinky.net`。

### 3.3 从设计 JSON 生成整块板子的原理图

```powershell
.venv\Scripts\python.exe generate.py designs/light_alarm.json
```

它会依次完成：读设计 JSON → 放置 48 个器件（自动选纸）→ 每引脚引 stub 并打网络标签
→ 加 `PWR_FLAG` 压掉电源告警 → 写出 `.kicad_sch` → 调 `kicad-cli` 导出网表
→ **把网表的分区和设计的分区逐组比对**。

预期输出：

```
原理图    : out\light_alarm.kicad_sch  (126664 字节)
图纸      : A3
器件      : 51
内嵌符号  : 14
导线 stub : 131
网络标签  : 131
no_connect: 25

设计网络数(≥2节点): 28
网表网络数(≥2节点): 28

连通性比对: PASS —— 网表分区与设计完全一致
```

这里的比对**只看连通性分区，不看网络名**：把设计里的每个网络和网表里的每个网络都表示成
「引脚集合的集合」，两者必须完全相等。这样能抓住「图画出来了但引脚没接上」这类错误 ——
KiCad 本身不会报错，只是那个脚悬空。

### 3.4 其他校验命令

```bash
$CLI sch erc        --format json -o out/blinky-erc.json out/blinky.kicad_sch
$CLI sch export bom               -o out/blinky-bom.csv  out/blinky.kicad_sch
```

### 3.5 走完五步闭环（agent.py）

```powershell
# 步骤 02 + 03 + 04：一句话需求 -> BOM -> 连接关系 -> 原理图
.venv\Scripts\python.exe agent.py design "帮我设计一块光闹钟：到预设时间后 LED 灯组亮起，亮度线性增长，第 5 分钟达到最亮并同时播放音乐闹铃"

# 步骤 05：追问修改
.venv\Scripts\python.exe agent.py revise designs/light_alarm.json "把 LED 限流电阻从 82Ω 换成 100Ω"

# 只做结构校验
.venv\Scripts\python.exe agent.py check designs/light_alarm.json
```

`--provider` 三个取值：

| 取值 | 行为 |
| --- | --- |
| `auto`（默认） | 有 `LLM_API_KEY` 就真调 API，没有自动退回离线 |
| `openai` | 强制调 API（任意 OpenAI 兼容端点） |
| `fixture` | 强制离线，用 `fixtures/*.json` 代替模型回答 |

**离线模式是刻意设计的**：没有 key 也能把整条流水线（解析 → schema 校验 →
生成 → 网表比对）跑通和回归；提示词或下游代码改动后，用它确认没被改坏。
接真 API 只换一个 `--provider`，代码不动。
fixture 固定读取 `fixtures/*.json`，不会理解新需求：design 返回光闹钟样例，
revise 返回预设的红光修正版。它验证下游流程，不能证明模型按任意指令生成或修改成功。

配真 API：

```bash
cp .env.example .env    # 然后填 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL
```

### 3.6 GUI 与 Agent 的边界

双击 `run.bat` 后输入自选需求，例如「设计 RC 低通。J1 三脚输入，1 脚接信号、2 脚接地，J2 两脚输出，串联 10k、100nF 对地」。生成后可继续输入「把输入改到 J1.3，电阻改成 22k」。常规任务均走 LLM BOM 和引脚级 JSON。已有参考板在明确要求复现预设时才可启用。

对于 `maas.qianwenaiapi.com` 课程网关，可设置 `LLM_MODEL=qwen4-max`。修改 `.env` 后重新启动 GUI 进程以加载新配置。

`gui.py`（NiceGUI 页面）仅负责多会话交互、历史版本、BOM / 网络呈现与产物打开；
`conversation.py` 读取自然语言对话，由真实 LLM 选择“回答、澄清、生成、修改、检查”；
`workbench_tools.py` 是工具注册位置，`workbench_worker.py` 在独立子进程中调用现有 `agent.py` 与 KiCad，
将结构、功能断言、ERC 与网表校验结果返回。界面不包含器件规则，模型也不能指定 shell 命令或任意保存路径。

新增 Agent 能力时，在工具层注册固定工具，补充其提示词能力描述与结构化返回，再由界面展示结果；
Arduino 最小系统仍是回归验收样例，而不是写死的 GUI 任务。

### 多 Agent 设计协作挑战

在发送框旁启用「多 Agent 协作生成」，或从已确认的本地需求直接运行固定示例：

    .venv\Scripts\python.exe tests/manual_team_acceptance.py

GUI 中的团队模式依次交接需求分析、常规 BOM 与连接设计、独立电路审查。审查发现遗漏时，设计 Agent 最多修订一次，再由审查 Agent 复核；原理图仍须通过项目的结构、断言、网表和 KiCad ERC 检查。每轮模型请求、原始回复、候选设计和 team-review.json 都保存在 out/runs/<运行编号>/，GUI 的「检查」页展示结论并提供记录下载。

CLI 可直接对自然语言需求启用团队模式：

    .venv\Scripts\python.exe agent.py design "设计需求" --team --provider openai

该模式只将审查结果作为一次有上限的设计修订输入，不让审查 Agent 直接改写网表。离线验收固定使用 5V LED 电路，演示 220Ω 被审查发现违反 330Ω 要求、自动修订和复审通过。离线 fixture 只验证编排、保存和 KiCad 工具链，真实模型表现以其独立运行日志为准。

GUI 复用 [NiceGUI](https://github.com/zauberzeug/nicegui)（MIT）；聊天布局参考其
[AI chat example](https://github.com/zauberzeug/nicegui/blob/main/examples/chat_with_ai/main.py)。

---

## 4. 已验证的链路

### 最新真实工作台记录（2026-12-09）

- 17:17：qwen4-max 完成通用生成，BOM 第 3 次、连接第 2 次通过。21 器件、32 网络，实际 KiCad 10.0.8 网表比对与 ERC 通过（0 错误、0 警告），GUI 保存设计版本。
- 同一天也有 BOM 五次格式校验失败、会话路由失败。尚需多种自选需求的在线生成、修改和完整功能复核。
- 交付验收使用真实模型端到端运行。以下固定回复实验仅作为开发回归证据。详情见 [开发日志第 34 节](docs/开发日志.md)。

### 本地回归

无密钥复现使用 KiCad 10。安装在自定义位置时，将 `KICAD_ROOT` 指到包含 `bin` 目录的安装根目录：

```powershell
$env:KICAD_ROOT = 'C:\Program Files\KiCad\10.0'
.venv\Scripts\python.exe tests/manual_general_acceptance.py
# 可选进阶，需安装 Freerouting
.venv\Scripts\python.exe tests/manual_general_acceptance.py --pcb
```

脚本以固定的模型回复测试 RC 低通、低压全桥整流、LM358 双路跟随器。在 KiCad 8.0.9 和 10.0.8 上均通过网表一致性、ERC 零错误及自动 PCB DRC。RC 还覆盖拓扑和阻值的同轮修改、错误引脚拒绝及再次检查。ERC 警告与结果路径见 `docs/开发日志.md` 第 33 节。

`spike_gen_sch.py` 从零生成「电池 → 电阻 → LED」串联电路，全程不依赖任何手工画的工程文件：

```
BT1 (Battery_Cell, 3V) ── R1 (330Ω) ── D1 (LED)
```

| 检查项 | 结果 | 怎么验的 |
| --- | --- | --- |
| 生成 `.kicad_sch` | ✅ 10085 字节 | 文件可直接被 KiCad 打开 |
| `kicad-cli sch export netlist` | ✅ rc=0，3 个网络 | 脚本内置 |
| 网络连接正确性 | ✅ PASS | 脚本自动比对 3 组引脚 |
| `kicad-cli sch export bom` | ✅ rc=0 | BT1 / R1 / D1 均带 Value 与 Footprint |
| `kicad-cli sch erc` | ✅ 0 error / 13 warning | 详见下表 |

ERC 告警构成（实测）：

| 类型 | 条数 | 含义 |
| --- | --- | --- |
| `endpoint_off_grid` | 7 | 引脚坐标未对齐 1.27mm 网格 |
| `footprint_link_issues` | 3 | 符号未关联封装库 |
| `lib_symbol_issues` | 3 | 内嵌符号定义与库不完全一致 |

三者都不影响连通性，但属于后续该清掉的债。

---

## 5. 代码结构

```
kicad-agent/
├── agent.py            # 五步闭环 CLI（design / revise / check）
├── try_tools.py        # W2 练习：最小工具调用 Agent（3 个工具 + 调用循环）
├── providers.py        # LLM 抽象：fixture 离线 / OpenAI 兼容
├── pipeline.py         # 提示词渲染 + 引脚表注入 + JSON 解析
├── schema.py           # pydantic 数据契约（BomStage / ConnectionStage / Design）
├── catalog.py          # 基础件种子表（**不是**白名单，白名单已废弃）
├── symbol_search.py    # 从真实符号库检索候选器件（223 库 / 2.3 万符号）
├── coverage.py         # 引脚覆盖率契约：未提及的引脚由代码补全，电源脚不猜
├── assertions.py       # 模型自述不变量 + 代码验证（补「合法但功能不对」）
├── erc.py              # 调 kicad-cli sch erc 当电气裁判（通用违规检查）
├── prompts/
│   ├── bom.md          # 步骤 02 提示词
│   ├── connections.md  # 步骤 03 提示词
│   └── revise.md       # 步骤 05 提示词
├── fixtures/           # 离线模式下代替模型回答
├── kicad_env.py        # KiCad 安装探测（不写死路径）
├── symbol_lib.py       # 符号库加载：UTF-8 读取 + 派生符号展平
├── sexpr.py            # 最小 S-表达式解析器（读网表用）
├── sch_writer.py       # 设计 JSON -> Schematic（旋转 / 网络标签 / 自动选纸）
├── generate.py         # 生成原理图 + 导出网表 + 连通性分区比对
├── validate_design.py  # 设计 JSON 校验器（引脚存在性 / 短路 / 漏接）
├── pin_rules.py        # 引脚语义规则：地脚同网 / 地脚不接电源网 / 电源脚不接地网
├── spike_gen_sch.py    # 最小闭环示例（电池-R-LED），用来快速验证环境
├── bisect_test.py      # 诊断脚本：逐层定位「KiCad 拒绝加载」的原因，非主流程
├── tests/
│   ├── test_blocks.py        # 积木展开的单测（位号唯一 / 端点合法 / 必须接 GND）
│   ├── test_pin_rules.py     # 引脚语义规则（含「合法接法零误报」）
│   ├── test_coverage.py      # 覆盖率契约（信号脚补全 / 地脚归位 / 电源脚不猜）
│   ├── test_assertions.py    # 断言校验（抓住「电阻接下地」这类功能错误）
│   ├── test_symbol_search.py # 符号检索（中文→英文检索词 / 排序 / 派生符号）
│   └── test_net_repair.py    # 网络别名与重复节点归一化
├── designs/
│   ├── light_alarm.json      # 光闹钟最终设计（5V 白光）
│   ├── light_alarm_red.json  # 交互修正示例：LED 换红色 + 电阻重算
│   └── light_alarm_spec.md   # 设计说明：架构、功率预算、亮度曲线
├── samples/            # 生成物存档，不用装环境也能直接查看
│   ├── light_alarm_red.kicad_sch   # 原理图（KiCad 打开）
│   ├── light_alarm_red.net         # 网表（连通性证据）
│   ├── light_alarm_red-erc.json    # ERC 报告（0 error）
│   ├── failures/                   # 失败案例（改造前的流水灯）—— 对照用，勿删
│   └── success/                    # 成功案例（积木版流水灯）
├── docs/
│   ├── 交接文档.md              # 接手必读：环境、用法、已知问题、下一步
│   ├── 开发日志.md              # W1 环境搭建 + W2 工具调用 + W3 校验分层（全过程与踩坑）
│   ├── 提示词与架构调研.md       # 同类项目调研（CircuitAgent 等）
│   ├── 设计报告.md              # 需求 / 架构 / Prompt / 实验 / 失败案例及验证边界
│   ├── 答辩讲稿.md              # 配合答辩版 PPT 的约 5 分钟讲稿
│   ├── 演示视频脚本.md           # 录制分镜与旁白参考
│   ├── 项目现状与材料索引.md     # 中期材料索引、证据和同步范围
│   └── 后续计划.md               # 接手步骤、优先级与验收条件
├── AI_Agent电路板设计_答辩PPT_最终版.pptx  # 8 页最终版
├── requirements.txt
├── .env.example        # LLM 配置模板
└── out/                # 运行时生成物（已 gitignore）
```

> `samples/` 里的是某一时刻的生成结果，用于快速查看和对比；
> `out/` 是每次运行都会重建的临时产物，不纳入版本库。

### 5.1 校验分层（v3）

生成一次设计要通过六道关卡，每道只判一类事，失败就把证据回灌重试：

| # | 关卡 | 抓什么 | 抓不到什么 |
| --- | --- | --- | --- |
| 1 | pydantic schema | JSON 结构、引脚格式、单点网络 | 电气合理性 |
| 2 | 覆盖率契约 `coverage.py` | 未分配引脚（不判错，只补齐） | 补完是否正确 |
| 3 | 语法校验 `validate_design.py` | 引脚不存在、重复、漏接、no_connect 冲突 | 引脚名与网络的语义 |
| 4 | 语义规则 `pin_rules.py` | 地脚分散 / 地脚接电源网 / 电源脚接地网 | 功能意图 |
| 5 | 断言 `assertions.py` | 模型自己声明的不变量（如"电阻必须串在 LED 前"） | 模型没声明的错误 |
| 6 | ERC `erc.py` | 悬空、电源未驱动、引脚类型冲突（全器件覆盖） | 网络名语义、功能意图 |

**只有第 1~2 层是"程序替模型干活"，第 3~6 层都是"程序审判模型"。**
第 4 层是 v3 新增的关键一层：它拿回了被丢掉的引脚名与电气类型，
从此"GND 脚接到 +3V3"这种语法上完全合法的致命错误能被抓住。

---

## 6. 核心结论：为什么不用「KiCad 的 Python 脚本接口」

作业宣讲写的是「用 KiCad 的 Python 脚本接口把 JSON 变成真实原理图」。
**这句话不成立** —— KiCad 的官方 Python API 只覆盖 PCB 侧（`pcbnew`），
从来没有提供原理图（eeschema）的编辑接口：

```
> python -c "import eeschema"
ModuleNotFoundError: No module named 'eeschema'
```

所以技术路线改为：

| 环节 | 方案 |
| --- | --- |
| 读写 `.kicad_sch` | `kiutils`（直接操作 S-表达式文本） |
| 校验 / 导出 | `kicad-cli`：`sch export netlist` / `sch export bom` / `sch erc` |
| 符号几何 | 读 `share/kicad/symbols/*.kicad_sym`，取 `units[].pins` |
| PCB / DRC（进阶挑战） | `pcbnew` + `kicad-cli pcb drc`（这部分官方接口齐全） |

注意两个 Python 的分工：项目 `.venv` 负责生成文本、调 LLM；
KiCad 自带的 `bin/python.exe` 才**能** `import pcbnew`，PCB 相关必须用它。

---

## 7. 开发笔记（报告「失败案例分析」素材）

下面几条是踩过的坑，但**证据强度不一** —— 已按实际复现情况标注，
写进报告前请勿直接把「待复核」当结论用。

| # | 结论 | 证据强度 |
| --- | --- | --- |
| 1 | kiutils 输出的是 KiCad 6 语法（`hide`、`(id N)`），我们固定写 `version 20211014` | 已验证（现状） |
| 2 | ~~`version` 必须与语法一致，否则 KiCad 拒绝加载~~ | **已证伪**：实测 `20211014` / `20231120` / `20250114` 三个版本号，`kicad-cli` 都能正常加载导出。早期「版本号导致加载失败」的判断属于误判，真实原因未定位 |
| 3 | 元件实例的 `instances` 要用 `SymbolProjectInstance`（带 project 包裹 + 根 uuid 路径） | **待复核**：`bisect_test.py` 现在 5 种组合（有无 `id` / 有无 project 包裹 / 有无 sheet 实例）**全部 rc=0**，复现不出「塞 `SymbolInstance` 会被拒」的现象 |
| 4 | 引脚定义藏在 `Symbol.units[*].pins`，顶层 `Symbol.pins` 是空的 | 已验证 |
| 5 | 符号库 Y 轴向上为正、原理图画布 Y 轴向下为正，引脚坐标要取负（`schematic_y = inst_y - pin_y`） | 已验证（坐标算错整条电路就接反） |

写报告时的教训：**别拿「改完之后跑通了」当因果证明**。第 2、3 条就是典型 ——
当时同时改了好几处，跑通了就归因给最后一个改动，实际可能根本不是它。

---

## 8. 关于 KiCad 版本（重要）

- 原理图写入 **`version 20211014`**，以兼容旧版文档格式。当前验收表注明实际运行 KiCad 版本。
- ⚠️ **一旦用 KiCad 10 的图形界面打开再保存**，文件会被自动升级成 10 的格式
  （`version 20250114` 等），届时**用 KiCad 8 就打不开了**。
- 所以：自动化流程产出的文件可以直接交；如果为了拍演示视频用 GUI 打开过，
  交之前请重新跑一遍脚本生成，别交 GUI 另存过的版本。
- 更稳的做法是问清助教的验收版本，或本机并行装一个 KiCad 8。

---

## 9. 进度与下一步

- [x] 01 环境搭建：跑通「生成 `.kicad_sch` → 导出网表 → 自动校验连通性」
- [x] 01 环境搭建：去掉硬编码路径，换机器可跑（`kicad_env.py`）
- [x] 02 自然语言 → BOM：提示词 `prompts/bom.md` + **符号库检索**（不再依赖静态白名单）
- [x] 03 连接关系生成：提示词 `prompts/connections.md` + 注入真实引脚表
- [x] 04 JSON → 原理图：`sch_writer.py` + `generate.py`，连通性分区比对
- [x] 05 交互修正：`prompts/revise.md`，按位号和引脚执行增删器件、改值和改线
- [x] 反馈闭环：输出不合规时把错误回灌重试（最多 5 次）
- [x] 离线回归：`--provider fixture`，无 key 也能验证全链路
- [x] **引脚语义规则**（`pin_rules.py`）：地脚分散 / 地脚接电源网 / 电源脚接地网
- [x] **覆盖率契约**（`coverage.py`）：未提及引脚由代码补全，电源脚不猜
- [x] **ERC 闭环**（`erc.py`）：`kicad-cli sch erc` 进重试循环，error 级违规回灌
- [x] **显式失败**（`unmatched`）：做不到的需求点由模型自述，不静默顶替
- [x] **断言校验**（`assertions.py`）：模型声明不变量，代码验证
- [ ] 复杂板连接生成：引脚唯一归属与按功能块生成
- [x] 普通 Device 二端器件同网旁路检测（通用功能断言覆盖仍需扩展）
- [x] 保存每次真实模型运行的需求、原始响应、校验反馈和结果
- [ ] 建立多种固定需求的回归实验，统计成功率和失败类型
- [x] 通用封装摆位、自动布线和 KiCad DRC 验收，覆盖三种离线电路和本地 ATmega328P 样板
- [x] NiceGUI 多会话工作台与多轮上下文传递（已有真实生成记录，稳定性及通用修改待扩大验证）
- [ ] 原理图排版优化（当前按功能块排布，标签密集处偏挤）
- [ ] 12V / 大电流方案的器件选型（白名单放开后技术上已可行，未实测）

设计与实验记录见报告。演示视频随课程材料单独提交。最终版 PPT 和讲稿位于 `AI_Agent电路板设计_答辩PPT_最终版.pptx` 与 `docs/答辩讲稿.md`。

---

## 10. 借鉴与致谢

以下是 CircuitAgent 思路参考与本地对应实现：

| 来源项目 | 许可证 | 借鉴了什么 | 我们的实现 |
| --- | --- | --- | --- |
| [CircuitAgent · Community Edition](https://pypi.org/project/circuit-agent-client/0.1.3/) | MIT | **「预验证电路积木」架构**。其原文：「让大语言模型直接生成底层走线、焊盘与封装，几乎必然产出非法几何或引脚短路……把 LLM 的输出约束在预验证的电路积木上……模型只负责选积木，不负责画线」 | `blocks.py`。积木的元件选型、位号分配、网络命名、拓扑校验均由本项目依据 KiCad 符号库自行编写 |
| 同上 | MIT | 每个积木配独立单元测试的做法 | `tests/test_blocks.py` |
| 同上 | MIT | `unmatched` 字段（未识别意图单独上报，不静默丢弃） | `prompts/bom.md` 的 `unmatched` + `agent.py` 打印告警 |

ChatSCH 等历史资料仅作调研参考。
历史调研记录见 [`docs/提示词与架构调研.md`](docs/提示词与架构调研.md)。
2026-12-08 的源码复核和接入方案见 [`docs/GitHub开源复用调研.md`](docs/GitHub开源复用调研.md)。

本项目**已直接依赖 `kiutils==1.4.8`**
（[上游](https://github.com/mvnmgrx/kiutils)，GPL-3.0），用于原理图读写。
已改造 [Circuitron](https://github.com/Shaurya-Sethi/circuitron) 的 `CorrectionContext`，
来源提交 `6e2be932deab505464b62e1981eec55c997e8859`，本地实现为 `correction_context.py`，
许可见 [`third_party/Circuitron-LICENSE`](third_party/Circuitron-LICENSE)。
移除了上游模型/代理依赖，改为当前校验反馈结构；重复错误只提示，实验落盘由 `run_log.py` 实现。
CircuitAgent 和 SKiDL 作为架构参考，均未复制源代码或接入运行时依赖。Konnect-EDA 的 DSN/SES、实际布线后独立 DRC 与板图版本映射思路见 `docs/开发日志.md` 第 32 节；本项目 PCB 管线为独立实现，依赖官方 KiCad `pcbnew` API 与官方 Freerouting CLI。增加本项目实现并不意味着任意设计都能一次成功或满足电气及法规验证。

**为什么要借鉴它**：本项目实测两次让真实模型生成流水灯电路，模型两次都把 LED 与限流电阻接错（`GPIO—电阻—GND`、LED 阳极悬空），且三次重试仍复现 —— 这是概念性错误，靠反馈无法纠正。改用积木后，该段拓扑由代码保证，模型只需指定「哪个 GPIO 驱动什么颜色的 LED」。

**但积木在 v3 里被降级了**，原因值得写进报告：CircuitAgent 的确定性来自它的 `synthesizer.py`
用**关键词规则**选积木（全程不调 LLM），积木只是那条规则链的产物。我们若只搬积木、却让
LLM 来选，就只拿到"拓扑对了"这一项红利，仍要付"覆盖不到新需求"的代价 —— 因为积木数量
是 O(需求数)，而规则数量是 O(物理)。所以 v3 的做法是：**积木退成可选的加速手段，正确性
交给与器件无关的规则（`pin_rules` / `coverage` / `erc`）和模型自述的断言（`assertions`）。**

---

## 11. AI 使用声明

按课程学术诚信要求，这里如实记录 AI 参与情况。

| 内容 | 来源 |
| --- | --- |
| 技术路线选型（kiutils + kicad-cli）与踩坑排查 | 人机协作，由 AI 编码助手协助诊断 |
| `kicad_env.py`、`sexpr.py` | AI 生成，人工审阅 |
| `spike_gen_sch.py` 的原理图生成主体逻辑 | 早期人工调试 + AI 协助 |
| **v3 六个模块**（`pin_rules` / `coverage` / `assertions` / `erc` / `symbol_search` / `net_repair`） | AI 生成，人工审阅并逐项实测 |
| 提示词 5 轮真机迭代（可见开发日志第 20 节） | 人机协作：AI 诊断并提改法，人决定方向 |
| `docs/设计报告.md` / `AI_Agent电路板设计_答辩PPT_最终版.pptx` / `docs/答辩讲稿.md` | AI 起草，事实与数据按开发日志及运行记录核对 |
| 本 README | AI 起草，人工核对事实 |

关键设计决策（为什么用 kiutils 而非官方 API、为什么坐标要取负、
为什么固定输出 v6 语法、为什么把枚举交给代码、为什么电源脚不自动接、
为什么用引脚名而非电气类型、为什么积木要降级）均可在答辩时口头解释。
