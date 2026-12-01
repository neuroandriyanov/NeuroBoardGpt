from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from io import BytesIO
from math import dist
import os
from pathlib import Path
import sqlite3
import tkinter as tk
from tkinter import colorchooser, filedialog, simpledialog, ttk

from neuroboard.paths import PROJECT_ROOT
from neuroboard.theme import ACCENT, DIVIDER, FIELD, HEADER, INK, MUTED, PAGE, PANEL, SELECT, WARNING, label, panel, styles, workspace_header

from .geometry import extent
from .inspect import KINDS, MEASUREMENT_MODES, check_project, get_feature, get_layer, object_info, pick, search, snap_point
from .render import COMPARE_COLORS, Renderer
from .session import SESSION_EXT, write_result
from .view import SCALE_LIMIT, SIZE_LIMIT, SNAP_MODES, UNITS, VIEW_MODES, Camera, display_value, measurement_label


FILE_TYPES = [("Gerber, сверловка и ZIP", ("*.zip", "*.gerbview", "*.gbrjob", "*.gbr", "*.gtl", "*.gbl", "*.gts", "*.gbs",
                                         "*.gto", "*.gbo", "*.gtp", "*.gbp", "*.gko", "*.gm1", "*.g[0-9]", "*.drl", "*.xnc", "*.xln")),
              ("Все файлы", "*")]
MODE_HINTS = {"inspect": "Щёлкните по объекту для осмотра", "distance": "Укажите две точки", "path": "Укажите точки пути, затем нажмите «Готово»",
              "angle": "Укажите три точки. Вторая точка задаёт вершину", "area": "Укажите вершины, затем нажмите «Готово»",
              "clearance": "Выберите два видимых объекта", "zoom": "Растяните рамку по области платы"}
NO_SELECTION = {"at_mm": None, "area_mm": None, "objects": [], "note": ""}


