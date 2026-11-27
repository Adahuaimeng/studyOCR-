"""Arrange, inspect and export the paired exercise editions."""

from io import BytesIO
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from PIL import Image, ImageTk

from file_publish import publish_files
from worksheet import prepare_worksheet, worksheet_sources
from worksheet_render import paragraph_items, save_worksheet


SOURCE_LABELS = ("题目分区", "错题本")
EDITION_LABELS = ("学生版", "教师版")


class WorksheetDialog(tk.Toplevel):
    def __init__(self, app, image_preview, *, notebook=False):
        super().__init__(app.root)
        self.app = app
        self.image_preview = image_preview
        self.title("整理练习题")
        self.geometry("590x490")
        self.transient(app.root)
        body = ttk.Frame(self, padding=8)
        body.pack(fill="both", expand=True)
        actions = ttk.Frame(body)
        actions.pack(fill="x")
        ttk.Label(actions, text="题目来源").pack(side="left")
        self.source = ttk.Combobox(actions, values=SOURCE_LABELS, state="readonly", width=12)
        self.source.current(int(notebook))
        self.source.bind("<<ComboboxSelected>>", lambda event: self.reset())
        self.source.pack(side="left", padx=4)
        ttk.Button(actions, text="恢复全部", command=self.reset).pack(side="right")
        ttk.Label(body, text="按列表顺序生成两版。可移除不需要的题，并调整题序。").pack(anchor="w", pady=5)
        listing = ttk.Frame(body)
        listing.pack(fill="both", expand=True)
        self.listing = tk.Listbox(listing, exportselection=False, selectmode="extended")
        scroll = ttk.Scrollbar(listing, orient="vertical", command=self.listing.yview)
        self.listing.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.listing.pack(side="left", fill="both", expand=True)
        controls = ttk.Frame(body)
        controls.pack(fill="x", pady=(6, 0))
        for label, action in (("上移", lambda: self.move(-1)), ("下移", lambda: self.move(1)),
                              ("移除所选", self.remove)):
            ttk.Button(controls, text=label, command=action).pack(side="left", padx=(0, 4))
        ttk.Button(controls, text="检查并预览…", command=self.preview).pack(side="right")
        self.reset()
        self.grab_set()

    def reset(self):
        self.sources = list(worksheet_sources(self.app.draft, notebook=self.source.current() == 1))
        self.refresh()

    def refresh(self, selected=None):
        self.listing.delete(0, "end")
        for index, item in enumerate(self.sources, 1):
            self.listing.insert("end", f"{index}. {item.label}")
        if selected is not None:
            self.listing.selection_set(selected)
            self.listing.see(selected)

    def move(self, offset):
        selection = self.listing.curselection()
        if len(selection) == 1 and 0 <= (target := selection[0] + offset) < len(self.sources):
            position = selection[0]
            self.sources[position], self.sources[target] = self.sources[target], self.sources[position]
            self.refresh(target)

    def remove(self):
        for index in reversed(self.listing.curselection()):
            del self.sources[index]
        self.refresh()

    def preview(self):
        if not self.sources:
            messagebox.showinfo("整理练习题", "请先检测题目分区或在错题本收录错题。", parent=self)
            return
        self.configure(cursor="watch")
        self.update_idletasks()
        try:
            worksheet = prepare_worksheet(self.app.draft, self.sources)
        except (OSError, ValueError, KeyError) as error:
            messagebox.showerror("读取题目失败", str(error), parent=self)
            return
        finally:
            self.configure(cursor="")
        WorksheetPreview(self, worksheet)


