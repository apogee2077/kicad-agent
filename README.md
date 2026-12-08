# kicad-agent — AI Agent 电路板设计

> 自然语言 → BOM → 引脚级连接 → 真实 KiCad 原理图
>
> **当前阶段：中期研发 · 引脚归属与独立功能契约** —— 继续打磨五步闭环，保留真实模型成功和失败的完整记录。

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

## 1.1 现有材料（中期版本）

| 序号 | 材料 | 位置与状态 |
| --- | --- | --- |
| 01 | 代码仓库（含 README） | 本仓库，继续迭代 |
| 02 | 设计报告 | [`docs/设计报告.md`](docs/设计报告.md)，阶段性初稿 |
| 03 | 演示视频脚本 | [`docs/演示视频脚本.md`](docs/演示视频脚本.md)，后期录制参考，当前无实际视频 |
| 04 | 答辩 PPT | [`答辩PPT.pptx`](答辩PPT.pptx)，已有草稿，本轮未读取或修改 |

过程材料：`docs/开发日志.md`（W1/W2/W3 全过程）、`docs/交接文档.md`（接手手册）、
[`docs/项目现状与材料索引.md`](docs/项目现状与材料索引.md)（材料状态与仓库同步范围）、
[`docs/后续计划.md`](docs/后续计划.md)（接手步骤与验收条件）、`samples/`（成功与失败案例存档）。

开源复用记录见 [`docs/GitHub开源复用调研.md`](docs/GitHub开源复用调研.md)：已改造 Circuitron
的修正历史结构（`correction_context.py`），保留 MIT 许可；其他候选尚未集成。

### 本轮可直接运行的 Arduino 参考任务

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
ERC 是原理图电气检查，PCB DRC 尚未实现，进阶挑战的验收口径仍需课程方确认。

---

## 2. 环境要求

| 依赖 | 版本 | 说明 |
| --- | --- | --- |
| Python | 3.10+ | 开发时用 3.13.7 |
| KiCad | **8.0+**（含 `kicad-cli`） | 开发时用 10.0.6；安装器默认会把 `kicad-cli` 加进 PATH |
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

### 3.0 最简单的方式：双击运行

项目根目录有 **`run.bat`**，双击即可打开操作菜单，不需要记任何命令：

| 编号 | 功能 | 需要密钥 |
| --- | --- | --- |
| 1 | 环境自检（KiCad 是否装好） | 否 |
| 2 | 工具自检（三个工具函数是否正常） | 否 |
| 3 | 一句话生成电路板 | 是 |
| 4 | 修改已有设计（如把 LED 换红色） | 是 |
| 5 | 校验设计文件（引脚 / 短路 / 漏接 / 地脚归属） | 否 |
| 6 | 打开 `samples/` 看现成的原理图 | 否 |

下面的命令行方式与菜单完全等价，方便写进报告或录制演示视频。

### 3.1 先自检环境

```powershell
.venv\Scripts\python.exe kicad_env.py
```

正常输出类似：

