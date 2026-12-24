"""调用 Windows 自带 OCR/PDF 渲染桥。原始 OCR 只留在本地隐藏缓存。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Iterable

from .util import atomic_write_json, sha256_file


class OcrError(RuntimeError):
    pass


BRIDGE_VERSION = "5"
OCR_SCALE = 1.6
OCR_LANGUAGE = "zh-Hans-CN"


def _bridge_path() -> Path:
    here = Path(__file__).resolve().parent
    candidate = here / "ocr_bridge.ps1"
    if candidate.is_file():
        return candidate
    # PyInstaller 数据目录兜底
    base = Path(getattr(sys, "_MEIPASS", here))
    candidate = base / "case_scan" / "ocr_bridge.ps1"
    if candidate.is_file():
        return candidate
    candidate = base / "ocr_bridge.ps1"
    if candidate.is_file():
        return candidate
    raise OcrError("OCR 桥接脚本缺失，请重新解压完整绿色包")


def _powershell() -> str:
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    candidate = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(candidate) if candidate.is_file() else "powershell.exe"


def ocr_cache_path(workspace: Path, pdf_sha: str) -> Path:
    return workspace / "cache" / "ocr" / f"{pdf_sha}_{BRIDGE_VERSION}.json"


def previews_dir(workspace: Path, pdf_sha: str) -> Path:
    return workspace / "cache" / "previews" / pdf_sha


def run_bridge(
    pdf_path: Path,
    out_json: Path,
    preview_dir: Path | None = None,
    *,
    rotations: Iterable[int] = (0, 90, 180, 270),
    scale: float = OCR_SCALE,
    timeout: float | None = None,
    creationflags: int | None = None,
) -> dict:
    """执行本地桥并读 JSON。

    Windows PowerShell 5.1 的 WinRT 对象在进程收尾时可能返回异常退出码，但 JSON
    已完整原子写入；因此以 JSON 的 ok/error/pages 为准，不只看退出码。
    """
    out_json.parent.mkdir(parents=True, exist_ok=True)
    log_path = out_json.with_suffix(".log")
    args = [
        _powershell(),
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(_bridge_path()),
        "-Path",
        str(pdf_path),
        "-OutJson",
        str(out_json),
        "-Scale",
        str(scale),
        "-Language",
        OCR_LANGUAGE,
    ]
    if preview_dir is not None:
        preview_dir.mkdir(parents=True, exist_ok=True)
        args += ["-PreviewDir", str(preview_dir)]
    rotation_list = [int(x) for x in rotations if int(x) in (0, 90, 180, 270)]
    if rotation_list != [0, 90, 180, 270]:
        args += ["-Rotations", ",".join(str(x) for x in rotation_list)]
    if creationflags is None:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        with open(log_path, "wb") as log_handle:
            completed = subprocess.run(
                args,
                stdin=subprocess.DEVNULL,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                creationflags=creationflags,
                check=False,
            )
    except subprocess.TimeoutExpired as exc:
        raise OcrError("OCR 超时") from exc
    except OSError as exc:
        raise OcrError("无法启动系统本地 OCR") from exc
    if not out_json.is_file():
        raise OcrError(f"OCR 未生成结果（退出码 {completed.returncode}）")
    try:
        data = json.loads(out_json.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise OcrError("OCR 结果文件损坏") from exc
    if not isinstance(data, dict) or not data.get("ok"):
        message = str(data.get("error", ""))[:160] if isinstance(data, dict) else ""
        raise OcrError("系统 OCR 失败" + (f"：{message}" if message else ""))
    pages = data.get("pages")
    if not isinstance(pages, list) or not pages:
        raise OcrError("系统 OCR 未返回任何页面")
    return data


def analyze_pdf(workspace: Path, pdf_path: Path, pdf_sha: str | None = None) -> tuple[dict, Path]:
    """返回 (ocr结果, 原始缓存路径)。同哈希结果复用，不重跑。"""
    if pdf_sha is None:
        pdf_sha = sha256_file(pdf_path)
    cache = ocr_cache_path(workspace, pdf_sha)
    preview_dir = previews_dir(workspace, pdf_sha)
    if cache.is_file():
        try:
            cached = json.loads(cache.read_text(encoding="utf-8-sig"))
            if cached.get("ok") and cached.get("bridge_version") == BRIDGE_VERSION and cached.get("pages"):
                return cached, cache
        except (OSError, ValueError):
            pass
    # 先写工作区内的临时 out，成功后原子转正；preview 目录保持固定便于界面引用。
    temp_out = workspace / "cache" / "ocr" / f"{pdf_sha}_{BRIDGE_VERSION}.working.json"
    if temp_out.exists():
        temp_out.unlink()
    data = run_bridge(pdf_path, temp_out, preview_dir=preview_dir, rotations=(0, 90, 180, 270))
    data["bridge_version"] = BRIDGE_VERSION
    data["scale"] = OCR_SCALE
    data["language"] = OCR_LANGUAGE
    atomic_write_json(cache, data)
    try:
        temp_out.unlink()
        temp_out.with_suffix(".log").unlink(missing_ok=True)
    except OSError:
        pass
    return data, cache


def verify_rendered(workspace: Path, staged_path: Path, tag: str) -> dict:
    """对暂存成品按 PDF 自身显示方向 OCR（不再软件旋转）。"""
    out_dir = workspace / "cache" / "verify"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_json = out_dir / f"{tag}.json"
    data = run_bridge(staged_path, out_json, preview_dir=None, rotations=(0,), scale=OCR_SCALE)
    return data
