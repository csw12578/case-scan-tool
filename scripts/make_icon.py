"""生成应用图标（仅开发时运行一次，产物随源码入库）。"""

from pathlib import Path

from PIL import Image, ImageDraw


def main() -> None:
    out = Path(__file__).resolve().parents[1] / "src" / "case_scan" / "assets"
    out.mkdir(parents=True, exist_ok=True)
    s = 4
    size = 256 * s
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    def box(values: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
        return tuple(v * s for v in values)  # type: ignore[return-value]

    d.rounded_rectangle(box((12, 12, 244, 244)), radius=52 * s, fill="#0D5446")
    d.rounded_rectangle(box((12, 10, 240, 238)), radius=52 * s, fill="#146B5B")
    # 后面一份纸的阴影，前面一张是待整理的扫描件
    d.rounded_rectangle(box((71, 48, 193, 207)), radius=12 * s, fill="#0B4A3F")
    d.rounded_rectangle(box((62, 40, 185, 200)), radius=12 * s, fill="#F8F4E6")
    d.rounded_rectangle(box((86, 76, 160, 88)), radius=6 * s, fill="#146B5B")
    d.rounded_rectangle(box((86, 108, 148, 120)), radius=6 * s, fill="#8BB8A8")
    d.rounded_rectangle(box((86, 140, 137, 152)), radius=6 * s, fill="#8BB8A8")
    # 琥珀色小圆与深绿勾：把乱的修正为可确认的结果
    d.ellipse(box((135, 135, 220, 220)), fill="#E5B45A", outline="#0D5446", width=6 * s)
    d.line(box((155, 178, 169, 192)) + box((169, 192, 199, 160)), fill="#0D5446", width=11 * s, joint="curve")

    small = im.resize((256, 256), Image.Resampling.LANCZOS)
    small.save(out / "app.ico", format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    small.save(out / "app.png")
    print("icon written", out / "app.ico")


if __name__ == "__main__":
    main()
