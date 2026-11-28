"""Build and browse local searchable archives from the desktop."""

from collections import deque
import json
import os
from pathlib import Path
import re
from shutil import copyfile
import subprocess
import sys
from tempfile import TemporaryDirectory
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from archive_fields_ui import ArchiveClauses, ArchiveFields
from archive_navigation import ArchiveNavigation
from archive_redaction_ui import RedactionDialog
from archive_structure_ui import ArchiveStructure
from archive_tables_ui import ArchiveTables

from document_archive import read_archive, restore_member, search_archive, original_page, SUFFIX
from file_publish import publish_files


FILETYPES = [("StudyOCR 归档", "*" + SUFFIX)]


class ArchiveBuild(tk.Toplevel):
    def __init__(self, root, source, target, image_preview):
        super().__init__(root)
        self.transient(root)
        self.title("建立可搜索归档")
        self.target, self.image_preview = target, image_preview
        self.cancelled = False
        self.status = tk.StringVar(value="正在读取原件…")
        box = ttk.Frame(self, padding=14)
        box.pack(fill="both", expand=True)
        ttk.Label(box, textvariable=self.status, width=42).pack(anchor="w")
        ttk.Button(box, text="取消", command=self.cancel).pack(anchor="e", pady=(10, 0))
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.temp = TemporaryDirectory(prefix="studyocr-archive-ui-")
        directory = Path(self.temp.name)
        self.pending = directory / ("pending" + SUFFIX)
        self.error_log = directory / "progress.log"
        cli = ([str(Path(sys.executable).with_name("ocr-cli.exe"))] if getattr(sys, "frozen", False)
               else [sys.executable, "-m", "ocr_cli"])
        env = dict(os.environ, TEMP=str(directory), TMP=str(directory), PYTHONIOENCODING="utf-8")
        try:
            with self.error_log.open("wb") as errors:
                self.process = subprocess.Popen([*cli, "archive", "create", str(source), "--output",
                                                 str(self.pending), "--progress"],
                                                cwd=Path(__file__).resolve().parent, env=env,
                                                stdout=subprocess.DEVNULL, stderr=errors,
                                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError:
            self.temp.cleanup()
            self.destroy()
            raise
        self.grab_set()
        self.after(250, self.poll)

    def cancel(self):
        if self.process.poll() is None:
            self.cancelled = True
            self.status.set("正在取消归档…")
            self.process.terminate()

    def poll(self):
        exit_code = self.process.poll()
        with self.error_log.open(encoding="utf-8", errors="replace") as stream:
            lines = deque(stream, maxlen=30)
        for line in reversed(lines):
            if match := re.fullmatch(r"archive-page (\d+) (\d+)\s*", line):
                if not self.cancelled:
                    self.status.set(f"正在处理第 {match[1]} / {match[2]} 页")
                break
        if exit_code is None:
            self.after(350, self.poll)
            return
        root = self.master
        try:
            if self.cancelled:
                return
            if exit_code:
                raw = "".join(lines)
                error = raw.strip()
                for index, line in reversed(list(enumerate(lines))):
                    if line.strip() == "{":
                        try:
                            error = json.loads("".join(list(lines)[index:]))["error"]
                        except (ValueError, KeyError):
                            pass
                        break
                raise ValueError(error[-700:] or f"归档进程退出，错误码 {exit_code}")
            publish_files(((self.target, lambda path: copyfile(self.pending, path)),))
        except (OSError, ValueError) as error:
            messagebox.showerror("归档失败", str(error), parent=self)
        else:
            self.destroy()
            self.temp.cleanup()
            open_archive(root, self.target, self.image_preview)
            return
        finally:
            if self.winfo_exists():
                self.destroy()
                self.temp.cleanup()


class ArchiveView(tk.Toplevel):
    def __init__(self, root, path, image_preview, data):
        super().__init__(root)
        self.path, self.data = path, data
        self.number = 0
        self.redaction = None
        self.temp = TemporaryDirectory(prefix="studyocr-archive-view-")
        self.source = Path(self.temp.name) / ("original" + Path(data["original"]["name"]).suffix)
        self.title(f"归档 · {data['original']['name']}")
        self.geometry("1080x730")
        self.transient(root)
        self.protocol("WM_DELETE_WINDOW", self.close)
        actions = ttk.Frame(self, padding=7)
        actions.pack(fill="x")
        ttk.Button(actions, text="恢复原件…", command=lambda: self.save(original=True)).pack(side="left")
        ttk.Button(actions, text="另存可搜索 PDF…", command=lambda: self.save(original=False)).pack(side="left", padx=4)
        ttk.Button(actions, text="脱敏分享…", command=lambda: self.redact(image_preview)).pack(side="left")
        self.navigation = ArchiveNavigation(actions, len(data["pages"]), self.display)
        self.navigation.pack(side="left", padx=(8, 0))
        self.page_status = tk.StringVar(value="等待显示原件")
        ttk.Label(actions, textvariable=self.page_status).pack(side="left", padx=8)

        panes = ttk.Panedwindow(self, orient="horizontal")
        panes.pack(fill="both", expand=True)
        self.preview = image_preview(panes, None, selectable=False)
        self.zoom = 1
        ttk.Button(actions, text="适应窗口", command=lambda: self.set_zoom(1)).pack(side="right")
        ttk.Button(actions, text="放大", command=lambda: self.set_zoom(min(4, self.zoom * 1.4))).pack(
            side="right", padx=4)
        panes.add(self.preview, weight=3)
        tabs = ttk.Notebook(panes)
        panes.add(tabs, weight=2)
        right = ttk.Frame(tabs, padding=(6, 4, 7, 7))
        tabs.add(right, text="搜索文字")
        row = ttk.Frame(right)
        row.pack(fill="x")
        self.query = tk.StringVar()
        entry = ttk.Entry(row, textvariable=self.query)
        entry.pack(side="left", fill="x", expand=True)
        entry.bind("<Return>", lambda event: self.search())
        ttk.Button(row, text="搜索", command=self.search).pack(side="left", padx=(4, 0))
        self.summary = tk.StringVar(value="搜索文档并双击结果，在原页标出对应行。")
        ttk.Label(right, textvariable=self.summary).pack(anchor="w", pady=5)
        self.results = ttk.Treeview(right, columns=("page", "text"), show="headings", selectmode="browse")
        self.results.heading("page", text="页码")
        self.results.heading("text", text="匹配文字")
        self.results.column("page", width=46, stretch=False)
        self.results.column("text", width=260)
        bar = ttk.Scrollbar(right, orient="vertical", command=self.results.yview)
        self.results.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.results.pack(side="left", fill="both", expand=True)
        self.results.bind("<Double-1>", lambda event: self.locate())
        self.results.bind("<Return>", lambda event: self.locate())
        self.hits = ()
        self.fields = ArchiveFields(tabs, self)
        tabs.add(self.fields, text="字段候选")
        tabs.add(ArchiveClauses(tabs, self), text="条款导航")
        self.tables = ArchiveTables(tabs, self)
        tabs.add(self.tables, text="表格导出")
        self.structure = ArchiveStructure(tabs, self)
        tabs.add(self.structure, text="文档结构")
        self.grab_set()
        self.after_idle(lambda: self.display(1))

    def display(self, number, bounds=None):
        pages = self.data["pages"]
        if not 1 <= number <= len(pages):
            return
        if number != self.number and (self.tables.future is not None or self.structure.pending):
            return
        try:
            if number != self.number:
                if not self.source.exists():
                    restore_member(self.path, self.source, original=True)
                image = original_page(self.source, number)
                if list(image.size) != pages[number - 1]["size"]:
                    raise ValueError("原页尺寸与归档索引不一致")
                self.preview.show_image(image)
                if self.zoom != 1:
                    self.preview.set_zoom(self.zoom)
                self.number = number
            self.preview.review = bounds
            self.preview.draw_boxes()
            if bounds:
                self.preview.center_on(bounds)
            self.navigation.show(number)
            labels = {"embedded": "原有文字层", "ocr": "本地 OCR", "empty": "未提取到文字"}
            self.page_status.set(f"原页 {number} / {len(pages)} · {labels[pages[number - 1]['text_source']]}")
        except (OSError, ValueError, RuntimeError) as error:
            messagebox.showerror("原件预览", str(error), parent=self)

    def set_zoom(self, value):
        self.zoom = value
        self.preview.set_zoom(value)
        if self.preview.review:
            self.preview.center_on(self.preview.review)

    def search(self):
        self.hits = search_archive(self.data, self.query.get())
        self.results.delete(*self.results.get_children())
        for index, hit in enumerate(self.hits[:500]):
            self.results.insert("", "end", iid=str(index), values=(hit.page, hit.text))
        total = len(self.hits)
        self.summary.set(f"{total} 行匹配" + (" · 显示前 500 行" if total > 500 else ""))

    def locate(self):
        if selected := self.results.selection():
            hit = self.hits[int(selected[0])]
            self.display(hit.page, hit.bounds)

    def save(self, *, original):
        name = self.data["original"]["name"]
        if not original:
            name = Path(name).stem + "_可搜索.pdf"
        suffix = Path(name).suffix
        target = filedialog.asksaveasfilename(parent=self, initialfile=name, defaultextension=suffix,
                                              filetypes=[("归档文件", "*" + suffix)], confirmoverwrite=False)
        if target:
            try:
                restore_member(self.path, Path(target), original=original)
            except (OSError, ValueError) as error:
                messagebox.showerror("另存失败", str(error), parent=self)
                return
            messagebox.showinfo("另存完成", Path(target).name, parent=self)

    def redact(self, image_preview):
        if self.redaction is not None and self.redaction.winfo_exists():
            self.redaction.lift()
        elif self.tables.future is not None or self.structure.pending:
            messagebox.showinfo("脱敏分享", "当前页正在识别表格或文档结构，请稍候。", parent=self)
        elif self.number and self.source.exists():
            self.redaction = RedactionDialog(self, image_preview)

    def close(self):
        if self.redaction is not None and self.redaction.winfo_exists():
            self.redaction.lift()
            return False
        if self.tables.future is not None or self.structure.pending:
            messagebox.showinfo("识别中", "当前页正在识别，请稍候。", parent=self)
            return False
        if not self.fields.can_close():
            return False
        if not self.structure.can_close():
            return False
        self.temp.cleanup()
        self.destroy()
        return True


def open_archive(root, path, image_preview):
    try:
        data = read_archive(path)
    except (OSError, ValueError) as error:
        messagebox.showerror("打开归档失败", str(error), parent=root)
    else:
        ArchiveView(root, path, image_preview, data)
