# -*- coding: utf-8 -*-
"""S8 语义层（`loom/audit_checkpoint.py`）的验收测试。

**判据在独立参照手里**：`_naive_root` 用 `hashlib` 按 RFC 6962 的定义手写树根
（不调 `audit_merkle` 的任何函数），证明本身由 `audit_merkle` 生成，
但"新旧根对不对得上"由参照说了算。

需求方点名的七条全覆盖：纯追加通过 / 旧前缀被改（同 size 不同 root）/ 尺寸倒退 /
proof 截断 / 拿错旧 STH / old_size=0 / old==new。

另加三条本轮新增的：
- **判定顺序的实证**：尺寸倒退必须在**碰 proof 之前**就报（用一份"合法但没用上"
  的 proof 反证——同一份 proof 用在正确方向上是过的，所以失败只可能来自尺寸判定）；
- **D-1 口径**：`store` 协议里没有 `latest()`，`old_sth` 必须外部传入；
- **D-4**：大写 hex 一律拒绝，不 `.lower()` 归一。
"""
from __future__ import annotations

import hashlib

import pytest

from loom.audit_checkpoint import (
    ChainRewriteDetected,
    CheckpointConflict,
    CheckpointStore,
    MalformedSTH,
    VacuousAnchor,
    load_sth,
    prev_link_ok,
    save_sth,
    verify_extension,
)
from loom.audit_merkle import consistency_proof, make_sth, sth_hash


# ── 独立参照（不调被测模块的树根）───────────────────────────────────────────

def _leaf(i: int) -> str:
    return hashlib.sha256(b"\x00" + f"事件-{i}".encode("utf-8")).hexdigest()


def _naive_root(leaves: list[str]) -> str:
    """RFC 6962 MTH(D[n]) 的朴素递归，手写。"""
    n = len(leaves)
    if n == 0:
        return hashlib.sha256(b"").hexdigest()
    if n == 1:
        return leaves[0]
    k = 1
    while k * 2 < n:
        k *= 2
    return hashlib.sha256(
        b"\x01" + bytes.fromhex(_naive_root(leaves[:k]))
        + bytes.fromhex(_naive_root(leaves[k:]))).hexdigest()


def _leaves(n: int, start: int = 0) -> list[str]:
    return [_leaf(i) for i in range(start, start + n)]


def _sth_of(leaves: list[str], **kw) -> dict:
    """造一张 STH，但 `root_hash` 用**参照**算，不信被测的 merkle_root。"""
    sth = make_sth(leaves, **kw)
    sth["root_hash"] = _naive_root(leaves)
    return sth


def _grow(m: int, n: int):
    """old = 前 m 个叶；new = old + 追加的 n-m 个叶。返回 (old_sth, new_sth, proof)。

    要求 `n >= m`——尺寸倒退的用例自己造（见 `_shrink`），别让辅助函数悄悄
    生成一份"等大两棵树"（那正是首跑 4 条失败的根因）。
    """
    assert 0 <= m <= n, "要尺寸倒退请用 _shrink"
    old_leaves = _leaves(m)
    new_leaves = old_leaves + _leaves(n - m, start=m)
    return (_sth_of(old_leaves), _sth_of(new_leaves),
            consistency_proof(old_leaves, new_leaves))


def _shrink(m: int, n: int):
    """**新树比旧树小**（m > n）：返回 (old_sth, new_sth, junk_proof)。

    故意返回一个**合法但用不上**的 proof（从别的对生成的），
    用来实证"尺寸倒退在碰 proof 之前就报"。
    """
    assert m > n
    big = _leaves(m)
    small = big[:n]                      # 新树 = 旧树的前缀 ⇒ 尺寸倒退
    other_old, other_new, other_proof = _grow(2, 7)   # 一份与本用例无关的合法 proof
    del other_old, other_new
    return _sth_of(big), _sth_of(small), other_proof


class _MemStore:
    """内存假实现——**只用来证明协议够用**，不是 store 的实现。

    刻意**不实现** `latest()`（D-1 判决后协议里没这方法）。
    """

    def __init__(self) -> None:
        self.rows: list[dict] = []

    def append(self, sth: dict) -> None:
        self.rows.append(dict(sth))

    def by_size(self, n: int) -> dict | None:
        for r in reversed(self.rows):
            if int(r.get("tree_size", -1)) == int(n):
                return dict(r)
        return None