```
kicad-cli : D:\apps new\KiCad10.0\10.0\bin\kicad-cli.exe
版本      : 10.0.6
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

---

## 4. 已验证的链路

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
│   ├── 设计报告.md              # 阶段性初稿：需求 / 架构 / Prompt / 实验 / 失败案例
│   ├── 演示视频脚本.md           # 演示准备材料，实际视频待录制
│   ├── 项目现状与材料索引.md     # 中期材料索引、证据和同步范围
│   └── 后续计划.md               # 接手步骤、优先级与验收条件
├── 答辩PPT.pptx         # 已有阶段性草稿，后期再完善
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

- 本仓库固定输出 **KiCad 6 语法 + `version 20211014`**，KiCad 8 / 9 / 10 都能读，
  这是为了兼容「助教可能用 KiCad 8 验收」而做的保守选择。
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
- [x] 05 交互修正：提示词 `prompts/revise.md`，改值不动连接
- [x] 反馈闭环：输出不合规时把错误回灌重试（最多 5 次）
- [x] 离线回归：`--provider fixture`，无 key 也能验证全链路
- [x] **引脚语义规则**（`pin_rules.py`）：地脚分散 / 地脚接电源网 / 电源脚接地网
- [x] **覆盖率契约**（`coverage.py`）：未提及引脚由代码补全，电源脚不猜
- [x] **ERC 闭环**（`erc.py`）：`kicad-cli sch erc` 进重试循环，error 级违规回灌
- [x] **显式失败**（`unmatched`）：做不到的需求点由模型自述，不静默顶替
- [x] **断言校验**（`assertions.py`）：模型声明不变量，代码验证
- [ ] 复杂板连接生成：引脚唯一归属与按功能块生成
- [ ] 补二端器件短接检测与功能断言覆盖约束
- [ ] 保存每次真实模型运行的需求、原始响应、校验反馈和结果
- [ ] 建立多种固定需求的回归实验，统计成功率和失败类型
- [ ] PCB DRC / 其他课程进阶挑战的实现与验收
- [ ] 多轮对话式修正（当前每次 revise 独立，不带上下文）
- [ ] 原理图排版优化（当前按功能块排布，标签密集处偏挤）
- [ ] 12V / 大电流方案的器件选型（白名单放开后技术上已可行，未实测）

后期再安排报告定稿、PPT 更新和视频录制；课程交付要求作为路线约束保留。

---

## 10. 借鉴与致谢

本项目的部分设计思想借鉴了以下开源项目，在此明确标注来源，未复制其代码：

| 来源项目 | 许可证 | 借鉴了什么 | 我们的实现 |
| --- | --- | --- | --- |
| [CircuitAgent · Community Edition](https://pypi.org/project/circuit-agent-client/0.1.3/) | MIT | **「预验证电路积木」架构**。其原文：「让大语言模型直接生成底层走线、焊盘与封装，几乎必然产出非法几何或引脚短路……把 LLM 的输出约束在预验证的电路积木上……模型只负责选积木，不负责画线」 | `blocks.py`。积木的元件选型、位号分配、网络命名、拓扑校验均由本项目依据 KiCad 符号库自行编写 |
| 同上 | MIT | 每个积木配独立单元测试的做法 | `tests/test_blocks.py` |
| 同上 | MIT | `unmatched` 字段（未识别意图单独上报，不静默丢弃） | `prompts/bom.md` 的 `unmatched` + `agent.py` 打印告警 |

其余项目（[circuitron](https://github.com/IAGOVP/circuitron)、[ChatSCH](https://dl.acm.org/doi/10.1007/978-981-92-3441-7_32)、[Nature LLM-EDA 框架](https://www.nature.com/articles/s41598-026-75880-8) 等）仅作调研参考，未采用其代码。
历史调研记录见 [`docs/提示词与架构调研.md`](docs/提示词与架构调研.md)。
2026-12-08 的源码复核和接入方案见 [`docs/GitHub开源复用调研.md`](docs/GitHub开源复用调研.md)。

上述“未采用代码”仅描述候选项目：本项目**已直接依赖 `kiutils==1.4.8`**
（[上游](https://github.com/mvnmgrx/kiutils)，GPL-3.0），用于原理图读写。
已改造 [Circuitron](https://github.com/Shaurya-Sethi/circuitron) 的 `CorrectionContext`，
来源提交 `6e2be932deab505464b62e1981eec55c997e8859`，本地实现为 `correction_context.py`，
许可见 [`third_party/Circuitron-LICENSE`](third_party/Circuitron-LICENSE)。
移除了上游模型/代理依赖，改为当前校验反馈结构；重复错误只提示，实验落盘由 `run_log.py` 实现。
CircuitAgent 积木、SKiDL 等仍为后续候选，未集成。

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
| `docs/设计报告.md` / `答辩PPT.pptx` / `docs/演示视频脚本.md` | AI 起草，事实与数据经人工核对 |
| 本 README | AI 起草，人工核对事实 |

关键设计决策（为什么用 kiutils 而非官方 API、为什么坐标要取负、
为什么固定输出 v6 语法、为什么把枚举交给代码、为什么电源脚不自动接、
为什么用引脚名而非电气类型、为什么积木要降级）均可在答辩时口头解释。
