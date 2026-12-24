"""生成纯虚构的合成案卷 PDF，只用于本机测试。

不含任何真实姓名、单位、案卷或业务数据；生成物位于 _work/，默认被 gitignore。
"""

from __future__ import annotations

import io
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter


A4 = (1240, 1754)
FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
]


def _font(size: int) -> ImageFont.FreeTypeFont:
    for candidate in FONT_CANDIDATES:
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size)
    raise RuntimeError("找不到可用的中文系统字体")


def text_page(lines: list[str], *, title: bool = False) -> Image.Image:
    im = Image.new("RGB", A4, "white")
    draw = ImageDraw.Draw(im)
    y = 150
    for i, line in enumerate(lines):
        if i == 0 and title:
            size = 64
            x = 190
            y += 30
        else:
            size = 40
            x = 110
        font = _font(size)
        draw.text((x, y), line, font=font, fill=(12, 12, 12))
        y += int(size * 1.72)
    return im


def photo_page(seed: int = 0) -> Image.Image:
    im = Image.new("RGB", A4, (150, 158, 165))
    draw = ImageDraw.Draw(im)
    for y in range(0, A4[1], 8):
        shade = int(85 + 110 * (0.5 + 0.5 * math.sin((y + seed * 31) / 120)))
        draw.rectangle((0, y, A4[0], y + 8), fill=(shade, shade + 6, shade + 12))
    draw.rounded_rectangle((220, 330, 1020, 980), radius=60, fill=(185, 190, 194))
    draw.ellipse((350, 500, 890, 1040), fill=(70 + seed * 20, 82, 96))
    draw.rectangle((140, 1180, 1100, 1510), fill=(120, 127, 133))
    # 仅几何图案和灰度渐变，不含文字。
    return im


def blank_page() -> Image.Image:
    return Image.new("RGB", A4, "white")


def _rotate_cw(im: Image.Image, degrees: int) -> Image.Image:
    degrees %= 360
    if degrees == 0:
        return im
    # Pillow 正角度为逆时针，转 -degrees 即顺时针。
    return im.rotate(-degrees, expand=True, fillcolor="white")


def save_with_rotations(pages: list[tuple[Image.Image, int, int]], output: Path) -> None:
    """pages: [(最终正向图 U, 目标绝对角度 T, PDF初始/Rotate R)]。

    PDF 的 /Rotate 是显示时顺时针旋转；据此反推底图，使成品显示为 U。
    """
    output.parent.mkdir(parents=True, exist_ok=True)
    buffers: list[io.BytesIO] = []
    for upright, target, initial_rotate in pages:
        target %= 360
        initial_rotate %= 360
        # 成品绝对 /Rotate=T 时，显示为 U 的底图需是把 U 逆时针转 T。
        base = _rotate_cw(upright, -target)
        buf = io.BytesIO()
        base.save(buf, format="PDF", resolution=150.0, save_all=False)
        buf.seek(0)
        buffers.append(buf)
    reader = PdfReader(buffers[0])
    writer = PdfWriter(clone_from=reader)
    for i in range(1, len(buffers)):
        writer.append(PdfReader(buffers[i]))
    # 原始扫描件的初始 /Rotate 是 R，所以未纠正前显示为 rotate_cw(U, R-T)；
    # 本程序软件扶正时只改 /Rotate，最终写到 T 后显示还原为 U。
    for page, (_, _target, initial_rotate) in zip(writer.pages, pages):
        page.rotation = initial_rotate % 360
    with open(output, "wb") as handle:
        writer.write(handle)


