# 预测证据复查文件：导出、复验、签收与迟到纠错全链路测试
from __future__ import annotations

import copy

import pytest

from app.evidence import (
    EvidenceError,
    build_pack,
    evaluate_freshness,
    parse_pack,
    replay_pack,
    verify_pack,
)
from app.model import MODEL_VERSION
from app.services.feedback import FeedbackService
from app.services.prediction import PredictionService
from app.services.evidence import evidence_service
from app.store import store

AUDIT_BASELINE = 101      # AUDI-1001 / PRED-1001：绝缘证据，电气故障，置信度 1
AUDIT_INCOMPLETE = 102    # AUDI-1002 / PRED-1002：证据缺失
FEEDBACK_LATE = 101       # FEED-1001：针对 PRED-1001 的迟到纠错


@pytest.fixture()
def counts():
    return {
        "prediction": len(store.rows("prediction")),
        "review": len(store.rows("review")),
        "audit": len(store.rows("audit")),
    }


class TestExportEvidence:
    def test_export_only_from_confirmed_audit(self):
        # 草稿/待确认审计不允许导出
        draft = next(row for row in store.rows("audit") if row["status"] == "草稿")
        pack, message = evidence_service.export_evidence(draft["id"])
        assert pack is None
        assert "已确认" in message

    def test_export_baseline_pack_is_coherent(self):
        pack, message = evidence_service.export_evidence(AUDIT_BASELINE)
        assert pack is not None, message
        inference = pack["inference"]
        # 只含绝缘的病例：复验出电气故障、置信度 1
        assert inference["category"] == "电气故障"
        assert inference["confidence"] == 1.0
        assert "绝缘" in inference["input_evidence"]
        assert pack["model"]["version"] == MODEL_VERSION
        # 故障类别、模型版本、输入证据指向同一次推断
        frozen = pack["frozen"]
        assert frozen["prediction_no"] == "PRED-1001"
        assert frozen["audit_no"] == "AUDI-1001"
        assert frozen["category"] == inference["category"]
        assert frozen["model_version"] == pack["model"]["version"]
        # 原分类与当时附带的人工处置分开保存
        assert frozen["category"] == "电气故障"
        assert pack["disposal"]["final_conclusion"] == "按电气故障停机检修"

    def test_export_records_handover_on_audit(self):
        pack, _ = evidence_service.export_evidence(AUDIT_BASELINE)
        audit = store.find("audit", AUDIT_BASELINE)
        handovers = audit["移交记录"]
        assert any(item["移交编号"] == pack["handover_id"] for item in handovers)
        linked, message = evidence_service.find_handover(pack["handover_id"])
        assert linked is not None, message
        assert linked["audit"]["审计编号"] == "AUDI-1001"

    def test_handover_unknown_id(self):
        linked, message = evidence_service.find_handover("HAND-NONE-999")
        assert linked is None
        assert "没有关联" in message

    def test_build_rejects_cross_inference(self):
        audit = store.find("audit", AUDIT_BASELINE)
        prediction = store.find("prediction", 101)
        mismatched = copy.deepcopy(audit)
        mismatched["诊断故障类别"] = "密封失效"
        with pytest.raises(EvidenceError):
            build_pack(
                handover_id="HAND-X-001",
                audit=mismatched,
                prediction=prediction,
                review=None,
                repair_log=None,
            )

    def test_export_incomplete_evidence_allowed_but_flagged(self):
        # 证据不完整的审计仍可打包移交，但材料自身标记证据不完整
        pack, message = evidence_service.export_evidence(AUDIT_INCOMPLETE)
        assert pack is not None, message
        assert pack["inference"]["evidence_complete"] is False
        # 没有关联人工研判时，处置快照为空而不是编造
        assert pack["disposal"]["review_no"] == ""
        assert pack["disposal"]["final_conclusion"] == ""

    def test_export_freezes_linked_repair_disposal(self):
        pack, _ = evidence_service.export_evidence(AUDIT_BASELINE)
        assert pack["disposal"]["repair_no"] == "REPA-1001"
        assert pack["disposal"]["repair_fault"] == "电气故障"

    def test_repair_linkage_requires_same_device_or_review_link(self):
        audit = store.find("audit", AUDIT_BASELINE)
        prediction = store.find("prediction", 101)
        review = next(
            row for row in store.rows("review") if row["研判编号"] == "REVI-1001"
        )
        # 同故障类型但属于别的设备的维修记录，不得被关联到本次推断
        linked = evidence_service._find_linked_repair(prediction, review)
        assert linked is not None and linked["记录编号"] == "REPA-1001"
        review_no_link = {k: v for k, v in review.items() if k != "关联维修编号"}
        # 去掉显式关联后，仍能按同设备 + 同故障类型命中
        linked = evidence_service._find_linked_repair(prediction, review_no_link)
        assert linked is not None and linked["记录编号"] == "REPA-1001"
        other_device = dict(prediction, 设备编号="DEVI-OTHER")
        assert evidence_service._find_linked_repair(other_device, review_no_link) is None


