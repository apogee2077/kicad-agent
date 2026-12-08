# 追问修改首轮：Pydantic 校验方法同名冲突

真实模型返回了完整修改 JSON，但本地解析失败，本轮 **未产出验收通过的新设计**。
原始请求、回答、异常和失败状态都保留在本目录，不能只挑后续成功记录展示。

`BomStage` 的模型校验器与 `ConnectionStage` 的字段校验器原先都命名为 `_check_blocks`。
`Design` 多重继承时，显式出现 `circuit_blocks` 会使字段列表被交给需要 `self.bom` 的模型方法，
触发 `AttributeError: 'list' object has no attribute 'bom'`。

旧 fixture 未覆盖这个完整 JSON 形状，因此没发现。已将两个校验器改成独立名称，
新增“显式 circuit_blocks + 非法 layout blocks”回归，防止只修崩溃却丢掉校验。
原始模型回答修复后可以解析，随后通过真实 CLI 重跑确认全链路，成功结果存放在对应 success 目录。
