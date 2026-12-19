# -*- coding: utf-8 -*-
"""本轮上下文（0.9.0-beta E 项）：**一輪一清、线程局部**，给门槛与自检用。

为什么要单开一个模块而不是散在两条通道里：
1. **模式只读一次**。`userconf.load_prefs()["mode"]` 今天在两个地方被反复现读（`_action_mode()` 每调一次读一次），
   一轮之内若作者改了模式，同一轮的前后判断会不一致；这里在轮开始拍一次快照，门里只认快照。
2. **`via` 必须由轮入口传**，不能让工具层去猜。同一份 `agent-<角色>.jsonl` 现在被「书房」与「智库」共用，
   靠 `via` 才能分清"这一轮是谁发起的"，计数与留痕都要靠它。
3. **顺手补一个真缺口**：领航员通道**从来不调 `collab.begin_turn`**，于是 `collab.current_asker()` 恒为空
   —— 卡片没有 `角色` 字段（前端只能靠 `opts.role` 猜）、`ToolSpec.roles` 的越权门对领航员形同虚设。
   这里在 `begin_turn` 里一并设上。

**不做的事**：不读事件、不落盘、不判门槛（门槛逻辑在 P4 的 `deliberate`/`run_tool` 那侧）。
本模块只提供"这一轮的已知事实"，纯内存。
"""
from __future__ import annotations

import threading

_local = threading.local()

# 三档行动模式（与 userconf 同一套词，别新增）
MODE_ACTIVE = "主动思考"
MODE_DEFAULT = "默认"
MODE_QUIET = "安静"

MODE_ROUNDS = {MODE_ACTIVE: 3, MODE_DEFAULT: 2, MODE_QUIET: 1}   # 门槛（§4.5-2 裁定表）


def _read_mode() -> str:
    """从用户级偏好读一次当前行动模式；读不到按「默认」（与 `_action_mode()` 同口径）。"""
    try:
        from . import userconf
        return userconf.load_prefs().get("mode", MODE_DEFAULT)
    except Exception:      # noqa: BLE001 - 偏好读不出来不该让一轮对话开不起来
        return MODE_DEFAULT


def begin_turn(*, role: str = "", via: str = "", mode: str | None = None,
               auto_advance: bool = False, author_text: str = "") -> None:
    """轮开始调用一次。`via`：`""`（领航员/智库）/ `"议事"` / `"书房"`。

    `auto_advance=True` 表示「这一轮没有作者发言，是落库后自动续的」（§4.5-2 例外二）：
    它不是模型自己起头，门槛要放行——但**留痕**，不静默。

    `author_text`：作者本轮原话（空 = 本轮没有作者发言）。**只在这里判定一次** `wants_card`，
    不让门槛自己去反复解读——同一句话在一轮里被两个地方各解读一次，迟早给出两种结论。
    """
    _local.role = (role or "").strip()
    _local.via = (via or "").strip()
    _local.mode = (mode or "").strip() or _read_mode()
    _local.auto_advance = bool(auto_advance)
    _local.denied = 0            # 每轮清零：防死循环的计数只在一轮内有意义
    _local.started = True        # 有轮上下文才判门槛（见 started() 的说明）
    _local.author_text = (author_text or "").strip()
    try:
        from .deliberate import wants_card as _wants
        _local.wants_card = bool(_wants(_local.author_text))
    except Exception:      # noqa: BLE001 - 判定失败按"没有明确要求"（保守，走门槛）
        _local.wants_card = False
    # 补真实缺口：让工具层知道"这轮是谁在问"（领航员通道以前从不设）
    try:
        from . import collab
        collab.begin_turn(_local.role)
    except Exception:      # noqa: BLE001 - 设不上也不该拦住这一轮
        pass


def current() -> dict:
    """本轮快照（未开始过则给安全默认值；测试里直接调 run_tool 也不会炸）。"""
    return {
        "role": getattr(_local, "role", "") or "",
        "via": getattr(_local, "via", "") or "",
        "mode": getattr(_local, "mode", "") or MODE_DEFAULT,
        "auto_advance": bool(getattr(_local, "auto_advance", False)),
        "author_text": getattr(_local, "author_text", "") or "",
        "wants_card": bool(getattr(_local, "wanted" if False else "wants_card", False)),
        "denied": int(getattr(_local, "denied", 0) or 0),
        "started": bool(getattr(_local, "started", False)),
    }


