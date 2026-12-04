# -*- coding: utf-8 -*-
"""占用页端点（0.9.0-beta J 项）。

两个端点，一个只读、一个写：

- `GET /api/space`    —— 按类别列占用（纯本地遍历，不联网、不调模型）；
- `POST /api/space/clean` —— **只清 `可直接清`** 的那一类（取稿缓存里的媒体件）。
  `要确认` 与 `不许动` 一律给理由拒绝：历史教材版本怎么处理还没定，
  "不许动"那些是作者的稿子——这两档都**不代作者动手**。
"""
from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .. import space

router = APIRouter(prefix="/api/space", tags=["space"])


class CleanBody(BaseModel):
    key: str = ""
    confirm: bool = False


@router.get("")
def space_overview() -> dict:
    """占用总览。扫描要遍历缓存与安装目录，一次 1–3 秒量级（前端请显示加载态）。"""
    return space.summary()


@router.post("/clean")
def space_clean(b: CleanBody):
    out = space.clean(b.key, confirm=b.confirm)
    if out.get("ok"):
        return out
    code = str(out.get("code") or "")
    status = {"unknown_item": 404, "forbidden": 403, "needs_confirm": 409}.get(code, 400)
    return JSONResponse(status_code=status, content=out)
