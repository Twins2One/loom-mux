# -*- coding: utf-8 -*-
"""商讨模式:让「作者智库」八人**先谈,再改**()。

需求背景:「当前『作者智库』的运行模式太封闭了,能否改成和领航员一样,
经多轮商讨(轮次由模型自行规划)后再提出修改方案。」

## 为什么以前"封闭"

不是模型不会谈,是三处把它往"一次答完"上推:

1. `proactive.INSTRUCTION` 写着「每轮必须落到一个动作」「不要重复上一轮的提问」——
   于是它急着出卡,或急着下结论。
2. 一轮里模型一开口,这一轮就结束了(没有工具调用 = 收工),它没有"我先谈两轮"的余地。
3. 提示词里没有"我打算谈几轮"这个概念,模型也就不会规划。

## 这一层怎么改

**不改"能不能谈",改"知不知道自己正在谈"。** 三件事:

- `INSTRUCTION`:要求它在开头写一行「商讨计划:…(预计 N 轮)」,并且**N 由它自己定**;
  每轮只推进一件事;计划走完、或作者说"按你说的办",才出候选卡。
- `progress()`:从它自己的对话流水里,数一数"上次出卡之后已经谈了几轮"、
  上一次的「商讨计划」「下一步」是什么。**跨轮记得自己在第几轮** —— 这是项目前做不到的。
- `force_block()`:问到 `MAX_QA_ROUNDS` 轮还没落地,就**替它刹车**:这一轮必须出方案,
  不许再问。没有这条,模型会真的无限问下去(每问一次都是钱)。

## 边界(刻意不做的事)

- **不替它规划**。轮次是模型自己写的计划;这里只做两件事:把计划跨轮带过去,以及兜底刹车。
- **不自动连发**。轮与轮之间永远等作者回话 —— 没有"模型自己跟自己聊三轮"这回事,
  那既不是商讨,也是自动花钱。
- **不改写作引擎六棒**。它们跑的是按章落地的流水线,没有"商讨"这个环节。
"""
from __future__ import annotations

import re
from pathlib import Path

from .proactive import PROACTIVE_ROLES

# 同一件事最多谈几轮(谈满就刹车,必须落地)。一次对话 = 一次调用,不设上限就是给钱开口子。
MAX_QA_ROUNDS = 3

# 智库八人可以多给一些工具往返:商讨期要读文件、看地基、问同事,6 轮容易中途被截断。
AGENT_TOOL_ROUNDS = 10

_PLAN_RE = re.compile(r"商讨计划\s*[：:]\s*(.+)")
_NEXT_RE = re.compile(r"下一步\s*[：:]\s*(.+)")


def applies(role: str) -> bool:
    return (role or "").strip() in PROACTIVE_ROLES


def instruction(role: str) -> str:
    """给智库八人注入的「先商讨,后改」段落。空串 = 这个角色不吃这套。"""
    if not applies(role):
        return ""
    return f"""## 先商讨,再动手（轮次你自己定）
你要改这本书的东西之前,**先跟作者谈清楚**。不要听完一句话就直接出候选卡 ——
那种"一锤子买卖"看着利索,实际上是在替作者拍板。

1. **开头先写一行计划**:`商讨计划:第 1~N 轮,分别解决什么(预计 N 轮)`。
   N 由你定(一般 1~{MAX_QA_ROUNDS} 轮),后面可以改,但要说一句为什么改。
2. **每轮只推进一件事**:先把你担心的分歧一次列清(最多 3 条),但**这一轮只问其中最关键的一条**。
3. 中途缺证据就去查:读文件、看地基、问同事 —— 拿到再说话,别凭印象。
4. 计划走完、或作者说「按你说的办／就这样／你定」时,那一轮**必须**用工具提交候选卡;
   正文只写「为什么这么改」,不要把设定正文写在回复里。
5. 每轮最后一行也写「下一步:…」(只写一件事),让作者知道下一句该说什么。
6. **最多谈 {MAX_QA_ROUNDS} 轮**。谈满还没落地,这一轮就必须给方案或候选卡;
   真被卡住,就明说「我需要你先定 A,才能出方案」——那是结论,不是又一轮提问。
7. 提问也是动作:只要你说清了「下一步」,这一轮就不算空转。
"""


# ── 跨轮记账:从角色自己的对话流水里读,不新造存储 ──────────────────────────────
def _events(root: Path | str, role: str) -> list[dict]:
    from . import agent_chat

    try:
        return agent_chat.history(root, role, tail=40)
    except Exception:      # noqa: BLE001 - 读不出来就当第一次谈,不该把这一轮堵死
        return []


