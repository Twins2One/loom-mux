# -*- coding: utf-8 -*-
"""`问同事` 的两处病：**权限太宽** + **引导太靠后**（2026-11-24，提示词优化 `(b)` 第一块）。

外部 AI 对「零调用 ≠ 不需要」提出的第三个情形是：「引导太靠后 + 权限太宽」。
这轮把它两位分别钉住：

## 一、权限太宽（`consult()` 的校验）

原来那一行是 `target not in COLLEAGUES.get(asker) **and** target not in _ALL_ROLES`
—— `and` 在这里是 `or` 语义：**表内命中放行，全集里的任何人都也放行**。
⇒ `COLLEAGUES` 那张「顺手同事」表在校验上**完全不起作用**，
实测大纲师问 写手/润色师/市场分析师/领航员/自己 **全部通过**。

现在改成真白名单。**关键点：拒绝发生在 `backend.complete` 之前**，
所以问错人**不烧钱**——这是本文档里唯一能被"钱"验证的断言。

## 二、引导太靠后（`agent_chat.run_turn` 的拼装序）

原序里 `collab.instruction` 是第 6/7 块、起始于 system 的 55~56%，
**后面还压着 2269 字符的工具契约**——既不在开头也不在结尾。
现在前移到 `proactive` 之后（第 4 块）。
"""
from __future__ import annotations

import pytest

from loom import agent_chat, collab, partner_tools as pt
from loom.agents import load_agent


class _CountingBackend:
    """数调用次数。**权限校验必须在它被调用之前就失败**，所以次数恒为 0。"""

    def __init__(self):
        self.calls = 0

    def complete(self, system, user, *, max_chars=None, on_chunk=None):
        self.calls += 1
        return "意见一句。"


# ── 一、权限收窄 ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("target", [
    "写手", "润色师", "章节细纲师", "章节设定师", "章节分镜师", "责任编辑", "领航员",
])
def test_不在顺手同事表里的人会被拒(target):
    """这些角色在 `_ALL_ROLES` 全集里，但不在大纲师的 `COLLEAGUES` 里。

    改前：**全部放行**（`and` 语义）。这条测试就是那次收窄的护栏。
    """
    assert target in collab._ALL_ROLES, "前提：它在全集里，否则测不出任何东西"
    assert not collab.can_consult("大纲师", target)


defer = []


def test_问你自己的也被拒():
    """原来连「大纲师 → 大纲师」都能过。自己问自己 = 白花一次调用。"""
    assert not collab.can_consult("大纲师", "大纲师")


def test_表里的人放行():
    pairs = dict(collab.COLLEAGUES["大纲师"])
    for name in pairs:
        assert collab.can_consult("大纲师", name)


def test_没有同事的角色一个都问不了():
    """写手等流水线角色本来就没有 `COLLEAGUES` ⇒ 以前能问 17 人，现在 0 人。"""
    for target in collab._ALL_ROLES:
        assert not collab.can_consult("写手", target), target


def test_拒绝发生在模型调用之前_不烧钱(project):
    """**这是本轮最要紧的一条**：问错人必须是零成本的。

    如果校验放在 `complete()` 之后（或只在提示词里说"别问别人"），
    那么每问错一次就白烧一次调用 —— 而且作者看不见钱花在哪。
    """
    be = _CountingBackend()
    collab.begin_turn("大纲师")
    with pytest.raises(ValueError):
        collab.consult("大纲师", "写手", "这段怎么写", root=project, backend=be)
    assert be.calls == 0, f"问错人却发了 {be.calls} 次模型调用"


def test_拒绝时说清可以问谁(project):
    """拒了不告诉它该问谁，下一轮它还会乱试 —— 错误文案必须带名单。"""
    collab.begin_turn("大纲师")
    with pytest.raises(ValueError) as ei:
        collab.consult("大纲师", "写手", "x", root=project, backend=_CountingBackend())
    msg = str(ei.value)
    assert "情绪节奏设计师" in msg and "战斗设计师" in msg, msg


