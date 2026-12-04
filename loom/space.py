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


def _walk(path: Path, *, suffixes: set[str] | None = None,
          skip: set[str] = frozenset()) -> tuple[int, int, float]:
    """(总字节, 文件数, 最近 mtime)。

    读不到就跳过——统计面板不许因为一个坏目录白屏。
    `suffixes` 给了就只数这些后缀（**日志那项必须这么做**：`~/.loom` 底下还压着
    `vendor/` 的 1.3 GB，整目录算一遍会把缓存重复计进"日志"里）。
    """
    total = 0
    count = 0
    newest = 0.0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            it = os.scandir(cur)
        except OSError:
            continue
        with it:
            for e in it:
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
    return total, count, newest


def _item(key: str, name: str, path: Path | str | None, level: str, note: str,
          *, extra: dict | None = None, suffixes: set[str] | None = None,
          skip: set[str] = frozenset(),
          clear_suffixes: set[str] | None = None) -> dict[str, Any]:
    """`clear_suffixes` = **只用于判定「可清」**的后缀集合（与 `大小`/`文件数` 分开）。

    为什么要拆（0.9.0-beta T15 的 P2）：`取稿缓存` 这一行的**总标题是「占用」**，
    作者要看真实占盘量，所以 `大小`/`文件数` 必须数目录下所有文件；而 `clean()` 真动手时
    **只删媒体件**（`_MEDIA_SUFFIXES`）。原来 `可清` 用的是 `count > 0`，于是清完之后
    `ocr.json` 还在 ⇒ 按钮永远不消失，再点一次回 `清掉文件数=0`（幂等、不误删，但按钮点不完）。
    现在 `可清` 改看「**清得动的东西**还有没有」，与真删口径对齐。
    """
    p = Path(path) if path else None
    size = count = 0
    newest = 0.0
    clearable = 0
    if p is not None and p.exists():
        size, count, newest = _walk(p, suffixes=suffixes, skip=skip)
        if clear_suffixes is not None:
            # 只 stat 不读内容，第二次遍历代价可接受（一个缓存目录几百个文件）。
            _sz, clearable, _mt = _walk(p, suffixes=clear_suffixes, skip=skip)
    out = {"key": key, "名称": name,
           "路径": str(p) if p else "",
           "大小": size, "文件数": count,
           "最后使用": (time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(newest))
                        if newest else ""),
           "级别": level, "说明": note,
           "可清": level == LEVEL_FREE and (clearable > 0
                                            if clear_suffixes is not None else count > 0)}
    if extra:
        out.update(extra)
    return out


def _uconf():
    from .config import user_config_dir
    return user_config_dir()


def _libroot() -> Path:
    from .libroot import library_root
    return library_root()


def categories() -> list[dict[str, Any]]:
    """全部占用项（顺序即界面顺序）。**纯读**，任何异常都收敛成"这一项没读到"。"""
    from .study import video

    u = _uconf()
    lib = _libroot()
    vendor = u / "vendor"
    cache = video.cache_dir()
    items: list[dict[str, Any]] = []

    items.append(_item("取稿缓存", "取稿缓存（视频/音频/帧图）", cache, LEVEL_FREE,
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

    items.append(_item("转写模型", "转写模型（whisper）", vendor / "whisper", LEVEL_KEEP,
                       "本地转写用的语音模型。程序依赖，不在这里删；删了要重新下载才能再转写。"
                       + _model_note("whisper")))
    items.append(_item("向量模型", "向量模型（语义检索）", vendor / "embed", LEVEL_KEEP,
                       "语义检索用的向量模型。程序依赖，不在这里删；删了书房会退回纯字面检索。"
                       + _model_note("embed")))
    items.append(_item("ffmpeg", "转写中间件（ffmpeg）", vendor / "ffmpeg", LEVEL_KEEP,
                       "抽音频/抽帧用的 ffmpeg。程序依赖，不在这里删；删了取稿的画面那一趟跑不了。"
                       + _model_note("ffmpeg")))
    items.append(_item("取稿工具", "取稿工具（bv.py 等）", vendor / "bili-vision-tools",
                       LEVEL_KEEP, "取字幕/转写的外部工具。程序依赖，不在这里删；删了要重新解包。"))

    # 教材各版本：当前版 + 历史版并排显示，一眼看出"历史版本占了多少"
    items.append(_item("教材", "教材（当前版）", lib / "教材", LEVEL_KEEP,
                       "教材正文。这是你的稿子，不在这里动。"))
    for d in sorted(lib.glob("教材*")):
        if d.is_dir() and d.name != "教材":
            items.append(_item(f"教材:{d.name}", f"教材历史版本（{d.name}）", d, LEVEL_CONFIRM,
                               "历史版本的教材。要不要清、还是改成归档，还没定；"
                               "在你定下来之前这里只会显示占用，不会删。"))
    items.append(_item("语料库", "语料库", lib / "语料库", LEVEL_KEEP,
                       "文风档案与蒸馏产物（原始语料）。这是不可再生的资料。"))
    items.append(_item("个人图书馆", "个人图书馆（素材）", lib / "素材", LEVEL_KEEP,
                       "你的笔记与素材。这是你的稿子，不在这里动。"))
    items.append(_item("知识库", "知识库其他内容", lib, LEVEL_KEEP,
                       "知识库整体（含上面几项）。总数只用来对照，不提供清理。"))

    items.append(_item("安装目录", "安装目录（程序本体）", Path(sys.executable).parent,
                       LEVEL_KEEP,
                       "Loom 程序与依赖。要省空间请走卸载/重装，不在这里删。"
                       + ("" if getattr(sys, "frozen", False) else
                          "（开发态：统计的是运行它的 Python，不是打包后的安装目录）")))
    items.append(_item("日志", "日志（.log）", u, LEVEL_CONFIRM,
                       "运行日志。删了不影响使用，但排查问题时就没了。",
                       suffixes={".log"}, skip={"vendor"}))
    return items


def summary() -> dict[str, Any]:
    """面板要的全部数据。`总占用` = 各项之和（安装目录与知识库有重叠，所以另给一份去重读数）。"""
    t0 = time.time()
    items = categories()
    total = sum(i["大小"] for i in items)
    count = sum(i["文件数"] for i in items)
    return {"ok": True, "总占用": total, "文件数": count,
            "扫描毫秒": int((time.time() - t0) * 1000), "项": items}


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
    after = _walk(root)[0] if root.exists() else 0
    return {"ok": True, "清掉字节": freed, "清掉文件数": n, "剩字节": after, "跳过": skipped}
