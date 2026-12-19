# -*- coding: utf-8 -*-
r"""审查图景锚点 B：Merkle 树 + Signed Tree Head（纯算法层）。

参考 RFC 6962 的树结构（RFC 9162 是 Experimental，本模块**不**声称「RFC 规定必须」）。
只用 stdlib，**不 import 任何 loom 模块**——它永不成环，谁都能测；核心运行
（`loom/auditlog.py`）与锚文件模块按同一套哈希口径对接即可。

哈希口径（三方约定，改口径必须同时改所有调用方）
    leaf_hash(d)    = sha256(b"\x00" + d)
    node_hash(l, r) = sha256(b"\x01" + unhex(l) + unhex(r))
    空树 root        = sha256(b"")
    单叶 MTH({d})    = leaf_hash(d)
    MTH(D[n]), n>1  = H(0x01 || MTH(D[0:k]) || MTH(D[k:n])), k = 小于 n 的最大 2 的幂

`leaves` 一律是**叶哈希**（64 位 hex 字符串）的序列，不是原始数据——原始数据先用
`leaf_hash()` 编一次。这样 `auditlog.py` 可以直接把事件自己的 `event_hash` 当叶，
两边不用再约定「取事件的哪一段来当叶」。

**hex 口径：只认小写**（0.9.1 D-4）。大写 hex 一律**拒绝**，绝不 `.lower()` 悄悄归一——
`auditlog._is_hex64` 只认小写，两边声明的是同一套口径，就必须真的同一套。
签名里声明的 hex 参数（`node_hash` 的左右、`verify_inclusion` 的叶与根、
`verify_consistency` 的两个根、`make_sth` 的 `prev_checkpoint_hash`）形状不对就**抛错**
（那是调用方的错）；只有 **proof 列表里的元素**是不可信内容，形状不对回 False——
校验函数崩在攻击者递过来的数据上是不应该的。

边界（防误用）
    锚点只回答两个问题：`inclusion_proof` →「这一条确实在这棵树里」；
    `consistency_proof` →「新树是不是旧树的纯追加扩展」。
    它**不**回答「该查的格子都查了吗」——完整性由 coverage bitmap / expected_cells 承担。
    别把本模块当成完整性证明：它是「防篡改」，不是「防漏检」。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
from typing import Sequence

__all__ = [
    "EMPTY_ROOT",
    "STH_FIELDS",
    "leaf_hash",
    "leaf_hash_of_data",
    "node_hash",
    "merkle_root",
    "largest_pow2_below",
    "inclusion_proof",
    "verify_inclusion",
    "consistency_proof",
    "verify_consistency",
    "make_sth",
    "sth_hash",
    "validate_sth",
]

#: 64 位 hex，**只认小写**（0.9.1 D-4）。大写一律拒绝，不做 `.lower()` 归一——
#: `auditlog._is_hex64` 也是只认小写，两边声明同一套口径就必须真的同一套。
_HEX64 = re.compile(r"\A[0-9a-f]{64}\Z")

#: 空树的树根 = sha256(b"")。RFC 6962 §2.1 的空树约定。
EMPTY_ROOT = hashlib.sha256(b"").hexdigest()

#: STH 的五个字段（顺序即文档顺序，不是 JSON 键序——`sth_hash` 自己按键排序）。
#: `signature` 本版预留为 None（0.9.1 不做 OS keystore / TPM）。
STH_FIELDS = (
    "tree_size",
    "root_hash",
    "timestamp",
    "prev_checkpoint_hash",
    "signature",
)


# ── 基础哈希 ────────────────────────────────────────────────────────────────

def _as_bytes(data) -> bytes:
    """把叶数据规整成 bytes。str 按 UTF-8（与项目其余落盘口径一致）。"""
    if isinstance(data, bytes):
        return data
    if isinstance(data, bytearray):
        return bytes(data)
    if isinstance(data, memoryview):
        return data.tobytes()
    return str(data).encode("utf-8")


def leaf_hash(data) -> str:
    """叶哈希 = sha256(0x00 || data)。

    前面那个 0x00 是**域分离**：防止有人拿"叶数据"去冒充"内部节点"。
    两个域分开，同一串字节不可能既是叶又是节。
    """
    return hashlib.sha256(b"\x00" + _as_bytes(data)).hexdigest()


def _unhex32(h) -> bytes:
    """64 位小写 hex → 32 字节。不合格就抛 ValueError（这是编程错误，不该静默）。"""
    if not isinstance(h, str):
        raise ValueError(f"节点哈希必须是 64 位小写 hex 字符串，收到 {type(h).__name__}")
    s = h.strip()
    if not _HEX64.match(s):
        raise ValueError(f"不是 64 位小写 hex（0.9.1 D-4 只认小写）：{h!r}")
    return bytes.fromhex(s)


def node_hash(left: str, right: str) -> str:
    """内部节点 = sha256(0x01 || unhex(left) || unhex(right))。

    `left` / `right` 是 hex（先 unhex 再拼），不是 hex 文本直接接字符串——
    这一步错了整棵树都对不上，且错得很隐蔽。
    """
    return hashlib.sha256(b"\x01" + _unhex32(left) + _unhex32(right)).hexdigest()


def _node_hash_safe(left, right):
    """校验路径专用：形状不对返回 None 而不是抛——校验函数必须能干净地回 False。

    只有 **proof 里的元素** 走这条：它们来自不可信输入，崩在攻击者递过来的数据上
    是不应该的。签名里声明的 hex 参数（根、叶）走 `node_hash` / `_require_hex64`，直接抛。
    """
    try:
        return node_hash(left, right)
    except (ValueError, TypeError):
        return None


def _require_hex64(h, what: str) -> str:
    """签名里声明的 hex 参数：形状不对就抛（调用方的错，不是数据不可信）。"""
    if not isinstance(h, str):
        raise ValueError(f"{what} 必须是 64 位小写 hex 字符串，收到 {type(h).__name__}")
    s = h.strip()
    if not _HEX64.match(s):
        raise ValueError(f"{what} 不是 64 位小写 hex（0.9.1 D-4 只认小写）：{h!r}")
    return s


def leaf_hash_of_data(data) -> str:
    """给调用方自己先算叶哈希用的显式入口（0.9.1 D-5）。

    `verify_inclusion` 只收**叶哈希**，不再自动判定"这一串是 hex 还是原始数据"——
    那个二义性是 D-5 点名的缺陷：一段**恰好**是 64 位 hex 的原始数据会被误当成哈希，
    而这种误判是静默的。拆开之后，想验原始数据就自己先过这一道，语义不再有歧义。
    """
    return leaf_hash(data)


# ── 树根 ────────────────────────────────────────────────────────────────────

def largest_pow2_below(n: int) -> int:
    """小于 n 的最大 2 的幂（RFC 6962 拆分里的 k）。n 至少要 2。"""
    if n < 2:
        raise ValueError(f"largest_pow2_below 需要 n >= 2，收到 {n}")
    return 1 << ((n - 1).bit_length() - 1)


def merkle_root(leaves: Sequence[str]) -> str:
    """MTH(D[n])：空树 → sha256(b"")；单叶 → 该叶；多叶按「最大 2 的幂」拆分。

    实现是**自底向上栈式**：每个叶压栈，栈顶两块子树同高就合并。处理后栈里剩下的
    是 n 的二进制分解（自左向右、高到低），再**从右往左**折一次就是 RFC 的树根。

    ⚠️ 折叠方向必须是右嵌套（`H(左块, 右边折出来的结果)`），**不是**从左往右累加。
    这条是暴力参照抓出来的：n=7 时左折叠给出 `H(H(D0..3, D4..5), D6)`，
    RFC 要的是 `H(D0..3, H(D4..5, D6))`。2 的幂只有一个栈块、看不出差别，
    非 2 的幂全错——所以参照必须全量比，不能只挑几个 size 抽查。

    这样不用递归切列表，n 大时也不复制内存。

    等价性由测试里的**朴素递归参照**逐 size（0..64 全量）钉住——这里只是快，
    判据在那个参照实现手里。

    ⚠️ **树钉不住坏行**（0.9.1 D-3）：
    `tree_size` 是**有效记录数**，坏行（崩溃遗留的半行、隔离出来的坏行）**不入树**。
    所以锚点**不承诺**坏行的存在与否——它只钉「入树的那批有效记录」。
    相应地 `inclusion_proof` 的 `index` 是**过滤后的序号**，不是物理行号：
    调用方要拿物理行号自己映射，别把这个 index 当成 `events.jsonl` 的行号用。
    """
    seq = list(leaves)
    n = len(seq)
    if n == 0:
        return EMPTY_ROOT
    if n == 1:
        return seq[0]

    stack: list[tuple[int, str]] = []      # (子树叶数, 子树根)
    for h in seq:
        stack.append((1, h))
        while len(stack) >= 2 and stack[-1][0] == stack[-2][0]:
            size, right = stack.pop()
            _, left = stack.pop()
            merged = _node_hash_safe(left, right)
            if merged is None:              # 叶不是合法 hex：抛，不返回半截根
                raise ValueError(f"叶不是 64 位 hex：{left!r} / {right!r}")
            stack.append((size * 2, merged))

    # 从右往左折（右嵌套）：栈里最右的那块是树的最右子树根，它左边每块依次包上去。
    acc = stack[-1][1]
    for _size, h in reversed(stack[:-1]):
        merged = _node_hash_safe(h, acc)
        if merged is None:
            raise ValueError(f"叶不是 64 位 hex：{h!r}")
        acc = merged
    return acc


# ── inclusion proof ─────────────────────────────────────────────────────────

def _path(m: int, lo: int, hi: int, leaves: Sequence[str], out: list[str]) -> None:
    """PATH(m, D[lo:hi])，按 RFC 6962 §2.1.1 的递归定义追加到 `out`。

    顺序是「深 → 浅」：先递归到底、再追加这一层的兄弟。校验端**从末尾往前**取
    （见 `_recon_inclusion`），两边必须严格对称。
    """
    n = hi - lo
    if n == 1:
        return
    k = largest_pow2_below(n)
    if m < k:
        _path(m, lo, lo + k, leaves, out)
        out.append(merkle_root(leaves[lo + k:hi]))
    else:
        _path(m - k, lo + k, hi, leaves, out)
        out.append(merkle_root(leaves[lo:lo + k]))


def inclusion_proof(leaves: Sequence[str], index: int) -> list[str]:
    """第 `index` 个叶到树根的审计路径（兄弟哈希，深 → 浅）。

    ⚠️ `index` 是**过滤后的序号**（0.9.1 D-3），不是 `events.jsonl` 的物理行号：
    坏行不入树，所以有效记录的序号与物理行号会错开。要物理行号，调用方自己映射。

    空树/越界抛 ValueError：这两种都是调用方的编程错误，不是"验证失败"。
    """
    seq = list(leaves)
    n = len(seq)
    if n == 0:
        raise ValueError("空树没有 inclusion proof")
    try:
        idx = int(index)
    except (TypeError, ValueError):
        raise ValueError(f"index 必须是整数，收到 {index!r}") from None
    if idx < 0 or idx >= n:
        raise ValueError(f"index={idx} 越界（树有 {n} 个叶）")
    out: list[str] = []
    _path(idx, 0, n, seq, out)
    return out


def _recon_inclusion(m: int, n: int, proof: list[str], leaf_h: str):
    """用 proof 从叶往上重算子树根；形状不对返回 None。

    取用顺序：**先弹末尾**（这一层的兄弟），再递归进里面。
    PATH 的列表是 [最深, …, 最外]，所以末尾才是当前层要的那一块。
    """
    if n == 1:
        return leaf_h
    if not proof:
        return None
    k = largest_pow2_below(n)
    sib = proof.pop()                       # 末尾 = 这一层的兄弟
    if m < k:
        inner = _recon_inclusion(m, k, proof, leaf_h)
        if inner is None:
            return None
        return _node_hash_safe(inner, sib)   # inner 是左子
    inner = _recon_inclusion(m - k, n - k, proof, leaf_h)
    if inner is None:
        return None
    return _node_hash_safe(sib, inner)       # sib 是左子


def verify_inclusion(leaf_hash_hex: str, index: int, tree_size: int,
                     proof: Sequence[str], root: str) -> bool:
    """验「`leaf_hash_hex` 确实在同一棵 size=`tree_size`、根=`root` 的树里」。

    **只收叶哈希**（0.9.1 D-5）：第一个参数是 64 位小写 hex 的**叶哈希**，不是原始数据。
    想验原始数据，调用方自己先过 `leaf_hash_of_data(data)`——不再有"这串是 hex 还是数据"
    的自动判定（那个二义性会让一段**恰好** 64 位 hex 的原始数据被静默误当成哈希）。

    抛错 vs 回 False 的分界（**写死，别混**）：
    - `leaf_hash_hex` / `root` 形状不对（含**大写 hex**）→ **抛 ValueError**。
      0.9.1 D-4：只认小写，大写一律拒绝，**不 `.lower()` 悄悄归一**。
      这两个是签名里声明的参数，形状不对是调用方的错，静默归一会把口径漂移藏起来。
    - `index` / `tree_size` 越界 → **回 False**。"第 5 片在不在 size=3 的树里"是个
      问得住的问题，答案是"不在"，不是"你参数写错了"。
    - `proof` 里的元素形状不对 → **回 False**。proof 来自不可信输入，
      崩在攻击者递过来的数据上是不应该的。
    """
    leaf_h = _require_hex64(leaf_hash_hex, "leaf_hash_hex")
    want = _require_hex64(root, "root")
    try:
        n = int(tree_size)
        idx = int(index)
    except (TypeError, ValueError):
        return False
    if n <= 0 or idx < 0 or idx >= n:
        return False
    if n == 1:
        return len(list(proof)) == 0 and leaf_h == want
    rest = list(proof)
    try:
        got = _recon_inclusion(idx, n, rest, leaf_h)
    except Exception:                        # noqa: BLE001 - proof 不可信，一律 False
        return False
    if got is None or rest:                  # 还剩元素 = proof 比树形状更长
        return False
    return got == want


# ── consistency proof ───────────────────────────────────────────────────────

def _subproof(m: int, lo: int, hi: int, leaves: Sequence[str], b: bool,
              out: list[str]) -> None:
    """SUBPROOF(m, D[lo:hi], b)，RFC 6962 §2.1.2。顺序同样「深 → 浅」。"""
    n = hi - lo
    if m == n:
        if not b:
            out.append(merkle_root(leaves[lo:hi]))
        return
    k = largest_pow2_below(n)
    if m <= k:
        _subproof(m, lo, lo + k, leaves, b, out)
        out.append(merkle_root(leaves[lo + k:hi]))
    else:
        _subproof(m - k, lo + k, hi, leaves, False, out)
        out.append(merkle_root(leaves[lo:lo + k]))


def consistency_proof(old_leaves: Sequence[str], new_leaves: Sequence[str]) -> list[str]:
    """证明「`new_leaves` 是 `old_leaves` 的纯追加扩展」。

    **签名（供 `auditlog.py` / 锚文件模块对接）**：
        consistency_proof(old_leaves: Sequence[str], new_leaves: Sequence[str]) -> list[str]
    - 两个参数都是**叶哈希**序列（hex），不是原始数据；
    - 返回空列表有两种含义：①`old` 是空树（空前缀，无需证明）；②`old == new`；
    - `old_leaves` 不是 `new_leaves` 的前缀时抛 ValueError——**不生成没意义的证明**；
      拿错 old 的那一方应该在校验端看到 False，而不是拿到一份"看起来像样"的证明。
    """
    old = list(old_leaves)
    new = list(new_leaves)
    m, n = len(old), len(new)
    if m > n:
        raise ValueError(f"旧树比新树大（{m} > {n}），不是追加扩展")
    if n and old != new[:m]:
        raise ValueError("old_leaves 不是 new_leaves 的前缀——不是追加扩展，无法生成一致性证明")
    if m == 0 or m == n:
        return []
    out: list[str] = []
    _subproof(m, 0, n, new, True, out)
    return out


def _recon(m: int, n: int, b: bool, proof: list[str], old_root: str):
    """用 proof 重算 (旧子树根, 新子树根)；形状不对返回 None。

    `b=True` 的那个底（m==n 且 b 为真）返回的是**已知的 old_root**：
    `b` 只沿着「取前缀 D[0:k]」的那一支往下传，所以走到它时那段前缀恰好就是整棵旧树。
    这不是猜——是 SUBPROOF 的定义决定的。
    """
    if m == n:
        if b:
            return old_root, old_root
        if not proof:
            return None
        h = proof.pop()
        return h, h
    if not proof:
        return None
    k = largest_pow2_below(n)
    sib = proof.pop()                        # 末尾 = 这一层的兄弟
    if m <= k:
        inner = _recon(m, k, b, proof, old_root)
        if inner is None:
            return None
        new = _node_hash_safe(inner[1], sib)
        if new is None:
            return None
        return inner[0], new
    inner = _recon(m - k, n - k, False, proof, old_root)
    if inner is None:
        return None
    old = _node_hash_safe(sib, inner[0])
    new = _node_hash_safe(sib, inner[1])
    if old is None or new is None:
        return None
    return old, new


def verify_consistency(old_root: str, new_root: str, old_size: int, new_size: int,
                       proof: Sequence[str]) -> bool:
    """验「新树是旧树的纯追加扩展」。**这是防「整链重算」的那道闸。**

    纯链内 hash 校验拦不住攻击者把整条链连同 prev_hash 全部重算；但只要手里留着
    一张旧 checkpoint（`old_root` + `old_size`），这条证明就把新树钉死在旧前缀上。

    `old_size == 0` 时返回「proof 为空」——空树是任何树的空前缀，这一格无需证明
    （也因此别拿 size=0 的旧 checkpoint 当证据，它什么也钉不住）。

    ⚠️ `old_root` / `new_root` 形状不对（含**大写 hex**）→ **抛 ValueError**（0.9.1 D-4）。
    这两个是签名里声明的参数，不 `.lower()` 悄悄归一；`proof` 元素仍回 False。
    """
    want_old = _require_hex64(old_root, "old_root")
    want_new = _require_hex64(new_root, "new_root")
    try:
        m, n = int(old_size), int(new_size)
    except (TypeError, ValueError):
        return False
    if m < 0 or n < 0 or m > n:
        return False
    rest = list(proof)
    if m == 0:
        return len(rest) == 0
    if m == n:
        return len(rest) == 0 and want_old == want_new
    if not rest:
        return False
    try:
        got = _recon(m, n, True, rest, want_old)
    except Exception:                        # noqa: BLE001 - proof 不可信，一律 False
        return False
    if got is None or rest:
        return False
    return got[0] == want_old and got[1] == want_new


# ── Signed Tree Head ────────────────────────────────────────────────────────

def _now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def make_sth(leaves: Sequence[str], *, prev_checkpoint_hash: str | None = None,
             timestamp: str | None = None) -> dict:
    """按当前叶集合造一张 STH（checkpoint）。dict 即可，不引入新依赖。

    字段：`tree_size` / `root_hash` / `timestamp`(ISO8601) / `prev_checkpoint_hash` /
    `signature`。`signature` 本版**恒为 None**——0.9.1 不做 OS keystore / TPM，只留字段；
    真签名落地时改这个函数，别改结构（老回执还在盘上）。

    ⚠️ **`tree_size` = 有效记录数**（0.9.1 D-3）：坏行不入树，
    所以它**不是** `events.jsonl` 的物理行数。锚点不承诺坏行的存在与否。

    `prev_checkpoint_hash` 给了就必须是 64 位**小写** hex，否则抛 ValueError（D-4）：
    不 `.lower()` 悄悄归一——`auditlog._is_hex64` 只认小写，两边口径必须真的同一套。
    """
    seq = list(leaves)
    prev = _require_hex64(prev_checkpoint_hash, "prev_checkpoint_hash") \
        if prev_checkpoint_hash else None
    return {
        "tree_size": len(seq),
        "root_hash": merkle_root(seq),
        "timestamp": timestamp or _now_iso(),
        "prev_checkpoint_hash": prev,
        "signature": None,
    }


def sth_hash(sth: dict) -> str:
    """STH 的规范指纹：键排序、紧凑分隔符的 JSON 的 sha256。

    **这是本模块自己的口径，不是 RFC 内容**——它的唯一用途是给下一张 STH 的
    `prev_checkpoint_hash` 提供一个确定的链式指针（回执之间串成一条链）。
    所以键集合固定取 `STH_FIELDS`，多出来的键不参与（免得加个字段就把历史指纹全废掉）。
    """
    body = {k: (sth or {}).get(k) for k in STH_FIELDS}
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def validate_sth(sth) -> bool:
    """STH 的形状检查（**不验签名**——本版没有签名可验）。

    只查结构与内部自洽：字段齐、类型对、hex 是 64 位小写、`tree_size` 与
    `root_hash` 两个方向都要自洽（空树配空树根；非空树的根不可能是空树根）、
    以及 `prev_checkpoint_hash` 的形状。它不是"这张 STH 可信"的意思，
    可信与否由回执/锚文件那条链决定。

    ⚠️ **本函数不提供真实性保证**：返回 True 只说明"长得像一张 STH"，
    不说明它没被伪造。将来若有人想验签，别拿它当验签用——
    0.9.1 的 `signature` 恒为 None 是**设计**，不是缺陷。
    """
    if not isinstance(sth, dict):
        return False
    if any(k not in sth for k in STH_FIELDS):
        return False
    size = sth.get("tree_size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        return False
    root = sth.get("root_hash")
    if not isinstance(root, str) or not _HEX64.match(root.strip()):
        return False
    ts = sth.get("timestamp")
    if not isinstance(ts, str) or not ts.strip():
        return False
    prev = sth.get("prev_checkpoint_hash")
    if prev is not None and (not isinstance(prev, str) or not _HEX64.match(prev.strip())):
        return False
    sig = sth.get("signature")
    if sig is not None and not isinstance(sig, str):
        return False
    # 内部自洽（N-3，两个方向都要查）：
    #   size==0 ⇒ 根必须是空树根；size>0 ⇒ 根**不可能**是空树根。
    # 原来只查了前一个方向，于是 `size=100 + root=EMPTY_ROOT` 这种自相矛盾的卡
    # 能过；它一旦进判定，就会被报成「历史被改写」，而不是「卡读不懂」——
    # 正是 `MalformedSTH` 那条 docstring 要避免的混淆。
    #
    # 这里**不 `.lower()`**（N-4）：上面 `_HEX64` 已经保证是小写，再归一就是陷阱——
    # 将来若放宽 `_HEX64`，这行会静默归一，和本模块「绝不 `.lower()`」的口径打架。
    r = root.strip()
    if size == 0 and r != EMPTY_ROOT:
        return False
    if size > 0 and r == EMPTY_ROOT:
        return False
    return True
