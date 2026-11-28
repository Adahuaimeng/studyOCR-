"""Choose source pages and their order for a single document."""

import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from page_order import METHODS, apply_suggestion, order_suggestion, split_order


class ExportPagesDialog(simpledialog.Dialog):
    def __init__(self, parent, pages, selected, *, volumes=False, status_for=None):
        self.pages = {page.id: page for page in pages}
        self.numbers = {page.id: i for i, page in enumerate(pages, 1)}
        self.selected = set(selected or self.pages)
        self.order = list(dict.fromkeys((*selected, *self.pages)))
        self.volumes = volumes
        self.status_for = status_for
        self.starts = set()
        super().__init__(parent, "分册导出" if volumes else "自选导出页面")

    def body(self, parent):
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(1, weight=1)
        hint = ("勾选要导出的页面，选择各册的起始页。"
                if self.volumes else "勾选要导出的页面。列表从上到下是合并顺序。")
        ttk.Label(parent, text=hint).grid(
            row=0, column=0, sticky="w", pady=(0, 7))
        self.table = ttk.Treeview(parent, columns=("use", "page", "name", "ocr", "evidence"), show="headings",
                                  selectmode="browse", height=11)
        for key, label, width in (("use", "卷册" if self.volumes else "导出", 55), ("page", "导入序号", 70),
                                  ("name", "页面", 235), ("ocr", "状态", 86), ("evidence", "排序线索", 320)):
            self.table.heading(key, text=label)
            self.table.column(key, width=width, stretch=key == "name", anchor="w")
        self.table.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(parent, orient="vertical", command=self.table.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        self.table.configure(yscrollcommand=scroll.set)
        buttons = ttk.Frame(parent)
        buttons.grid(row=2, column=0, sticky="ew", pady=(7, 0))
        for label, command in (("勾选／取消", self.toggle_current), ("上移", lambda: self.move(-1)),
                               ("下移", lambda: self.move(1)), ("移至…", self.move_to),
                               ("全选", lambda: self.select_all(True)),
                               ("清空", lambda: self.select_all(False)), ("恢复导入顺序", self.restore_order)):
            ttk.Button(buttons, text=label, command=command).pack(side="left", padx=(0, 4))
        if self.volumes:
            ttk.Button(buttons, text="切换分册点", command=self.toggle_break).pack(side="left", padx=(6, 0))
        hints = ttk.Frame(parent)
        hints.grid(row=3, column=0, sticky="ew", pady=(6, 0))
        self.method = ttk.Combobox(hints, state="readonly", width=18)
        self.method.pack(side="left")
        self.apply_order = ttk.Button(hints, text="应用排序建议", command=self.suggest)
        self.apply_order.pack(side="left", padx=4)
        self.conflict = ttk.Label(parent, wraplength=745, justify="left")
        self.conflict.grid(row=4, column=0, sticky="w", pady=(4, 0))
        self.caption = ttk.Label(parent)
        self.caption.grid(row=5, column=0, sticky="w", pady=(7, 0))
        self.table.bind("<ButtonRelease-1>", self.toggle_cell)
        self.table.bind("<space>", lambda _event: self.toggle_current())
        self.refresh(self.order[0] if self.order else None, analyze=True)
        return self.table

    def refresh(self, focus=None, *, analyze=False):
        selected_order = tuple(key for key in self.order if key in self.selected)
        parts = split_order(selected_order, self.starts) if self.volumes and selected_order else ()
        volume_numbers = {key: index for index, part in enumerate(parts, 1) for key in part}
        if analyze:
            self.suggestion = order_suggestion(page for key, page in self.pages.items() if key in self.selected)
            self.labels = tuple(self.suggestion.orders)
            self.evidence = {item.id: item for item in self.suggestion.evidence}
            self.method.configure(values=tuple(METHODS[key] for key in self.labels))
            if self.labels:
                self.method.current(self.labels.index(self.suggestion.recommended))
            else:
                self.method.set("无完整排序线索")
            self.apply_order.state(["!disabled"] if self.labels else ["disabled"])
            self.conflict.configure(text=" ".join(self.suggestion.conflicts), foreground="#93530e")
        self.table.delete(*self.table.get_children())
        for key in self.order:
            page = self.pages[key]
            if self.status_for:
                status = self.status_for(page)
            elif page.quality and page.quality.get("status") == "error":
                status = "识别失败"
            elif page.scan is None:
                status = "未识别"
            elif page.scan.area != page.bounds:
                status = "已识别选区"
            else:
                status = "已识别"
            item = self.evidence.get(key)
            signals = []
            if item:
                for label, value in (("原页", item.pdf), ("识别", item.printed), ("文件", item.filename)):
                    if value is not None:
                        signals.append(f"{label} {value}")
                if item.capture:
                    signals.append(item.capture.replace("T", " "))
            mark = (f"第 {volume_numbers[key]} 册" if self.volumes else "✓") if key in self.selected else "—"
            self.table.insert("", "end", iid=key, values=(
                mark, self.numbers[key], page.name, status, " · ".join(signals)))
        if focus:
            self.table.selection_set(focus)
            self.table.focus(focus)
            self.table.see(focus)
        count = f" · {len(parts)} 册" if self.volumes else ""
        self.caption.configure(text=f"已勾选 {len(self.selected)}／{len(self.pages)} 页{count}")

    def toggle_cell(self, event):
        if self.table.identify_column(event.x) == "#1" and self.table.identify_row(event.y):
            key = self.table.identify_row(event.y)
            self.table.selection_set(key)
            self.toggle_current()

    def toggle_current(self):
        if selected := self.table.selection():
            self.selected.symmetric_difference_update(selected)
            self.starts.intersection_update(self.selected)
            self.refresh(selected[0], analyze=True)
        return "break"

    def move(self, direction):
        if selected := self.table.selection():
            key = selected[0]
            self.place(key, self.order.index(key) + direction)

    def move_to(self):
        if selected := self.table.selection():
            key = selected[0]
            number = simpledialog.askinteger("移动页面", "输入页面在列表中的新序号", parent=self,
                                             initialvalue=self.order.index(key) + 1,
                                             minvalue=1, maxvalue=len(self.order))
            if number is not None:
                self.place(key, number - 1)

    def place(self, key, index):
        if 0 <= index < len(self.order) and self.order[index] != key:
            self.order.remove(key)
            self.order.insert(index, key)
            self.refresh(key)

    def select_all(self, enabled):
        self.selected = set(self.pages) if enabled else set()
        self.starts.intersection_update(self.selected)
        self.refresh(next(iter(self.table.selection()), None), analyze=True)

    def suggest(self):
        at = self.method.current()
        if at < 0:
            return
        if self.suggestion.conflicts and not messagebox.askyesno(
                "核对排序冲突", "\n".join(self.suggestion.conflicts) + "\n\n采用所选线索，继续人工核对？", parent=self):
            return
        self.order = list(apply_suggestion(self.order, self.selected, self.suggestion.orders[self.labels[at]]))
        self.refresh(next(iter(self.table.selection()), None))

    def toggle_break(self):
        key = next(iter(self.table.selection()), None)
        first = next((key for key in self.order if key in self.selected), None)
        if key in self.selected and key != first:
            self.starts.symmetric_difference_update((key,))
            self.refresh(key)

    def restore_order(self):
        focus = next(iter(self.table.selection()), None)
        self.order = list(self.pages)
        self.refresh(focus)

    def validate(self):
        if self.selected and (not self.volumes or len(split_order(self.result_order(), self.starts)) > 1):
            return True
        reason = "请至少选择两册。用「切换分册点」指定下一册的起始页。" if self.volumes else "请至少勾选一页。"
        self.caption.configure(text=reason)
        return False

    def apply(self):
        order = self.result_order()
        self.result = split_order(order, self.starts) if self.volumes else order

    def result_order(self):
        return tuple(key for key in self.order if key in self.selected)
