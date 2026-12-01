"""net_repair.py — 在校验之前，把模型输出里的「机械性歧义」归一化掉。

问题
----
实测三轮真机验证（Arduino 最小系统板），失败模式高度稳定：模型会把**网络名**
写进 `nodes`，或者给同一条线建多个同名网络。

    {"name": "+5V", "nodes": ["R1.2", "+5V"]}        ← 把 +5V 当成了引脚
    {"name": "ICSP_VCC", "nodes": ["J2.2", "+5V"]}   ← 想表达"J2.2 接 5V"
    {"name": "XTAL", "nodes": [...]} + {"name": "XTAL", "nodes": [...]}   ← 同名重复

它知道"这条线是 +5V"，但不知道 +5V 上还有哪些引脚，于是干脆把网络名当节点写。

为什么应该由代码兜底
--------------------
这几类写法的**含义都是唯一确定的**，不存在第二种解释：

| 写法 | 唯一含义 |
| --- | --- |
| 网络 X 的 nodes 里出现网络名 Y | X 与 Y 是同一条线 |
| 两个网络同名 | 它们是同一条线 |
| 网络名出现在自己的 nodes 里 | 自我引用，删掉 |

含义既然唯一，就不该让模型为此重试五次——这正是「把机械工作交给代码」。
修完之后：

    {"name": "ICSP_VCC", "nodes": ["J2.2", "+5V"]}
    → {"name": "+5V", "nodes": ["J2.2", ...原有 +5V 的引脚...]}

顺带解决两类实测高频错误：连接器镜像网络（ICSP_VCC）、去耦电容独立网络（VCC_BYPASS）。

为什么必须在 pydantic 之前做
----------------------------
`ConnectionStage` 的 `Net` 校验器看到 `'+5V'` 会直接抛「引脚格式非法」，
根本走不到修复逻辑。所以这一层操作的是**原始 dict**，不是模型对象。

边界
----
- 只有一个目标时才合并；一个网络同时引用两条不同的网络是**真矛盾**，报错重试。
- 引用了不存在的网络名 → 原样保留，交给 schema 报「引脚格式非法」。
- 合并后可能只剩 1 个节点的网络照样保留，让 schema 报「网络至少 2 个引脚」。
"""
from __future__ import annotations

import re

__all__ = ["normalize_raw_connections"]

#: 合法的引脚节点：REF.PIN
_REF_PIN = re.compile(r"^[A-Z]{1,3}\d+\.[A-Za-z0-9_]+$")


def _is_ref_pin(token: object) -> bool:
    return isinstance(token, str) and bool(_REF_PIN.match(token))


def normalize_raw_connections(payload: dict) -> dict:
    """把原始连接 JSON 里的网络别名归一化。返回新的 dict，不修改入参。"""
    raw_nets = [n for n in (payload.get("nets") or []) if isinstance(n, dict)]
    if not raw_nets:
        return payload

    names: list[str] = []
    for net in raw_nets:
        name = str(net.get("name") or "")
        if name and name not in names:
            names.append(name)

    # ---- 并查集 ----
    parent = {name: name for name in names}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    # 1) 同名网络天然归到同一个根（并查集的键就是网络名）
    # 2) nodes 里出现网络名 -> 别名，合并到被引用的网络
    conflicts: list[str] = []
    for net in raw_nets:
        name = str(net.get("name") or "")
        if name not in parent:
            continue
        targets = {
            node for node in (net.get("nodes") or [])
            if isinstance(node, str) and node in parent and node != name
        }
        if len(targets) > 1:
            conflicts.append(
                f"网络 {name} 的 nodes 里同时引用了多个网络名"
                f"（{'、'.join(sorted(targets))}），无法判断它属于哪一条。"
                "请把该网络的引脚直接写进目标网络的 nodes。"
            )
            continue
        for target in targets:
            root_name, root_target = find(name), find(target)
            if root_name != root_target:
                parent[root_name] = root_target

    if conflicts:
        raise ValueError("\n".join(conflicts))

    # ---- 按根合并节点 ----
    # 保留两类节点：合法引脚（REF.PIN），以及**认不出来的 token**（原样留给 schema 报错）。
    # 只吞掉已经识别为别名的网络名——否则会把 "NOT_A_NET" 这种真错误悄悄吃掉。
    merged: dict[str, list[str]] = {}
    order: list[str] = []
    for net in raw_nets:
        name = str(net.get("name") or "")
        root = find(name) if name in parent else name
        if root not in merged:
            merged[root] = []
            order.append(root)
        for node in (net.get("nodes") or []):
            keep = _is_ref_pin(node) or not (isinstance(node, str) and node in parent)
            if keep and node not in merged[root]:
                merged[root].append(node)

    new_payload = dict(payload)
    new_payload["nets"] = [{"name": root, "nodes": merged[root]} for root in order]
    return new_payload