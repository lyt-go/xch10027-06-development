"""停站交接接续办理路由：值班长凭交接回执核对原站资料、处理补传请求。"""
from __future__ import annotations

from fastapi import APIRouter, Query

from app.services.station_handover import StationHandoverService

router = APIRouter(prefix="/api/handover", tags=["停站交接"])

_service = StationHandoverService()


@router.get("/continuation")
def continuation(
    receipt_no: str = Query(..., alias="receipt", description="停站交接回执编号"),
) -> dict:
    """接续办理工作台：返回回执清单内水质的续办状态，以及未交接草稿的处置结果。"""
    return _service.continuation_view(receipt_no.strip())
