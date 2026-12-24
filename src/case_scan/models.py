"""状态常量与对界面安全的结果结构。"""

from __future__ import annotations

ANALYZING = "analyzing"
READY = "ready"
NEEDS_REVIEW = "needs_review"
BLANK_AUTO = "blank_auto"
INCOMPLETE_AUTO = "incomplete_auto"
COMMITTING = "committing"
COMPLETED = "completed"
QUARANTINED = "quarantined"
SKIPPED_KNOWN = "skipped_known"
ROLLED_BACK = "rolled_back"
RESOLVED_KEPT = "resolved_kept"
RESOLVED_PURGED = "resolved_purged"

ACTIVE_STATUSES = (ANALYZING, READY, COMMITTING)
GOOD_STATUSES = (COMPLETED, SKIPPED_KNOWN)
AUTO_QUARANTINE = (BLANK_AUTO, INCOMPLETE_AUTO)

STATUS_LABELS = {
    ANALYZING: "正在识别",
    READY: "待写入",
    NEEDS_REVIEW: "需核对",
    BLANK_AUTO: "整份空白·已隔离",
    INCOMPLETE_AUTO: "明显残缺·已隔离",
    COMMITTING: "正在写入",
    COMPLETED: "已整理",
    QUARANTINED: "已隔离",
    SKIPPED_KNOWN: "此前已整理·跳过",
    ROLLED_BACK: "写入失败·已回滚",
    RESOLVED_KEPT: "已保留原件",
    RESOLVED_PURGED: "已清空隔离件",
}

REASON_LABELS = {
    "whole_blank": "整份空白",
    "direction_uncertain": "页面方向不确定",
    "direction_conflict": "页面方向不一致",
    "missing_decision_clear": "明显缺少决定书",
    "incomplete_uncertain": "可能残缺，证据不足",
    "missing_decision": "有后续材料但未见决定书",
    "no_decision_number": "未提取到可靠文号",
    "multiple_decision_numbers": "决定书文号互相矛盾",
    "number_ocr_ambiguous": "文号含易混字符",
    "corroboration_conflict": "目录/送达/结案与正文文号不一致",
    "insufficient_corroboration": "文号独立互证不足三处",
    "insufficient_material": "有效材料过少",
    "target_collision": "多份文件计划同名",
    "target_exists": "目标文件名已存在",
    "source_missing": "原文件已不在",
    "source_changed": "原文件内容在写入前变化",
    "pdf_unreadable": "PDF 无法读取",
    "ocr_failed": "本地 OCR 失败",
    "plan_invalid": "整理计划无效",
    "verify_failed": "写后校验未通过，已回退",
    "commit_failed": "写入失败，已回退",
    "recovered_rolled_back": "上次中断，已回退到待核对",
    "missing_decision_present": "未见决定书正文，但检测到结案材料",
    "manual_confirmed": "已由操作人核对，待写入校验",
    "complete_manual": "已按人工确认整理并通过校验",
    "user_restored": "已还原到案卷文件夹并保留",
    "user_purged": "隔离件已由操作人永久清空",
    "user_kept": "操作人已确认保留原件",
}
