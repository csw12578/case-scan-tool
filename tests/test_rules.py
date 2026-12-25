"""规则层单测：全卷统一方向（一份案卷所有页旋转方向一致）。

只使用虚构文本，不读写真实案卷、不调用 OCR。
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT / "src"))

from case_scan.rules import ANGLES, analyze_ocr  # noqa: E402

NUM = "津河北卫公罚〔2026〕0001号"
TEXTS = [
    f"卷内目录 行政处罚决定书 文号：{NUM}",
    f"行政处罚决定书 {NUM} 当事人：示例公共场所 本机关依法开展检查并调查取证，经查明，违法事实清楚，证据确凿。",
    f"送达回证 文书名称：行政处罚决定书 文号：{NUM} 受送达人：示例公共场所",
    f"结案报告 文号：{NUM} 本机关于2026年1月20日送达行政处罚决定书。",
]
OUTLIER_TEXT = "卫生监督 执法人员 现场照片 当事人 统一社会信用代码 行政处罚 卫生健康"


def make_ocr(texts_at_angle: list[dict[int, str]]) -> dict:
    pages = []
    for i, table in enumerate(texts_at_angle):
        ocr = {str(a): table.get(a, "") for a in ANGLES}
        pages.append({"page": i + 1, "width": 794, "height": 1123, "ocr": ocr})
    return {"pages": pages}


def stats(n: int) -> list[dict]:
    return [{"blank_strong": False} for _ in range(n)]


def test_unified_overrides_outlier() -> None:
    """4 页可靠目标 90° + 1 页单页看着像 270°：整卷仍统一到多数 90°。"""
    tables = [{180: t} for t in TEXTS] + [{0: OUTLIER_TEXT}]
    raw = [270] * 5
    result = analyze_ocr(make_ocr(tables), raw, stats(5))
    assert result["classification"] == "ready", result["reason_code"]
    assert result["target_name"] == "津河北卫公罚[2026]0001号.pdf", result["target_name"]
    assert result["target_rotations"] == [90] * 5, result["target_rotations"]
    unified = result["details"]["unified_direction"]
    assert unified["target_rotate"] == 90, unified
    assert 5 in unified["overridden_pages"], unified
    page5 = result["pages"][4]
    assert page5["direction_status"] == "unified", page5["direction_status"]
    assert page5["target_rotate"] == 90, page5["target_rotate"]


def test_unified_across_mixed_initial_rotations() -> None:
    """初始 /Rotate 各不相同，每页按统一目标 90° 算出各自要补的角度。"""
    raw = [270, 90, 180, 0]
    tables = []
    for page_raw, text in zip(raw, TEXTS):
        correction = (90 - page_raw) % 360
        tables.append({correction: text})
    result = analyze_ocr(make_ocr(tables), raw, stats(4))
    assert result["classification"] == "ready", result["reason_code"]
    assert result["target_rotations"] == [90] * 4, result["target_rotations"]
    corrections = [p["correction"] for p in result["pages"]]
    assert corrections == [(90 - r) % 360 for r in raw], corrections


def test_no_reliable_page_still_review() -> None:
    """整份没有一页能可靠读出方向时，不猜，交人工。"""
    tables = [{a: "" for a in ANGLES} for _ in range(3)]
    result = analyze_ocr(make_ocr(tables), [270, 270, 270], stats(3))
    assert result["classification"] == "needs_review", result["classification"]
    assert result["reason_code"] == "direction_uncertain", result["reason_code"]


def test_decision_only_number_no_corroboration_needed() -> None:
    """只认决定书页上的文号：其它页写别的编号不拦，没有三处互证也直接命名。"""
    other_number = "津河北卫公罚〔2025〕8888号"
    pages_text = [
        f"卷内目录 文号：{other_number}",
        f"行政处罚决定书 {NUM} 当事人：示例公共场所 本机关依法开展检查并调查取证，经查明，违法事实清楚，证据确凿。",
        f"行政处罚告知书 文号：津河北卫公罚告〔2026〕9001号 当事人：示例公共场所 本机关依法告知拟作出的行政处罚内容。",
    ]
    tables = [{180: t} for t in pages_text]
    raw = [270, 270, 270]
    result = analyze_ocr(make_ocr(tables), raw, stats(3))
    assert result["classification"] == "ready", result["reason_code"]
    assert result["target_name"] == "津河北卫公罚[2026]0001号.pdf", result["target_name"]
    assert result["details"]["number_sources"] == ["决定书 p2"], result["details"]


def main() -> None:
    test_unified_overrides_outlier()
    test_unified_across_mixed_initial_rotations()
    test_no_reliable_page_still_review()
    test_decision_only_number_no_corroboration_needed()
    print("RULE_TESTS_OK")


if __name__ == "__main__":
    main()
