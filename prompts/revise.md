# 修改已有 KiCad 电路

根据用户要求返回一个 JSON 对象，仅写必要改动。每次提交相对于下面的原设计，不依赖前一次失败的修改。
最外层必须是 JSON 对象，字段名直接使用 components、pin_nets 等。新增器件与其引脚归属放在同一个对象内。
只改值示例：{"components":{"R1":{"value":"4.7k"}}}。
新增并接线示例：{"components":{"R9":{"lib":"Device","symbol":"R","value":"1k","footprint":"Resistor_SMD:R_0603_1608Metric"}},"pin_nets":{"R9.1":"SIGNAL","R9.2":"GND"}}。
示例中的位号、网络和器件仅用于展示数据结构。根据下面的实际设计与本轮要求填写，不输出操作数组、完整设计或示例内容。

## 原设计

{{DESIGN}}

## 本轮要求

{{INSTRUCTION}}

## 修改对象

- components 按位号列出字段。例如 {"components":{"R1":{"value":"4.7k"}}}。新增器件给出 lib、symbol、value 和 footprint。替换符号时核对保留脚号的功能，给新器件用到的脚分配网络，程序会移除已经不存在的脚号。
- remove 列出要删除的位号，程序移除相关引脚。
- pin_nets 用引脚作为键，网络名作为值，null 表示断开。新增器件的每个脚都要明确写入。移除原网络端点时别留下只有一个引脚的网络。
- params、blocks 可按键更新。assertions 可整体替换，只在修改影响已有断言时提供。要保留仍成立的断言。
- 省略无需修改的字段。只输出 JSON。使用当前设计与 KiCad 引脚表中的确切编号。
