"""Review archive fields against their source and navigate clause headings."""

from dataclasses import replace
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from archive_fields import FIELD_LABELS, detect_clauses, detect_fields, field, load_reviews, review_path, review_value, save_reviews
from ocr_core import Rect


class FieldDialog(simpledialog.Dialog):
    def __init__(self, parent, *, value="", kind=None):
        self.initial, self.kind = value, kind
        super().__init__(parent, "校订字段" if kind else "补录字段")

    def body(self, parent):
        self.category = ttk.Combobox(parent, state="readonly", values=tuple(FIELD_LABELS.values()), width=15)
        self.category.current(list(FIELD_LABELS).index(self.kind) if self.kind else 0)
        self.category.pack(anchor="w", pady=(0, 6))
        if self.kind:
            self.category.configure(state="disabled")
        self.value = ttk.Entry(parent, width=44)
        self.value.insert(0, self.initial)
        self.value.pack(fill="x")
        self.value.selection_range(0, "end")
        return self.value

    def validate(self):
        try:
            value = review_value(self.value.get())
        except ValueError as error:
            messagebox.showinfo("字段内容", str(error), parent=self)
            return False
        self.result = list(FIELD_LABELS)[self.category.current()], value
        return True


def table(parent, columns):
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True)
    tree = ttk.Treeview(frame, columns=[column[0] for column in columns], show="headings", selectmode="browse")
    for key, label, width, stretch in columns:
        tree.heading(key, text=label)
        tree.column(key, width=width, minwidth=32, stretch=stretch)
    scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    tree.pack(fill="both", expand=True)
    return tree


class ArchiveFields(ttk.Frame):
    def __init__(self, parent, view):
        super().__init__(parent, padding=(3, 4))
        self.view = view
        self.path = review_path(view.path)
        self.candidates = {item.id: item for item in detect_fields(view.data)}
        self.confirmed = {}
        self.load_error = ""
        try:
            self.confirmed = load_reviews(self.path, view.data)
        except (OSError, ValueError) as error:
            self.load_error = str(error)
        self.prior = dict(self.confirmed)

        actions = ttk.Frame(self)
        actions.pack(fill="x", pady=(0, 4))
        self.filter = ttk.Combobox(actions, state="readonly", width=11,
                                   values=("全部字段", *FIELD_LABELS.values(), "已确认"))
        self.filter.current(0)
        self.filter.pack(side="left")
        self.filter.bind("<<ComboboxSelected>>", lambda event: self.refresh())
        ttk.Button(actions, text="保存复核", command=self.save).pack(side="right")
        commands = ttk.Frame(self)
        commands.pack(fill="x", pady=(0, 4))
        for label, action in (("确认", self.confirm), ("校订", self.edit), ("撤销确认", self.undo),
                              ("从搜索补录", self.add)):
            ttk.Button(commands, text=label, command=action).pack(side="left", padx=(0, 3))
        self.status = tk.StringVar()
        ttk.Label(self, textvariable=self.status, wraplength=350).pack(anchor="w", pady=(0, 3))
        self.detail = ttk.Label(self, wraplength=350, justify="left")
        self.detail.pack(side="bottom", fill="x", pady=4)
        self.tree = table(self, (("state", "状态", 58, False), ("kind", "字段", 85, False),
                                 ("value", "字段值", 174, True), ("page", "页", 35, False)))
        self.tree.bind("<<TreeviewSelect>>", lambda event: self.details())
        self.tree.bind("<Double-1>", lambda event: self.locate())
        self.tree.bind("<Return>", lambda event: self.locate())
        self.refresh()

    def refresh(self, selected=None):
        rows = {**self.candidates, **self.confirmed}
        self.tree.delete(*self.tree.get_children())
        mode = self.filter.get()
        for key, item in rows.items():
            checked = key in self.confirmed
            if mode != "全部字段" and not (checked if mode == "已确认" else FIELD_LABELS[item.kind] == mode):
                continue
            state = "已确认" if checked else "待核对" if item.note else "候选"
            self.tree.insert("", "end", iid=key, values=(state, item.label, item.value, item.page))
        pending = " · 待保存" if self.confirmed != self.prior else ""
        self.status.set(self.load_error or f"{len(self.candidates)} 个候选 · {len(self.confirmed)} 项已确认{pending}")
        if selected and self.tree.exists(selected):
            self.tree.selection_set(selected)
            self.tree.see(selected)
        self.details()

    def selected(self):
        if chosen := self.tree.selection():
            key = chosen[0]
            return self.confirmed.get(key) or self.candidates.get(key)
        return None

    def details(self):
        item = self.selected()
        value = f"{item.label} · 第 {item.page} 页\n{item.evidence[:160]}" if item else "双击字段跳到原页。"
        if item and item.note:
            value += "\n" + item.note
        self.detail.configure(text=value)

    def locate(self):
        if item := self.selected():
            self.view.display(item.page, Rect(*item.bounds))

    def confirm(self):
        if item := self.selected():
            self.locate()
            self.confirmed[item.id] = item
            self.refresh(item.id)

    def edit(self):
        if item := self.selected():
            self.locate()
            result = FieldDialog(self, kind=item.kind, value=item.value).result
            if result:
                self.confirmed[item.id] = replace(item, value=result[1])
                self.refresh(item.id)

    def add(self):
        chosen = self.view.results.selection()
        if not chosen:
            messagebox.showinfo("补录字段", "请先在「搜索文字」中选中原页证据行。", parent=self)
            return
        hit = self.view.hits[int(chosen[0])]
        self.view.display(hit.page, hit.bounds)
        if result := FieldDialog(self).result:
            kind, value = result
            bounds = (hit.bounds.left, hit.bounds.top, hit.bounds.right, hit.bounds.bottom)
            item = field(kind, FIELD_LABELS[kind], value, hit.page,
                         ({"bounds": bounds, "text": hit.text},), 0)
            self.confirmed[item.id] = item
            self.filter.current(0)
            self.refresh(item.id)

    def undo(self):
        if (item := self.selected()) and item.id in self.confirmed:
            del self.confirmed[item.id]
            self.refresh(item.id)

    def save(self):
        if self.confirmed == self.prior:
            return True
        try:
            save_reviews(self.path, self.view.data, self.confirmed, prior=self.prior)
        except (OSError, ValueError) as error:
            messagebox.showerror("保存复核失败", str(error), parent=self)
            return False
        self.prior = dict(self.confirmed)
        self.refresh()
        return True

    def can_close(self):
        if self.confirmed == self.prior:
            return True
        answer = messagebox.askyesnocancel("字段复核", "关闭前保存字段复核吗？", parent=self)
        return answer is False or (answer is True and self.save())


class ArchiveClauses(ttk.Frame):
    def __init__(self, parent, view):
        super().__init__(parent, padding=(3, 4))
        self.view = view
        self.clauses = detect_clauses(view.data)
        ttk.Label(self, text=f"{len(self.clauses)} 个条款标题 · 双击回原页").pack(anchor="w", pady=4)
        self.tree = table(self, (("page", "页", 40, False), ("text", "条款", 286, True)))
        for index, item in enumerate(self.clauses):
            indent = "　" * (item.level - 1)
            self.tree.insert("", "end", iid=str(index), values=(item.page, indent + item.title))
        self.tree.bind("<Double-1>", lambda event: self.locate())
        self.tree.bind("<Return>", lambda event: self.locate())

    def locate(self):
        if selected := self.tree.selection():
            clause = self.clauses[int(selected[0])]
            self.view.display(clause.page, Rect(*clause.bounds))
