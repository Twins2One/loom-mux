# -*- coding: utf-8 -*-
"""文件占用统计与清理（0.9.0-beta J 项）。

**这个面板为什么值得做**（2026-11-17 02:4x 实测基线）：

| 位置 | 占用 |
|---|---|
| `~/.loom/vendor/`（取稿缓存 + ffmpeg + whisper + 向量模型） | **1387.5 MB / 5882 文件** |
| 　└ `bili-vision-cache/`（视频/音频/帧图/转写） | **558.9 MB / 443 文件**，只增不减 |
| `知识库/`（全部教材 + 语料 + 个人图书馆） | 2.9 MB / 136 文件 |
| 安装目录 | 1569.4 MB / 2536 文件 |

**一份教材 30 KB，一个视频缓存 10 MB，差 300 倍** —— 所以作者真正被占的地方是
用户目录里的取稿缓存和程序本体，不是他的稿子。面板的重点要照缓存，别照文档。

**三条纪律（每条都对应一条既有裁定）**
1. **只读优先**：统计是纯本地文件系统遍历，不联网、不调模型、不起进程。
2. **清理一律作者点**：`clean()` 不会被任何自动流程调用；这里也**不做**"超阈值自动删"。
3. **级别三档**（`可直接清` / `要确认` / `不许动`），而且**只对 `可直接清` 真的动手**：
   - `可直接清` = 取稿缓存里的媒体件（视频/音频/帧图）——它们的内容已经被初稿吃进去了；
   - `要确认` = 历史教材版本 / 日志 / 转写与向量模型——删了要重新下载或不可再生，
     设计 §八 的"未定②：历史版本要不要改成归档"还没定，所以**未定项不擅自实现删除**；
   - `不许动` = 正文、设定集、语料原文、个人图书馆、安装目录——这些不是"占用"，是作者的稿子。
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any

LEVEL_FREE = "可直接清"
LEVEL_CONFIRM = "要确认"
LEVEL_KEEP = "不许动"

# 清理时认的"大件"（与 `study/draft.py` 同一份口径，别各写一套）
_MEDIA_SUFFIXES = (".mp4", ".flv", ".mkv", ".webm", ".mov", ".m4a", ".mp3",
                   ".aac", ".wav", ".opus", ".flac", ".jpg", ".jpeg", ".png", ".webp")

# 不进统计的目录（速记本似的 .git、临时件），以及不许被 clean 碰的名字
_SKIP_DIRS = {".git", "__pycache__", "node_modules"}

# ── 扫描预算（2026-12-11 F4）────────────────────────────────────────────────
# 事故形状：`GET /api/space` 前端 20 s 超时，面板空白。查因后确认**不是**这个端点坏，
# 是「日志」那一项在 `~/.loom` 上**无界递归**：作者把 LOOM_HOME 指到一个大目录时，
# 实测：LOOM_HOME 指到大目录时 131.5 s，指到 loom-dev 时 41.6 s。统计面板不该被一次遍历拖死。
# 两道预算：
#   - 单项兜底 `_DEFAULT_DEADLINE_MS`：任何一次 `_walk` 最多跑这么久；
#   - 整页兜底 `_TOTAL_BUDGET_MS`：`categories()` 全体的上限（20 项各 1.5 s 也能到 30 s）。
# 超预算**不抛异常**，只截断并在返回值里标出来 —— 宁可少报，绝不静默给偏小的数字。
_DEFAULT_DEADLINE_MS = 1500
_TOTAL_BUDGET_MS = 8000


def _deadline_of(deadline_ms: int | None) -> float | None:
    """None ⇒ 用单项默认预算；≤0 ⇒ **不限时**（`clean()` 的复算要老行为）。"""
    ms = _DEFAULT_DEADLINE_MS if deadline_ms is None else int(deadline_ms)
    return None if ms <= 0 else time.monotonic() + ms / 1000.0


def _walk(path: Path, *, suffixes: set[str] | None = None,
          skip: set[str] = frozenset(), deadline_ms: int | None = None,
          stats: dict[str, Any] | None = None) -> tuple[int, int, float]:
    """(总字节, 文件数, 最近 mtime)。

    读不到就跳过——统计面板不许因为一个坏目录白屏。
    `suffixes` 给了就只数这些后缀（**日志那项必须这么做**：`~/.loom` 底下还压着
    `vendor/` 的 1.3 GB，整目录算一遍会把缓存重复计进"日志"里）。

    **时间预算**（F4）：`deadline_ms=None` 走 `_DEFAULT_DEADLINE_MS`，`≤0` 表示不限时。
    超预算就停，**不抛异常**；已扫条目数 / 是否被截断由可选出参 `stats` 带回
    （键：`已扫条目数` / `已扫文件数` / `被截断`）。
    为什么每秒不是每个条目都读时钟：`time.monotonic()` 很便宜但不是免费，256 条查一次
    足够精确（真正的大目录一秒能扫十万条，粗一点也远好过把面板拖死）。
    """
    total = 0
    count = 0
    newest = 0.0
    scanned = 0
    truncated = False
    deadline = _deadline_of(deadline_ms)
    stack = [path]
    while stack:
        if deadline is not None and time.monotonic() > deadline:
            truncated = True
            break
        cur = stack.pop()
        try:
            it = os.scandir(cur)
        except OSError:
            continue
        with it:
            for e in it:
                scanned += 1
                if deadline is not None and (scanned & 255) == 0 \
                        and time.monotonic() > deadline:
                    truncated = True
                    break
                try:
                    if e.is_dir(follow_symlinks=False):
                        if e.name in _SKIP_DIRS or e.name in skip:
                            continue
                        stack.append(Path(e.path))
                        continue
                    if not e.is_file(follow_symlinks=False):
                        continue
                    if suffixes is not None and Path(e.name).suffix.lower() not in suffixes:
                        continue
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                total += int(st.st_size)
                count += 1
                if st.st_mtime > newest:
                    newest = float(st.st_mtime)
        if truncated:
            break
    if stats is not None:
        stats["已扫条目数"] = scanned
        stats["已扫文件数"] = count
        stats["被截断"] = truncated
    return total, count, newest



def _shape_item(key: str, name: str, path_text: str, level: str, note: str, *,
                size: int, count: int, newest: float, clearable: int = 0,
                clear_suffixes: set[str] | None = None, truncated: bool = False,
                scanned: int = 0, extra: dict | None = None) -> dict[str, Any]:
    """把「数出来的东西」装配成面板那一行。`_item` 与日志项都走这里，免得两份形状漂。"""
    out = {"key": key, "名称": name,
           "路径": path_text,
           "大小": size, "文件数": count,
           "最后使用": (time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(newest))
                        if newest else ""),
           "级别": level, "说明": note,
           "可清": level == LEVEL_FREE and (clearable > 0
                                            if clear_suffixes is not None else count > 0),
           # F4：这一项的数是不是「扫到一半就停」得出的。True 时 UI 不许把它当完整读数。
           "扫描截断": bool(truncated), "已扫文件数": int(scanned)}
    if extra:
        out.update(extra)
    return out


def _item(key: str, name: str, path: Path | str | None, level: str, note: str,
          *, extra: dict | None = None, suffixes: set[str] | None = None,
          skip: set[str] = frozenset(),
          clear_suffixes: set[str] | None = None,
          deadline_ms: int | None = None) -> dict[str, Any]:
    """`clear_suffixes` = **只用于判定「可清」**的后缀集合（与 `大小`/`文件数` 分开）。

    为什么要拆（0.9.0-beta T15 的 P2）：`取稿缓存` 这一行的**总标题是「占用」**，
    作者要看真实占盘量，所以 `大小`/`文件数` 必须数目录下所有文件；而 `clean()` 真动手时
    **只删媒体件**（`_MEDIA_SUFFIXES`）。原来 `可清` 用的是 `count > 0`，于是清完之后
    `ocr.json` 还在 ⇒ 按钮永远不消失，再点一次回 `清掉文件数=0`（幂等、不误删，但按钮点不完）。
    现在 `可清` 改看「**清得动的东西**还有没有」，与真删口径对齐。

    **截断时为什么不会多报「可清」**：`可清` 只在真的数到 `clearable > 0` 条媒体件时才为真 ——
    截断只会让 `clearable` 变**小**，不可能凭空变出文件。所以截断的后果是「可能少报」，
    方向是对的；但调用方必须看得见 `扫描截断`，别把偏小的数字当完整读数。
    """
    p = Path(path) if path else None
    size = count = 0
    newest = 0.0
    clearable = 0
    truncated = False
    scanned = 0
    if p is not None and p.exists():
        st: dict[str, Any] = {}
        size, count, newest = _walk(p, suffixes=suffixes, skip=skip,
                                    deadline_ms=deadline_ms, stats=st)
        scanned, truncated = int(st.get("已扫条目数", 0)), bool(st.get("被截断"))
        if clear_suffixes is not None:
            # 只 stat 不读内容，第二次遍历代价可接受（一个缓存目录几百个文件）。
            st2: dict[str, Any] = {}
            _sz, clearable, _mt = _walk(p, suffixes=clear_suffixes, skip=skip,
                                        deadline_ms=deadline_ms, stats=st2)
            scanned += int(st2.get("已扫条目数", 0))
            truncated = truncated or bool(st2.get("被截断"))
    return _shape_item(key, name, str(p) if p else "", level, note,
                       size=size, count=count, newest=newest, clearable=clearable,
                       clear_suffixes=clear_suffixes, truncated=truncated,
                       scanned=scanned, extra=extra)



def _uconf():
    from .config import user_config_dir
    return user_config_dir()


def _libroot() -> Path:
    from .libroot import library_root
    return library_root()


# ── 日志项：只认 Loom 自己会写的地方（F4 的核心修法）──────────────────────
# 原来这一项是 `_walk(LOOM_HOME, suffixes={'.log'})` —— **对 LOOM_HOME 无界递归**。
# 作者把 LOOM_HOME 指到大目录时：131.5 s；指到 loom-dev 时 41.6 s，
# 前端 20 s 超时 ⇒ 面板空白。日志只可能落在下面几个固定位置，没理由为此走遍全树。
_LOG_SUFFIXES = {".log"}


def _log_roots(u: Path) -> list[tuple[Path, bool]]:
    """[(路径, 是否递归)]。只认**确认过**的落点，不猜。"""
    roots: list[tuple[Path, bool]] = [(u, False)]        # 顶层 *.log：
    # desktop.py 写 `loom-window.log`、maintenance.py 写 `loom-maintain.log`，
    # 两者都是"exe 同目录优先，退 ~/.loom"⇒ 开发态就在 LOOM_HOME 顶层。
    logs_dir = u / "logs"
    if logs_dir.is_dir():
        roots.append((logs_dir, True))                   # 部署环境常见的 logs/ 子目录
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).parent            # 打包态：可能写在 exe 同目录
        if exe_dir != u:
            roots.append((exe_dir, False))
    return roots


def _log_usage(u: Path, *, deadline_ms: int | None = None
               ) -> tuple[int, int, float, bool, int, str]:
    """(大小, 文件数, newest, 被截断, 已扫条目数, 搜过的路径)。

    顶层目录只 scandir **一层**（不算子目录里任何东西），`logs/` 才递归 —— 且带预算。
    """
    total = count = 0
    newest = 0.0
    truncated = False
    scanned = 0
    searched: list[str] = []
    deadline = _deadline_of(deadline_ms)
    for root, deep in _log_roots(u):
        if not root.is_dir():
            continue
        searched.append(str(root))
        if deep:
            st: dict[str, Any] = {}
            _t, _c, _mt = _walk(root, suffixes=_LOG_SUFFIXES,
                                deadline_ms=deadline_ms, stats=st)
            total += _t
            count += _c
            newest = max(newest, _mt)
            scanned += int(st.get("已扫条目数", 0))
            truncated = truncated or bool(st.get("被截断"))
            continue
        try:
            entries = list(os.scandir(root))
        except OSError:
            continue
        for e in entries:
            scanned += 1
            if deadline is not None and (scanned & 255) == 0 \
                    and time.monotonic() > deadline:
                truncated = True
                break
            try:
                if not e.is_file(follow_symlinks=False):
                    continue
                if Path(e.name).suffix.lower() not in _LOG_SUFFIXES:
                    continue
                stt = e.stat(follow_symlinks=False)
            except OSError:
                continue
            total += int(stt.st_size)
            count += 1
            newest = max(newest, float(stt.st_mtime))
        if truncated:
            break
    return total, count, newest, truncated, scanned, (" ｜ ".join(searched) or str(u))


def categories(*, total_budget_ms: int | None = None) -> list[dict[str, Any]]:
    """全部占用项（顺序即界面顺序）。**纯读**，任何异常都收敛成"这一项没读到"。

    整页有一道总预算（默认 `_TOTAL_BUDGET_MS`）：20 项各 1.5 s 也能拖到 30 s，超过前端
    20 s 的等待线。总预算用尽之后，后面的项按「1 ms」扫 ⇒ 立刻截断并打 `扫描截断`，
    而不是让调用方干等。
    """
    from .study import video

    end = time.monotonic() + (max(1, int(total_budget_ms)) if total_budget_ms is not None
                              else _TOTAL_BUDGET_MS) / 1000.0

    def _budget() -> int:
        remain = int((end - time.monotonic()) * 1000)
        return max(1, min(_DEFAULT_DEADLINE_MS, remain)) if remain > 0 else 1

    def _mk(*args, **kw) -> dict[str, Any]:
        kw.setdefault("deadline_ms", _budget())
        return _item(*args, **kw)

    u = _uconf()
    lib = _libroot()
    vendor = u / "vendor"
    cache = video.cache_dir()
    items: list[dict[str, Any]] = []

    items.append(_mk("取稿缓存", "取稿缓存（视频/音频/帧图）", cache, LEVEL_FREE,
                     "取稿时下载的视频、音轨与采样帧图。初稿写完它们的正文已存下来，"
                     "这里的媒体件可以直接清；转写/OCR 的 json 会留着。",
                     # 大小/文件数照旧数全部（这一行是「占用」，作者要看真实占盘）；
                     # 「可清」只认 media 后缀——与 clean() 真删的口径对齐（T15 P2）。
                     clear_suffixes=set(_MEDIA_SUFFIXES)))
    # 2026-11-17 作者看图指出：这四样是**程序自己的依赖**，不该让作者在界面上删。
    # 级别改成「不许动」——这里只报占用，不给清理按钮（要省空间请卸载重装）。
    # 顺便把"为什么这一行显示 0"说清楚：安装包把模型装在程序目录里，那份算在
    # 「安装目录」那一行；这里数的是**数据目录**，没有就是 0，不是数据错了。
    pkg_vendor = Path(__file__).resolve().parent / "vendor"

    def _model_note(name: str) -> str:
        alt = pkg_vendor / name
        if alt.is_dir() and any(alt.iterdir()):
            return "（模型装在程序目录里，那份算在「安装目录」那行；这里数的是你的数据目录，没放过就是 0。）"
        return ""

    items.append(_mk("转写模型", "转写模型（whisper）", vendor / "whisper", LEVEL_KEEP,
                     "本地转写用的语音模型。程序依赖，不在这里删；删了要重新下载才能再转写。"
                     + _model_note("whisper")))
    items.append(_mk("向量模型", "向量模型（语义检索）", vendor / "embed", LEVEL_KEEP,
                     "语义检索用的向量模型。程序依赖，不在这里删；删了书房会退回纯字面检索。"
                     + _model_note("embed")))
    items.append(_mk("ffmpeg", "转写中间件（ffmpeg）", vendor / "ffmpeg", LEVEL_KEEP,
                     "抽音频/抽帧用的 ffmpeg。程序依赖，不在这里删；删了取稿的画面那一趟跑不了。"
                     + _model_note("ffmpeg")))
    items.append(_mk("取稿工具", "取稿工具（bv.py 等）", vendor / "bili-vision-tools",
                     LEVEL_KEEP, "取字幕/转写的外部工具。程序依赖，不在这里删；删了要重新解包。"))

    # 教材各版本：当前版 + 历史版并排显示，一眼看出"历史版本占了多少"
    items.append(_mk("教材", "教材（当前版）", lib / "教材", LEVEL_KEEP,
                     "教材正文。这是你的稿子，不在这里动。"))
    for d in sorted(lib.glob("教材*")):
        if d.is_dir() and d.name != "教材":
            items.append(_mk(f"教材:{d.name}", f"教材历史版本（{d.name}）", d, LEVEL_CONFIRM,
                             "历史版本的教材。要不要清、还是改成归档，还没定；"
                             "在你定下来之前这里只会显示占用，不会删。"))
    items.append(_mk("语料库", "语料库", lib / "语料库", LEVEL_KEEP,
                     "文风档案与蒸馏产物（原始语料）。这是不可再生的资料。"))
    items.append(_mk("个人图书馆", "个人图书馆（素材）", lib / "素材", LEVEL_KEEP,
                     "你的笔记与素材。这是你的稿子，不在这里动。"))
    items.append(_mk("知识库", "知识库其他内容", lib, LEVEL_KEEP,
                     "知识库整体（含上面几项）。总数只用来对照，不提供清理。"))

    items.append(_mk("安装目录", "安装目录（程序本体）", Path(sys.executable).parent,
                     LEVEL_KEEP,
                     "Loom 程序与依赖。要省空间请走卸载/重装，不在这里删。"
                     + ("" if getattr(sys, "frozen", False) else
                        "（开发态：统计的是运行它的 Python，不是打包后的安装目录）")))

    # 日志项：**不走 _item**（它有多个落点、有浅扫/深扫之分），但仍用同一个 `_shape_item`。
    lsize, lcount, lnewest, ltrunc, lscanned, lpaths = _log_usage(u, deadline_ms=_budget())
    items.append(_shape_item(
        "日志", "日志（.log）", lpaths, LEVEL_CONFIRM,
        "运行日志（只扫 Loom 自己写日志的几个固定位置，不递归整个数据目录）。"
        "删了不影响使用，但排查问题时就没了。",
        size=lsize, count=lcount, newest=lnewest, truncated=ltrunc, scanned=lscanned))
    return items


def summary() -> dict[str, Any]:
    """面板要的全部数据。`总占用` = 各项之和（安装目录与知识库有重叠，所以另给一份去重读数）。

    **有项被截断时必须说出来**（F4）：截断之后的 `总占用`/`文件数` 是**下限**，不是完整读数。
    以前这两句话都只活在注释里，结果就是"面板给了一个偏小的数，没人知道它偏小"。
    """
    t0 = time.time()
    items = categories()
    total = sum(i["大小"] for i in items)
    count = sum(i["文件数"] for i in items)
    cut = [i["key"] for i in items if i.get("扫描截断")]
    detail = [{"key": i["key"], "已扫文件数": i["已扫文件数"],
               "大小": i["大小"], "文件数": i["文件数"]}
              for i in items if i.get("扫描截断")]
    return {"ok": True, "总占用": total, "文件数": count,
            "扫描毫秒": int((time.time() - t0) * 1000), "项": items,
            # 前端 `space.js` 认的就是 `截断项`（键名由那边留待这里确认，2026-12-11）。
            # 它是**字符串数组**：被截断那些项的 key。另给 `截断明细` 供想要数字/名字的调用方。
            "截断项": cut, "截断项数": len(cut), "截断明细": detail,
            "截断说明": (f"{'、'.join(cut)} 的扫描超时被截断：这几项的数字是**下限**，"
                        "不是完整读数。" if cut else "")}



def _find(key: str) -> dict[str, Any] | None:
    return next((i for i in categories() if i["key"] == key), None)


def _delete_media(root: Path) -> tuple[int, int, list[dict]]:
    """删 root 下的媒体件。三条闸：只在 root 里、只删媒体后缀、每个都核过不越界。"""
    freed = 0
    n = 0
    skipped: list[dict] = []
    base = root.resolve()
    stack = [base]
    while stack:
        cur = stack.pop()
        try:
            it = os.scandir(cur)
        except OSError as e:
            skipped.append({"路径": str(cur), "原因": f"读不了：{e}"})
            continue
        with it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(Path(e.path))
                        continue
                    if not e.is_file(follow_symlinks=False):
                        continue
                    p = Path(e.path)
                    try:
                        p.resolve().relative_to(base)
                    except ValueError:
                        skipped.append({"路径": str(p), "原因": "越出了取稿缓存目录"})
                        continue
                    if p.suffix.lower() not in _MEDIA_SUFFIXES:
                        continue
                    size = e.stat(follow_symlinks=False).st_size
                    p.unlink()
                    freed += int(size)
                    n += 1
                except OSError as e:
                    skipped.append({"路径": e.filename or "", "原因": str(e)})
    return freed, n, skipped


def clean(key: str, *, confirm: bool = False) -> dict[str, Any]:
    """清一项。**只对 `可直接清` 真动手**，其余一律给理由拒绝。

    返回 `{ok, 清掉字节, 清掉文件数, 剩字节, 跳过[]}` 或 `{ok:False, code, message}`。
    这个函数不会自己删任何不是"媒体件"的东西——作者点的也是"清缓存"，不是"清稿子"。
    """
    item = _find(key)
    if item is None:
        return {"ok": False, "code": "unknown_item", "message": f"没有这一项：{key}"}
    level = item["级别"]
    if level == LEVEL_KEEP:
        return {"ok": False, "code": "forbidden",
                "message": f"「{item['名称']}」是正文/资料，不属于可清项（{item['路径']}）。"}
    if level == LEVEL_CONFIRM:
        # 未定项（历史教材版本怎么处理）不擅自实现删除：给作者看清楚，别假装清得掉。
        if not confirm:
            return {"ok": False, "code": "needs_confirm",
                    "message": f"「{item['名称']}」要先确认：{item['说明']}"}
        return {"ok": False, "code": "needs_confirm",
                "message": f"「{item['名称']}」的清理方式还没定（删还是归档），"
                           f"所以这里不代你动手。位置：{item['路径']}"}
    if not item["路径"]:
        return {"ok": False, "code": "unknown_item", "message": "这一项没有路径。"}
    root = Path(item["路径"])
    if not root.is_dir():
        return {"ok": False, "code": "unknown_item", "message": f"目录不存在：{root}"}
    freed, n, skipped = _delete_media(root)
    # `deadline_ms=0` = 不限时：删完复算的「剩字节」要保持老行为（这里读的是刚清过的缓存
    # 目录，通常只剩几个 json；带上预算会让它变成"可能被截断的数字"，反而改坏了 clean()）。
    after = _walk(root, deadline_ms=0)[0] if root.exists() else 0
    return {"ok": True, "清掉字节": freed, "清掉文件数": n, "剩字节": after, "跳过": skipped}
