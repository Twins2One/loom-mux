# -*- coding: utf-8 -*-
"""P4 接线验收：商讨门槛真的挡在 `run_tool` 里、`_side` 真的没漏进 jsonl、自检真的是异步。

`test_p4_gate_words_and_trace.py` 钉的是**离线零件**（词表 / 纯判定 / 压缩桶）；
这里钉的是**接线**——零件装到工具和两条通道上之后还成立：
1. 默认档第一轮：`提设定` 被拦 → 回的是 `result`（不是 `proposal`），并且落了一条 `gate`；
2. 拦下来的 `_side` **不许**留在落盘事件里（§5 白名单，T-18）；
3. 落库后自动续轮（无 user 事件）**放行**且留痕 `auto_advance`；
4. 议事轮跳过门槛（每角色只跑一轮，等不到第三个来回）；
5. 自检异步：卡已上屏后由后台线程补 `review`，判不过**不拦**；拿不到模型时落 `failed`；
6. 领航员通道现在真的调了 `collab.begin_turn` ⇒ 卡上带「角色」（H-2 以前只能靠前端猜）。
"""
from __future__ import annotations

import json
import time

import pytest

from conftest import ScriptedBackend

from loom import action_gate, agent_chat, collab, partner, partner_store, partner_tools
from loom import proposal_review

_SLOT = "外置大脑/设定集/50-自定义/测试-新项.md"
_REVIEW_KEYS = {"t", "id", "verdict", "why", "model", "reasoning_chars", "truncated", "mode", "at"}
_GATE_KEYS = {"t", "kind", "mode", "round", "need", "advised", "skipped_by_author", "text", "at"}


def _tishe_reply(slot: str = _SLOT) -> str:
    return f"我提一张卡。\n用:提设定\n落点:{slot}\n内容:逆息的代价是折损三年寿元"


def _modes(**kw):
    """本轮上下文（真机由轮入口设；这里直接设，避免摸开发机的 prefs.json）。"""
    action_gate.begin_turn(role=kw.pop("role", "领航员"), via=kw.pop("via", ""), **kw)


# ── 1/2/3/4：门槛在通道里真的生效 ────────────────────────────────────────────
def test_默认档第一轮被拦_只回结果并落一条gate(project, set_mode):
    set_mode("默认")
    evs: list = []
    be = ScriptedBackend([_tishe_reply(), "那我先问一句：代价要几重？"])
    partner.run_turn(project, "定个设定", be, emit=evs.append, ts="t-g1")

    kinds = [e["t"] for e in evs]
    assert "proposal" not in kinds, kinds
    gate = next(e for e in evs if e["t"] == "gate")
    assert gate["kind"] == "proposal_blocked"
    assert gate["round"] == 1 and gate["need"] == 2
    # 被拦时回给模型的是「先别出卡」的人话，模型据此改口（下一轮就不一样了）
    res = next(e for e in evs if e["t"] == "result")
    assert "先别出卡" in res["text"]
    # **白名单**：gate 只许有这 8 个键 + t
    assert set(gate) == _GATE_KEYS | {"ts"}


def test_side不许进jsonl(project, quiet_mode):
    """§4.5-5 / T-18：`_side` 是**带给调用方**的，落盘前必须摘掉。"""
    be = ScriptedBackend([_tishe_reply(), "CLEAN"])
    partner.run_turn(project, "定个设定", be, emit=lambda e: None, ts="t-side")

    saved = partner_store.read_events(project)
    assert saved, "什么都没落盘，这条用例失去意义"
    assert not [e for e in saved if "_side" in e], "`_side` 漏进了 jsonl（白名单失效）"
    assert any(e.get("t") == "proposal" for e in saved)


def test_安静档一轮就放行且不落gate(project, quiet_mode):
    evs: list = []
    be = ScriptedBackend([_tishe_reply(), "CLEAN"])
    partner.run_turn(project, "定个设定", be, emit=evs.append, ts="t-q")

    kinds = [e["t"] for e in evs]
    assert kinds.count("proposal") == 1, kinds
    assert "gate" not in kinds, "正常放行不该落 gate（那会把留痕变成噪声）"


def test_主动思考档_作者催卡先劝告再放行(project, set_mode):
    set_mode("主动思考")
    evs: list = []
    # 第 1 条被劝告拦下 → 模型同轮又提一次（它没听话，正是"同轮第二次放行"要兜的情形）
    be = ScriptedBackend([_tishe_reply(), _tishe_reply(), "CLEAN"])
    partner.run_turn(project, "给我一张卡", be, emit=evs.append, ts="t-adv")

    gates = [e for e in evs if e["t"] == "gate"]
    # T-8：一轮两次提卡 → 第一次被拒（无 proposal）、第二次 proposal；**gate 仅一条**
    assert len(gates) == 1, [g.get("kind") for g in gates]
    assert gates[0]["kind"] == "proposal_blocked" and gates[0]["advised"] is True
    # 同轮第二次被拒 → 放行（§4.5-3「同轮第二次直接放行」），且**不再留 gate 噪声**
    assert [e["t"] for e in evs].count("proposal") == 1