# ── ① 纯追加通过 ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("m,n", [(1, 2), (1, 3), (2, 5), (3, 7), (5, 8), (8, 13),
                                 (16, 17), (63, 64), (64, 65), (100, 129),
                                 (127, 128), (128, 255), (255, 257)])
def test_pure_append_passes(m, n):
    old_sth, new_sth, proof = _grow(m, n)
    assert verify_extension(old_sth, new_sth, proof) is None


@pytest.mark.parametrize("m", range(1, 33))
def test_pure_append_all_m_up_to_32(m):
    old_sth, new_sth, proof = _grow(m, m + 5)
    assert verify_extension(old_sth, new_sth, proof) is None


# ── ② 旧前缀被改（同 size 不同 root）─────────────────────────────────────────

def test_same_size_different_root_is_rewrite():
    old_sth, new_sth, _ = _grow(10, 10)
    assert old_sth["root_hash"] == new_sth["root_hash"]      # 正常：同一批
    tampered = dict(new_sth)
    tampered["root_hash"] = _naive_root(_leaves(10, start=500))   # 换一批内容
    with pytest.raises(ChainRewriteDetected) as ei:
        verify_extension(old_sth, tampered, [])
    assert ei.value.step == ChainRewriteDetected.STEP_ROOT_MISMATCH
    assert ei.value.old_size == 10 and ei.value.new_size == 10


def test_old_prefix_tampered_same_size():
    """同一批事件换了内容、树大小没变。"""
    old_sth, _new, _p = _grow(12, 12)
    bad = _leaves(12)
    bad[3] = _leaf(4242)
    forged = _sth_of(bad)
    with pytest.raises(ChainRewriteDetected) as ei:
        verify_extension(old_sth, forged, [])
    assert ei.value.step == ChainRewriteDetected.STEP_ROOT_MISMATCH


# ── ③ 尺寸倒退 ──────────────────────────────────────────────────────────────

def test_size_regression_is_rewrite():
    old_sth, new_sth, proof = _shrink(20, 10)
    with pytest.raises(ChainRewriteDetected) as ei:
        verify_extension(old_sth, new_sth, proof)
    assert ei.value.step == ChainRewriteDetected.STEP_SIZE_REGRESSION
    assert ei.value.old_size == 20 and ei.value.new_size == 10
    assert "倒退" in str(ei.value)


def test_size_regression_reported_before_proof_is_touched():
    """**判定顺序的实证**：尺寸倒退必须在碰 proof 之前报。

    做法：给一份**完全合法、且在它自己的方向上能通过**的 proof，尺寸故意写反。
    若实现是"先验 proof"，它会放行或报别的 step；
    只有"先比尺寸"才会报 size_regression。
    """
    a_sth, b_sth, proof_2_to_7 = _grow(2, 7)
    # 反证：同一份 proof 用在正确方向上是过的 ⇒ proof 本身没毛病
    assert verify_extension(a_sth, b_sth, proof_2_to_7) is None
    # 把尺寸对调成 7 → 2：必须是 size_regression，而不是"proof 验不过"
    with pytest.raises(ChainRewriteDetected) as ei:
        verify_extension(b_sth, a_sth, proof_2_to_7)
    assert ei.value.step == ChainRewriteDetected.STEP_SIZE_REGRESSION


def test_size_regression_even_with_garbage_proof():
    """尺寸倒退时，proof 是什么都不影响结论（它压根没被读）。"""
    old_sth, new_sth, _ = _shrink(9, 4)
    for junk in ([], ["不是hex"], [_leaf(1)] * 5, None):
        with pytest.raises(ChainRewriteDetected) as ei:
            verify_extension(old_sth, new_sth, junk)
        assert ei.value.step == ChainRewriteDetected.STEP_SIZE_REGRESSION


# ── ④ proof 截断 / ⑤ 拿错旧 STH ─────────────────────────────────────────────

def test_truncated_proof_is_rejected():
    old_sth, new_sth, proof = _grow(10, 17)
    with pytest.raises(ChainRewriteDetected) as ei:
        verify_extension(old_sth, new_sth, proof[:-1])
    assert ei.value.step == ChainRewriteDetected.STEP_PROOF_REJECTED


