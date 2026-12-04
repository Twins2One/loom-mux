# -*- coding: utf-8 -*-
"""书房角色分支 · 覆盖率自查。

**这条哨兵的方向在 0.9.0-beta 翻了，原因写清楚免得下次有人把它改回去：**

- 立它的时候（W0/W1）是 2026-11 的评审结论「1483 全绿却漏掉 11 个实锤 = 书房角色分支**零覆盖**」，
  所以它断言的是**没有**任何既有测试引用书房角色分支的入口——那是"缺口证明"。
- 0.9.0-beta 期间书房角色分支被几批有意补上了覆盖（`test_task_*_night`、`test_6c_nav_gate`、
  `test_study_protocol_repair`、`test_p4_wiring`、`test_p7_study_card`、`test_p7_study_proposal_api`）。
  于是"零覆盖"这个前提**已经不成立**：继续保留原断言只会变成一场"谁加了覆盖就给它打叉"的
  打地鼠——每一批新测试都要往豁免集里跪着登记一次。
- 所以现在断言**反向**：书房角色分支必须**有**测试覆盖，而且覆盖文件必须带一句理由。
  谁把覆盖删了、或者新加一个匿名引用，这条会红。

（历史：这个文件原名 `test_0_既有测试面在补齐前没有任何文件引用书房角色分支的工具入口`。）
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent.parent

# 书房角色分支的三个关键入口
_NEEDLES = ("_toolset_for", "_ROLE_SETUPS", "tools_role=",
            "role='知识顾问'", 'role="知识顾问"',
            "role='语料分析师'", 'role="语料分析师"')

# 已登记的覆盖文件 → 它为什么算覆盖（空话不算，要说出测的是哪条链）
_REGISTERED = {
    "test_task_domains_night.py": "书房域任务持久化：以 role=知识顾问 走角色分支做集成样本",
    "test_task_recovery_night.py": "书房域任务恢复：同上",
    "test_6c_nav_gate.py": "真实 ask_route 双 worker 倒序完成",
    "test_6d_boundaries.py": "书房域边界",
    "test_6d_replay.py": "书房域重放",
    "test_study_protocol_repair.py": "角色工具的真实参数/失败/流式（协议修复专项）",
    "test_p4_wiring.py": "轮入口 via=书房 + 角色 + current_asker 三件套",
    "test_p7_study_card.py": "书房出卡链后端半批（提教材 / 守卫 / 透传 / 事件落盘）",
    "test_p7_study_proposal_api.py": "书房确认端点（G-3c）与唯一写入口",
    "test_p6_draft_layer.py": "初稿层（G-2）：可见性闸 / 独立索引 / 初稿检索的角色门 / 取稿落初稿",
    "test_p8_xiuchugao.py": "修初稿（P8）：角色工具面（_ROLE_TOOLS/_toolset_for）+ 只在书房 + 出卡不写盘 + 落库留乱码原件",
}


def _hits(path: Path) -> str:
    text = path.read_text(encoding="utf-8", errors="replace")
    for needle in _NEEDLES:
        if needle in text:
            return needle
    return ""


def test_0_书房角色分支必须有测试覆盖():
    """结构断言：至少 3 份 testing 文件真引用书房角色分支入口，且都在登记表里。"""
    found: dict[str, str] = {}
    for f in sorted(TESTS_DIR.rglob("test_*.py")):
        if f.resolve().parent.name == "study_roles":
            continue
        needle = _hits(f)
        if needle:
            found[f.name] = needle

    assert len(found) >= 3, (
        "书房角色分支又变成没人测了：只有 %d 份测试引用它的入口（%s）。"
        "这正是 W0 判过的「假绿」形态。" % (len(found), sorted(found)))
    unregistered = sorted(set(found) - set(_REGISTERED))
    assert not unregistered, (
        "这些测试引用了书房角色分支入口但没登记理由：%s。"
        "请往 _REGISTERED 里加一行「文件 → 测的是哪条链」，别只是加进白名单。" % unregistered)


def test_0b_登记表里的文件都还在():
    """登记了一份已经不存在的文件 = 覆盖悄悄丢了，同样要红。"""
    missing = [n for n in _REGISTERED if not (TESTS_DIR / n).is_file()
               and not list(TESTS_DIR.rglob(n))]
    assert not missing, f"这些登记过的覆盖文件不见了：{missing}"
