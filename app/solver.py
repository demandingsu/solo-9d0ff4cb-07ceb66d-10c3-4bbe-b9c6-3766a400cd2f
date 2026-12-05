"""距离计算与试排回溯求解器。

试排规则（仅处理下架线路）：
1. 仅替换停用的手点；仍启用的手点保持不变；
2. 每个岩点在整条线路中最多被使用一次（各步不能用同一个岩点）；
3. 相邻两步的直线距离不得超过线路跨距上限。
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple


def euclidean(a: Tuple[float, float], b: Tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def check_sequence(
    seq_hold_ids: Sequence[int],
    holds: Dict[int, dict],
    max_span: float,
) -> Optional[str]:
    """复核整条手点序列，返回 None 表示通过，否则返回首条错误描述。"""
    if not seq_hold_ids:
        return "线路没有任何手点"
    seen = set()
    for idx, hold_id in enumerate(seq_hold_ids):
        hold = holds.get(hold_id)
        if hold is None:
            return f"第 {idx + 1} 步引用了不存在的岩点 #{hold_id}"
        if not hold["active"]:
            return f"第 {idx + 1} 步的岩点 {hold['name']} 已停用"
        if hold_id in seen:
            return f"岩点 {hold['name']} 在第 {idx + 1} 步重复出现"
        seen.add(hold_id)
    for i in range(1, len(seq_hold_ids)):
        d = euclidean(
            (holds[seq_hold_ids[i - 1]]["x"], holds[seq_hold_ids[i - 1]]["y"]),
            (holds[seq_hold_ids[i]]["x"], holds[seq_hold_ids[i]]["y"]),
        )
        if d > max_span + 1e-9:
            return (
                f"第 {i} 步到第 {i + 1} 步间距 {d:.2f} 超过跨距上限 {max_span:.2f}"
            )
    return None


def solve_trial(
    steps: List[dict],
    holds: Dict[int, dict],
    max_span: float,
) -> Optional[List[int]]:
    """回溯试排。steps 为 [{step_no, hold_id, candidate_ids:[...]}]（按步数有序）。

    返回可行的 hold_id 序列；无解返回 None。
    """
    fixed: List[Optional[int]] = []
    option_sets: List[List[int]] = []
    for st in steps:
        original = holds[st["hold_id"]]
        if original["active"]:
            # 规则 1：启用点原样保留
            fixed.append(st["hold_id"])
            option_sets.append([st["hold_id"]])
        else:
            fixed.append(None)
            # 规则 1 补充：替代点只能来自该步录入的备选点（启用状态）
            opts = [hid for hid in st["candidate_ids"] if holds[hid]["active"]]
            # 保持候选录入顺序，去重
            deduped: List[int] = []
            for hid in opts:
                if hid not in deduped:
                    deduped.append(hid)
            option_sets.append(deduped)

    # 固定点自身重复，直接无解
    fixed_used = [hid for hid in fixed if hid is not None]
    if len(set(fixed_used)) != len(fixed_used):
        return None

    result: List[int] = []

    def backtrack(i: int, used: set) -> bool:
        if i == len(option_sets):
            return True
        for hid in option_sets[i]:
            if hid in used:  # 规则 2：各步不能用同一个岩点
                continue
            if i > 0:
                prev = holds[result[i - 1]]
                cur = holds[hid]
                if euclidean((prev["x"], prev["y"]), (cur["x"], cur["y"])) > max_span + 1e-9:
                    continue  # 规则 3：相邻直线距离须在跨距内
            result.append(hid)
            used.add(hid)
            if backtrack(i + 1, used):
                return True
            used.remove(hid)
            result.pop()
        return False

    return result if backtrack(0, set()) else None