def started() -> bool:
    """这一轮有没有**轮上下文**（`begin_turn` 调过没有）。

    门槛是"轮"的属性，不是"工具调用"的属性：直接 `run_tool`（CLI、脚本、测试夹具、
    以及书房的单次工具试探）根本没有"这一轮谈了几回"这回事，硬套门槛只会把它挡死。
    两条对话通道都在轮入口无条件调了 `begin_turn`，所以真机上这条永远是 True。
    """
    return bool(getattr(_local, "started", False))


def reset() -> None:
    """清空本轮上下文（测试收尾 / 线程复用前）。

    真机上不必调：一个请求线程只跑一轮，下一轮 `begin_turn` 会整个覆盖。
    但**测试进程里线程是复用的**——上一个用例留下的 role/mode 会污染下一个用例直接调
    `run_tool` 的场景（这个坑真实发生过：`test_tishe_produces_proposal` 被前一个用例的门槛挡红）。
    """
    for name in ("role", "via", "mode", "auto_advance", "denied", "started",
                 "author_text", "wants_card"):
        try:
            delattr(_local, name)
        except AttributeError:
            pass


def wants_card() -> bool:
    return current()["wants_card"]


def denied_this_turn() -> int:
    return current()["denied"]


def note_denied() -> int:
    """记一次"本轮已拒"，返回累计次数。第二次被拒由 `decide` 直接放行（§4.5-3）。"""
    n = denied_this_turn() + 1
    _local.denied = n
    return n


def role() -> str:
    return current()["role"]


def via() -> str:
    return current()["via"]


def mode() -> str:
    return current()["mode"]


def min_rounds(m: str | None = None) -> int:
    """该模式的门槛（主动思考 3 / 默认 2 / 安静 1）。认不出的模式按默认档。"""
    return MODE_ROUNDS.get((m or mode()), MODE_ROUNDS[MODE_DEFAULT])


def allow_card(rounds_done: int, *, auto_advance: bool | None = None) -> tuple[bool, str]:
    """门槛判定：`本轮序号 = 已完成商讨轮数 + 1`，`>= 门槛` 才放行。

    返回 `(allowed, reason)`；`reason` 用于 `gate` 事件留痕（`auto_advance` / `enough` / `not_yet`）。
    例外：议事（`via=="议事"`）永远放行——每角色只跑一轮，等不到第三个来回。
    """
    ctx = current()
    aa = ctx["auto_advance"] if auto_advance is None else bool(auto_advance)
    if ctx["via"] == "议事":
        return True, "议事跳过"
    if aa:
        return True, "auto_advance"
    need = min_rounds(ctx["mode"])
    seq = max(0, int(rounds_done or 0)) + 1
    return (seq >= need), ("enough" if seq >= need else "not_yet")


# ── 作者回话计数（§4.5-2 裁定 ①：数作者，不数模型）──────────────────────────
# 为什么不复用 `deliberate.rounds_since_proposal`：那个数 `assistant`，而 `partner.py:245/253/257`
# 会把**系统提示**（上下文告警、收尾说明）也写成 assistant 事件 —— 直接复用会把一句告警
# 算成一整轮商讨，于是"没谈够"这件事永远谈不够。这里只数作者的 `user`。
_SEG_END = ("proposal", "confirm")      # 界碑：出了卡 / 落了库 ⇒ 这一段谈完了


def _segment(events: list[dict]) -> list[dict]:
    """最后一条 proposal/confirm 之后的那一段（含界碑之后直到末尾）。"""
    evs = list(events or [])
    for i in range(len(evs) - 1, -1, -1):
        if evs[i].get("t") in _SEG_END:
            return evs[i + 1:]
    return evs


def rounds_by_author(events: list[dict], via: str = "", *, skip_current: bool = True) -> int:
    """本段内作者回了几次话（`t=="user"` 且 `via` 与当前相同）。

    `skip_current=True`（默认）**排除本段最后一条**匹配的 `user` 事件——那是**本轮**作者刚说的话，
    已经先落盘了。不排除就会把"第一轮"数成第二轮：默认档（门槛 2）会在第一次对话里就放行，
    而那个档位的用意正是"第一轮先别急着出卡"。
    """
    seg = _segment(events)
    v = via or ""
    cur = -1
    if skip_current:
        for i in range(len(seg) - 1, -1, -1):
            e = seg[i]
            if e.get("t") == "user" and (e.get("via") or "") == v:
                cur = i
                break
    n = 0
    for i, e in enumerate(seg):
        if i == cur:
            continue
        if e.get("t") == "user" and (e.get("via") or "") == v:
            n += 1
        if n > 50:      # 防御：坏数据别把这里变成无底洞
            break
    return n