def test_empty_proof_when_grown_is_rejected():
    old_sth, new_sth, _ = _grow(10, 17)
    with pytest.raises(ChainRewriteDetected) as ei:
        verify_extension(old_sth, new_sth, [])
    assert ei.value.step == ChainRewriteDetected.STEP_PROOF_REJECTED


def test_extra_element_in_proof_is_rejected():
    old_sth, new_sth, proof = _grow(10, 17)
    with pytest.raises(ChainRewriteDetected) as ei:
        verify_extension(old_sth, new_sth, list(proof) + [_leaf(999)])
    assert ei.value.step == ChainRewriteDetected.STEP_PROOF_REJECTED


def test_swapped_proof_is_rejected():
    old_sth, new_sth, proof = _grow(10, 17)
    swapped = list(proof)
    swapped[0], swapped[1] = swapped[1], swapped[0]
    with pytest.raises(ChainRewriteDetected) as ei:
        verify_extension(old_sth, new_sth, swapped)
    assert ei.value.step == ChainRewriteDetected.STEP_PROOF_REJECTED


def test_wrong_old_sth_is_rejected():
    """拿错旧 STH：尺寸对了，但根是另一棵树的。"""
    _o, new_sth, proof = _grow(10, 17)
    other = _sth_of(_leaves(10, start=500))          # 另一批 10 条
    with pytest.raises(ChainRewriteDetected) as ei:
        verify_extension(other, new_sth, proof)
    assert ei.value.step == ChainRewriteDetected.STEP_PROOF_REJECTED


# ── ⑥ old_size = 0 ──────────────────────────────────────────────────────────

def test_empty_old_prefix_is_vacuous_always():
    """N-1 / R4A-2：`old_size == 0` **恒**抛 `VacuousAnchor`，**没有放行开关**。

    复核实测：改之前 `verify_extension(sth([]), sth(任意), [])` **静默 PASS**，
    连 root 完全伪造的 new 也 PASS；作者把第一张回执（tree_size=0）当锚时
    D-1 的保护整个失效，而 API 报「通过」。
    """
    old_sth, new_sth, _ = _grow(0, 9)
    assert old_sth["tree_size"] == 0
    with pytest.raises(VacuousAnchor):
        verify_extension(old_sth, new_sth, [])
    # root 完全伪造的 new 也一样被拦（它本来也"必然通过"）
    forged = dict(new_sth)
    forged["root_hash"] = _leaf(123456)
    with pytest.raises(VacuousAnchor):
        verify_extension(old_sth, forged, [])
    # 空对空也是空的
    with pytest.raises(VacuousAnchor):
        verify_extension(old_sth, dict(old_sth), [])
    # 带 proof 也一样——⓪ 步在碰 proof 之前就拦下了
    with pytest.raises(VacuousAnchor):
        verify_extension(old_sth, new_sth, [_leaf(1)])


def test_allow_vacuous_no_longer_exists():
    """R4A-2：参数**整个删掉**。留着参数就是留着「顺手传 True」的机会。

    审查实测：放行后 N-1 的洞原样回来，而且参数走**真值判断**——
    `1` / `"yes"` / **`"false"`** / `[0]` / `(0,)` / `0.1` 全部放行。
    """
    old_sth, new_sth, _ = _grow(0, 9)
    for junk in (True, False, 1, 0, "yes", "false", [0], (0,), 0.1):
        with pytest.raises(TypeError):
            verify_extension(old_sth, new_sth, [], allow_vacuous=junk)


def test_vacuous_check_runs_before_proof_is_touched():
    """R4A-1：⓪ 步必须在**物化 proof 之前**——否则「没有锚」这个语义表达不出来。

    用 SpyProof 记下 `__bool__/__iter__/__len__` 有没有被调用；
    非可迭代的 proof 更直白：原来会先抛 `TypeError`，现在必须是 `VacuousAnchor`。
    """
    old_sth, new_sth, _ = _grow(0, 9)

    class SpyProof:
        def __init__(self):
            self.touched = []

        def __bool__(self):
            self.touched.append("__bool__")
            return True

        def __iter__(self):
            self.touched.append("__iter__")
            return iter([])

        def __len__(self):
            self.touched.append("__len__")
            return 0

    spy = SpyProof()
    with pytest.raises(VacuousAnchor):
        verify_extension(old_sth, new_sth, spy)
    assert spy.touched == [], f"proof 在 ⓪ 步之前被碰过了：{spy.touched}"

    # 非可迭代 proof：必须是 VacuousAnchor，不是 TypeError
    with pytest.raises(VacuousAnchor):
        verify_extension(old_sth, new_sth, 12345)


