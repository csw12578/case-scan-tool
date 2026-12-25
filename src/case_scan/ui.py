"""案卷扫描整理：Windows 本地桌面界面。

只做界面和线程调度；判方向、OCR、无损写入全部在 engine / pdfops 中完成。
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import queue
import subprocess
import sys
import threading
import traceback
from pathlib import Path
from typing import Any

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import models
from .engine import WORK_DIR_NAME, EngineError, ScanEngine
from .rules import extract_number_candidates


APP_TITLE = "案卷扫描整理"
APP_VERSION = "0.1.0"


def _release_tk_variables(widget: tk.Misc) -> None:
    """在 Tcl 解释器还活着时释放界面变量，避免解释器退出时晚于根窗口析构。"""
    for name, value in list(vars(widget).items()):
        if isinstance(value, tk.Variable):
            setattr(widget, name, None)
        elif isinstance(value, dict):
            for key, item in list(value.items()):
                if isinstance(item, tk.Variable):
                    value[key] = None
    gc.collect()

COLORS = {
    "bg": "#F3F0E8",
    "paper": "#FFFFFF",
    "ink": "#17352F",
    "muted": "#65736C",
    "line": "#DAD8CD",
    "brand": "#146B5B",
    "brand_dark": "#0D5446",
    "brand_pale": "#E5F1ED",
    "amber": "#9A5B10",
    "amber_bg": "#FFF3DD",
    "red": "#993B32",
    "red_bg": "#FDEBE8",
    "green": "#226A4B",
    "green_bg": "#E7F4EC",
    "grey_bg": "#ECEBE4",
}

PAGE_TYPE_LABELS = {
    "decision": "行政处罚决定书",
    "notice": "行政处罚告知书",
    "service": "送达回证",
    "closing": "结案报告",
    "catalog": "卷内目录",
    "investigation": "调查材料",
    "photo": "照片/低文字页",
    "other": "其他",
    "blank": "空白页",
    "unknown": "待确认",
}
DIRECTION_LABELS = {
    "auto": "已自动确认",
    "inferred": "同批方向推定",
    "unified": "全卷统一方向",
    "blank": "空白保留",
    "unknown": "方向待确认",
    "manual": "已由人工确认",
}
PAGE_STATUS_LABELS = {
    "completed": "已整理",
    "skipped_known": "已整理",
    "quarantined": "已隔离",
    "needs_review": "需核对",
    "resolved_kept": "已保留原件",
    "resolved_purged": "已清空隔离件",
}


def _settings_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "CaseScanLocal" / "settings.json"


def load_settings() -> dict[str, Any]:
    try:
        return json.loads(_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(data: dict[str, Any]) -> None:
    try:
        path = _settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


class CaseScanApp(tk.Tk):
    def __init__(self, root: str | None = None, auto_start: bool = False):
        super().__init__()
        self.title(APP_TITLE)
        try:
            icon = Path(__file__).resolve().parent / "assets" / "app.ico"
            if icon.is_file():
                self.iconbitmap(default=str(icon))
        except (OSError, tk.TclError):
            pass
        self.geometry("1180x780")
        self.minsize(1020, 680)
        self.configure(bg=COLORS["bg"])
        self._set_windows_style()
        self.settings = load_settings()
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.worker: threading.Thread | None = None
        self.cancel_event: threading.Event | None = None
        self.scan_root: Path | None = None
        self.report: dict[str, Any] | None = None
        self.item_by_iid: dict[str, dict[str, Any]] = {}
        self._busy = False
        self._closing = False
        self._pump_after: str | None = None
        self._build_style()
        self._build_ui()
        self._manual_item: dict[str, Any] | None = None
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._pump_after = self.after(80, self._pump_events)
        if root:
            self.path_var.set(str(Path(root).resolve()))
        elif self.settings.get("last_root"):
            self.path_var.set(str(self.settings["last_root"]))
        if self.path_var.get().strip():
            self.after(220, self._restore_latest)
        if auto_start and self.path_var.get().strip():
            self.after(350, self.start_scan)

    # ---------- 外观 ----------
    def _set_windows_style(self) -> None:
        if os.name != "nt":
            return
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass

    def _build_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        family = "Microsoft YaHei UI"
        style.configure(".", font=(family, 10), background=COLORS["bg"], foreground=COLORS["ink"])
        style.configure("TFrame", background=COLORS["bg"])
        style.configure("Paper.TFrame", background=COLORS["paper"])
        style.configure("Card.TFrame", background=COLORS["paper"], bordercolor=COLORS["line"], relief="solid", borderwidth=1)
        style.configure("TLabel", background=COLORS["bg"], foreground=COLORS["ink"], font=(family, 10))
        style.configure("Muted.TLabel", background=COLORS["bg"], foreground=COLORS["muted"], font=(family, 9))
        style.configure("Paper.TLabel", background=COLORS["paper"], foreground=COLORS["ink"], font=(family, 10))
        style.configure("PaperMuted.TLabel", background=COLORS["paper"], foreground=COLORS["muted"], font=(family, 9))
        style.configure("Title.TLabel", background=COLORS["bg"], foreground=COLORS["ink"], font=(family, 22, "bold"))
        style.configure("Sub.TLabel", background=COLORS["bg"], foreground=COLORS["muted"], font=(family, 10))
        style.configure("CountNum.TLabel", background=COLORS["paper"], foreground=COLORS["ink"], font=(family, 21, "bold"))
        style.configure("CountCap.TLabel", background=COLORS["paper"], foreground=COLORS["muted"], font=(family, 9))
        style.configure("Primary.TButton", font=(family, 10, "bold"), padding=(18, 10), background=COLORS["brand"], foreground="#FFFFFF", borderwidth=0, focusthickness=0)
        style.map("Primary.TButton", background=[("disabled", "#9DB9B1"), ("active", COLORS["brand_dark"]), ("!disabled", COLORS["brand"])], foreground=[("disabled", "#F0F4F2"), ("!disabled", "#FFFFFF")])
        style.configure("Secondary.TButton", font=(family, 10), padding=(13, 9), background=COLORS["paper"], foreground=COLORS["ink"], bordercolor=COLORS["line"], lightcolor=COLORS["paper"], darkcolor=COLORS["paper"], borderwidth=1, focusthickness=0)
        style.map("Secondary.TButton", background=[("active", COLORS["brand_pale"]), ("disabled", COLORS["grey_bg"])], foreground=[("disabled", "#9B9F9B")])
        style.configure("Stop.TButton", font=(family, 10), padding=(14, 10), background=COLORS["amber_bg"], foreground=COLORS["amber"], borderwidth=0, focusthickness=0)
        style.map("Stop.TButton", background=[("active", "#FBE3BB")])
        style.configure("TEntry", fieldbackground=COLORS["paper"], foreground=COLORS["ink"], bordercolor=COLORS["line"], lightcolor=COLORS["line"], darkcolor=COLORS["line"], padding=(8, 9), font=(family, 10))
        style.configure("Horizontal.TProgressbar", troughcolor="#E3E1D8", background=COLORS["brand"], bordercolor="#E3E1D8", lightcolor=COLORS["brand"], darkcolor=COLORS["brand"], thickness=7)
        style.configure("Treeview", background=COLORS["paper"], fieldbackground=COLORS["paper"], foreground=COLORS["ink"], rowheight=38, font=(family, 10), bordercolor=COLORS["line"], borderwidth=0)
        style.configure("Treeview.Heading", background="#EDEAE1", foreground="#43534D", font=(family, 9, "bold"), padding=(10, 8), relief="flat", bordercolor=COLORS["line"])
        style.map("Treeview", background=[("selected", "#D7ECE5")], foreground=[("selected", COLORS["ink"])])
        style.configure("Vertical.TScrollbar", background="#D9D6CC", troughcolor=COLORS["paper"], borderwidth=0, arrowcolor=COLORS["muted"])
        style.configure("TSeparator", background=COLORS["line"])
        style.configure("Badge.TLabel", font=(family, 9, "bold"), padding=(9, 4))

    def _build_ui(self) -> None:
        outer = ttk.Frame(self, padding=(26, 20, 26, 14))
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(4, weight=1)

        header = ttk.Frame(outer)
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="案卷扫描整理", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(header, text="先识别，再扶正，核对文号后才改名。原件在全部校验通过前不会被替换。", style="Sub.TLabel").grid(row=1, column=0, sticky="w", pady=(3, 0))
        pill = tk.Label(header, text="  全程离线  ·  不上传  ·  不用大模型  ", bg=COLORS["brand_pale"], fg=COLORS["brand_dark"], font=("Microsoft YaHei UI", 9, "bold"), padx=6, pady=6)
        pill.grid(row=0, column=1, rowspan=2, sticky="e")

        chooser = ttk.Frame(outer, style="Card.TFrame", padding=(16, 13))
        chooser.grid(row=1, column=0, sticky="ew", pady=(16, 12))
        chooser.columnconfigure(1, weight=1)
        ttk.Label(chooser, text="案卷文件夹", style="Paper.TLabel", font=("Microsoft YaHei UI", 10, "bold")).grid(row=0, column=0, padx=(0, 12))
        self.path_var = tk.StringVar()
        self.path_entry = ttk.Entry(chooser, textvariable=self.path_var)
        self.path_entry.grid(row=0, column=1, sticky="ew", padx=(0, 8))
        self.choose_btn = ttk.Button(chooser, text="选择文件夹", style="Secondary.TButton", command=self.choose_folder)
        self.choose_btn.grid(row=0, column=2, padx=(0, 8))
        self.scan_btn = ttk.Button(chooser, text="开始检查", style="Primary.TButton", command=self.start_scan)
        self.scan_btn.grid(row=0, column=3)
        self.stop_btn = ttk.Button(chooser, text="停止", style="Stop.TButton", command=self.stop_scan, state="disabled")
        self.stop_btn.grid(row=0, column=4, padx=(8, 0))
        ttk.Label(chooser, text="可包含多份 PDF；子文件夹不扫描。隐藏目录 .case_scan_work 用来保存进度、隔离件和恢复记录。", style="PaperMuted.TLabel").grid(row=1, column=0, columnspan=5, sticky="w", pady=(9, 0))

        stats = ttk.Frame(outer)
        stats.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        for i in range(4):
            stats.columnconfigure(i, weight=1, uniform="stat")
        self.count_vars: dict[str, tk.StringVar] = {}
        cards = [
            ("total", "本次检查", COLORS["ink"], "份案卷"),
            ("completed", "自动整理完成", COLORS["green"], "已改名并复读通过"),
            ("needs_review", "需要你核对", COLORS["amber"], "原件和文件名均未动"),
            ("quarantined", "已隔离", COLORS["red"], "空白或明显残缺"),
        ]
        for i, (key, caption, color, hint) in enumerate(cards):
            card = tk.Frame(stats, bg=COLORS["paper"], highlightbackground=COLORS["line"], highlightthickness=1, padx=16, pady=11)
            card.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 10, 0))
            var = tk.StringVar(value="—")
            self.count_vars[key] = var
            tk.Label(card, textvariable=var, bg=COLORS["paper"], fg=color, font=("Microsoft YaHei UI", 21, "bold")).pack(anchor="w")
            tk.Label(card, text=caption, bg=COLORS["paper"], fg=COLORS["ink"], font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w", pady=(1, 0))
            tk.Label(card, text=hint, bg=COLORS["paper"], fg=COLORS["muted"], font=("Microsoft YaHei UI", 8)).pack(anchor="w", pady=(1, 0))

        self.progress_frame = ttk.Frame(outer)
        self.progress_frame.grid(row=3, column=0, sticky="ew", pady=(0, 10))
        self.progress_frame.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(self.progress_frame, mode="indeterminate", style="Horizontal.TProgressbar")
        self.progress.grid(row=0, column=0, sticky="ew", pady=(0, 5))
        self.status_var = tk.StringVar(value="请选择放有扫描 PDF 的文件夹，然后开始检查。")
        ttk.Label(self.progress_frame, textvariable=self.status_var, style="Muted.TLabel").grid(row=1, column=0, sticky="w")
        self.progress_frame.grid_remove()

        body = ttk.Frame(outer)
        body.grid(row=4, column=0, sticky="nsew")
        body.columnconfigure(0, weight=7, uniform="main")
        body.columnconfigure(1, weight=5, uniform="main")
        body.rowconfigure(0, weight=1)

        left = tk.Frame(body, bg=COLORS["paper"], highlightbackground=COLORS["line"], highlightthickness=1)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        list_head = tk.Frame(left, bg=COLORS["paper"])
        list_head.grid(row=0, column=0, sticky="ew", padx=15, pady=(12, 8))
        tk.Label(list_head, text="检查结果", bg=COLORS["paper"], fg=COLORS["ink"], font=("Microsoft YaHei UI", 11, "bold")).pack(side="left")
        self.list_hint = tk.Label(list_head, text="", bg=COLORS["paper"], fg=COLORS["muted"], font=("Microsoft YaHei UI", 9))
        self.list_hint.pack(side="right")
        tree_wrap = tk.Frame(left, bg=COLORS["paper"])
        tree_wrap.grid(row=1, column=0, sticky="nsew")
        tree_wrap.columnconfigure(0, weight=1)
        tree_wrap.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(tree_wrap, columns=("status", "source", "result"), show="headings", selectmode="browse")
        self.tree.heading("status", text="结论")
        self.tree.heading("source", text="原文件")
        self.tree.heading("result", text="处理结果")
        self.tree.column("status", width=110, minwidth=95, stretch=False, anchor="w")
        self.tree.column("source", width=200, minwidth=140, stretch=False, anchor="w")
        self.tree.column("result", width=280, minwidth=180, stretch=True, anchor="w")
        self.tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self._empty_list()

        right = tk.Frame(body, bg=COLORS["paper"], highlightbackground=COLORS["line"], highlightthickness=1)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(3, weight=1)
        tk.Label(right, text="核对详情", bg=COLORS["paper"], fg=COLORS["ink"], font=("Microsoft YaHei UI", 11, "bold")).grid(row=0, column=0, sticky="w", padx=18, pady=(14, 8))
        self.detail_title_var = tk.StringVar(value="选中左侧一份案卷查看")
        tk.Label(right, textvariable=self.detail_title_var, bg=COLORS["paper"], fg=COLORS["ink"], font=("Microsoft YaHei UI", 12, "bold"), anchor="w", justify="left", wraplength=410).grid(row=1, column=0, sticky="ew", padx=18)
        self.detail_msg_var = tk.StringVar(value="这里会写清楚为什么能自动处理，或为什么需要你核对。")
        tk.Label(right, textvariable=self.detail_msg_var, bg=COLORS["paper"], fg=COLORS["muted"], font=("Microsoft YaHei UI", 9), anchor="w", justify="left", wraplength=410).grid(row=2, column=0, sticky="ew", padx=18, pady=(7, 9))
        pages_wrap = tk.Frame(right, bg=COLORS["paper"])
        pages_wrap.grid(row=3, column=0, sticky="nsew", padx=18)
        pages_wrap.columnconfigure(0, weight=1)
        pages_wrap.rowconfigure(0, weight=1)
        self.pages = ttk.Treeview(pages_wrap, columns=("page", "kind", "direction", "op"), show="headings", selectmode="none", height=8)
        self.pages.heading("page", text="页")
        self.pages.heading("kind", text="页面类型")
        self.pages.heading("direction", text="方向依据")
        self.pages.heading("op", text="处理")
        self.pages.column("page", width=40, minwidth=36, stretch=False, anchor="center")
        self.pages.column("kind", width=145, minwidth=100, stretch=True, anchor="w")
        self.pages.column("direction", width=125, minwidth=95, stretch=False, anchor="w")
        self.pages.column("op", width=78, minwidth=65, stretch=False, anchor="w")
        self.pages.grid(row=0, column=0, sticky="nsew")
        pg_scroll = ttk.Scrollbar(pages_wrap, orient="vertical", command=self.pages.yview)
        pg_scroll.grid(row=0, column=1, sticky="ns")
        self.pages.configure(yscrollcommand=pg_scroll.set)
        self.page_note_var = tk.StringVar(value="")
        tk.Label(right, textvariable=self.page_note_var, bg=COLORS["paper"], fg=COLORS["muted"], font=("Microsoft YaHei UI", 9), anchor="w", justify="left", wraplength=410).grid(row=4, column=0, sticky="ew", padx=18, pady=(9, 10))
        tk.Frame(right, bg=COLORS["line"], height=1).grid(row=5, column=0, sticky="ew")
        self.review_actions = tk.Frame(right, bg=COLORS["paper"])
        self.review_actions.grid(row=6, column=0, sticky="ew", padx=18, pady=(11, 0))
        self.manual_btn = ttk.Button(self.review_actions, text="人工核对并确认…", style="Primary.TButton", command=self.open_manual_dialog)
        self.restore_btn = ttk.Button(self.review_actions, text="还原原件", style="Secondary.TButton", command=self.restore_selected)
        self.purge_btn = ttk.Button(self.review_actions, text="永久清空…", style="Stop.TButton", command=self.purge_selected)
        actions = tk.Frame(right, bg=COLORS["paper"])
        actions.grid(row=7, column=0, sticky="ew", padx=18, pady=(8, 12))
        self.open_btn = ttk.Button(actions, text="打开案卷文件夹", style="Secondary.TButton", command=self.open_folder, state="disabled")
        self.open_btn.pack(side="left")
        self.copy_btn = ttk.Button(actions, text="复制目标文件名", style="Secondary.TButton", command=self.copy_name, state="disabled")
        self.copy_btn.pack(side="left", padx=(8, 0))

        footer = ttk.Frame(outer)
        footer.grid(row=5, column=0, sticky="ew", pady=(12, 0))
        footer.columnconfigure(0, weight=1)
        self.gap_var = tk.StringVar(value="检查完成后，这里会提示相邻文号之间有没有缺号。")
        self.gap_label = tk.Label(footer, textvariable=self.gap_var, bg=COLORS["bg"], fg=COLORS["muted"], font=("Microsoft YaHei UI", 9), anchor="w", justify="left", wraplength=820)
        self.gap_label.grid(row=0, column=0, sticky="w")
        tk.Label(footer, text=f"本地版 {APP_VERSION}", bg=COLORS["bg"], fg=COLORS["muted"], font=("Microsoft YaHei UI", 8)).grid(row=0, column=1, sticky="e")

    # ---------- 列表和详情 ----------
    def _empty_list(self) -> None:
        self.tree.tag_configure("empty", foreground=COLORS["muted"])
        self.tree.insert("", "end", iid="__empty", values=("", "还没有检查结果", "选好文件夹后点「开始检查」"), tags=("empty",))

    def _populate(self, report: dict[str, Any]) -> None:
        self.report = report
        for row in self.tree.get_children():
            self.tree.delete(row)
        for row in self.pages.get_children():
            self.pages.delete(row)
        self.item_by_iid.clear()
        self.tree.tag_configure("ok", background="#F3FAF5", foreground=COLORS["green"])
        self.tree.tag_configure("review", background="#FFFAEF", foreground=COLORS["amber"])
        self.tree.tag_configure("quarantine", background="#FBF4F2", foreground=COLORS["red"])
        self.tree.tag_configure("skip", background=COLORS["paper"], foreground=COLORS["muted"])
        items = report.get("items") or []
        for item in items:
            iid = str(item["index"])
            self.item_by_iid[iid] = item
            status = item["status"]
            if status == "completed":
                label, result, tag = "已整理", item.get("target_name") or "", "ok"
            elif status == "skipped_known":
                label, result, tag = "此前已整理", f"已存在  {item.get('original_name', '')}", "skip"
            elif status == "quarantined":
                label = "整份空白" if item.get("reason_code") == "whole_blank" else "明显残缺"
                result, tag = "隔离路径安全", "quarantine"
            elif status == "resolved_kept":
                label, result, tag = "已保留原件", "已按你的选择保留，不再自动处理", "skip"
            elif status == "resolved_purged":
                label, result, tag = "已清空隔离件", "已按你的选择永久清空，无法恢复", "skip"
            else:
                label, result, tag = "需核对", item.get("reason_label") or item.get("message") or "", "review"
            self.tree.insert("", "end", iid=iid, values=(label, item.get("original_name") or "", result), tags=(tag,))
        summary = report.get("summary") or {}
        self.count_vars["total"].set(str(summary.get("total", len(items))))
        self.count_vars["completed"].set(str(summary.get("committed", 0)))
        self.count_vars["needs_review"].set(str(summary.get("needs_review", 0)))
        self.count_vars["quarantined"].set(str(summary.get("quarantined", 0)))
        already = int(summary.get("already_done", 0) or 0)
        self.list_hint.config(text=f"另有 {already} 份此前已整理，本次跳过" if already else "")
        if items:
            self.tree.selection_set(str(items[0]["index"]))
            self.tree.focus(str(items[0]["index"]))
            self._show_item(items[0])
        else:
            self.detail_title_var.set("这个文件夹里没有 PDF")
            self.detail_msg_var.set("请确认选择了正确的案卷文件夹。程序只扫描该文件夹第一层的 PDF，不扫描子文件夹。")
            self.page_note_var.set("")
            self._clear_pages()
        self._hide_review_actions()
        self._render_gaps(report.get("sequence_missing") or [])
        self.open_btn.config(state="normal" if self.scan_root else "disabled")
        self.copy_btn.config(state="disabled")

    def _clear_pages(self) -> None:
        for row in self.pages.get_children():
            self.pages.delete(row)

    def _render_gaps(self, gaps: list[dict[str, Any]]) -> None:
        if not gaps:
            self.gap_var.set("缺号检查：本次已整理成功的同序列案卷中，未发现连续文号中间缺号。")
            self.gap_label.config(fg=COLORS["green"])
            return
        parts = []
        for gap in gaps:
            missing = "、".join(str(x) for x in gap.get("missing") or [])
            parts.append(missing)
        self.gap_var.set("可能的缺号（只比较本次已整理成功、机关简称/类别/年份相同的案卷，不推断历史卷宗）：" + "；".join(parts))
        self.gap_label.config(fg=COLORS["amber"])

    def _on_select(self, _event: Any = None) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        item = self.item_by_iid.get(selection[0])
        if item:
            self._show_item(item)

    def _show_item(self, item: dict[str, Any]) -> None:
        self._clear_pages()
        self._manual_item = None
        self._hide_review_actions()
        status = item["status"]
        original = item.get("original_name") or ""
        target = item.get("target_name")
        self.detail_title_var.set(original or "（无文件）")
        message = item.get("message") or item.get("reason_label") or ""
        if status == "completed":
            self.detail_msg_var.set(f"{message}\n新文件名：{target}")
            self.page_note_var.set("每页均已复核：按全卷统一方向调正，文书页独立复读方向与标题，照片/低文字页只做无损结构校验。")
            self.copy_btn.config(state="normal")
        elif status == "skipped_known":
            self.detail_msg_var.set("这份文件此前已整理并通过校验，本次没有重复处理，也不会重复改名。")
            self.page_note_var.set("本次没有重新读取此文件内容。")
            self.copy_btn.config(state="disabled")
        elif status in models.AUTO_QUARANTINE or status == "quarantined":
            reason = item.get("reason_code") or ""
            if reason == "whole_blank":
                self.detail_msg_var.set(message + "\n空白页没有被删掉；整份文件原样移到了隔离区。")
                self.page_note_var.set("隔离路径：案卷文件夹 \\.case_scan_work\\quarantine\\ 。要留下原件请点「还原原件」；确认确实不需要，才点「永久清空」。")
            else:
                self.detail_msg_var.set(message + "\n程序没有删除任何页面；整份文件原样移到了隔离区，请人工确认是否漏扫。")
                self.page_note_var.set("隔离路径：案卷文件夹 \\.case_scan_work\\quarantine\\ 。可以还原原件；确认确实残缺且不需要，才永久清空。")
            self.copy_btn.config(state="disabled")
            if not self._busy:
                self._show_quarantine_actions(item)
        elif status == "resolved_kept":
            self.detail_msg_var.set(message or "已按你的选择保留原件，后续不再自动整理或隔离。")
            self.page_note_var.set("原件已回到案卷文件夹；如果补充或替换了文件，新文件仍然可以重新检查。")
            self.copy_btn.config(state="disabled")
        elif status == "resolved_purged":
            self.detail_msg_var.set(message or "隔离件已按你的选择永久清空。")
            self.page_note_var.set("这次清空只影响选中的那一份隔离件，其他案卷没有改动。")
            self.copy_btn.config(state="disabled")
        else:
            self.detail_msg_var.set(message or "这一份尚不能自动确认，原件和文件名都没有改动。")
            tips = {
                "no_decision_number": "为什么停在这里：找到了决定书页，但没能从正文读出明确文号，请人工核对。原件没有改动。",
                "multiple_decision_numbers": "为什么停在这里：决定书页上读到了不止一个不同文号，程序不替你挑，请人工核对。",
                "number_ocr_ambiguous": "为什么停在这里：决定书文号里有容易混淆的字符或括号不全，请对照高清页确认。",
                "direction_uncertain": "为什么停在这里：整份文件里没有足够清晰的文字页可确认统一方向。请人工确认，原件没有转动。",
                "direction_conflict": "为什么停在这里：同一份文件里的清晰文字页朝向不一致，不能简单整份一起转。原件没有改动。",
                "pdf_unreadable": "请确认文件没有损坏、加密或正在被其他程序占用。无法读取的文件不会被删除或改动。",
                "ocr_failed": "本机系统 OCR 没有成功完成。可以重试；文件不会被删除或改动。",
                "verify_failed": "写后复读没有通过，程序已回退这一份，原文件及文件名保持原样。可以稍后重试或人工处理。",
            }
            self.page_note_var.set(tips.get(item.get("reason_code") or "", "需要人工确认后再处理。原件未被删除或覆盖。"))
            self.copy_btn.config(state="disabled")
            if item.get("pages") and not self._busy:
                self._manual_item = item
                self.manual_btn.pack(side="left")
                self.manual_btn.config(state="normal")
        pages = item.get("pages") or []
        for page in pages:
            ptype = PAGE_TYPE_LABELS.get(str(page.get("page_type")), str(page.get("page_type") or "—"))
            direction = DIRECTION_LABELS.get(str(page.get("direction_status")), str(page.get("direction_status") or "—"))
            corr = page.get("correction")
            if page.get("kind") == "blank":
                op = "保留空白"
            elif isinstance(corr, int):
                op = f"顺时针转 {corr}°" if corr else "无需转动"
            else:
                op = "未改动"
            self.pages.insert("", "end", values=(page.get("page_no", "—"), ptype, direction, op))
        if not pages:
            self.pages.insert("", "end", values=("—", "没有可展示的页面结论", "—", "—"))

    # ---------- 人工核对与隔离件处置 ----------
    def _hide_review_actions(self) -> None:
        for button in (self.manual_btn, self.restore_btn, self.purge_btn):
            button.pack_forget()

    def _show_quarantine_actions(self, item: dict[str, Any]) -> None:
        if item.get("status") == "quarantined" and not self._busy:
            self._manual_item = item
            self.restore_btn.pack(side="left")
            self.purge_btn.pack(side="left", padx=(8, 0))
            self.restore_btn.config(state="normal")
            self.purge_btn.config(state="normal")

    def _restore_latest(self) -> None:
        """重开程序时仅从本地状态库读上次结果，不自动读写任何案卷。"""
        if self._busy:
            return
        raw = self.path_var.get().strip().strip('"')
        if not raw:
            return
        try:
            root = Path(raw).expanduser().resolve()
            if not root.is_dir() or not (root / WORK_DIR_NAME / "state.sqlite3").is_file():
                return
            engine = ScanEngine(root)
            latest = engine.store.latest_run()
            if not latest:
                return
            report = engine.build_report(latest["id"])
            self.scan_root = root
            self._populate(report)
            self.status_var.set("已载入这个文件夹上次的本地结果；文件有变化时请重新点「开始检查」。")
        except Exception:
            return

    def open_manual_dialog(self) -> None:
        if self._busy or not self.scan_root or not self._manual_item:
            return
        item = self._manual_item
        try:
            engine = ScanEngine(self.scan_root)
            files = engine.manual_preview_files(int(item["doc_id"]))
        except Exception as exc:
            messagebox.showwarning(APP_TITLE, f"暂时取不到核对预览：\n{exc}", parent=self)
            return
        if not files:
            messagebox.showinfo(
                APP_TITLE,
                "这一份没有可用的本机预览。\n\n可能是 PDF 读不出来，或本机 OCR 没有成功。程序没有改动原件；请修复文件后重新检查。",
                parent=self,
            )
            return
        ManualReviewDialog(self, item, files)

    def _manual_resolved(self, item: dict[str, Any], number_text: str, corrections: list[int]) -> None:
        if self._busy or not self.scan_root:
            return
        root = self.scan_root
        doc_id = int(item["doc_id"])

        def work() -> None:
            try:
                report = ScanEngine(root).manual_resolve(doc_id, number_text, corrections)
                self.events.put(("action_done", (report, doc_id, "已按你确认的文号和方向办理；改名利落完成，原件与校验均可回退。")))
            except EngineError as exc:
                self.events.put(("action_error", str(exc)))
            except Exception as exc:
                self.events.put(("error", (str(exc), traceback.format_exc(limit=4))))

        self._start_action("正在按你的确认写入并复读校验，请稍等…", work)

    def restore_selected(self) -> None:
        item = self._manual_item
        if self._busy or not self.scan_root or not item or item.get("status") != "quarantined":
            return
        name = item.get("original_name") or "须用完整路径"
        if not messagebox.askokcancel(
            APP_TITLE,
            f"把隔离的「{name}」原样放回案卷文件夹？\n\n程序不会改动内容；放回后这份文件不再自动整理或隔离。",
            parent=self,
        ):
            return
        root = self.scan_root
        doc_id = int(item["doc_id"])

        def work() -> None:
            try:
                report = ScanEngine(root).quarantine_restore(doc_id)
                self.events.put(("action_done", (report, doc_id, "隔离的原件已经放回案卷文件夹，后续不再自动处理它。")))
            except EngineError as exc:
                self.events.put(("action_error", str(exc)))
            except Exception as exc:
                self.events.put(("error", (str(exc), traceback.format_exc(limit=4))))

        self._start_action("正在还原隔离的原件…", work)

    def purge_selected(self) -> None:
        item = self._manual_item
        if self._busy or not self.scan_root or not item or item.get("status") != "quarantined":
            return
        name = item.get("original_name") or "须用完整路径"
        if not messagebox.askyesno(
            APP_TITLE,
            f"永久清空隔离的「{name}」？\n\n这只删除 .case_scan_work\\quarantine 里的那一份隔离件。\n清空后无法恢复，请先确认不是漏扫或还需要留存的原件。",
            icon="warning",
            default="no",
            parent=self,
        ):
            return
        root = self.scan_root
        doc_id = int(item["doc_id"])

        def work() -> None:
            try:
                report = ScanEngine(root).quarantine_purge(doc_id)
                self.events.put(("action_done", (report, doc_id, "隔离件已永久清空。其他案卷没有改动。")))
            except EngineError as exc:
                self.events.put(("action_error", str(exc)))
            except Exception as exc:
                self.events.put(("error", (str(exc), traceback.format_exc(limit=4))))

        self._start_action("正在清空隔离件…", work)

    def _start_action(self, message: str, work: Any) -> None:
        self._set_busy(True)
        self.stop_btn.config(state="disabled")
        self.cancel_event = None
        self.status_var.set(message)
        self.worker = threading.Thread(target=work, name="case-action-worker", daemon=True)
        self.worker.start()

    def _finish_action(self, report: dict[str, Any], doc_id: int, message: str) -> None:
        self._set_busy(False)
        self.report = report
        self._populate(report)
        for iid, item in self.item_by_iid.items():
            if int(item.get("doc_id") or 0) == doc_id:
                self.tree.selection_set(iid)
                self.tree.focus(iid)
                self.tree.see(iid)
                self._show_item(item)
                break
        self.status_var.set(message)

    # ---------- 操作 ----------
    def choose_folder(self) -> None:
        if self._busy:
            return
        initial = self.path_var.get().strip() or self.settings.get("last_root") or str(Path.home())
        chosen = filedialog.askdirectory(parent=self, title="选择放有扫描 PDF 的案卷文件夹", initialdir=initial, mustexist=True)
        if chosen:
            self.path_var.set(str(Path(chosen)))

    def start_scan(self) -> None:
        if self._busy:
            return
        raw = self.path_var.get().strip().strip('"')
        if not raw:
            messagebox.showinfo(APP_TITLE, "请先选择放有扫描 PDF 的案卷文件夹。", parent=self)
            return
        root = Path(raw).expanduser()
        try:
            root = root.resolve()
        except OSError:
            pass
        if not root.is_dir():
            messagebox.showerror(APP_TITLE, f"找不到这个文件夹：\n{root}", parent=self)
            return
        pdfs = [p for p in root.iterdir() if p.is_file() and not p.is_symlink() and p.suffix.lower() == ".pdf"]
        if not pdfs:
            messagebox.showinfo(APP_TITLE, "这个文件夹第一层没有 PDF 文件。\n请确认是否选到了上一级，或 PDF 放在子文件夹里。", parent=self)
            return
        self.scan_root = root
        self.settings["last_root"] = str(root)
        save_settings(self.settings)
        self._set_busy(True)
        self.path_var.set(str(root))
        self.status_var.set("正在准备本机识别…")
        self.cancel_event = threading.Event()

        def progress(event: dict[str, Any]) -> None:
            self.events.put(("progress", event))

        def work() -> None:
            try:
                report = ScanEngine(root, progress=progress, cancel_event=self.cancel_event).run()
                self.events.put(("done", report))
            except Exception as exc:  # 界面不展示 OCR 正文或内部隐私路径
                self.events.put(("error", (str(exc), traceback.format_exc(limit=4))))

        self.worker = threading.Thread(target=work, name="case-scan-worker", daemon=True)
        self.worker.start()

    def stop_scan(self) -> None:
        if self.cancel_event is not None:
            self.cancel_event.set()
            self.stop_btn.config(state="disabled")
            self.status_var.set("正在安全收尾：当前这一份处理完或回退后停下，不会把半成品留在案卷文件夹…")

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for button in (self.manual_btn, self.restore_btn, self.purge_btn):
            button.config(state="disabled" if busy else "normal")
        if busy:
            self.progress_frame.grid()
            self.progress.start(12)
            self.scan_btn.config(state="disabled", text="正在检查…")
            self.choose_btn.config(state="disabled")
            self.path_entry.config(state="disabled")
            self.stop_btn.config(state="normal")
        else:
            self.progress.stop()
            self.progress_frame.grid_remove()
            self.scan_btn.config(state="normal", text="开始检查")
            self.choose_btn.config(state="normal")
            self.path_entry.config(state="normal")
            self.stop_btn.config(state="disabled")

    def _pump_events(self) -> None:
        self._pump_after = None
        if self._closing:
            return
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "progress":
                    event = payload.get("event")
                    if event == "doc_started":
                        self.status_var.set("正在本机识别，请稍等。期间可以切到别的窗口，别移动或改写案卷文件。")
                    elif event == "doc_analyzed":
                        n = payload.get("pages", 0)
                        self.status_var.set(f"已读完一份（共 {n} 页），继续处理下一份…")
                    elif event == "doc_written":
                        state = "已安全落位" if payload.get("status") == "completed" else "已处理"
                        self.status_var.set(f"一份案卷{state}，继续处理下一份…")
                elif kind == "done":
                    self._finish(payload)
                elif kind == "action_done":
                    self._finish_action(*payload)
                elif kind == "action_error":
                    self._set_busy(False)
                    self.status_var.set("这项操作没有完成，原件保持原样。")
                    messagebox.showwarning(APP_TITLE, str(payload), parent=self)
                elif kind == "error":
                    self._set_busy(False)
                    message = str(payload[0])
                    self.status_var.set("本次运行没有正常完成，详细原因已写入本地日志。")
                    self._write_error_log(payload[1])
                    messagebox.showerror(APP_TITLE, f"处理过程中出现意外：\n{message}\n\n已完成的部分会保留；再次点「开始检查」会从本地状态继续或跳过已整理文件。", parent=self)
        except queue.Empty:
            pass
        if not self._closing and self.winfo_exists():
            self._pump_after = self.after(80, self._pump_events)

    def destroy(self) -> None:
        """停止界面自己的定时回调，避免关窗后 Tk 再执行已销毁窗口的命令。"""
        self._closing = True
        pending, self._pump_after = self._pump_after, None
        if pending:
            try:
                self.after_cancel(pending)
            except tk.TclError:
                pass
        _release_tk_variables(self)
        super().destroy()

    def _write_error_log(self, detail: str) -> None:
        if not self.scan_root:
            return
        try:
            log = self.scan_root / WORK_DIR_NAME / "last_error.log"
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(detail, encoding="utf-8")
        except OSError:
            pass

    def _finish(self, report: dict[str, Any]) -> None:
        self._set_busy(False)
        self.report = report
        self._populate(report)
        # paused 不改变结果内容；status 字段由 run 保存在数据库里，这里只调提示。
        paused = bool(self.cancel_event is not None and self.cancel_event.is_set())
        if paused:
            self.status_var.set("已安全暂停。已落位的案卷会保留；再次点「开始检查」可接着处理其余文件。")
        else:
            s = report.get("summary") or {}
            self.status_var.set(f"检查完成：共 {s.get('total', 0)} 份，已整理 {s.get('completed', 0)} 份；原件安全，结果可逐份查看。")

    def open_folder(self) -> None:
        if self.scan_root and self.scan_root.is_dir():
            try:
                os.startfile(str(self.scan_root))  # type: ignore[attr-defined]
            except OSError:
                subprocess.Popen(["explorer", str(self.scan_root)])

    def copy_name(self) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        item = self.item_by_iid.get(selection[0])
        if item and item.get("status") == "completed" and item.get("target_name"):
            self.clipboard_clear()
            self.clipboard_append(str(item["target_name"]))
            self.copy_btn.config(text="已复制")
            self.after(1500, lambda: self.copy_btn.config(text="复制目标文件名"))

    def _on_close(self) -> None:
        if self._busy:
            if not messagebox.askokcancel(APP_TITLE, "目前还在处理一份案卷。现在退出会要求下次运行先恢复或回退未完成的写入；已经整理好的文件会保留。\n\n确定退出吗？", parent=self):
                return
            if self.cancel_event is not None:
                self.cancel_event.set()
        self.destroy()
class ManualReviewDialog(tk.Toplevel):
    """只在本机显示 OCR 原始渲染，让操作人亲自校正角度并确认文号。"""

    def __init__(self, app: CaseScanApp, item: dict[str, Any], files: list[Path]) -> None:
        super().__init__(app)
        self.app = app
        self.item = item
        self.files = files
        self.pages: list[dict[str, Any]] = list(item.get("pages") or [])
        self.suggested: list[int | None] = []
        self.corrections: list[int] = []
        for page in self.pages:
            guess = page.get("correction")
            guess = guess if isinstance(guess, int) and guess in (0, 90, 180, 270) else None
            self.suggested.append(guess)
            self.corrections.append(guess if guess is not None else 0)
        self.page_index = 0
        self._photo: Any = None
        self.title("人工核对并确认 · " + APP_TITLE)
        self.geometry("1180x860")
        self.minsize(1040, 780)
        self.configure(bg=COLORS["bg"])
        self.transient(app)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.bind("<Escape>", lambda _event: self._cancel())
        self._build()
        self._render_page()

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)
        head = tk.Frame(self, bg=COLORS["bg"])
        head.grid(row=0, column=0, sticky="ew", padx=26, pady=(18, 10))
        tk.Label(head, text="人工核对：看原图，再决定方向并核对文号", bg=COLORS["bg"], fg=COLORS["ink"], font=("Microsoft YaHei UI", 17, "bold")).pack(anchor="w")
        tk.Label(
            head,
            text="这一步不会调用任何模型：只有你点击「确认并整理」后，程序才按你确认的结果写入。取消则原件和文件名都不动。",
            bg=COLORS["bg"], fg=COLORS["muted"], font=("Microsoft YaHei UI", 10),
        ).pack(anchor="w", pady=(4, 0))

        body = tk.Frame(self, bg=COLORS["bg"])
        body.grid(row=1, column=0, sticky="nsew", padx=26)
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, minsize=376)
        body.rowconfigure(0, weight=1)

        left = tk.Frame(body, bg="#25322F", highlightbackground=COLORS["line"], highlightthickness=1)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        self.preview_status_var = tk.StringVar()
        tk.Label(left, textvariable=self.preview_status_var, bg="#25322F", fg="#EEF5F1", font=("Microsoft YaHei UI", 10, "bold"), padx=14, pady=10).grid(row=0, column=0, sticky="w")
        self.preview_label = tk.Label(left, bg="#25322F", fg="#D6E2DC", font=("Microsoft YaHei UI", 11), justify="center")
        self.preview_label.grid(row=1, column=0, sticky="nsew", padx=14)
        nav = tk.Frame(left, bg="#25322F")
        nav.grid(row=2, column=0, pady=12)
        self.prev_btn = ttk.Button(nav, text="上一页", style="Secondary.TButton", command=lambda: self._move_page(-1))
        self.prev_btn.pack(side="left")
        self.page_pos_var = tk.StringVar()
        tk.Label(nav, textvariable=self.page_pos_var, bg="#25322F", fg="#EEF5F1", font=("Microsoft YaHei UI", 10), padx=18).pack(side="left")
        self.next_btn = ttk.Button(nav, text="下一页", style="Secondary.TButton", command=lambda: self._move_page(1))
        self.next_btn.pack(side="left")

        right = tk.Frame(body, bg=COLORS["paper"], highlightbackground=COLORS["line"], highlightthickness=1)
        right.grid(row=0, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        inner = tk.Frame(right, bg=COLORS["paper"])
        inner.grid(row=0, column=0, sticky="nsew", padx=20, pady=16)
        inner.columnconfigure(0, weight=1)
        tk.Label(inner, text="你确认本次的处理", bg=COLORS["paper"], fg=COLORS["ink"], font=("Microsoft YaHei UI", 13, "bold")).grid(row=0, column=0, sticky="w")
        tk.Label(
            inner, text="左侧白页是原件本机预览。先检查每页朝向与文字；方向不对就在本页转正，再核对文号。",
            bg=COLORS["paper"], fg=COLORS["muted"], font=("Microsoft YaHei UI", 9), justify="left", wraplength=330,
        ).grid(row=1, column=0, sticky="w", pady=(5, 12))
        self.page_kind_var = tk.StringVar()
        tk.Label(inner, textvariable=self.page_kind_var, bg=COLORS["paper"], fg=COLORS["ink"], font=("Microsoft YaHei UI", 10, "bold"), justify="left", wraplength=330).grid(row=2, column=0, sticky="w")
        self.suggestion_var = tk.StringVar()
        tk.Label(inner, textvariable=self.suggestion_var, bg=COLORS["paper"], fg=COLORS["muted"], font=("Microsoft YaHei UI", 9), justify="left", wraplength=330).grid(row=3, column=0, sticky="w", pady=(4, 7))
        turn_row = tk.Frame(inner, bg=COLORS["paper"])
        turn_row.grid(row=4, column=0, sticky="w")
        self.left_btn = ttk.Button(turn_row, text="↺ 向左转 90°", style="Secondary.TButton", command=lambda: self._turn(-90))
        self.left_btn.pack(side="left")
        self.right_btn = ttk.Button(turn_row, text="↻ 向右转 90°", style="Secondary.TButton", command=lambda: self._turn(90))
        self.right_btn.pack(side="left", padx=(8, 0))
        self.reset_btn = ttk.Button(inner, text="回到程序建议的方向", style="Secondary.TButton", command=self._reset_suggestion)
        self.reset_btn.grid(row=5, column=0, sticky="w", pady=(8, 0))
        tk.Label(inner, text="方向是相对原始页面顺时针额外转动。每改一次，预览会随之转动；空白页保持原样。", bg=COLORS["paper"], fg=COLORS["muted"], font=("Microsoft YaHei UI", 9), justify="left", wraplength=330).grid(row=6, column=0, sticky="w", pady=(8, 0))
        tk.Frame(inner, bg=COLORS["line"], height=1).grid(row=7, column=0, sticky="ew", pady=13)
        tk.Label(inner, text="决定书文号（必填）", bg=COLORS["paper"], fg=COLORS["ink"], font=("Microsoft YaHei UI", 10, "bold")).grid(row=8, column=0, sticky="w")
        tk.Label(inner, text="请对照决定书正文，逐字输入机关简称、类别、年份和编号。不要根据缺号去猜。", bg=COLORS["paper"], fg=COLORS["muted"], font=("Microsoft YaHei UI", 9), justify="left", wraplength=330).grid(row=9, column=0, sticky="w", pady=(4, 6))
        self.number_var = tk.StringVar(value=str(self.item.get("number") or ""))
        self.number_entry = ttk.Entry(inner, textvariable=self.number_var, font=("Microsoft YaHei UI", 11))
        self.number_entry.grid(row=10, column=0, sticky="ew")
        tk.Label(inner, text="例：××卫公罚〔2026〕0001号。程序会核对格式和位数，不联网查证。", bg=COLORS["paper"], fg=COLORS["muted"], font=("Microsoft YaHei UI", 9), justify="left", wraplength=330).grid(row=11, column=0, sticky="w", pady=(5, 0))
        tk.Frame(inner, bg=COLORS["line"], height=1).grid(row=12, column=0, sticky="ew", pady=13)
        self.large_btn = ttk.Button(inner, text="用本机看图程序打开大图", style="Secondary.TButton", command=self._open_large)
        self.large_btn.grid(row=13, column=0, sticky="w")
        self.confirm_btn = ttk.Button(inner, text="确认并整理这一份", style="Primary.TButton", command=self._confirm)
        self.confirm_btn.grid(row=14, column=0, sticky="ew", pady=(13, 0))
        self.cancel_btn = ttk.Button(inner, text="取消，不改原件", style="Secondary.TButton", command=self._cancel)
        self.cancel_btn.grid(row=15, column=0, sticky="ew", pady=(8, 0))
        tk.Label(inner, text="人工确认也会留下写入前备份，并通过原有的校验与回退保护。预览只保存在本机隐藏工作目录。", bg=COLORS["paper"], fg=COLORS["muted"], font=("Microsoft YaHei UI", 9), justify="left", wraplength=330).grid(row=16, column=0, sticky="w", pady=(9, 0))

    def _render_page(self) -> None:
        if not self.pages:
            self.destroy()
            return
        page = self.pages[self.page_index]
        total = len(self.pages)
        corr = self.corrections[self.page_index]
        kind = PAGE_TYPE_LABELS.get(str(page.get("page_type")), str(page.get("page_type") or "待确认"))
        self.preview_status_var.set(f"第 {self.page_index + 1} 页 / 共 {total} 页    ·    当前预览：顺时针额外转 {corr}°")
        self.page_pos_var.set(f"{self.page_index + 1} / {total}")
        self.page_kind_var.set(f"正在核对：第 {page.get('page_no', self.page_index + 1)} 页 · {kind}")
        guess = self.suggested[self.page_index]
        if guess is None:
            suggestion = "程序未能判断本页方向，请你自己看图选择。"
        elif guess == corr:
            suggestion = f"程序原建议：顺时针额外转 {guess}°。若预览已正，可保持不动。"
        else:
            suggestion = f"程序原建议：顺时针额外转 {guess}°；你当前选择的是 {corr}°。"
        self.suggestion_var.set(suggestion)
        self.prev_btn.config(state="normal" if self.page_index > 0 else "disabled")
        self.next_btn.config(state="normal" if self.page_index < total - 1 else "disabled")
        blank = page.get("kind") == "blank"
        state = "disabled" if blank else "normal"
        self.left_btn.config(state=state)
        self.right_btn.config(state=state)
        self.reset_btn.config(state="disabled" if blank or guess == corr else "normal")
        self._show_preview()

    def _show_preview(self) -> None:
        from PIL import Image, ImageTk

        self._photo = None
        if self.page_index >= len(self.files) or not self.files[self.page_index].is_file():
            self.preview_label.config(image="", text="这一页的本机预览不可用。\n请取消后重试；原件尚未改动。")
            return
        try:
            with Image.open(self.files[self.page_index]) as src:
                image = src.convert("RGB")
            angle = self.corrections[self.page_index] % 360
            if angle:
                image = image.rotate(-angle, expand=True, resample=Image.Resampling.BICUBIC)
            max_w, max_h = 690, 620
            ratio = min(max_w / image.width, max_h / image.height, 1.0)
            if ratio < 1.0:
                image = image.resize((max(1, int(image.width * ratio)), max(1, int(image.height * ratio))), Image.Resampling.LANCZOS)
            self._photo = ImageTk.PhotoImage(image)
            self.preview_label.config(image=self._photo, text="")
        except Exception:
            self.preview_label.config(image="", text="预览图像暂时无法显示。\n你仍可选择取消；原件尚未改动。")

    def _turn(self, delta: int) -> None:
        if self.pages[self.page_index].get("kind") == "blank":
            return
        self.corrections[self.page_index] = (self.corrections[self.page_index] + delta) % 360
        self._render_page()

    def _reset_suggestion(self) -> None:
        guess = self.suggested[self.page_index]
        if guess is not None:
            self.corrections[self.page_index] = guess
            self._render_page()

    def _move_page(self, delta: int) -> None:
        new = self.page_index + delta
        if 0 <= new < len(self.pages):
            self.page_index = new
            self._render_page()

    def _open_large(self) -> None:
        from PIL import Image

        if self.page_index >= len(self.files) or not self.files[self.page_index].is_file():
            messagebox.showinfo(APP_TITLE, "这一页的本机预览不可用。", parent=self)
            return
        try:
            with Image.open(self.files[self.page_index]) as src:
                image = src.convert("RGB")
            angle = self.corrections[self.page_index] % 360
            if angle:
                image = image.rotate(-angle, expand=True, resample=Image.Resampling.BICUBIC)
            out = self.files[self.page_index].parent / "_ui_review_large.png"
            image.save(out, "PNG")
            os.startfile(str(out))  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showwarning(APP_TITLE, f"暂时打不开大图：\n{exc}", parent=self)

    def _confirm(self) -> None:
        raw = self.number_var.get().strip()
        if not raw:
            messagebox.showwarning(APP_TITLE, "请先填写决定书文号。\n必须对照左侧预览或决定书原文逐字核对。", parent=self)
            self.number_entry.focus_set()
            return
        candidates = extract_number_candidates(raw)
        if len(candidates) != 1:
            messagebox.showwarning(APP_TITLE, "没有识别为规范文号。\n请按原文完整填写：机关简称 + 类别 + 〔年份〕 + 编号 + 号，例如：××卫公罚〔2026〕0001号。", parent=self)
            self.number_entry.focus_set()
            return
        candidate = candidates[0]
        if candidate.get("ambiguous"):
            messagebox.showwarning(APP_TITLE, "文号里有容易混淆的字母或括号。\n请把字母 O 改成数字 0，并使用成对的括号（〔〕或圆括号）后重试。", parent=self)
            self.number_entry.focus_set()
            return
        canonical = candidate["number"]
        parts = []
        for i, angle in enumerate(self.corrections):
            if self.pages[i].get("kind") == "blank":
                parts.append(f"第{i + 1}页 空白保留")
            elif angle:
                parts.append(f"第{i + 1}页 顺时针额外转{angle}°")
            else:
                parts.append(f"第{i + 1}页 保持原方向")
        detail = (
            f"将按你人工核对的结果整理这一份：\n\n文号：{canonical}\n" + "；".join(parts)
            + "\n\n程序仍会复读校验或做无损结构校验；写入前保留可回退备份。\n确认按以上内容整理吗？"
        )
        if not messagebox.askokcancel("确认人工核对结果", detail, parent=self):
            return
        self.destroy()
        self.app._manual_resolved(self.item, canonical, list(self.corrections))

    def destroy(self) -> None:
        _release_tk_variables(self)
        super().destroy()

    def _cancel(self) -> None:
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="案卷扫描整理（本地离线桌面版）")
    parser.add_argument("--root", help="可选：直接打开指定案卷文件夹")
    parser.add_argument("--auto", action="store_true", help="配合 --root：打开后立即开始检查（本机验收用）")
    args = parser.parse_args(argv)
    app = CaseScanApp(root=args.root, auto_start=args.auto)
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
