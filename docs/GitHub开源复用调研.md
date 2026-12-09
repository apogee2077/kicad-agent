# GitHub 开源复用调研与接入方案（中期）

> 调研日期：2026-12-08。已开始第一轮接入：Circuitron 修正历史结构已改造，其余仍为候选。
>
> 用户已明确允许直接使用开源代码并在报告中注明来源。后续优先复用适合的库与模块，保留本项目的需求适配、实验分析和验证工作。

## 1. 当前结论

现有项目已直接依赖 `kiutils==1.4.8`，不是所有能力都从零实现。
此前 CircuitAgent 的使用属于思路借鉴，本轮尚未复制其代码。
首次调研未安装新包、执行上游代码或替换生成器；后续编码阶段已改造 Circuitron 修正历史结构，
并进行了 Arduino 真实模型验收。未安装新的第三方依赖，未打开 PPT。

建议先试 Circuitron 的修正历史模块和 CircuitAgent 的少量电路积木，
再通过适配器评估 SKiDL。`kicad-sch-api` 与 Microsoft SchGen 作为后续生成、编辑和排版候选。
保留现有 JSON、生成器和连通性比对作为对照，按相同任务判断复用是否有效。

## 2. 候选项目与源码依据

以下许可证来自本轮核读的仓库根许可证文件；它们不代替对后续实际复制文件及其依赖的核对。
工作量是基于当前接口的相对判断，尚未通过接入实验测量。

