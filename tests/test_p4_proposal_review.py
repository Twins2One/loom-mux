# -*- coding: utf-8 -*-
"""P4/D：提案自检（`loom/proposal_review.py`）的离线验收。

不联网：用一个可编程假后端喂模型输出，验四件事——
①一批卡只调**一次**模型；②拿不到思维链时仍只比正文（verdict 不含 no_reasoning）；
③自检失败 → `failed` 且**不抛**；④`review` 事件的键**刚好是白名单那 8 个**（T-18）。
"""
from __future__ import annotations

from loom import proposal_review as pr

CARDS = [
    {"id": "p-1", "slot": "外置大脑/设定集/x.md#代价", "content": "每用一次折损五年寿元"},
    {"id": "p-2", "slot": "外置大脑/设定集/x.md#限制", "content": "冷兵器无效"},
]


class _Fake:
    def __init__(self, reply=None, boom=None):
        self.reply = reply
        self.boom = boom
        self.calls: list[tuple] = []

    def complete(self, system, user, **kw):
        self.calls.append((system, user, kw))
        if self.boom:
            raise self.boom
        return self.reply


WHITELIST = {"t", "id", "verdict", "why", "model", "reasoning_chars", "truncated", "mode", "at"}


def test_一批卡只调一次且逐卡给结论():
    b = _Fake(reply='好的：\n[{"id":"p-1","verdict":"mismatch","why":"思考里是三年，卡里写五年"},'
                    '{"id":"p-2","verdict":"clean","why":""}]')
    evs = pr.review_proposals(CARDS, backend=b, reasoning="逆息的代价是折损三年寿元……",
                              said="我建议先记代价", author_text="帮我记一条",
                              mode="主动思考", ts="t1", model_name="fake-model")
    assert len(b.calls) == 1, "N 张卡必须合并成 1 次调用"
    assert [e["id"] for e in evs] == ["p-1", "p-2"]
    assert [e["verdict"] for e in evs] == ["mismatch", "clean"]
    assert evs[0]["why"] and "五年" in evs[0]["why"]
    assert evs[1]["why"] == ""
    # 白名单键集（多一个键 T-18 会红）
    for e in evs:
        assert set(e.keys()) == WHITELIST, set(e.keys()) - WHITELIST
    # reasoning 的字数进留痕，但不落内容
    assert evs[0]["reasoning_chars"] == len("逆息的代价是折损三年寿元……")
    assert evs[0]["truncated"] is False
    # prompt 里必须明令禁止摘抄
    sys_text, user_text, _kw = b.calls[0]
    assert "不要" in sys_text and "摘抄" in sys_text
    assert "JSON" in user_text


def test_没有思维链时只比正文_不产no_reasoning():
    b = _Fake(reply='[{"id":"p-1","verdict":"clean","why":""}]')
    evs = pr.review_proposals(CARDS[:1], backend=b, reasoning="", said="正文说记代价",
                              mode="主动思考", ts="t2", model_name="m")
    assert evs[0]["verdict"] in ("clean", "mismatch")     # 裁定 ⑤：绝不出现 no_reasoning
    assert evs[0]["verdict"] != "failed"
    assert evs[0]["reasoning_chars"] == 0
    assert "没有思维链" in b.calls[0][1]                  # prompt 里说明了这一点


def test_自检失败落failed且不抛():
    b = _Fake(boom=RuntimeError("model down"))
    evs = pr.review_proposals(CARDS, backend=b, reasoning="x", mode="主动思考", ts="t3")
    assert [e["verdict"] for e in evs] == ["failed", "failed"]
    assert all(e["why"] for e in evs)


def test_输出解析不了也落failed():
    b = _Fake(reply="我拒绝输出 JSON")
    evs = pr.review_proposals(CARDS, backend=b, reasoning="x", mode="默认", ts="t4")
    assert [e["verdict"] for e in evs] == ["failed", "failed"]
    assert all(set(e.keys()) == WHITELIST for e in evs)


def test_why超长被截到200():
    long_why = "不一致" * 200
    b = _Fake(reply='[{"id":"p-1","verdict":"mismatch","why":"%s"}]' % long_why)
    evs = pr.review_proposals(CARDS[:1], backend=b, reasoning="x", mode="默认", ts="t5")
    assert len(evs[0]["why"]) <= pr.WHY_MAX


def test_空卡列表不调模型():
    b = _Fake(reply="[]")
    assert pr.review_proposals([], backend=b) == []
    assert b.calls == []


def test_gate事件键在白名单内():
    ev = pr.gate_event(kind="skipped", mode="默认", round_no=1, need=2, advised=False,
                       skipped_by_author=True, text="你选择照提，已放行", ts="t6",
                       reason="auto_advance")
    assert set(ev.keys()) == {"t", "kind", "mode", "round", "need", "advised",
                              "skipped_by_author", "text", "at"}
    assert "auto_advance" in ev["text"]      # 留痕拼进 text，不新增键
