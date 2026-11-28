"""Page controls shared by the archive and sharing preview."""

import tkinter as tk
from tkinter import messagebox, ttk


class ArchiveNavigation(ttk.Frame):
    def __init__(self, parent, total, display):
        super().__init__(parent)
        self.total = total
        self.display = display
        self.current = 0
        self.number = tk.StringVar(self)
        self.previous = ttk.Button(self, text="上一页", width=6, command=lambda: self.move(-1))
        self.previous.pack(side="left")
        self.following = ttk.Button(self, text="下一页", width=6, command=lambda: self.move(1))
        self.following.pack(side="left", padx=(3, 6))
        entry = ttk.Spinbox(self, from_=1, to=total, textvariable=self.number, width=max(3, len(str(total))))
        entry.pack(side="left")
        entry.bind("<Return>", self.jump)
        ttk.Button(self, text="跳页", width=5, command=self.jump).pack(side="left", padx=3)
        self.show(0)

    def show(self, number):
        self.current = number
        self.number.set(str(number) if number else "")
        self.previous.state(["!disabled"] if number > 1 else ["disabled"])
        self.following.state(["!disabled"] if 0 < number < self.total else ["disabled"])

    def move(self, step):
        number = self.current + step
        if 1 <= number <= self.total:
            self.display(number)

    def jump(self, event=None):
        try:
            number = int(self.number.get())
        except ValueError:
            number = 0
        if 1 <= number <= self.total:
            self.display(number)
        else:
            messagebox.showinfo("跳页", f"请输入 1 至 {self.total} 的页码。", parent=self)
        self.show(self.current)
        return "break"