def test_vacuous_anchor_is_not_a_chain_rewrite():
    """它**不是**改写证据：这里什么都没被改写，是「你手里没有锚」。

    报成 `ChainRewriteDetected` 会是假警报，所以刻意不继承。
    """
    assert not issubclass(VacuousAnchor, ChainRewriteDetected)
    old_sth, new_sth, _ = _grow(0, 9)
    with pytest.raises(VacuousAnchor) as ei:
        verify_extension(old_sth, new_sth, [])
    assert "不含任何信息" in str(ei.value)
    assert "没有放行开关" in str(ei.value)


# ── ⑦ old == new ────────────────────────────────────────────────────────────

def test_no_extension_passes():
    sth = _sth_of(_leaves(14))
    assert verify_extension(sth, dict(sth), []) is None


def test_no_extension_ignores_proof():
    """尺寸相同、根相同 ⇒ 无扩展，proof 不参与判定（哪怕它是垃圾）。"""
    sth = _sth_of(_leaves(14))
    assert verify_extension(sth, dict(sth), ["不是hex", _leaf(1)]) is None


# ── 形状坏掉不是「历史被改写」───────────────────────────────────────────────

def test_malformed_sth_raises_malformed_not_rewrite():
    """坏形状必须抛 MalformedSTH——与"历史被改写"是两件事，处置不同。"""
    good = _sth_of(_leaves(5))
    for bad in (None, "不是dict", 42, {},
                {k: good[k] for k in ("tree_size", "root_hash")}):
        with pytest.raises(MalformedSTH):
            verify_extension(bad, _sth_of(_leaves(9)), [])
        with pytest.raises(MalformedSTH):
            verify_extension(good, bad, [])

    bad_root = dict(good); bad_root["root_hash"] = "不是hex"
    with pytest.raises(MalformedSTH):
        verify_extension(good, bad_root, [])

    bad_size = dict(good); bad_size["tree_size"] = -1
    with pytest.raises(MalformedSTH):
        verify_extension(bad_size, _sth_of(_leaves(9)), [])


def test_malformed_is_not_a_chain_rewrite_detected():
    assert not issubclass(MalformedSTH, ChainRewriteDetected)


def test_uppercase_root_in_sth_is_malformed():
    """D-4：大写 hex 不被悄悄归一——带大写根的 STH 形状就不合格。"""
    good = _sth_of(_leaves(5))
    up = dict(good)
    up["root_hash"] = good["root_hash"].upper()
    with pytest.raises(MalformedSTH):
        verify_extension(good, up, [])


# ── 异常带得动「哪一步出的问题」──────────────────────────────────────────────

def test_exception_carries_step_and_both_sides():
    old_sth, new_sth, proof = _grow(10, 17)
    with pytest.raises(ChainRewriteDetected) as ei:
        verify_extension(old_sth, new_sth, proof[:-1])
    e = ei.value
    assert e.step == ChainRewriteDetected.STEP_PROOF_REJECTED
    assert e.old_size == 10 and e.new_size == 17
    assert e.old_root == old_sth["root_hash"]
    assert e.new_root == new_sth["root_hash"]
    d = e.to_dict()
    assert d["step"] == e.step
    assert len(d["old_root"]) == 64 and len(d["new_root"]) == 64   # 回执给全量根
    assert e.step in str(e) and "old(" in str(e) and "new(" in str(e)


def test_all_steps_are_distinct_and_named():
    steps = {ChainRewriteDetected.STEP_SIZE_REGRESSION,
             ChainRewriteDetected.STEP_ROOT_MISMATCH,
             ChainRewriteDetected.STEP_EMPTY_PREFIX,
             ChainRewriteDetected.STEP_PROOF_REJECTED,
             ChainRewriteDetected.STEP_CHECKPOINT_CONFLICT}
    assert len(steps) == 5