def test_劝告过之后作者仍要卡就放行并留痕(project, set_mode):
    set_mode("主动思考")
    # 上一段已经劝过一次
    partner_store.append_event(project, {"t": "proposal", "id": "p-old", "slot": _SLOT,
                                         "content": "旧卡"})
    partner_store.append_event(project, {"t": "gate", "kind": "proposal_blocked",
                                         "mode": "主动思考", "round": 1, "need": 3,
                                         "advised": True, "skipped_by_author": False,
                                         "text": "先聊聊", "at": "x"})
    evs: list = []
    be = ScriptedBackend([_tishe_reply(), "CLEAN"])
    partner.run_turn(project, "就按你说的办", be, emit=evs.append, ts="t-skip")

    kinds = [e["t"] for e in evs]
    assert kinds.count("proposal") == 1, kinds
    gate = next(e for e in evs if e["t"] == "gate")
    assert gate["kind"] == "skipped" and gate["skipped_by_author"] is True


def test_落库后自动续轮放行并留痕(project, set_mode):
    """§4.5-2 例外二：空 text + 末事件 confirm = 作者点落库点出来的那一轮。"""
    set_mode("默认")
    partner_store.append_event(project, {"t": "user", "text": "定个设定"})
    partner_store.append_event(project, {"t": "confirm", "id": "p-1", "slot": _SLOT})

    evs: list = []
    be = ScriptedBackend([_tishe_reply(), "CLEAN"])
    partner.run_turn(project, "", be, emit=evs.append, ts="t-auto")

    kinds = [e["t"] for e in evs]
    assert kinds.count("user") == 0, "自动续轮不该伪造 user 气泡"
    assert kinds.count("proposal") == 1, kinds
    gate = next(e for e in evs if e["t"] == "gate")
    assert gate["kind"] == "skipped"
    assert "auto_advance" in gate["text"], "放行必须留痕，否则事后分不清是没拦还是放行"


def test_议事跳过门槛(project, set_mode):
    """议事：每角色只跑一轮，等不到第三个来回 ⇒ 不设门槛、也不留 gate 噪声。"""
    set_mode("主动思考")
    evs: list = []
    be = ScriptedBackend([_tishe_reply(), "CLEAN"])
    agent_chat.run_turn(project, "设定师", "议一议这条设定", be,
                        emit=evs.append, ts="t-ys", extra={"via": "议事", "panel": 1})

    kinds = [e["t"] for e in evs]
    assert kinds.count("proposal") == 1, kinds
    assert "gate" not in kinds, kinds


# ── 5：自检异步 ─────────────────────────────────────────────────────────────
class _ReviewBackend:
    def __init__(self, reply: str = "", boom: bool = False) -> None:
        self.reply, self.boom, self.calls = reply, boom, 0

    def complete(self, system, user, **kw):
        self.calls += 1
        if self.boom:
            raise RuntimeError("端点挂了")
        return self.reply


def test_自检后台线程跑完补review(mismatch=True):
    cards = [{"id": "p-1", "slot": _SLOT, "content": "代价是五年寿元"}]
    be = _ReviewBackend(json.dumps([{"id": "p-1", "verdict": "mismatch",
                                     "why": "思考里说三年、卡里写五年"}], ensure_ascii=False))
    evs: list = []
    t = proposal_review.spawn(cards, emit=evs.append, backend=be, reasoning="折损三年寿元",
                              said="我提一张卡", author_text="定个设定",
                              mode="主动思考", ts="t-rv")
    assert t is not None, "给了 backend 就该真起线程"
    t.join(10)
    assert len(evs) == 1
    ev = evs[0]
    assert ev["verdict"] == "mismatch" and ev["id"] == "p-1"
    assert ev["reasoning_chars"] > 0 and ev["truncated"] is False
    assert set(ev) == _REVIEW_KEYS, set(ev) ^ _REVIEW_KEYS


def test_自检没思维链也只比正文且不留no_reasoning():
    cards = [{"id": "p-2", "slot": _SLOT, "content": "代价是五年寿元"}]
    be = _ReviewBackend(json.dumps([{"id": "p-2", "verdict": "clean", "why": ""}]))
    evs: list = []
    proposal_review.spawn(cards, emit=evs.append, backend=be, reasoning="", said="正文",
                          author_text="来", mode="默认", ts="t-rv2").join(10)
    assert evs[0]["verdict"] == "clean"
    assert evs[0]["reasoning_chars"] == 0          # 记录口径要留：这张卡是"只比正文"判的
    assert "没有思维链" not in evs[0]["why"]        # 裁定 ⑤：不做提示


def test_自检失败也留一条failed():
    cards = [{"id": "p-3", "slot": _SLOT, "content": "x"}]
    evs: list = []
    proposal_review.spawn(cards, emit=evs.append, backend=_ReviewBackend(boom=True),
                          reasoning="", said="", author_text="", mode="默认",
                          ts="t-rv3").join(10)
    assert evs[0]["verdict"] == "failed", "「没查」与「查了没问题」必须可区分"
    assert set(evs[0]) == _REVIEW_KEYS


