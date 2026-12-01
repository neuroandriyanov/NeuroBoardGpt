from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from neuroboard.theme import (ACCENT, INK, LINE, MUTED, PAGE, PANEL, WARNING, label, panel,
                              status_image, styles, workspace_header)

from .fabrication import PROFILE_FIELDS, PROFILE_SECTIONS, REQUIRED_PROFILE_FIELDS
from .geometry import ASSET_FORMATS, MOUNT_TYPES, LibraryError
from .preview import BACK, LAYER_NAMES, Preview, decode_text, read_mesh, read_step
from .store import read_asset_file
from .taxonomy import CATEGORIES, TYPE_LABELS, category_terms, component_title, matches, normalize

TABS = {"footprint": "Посадочное место", "symbol": "УГО", "model_3d": "3D-модель", "pspice": "PSpice"}
ASSETS = {"pspice": "PSpice", "model_3d": "3D-модель", "mesh_3d": "Сетка для STEP"}


def profile_title(profile):
    suffix = "по умолчанию" if profile.get("builtin") else f"ред. {profile['revision']}"
    return f"{profile['name']} · {suffix}"


class LibraryWindow:
    def __init__(self, root, library):
        self.root, self.library = root, library
        self.selected = None
        self.unit_id = None
        self.mode = "footprint"
        self.view = None
        self.last_event = None
        self.poll_request = None
        self.layer_vars = {}
        self.open_branches = {}
        self.tree_filter_active = False
        self.preview_job = None
        self.preview_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="model-preview")
        self.status_icons = {
            "ok": status_image(root, "#208375", [(4,7),(5,8),(6,9),(6,8),(7,8),(8,7),(9,6),(10,5)]),
            "warning": status_image(root, "#b2732b", [(7,4),(7,5),(7,6),(7,7),(7,10)]),
            "error": status_image(root, "#b44954", [(5,5),(6,6),(7,7),(8,8),(9,9),(5,9),(6,8),(8,6),(9,5)]),
        }
        root.title("LibGpt — Библиотека компонентов")
        screen_w, screen_h = root.winfo_screenwidth(), root.winfo_screenheight()
        width, height = min(1400, screen_w-85), min(850, screen_h-100)
        root.geometry(f"{width}x{height}+{max(20,(screen_w-width)//2)}+{max(20,(screen_h-height)//2-12)}")
        root.minsize(950, 600)
        root.configure(background=PAGE)
        root.protocol("WM_DELETE_WINDOW", self.close)
        styles(root)

        header = workspace_header(root, "LIBGPT", "Библиотека компонентов")
        ttk.Button(header, text="Техпрофили", command=self.profile_dialog).pack(side="right", padx=(6,18))
        self.archived = tk.BooleanVar(root, False)
        ttk.Checkbutton(header, text="Архив", variable=self.archived, command=self.change_archive).pack(side="right", padx=8)

        self.build_log()
        content = panel(root, PAGE)
        content.pack(fill="both", expand=True, padx=14, pady=(12, 10))
        content.grid_rowconfigure(0, weight=1)
        content.grid_columnconfigure(1, weight=1)
        self.build_sidebar(content)
        self.build_preview(content)
        self.build_details(content)
        self.refresh_tree()
        self.poll()

    def close(self):
        if self.poll_request is not None:
            self.root.after_cancel(self.poll_request)
        self.preview_worker.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()

    def build_sidebar(self, parent):
        nav = panel(parent, width=274)
        nav.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        nav.pack_propagate(False)
        label(nav, "Компоненты", 12, INK, True).pack(anchor="w", padx=14, pady=(14, 10))
        self.query = tk.StringVar()
        search = ttk.Entry(nav, textvariable=self.query)
        search.pack(fill="x", padx=12)
        label(nav, "Артикул, функция, корпус, производитель", 8, MUTED).pack(anchor="w", padx=13, pady=(4, 7))
        self.query.trace_add("write", self.change_query)
        body = panel(nav)
        body.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        self.tree = ttk.Treeview(body, show="tree", style="Catalogue.Treeview", selectmode="browse")
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.tree_selection)
        self.tree.column("#0", width=207, stretch=True)
        self.tree.tag_configure("category", foreground=INK)
        self.tree.tag_configure("type", foreground=MUTED)

    def build_preview(self, parent):
        wrapper = panel(parent)
        wrapper.grid(row=0, column=1, sticky="nsew")
        top = panel(wrapper)
        top.pack(fill="x", padx=14, pady=(12, 8))
        self.preview_title = label(top, "Предпросмотр", 13, INK, True)
        self.preview_title.pack(side="left")
        ttk.Button(top, text="Вписать", style="View.TButton", command=lambda: self.preview.reset()).pack(side="right")
        tabs = panel(wrapper)
        tabs.pack(fill="x", padx=10, pady=(0, 7))
        self.tabs = {}
        for key, name in TABS.items():
            self.tabs[key] = ttk.Button(tabs, text=name, style="View.TButton", command=lambda k=key: self.change_tab(k))
            self.tabs[key].pack(side="left", padx=2)
        self.unit_bar = panel(wrapper)
        label(self.unit_bar, "Секция", 9, MUTED).pack(side="left", padx=(0, 9))
        self.unit_picker = ttk.Combobox(self.unit_bar, state="readonly", width=28)
        self.unit_picker.pack(side="left")
        self.unit_picker.bind("<<ComboboxSelected>>", self.unit_changed)
        self.layer_bar = panel(wrapper)
        self.layer_bar.pack(side="bottom", fill="x", padx=10, pady=(3, 4))
        self.layer_controls = []
        for key, name in LAYER_NAMES.items():
            var = tk.BooleanVar(value=key not in ("mask", "paste"))
            self.layer_vars[key] = var
            control = ttk.Checkbutton(self.layer_bar, text=name, variable=var, command=self.layer_change)
            control.pack(side="left", padx=(4, 7), pady=4)
            self.layer_controls.append(control)
        self.plot = panel(wrapper, BACK)
        self.plot.pack(fill="both", expand=True, padx=10)
        self.preview = Preview(self.plot)
        self.preview.view_changed = self.update_view
        self.model_frame = panel(self.plot, BACK)
        self.model_text = tk.Text(self.model_frame, background=BACK, foreground="#dbe8f4", wrap="none",
                                  borderwidth=0, highlightthickness=0, font=("Consolas", 10), padx=18, pady=15)
        scroll = ttk.Scrollbar(self.model_frame, orient="vertical", command=self.model_text.yview)
        horizontal = ttk.Scrollbar(self.model_frame, orient="horizontal", command=self.model_text.xview)
        self.model_text.configure(yscrollcommand=scroll.set, xscrollcommand=horizontal.set)
        horizontal.pack(side="bottom", fill="x")
        scroll.pack(side="right", fill="y")
        self.model_text.pack(side="left", fill="both", expand=True)
        self.model_text.configure(state="disabled")
        self.preview.pack(fill="both", expand=True)

    def build_details(self, parent):
        right = panel(parent, width=274)
        right.grid(row=0, column=2, sticky="nsew", padx=(10, 0))
        right.pack_propagate(False)
        label(right, "Карточка", 12, INK, True).pack(anchor="w", padx=14, pady=(14, 10))
        content = panel(right)
        content.pack(fill="both", expand=True, padx=(14, 7), pady=(0, 8))
        self.detail_canvas = tk.Canvas(content, background=PANEL, highlightthickness=0, borderwidth=0)
        scrollbar = ttk.Scrollbar(content, orient="vertical", command=self.detail_canvas.yview)
        self.detail_canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.detail_canvas.pack(side="left", fill="both", expand=True)
        self.detail_body = panel(self.detail_canvas)
        details = self.detail_canvas.create_window(0, 0, anchor="nw", window=self.detail_body)
        self.detail_canvas.bind("<Configure>", lambda event: self.detail_canvas.itemconfigure(details, width=event.width))
        self.detail_body.bind("<Configure>", lambda _: self.detail_canvas.configure(scrollregion=self.detail_canvas.bbox(details)))
        self.detail_canvas.bind("<MouseWheel>", lambda event: self.detail_canvas.yview_scroll(-1 if event.delta > 0 else 1, "units"))

    def build_log(self):
        frame = panel(self.root)
        frame.pack(fill="x", side="bottom", padx=14, pady=(0, 12))
        self.log = ttk.Treeview(frame, columns=("at", "actor", "message"), show="tree headings", height=4)
        self.log.heading("#0", text="")
        self.log.column("#0", width=38, minwidth=38, stretch=False)
        for key, title, width in [("at", "Время", 88), ("actor", "Источник", 88), ("message", "Событие", 600)]:
            self.log.heading(key, text=title, anchor="w")
            self.log.column(key, width=width, minwidth=50, stretch=key=="message")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log.pack(side="left", fill="x", expand=True)

    def refresh_tree(self):
        query = self.query.get()
        tokens = normalize(query).split()
        archived = self.archived.get()
        entries = self.library.list_components(query=query, archived=archived)
        groups = {category: {} for category in CATEGORIES}
        for entry in entries:
            groups[entry["category"]].setdefault(entry["component_type"], []).append(entry)

        if not self.tree_filter_active:
            for item in self.tree.get_children():
                self.open_branches[item] = self.tree.item(item, "open")
                for node in self.tree.get_children(item):
                    if node.startswith("type-"):
                        self.open_branches[node] = self.tree.item(node, "open")
        self.tree_filter_active = bool(tokens)
        current_id = self.selected["id"] if self.selected else None
        self.tree.delete(*self.tree.get_children())

        def insert_branch(parent, branch_id, title, count, tag):
            text = f"{title}  ·  {count}" if count else title
            expanded = bool(tokens) or self.open_branches.get(branch_id, bool(count))
            self.tree.insert(parent, "end", iid=branch_id, text=text, open=expanded, tags=(tag,))

        for category, title in CATEGORIES.items():
            members = groups[category]
            types = {type_id: name for type_id, name in TYPE_LABELS[category].items()
                     if members.get(type_id) or (not archived and matches(category_terms(category, type_id), tokens))}
            count = sum(map(len, members.values()))
            if archived and not count:
                continue
            if tokens and not (count or types or matches(category_terms(category), tokens)):
                continue
            root = f"category-{category}"
            insert_branch("", root, title, count, "category")
            for type_id, name in types.items():
                branch = f"type-{type_id}"
                parts = members.get(type_id, [])
                insert_branch(root, branch, name, len(parts), "type")
                self.insert_parts(branch, parts)
            self.insert_parts(root, members.get(None, []))
        if current_id is not None and self.tree.exists(current_id):
            self.tree.selection_set(current_id)
            latest = self.library.get_component(current_id)
            if self.selected["revision"] != latest["revision"]:
                self.show_component(current_id)

    def update_view(self, **changes):
        self.sync_view(self.library.set_view(**changes))

    def change_query(self, *_):
        query = self.query.get()[:1000]
        if self.view is None or query != self.view["query"]:
            self.update_view(query=query)

    def change_archive(self):
        self.update_view(archived=self.archived.get(), component_id=None)

    def change_tab(self, mode):
        self.update_view(mode=mode, zoom=1, pan=[0, 0], rotation=[-0.7, 0.6])

    def sync_view(self, state):
        before = self.view or {}
        if state == before:
            return
        self.view = state
        if any(before.get(key) != state[key] for key in ("query", "archived")):
            self.archived.set(state["archived"])
            if self.query.get() != state["query"]:
                self.query.set(state["query"])
            self.refresh_tree()
        self.mode, self.unit_id = state["mode"], state["unit_id"]
        if any(before.get(key) != state[key] for key in ("component_id", "mode", "unit_id")):
            self.show_component(state["component_id"])
        for layer, flag in self.layer_vars.items():
            flag.set(layer in state["layers"])
        self.preview.layers = {key: flag.get() for key, flag in self.layer_vars.items()}
        self.preview.apply_view(state)

    def insert_parts(self, parent, parts):
        for entry in sorted(parts, key=lambda part: (normalize(component_title(part)), normalize(part["mpn"]))):
            self.tree.insert(parent, "end", iid=entry["id"], text=component_title(entry))

    def tree_selection(self, _):
        values = self.tree.selection()
        if values and not values[0].startswith(("category-", "type-")):
            if self.selected is None or self.selected["id"] != values[0]:
                self.update_view(component_id=values[0], zoom=1, pan=[0, 0], rotation=[-0.7, 0.6])

    def show_component(self, component_id):
        if self.selected is None or self.selected["id"] != component_id:
            self.detail_canvas.yview_moveto(0)
        self.selected = self.library.get_component(component_id) if component_id is not None else None
        if component_id is not None and self.tree.exists(component_id):
            self.tree.selection_set(component_id)
            self.tree.see(component_id)
        else:
            self.tree.selection_remove(self.tree.selection())
        self.refresh_details()
        self.set_view(self.mode)

    def refresh_details(self):
        for child in self.detail_body.winfo_children():
            child.destroy()
        component = self.selected
        if not component:
            label(self.detail_body, "Выберите компонент", 10, MUTED).pack(anchor="w")
            return
        design = component["design"]
        title = component_title(design)
        label(self.detail_body, title, 16, INK, True, wraplength=232, justify="left").pack(anchor="w")
        label(self.detail_body, design["manufacturer"], 9, MUTED, wraplength=212, justify="left").pack(anchor="w", pady=(1, 7))
        if design["description"] != title:
            label(self.detail_body, design["description"], 10, INK, wraplength=213, justify="left").pack(anchor="w", pady=(0, 9))
        symbol = design.get("symbol")
        if symbol:
            reference = symbol["ref_prefix"] + "1"
            units = symbol.get("units", [])
            if units:
                section_range = "." + units[0]["id"]
                if len(units) > 1:
                    section_range += f" … {reference}.{units[-1]['id']}"
                reference += section_range
            reference_row = panel(self.detail_body)
            reference_row.pack(fill="x", pady=(0, 8))
            label(reference_row, "На схеме", 9, MUTED).pack(side="left")
            label(reference_row, reference, 11, ACCENT, True).pack(side="right")
        category = design["category"]
        component_type = design.get("component_type")
        path = CATEGORIES[category]
        if component_type is not None:
            path += " › " + TYPE_LABELS[category][component_type]
        fields = [("Функция", path), ("Посадочное место", component["footprint"]["name"]),
                  ("Монтаж", MOUNT_TYPES[component["footprint"]["mount_type"]]),
                  ("Техпрофиль", f"{component['profile']['name']} · ред. {component['profile']['revision']}"),
                  ("Редакция компонента", str(component["revision"]))]
        for key, value in fields:
            label(self.detail_body, key, 8, MUTED).pack(anchor="w", pady=(4, 1))
            label(self.detail_body, value, 9, INK, True, wraplength=210, justify="left").pack(anchor="w")
        if component["footprint"]["warnings"]:
            label(self.detail_body, f"Замечания к площадкам и маркировке · {len(component['footprint']['warnings'])}",
                  9, WARNING, wraplength=210, justify="left").pack(anchor="w", pady=(6, 0))
        assets = {asset["kind"]: asset["filename"] for asset in component["assets"]}
        divider = panel(self.detail_body, LINE, height=1)
        divider.pack(fill="x", pady=(11, 8))
        for kind, title in ASSETS.items():
            row = panel(self.detail_body)
            row.pack(fill="x", pady=2)
            label(row, title, 9, MUTED).pack(side="left")
            action = ttk.Button(row, text="+" if kind not in assets else "Заменить", style="View.TButton",
                                command=lambda k=kind: self.add_asset(k))
            if not component["archived"]:
                action.pack(side="right")
            if kind in assets:
                label(self.detail_body, assets[kind], 8, INK, wraplength=210, justify="left").pack(anchor="w")
        if design["sources"]:
            ttk.Button(self.detail_body, text="Документация", command=self.show_sources).pack(fill="x", pady=(5,0))
        ttk.Button(self.detail_body, text="Экспорт ZIP", command=self.export_component).pack(fill="x", pady=(5, 0))
        ttk.Button(self.detail_body, text="Восстановить" if component["archived"] else "В архив",
                   command=self.archive_component).pack(fill="x", pady=(5, 0))

    def layer_change(self):
        self.update_view(layers=[key for key, flag in self.layer_vars.items() if flag.get()])

    def pspice_preview(self, component):
        if not component:
            return "Выберите компонент в библиотеке"
        if not any(asset["kind"] == "pspice" for asset in component["assets"]):
            return "Модель PSpice отсутствует"
        try:
            _, data = self.library.read_asset(component["id"], "pspice")
        except (LibraryError, OSError) as exc:
            return str(exc)
        body = decode_text(data[:131072])
        if len(data) > 131072:
            body += "\n\n[Предпросмотр первых 128 КиБ]"
        return body

    def mesh_preview(self, component):
        assets = {asset["kind"]: asset["filename"] for asset in component["assets"]}
        for kind in ("model_3d", "mesh_3d"):
            filename = assets.get(kind)
            if filename and Path(filename).suffix.lower() in ASSET_FORMATS["mesh_3d"]:
                try:
                    return read_mesh(*self.library.read_asset(component["id"], kind)), ""
                except (ValueError, OSError) as exc:
                    return None, str(exc)
        if "model_3d" in assets:
            try:
                _, data = self.library.read_asset(component["id"], "model_3d")
                return read_step(data), ""
            except (ValueError, OSError) as exc:
                return None, str(exc)
        return None, "3D-модель отсутствует"

    def unit_changed(self, _):
        index = self.unit_picker.current()
        if self.mode == "symbol" and self.selected and index >= 0:
            symbol = self.selected["design"]["symbol"]
            units = symbol.get("units", []) if symbol else []
            if index < len(units):
                self.update_view(unit_id=units[index]["id"], zoom=1, pan=[0, 0])

    def set_view(self, mode):
        if self.preview_job is not None:
            self.preview_job.cancel()
            self.preview_job = None
        self.mode = mode
        component = self.selected
        symbol = component["design"]["symbol"] if component and mode == "symbol" else None
        units = symbol.get("units", []) if symbol else []
        unit = None
        if units:
            index = next((i for i, section in enumerate(units) if section["id"] == self.unit_id), 0)
            unit = units[index]
            self.unit_id = unit["id"]
            reference = symbol["ref_prefix"] + "1"
            self.unit_picker.configure(values=[f"{reference}.{section['id']}  ·  {section['name']}" for section in units])
            self.unit_picker.current(index)
            self.unit_bar.pack(fill="x", padx=14, pady=(0, 8), before=self.plot)
        else:
            self.unit_bar.pack_forget()
        self.preview_title.configure(text=component_title(component["design"]) if component else "Предпросмотр")
        for key, button in self.tabs.items():
            button.configure(style="Current.View.TButton" if key == mode else "View.TButton")
        for control in self.layer_controls:
            control.state(["!disabled"] if mode == "footprint" and component else ["disabled"])
        self.preview.pack_forget()
        self.model_frame.pack_forget()
        if mode == "pspice":
            self.model_text.configure(state="normal")
            self.model_text.delete("1.0", "end")
            self.model_text.insert("1.0", self.pspice_preview(component))
            self.model_text.configure(state="disabled")
            self.model_frame.pack(fill="both", expand=True)
            return
        message = ""
        if component and mode == "symbol" and symbol is None:
            message = "Условное графическое обозначение отсутствует"
        self.preview.pack(fill="both", expand=True)
        if component and mode == "model_3d":
            self.preview.show(mode, component, message="Загрузка 3D-модели…")
            job = self.preview_worker.submit(self.mesh_preview, component)
            self.preview_job = job
            self.root.after(40, self.finish_preview, component, job)
            return
        self.preview.show(mode, component, message=message, symbol_unit=unit)
        if self.view is not None:
            self.preview.apply_view(self.view)

    def finish_preview(self, component, job):
        if self.preview_job is not job:
            return
        if not job.done():
            self.root.after(40, self.finish_preview, component, job)
            return
        self.preview_job = None
        mesh, message = job.result()
        self.preview.show("model_3d", component, mesh, message)
        if self.view is not None:
            self.preview.apply_view(self.view)

    def poll(self):
        self.sync_view(self.library.get_view())
        events = self.library.events(70)
        marker = events[0]["id"] if events else 0
        if marker != self.last_event:
            self.last_event = marker
            self.log.delete(*self.log.get_children())
            for event in events:
                at = datetime.fromisoformat(event["at"]).astimezone().strftime("%H:%M:%S")
                self.log.insert("", "end", image=self.status_icons.get(event["level"]),
                                values=(at, event["actor"], event["message"]))
            self.refresh_tree()
        self.poll_request = self.root.after(900, self.poll)

    def fail(self, error, parent=None):
        self.library.log_failure("Интерфейс", error)
        messagebox.showerror("Библиотека компонентов", str(error), parent=parent or self.root)

    def add_asset(self, kind):
        extensions = " ".join(f"*{ext}" for ext in sorted(ASSET_FORMATS[kind]))
        filename = filedialog.askopenfilename(parent=self.root, title=ASSETS[kind],
                                              filetypes=[(ASSETS[kind], extensions), ("Все файлы", "*")])
        if filename:
            path = Path(filename)
            try:
                self.library.attach_asset(self.selected["id"], self.selected["revision"], kind, path.name,
                                          read_asset_file(path), "Интерфейс")
                self.show_component(self.selected["id"])
            except (ValueError, OSError) as exc:
                self.fail(exc)

    def show_sources(self):
        dialog = tk.Toplevel(self.root, background=PANEL)
        dialog.title("Документация")
        dialog.transient(self.root)
        text = tk.Text(dialog, width=72, height=8, wrap="word", padx=12, pady=12)
        text.insert("1.0", "\n\n".join(self.selected["design"]["sources"]))
        text.configure(state="disabled")
        text.pack(fill="both", expand=True)

    def export_component(self):
        try:
            result = self.library.export_component(self.selected["id"])
            messagebox.showinfo("Экспорт ZIP", result["path"], parent=self.root)
        except (ValueError, OSError) as exc:
            self.fail(exc)

    def archive_component(self):
        entry = self.selected
        try:
            self.library.archive_component(entry["id"], entry["revision"], not entry["archived"], "Интерфейс")
            self.refresh_tree()
        except (ValueError, OSError) as exc:
            self.fail(exc)

    def profile_dialog(self):
        dialog = tk.Toplevel(self.root, background=PANEL)
        dialog.title("Технологические профили")
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.resizable(False, False)
        container = panel(dialog)
        container.pack(padx=16, pady=14)
        profiles = self.library.profiles()
        chooser = ttk.Combobox(container, state="readonly", width=54,
                               values=["Новый профиль"] + [profile_title(profile) for profile in profiles])
        chooser.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        name = tk.StringVar(dialog)
        label(container, "Название профиля", 9, MUTED).grid(row=1, column=0, sticky="w", padx=(0, 14))
        name_entry = ttk.Entry(container, textvariable=name)
        name_entry.grid(row=1, column=1, sticky="ew")
        tabs = ttk.Notebook(container)
        tabs.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 6))
        variables = {}
        fields = [name_entry]
        for section, section_fields in PROFILE_SECTIONS.items():
            tab = panel(tabs, padx=12, pady=8)
            tabs.add(tab, text=section)
            tab.columnconfigure(0, weight=1)
            for row, (key, title) in enumerate(section_fields.items()):
                variable = variables[key] = tk.StringVar(dialog)
                label(tab, title + ", мм", 9).grid(row=row, column=0, sticky="w", padx=(0, 14), pady=1)
                entry = ttk.Entry(tab, textvariable=variable, width=10)
                entry.grid(row=row, column=1, sticky="e", pady=1)
                fields.append(entry)
        notes = tk.StringVar(dialog)
        label(container, "Производитель / примечание", 9, MUTED).grid(row=3, column=0, sticky="w", pady=(5, 0))
        notes_entry = ttk.Entry(container, textvariable=notes)
        notes_entry.grid(row=3, column=1, sticky="ew", pady=(5, 0))
        fields.append(notes_entry)

        def selected_profile():
            index = chooser.current()
            return profiles[index-1] if index > 0 else None

        def populate(_=None):
            profile = selected_profile()
            editable = not (profile and profile.get("builtin"))
            presets = (profile or profiles[0])["parameters"]
            name.set(profile["name"] if profile else "")
            notes.set(profile["notes"] if profile else "")
            for key, variable in variables.items():
                variable.set(f"{presets[key]:g}" if key in presets else "")
            for field in fields:
                field.configure(state="normal" if editable else "readonly")
            apply.configure(text="Сохранить профиль" if editable else "Создать копию")

        def save():
            profile = selected_profile()
            if profile and profile.get("builtin"):
                chooser.current(0)
                populate()
                name.set(profile["name"] + " — копия")
                name_entry.focus_set()
                name_entry.selection_range(0, "end")
                return
            values = {}
            try:
                for key, variable in variables.items():
                    value = variable.get().strip()
                    if not value and key not in REQUIRED_PROFILE_FIELDS:
                        continue
                    try:
                        values[key] = float(value.replace(",", "."))
                    except ValueError:
                        raise LibraryError(f"Укажите число в поле «{PROFILE_FIELDS[key]}».") from None
                self.library.save_profile(name.get(), values, notes.get(), profile["id"] if profile else None,
                                          profile["revision"] if profile else None, "Интерфейс")
                dialog.destroy()
            except (ValueError, OSError) as exc:
                self.fail(exc, dialog)

        apply = ttk.Button(container, style="Accent.TButton", command=save)
        apply.grid(row=4, column=0, columnspan=2, sticky="e", pady=(10, 0))
        chooser.bind("<<ComboboxSelected>>", populate)
        chooser.current(1)
        populate()
