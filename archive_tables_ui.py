"""Inspect and edit table candidates next to the original archive page."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from archive_table_export import export_tables
from archive_tables import extract_tables
from ocr_core import LocalOcr


class CellDialog(simpledialog.Dialog):
    def __init__(self, parent, cell):
        self.cell = cell
        super().__init__(parent, f"校订第 {cell.row + 1} 行、第 {cell.column + 1} 列")

    def body(self, parent):
        self.entry = tk.Text(parent, height=5, width=48, wrap="word")
        self.entry.insert("1.0", self.cell.text)
        self.entry.pack(fill="both", expand=True)
        return self.entry

    def validate(self):
        text = self.entry.get("1.0", "end-1c").strip()
        if len(text) > 16000:
            messagebox.showinfo("校订单元格", "单元格最多 16000 个字符。", parent=self)
            return False
        self.result = text
        return True


class WorkbookDialog(simpledialog.Dialog):
    def __init__(self, parent, entries, active):
        self.entries = entries
        self.active = active
        super().__init__(parent, "选择工作簿中的表")

    def body(self, parent):
        ttk.Label(parent, text="勾选要导出的表，每张表占一个工作表。").pack(anchor="w")
        panel = ttk.Frame(parent)
        panel.pack(fill="both", expand=True, pady=(5, 0))
        self.list = tk.Listbox(panel, selectmode="multiple", exportselection=False, width=58,
                               height=min(14, max(4, len(self.entries))))
        scroll = ttk.Scrollbar(panel, orient="vertical", command=self.list.yview)
        scroll.pack(side="right", fill="y")
        self.list.configure(yscrollcommand=scroll.set)
        self.list.pack(side="left", fill="both", expand=True)
        for index, (key, table) in enumerate(self.entries):
            _, rotation, force_ocr = key
            source = "重读图像" if force_ocr else "本地 OCR" if table.source == "ocr" else "PDF 文字层"
            self.list.insert("end", f"第 {table.page} 页 · 表 {table.number} · "
                             f"{table.rows}×{table.columns} · {source} · {rotation}°")
            if key == self.active.get(table.page):
                self.list.selection_set(index)
        return self.list

    def validate(self):
        tables = tuple(self.entries[i][1] for i in self.list.curselection())
        if not tables:
            messagebox.showinfo("选择表格", "请至少勾选一张表。", parent=self)
            return False
        if len({(table.page, table.number) for table in tables}) != len(tables):
            messagebox.showinfo("选择表格", "同一页的同一张表只能选择一个识别版本。", parent=self)
            return False
        self.result = tables
        return True


class ArchiveTables(ttk.Frame):
    def __init__(self, parent, view):
        super().__init__(parent, padding=5)
        self.view = view
        self.engine = LocalOcr()
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.work_page = 0
        self.cache = {}
        self.active = {}
        self.tables = ()

        tools = ttk.Frame(self)
        tools.pack(fill="x")
        self.scan = ttk.Button(tools, text="识别当前页", command=self.start)
        self.scan.pack(side="left")
        self.force = tk.BooleanVar()
        ttk.Checkbutton(tools, text="重读图像文字", variable=self.force).pack(side="left", padx=3)
        self.angle = ttk.Combobox(tools, state="readonly", values=("0°", "90°", "180°", "270°"), width=5)
        self.angle.current(0)
        self.angle.pack(side="right")
        ttk.Label(tools, text="顺时针").pack(side="right")

        actions = ttk.Frame(self)
        actions.pack(fill="x", pady=4)
        self.choice = ttk.Combobox(actions, state="readonly", width=19)
        self.choice.pack(side="left", fill="x", expand=True)
        self.choice.bind("<<ComboboxSelected>>", lambda event: self.show_grid(locate=True))
        self.workbook = ttk.Button(actions, text="合并 XLSX…", command=self.export_workbook)
        self.workbook.pack(side="right", padx=(3, 0))
        self.workbook.state(["disabled"])
        for label, suffix in (("XLSX", ".xlsx"), ("CSV", ".csv")):
            ttk.Button(actions, text=label, width=5,
                       command=lambda suffix=suffix: self.export(suffix)).pack(side="right", padx=(3, 0))

        self.status = tk.StringVar(value="识别当前页后，双击单元格可回原页校订。")
        ttk.Label(self, textvariable=self.status, wraplength=370).pack(anchor="w", pady=(0, 4))
        panel = ttk.Frame(self)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(0, weight=1)
        self.grid_view = ttk.Treeview(panel, show="headings", selectmode="browse")
        self.grid_view.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(panel, orient="vertical", command=self.grid_view.yview)
        horizontal = ttk.Scrollbar(panel, orient="horizontal", command=self.grid_view.xview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        self.grid_view.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.grid_view.bind("<ButtonRelease-1>", self.locate)
        self.grid_view.bind("<Double-1>", self.edit)

    def start(self):
        if (self.future is not None or self.view.structure.pending
                or not self.view.number or not self.view.source.exists()):
            return
        self.work_page = self.view.number
        self.key = self.work_page, (0, 90, 180, 270)[self.angle.current()], self.force.get()
        if self.key in self.cache:
            self.displayed_key = self.key
            self.show_tables(self.cache[self.key])
            return
        self.scan.state(["disabled"])
        self.workbook.state(["disabled"])
        self.status.set(f"正在识别第 {self.work_page} 页的有框表格…")
        self.future = self.executor.submit(extract_tables, self.view.source, (self.work_page,),
                                           rotation=self.key[1], force_ocr=self.key[2], engine=self.engine)
        self.after(100, self.check)

    def check(self):
        if not self.future.done():
            self.after(100, self.check)
            return
        future, self.future = self.future, None
        self.scan.state(["!disabled"])
        try:
            self.cache[self.key] = future.result()
        except Exception as error:
            self.status.set(f"识别失败 · {error}")
            if any(self.cache.values()):
                self.workbook.state(["!disabled"])
            return
        self.displayed_key = self.key
        self.show_tables(self.cache[self.key])

    def show_tables(self, tables):
        self.tables = tables
        if tables:
            self.active[tables[0].page] = self.displayed_key
        if any(self.cache.values()):
            self.workbook.state(["!disabled"])
        self.choice.configure(values=tuple(f"第 {t.page} 页 · 表 {t.number}" for t in tables))
        if tables:
            self.choice.current(0)
        else:
            self.choice.set("")
        self.show_grid(locate=bool(tables))

    def current(self):
        index = self.choice.current()
        return self.tables[index] if 0 <= index < len(self.tables) else None

    def show_grid(self, *, locate=False):
        tree = self.grid_view
        tree.delete(*tree.get_children())
        table = self.current()
        if table is None:
            tree.configure(columns=())
            self.status.set(f"第 {self.work_page} 页未找到有框表格")
            return
        self.status.set(f"{table.rows} 行 × {table.columns} 列 · "
                        f"{'本地 OCR' if table.source == 'ocr' else 'PDF 文字层'}"
                        + (" · " + " · ".join(table.warnings) if table.warnings else ""))
        tree.configure(columns=tuple(range(table.columns)))
        for i in range(table.columns):
            tree.heading(i, text=str(i + 1))
            tree.column(i, width=100, stretch=False)
        rows = [[""] * table.columns for _ in range(table.rows)]
        self.slots = {}
        for cell in table.cells:
            rows[cell.row][cell.column] = " ".join(cell.text.split())
            for row in range(cell.row, cell.row + cell.rowspan):
                for column in range(cell.column, cell.column + cell.colspan):
                    self.slots[row, column] = cell
        for i, row in enumerate(rows):
            tree.insert("", "end", iid=str(i), values=row)
        if locate:
            self.view.display(table.page, table.bounds)

    def clicked(self, event):
        row = self.grid_view.identify_row(event.y)
        column = self.grid_view.identify_column(event.x)
        return self.slots.get((int(row), int(column[1:]) - 1)) if row and column else None

    def locate(self, event):
        if cell := self.clicked(event):
            self.view.display(self.current().page, cell.bounds)

    def edit(self, event):
        cell = self.clicked(event)
        if cell is None or self.future is not None:
            return
        table = self.current()
        self.view.display(table.page, cell.bounds)
        dialog = CellDialog(self, cell)
        if dialog.result is None or dialog.result == cell.text:
            return
        updated = replace(table, cells=tuple(replace(item, text=dialog.result) if item is cell else item
                                             for item in table.cells))
        self.tables = self.cache[self.displayed_key] = tuple(
            updated if item is table else item for item in self.tables)
        self.show_grid()

    def export(self, suffix):
        table = self.current()
        if table is None or self.future is not None:
            return
        name = f"{self.view.path.stem}_第{table.page}页_表{table.number}{suffix}"
        self.save_tables((table,), name, suffix)

    def export_workbook(self):
        if self.future is not None:
            return
        entries = sorted(((key, table) for key, tables in self.cache.items() for table in tables),
                         key=lambda entry: (entry[1].page, entry[1].number, entry[0]))
        if entries and (tables := WorkbookDialog(self, entries, self.active).result):
            self.save_tables(tables, f"{self.view.path.stem}_汇总.xlsx", ".xlsx")

    def save_tables(self, tables, name, suffix):
        path = filedialog.asksaveasfilename(parent=self, initialfile=name, defaultextension=suffix,
                                            filetypes=[(suffix[1:].upper(), "*" + suffix)], confirmoverwrite=False)
        if not path:
            return
        path = Path(path)
        if path.suffix.lower() != suffix:
            messagebox.showerror("导出表格", f"文件扩展名需要是 {suffix}", parent=self)
            return
        try:
            export_tables(tables, xlsx=path if suffix == ".xlsx" else None,
                          csv_path=path if suffix == ".csv" else None)
        except (OSError, ValueError) as error:
            messagebox.showerror("导出失败", str(error), parent=self)
        else:
            self.status.set(f"已导出 {len(tables)} 张表 · {path.name}")

    def destroy(self):
        self.executor.shutdown(wait=False, cancel_futures=True)
        super().destroy()
