"""把 PyInstaller 生成的目录压成可分发的绿色 zip（UTF-8 文件名）。"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path


def main() -> int:
    dist = Path(sys.argv[1]).resolve()
    app_name = sys.argv[2]
    if len(sys.argv) > 3:
        version = sys.argv[3]
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
        from case_scan import __version__ as version
    folder = dist / app_name
    if not folder.is_dir():
        raise SystemExit(f"未找到构建目录：{folder}")
    target = dist / f"{app_name}-v{version}-win64.zip"
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=7) as zf:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                arc = str(Path(app_name) / path.relative_to(folder)).replace("\\", "/")
                zf.write(path, arc)
    print(f"绿色压缩包已生成：{target}（{target.stat().st_size / 1024 / 1024:.1f} MB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