def advised_in_segment(events: list[dict]) -> bool:
    """本段内是否已经劝过告（`gate.advised`）。读过的事件而不是内存——进程重启也照样认。"""
    return any(e.get("t") == "gate" and e.get("advised") for e in _segment(events))


def turn_events(root, role: str = "", via: str = "") -> list[dict]:
    """该角色自己的对话流水：领航员读伙伴流水，其余读 `agent-<角色>.jsonl`。

    读不出来一律返回空列表（当"第一次谈"）——读事件失败不该把这一轮堵死。
    """
    try:
        if (role or "") == "领航员":
            from . import partner_store
            return partner_store.read_events(root)
        from . import agent_chat
        return agent_chat.history(root, role)
    except Exception:      # noqa: BLE001
        return []


def author_rounds(root, role: str = "", via_name: str | None = None) -> int:
    """`rounds_by_author` 的取数版：自己按角色去读事件流。"""
    v = via_name if via_name is not None else via()
    return rounds_by_author(turn_events(root, role), v)


# 拒收时回给模型的话（**不是**回给作者看的界面语）——模型据此改口去商讨，而不是换个子句重试。
TEXT_NOT_YET = ("（先别出卡）这一段作者还没回过话（商讨 {round}/{need} 轮）。"
                "先用一两句话把分歧点摆出来、问作者一句；**本轮不要再提交候选卡**。")
TEXT_ADVISE = ("（先别出卡）作者在催卡，但商讨还不够（{round}/{need} 轮）。"
               "先把「建议先聊哪条分歧、准备先问什么」说明白，本轮不要再试；"
               "作者再要一次就直接给他。")
# 注意：**没有** "本轮第二次被拒" 的文案——那次是静默放行（不落 gate，见 `decide` 的 retry 分支），
# 既然不落事件、也不回话给模型，就不需要一句话去解释它。


def decide(*, rounds_done: int, mode: str | None = None, via: str | None = None,
           wants_card: bool | None = None, advised_any: bool = False,
           denied_this_turn: int | None = None, auto_advance: bool | None = None,
           need: int | None = None) -> dict:
    """门槛的**纯判定**（不读事件、不落盘、不写内存）——好让 T-6…T-9 能离线钉死。

    不传的参数一律取本轮快照（`current()`）；**传了就以传的为准**，测试因此不用先摆 thread-local。
    返回 `{allowed, kind, reason, round, need, mode, advised, skipped_by_author, text}`；
    `kind`：`""`（正常放行，不落 gate 事件）/ `skipped`（放行并留痕）/ `proposal_blocked`（拦下）。
    """
    ctx = current()
    m = (mode or ctx["mode"] or MODE_DEFAULT)
    v = ctx["via"] if via is None else (via or "")
    wc = ctx["wants_card"] if wants_card is None else bool(wants_card)
    aa = ctx["auto_advance"] if auto_advance is None else bool(auto_advance)
    denied = ctx["denied"] if denied_this_turn is None else int(denied_this_turn or 0)
    nd = min_rounds(m) if need is None else int(need)
    seq = max(0, int(rounds_done or 0)) + 1
    base = {"round": seq, "need": nd, "mode": m, "allowed": True, "kind": "",
            "reason": "", "advised": False, "skipped_by_author": False, "text": ""}
    if v == "议事":
        return {**base, "reason": "议事跳过"}
    if aa:
        # 例外二：落库后自动续的那一轮（没有作者发言，是作者点落库点出来的）——放行并留痕
        return {**base, "kind": "skipped", "reason": "auto_advance", "text": "（自动续轮：作者刚点了落库）"}
    if seq >= nd:
        return {**base, "reason": "enough"}
    if denied >= 1:
        # §4.5-3：同轮第二次被拒 → 放行（防模型被拦住后死磕）。
        # **不落 gate 事件**：§4.5-5 的 `kind` 只有 `proposal_blocked` / `skipped` 两种，
        # 而 `skipped` 的用途写死为"作者点名要 / 自动续轮"。T-8 也要求"一轮两次提卡 → gate 仅一条"。
        return {**base, "reason": "retry"}
    if wc and advised_any:
        # 劝过了、作者仍明确要卡 → 放行，留痕证明是"作者要的"，不是门没拦
        return {**base, "kind": "skipped", "reason": "author_wants_card",
                "skipped_by_author": True, "text": "（作者明确要卡，门槛本次让路。）"}
    advises = bool(wc and m == MODE_ACTIVE)
    return {**base, "allowed": False, "kind": "proposal_blocked",
            "advised": advises, "reason": "not_yet",
            "text": (TEXT_ADVISE if advises else TEXT_NOT_YET).format(round=seq, need=nd)}
