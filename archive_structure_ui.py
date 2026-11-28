"""Inspect and correct the order, roles and associations of archive blocks."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from archive_fields_ui import table
from archive_structure import ROLES
from archive_structure_review import decision, load_structure_reviews, reviewed_structure, save_structure_reviews, structure_review_path
from document_archive import combine_archive_pdf
from export_page_ui import ExportPagesDialog
from study import PdfOrigin
from structured_export import export_archive_bundle
from structured_export_ui import BundleDialog, select_destination


class StructureEdit(simpledialog.Dialog):
    def __init__(self, parent, item, options):
        self.item = item
        self.options = options
        super().__init__(parent, "校订结构")

    def body(self, parent):
        item = self.item
        roles = ("table",) if item.kind == "table" else ("heading", "body", "footnote", "running", "caption")
        self.roles = roles
        ttk.Label(parent, text="角色").grid(row=0, column=0, sticky="w", pady=4)
        self.role = ttk.Combobox(parent, values=tuple(ROLES[k] for k in roles), state="readonly")
        self.role.grid(row=0, column=1, sticky="ew")
        self.role.current(roles.index(item.kind))
        ttk.Label(parent, text="标题层级").grid(row=1, column=0, sticky="w", pady=4)
        self.level = ttk.Combobox(parent, values=("1", "2", "3", "4"), state="readonly", width=8)
        self.level.grid(row=1, column=1, sticky="w")
        self.level.set(str(item.level or 1))
        ttk.Label(parent, text="上一页续表" if item.kind == "table" else "关联图表").grid(
            row=2, column=0, sticky="w", pady=4)
        values = [f"第 {part.page} 页 · {ROLES[part.kind]} {part.label or i + 1} · 上沿 {part.bounds.top}"
                  for i, part in enumerate(self.options)]
        self.target = ttk.Combobox(parent, values=("无", *values), width=32, state="readonly")
        self.target.grid(row=2, column=1, sticky="ew")
        selected = item.continued_from if item.kind == "table" else item.target
        self.target.current(next((i for i, part in enumerate(self.options, 1) if part.id == selected), 0))
        self.role.bind("<<ComboboxSelected>>", lambda event: self.states())
        self.states()
        return self.role

    def states(self):
        kind = self.roles[self.role.current()]
        self.level.configure(state="readonly" if kind == "heading" else "disabled")
        self.target.configure(state="readonly" if kind in ("caption", "table") else "disabled")

    def validate(self):
        kind = self.roles[self.role.current()]
        index = self.target.current()
        linked = self.options[index - 1].id if index > 0 else None
        self.result = replace(self.item, kind=kind, level=int(self.level.get()) if kind == "heading" else 0,
                              target=linked if kind == "caption" else None,
                              continued_from=linked if kind == "table" else None)
        return True


class ArchiveStructure(ttk.Frame):
    def __init__(self, parent, view):
        super().__init__(parent, padding=4)
        self.view = view
        self.path = structure_review_path(view.path)
        self.pending = None
        self.pages = {}
        self.page = None
        self.export_order = ()
        self.load_error = ""
        try:
            self.saved = load_structure_reviews(self.path, view.data)
        except (OSError, ValueError) as error:
            self.saved, self.load_error = {}, str(error)
        self.reviews = dict(self.saved)

        top = ttk.Frame(self)
        top.pack(fill="x", pady=(0, 4))
        self.analyze = ttk.Button(top, text="分析当前页", command=self.start)
        self.analyze.pack(side="left")
        export = ttk.Menubutton(top, text="导出…")
        export.pack(side="left", padx=3)
        menu = tk.Menu(export, tearoff=False)
        menu.add_command(label="Markdown 和 JSON…", command=self.export_bundle)
        menu.add_command(label="合册为可搜索 PDF…", command=self.export_combined_pdf)
        export.configure(menu=menu)
        self.save_button = ttk.Button(top, text="保存结构复核", command=self.save)
        self.save_button.pack(side="right")
        tools = ttk.Frame(self)
        tools.pack(fill="x", pady=(0, 4))
        for name, command in (("上移", lambda: self.move(-1)), ("下移", lambda: self.move(1)),
                              ("移至…", self.move_to), ("校订…", self.edit), ("查看关联", self.link)):
            ttk.Button(tools, text=name, command=command).pack(side="left", padx=(0, 3))
        self.note = tk.StringVar(value=self.load_error or "分析后可按顺序逐项核对，双击回原页。")
        ttk.Label(self, textvariable=self.note, wraplength=370).pack(anchor="w")
        self.details = ttk.Label(self, wraplength=370, justify="left")
        self.details.pack(side="bottom", fill="x", pady=4)
        self.tree = table(self, (("order", "序", 39, False), ("role", "角色", 68, False),
                                 ("column", "栏", 48, False), ("text", "内容", 210, True)))
        self.tree.bind("<<TreeviewSelect>>", lambda event: self.describe())
        self.tree.bind("<Double-1>", lambda event: self.locate())
        self.tree.bind("<Return>", lambda event: self.locate())

    def start(self):
        number = self.view.number
        if self.pending or not number or not self.view.source.exists() or self.view.tables.future is not None:
            return
        if number in self.pages and (number == 1 or number - 1 in self.pages):
            self.show(self.pages[number])
            return
        self.analyze.state(["disabled"])
        self.note.set(f"正在分析第 {number} 页…")
        self.pending = self.after_idle(self.analyze_pages, number)

    def analyze_pages(self, number):
        try:
            pages = reviewed_structure(self.view.source, self.view.data,
                                       tuple(range(max(1, number - 1), number + 1)), self.reviews)
        except Exception as error:
            self.note.set(f"结构分析失败 · {error}")
            return
        finally:
            self.pending = None
            self.analyze.state(["!disabled"])
        self.pages.update((page.number, page) for page in pages)
        self.show(pages[-1])

    def show(self, page, selected=None):
        self.page = page
        self.tree.delete(*self.tree.get_children())
        for index, item in enumerate(page.blocks, 1):
            caption = f"{ROLES[item.kind]} {item.level}" if item.level else ROLES[item.kind]
            description = item.text or item.label
            if item.target or item.continued_from:
                description = "↗ " + description
            self.tree.insert("", "end", iid=item.id,
                             values=(index, caption, item.column or "—", " ".join(description.split())[:140]))
        pending = " · 有未保存更改" if self.saved != self.reviews else ""
        self.note.set(self.load_error or f"第 {page.number} 页 · {len(page.blocks)} 项结构{pending}")
        if selected:
            self.tree.selection_set(selected)
            self.tree.see(selected)
        self.describe()

    def selected(self):
        keys = self.tree.selection()
        if self.page and keys:
            return next((item for item in self.page.blocks if item.id == keys[0]), None)
        return None

    def describe(self):
        item = self.selected()
        label = ""
        if item:
            label = f"{ROLES[item.kind]} · 第 {item.page} 页\n{item.text[:210]}"
            if item.continued_from:
                label += "\n续表关联 · 可跳到上一页"
            elif item.target:
                label += "\n已关联原页图表"
            elif item.kind == "caption":
                label += "\n尚未关联图表"
        self.details.configure(text=label)

    def locate(self):
        if (item := self.selected()) and not self.pending:
            self.view.display(item.page, item.bounds)

    def link(self):
        item = self.selected()
        if not item or self.pending:
            return
        linked = item.continued_from or item.target
        page = self.pages.get(item.page - 1) if item.continued_from else self.page
        if linked and page:
            target = next((candidate for candidate in page.blocks if candidate.id == linked), None)
            if target:
                self.view.display(target.page, target.bounds)

    def move(self, offset):
        if (item := self.selected()) and not self.pending:
            self.place(item, self.page.blocks.index(item) + offset)

    def move_to(self):
        if (item := self.selected()) and not self.pending:
            index = simpledialog.askinteger("调整阅读顺序", "输入该条目的新序号", parent=self,
                                            initialvalue=self.page.blocks.index(item) + 1,
                                            minvalue=1, maxvalue=len(self.page.blocks))
            if index is not None:
                self.place(item, index - 1)

    def place(self, item, index):
        items = list(self.page.blocks)
        if 0 <= index < len(items) and items[index] != item:
            items.remove(item)
            items.insert(index, item)
            self.change(items, item.id)

    def edit(self):
        item = self.selected()
        if not item or item.kind == "figure" or self.pending:
            return
        self.locate()
        page = self.pages.get(item.page - 1) if item.kind == "table" else self.page
        roles = ("table",) if item.kind == "table" else ("figure", "table")
        options = tuple(candidate for candidate in (page.blocks if page else ()) if candidate.kind in roles)
        replacement = StructureEdit(self, item, options).result
        if replacement and replacement != item:
            self.change((replacement if part.id == item.id else part for part in self.page.blocks), item.id)

    def change(self, items, selected):
        page = replace(self.page, blocks=tuple(items))
        self.pages[page.number] = page
        self.reviews[page.number] = tuple(decision(item) for item in page.blocks)
        self.show(page, selected)

    def save(self):
        if self.saved != self.reviews:
            try:
                save_structure_reviews(self.path, self.view.data, self.reviews, original=self.saved)
            except (OSError, ValueError) as error:
                messagebox.showerror("保存结构复核失败", str(error), parent=self)
                return False
            self.saved = dict(self.reviews)
            if self.page:
                item = self.selected()
                self.show(self.page, item.id if item else None)
        return True

    def can_close(self):
        if self.saved == self.reviews:
            return True
        answer = messagebox.askyesnocancel("结构复核", "关闭前保存结构复核吗？", parent=self)
        return answer is False or (answer is True and self.save())

    def export_bundle(self):
        if self.pending or self.view.tables.future is not None or not self.view.number or not self.view.source.exists():
            return
        selection = BundleDialog(self, "research", archive=True).result
        if selection is None:
            return
        template, scope = selection
        if scope == "custom":
            pages = self.choose_pages()
            if not pages:
                return
        elif scope == "all":
            pages = tuple(range(1, len(self.view.data["pages"]) + 1))
        else:
            pages = (self.view.number,)
        target = select_destination(self, "StudyOCR-结构文档")
        if target is None:
            return
        try:
            self.configure(cursor="watch")
            self.update_idletasks()
            result = export_archive_bundle(target, template, self.view.source, self.view.data, pages, self.reviews)
        except Exception as error:
            messagebox.showerror("结构文档导出失败", str(error), parent=self)
        else:
            self.note.set(f"已导出 Markdown 和 JSON · {result['pages']} 页 · {result['assets']} 张裁片")
        finally:
            self.configure(cursor="")

    def choose_pages(self):
        total = len(self.view.data["pages"])
        name = self.view.data["original"]["name"]
        pages = tuple(SimpleNamespace(id=str(number), name=f"第 {number} 页",
                                      pdf_origin=PdfOrigin(name, number, total, 72, "archive"),
                                      scan=None, split_origin=None, capture_at="", duplicate=False)
                      for number in range(1, total + 1))
        label = {"embedded": "原有文字层", "ocr": "本地 OCR", "empty": "无文字"}

        def status(page):
            return label[self.view.data["pages"][int(page.id) - 1]["text_source"]]

        selected = ExportPagesDialog(self, pages, tuple(map(str, self.export_order)), status_for=status).result
        if selected:
            self.export_order = tuple(map(int, selected))
            return self.export_order
        return ()

    def export_combined_pdf(self):
        if self.pending or self.view.tables.future is not None:
            return
        if not (pages := self.choose_pages()):
            return
        name = filedialog.asksaveasfilename(parent=self, title="另存合册 PDF", defaultextension=".pdf",
                                           initialfile="可搜索合册.pdf", filetypes=[("PDF", "*.pdf")],
                                           confirmoverwrite=False)
        if not name:
            return
        try:
            self.configure(cursor="watch")
            self.update_idletasks()
            result = combine_archive_pdf(self.view.path, pages, Path(name))
        except Exception as error:
            messagebox.showerror("PDF 合册失败", str(error), parent=self)
        else:
            self.note.set(f"已保存可搜索合册 · {result['pages']} 页")
        finally:
            self.configure(cursor="")

    def destroy(self):
        if self.pending:
            self.after_cancel(self.pending)
        super().destroy()
