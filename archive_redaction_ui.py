"""Select and preview removal regions on a separate sharing copy."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Empty, SimpleQueue
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from archive_navigation import ArchiveNavigation
from archive_redaction import MAX_REGIONS, create_sharing_copy, painted_page, preview_source


class RedactionDialog(tk.Toplevel):
    def __init__(self, view, image_preview):
        super().__init__(view)
        self.transient(view)
        self.title("生成脱敏分享版")
        self.geometry("1000x700")
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.view = view
        self.total = len(view.data["pages"])
        self.number = 0
        self.original_image = None
        self.marks = []
        self.future = None
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.progress = SimpleQueue()
        self.paint = tk.BooleanVar(self)
        self.status = tk.StringVar(self)
        self.page_label = tk.StringVar(self)

        top = ttk.Frame(self, padding=6)
        top.pack(fill="x")
        self.navigation = ArchiveNavigation(top, self.total, self.display)
        self.navigation.pack(side="left")
        ttk.Label(top, textvariable=self.page_label).pack(side="left", padx=4)
        ttk.Checkbutton(top, text="遮盖效果预览", variable=self.paint,
                        command=self.redraw).pack(side="right", padx=(5, 0))
        ttk.Button(top, text="放大", command=lambda: self.zoom(1.4)).pack(side="right", padx=3)
        ttk.Button(top, text="适应窗口", command=lambda: self.zoom()).pack(side="right")

        panes = ttk.Panedwindow(self, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=6)
        self.preview = image_preview(panes, self.selection_changed)
        panes.add(self.preview, weight=3)
        sidebar = ttk.Frame(panes, padding=5)
        panes.add(sidebar, weight=1)
        ttk.Label(sidebar, text="在左侧拖框，点击「添加遮盖」。请检查同一信息是否还出现在其他页。",
                  wraplength=238).pack(anchor="w", pady=(0, 5))
        ttk.Label(sidebar, text="分享版省略 PDF 批注和表单。通过批注显示的章印也会省略。",
                  wraplength=238).pack(anchor="w", pady=(0, 5))
        self.add_button = ttk.Button(sidebar, text="添加遮盖", command=self.add)
        self.add_button.pack(fill="x", pady=(0, 5))
        marks_panel = ttk.Frame(sidebar)
        marks_panel.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(marks_panel, columns=("page", "area"), show="headings", selectmode="browse")
        self.tree.heading("page", text="页码")
        self.tree.heading("area", text="像素范围")
        self.tree.column("page", width=42, stretch=False)
        self.tree.column("area", width=152)
        scroll = ttk.Scrollbar(marks_panel, orient="vertical", command=self.tree.yview)
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda event: self.update_buttons())
        self.tree.bind("<Double-1>", lambda event: self.locate())
        self.tree.bind("<Return>", lambda event: self.locate())
        self.remove_button = ttk.Button(sidebar, text="删除所选标记", command=self.remove)
        self.remove_button.pack(fill="x", pady=(5, 0))

        foot = ttk.Frame(self, padding=6)
        foot.pack(fill="x")
        ttk.Label(foot, textvariable=self.status).pack(side="left")
        ttk.Button(foot, text="关闭", command=self.close).pack(side="right")
        self.export_button = ttk.Button(foot, text="另存分享 PDF…", command=self.export)
        self.export_button.pack(side="right", padx=5)
        self.display(view.number)
        self.refresh()
        self.update_buttons()
        self.grab_set()

    def selection_changed(self, selection):
        if self.paint.get() or self.future is not None:
            self.preview.selection = None
            self.preview.draw_boxes()
        self.update_buttons()

    def update_buttons(self):
        idle = self.future is None
        self.add_button.state(["!disabled"] if idle and self.preview.selection and not self.paint.get()
                              else ["disabled"])
        self.remove_button.state(["!disabled"] if idle and self.tree.selection() else ["disabled"])
        self.export_button.state(["!disabled"] if idle and self.marks else ["disabled"])

    def display(self, number):
        if self.future is not None or not 1 <= number <= self.total:
            return False
        try:
            if number != self.number:
                size = self.view.data["pages"][number - 1]["size"]
                self.original_image = preview_source(self.view.source, number, size)
                self.number = number
        except (OSError, ValueError, RuntimeError) as error:
            messagebox.showerror("页预览失败", str(error), parent=self)
            return False
        self.navigation.show(number)
        self.page_label.set(f"第 {number} 页 / {self.total} 页")
        self.redraw()
        return True

    def redraw(self):
        if self.original_image is None:
            return
        boxes = tuple(bounds for page, bounds in self.marks if page == self.number)
        zoom = self.preview.zoom
        x, y = self.preview.canvas.xview()[0], self.preview.canvas.yview()[0]
        image = painted_page(self.original_image, boxes) if self.paint.get() else self.original_image
        self.preview.show_image(image)
        self.preview.regions = () if self.paint.get() else boxes
        self.preview.set_zoom(zoom)
        self.preview.canvas.xview_moveto(x)
        self.preview.canvas.yview_moveto(y)
        self.update_buttons()

    def zoom(self, factor=None):
        self.preview.set_zoom(min(5, self.preview.zoom * factor) if factor else 1)

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        for index, (number, bounds) in enumerate(self.marks):
            self.tree.insert("", "end", iid=str(index), values=(
                number, f"{bounds.left}, {bounds.top} · {bounds.width} × {bounds.height}"))
        pages = len({number for number, _ in self.marks})
        self.status.set(f"{len(self.marks)} 个遮盖区域 · {pages}/{self.total} 页有标记 · 分享版为纯图像")
        self.redraw()

    def add(self):
        if not self.preview.selection or self.paint.get() or self.future is not None:
            return
        mark = self.number, self.preview.selection
        if mark not in self.marks:
            if len(self.marks) >= MAX_REGIONS:
                messagebox.showinfo("添加遮盖", f"最多可标记 {MAX_REGIONS} 个区域。", parent=self)
                return
            self.marks.append(mark)
        self.refresh()
        self.tree.selection_set(str(self.marks.index(mark)))
        self.tree.see(str(self.marks.index(mark)))

    def remove(self):
        if self.future is None and (selected := self.tree.selection()):
            del self.marks[int(selected[0])]
            self.refresh()

    def locate(self):
        if (selected := self.tree.selection()) and self.future is None:
            number, bounds = self.marks[int(selected[0])]
            self.paint.set(False)
            if self.display(number):
                self.preview.review = bounds
                self.preview.draw_boxes()
                self.preview.center_on(bounds)

    def export(self):
        if self.future is not None or not self.marks:
            return
        self.paint.set(True)
        self.redraw()
        filename = filedialog.asksaveasfilename(parent=self, defaultextension=".pdf",
                                               initialfile="脱敏分享副本.pdf", filetypes=[("PDF", "*.pdf")],
                                               confirmoverwrite=False)
        if not filename:
            return
        self.status.set("正在生成并校验分享 PDF…")
        self.future = self.executor.submit(create_sharing_copy, self.view.source, self.view.data,
                                           tuple(self.marks), Path(filename),
                                           progress=lambda number, total: self.progress.put((number, total)))
        self.update_buttons()
        self.after(120, self.poll)

    def poll(self):
        try:
            while True:
                number, total = self.progress.get_nowait()
                self.status.set(f"正在处理第 {number} / {total} 页…")
        except Empty:
            pass
        if not self.future.done():
            self.after(120, self.poll)
            return
        job, self.future = self.future, None
        self.update_buttons()
        try:
            result = job.result()
        except Exception as error:
            self.status.set("生成或校验失败")
            messagebox.showerror("分享 PDF 导出失败", str(error), parent=self)
        else:
            self.status.set(f"已生成并校验 {result['pages']} 页 · {result['regions']} 个遮盖区域")

    def close(self):
        if self.future is not None:
            messagebox.showinfo("分享 PDF", "正在生成并校验，请稍候。", parent=self)
            return
        self.destroy()
        self.view.grab_set()

    def destroy(self):
        self.executor.shutdown(wait=False, cancel_futures=True)
        super().destroy()
