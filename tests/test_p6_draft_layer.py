# -*- coding: utf-8 -*-
"""P6（G-2 初稿层）验收：裁定 ⑥ 的四件事。

1. **不进侧边栏、不进全局索引**：`scan_library()` 在兼容期与分层后都必须挡掉 `知识顾问初稿/`；
2. **带前置标签**：初稿 md 的 front-matter 第一行就是 `标签: 初稿`（人和代码同时看）；
3. **只有知识顾问搜得到**：`搜书房` 的 `include_draft` 由本轮询问人决定，默认（空）搜不到；
4. **清理状态机**：只有 `状态: 完成` 才清大文件，且只删媒体后缀、只在缓存工作目录里删。
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from loom import action_gate, partner_tools
from loom.study import draft, library


# ── 1. 可见性闸 ─────────────────────────────────────────────────────────────
def _mk(root: Path, rel: str, text: str = "x") -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _subject_names(root: Path) -> list[str]:
    out = library.scan_library(root)
    return [s["name"] for c in out["categories"] for s in c["subjects"]]


def test_兼容期初稿目录不进侧边栏(tmp_path):
    _mk(tmp_path, "知识顾问初稿/BV1 xx 标题.md", "# 初稿")
    _mk(tmp_path, "心理学/认知偏差.md")
    names = _subject_names(tmp_path)
    assert "心理学" in names
    assert "知识顾问初稿" not in names, "初稿目录漏进了侧边栏（T-24 的一半）"


def test_分层后初稿目录同样不进(tmp_path):
    _mk(tmp_path, "教材/知识顾问初稿/BV1 xx.md")
    _mk(tmp_path, "教材/心理学/认知偏差.md")
    assert "知识顾问初稿" not in _subject_names(tmp_path)
    assert "心理学" in _subject_names(tmp_path)


def test_初稿目录名是私有白名单里的那一个():
    assert "知识顾问初稿" in library._PRIVATE_DIRS
    assert library.DRAFT_DIRNAME == "知识顾问初稿" if hasattr(library, "DRAFT_DIRNAME") else True


# ── 2. 落盘格式与标签 ───────────────────────────────────────────────────────
def test_初稿落盘带前置标签与四段(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path))
    p = draft.save_draft(bv="BV1abc", title="认知偏差 一讲", source="https://b23.tv/x",
                         transcript="讲的是锚定", ocr="板书：3-2-1", points="- 甲\n- 乙",
                         ts="2026-11-17T06:00")
    assert p.name == "BV1abc 认知偏差 一讲.md"
    assert p.parent.name == "知识顾问初稿"
    text = p.read_text(encoding="utf-8")
    meta = draft.meta_of(p)
    assert meta["标签"] == "初稿" and meta["角色"] == "知识顾问"
    assert meta["状态"] == "完成" and meta["生成"] == "2026-11-17T06:00"
    assert meta["来源"] == "https://b23.tv/x"
    for sec in draft.SECTIONS:
        assert f"## {sec}" in text
    assert "讲的是锚定" in text and "板书：3-2-1" in text
    assert draft.is_draft(p) is True


def test_同一个BV只有一份初稿(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path))
    a = draft.save_draft(bv="BV1x", title="老标题", transcript="第一版")
    b = draft.save_draft(bv="BV1x", title="老标题", transcript="第二版", ts="2026-11-17T07:00")
    assert a == b
    assert "第二版" in b.read_text(encoding="utf-8")
    assert len(list(draft.draft_root().glob("*.md"))) == 1


def test_草稿中可以事后改成完成(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path))
    p = draft.save_draft(bv="BV1y", title="半途", status=draft.STATUS_DOING)
    assert draft.meta_of(p)["状态"] == draft.STATUS_DOING
    assert [d for d in draft.list_drafts() if d["待处理"]]
    draft.mark_status(p, draft.STATUS_DONE)
    assert draft.meta_of(p)["状态"] == draft.STATUS_DONE
    assert not [d for d in draft.list_drafts() if d["待处理"]]


# ── 4. 清理状态机 ───────────────────────────────────────────────────────────
_CID = "99999999999"    # 假 cid：bv.py 真机在 p1/ 下还有一层 <cid>/，夹具照真实形状造


def _fake_cache(tmp_path: Path, bv: str = "BV1z") -> Path:
    """造一份**跟真机同形状**的缓存：`<cache>/v2/<bv>/p1/<cid>/`。

    0.9.0-beta T7：夹具原来是一层平铺（文件直接放 `p1/`），比真实少一层 ——
    于是 `cached_clean_parts` 用非递归 glob 在真机上取到 0 个转写，测试却全绿。
    夹具必须跟着真实布局走，否则它掩护的正是那个 bug。
    """
    work = tmp_path / "cache" / "v2" / bv / "p1" / _CID
    (work / "frames").mkdir(parents=True)
    (work / "audio.m4a").write_bytes(b"x" * 10)
    (work / "video.mp4").write_bytes(b"x" * 10)
    (work / "frames" / "f0001.jpg").write_bytes(b"x" * 10)
    (work / "asr.json").write_text("[]", encoding="utf-8")
    (work / "ocr.json").write_text("[]", encoding="utf-8")
    (work / "units.json").write_text("[]", encoding="utf-8")
    return tmp_path / "cache"


def test_只有完成后才清大文件(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))
    cache = _fake_cache(tmp_path)
    monkeypatch.setattr(draft, "_default_cache", lambda: cache)

    doing = draft.save_draft(bv="BV1z", title="半途", status=draft.STATUS_DOING)
    out = draft.clean_media(doing)
    assert out["ok"] is False and "还没完成" in out["reason"]
    work = cache / "v2" / "BV1z" / "p1" / _CID
    assert (work / "video.mp4").exists(), "没完成的初稿把大文件删了"

    done = draft.save_draft(bv="BV1z", title="半途", status=draft.STATUS_DONE)
    out = draft.clean_media(done)
    assert out["ok"] is True, out
    assert not (work / "video.mp4").exists()
    assert not (work / "audio.m4a").exists()
    assert not (work / "frames" / "f0001.jpg").exists()
    # 文本资产一个都不许动
    assert (work / "asr.json").exists() and (work / "ocr.json").exists()
    assert (work / "units.json").exists()


def test_清理只碰媒体后缀(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))
    cache = _fake_cache(tmp_path)
    monkeypatch.setattr(draft, "_default_cache", lambda: cache)
    p = draft.save_draft(bv="BV1z", title="读完")
    out = draft.clean_media(p)
    removed = {Path(x).name for x in out["删了"]}
    assert removed == {"audio.m4a", "video.mp4", "f0001.jpg"}, removed
    assert all(Path(k).suffix in (".json",) for k in out["保留"]), out["保留"]


def test_清理不越界(tmp_path, monkeypatch):
    """缓存里没有这条视频的工作目录时：什么都不删，也不去别处找。"""
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))
    cache = _fake_cache(tmp_path, bv="BVother")
    monkeypatch.setattr(draft, "_default_cache", lambda: cache)
    # 放一个同名媒体文件在**缓存根**（不在任何 bv 工作目录里），清理不许碰它
    (tmp_path / "cache").mkdir(exist_ok=True)
    stray = tmp_path / "cache" / "video.mp4"
    stray.write_bytes(b"x")
    p = draft.save_draft(bv="BVmissing", title="没有缓存")
    out = draft.clean_media(p)
    assert out["ok"] is True and out["删了"] == []
    assert stray.exists()


# ── 2b. 缓存读回：真机两层布局（0.9.0-beta T7）──────────────────────────────
def test_真机两层缓存能读到转写(tmp_path, monkeypatch):
    """**正控**：bv.py 真机落盘是 `p1/<cid>/`，转写/ocr 都在下一层。

    T7 之前 `cached_clean_parts` 用非递归 glob，真机上取到 0 个转写、0 个 ocr，
    工具回一句"缓存里没有可读的干净转写"就收工——作者那条乱码稿永远修不了。
    """
    cache = _fake_cache(tmp_path, bv="BV1real")
    monkeypatch.setattr(draft, "_default_cache", lambda: cache)
    work = cache / "v2" / "BV1real" / "p1" / _CID
    (work / "transcript_999999.txt").write_text("干净转写正文：锚定效应", encoding="utf-8")
    (work / "ocr.json").write_text('{"h1": "板书 3-2-1"}', encoding="utf-8")

    got = draft.cached_clean_parts("BV1real")
    assert got["ok"] is True, got
    assert "锚定效应" in got["转写"], got
    assert got["画面文字"] and "板书" in got["画面文字"][0], got
    # 证明这正是"非递归会取不到"的那个形状
    assert list(work.parent.glob("transcript_*.txt")) == []


def test_一层平铺的老缓存照旧能读(tmp_path, monkeypatch):
    """**兼容控**：真机现在全是两层，但历史上可能留下一层平铺的旧缓存，不能砍掉。"""
    cache = tmp_path / "cache"
    work = cache / "v2" / "BV1flat" / "p1"
    work.mkdir(parents=True)
    (work / "transcript_flat.txt").write_text("平铺的转写正文", encoding="utf-8")
    (work / "ocr.json").write_text('{"h2": "平铺的板书"}', encoding="utf-8")
    monkeypatch.setattr(draft, "_default_cache", lambda: cache)

    got = draft.cached_clean_parts("BV1flat")
    assert got["ok"] is True, got
    assert "平铺的转写正文" in got["转写"], got
    assert got["画面文字"] and "平铺的板书" in got["画面文字"][0], got


# ── 3. 索引隔离（T-24 / 裁定 ⑥）────────────────────────────────────────────
def test_全局取数永远不含初稿(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path))
    _mk(tmp_path, "心理学/认知偏差.md", "# 锚定\n\n先入为主")
    _mk(tmp_path, "知识顾问初稿/BV1 abc.md",
        draft.render(bv="BV1", title="abc", transcript="初稿独有词：逆息代价"))
    from loom.study import ask as study_ask
    glob = study_ask._all_sections()
    assert glob, "全局段列表不该是空的（否则这条用例失去意义）"
    assert not [s for s in glob if "逆息代价" in s["正文"]], "初稿进了全局取数（=并进全局索引）"
    drafts = study_ask._draft_sections()
    assert [s for s in drafts if "逆息代价" in s["正文"]]


def test_search开关决定初稿进不进来(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path))
    _mk(tmp_path, "心理学/认知偏差.md", "# 锚定\n\n先入为主")
    _mk(tmp_path, "知识顾问初稿/BV1 abc.md",
        draft.render(bv="BV1", title="abc", transcript="逆息代价是折损三年寿元"))
    from loom.study import ask as study_ask
    off = study_ask.search("逆息代价", semantic=False)
    assert off["统计"]["初稿"] == 0
    assert not [e for e in off["节选"] if "逆息" in e["正文"]]
    on = study_ask.search("逆息代价", semantic=False, include_draft=True)
    assert on["统计"]["初稿"] > 0
    assert [e for e in on["节选"] if "逆息" in e["正文"]], on


def test_初稿用独立索引文件(tmp_path, monkeypatch):
    from loom.study import semantic as sem
    global_file = sem._index_file("")
    draft_file = sem._index_file("初稿")
    assert global_file.name == "index.npz"
    assert draft_file.name == "index-初稿.npz"
    assert global_file.parent == draft_file.parent


def test_索引建中状态按name分桶(monkeypatch):
    """全局单例时：初稿那一趟会把「建中」盖到全局头上，两套索引互相判对方在跑，谁都建不完。"""
    import threading
    from loom.study import semantic as sem

    gate = threading.Event()
    monkeypatch.setattr(sem, "ready", lambda: {"可语义检索": True})
    monkeypatch.setattr(sem, "embed", lambda texts, batch=16, name="": (gate.wait(5), None)[1])

    sem._BUILDING.clear(); sem._BUILD_STATE.clear()
    try:
        assert sem.start_build(["a"], name="") is True
        assert sem._BUILDING.get("") is True, "建索引期间该桶要为「建中」"
        assert sem.start_build(["b"], name="初稿") is True, "另一个 name 不该被当成「已在建」"
        assert sem._BUILDING.get("初稿") is True
        # 同一个 name 再开一次要被拒（老语义不变）
        assert sem.start_build(["c"], name="") is False
    finally:
        gate.set()
        for _ in range(100):
            if not any(sem._BUILDING.values()):
                break
            time.sleep(0.02)
        sem._BUILDING.clear(); sem._BUILD_STATE.clear()


def test_初稿索引写盘不覆盖全局索引(monkeypatch):
    from loom.study import semantic as sem
    try:
        import numpy as np
    except Exception:      # noqa: BLE001
        pytest.skip("没有 numpy")
    mat_global = np.ones((2, 3), dtype="float32")
    mat_draft = np.zeros((2, 3), dtype="float32")
    assert sem.save_index(mat_global, fp="g") is True
    g0 = sem._index_file("").read_bytes()
    assert sem.save_index(mat_draft, fp="d", name="初稿") is True
    assert sem._index_file("").read_bytes() == g0, "初稿那次存盘把全局索引覆盖了"
    assert sem._index_file("初稿").is_file()
    assert not (sem.load_index(2, "g", name="初稿") is not None), "初稿索引不该认全局的指纹"


# ── 3b. 角色门：只有知识顾问搜得到初稿 ──────────────────────────────────────
def test_搜书房按询问人决定带不带初稿(monkeypatch):
    from loom import collab
    seen: dict = {}
    from loom.study import ask as study_ask

    def _fake_search(q, **kw):
        seen.clear(); seen.update(kw)
        return {"节选": [], "统计": {}}

    monkeypatch.setattr(study_ask, "search", _fake_search)

    action_gate.reset()
    collab.begin_turn("知识顾问")
    partner_tools._handle_sou_shufang(Path("."), "锚定")
    assert seen.get("include_draft") is True

    collab.begin_turn("设定师")
    partner_tools._handle_sou_shufang(Path("."), "锚定")
    assert seen.get("include_draft") is False

    collab.begin_turn("")     # 没有轮上下文（CLI/夹具）：安全的默认是搜不到
    partner_tools._handle_sou_shufang(Path("."), "锚定")
    assert seen.get("include_draft") is False


# ── 5. 取稿 → 初稿（这条链是 B2-6 手动验收的前置）────────────────────────────
def test_书房取稿落初稿并清大文件(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))
    from loom import backends
    from loom.study import video, draft

    monkeypatch.setattr(backends, "supports_vision", lambda *a, **k: False)
    monkeypatch.setattr(video, "fetch_text", lambda *a, **k: {
        "ok": True,
        "证据": {"text": "转写正文：锚定效应", "画面文字": "板书 3-2-1", "images": []},
    })
    cache = _fake_cache(tmp_path, bv="BV1xx411c7mD")
    monkeypatch.setattr(draft, "_default_cache", lambda: cache)

    action_gate.begin_turn(role="知识顾问", via="书房", mode="安静")
    out = partner_tools.run_tool(tmp_path, "取稿",
                                 {"地址": "https://www.bilibili.com/video/BV1xx411c7mD"},
                                 ts="t-qg")
    assert out.get("t") == "result", out
    assert "初稿已存" in out["text"], out["text"]
    files = list(draft.draft_root().glob("*.md"))
    assert len(files) == 1
    meta = draft.meta_of(files[0])
    assert meta["标签"] == "初稿" and meta["状态"] == "完成"
    assert files[0].name.startswith("BV1xx411c7mD ")
    body = files[0].read_text(encoding="utf-8")
    assert "锚定效应" in body and "板书 3-2-1" in body
    # 完成后清大文件；文本资产留着
    work = cache / "v2" / "BV1xx411c7mD" / "p1" / _CID
    assert not (work / "video.mp4").exists()
    assert (work / "asr.json").exists()


def test_书内取稿不落初稿(tmp_path, monkeypatch):
    """书内（via=""）取稿只是为了当场用材料，不该在知识库里留草稿。"""
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))
    from loom import backends
    from loom.study import video, draft

    monkeypatch.setattr(backends, "supports_vision", lambda *a, **k: False)
    monkeypatch.setattr(video, "fetch_text", lambda *a, **k: {
        "ok": True, "证据": {"text": "转写正文", "画面文字": "", "images": []}})
    action_gate.begin_turn(role="领航员", via="", mode="安静")
    out = partner_tools.run_tool(tmp_path, "取稿",
                                 {"地址": "https://www.bilibili.com/video/BV1xx411c7mD"},
                                 ts="t-qg2")
    assert "初稿已存" not in str(out.get("text") or "")
    assert not list(draft.draft_root().glob("*.md"))


# ── T19：同一个 BV 换标题，落盘要覆盖原来那份（作者 2026-11-23 选 A）──────────
#
# 现状：`draft_path()` 把标题拼进文件名，而 `save_draft()` 内部不按 BV 去重
# ⇒ BV 相同、标题不同 = **两份文件**，与 docstring「一条视频只有一份初稿」不符
# （需求方实测落出过 61821 B + 1438 B 两份，`is_draft()` 都是 True）。
# 作者选 A：**保留带标题的命名，但落盘前按 BV 前缀找已有的那份、覆盖它**（文件名沿用旧的）。
def test_同BV换标题落盘要覆盖原来那份(tmp_path, monkeypatch):
    """**核心断言**：换标题不新增文件，文件名沿用老标题，新标题进正文。"""
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path))
    old = draft.save_draft(bv="BV1x", title="老标题", transcript="老转写")
    assert old.name == "BV1x 老标题.md"
    new = draft.save_draft(bv="BV1x", title="新标题", transcript="新转写")

    files = sorted(p.name for p in draft.draft_root().glob("*.md"))
    assert len(files) == 1, f"换标题后多出一份（应该有且只有一份）：{files}"
    assert files == ["BV1x 老标题.md"], f"文件名没沿用旧的：{files}"
    assert new.name == "BV1x 老标题.md", new
    body = new.read_text(encoding="utf-8")
    assert "新标题" in body, "新标题没进正文"
    assert "新转写" in body, "新转写没进正文"
    assert "老转写" not in body, "旧转写没被覆盖"
    # 仍然是一份合法初稿
    assert draft.is_draft(new)


def test_bv为空时不同标题仍是两份(tmp_path, monkeypatch):
    """对照：没有 BV 就没有"同一视频"可言，按标题各算各的 —— 复用只作用于有 BV 的场合。"""
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path))
    draft.save_draft(bv="", title="甲", transcript="A")
    draft.save_draft(bv="", title="乙", transcript="B")
    files = sorted(p.name for p in draft.draft_root().glob("*.md"))
    assert len(files) == 2, files
    assert set(files) == {"甲.md", "乙.md"}, files


def test_同BV历史遗留多份时只覆盖最新那份且不删(tmp_path, monkeypatch):
    """≥2 份（旧版留下的）⇒ 覆盖 mtime 最新那份，**其余一个都不删**。"""
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path))
    root = draft.draft_root()
    root.mkdir(parents=True, exist_ok=True)
    a = root / "BV1x 旧甲.md"
    b = root / "BV1x 旧乙.md"
    a.write_text(draft.render(bv="BV1x", title="旧甲", transcript="甲"), encoding="utf-8")
    b.write_text(draft.render(bv="BV1x", title="旧乙", transcript="乙"), encoding="utf-8")
    import os
    os.utime(a, (1000, 1000))
    os.utime(b, (2000, 2000))          # b 更新
    got = draft.save_draft(bv="BV1x", title="新标题", transcript="新转写")
    # 三份都还在（不许删）
    files = sorted(p.name for p in root.glob("*.md"))
    assert len(files) == 2, f"删掉了历史遗留文件：{files}"
    assert got.name == "BV1x 旧乙.md", f"没覆盖最新的那份：{got.name}"
    assert "新转写" in got.read_text(encoding="utf-8")
    assert "甲" in a.read_text(encoding="utf-8"), "较旧那份被动了"

