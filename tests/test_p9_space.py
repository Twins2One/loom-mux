# -*- coding: utf-8 -*-
"""P9（J 项）验收：占用页的两端。

这条链的判据不是"功能能用"，而是**"会不会删错东西"**：
- 统计必须瞎算清楚（`~/.loom` 底下压着 vendor 的 1.3 GB，整目录算一遍会把缓存重复计进"日志"）；
- 清理只对 `可直接清` 动手，`要确认`（历史教材版本 / 模型）与 `不许动`（正文/语料/素材）一律拒绝；
- 拒绝的文案要说清"为什么不清"，**不许**让作者以为点了就会删。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from loom import space
from loom.api import space as space_api


# ── 统计 ────────────────────────────────────────────────────────────────────
def test_summary形状与三档级别(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))
    out = space.summary()
    assert out["ok"] is True
    assert isinstance(out["项"], list) and out["项"]
    keys = {i["key"] for i in out["项"]}
    assert {"取稿缓存", "教材", "语料库", "个人图书馆", "安装目录", "日志"} <= keys
    levels = {i["级别"] for i in out["项"]}
    assert levels <= {space.LEVEL_FREE, space.LEVEL_CONFIRM, space.LEVEL_KEEP}
    # 只读项（稿子/资料）必须显式标成不许动，别让人误以为能清
    assert next(i for i in out["项"] if i["key"] == "语料库")["级别"] == space.LEVEL_KEEP
    assert next(i for i in out["项"] if i["key"] == "取稿缓存")["级别"] == space.LEVEL_FREE
    # `可清` 只在「可直接清」那档才可能为真（T15 之后它的判据改看"清得动的媒体件数"，
    # 不再等于 `文件数>0`——`取稿缓存` 清完还剩 json 时 `文件数=1` 但 `可清` 必须是 False）。
    assert all(i["可清"] is False for i in out["项"] if i["级别"] != space.LEVEL_FREE)
    # 2026-11-17 作者看图指出：whisper / embed / ffmpeg / bv.py 是**程序依赖**，
    # 不该让他在界面上删。这四样必须是不许动，且不给清理按钮。
    for key in ("转写模型", "向量模型", "ffmpeg", "取稿工具"):
        item = next(i for i in out["项"] if i["key"] == key)
        assert item["级别"] == space.LEVEL_KEEP, (key, item["级别"])
        assert item["可清"] is False, key


def test_日志不把vendor算进去(tmp_path, monkeypatch):
    """回归：`~/.loom` 下有 vendor（1.3 GB 量级），按整目录算日志会把它重复计一遍。"""
    home = tmp_path / "loom_home"
    (home / "vendor" / "big").mkdir(parents=True)
    (home / "vendor" / "big" / "model.bin").write_bytes(b"x" * 5000)
    (home / "app.log").write_bytes(b"y" * 100)
    monkeypatch.setenv("LOOM_HOME", str(home))
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))
    log_item = next(i for i in space.summary()["项"] if i["key"] == "日志")
    assert log_item["大小"] == 100, f"日志把 vendor 也算进来了：{log_item}"
    assert log_item["文件数"] == 1


# ── 清理：只对"可直接清"动手 ─────────────────────────────────────────────────
def _fake_cache(tmp_path: Path) -> Path:
    c = tmp_path / "cache"
    work = c / "v2" / "BV1" / "p1"
    (work / "frames").mkdir(parents=True)
    (work / "video.mp4").write_bytes(b"x" * 1000)
    (work / "audio.m4a").write_bytes(b"x" * 500)
    (work / "frames" / "f1.jpg").write_bytes(b"x" * 100)
    (work / "asr.json").write_text("[]", encoding="utf-8")
    (work / "ocr.json").write_text("[]", encoding="utf-8")
    return c


def test_取稿缓存可按媒体后缀清理(tmp_path, monkeypatch):
    from loom.study import video
    cache = _fake_cache(tmp_path)
    monkeypatch.setattr(video, "cache_dir", lambda: cache)
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))

    out = space.clean("取稿缓存")
    assert out["ok"] is True, out
    assert out["清掉文件数"] == 3 and out["清掉字节"] == 1600
    work = cache / "v2" / "BV1" / "p1"
    assert not (work / "video.mp4").exists() and not (work / "audio.m4a").exists()
    assert not (work / "frames" / "f1.jpg").exists()
    assert (work / "asr.json").exists() and (work / "ocr.json").exists()
    assert out["剩字节"] > 0, "json 还在，剩字节不该是 0"

    # 幂等：再点一次不该报错，也不该再删文本件
    again = space.clean("取稿缓存")
    assert again["ok"] is True and again["清掉文件数"] == 0


def test_不许动与要确认一律拒绝(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))
    for key, code in (("语料库", "forbidden"), ("教材", "forbidden"),
                      ("个人图书馆", "forbidden"), ("安装目录", "forbidden")):
        out = space.clean(key)
        assert out["ok"] is False and out["code"] == code, (key, out)
        assert "不属于可清项" in out["message"]
    # 要确认：不带 confirm 说"要先确认"，带了 confirm 也**不擅自删**（怎么处理还没定）
    items = {i["key"]: i for i in space.summary()["项"]}
    confirm_key = next((k for k, i in items.items() if i["级别"] == space.LEVEL_CONFIRM
                        and i["路径"]), None)
    if confirm_key:
        out = space.clean(confirm_key, confirm=False)
        assert out["code"] == "needs_confirm"
        out2 = space.clean(confirm_key, confirm=True)
        assert out2["code"] == "needs_confirm" and "还没定" in out2["message"]


def test_未知项回unknown_item(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))
    out = space.clean("不存在的项")
    assert out["ok"] is False and out["code"] == "unknown_item"


# ── 端点映射 ────────────────────────────────────────────────────────────────
def test_端点状态码映射(monkeypatch):
    monkeypatch.setattr(space, "clean", lambda key, confirm=False: {
        "ok": False, "code": "forbidden", "message": "不许动"})
    resp = space_api.space_clean(space_api.CleanBody(key="语料库"))
    assert resp.status_code == 403
    assert json.loads(resp.body)["code"] == "forbidden"

    monkeypatch.setattr(space, "clean", lambda key, confirm=False: {
        "ok": False, "code": "needs_confirm", "message": "要先确认"})
    assert space_api.space_clean(space_api.CleanBody(key="x")).status_code == 409

    monkeypatch.setattr(space, "clean", lambda key, confirm=False: {
        "ok": False, "code": "unknown_item", "message": "没有"})
    assert space_api.space_clean(space_api.CleanBody(key="x")).status_code == 404

    monkeypatch.setattr(space, "clean", lambda key, confirm=False: {
        "ok": True, "清掉字节": 10, "清掉文件数": 1, "剩字节": 0, "跳过": []})
    assert space_api.space_clean(space_api.CleanBody(key="取稿缓存"))["ok"] is True


def test_端点在应用里挂上了():
    """`/api/space` 这一对端点必须真挂在 app 上（FastAPI 新版把 include 包装成了对象，
    所以不能靠扫 `app.routes` 的 path 判断——直接打一次）。"""
    from fastapi.testclient import TestClient
    import loom.server as srv
    from conftest import require_http_transport
    require_http_transport()
    c = TestClient(srv.app, base_url="http://127.0.0.1:8611")
    r = c.get("/api/space")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and isinstance(body["项"], list)


# ── T15：`可清` 的判据要与真删口径对齐（P2）──────────────────────────────────
def test_清完媒体件后按钮要消失_哪怕json还在(tmp_path, monkeypatch):
    """P2（T15）：`可清` 原来用 `文件数 > 0`，而 `clean()` 只删媒体件。

    后果：清完视频/音频/帧图后 `ocr.json` 还在 ⇒ `文件数=1` ⇒ **按钮永远不消失**，
    再点一次回 `清掉文件数=0`（幂等、不误删，但按钮点不完，作者会以为没清干净）。
    修法：`取稿缓存` 那一项给 `_item` 传 `clear_suffixes=_MEDIA_SUFFIXES`，
    `可清` 改看"清得动的媒体件还有没有"；`大小`/`文件数` 仍数全部（这一行是「占用」）。
    """
    from loom.study import video
    c = tmp_path / "cache"
    work = c / "v2" / "BV1" / "p1"
    work.mkdir(parents=True)
    (work / "video.mp4").write_bytes(b"x" * (2 * 1024 * 1024))     # 2 MB
    (work / "audio.m4a").write_bytes(b"x" * (1 * 1024 * 1024))     # 1 MB
    (work / "ocr.json").write_text("{}", encoding="utf-8")          # 22 B
    monkeypatch.setattr(video, "cache_dir", lambda: c)
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))

    # ① 清前：三件都在 ⇒ 可清为真；大小/文件数反映真实占盘（含 json）
    item = next(i for i in space.summary()["项"] if i["key"] == "取稿缓存")
    assert item["可清"] is True, item
    assert item["文件数"] == 3, item
    assert item["大小"] == 2 * 1024 * 1024 + 1 * 1024 * 1024 + len("{}"), item

    # ② 清：只删两个媒体件
    out = space.clean("取稿缓存")
    assert out["ok"] is True and out["清掉文件数"] == 2, out
    assert out["清掉字节"] == 3 * 1024 * 1024, out
    assert out["剩字节"] == len("{}"), out
    assert sorted(p.name for p in work.iterdir()) == ["ocr.json"], \
        [p.name for p in work.iterdir()]

    # ③ **核心断言**：媒体件没了 ⇒ 可清必须为 False（改前这里是 True，按钮点不完）
    after = next(i for i in space.summary()["项"] if i["key"] == "取稿缓存")
    assert after["可清"] is False, f"清完了还能点：{after}"
    # 但占用读数仍是真实的：json 还在，所以文件数=1、大小=22
    assert after["文件数"] == 1, after
    assert after["大小"] == len("{}"), after


def test_可清判据没波及别的项(tmp_path, monkeypatch):
    """只有 `取稿缓存` 传了 `clear_suffixes`；别的项仍按老口径（`文件数>0` + 级别）。"""
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))
    home = tmp_path / "loom_home"
    (home / "vendor").mkdir(parents=True)
    (home / "app.log").write_bytes(b"y" * 100)
    monkeypatch.setenv("LOOM_HOME", str(home))
    for i in space.summary()["项"]:
        if i["key"] == "取稿缓存":
            continue
        assert i["可清"] is (i["级别"] == space.LEVEL_FREE and i["文件数"] > 0), i
    # `日志` 是「要确认」，永远不可清（哪怕有文件）
    log = next(i for i in space.summary()["项"] if i["key"] == "日志")
    assert log["文件数"] == 1 and log["可清"] is False, log
