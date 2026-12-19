# -*- coding: utf-8 -*-
"""审查图景 S8：checkpoint 语义层（**与存储无关**的纯逻辑）。

它回答的问题只有一句：**用旧 checkpoint 判新 checkpoint 是不是纯追加。**

    verify_extension(old_sth, new_sth, proof)  →  None（通过）或抛 ChainRewriteDetected

为什么要有这一层：纯链内 hash 校验拦不住"整条链连同 prev_hash 全部重算"。
只要手里留着一张旧 STH（`tree_size` + `root_hash`），新树就必须能用 consistency proof
把自己钉死在旧前缀上——钉不上就是历史被改写。

⚠️ **D-1 判决（2026-12-11，审查出件）改了口径，照这个读**：
    - `checkpoints/` 里的副本**只是便利副本，不是"锚"**。它与 `events.jsonl`
      同目录同用户同 ACL，`O_APPEND` 拦不住 `O_WRONLY` 重写、拦不住删掉重建；
      `signature` 恒 None 更是零密码学绑定。**从它自证不算数。**
    - **锚 = 作者离线留档的旧 checkpoint（回执）**。`verify_extension` 的 `old_sth`
      **必须由调用方从外部留档传入**——本函数内部**绝不**自己去读任何目录。
    - 三层的正确说法是：**A 防单行改；B 防整链重算，当且仅当存在外部旧 checkpoint；
      C 只是载体，不提供防重写保证**。（不再是交接件 §4.3 原写的"三层缺一不可"。）

**本层刻意不决定 checkpoint 存哪儿**（S7 仍在等 D-2 的落点设计）。
这里只定义 `CheckpointStore` 协议——D-1 后**只剩 `append` / `by_size(n)` 两个方法**，
`latest()` 刻意删掉（最新那张恰好是最容易被伪造的那张）。
具体实现等判决后由核心运行写。**本模块不 import `auditlog`**——那条线还没冻结，别耦合。

边界（防误用，见交接件 §5.4）
    锚点只证明「已记录历史的一致性与 append-only」，**不证明完整性、不证明没有漏记**。
    `verify_extension` 验的是"新树是不是旧树的纯追加扩展"，
    它**不**回答"该查的格子都查了吗"——完整性由 coverage bitmap / expected_cells 承担。
    别把本模块当成完整性证明：它是「防篡改」，不是「防漏检」。
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from .audit_merkle import sth_hash, validate_sth, verify_consistency

__all__ = [
    "ChainRewriteDetected",
    "CheckpointConflict",
    "MalformedSTH",
    "VacuousAnchor",
    "CheckpointStore",
    "verify_extension",
    "save_sth",
    "load_sth",
    "prev_link_ok",
]


# ── 异常 ────────────────────────────────────────────────────────────────────

class MalformedSTH(ValueError):
    """checkpoint 的**形状**不对（不是 dict / 缺字段 / hex 不对 / size 非负整数）。

    刻意**不是** `ChainRewriteDetected`：形状坏掉是"这张卡读不懂"，
    不是"历史被改写"的证据。两者混在一起，将来写进 `RecoveryEvent` 时作者就分不清
    「我拿到一张坏卡」和「有人动了历史」——那两件事的处置完全不同。
    """


class ChainRewriteDetected(RuntimeError):
    """历史被改写：新 checkpoint 钉不回旧 checkpoint。

    带出「哪一步出的问题」（`step`）与两边的尺寸/根，写进 `RecoveryEvent` / 回执时
    作者能看懂是哪一类：

    ============================  ================================================
    `step`                        含义
    ============================  ================================================
    ``size_regression``           旧树的 `tree_size` 比新树还大——历史只增不减
    ``root_mismatch_same_size``   尺寸没变但根变了——同一批事件被换过内容
    ``proof_rejected``            尺寸递增但 consistency proof 验不过
    ``checkpoint_conflict``       store 层追加时撞上「同 size 不同 root / 同 root
                                  不同 prev」（见 `CheckpointConflict`）
    ============================  ================================================

    ⚠️ `STEP_EMPTY_PREFIX`（旧树为空却带了证明）**已不可达**：`old_size == 0` 现在
    在 ⓪ 步就恒抛 `VacuousAnchor`（R4A-2 删掉了放行开关）。常量留着只为兼容
    历史上写进 `RecoveryEvent` 的记录，**新代码不会抛它**。

    判定顺序是**写死的**：先判有没有锚，再比尺寸，再比 root，最后才验 proof
    （见 `verify_extension`）。尺寸倒退必须直接报，不能先拿 proof 去验然后回一个含糊的 False。
    """

    STEP_SIZE_REGRESSION = "size_regression"
    STEP_ROOT_MISMATCH = "root_mismatch_same_size"
    STEP_EMPTY_PREFIX = "empty_prefix_proof"
    STEP_PROOF_REJECTED = "proof_rejected"
    STEP_CHECKPOINT_CONFLICT = "checkpoint_conflict"

    def __init__(self, step: str, *, old_size: int, new_size: int,
                 old_root: str, new_root: str, detail: str = "") -> None:
        self.step = str(step)
        self.old_size = old_size
        self.new_size = new_size
        self.old_root = old_root
        self.new_root = new_root
        self.detail = str(detail)
        super().__init__(self._message())

    def _message(self) -> str:
        return (f"ChainRewriteDetected[{self.step}] "
                f"old(size={self.old_size}, root={str(self.old_root)[:16]}…) → "
                f"new(size={self.new_size}, root={str(self.new_root)[:16]}…)"
                + (f"：{self.detail}" if self.detail else ""))

    def to_dict(self) -> dict:
        """给 `RecoveryEvent` / 回执用的扁平形态（根是全量，不截断）。"""
        return {"step": self.step, "old_size": self.old_size, "new_size": self.new_size,
                "old_root": self.old_root, "new_root": self.new_root,
                "detail": self.detail}


class CheckpointConflict(ChainRewriteDetected):
    """store 层追加时撞上「同 size 但内容对不上」（第二轮复核 N-2 / 第四轮A R4A-4）。

    两种形状，都归在 `ChainRewriteDetected` 家族（要报警，不是「卡读不懂」），
    `step` 固定为 ``checkpoint_conflict``：

    1. **同 size 不同 root** —— 本身就是改写证据（同一批事件不可能有两棵不同的树）。
       这是唯一能**免费**检出「追加一条伪造 checkpoint 顶掉旧的」的地方：
       `verify_extension` 只看调用方递进来的两张卡，看不见 store 里已经躺着一张
       同尺寸不同根的；`save_sth` 写之前必须先问一句 `by_size(n)`。
    2. **同 size 同 root 但 `prev_checkpoint_hash` 不同**（R4A-4）——
       同一棵树两张回执指向不同前驱 = **回执链分叉**。`timestamp` 不同可以忽略
       （钟差正常），所以不拿它判重。
    """

    def __init__(self, *, size: int, stored_root: str, incoming_root: str,
                 stored_prev: str | None = None, incoming_prev: str | None = None,
                 detail: str = "") -> None:
        self.stored_prev = stored_prev
        self.incoming_prev = incoming_prev
        if detail:
            msg = detail
        elif stored_root != incoming_root:
            msg = (f"store 里已有一张 tree_size={size} 的卡，根与这次要写的不同；"
                   f"同 size 不同 root 就是改写证据。")
        else:
            msg = (f"store 里已有一张 tree_size={size}、根也相同的卡，"
                   f"但 prev_checkpoint_hash 不同（{stored_prev} vs {incoming_prev}）——"
                   f"同一棵树两张回执指向不同前驱，回执链分叉。")
        super().__init__(
            ChainRewriteDetected.STEP_CHECKPOINT_CONFLICT,
            old_size=size, new_size=size,
            old_root=stored_root, new_root=incoming_root, detail=msg)


class VacuousAnchor(RuntimeError):
    """旧 checkpoint 是空白树（`tree_size == 0`）：**它什么也钉不住**（N-1）。

    空白树是任何树的前缀，所以 `old_size == 0` 的判定**数学上必然通过**——
    这条判定逻辑改不了，能改的只是**别让「没有锚」和「验过了」在返回值上分不开**。
    复核实测：`verify_extension(sth([]), sth(任意), [])` 静默 PASS，连 root 完全伪造
    的 new 也 PASS。作者把第一张回执（run 还没开始、tree_size=0）当锚时，
    D-1 的保护**整个失效**，而 API 报「通过」。

    所以**永远**抛这个异常，**没有放行开关**（R4A-2）。曾经有过一个 `allow_vacuous`
    参数，第四轮A 把它整个删掉——实测放行后 N-1 的洞原样回来（真 new / 伪造 new /
    空对空 一律静默 PASS，返回 None 与真通过不可区分），而且参数走真值判断：
    `1` / `"yes"` / **`"false"`** / `[0]` / `(0,)` / `0.1` 全部放行。
    更要紧的是：S7 第一次调用**必然**撞上这里（第一张回执 tree_size=0、没有外部锚），
    「顺手 True」是最省事的解法，docstring 要求的「注明理由」是**纯文档级**。

    手里没锚 = 没东西可验，那就不该调 `verify_extension`——调用方应该在自己的状态机里
    记「未锚定」，而不是让这个函数返回一个和「验过了」长得一样的 None。
    建第一张 checkpoint 只调 `make_sth`，根本不做一致性校验，也不需要它。

    刻意**不是** `ChainRewriteDetected`：这里什么都没被改写，
    是「你手里没有锚」——把它报成历史被改写会是假警报。
    """

    def __init__(self, *, new_size: int = 0, new_root: str = "", detail: str = "") -> None:
        self.new_size = new_size
        self.new_root = new_root
        self.detail = detail or ("空白树是任何树的前缀，此处通过不含任何信息。"
                                 "tree_size=0 的回执不得作为锚，本异常没有放行开关："
                                 "手里没锚就别调 verify_extension，"
                                 "在调用方自己的状态机里记「未锚定」。")
        super().__init__(f"VacuousAnchor: old tree_size=0 → new(size={new_size})：{self.detail}")


# ── store 协议（只定义，不实现）──────────────────────────────────────────────

@runtime_checkable
class CheckpointStore(Protocol):
    """checkpoint 的存储接口。**本单只定协议，不给实现。**

    两件套（D-1 判决后刻意**删掉了 `latest()`**）：
    - ``append(sth)``      追加一张 STH（回执本身也要 append-only）
    - ``by_size(n)``       `tree_size == n` 的那张；没有就 None

    **为什么不留 `latest()`**：D-1 判决把 `checkpoints/` 降级为**便利副本**——
    「能改 events 的攻击者」同样能改同目录同 ACL 的 checkpoints，`O_APPEND` 拦不住
    重写、拦不住删掉重建，`signature` 恒 None 更是零密码学绑定。
    而**最新那张恰好是最容易被伪造的那张**（伪造一条顶掉旧的即可）。
    所以本协议刻意不提供"给我最新的那张"这种口——旧 STH 必须由调用方从
    **外部留档**（作者离线留存的回执）传进来。

    实现方等 S7 的审查判决后由核心运行写——**本模块不知道也不关心落点**。
    鸭子类型即可：任何带这两个方法的对象都能用（测试里就是拿个内存假实现顶上的）。

    ⚠️ **前置条件（R4A-5）：同一 `tree_size` 至多一张卡。**
    实现方保证 ``by_size(n)`` 返回**唯一**那张（没有就 None）。
    `save_sth` 只问 `by_size` 一次、只比它返回的那一张——store 里若预存多张同 size 的卡，
    它看不见其余那些，判重就会漏。
    「同 size 多卡要不要支持」是更深的 store 语义问题，**S7 定，本轮不碰**。
    """

    def append(self, sth: dict) -> None: ...

    def by_size(self, n: int) -> dict | None: ...


# ── 判定 ────────────────────────────────────────────────────────────────────

def _require_sth(sth, label: str) -> dict:
    """形状不对就抛 `MalformedSTH`（不是 `ChainRewriteDetected`）。"""
    if not validate_sth(sth):
        raise MalformedSTH(f"{label} 不是一张合格的 STH（字段/类型/hex 对不上），"
                           f"读不懂的卡不参与「历史被改写」的判定。")
    return sth


def verify_extension(old_sth: dict, new_sth: dict, proof: list[str]) -> None:
    """判「新 checkpoint 是不是旧 checkpoint 的纯追加扩展」。

    通过返回 None；验不过抛 `ChainRewriteDetected`（带 step / 两边尺寸与根）。
    `old_size == 0` **永远**抛 `VacuousAnchor`（R4A-2，见下）。

    判定顺序**写死**（顺序本身就是契约的一部分）：
      0. **先判有没有锚**：`old_size == 0` 直接抛 `VacuousAnchor`。**不可放行**。
      1. **先比尺寸**：`old_size > new_size` 直接报 `size_regression`——
         历史只增不减，倒退就是前面被换过。**不许**先拿 proof 去验再回个含糊的 False。
      2. **再比 root**：`old_size == new_size` 时只比根，根不同就是
         `root_mismatch_same_size`（同一批事件被换过内容）；相同即通过（无扩展）。
      3. **最后验 proof**：交给 `audit_merkle.verify_consistency`。

    `old_size == new_size` 且根相同时 **proof 不参与判定**（没有扩展可证）。

    **`old_sth` 必须由调用方从外部留档传入**（D-1 判决）：本函数**绝不**自己去读任何
    目录、不碰 `checkpoints/`。理由见 `CheckpointStore` 的 docstring——本地那份副本
    同一个攻击者能改，拿它自证等于没证。

    ⚠️ **`tree_size=0` 的回执不得作为锚，且没有放行开关**（R4A-2）：
    空白树是任何树的前缀，所以 `old_size == 0` 的判定**数学上必然通过**——连 root
    完全伪造的 new 也 PASS。这条判定逻辑改不了，能改的只是**别让「没有锚」和
    「验过了」在返回值上分不开**。

    曾经有过一个 `allow_vacuous` 参数，第四轮A 把它**整个删掉**：实测放行后 N-1 的洞
    原样回来（真 new / 伪造 new / 空对空 一律静默 PASS），而且参数走真值判断——
    `1` / `"yes"` / **`"false"`** / `[0]` / `0.1` 全都放行。更要紧的是：S7 第一次调用
    **必然**撞上 `VacuousAnchor`（第一张回执 tree_size=0、没有外部锚），「顺手 True」
    是最省事的解法，docstring 要求的「注明理由」是纯文档级。

    生产里它没有正当用途：手里没锚 = 没东西可验，那就不该调本函数——调用方应该在自己
    的状态机里记「未锚定」，而不是让这里返回一个和「验过了」长得一样的 None。
    建第一张 checkpoint 只调 `make_sth`，根本不做一致性校验，也不需要它。
    """
    old = _require_sth(old_sth, "old_sth")
    new = _require_sth(new_sth, "new_sth")
    m = int(old["tree_size"])
    n = int(new["tree_size"])
    # 不 `.lower()` 悄悄归一（D-4）：`validate_sth` 已经保证是 64 位小写 hex，
    # 这里照抄即可；真要遇到大写，`_require_sth` 那一步就该拦下。
    old_root = str(old["root_hash"]).strip()
    new_root = str(new["root_hash"]).strip()

    # ⓪ 先判「有没有锚」（N-1 / R4A-2）：必须排在尺寸/root/proof 三步**之前**——
    # 否则一张空白旧卡会一路走到 ③ 然后静默返回 None，API 报「通过」。
    # **没有放行开关**：留参数就是留「顺手传 True」的机会。
    if m == 0:
        raise VacuousAnchor(new_size=n, new_root=new_root)

    # `proof` 必须在 ⓪ **之后**才物化（R4A-1）：实测原来放在 ⓪ 之前，抛的虽然是
    # `VacuousAnchor`，但 proof 的 `__bool__/__iter__/__len__` 已被调用过；非可迭代的
    # proof 会先抛 `TypeError`——「没有锚」这个语义在那类输入下根本没被表达出来。
    path = list(proof or [])

    # ① 先比尺寸
    if m > n:
        raise ChainRewriteDetected(
            ChainRewriteDetected.STEP_SIZE_REGRESSION,
            old_size=m, new_size=n, old_root=old_root, new_root=new_root,
            detail=(f"旧 checkpoint 的 tree_size={m} 比新的 {n} 还大；"
                    f"历史只增不减，尺寸倒退说明前面的记录被换过或丢了。"))

    # ② 再比 root
    if m == n:
        if old_root != new_root:
            raise ChainRewriteDetected(
                ChainRewriteDetected.STEP_ROOT_MISMATCH,
                old_size=m, new_size=n, old_root=old_root, new_root=new_root,
                detail=(f"tree_size 都是 {m}，但 root 不同——同一批事件被换过内容"
                        f"（或旧 STH 拿错了）。"))
        return None

    # ③ 最后验 proof
    if not verify_consistency(old_root, new_root, m, n, path):
        raise ChainRewriteDetected(
            ChainRewriteDetected.STEP_PROOF_REJECTED,
            old_size=m, new_size=n, old_root=old_root, new_root=new_root,
            detail=(f"尺寸从 {m} 长到 {n}，但 consistency proof 验不过"
                    f"（proof 长 {len(path)}）：新树不是旧树的纯追加扩展。"))
    return None


# ── store 侧的薄封装 ────────────────────────────────────────────────────────

def save_sth(store, sth: dict) -> dict:
    """校验形状后交给 ``store.append``。不是 STH 的东西不许进 checkpoint 链。

    **同 size 判重**（第二轮复核 N-2 / 第四轮A R4A-4）：写之前先问 ``store.by_size(n)``。
    - 同 size **同 root 同 prev** → **幂等返回**（不重复写），回的是盘上那张的**拷贝**；
    - 同 size **不同 root** → 抛 `CheckpointConflict`（带两份 root）；
    - 同 size 同 root 但 **prev 不同** → 抛 `CheckpointConflict`（回执链分叉）。

    `timestamp` 不同**不算**冲突（钟差正常），所以不拿它判重。

    为什么这道闸非有不可：D-1 骂的「追加一条伪造 checkpoint 顶掉旧的」在 store 层
    会**原样再现**——复核实测先写真卡再写同 size 伪造卡，`load_sth(store, 5)`
    返回伪造那张且不报错。而「同 size 不同 root」本身就是改写证据（同一批事件不可能
    有两棵不同的树），**这是唯一能免费检出它的地方**：`verify_extension` 只看调用方
    递进来的两张卡，看不见 store 里已经躺着一张同尺寸不同根的。

    幂等返回走 ``dict(existing)``（R4A-3）：原样返回 store 那一行的话，调用方改返回值
    就把 **store 污染**了——`load_sth` 那边本来就用 `dict(raw)` 拷，两边必须一致。

    store 里那张同 size 的卡若**读不懂**（形状坏）→ 抛 `MalformedSTH`，不写：
    一张读不懂的卡在盘上，先让人来看，别静默盖掉。

    ⚠️ 只问 `by_size` 一次：store 里若预存**多张**同 size 的卡，只比它返回的那一张
    （协议要求实现方保证同 size 至多一张，见 `CheckpointStore` 的前置条件）。
    """
    if not validate_sth(sth):
        raise MalformedSTH("这张不是合格的 STH，不写进 checkpoint 链。")
    size = int(sth["tree_size"])
    existing = store.by_size(size)
    if existing is not None:
        if not validate_sth(existing):
            raise MalformedSTH(f"store 里已有一张 tree_size={size} 的卡但读不懂，"
                               f"先让人来看，这次没写。")
        stored_root = str(existing["root_hash"]).strip()
        incoming_root = str(sth["root_hash"]).strip()
        stored_prev = existing.get("prev_checkpoint_hash")
        incoming_prev = sth.get("prev_checkpoint_hash")
        stored_prev = str(stored_prev).strip() if stored_prev is not None else None
        incoming_prev = str(incoming_prev).strip() if incoming_prev is not None else None
        if stored_root != incoming_root or stored_prev != incoming_prev:
            raise CheckpointConflict(size=size, stored_root=stored_root,
                                     incoming_root=incoming_root,
                                     stored_prev=stored_prev, incoming_prev=incoming_prev)
        return dict(existing)           # 幂等：不重复写；拷贝，别让调用方污染 store
    store.append(dict(sth))             # 浅拷贝：别让 store 与调用方共享同一个 dict
    return sth


def load_sth(store, size: int) -> dict | None:
    """按 `tree_size` 取一张 checkpoint（走 ``by_size(n)``）。

    **必须给 `size`**（D-1 判决后协议里已无 `latest()`）：最新那张恰好是最容易被
    伪造的那张，不提供"给我最新的"这种口。

    没有就回 None（"没这张卡"是正常情况，不是错误）。
    取回来的是坏形状则抛 `MalformedSTH`——宁可炸，也别把一张读不懂的卡喂给判定。

    ⚠️ 这里取到的是**本地副本**，D-1 判决把它降级为**便利副本**、不再是"锚"。
    拿它做 `verify_extension` 的 `old_sth` **不算数**——同一个攻击者能改它。
    真正的锚是作者**离线留档**的旧回执，由调用方自己传进来。
    """
    raw = store.by_size(int(size))
    if raw is None:
        return None
    if not validate_sth(raw):
        raise MalformedSTH("store 里取出来的不是合格的 STH。")
    return dict(raw)


def prev_link_ok(old_sth: dict, new_sth: dict) -> bool:
    """新 STH 的 `prev_checkpoint_hash` 是否正好指向旧 STH 的指纹。

    **裁定（需求方 2026-12-11）：保留为可调用、可测的独立检查，不做硬闸。**
    它是**第二条证据**（proof 钉的是树，prev 链钉的是回执序列），
    **接外部留档后才可前置**——**不进 `verify_extension` 的主路径**。

    为什么不做硬闸（裁定给的三条）：
    1. `prev_checkpoint_hash` 那条链**本身就存在可写文件里，自指**。做成硬闸得到的是
       「看起来验过了」而不是「验到了」——正是 D-1 骂的那种错觉。
    2. 它只有在「链存在外部留档」时才是一条独立证据；外部留档是 S7 的事，
       现在拿它当闸 = 用一个还不存在的保证去拦合法调用。
    3. 硬闸会让「第一次写 checkpoint（`prev=None`）」这种完全合法的调用报错，
       逼着人加白名单，白名单一多闸就漏了。

    不 `.lower()` 归一（D-4）：大写 hex 直接算对不上。
    """
    if not isinstance(old_sth, dict) or not isinstance(new_sth, dict):
        return False
    prev = str(new_sth.get("prev_checkpoint_hash") or "").strip()
    return bool(prev) and prev == sth_hash(old_sth)
