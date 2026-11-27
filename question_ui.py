"""Question review panel beside the source image."""

from dataclasses import replace
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import messagebox, ttk
from uuid import uuid4

from question_detection import propose_questions, refresh_questions
from question_regions import Question, QuestionPart, QuestionRole, ROLE_LABELS, WORKSHEET_TEXT_ROLES


class QuestionPanel(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent, padding=6)
        self.app = app
        self.history = []
        self.summary = tk.StringVar()

        actions = ttk.Frame(self)
        actions.pack(fill="x", pady=(0, 4))
        ttk.Button(actions, text="检测题目", command=self.detect).pack(side="left")
        ttk.Button(actions, text="回原图", command=self.locate).pack(side="left", padx=4)
        edit = ttk.Menubutton(actions, text="调整")
        edit.pack(side="left")
        menu = tk.Menu(edit, tearoff=False)
        edit.configure(menu=menu)
        menu.add_command(label="收录到错题本", command=self.collect)
        menu.add_command(label="导出学生版与教师版…", command=self.app.open_worksheet)
        menu.add_separator()
        menu.add_command(label="按框选新增题", command=self.add_question)
        for label, command in (("添加框选区域", self.add_part), ("更改区域类型", self.change_role)):
            roles = tk.Menu(menu, tearoff=False)
            for role, name in ROLE_LABELS.items():
                roles.add_command(label=name, command=lambda role=role, action=command: action(role))
            menu.add_cascade(label=label, menu=roles)
        menu.add_command(label="用框选调整边界", command=self.resize_part)
        menu.add_command(label="校订练习用正文…", command=self.edit_worksheet_text)
        menu.add_separator()
        menu.add_command(label="从此区域拆题", command=self.split)
        menu.add_command(label="与下一题合并", command=self.merge)
        menu.add_command(label="确认此题", command=self.confirm)
        menu.add_command(label="移除选中题或区域", command=self.remove)
        menu.add_command(label="撤销题目调整", command=self.undo)

        ttk.Label(self, textvariable=self.summary).pack(anchor="w", pady=(1, 4))
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(body, columns=("source",), selectmode="browse")
        self.tree.heading("#0", text="题目／区域")
        self.tree.heading("source", text="原图")
        self.tree.column("#0", width=230, minwidth=120)
        self.tree.column("source", width=115, minwidth=80)
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Double-1>", self.double_click)
        self.tree.bind("<Control-z>", self.undo)
        self.refresh()

    def reset(self):
        self.history.clear()
        self.refresh()

    def refresh(self, selected=None):
        names = {page.id: page.name for page in self.app.draft.pages}
        expanded = {item for item in self.tree.get_children() if self.tree.item(item, "open")}
        self.tree.delete(*self.tree.get_children())
        questions = self.app.draft.questions
        confirmed = sum(question.manual for question in questions)
        status = (f"共 {len(questions)} 题 · 待核对 {len(questions) - confirmed} 题"
                  if questions else "识别图片后检测题目，或在原图框选后手动新增。")
        self.summary.set(status)
        for question in questions:
            first = question.parts[0]
            figure_count = sum(part.role == QuestionRole.FIGURE for part in question.parts)
            label = ("✓ " if question.manual else "") + question.label
            if figure_count:
                label += f"  ·  图表 {figure_count}"
            self.tree.insert("", "end", question.id, text=label,
                             values=(names[first.page_id],), open=question.id in expanded)
            for index, part in enumerate(question.parts):
                self.tree.insert(question.id, "end", f"{question.id}:{index}",
                                 text=ROLE_LABELS[part.role] + (" · 已校订" if part.worksheet_text else ""),
                                 values=(names[part.page_id],))
        if selected and self.tree.exists(selected):
            self.tree.selection_set(selected)
            self.tree.see(selected)

    def detect(self):
        app = self.app
        if app.busy:
            return
        pages = app.draft.document_pages()
        if not any(page.scan and page.scan.lines for page in pages):
            app.status.set("请先识别要分区的图片")
            return
        app.busy = True
        app.update_buttons()
        app.status.set("正在检测题目分区…")
        inbox = Queue()

        def worker():
            try:
                inbox.put((propose_questions(pages), None))
            except Exception as error:
                inbox.put(((), error))

        Thread(target=worker, daemon=True).start()
        app.root.after(80, self.finish_detection, pages, inbox)

    def finish_detection(self, pages, inbox):
        app = self.app
        try:
            proposals, error = inbox.get_nowait()
        except Empty:
            app.root.after(80, self.finish_detection, pages, inbox)
            return
        app.busy = False
        app.update_buttons()
        if error is not None:
            app.status.set("题目分区检测失败")
            messagebox.showerror("题目分区", str(error), parent=app.root)
            return
        questions = refresh_questions(app.draft.questions, proposals, [page.id for page in pages])
        self.apply(questions)
        app.status.set(f"检测到 {len(proposals)} 个题目候选，请核对原图与图表。")

    def current(self):
        chosen = self.tree.selection()
        if not chosen or self.app.busy:
            return None
        key, separator, suffix = chosen[0].rpartition(":")
        if not self.tree.parent(chosen[0]):
            key, separator = chosen[0], ""
        for index, question in enumerate(self.app.draft.questions):
            if question.id == key:
                return index, question, int(suffix) if separator else None
        return None

    def double_click(self, event):
        if self.tree.identify_region(event.x, event.y) in ("tree", "cell"):
            self.locate()

    def locate(self):
        if selected := self.current():
            _, question, part_index = selected
            self.app.locate_source(question.parts[part_index or 0])

    def collect(self):
        if selected := self.current():
            self.app.notebook_panel.add_question(selected[1])

    def apply(self, questions, selected=None):
        before = self.app.draft.questions
        questions = tuple(questions)
        if before != questions:
            self.history.append(before)
            del self.history[:-30]
            self.app.draft.questions = questions
            self.app.mark_dirty()
            self.refresh(selected)

    def replace_current(self, index, replacements, selected=None, *, count=1):
        questions = self.app.draft.questions
        self.apply((*questions[:index], *replacements, *questions[index + count:]), selected)

    def from_selection(self, role):
        if self.app.busy:
            return None
        if self.app.page and self.app.selection:
            return QuestionPart.from_page(self.app.page, self.app.selection, role)
        self.app.status.set("请先在左侧原图拖动框选")
        return None

    def add_question(self):
        if part := self.from_selection(QuestionRole.STEM):
            question = Question(uuid4().hex, "手动题目", (part,), True)
            self.apply((*self.app.draft.questions, question), question.id)

    def add_part(self, role):
        selected = self.current()
        if selected and (part := self.from_selection(role)):
            index, question, part_index = selected
            parts = question.parts
            at = len(parts) if part_index is None else part_index + 1
            self.replace_current(index, (question.edited((*parts[:at], part, *parts[at:])),),
                                 f"{question.id}:{at}")

    def change_part(self, change):
        selected = self.current()
        if not selected or selected[2] is None:
            self.app.status.set("请展开题目并选择要调整的区域")
            return
        index, question, part_index = selected
        if part := change(question.parts[part_index]):
            parts = list(question.parts)
            parts[part_index] = part
            self.replace_current(index, (question.edited(parts),), f"{question.id}:{part_index}")

    def change_role(self, role):
        self.change_part(lambda part: replace(part, role=role,
                                              worksheet_text=part.worksheet_text if role in WORKSHEET_TEXT_ROLES else ""))

    def edit_worksheet_text(self):
        def edit(part):
            if part.role not in WORKSHEET_TEXT_ROLES:
                self.app.status.set("请选择题干或选项区域校订练习用正文")
                return None
            return self.app.review_worksheet_text(part)

        self.change_part(edit)

    def resize_part(self):
        self.change_part(lambda part: self.from_selection(part.role))

    def split(self):
        selected = self.current()
        if not selected or not selected[2]:
            self.app.status.set("请展开题目，选择新题开始的区域")
            return
        index, question, part_index = selected
        first, second = question.split(part_index)
        self.replace_current(index, (first, second), second.id)

    def merge(self):
        if selected := self.current():
            index, question, _ = selected
            questions = self.app.draft.questions
            if index + 1 >= len(questions):
                self.app.status.set("已经是最后一题")
                return
            self.replace_current(index, (question.merge(questions[index + 1]),), question.id, count=2)

    def confirm(self):
        if selected := self.current():
            index, question, _ = selected
            self.replace_current(index, (question.edited(question.parts),), question.id)
            self.app.status.set("已确认此题，重新检测会保留它")

    def remove(self):
        if selected := self.current():
            index, question, part_index = selected
            if part_index is None or len(question.parts) == 1:
                self.replace_current(index, ())
            else:
                parts = question.parts
                self.replace_current(index, (question.edited(parts[:part_index] + parts[part_index + 1:]),),
                                     question.id)

    def undo(self, event=None):
        if not self.app.busy and self.history:
            self.app.draft.questions = self.history.pop()
            self.app.mark_dirty()
            self.refresh()
            self.app.status.set("已撤销上一次题目调整")
        return "break"
