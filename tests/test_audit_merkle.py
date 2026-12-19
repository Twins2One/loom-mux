# -*- coding: utf-8 -*-
"""锚点 B（`loom/audit_merkle.py`）的验收测试。

**判据在暴力参照手里，不在模块手里**：`tests` 里的 `_naive_*` 三个函数直接用
`hashlib` 按 RFC 6962 §2.1 的定义写（自己算叶、自己算节、朴素递归切列表），
**不调用被测模块的任何函数**。被测模块的 `merkle_root` 是栈式快实现，
它只有和这个参照逐 size 对上才算数。

三条硬要求（对应派单）：
1. 暴力参照对 size 0..64 **全量**比对 root；
2. 边界值必须覆盖：0 / 1 / 2 / 3 / 非 2 的幂 / 大奇数；
3. 负控要真——改一个 leaf、交换 proof 顺序、截断 proof、拿错 old_root，
   `verify_*` 必须全 False。**本文件里所有负控都是 `is False` 断言**
   （不是 `not x`），所以「总是 True」的实现一定红。
"""
from __future__ import annotations

import hashlib

import pytest

from loom.audit_merkle import (
    EMPTY_ROOT,
    STH_FIELDS,
    consistency_proof,
    inclusion_proof,
    largest_pow2_below,
    leaf_hash,
    leaf_hash_of_data,
    make_sth,
    merkle_root,
    node_hash,
    sth_hash,
    validate_sth,
    verify_consistency,
    verify_inclusion,
)


# ── 暴力参照（独立实现，不 import 被测模块的任何东西）───────────────────────

def _naive_leaf(data) -> str:
    """sha256(0x00 || data)，按定义手写。"""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(b"\x00" + bytes(data)).hexdigest()


def _naive_node(left: str, right: str) -> str:
    """sha256(0x01 || unhex(left) || unhex(right))，按定义手写。"""
    return hashlib.sha256(b"\x01" + bytes.fromhex(left) + bytes.fromhex(right)).hexdigest()


def _naive_root(leaves: list[str]) -> str:
    """MTH(D[n])：空树 sha256(b"")；单叶 = 该叶；多叶按「最大 2 的幂」拆分。"""
    n = len(leaves)
    if n == 0:
        return hashlib.sha256(b"").hexdigest()
    if n == 1:
        return leaves[0]
    k = 1
    while k * 2 < n:
        k *= 2                      # 小于 n 的最大 2 的幂
    return _naive_node(_naive_root(leaves[:k]), _naive_root(leaves[k:]))


def _leaf(i: int) -> str:
    return _naive_leaf(f"事件-{i}")


def _leaves(n: int) -> list[str]:
    return [_leaf(i) for i in range(n)]


def _reindex(leaves: list[str], start: int) -> list[str]:
    """从 `start` 起重新编号的一串叶（追加段用）。"""
    return [_leaf(i) for i in range(start, start + len(leaves))]


# ── 口径 ────────────────────────────────────────────────────────────────────

def test_empty_root_is_sha256_of_empty_bytes():
    assert merkle_root([]) == EMPTY_ROOT
    assert EMPTY_ROOT == hashlib.sha256(b"").hexdigest()
    # 钉死常量本身：换 hashlib 版本/算法不可能不变，变了一定要人看见
    assert EMPTY_ROOT == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"


def test_leaf_hash_uses_0x00_domain_prefix():
    assert leaf_hash(b"") == hashlib.sha256(b"\x00").hexdigest()
    assert leaf_hash("中文") == hashlib.sha256(b"\x00" + "中文".encode("utf-8")).hexdigest()
    assert leaf_hash("x") == _naive_leaf("x")


def test_node_hash_unhexes_before_concat():
    a, b = _leaf(0), _leaf(1)
    assert node_hash(a, b) == hashlib.sha256(
        b"\x01" + bytes.fromhex(a) + bytes.fromhex(b)).hexdigest()
    assert node_hash(a, b) == _naive_node(a, b)


