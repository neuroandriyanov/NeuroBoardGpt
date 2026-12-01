from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import ttk

from neuroboard.theme import ACCENT, FIELD, INK, MUTED, PAGE, label, panel

from .checks import copper
from .contact_repair import preview_contact_repair
from .copper_contacts import DEFECT_NAMES, count_contacts


GROUPS = (("pad", "Площадки"), ("via", "Переходы"), ("track", "Стыки дорожек"))


class BoardContactDialog:
    def __init__(self, owner):
        self.owner = owner
        self.snapshot = None
        self.items = {}
        self.draft = None
        self.busy = False
        self.window = tk.Toplevel(owner.root, background=PAGE)
        self.window.title("Примыкания меди")
        self.window.transient(owner.root)
        self.window.geometry("940x620")
        self.window.minsize(720, 510)
        self.window.bind("<Escape>", lambda _: self.window.destroy())
        body = panel(self.window, PAGE)
        body.pack(fill="both", expand=True, padx=12, pady=12)
        self.title = label(body, "", 11, INK, True)
        self.title.pack(anchor="w", pady=(0, 5))
        columns = ("kind", "center", "tangent", "shallow", "off_center", "near_gap", "covered")
        self.counts = ttk.Treeview(body, columns=columns, show="headings", height=3, selectmode="none")
        for key, caption in zip(columns, ("Примыкания", "Центр / стык", "Касание", "Слабое перекрытие",
                                          "Мимо центра", "Узкий просвет", "Перекрыто медью")):
            self.counts.heading(key, text=caption)
            self.counts.column(key, width=126, minwidth=82, anchor="center")
        self.counts.pack(fill="x", pady=(0, 8))

        table = panel(body)
        table.pack(fill="both", expand=True)
        columns = ("layer", "net", "objects", "defect", "distance")
        self.rows = ttk.Treeview(table, columns=columns, show="headings", selectmode="browse")
        for key, caption, width in zip(columns, ("Слой", "Цепь", "Объекты", "Дефект", "мм"),
                                       (96, 130, 235, 192, 60)):
            self.rows.heading(key, text=caption)
            self.rows.column(key, width=width, minwidth=55, stretch=key not in ("layer", "distance"))
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.rows.yview)
        self.rows.configure(yscrollcommand=scroll.set)
        self.rows.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.rows.bind("<<TreeviewSelect>>", self.select)
        self.rows.bind("<Double-1>", lambda _: self.show_on_board())

        self.diagram = tk.Canvas(body, background=FIELD, highlightthickness=0, height=129)
        self.diagram.pack(fill="x", pady=(8, 0))
        self.diagram.bind("<Configure>", lambda _: self.draw_preview())
        self.status = label(body, "", 9, MUTED, anchor="w", justify="left", wraplength=850)
        self.status.pack(fill="x", pady=6)
        buttons = panel(body)
        buttons.pack(fill="x")
        self.locate = ttk.Button(buttons, text="Показать на плате", command=self.show_on_board)
        self.preview = ttk.Button(buttons, text="Предпросмотр", command=self.preview_selected)
        self.apply = ttk.Button(buttons, text="Применить", style="Accent.TButton", command=self.apply_draft)
        for button in (self.locate, self.preview, self.apply):
            button.pack(side="left", padx=(0, 6))
        ttk.Button(buttons, text="Закрыть", command=self.window.destroy).pack(side="right")
        self.observe(owner.summary)

    def observe(self, summary):
        if summary is None:
            self.window.destroy()
            return
        snapshot = summary["id"], summary["revision"]
        if snapshot == self.snapshot:
            return
        self.snapshot = snapshot
        report = count_contacts(self.owner.doc)
        objects = report["objects"]
        self.title.configure(text=f"Ревизия {snapshot[1]} · площадок {objects['pads']} · "
                                  f"переходов {objects['vias']} · дорожек {objects['tracks']}")
        self.counts.delete(*self.counts.get_children())
        for kind, name in GROUPS:
            row = report["counts"][kind]
            self.counts.insert("", "end", values=(name, row["centered"] + row["joined"], row["tangent"],
                               row["shallow"], row["off_center"], row["near_gap"], row["covered"]))
        self.rows.delete(*self.rows.get_children())
        self.items = {str(row["id"]): row for row in report["issues"]}
        for key, row in self.items.items():
            layer = self.owner.doc.layers[row["layer"]]["name"]
            size = row["gap_mm"] or row["overlap_mm"]
            self.rows.insert("", "end", iid=key, values=(layer, row["net"], " · ".join(row["objects"]),
                             DEFECT_NAMES[row["status"]], f"{size:.6f}".rstrip("0").rstrip(".")))
        self.select()
        if not self.items:
            self.status.configure(text="Касаний, слабых примыканий и узких открытых просветов нет.")

    def selected(self):
        picked = self.rows.selection()
        return self.items.get(picked[0]) if picked else None

    def buttons(self):
        selected = self.selected() is not None and not self.busy
        self.locate.configure(state="normal" if selected else "disabled")
        self.preview.configure(state="normal" if selected else "disabled")
        ready = selected and self.draft and self.draft["safe_to_apply"]
        self.apply.configure(state="normal" if ready else "disabled")

    def select(self, _=None):
        self.draft = None
        row = self.selected()
        self.status.configure(text=row["message"] if row else "")
        self.buttons()
        self.draw_preview()

    def show_on_board(self):
        row = self.selected()
        if row and not self.busy and self.owner.show_contact(row, self.snapshot[1]):
            self.window.withdraw()

    def background(self, work, finish):
        self.busy = True
        self.buttons()
        snapshot = self.snapshot
        queue = Queue(maxsize=1)

        def run():
            try:
                outcome = work()
            except Exception as error:
                outcome = error
            queue.put(outcome)

        def poll():
            try:
                outcome = queue.get_nowait()
            except Empty:
                self.window.after(100, poll)
                return
            self.busy = False
            if isinstance(outcome, Exception):
                self.status.configure(text=str(outcome))
            elif self.snapshot == snapshot:
                finish(outcome)
            self.buttons()

        Thread(target=run, daemon=True).start()
        self.window.after(100, poll)

    def preview_selected(self):
        row = self.selected()
        if row is None or self.busy:
            return
        self.draft = None
        self.draw_preview()
        self.status.configure(text="Подбираю геометрию и проверяю DRC…")
        project_id, revision = self.snapshot
        baseline = self.owner.board_report
        self.background(lambda: preview_contact_repair(self.owner.store, project_id, revision, row["id"],
                                                        baseline=baseline),
                        self.show_preview)

    def show_preview(self, report):
        row = self.selected()
        if row is None or row["id"] != report["contact"]["id"]:
            return
        if report["state"] == "manual_required":
            self.status.configure(text="Требуется ручная корректировка трассы или её окружения.")
            return
        self.draft = report
        self.draw_preview()
        self.status.configure(text=("Предпросмотр прошёл проверку. Новый маршрут показан бирюзовым."
                                    if report["safe_to_apply"] else
                                    "Предпросмотр показал новые ошибки DRC или потерю связи."))

    def draw_preview(self):
        canvas = self.diagram
        canvas.delete("all")
        if not self.draft:
            return
        row = self.draft["contact"]
        board = self.owner.doc
        key, patch = next(iter(self.draft["changes"]["tracks"].items()))
        old = board.design["tracks"][key]
        x, y = row.get("center_mm", row["at"])
        width, height = canvas.winfo_width(), canvas.winfo_height()
        scale = max(1, min(width / 8, height / 6))

        def screen(point):
            return width / 2 + (point[0] - x) * scale, height / 2 - (point[1] - y) * scale

        target = next(item for item in map(tuple, row["keys"]) if item != ("track", key))
        for shape in copper(board)[row["layer"]]:
            if shape.key != target:
                continue
            if shape.panel:
                canvas.create_polygon(*[p for point in shape.points for p in screen(point)], fill=MUTED)
            else:
                a, b = map(screen, shape.points)
                radius = shape.radius * scale
                if a == b:
                    canvas.create_oval(a[0] - radius, a[1] - radius, a[0] + radius, a[1] + radius,
                                       fill=MUTED, outline="")
                else:
                    canvas.create_line(*a, *b, fill=MUTED, width=2 * radius, capstyle="round")
        stroke = board.track_style(old)["width_mm"] * scale
        for points, color in ((old["points"], "#d99e71"), (patch["points"], ACCENT)):
            canvas.create_line(*[p for point in points for p in screen(point)], fill=color, width=stroke,
                               capstyle="round", joinstyle="round")

    def apply_draft(self):
        if not self.draft or not self.draft["safe_to_apply"] or self.busy:
            return
        project_id, revision = self.snapshot
        changes = self.draft["changes"]
        self.status.configure(text="Применяю проверенный маршрут…")
        self.background(lambda: self.owner.store.edit_board(project_id, revision, changes, preview=False),
                        lambda _: self.owner.sync(self.owner.store.state()))