def test_工具可见范围与同事表同源_不再有看得见却没同事的人():
    """**加人没跟**那个家族的第 N 个成员：工具对谁可见（roles）与谁能问（COLLEAGUES）
    曾经是两处独立维护的名单。

    改前：7 个角色（写手/润色师/六棒/领航员）**看得见**这个工具、调了**必然失败**
    —— 等于每轮都在教模型去点一个注定报错的按钮。
    """
    assert set(pt.REGISTRY["问同事"].roles) == set(collab.COLLEAGUES)
    for role in sorted(collab._ALL_ROLES) + ["领航员"]:
        if role not in collab.COLLEAGUES:
            assert "问同事" not in pt.visible_tools(role), role


# ── 二、引导位置 ─────────────────────────────────────────────────────────────

def _capture_system(project, role: str, text: str) -> str:
    """抓一轮真实 `run_turn` 拼出来的 system（不走网络）。

    用 `protocol="text"` —— 走文本协议路径才会拼**工具契约**段（FC 下由 schema 描述、
    不占 prompt，那样就测不出"被契约压住"这件事）。
    """
    from conftest import FakeBackend

    seen: list[str] = []

    def _responder(system, user):
        seen.append(system)
        return "好。"

    agent_chat.run_turn(project, role, text, FakeBackend(_responder),
                        emit=lambda e: None, ts="t-consult", protocol="text")
    assert seen, "没抓到 system"
    return seen[0]


def test_顺手同事段排在前置引导之后_工具契约之前(project):
    """位置断言，不靠"感觉更靠前"：

    ① 它必须在 `proactive` 之后（proactive 说"还缺信息就把该问的问出来"，
       问同事正是那条路；原来中间还隔着 advice/deliberate 两段）。
    ② 它必须在**工具契约**之前 —— 契约是全 system 最长的块（2267 字符），
       排它后面等于被埋掉。
    """
    sys_txt = _capture_system(project, "大纲师", "把这一卷的节奏理一遍")
    mark = "## 你的顺手同事"
    assert mark in sys_txt, "引导段没注入"
    i_mark = sys_txt.index(mark)
    i_pro = sys_txt.index("## 你的工作方式（主动权在你这边）")
    i_tools = sys_txt.index("## Tools（")
    assert i_pro < i_mark < i_tools, f"顺序不对: proactive@{i_pro} / 同事@{i_mark} / 契约@{i_tools}"


def test_顺手同事段不再被工具契约压住(project):
    """改前它起始于 system 的 55~56%、后面压着 2269 字符。现在前面的内容必须比后面短。"""
    sys_txt = _capture_system(project, "大纲师", "理一遍节奏")
    i_mark = sys_txt.index("## 你的顺手同事")
    before, after = i_mark, len(sys_txt) - i_mark
    assert before < after, f"引导段还在后半段: 前面 {before} 字符 / 后面 {after} 字符"


def test_卡住的判据是可执行的(project):
    """原来只有「别自己硬猜」「真的卡住时用」——没有判定标准。

    现在给出四条可对照的条件（第四条是**裁决权**那一类），至少要点出其中三条的关键词，
    否则模型仍然不知道"什么时候才算卡住"。
    """
    txt = collab.instruction("大纲师")
    assert "什么叫该问" in txt
    for kw in ("下判断", "替别人拍板", "推了两遍", "终审不归你"):
        assert kw in txt, kw
    # 反向也要写清：不该问时别问 —— 否则它会把"三条判据"读成"每轮都得问"
    assert "不该问时别问" in txt


def test_判据不是每轮都必须问(project):
    """边界：这是**机会**不是义务。把「必须问」写进去 = 每轮多花一次模型调用的钱。"""
    txt = collab.instruction("大纲师")
    for bad in ("你必须每轮问", "每轮都要问同事", "必须调用问同事"):
        assert bad not in txt, bad


# ── 三、同批补的另一个"加人没跟" ─────────────────────────────────────────────

def test_市场分析师也有顺手同事了():
    """2026-11-06 就进了议事厅 8 人，但 `COLLEAGUES` 一直没它 ⇒ 议事厅名册给它显示
    「常一起议事的:—」。而 `编辑总监.md` 明写「你判生死，市场分析师管打法」——
    提示词指了门，表里却没有这条边。"""
    assert "市场分析师" in collab.COLLEAGUES
    assert collab.can_consult("市场分析师", "编辑总监")


def test_议事厅名册不再有孤儿():
    """`_roster_text()` 里任何一行显示「—」都等于告诉模型"这个人没有同事"。"""
    from loom import roundtable

    txt = roundtable._roster_text()
    assert txt.count("—") == 0, txt
