# -*- coding: utf-8 -*-
"""提案自检（0.9.0-beta D 项）：候选卡 ↔ 模型这一轮的思考/正文，是否自相矛盾。

**为什么值得单独做**：卡上的内容是模型"整理过"的产物，它可能跟模型自己刚说过的、
想过的不一样（数字改了、漏了一条、把"建议"写成"已定"）。人眼很难在长对话里发现，
而它一旦落库就进了设定集——这是"模型自己的草稿变成事实"的第二条路径（第一条是回喂思维链）。

**边界（三条都由裁定定死，别自行放宽）**
1. **异步**（裁定 ③）：本模块只提供**同步**函数；谁调用、怎么异步补跑由调用方决定。
   卡先上屏、结论后到，判不过也**只挂提示，不拦落库**（作者点了才算数）。
2. **拿不到思维链时只比正文、不做提示**（裁定 ⑤）：`reasoning` 为空 ⇒ 用「本轮正文 + 作者原话」当对照，
   `verdict` 仍只有 `clean/mismatch`，**不产出** `no_reasoning` 这种值，界面也不提示"没有思维链"。
3. **结论里不许出现思维链原文**：prompt 明令禁止摘抄，`why` 再截 200 字；`review` 事件只落
   `verdict/why/model/reasoning_chars/truncated/mode/at`（白名单之外一个键都不加，T-18 会校验）。

**失败也留痕**：`verdict="failed"`。"没查"和"查了没问题"在记录里必须长得不一样。
"""
from __future__ import annotations

import json
import re
from typing import Any

REASONING_MAX = 1200      # 思维链只取末 1200 字（与既有 `_agent_review` 的截断量级一致）
CONTENT_MAX = 2000        # 单张卡的正文上限
SAID_MAX = 2000           # 本轮正文上限
WHY_MAX = 200          

ALLOWED = ("clean", "mismatch", "failed")

_SYS = """你在做一次**一致性核对**：比较「候选卡正文」与「模型这一轮的思考/正文」有没有自相矛盾。

只判矛盾，不评价好坏、不评价文笔、不提建议。矛盾指：
- 数字/量级/年限对不上（如思考里说"三年"、卡里写"五年"）；
- 名称/称谓/专名对不上（人物、地名、功法名）；
- 思考里明确列为"待定/存疑/建议"的东西，卡里写成了"已定"；
- 思考里有的关键限定（条件、代价、例外），卡里漏掉了。

遇到上述任一条 ⇒ verdict="mismatch"，并在 why 里**指出是哪一点对不上**（只描述，不摘抄）。
其余情况 ⇒ verdict="clean"，why 留空。
**绝对不要**引用思考原文的任何句子或片段；why 不许超过 200 字。"""


