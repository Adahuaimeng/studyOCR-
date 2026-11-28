"""The compact workbook notebook and its entry editor."""

from dataclasses import replace
from pathlib import Path
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText
from uuid import uuid4

from question_regions import QuestionPart, QuestionRole, ROLE_LABELS
from study_notebook import EntryKind, EntryMode, NotebookEntry, parse_topics, search_key, seed_transcript


class EntryDialog(simpledialog.Dialog):
    def __init__(self, parent, entry, pages, *, creating):
        self.entry = entry
        self.pages = pages
        self.creating = creating
        super().__init__(parent, "收录到错题本" if creating else "编辑错题本条目")

    def body(self, parent):
        parent.columnconfigure(1, weight=1)
        self.values = {}
        fields = (
            ("title", "名称", self.entry.title, ()),
            ("kind", "类型", self.entry.kind, tuple(EntryKind)),
            ("subject", "学科", self.entry.subject, ()),
            ("chapter", "章节", self.entry.chapter, ()),
            ("topics", "知识点", "、".join(self.entry.topics), ()),
            ("mode", "整理方式", self.entry.mode, tuple(EntryMode)),
        )
        for row, (key, label, value, choices) in enumerate(fields):
            ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", padx=(0, 9), pady=3)
            variable = self.values[key] = tk.StringVar(value=value)
            if choices:
                widget = ttk.Combobox(parent, values=choices, textvariable=variable, state="readonly")
            else:
                widget = ttk.Entry(parent, textvariable=variable)
            widget.grid(row=row, column=1, sticky="ew", pady=3)
            if key == "title":
                initial = widget
                initial.selection_range(0, "end")
        ttk.Label(parent, text="多个知识点用顿号或逗号分隔。").grid(row=6, column=1, sticky="w")
        content = self.content = ttk.Frame(parent)
        content.grid(row=7, column=0, columnspan=2, sticky="nsew", pady=6)
        controls = ttk.Frame(content)
        controls.pack(fill="x")
        self.hint = tk.StringVar()
        ttk.Label(controls, textvariable=self.hint).pack(side="left")
        ttk.Button(controls, text="填入已有 OCR", command=self.load_ocr).pack(side="right")
        self.text = ScrolledText(content, height=8, width=51, wrap="word")
        self.text.pack(fill="both", expand=True, pady=(4, 0))
        self.text.insert("1.0", self.entry.transcript)
        self.values["mode"].trace_add("write", self.show_mode)
        self.show_mode()
        return initial

    def show_mode(self, *_):
        if self.values["mode"].get() == EntryMode.TRANSCRIPT:
            self.content.grid()
            self.hint.set("可直接输入或校对转写文本。")
        else:
            self.content.grid_remove()

    def load_ocr(self):
        before = self.text.get("1.0", "end-1c").strip()
        if before and not messagebox.askyesno("替换转写", "用已有 OCR 替换当前文本？", parent=self):
            return
        candidate = seed_transcript(replace(self.entry, kind=EntryKind(self.values["kind"].get())), self.pages)
        if candidate:
            self.text.delete("1.0", "end")
            self.text.insert("1.0", candidate)
            self.hint.set("已填入 OCR 候选，请对照原图核对。")
        else:
            self.hint.set("框内暂无可用 OCR，可手动输入。")

    def validate(self):
        values = {key: variable.get().strip() for key, variable in self.values.items()}
        mode = EntryMode(values["mode"])
        transcript = self.text.get("1.0", "end-1c").strip()
        if not values["title"] or (mode == EntryMode.TRANSCRIPT and not transcript):
            messagebox.showwarning("条目内容", "请输入名称及所选转写方式需要的正文。", parent=self)
            return False
        if (not self.creating and self.entry.transcript and mode != EntryMode.TRANSCRIPT
                and not messagebox.askyesno("更改整理方式", "保存为此方式后将移除此条目的转写正文。是否继续？",
                                            parent=self)):
            return False
        self.result = replace(self.entry, title=values["title"], mode=mode, kind=EntryKind(values["kind"]),
                              subject=values["subject"], chapter=values["chapter"],
                              topics=parse_topics(values["topics"]),
                              transcript=transcript if mode == EntryMode.TRANSCRIPT else "")
        return True


