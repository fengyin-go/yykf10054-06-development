"""预测证据复查文件接口：导出、打开/复验、签收与移交追溯。

路由统一挂在 /api/evidence 下，注册顺序先于通用资源路由，避免
``/api/{module}`` 动态段抢占固定路径。
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from app.schemas import ActionResult, EvidenceOpenPayload, SignOffPayload
from app.services.evidence import evidence_service

router = APIRouter(prefix="/api/evidence", tags=["预测证据"])


def _result(outcome: tuple[dict[str, Any] | None, str]) -> ActionResult:
    entry, message = outcome
    return ActionResult(ok=entry is not None, message=message, entry=entry)


def _open_result(
    outcome: tuple[dict[str, Any] | None, str],
) -> ActionResult:
    """打开/复验的回执：即使材料校验失败也返回明细，ok 取校验结论。"""
    entry, message = outcome
    if entry is None:
        return ActionResult(ok=False, message=message, entry=None)
    verification = entry.get("verification") or {}
    return ActionResult(
        ok=bool(verification.get("ok", True)),
        message=message,
        entry=entry,
    )


@router.post("/audit/{audit_id}/export", response_model=ActionResult)
def export_evidence(audit_id: int) -> ActionResult:
    """从已确认诊断审计导出复查文件，并在审计上登记移交记录。"""
    return _result(evidence_service.export_evidence(audit_id))


@router.post("/audit/{audit_id}/export/download")
def export_evidence_download(audit_id: int) -> StreamingResponse:
    """同上，直接返回 .review.json 附件，便于工程师保存移交。"""
    pack, message = evidence_service.export_evidence(audit_id)
    if pack is None:
        # 保持与统一动作接口一致的失败回执风格
        payload = json.dumps(
            {"ok": False, "message": message, "entry": None},
            ensure_ascii=False,
        )
        return StreamingResponse(
            iter([payload]),
            media_type="application/json; charset=utf-8",
            status_code=400,
        )
    body = json.dumps(pack, ensure_ascii=False, indent=2)
    filename = f"evidence-{pack['handover_id']}.review.json"
    return StreamingResponse(
        iter([body]),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/open", response_model=ActionResult)
def open_pack(payload: EvidenceOpenPayload) -> ActionResult:
    """打开复查文件：结构/完整性/一致性校验 + 一次只读复验。"""
    return _open_result(evidence_service.open_pack(payload.pack))


@router.post("/replay", response_model=ActionResult)
def replay(payload: EvidenceOpenPayload) -> ActionResult:
    """用文件实际包含的证据复验，不产生任何已确认预测。"""
    return _result(evidence_service.replay(payload.pack))


@router.post("/signoff", response_model=ActionResult)
def sign_off(payload: SignOffPayload) -> ActionResult:
    """签收已核对的处置；迟到纠错默认阻断，强制签收也只对应冻结版处置。"""
    return _result(
        evidence_service.sign_off(
            payload.pack, reviewer=payload.reviewer, force=payload.force
        )
    )


@router.get("/handover/{handover_id}", response_model=ActionResult)
def find_handover(handover_id: str) -> ActionResult:
    """查回移交编号关联的诊断审计记录。"""
    return _result(evidence_service.find_handover(handover_id))