def test_node_hash_rejects_non_hex():
    with pytest.raises(ValueError):
        node_hash("zz" * 32, _leaf(1))
    with pytest.raises(ValueError):
        node_hash(_leaf(0), b"\x00" * 32)


# ── D-4：hex 只认小写，大写一律拒绝（绝不 .lower() 悄悄归一）───────────────

def test_uppercase_hex_is_rejected_everywhere():
    """0.9.1 D-4：`auditlog._is_hex64` 只认小写，本模块必须真的同一套口径。

    以前 `_leaf_hash_of` 收大写再 `.lower()`，两边 docstring 都声明"同一套口径"
    却实际不一样——那种漂移是静默的，所以这里逐个入口钉死。
    """
    a, b = _leaf(0), _leaf(1)
    up_a, up_b = a.upper(), b.upper()
    leaves = _leaves(9)
    root = merkle_root(leaves)
    proof = inclusion_proof(leaves, 3)

    # ① node_hash：左右任一大写都抛
    with pytest.raises(ValueError):
        node_hash(up_a, b)
    with pytest.raises(ValueError):
        node_hash(a, up_b)

    # ② verify_inclusion：叶大写 / 根大写都抛
    with pytest.raises(ValueError):
        verify_inclusion(leaves[3].upper(), 3, 9, proof, root)
    with pytest.raises(ValueError):
        verify_inclusion(leaves[3], 3, 9, proof, root.upper())

    # ③ verify_consistency：两个根任一大写都抛
    with pytest.raises(ValueError):
        verify_consistency(a.upper(), b, 1, 2, [])
    with pytest.raises(ValueError):
        verify_consistency(a, b.upper(), 1, 2, [])

    # ④ make_sth：prev_checkpoint_hash 大写抛
    with pytest.raises(ValueError):
        make_sth(leaves, prev_checkpoint_hash=sth_hash(make_sth(leaves)).upper())

    # ⑤ validate_sth：大写根 → False（它是 bool 契约）
    bad = make_sth(leaves)
    bad["root_hash"] = bad["root_hash"].upper()
    assert validate_sth(bad) is False

    # ⑥ merkle_root：叶是大写 → 抛（不返回半截根）
    with pytest.raises(ValueError):
        merkle_root([up_a, b])

    # ⑦ 小写本身照常工作（别把合法路径一起拒了）
    assert node_hash(a, b) == _naive_node(a, b)
    assert verify_inclusion(leaves[3], 3, 9, proof, root) is True


def test_uppercase_rejection_message_says_lowercase_only():
    """抛错原文要说清"只认小写"，否则调用方只会看到一句笼统的"不是 hex"。"""
    with pytest.raises(ValueError) as ei:
        node_hash(_leaf(0).upper(), _leaf(1))
    assert "小写" in str(ei.value)


def test_largest_pow2_below():
    assert largest_pow2_below(2) == 1
    assert largest_pow2_below(3) == 2
    assert largest_pow2_below(4) == 2
    assert largest_pow2_below(5) == 4
    assert largest_pow2_below(8) == 4
    assert largest_pow2_below(9) == 8
    assert largest_pow2_below(129) == 128
    with pytest.raises(ValueError):
        largest_pow2_below(1)


# ── 暴力交叉验证（派单硬要求 1）─────────────────────────────────────────────

@pytest.mark.parametrize("n", range(0, 65))
def test_root_matches_naive_0_to_64(n):
    """size 0..64 **全量**比对：栈式快实现 vs 朴素递归参照。"""
    leaves = _leaves(n)
    assert merkle_root(leaves) == _naive_root(leaves), f"size={n} 树根对不上"


@pytest.mark.parametrize("n", [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 15, 16, 17,
                               31, 32, 33, 63, 64, 65, 127, 128, 129,
                               255, 256, 257, 1000])