class TestReplay:
    def test_replay_reproduces_category_and_confidence(self):
        pack, _ = evidence_service.export_evidence(AUDIT_BASELINE)
        result, message = evidence_service.replay(pack)
        assert result is not None, message
        replay = result["replay"]
        assert replay["category"] == "电气故障"
        assert replay["confidence"] == 1.0
        assert replay["recorded_category"] == "电气故障"
        # 复验结果（原分类）与文件所载人工处置是两个独立字段
        assert replay["category"] == "电气故障"
        assert replay["disposal_frozen"] == "按电气故障停机检修"
        assert result["ok"] is True

    def test_replay_never_writes_predictions(self, counts):
        confirmed_before = sum(
            1 for row in store.rows("prediction") if row["status"] == "已确认"
        )
        pack, _ = evidence_service.export_evidence(AUDIT_BASELINE)
        # 连续复验、重复打开同一份材料
        for _ in range(3):
            evidence_service.replay(pack)
            evidence_service.open_pack(pack)
        assert len(store.rows("prediction")) == counts["prediction"]
        # 复验不会把任何预测变成已确认，当前故障数不增加
        confirmed_after = sum(
            1 for row in store.rows("prediction") if row["status"] == "已确认"
        )
        assert confirmed_after == confirmed_before
        assert len(store.rows("review")) == counts["review"]

    def test_replay_uses_only_embedded_evidence(self):
        pack, _ = evidence_service.export_evidence(AUDIT_BASELINE)
        replay = replay_pack(pack)
        assert replay["source"] == "证据复验（不落库）"
        assert replay["input_evidence"] == pack["inference"]["input_evidence"]


class TestIntegrity:
    def test_tampered_category_fails_verification(self):
        pack, _ = evidence_service.export_evidence(AUDIT_BASELINE)
        tampered = copy.deepcopy(pack)
        tampered["inference"]["category"] = "密封失效"
        report = verify_pack(tampered)
        assert report["ok"] is False
        names = {item["name"]: item for item in report["checks"]}
        assert names["同一次推断"]["ok"] is False

    def test_tampered_frozen_body_fails_digest(self):
        pack, _ = evidence_service.export_evidence(AUDIT_BASELINE)
        tampered = copy.deepcopy(pack)
        tampered["frozen"]["category"] = "轴承故障"
        report = verify_pack(tampered)
        assert report["ok"] is False
        assert any(item["name"] == "冻结摘要" and not item["ok"]
                   for item in report["checks"])

    def test_tampered_disposal_fails_digest(self):
        pack, _ = evidence_service.export_evidence(AUDIT_BASELINE)
        tampered = copy.deepcopy(pack)
        tampered["disposal"]["final_conclusion"] = "按密封失效返厂"
        report = verify_pack(tampered)
        assert report["ok"] is False
        assert any(item["name"] == "处置快照" and not item["ok"]
                   for item in report["checks"])

    def test_wrong_model_version_fails(self):
        pack, _ = evidence_service.export_evidence(AUDIT_BASELINE)
        tampered = copy.deepcopy(pack)
        tampered["model"]["version"] = "rule-keyword-v9"
        report = verify_pack(tampered)
        assert report["ok"] is False
        assert any(item["name"] == "模型版本" and not item["ok"]
                   for item in report["checks"])

    def test_foreign_json_rejected(self):
        with pytest.raises(EvidenceError):
            parse_pack({"pack_type": "something-else"})

    def test_open_tampered_pack_returns_failed_report(self):
        pack, _ = evidence_service.export_evidence(AUDIT_BASELINE)
        tampered = copy.deepcopy(pack)
        tampered["inference"]["category"] = "密封失效"
        detail, message = evidence_service.open_pack(tampered)
        assert detail is not None  # 报告仍返回，供复查人查看失败项
        assert detail["verification"]["ok"] is False
        assert "同一次推断" in message

    def test_incomplete_evidence_hard_blocks_signoff(self, counts):
        pack, _ = evidence_service.export_evidence(AUDIT_INCOMPLETE)
        receipt, message = evidence_service.sign_off(pack, reviewer="复查人甲")
        assert receipt is None
        assert "不能提交核对结论" in message
        assert "证据完整性" in message
        # 即使强制也不允许签收证据不全的材料
        forced, forced_message = evidence_service.sign_off(
            pack, reviewer="复查人甲", force=True
        )
        assert forced is None
        assert "证据完整性" in forced_message
        assert len(store.rows("review")) == counts["review"]