def test_自检在没有backend的测试进程里不起线程():
    """测试进程默认不自检（否则每跑一轮对话就朝真端点发一次请求——这个坑踩过）。"""
    try:
        assert proposal_review.spawn([{"id": "p", "slot": "", "content": "x"}],
                                     emit=lambda e: None) is None
    finally:
        pass


def test_自检_N张卡只调一次模型():
    cards = [{"id": "p-a", "slot": _SLOT, "content": "甲"}, {"id": "p-b", "slot": _SLOT, "content": "乙"}]
    be = _ReviewBackend(json.dumps([{"id": "p-a", "verdict": "clean", "why": ""},
                                    {"id": "p-b", "verdict": "mismatch", "why": "漏了代价"}]))
    evs: list = []
    proposal_review.spawn(cards, emit=evs.append, backend=be, reasoning="r", said="s",
                          author_text="", mode="默认", ts="t").join(10)
    assert be.calls == 1, f"合并成一次调用被破了：{be.calls}"
    assert [e["id"] for e in evs] == ["p-a", "p-b"]


# ── 6：通道补上的真实缺口 ────────────────────────────────────────────────────
def test_领航员出的卡带角色(project, quiet_mode):
    evs: list = []
    be = ScriptedBackend([_tishe_reply(), "CLEAN"])
    partner.run_turn(project, "定个设定", be, emit=evs.append, ts="t-role")
    prop = next(e for e in evs if e["t"] == "proposal")
    assert prop.get("角色") == "领航员", "领航员通道从不调 collab.begin_turn 的老缺口复活了"


def test_书房轮入口设via与角色(monkeypatch):
    from loom.study import ask as study_ask
    action_gate.reset()
    seen: dict = {}
    real = study_ask._toolset_for

    def _spy(role=""):
        seen.update(action_gate.current())
        seen["asker"] = collab.current_asker()
        return real(role)

    monkeypatch.setattr(study_ask, "_toolset_for", _spy)
    study_ask._chat_with_tools(_ReviewBackend("直接回答"), "sys", "usr", lambda e: None,
                              "t-st", tools_role="知识顾问", author_text="帮我搜一下初稿")
    assert seen.get("via") == "书房", seen
    assert seen.get("role") == "知识顾问", seen
    assert seen.get("asker") == "知识顾问", "角色门（知识顾问才搜得到初稿）靠这个才成立"
    action_gate.reset()


# ── 零件级：纯函数钉死（不碰盘、不碰模型）────────────────────────────────────
def test_rounds_by_author_只数作者且不数本轮():
    evs = [{"t": "proposal"}, {"t": "user", "text": "a"}, {"t": "assistant", "text": "b"},
           {"t": "user", "text": "c"}]
    # 本段（proposal 之后）有两条 user，但最后一条是**本轮**作者刚说的话 ⇒ 已完成 1 轮
    assert action_gate.rounds_by_author(evs) == 1
    assert action_gate.rounds_by_author(evs, skip_current=False) == 2
    # via 不同的不算：书房提问不该被算成智库的商讨轮
    evs2 = [{"t": "user", "via": "书房", "text": "x"}, {"t": "user", "text": "y"}]
    assert action_gate.rounds_by_author(evs2, "") == 0
    # 界碑前的更不算
    evs3 = [{"t": "user"}, {"t": "user"}, {"t": "confirm"}, {"t": "user"}]
    assert action_gate.rounds_by_author(evs3) == 0


def test_没有轮上下文就不判门槛():
    """直接调工具（CLI/脚本/夹具）没有"这一轮谈了几回"这回事，硬套门槛会把它挡死。"""
    action_gate.reset()
    assert action_gate.started() is False


def test_split_side_形状():
    ev, side = partner_tools.split_side({"t": "proposal", "id": "p", "_side": [{"t": "gate"}]})
    assert "_side" not in ev and side == [{"t": "gate"}]
    ev2, side2 = partner_tools.split_side({"t": "result", "text": "x"})
    assert ev2 == {"t": "result", "text": "x"} and side2 == []
    assert partner_tools.split_side("坏数据") == ("坏数据", [])
    assert partner_tools.split_side({"t": "x", "_side": "不是列表"}) == ({"t": "x"}, [])


def test_判不过也不拦落库(project, quiet_mode):
    """裁定 ③：自检是旁路——它只能挂提示，永远不许拦作者点卡。"""
    evs: list = []
    be = ScriptedBackend([_tishe_reply(), "CLEAN"])
    partner.run_turn(project, "定个设定", be, emit=evs.append, ts="t-nb")
    prop = next(e for e in evs if e["t"] == "proposal")
    assert prop["review_pending"] is True, "卡上要先有「待自检」标记，结论后到"
    assert prop.get("id"), "前端按 id 反查挂 review"
