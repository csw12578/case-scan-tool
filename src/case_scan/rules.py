"""确定性文字规则：方向打分、页面分类、残缺证据和文号提取。

所有输入/输出只在本机进程内；本模块不访问网络、不调用模型。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from .util import compact_text


ANGLES = (0, 90, 180, 270)

ORIENTATION_KEYWORDS: dict[str, int] = {
    "行政处罚决定书": 40,
    "行政处罚告知书": 34,
    "行政处罚事先告知书": 34,
    "行政处罚听证告知书": 34,
    "送达回证": 30,
    "送达回执": 30,
    "结案报告": 30,
    "结案审批": 26,
    "立案报告": 28,
    "立案审批": 26,
    "询问笔录": 28,
    "调查笔录": 26,
    "现场检查笔录": 28,
    "现场笔录": 24,
    "证据提取": 22,
    "证据清单": 22,
    "卷内目录": 28,
    "目录": 14,
    "备考表": 24,
    "行政许可": 12,
    "行政检查": 10,
    "行政处罚": 10,
    "卫生监督": 10,
    "卫生健康": 8,
    "执法人员": 12,
    "执法证件": 12,
    "当事人": 10,
    "被询问人": 12,
    "身份证": 10,
    "统一社会信用代码": 16,
    "营业执照": 14,
    "许可证件": 12,
    "现场照片": 12,
    "照片": 6,
    "证据": 8,
    "违法事实": 12,
    "事实清楚": 12,
    "证据确凿": 12,
    "依法": 8,
    "行政机关": 10,
    "行政复议": 12,
    "行政诉讼": 12,
    "罚款": 7,
    "处罚": 6,
    "告知": 5,
    "签收": 7,
    "日期": 4,
    "签名": 4,
    "盖章": 4,
    "电话": 5,
    "复印件": 8,
    "案由": 8,
    "案件": 6,
    "检查": 5,
    "调查": 5,
    "卫生": 4,
    "监督": 4,
    "检测": 4,
    "法律": 4,
    "法规": 4,
    "规定": 4,
    "决定": 4,
    "报告": 4,
    "人民": 3,
    "行政": 3,
    "记录": 5,
    "询问": 5,
    "现场": 5,
    "登记": 5,
    "存根": 8,
    "回执": 8,
    "意见书": 12,
    "通知书": 12,
    "责令": 8,
    "改正": 6,
}

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")

TITLE_DECISION = re.compile(r"行政处罚决定书")
TITLE_NOTICE = re.compile(r"行政处罚(?:事先|听证)?告知书|行政处罚事先告知书")
TITLE_SERVICE = re.compile(r"送达回证|送达回执")
TITLE_CLOSING = re.compile(r"结案报告|结案审批表?|结案登记表?|行政处罚结案")
TITLE_INVESTIGATION = re.compile(
    r"立案报告|立案审批表?|立案登记表?|询问笔录|调查笔录|现场检查笔录|现场笔录|"
    r"证据提取|证据清单|调查终结报告|案件来源登记|检查笔录|询问通知书"
)
TITLE_CATALOG = re.compile(r"卷内目录|目录|备考表")


def _fullwidth_to_ascii(text: str) -> str:
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if 0xFF10 <= code <= 0xFF19 or 0xFF21 <= code <= 0xFF3A or 0xFF41 <= code <= 0xFF5A:
            out.append(chr(code - 0xFEE0))
        elif ch in "Ｏｏ":
            out.append("O")
        else:
            out.append(ch)
    return "".join(out)


def normalized_ocr(text: str) -> str:
    return _fullwidth_to_ascii(compact_text(text))


def cjk_count(text: str) -> int:
    return len(_CJK_RE.findall(text or ""))


def orientation_score(text: str) -> dict[str, Any]:
    norm = normalized_ocr(text)
    hits: dict[str, int] = {}
    for keyword, weight in ORIENTATION_KEYWORDS.items():
        if keyword in norm:
            hits[keyword] = weight
    keyword_score = sum(hits.values())
    cj = cjk_count(norm)
    # 关键词是强证据；汉字总数只是弱证据，不能让乱码/旋转后的偶然单字占优。
    score = float(keyword_score) + min(cj, 500) * 0.14
    strong = sum(1 for w in hits.values() if w >= 10)
    return {
        "score": round(score, 2),
        "keyword_score": keyword_score,
        "strong_hits": strong,
        "cjk": cj,
        "chars": len(norm),
        "hits": sorted(hits),
    }


def title_evidence(text: str) -> dict[str, Any]:
    norm = normalized_ocr(text)
    head = norm[:110]
    patterns = {
        "decision": TITLE_DECISION,
        "notice": TITLE_NOTICE,
        "service": TITLE_SERVICE,
        "closing": TITLE_CLOSING,
        "catalog": TITLE_CATALOG,
        "investigation": TITLE_INVESTIGATION,
    }
    flags: dict[str, bool] = {}
    first_pos: dict[str, int] = {}
    for kind, pattern in patterns.items():
        area = head[:35] if kind == "catalog" else head
        match = pattern.search(area)
        flags[kind] = bool(match)
        if match:
            first_pos[kind] = match.start()
    # 文书类型看“开头最先出现的标题”。送达回证正文会写“文书名称：行政处罚
    # 决定书”，结案报告正文也会提到已送达决定书；这些提及不能盖过页首标题。
    page_type = "other"
    if first_pos:
        priority = {"decision": 0, "notice": 1, "service": 2, "closing": 3, "catalog": 4, "investigation": 5}
        page_type = min(first_pos, key=lambda k: (first_pos[k], priority[k]))
    return {"page_type": page_type, "flags": flags}


NUMBER_CATEGORIES = ("公罚", "水罚", "烟罚")
NUMBER_LABELS = sorted(
    (
        "行政处罚决定书文号",
        "行政处罚决定书编号",
        "行政处罚决定书案号",
        "处罚决定书文号",
        "行政处罚文号",
        "决定书文号",
        "决定书编号",
        "案件文号",
        "案件编号",
        "案卷编号",
        "行政处罚决定书",
        "行政处罚告知书",
        "送达回证",
        "送达回执",
        "结案报告",
        "立案报告",
        "询问笔录",
        "现场检查笔录",
        "卷内目录",
        "备考表",
        "文号",
        "编号",
        "案号",
    ),
    key=len,
    reverse=True,
)
_BAD_PREFIX_PARTS = (
    "决定",
    "机关",
    "根据",
    "应当",
    "依法",
    "作出",
    "查明",
    "当事人",
    "违法",
    "行为",
    "案件",
    "我局",
    "本机",
    "你",
    "我",
    "的",
)
_OPEN_BRACKETS = "[〔【（(［"
_CLOSE_BRACKETS = "]〕】）)］"
_TAIL_RE = re.compile(r"([\[〔【（(［]?)(20[0-9O]{2})([\]〕】）)］]?)([0-9O]{3,5})号")


def _prefix_before(text: str, pos: int) -> str | None:
    j = pos
    while j > 0 and "\u4e00" <= text[j - 1] <= "\u9fff" and pos - j < 40:
        j -= 1
    run = text[j:pos]
    if not run:
        return None
    # 取“最靠后结束”的标签/标题，剥掉它及其前面的标题文字，只留后面的机关简称。
    # 例：行政处罚决定书津河北卫公罚… → 津河北卫；结案报告文号津河北卫公罚… → 津河北卫。
    latest_end = -1
    for label in NUMBER_LABELS:
        at = run.rfind(label)
        if at >= 0:
            latest_end = max(latest_end, at + len(label))
    if latest_end >= 0:
        run = run[latest_end:]
    elif len(run) > 12:
        # 没有标签且前面的中文过长，通常混入了正文，不猜。
        return None
    if not run or len(run) > 12:
        return None
    if any(bad in run for bad in _BAD_PREFIX_PARTS):
        return None
    if not all("\u4e00" <= ch <= "\u9fff" for ch in run):
        return None
    return run


def extract_number_candidates(text: str) -> list[dict[str, Any]]:
    norm = normalized_ocr(text)
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for category in NUMBER_CATEGORIES:
        start = 0
        while True:
            idx = norm.find(category, start)
            if idx < 0:
                break
            start = idx + len(category)
            prefix = _prefix_before(norm, idx)
            if prefix is None:
                continue
            tail = norm[idx + len(category) :]
            match = _TAIL_RE.match(tail)
            if not match:
                continue
            opening, year_raw, closing, serial_raw = match.groups()
            if bool(opening) != bool(closing):
                # 括号单边缺失可由 OCR 造成，仍解析，但降到人工复核。
                ambiguous_brackets = True
            else:
                ambiguous_brackets = False
            year = year_raw.replace("O", "0")
            if not (2000 <= int(year) <= 2099):
                continue
            ambiguous_digits = "O" in serial_raw or "O" in year_raw
            serial = serial_raw.replace("O", "0")
            number = f"{prefix}{category}〔{year}〕{serial}号"
            if number in seen:
                for item in found:
                    if item["number"] == number:
                        item["ambiguous"] = item["ambiguous"] or ambiguous_digits or ambiguous_brackets
                continue
            seen.add(number)
            found.append(
                {
                    "number": number,
                    "prefix": prefix,
                    "category": category,
                    "year": year,
                    "serial": serial,
                    "serial_width": len(serial_raw),
                    "ambiguous": bool(ambiguous_digits or ambiguous_brackets),
                }
            )
    return found


def _page_type_from_text(norm: str) -> tuple[str, dict[str, bool]]:
    ev = title_evidence(norm)
    return ev["page_type"], ev["flags"]


def _direction_confidence(top: dict[str, Any], second: dict[str, Any]) -> tuple[bool, float]:
    best = float(top["score"])
    other = float(second["score"])
    margin = best - other
    strong = int(top["strong_hits"])
    confident = best >= 18.0 and margin >= max(6.0, best * 0.22) and (strong >= 1 or best >= 34.0)
    return confident, round(margin, 2)


def _choose_unified_target(auto_pages: list[dict[str, Any]]) -> int | None:
    """选整份案卷的统一目标角（绝对 /Rotate）。

    本分支约定：一份案卷所有页的扫描方向一致。以单页可靠文字页的绝对目标角
    投票，先比页数、再比得分总和；照片/签字/低文字页与单页读出相反方向的页
    一律跟随这个统一角。没有任何可靠文字页时返回 None，仍交人工。
    """
    if not auto_pages:
        return None
    tally: dict[int, list[float]] = {}
    for page in auto_pages:
        target = int(page["target_rotate"])
        item = tally.setdefault(target, [0.0, 0.0])
        item[0] += float(page.get("top_score") or 0.0)
        item[1] += 1.0
    return max(tally, key=lambda angle: (tally[angle][1], tally[angle][0], -angle))


def evaluate_page(ocr_page: dict[str, Any], raw_rotate: int, stats: dict[str, Any]) -> dict[str, Any]:
    raw_rotate = int(raw_rotate) % 360
    scores: dict[int, dict[str, Any]] = {}
    texts: dict[int, str] = {}
    for angle in ANGLES:
        text = str((ocr_page.get("ocr") or {}).get(str(angle), ""))
        texts[angle] = text
        scores[angle] = orientation_score(text)
    ordered = sorted(ANGLES, key=lambda a: (-float(scores[a]["score"]), a))
    top_angle, second_angle = ordered[0], ordered[1]
    top, second = scores[top_angle], scores[second_angle]
    confident, margin = _direction_confidence(top, second)
    max_chars = max(int(s["chars"]) for s in scores.values())
    blank_strong = bool(stats.get("blank_strong")) and max_chars <= 2
    page: dict[str, Any] = {
        "page_no": int(ocr_page.get("page", 0)),
        "raw_rotate": raw_rotate,
        "width": ocr_page.get("width"),
        "height": ocr_page.get("height"),
        "top_angle": int(top_angle),
        "top_score": top["score"],
        "second_angle": int(second_angle),
        "second_score": second["score"],
        "margin": margin,
        "top_chars": int(top["chars"]),
        "max_chars": max_chars,
        "top_cjk": int(top["cjk"]),
        "top_keywords": top["hits"],
        "stats": stats,
        "blank_strong": blank_strong,
    }
    if blank_strong:
        page.update(
            {
                "kind": "blank",
                "direction_status": "blank",
                "correction": 0,
                "target_rotate": raw_rotate,
                "target_angle_upright": raw_rotate,
                "page_type": "blank",
                "page_flags": {},
                "_text": "",
            }
        )
    elif confident:
        correction = int(top_angle)
        target = (raw_rotate + correction) % 360
        chosen = normalized_ocr(texts[top_angle])
        ptype, flags = _page_type_from_text(chosen)
        page.update(
            {
                "kind": "text" if top["chars"] >= 6 else "low_text",
                "direction_status": "auto",
                "correction": correction,
                "target_rotate": target,
                "target_angle_upright": target,
                "page_type": ptype,
                "page_flags": flags,
                "_text": chosen,
                "_texts": {a: normalized_ocr(texts[a]) for a in ANGLES},
            }
        )
    else:
        # 不凭微弱的 top 分数直接转；先留待同批一致方向推断或人工点选。
        page.update(
            {
                "kind": "photo_like" if top["chars"] <= 12 else "unclear_text",
                "direction_status": "unknown",
                "correction": None,
                "target_rotate": None,
                "target_angle_upright": None,
                "page_type": "unknown",
                "page_flags": {},
                "_text": "",
                "_texts": {a: normalized_ocr(texts[a]) for a in ANGLES},
            }
        )
    return page


def analyze_ocr(
    ocr_data: dict[str, Any],
    raw_rotations: list[int],
    stats_pages: list[dict[str, Any]],
) -> dict[str, Any]:
    pages_data = ocr_data.get("pages") or []
    if len(pages_data) != len(raw_rotations) or len(stats_pages) != len(raw_rotations):
        raise ValueError("page count mismatch")
    pages = [
        evaluate_page(pages_data[i], raw_rotations[i], stats_pages[i]) for i in range(len(raw_rotations))
    ]
    total = len(pages)
    blank_pages = [p for p in pages if p["kind"] == "blank"]
    nonblank = [p for p in pages if p["kind"] != "blank"]
    details: dict[str, Any] = {}

    if len(blank_pages) == total:
        for page in pages:
            page["target_rotate"] = page["raw_rotate"]
        return {
            "classification": "blank_auto",
            "reason_code": "whole_blank",
            "message": "整份为空白（系统 OCR 与灰度像素双重证据；原件已隔离）",
            "pages": pages,
            "target_rotations": [p["target_rotate"] for p in pages],
            "details": {"blank_pages": total, "page_count": total},
        }

    # 全卷统一方向：一份案卷所有页的扫描方向一致。先从单页可靠(auto)页里选
    # 页数最多的目标角作整卷统一角（同票再比得分总和）；照片/签字/低文字页与
    # 单页读出相反方向的页都跟随。没有任何可靠文字页时才交人工。
    auto_pages = [p for p in nonblank if p["direction_status"] == "auto"]
    unified_target = _choose_unified_target(auto_pages)
    if unified_target is None:
        unresolved = [p["page_no"] for p in nonblank]
        for page in nonblank:
            page["_resolved_upright_text"] = page.get("_texts", {}).get(page["top_angle"], "")
        return {
            "classification": "needs_review",
            "reason_code": "direction_uncertain",
            "message": "整份没有可靠文字页可确认统一方向，请人工选择方向",
            "pages": pages,
            "target_rotations": [p.get("target_rotate") for p in pages],
            "details": {"unresolved_pages": unresolved, "page_count": total},
        }

    unified_pages: list[int] = []
    overridden_pages: list[int] = []
    for page in nonblank:
        correction = (unified_target - int(page["raw_rotate"])) % 360
        if page["direction_status"] == "auto" and int(page["target_rotate"]) == unified_target:
            continue
        texts = page.get("_texts") or {}
        chosen = str(texts.get(correction, ""))
        ptype, flags = _page_type_from_text(chosen)
        if ptype == "other" and page.get("kind") in ("photo_like", "unclear_text"):
            ptype = "photo"
        page.update(
            {
                "direction_status": "unified",
                "correction": correction,
                "target_rotate": unified_target,
                "target_angle_upright": unified_target,
                "page_type": ptype,
                "page_flags": flags,
                "_text": chosen,
            }
        )
        if int(page.get("top_angle") or 0) != correction:
            # 统一角上的证据取代单页原最佳角，供可靠性与成品复读阈值使用。
            page["_own_top_angle"] = page.get("top_angle")
            page["_own_top_score"] = page.get("top_score")
            evidence = orientation_score(chosen) if chosen else {"score": 0.0, "cjk": 0, "chars": 0}
            page["top_angle"] = correction
            page["top_score"] = evidence["score"]
            page["top_cjk"] = evidence["cjk"]
            page["top_chars"] = evidence["chars"]
        overridden_pages.append(int(page["page_no"]))
        unified_pages.append(int(page["page_no"]))

    # 到这里全部非空白页已有确定方向；去掉仅内部使用的 OCR 文本再输出。
    blank_keep = [p["page_no"] for p in pages if p["kind"] == "blank"]
    stage_types: list[str] = []
    for page in pages:
        if page.get("page_type") not in ("blank", "photo", "other", "unknown", None):
            stage_types.append(page["page_type"])
    details["stage_pages"] = {
        k: [p["page_no"] for p in pages if p.get("page_type") == k]
        for k in ("investigation", "notice", "decision", "service", "closing", "catalog")
    }
    details["blank_kept_pages"] = blank_keep
    details["inferred_direction_pages"] = unified_pages
    details["unified_direction"] = {
        "target_rotate": unified_target,
        "source_pages": [
            p["page_no"] for p in auto_pages if int(p.get("target_rotate")) == unified_target
        ],
        "applied_pages": unified_pages,
        "overridden_pages": overridden_pages,
    }

    has_decision = bool(details["stage_pages"]["decision"])
    has_notice = bool(details["stage_pages"]["notice"])
    has_service = bool(details["stage_pages"]["service"])
    has_closing = bool(details["stage_pages"]["closing"])
    has_investigation = bool(details["stage_pages"]["investigation"])
    has_catalog = bool(details["stage_pages"]["catalog"])
    reliable_all = all(
        p["direction_status"] in ("auto", "inferred", "unified")
        and float(p["top_score"]) >= 18.0
        and int(p["top_cjk"]) >= 8
        for p in nonblank
    )

    if not has_decision:
        later = has_notice or has_service or has_closing
        if has_investigation and not later and total >= 2 and reliable_all:
            return {
                "classification": "incomplete_auto",
                "reason_code": "missing_decision_clear",
                "message": "整份有调查材料但无决定书，也没发现告知/送达/结案，按明显残缺隔离",
                "pages": pages,
                "target_rotations": [p["target_rotate"] for p in pages],
                "details": details,
            }
        if not later and total >= 2:
            reason = "incomplete_uncertain"
            message = "未识别到决定书，但材料不足以认定整份残缺，请人工判断"
        else:
            reason = "missing_decision"
            message = "材料中有后续文书但未识别到行政处罚决定书，请人工复核是否缺页或识别失败"
        return {
            "classification": "needs_review",
            "reason_code": reason,
            "message": message,
            "pages": pages,
            "target_rotations": [p["target_rotate"] for p in pages],
            "details": details,
        }

    # 完整件：只认正文“行政处罚决定书”页上的文号。
    decision_pages = [p for p in pages if p.get("page_type") == "decision"]
    number_found: dict[str, dict[str, Any]] = {}
    for page in decision_pages:
        for cand in extract_number_candidates(page.get("_text", "")):
            cand = dict(cand)
            cand["sources"] = [f"决定书 p{page['page_no']}"]
            number_found.setdefault(cand["number"], cand)
    if not number_found:
        return {
            "classification": "needs_review",
            "reason_code": "no_decision_number",
            "message": "发现行政处罚决定书，但未可靠提取到文号，请人工核对文号和机关简称",
            "pages": pages,
            "target_rotations": [p["target_rotate"] for p in pages],
            "details": details,
        }
    if len(number_found) > 1:
        return {
            "classification": "needs_review",
            "reason_code": "multiple_decision_numbers",
            "message": "不同决定书页出现相互矛盾的文号，请人工核对",
            "pages": pages,
            "target_rotations": [p["target_rotate"] for p in pages],
            "details": {**details, "distinct_decision_numbers": len(number_found)},
        }
    candidate = next(iter(number_found.values()))
    target = candidate["number"]
    if candidate.get("ambiguous"):
        return {
            "classification": "needs_review",
            "reason_code": "number_ocr_ambiguous",
            "message": "文号含 OCR 易混字符或括号残缺，请对照高清页确认后人工处理",
            "pages": pages,
            "target_rotations": [p["target_rotate"] for p in pages],
            "details": {**details, "candidate_number": target},
        }

    support: list[dict[str, Any]] = []
    conflicts: list[str] = []
    sources = sorted(
        {s for c in number_found.values() for s in c.get("sources", [])}
    )
    for page in pages:
        if page.get("page_type") not in ("service", "closing", "catalog"):
            continue
        nums = {c["number"] for c in extract_number_candidates(page.get("_text", ""))}
        role = page["page_type"]
        if target in nums:
            support.append({"page_no": page["page_no"], "role": role})
            sources.append(f"{role} p{page['page_no']}")
        elif nums:
            conflicts.append(f"{role} p{page['page_no']}")
    details["support_pages"] = support
    details["corroboration_count"] = 1 + len(support)
    details["number_sources"] = sources
    if conflicts:
        return {
            "classification": "needs_review",
            "reason_code": "corroboration_conflict",
            "message": "目录/送达/结案上的文号与决定书不一致，请人工核对后再改名",
            "pages": pages,
            "target_rotations": [p["target_rotate"] for p in pages],
            "details": {**details, "conflict_pages": conflicts},
        }
    if len(support) < 2:
        return {
            "classification": "needs_review",
            "reason_code": "insufficient_corroboration",
            "message": "正文文号尚未取得至少三处独立互证，请人工核对目录/送达/结案材料",
            "pages": pages,
            "target_rotations": [p["target_rotate"] for p in pages],
            "details": details,
        }
    # 完整件的中间空白页保留；若只有空白页导致材料异常，交人工。
    if len(nonblank) < 2:
        return {
            "classification": "needs_review",
            "reason_code": "insufficient_material",
            "message": "除空白页外材料过少，无法完成独立互证，请人工复核",
            "pages": pages,
            "target_rotations": [p["target_rotate"] for p in pages],
            "details": details,
        }
    return {
        "classification": "ready",
        "reason_code": "complete_confident",
        "message": "正文文号取得三处独立互证，方向已确认",
        "pages": pages,
        "target_rotations": [p["target_rotate"] for p in pages],
        "target_name": f"{target}.pdf",
        "number": candidate,
        "details": details,
    }


def public_pages(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """去掉内存里的 OCR 文本与候选全文，只留白名单结论。"""
    result = []
    for page in pages:
        result.append({k: v for k, v in page.items() if not k.startswith("_")})
    return result
