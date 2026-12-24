"""PDF 方向读取、无损旋转暂存与写后校验。只用 pypdf，不联网。"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NameObject, StreamObject


class PdfOperationError(RuntimeError):
    pass


def _open_reader(path: Path) -> PdfReader:
    try:
        reader = PdfReader(str(path), strict=False)
        if reader.is_encrypted:
            try:
                result = reader.decrypt("")
            except Exception as exc:
                raise PdfOperationError("PDF 已加密，无法本地读取") from exc
            if not result:
                raise PdfOperationError("PDF 已加密，无法本地读取")
        if len(reader.pages) < 1:
            raise PdfOperationError("PDF 没有可读页面")
        return reader
    except PdfOperationError:
        raise
    except Exception as exc:
        raise PdfOperationError("PDF 结构无法读取") from exc


def inspect_pdf(path: Path) -> dict[str, Any]:
    reader = _open_reader(path)
    try:
        rotations = [int(page.rotation) % 360 for page in reader.pages]
        return {"page_count": len(reader.pages), "raw_rotations": rotations}
    except Exception as exc:
        raise PdfOperationError("读取 PDF 页面方向失败") from exc


def _hash_stream(stream: Any) -> str:
    data = stream.get_data()
    return hashlib.sha256(data).hexdigest()


def _resource_evidence(resources: Any, active: set[int] | None = None) -> list[tuple[str, str]]:
    """列出每页资源里图像/表单流的 (子类型, 解码流 SHA-256)，递归嵌套表单。"""
    if active is None:
        active = set()
    if resources is None:
        return []
    try:
        resources = resources.get_object() if hasattr(resources, "get_object") else resources
        if not isinstance(resources, dict):
            return []
        xobjects = resources.get("/XObject")
        if xobjects is None:
            return []
        xobjects = xobjects.get_object() if hasattr(xobjects, "get_object") else xobjects
        if not isinstance(xobjects, (dict, ArrayObject)):
            return []
        items = xobjects.items() if isinstance(xobjects, dict) else enumerate(xobjects)
        result: list[tuple[str, str]] = []
        for _name, raw_ref in items:
            ref_id = id(raw_ref) if isinstance(raw_ref, IndirectObject) else None
            if ref_id is not None and ref_id in active:
                continue
            obj = raw_ref.get_object() if hasattr(raw_ref, "get_object") else raw_ref
            if not isinstance(obj, StreamObject):
                continue
            subtype = str(obj.get("/Subtype", ""))
            if subtype not in ("/Image", "/Form"):
                continue
            if ref_id is not None:
                active.add(ref_id)
            try:
                result.append((subtype, _hash_stream(obj)))
                if subtype == "/Form":
                    result.extend(_resource_evidence(obj.get("/Resources"), active))
            finally:
                if ref_id is not None:
                    active.discard(ref_id)
        return result
    except Exception as exc:
        raise PdfOperationError("读取 PDF 图像/表单流失败") from exc


def _box(value: Any) -> list[float]:
    try:
        return [float(x) for x in value]
    except Exception as exc:
        raise PdfOperationError("PDF 页面框无法读取") from exc


def page_fingerprint(page: Any) -> dict[str, Any]:
    contents = page.get_contents()
    content_hash = hashlib.sha256(contents.get_data() if contents is not None else b"").hexdigest()
    return {
        "media_box": _box(page.mediabox),
        "crop_box": _box(page.cropbox),
        "content_sha256": content_hash,
        "xobjects": _resource_evidence(page.get("/Resources")),
    }


def verify_lossless_rotation(original: Path, staged: Path, targets: list[int]) -> dict[str, Any]:
    """逐页校验几何框、内容流、图像/表单流和绝对 /Rotate。"""
    before = _open_reader(original)
    after = _open_reader(staged)
    if len(before.pages) != len(after.pages) or len(targets) != len(after.pages):
        raise PdfOperationError("页数与计划不一致")
    image_count = 0
    form_count = 0
    for index, (old_page, new_page) in enumerate(zip(before.pages, after.pages)):
        expected = int(targets[index]) % 360
        if expected not in (0, 90, 180, 270):
            raise PdfOperationError("目标方向角度非法")
        fp_old = page_fingerprint(old_page)
        fp_new = page_fingerprint(new_page)
        if fp_old["media_box"] != fp_new["media_box"]:
            raise PdfOperationError(f"第 {index + 1} 页 MediaBox 变化")
        if fp_old["crop_box"] != fp_new["crop_box"]:
            raise PdfOperationError(f"第 {index + 1} 页 CropBox 变化")
        if fp_old["content_sha256"] != fp_new["content_sha256"]:
            raise PdfOperationError(f"第 {index + 1} 页内容流变化")
        if fp_old["xobjects"] != fp_new["xobjects"]:
            raise PdfOperationError(f"第 {index + 1} 页图像/表单流变化")
        if int(new_page.rotation) % 360 != expected:
            raise PdfOperationError(f"第 {index + 1} 页最终方向不符")
        image_count += sum(1 for kind, _ in fp_new["xobjects"] if kind == "/Image")
        form_count += sum(1 for kind, _ in fp_new["xobjects"] if kind == "/Form")
    return {
        "ok": True,
        "pages": len(targets),
        "image_streams": image_count,
        "form_streams": form_count,
    }


def write_rotated_pdf(original: Path, staged: Path, targets: list[int]) -> dict[str, Any]:
    reader = _open_reader(original)
    if len(reader.pages) != len(targets):
        raise PdfOperationError("旋转计划页数不符")
    staged.parent.mkdir(parents=True, exist_ok=True)
    try:
        writer = PdfWriter(clone_from=reader)
        for page, target in zip(writer.pages, targets):
            page.rotation = int(target) % 360
        with open(staged, "wb") as handle:
            writer.write(handle)
            handle.flush()
            try:
                import os

                os.fsync(handle.fileno())
            except OSError:
                pass
    except PdfOperationError:
        raise
    except Exception as exc:
        raise PdfOperationError("写入旋转暂存 PDF 失败") from exc
    return verify_lossless_rotation(original, staged, targets)