# ── 整链重算（这一层存在的理由）─────────────────────────────────────────────

def test_whole_chain_rewrite_is_caught():
    """攻击者改掉历史里一条，然后把整条链连同所有哈希全部重算。"""
    m, n = 12, 20
    old_sth, new_sth, proof = _grow(m, n)
    assert verify_extension(old_sth, new_sth, proof) is None

    new_leaves = _leaves(n)
    new_leaves[3] = _leaf(424242)                 # 改掉历史里的一条
    forged_sth = _sth_of(new_leaves)
    assert forged_sth["root_hash"] != new_sth["root_hash"]

    # ① 旧证明对新根
    with pytest.raises(ChainRewriteDetected) as ei:
        verify_extension(old_sth, forged_sth, proof)
    assert ei.value.step == ChainRewriteDetected.STEP_PROOF_REJECTED

    # ② 连证明也自己重算
    forged_proof = consistency_proof(new_leaves[:m], new_leaves)
    with pytest.raises(ChainRewriteDetected) as ei2:
        verify_extension(old_sth, forged_sth, forged_proof)
    assert ei2.value.step == ChainRewriteDetected.STEP_PROOF_REJECTED


# ── store 协议（D-1 后只剩 append / by_size）─────────────────────────────────

def test_store_protocol_is_runtime_checkable():
    assert isinstance(_MemStore(), CheckpointStore)
    assert not isinstance(object(), CheckpointStore)


def test_store_protocol_has_no_latest():
    """D-1 判决：`latest()` 刻意删掉——最新那张恰好是最容易被伪造的那张。"""
    assert "latest" not in CheckpointStore.__dict__
    assert hasattr(CheckpointStore, "append") and hasattr(CheckpointStore, "by_size")
    assert not hasattr(_MemStore(), "latest")


def test_save_and_load_roundtrip():
    store = _MemStore()
    assert load_sth(store, 5) is None

    a = _sth_of(_leaves(5))
    b = _sth_of(_leaves(9, start=5))
    save_sth(store, a)
    save_sth(store, b)
    assert load_sth(store, 5)["root_hash"] == a["root_hash"]
    assert load_sth(store, 9)["tree_size"] == 9
    assert load_sth(store, 999) is None                 # 没这张卡是正常情况


def test_load_requires_size():
    """`load_sth` 必须给 size——没有"给我最新的"这种口。"""
    store = _MemStore()
    save_sth(store, _sth_of(_leaves(5)))
    with pytest.raises(TypeError):
        load_sth(store)                                # 少参数


def test_save_rejects_malformed():
    store = _MemStore()
    with pytest.raises(MalformedSTH):
        save_sth(store, {"tree_size": 1})
    assert store.rows == []                              # 坏卡没进链


# ── N-2：store 层同 size 判重 ───────────────────────────────────────────────

def test_save_same_size_same_root_is_idempotent():
    """同 size 同 root 同 prev → 幂等返回，不重复写。"""
    store = _MemStore()
    sth = _sth_of(_leaves(5))
    save_sth(store, sth)
    again = _sth_of(_leaves(5))                 # 同内容再造一张（时间戳可能不同）
    got = save_sth(store, again)
    assert len(store.rows) == 1                 # 没有第二次写
    assert got["root_hash"] == sth["root_hash"]


def test_save_idempotent_return_is_a_copy():
    """R4A-3：幂等返回必须拷贝——原样返回 store 那一行的话，调用方改返回值就污染 store。

    `load_sth` 那边本来就用 `dict(raw)` 拷，两边必须一致。
    """
    store = _MemStore()
    sth = _sth_of(_leaves(5))
    save_sth(store, sth)
    got = save_sth(store, _sth_of(_leaves(5)))
    got["root_hash"] = "0" * 64
    got["tree_size"] = 999
    assert store.rows[0]["root_hash"] == sth["root_hash"]     # store 没被污染
    assert store.rows[0]["tree_size"] == 5