| 项目 | 上游许可证 | 建议复用内容 | 对应本项目问题 | 优先级 / 改动量 |
| --- | --- | --- | --- | --- |
| [CircuitAgent](https://github.com/mo9652962-ai/circuit-agent) | MIT | `client/circuit_blocks.py` 的部分函数，转换到本项目 `Design` | 常见外围拓扑反复接错，避免重写成熟积木 | 高 / 小至中 |
| [Circuitron](https://github.com/Shaurya-Sethi/circuitron) | MIT | `circuitron/correction_context.py` 的历史记录和重复失败判断 | 多轮失败缺完整反馈链，重复尝试难以分析 | 高 / 小至中 |
| [SKiDL](https://github.com/devbisme/skidl) | MIT | 库级引脚、网络、子电路与 ERC 能力 | 引脚归属、子电路组合和连接模型 | 中 / 中 |
| [kicad-sch-api](https://github.com/circuit-synth/kicad-sch-api) | MIT | 原理图组件/导线接口，`core/connectivity.py` | 读写、编辑、连通性查询及以后改善图面 | 中后 / 中至大 |
| [Microsoft SchGen](https://github.com/microsoft/SchGen) | MIT（仓库根许可证） | `modules/kicad_sch_interface.py` 的网格、布线和图面操作 | 标签式图面可读性和程序编辑能力 | 后续 / 大 |

### 2.1 CircuitAgent：直接改造积木，而非再写一套

核读了 [电路积木源码](https://github.com/mo9652962-ai/circuit-agent/blob/main/client/circuit_blocks.py)、
[综合器源码](https://github.com/mo9652962-ai/circuit-agent/blob/main/client/synthesizer.py) 和
[许可证](https://github.com/mo9652962-ai/circuit-agent/blob/main/LICENSE)。
可从 `block_led`、`block_button`、`block_power_ldo_3v3`、`block_crystal_clock` 中选少量试用。
其 `CircuitComponent.pins` 使用引脚到网络的映射，`CircuitBlock.nets` 同时保存网络节点。
这与我们计划的引脚归属约束有对应关系，可以编写一个转换器，复用函数主体。

不能直接把返回值塞进现有 JSON：上游存在 LED 的 `A/K` 语义引脚、抽象器件类型、固定内部网络名及固定默认位号，
需要映射到真实 KiCad 符号与引脚号，并对每个积木实例重命名位号及内部网络。
只有共享接口网能显式合并，两个 LED 的内部驱动网不能因为同名而短接。
上游将积木描述为预验证且处于 alpha 阶段；这不是我们免做电路审核的依据。

该版本 `synthesize_from_prompt` 明确是关键词到积木的确定性映射，不能据此宣称上游已经解决任意自然语言电路生成。
保留本项目的模型解析、真实符号库检索、错误反馈与验证，只复用合适的拓扑实现。

### 2.2 Circuitron：修正上下文可改造为项目模块

核读了 [README](https://github.com/Shaurya-Sethi/circuitron)、
[`CorrectionContext`](https://github.com/Shaurya-Sethi/circuitron/blob/main/circuitron/correction_context.py) 和
[许可证](https://github.com/Shaurya-Sethi/circuitron/blob/main/LICENSE)。
该类记录校验/ERC/运行错误历史、失败策略与重试状态，提供重复失败判断和反馈摘要，
直接对应本项目缺少每轮实验留档的问题。源码并非完全独立，导入了本项目外的 `CodeValidationOutput`，改造时需替换数据模型。

先复用历史结构与摘要方法，再补本地 JSON 序列化、运行编号、模型参数和产物路径。
进程中的历史对象不能代替磁盘上的原始请求、响应和工具报告。
上游部分判断解析 ERC 文本，另有通过代理修正文本识别“接受 warning”的逻辑；
本项目应使用自身结构化 ERC 结果与显式状态，不把代理一句“可接受”当作通过证据。

上游 README 自述项目已归档、不再积极维护。
完整运行涉及 Agents SDK、Docker、MCP，以及 Supabase/Neo4j 等服务，当前优先复用小模块。
历史调研指向 `IAGOVP/circuitron`；本次源码阅读以 `Shaurya-Sethi/circuitron` 为对象。
没有可靠取得两者完整提交关系，因此不把其中任何一个未核实版本当作另一个的等价副本。

### 2.3 SKiDL：作为库接入的连接建模候选

核读了 [README](https://github.com/devbisme/skidl) 和
[MIT 许可证](https://github.com/devbisme/skidl/blob/master/LICENSE)。
上游提供 Python 电路描述、引脚/网络对象、子电路、ERC 与网表输出。
建议试验 `Design JSON → SKiDL 电路对象 → 网表` 的可选后端，
用同一组期望引脚集合做连通性分区对照，复用它的电路对象和检查能力。

SKiDL 的连线操作可合并网络，所以它不会自动替我们拒绝所有矛盾输入。
现有输入中的同脚多网仍应先报冲突，不能通过调用库静默变成一个大网络。
SKiDL ERC 与 KiCad ERC 也应分别记录；二者都不是需求功能正确性的完整证明。
安装试验需使用隔离环境，并核实选定版本与本机 Python、KiCad 符号库的兼容性。
本轮未安装，也未证明能直接替换 `sch_writer.py`。

### 2.4 kicad-sch-api：读写与连通性能力需先做兼容试验

核读了 [README](https://github.com/circuit-synth/kicad-sch-api)、
[`core/connectivity.py`](https://github.com/circuit-synth/kicad-sch-api/blob/main/kicad_sch_api/core/connectivity.py)、
[`KNOWN_ISSUES.md`](https://github.com/circuit-synth/kicad-sch-api/blob/main/KNOWN_ISSUES.md)、
[问题列表](https://github.com/circuit-synth/kicad-sch-api/issues) 和
[许可证](https://github.com/circuit-synth/kicad-sch-api/blob/main/LICENSE)。

其组件、标签、导线及连接查询接口值得试用，但上游已知问题包含多单元符号自动识别不足，
公开问题列表还包括加载后保存信息丢失、旋转符号引脚位置等未关闭报告。
这些是上游报告，本项目尚未复现；应转为试验用例，而不是把宣传中的保真声明当作保证。

先验证新建文件和已有文件往返保存：普通/旋转/多单元符号、局部/全局标签、
no-connect、导线结点、符号属性、UUID 与实例路径。保存后由 `kicad-cli` 独立导出网表/ERC。
目标包含本项目当前文件和 KiCad 8 要求，单在 KiCad 10 打开不够。
试验通过后再决定做可选编辑器还是替换部分读写代码。

### 2.5 Microsoft SchGen：保留为图面改进候选

核读了 [README](https://github.com/microsoft/SchGen)、
[`modules/kicad_sch_interface.py`](https://github.com/microsoft/SchGen/blob/main/modules/kicad_sch_interface.py) 和
[许可证](https://github.com/microsoft/SchGen/blob/main/LICENSE)。
该接口提供网格对齐、符号/标签操作、引脚连接与折线等函数，可用于以后改善标签式图面。
它依赖仓库内定制的 `my_skip_lib` 和其他工具，存在模块全局状态，不能把单个函数视为独立库直接粘贴。
上游接口还有引脚近似匹配逻辑，移植时必须保持我们对真实引脚的严格核对，不能让模糊匹配改变连接。

本轮早先 GitHub API 查询显示该仓库已 archived；采用后需自行维护。
当前连接生成与功能校验比排版更紧迫，因此暂不引入其完整推理、训练和数据构建流程。
仓库根 MIT 声明不代表其全部内置第三方代码使用同一许可证，实际取用前需核对对应路径。

## 3. 已有依赖与署名状态

| 来源 | 当前状态 | 证据 / 下一步 |
| --- | --- | --- |
| [kiutils](https://github.com/mvnmgrx/kiutils) | 已直接使用 `1.4.8`，GPL-3.0 | `requirements.txt`、`sch_writer.py`；本机包元数据与上游仓库许可证一致 |
| CircuitAgent | 历史上借鉴积木思想，未复制代码 | `blocks.py` 仍是本项目实现；后续接入须另记实际取用版本和路径 |
| Circuitron | 已修改移植修正历史结构 | `correction_context.py`；锁定提交 `6e2be932deab505464b62e1981eec55c997e8859`；许可在 `third_party/Circuitron-LICENSE` |
| SKiDL / kicad-sch-api / SchGen | 仅调研 | 未安装、未复制、未运行，不能在报告中写成已采用 |

MIT 项目复制或改造时保留上游版权和许可文本，并记录改动。
对已有 GPL-3.0 依赖保留准确的来源与许可信息，仓库整体许可安排需与实际使用方式一致，
本轮没有为整个项目新增或变更许可证。报告署名与保留上游许可信息都应做。

## 4. 版本与调研证据边界

本轮成功取得过两个 GitHub API 快照：

| 仓库 | 分支 / 提交 | 上游提交日期 |
| --- | --- | --- |
| kicad-sch-api | `main` / `505bca23e91cf3fa6e3b66976e529e775eada3ba` | 2025-12-05 UTC |
| microsoft/SchGen | `main` / `dbfdec5930da0c675961601acfbb0fe702309d58` | 2026-11-10 UTC |

后续 API 请求触发 403 限流，候选仓库的 `git ls-remote` 也出现超时/连接重置；
不能把未取得的版本信息补猜出来。本文源码链接多数指向可变化的分支，记录的是阅读入口，
不是已锁定的依赖；正式接入前应固定目标提交并重核源码、许可证与依赖。
GitHub README 的功能和性能宣称不计入本项目实验结果。

后续编码时临时使用系统代理，已成功取得 Circuitron 上述固定提交并核读对应源码与许可。
移植只保留校验次数、问题历史和重复问题比较；接口改为字符串反馈，未采用代理文本认可 warning、
外部模型类、完整代理编排和自动停止策略。所有失败原始响应和反馈由本项目的 `RunLog` 独立落盘。

## 5. 小规模接入试验与验收

| 顺序 | 试验 | 可接受结果 |
| --- | --- | --- |
| 1 | 改造 Circuitron 修正历史模块，接到现有重试循环 | 两次运行各自保留每轮原始输入、输出、反馈、ERC 状态与产物；无密钥；可定位重复失败 |
| 2 | 适配 CircuitAgent LED 与 LDO/时钟中的少量积木 | 真实符号/引脚映射正确；两个同类积木实例不会串网；同旧样例比较，检查/ERC/连通性结果可追溯 |
| 3 | 在隔离环境中试 SKiDL JSON 适配器 | 最小 LED、流水灯及 MCU 例子的网表分区与期望一致；保留输入冲突拒绝行为，记录依赖与耗时 |
| 4 | 试 kicad-sch-api 新建与往返保存 | 属性与连接无丢失；旋转/多单元用例通过；兼容性未通过则继续用现有生成器 |
| 5 | 选择 SchGen 的少量图面函数 | 改善图面后连接分区不变；能够解释和维护其依赖，不把排版变化计为模型能力提升 |

先固定实验基线并补校验缺口，再做上述试验；同一轮只改一个关键变量。
试验一和二优先级接近，可按当前失败样本选择切入点，不要求先装齐所有候选框架。
旧流水线、fixture 与存档案例保持为对照，真实模型运行使用相同需求与重试预算。
记录所有失败，分开报告自动检查通过率与人工功能审核结果。

## 6. 后续每次实际复用的记录格式

接入时同时更新报告的实际采用表，并保存必要的上游许可文件。建议记录：

```text
来源项目 / 仓库：
固定版本或提交 SHA：
上游许可与版权归属：
使用方式：依赖 / 原样复制 / 修改移植 / 思路参考
上游文件或函数 → 本地文件或接口：
本项目的修改及原因：
依赖条件与已知限制：
验证命令、结果和实验目录：
```

报告分别说明复用模块和本项目工作：需求到结构化设计的适配、真实 KiCad 符号映射、
引脚冲突判定、校验反馈闭环、对照实验与局限分析。代码复用本身无需被掩饰，
但不能把上游已有能力写成本项目独创，也不能把待接入计划写成已完成结果。

## 7. NiceGUI 工作台（2026-12-08 已接入）

- 来源：<https://github.com/zauberzeug/nicegui>，MIT。
- 方式：直接依赖 `nicegui>=4.1,<5`；本机安装验收版本 4.1.0。
- 参考：官方 `examples/chat_with_ai/main.py` 的聊天组件组织；未引入其中 LangChain 依赖，未复制对方整套 Agent。
- 本地：`gui.py` 呈现会话与设计，`conversation.py` / `workbench_tools.py` / `workbench_worker.py` 执行业务。
- 用户可输入自由需求并连续修改；Arduino 只作回归案例。离线浏览器测试仅证明界面链路。
- `roboalchemist/kicad-agent` 仅作工作台与版本组织参考，未复制代码，未继承或声称其 PCB 能力。
- 架构与验证记录：[可视化工作台开发.md](可视化工作台开发.md)。

## 8. Konnect-EDA 与 Freerouting（2026-12-09）

从 Konnect-EDA 工具目录核对放置、DSN 导出、SES 导入和 DRC 的职责边界，从旧版 Konnect 接线源码参考以器件和引脚定位修改目标。对应本地实现为 `pcb_board.py`、`pcb_pipeline.py` 和 `pipeline.py` 的局部修改。生成和检查使用 KiCad 官方接口，板上几何与校验报告归属原理图版本。当前 Konnect-EDA 后端没有被复制或引入项目。[Konnect-EDA 工具目录](https://github.com/Orchis-ai-LLC/Konnect-EDA/blob/main/tool-directory.md) · [旧版 Konnect 接线源码](https://github.com/mixelpixx/Konnect/blob/676efce43c9779f9f9e59a9181cb0746c6452650/crates/konnect-core/src/tools/sch_wiring.rs)

Freerouting CLI 2.6.0 是实际运行依赖，经本地 DSN/SES 交换文件，仅由 KiCad DRC 决定是否发布 PCB。KiCad 原理图路径没有新增这一依赖。[Freerouting CLI 2.6.0](https://github.com/freerouting/freerouting/releases/tag/v2.6.0)
