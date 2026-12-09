"""根据 KiCad 真实引脚电气类型决定需要添加 PWR_FLAG 的网络。"""
from __future__ import annotations

from schema import BomStage, ConnectionStage
from symbol_lib import load_symbol, symbol_pin_details


def derive_erc_power_flags(bom: BomStage, conn: ConnectionStage) -> list[str]:
    """只给含 power_in 且不含 power_out 的网络加标志。

    模型给出的 flag 列表只能视为建议。特别是稳压器输出网已有 power_out，
    再加 PWR_FLAG 会制造 pin_to_pin ERC 错误。
    这是检查器的供电声明，不是电源存在、输入隔离或稳压稳定性的证明。
    """
    types: dict[str, str] = {}
    for item in bom.bom:
        try:
            details = symbol_pin_details(load_symbol(item.lib, item.symbol))
        except Exception as exc:
            raise ValueError(f"无法读取 {item.ref} 的引脚电气类型，不能安全决定 PWR_FLAG：{exc}") from exc
        types.update({f"{item.ref}.{pin}": info.type.strip().lower()
                      for pin, info in details.items()})

    flags = []
    for net in conn.nets:
        node_types = [types[node] for node in net.nodes if node in types]
        has_power_input = "power_in" in node_types
        has_power_output = "power_out" in node_types
        if has_power_input and not has_power_output:
            flags.append(net.name)
    return flags