class NotebookPanel(ttk.Frame):
    def __init__(self, parent, app, image_preview):
        super().__init__(parent, padding=5)
        self.app = app
        self.image_preview = image_preview
        actions = ttk.Frame(self)
        actions.pack(fill="x", pady=(0, 4))
        for label, action in (("收录框选", self.add_selection), ("编辑", self.edit),
                              ("回原图", self.locate)):
            ttk.Button(actions, text=label, command=action).pack(side="left", padx=(0, 3))
        more = ttk.Menubutton(actions, text="更多")
        more.pack(side="left")
        menu = tk.Menu(more, tearoff=False)
        more.configure(menu=menu)
        for label, action in (("查看保留图像", self.show_image), ("上移", lambda: self.move(-1)),
                              ("下移", lambda: self.move(1)), ("移除", self.remove),
                              ("导出学生版与教师版…", lambda: self.app.open_worksheet(notebook=True)),
                              ("导出 Markdown 和 JSON…", lambda: self.app.export_structure_bundle(scope="notebook"))):
            menu.add_command(label=label, command=action)

        filters = ttk.Frame(self)
        filters.pack(fill="x")
        self.filters = {}
        for key, label in (("subject", "学科"), ("chapter", "章节"), ("topic", "知识点"), ("kind", "类型")):
            button = ttk.Menubutton(filters, text=label)
            button.pack(side="left", padx=(0, 3))
            value = tk.StringVar()
            menu = tk.Menu(button, tearoff=False)
            menu.configure(postcommand=lambda key=key: self.filter_menu(key))
            button.configure(menu=menu)
            self.filters[key] = (label, value, button, menu)

        search = ttk.Frame(self)
        search.pack(fill="x", pady=4)
        ttk.Label(search, text="搜索").pack(side="left")
        self.query = tk.StringVar()
        ttk.Entry(search, textvariable=self.query, width=14).pack(side="left", fill="x", expand=True, padx=4)
        ttk.Button(search, text="清除筛选", command=self.reset_filters).pack(side="right")
        self.summary = tk.StringVar()
        ttk.Label(self, textvariable=self.summary).pack(anchor="w")

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(body, columns=("mode", "tags"), selectmode="browse")
        self.tree.heading("#0", text="条目／原图区域")
        self.tree.heading("mode", text="类型／方式")
        self.tree.heading("tags", text="标签")
        self.tree.column("#0", width=205, minwidth=90)
        self.tree.column("mode", width=108, minwidth=75)
        self.tree.column("tags", width=143, minwidth=65)
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", self.double_click)
        self.query.trace_add("write", lambda *_: self.refresh())
        self.refresh()

    @property
    def entries(self):
        return self.app.draft.notebook_entries

    def matching_entries(self):
        filters = {key: value.get() for key, (_, value, _, _) in self.filters.items()}
        return [entry for entry in self.entries if entry.matches(self.query.get(), **filters)]

    def filter_menu(self, key):
        label, current, _, menu = self.filters[key]
        menu.delete(0, "end")
        menu.add_radiobutton(label="全部" + label, variable=current, value="",
                             command=lambda: self.refresh())
        if key == "topic":
            choices = [topic for entry in self.entries for topic in entry.topics]
        elif key == "kind":
            choices = list(EntryKind)
        else:
            choices = [getattr(entry, key) for entry in self.entries if getattr(entry, key)]
        values = {search_key(choice): choice for choice in choices}
        for choice in sorted(values.values(), key=search_key):
            menu.add_radiobutton(label=choice, variable=current, value=choice,
                                 command=lambda: self.refresh())

    def reset_filters(self):
        for _, value, _, _ in self.filters.values():
            value.set("")
        if self.query.get():
            self.query.set("")
        else:
            self.refresh()

    def pages(self):
        return {page.id: page for page in self.app.draft.pages}

    def refresh(self, selected=None):
        chosen = self.tree.selection()
        selected = selected or (chosen[0] if chosen else None)
        expanded = {key for key in self.tree.get_children() if self.tree.item(key, "open")}
        self.tree.delete(*self.tree.get_children())
        visible = self.matching_entries()
        self.summary.set(f"显示 {len(visible)} / {len(self.entries)} 条" if self.entries
                         else "框选手写笔记，或从题目分区收录错题。")
        for label, value, button, _ in self.filters.values():
            current = value.get()
            button.configure(text=f"{label} · {current[:6]}" if current else label)
        pages = self.pages()
        for entry in visible:
            tags = " / ".join(filter(None, (entry.subject, entry.chapter, *entry.topics)))
            self.tree.insert("", "end", entry.id, text=entry.title,
                             values=(f"{entry.kind} · {entry.mode}", tags), open=entry.id in expanded)
            for index, region in enumerate(entry.sources):
                name = pages[region.page_id].name
                role = "原图选区" if entry.kind == EntryKind.NOTE else ROLE_LABELS[region.role]
                self.tree.insert(entry.id, "end", f"{entry.id}:{index}", text=name, values=(role,))
        if selected and self.tree.exists(selected):
            self.tree.selection_set(selected)
            self.tree.see(selected)

    def active(self):
        chosen = self.tree.selection()
        if not chosen or self.app.busy:
            return None
        key, sep, index = chosen[0].partition(":")
        entry = next((item for item in self.entries if item.id == key), None)
        return (entry, int(index) if sep else None) if entry else None

    def edit_entry(self, entry, *, creating):
        result = EntryDialog(self.app.root, entry, self.pages(), creating=creating).result
        if result is None:
            return
        updated = ((*self.entries, result) if creating else
                   tuple(result if item.id == result.id else item for item in self.entries))
        if updated != self.entries:
            self.app.draft.notebook_entries = updated
            self.app.mark_dirty()
        if creating:
            self.reset_filters()
        self.refresh(result.id)
        self.app.show_study_notebook()
        self.app.status.set(f"错题本已保存条目 · {result.title}")

    def add_selection(self):
        if self.app.busy:
            return
        if not self.app.page or not self.app.selection:
            self.app.status.set("请先在左侧原图框选要收录的区域")
            return
        page = self.app.page
        part = QuestionPart.from_page(page, self.app.selection, QuestionRole.STEM)
        entry = NotebookEntry(uuid4().hex, Path(page.name).stem + " · 笔记", EntryKind.NOTE,
                              EntryMode.IMAGE, (part,))
        self.edit_entry(entry, creating=True)

    def add_question(self, question):
        if self.app.busy:
            return
        entry = NotebookEntry(uuid4().hex, question.label, EntryKind.QUESTION, EntryMode.IMAGE,
                              question.parts, question_id=question.id)
        self.edit_entry(entry, creating=True)

    def add_clip(self, clip):
        page = self.pages()[clip.page_id]
        part = QuestionPart.from_page(page, clip.area, QuestionRole.STEM)
        entry = NotebookEntry(uuid4().hex, clip.name, EntryKind.QUESTION, EntryMode.IMAGE, (part,))
        self.edit_entry(entry, creating=True)

    def edit(self):
        if selected := self.active():
            self.edit_entry(selected[0], creating=False)

    def double_click(self, event):
        if self.tree.identify_region(event.x, event.y) in ("tree", "cell"):
            self.locate()

    def locate(self):
        if selected := self.active():
            entry, index = selected
            self.app.locate_source(entry.sources[index or 0])

    def show_image(self):
        if not (selected := self.active()):
            return
        entry, index = selected
        if entry.mode != EntryMode.IMAGE:
            self.app.status.set("仅「保留图像」的条目在此查看图像，其他条目可回原图")
            return
        window = tk.Toplevel(self.app.root)
        window.title(entry.title)
        window.geometry("720x565")
        panel = ttk.Frame(window, padding=6)
        panel.pack(fill="both", expand=True)
        toolbar = ttk.Frame(panel)
        toolbar.pack(fill="x", pady=(0, 5))
        pages = self.pages()
        choices = [f"{number}. {pages[part.page_id].name} · {ROLE_LABELS[part.role]}"
                   for number, part in enumerate(entry.sources, 1)]
        regions = ttk.Combobox(toolbar, values=choices, state="readonly", width=35)
        regions.pack(side="left", fill="x", expand=True)
        preview = self.image_preview(panel, None, selectable=False)
        preview.pack(fill="both", expand=True)

        def show_current(event=None):
            part = entry.sources[regions.current()]
            page = pages[part.page_id]
            preview.show_image(part.display_bounds(page).crop(page.image))

        ttk.Button(toolbar, text="适应窗口", command=lambda: preview.set_zoom(1)).pack(side="left", padx=3)
        ttk.Button(toolbar, text="放大", command=lambda: preview.set_zoom(min(4, preview.zoom * 1.4))).pack(side="left")
        regions.bind("<<ComboboxSelected>>", show_current)
        regions.current(index or 0)
        show_current()

    def move(self, direction):
        if not (selected := self.active()):
            return
        entry, _ = selected
        visible = self.matching_entries()
        target = visible.index(entry) + direction
        if 0 <= target < len(visible):
            entries = list(self.entries)
            first, second = entries.index(entry), entries.index(visible[target])
            entries[first], entries[second] = entries[second], entries[first]
            self.app.draft.notebook_entries = tuple(entries)
            self.app.mark_dirty()
            self.refresh(entry.id)

    def remove(self):
        if (selected := self.active()) and messagebox.askyesno(
            "移除条目", f"从错题本移除「{selected[0].title}」？", parent=self.app.root
        ):
            self.app.draft.notebook_entries = tuple(item for item in self.entries if item.id != selected[0].id)
            self.app.mark_dirty()
            self.refresh()