def test_save_same_size_same_root_different_prev_is_a_fork():
    """R4A-4：同 size 同 root 但 `prev_checkpoint_hash` 不同 → 回执链分叉。

    原来幂等**只比 root**，这种卡被静默丢弃。同一棵树两张回执指向不同前驱，
    是分叉不是重复。
    """
    store = _MemStore()
    a = _sth_of(_leaves(5), prev_checkpoint_hash=_leaf(1))
    save_sth(store, a)

    b = _sth_of(_leaves(5), prev_checkpoint_hash=_leaf(2))
    assert b["root_hash"] == a["root_hash"]           # 同一棵树
    assert b["prev_checkpoint_hash"] != a["prev_checkpoint_hash"]
    with pytest.raises(CheckpointConflict) as ei:
        save_sth(store, b)
    e = ei.value
    assert e.step == ChainRewriteDetected.STEP_CHECKPOINT_CONFLICT
    assert e.stored_prev == a["prev_checkpoint_hash"]
    assert e.incoming_prev == b["prev_checkpoint_hash"]
    assert "分叉" in str(e)
    assert len(store.rows) == 1


def test_save_ignores_timestamp_differences():
    """`timestamp` 不同**不算**冲突（钟差正常），不拿它判重。"""
    store = _MemStore()
    a = _sth_of(_leaves(5), timestamp="2026-12-11T00:00:00+08:00")
    save_sth(store, a)
    b = _sth_of(_leaves(5), timestamp="2026-12-11T09:59:59+08:00")
    assert b["timestamp"] != a["timestamp"]
    got = save_sth(store, b)
    assert len(store.rows) == 1
    assert got["root_hash"] == a["root_hash"]


def test_save_same_size_different_root_conflicts():
    """N-2：同 size 不同 root → `CheckpointConflict`，伪造卡写不进去。

    复核实测：改之前先写真卡再写同 size 伪造卡，`load_sth(store, 5)`
    **返回伪造那张且不报错**——D-1 骂的「追加一条伪造 checkpoint 顶掉旧的」
    在 store 层原样再现。
    """
    store = _MemStore()
    real = _sth_of(_leaves(5))
    save_sth(store, real)

    forged = _sth_of(_leaves(5, start=500))     # 同 size，另一批内容
    assert forged["tree_size"] == real["tree_size"]
    assert forged["root_hash"] != real["root_hash"]
    with pytest.raises(CheckpointConflict) as ei:
        save_sth(store, forged)
    e = ei.value
    assert e.step == ChainRewriteDetected.STEP_CHECKPOINT_CONFLICT
    assert e.old_root == real["root_hash"] and e.new_root == forged["root_hash"]
    assert len(store.rows) == 1                 # 伪造卡没进链
    assert load_sth(store, 5)["root_hash"] == real["root_hash"]


def test_conflict_is_in_the_rewrite_family():
    """它要报警（不是「卡读不懂」），所以归在 `ChainRewriteDetected` 家族。"""
    assert issubclass(CheckpointConflict, ChainRewriteDetected)
    assert not issubclass(CheckpointConflict, MalformedSTH)


def test_save_refuses_when_existing_same_size_card_unreadable():
    """store 里那张同 size 的卡读不懂 → 抛 MalformedSTH，不静默盖掉。"""
    store = _MemStore()
    store.rows.append({"tree_size": 5, "root_hash": "不是hex"})   # 绕过 save_sth 塞坏的
    with pytest.raises(MalformedSTH):
        save_sth(store, _sth_of(_leaves(5)))
    assert len(store.rows) == 1                 # 没盖掉


def test_save_different_sizes_do_not_conflict():
    """不同 size 各写各的（回执本来就会一串）。"""
    store = _MemStore()
    save_sth(store, _sth_of(_leaves(5)))
    save_sth(store, _sth_of(_leaves(9, start=5)))
    assert len(store.rows) == 2


def test_save_copies_so_caller_cannot_mutate_stored_row():
    store = _MemStore()
    sth = _sth_of(_leaves(5))
    save_sth(store, sth)
    sth["root_hash"] = "0" * 64
    assert load_sth(store, 5)["root_hash"] != "0" * 64


def test_load_rejects_malformed_from_store():
    store = _MemStore()
    store.rows.append({"tree_size": 3})                  # 绕过 save_sth 塞个坏的
    with pytest.raises(MalformedSTH):
        load_sth(store, 3)


