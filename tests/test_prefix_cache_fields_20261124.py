# -*- coding: utf-8 -*-
"""前缀缓存字段的读写链（2026-11-24，提示词优化 §四第 3/4 步）。

**为什么要有这份测试**：`last_usage` 原来只抄三个基数，于是「提示词有多少 hit
了供应商的前缀缓存」这件事在账本、运行卡、审计三处**都读不到**。补字段时最容易
犯的错不是漏抄，而是**抄成 0**——把"这家没报"写成"没命中"，于是「改提示词省了
多少缓存费」这个结论永远歪。所以这里钉死三态：

   ① 报了 → 原样带出来
   ② 没报 → 键**不存在**（不是 None、不是 0）
   ③ 报了但值为 None → 同样视为没报

另钉一条形状统一：DeepSeek 的 `prompt_cache_hit_tokens` 与新版的
`prompt_tokens_details.cached_tokens` 两种写法都要能读，且运行卡里能算命中率。
"""
from __future__ import annotations

import json

import pytest

from loom import backends, runlog


class _Obj:
    """模拟 SDK 对象（属性链访问）。"""

    def __init__(self, **kw):
        self.__dict__.update(kw)


def _usage(**kw):
    return _Obj(**kw)


# ── 1. _usage_fields 三态 ───────────────────────────────────────────────────

def test_只有基数时不塞缓存键():
    """没报缓存 ⇒ 键不存在。**不许补零**，补零会让"没报"和"没命中"分不开。"""
    got = backends._usage_fields(_usage(prompt_tokens=1000, completion_tokens=20, total_tokens=1020))
    assert got["prompt_tokens"] == 1000
    assert got["total_tokens"] == 1020
    assert "prompt_tokens_details" not in got
    assert "prompt_cache_hit_tokens" not in got


def test_新版_details形状归一成字典():
    got = backends._usage_fields(_usage(
        prompt_tokens=1000, completion_tokens=20, total_tokens=1020,
        prompt_tokens_details=_Obj(cached_tokens=896)))
    assert got["prompt_tokens_details"] == {"cached_tokens": 896}


def test_deepseek老字段原样带出():
    got = backends._usage_fields(_usage(
        prompt_tokens=1000, completion_tokens=20, total_tokens=1020,
        prompt_cache_hit_tokens=896, prompt_cache_miss_tokens=104))
    assert got["prompt_cache_hit_tokens"] == 896
    assert got["prompt_cache_miss_tokens"] == 104


def test_dict形态也认():
    got = backends._usage_fields({
        "prompt_tokens": 1000, "completion_tokens": 20, "total_tokens": 1020,
        "prompt_tokens_details": {"cached_tokens": 896}})
    assert got["prompt_tokens_details"] == {"cached_tokens": 896}


def test_details存在但cached为None视同没报():
    got = backends._usage_fields(_usage(
        prompt_tokens=1000, completion_tokens=20, total_tokens=1020,
        prompt_tokens_details=_Obj(cached_tokens=None)))
    assert "prompt_tokens_details" not in got


def test_usage_obj留三基数可用():
    ns = backends._usage_obj(_usage(prompt_tokens=10, completion_tokens=2, total_tokens=12))
    assert (ns.prompt_tokens, ns.completion_tokens, ns.total_tokens) == (10, 2, 12)
    assert backends._usage_obj(None) is None


# ── 2. 运行卡的缓存三态 ─────────────────────────────────────────────────────

def _write_ledger(root, chapter: int, rows: list[dict]) -> None:
    p = root / runlog.LOG_DIR
    p.mkdir(parents=True, exist_ok=True)
    with open(p / f"第{chapter}章.jsonl", "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps({"chapter": chapter, **r}, ensure_ascii=False) + "\n")


def _row(tokens: dict | None, role: str = "写手") -> dict:
    return {"role": role, "ok": True, "ms": 10, "chars_out": 100, "tokens": tokens}


def test_全部报了缓存_命中率可算(tmp_path):
    _write_ledger(tmp_path, 1, [
        _row({"prompt_tokens": 1000, "completion_tokens": 20, "total_tokens": 1020,
              "prompt_tokens_details": {"cached_tokens": 800}}),
        _row({"prompt_tokens": 1000, "completion_tokens": 20, "total_tokens": 1020,
              "prompt_cache_hit_tokens": 900}),
    ])
    c = runlog.card(tmp_path, 1)
    assert c["前缀缓存命中"] == 1700
    # 分子=命中，分母=prompt_tokens 合计（2000），不含 completion
    assert c["前缀缓存命中率"] == pytest.approx(0.85, abs=1e-4)
    assert "按实际值合计" in c["前缀缓存说明"]


def test_一次都没报_给None不给零(tmp_path):
    """核心断言：没报 ⇒ None + 明说是"没报"而不是"没命中"。"""
    _write_ledger(tmp_path, 1, [_row({"prompt_tokens": 1000, "completion_tokens": 20,
                                     "total_tokens": 1020})])
    c = runlog.card(tmp_path, 1)
    assert c["前缀缓存命中"] is None
    assert c["前缀缓存命中率"] is None
    assert "没回报前缀缓存字段" in c["前缀缓存说明"]
    assert "不是没命中" in c["前缀缓存说明"]


def test_部分报了标不完整(tmp_path):
    _write_ledger(tmp_path, 1, [
        _row({"prompt_tokens": 1000, "completion_tokens": 20, "total_tokens": 1020,
              "prompt_tokens_details": {"cached_tokens": 800}}),
        _row({"prompt_tokens": 500, "completion_tokens": 10, "total_tokens": 510}),
    ])
    c = runlog.card(tmp_path, 1)
    assert c["前缀缓存命中"] == 800
    assert "不完整" in c["前缀缓存说明"]


def test_没有tokens的行不算污染(tmp_path):
    """账本里有一次没回报 usage 的有 tokens=None，不能把它算成"报了 0"。"""
    _write_ledger(tmp_path, 1, [
        _row({"prompt_tokens": 1000, "completion_tokens": 20, "total_tokens": 1020,
              "prompt_tokens_details": {"cached_tokens": 800}}),
        _row(None),
    ])
    c = runlog.card(tmp_path, 1)
    assert c["前缀缓存命中"] == 800
    # tokens 那条走原有口径：tok_have < tok_rows ⇒ 不完整
    assert "不完整" in c["tokens说明"]
