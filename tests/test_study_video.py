# -*- coding: utf-8 -*-
"""取稿封装（bv.py 子进程）的测试：**全用假 bv.py，不联网、不起真进程**。

守四件：
1. 缺件要说清缺什么（不静默失败、不抛栈）；
2. 纯文字路径不需要 ffmpeg（能退化）；
3. bv.py 打日志 + 最后一行 JSON 时，仍能解析到证据；
4. import 这个模块**不发请求、不起子进程**。
"""
from __future__ import annotations

import subprocess
import sys

import pytest

from loom.study import video as V


class Result:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


@pytest.fixture
def fake_bv(tmp_path, monkeypatch):
    """造一个假 bv.py + 假 python 路径，把环境指针都指过去。"""
    bvpy = tmp_path / "bv.py"
    bvpy.write_text("# 假 bv.py\n", encoding="utf-8")
    py = tmp_path / "python.exe"
    py.write_text("", encoding="utf-8")
    monkeypatch.setenv("LOOM_BVPY", str(bvpy))
    monkeypatch.setenv("LOOM_BV_PYTHON", str(py))
    monkeypatch.setenv("BILI_VISION_FFMPEG", str(tmp_path / "ffmpeg.exe"))
    monkeypatch.setenv("BILI_VISION_FFPROBE", str(tmp_path / "ffprobe.exe"))
    return {"bvpy": bvpy, "python": py, "dir": tmp_path}


# ── 就绪探测 ───────────────────────────────────────────────────────────────
def test_缺bvpy时探测说清楚(fake_bv, monkeypatch):
    monkeypatch.setenv("LOOM_BVPY", str(fake_bv["dir"] / "没有这个.py"))
    #2026-10-30：现在 `_pick` 遇到不存在的路径会**继续往下找**，
    #而 Loom已把 bv.py副本到 `~/.loom/vendor/bili-vision/`，所以光改环境变量造不出“缺 bv.py”。
    #这里把两个真实候选也一并遮掉，自己造前提。
    monkeypatch.setattr(V, "DEFAULT_BVPY", fake_bv["dir"] / "不存在.py", raising=False)
    monkeypatch.setattr(V, "DSH_BVPY", fake_bv["dir"] / "也不存在.py", raising=False)
    #2026-10-31：包内那份也补进候选了，遮的时候要一并遮住
    monkeypatch.setattr(V, "USER_BVPY", fake_bv["dir"] / "也不在.py", raising=False)
    monkeypatch.setenv("LOOM_BVPY", str(fake_bv["dir"] / "没有这个.py"))
    p = V.probe()
    assert p["ok"] is True and p["取稿"] is False
    assert "bv.py" in p["缺失"]
    assert "拖" in p["hint"] or "拖进来" in p["hint"] or "指定" in p["hint"]


def test_有bvpy但没ffmpeg时能取文字看不了画面(fake_bv, monkeypatch):
    #2026-10-30：这条以前靠“机器上恰好没 ffmpeg”当前提，很脆；
    #现在把所有能找到它的地方都指到空目录，自己造出这个前提。
    import loom.study.asr as _asr
    monkeypatch.setattr(V, "DEFAULT_FFMPEG_DIR", fake_bv["dir"] / "不存在的目录", raising=False)
    monkeypatch.setattr(V, "VENDOR", fake_bv["dir"], raising=False)
    #2026-11-01：历史上曾改用 LGPL 构建，那时候选链变长——tools() 的候选第二层是
    #`from .asr import VENDOR`（函数内现取 asr 模块的值），第三层 DEFAULT_FFMPEG_DIR
    #真实指向 ~/.loom/vendor/bili-vision-tools/bin（那里现在有真 ffmpeg）。
    #所以 asr.VENDOR 和 DEFAULT_FFMPEG_DIR 都要遮，前提才成立。
    monkeypatch.setattr(_asr, "VENDOR", fake_bv["dir"], raising=False)
    monkeypatch.setattr(V, "PKG_VENDOR", fake_bv["dir"] / "也没有", raising=False)
    p = V.probe()
    assert p["取稿"] is True and p["画面"] is False
    assert "ffmpeg" in p["hint"]


