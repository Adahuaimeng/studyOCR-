"""Choose and reuse configuration for portable structured exports."""

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from structured_export import ExportTemplate, TEMPLATES, default_template, read_template


class BundleDialog(simpledialog.Dialog):
    def __init__(self, parent, suggested, *, archive=False):
        self.suggested = suggested
        self.archive = archive
        super().__init__(parent, "导出 Markdown 和 JSON")

    def body(self, parent):
        ttk.Label(parent, text="模板").grid(row=0, column=0, sticky="w")
        self.presets = tuple(TEMPLATES)
        self.preset = ttk.Combobox(parent, state="readonly", values=tuple(TEMPLATES.values()), width=14)
        self.preset.grid(row=0, column=1, sticky="w", pady=4)
        self.preset.bind("<<ComboboxSelected>>", lambda event: self.select_template())
        ttk.Button(parent, text="读取模板 JSON…", command=self.load).grid(row=0, column=2, sticky="e")
        ttk.Label(parent, text="文档标题").grid(row=1, column=0, sticky="w")
        self.title_value = tk.StringVar(self)
        entry = ttk.Entry(parent, textvariable=self.title_value, width=35)
        entry.grid(row=1, column=1, columnspan=2, sticky="ew", pady=4)
        self.headings, self.positions, self.running = (tk.BooleanVar(self) for _ in range(3))
        for row, (label, option) in enumerate((("插入页标题", self.headings), ("Markdown 显示来源坐标", self.positions),
                                              ("保留页眉页脚", self.running)), 2):
            ttk.Checkbutton(parent, text=label, variable=option).grid(row=row, column=1, columnspan=2, sticky="w")
        self.scope = ttk.Combobox(parent, state="readonly", values=("当前页", "整个归档", "自选页序"), width=14)
        self.scope.current(0)
        if self.archive:
            ttk.Label(parent, text="导出范围").grid(row=5, column=0, sticky="w", pady=(3, 0))
            self.scope.grid(row=5, column=1, sticky="w", pady=(3, 0))
        self.show(default_template(self.suggested))
        return entry

    def select_template(self):
        prior_title = self.title_value.get()
        self.show(default_template(self.presets[self.preset.current()]))
        self.title_value.set(prior_title)

    def show(self, template):
        self.preset.current(self.presets.index(template.preset))
        self.title_value.set(template.title)
        self.headings.set(template.page_headings)
        self.positions.set(template.source_markers)
        self.running.set(template.include_running)

    def load(self):
        name = filedialog.askopenfilename(parent=self, title="打开模板配置", filetypes=[("JSON", "*.json")])
        if name:
            try:
                self.show(read_template(Path(name)))
            except (ValueError, OSError) as error:
                messagebox.showerror("模板配置", str(error), parent=self)

    def validate(self):
        try:
            template = ExportTemplate(self.presets[self.preset.current()], self.title_value.get(),
                                      self.headings.get(), self.positions.get(), self.running.get())
        except ValueError as error:
            messagebox.showinfo("导出模板", str(error), parent=self)
            return False
        self.result = template, ("current", "all", "custom")[self.scope.current()]
        return True


def select_destination(parent, suggested):
    name = filedialog.asksaveasfilename(parent=parent, title="输入新导出目录名",
                                        initialfile=suggested, confirmoverwrite=False)
    return Path(name) if name else None
