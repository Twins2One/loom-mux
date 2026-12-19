# -*- coding: utf-8 -*-
"""P7-G3c 验收：书房确认端点 `POST /api/study/proposal/confirm`。

这条链的每一个错误码都对作者有不同含义，所以逐个钉死：
- 200：卡落成 `教材/<科目>/<册>.md`（带 `状态: 概要待扩写`）或 `素材/<科目>/<标题>.md`；
- 404 `proposal_gone`：卡不在了——**文案里不许出现「已过期」**（0.8.13 的用词禁令）；
- 400 `slot_out_of_scope`：落点不在 `教材/` `素材/` 之下；
- 409 `library_busy`：知识库被别的写任务占着（互斥，不是 bug）；
- 409 `slot_exists`：同名教材已有**手写**正文，**不许覆盖**（换册名再点）；
- 500 `write_failed`：写盘失败。

另外两条隐性要求：**不调模型**（毫秒级），以及确认事件带 `via:"书房"` 落进
`知识库/.伙伴对话/agent-<角色>.jsonl`（否则「待拍板」角标永远摘不掉）。
"""
from __future__ import annotations

import json

import pytest

from loom import agent_chat, partner_store
from loom.study import library_root
from loom.study import __init__ as _pkg  # noqa: F401 - 确保包已加载
import loom.study as study
from loom.study import proposal as proposal_mod

_SLOT = "教材/心理学/认知偏差.md"


def _seed_card(pid="p-书房-1", slot=_SLOT, content="概要正文", role="知识顾问", **extra):
    ev = {"t": "proposal", "id": pid, "slot": slot, "content": content,
          "via": "书房", "conversation_id": "默认", "review_pending": True}
    ev.update(extra)
    if role:
        ev["角色"] = role
    agent_chat._append_event(library_root(), role or "知识顾问", ev)
    return ev


def _post(**kw):
    return study.proposal_confirm_ep(study.ProposalConfirmBody(**kw))


def _body(resp) -> dict:
    if isinstance(resp, dict):
        return resp
    return json.loads(resp.body.decode("utf-8"))


def test_教材落库成功且带状态标记():
    _seed_card()
    resp = _post(proposal_id="p-书房-1")
    out = _body(resp)
    assert out["ok"] is True and out["kind"] == "教材", out
    p = library_root() / _SLOT
    assert p.is_file()
    text = p.read_text(encoding="utf-8")
    assert "状态: 概要待扩写" in text and "概要正文" in text
    # 「不写作者的初稿标签」
    assert "标签: 初稿" not in text
    # 确认事件落在知识库根、带 via=书房
    evs = agent_chat.history(library_root(), "知识顾问")
    conf = [e for e in evs if e["t"] == "confirm"]
    assert conf and conf[-1]["id"] == "p-书房-1" and conf[-1]["via"] == "书房"
    # 卡片从此不再「待拍板」
    assert "p-书房-1" not in {c["id"] for c in partner_store.pending_proposals(library_root())}


def test_素材落库走素材层():
    _seed_card(pid="p-书房-2", slot="素材/心理学/锚定效应.md", content="素材正文")
    out = _body(_post(proposal_id="p-书房-2"))
    assert out["ok"] is True and out["kind"] == "素材"
    p = library_root() / "素材" / "心理学" / "锚定效应.md"
    assert p.is_file() and "素材正文" in p.read_text(encoding="utf-8")


def test_卡不在了说不在_不说已过期():
    resp = _post(proposal_id="p-不存在")
    assert getattr(resp, "status_code", 200) == 404
    out = _body(resp)
    assert out["code"] == "proposal_gone"
    assert "已过期" not in out["message"]
    assert "不在了" in out["message"]


def test_落点越界被拒():
    _seed_card(pid="p-书房-3", slot="设定集/世界/规则.md")
    resp = _post(proposal_id="p-书房-3")
    assert getattr(resp, "status_code", 200) == 400
    out = _body(resp)
    assert out["code"] == "slot_out_of_scope"
    assert not (library_root() / "设定集").exists()


def test_作者换过的落点优先():
    _seed_card(pid="p-书房-4", slot="教材/心理学/旧名.md")
    out = _body(_post(proposal_id="p-书房-4", slot="教材/心理学/新名.md"))
    assert out["ok"] is True
    assert (library_root() / "教材" / "心理学" / "新名.md").is_file()
    assert not (library_root() / "教材" / "心理学" / "旧名.md").exists()


def test_作者改过的正文优先():
    _seed_card(pid="p-书房-5", content="模型原稿")
    out = _body(_post(proposal_id="p-书房-5", content="作者改过的版本"))
    assert out["ok"] is True
    assert "作者改过的版本" in (library_root() / _SLOT).read_text(encoding="utf-8")