def test_四件齐时画面可用(fake_bv, monkeypatch):
    (fake_bv["dir"] / "ffmpeg.exe").write_text("", encoding="utf-8")
    (fake_bv["dir"] / "ffprobe.exe").write_text("", encoding="utf-8")
    p = V.probe()
    assert p["取稿"] is True and p["画面"] is True and p["hint"] == ""


def test_缓存目录可改位置(monkeypatch, tmp_path):
    monkeypatch.setenv("BILI_VISION_CACHE", str(tmp_path / "我的缓存"))
    assert str(V.cache_dir()) == str(tmp_path / "我的缓存")


# ── 取稿 ──────────────────────────────────────────────────────────────────
def test_取稿命令带纯文字参数(fake_bv):
    seen = {}

    def runner(cmd, **kw):
        seen["cmd"] = cmd
        seen["env"] = kw.get("env") or {}
        return Result(stdout='日志行\n{"text": "他说：先慢一点。"}\n')

    out = V.fetch_text("https://www.bilibili.com/video/BV1xx", runner=runner)
    assert out["ok"] is True
    assert "--subtitle-only" in seen["cmd"] and "--no-video" in seen["cmd"]
    assert "inspect" in seen["cmd"]
    assert seen["env"]["BILI_VISION_CACHE"] == V.tools()["cache"]
    assert out["证据"]["text"].startswith("他说")


def test_日志混在输出里也能解析(fake_bv):
    stdout = ('[1/3] 下载…\n{"阶段": "1"}\n[2/3] 转写…\n'
              '{"text": "正文", "images": []}\n')
    out = V.fetch_text("BV1", runner=lambda *a, **k: Result(stdout=stdout))
    assert out["ok"] is True and out["证据"]["text"] == "正文"


def test_没有bvpy时不抛异常(fake_bv, monkeypatch):
    monkeypatch.setenv("LOOM_BVPY", "")
    monkeypatch.setattr(V, "DEFAULT_BVPY", fake_bv["dir"] / "缺.py")
    # 测试同时遮住包内与用户 vendor 候选，构造缺件场景
    monkeypatch.setattr(V, "DSH_BVPY", fake_bv["dir"] / "也缺.py")
    monkeypatch.setattr(V, "USER_BVPY", fake_bv["dir"] / "还缺.py", raising=False)
    out = V.fetch_text("BV1", runner=lambda *a, **k: Result())
    assert out["ok"] is False and out["code"] == "no_bvpy"


def test_空地址直接拒(fake_bv):
    out = V.fetch_text("   ")
    assert out["ok"] is False and out["code"] == "no_target"


def test_非零退出给可读原因(fake_bv):
    out = V.fetch_text("BV1", runner=lambda *a, **k: Result(returncode=1, stderr="失败：需要 SESSDATA"))
    assert out["ok"] is False and out["code"] == "fetch_failed"
    assert "SESSDATA" in out["text"]


def test_超时给可读原因(fake_bv):
    def runner(*a, **k):
        raise subprocess.TimeoutExpired(cmd="bv", timeout=1)
    out = V.fetch_text("BV1", timeout=120, runner=runner)
    assert out["ok"] is False and out["code"] == "timeout"
    assert "分钟" in out["text"]


def test_输出不是JSON时说人话(fake_bv):
    out = V.fetch_text("BV1", runner=lambda *a, **k: Result(stdout="一堆普通文字\n没有 JSON"))
    assert out["ok"] is False and out["code"] == "bad_output"


# ── 证据压成文本 ───────────────────────────────────────────────────────────
def test_证据压成文本只有三样且不编():
    ev = {"meta": {"title": "某集"}, "text": "转写正文",
          "images": [{"at": 12.5, "desc": "画面：两人对坐", "ocr": "字幕：走了"},
                     {"at": 30, "desc": ""}]}
    s = V.evidence_text(ev)
    assert "【片名】某集" in s and "【转写/字幕】" in s and "【画面】" in s
    assert "12.5" in s and "画面：两人对坐" in s and "字幕：走了" in s
    assert V.evidence_text({}) == ""          # 什么都没有就返回空，不编


