"""把随绿色包分发的第三方组件许可说明收集到发布目录（只读本机已装包）。"""

from __future__ import annotations

import importlib.metadata as meta
import re
import shutil
import sys
from pathlib import Path


COMPONENTS = [
    ("pypdf", "pypdf：读取、写入和校验 PDF"),
    ("pillow", "Pillow：内存中的扫描页图像处理"),
    ("numpy", "NumPy：图像像素与灰度统计"),
    ("pyinstaller", "PyInstaller：把 Python 程序打成独立可执行目录"),
    ("pyinstaller-hooks-contrib", "PyInstaller 钩子集合（构建期）"),
    ("altgraph", "PyInstaller 的图结构依赖（构建期）"),
    ("pefile", "PyInstaller 的 PE 文件解析依赖（构建期）"),
    ("pywin32-ctypes", "PyInstaller 的 Windows 接口依赖（构建期）"),
    ("packaging", "PyInstaller 的版本解析依赖（构建期）"),
    ("setuptools", "PyInstaller 的打包辅助依赖（构建期）"),
]


def _safe(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text).strip("_")[:80]


def _copy_license_files(dist: meta.Distribution, folder: Path, slug: str) -> list[str]:
    copied: list[str] = []
    for file in dist.files or []:
        lower = str(file).lower().replace("\\", "/")
        leaf = Path(lower).name
        if not any(key in lower for key in ("license", "copying", "notice", "authors")):
            continue
        if leaf.endswith((".py", ".pyc", ".pyi")) or not any(
            leaf.endswith(ext) for ext in (".txt", ".md", ".rst", "")
        ):
            continue
        try:
            source = Path(dist.locate_file(file))
            if not source.is_file() or source.stat().st_size > 2_000_000:
                continue
            target = folder / f"{slug}__{_safe(leaf) or 'LICENSE'}"
            shutil.copyfile(source, target)
            copied.append(target.name)
        except OSError:
            continue
    return copied


def main() -> int:
    out = Path(sys.argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    lines = [
        "案卷扫描本地版 · 第三方组件许可说明",
        "=" * 48,
        "",
        "本程序的业务代码调用以下第三方组件；各组件版权与许可归其作者所有。",
        "完整许可原文（若组件元数据附带）保存在本目录的许可正文文件中。",
        "Python 解释器与 Tcl/Tk 的许可也一并附上。",
        "",
    ]
    for name, role in COMPONENTS:
        try:
            dist = meta.distribution(name)
        except meta.PackageNotFoundError:
            continue
        print_name = dist.metadata.get("Name") or name
        version = dist.version
        slug = _safe(print_name.lower())
        lines += [f"【{print_name} {version}】", f"用途：{role}"]
        license_expr = dist.metadata.get("License-Expression") or dist.metadata.get("License") or ""
        if license_expr and len(license_expr) < 300:
            lines.append(f"许可：{license_expr.strip()}")
        classifiers = [c for c in (dist.metadata.get_all("Classifier") or []) if c.startswith("License")]
        for c in classifiers:
            lines.append(f"分类：{c.split('::')[-1].strip()}")
        home = dist.metadata.get("Home-page") or dist.metadata.get("Project-URL") or ""
        if home:
            lines.append(f"项目主页：{home.strip()[:200]}")
        copied = _copy_license_files(dist, out, slug)
        if copied:
            lines.append("随附许可原文：" + "、".join(copied))
        lines.append("")

    prefix = Path(sys.base_prefix)
    python_lic = prefix / "LICENSE.txt"
    if python_lic.is_file():
        shutil.copyfile(python_lic, out / "Python__LICENSE.txt")
        lines += ["【Python 3.12】", "许可原文：Python__LICENSE.txt", ""]
    tcl_dir = prefix / "tcl"
    for candidate in sorted(tcl_dir.glob("*/license.terms")) if tcl_dir.is_dir() else []:
        shutil.copyfile(candidate, out / f"{_safe(candidate.parent.name)}__license.terms.txt")
        lines += [f"【{candidate.parent.name}】", f"许可原文：{_safe(candidate.parent.name)}__license.terms.txt", ""]

    (out / "第三方组件清单.txt").write_text("\n".join(lines), encoding="utf-8-sig")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
