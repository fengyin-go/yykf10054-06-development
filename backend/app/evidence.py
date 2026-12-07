"""预测证据复查文件：打包同一次推断的输入证据、模型版本与故障类别。

复查文件（evidence pack）是一个 JSON 文档，记录导出当时一次诊断推断的完整
上下文，使复查人在另一个会话里仍能复现分类。设计约束：

- 故障类别、模型版本、输入证据必须指向同一次推断（``prediction``/``audit``
  交叉校验）；
- 复验（replay）只跑分类器，不写库，日常诊断不会因此多出已确认预测；
- 证据不完整或被篡改时一律硬阻断，不能签收处置复核；
- 迟到的维修/纠错只影响“当前处置是否仍有效”，不改变文件冻结的原分类和
  原处置；强行签收时回执对应复查人实际看到的这一版（冻结版）处置。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any

from app.model import MODEL_VERSION, classify, model_fingerprint

PACK_TYPE = "workbench-evidence-pack"
PACK_SCHEMA_VERSION = 1
REPLAY_MARKER = "证据复验（不落库）"


class EvidenceError(ValueError):
    """复查文件结构或校验不通过。"""


def _digest(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def build_pack(
    *,
    handover_id: str,
    audit: dict[str, Any],
    prediction: dict[str, Any],
    review: dict[str, Any] | None,
    repair_log: dict[str, Any] | None,
    exported_by: str = "诊断审计",
) -> dict[str, Any]:
    """把同一次推断的审计、预测、人工处置与维修记录打包成复查文件。

    打包前做三方一致性校验：审计与预测必须指向同一次推断，且故障类别、
    模型版本、输入证据对得上，任何一项不一致都不允许导出。
    """
    audit_no = str(audit.get("审计编号", ""))
    pred_no = str(prediction.get("预测编号", ""))

    evidence_text = str(prediction.get("输入证据", "") or "")
    category = str(prediction.get("预测故障", "") or "")
    confidence = prediction.get("置信度值")
    model_version = str(audit.get("模型版本", "") or "")

    linked_pred_no = str(audit.get("关联预测编号", "") or "")
    if linked_pred_no and linked_pred_no != pred_no:
        raise EvidenceError(
            f"审计 {audit_no} 关联的是预测 {linked_pred_no}，与 {pred_no} 不是同一次推断"
        )
    audit_category = str(audit.get("诊断故障类别", "") or "")
    if audit_category and audit_category != category:
        raise EvidenceError(
            f"审计记录的故障类别 {audit_category} 与预测分类 {category} 不一致，拒绝导出"
        )
    audit_evidence = str(audit.get("输入证据", "") or "")
    if audit_evidence and audit_evidence != evidence_text:
        raise EvidenceError("审计与预测保存的输入证据不一致，拒绝导出")
    audit_model = str(audit.get("模型版本", "") or "")
    if audit_model != model_version:
        raise EvidenceError("审计与预测指向的模型版本不一致，拒绝导出")

    frozen = {
        "audit_id": audit.get("id"),
        "audit_no": audit_no,
        "prediction_id": prediction.get("id"),
        "prediction_no": pred_no,
        "device_no": str(prediction.get("设备编号", "") or ""),
        "input_evidence": evidence_text,
        "category": category,
        "confidence": confidence,
        "model_version": model_version,
        "diagnosed_at": str(audit.get("诊断时间", "") or ""),
        "disposal": _snapshot_disposal(review, repair_log),
    }
    now = datetime.now().isoformat(timespec="seconds")
    pack: dict[str, Any] = {
        "pack_type": PACK_TYPE,
        "schema_version": PACK_SCHEMA_VERSION,
        "handover_id": handover_id,
        "exported_at": now,
        "exported_by": exported_by,
        "model": {
            "version": model_version,
            "fingerprint": model_fingerprint(),
        },
        "inference": {
            "audit_no": frozen["audit_no"],
            "prediction_no": frozen["prediction_no"],
            "device_no": frozen["device_no"],
            "input_evidence": evidence_text,
            "evidence_complete": bool(evidence_text.strip()),
            "category": category,
            "confidence": confidence,
            "diagnosed_at": frozen["diagnosed_at"],
        },
        "disposal": frozen["disposal"],
    }
    pack["frozen_digest"] = _digest(frozen)
    pack["frozen"] = frozen
    return pack


def _snapshot_disposal(
    review: dict[str, Any] | None,
    repair_log: dict[str, Any] | None,
) -> dict[str, Any]:
    """冻结导出当时附带的人工处置；与原分类分开存放。"""
    snapshot: dict[str, Any] = {
        "review_id": review.get("id") if review else None,
        "review_no": str(review.get("研判编号", "")) if review else "",
        "original_prediction_no": str(review.get("原预测项", "")) if review else "",
        "review_opinion": str(review.get("研判意见", "")) if review else "",
        "final_conclusion": str(review.get("最终结论", "")) if review else "",
        "review_status": str(review.get("status", "")) if review else "",
        "repair_id": repair_log.get("id") if repair_log else None,
        "repair_no": str(repair_log.get("记录编号", "")) if repair_log else "",
        "repair_fault": str(repair_log.get("故障类型", "")) if repair_log else "",
        "repair_status": str(repair_log.get("处置状态", "")) if repair_log else "",
    }
    snapshot["digest"] = _digest({k: v for k, v in snapshot.items() if k != "digest"})
    return snapshot


def parse_pack(raw: Any) -> dict[str, Any]:
    """解析并结构校验复查文件，不接受非本系统的 JSON。"""
    if not isinstance(raw, dict):
        raise EvidenceError("复查文件不是有效的 JSON 对象")
    if raw.get("pack_type") != PACK_TYPE:
        raise EvidenceError("文件类型不是故障诊断台复查文件，拒绝打开")
    if raw.get("schema_version") != PACK_SCHEMA_VERSION:
        raise EvidenceError(
            f"复查文件版本 {raw.get('schema_version')} 与当前系统不兼容"
        )
    for key in ("handover_id", "model", "inference", "disposal", "frozen", "frozen_digest"):
        if key not in raw:
            raise EvidenceError(f"复查文件缺少必需字段：{key}")
    return raw


def verify_pack(pack: dict[str, Any]) -> dict[str, Any]:
    """完整性与一致性校验。

    返回包含 ``ok``/``checks`` 的报告；证据不完整、摘要被篡改或三方信息
    不指向同一次推断时 ``ok=False``，调用方必须阻断签收。
    """
    pack = parse_pack(pack)
    checks: list[dict[str, str]] = []

    def record(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    frozen = pack["frozen"]
    record(
        "冻结摘要",
        pack.get("frozen_digest") == _digest(frozen),
        "推断与处置快照摘要一致" if pack.get("frozen_digest") == _digest(frozen)
        else "文件内容与冻结摘要不符，材料可能被篡改",
    )

    disposal = pack["disposal"]
    expected_disposal_digest = disposal.get("digest")
    actual_disposal_digest = _digest(
        {k: v for k, v in disposal.items() if k != "digest"}
    )
    record(
        "处置快照",
        expected_disposal_digest == actual_disposal_digest,
        "人工处置快照未被改动" if expected_disposal_digest == actual_disposal_digest
        else "人工处置快照与摘要不符",
    )

    inference = pack["inference"]
    # frozen 是权威冻结快照：顶层 inference / model 与它不符即视为材料被改动。
    coherent = (
        inference.get("prediction_no") == frozen.get("prediction_no")
        and inference.get("audit_no") == frozen.get("audit_no")
        and inference.get("category") == frozen.get("category")
        and inference.get("confidence") == frozen.get("confidence")
        and inference.get("input_evidence") == frozen.get("input_evidence")
        and pack.get("model", {}).get("version") == frozen.get("model_version")
    )
    record(
        "同一次推断",
        coherent,
        "故障类别、模型版本和输入证据指向同一次推断" if coherent
        else "文件内故障类别、模型版本或输入证据与冻结快照不一致",
    )

    record(
        "模型版本",
        pack.get("model", {}).get("version") == MODEL_VERSION
        and pack.get("model", {}).get("fingerprint") == model_fingerprint(),
        f"当前分类器为 {MODEL_VERSION}，与文件所载模型一致"
        if pack.get("model", {}).get("version") == MODEL_VERSION
        and pack.get("model", {}).get("fingerprint") == model_fingerprint()
        else f"文件使用模型 {pack.get('model', {}).get('version')}，"
             f"当前模型为 {MODEL_VERSION}，无法复验",
    )

    evidence_text = str(inference.get("input_evidence", "") or "")
    complete = bool(evidence_text.strip()) and bool(inference.get("evidence_complete"))
    record(
        "证据完整性",
        complete,
        "输入证据齐全，可复验" if complete
        else "复查文件只包含一部分输入证据，不能签收处置复核",
    )

    replay = replay_pack(pack)
    matches = (
        replay["category"] == frozen.get("category")
        and replay["confidence"] == frozen.get("confidence")
    )
    record(
        "复验一致",
        matches,
        f"复验得到 {replay['category']}（置信度 {replay['confidence']}），与原分类一致"
        if matches
        else f"复验得到 {replay['category']}（置信度 {replay['confidence']}），"
             f"与文件所载原分类 {frozen.get('category')} 不一致",
    )

    ok = all(item["ok"] for item in checks)
    return {"ok": ok, "checks": checks, "replay": replay}


def replay_pack(pack: dict[str, Any]) -> dict[str, Any]:
    """用文件实际包含的证据跑一次分类复验。

    纯计算：不读库、不写库，结果与文件所载人工处置严格区分。
    """
    pack = parse_pack(pack)
    evidence_text = str(pack["inference"].get("input_evidence", "") or "")
    result = classify(evidence_text)
    return {
        "source": REPLAY_MARKER,
        "model_version": MODEL_VERSION,
        "input_evidence": evidence_text,
        "category": result["category"],
        "confidence": result["confidence"],
        "recorded_category": pack["frozen"].get("category"),
        "recorded_confidence": pack["frozen"].get("confidence"),
        "disposal_frozen": pack["disposal"].get("final_conclusion", ""),
    }


def evaluate_freshness(
    pack: dict[str, Any],
    *,
    prediction: dict[str, Any] | None,
    review: dict[str, Any] | None,
    repair_log: dict[str, Any] | None,
    feedbacks: list[dict[str, Any]],
) -> dict[str, Any]:
    """对照当前库里的数据，判断导出之后是否发生过迟到的维修纠错。

    完整性问题（证据缺失/篡改）不在本函数处理；本函数只回答“冻结的处置
    现在还作不作数”。任何相关记录变化都判为过期，并逐条给出原因，复查人
    可凭 handover_id 查回关联的审计记录。
    """
    pack = parse_pack(pack)
    frozen = pack["frozen"]
    disposal = pack["disposal"]
    reasons: list[str] = []

    if prediction is None:
        reasons.append(
            f"原预测 {frozen.get('prediction_no')} 已不在诊断预测中，无法核对现状"
        )
    else:
        if str(prediction.get("预测故障", "")) != str(frozen.get("category", "")):
            reasons.append(
                f"原预测分类已由 {frozen.get('category')} 变为 {prediction.get('预测故障')}"
            )
        if prediction.get("status") == "已撤回":
            reasons.append("原预测已被撤回")

    if review is not None:
        current_conclusion = str(review.get("最终结论", "") or "")
        frozen_conclusion = str(disposal.get("final_conclusion", "") or "")
        if current_conclusion != frozen_conclusion:
            reasons.append(
                f"人工处置意见已由「{frozen_conclusion or '空'}」"
                f"更新为「{current_conclusion or '空'}」"
            )

    target_no = str(frozen.get("prediction_no", ""))
    for feedback in feedbacks:
        if str(feedback.get("错误预测", "")) != target_no:
            continue
        if feedback.get("status") == "已确认":
            reasons.append(
                f"迟到纠错 {feedback.get('纠错编号')} 已确认："
                f"正确故障为 {feedback.get('正确故障')}，最终处置意见随之改变"
            )

    if repair_log is not None:
        frozen_repair_no = str(disposal.get("repair_no", "") or "")
        if str(repair_log.get("记录编号", "")) != frozen_repair_no:
            reasons.append("关联维修记录已更换")
        elif str(repair_log.get("故障类型", "")) != str(disposal.get("repair_fault", "")):
            reasons.append(
                f"维修故障类型已纠正为 {repair_log.get('故障类型')}"
            )
        if repair_log.get("status") == "已撤回":
            reasons.append("关联维修记录已撤回")

    return {
        "fresh": not reasons,
        "reasons": reasons,
        "handover_id": pack.get("handover_id"),
    }