# ── 边界：import 不发请求、不起进程 ────────────────────────────────────────
def test_import模块本身不联网不起进程(monkeypatch):
    """tools()/probe() 只读文件系统；这条测试把 subprocess 换成会爆炸的东西。"""
    def boom(*a, **k):
        raise AssertionError("不该起子进程")
    monkeypatch.setattr(subprocess, "run", boom)
    assert "ok" in V.probe()


# ── 2026-11-17 作者看到的「取回来的稿子全是乱码」：子进程输出解码 ──────────────
def test_子进程输出不许按UTF8硬解中文():
    """中文 Windows 上子进程按系统代码页（cp936）写 stdout。照 UTF-8 硬解会把整段
    转写打成 U+FFFD，而且 errors=replace 把字符永久吞掉 —— 这正是作者看到的乱码。
    缓存里的转写文件本身是好的 UTF-8，所以「文件对、传给模型的文本错」。"""
    正文 = "就真的会写的老作者 看见这六个字就知道你是菜鸟"
    got = V._decode_out(正文.encode("cp936"))
    assert got == 正文, got
    # 测试里的 runner 给的是 str：原样返回，不做二次解码
    assert V._decode_out("已经是 str 就原样返回") == "已经是 str 就原样返回"
    assert V._decode_out(b"") == ""
    # UTF-8 字节优先按 UTF-8 解，不许被代码页带偏
    assert V._decode_out(正文.encode("utf-8")) == 正文


def test_子进程环境把输出钉成UTF8(monkeypatch):
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str("."))
    assert V._env().get("PYTHONIOENCODING") == "utf-8"


# ── 2026-11-23 T16：无字幕长视频的「救」那两条路径必须转发进度 ─────────────────
#
# 背景（需求方真机实测，`BV1Qk7JzTEwR` 31.4 分钟无字幕）：整条 `fetch_text` 跑了 891 秒，
# 但 sink 只收到 5 条阶段事件，`15.1s → 844.1s` 之间**静默 829 秒**。前端看门狗
# `TIMEOUT.videoIdle = 600000`（10 分钟）靠每条 status 续命 ⇒ 真实书房里会在第 ~615 秒
# 被掐断，文案是「取稿还在转写，已经等太久」，而它其实还在正常干活。
#
# 根因是两条"救"的路径不转发：`_rescue_via_text`（子进程 `capture_output` 攒完才给）
# 与 `_with_asr`（`asr.transcribe` 有 `progress=` 但没接）。下面两条测试钉住这两个。
_VIDEO_IDLE_BUDGET_S = 600      # 前端 core.js TIMEOUT.videoIdle = 600000 ms
_ASR_FIRST_LOG_MAX_SEC = 120.0  # 第一条转写进度最晚出现在第多少"音频秒"（真机首条在 ~20s）


def _bv_log_lines() -> list[str]:
    """bv.py 在转写那 14 分钟里真的会打的行（命中 `_STAGE_RULES` 的「转写字幕」档）。

    末两行是 `_rescue_via_text` 解析正文用的真形状（`[起-止 s asr]` 前缀 + 正文）——
    没有它这趟救会返回 None，那是另一件事，别把两件事混进同一条测试。
    """
    return ["开始缓存视频…", "本地转写中…(第 1/190 分钟)", "本地转写中…(第 60/190 分钟)",
            "本地转写中…(第 120/190 分钟)", "音轨解码完成", "转写完成",
            "[0.0-2.6s asr] 就真的会写的老作者", "[2.6-5.0s asr] 看见这六个字就知道你是菜鸟"]