def test_手写教材不被覆盖():
    p = library_root() / _SLOT
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("# 认知偏差\n\n我自己写的正文，别动。\n", encoding="utf-8")
    _seed_card(pid="p-书房-6")
    resp = _post(proposal_id="p-书房-6")
    assert getattr(resp, "status_code", 200) == 409
    out = _body(resp)
    assert out["code"] == "slot_exists"
    assert "别动" in p.read_text(encoding="utf-8"), "手写正文被覆盖了"


def test_重复落同一张卡是幂等的():
    """我们自己写的概要被再次落卡覆盖——重试不该变成「文件已存在」的错误。"""
    _seed_card(pid="p-书房-7", content="第一版概要")
    assert _body(_post(proposal_id="p-书房-7"))["ok"] is True
    _seed_card(pid="p-书房-8", content="第二版概要")
    out = _body(_post(proposal_id="p-书房-8"))
    assert out["ok"] is True, out
    assert "第二版概要" in (library_root() / _SLOT).read_text(encoding="utf-8")


def test_知识库忙回409():
    from loom import usecases
    _seed_card(pid="p-书房-9")
    held = usecases.try_lock(library_root())
    assert held is not None
    try:
        resp = _post(proposal_id="p-书房-9")
        assert getattr(resp, "status_code", 200) == 409
        assert _body(resp)["code"] == "library_busy"
    finally:
        held.release()


def test_落库全程不调模型(monkeypatch):
    """毫秒级不是形容词：这条路上一旦有人加了模型调用，这条就会红。"""
    called: list = []

    def _boom(*a, **kw):
        called.append(a)
        raise AssertionError("落库不该调模型")

    from loom import backends
    monkeypatch.setattr(backends, "get_backend", _boom)
    _seed_card(pid="p-书房-10")
    assert _body(_post(proposal_id="p-书房-10"))["ok"] is True
    assert called == []


@pytest.mark.parametrize("slot", [
    "教材/../外面.md", "C:/教材/心理/册.md", "/教材/心理/册.md", "教材/只有一级.md",
    "设定集/心理/册.md", "",
])
def test_落点归一化拒绝这些(slot):
    assert proposal_mod.normalize_slot(slot) is None


# ── 核心运行只读复核提的四条 P2（07:0x 全数采纳并钉住）──────────────────────
def test_素材重复落同一张卡不产生第二份():
    """素材的落盘器是"重名加后缀"，不查重就会落出 `笔记(2).md` 并多记一条 confirm。"""
    _seed_card(pid="p-书房-dup", slot="素材/心理学/不重复.md", content="正文")
    first = _body(_post(proposal_id="p-书房-dup"))
    assert first["ok"] is True and first.get("已确认") is not True
    second = _body(_post(proposal_id="p-书房-dup"))
    assert second["ok"] is True and second.get("已确认") is True
    assert second["path"] == first["path"]
    hits = list((library_root() / "素材").rglob("不重复*.md"))
    assert len(hits) == 1, f"重复落出了第二份：{hits}"
    confs = [e for e in agent_chat.history(library_root(), "知识顾问")
             if e.get("t") == "confirm" and e.get("id") == "p-书房-dup"]
    assert len(confs) == 1, f"confirm 事件落了 {len(confs)} 条"


def test_确认事件一定带会话号():
    """缺 conversation_id 的话，按 via+会话号过滤的回读会把这条 confirm 漏掉（卡一直显示待落库）。"""
    _seed_card(pid="p-书房-cid", slot="教材/心理学/带会话.md", content="正文")
    out = _body(_post(proposal_id="p-书房-cid"))
    assert out["ok"] is True
    conf = [e for e in agent_chat.history(library_root(), "知识顾问")
            if e.get("t") == "confirm" and e.get("id") == "p-书房-cid"][-1]
    assert conf.get("conversation_id") == "默认", conf


def test_落点类别与真实首段必须一致():
    """`_inside` 的第二道闸：rel 说是"教材"，resolve 后首段不是"教材"就拒。

    （核心运行复核实测过一条 `教材/in → 素材/心理` 的 junction：只靠"在根内"会放行。
    这里不建 junction——直接喂一个类别对不上的 rel，等价地验那道闸。）
    """
    root = library_root()
    assert proposal_mod._inside(root, "教材/心理/册.md", "教材") is not None
    assert proposal_mod._inside(root, "素材/心理/册.md", "教材") is None
    assert proposal_mod._inside(root, "素材/心理/册.md", "素材") is not None


def test_写盘抛异常也收敛成write_failed(monkeypatch):
    """契约里没有 500：写盘阶段任何异常都要变成 `write_failed` + 人话。"""
    _seed_card(pid="p-书房-boom", slot="教材/心理学/会炸.md", content="正文")

    def _boom(target, body):
        raise RuntimeError("盘满了")

    monkeypatch.setattr(proposal_mod, "_write_volume", _boom)
    out = _body(_post(proposal_id="p-书房-boom"))
    assert out["ok"] is False and out["code"] == "write_failed"
    assert "盘满了" in out["message"]

