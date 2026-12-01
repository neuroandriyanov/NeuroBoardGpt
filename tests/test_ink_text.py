import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PcbGpt.pcb_board.mcp import registry as board_tools
from PcbGpt.pcb_board.store import BoardStore
from PcbGpt.pcb_board.view import board_scene, snapshot
from LibGpt.pcb_library.geometry import LibraryError
from LibGpt.pcb_library.mcp_server import dispatch
from SchemGpt.pcb_schematic.mcp import registry as schematic_tools
from SchemGpt.pcb_schematic.store import SchematicStore


class InkTextTests(unittest.TestCase):
    def test_board_correction_keeps_the_preview_when_visible_layers_change(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            store = BoardStore(root/"board",root/"library")
            project = store.create(title="Correction preview")
            key = project["id"]
            _, board = store.document(key)
            scene = board_scene(board,layers=["outline"],inspectable=True,compact_zones=True)
            context = snapshot(board,project["title"],40,30,scene=scene)
            self.assertTrue(context["items"])
            tools = board_tools(store)
            tools["set_board_view"][1](project_id=key,visible=[])

            notes = [{"at":[40,40],"text":"Уточнение"}]
            saved = store.submit_board_correction(key,1,40,30,[],"preview",texts=notes,context=context)
            retry = store.submit_board_correction(key,1,40,30,[],"preview",texts=notes,context=context)
            self.assertEqual(saved,retry)
            self.assertNotIn("texts",context)
            self.assertEqual(tools["wait_board_correction"][1](project_id=key,timeout_ms=0)["correction"],saved)
            self.assertEqual(store.get_correction("preview")["items"],json.loads(json.dumps(context["items"])))

    def test_pen_settings_and_editor_modes_are_shared_with_mcp(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for store_class, registry, suffix in ((SchematicStore,schematic_tools,"schematic"),
                                                   (BoardStore,board_tools,"board")):
                with self.subTest(editor=suffix):
                    store = store_class(root/suffix,root/"library")
                    project = store.create(title="Ink settings")
                    tools = registry(store)
                    get = tools[f"get_{suffix}_ink_settings"][1]
                    set_ = tools[f"set_{suffix}_ink_settings"][1]
                    select = tools[f"select_{suffix}"][1]
                    self.assertEqual(get(),{"pen_width":1,"window_geometry":None})
                    store.submit_sketch(project["id"],1,[{"points":[[10,10]]}],"default")
                    self.assertEqual(store.get_correction("default")["strokes"][0]["width"],1)

                    geometry = "800x615+-120+90"
                    set_(pen_width=5,window_geometry=geometry)
                    reopened = store_class(root/suffix,root/"library")
                    self.assertEqual(reopened.ink_settings(),{"pen_width":5,"window_geometry":geometry})
                    with self.assertRaises(LibraryError):
                        set_(pen_width=2,window_geometry="wrong")
                    self.assertEqual(reopened.ink_pen_width(),5)

                    for mode in ("correction","sketch","sheet"):
                        self.assertEqual(select(project["id"],mode=mode)["mode"],mode)
                        self.assertEqual(reopened.state()["mode"],mode)
                    self.assertEqual(reopened.state()["project"]["revision"],1)

    def test_schematic_corrections_of_one_revision_are_applied_together(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            store = SchematicStore(root/"schematic",root/"library")
            project = store.create(title="Batch")
            key = project["id"]
            _, document = store.document(key)
            notes = [{"at":[40,40],"text":"Уточнение"}]
            store.submit_sketch(key,1,[],"outdated",texts=notes)
            store.save(key,1,document.design)
            for correction in ("first","second"):
                store.submit_correction(key,"main",2,40,40,[],correction,texts=notes)
            first_png = Path(store.write_correction_image("first",b"old image"))
            self.assertEqual(Path(store.write_correction_image("first",b"updated image")).read_bytes(),b"updated image")

            with self.assertRaises(LibraryError):
                store.apply_corrections(["first","outdated"],2,document.design)
            self.assertTrue(first_png.exists())
            self.assertEqual(store.get_correction("first")["base_revision"],2)
            self.assertEqual(store.document(key)[0]["revision"],2)

            apply = schematic_tools(store)["apply_schematic_corrections"][1]
            for _ in range(2):
                applied = apply(["first","second"],2,document.design)
                self.assertEqual(applied["applied_revision"],3)
                self.assertEqual([row["status"] for row in applied["corrections"]],["applied","applied"])
            self.assertFalse(first_png.exists())
            self.assertEqual(store.document(key)[0]["revision"],3)
            self.assertEqual([row["id"] for row in store.corrections(key)["items"]],["outdated"])

    def test_text_only_and_mixed_drawings_in_both_editors(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for store_class, registry, suffix in ((SchematicStore,schematic_tools,"schematic"),
                                                   (BoardStore,board_tools,"board")):
                with self.subTest(editor=suffix):
                    store = store_class(root/suffix,root/"library")
                    project = store.create(title="Drawing test")
                    tools = registry(store)
                    base = {"project_id":project["id"],"expected_revision":project["revision"]}
                    text = "Перенести клемму\nR12 = 10 кОм"
                    notes = [{"at":[1180,790],"text":text}]

                    def call(method,args):
                        request = {"jsonrpc":"2.0","id":1,"method":"tools/call",
                                   "params":{"name":method,"arguments":args}}
                        return dispatch(request,tools,store.library)["result"]

                    for kind in ("sketch","correction"):
                        info = {"strokes":[],"submission_id":kind,"texts":notes}
                        if kind == "correction":
                            info |= {"x":40,"y":30,"strokes":[{"points":[[541,321],[554,345]],"width":3}]}
                            if suffix == "schematic":
                                info["sheet"] = "main"
                        name = f"submit_{suffix}_{kind}"
                        created = call(name,base|info)["structuredContent"]
                        retry = call(name,base|info)["structuredContent"]
                        self.assertEqual(created["id"],retry["id"])
                        changed = call(name,base|info|{"texts":[{"at":[1180,790],"text":"Другой текст"}]})
                        self.assertTrue(changed["isError"])
                        read = call(f"get_{suffix}_correction",{"correction_id":kind})
                        block, = read["structuredContent"]["texts"]
                        self.assertEqual(block["text"],text)
                        self.assertLess(block["at"][0],1180)
                        self.assertLess(block["at"][1],790)
                        self.assertEqual(read["structuredContent"]["stroke_count"],int(kind=="correction"))
                        self.assertTrue(any(item["type"]=="image" for item in read["content"]))

                    _, document = store.document(project["id"])
                    store.apply_correction("sketch",project["revision"],document.design)
                    with store.connect() as db:
                        self.assertNotIn("texts",json.loads(store.correction_row(db,"sketch")["context"]))
                    self.assertFalse((store.exports/f"sketch-r{project['revision']}.correction.png").exists())