class WorksheetPreview(tk.Toplevel):
    def __init__(self, chooser, worksheet):
        super().__init__(chooser)
        self.chooser = chooser
        self.app = chooser.app
        self.worksheet = worksheet
        self.reviewed = set()
        self.photos = []
        self.title("学生版与教师版预览")
        self.geometry("800x620")
        self.transient(chooser)
        self.protocol("WM_DELETE_WINDOW", self.close)
        body = ttk.Frame(self, padding=8)
        body.pack(fill="both", expand=True)
        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=(0, 6))
        self.edition = ttk.Combobox(actions, values=EDITION_LABELS, state="readonly", width=10)
        self.edition.current(0)
        self.edition.bind("<<ComboboxSelected>>", lambda event: self.refresh())
        self.edition.pack(side="left")
        self.review = tk.BooleanVar()
        self.review_button = ttk.Checkbutton(actions, text="本题学生版已核对",
                                             variable=self.review, command=self.mark_reviewed)
        self.review_button.pack(side="left", padx=8)
        self.jump = ttk.Button(actions, text="定位待处理区域", command=self.locate_issue)
        self.jump.pack(side="right")
        self.enlarge = ttk.Button(actions, text="放大查看图像…", command=self.show_picture)
        self.enlarge.pack(side="right", padx=4)

        status = self.status = tk.StringVar()
        ttk.Label(body, textvariable=status, wraplength=750).pack(anchor="w", pady=(0, 6))
        controls = ttk.Frame(body)
        controls.pack(side="bottom", fill="x", pady=(6, 0))
        self.format = ttk.Combobox(controls, values=("Word", "PDF"), state="readonly", width=8)
        self.format.current(0)
        self.format.pack(side="left")
        self.pair = ttk.Button(controls, text="导出学生版和教师版…", command=lambda: self.save(pair=True))
        self.pair.pack(side="right")
        ttk.Button(controls, text="仅导出教师版…", command=lambda: self.save(pair=False)).pack(side="right", padx=6)

        listing = ttk.Frame(body)
        listing.pack(side="left", fill="y", padx=(0, 6))
        self.numbers = tk.Listbox(listing, width=12, exportselection=False)
        self.numbers.pack(side="left", fill="y")
        scroll = ttk.Scrollbar(listing, orient="vertical", command=self.numbers.yview)
        self.numbers.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        for number in range(1, len(worksheet.teacher) + 1):
            mark = "  ⚠" if self.issues(number - 1) else ""
            self.numbers.insert("end", f"第{number}题{mark}")
        self.numbers.bind("<<ListboxSelect>>", lambda event: self.refresh())
        self.numbers.selection_set(0)
        self.content = ScrolledText(body, width=70, wrap="word", padx=8, pady=6)
        self.content.pack(side="left", fill="both", expand=True)
        self.content.tag_configure("heading", font=("Microsoft YaHei UI", 13, "bold"))
        self.content.tag_configure("callout_label", font=("Microsoft YaHei UI", 10, "bold"))
        self.refresh()
        self.grab_set()

    def close(self):
        self.destroy()
        self.chooser.grab_set()

    def index(self):
        return self.numbers.curselection()[0]

    def issues(self, index):
        return [issue for issue in self.worksheet.issues if issue.number == index + 1]

    def current_content(self):
        edition = self.worksheet.student if self.edition.current() == 0 else self.worksheet.teacher
        return edition[self.index()]

    def refresh(self):
        index = self.index()
        student = self.edition.current() == 0
        self.content.configure(state="normal")
        self.content.delete("1.0", "end")
        self.photos.clear()
        self.content.insert("end", f"第{index + 1}题\n\n", "heading")
        for role, value, part in paragraph_items((self.current_content(),)):
            if role == "heading":
                continue
            if part:
                with Image.open(BytesIO(part.png)) as image:
                    image.thumbnail((570, 250))
                    photo = ImageTk.PhotoImage(image, master=self)
                self.photos.append(photo)
                self.content.image_create("end", image=photo)
                self.content.insert("end", "\n")
            else:
                self.content.insert("end", value + "\n", role)
        self.content.configure(state="disabled")
        self.review.set(index in self.reviewed)
        self.review_button.configure(state="normal" if student and not self.issues(index) else "disabled")
        self.enlarge.configure(state="normal" if self.photos else "disabled")
        self.update_controls()

    def show_picture(self):
        pictures = [part for part in self.current_content() if part.png]
        if not pictures:
            return
        window = tk.Toplevel(self)
        window.title(f"第{self.index() + 1}题 · {self.edition.get()}图像")
        window.geometry("780x650")
        window.transient(self)
        toolbar = ttk.Frame(window, padding=5)
        toolbar.pack(fill="x")
        picker = ttk.Combobox(toolbar, values=[f"图像 {i + 1}" for i in range(len(pictures))],
                             state="readonly")
        picker.pack(side="left")
        preview = self.chooser.image_preview(window, None, selectable=False)
        preview.pack(fill="both", expand=True)

        def display(event=None):
            with Image.open(BytesIO(pictures[picker.current()].png)) as image:
                preview.show_image(image.copy())

        def close():
            window.destroy()
            self.grab_set()

        ttk.Button(toolbar, text="适应窗口", command=lambda: preview.set_zoom(1)).pack(side="left", padx=4)
        ttk.Button(toolbar, text="放大", command=lambda: preview.set_zoom(min(5, preview.zoom * 1.4))).pack(side="left")
        picker.current(0)
        picker.bind("<<ComboboxSelected>>", display)
        display()
        window.protocol("WM_DELETE_WINDOW", close)
        window.grab_set()

    def update_controls(self):
        issues = self.issues(self.index())
        messages = dict.fromkeys(issue.message for issue in issues)
        total = len(self.worksheet.student)
        state = f"学生版已核对 {len(self.reviewed)} / {total} 题"
        if messages:
            state += " · " + " ".join(messages)
        elif self.worksheet.issues:
            state += " · 其他题有待处理的分区"
        self.status.set(state)
        self.jump.configure(state="normal" if self.worksheet.issues else "disabled")
        allowed = not self.worksheet.issues and len(self.reviewed) == total
        self.pair.configure(state="normal" if allowed else "disabled")

    def mark_reviewed(self):
        index = self.index()
        if self.edition.current() != 0 or self.issues(index):
            return
        if self.review.get():
            self.reviewed.add(index)
        else:
            self.reviewed.discard(index)
        self.update_controls()

    def locate_issue(self):
        issues = self.issues(self.index()) or self.worksheet.issues
        if issues:
            self.destroy()
            self.chooser.destroy()
            self.app.result_tabs.select(self.app.question_panel)
            self.app.locate_source(issues[0].source)

    def save(self, *, pair):
        if pair and (self.worksheet.issues or len(self.reviewed) != len(self.worksheet.student)):
            return
        suffix = ".docx" if self.format.current() == 0 else ".pdf"
        filename = filedialog.asksaveasfilename(title="选择练习导出名称", initialfile="练习" + suffix,
                                               defaultextension=suffix, parent=self,
                                               confirmoverwrite=False,
                                               filetypes=[(self.format.get(), "*" + suffix)])
        if not filename:
            return
        base = Path(filename)
        if base.suffix.lower() != suffix:
            messagebox.showerror("导出练习", f"请选择 {suffix} 文件名。", parent=self)
            return
        outputs = []
        for label, student in (("学生版", True), ("教师版", False)):
            if student and not pair:
                continue
            target = base.with_stem(base.stem + "_" + label)
            if (target.exists() or target.is_symlink() or self.app.draft.protects_source(target)
                    or target.resolve() == self.app.draft_path):
                messagebox.showerror("导出练习", f"请使用新的文件名。\n{target}", parent=self)
                return
            outputs.append((target, lambda path, student=student: save_worksheet(path, self.worksheet, student=student)))
        if self.app.save_file(outputs[0][0], lambda _: publish_files(outputs)):
            self.app.status.set("已导出 · " + "、".join(target.name for target, _ in outputs))
            self.close()
            self.chooser.destroy()