def test_救那趟子进程要边跑边转进度_不许攒完再给(fake_bv, monkeypatch):
    """`_rescue_via_text` 走 `_run_streaming`：每条 stdout 行都要转给 sink。

    改前（`runner(cmd, capture_output=True, ...)`）：sink **收 0 条**（实测）。
    这一条在改前的树上会红 —— 这就是"先红后绿"的那条。
    """
    got: list[tuple[str, str]] = []
    monkeypatch.setattr(V, "_progress_sink", None)
    V.set_progress_sink(lambda line: got.append((V.stage_of(line), str(line).strip())))
    try:
        lines = _bv_log_lines()

        class R:
            returncode = 0
            stdout = "\n".join(lines)
            stderr = ""

        out = V._rescue_via_text(str(fake_bv["bvpy"]), str(fake_bv["python"]),
                                 "BV1", start=None, end=None,
                                 runner=lambda *a, **k: R(), timeout=60)
    finally:
        V.set_progress_sink(None)

    assert out is not None, "救那趟没返回结果"
    assert got, "子进程那趟一条进度都没转发 —— 界面会以为它死了"
    # 每一行都转发（不是只挑一句），且转写那几句都认成了「转写字幕」
    assert len(got) == len(lines), (len(got), len(lines))
    staged = [s for s, _ in got if s]
    assert staged.count(V.STAGE_TRANS) >= 3, got
    assert all(s in V.STAGES for s in staged), staged


def test_救那趟相邻进度间隔不超过看门狗预算(fake_bv, monkeypatch):
    """静默窗口不许跨过 `videoIdle`（10 分钟）。

    用**虚拟时钟**（每行推进 60 秒，不真 sleep）：真机上的实际间隔取决于 bv.py 自己
    多久打一行，这里钉的是"**每一行都转发**"这个性质——只要行没被攒起来，
    相邻两条阶段事件之间最多隔"子进程打一行的时间"，不会是一整段 829 秒。
    """
    budget = _VIDEO_IDLE_BUDGET_S
    step = 60.0                       # 虚拟时钟：每条日志行代表 60 秒真实工作
    clock = {"t": 0.0}
    seen: list[tuple[float, str]] = []

    def sink(line: str) -> None:
        clock["t"] += step
        st = V.stage_of(line)
        if st:
            seen.append((clock["t"], st))

    monkeypatch.setattr(V, "_progress_sink", None)
    V.set_progress_sink(sink)
    try:
        class R:
            returncode = 0
            stdout = "\n".join(_bv_log_lines())
            stderr = ""

        V._rescue_via_text(str(fake_bv["bvpy"]), str(fake_bv["python"]), "BV1",
                           start=None, end=None,
                           runner=lambda *a, **k: R(), timeout=60)
    finally:
        V.set_progress_sink(None)

    assert seen, "没有任何阶段事件，间隔无从谈起"
    gaps = [b[0] - a[0] for a, b in zip(seen, seen[1:])]
    assert gaps, seen
    assert max(gaps) <= budget, f"最大静默 {max(gaps)}s 超过看门狗预算 {budget}s：{seen}"


def test_自带转写要接上progress回调(fake_bv, monkeypatch):
    """`_with_asr` 必须把 `progress=` 传给 `asr.transcribe`（改前没接，那 14 分钟同样静默）。

    这里直接钉"传了"这件事：用一个记录型假 transcribe，断言它收到了 `progress` 且
    那个回调能真的把行转出来。比跑真转写便宜得多，也不会碰到模型。
    """
    from loom.study import asr

    calls: dict = {}

    def fake_transcribe(path, *, timeout=1800, runner=None, progress=None):
        calls["progress"] = progress
        calls["path"] = path
        if progress:
            progress("正在读音频…")
            progress("正在转写…（3 分钟音频，本机大约要 1 分钟）")
        return {"ok": True, "段": [{"start": 0.0, "end": 1.0, "text": "转写正文"}],
                "文本": "转写正文", "字数": 4, "音频秒数": 3.0, "耗时": 0.1}

    got: list[str] = []
    monkeypatch.setattr(V, "_progress_sink", None)
    monkeypatch.setattr(asr, "ready", lambda: {"转写": True})
    monkeypatch.setattr(asr, "transcribe", fake_transcribe)
    monkeypatch.setattr(V, "_cached_media", lambda target: str(fake_bv["dir"] / "audio.m4a"))
    (fake_bv["dir"] / "audio.m4a").write_bytes(b"x" * 2000)     # >1024 才算数
    V.set_progress_sink(lambda line: got.append(str(line).strip()))
    try:
        res = V._with_asr({"ok": False, "code": "no_subs"}, "BV1",
                          start=None, end=None, runner=lambda *a, **k: None)
    finally:
        V.set_progress_sink(None)

    assert calls.get("progress") is not None, "asr.transcribe 没收到 progress 回调（那 14 分钟会静默）"
    assert res.get("ok") is True and res["证据"]["text"] == "转写正文"
    # 回调真的接到了 sink。两条都转出去了（**续看门狗**靠的是 status 事件本身，
    # 认不出阶段也没关系——前端保持上一段）；「正在转写…」那条还要认出「转写字幕」。
    assert len(got) == 2, got
    assert got[0].startswith("正在读音频"), got
    assert V.stage_of(got[1]) == V.STAGE_TRANS, got