def test_root_boundary_sizes(n):
    """派单硬要求 2：0 / 1 / 2 / 3 / 非 2 的幂 / 大奇数。"""
    leaves = _leaves(n)
    assert merkle_root(leaves) == _naive_root(leaves), f"size={n} 树根对不上"


def test_single_leaf_root_is_that_leaf():
    h = _leaf(7)
    assert merkle_root([h]) == h


def test_root_changes_when_any_leaf_changes():
    base = _leaves(11)
    for i in range(len(base)):
        mut = list(base)
        mut[i] = _leaf(1000 + i)
        assert merkle_root(mut) != merkle_root(base), f"改第 {i} 个叶，树根没变"


# ── inclusion proof ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("n", range(1, 65))
def test_inclusion_all_indices_0_to_64(n):
    """每个 size 的**每个** index 都要能自证。"""
    leaves = _leaves(n)
    root = merkle_root(leaves)
    for i in range(n):
        proof = inclusion_proof(leaves, i)
        assert verify_inclusion(leaves[i], i, n, proof, root) is True, \
            f"size={n} index={i} 自己的证明验不过"


@pytest.mark.parametrize("n", [65, 127, 129, 255, 257])
def test_inclusion_large_odd_sizes(n):
    leaves = _leaves(n)
    root = merkle_root(leaves)
    for i in (0, 1, 2, n // 2, n - 2, n - 1):
        assert verify_inclusion(leaves[i], i, n, inclusion_proof(leaves, i), root) is True


def test_inclusion_takes_leaf_hash_not_raw_data():
    """0.9.1 D-5：只收叶哈希，不再自动判定"这串是 hex 还是原始数据"。

    原始数据要自己先过 `leaf_hash_of_data`——二义性（恰好 64 位 hex 的原始数据
    被静默误当哈希）是从根上拆掉的，不是靠"约定一条规则"。
    """
    leaves = _leaves(9)
    root = merkle_root(leaves)
    proof = inclusion_proof(leaves, 3)

    # 显式先算 → 过
    assert verify_inclusion(leaf_hash_of_data("事件-3"), 3, 9, proof, root) is True
    # 直接递原始数据 → 抛（它不是 64 位 hex，形状不对）
    with pytest.raises(ValueError):
        verify_inclusion("事件-3", 3, 9, proof, root)
    # 一段**恰好** 64 位 hex 的原始数据也不再有二义性：它就是个叶哈希，不被当数据
    hex64_as_data = "a" * 64
    assert verify_inclusion(hex64_as_data, 3, 9, proof, root) is False


def test_inclusion_proof_shape():
    assert inclusion_proof(_leaves(1), 0) == []
    assert len(inclusion_proof(_leaves(2), 0)) == 1
    assert len(inclusion_proof(_leaves(5), 0)) == 3
    with pytest.raises(ValueError):
        inclusion_proof([], 0)
    with pytest.raises(ValueError):
        inclusion_proof(_leaves(4), 4)
    with pytest.raises(ValueError):
        inclusion_proof(_leaves(4), -1)


def test_inclusion_negative_controls():
    """派单硬要求 4：负控必须真 False。"""
    n = 11
    leaves = _leaves(n)
    root = merkle_root(leaves)
    proof = inclusion_proof(leaves, 3)
    assert verify_inclusion(leaves[3], 3, n, proof, root) is True

    # ① 改一个 leaf（换一个叶哈希）
    assert verify_inclusion(_leaf(999), 3, n, proof, root) is False
    # ② 拿错 index
    assert verify_inclusion(leaves[3], 4, n, proof, root) is False
    assert verify_inclusion(leaves[3], 0, n, proof, root) is False
    # ③ 拿错 root
    assert verify_inclusion(leaves[3], 3, n, proof, merkle_root(_leaves(n + 1))) is False
    # ④ 截断 proof
    assert verify_inclusion(leaves[3], 3, n, proof[:-1], root) is False
    assert verify_inclusion(leaves[3], 3, n, [], root) is False
    # ⑤ 多塞一个元素
    assert verify_inclusion(leaves[3], 3, n, list(proof) + [_leaf(555)], root) is False
    # ⑥ 交换 proof 顺序
    swapped = list(proof)
    swapped[0], swapped[1] = swapped[1], swapped[0]
    assert verify_inclusion(leaves[3], 3, n, swapped, root) is False
    assert verify_inclusion(leaves[3], 3, n, list(reversed(proof)), root) is False
    # ⑦ 越界 / 畸形
    assert verify_inclusion(leaves[3], -1, n, proof, root) is False
    assert verify_inclusion(leaves[3], n, n, proof, root) is False
    assert verify_inclusion(leaves[3], 3, 0, proof, root) is False
    # 签名里声明的 hex 参数（叶/根）形状不对 → **抛**，不是 False（0.9.1 D-4）
    with pytest.raises(ValueError):
        verify_inclusion(leaves[3], 3, n, proof, "不是hex")
    # proof 里的元素是不可信输入 → 仍然回 False，不崩
    assert verify_inclusion(leaves[3], 3, n, ["不是hex"] * len(proof), root) is False


def test_inclusion_rejects_proof_from_another_tree():
    a, b = _leaves(9), _leaves(9)
    b[4] = _leaf(777)
    proof_b = inclusion_proof(b, 4)
    assert verify_inclusion(b[4], 4, 9, proof_b, merkle_root(a)) is False
    # 换叶不换根：证明本身自洽，但钉不上别的根
    assert verify_inclusion(a[4], 4, 9, proof_b, merkle_root(b)) is False


# ── consistency proof ───────────────────────────────────────────────────────

def _pair(m: int, n: int):
    old = _leaves(m)
    new = old + _reindex(_leaves(n - m), m) if n > m else list(old)
    return old, new


@pytest.mark.parametrize("m", range(0, 49))
def test_consistency_all_pairs_0_to_48(m):
    """m <= n 全网格：任何一对（旧, 新）都要能证明是纯追加。"""
    for n in range(m, 49):
        old, new = _pair(m, n)
        proof = consistency_proof(old, new)
        ok = verify_consistency(merkle_root(old), merkle_root(new), m, n, proof)
        assert ok is True, f"old_size={m} new_size={n} 一致性证明验不过"


@pytest.mark.parametrize("m,n", [(0, 1), (1, 2), (1, 3), (2, 3), (3, 5), (5, 8),
                                 (8, 13), (63, 64), (64, 65), (100, 129),
                                 (127, 128), (128, 255), (0, 257), (255, 257)])
def test_consistency_large_and_boundary_pairs(m, n):
    old, new = _pair(m, n)
    proof = consistency_proof(old, new)
    assert verify_consistency(merkle_root(old), merkle_root(new), m, n, proof) is True


def test_consistency_proof_empty_cases():
    old, new = _pair(0, 5)
    assert consistency_proof(old, new) == []
    assert verify_consistency(EMPTY_ROOT, merkle_root(new), 0, 5, []) is True
    # old == new：证明为空，且必须新旧根相同才过
    same = _leaves(6)
    assert consistency_proof(same, same) == []
    assert verify_consistency(merkle_root(same), merkle_root(same), 6, 6, []) is True
    assert verify_consistency(merkle_root(same), _leaf(1), 6, 6, []) is False


def test_consistency_generator_refuses_non_append():
    """不是纯追加就不给证明——别让调用方拿到一份"看起来像样"的假证明。"""
    old = _leaves(5)
    tampered = list(_leaves(8))
    tampered[3] = _leaf(999)
    with pytest.raises(ValueError):
        consistency_proof(old, tampered)
    with pytest.raises(ValueError):
        consistency_proof(_leaves(9), _leaves(5))


def test_consistency_negative_controls():
    """派单硬要求 4（consistency 侧）：拿错 old_root 必须 False。"""
    m, n = 10, 17
    old, new = _pair(m, n)
    old_root, new_root = merkle_root(old), merkle_root(new)
    proof = consistency_proof(old, new)
    assert verify_consistency(old_root, new_root, m, n, proof) is True

    # ① 拿错 old_root（最关键的一条）
    assert verify_consistency(_leaf(1), new_root, m, n, proof) is False
    assert verify_consistency(merkle_root(_leaves(m + 1)), new_root, m, n, proof) is False
    # ② 拿错 new_root
    assert verify_consistency(old_root, merkle_root(_leaves(n + 1)), m, n, proof) is False
    # ③ 截断 proof
    assert verify_consistency(old_root, new_root, m, n, proof[:-1]) is False
    assert verify_consistency(old_root, new_root, m, n, []) is False
    # ④ 多塞一个
    assert verify_consistency(old_root, new_root, m, n, list(proof) + [_leaf(9)]) is False
    # ⑤ 交换顺序
    swapped = list(proof)
    swapped[0], swapped[1] = swapped[1], swapped[0]
    assert verify_consistency(old_root, new_root, m, n, swapped) is False
    # ⑥ 尺寸说谎
    assert verify_consistency(old_root, new_root, m + 1, n, proof) is False
    assert verify_consistency(old_root, new_root, n, m, proof) is False
    assert verify_consistency(old_root, new_root, 0, n, proof) is False
    # ⑦ 畸形：proof 元素是不可信输入 → False；签名里声明的根 → 抛（D-4）
    assert verify_consistency(old_root, new_root, m, n, ["不是hex"]) is False
    with pytest.raises(ValueError):
        verify_consistency(old_root, "不是hex", m, n, proof)
    with pytest.raises(ValueError):
        verify_consistency("不是hex", new_root, m, n, proof)


def test_consistency_detects_whole_chain_rewrite():
    """**本模块存在的理由**：整链重算必须被钉住。

    攻击者改掉历史里的一条事件，然后把整条链连同所有哈希全部重算——
    纯链内 hash 校验完全看不出问题。留着旧 checkpoint（old_root + old_size）
    就够把它钉死。
    """
    m, n = 12, 20
    old, new = _pair(m, n)
    old_root, new_root = merkle_root(old), merkle_root(new)

    # 正当追加：过
    proof = consistency_proof(old, new)
    assert verify_consistency(old_root, new_root, m, n, proof) is True

    # 攻击者改掉第 3 条（历史里的），整条链重算
    tampered = list(new)
    tampered[3] = _leaf(424242)
    tampered_root = merkle_root(tampered)
    assert tampered_root != new_root

    # ① 拿旧证明去对新根：False
    assert verify_consistency(old_root, tampered_root, m, n, proof) is False

    # ② 攻击者连证明也自己重算（以被改后的前 m 条为"旧"）：仍然 False，
    #    因为手里那张旧 checkpoint 的根对不上它重算出来的任何一个子树。
    forged = consistency_proof(tampered[:m], tampered)
    assert verify_consistency(old_root, tampered_root, m, n, forged) is False


# ── STH ─────────────────────────────────────────────────────────────────────

def test_make_sth_shape_and_signature_reserved():
    leaves = _leaves(13)
    sth = make_sth(leaves)
    assert set(sth) == set(STH_FIELDS)
    assert sth["tree_size"] == 13
    assert sth["root_hash"] == merkle_root(leaves)
    assert sth["prev_checkpoint_hash"] is None
    assert sth["signature"] is None              # 0.9.1 预留，不做签名
    assert isinstance(sth["timestamp"], str) and "T" in sth["timestamp"]
    assert validate_sth(sth) is True


def test_make_sth_empty_tree():
    sth = make_sth([])
    assert sth["tree_size"] == 0
    assert sth["root_hash"] == EMPTY_ROOT
    assert validate_sth(sth) is True


def test_sth_chain_via_prev_checkpoint_hash():
    first = make_sth(_leaves(5))
    second = make_sth(_leaves(9), prev_checkpoint_hash=sth_hash(first))
    assert second["prev_checkpoint_hash"] == sth_hash(first)
    assert validate_sth(second) is True


def test_sth_hash_is_stable_and_field_sensitive():
    sth = make_sth(_leaves(5), timestamp="2026-12-11T00:00:00+08:00")
    assert sth_hash(sth) == sth_hash(dict(sth))
    for key in STH_FIELDS:
        other = dict(sth)
        other[key] = sth[key] if isinstance(sth[key], str) else 1
        other[key] = (other[key] or "x") + "!" if isinstance(other[key], str) else 1
        assert sth_hash(other) != sth_hash(sth), f"改 {key} 之后指纹没变"


def test_validate_sth_rejects_malformed():
    good = make_sth(_leaves(4))
    assert validate_sth(good) is True

    assert validate_sth(None) is False
    assert validate_sth("不是dict") is False
    assert validate_sth({k: good[k] for k in STH_FIELDS[:-1]}) is False

    bad_size = dict(good); bad_size["tree_size"] = -1
    assert validate_sth(bad_size) is False
    bad_size2 = dict(good); bad_size2["tree_size"] = True        # bool 不算 int
    assert validate_sth(bad_size2) is False

    bad_root = dict(good); bad_root["root_hash"] = "不是hex"
    assert validate_sth(bad_root) is False

    bad_ts = dict(good); bad_ts["timestamp"] = "   "
    assert validate_sth(bad_ts) is False

    bad_prev = dict(good); bad_prev["prev_checkpoint_hash"] = "zz" * 32
    assert validate_sth(bad_prev) is False

    bad_sig = dict(good); bad_sig["signature"] = 12345           # 本版只留 None/str
    assert validate_sth(bad_sig) is False

    # size=0 的根必须是空树根
    zero = dict(make_sth([])); zero["root_hash"] = merkle_root(_leaves(1))
    assert validate_sth(zero) is False


def test_validate_sth_rejects_nonempty_tree_with_empty_root():
    """N-3：非空树的根**不可能**是空树根（原来只查了 size==0 那一个方向）。

    复核实测 `size=100 + root=EMPTY_ROOT` → True。这种自相矛盾的卡一旦进判定，
    会被报成「历史被改写」而不是「卡读不懂」——正是 `MalformedSTH` 要避免的混淆。
    """
    good = make_sth(_leaves(4))
    bad = dict(good)
    bad["root_hash"] = EMPTY_ROOT
    assert bad["tree_size"] > 0
    assert validate_sth(bad) is False

    # 真正的空树仍然合格（别把合法路径一起拒了）
    assert validate_sth(make_sth([])) is True


# ── 防「总是 True」的自检 ───────────────────────────────────────────────────

def test_verifiers_are_not_vacuous():
    """把「任何输入都回 True」那种实现钉死：同一份证明，换一个输入就得 False。"""
    leaves = _leaves(9)
    root = merkle_root(leaves)
    inc = inclusion_proof(leaves, 4)
    assert verify_inclusion(leaves[4], 4, 9, inc, root) is True
    false_count = 0
    for bad_leaf in (_leaf(0), _leaf(1), _leaf(8), _leaf(123)):
        if verify_inclusion(bad_leaf, 4, 9, inc, root) is False:
            false_count += 1
    assert false_count == 4

    old, new = _pair(6, 9)
    cons = consistency_proof(old, new)
    assert verify_consistency(merkle_root(old), merkle_root(new), 6, 9, cons) is True
    false_count = 0
    for bad_old in (_leaf(0), _leaf(1), _leaf(99), EMPTY_ROOT):
        if verify_consistency(bad_old, merkle_root(new), 6, 9, cons) is False:
            false_count += 1
    assert false_count == 4