def rounds_since_proposal(events: list[dict]) -> int:
    """上次出候选卡之后,已经"谈"了几轮(一轮 = 一条 assistant 回复)。

    认出卡(proposal)或作者拍板(confirm)就清零 —— 那是"这件事已经落地"的界碑。
    """
    n = 0
    for ev in reversed(events or []):
        t = ev.get("t")
        if t in ("proposal", "confirm"):
            break
        if t == "assistant" and (ev.get("text") or "").strip():
            n += 1
        if n > 50:      # 防御:坏数据别把这里变成无底洞
            break
    return n


def plan_of(text: str) -> str:
    """从某条回复里抽「商讨计划」那一行。空串 = 这条没写计划。"""
    m = _PLAN_RE.search(text or "")
    return m.group(1).strip()[:120] if m else ""


def last_assistant(events: list[dict]) -> str:
    for ev in reversed(events or []):
        if ev.get("t") == "assistant" and (ev.get("text") or "").strip():
            return ev["text"]
    return ""


def progress(root: Path | str, role: str) -> dict:
    """这一轮开工前该知道的事:谈到第几轮、上次的计划、上次的下一步。"""
    evs = _events(root, role)
    text = last_assistant(evs)
    m = _NEXT_RE.search(text or "")
    return {"轮次": rounds_since_proposal(evs),
            "计划": plan_of(text),
            "下一步": m.group(1).strip()[:120] if m else ""}


def force_block(rounds: int) -> str:
    """谈满了就刹车。空串 = 还没谈满,不用管。"""
    if rounds < MAX_QA_ROUNDS:
        return ""
    return f"""(刹车)这件事你们已经谈了 {rounds} 轮。这一轮**不要再提问**,必须落到方案上:
① 能用工具提交候选卡,就提交(curated 内容写进「内容」,正文只写为什么这么改);
② 确实还差东西,就一句话写出「我需要你先定 X,才能给方案」,并把 X 说成两个以内的具体选项。
作者要的是下一步能动手的东西,不是又一轮问答。"""


# ── 「作者明确要卡」判定（0.9.0-beta E 项，裁定表见 docs §4.5-4）────────────────
# 只在「主动思考 + 未达门槛」这一格用到：作者点名要卡时可以放行（但要留痕）。
# **顺序写死**（做过反例验证）：按标点切分句 → 每个分句内先查否定词 → 否定词在命中词**之前**
# 且**同一分句**才算"没要求" → 否则查六组词表 → 命中即 True。
# 反例必须过：`先别提卡，我们再聊聊`→False；`不用急着落库`→False；
#            `别提了，直接给我卡`→True（否定在另一分句）；`不用确认了`→True。
_NEG_RE = re.compile(r"别|不要|不用|先不|暂不|先别|不急")
_SEG_RE = re.compile(r"[。！？；，、,.!?;\n]+")

# 六组词表（与待办 §11.3 原文同源；改动请连那一节一起改，别只改代码）
_CARD_WORDS: tuple[str, ...] = (
    # ① 动作 + 对象
    "提卡", "提一张卡", "给我卡", "给我一张卡", "出一张卡", "出卡", "落卡",
    "落库", "落盘", "写进去", "存进去", "记进去", "入库", "保存下来", "存下来",
    "定下来", "敲定",
    # ② 催办、拒绝再问
    "别问了", "不用问", "不要问了", "不用确认了", "别讨论", "不用讨论",
    "不聊了", "别聊了", "少废话", "别废话", "别磨叽", "别绕", "直接干", "直接给",
    # ③ 时间压迫
    "现在就", "马上", "立刻", "直接", "这就", "痛快点",
    # ④ 授权口令
    "你定", "你看着办", "你拿主意", "按你说的办", "就按你说的", "听你的",
    "都行你定", "随你", "你拍板",
    # ⑤ 结果导向
    "我要的是卡", "我只要结果", "给我结果", "出结果", "别给我构想",
    # ⑥ 指认已定内容
    "就这个", "就按这个", "按这个来", "这条就这么写", "就这么写",
)


def _first_hit(seg: str) -> int:
    """该分句里最早出现的词表命中位置；没命中返回 -1。"""
    best = -1
    for w in _CARD_WORDS:
        i = seg.find(w)
        if i >= 0 and (best < 0 or i < best):
            best = i
    return best


def wants_card(text: str) -> bool:
    """作者这一句是不是在**明确要卡/催着落盘**。拿不准一律按"没有明确要求"（保守，走门槛）。"""
    s = str(text or "").strip()
    if not s:
        return False
    for seg in _SEG_RE.split(s):
        if not seg.strip():
            continue
        hit = _first_hit(seg)
        if hit < 0:
            continue
        neg = _NEG_RE.search(seg)
        if neg is not None and neg.start() < hit:
            continue        # 同一分句里"否定在命中之先" ⇒ 这是劝阻，不是催促
        return True
    return False
