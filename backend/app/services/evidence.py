"""复查文件应用服务：导出、复验、签收与移交追溯的仓储编排。

复验路径保证零写入；签收只在人工研判模块留一条核对回执，绝不新增或
确认诊断预测，因此当前故障数不受影响。
"""
from __future__ import annotations

from typing import Any

from app.evidence import (
    EvidenceError,
    build_pack,
    evaluate_freshness,
    parse_pack,
    verify_pack,
)
from app.model import MODEL_VERSION
from app.store import store


class EvidenceService:
    MODULE = "evidence"

    # -- 导出 -------------------------------------------------------------
    def export_evidence(self, audit_id: int) -> tuple[dict[str, Any] | None, str]:
        """从一条已确认诊断审计导出预测证据复查文件。"""
        with store.edit("audit"):
            audit = store.find("audit", audit_id)
            if audit is None:
                return None, f"审计 {audit_id} 不存在或已归档"
            if audit.get("status") != "已确认":
                return None, "只有已确认的诊断审计才能导出预测证据"

            prediction = self._find_prediction(audit)
            if prediction is None:
                return None, (
                    f"审计 {audit.get('审计编号')} 找不到同一次推断的预测记录，"
                    "故障类别、模型版本和输入证据无法对齐"
                )

            review = self._find_linked_review(prediction)
            repair_log = self._find_linked_repair(prediction, review)
            handover_id = self._next_handover_id(audit)
            try:
                pack = build_pack(
                    handover_id=handover_id,
                    audit=audit,
                    prediction=prediction,
                    review=review,
                    repair_log=repair_log,
                )
            except EvidenceError as exc:
                return None, str(exc)

            handovers = audit.setdefault("移交记录", [])
            handovers.append({
                "移交编号": handover_id,
                "预测编号": prediction.get("预测编号"),
                "模型版本": pack["model"]["version"],
                "导出时间": pack["exported_at"],
                "冻结摘要": pack["frozen_digest"],
                "处置摘要": pack["disposal"]["digest"],
                "状态": "已移交",
            })
        return pack, "复查文件已生成"

    def _find_prediction(self, audit: dict[str, Any]) -> dict[str, Any] | None:
        linked = str(audit.get("关联预测编号", "") or "")
        for row in store.rows("prediction"):
            if linked and str(row.get("预测编号", "")) == linked:
                return row
        # 兼容未显式登记关联编号的旧数据：按设备编号 + 故障类别 + 模型版本对齐
        for row in store.rows("prediction"):
            if (
                str(row.get("设备编号", "")) == str(audit.get("设备编号", ""))
                and str(row.get("预测故障", "")) == str(audit.get("诊断故障类别", ""))
                and str(row.get("模型版本", "")) == str(audit.get("模型版本", ""))
            ):
                return row
        return None

    @staticmethod
    def _find_linked_review(prediction: dict[str, Any]) -> dict[str, Any] | None:
        target = str(prediction.get("预测编号", ""))
        for row in store.rows("review"):
            if str(row.get("原预测项", "")) == target:
                return row
        return None

    @staticmethod
    def _find_linked_repair(
        prediction: dict[str, Any],
        review: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        # 优先采用人工研判显式登记的维修关联，保证处置与同一次推断对齐。
        if review is not None and review.get("关联维修编号"):
            wanted = str(review["关联维修编号"])
            for row in store.rows("repair_log"):
                if str(row.get("记录编号", "")) == wanted:
                    return row
        # 否则只接受同设备且故障类型一致的维修记录，不按故障类型跨设备猜测。
        target_fault = str(prediction.get("预测故障", ""))
        device = str(prediction.get("设备编号", ""))
        for row in store.rows("repair_log"):
            if (
                str(row.get("设备编号", "")) == device
                and str(row.get("故障类型", "")) == target_fault
            ):
                return row
        return None

    @staticmethod
    def _next_handover_id(audit: dict[str, Any]) -> str:
        existing = audit.get("移交记录", [])
        return f"HAND-{audit.get('审计编号', 'X')}-{len(existing) + 1:03d}"

    # -- 打开 / 复验（只读） ----------------------------------------------
    def open_pack(self, raw: Any) -> tuple[dict[str, Any] | None, str]:
        try:
            pack = parse_pack(raw)
            report = verify_pack(pack)
        except EvidenceError as exc:
            return None, str(exc)
        detail = {
            "pack": pack,
            "verification": report,
            "replay": report["replay"],
        }
        if not report["ok"]:
            failed = "、".join(
                item["name"] for item in report["checks"] if not item["ok"]
            )
            return detail, f"复查文件校验未通过：{failed}"
        return detail, "复查文件已打开，证据与原分类可复验"

    def replay(self, raw: Any) -> tuple[dict[str, Any] | None, str]:
        """用文件实际包含的证据复验一次，全程不写库。"""
        before_prediction_count = len(store.rows("prediction"))
        try:
            pack = parse_pack(raw)
            result = verify_pack(pack)
        except EvidenceError as exc:
            return None, str(exc)
        # 双保险：复验路径绝不允许触碰预测数据
        assert len(store.rows("prediction")) == before_prediction_count
        return result, "复验完成（未写入任何业务记录）"

    # -- 签收处置复核 -----------------------------------------------------
    def sign_off(
        self,
        raw: Any,
        *,
        reviewer: str,
        force: bool = False,
    ) -> tuple[dict[str, Any] | None, str]:
        try:
            pack = parse_pack(raw)
            report = verify_pack(pack)
        except EvidenceError as exc:
            return None, str(exc)

        if not report["ok"]:
            failed = [item["name"] for item in report["checks"] if not item["ok"]]
            return None, (
                "原材料已不能提交核对结论，未通过校验："
                + "、".join(failed)
                + "。请补全证据后重新移交"
            )

        frozen = pack["frozen"]
        prediction = self._find_prediction_by_no(str(frozen.get("prediction_no", "")))
        review = self._find_review_by_no(str(pack["disposal"].get("review_no", "")))
        repair_log = self._find_repair_by_no(str(pack["disposal"].get("repair_no", "")))
        feedbacks = [
            row for row in store.rows("feedback")
            if str(row.get("错误预测", "")) == str(frozen.get("prediction_no", ""))
        ]
        freshness = evaluate_freshness(
            pack,
            prediction=prediction,
            review=review,
            repair_log=repair_log,
            feedbacks=feedbacks,
        )

        if not freshness["fresh"] and not force:
            return None, (
                "签收校验失败：导出后发生迟到维修纠错，原材料已不能提交核对结论。"
                + "；".join(freshness["reasons"])
                + f"。可凭移交编号 {pack.get('handover_id')} 在诊断审计查回关联记录；"
                "如仍要签收，请确认回执将对应文件冻结的这一版处置"
            )

        forced = not freshness["fresh"]
        receipt = self._create_receipt(pack, reviewer=reviewer, forced=forced)
        message = "处置复核已签收"
        if forced:
            message = (
                "已按复查人实际看到的冻结版处置签收（迟到纠错未纳入本回执）："
                + "；".join(freshness["reasons"])
            )
        return {
            "receipt": receipt,
            "freshness": freshness,
            "verification": report,
            "frozen_disposal": pack["disposal"],
        }, message

    def _create_receipt(
        self,
        pack: dict[str, Any],
        *,
        reviewer: str,
        forced: bool,
    ) -> dict[str, Any]:
        """在人工研判模块登记一条核对回执；不新增、不确认任何预测。"""
        with store.edit("review"):
            rows = store.rows("review")
            entry_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
            frozen = pack["frozen"]
            disposal = pack["disposal"]
            entry = {
                "id": entry_id,
                "status": "已确认",
                "pending": False,
                "abnormal": forced,
                "研判编号": f"RCPT-{pack['handover_id']}",
                "原预测项": frozen.get("prediction_no", ""),
                "研判意见": (
                    f"复查文件 {pack['handover_id']} 签收：复验原分类 "
                    f"{frozen.get('category')}（置信度 {frozen.get('confidence')}），"
                    f"模型 {MODEL_VERSION}；人工处置以文件冻结版为准"
                ),
                "最终结论": disposal.get("final_conclusion", ""),
                "负责人": reviewer or "复查人",
                "附注": (
                    f"证据移交编号 {pack['handover_id']}；冻结摘要 {pack['frozen_digest']}；"
                    f"处置摘要 {disposal.get('digest')}；"
                    f"{'强制签收（存在迟到纠错）' if forced else '正常签收'}"
                ),
                "移交编号": pack["handover_id"],
                "关联审计编号": frozen.get("audit_no", ""),
                "冻结处置摘要": disposal.get("digest", ""),
                "复验标记": "证据复验（不落库）",
            }
            rows.append(entry)
        return entry

    # -- 移交追溯 ---------------------------------------------------------
    def find_handover(self, handover_id: str) -> tuple[dict[str, Any] | None, str]:
        """按移交编号查回这次移交关联的审计记录与审计现状。"""
        for audit in store.rows("audit"):
            for handover in audit.get("移交记录", []):
                if str(handover.get("移交编号", "")) == handover_id:
                    return {
                        "handover": handover,
                        "audit": audit,
                    }, "已查回移交关联的诊断审计"
        return None, f"移交编号 {handover_id} 没有关联的诊断审计记录"

    @staticmethod
    def _find_prediction_by_no(prediction_no: str) -> dict[str, Any] | None:
        for row in store.rows("prediction"):
            if str(row.get("预测编号", "")) == prediction_no:
                return row
        return None

    @staticmethod
    def _find_review_by_no(review_no: str) -> dict[str, Any] | None:
        if not review_no:
            return None
        for row in store.rows("review"):
            if str(row.get("研判编号", "")) == review_no:
                return row
        return None

    @staticmethod
    def _find_repair_by_no(repair_no: str) -> dict[str, Any] | None:
        if not repair_no:
            return None
        for row in store.rows("repair_log"):
            if str(row.get("记录编号", "")) == repair_no:
                return row
        return None


evidence_service = EvidenceService()
