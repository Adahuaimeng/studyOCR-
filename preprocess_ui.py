"""Preview an OCR preset without editing the page image."""

import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from PIL import Image, ImageTk

from page_preprocess import Preprocessing, prepare_page


class PreprocessDialog(simpledialog.Dialog):
    def __init__(self, parent, image, extent, settings, selection):
        self.image, self.extent = image, extent
        self.settings, self.selection = settings, selection
        super().__init__(parent, "识别前处理")

    def body(self, parent):
        views = ttk.Frame(parent)
        views.pack(fill="x")
        self.images = []
        for column, title in enumerate(("原图", "识别预览")):
            ttk.Label(views, text=title).grid(row=0, column=column, pady=(0, 3))
            label = ttk.Label(views, anchor="center")
            label.grid(row=1, column=column, sticky="nsew", padx=4)
            views.columnconfigure(column, weight=1, minsize=290)
            self.images.append(label)
        controls = ttk.Frame(parent)
        controls.pack(fill="x", pady=8)
        ttk.Label(controls, text="纠偏角度（度）").pack(side="left")
        self.angle = tk.StringVar(self, str(self.settings.angle))
        angle = ttk.Spinbox(controls, from_=-20, to=20, increment=0.5, width=7, textvariable=self.angle)
        angle.pack(side="left", padx=(4, 10))
        self.shadow = tk.BooleanVar(self, self.settings.shadow)
        ttk.Checkbutton(controls, text="去阴影", variable=self.shadow).pack(side="left", padx=5)
        self.areas = {"整张原图": None}
        if self.settings.crop:
            self.areas["沿用已保存裁边"] = self.settings.crop
        if self.selection:
            self.areas["使用当前框选"] = self.selection
        self.area = tk.StringVar(self, "沿用已保存裁边" if self.settings.crop else "整张原图")
        ttk.Combobox(controls, state="readonly", width=15, values=tuple(self.areas),
                     textvariable=self.area).pack(side="left", padx=5)
        ttk.Button(controls, text="更新预览", command=self.preview).pack(side="left", padx=4)
        ttk.Button(controls, text="恢复默认", command=self.reset_preset).pack(side="left", padx=4)
        ttk.Label(parent, text="设置只用于下次识别。正角度向左纠偏，照片版保留原图。").pack(anchor="w")
        self.show_picture(0, self.image)
        self.preview()
        return angle

    def preset(self):
        try:
            return Preprocessing(float(self.angle.get()), self.shadow.get(), self.areas[self.area.get()])
        except ValueError as error:
            raise ValueError("纠偏角度请输入 -20 到 20 之间的数字。") from error

    def show_picture(self, index, image):
        thumbnail = image.copy()
        thumbnail.thumbnail((306, 265), Image.Resampling.LANCZOS)
        label = self.images[index]
        label.photo = ImageTk.PhotoImage(thumbnail, master=self)
        label.configure(image=label.photo)

    def preview(self):
        try:
            preset = self.preset()
        except ValueError as error:
            messagebox.showerror("设置有误", str(error), parent=self)
            return
        prepared = prepare_page(self.image, preset.crop or self.extent, preset) if preset.enabled else None
        self.show_picture(1, prepared.image if prepared else self.image)

    def reset_preset(self):
        self.angle.set("0")
        self.shadow.set(False)
        self.area.set("整张原图")
        self.preview()

    def validate(self):
        try:
            self.result = self.preset()
        except ValueError as error:
            messagebox.showerror("设置有误", str(error), parent=self)
            return False
        return True