def case_pages(number: str, *, compact: bool = False) -> dict[str, list[str]]:
    prefix, tail = number.split("公罚", 1)
    canonical = f"{prefix}公罚{tail}"
    pages = {
        "catalog": ["卷内目录", "序号 文书名称 页码", "1 立案报告 1", "2 行政处罚决定书 2", "3 送达回证 3", "4 结案报告 4", f"文号：{canonical}"],
        "filing": ["立案报告", "案由：公共场所卫生管理", "当事人：示例公共场所（纯虚构）", "执法人员：示例甲、示例乙", "立案日期：2026年1月6日", "本机关于当日依法立案调查。"],
        "decision": ["行政处罚决定书", f"{canonical}", "当事人：示例公共场所（纯虚构）", "本机关依法开展检查并调查取证。", "经查明，违法事实清楚，证据确凿。", "依据有关规定，本机关决定给予行政处罚。", "罚款人民币壹仟元整。", "当事人可依法申请行政复议或提起行政诉讼。"],
        "service": ["送达回证", "文书名称：行政处罚决定书", f"文号：{canonical}", "受送达人：示例公共场所（纯虚构）", "送达方式：直接送达", "签收人签名：（示例）", "签收日期：2026年1月20日"],
        "closing": ["结案报告", "案由：公共场所卫生管理", f"文号：{canonical}", "本机关于2026年1月20日送达行政处罚决定书。", "当事人已履行处罚决定，本案现已结案。"],
        "inquiry": ["询问笔录", "询问时间：2026年1月8日", "询问地点：示例卫生监督机构", "被询问人：示例公共场所负责人（纯虚构）", "执法人员：示例甲、示例乙", "问：请说明有关情况。", "答：以上情况属实，本人核对无误。"],
        "notice": ["行政处罚告知书", "文号：津河北卫公罚告〔2026〕9001号", "当事人：示例公共场所（纯虚构）", "本机关依法告知拟作出的行政处罚内容。", "当事人可依法陈述和申辩。"],
    }
    if compact:
        return {k: [x for x in v if x][:4] for k, v in pages.items()}
    return pages


def build_suite(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    c1 = case_pages("津河北卫公罚〔2026〕0001号")
    save_with_rotations(
        [
            (text_page(c1["catalog"]), 0, 0),
            (text_page(c1["filing"], title=True), 0, 0),
            (text_page(c1["decision"], title=True), 0, 0),
            (text_page(c1["service"], title=True), 0, 0),
            (text_page(c1["closing"], title=True), 0, 0),
        ],
        root / "scan_0001.pdf",
    )

    c4 = case_pages("津河北卫公罚〔2026〕0004号")
    # 混合初始 /Rotate：文字页按各自方向识别；几何图案页靠同批一致方向推断。
    # 最终目标均为 0（正向），空白页中间保留原始 /Rotate。
    save_with_rotations(
        [
            (photo_page(1), 0, 90),
            (text_page(c4["catalog"]), 0, 270),
            (text_page(c4["filing"], title=True), 0, 180),
            (text_page(c4["decision"], title=True), 0, 0),
            (blank_page(), 180, 180),
            (text_page(c4["service"], title=True), 0, 90),
            (text_page(c4["closing"], title=True), 0, 270),
        ],
        root / "mixed_0004.pdf",
    )

    c3 = case_pages("津河北卫公罚〔2026〕0003号")
    save_with_rotations(
        [
            (text_page(c3["decision"], title=True), 0, 270),
            (text_page(c3["service"], title=True), 0, 90),
            (text_page(c3["closing"], title=True), 0, 180),
        ],
        root / "rotated_0003.pdf",
    )

    save_with_rotations([(blank_page(), 0, 0), (blank_page(), 0, 0)], root / "blank_doc.pdf")

    c_inc = case_pages("津河北卫公罚〔2026〕0099号")
    save_with_rotations(
        [(text_page(c_inc["filing"], title=True), 0, 0), (text_page(c_inc["inquiry"], title=True), 0, 0)],
        root / "incomplete_doc.pdf",
    )

    save_with_rotations([(photo_page(3), 0, 180)], root / "photo_only.pdf")

    c_low = case_pages("津河北卫公罚〔2026〕0098号")
    save_with_rotations(
        [(text_page(c_low["decision"], title=True), 0, 0), (text_page(c_low["notice"], title=True), 0, 0)],
        root / "low_corroboration.pdf",
    )

    c_notice = case_pages("津河北卫公罚〔2026〕0006号")
    save_with_rotations(
        [
            (text_page(c_notice["decision"], title=True), 0, 0),
            (text_page(c_notice["notice"], title=True), 0, 90),
            (text_page(c_notice["service"], title=True), 0, 270),
            (text_page(c_notice["closing"], title=True), 0, 180),
        ],
        root / "notice_with_support.pdf",
    )
    (root / "broken.pdf").write_bytes(b"not a real pdf")


if __name__ == "__main__":
    import sys

    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("_work/m1_suite")
    build_suite(target)
    print("synthetic-only", target)
