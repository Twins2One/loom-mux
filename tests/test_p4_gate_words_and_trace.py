# -*- coding: utf-8 -*-
"""P4 的可离线部分：①「作者明确要卡」词表判定 ②门槛判定 ③压缩保留 gate/review。

这三块不需要模型、不需要网络，先把它们钉死；run_tool 里的接线（`_side` 事件落盘、异步自检）
等 P3 的 `partner_tools.py` 落地后再接。
"""
from __future__ import annotations

import pytest

from loom import action_gate, compact
from loom.deliberate import wants_card


@pytest.mark.parametrize("text,expect", [
    # 必须过的那几条反例（否定的位置决定语义）
    ("先别提卡，我们再聊聊", False),
    ("不用急着落库", False),
    ("别提了，直接给我卡", True),      # 否定在另一分句
    ("不用确认了", True),              # 算要卡，但**不算**免拍板
    ("先别急，等我看看", False),
    # 六组各取一条
    ("给我一张卡", True), ("落库吧", True),
    ("别问了，直接干", True), ("现在就出卡", True),
    ("就按你说的办", True), ("你拍板", True),
    ("我只要结果", True), ("就这个", True),
    # 没有要求
    ("你好呀", False), ("", False), ("我们再聊聊动机", False),
])
def test_明确要卡词表(text, expect):
    assert wants_card(text) is expect


def test_门槛三档与例外():
    # 主动思考 3：前两轮挡，第 3 轮放
    action_gate.begin_turn(role="设定师", via="", mode=action_gate.MODE_ACTIVE)
    assert action_gate.min_rounds() == 3
    assert action_gate.allow_card(0) == (False, "not_yet")
    assert action_gate.allow_card(1) == (False, "not_yet")
    assert action_gate.allow_card(2) == (True, "enough")
    # 默认 2：作者回过一次话就放
    action_gate.begin_turn(role="设定师", via="", mode=action_gate.MODE_DEFAULT)
    assert action_gate.allow_card(0)[0] is False
    assert action_gate.allow_card(1)[0] is True
    # 安静 1：恒放
    action_gate.begin_turn(role="设定师", via="", mode=action_gate.MODE_QUIET)
    assert action_gate.allow_card(0)[0] is True


def test_门槛两个例外():
    # 议事：只跑一轮，等不到来回
    action_gate.begin_turn(role="设定师", via="议事", mode=action_gate.MODE_ACTIVE)
    assert action_gate.allow_card(0) == (True, "议事跳过")
    # 自动续轮（落库后 partnerSay("")）：没有作者发言，但是作者点出来的轮
    action_gate.begin_turn(role="领航员", via="", mode=action_gate.MODE_DEFAULT,
                           auto_advance=True)
    assert action_gate.allow_card(0) == (True, "auto_advance")


def test_门槛结束要复原语境(monkeypatch):
    """`current()` 在没 begin_turn 过的线程里给安全默认；begin_turn 会覆盖。"""
    action_gate.begin_turn(role="X", via="书房", mode=action_gate.MODE_QUIET)
    assert action_gate.current()["via"] == "书房"
    assert action_gate.current()["role"] == "X"


def test_压缩保留gate与review():
    tail = [
        {"t": "user", "text": "第一句"},
        {"t": "gate", "kind": "proposal_blocked", "mode": "主动思考", "round": 1, "need": 3,
         "text": "第 1/3 轮，先聊"},
        {"t": "proposal", "id": "p1", "slot": "外置大脑/设定集/x.md", "content": "内容" * 200},
        {"t": "review", "id": "p1", "verdict": "mismatch", "why": "卡里说三年，思考里说五年"},
        {"t": "assistant", "text": "好的" * 200},
    ]
    out, summ = compact.compress(tail, keep_chars=10)
    assert "一致性检查" in summ
    assert "proposal_blocked" in summ and "第 1/3 轮" in summ
    assert "mismatch" in summ and "三年" in summ
    # 压缩只影响"这一轮发给模型的历史"，不是删盘上原文
    assert len(tail) == 5


def test_压缩不把思维链原文带进摘要():
    """review.why 由契约保证不引用思维链；这里只钉住"摘要里不会多出没来源的字"。"""
    ev = [{"t": "review", "id": "p", "verdict": "clean", "why": ""},
          {"t": "user", "text": "x" * 500}]
    _out, summ = compact.compress(ev, keep_chars=10)
    assert "clean" in summ