def test_进度sink坏了也不许影响取稿(fake_bv, monkeypatch):
    """进度是旁路：sink 抛异常时，取稿结果与 stdout 一个字都不许少。"""
    def boom(_line):
        raise RuntimeError("sink 炸了（测试注入）")

    monkeypatch.setattr(V, "_progress_sink", None)
    V.set_progress_sink(boom)
    try:
        class R:
            returncode = 0
            stdout = "\n".join(_bv_log_lines())
            stderr = ""

        out = V._rescue_via_text(str(fake_bv["bvpy"]), str(fake_bv["python"]), "BV1",
                                 start=None, end=None,
                                 runner=lambda *a, **k: R(), timeout=60)
    finally:
        V.set_progress_sink(None)
    assert out is not None, "sink 抛异常把整趟救都搞没了"
    assert out["证据"]["text"], out


# ── 2026-11-23 T17：源头（bv.py 的 whisper 生成器循环）必须自己说话 ──────────────
#
# T16 只是把线接好了：`_run_streaming` 会转发 bv.py 的每一行、`_with_asr` 接了 progress。
# 但真机再量一次（31.4 分钟音轨，`bv.py text --force-asr`）仍是
#   7.80s 音轨解码完成 → 881.60s 转写完成，**中间 873.8 秒一条都没有**。
# 根因在 bv.py 里：`out = [{...} for s in segs if ...]` 这行 list 推导的循环体
# **没有任何 log()**，而 `segs` 是生成器（边解码边产出）。所以「源头不说话」——
# 只在 study/video.py 里改永远治不好。这里直接测 bv.py 的 `_collect_segments`。
def _load_bv_module():
    """独立加载 vendored bv.py（**不走 `_load_bv`**：那个有全局缓存 `_BV_MOD`，
    别的测试装过假 bv.py 之后这里会拿到那个假模块）。"""
    import importlib.util
    from pathlib import Path
    p = Path(V.__file__).resolve().parents[1] / "vendor" / "bili-vision" / "bv.py"
    assert p.is_file(), f"找不到 vendored bv.py：{p}"
    name = "bv_test_%d" % id(p)
    spec = importlib.util.spec_from_file_location(name, p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _seg_stream(n: int, step: float, *, empty_every: int = 0):
    """假 `segs` 生成器（faster-whisper 的产出形状：start/end/text）。"""
    class _S:
        __slots__ = ("start", "end", "text")

        def __init__(self, a, b, t):
            self.start, self.end, self.text = a, b, t

    for i in range(n):
        if empty_every and i % empty_every == 0:
            yield _S(i * step, (i + 1) * step, "   ")
            continue
        yield _S(i * step, (i + 1) * step, "段%d" % (i + 1))


def test_whisper生成器循环要边消费边报进度():
    """**核心断言**：转写那几十万毫秒里，bv.py 必须持续吐进度行。

    真机形状：31.4 分钟音轨 → 1448 段 → 881 秒跑完。用虚拟时钟（每段 1.3 秒音频，
    不真 sleep）复现这个形状，断言「相邻两条进度行之间的**音频秒**间隔 ≤ 看门狗预算」。
    改前（list 推导、循环体无 log）这条会红 —— 那时 `log` 只有开头一句和结尾一句。
    """
    mod = _load_bv_module()
    logs: list[str] = []
    old = mod.set_log_sink(lambda s: logs.append(str(s)))
    try:
        out = mod._collect_segments(_seg_stream(1448, 1.3), 1885.5)
    finally:
        mod.set_log_sink(old)

    assert len(out) == 1448, len(out)          # `out` 的形状/数量一个字不能变
    assert logs, "源头一句进度都没吐 —— 界面会静默到看门狗掐断"

    # 每条进度行里的「已到 X/Ys」，取 X 当音频秒坐标
    import re
    secs = [float(m.group(1)) for m in
            (re.search(r"已到 ([\d.]+)/", s) for s in logs) if m]
    assert len(secs) >= 10, f"进度行太少（{len(secs)} 条），等于没说话：{logs[:5]}"
    gaps = [b - a for a, b in zip(secs, secs[1:])]
    assert max(gaps) <= _VIDEO_IDLE_BUDGET_S, \
        f"音频秒口径最大间隔 {max(gaps)}s 超过看门狗预算 {_VIDEO_IDLE_BUDGET_S}s"
    # 首条不该等到很晚才出现（否则"开头就静默"照样被掐）
    assert secs[0] <= _ASR_FIRST_LOG_MAX_SEC, f"第一条进度出现得太晚：{secs[0]}s"


def test_转写完成那行措辞与段数没变():
    """下游 `_rescue_via_text` 是按 `[x-y s asr]` 前缀切正文的，形状一变就全空。"""
    mod = _load_bv_module()
    logs: list[str] = []
    old = mod.set_log_sink(lambda s: logs.append(str(s)))
    try:
        out = mod._collect_segments(_seg_stream(5, 3.0), 15.0)
    finally:
        mod.set_log_sink(old)
    assert out == [{"start": 0.0, "end": 3.0, "text": "段1"},
                   {"start": 3.0, "end": 6.0, "text": "段2"},
                   {"start": 6.0, "end": 9.0, "text": "段3"},
                   {"start": 9.0, "end": 12.0, "text": "段4"},
                   {"start": 12.0, "end": 15.0, "text": "段5"}], out
    # 5 段 = 15 音频秒，没到 20 秒门槛（也没到 50 段）⇒ 不该打进度（短稿别刷屏）
    assert not [l for l in logs if "进度" in l], logs


def test_进度门槛是20秒音频或50段先到者为准():
    """钉住那个门槛本身：**恰好**到 20 秒就该打（`>=`，不是 `>`）。"""
    mod = _load_bv_module()
    logs: list[str] = []
    old = mod.set_log_sink(lambda s: logs.append(str(s)))
    try:
        mod._collect_segments(_seg_stream(2, 10.0), 20.0)   # 第 2 段结束正好 20.0s
    finally:
        mod.set_log_sink(old)
    assert len([l for l in logs if "进度" in l]) == 1, logs
    assert mod._ASR_LOG_EVERY_SEC == 20.0 and mod._ASR_LOG_EVERY_SEGS == 50


def test_空白段不进out也不触发进度():
    """faster-whisper 会吐 `text=""` 的段。它们不该被计进 out，也不该算"已到 Xs"。"""
    mod = _load_bv_module()
    logs: list[str] = []
    old = mod.set_log_sink(lambda s: logs.append(str(s)))
    try:
        out = mod._collect_segments(_seg_stream(100, 1.0, empty_every=1), 100.0)
    finally:
        mod.set_log_sink(old)
    assert out == [], out
    assert not [l for l in logs if "进度" in l], logs


def test_进度节奏常量化_别每段都刷屏():
    """1448 段全打会刷屏；断言实际行数在一个合理区间（这里钉住量级）。"""
    mod = _load_bv_module()
    logs: list[str] = []
    old = mod.set_log_sink(lambda s: logs.append(str(s)))
    try:
        mod._collect_segments(_seg_stream(1448, 1.3), 1885.5)
    finally:
        mod.set_log_sink(old)
    n = len([l for l in logs if "进度" in l])
    assert 30 <= n <= 200, f"进度行 {n} 条，节奏不对（太多=刷屏，太少=还在静默）"


# ── 2026-11-23 T18：进程内那条 bv.py 的缓存落点必须听 LOOM_HOME ────────────────
#
# 现象：`_bv_inproc` 只钉了 `BILI_SESSDATA`，没钉 `BILI_VISION_CACHE`；而 bv.py 的
# `CACHE = Path(os.environ.get("BILI_VISION_CACHE") or Path.home()/".loom"/…)`
# 是**模块级常量、import 时求值** ⇒ 隔离实例跑取稿会把缓存写进作者真实 `~/.loom`。
# 铁律：**改模块属性，不是设环境变量**（模块已缓存进 `_BV_MOD` + `sys.modules`，
# 之后设 env 对它完全无效 —— 照"钉环境变量"改会以为修了其实是假修）。
def _fake_bv_module(tmp_path):
    """造一个**与真 bv.py 同形状**的假模块：CACHE 是 import 时求值的模块常量。"""
    p = tmp_path / "fakebv.py"
    p.write_text(
        "import os\n"
        "from pathlib import Path\n"
        "CACHE = Path(os.environ.get('BILI_VISION_CACHE') or\n"
        "             (Path.home() / '.loom' / 'vendor' / 'bili-vision-cache'))\n"
        "MARK = []\n"
        "_LOG_SINK = None\n"
        "def set_log_sink(fn):\n"
        "    global _LOG_SINK\n"
        "    old = _LOG_SINK\n"
        "    _LOG_SINK = fn\n"
        "    return old\n"
        "def log(m): pass\n"
        "def main():\n"
        "    MARK.append(str(CACHE))\n"
        "    raise SystemExit(0)\n",
        encoding="utf-8")
    return p


def test_进程内跑bv缓存落点要跟着LOOM_HOME走(tmp_path, monkeypatch):
    """**核心断言**：`_bv_inproc` 跑的过程中，bv 模块读到的 `CACHE` 必须是 `cache_dir()`。

    改前（只钉 BILI_SESSDATA）：`main()` 里读到的 CACHE 仍是真实 `~/.loom` ⇒ 这条会红。
    """
    from pathlib import Path

    monkeypatch.setenv("LOOM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("BILI_VISION_CACHE", str(V.cache_dir()))   # 注意：设了也不该靠它生效
    fake = _fake_bv_module(tmp_path)
    V._BV_MOD = None
    sys.modules.pop("loom_bv_inproc", None)
    mod = V._load_bv(str(fake))
    assert mod is not None
    try:
        V._bv_inproc(str(fake), ["inspect", "BV1"], 60)
        assert mod.MARK, "假 main() 没跑起来（这条测试失去意义）"
        # 顺带钉住"只设环境变量不算修"：如果实现退化成设 env，这条会红
        assert Path(mod.MARK[0]) == Path(V.cache_dir()), \
            f"进程内那趟把缓存落点留在了 {mod.MARK[0]}，而 cache_dir() 是 {V.cache_dir()}"
    finally:
        V._BV_MOD = None
        sys.modules.pop("loom_bv_inproc", None)


def test_进程内跑完要把模块CACHE复原(tmp_path, monkeypatch):
    """`finally` 那条：跑前跑后 `mod.CACHE` 必须逐字相等（别把钉住的值留下）。"""
    monkeypatch.setenv("LOOM_HOME", str(tmp_path / "home"))
    fake = _fake_bv_module(tmp_path)
    V._BV_MOD = None
    sys.modules.pop("loom_bv_inproc", None)
    mod = V._load_bv(str(fake))
    assert mod is not None
    before = mod.CACHE
    try:
        V._bv_inproc(str(fake), ["inspect", "BV1"], 60)
        assert mod.CACHE == before, f"跑完没复原：{mod.CACHE} != {before}"
    finally:
        V._BV_MOD = None
        sys.modules.pop("loom_bv_inproc", None)