def _clip(s: Any, n: int) -> str:
    t = " ".join(str(s or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def _cards_block(cards: list[dict]) -> str:
    lines = []
    for i, c in enumerate(cards, 1):
        lines.append(
            "[卡 %d]\nid: %s\n落点: %s\n正文: %s" % (
                i, c.get("id") or "", c.get("slot") or "",
                _clip(c.get("content"), CONTENT_MAX)))
    return "\n\n".join(lines)


def _user_prompt(cards: list[dict], reasoning: str, said: str, author_text: str) -> str:
    parts = []
    if reasoning:
        parts.append("[模型这一轮的思考]（只给末 %d 字，可能已截断）\n%s"
                     % (REASONING_MAX, _clip(reasoning, REASONING_MAX)))
    else:
        parts.append("[模型这一轮的思考]（本次没有思维链；请只对照下面的「正文」与作者原话）")
    if said:
        parts.append("[模型这一轮的正文]\n%s" % _clip(said, SAID_MAX))
    if author_text:
        parts.append("[作者本轮原话]\n%s" % _clip(author_text, SAID_MAX))
    parts.append(_cards_block(cards))
    parts.append('请输出一个 JSON 数组，每个元素形如 '
                 '{"id":"<卡 id>","verdict":"clean"|"mismatch","why":"<不超过200字>"}，'
                 '不要输出任何别的文字。')
    return "\n\n".join(parts)


def _parse(text: str) -> dict[str, dict]:
    """从模型输出里抠出 JSON 数组 → {id: {verdict, why}}；抠不出返回空 dict。"""
    raw = str(text or "")
    m = re.search(r"\[.*\]", raw, re.S)
    if not m:
        return {}
    try:
        arr = json.loads(m.group(0))
    except ValueError:
        return {}
    out: dict[str, dict] = {}
    for item in arr if isinstance(arr, list) else []:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id") or "").strip()
        if not cid:
            continue
        v = str(item.get("verdict") or "").strip().lower()
        out[cid] = {
            "verdict": v if v in ("clean", "mismatch") else "failed",
            "why": _clip(item.get("why"), WHY_MAX),
        }
    return out


def review_proposals(cards: list[dict], *, backend, reasoning: str = "", said: str = "",
                     author_text: str = "", mode: str = "", ts: str = "",
                     model_name: str = "") -> list[dict]:
    """对一批候选卡跑**一次**自检调用，返回 `review` 事件列表（与 cards 顺序一致）。

    `cards`：`[{"id","slot","content"}, …]`；空列表直接返回 []，不调模型。
    `reasoning`：本轮思维链（可能为空 —— 那时按裁定 ⑤ 只比正文）。
    `backend`：调用方解析好的后端（按"用户级默认模型"口径取的，本模块不自造）。
    任何异常都收敛成 `verdict="failed"`，**绝不向外抛**（自检是旁路，不许把主流程搞崩）。
    """
    if not cards:
        return []
    truncated = len(str(reasoning or "")) > REASONING_MAX
    rchars = len(str(reasoning or ""))
    sys_p = _SYS
    user_p = _user_prompt(cards, reasoning, said, author_text)
    try:
        content = backend.complete(sys_p, user_p, max_chars=400)
    except Exception as e:      # noqa: BLE001
        why = _clip("自检调用没成功：%s" % (type(e).__name__,), WHY_MAX)
        return [{"t": "review", "id": c.get("id") or "", "verdict": "failed", "why": why,
                 "model": model_name, "reasoning_chars": rchars, "truncated": truncated,
                 "mode": mode, "at": ts} for c in cards]
    got = _parse(content)
    out = []
    for c in cards:
        cid = c.get("id") or ""
        hit = got.get(cid)
        if hit is None:
            ev = {"verdict": "failed", "why": "自检输出里没有这张卡的结论（可能解析失败）"}
        else:
            ev = hit
        out.append({"t": "review", "id": cid, "verdict": ev["verdict"],
                    "why": _clip(ev["why"], WHY_MAX), "model": model_name,
                    "reasoning_chars": rchars, "truncated": truncated,
                    "mode": mode, "at": ts})
    return out


def gate_event(*, kind: str, mode: str, round_no: int, need: int, advised: bool = False,
               skipped_by_author: bool = False, text: str = "", ts: str = "",
               reason: str = "") -> dict:
    """`gate` 事件（§5 白名单，别加键）。

    `kind`：`proposal_blocked`（拦下了）/ `skipped`（放行并留痕：作者点名要，或自动续轮）。
    `reason`（白名单外？—— 是白名单外的，但 §4.5-2 例外二要求自动续轮可审计）；
    为不破坏 T-18 的键集校验，这里把 `reason` 拼进 `text`，**不新增键**。
    """
    body = text or ""
    if reason:
        body = (body + " " if body else "") + "(%s)" % reason
    return {"t": "gate", "kind": kind, "mode": mode, "round": int(round_no),
            "need": int(need), "advised": bool(advised),
            "skipped_by_author": bool(skipped_by_author), "text": body, "at": ts}


# ── 异步触发（裁定 ③：卡先上屏，结论后到）──────────────────────────────────
def user_backend(root):
    """自检用的模型：**用户级默认模型**（新书的 `loom.toml` 由 `~/.loom/backend.json` 铺下来）。

    为什么不用"这一轮那个后端"：角色槽位可以配一个更弱的模型（比如便宜模型），
    自检的判据会跟着槽位一起变弱——同一张卡换个角色去提就换个结论，那就不是判据了。
    取不到（没配 key / provider 不认识 / 没有 loom.toml）一律返回 None，**绝不抛**。
    """
    try:
        from .config import load_config
        from .backends import cheap_backend, get_backend
        cfg = load_config(root)
        return cheap_backend(cfg) or get_backend(cfg)
    except Exception:      # noqa: BLE001
        return None


def _test_process() -> bool:
    import os
    return bool(os.environ.get("PYTEST_CURRENT_TEST"))


def spawn(cards: list[dict], *, emit, root=None, backend=None, reasoning: str = "",
          said: str = "", author_text: str = "", mode: str = "", ts: str = "",
          model_name: str = ""):
    """把一批卡的自检放到**后台线程**里跑；完成时逐条 `emit(review 事件)`。返回线程或 None。

    返回 None 的两种情形（都是"没查"，且都必须看上去与"查了没问题"不同）：
    1. `cards` 为空——本来就没卡可查；
    2. **测试进程里又没有显式给 backend**：测试不该因为跑一轮对话就朝真端点发一次请求
       （这个坑踩过一次：假 backend 掩护下有一条真调用打到了 DeepSeek 并 401）。
       要测自检就显式传 `backend=fake`——那条路会被完整走一遍（线程/事件/白名单）。
    """
    if not cards:
        return None
    bk = backend
    if bk is None:
        if _test_process():
            return None
        bk = user_backend(root)
    if bk is None:
        # 连后端都取不到：仍然要落 `failed`——"没查"和"查了没问题"必须可区分
        evs = review_proposals(cards, backend=_NoBackend(), reasoning=reasoning, said=said,
                               author_text=author_text, mode=mode, ts=ts, model_name=model_name)
        _emit_all(emit, evs)
        return None

    def _run():
        try:
            evs = review_proposals(cards, backend=bk, reasoning=reasoning, said=said,
                                   author_text=author_text, mode=mode, ts=ts,
                                   model_name=model_name)
        except Exception:      # noqa: BLE001 - 自检是旁路，绝不许把进程搞崩
            return
        _emit_all(emit, evs)

    import threading
    t = threading.Thread(target=_run, name="loom-proposal-review", daemon=True)
    t.start()
    return t


def _emit_all(emit, evs) -> None:
    for ev in evs:
        try:
            emit(ev)
        except Exception:      # noqa: BLE001 - 事件通道可能已关闭（这一轮早结束了）
            return


class _NoBackend:
    """替身：一调就抛，让 `review_proposals` 收敛成 `verdict="failed"` 而不是假装干净。"""

    def complete(self, *a, **k):
        raise RuntimeError("没有可用的自检后端（用户级模型没配好）")
