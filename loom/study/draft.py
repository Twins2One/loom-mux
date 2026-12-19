# -*- coding: utf-8 -*-
"""书房 · 初稿层（0.9.0-beta G-2 / 裁定 ⑥）：知识顾问的视频初稿。

**这一层为什么必须和教材/素材分开**（裁定 ⑥ 的原话是"不进、只有知识顾问可以检索"）：
初稿是模型自己整理的**草稿**，它跟作者签过字的教材、跟原始素材不是一回事。
混进全局索引的后果是：写作时检索会把"模型上个月的草稿"当依据交上去，
而那份草稿可能当场就被作者否掉了。所以：

1. **落点**：`知识库/知识顾问初稿/<BV号> <标题>.md`——一个独立目录，
   `study.library._PRIVATE_DIRS` 会把它挡在侧边栏与全局索引之外；
2. **标签**：front-matter 第一行就是 `标签: 初稿`。这是给**人和后续代码**同时看的：
   教材/素材层的检索、导出、二次蒸馏都靠它把初稿挡在外面；
3. **索引**：初稿自己一套 `index-初稿.npz`（见 `semantic.py` 的 `name` 参数），绝不并进全局；
4. **检索**：只有知识顾问能搜到（`搜书房` 的角色门）。

**清理状态机**：`已取稿 → 初稿落盘中 → 初稿完成 → 可清`。
只有 `状态: 完成` 的才清大文件（mp4/m4a/帧图），transcript/asr/ocr/units 全留着；
失败/半途的**保留大文件**并标"待处理"，给作者一个"重清"入口——不能为了省磁盘把半成品删了。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from .library import library_root

DRAFT_DIRNAME = "知识顾问初稿"
ROLE = "知识顾问"
TAG = "初稿"

STATUS_DOING = "草稿中"
STATUS_DONE = "完成"

# 清理时要删的"大件"（**只删这些后缀**；json/md/units 一律不动）
_MEDIA_SUFFIXES = (".mp4", ".flv", ".mkv", ".webm", ".mov", ".m4a", ".mp3",
                   ".aac", ".wav", ".opus", ".flac", ".jpg", ".jpeg", ".png", ".webp")

# 四段正文（顺序固定：来源 → 全文 → 画面 → 要点）
SECTIONS = ("来源", "字幕或 ASR 全文", "抽帧 OCR", "要点")

_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def draft_root() -> Path:
    return library_root() / DRAFT_DIRNAME


def safe_title(value: str, *, limit: int = 60) -> str:
    s = _BAD.sub("_", str(value or "")).strip().strip(".")
    s = re.sub(r"\s+", " ", s)
    return (s or "未命名")[:limit]


def draft_path(bv: str = "", title: str = "") -> Path:
    """`<BV号> <标题>.md`。BV 号当文件名前缀：一条视频只有一份初稿，好找也好去重。"""
    code = str(bv or "").strip()
    stem = safe_title(title)
    name = f"{code} {stem}.md" if code else f"{stem}.md"
    return draft_root() / name


def _stamp(ts: str = "") -> str:
    if ts:
        return ts
    return time.strftime("%Y-%m-%dT%H:%M")


def render(*, bv: str = "", title: str = "", source: str = "", transcript: str = "",
           ocr: str = "", points: str = "", status: str = STATUS_DONE,
           ts: str = "", extra_meta: tuple[str, ...] = ()) -> str:
    """把各部分拼成初稿 md 全文。**纯字符串**，不碰盘（好测、也好单独预览）。

    `extra_meta`：front-matter 里追加的几行（`meta_of` 会照单全收，人和代码都能读）。
    修初稿用它把"这份是修复稿、原件是谁"写在文件头上——这是**只增不改**，
    不会去动任何已存在的文件。
    """
    head = [
        "---",
        f"标签: {TAG}",
        f"角色: {ROLE}",
        f"来源: {source or ('https://www.bilibili.com/video/' + bv if bv else '')}",
        f"生成: {_stamp(ts)}",
        f"状态: {status}",
        *extra_meta,
        "---",
        "",
    ]
    body = [f"## {SECTIONS[0]}", source or (bv or "（未记录）"), ""]
    body += [f"## {SECTIONS[1]}", (transcript or "").strip() or "（暂无转写）", ""]
    body += [f"## {SECTIONS[2]}", (ocr or "").strip() or "（暂无画面 OCR）", ""]
    body += [f"## {SECTIONS[3]}", (points or "").strip() or "（尚未提炼要点）", ""]
    if title and f"# {title}" not in "\n".join(head):
        # 标题只作人读的一行，不进 front-matter：front-matter 的键是给代码用的，别混
        body = [f"# {title}", ""] + body
    return "\n".join(head + body)


def _existing_by_bv(bv: str) -> list[Path]:
    """初稿目录里文件名以 `<BV> ` 开头的那些 md（0/1/多份）。

    2026-11-23（T19）：`draft_path()` 把标题拼进文件名，而 `save_draft()` 原来**不按 BV 去重**
    ⇒ 同一支视频换个标题就落成两份，与 docstring「一条视频只有一份初稿」不符（实测落出过
    61821 B + 1438 B 两份，`is_draft()` 都是 True）。作者选了 A：**保留带标题的命名，
    但落盘前按 BV 前缀找已有的那份、覆盖它**。
    """
    code = str(bv or "").strip()
    if not code:
        return []
    root = draft_root()
    if not root.is_dir():
        return []
    prefix = f"{code} "
    out: list[Path] = []
    try:
        for p in root.glob("*.md"):
            if p.is_file() and p.name.startswith(prefix):
                out.append(p)
    except OSError:
        return []
    return out


def save_draft(*, bv: str = "", title: str = "", source: str = "", transcript: str = "",
               ocr: str = "", points: str = "", status: str = STATUS_DONE,
               ts: str = "", path: Path | None = None) -> Path:
    """写初稿（**新建或整份重写**，同一个 BV 永远只有一份）。

    先写 `状态: 草稿中` 再改成 `完成`，由调用方分两次调（`mark_status`）——
    这样进程中途死掉时盘上留的是"草稿中"，清理状态机就不会把大文件删掉。

    **同一个 BV 只有一份**（T19，作者 2026-11-23 选 A）：
    - 给了显式 `path` ⇒ 照调用方的意思写那儿，**不做 BV 复用**（那是明确指定的落点）；
    - `bv` 为空 ⇒ 没有"同一视频"可言，按标题各算各的，**不做 BV 复用**；
    - `bv` 非空 ⇒ 先扫 `<BV> ` 开头的已有初稿：命中就**覆盖那份**（文件名沿用旧的、
      新标题进正文/front-matter）；多份（历史遗留）⇒ 覆盖 mtime 最新的那份，
      **其余一个都不删**（删文件是高危动作），只在 stderr 留一句可见说明。
    """
    target = Path(path) if path is not None else draft_path(bv, title)
    if path is None and str(bv or "").strip():
        hits = _existing_by_bv(bv)
        if len(hits) == 1:
            target = hits[0]                  # 复用：文件名保持旧的，正文用新的
        elif len(hits) > 1:
            # 历史遗留的多份：只挑最新那份覆盖，别的原样留着（绝不删）。
            try:
                newest = max(hits, key=lambda p: p.stat().st_mtime)
            except OSError:
                newest = hits[0]
            target = newest
            try:
                print(f"[初稿] {bv} 在盘上有 {len(hits)} 份（旧版留下的）；"
                      f"这次只覆盖最新那份 {newest.name}，其余没有动。",
                      file=__import__("sys").stderr, flush=True)
            except Exception:      # noqa: BLE001 - 提示失败不该挡住落盘
                pass
    target.parent.mkdir(parents=True, exist_ok=True)
    text = render(bv=bv, title=title, source=source, transcript=transcript,
                  ocr=ocr, points=points, status=status, ts=ts)
    target.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    return target


def meta_of(path: str | Path) -> dict[str, str]:
    """读 front-matter（`---` 夹起来那一段）。不是初稿/没有 front-matter 就给空 dict。"""
    p = Path(path)
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    if not lines or lines[0].strip() != "---":
        return {}
    out: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
        elif line.strip():
            pass
    return out


def mark_status(path: str | Path, status: str, *, ts: str = "") -> Path:
    """改 `状态`（只改那一行，正文一个字不动）。"""
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    lines = text.splitlines()
    hit = False
    for i, line in enumerate(lines):
        if i and line.startswith("状态:"):
            lines[i] = f"状态: {status}"
            hit = True
            break
    if not hit:
        raise ValueError(f"这份文件没有「状态」行，不像初稿：{p.name}")
    if ts:
        for i, line in enumerate(lines):
            if line.startswith("生成:"):
                lines[i] = f"生成: {ts}"
                break
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def is_draft(path: str | Path) -> bool:
    """靠 `标签: 初稿` 认，而不是靠目录名（文件被挪走也还认得自己是初稿）。"""
    return meta_of(path).get("标签") == TAG


def list_drafts() -> list[dict[str, Any]]:
    """所有初稿（新→旧），带 meta 与路径。占用页与"待处理"角标都读这个。"""
    d = draft_root()
    if not d.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(d.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True):
        meta = meta_of(p)
        out.append({"path": str(p), "name": p.stem, "meta": meta,
                    "状态": meta.get("状态") or "", "待处理": meta.get("状态") != STATUS_DONE})
    return out


def _work_dir(bv: str, page: int = 1, *, cache_root: Path | None = None) -> Path | None:
    """bv.py 的缓存工作目录：`<cache>/v<N>/<bvid>/p<page>/`（版本目录不写死，按 `v*` 找）。"""
    if not str(bv or "").strip():
        return None
    base = Path(cache_root) if cache_root is not None else _default_cache()
    if not base.is_dir():
        return None
    hits = sorted(base.glob(f"v*/{bv}/p{int(page)}"))
    return hits[-1] if hits else None


def _default_cache() -> Path:
    try:
        from .video import cache_dir
        return cache_dir()
    except Exception:      # noqa: BLE001 - 没装取稿工具就当作没有缓存
        return Path.home() / ".loom" / "vendor" / "bili-vision-cache"


def work_dir(bv: str, page: int = 1, *, cache_root: Path | None = None) -> Path | None:
    """缓存工作目录（公开口，修初稿用）。口径与 `_work_dir` 完全一致。"""
    return _work_dir(bv, page, cache_root=cache_root)


def bad_chars(text: str) -> int:
    """正文里 U+FFFD（被硬解坏掉的字符）的个数。这是"这份稿子被乱码毁了"的判据。"""
    return str(text or "").count("\ufffd")


def section_of(path: str | Path, name: str) -> str:
    """取初稿里某一节（`## 要点` 这种）的正文。读不到返回空串，不抛。"""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    out: list[str] = []
    hit = False
    for line in text.splitlines():
        if line.strip().startswith("## "):
            if hit:
                break
            hit = line.strip()[3:].strip() == name
            continue
        if hit and line.strip():
            out.append(line)
    return "\n".join(out)


def cached_clean_parts(bv: str, *, cache_root: Path | None = None, page: int = 1) -> dict:
    """从缓存工作目录读回**干净**的转写与画面文字（只读已有文件，不联网、不调模型）。

    为什么缓存里是干净的：`bv.py` 自己写缓存文件用的是 `encoding='utf-8'`，坏的是
    Loom 把它的 **stdout 按 UTF-8 硬解**（中文 Windows 上子进程写的是 cp936）那一步——
    所以稿子脏了，缓存里的原件没脏。这是"能重出、不能重编"的依据。
    """
    work = work_dir(bv, page, cache_root=cache_root)
    if work is None:
        return {"ok": False, "reason": "缓存里没有这条视频的工作目录（这条没取过稿，或缓存已被清）。"}
    # 0.9.0-beta T7：**必须递归**。`work_dir()` 返回 `<cache>/v*/<bv>/p<page>/`，
    # 而 bv.py 真机落盘是再往下一层 `<cid>/`（实测 17 个 BV 全是 `p1/<cid>/` 这个形状，
    # 没有一个平铺）。用非递归 glob 时真机取到 0 个转写、0 个 ocr —— 工具回一句
    # "缓存里没有可读的干净转写"就收工，作者那条乱码稿永远修不了。
    # 兼容：真机全在下一层，但历史上可能有过平铺（老夹具/旧版本），rglob 把两层都收。
    transcript = ""
    src = ""
    for p in sorted(work.rglob("transcript_*.txt"),
                    key=lambda x: x.stat().st_size, reverse=True):
        try:
            t = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if t.strip():
            transcript, src = t, p.name
            break
    ocr: list[str] = []
    timed = False
    ocrp = next(iter(work.rglob("ocr.json")), None) if work.is_dir() else None
    if ocrp is not None and ocrp.is_file():
        try:
            d = json.loads(ocrp.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            d = None
        # bv.py 现在存的是 {帧图哈希: 文字}（没有时间标注）；老夹具/别处存 [{t,text}]。
        # 两种都认，但只有第二种能给出时间标注——第一种如实说"时间标注丢了"。
        if isinstance(d, dict):
            ocr = [str(v).strip() for v in d.values() if str(v).strip()]
        elif isinstance(d, list):
            timed = True
            ocr = [f"[{x.get('t')}s] {str(x.get('text')).strip()}" for x in d
                   if isinstance(x, dict) and str(x.get("text") or "").strip()]
    return {"ok": True, "工作目录": str(work), "转写": transcript,
            "转写来源": src, "画面文字": ocr, "画面有时间标注": timed}


def clean_media(path: str | Path, *, page: int = 1, cache_root: Path | None = None,
                dry_run: bool = False) -> dict[str, Any]:
    """清大文件（**只清 `状态: 完成` 的**）。

    极其保守，理由：这是在删文件。三条闸——
    1. 只认 `标签: 初稿` 且 `状态: 完成`；草稿中/待处理一律不动（半成品的大文件还有用）；
    2. 只在 `<缓存>/v*/<bvid>/p<page>/` 里面删，且**只删** `_MEDIA_SUFFIXES` 里列的后缀；
    3. 每删一个都核对它确实在这个工作目录里（`resolve() + relative_to`），越界即停。
    """
    p = Path(path)
    meta = meta_of(p)
    if meta.get("标签") != TAG:
        return {"ok": False, "reason": "不是初稿。", "删了": [], "保留": []}
    if meta.get("状态") != STATUS_DONE:
        return {"ok": False, "reason": f"这份初稿还没完成（状态：{meta.get('状态') or '未知'}），大文件先留着。",
                "删了": [], "保留": []}
    bv = str(p.stem).split(" ")[0].strip()
    work = _work_dir(bv, page, cache_root=cache_root)
    if work is None:
        return {"ok": True, "reason": "缓存里没有这条视频的工作目录，没什么可清。",
                "删了": [], "保留": []}
    root = work.resolve()
    removed: list[str] = []
    kept: list[str] = []
    for f in sorted(root.rglob("*")):
        if not f.is_file():
            continue
        rel = f.resolve()
        try:
            rel.relative_to(root)
        except ValueError:
            continue
        if f.suffix.lower() in _MEDIA_SUFFIXES:
            if not dry_run:
                try:
                    f.unlink()
                except OSError as e:      # noqa: BLE001 - 删不掉就留着，别中断整轮清理
                    kept.append(f"{f.name}（删不掉：{e}）")
                    continue
            removed.append(str(f))
        else:
            kept.append(str(f))
    return {"ok": True, "reason": "", "删了": removed, "保留": kept,
            "工作目录": str(root), "dry_run": bool(dry_run)}
