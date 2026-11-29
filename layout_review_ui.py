"""Display optional proposal roles next to the actual OCR lines before saving them."""

import tkinter as tk
from tkinter import simpledialog, ttk

from page_structure import ROLE_NAMES


STATUS = {"ready": "可确认", "stale": "识别行已变化", "protected": "保留人工校对", "unchanged": "角色相同"}


class LayoutReviewDialog(simpledialog.Dialog):
    def __init__(self, parent, source, entries, scan, show_line):
        self.source, self.entries, self.scan, self.show_line = source, entries, scan, show_line
        super().__init__(parent, "核对本地版面建议")

    def body(self, frame):
        ttk.Label(frame, text=f"建议来源 · {self.source.provider}", wraplength=680).pack(anchor="w", padx=8)
        ttk.Label(frame, text="选中要采纳的行后确认。可用 Ctrl 多选。", padding=(8, 2)).pack(anchor="w")
        wrapper = ttk.Frame(frame, padding=(8, 4))
        wrapper.pack(fill="both", expand=True)
        self.table = ttk.Treeview(wrapper, columns=("text", "role", "status"), show="headings",
                                  selectmode="extended", height=10)
        for field, label, width in (("text", "识别文字", 290), ("role", "当前 → 建议", 150),
                                    ("status", "状态", 130)):
            self.table.heading(field, text=label)
            self.table.column(field, width=width)
        scrollbar = ttk.Scrollbar(wrapper, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.table.pack(side="left", fill="both", expand=True)
        self.table.tag_configure("blocked", foreground="#656565")
        self.rows = {}
        for entry in self.entries:
            item = entry.suggestion
            line = self.scan.lines[entry.index] if entry.index is not None else None
            role = ROLE_NAMES.get(entry.current_role, "自动")
            status = STATUS[entry.status]
            if item.confidence is not None and entry.status == "ready":
                status += f" · {item.confidence:.0%}"
            self.rows[item.line_id] = entry
            self.table.insert("", "end", iid=item.line_id, values=(
                line.text if line else "—", f"{role} → {ROLE_NAMES[item.role]}", status),
                tags=() if entry.status == "ready" else ("blocked",))
        self.table.bind("<<TreeviewSelect>>", self.selection_changed)
        return self.table

    def buttonbox(self):
        actions = ttk.Frame(self, padding=8)
        self.apply_button = ttk.Button(actions, text="确认所选", command=self.ok, state="disabled")
        self.apply_button.pack(side="left")
        ttk.Button(actions, text="取消", command=self.cancel).pack(side="left", padx=6)
        actions.pack()
        self.bind("<Escape>", self.cancel)
        self.bind("<Return>", self.ok)

    def eligible_selection(self):
        return {key for key in self.table.selection() if self.rows[key].status == "ready"}

    def selection_changed(self, _event):
        selected = self.table.selection()
        if selected and (entry := self.rows[selected[0]]).index is not None:
            self.show_line(self.scan.lines[entry.index].bounds)
        self.apply_button.configure(state="normal" if self.eligible_selection() else "disabled")

    def validate(self):
        return bool(self.eligible_selection())

    def apply(self):
        self.result = self.eligible_selection()
