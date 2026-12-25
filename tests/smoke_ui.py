"""本地合成案卷的界面通路验收；只使用假数据，截图与运行数据写入忽略的 _work。"""
from __future__ import annotations

import shutil
import sys
import time
import traceback
from pathlib import Path

from PIL import ImageGrab

PROJECT = Path(__file__).resolve().parent.parent
ROOT = PROJECT / "_work" / "ui_suite"
SHOTS = PROJECT / "_work" / "ui_shots"
sys.path.insert(0, str(PROJECT / "src"))

from case_scan import ui


def pump(app: ui.CaseScanApp, until_idle: bool = False, limit: float = 300.0) -> None:
    end = time.time() + limit
    while time.time() < end:
        app.update()
        if not until_idle or not app._busy:
            return
        time.sleep(0.05)
    raise TimeoutError("Tk event pump timed out")


def shot(app: ui.CaseScanApp, target, name: str) -> None:
    pump(app)
    app.update_idletasks()
    x, y = target.winfo_rootx(), target.winfo_rooty()
    w, h = target.winfo_width(), target.winfo_height()
    try:
        ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(SHOTS / name)
        print("SHOT", name, w, h)
    except Exception as exc:
        print("SHOT_FAILED", type(exc).__name__, str(exc))


def select(app: ui.CaseScanApp, predicate) -> dict:
    # 测试机长时间运行 OCR 时系统可能把测试窗口最小化，先恢复再断言按钮可见。
    if app.state() == "iconic":
        app.deiconify()
        app.update()
    for iid, item in app.item_by_iid.items():
        if predicate(item):
            app.tree.selection_set(iid)
            app.tree.focus(iid)
            app._show_item(item)
            pump(app)
            return item
    raise AssertionError("item not found")


def main() -> None:
    if ROOT.exists():
        shutil.rmtree(ROOT)
    SHOTS.mkdir(exist_ok=True)
    from make_synthetic import build_suite

    build_suite(ROOT)
    ui.messagebox.askokcancel = lambda *a, **k: True
    ui.messagebox.askyesno = lambda *a, **k: True
    warnings: list[str] = []
    ui.messagebox.showwarning = lambda *a, **k: warnings.append(str(a[1])) or "ok"
    ui.messagebox.showerror = lambda *a, **k: warnings.append(str(a[1])) or "ok"

    app = ui.CaseScanApp(root=str(ROOT), auto_start=False)
    pump(app)
    app.start_scan()
    pump(app, until_idle=True, limit=420)
    assert not app._busy
    counts = {k: v.get() for k, v in app.count_vars.items()}
    print("AFTER_SCAN", counts, "warnings", len(warnings))
    assert counts == {"total": "9", "completed": "4", "needs_review": "3", "quarantined": "2"}, counts
    shot(app, app, "01_main.png")

    low = select(app, lambda x: x.get("reason_code") == "insufficient_corroboration")
    assert app.manual_btn.winfo_ismapped(), "manual button hidden"
    app.manual_btn.invoke()
    pump(app)
    dialog = next(w for w in app.winfo_children() if isinstance(w, ui.ManualReviewDialog))
    assert dialog._photo is not None
    print("LOW_DIALOG", dialog.preview_status_var.get(), "pages", len(dialog.pages), "corrections", dialog.corrections)
    shot(app, dialog, "02_dialog_number.png")
    dialog.number_var.set("津河北卫公罚〔2026〕0098号")
    dialog.right_btn.invoke()
    pump(app)
    print("AFTER_TURN", dialog.corrections, dialog.preview_status_var.get())
    dialog.reset_btn.invoke()
    pump(app)
    assert dialog.corrections == dialog.suggested
    # 二次校验“取消/确认”框对假数据返回 True；继续走真实确认路径。
    dialog.confirm_btn.invoke()
    pump(app, until_idle=True, limit=180)
    assert not warnings, warnings
    current = app.item_by_iid[app.tree.selection()[0]]
    print("LOW_RESULT", current["status"], current.get("target_name"))
    assert current["status"] == "completed" and "0098" in current["target_name"], current
    shot(app, app, "03_manual_done.png")

    blank = select(app, lambda x: x.get("reason_code") == "whole_blank" and x.get("status") == "quarantined")
    original_name = blank["original_name"]
    assert app.restore_btn.winfo_ismapped() and app.purge_btn.winfo_ismapped()
    app.restore_btn.invoke()
    pump(app, until_idle=True, limit=60)
    assert not warnings, warnings
    current = app.item_by_iid[app.tree.selection()[0]]
    print("RESTORE_RESULT", current["status"], original_name, (ROOT / original_name).is_file())
    assert current["status"] == "resolved_kept" and (ROOT / original_name).is_file()

    photo = select(app, lambda x: x.get("reason_code") == "direction_uncertain" and x.get("status") == "needs_review")
    app.manual_btn.invoke()
    pump(app)
    dialog = next(w for w in app.winfo_children() if isinstance(w, ui.ManualReviewDialog))
    print("PHOTO_DIALOG", dialog.preview_status_var.get(), "suggested", dialog.suggested, "pages", len(dialog.pages))
    assert dialog._photo is not None
    shot(app, dialog, "04_dialog_photo.png")
    dialog.left_btn.invoke()
    pump(app)
    dialog.right_btn.invoke()
    pump(app)
    print("PHOTO_AFTER_TURN", dialog.corrections)
    # 没有方向建议的页以 0° 为起点；转一圈后回到起点。
    expected = [g if g is not None else 0 for g in dialog.suggested]
    assert dialog.corrections == expected, (dialog.corrections, dialog.suggested)
    dialog.number_var.set("津河北卫公罚〔2026〕0100号")
    dialog.confirm_btn.invoke()
    pump(app, until_idle=True, limit=180)
    assert not warnings, warnings
    current = app.item_by_iid[app.tree.selection()[0]]
    print("PHOTO_RESULT", current["status"], current.get("target_name"), current.get("reason_code"))
    assert current["status"] == "completed" and "0100" in current["target_name"], current

    incomplete = select(app, lambda x: x.get("reason_code") == "missing_decision_clear" and x.get("status") == "quarantined")
    quarantine_dir = ROOT / ".case_scan_work" / "quarantine"
    before_purge = set(quarantine_dir.glob("*.pdf"))
    app.purge_btn.invoke()
    pump(app, until_idle=True, limit=60)
    assert not warnings, warnings
    current = app.item_by_iid[app.tree.selection()[0]]
    after_purge = set(quarantine_dir.glob("*.pdf"))
    print("PURGE_RESULT", current["status"], "isolated_files", len(before_purge), "->", len(after_purge))
    assert current["status"] == "resolved_purged" and len(after_purge) == len(before_purge) - 1
    shot(app, app, "05_final_actions.png")
    app.destroy()

    app2 = ui.CaseScanApp(root=None, auto_start=False)
    end = time.time() + 5
    while time.time() < end:
        pump(app2)
        if getattr(app2, "report", None) and app2.item_by_iid:
            break
        time.sleep(0.1)
    assert getattr(app2, "report", None), "latest report not restored"
    counts2 = {k: v.get() for k, v in app2.count_vars.items()}
    statuses = sorted((x["original_name"], x["status"]) for x in app2.report["items"])
    print("REOPENED", counts2, statuses)
    assert counts2 == {"total": "9", "completed": "6", "needs_review": "1", "quarantined": "0"}, counts2
    shot(app2, app2, "06_reopened.png")
    app2.destroy()
    print("UI_SMOKE_OK")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