class TestSignOffAndLateFeedback:
    def test_fresh_pack_signoff_creates_review_receipt(self, counts):
        pack, _ = evidence_service.export_evidence(AUDIT_BASELINE)
        result, message = evidence_service.sign_off(pack, reviewer="复查人乙")
        assert result is not None, message
        receipt = result["receipt"]
        assert receipt["status"] == "已确认"
        assert receipt["移交编号"] == pack["handover_id"]
        assert receipt["关联审计编号"] == "AUDI-1001"
        # 回执对应文件冻结的这一版人工处置
        assert receipt["最终结论"] == pack["disposal"]["final_conclusion"]
        assert receipt["冻结处置摘要"] == pack["disposal"]["digest"]
        # 只在人工研判留回执，预测数量与状态不变
        assert len(store.rows("prediction")) == counts["prediction"]
        assert len(store.rows("review")) == counts["review"] + 1

    def test_late_feedback_blocks_signoff_and_points_to_audit(self):
        pack, _ = evidence_service.export_evidence(AUDIT_BASELINE)
        before_review = len(store.rows("review"))
        # 迟到维修纠错到达并被确认，最终处置意见随之改变
        FeedbackService().run_action(FEEDBACK_LATE, "纠错确认")
        confirmed_feedback = store.find("feedback", FEEDBACK_LATE)
        assert confirmed_feedback["status"] == "已确认"

        receipt, message = evidence_service.sign_off(pack, reviewer="复查人丙")
        assert receipt is None
        assert "签收校验失败" in message
        assert "迟到" in message
        # 复查人能查回这次移交关联的审计记录
        assert pack["handover_id"] in message
        linked, _ = evidence_service.find_handover(pack["handover_id"])
        assert linked["audit"]["审计编号"] == "AUDI-1001"
        # 阻断状态下没有留下任何核对回执
        assert len(store.rows("review")) == before_review

    def test_force_signoff_receipt_matches_frozen_disposal(self):
        pack, _ = evidence_service.export_evidence(AUDIT_BASELINE)
        FeedbackService().run_action(FEEDBACK_LATE, "纠错确认")
        result, message = evidence_service.sign_off(
            pack, reviewer="复查人丁", force=True
        )
        assert result is not None
        assert "冻结版处置" in message
        receipt = result["receipt"]
        # 回执对应复查人实际看到的这一版（导出时冻结的）处置
        assert receipt["最终结论"] == "按电气故障停机检修"
        assert receipt["冻结处置摘要"] == pack["disposal"]["digest"]
        assert receipt["abnormal"] is True  # 强制签收留痕
        assert "强制签收" in receipt["附注"]
        # 原分类复验仍然一致，没有被迟到纠错改写
        assert result["verification"]["replay"]["category"] == "电气故障"

    def test_freshness_distinguishes_original_category_from_disposal(self):
        pack, _ = evidence_service.export_evidence(AUDIT_BASELINE)
        prediction = store.find("prediction", 101)
        review = next(
            row for row in store.rows("review")
            if row["研判编号"] == pack["disposal"]["review_no"]
        )
        repair = next(
            row for row in store.rows("repair_log")
            if row["记录编号"] == pack["disposal"]["repair_no"]
        )
        fresh = evaluate_freshness(
            pack,
            prediction=prediction,
            review=review,
            repair_log=repair,
            feedbacks=[],
        )
        assert fresh["fresh"] is True

        stale = evaluate_freshness(
            pack,
            prediction=prediction,
            review=review,
            repair_log=repair,
            feedbacks=[store.find("feedback", FEEDBACK_LATE)],
        )
        # 待确认的纠错还不改变处置；确认之后才过期
        assert stale["fresh"] is True
        FeedbackService().run_action(FEEDBACK_LATE, "纠错确认")
        stale_after = evaluate_freshness(
            pack,
            prediction=prediction,
            review=review,
            repair_log=repair,
            feedbacks=[store.find("feedback", FEEDBACK_LATE)],
        )
        assert stale_after["fresh"] is False
        assert any("FEED-1001" in reason for reason in stale_after["reasons"])

    def test_repeated_open_same_pack_does_not_grow_faults(self, counts):
        pack, _ = evidence_service.export_evidence(AUDIT_BASELINE)
        for _ in range(2):
            opened, _ = evidence_service.open_pack(pack)
            assert opened["verification"]["ok"] is True
        assert len(store.rows("prediction")) == counts["prediction"]
        assert len(store.rows("audit")) == counts["audit"]


class TestPredictionUnaffected:
    def test_prediction_service_confirmation_independent(self):
        # 日常诊断里的预测确认走原有流程，证据复验不产生已确认预测
        service = PredictionService()
        draft = next(row for row in store.rows("prediction")
                     if row["status"] == "草稿")
        before = len(store.rows("prediction"))
        entry, message = service.run_action(draft["id"], "预测确认")
        assert entry is not None, message
        assert entry["status"] == "已确认"
        assert len(store.rows("prediction")) == before