class GerberWindow:
    def __init__(self, root, session):
        self.root, self.session = root, session
        self.summary = self.view = self.job = self.project = None
        self.last_job = self.paint_stamp = self.requested = self.future = self.image = None
        self.size_job = self.scale_job = None
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="GerbGpt render")
        self.renderer = Renderer()
        self.rows, self.swatches = {}, {}
        self.drag = None
        self.syncing = False
        self.window_command = None
        self.closed = False
        root.title("GerbGpt")
        root.configure(background=PAGE)
        root.geometry("1480x900")
        root.minsize(1010, 620)
        styles(root)
        root.protocol("WM_DELETE_WINDOW", self.close_window)
        self.build()
        self.sync()
        root.after(160, self.poll)

    def text(self, parent, initial="", color=MUTED, **options):
        variable = tk.StringVar(self.root, initial)
        widget = label(parent, textvariable=variable, color=color, **options)
        return variable, widget

    def menu(self, parent, title, actions):
        button = ttk.Menubutton(parent, text=title)
        menu = tk.Menu(button, tearoff=False, background=HEADER, foreground=INK, activebackground=SELECT, activeforeground=INK)
        for text, command in actions:
            if command is None:
                menu.add_separator()
            else:
                menu.add_command(label=text, command=command)
        button.configure(menu=menu)
        return button

    def button(self, parent, title, command, *, primary=False, side="left", width=None):
        style = "Toolbar.Accent.TButton" if primary else "Toolbar.TButton"
        button = ttk.Button(parent, text=title, command=command, style=style)
        if width is not None:
            button.configure(width=width)
        button.pack(side=side, padx=(0, 5))
        return button

    def build(self):
        header = workspace_header(self.root, "GerbGpt", "Просмотр Gerber и сверловки")
        caption = panel(header, HEADER)
        caption.pack(side="right", padx=18)
        self.title, widget = self.text(caption, "Комплект не открыт", INK, size=11, bold=True, anchor="e")
        widget.pack(anchor="e")
        self.details, widget = self.text(caption, "ZIP, Gerber, Excellon", size=9, anchor="e")
        widget.pack(anchor="e")

        toolbar = panel(self.root)
        toolbar.pack(side="top", fill="x", padx=12, pady=7)
        self.button(toolbar, "Открыть…", self.choose_files, primary=True)
        self.menu(toolbar, "Файл", [("Добавить файлы…", lambda: self.choose_files(append=True)),
                                     ("Открыть папку…", self.choose_folder), ("Перечитать", self.reload), ("", None),
                                     ("Сохранить сеанс…", self.save_session), ("Сохранить PNG…", self.export_png),
                                     ("Закрыть комплект", lambda: self.run(self.session.close))]).pack(side="left", padx=(0, 10))
        self.button(toolbar, "Вписать", self.fit)
        self.button(toolbar, "−", lambda: self.zoom(1/1.25), width=3)
        self.button(toolbar, "+", lambda: self.zoom(1.25), width=3)
        self.region = self.button(toolbar, "Область", lambda: self.set_mode("inspect" if self.view and self.view["mode"] == "zoom" else "zoom"))
        self.mirror = tk.BooleanVar(self.root)
        ttk.Checkbutton(toolbar, text="Зеркало", variable=self.mirror,
                        command=lambda: self.change_view(mirror=self.mirror.get())).pack(side="left", padx=(11, 12))
        self.grid = tk.BooleanVar(self.root)
        ttk.Checkbutton(toolbar, text="Сетка", variable=self.grid,
                        command=lambda: self.change_view(grid=self.grid.get())).pack(side="left")
        self.button(toolbar, "Шаг…", self.edit_grid, width=6)
        self.units = ttk.Combobox(toolbar, width=7, state="readonly", values=[info[1] for info in UNITS.values()])
        self.units.current(0)
        self.units.pack(side="right", padx=(4, 0))
        self.units.bind("<<ComboboxSelected>>", lambda _: self.change_view(units=tuple(UNITS)[self.units.current()]))
        self.button(toolbar, "Сравнить…", self.compare, side="right")
        panel(self.root, DIVIDER, height=1).pack(side="top", fill="x")

        status = panel(self.root, HEADER, height=33)
        status.pack(side="bottom", fill="x")
        status.pack_propagate(False)
        self.status_text, widget = self.text(status, "Откройте архив выпуска или отдельные файлы", size=9, anchor="w")
        widget.pack(side="left", padx=12)
        self.xy, widget = self.text(status, "", size=9)
        widget.pack(side="right", padx=(8, 12))
        self.load_button = ttk.Button(status, style="Toolbar.TButton")
        self.progress = ttk.Progressbar(status, length=136, maximum=1)

        body = panel(self.root)
        body.pack(fill="both", expand=True)
        sidebar = panel(body, PANEL, width=321)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        self.tabs = ttk.Notebook(sidebar)
        self.tabs.pack(fill="both", expand=True, padx=8, pady=8)
        layers, self.inspector, checks = (panel(self.tabs) for _ in range(3))
        for frame, title in ((layers, "Слои"), (self.inspector, "Осмотр"), (checks, "Проверка")):
            self.tabs.add(frame, text=title)
        self.build_layers(layers)
        self.build_inspector(self.inspector)
        top = panel(checks)
        top.pack(fill="x", padx=6, pady=8)
        self.button(top, "Проверить комплект", self.check)
        self.diagnostics = self.readout(checks, wrap="word")

        panel(body, DIVIDER, width=1).pack(side="left", fill="y")
        space = panel(body, FIELD)
        space.pack(side="left", fill="both", expand=True)
        self.legend = panel(space, HEADER)
        self.legend.pack(side="top", fill="x")
        control = panel(space)
        control.pack(side="bottom", fill="x", pady=(1, 0), ipady=5)
        self.mode = ttk.Combobox(control, width=16, state="readonly", values=tuple(VIEW_MODES.values())[:-1])
        self.mode.current(0)
        self.mode.pack(side="left", padx=(9, 5))
        self.mode.bind("<<ComboboxSelected>>", lambda _: self.set_mode(tuple(VIEW_MODES)[self.mode.current()]))
        self.snap = ttk.Combobox(control, width=15, state="readonly", values=tuple(SNAP_MODES.values()))
        self.snap.current(1)
        self.snap.pack(side="left", padx=(3, 5))
        self.snap.bind("<<ComboboxSelected>>", lambda _: self.change_view(snap=tuple(SNAP_MODES)[self.snap.current()]))
        self.done = self.button(control, "Готово", self.finish_measurement, width=7)
        self.button(control, "Сбросить", self.reset, width=8)
        self.measure_label, widget = self.text(control, "", ACCENT, size=9, anchor="w")
        widget.pack(side="left", fill="x", expand=True, padx=4)
        self.canvas = tk.Canvas(space, background=FIELD, highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self.resized)
        self.canvas.bind("<Motion>", self.pointer)
        self.canvas.bind("<Leave>", self.pointer_leave)
        self.canvas.bind("<MouseWheel>", lambda event: self.zoom(1.2**(event.delta/120), (event.x, event.y)))
        self.canvas.bind("<ButtonPress-1>", self.left_press)
        self.canvas.bind("<B1-Motion>", self.drag_area)
        self.canvas.bind("<ButtonRelease-1>", self.left_release)
        for mouse in (2, 3):
            self.canvas.bind(f"<ButtonPress-{mouse}>", self.start_pan)
            self.canvas.bind(f"<B{mouse}-Motion>", self.pan_motion)
            self.canvas.bind(f"<ButtonRelease-{mouse}>", self.finish_pan)
        self.root.bind("<Control-o>", lambda _: self.choose_files())
        self.root.bind("<Control-s>", lambda _: self.save_session())
        self.root.bind("<Control-r>", lambda _: self.reload())
        self.root.bind("<Escape>", lambda _: self.reset())
        self.canvas.bind("<Home>", lambda _: self.fit())
        self.canvas.bind("<Return>", lambda _: self.finish_measurement())

    def build_layers(self, parent):
        tools = panel(parent)
        tools.pack(fill="x", padx=4, pady=(8, 5))
        self.button(tools, "Все", lambda: self.show_layers(True), width=4)
        self.button(tools, "Скрыть", lambda: self.show_layers(False), width=6)
        self.solo = self.button(tools, "Один", lambda: self.change_view(solo=not self.view["solo"]) if self.view else None, width=5)
        self.button(tools, "↓", lambda: self.move_layer(1), side="right", width=3)
        self.button(tools, "↑", lambda: self.move_layer(-1), side="right", width=3)
        listing = panel(parent)
        listing.pack(fill="both", expand=True, padx=(4, 1))
        self.layers = ttk.Treeview(listing, columns=("name", "alpha"), selectmode="browse", height=5)
        self.layers.heading("#0", text="Вид")
        self.layers.heading("name", text="Слой")
        self.layers.heading("alpha", text="α")
        self.layers.column("#0", width=57, minwidth=54, stretch=False)
        self.layers.column("name", width=175, minwidth=115)
        self.layers.column("alpha", width=47, minwidth=43, stretch=False, anchor="e")
        scroll = ttk.Scrollbar(listing, command=self.layers.yview)
        self.layers.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.layers.pack(side="left", fill="both", expand=True)
        self.layers.bind("<<TreeviewSelect>>", self.layer_selected)
        self.layers.bind("<Button-1>", self.layer_click)
        self.layers.bind("<space>", lambda _: self.toggle_layer())
        self.layers.bind("<Double-Button-1>", lambda event: self.fit_layer() if self.layers.identify_column(event.x) == "#1" else None)

        active = panel(parent, HEADER)
        active.pack(fill="x", padx=4, pady=(7, 0))
        self.layer_file, widget = self.text(active, "Активный слой", INK, size=9, wraplength=269, anchor="w", justify="left")
        widget.pack(fill="x", padx=8, pady=(6, 3))
        tools = panel(active)
        tools.pack(fill="x", padx=7, pady=4)
        self.button(tools, "Цвет…", self.choose_color, width=6)
        self.button(tools, "Данные", self.layer_data, width=7)
        self.invert = tk.BooleanVar(self.root)
        ttk.Checkbutton(tools, text="Инверсия", variable=self.invert,
                        command=lambda: self.change_layer(inverted=self.invert.get())).pack(side="right")
        self.opacity, self.opacity_value = self.slider(active, "Непрозрачность слоя", "opacity")
        self.contrast, self.contrast_value = self.slider(active, "Фоновые слои", "other_opacity")

    def slider(self, parent, title, key):
        row = panel(parent, HEADER)
        row.pack(fill="x", padx=8, pady=(3, 5))
        heading = panel(row, HEADER)
        heading.pack(fill="x")
        label(heading, title, 9, MUTED).pack(side="left")
        text, widget = self.text(heading, "100 %", size=9)
        widget.pack(side="right")
        value = tk.DoubleVar(self.root, 100)
        ttk.Scale(row, from_=0, to=100, variable=value, command=lambda raw: self.opacity_moved(key, raw, text)).pack(fill="x")
        return value, text

    def build_inspector(self, parent):
        row = panel(parent)
        row.pack(fill="x", padx=6, pady=8)
        self.button(row, "Найти…", self.find)
        self.button(row, "Исходник", self.open_source)
        self.selection_text = self.readout(parent, wrap="word")
        notes = panel(parent)
        notes.pack(fill="x", padx=6, pady=7)
        label(notes, "Заметка для совместного осмотра", 9, MUTED).pack(anchor="w")
        self.note = tk.StringVar(self.root)
        entry = ttk.Entry(notes, textvariable=self.note)
        entry.pack(fill="x", pady=5)
        entry.bind("<Return>", lambda _: self.save_note())
        self.button(notes, "Сохранить заметку", self.save_note)

    def readout(self, parent, *, wrap):
        frame = panel(parent, FIELD)
        frame.pack(fill="both", expand=True, padx=5, pady=4)
        text = tk.Text(frame, state="disabled", relief="flat", width=20, height=4, wrap=wrap, padx=9, pady=8)
        scrollbar = ttk.Scrollbar(frame, command=text.yview)
        scrollbar.pack(side="right", fill="y")
        text.configure(yscrollcommand=scrollbar.set)
        text.pack(side="left", fill="both", expand=True)
        return text

    def show_text(self, widget, content):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", content)
        widget.configure(state="disabled")

    def run(self, call):
        try:
            result = call()
            self.sync()
            return result
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.status_text.set(str(exc))
            return None

    def poll(self):
        try:
            self.sync()
        except sqlite3.Error as exc:
            self.status_text.set(str(exc))
        if not self.closed:
            self.root.after(160, self.poll)

    def sync(self):
        state = self.session.status()
        self.handle_window_command(state["window_command"])
        if self.closed:
            return
        summary, view, job = state["project"], state["view"], state["load"]
        new_document = (summary or {}).get("id") != (self.summary or {}).get("id")
        changed = new_document or view != self.view
        old_view = self.view
        self.summary, self.view = summary, view
        if new_document:
            self.project = None
            self.canvas.delete("all")
            self.paint_stamp = None
            self.title.set(summary["title"][:86] if summary else "Комплект не открыт")
            if summary:
                counts = sum(row["objects"] for row in summary["layers"])
                self.details.set(f"Слоёв {len(summary['layers'])}  ·  Объектов {counts:,}".replace(",", " "))
                self.rows = {row["id"]: row for row in summary["layers"]}
                self.diagnostic_text(summary["diagnostics"])
                self.remember_size()
            else:
                self.details.set("ZIP, Gerber, Excellon")
                self.rows = {}
                self.diagnostic_text([])
                self.status_text.set("Откройте архив выпуска или отдельные файлы")
        if changed:
            self.sync_controls(None if new_document else old_view)
        self.show_load(job)
        self.request_frame()

    def handle_window_command(self, command):
        if command.get("pid") != os.getpid() or command["id"] == self.window_command:
            return
        self.window_command = command["id"]
        if command["action"] == "show":
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        elif command["action"] == "hide":
            self.root.withdraw()
        else:
            self.close_window()

    def show_load(self, job):
        if job == self.last_job:
            return
        self.last_job = self.job = job
        self.progress.pack_forget()
        self.load_button.pack_forget()
        if job is None:
            return
        if job["state"] == "running":
            self.progress.configure(value=job["progress"])
            self.progress.pack(side="right", padx=(4, 5))
            self.load_button.configure(text="Стоп", command=lambda: self.run(lambda: self.session.cancel(job["id"])))
            self.load_button.pack(side="right", padx=4)
            self.status_text.set(f"Открытие {job['progress']:.0%}  ·  {job['file'][:85]}")
        elif job["state"] in ("failed", "cancelled"):
            self.load_button.configure(text="Повторить", command=lambda: self.run(lambda: self.session.retry(job["id"])))
            self.load_button.pack(side="right", padx=4)
            self.status_text.set(job["error"] or "Загрузка остановлена")
        elif job["state"] == "completed":
            diagnostic_count = len(self.summary["diagnostics"]) if self.summary else 0
            self.status_text.set(f"Комплект открыт · Замечаний {diagnostic_count}" if diagnostic_count else "Комплект открыт")

    def sync_controls(self, old):
        view, self.syncing = self.view, True
        try:
            if view is None:
                self.layers.delete(*self.layers.get_children())
                self.show_text(self.selection_text, "Выберите объект на плате.")
                self.measure_label.set("")
                self.note.set("")
                self.update_legend(None)
                return
            if not old or any(view[key] != old[key] for key in ("layers", "order", "active_layer", "solo")):
                self.populate_layers()
            self.grid.set(view["grid"])
            self.mirror.set(view["mirror"])
            self.units.current(tuple(UNITS).index(view["units"]))
            self.mode.set(VIEW_MODES[view["mode"]] if view["mode"] != "zoom" else "Область")
            self.snap.current(tuple(SNAP_MODES).index(view["snap"]))
            self.region.configure(style="Current.View.TButton" if view["mode"] == "zoom" else "Toolbar.TButton")
            self.done.configure(state="normal" if view["mode"] in ("path", "area") and view["measurement"] else "disabled")
            self.measure_label.set(measurement_label(view["measurement"], view["units"]) or MODE_HINTS[view["mode"]])
            self.contrast.set(view["other_opacity"]*100)
            self.contrast_value.set(f"{view['other_opacity']:.0%}")
            if not old or old["compare"] != view["compare"]:
                self.update_legend(view["compare"])
            if not old or old["selection"] != view["selection"] or old["units"] != view["units"]:
                self.selection_readout()
            if not old or old["selection"]["note"] != view["selection"]["note"]:
                self.note.set(view["selection"]["note"])
        finally:
            self.syncing = False

    def populate_layers(self):
        view = self.view
        y = self.layers.yview()[0]
        ids = self.layers.get_children()
        if set(ids) != set(view["order"]):
            self.layers.delete(*ids)
            for key in view["order"]:
                self.layers.insert("", "end", iid=key)
        for position, key in enumerate(view["order"]):
            style = view["layers"][key]
            color = style["color"]
            if color not in self.swatches:
                icon = tk.PhotoImage(master=self.root, width=11, height=11)
                icon.put(color, to=(0, 0, 11, 11))
                self.swatches[color] = icon
            shown = key == view["active_layer"] if view["solo"] else style["visible"]
            self.layers.move(key, "", position)
            self.layers.item(key, text="✓" if shown else "–", image=self.swatches[color],
                             values=(self.rows[key]["name"], f"{style['opacity']:.0%}"))
        self.layers.yview_moveto(y)
        selected = view["active_layer"]
        if self.layers.selection() != (selected,):
            self.layers.selection_set(selected)
            self.layers.see(selected)
        row, style = self.rows[selected], view["layers"][selected]
        self.layer_file.set(f"{row['file']}  ·  {row['objects']:,}".replace(",", " "))
        self.invert.set(style["inverted"])
        self.opacity.set(style["opacity"]*100)
        self.opacity_value.set(f"{style['opacity']:.0%}")
        self.solo.configure(style="Current.View.TButton" if view["solo"] else "Toolbar.TButton")

    def update_legend(self, pair):
        for widget in self.legend.winfo_children():
            widget.destroy()
        if pair:
            for color, caption in zip(COMPARE_COLORS, (self.rows[pair[0]]["file"], self.rows[pair[1]]["file"], "Совпадение")):
                label(self.legend, caption, 9, color).pack(side="left", padx=8, pady=3)
            self.button(self.legend, "Закрыть сравнение", lambda: self.change_view(compare=None), side="right")

    def selection_readout(self):
        selection = self.view["selection"]
        units = self.view["units"]
        q, box = selection["at_mm"], selection["area_mm"]
        lines = []
        if q:
            lines.append("X " + display_value(q[0], units) + "   Y " + display_value(q[1], units))
        if box:
            lines.append("Область " + " × ".join(display_value(length, units) for length in (box[2]-box[0], box[3]-box[1])))
        if self.project:
            for ref in selection["objects"]:
                row = object_info(*get_feature(self.project, ref))
                lines.append(f"\n{row['file']}\n{KINDS[row['kind']]} {row['code']}  ·  № {row['object_id']}")
                if row.get("width_mm"):
                    title = "Диаметр" if row["kind"] in ("flash", "hole") else "Ширина"
                    lines.append(f"{title} {display_value(row['width_mm'], units)}")
                elif row["size_mm"]:
                    lines.append("Габарит " + " × ".join(display_value(value, units) for value in row["size_mm"]))
                if "length_mm" in row:
                    lines.append("Длина оси " + display_value(row["length_mm"], units))
                for key, values in row["attributes"].items():
                    lines.append(f"{key}  {' / '.join(values)}")
        self.show_text(self.selection_text, "\n".join(lines) if lines else "Выберите объект или область на плате.")

    def directory(self):
        if self.summary:
            source = Path(self.summary["paths"][0])
            return source if source.is_dir() else source.parent
        exports = PROJECT_ROOT / "board-data" / "exports"
        return exports if exports.is_dir() else PROJECT_ROOT

    def choose_files(self, append=False):
        paths = filedialog.askopenfilenames(parent=self.root, initialdir=self.directory(), filetypes=FILE_TYPES)
        if paths:
            self.run(lambda: self.session.start(paths, append=append))

    def choose_folder(self):
        path = filedialog.askdirectory(parent=self.root, initialdir=self.directory(), mustexist=True)
        if path:
            self.run(lambda: self.session.start([path]))

    def reload(self):
        self.run(self.session.reload)

    def save_session(self):
        if self.summary:
            path = filedialog.asksaveasfilename(parent=self.root, defaultextension=SESSION_EXT,
                                                initialdir=self.directory(), initialfile=self.summary["title"]+SESSION_EXT,
                                                filetypes=[("Сеанс GerbGpt", "*"+SESSION_EXT)])
            if path and self.run(lambda: self.session.save(path, overwrite=True)):
                self.status_text.set(f"Сеанс сохранён · {Path(path).name}")

    def export_png(self):
        if self.project and self.image:
            path = filedialog.asksaveasfilename(parent=self.root, defaultextension=".png",
                                                initialdir=self.directory(), initialfile=self.summary["title"]+".png",
                                                filetypes=[("Изображение PNG", "*.png")])
            if path:
                def export():
                    if self.paint_stamp != self.frame_stamp():
                        raise ValueError("Дождитесь обновления изображения.")
                    output = BytesIO()
                    self.bitmap.save(output, format="PNG")
                    return write_result(path, ".png", output.getvalue(), overwrite=True)

                if self.run(export):
                    self.status_text.set(f"PNG сохранён · {Path(path).name}")

    def change_view(self, **changes):
        if self.summary:
            return self.run(lambda: self.session.update_view(changes, expected_project=self.summary["id"]))

    def change_layer(self, key=None, **changes):
        if self.view:
            key = key or self.view["active_layer"]
            return self.run(lambda: self.session.update_layers(changes={key: changes}, expected_project=self.summary["id"]))

    def select(self, **changes):
        if self.summary:
            return self.run(lambda: self.session.select(changes, expected_project=self.summary["id"]))

    def layer_selected(self, _):
        chosen = self.layers.selection()
        if not self.syncing and chosen and self.view and chosen[0] != self.view["active_layer"]:
            self.change_view(active_layer=chosen[0])

    def layer_click(self, event):
        key = self.layers.identify_row(event.y)
        if self.view and key and self.layers.identify_column(event.x) == "#0":
            self.toggle_layer(key)
            return "break"

    def toggle_layer(self, key=None):
        if self.view:
            key = key or self.view["active_layer"]
            solo = self.view["solo"]
            shown = key == self.view["active_layer"] if solo else self.view["layers"][key]["visible"]
            self.run(lambda: self.session.update_layers(changes={key: {"visible": not shown}},
                     view={"solo": False} if solo else None, expected_project=self.summary["id"]))
        return "break"

    def show_layers(self, visible):
        if not self.view:
            return
        changes = {key: {"visible": visible} for key in self.view["order"]}
        self.run(lambda: self.session.update_layers(changes=changes, view={"solo": False, "compare": None},
                 expected_project=self.summary["id"]))

    def move_layer(self, direction):
        if not self.view:
            return
        order = list(self.view["order"])
        here = order.index(self.view["active_layer"])
        there = here + direction
        if 0 <= there < len(order):
            order[here], order[there] = order[there], order[here]
            self.run(lambda: self.session.update_layers(order=order, expected_project=self.summary["id"]))

    def choose_color(self):
        if self.view:
            key = self.view["active_layer"]
            _, color = colorchooser.askcolor(color=self.view["layers"][key]["color"], parent=self.root, title="Цвет слоя")
            if color:
                self.change_layer(key, color=color)

    def opacity_moved(self, key, raw, text):
        if self.syncing or not self.view:
            return
        value = round(float(raw)/100, 2)
        text.set(f"{value:.0%}")
        target = self.view["active_layer"]
        project_id = self.summary["id"]
        if self.scale_job:
            self.root.after_cancel(self.scale_job)

        def commit():
            self.scale_job = None
            if self.summary and project_id == self.summary["id"]:
                if key == "opacity":
                    self.change_layer(target, opacity=value)
                else:
                    self.change_view(other_opacity=value)

        self.scale_job = self.root.after(45, commit)

    def edit_grid(self):
        if self.view:
            value = simpledialog.askfloat("Сетка", "Шаг сетки в миллиметрах", initialvalue=self.view["grid_mm"],
                                          minvalue=0.0001, maxvalue=10000, parent=self.root)
            if value is not None:
                self.change_view(grid_mm=value, grid=True)

    def camera(self):
        if not self.view:
            return None
        return Camera.from_view(self.view, self.summary["bounds_mm"], *self.size())

    def size(self):
        return tuple(max(SIZE_LIMIT[0], min(SIZE_LIMIT[1], value))
                     for value in (self.canvas.winfo_width(), self.canvas.winfo_height()))

    def fit(self, bounds=None):
        self.change_view(center_mm=None, scale_px_mm=None, fit_bounds_mm=bounds)

    def fit_layer(self):
        if self.view:
            self.fit(self.rows[self.view["active_layer"]]["bounds_mm"])

    def zoom(self, factor, where=None):
        camera = self.camera()
        if camera is None:
            return "break"
        target = min(SCALE_LIMIT[1], max(SCALE_LIMIT[0], camera.scale*factor))
        center = camera.center
        if where is not None:
            old, new = camera.world(where), replace(camera, scale=target).world(where)
            center = tuple(a+b-c for a, b, c in zip(center, old, new))
        self.change_view(center_mm=center, scale_px_mm=target, fit_bounds_mm=None)
        return "break"

    def start_pan(self, event):
        camera = self.camera()
        if camera:
            self.canvas.focus_set()
            self.drag = ("pan", (event.x, event.y), camera, self.summary["id"])
        return "break"

    def pan_motion(self, event):
        if self.drag and self.drag[0] == "pan":
            _, (x, y), _, _ = self.drag
            self.canvas.coords("film", event.x-x, event.y-y)
        return "break"

    def finish_pan(self, event):
        drag, self.drag = self.drag, None
        self.canvas.coords("film", 0, 0)
        if drag and self.summary and drag[3] == self.summary["id"]:
            _, pos, camera, _ = drag
            if dist(pos, (event.x, event.y)) > 2:
                old, new = camera.world(pos), camera.world((event.x, event.y))
                center = tuple(a+b-c for a, b, c in zip(camera.center, old, new))
                self.change_view(center_mm=center, scale_px_mm=camera.scale, fit_bounds_mm=None)
        return "break"

    def left_press(self, event):
        if self.view and event.x > 56 and event.y > 22:
            self.canvas.focus_set()
            self.drag = (self.view["mode"], (event.x, event.y), self.camera(), self.summary["id"])

    def drag_area(self, event):
        if not self.drag:
            return
        mode, (x, y), camera, project = self.drag
        if mode == "zoom":
            self.canvas.delete("area-drag")
            self.canvas.create_rectangle(x, y, event.x, event.y, outline=ACCENT, width=2, dash=(4, 3), tags="area-drag")
        elif mode == "inspect" and dist((x, y), (event.x, event.y)) > 6:
            self.drag = ("pan", (x, y), camera, project)
        if self.drag[0] == "pan":
            self.pan_motion(event)

    def left_release(self, event):
        if self.drag and self.drag[0] == "pan":
            return self.finish_pan(event)
        start, self.drag = self.drag, None
        self.canvas.delete("area-drag")
        if not start or not self.summary or start[3] != self.summary["id"] or not self.project:
            return
        mode, pos, camera, _ = start
        if mode != self.view["mode"]:
            return
        q = camera.world((event.x, event.y))
        if mode == "zoom":
            if min(abs(pos[0]-event.x), abs(pos[1]-event.y)) >= 8:
                region = extent((camera.world(pos), q))
                changes = {"fit_bounds_mm": region, "center_mm": None, "scale_px_mm": None, "mode": "inspect"}
                self.run(lambda: self.session.update_view(changes, selection={**NO_SELECTION, "area_mm": region},
                                                          expected_project=start[3]))
        elif mode == "inspect":
            hits = pick(self.project, self.view, q, min(10, 7/camera.scale), limit=1)
            refs = [{"layer_id": row["layer_id"], "object_id": row["object_id"]} for row in hits]
            self.select(at_mm=q, area_mm=None, objects=refs, note="")
            self.tabs.select(self.inspector)
        else:
            self.measure_click(mode, q, min(10, 9/camera.scale))

    def pointer(self, event):
        camera = self.camera()
        if camera is None or event.x < 57 or event.y < 23:
            return
        x, y = camera.world((event.x, event.y))
        units = self.view["units"]
        self.xy.set(f"X {display_value(x, units)}   Y {display_value(y, units)}   ·   {camera.scale:.3g} px/мм")

    def pointer_leave(self, _):
        self.xy.set("")

    def set_mode(self, mode):
        self.change_view(mode=mode)

    def save_note(self):
        if self.select(note=self.note.get()):
            self.status_text.set("Заметка сохранена в контексте осмотра")

    def measure_click(self, mode, at, tolerance):
        previous = self.view["measurement"]
        pending = previous and not previous["complete"] and previous["mode"] == mode
        expected = {"expected_project": self.summary["id"], "expected_revision": self.view["revision"]}
        if mode == "clearance":
            hits = pick(self.project, self.view, at, tolerance, limit=1)
            if not hits:
                self.status_text.set("Укажите видимый объект для измерения зазора")
                return
            ref = {key: hits[0][key] for key in ("layer_id", "object_id")}
            refs = [*(previous["objects"] if pending else []), ref]
            self.run(lambda: self.session.measurement(mode=mode, objects=refs, final=False, **expected))
        else:
            target = snap_point(self.project, self.view, at, tolerance, self.view["snap"])["point_mm"]
            points = [*(previous["points_mm"] if pending else []), target]
            self.run(lambda: self.session.measurement(mode=mode, points_mm=points, final=False, **expected))

    def finish_measurement(self):
        result = self.view["measurement"] if self.view else None
        if result and result["mode"] in ("path", "area"):
            self.run(lambda: self.session.measurement(mode=result["mode"], points_mm=result["points_mm"], final=True,
                                                      expected_project=self.summary["id"]))

    def reset(self):
        if self.view:
            self.drag = None
            self.canvas.delete("area-drag")
            self.canvas.coords("film", 0, 0)
            if self.view["mode"] == "zoom":
                self.set_mode("inspect")
            else:
                self.run(lambda: self.session.measurement(expected_project=self.summary["id"]))
            self.select(**NO_SELECTION)

    def dialog(self, title, size):
        window = tk.Toplevel(self.root, background=PANEL)
        window.title(title)
        window.geometry(size)
        window.transient(self.root)
        return window

    def compare(self):
        if not self.view or len(self.view["order"]) < 2:
            self.status_text.set("Для сравнения откройте два слоя")
            return
        order = self.view["order"]
        active = self.view["active_layer"]
        other = next((key for key in order if key != active and self.rows[key]["kind"] == self.rows[active]["kind"]),
                     next(key for key in order if key != active))
        a, b = self.view["compare"] or (active, other)
        project_id = self.summary["id"]
        window = self.dialog("Сравнение слоёв", "565x193")
        entries = []
        for title, color, key in (("Слой A", COMPARE_COLORS[0], a), ("Слой B", COMPARE_COLORS[1], b)):
            row = panel(window)
            row.pack(fill="x", padx=13, pady=(9, 0))
            label(row, title, 10, color, True, width=8, anchor="w").pack(side="left")
            combo = ttk.Combobox(row, values=[f"{self.rows[k]['name']}  ·  {self.rows[k]['file']}" for k in order], state="readonly")
            combo.current(order.index(key))
            combo.pack(side="left", fill="x", expand=True)
            entries.append(combo)
        bar = panel(window)
        bar.pack(fill="x", padx=13, pady=10)
        label(bar, "Совпадение", 9, COMPARE_COLORS[2]).pack(side="left")

        def apply():
            pair = [order[combo.current()] for combo in entries]
            if pair[0] == pair[1]:
                feedback.set("Выберите два разных слоя")
            elif self.run(lambda: self.session.update_view({"compare": pair}, expected_project=project_id)):
                window.destroy()

        self.button(bar, "Сравнить", apply, primary=True, side="right")
        feedback, widget = self.text(window, color=WARNING, size=9)
        widget.pack(anchor="w", padx=13)

    def diagnostic_text(self, issues, headline=""):
        severity = {"error": "Ошибка", "warning": "Замечание", "info": "Информация"}
        rows = [headline] if headline else []
        for entry in issues:
            rows.append(f"{severity[entry['severity']]}  ·  {entry['file'] or 'Комплект'}\n{entry['message']}")
        if not rows:
            rows.append("При чтении ошибок не найдено." if self.summary else "Откройте комплект для проверки.")
        self.show_text(self.diagnostics, "\n\n".join(rows))

    def check(self):
        if self.project:
            result = self.run(lambda: check_project(self.project))
            if result:
                headline = f"Ошибок {result['errors']}  ·  Замечаний {result['warnings']}"
                if result["profile_area_mm2"] is not None:
                    headline += "\nПлощадь контура " + display_value(result["profile_area_mm2"], self.view["units"], area=True)
                self.diagnostic_text(result["diagnostics"], headline)

    def layer_data(self):
        if not self.project:
            return
        layer = get_layer(self.project, self.view["active_layer"])
        info = layer.summary()
        window = self.dialog(info["file"], "650x490")
        label(window, info["name"], 13, ACCENT, True).pack(anchor="w", padx=13, pady=(10, 2))
        field = self.readout(window, wrap="word")
        data = [f"{info['objects']} объектов  ·  Единицы файла {UNITS[info['units']][1]}"]
        for key, values in info["attributes"].items():
            data.append(f"{key}  {' / '.join(values)}")
        if info["drill_table"]:
            data.append("\nСверло      Диаметр        Отверстия     Фрезеровка")
            for row in sorted(info["drill_table"], key=lambda item: item["diameter_mm"]):
                data.append(f"{row['tool']:8s} {display_value(row['diameter_mm'], self.view['units']):13s} "
                            f"{row['holes']:>7d}              {row['routs']:>7d}")
        elif layer.tools:
            data.append("\nАпертура      Шаблон      Параметры в единицах файла")
            for key, row in layer.tools.items():
                params = " × ".join(f"{value:g}" for value in row.get("parameters", ()))
                data.append(f"{key:8s} {row['template']}    {params}")
        self.show_text(field, "\n".join(data))

    def open_source(self):
        if not self.project:
            return
        key = self.view["active_layer"]
        window = self.dialog(self.rows[key]["file"], "820x550")
        toolbar = panel(window)
        toolbar.pack(fill="x", padx=10, pady=7)
        line = tk.IntVar(self.root, 1)
        count = 120
        self.button(toolbar, "Назад", lambda: load(max(1, line.get()-count)))
        self.button(toolbar, "Дальше", lambda: load(line.get()+count))
        position, widget = self.text(toolbar, size=9)
        widget.pack(side="right")
        field = self.readout(window, wrap="none")
        field.configure(font=("Consolas", 10))

        def load(start):
            page = self.run(lambda: self.session.source(key, start, count))
            if page and page["lines"]:
                line.set(start)
                end = start+len(page["lines"])-1
                position.set(f"Строки {start}–{end} из {page['line_count']}")
                self.show_text(field, "\n".join(f"{index:>7}  {value}" for index, value in enumerate(page["lines"], start)))

        load(1)

    def find(self):
        if not self.project:
            return
        query = simpledialog.askstring("Поиск", "D-код, номер сверла, имя цепи или компонента X2/X3", parent=self.root)
        if not query or not query.strip():
            return
        result = search(self.project, query=query, limit=100)
        window = self.dialog("Результаты поиска", "700x450")
        label(window, f"Найдено {result['total']}   ·   Показано {len(result['objects'])}", 10, INK).pack(anchor="w", padx=12, pady=8)
        listing = ttk.Treeview(window, columns=("file", "type", "code", "number"), show="headings", selectmode="browse")
        for key, title, width in (("file", "Слой", 260), ("type", "Тип", 145), ("code", "Код", 115), ("number", "Объект", 105)):
            listing.heading(key, text=title)
            listing.column(key, width=width, anchor="w")
        for index, row in enumerate(result["objects"]):
            listing.insert("", "end", iid=str(index), values=(row["file"], KINDS[row["kind"]], row["code"], row["object_id"]))
        scroll = ttk.Scrollbar(window, command=listing.yview)
        listing.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y", pady=(0, 8), padx=(0, 6))
        listing.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=(0, 8))
        project_id = self.summary["id"]

        def choose(_):
            ids = listing.selection()
            if ids and self.summary and project_id == self.summary["id"]:
                row = result["objects"][int(ids[0])]
                key = row["layer_id"]
                ref = {"layer_id": key, "object_id": row["object_id"]}
                x0, y0, x1, y1 = row["bounds_mm"]
                camera = {"active_layer": key, "compare": None, "center_mm": None, "scale_px_mm": None,
                          "fit_bounds_mm": (x0-1, y0-1, x1+1, y1+1)}
                selection = {**NO_SELECTION, "at_mm": row.get("start_mm"), "objects": [ref]}
                if self.run(lambda: self.session.update_layers(changes={key: {"visible": True}}, view=camera,
                                                                selection=selection, expected_project=project_id)):
                    self.tabs.select(self.inspector)
                    window.destroy()

        listing.bind("<Double-Button-1>", choose)
        listing.bind("<Return>", choose)
        listing.focus_set()

    def resized(self, _):
        self.remember_size()
        self.request_frame()

    def remember_size(self):
        if self.size_job:
            self.root.after_cancel(self.size_job)

        def record():
            self.size_job = None
            if self.view and list(self.size()) != self.view["size_px"]:
                self.change_view(size_px=self.size())

        self.size_job = self.root.after(180, record)

    def frame_stamp(self):
        return (self.summary["id"], self.view["revision"], *self.size()) if self.summary else (None, 0, *self.size())

    def request_frame(self):
        stamp = self.frame_stamp()
        if not self.view:
            if stamp != self.paint_stamp:
                self.paint_stamp = stamp
                self.canvas.delete("all")
                w, h = self.size()
                self.canvas.create_text(w/2, h/2-12, text="Откройте комплект", fill=INK, font=("Segoe UI", 20, "bold"))
                self.canvas.create_text(w/2, h/2+27, text="ZIP выпуска, Gerber или сверловка", fill=MUTED, font=("Segoe UI", 11))
            return
        self.requested = stamp
        if not self.future and stamp != self.paint_stamp:
            summary, view = self.summary, self.view

            def paint():
                project = self.session.project_data(summary)
                image, _ = self.renderer.render(project, view, *stamp[2:])
                return project, image

            self.future = self.executor.submit(paint)
            self.root.after(32, lambda: self.receive_frame(stamp))

    def receive_frame(self, stamp):
        if not self.future.done():
            self.root.after(32, lambda: self.receive_frame(stamp))
            return
        future, self.future = self.future, None
        try:
            project, self.bitmap = future.result()
            if self.summary and stamp[0] == self.summary["id"] and self.requested == stamp:
                from PIL import ImageTk
                self.project = project
                self.image = ImageTk.PhotoImage(self.bitmap, master=self.root)
                if self.canvas.find_withtag("film"):
                    self.canvas.itemconfigure("film", image=self.image)
                else:
                    self.canvas.delete("all")
                    self.canvas.create_image(0, 0, anchor="nw", image=self.image, tags="film")
                if self.drag and self.drag[0] == "pan":
                    self.pan_motion(self.root_to_canvas_pointer())
                self.paint_stamp = stamp
                if self.view["selection"]["objects"]:
                    self.selection_readout()
        except Exception as exc:
            if self.requested == stamp:
                self.paint_stamp = stamp
                self.status_text.set(str(exc))
        self.request_frame()

    def root_to_canvas_pointer(self):
        event = tk.Event()
        event.x = self.canvas.winfo_pointerx()-self.canvas.winfo_rootx()
        event.y = self.canvas.winfo_pointery()-self.canvas.winfo_rooty()
        return event

    def close_window(self):
        self.closed = True
        self.executor.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()