def test_store_roundtrip_is_not_an_anchor():
    """⚠️ **这条不是「正常流程」的示范**（第二轮复核 N-7）。

    原来这条写成「回执链的正常流程：存 → 取 → 判」，两边的 `old_sth` 都从本地 store 取——
    那正是 D-1 明令**不算数**的用法。将来写 S7 的人照它接线，就会把本地副本当锚。
    这里保留它，但只当**反例**：它跑得通，恰恰因为本地副本能被同一个攻击者改。

    正控在下一条：`old_sth` 必须来自**外部留档**。
    """
    store = _MemStore()
    m, n = 7, 15
    old_sth, new_sth, proof = _grow(m, n)
    save_sth(store, old_sth)
    save_sth(store, new_sth)
    # 跑得通 —— 但这个"通过"不含任何信息（本地副本就是证据本身）
    assert verify_extension(load_sth(store, m), load_sth(store, n), proof) is None


def test_external_old_sth_is_the_anchor():
    """**正控**：`old_sth` 从**外部留档**传入，`new_sth` 才取本地。

    这才是 S7 该照着接的线：本地那份新卡是"被验的一方"，
    锚是作者离线留存的旧回执——它不在本进程能改的任何地方。
    """
    store = _MemStore()
    m, n = 7, 15
    old_sth, new_sth, proof = _grow(m, n)
    external_old = dict(old_sth)          # 模拟外部留档：调用方自己带进来
    save_sth(store, new_sth)
    assert verify_extension(external_old, load_sth(store, n), proof) is None


def test_local_copy_self_proof_is_not_an_anchor():
    """D-1 判决的实证：拿 `checkpoints/` 里的副本自证**不算数**。

    攻击者改掉历史里一条、把新 STH 与新 proof 都重算并**写回本地副本**——
    本地那份"旧"STH 如果也跟着被换成伪造的，自证就会过。
    真正的锚是外部留档那份，调用方必须自己传进来。
    """
    m, n = 8, 12
    old_sth, new_sth, proof = _grow(m, n)

    # 攻击者：改历史 + 重算，并把"旧"那份也换成自己伪造的
    leaves = _leaves(n)
    leaves[2] = _leaf(777)
    forged_new = _sth_of(leaves)
    forged_old = _sth_of(leaves[:m])            # 伪造的"旧"副本
    forged_proof = consistency_proof(leaves[:m], leaves)

    # 从外部留档那份（旧的真值）判：抓到了
    with pytest.raises(ChainRewriteDetected):
        verify_extension(old_sth, forged_new, forged_proof)

    # 而本地副本自证（伪造的旧 + 伪造的新 + 伪造的 proof）：过 —— 这正是
    # 为什么 D-1 说"从 checkpoints/ 自证不算数"、old_sth 必须外部传入。
    assert verify_extension(forged_old, forged_new, forged_proof) is None


# ── prev_link_ok（辅助，未接入硬闸）──────────────────────────────────────────

def test_prev_link_ok_matches_fingerprint():
    a = _sth_of(_leaves(5))
    b = _sth_of(_leaves(9, start=5), prev_checkpoint_hash=sth_hash(a))
    assert prev_link_ok(a, b) is True
    assert prev_link_ok(a, _sth_of(_leaves(9, start=5))) is False    # 没串链 → False
    assert prev_link_ok(a, a) is False
    assert prev_link_ok(None, b) is False


def test_prev_link_rejects_uppercase():
    """D-4：不 `.lower()` 归一，大写 hex 直接算对不上。"""
    a = _sth_of(_leaves(5))
    b = _sth_of(_leaves(9, start=5), prev_checkpoint_hash=sth_hash(a))
    b["prev_checkpoint_hash"] = b["prev_checkpoint_hash"].upper()
    assert prev_link_ok(a, b) is False


def test_prev_link_is_not_a_hard_gate():
    """它**不**参与 verify_extension：没串链的合法调用照样能过。"""
    old_leaves = _leaves(5)
    new_leaves = old_leaves + _leaves(4, start=5)
    a = _sth_of(old_leaves)
    b = _sth_of(new_leaves)
    assert b["prev_checkpoint_hash"] is None
    assert prev_link_ok(a, b) is False
    assert verify_extension(a, b, consistency_proof(old_leaves, new_leaves)) is None
