"""扫描流水线：只读分析 → 计划 → 校验 → 事务写入 → 脱敏报告。"""

from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path
from typing import Any, Callable

from . import models
from .imaging import ImagingError, page_stats
from .ocr import BRIDGE_VERSION, OcrError, ocr_cache_path, previews_dir, verify_rendered
from .ocr import analyze_pdf
from .pdfops import PdfOperationError, inspect_pdf, write_rotated_pdf
from .rules import (
    analyze_ocr,
    extract_number_candidates,
    filename_number,
    normalized_ocr,
    orientation_score,
    public_pages,
    title_evidence,
)
from .store import Store
from .util import atomic_write_json, now_text, remove_tree_quiet, safe_relative, sha256_file


WORK_DIR_NAME = ".case_scan_work"


class EngineError(RuntimeError):
    pass


ProgressCallback = Callable[[dict[str, Any]], None]


class ScanEngine:
    def __init__(
        self,
        root: Path | str,
        progress: ProgressCallback | None = None,
        cancel_event: Any | None = None,
    ):
        self.root = Path(root).resolve()
        if not self.root.is_dir():
            raise EngineError("目标文件夹不存在")
        self.work = self.root / WORK_DIR_NAME
        self.store = Store(self.work / "state.sqlite3")
        self.progress = progress
        self.cancel_event = cancel_event
        self.run_id: str | None = None

    # ---------- 基础 ----------
    def _emit(self, kind: str, **payload: Any) -> None:
        if self.progress is not None:
            self.progress({"event": kind, **payload})

    def _cancelled(self) -> bool:
        return bool(self.cancel_event is not None and self.cancel_event.is_set())

    def _rel(self, rel: str) -> Path:
        return safe_relative(self.root, rel)

    def _review(self, doc_id: int, code: str, message: str, **extra: Any) -> None:
        self.store.update_doc(doc_id, status=models.NEEDS_REVIEW, reason_code=code, message=message, **extra)

    def _cleanup_ocr_cache(self, sha: str) -> None:
        """全文 OCR only lives for the duration of the analysis, never in state."""
        try:
            ocr_cache_path(self.work, sha).unlink(missing_ok=True)
            ocr_cache_path(self.work, sha).with_suffix(".log").unlink(missing_ok=True)
            (self.work / "cache" / "ocr" / f"{sha}_{BRIDGE_VERSION}.working.json").unlink(missing_ok=True)
        except OSError:
            pass

    def _cleanup_sensitive(self, sha: str, txid: str | None = None) -> None:
        self._cleanup_ocr_cache(sha)
        try:
            remove_tree_quiet(previews_dir(self.work, sha))
            if txid:
                (self.work / "cache" / "verify" / f"{txid}.json").unlink(missing_ok=True)
                (self.work / "cache" / "verify" / f"{txid}.log").unlink(missing_ok=True)
                (self.work / "staging" / f"{txid}.pdf").unlink(missing_ok=True)
        except OSError:
            pass

    # ---------- 入口 ----------
    def run(self) -> dict[str, Any]:
        self._recover_transactions()
        self._cleanup_orphan_artifacts()
        open_run = self.store.get_open_run()
        if open_run:
            self.run_id = str(open_run["id"])
        else:
            self.run_id = uuid.uuid4().hex[:12]
            self.store.create_run(self.run_id)
        self._inventory()
        # 阶段一：只读分析
        for doc in self.store.list_docs(self.run_id):
            if self._cancelled():
                break
            if doc["status"] == models.ANALYZING:
                self._analyze_doc(doc)
        # 阶段二：写入能自动确定的成品
        if not self._cancelled():
            self._commit_ready_docs()
        # 阶段三：隔离整份空白/明显残缺
        if not self._cancelled():
            for doc in self.store.list_docs(self.run_id):
                if self._cancelled():
                    break
                if doc["status"] in models.AUTO_QUARANTINE:
                    self._commit_quarantine(doc)
        report = self.build_report(self.run_id)
        if self._cancelled():
            self.store.finish_run(self.run_id, "paused", report)
        else:
            self.store.finish_run(self.run_id, "completed", report)
        self._emit("finished", run_id=self.run_id, summary=report["summary"])
        return report

    def _cleanup_orphan_artifacts(self) -> None:
        """Crash leftovers that never reached the journal (or OCR temp files).

        Transactions themselves are settled first by _recover_transactions;
        what remains in these three disposable directories is safe to drop.
        Manual-review previews are deliberately not touched here.
        """
        for rel in ("staging", "cache/verify", "cache/ocr"):
            folder = self.work / rel
            if not folder.is_dir():
                continue
            for path in folder.iterdir():
                if path.is_file() and not path.is_symlink():
                    try:
                        path.unlink()
                    except OSError:
                        pass

    def _inventory(self) -> None:
        assert self.run_id is not None
        existing = {(d["original_rel"], d["sha256"]): d for d in self.store.list_docs(self.run_id)}
        run_final = {
            (d["final_rel"], d["final_sha256"])
            for d in existing.values()
            if d["status"] in models.GOOD_STATUSES and d.get("final_rel")
        }
        candidates = sorted(
            [p for p in self.root.iterdir() if p.is_file() and not p.is_symlink() and p.suffix.lower() == ".pdf"],
            key=lambda p: p.name.casefold(),
        )
        for path in candidates:
            try:
                stat = path.stat()
                sha = sha256_file(path)
            except OSError:
                continue
            rel = path.name
            if (rel, sha) in run_final:
                continue
            if (rel, sha) in existing:
                continue
            known = self.store.find_known_final(rel, sha)
            fields: dict[str, Any] = {
                "original_rel": rel,
                "original_name": path.name,
                "sha256": sha,
                "size": int(stat.st_size),
                "mtime_ns": int(stat.st_mtime_ns),
            }
            if known is not None:
                fields.update(
                    {
                        "status": models.SKIPPED_KNOWN,
                        "page_count": known.get("page_count"),
                        "raw_rotations_json": known.get("raw_rotations_json"),
                        "target_rotations_json": known.get("target_rotations_json"),
                        "target_name": known.get("target_name"),
                        "category": known.get("category"),
                        "reason_code": "already_organized",
                        "message": "此前已整理并通过校验，本次跳过",
                        "number_prefix": known.get("number_prefix"),
                        "number_year": known.get("number_year"),
                        "number_serial": known.get("number_serial"),
                        "final_rel": rel,
                        "final_sha256": sha,
                        "details_json": {"already_organized": True},
                        "pages_json": [],
                    }
                )
            elif (kept := self.store.find_known_kept(rel, sha)) is not None:
                # The operator explicitly chose to keep this original after
                # quarantine. A fresh scan must not take it away again.
                fields.update(
                    {
                        "status": models.RESOLVED_KEPT,
                        "page_count": kept.get("page_count"),
                        "reason_code": "user_kept",
                        "message": "操作人已选择保留这份原件，程序不再自动整理或隔离",
                        "details_json": {"user_kept": True},
                        "pages_json": [],
                    }
                )
            else:
                fields["status"] = models.ANALYZING
            self.store.insert_doc(self.run_id, **fields)

        # Quarantine items are still waiting for a human decision. Carry them
        # into a new run so adding more PDFs never hides an earlier isolated
        # file from the restore / purge controls. No OCR or copy is needed:
        # the original bytes stay in quarantine and are hash-checked here.
        existing_q = {
            str(d.get("quarantine_rel"))
            for d in existing.values()
            if d.get("quarantine_rel") and d.get("status") == models.QUARANTINED
        }
        for old in self.store.list_active_quarantined():
            qrel = str(old.get("quarantine_rel") or "")
            if not qrel or qrel in existing_q:
                continue
            try:
                qpath = self._rel(qrel)
                if not qpath.is_file() or qpath.is_symlink():
                    continue
                if sha256_file(qpath) != old["sha256"]:
                    continue
                stat = qpath.stat()
            except (OSError, ValueError):
                continue
            self.store.insert_doc(
                self.run_id,
                original_rel=old["original_rel"],
                original_name=old["original_name"],
                sha256=old["sha256"],
                size=int(old.get("size") or stat.st_size),
                mtime_ns=int(old.get("mtime_ns") or stat.st_mtime_ns),
                status=models.QUARANTINED,
                page_count=old.get("page_count"),
                reason_code=old.get("reason_code"),
                message=old.get("message") or "",
                quarantine_rel=qrel,
                details_json={"carried_over": True},
                pages_json=[],
            )

    # ---------- 分析 ----------
    def _analyze_doc(self, doc: dict[str, Any]) -> None:
        assert self.run_id is not None
        doc_id = int(doc["id"])
        source = self._rel(doc["original_rel"])
        self._emit("doc_started", doc_id=doc_id)
        if not source.is_file():
            self._review(doc_id, "source_missing", "分析前原文件已不在")
            return
        if sha256_file(source) != doc["sha256"]:
            self._review(doc_id, "source_changed", "原文件在分析前发生变化")
            return
        try:
            info = inspect_pdf(source)
        except PdfOperationError:
            self._review(doc_id, "pdf_unreadable", "PDF 无法读取或已加密")
            return
        self.store.update_doc(
            doc_id,
            page_count=info["page_count"],
            raw_rotations_json=info["raw_rotations"],
            analysis_key=f"{doc['sha256']}:{BRIDGE_VERSION}",
        )
        doc["page_count"] = info["page_count"]
        doc["raw_rotations_json"] = info["raw_rotations"]
        try:
            ocr_data, _cache = analyze_pdf(self.work, source, doc["sha256"])
            preview_dir = previews_dir(self.work, doc["sha256"])
            stats: list[dict[str, Any]] = []
            for i in range(info["page_count"]):
                stats.append(page_stats(preview_dir / f"page_{i + 1:04d}.png"))
            if len(ocr_data.get("pages") or []) != info["page_count"]:
                raise OcrError("OCR 页数与 PDF 不一致")
            analysis = analyze_ocr(ocr_data, info["raw_rotations"], stats)
        except (OcrError, ImagingError, ValueError):
            # A failed OCR attempt has no manual preview value; remove images
            # and any partial/full cache immediately.
            self._cleanup_sensitive(doc["sha256"])
            self._review(doc_id, "ocr_failed", "本机 OCR 未成功完成，原文件未改动")
            return
        pages = public_pages(analysis["pages"])
        status = analysis["classification"]
        fields: dict[str, Any] = {
            "status": status,
            "reason_code": analysis["reason_code"],
            "message": analysis["message"],
            "pages_json": pages,
            "details_json": analysis.get("details") or {},
            "target_rotations_json": analysis.get("target_rotations"),
            "target_name": analysis.get("target_name"),
        }
        number = analysis.get("number")
        if number:
            fields.update(
                {
                    "number_prefix": number["prefix"],
                    "category": number["category"],
                    "number_year": number["year"],
                    "number_serial": number["serial"],
                }
            )
        self.store.update_doc(doc_id, **fields)
        # Public page facts above contain only whitelisted direction/type
        # evidence. Drop the full OCR text now. Preview PNGs stay only until an
        # automatic transaction finishes, or for a later manual confirmation.
        self._cleanup_ocr_cache(doc["sha256"])
        self._emit("doc_analyzed", doc_id=doc_id, status=status, pages=len(pages))

    # ---------- 正常提交 ----------
    def _validate_target_name(self, name: str | None) -> bool:
        if not name or Path(name).name != name or name in (".", ".."):
            return False
        if not name.lower().endswith(".pdf"):
            return False
        if any(ch in name for ch in '<>:"/\\|?*'):
            return False
        return True

    def _commit_ready_docs(self) -> None:
        assert self.run_id is not None
        docs = [d for d in self.store.list_docs(self.run_id) if d["status"] == models.READY]
        counts: dict[str, int] = {}
        for doc in docs:
            name = doc.get("target_name")
            if name:
                counts[name] = counts.get(name, 0) + 1
        for doc in docs:
            name = doc.get("target_name")
            if counts.get(name, 0) > 1:
                self._review(int(doc["id"]), "target_collision", "多份文件得到相同目标文号，未改名，请人工处理")
                continue
            if not self._validate_target_name(name):
                self._review(int(doc["id"]), "plan_invalid", "目标文件名无效")
                continue
            target = self.root / str(name)
            if target.exists() and name != doc["original_rel"]:
                self._review(int(doc["id"]), "target_exists", "目标文件名已存在，绝不覆盖")
        for doc in self.store.list_docs(self.run_id):
            if self._cancelled():
                break
            if doc["status"] == models.READY:
                self._commit_ready_doc(doc)

    def _commit_ready_doc(self, doc: dict[str, Any]) -> None:
        doc_id = int(doc["id"])
        source = self._rel(doc["original_rel"])
        target_rel = str(doc["target_name"])
        target = self.root / target_rel
        if not source.is_file():
            self._review(doc_id, "source_missing", "写入前原文件已不在")
            return
        if sha256_file(source) != doc["sha256"]:
            self._review(doc_id, "source_changed", "原文件内容在写入前发生变化")
            return
        raw_rots = [int(x) for x in (doc.get("raw_rotations") or [])]
        targets = [int(x) for x in (doc.get("target_rotations") or [])]
        if len(raw_rots) != len(targets) or len(targets) != int(doc.get("page_count") or 0):
            self._review(doc_id, "plan_invalid", "旋转计划与页面数不一致")
            return
        if target.exists() and target_rel != doc["original_rel"]:
            self._review(doc_id, "target_exists", "目标文件名已存在，绝不覆盖")
            return
        txid = uuid.uuid4().hex
        needs_rotation = raw_rots != targets
        staged_rel: str | None = None
        try:
            if needs_rotation:
                staged_rel = f"{WORK_DIR_NAME}/staging/{txid}.pdf"
                staged = self._rel(staged_rel)
                write_rotated_pdf(source, staged, targets)
                self._verify_staged_ocr(doc, staged, txid)
                expected_final_sha = sha256_file(staged)
                kind = "rotate"
            else:
                expected_final_sha = doc["sha256"]
                kind = "rename"
        except PdfOperationError:
            self._cleanup_sensitive(doc["sha256"], txid)
            self._review(doc_id, "verify_failed", "旋转暂存 PDF 的无损校验未通过，原文件未改动")
            return
        except _StagedVerifyError as exc:
            self._cleanup_sensitive(doc["sha256"], txid)
            self._review(doc_id, "verify_failed", str(exc) + "；原文件未改动")
            return
        # 文件名已正确、方向也无需改：不碰文件。
        if kind == "rename" and target_rel == doc["original_rel"]:
            manual = bool((doc.get("details") or {}).get("manual_number"))
            self.store.update_doc(
                doc_id,
                status=models.COMPLETED,
                final_rel=target_rel,
                final_sha256=doc["sha256"],
                reason_code="complete_manual" if manual else "complete_confident",
                message="已按人工确认整理并通过校验" if manual else "已按互证文号改名并完成无损校验",
            )
            self._cleanup_sensitive(doc["sha256"], txid)
            self._emit("doc_written", doc_id=doc_id, status=models.COMPLETED)
            return
        backup_rel = f"{WORK_DIR_NAME}/backup/{txid}.pdf"
        tx = {
            "txid": txid,
            "doc_id": doc_id,
            "kind": kind,
            "source_rel": doc["original_rel"],
            "backup_rel": backup_rel,
            "staged_rel": staged_rel,
            "target_rel": target_rel,
            "original_sha": doc["sha256"],
            "expected_final_sha": expected_final_sha,
            "state": "started",
        }
        self.store.create_journal(**tx)
        self.store.update_doc(doc_id, status=models.COMMITTING, txid=txid)
        self._apply_transaction(tx, doc)

    def _verify_staged_ocr(self, doc: dict[str, Any], staged: Path, txid: str) -> None:
        """成品自身显示方向复读：决定书标题/目标文号必须真的读得出。"""
        try:
            checked = verify_rendered(self.work, staged, txid)
        except OcrError as exc:
            raise _StagedVerifyError("旋转暂存 PDF 的成品 OCR 复读失败") from exc
        pages = checked.get("pages") or []
        expected_pages = doc.get("pages") or []
        manual_number = bool((doc.get("details") or {}).get("manual_number"))
        if len(pages) != len(expected_pages):
            raise _StagedVerifyError("成品 OCR 页数不一致")
        target_number = str(doc.get("target_name") or "")[:-4]
        saw_decision = False
        saw_number = False
        for got, plan in zip(pages, expected_pages):
            if plan.get("kind") == "blank":
                continue
            if plan.get("page_type") in ("photo", "other", "unknown", None):
                # Low-text/photo pages borrow the batch's common upright angle;
                # re-reading them at 0° can be empty, so only lossless structure
                # is checked for these pages. All readable document pages below
                # are independently re-read in the finished PDF.
                continue
            text = str((got.get("ocr") or {}).get("0", ""))
            norm = normalized_ocr(text)
            scored = orientation_score(text)
            original_score = float(plan.get("top_score") or 0)
            threshold = max(16.0, min(24.0, original_score * 0.55))
            if float(scored["score"]) < threshold:
                raise _StagedVerifyError(f"成品第 {plan.get('page_no')} 页方向复读分数不足")
            ev = title_evidence(norm)
            if plan.get("page_type") == "decision":
                if not ev["flags"].get("decision"):
                    raise _StagedVerifyError("成品决定书页未能复读出正文标题")
                saw_decision = True
                if any(filename_number(c["number"]) == target_number for c in extract_number_candidates(norm)):
                    saw_number = True
            elif plan.get("page_type") in ("notice", "service", "closing", "catalog", "investigation"):
                if not ev["flags"].get(plan["page_type"]):
                    raise _StagedVerifyError(f"成品第 {plan.get('page_no')} 页文书类型复读不一致")
        # A human-confirmed number is authoritative for the filename. The
        # finished document still has to re-read the decision title and show
        # upright text; OCR is allowed not to recognize that typed number.
        # A manual direction decision for a photo-only / low-text file has no
        # decision page in its plan, so there is no title to assert there;
        # the lossless page transform and the operator's visual review stand
        # in its place. If a decision page is expected, its title is checked.
        plan_has_decision = any(p.get("page_type") == "decision" for p in expected_pages)
        readable_ok = saw_decision or (manual_number and not plan_has_decision)
        if not (readable_ok and (saw_number or manual_number)):
            raise _StagedVerifyError("成品复读未能同时确认决定书标题和目标文号")

    def _apply_transaction(self, tx: dict[str, Any], doc: dict[str, Any]) -> None:
        txid = tx["txid"]
        doc_id = int(tx["doc_id"])
        source = self._rel(tx["source_rel"])
        backup = self._rel(tx["backup_rel"])
        target = self._rel(tx["target_rel"])
        backup.parent.mkdir(parents=True, exist_ok=True)
        try:
            if tx["kind"] == "rename":
                if target.exists() and target != source:
                    raise FileExistsError("target exists")
                if backup.exists():
                    raise FileExistsError("backup exists")
                os.replace(source, backup)
                self.store.update_journal(txid, "original_moved")
                os.replace(backup, target)
                self.store.update_journal(txid, "final_installed")
            else:
                staged = self._rel(tx["staged_rel"])
                if not staged.is_file() or backup.exists():
                    raise FileNotFoundError("staging or backup missing")
                os.replace(source, backup)
                self.store.update_journal(txid, "original_moved")
                if target.exists():
                    raise FileExistsError("target appeared")
                os.replace(staged, target)
                self.store.update_journal(txid, "final_installed")
            actual_sha = sha256_file(target)
            if actual_sha != tx["expected_final_sha"]:
                raise EngineError("final hash mismatch")
        except Exception:
            self._rollback_inprocess(tx)
            return
        # 到这里成品已安全落位。清理备份失败不影响成品结论，恢复时仍以成品哈希为准。
        if backup.exists():
            try:
                backup.unlink()
            except OSError:
                pass
        manual = bool((doc.get("details") or {}).get("manual_number"))
        self.store.update_doc(
            doc_id,
            status=models.COMPLETED,
            final_rel=tx["target_rel"],
            final_sha256=tx["expected_final_sha"],
            reason_code="complete_manual" if manual else "complete_confident",
            message="已按人工确认整理并通过校验" if manual else "已按互证文号改名并完成无损校验",
        )
        self.store.update_journal(txid, "completed")
        self._cleanup_sensitive(tx["original_sha"], txid)
        self._emit("doc_written", doc_id=doc_id, status=models.COMPLETED)

    def _rollback_inprocess(self, tx: dict[str, Any]) -> None:
        txid = tx["txid"]
        doc_id = int(tx["doc_id"])
        source = self._rel(tx["source_rel"])
        backup = self._rel(tx["backup_rel"])
        target = self._rel(tx["target_rel"])
        rolled = False
        try:
            if tx["kind"] == "rotate":
                if target.exists() and backup.exists():
                    target.unlink()
                if backup.exists():
                    os.replace(backup, source)
                    rolled = True
                elif source.exists():
                    rolled = True
            else:
                if backup.exists():
                    if target.exists() and target != source:
                        # 只可能是刚移动到目标的原件；移回备份位置再退回源名。
                        os.replace(target, backup)
                    os.replace(backup, source)
                    rolled = True
                elif target.exists() and not source.exists():
                    os.replace(target, source)
                    rolled = True
                elif source.exists():
                    rolled = True
        except Exception:
            rolled = False
        self._cleanup_sensitive(tx["original_sha"], txid)
        if rolled:
            self.store.update_journal(txid, "rolled_back")
            self._review(doc_id, "commit_failed", "写入失败，已回退原文件；请人工核对后重试", txid=None)
        else:
            self.store.update_journal(txid, "rollback_failed")
            self._review(doc_id, "commit_failed", "写入异常且自动回退未完成，请暂停并检查工作区备份", txid=None)

    # ---------- 自动隔离 ----------
    def _commit_quarantine(self, doc: dict[str, Any]) -> None:
        doc_id = int(doc["id"])
        source = self._rel(doc["original_rel"])
        if not source.is_file():
            self._review(doc_id, "source_missing", "隔离前原文件已不在")
            return
        if sha256_file(source) != doc["sha256"]:
            self._review(doc_id, "source_changed", "原文件在隔离前发生变化")
            return
        txid = uuid.uuid4().hex
        target_rel = f"{WORK_DIR_NAME}/quarantine/{txid}__{doc['original_name']}"
        target = self._rel(target_rel)
        tx = {
            "txid": txid,
            "doc_id": doc_id,
            "kind": "quarantine",
            "source_rel": doc["original_rel"],
            "backup_rel": None,
            "staged_rel": None,
            "target_rel": target_rel,
            "original_sha": doc["sha256"],
            "expected_final_sha": doc["sha256"],
            "state": "started",
        }
        self.store.create_journal(**tx)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            if target.exists():
                raise FileExistsError("quarantine target exists")
            os.replace(source, target)
            self.store.update_journal(txid, "final_installed")
            if sha256_file(target) != doc["sha256"]:
                raise EngineError("quarantine hash mismatch")
        except Exception:
            ok = False
            try:
                if target.exists() and not source.exists():
                    os.replace(target, source)
                ok = source.exists()
            except Exception:
                ok = False
            self.store.update_journal(txid, "rolled_back" if ok else "rollback_failed")
            self._review(doc_id, "commit_failed", "隔离移动失败，原文件仍在；请人工检查")
            return
        self.store.update_doc(
            doc_id,
            status=models.QUARANTINED,
            quarantine_rel=target_rel,
            txid=txid,
            final_rel=None,
            final_sha256=None,
        )
        self.store.update_journal(txid, "completed")
        self._cleanup_sensitive(doc["sha256"], txid)
        self._emit("doc_written", doc_id=doc_id, status=models.QUARANTINED)

    # ---------- 崩溃恢复 ----------
    def _recover_transactions(self) -> None:
        for tx in self.store.list_unfinished_journals():
            try:
                self._recover_one(tx)
            except Exception:
                self.store.update_journal(tx["txid"], "rollback_failed")
                self._review(int(tx["doc_id"]), "commit_failed", "恢复上次中断事务时遇到问题，请检查工作区备份")

    def _recover_one(self, tx: dict[str, Any]) -> None:
        txid = tx["txid"]
        doc_id = int(tx["doc_id"])
        source = self._rel(tx["source_rel"])
        target = self._rel(tx["target_rel"])
        expected = tx["expected_final_sha"]
        kind = tx["kind"]
        backup = self._rel(tx["backup_rel"]) if tx.get("backup_rel") else None
        staged = self._rel(tx["staged_rel"]) if tx.get("staged_rel") else None

        def good_target() -> bool:
            return target.is_file() and sha256_file(target) == expected

        if kind == "quarantine":
            if good_target() and not source.exists():
                self.store.update_journal(txid, "completed")
                doc = self.store.get_doc(doc_id) or {}
                auto_status = doc.get("status")
                self.store.update_doc(
                    doc_id,
                    status=models.QUARANTINED,
                    quarantine_rel=tx["target_rel"],
                    txid=txid,
                    final_rel=None,
                    final_sha256=None,
                )
                self._cleanup_sensitive(tx["original_sha"], txid)
                return
            if source.exists():
                self.store.update_journal(txid, "rolled_back")
                self._review(doc_id, "recovered_rolled_back", "上次隔离移动中断，已保留原文件；请人工核对是否残缺")
            else:
                self.store.update_journal(txid, "rollback_failed")
                self._review(doc_id, "commit_failed", "上次隔离移动中断且目标校验失败，请检查隔离区")
            return

        if good_target():
            # 无论中断发生在哪一步，成品完整且哈希正确就是成功。
            if backup is not None and backup.exists():
                try:
                    backup.unlink()
                except OSError:
                    pass
            if staged is not None and staged.exists():
                try:
                    staged.unlink()
                except OSError:
                    pass
            finished_doc = self.store.get_doc(doc_id) or {}
            manual = bool((finished_doc.get("details") or {}).get("manual_number"))
            self.store.update_doc(
                doc_id,
                status=models.COMPLETED,
                final_rel=tx["target_rel"],
                final_sha256=expected,
                reason_code="complete_manual" if manual else "complete_confident",
                message=(
                    "上次写入中断，恢复时确认按人工确认整理的成品完整，已完成"
                    if manual
                    else "上次写入中断，恢复时确认成品完整，已完成"
                ),
                txid=None,
            )
            self.store.update_journal(txid, "completed")
            self._cleanup_sensitive(tx["original_sha"], txid)
            return

        # 成品不存在或不完整：用备份恢复原件，绝不留下半成品。
        rolled = False
        try:
            if kind == "rotate":
                if target.exists() and backup is not None and backup.exists():
                    target.unlink()
                if backup is not None and backup.exists():
                    os.replace(backup, source)
                    rolled = True
                elif source.exists():
                    rolled = True
            else:
                if backup is not None and backup.exists():
                    if target.exists() and target != source:
                        target.unlink()
                    os.replace(backup, source)
                    rolled = True
                elif target.exists() and not source.exists():
                    os.replace(target, source)
                    rolled = True
                elif source.exists():
                    rolled = True
        except Exception:
            rolled = False
        self._cleanup_sensitive(tx["original_sha"], txid)
        if rolled:
            self.store.update_journal(txid, "rolled_back")
            self._review(doc_id, "recovered_rolled_back", "上次写入中断，已自动回退到原文件，请人工核对后重试")
        else:
            self.store.update_journal(txid, "rollback_failed")
            self._review(doc_id, "commit_failed", "上次写入中断且自动恢复未完成，请检查工作区备份")

    # ---------- 人工核对与隔离件处置 ----------
    def _refresh_run_summary(self, run_id: str) -> dict[str, Any]:
        report = self.build_report(run_id)
        self.store.set_run_summary(run_id, report)
        return report

    def manual_preview_files(self, doc_id: int) -> list[Path]:
        """Original-orientation preview PNGs for a pending manual decision."""
        doc = self.store.get_doc(int(doc_id))
        if doc is None or doc.get("status") != models.NEEDS_REVIEW:
            return []
        pages = doc.get("pages") or []
        count = int(doc.get("page_count") or 0)
        if count <= 0 or len(pages) != count:
            return []
        folder = previews_dir(self.work, str(doc["sha256"]))
        files: list[Path] = []
        for page_no in range(1, count + 1):
            path = folder / f"page_{page_no:04d}.png"
            if not path.is_file() or path.is_symlink():
                return []
            files.append(path)
        return files

    def manual_resolve(self, doc_id: int, number_text: str, corrections: list[int]) -> dict[str, Any]:
        """Apply an explicit human decision after local preview review.

        An unclear or contradictory number is never guessed. The entered text
        must already be one complete canonical document number; OCR ambiguity
        is not silently accepted. Direction choices are extra clockwise angles
        applied to the original pages. The ordinary lossless transaction and
        finished-document checks still run after this explicit choice.
        """
        doc = self.store.get_doc(int(doc_id))
        if doc is None:
            raise EngineError("找不到这份案卷记录")
        if doc.get("status") != models.NEEDS_REVIEW:
            raise EngineError("这份案卷当前不需要人工确认，可能已处理，请重新查看结果")
        source = self._rel(doc["original_rel"])
        if not source.is_file():
            raise EngineError("原文件已不在，无法人工整理")
        if sha256_file(source) != doc["sha256"]:
            raise EngineError("原文件内容已变化，请重新检查")
        raw = [int(x) for x in (doc.get("raw_rotations") or [])]
        pages = [dict(p) for p in (doc.get("pages") or [])]
        count = int(doc.get("page_count") or 0)
        if count <= 0 or len(raw) != count or len(pages) != count:
            raise EngineError("这份文件缺少可核对的页面信息，请重新检查后再试")
        try:
            angles = [int(x) for x in corrections]
        except (TypeError, ValueError) as exc:
            raise EngineError("页面方向选择无效，请重新打开核对窗口") from exc
        if len(angles) != count or any(angle not in (0, 90, 180, 270) for angle in angles):
            raise EngineError(f"请为全部 {count} 页选择有效方向（0/90/180/270 度）")
        if any(value not in (0, 90, 180, 270) for value in raw):
            raise EngineError("原始页面方向异常，无法生成旋转计划")

        typed = str(number_text or "").strip()
        candidates = extract_number_candidates(typed) if typed else []
        if len(candidates) != 1:
            raise EngineError("文号格式不完整或无法识别。请照决定书原文输入一个完整文号，例如：××卫公罚〔2026〕0001号")
        chosen = candidates[0]
        if chosen.get("ambiguous"):
            raise EngineError("文号里含字母 O 或括号不完整，无法确定准确字符。请核对原文，填写规范的全角括号和数字。")
        canonical = str(chosen["number"])
        target_name = filename_number(canonical) + ".pdf"
        if not self._validate_target_name(target_name):
            raise EngineError("生成的文号文件名无效")

        targets = [(raw[i] + angles[i]) % 360 for i in range(count)]
        for i, page in enumerate(pages):
            page["correction"] = angles[i]
            page["target_rotate"] = targets[i]
            page["direction_status"] = "manual"
        details = dict(doc.get("details") or {})
        details.update({"manual_number": True, "manual_direction": True})
        updates: dict[str, Any] = {
            "status": models.READY,
            "reason_code": "manual_confirmed",
            "message": "已由操作人核对文号与页面方向，正在写入并按成品校验",
            "pages_json": pages,
            "details_json": details,
            "target_rotations_json": targets,
            "target_name": target_name,
            "number_prefix": chosen["prefix"],
            "category": chosen["category"],
            "number_year": chosen["year"],
            "number_serial": chosen["serial"],
        }
        self.store.update_doc(int(doc_id), **updates)
        doc.update(
            {
                **updates,
                "pages": pages,
                "details": details,
                "target_rotations": targets,
            }
        )
        self._commit_ready_doc(doc)
        return self._refresh_run_summary(str(doc["run_id"]))

    def _quarantine_checked(self, doc_id: int) -> tuple[dict[str, Any], Path]:
        doc = self.store.get_doc(int(doc_id))
        if doc is None:
            raise EngineError("找不到这份隔离记录")
        if doc.get("status") != models.QUARANTINED:
            raise EngineError("这份隔离件已经处理过，请重新查看结果")
        qrel = str(doc.get("quarantine_rel") or "")
        if not qrel:
            raise EngineError("隔离记录缺少原件位置")
        try:
            qpath = self._rel(qrel)
            quarantine_root = (self.work / "quarantine").resolve()
            if not qpath.is_relative_to(quarantine_root):
                raise ValueError("quarantine path outside work area")
        except (ValueError, OSError) as exc:
            raise EngineError("隔离件位置异常，未执行任何操作") from exc
        if not qpath.is_file() or qpath.is_symlink():
            raise EngineError("隔离区里找不到这份原件，未执行任何操作")
        if sha256_file(qpath) != doc["sha256"]:
            raise EngineError("隔离件内容与记录不一致，为保护原件未执行任何操作")
        return doc, qpath

    def quarantine_restore(self, doc_id: int) -> dict[str, Any]:
        """Move an isolated original back without overwriting anything."""
        doc, qpath = self._quarantine_checked(doc_id)
        source = self._rel(doc["original_rel"])
        if source.exists() or source.is_symlink():
            raise EngineError("原位置已有同名文件，未还原，避免覆盖。请先自行核对那个文件。")
        try:
            os.replace(qpath, source)
            if sha256_file(source) != doc["sha256"]:
                os.replace(source, qpath)
                raise EngineError("还原后校验不一致，已退回隔离区，未改动原件")
        except EngineError:
            raise
        except OSError as exc:
            # Best effort rollback if the move itself failed halfway.
            if qpath.exists() is False and source.is_file():
                try:
                    os.replace(source, qpath)
                except OSError:
                    pass
            raise EngineError("还原失败，隔离件未被清空；请关闭占用文件的程序后重试") from exc
        message = "已按你的选择还原到案卷文件夹并保留原件；后续不再自动整理或隔离"
        self.store.update_quarantine_group(
            doc["quarantine_rel"],
            status=models.RESOLVED_KEPT,
            reason_code="user_restored",
            message=message,
        )
        self._cleanup_sensitive(doc["sha256"])
        return self._refresh_run_summary(str(doc["run_id"]))

    def quarantine_purge(self, doc_id: int) -> dict[str, Any]:
        """Permanently delete an explicitly selected, hash-checked quarantine file."""
        doc, qpath = self._quarantine_checked(doc_id)
        try:
            qpath.unlink()
        except OSError as exc:
            raise EngineError("清空失败，隔离件仍在；请确认文件未被占用后重试") from exc
        message = "隔离件已按你的选择永久清空，此操作无法撤销"
        self.store.update_quarantine_group(
            doc["quarantine_rel"],
            status=models.RESOLVED_PURGED,
            reason_code="user_purged",
            message=message,
        )
        self._cleanup_sensitive(doc["sha256"])
        return self._refresh_run_summary(str(doc["run_id"]))

    # ---------- 报告 ----------
    def build_report(self, run_id: str | None = None) -> dict[str, Any]:
        run_id = run_id or self.run_id
        if not run_id:
            raise EngineError("没有可报告的运行")
        docs = self.store.list_docs(run_id)
        items: list[dict[str, Any]] = []
        counts: dict[str, int] = {}
        good_for_serials: list[dict[str, Any]] = []
        for index, doc in enumerate(docs, start=1):
            status = doc["status"]
            counts[status] = counts.get(status, 0) + 1
            number = None
            if doc.get("number_prefix") and doc.get("number_year") and doc.get("number_serial"):
                number = (
                    f"{doc['number_prefix']}{doc.get('category') or ''}"
                    f"〔{doc['number_year']}〕{doc['number_serial']}号"
                )
            item = {
                "index": index,
                "doc_id": doc["id"],
                "original_name": doc.get("original_name") or doc.get("original_rel") or "",
                "status": status,
                "status_label": models.STATUS_LABELS.get(status, status),
                "page_count": doc.get("page_count"),
                "target_name": doc.get("target_name"),
                "target_rotations": doc.get("target_rotations") or None,
                "raw_rotations": doc.get("raw_rotations") or None,
                "number": number,
                "reason_code": doc.get("reason_code"),
                "reason_label": models.REASON_LABELS.get(doc.get("reason_code") or "", doc.get("reason_code")),
                "message": doc.get("message") or "",
                "success": status in models.GOOD_STATUSES,
                "quarantined": status in (models.QUARANTINED, models.BLANK_AUTO, models.INCOMPLETE_AUTO),
                "details": doc.get("details") or {},
                "pages": doc.get("pages") or [],
            }
            items.append(item)
            if status in models.GOOD_STATUSES and doc.get("number_prefix") and doc.get("number_serial"):
                good_for_serials.append(doc)
        gaps = self._sequence_gaps(good_for_serials)
        summary = {
            "total": len(docs),
            "committed": counts.get(models.COMPLETED, 0),
            "already_done": counts.get(models.SKIPPED_KNOWN, 0),
            "quarantined": counts.get(models.QUARANTINED, 0),
            "needs_review": counts.get(models.NEEDS_REVIEW, 0),
            "by_status": counts,
        }
        return {
            "run_id": run_id,
            "generated_at": now_text(),
            "summary": summary,
            "items": items,
            "sequence_missing": gaps,
            "notes": [
                "报告只含文号、页数、方向和结果，不含 OCR 正文或当事人信息。",
                "缺号仅在本次已成功整理且文号前缀/类别/年份相同的序列内部比较；不推断历史卷宗。",
            ],
        }

    def _sequence_gaps(self, docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        groups: dict[tuple[str, str, str], list[tuple[int, int]]] = {}
        for doc in docs:
            try:
                serial_int = int(str(doc["number_serial"]))
                width = len(str(doc["number_serial"]))
            except (ValueError, TypeError):
                continue
            key = (str(doc["number_prefix"]), str(doc.get("category") or ""), str(doc["number_year"]))
            groups.setdefault(key, []).append((serial_int, width))
        gaps: list[dict[str, Any]] = []
        for (prefix, category, year), values in sorted(groups.items()):
            nums = [v[0] for v in values]
            if not nums:
                continue
            width = max(v[1] for v in values)
            low, high = min(nums), max(nums)
            present = set(nums)
            missing = [n for n in range(low, high + 1) if n not in present]
            if missing:
                gaps.append(
                    {
                        "prefix": prefix,
                        "category": category,
                        "year": year,
                        "from": f"{low:0{width}d}",
                        "to": f"{high:0{width}d}",
                        "missing": [f"{prefix}{category}〔{year}〕{n:0{width}d}号" for n in missing],
                    }
                )
        return gaps

    def export_report(self, path: Path | str, run_id: str | None = None) -> Path:
        data = self.build_report(run_id)
        destination = Path(path)
        atomic_write_json(destination, data)
        return destination


class _StagedVerifyError(RuntimeError):
    pass
