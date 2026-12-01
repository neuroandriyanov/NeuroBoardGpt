from os import getpid
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from LibGpt.pcb_library.store import Library
from PcbGpt.pcb_board.store import BoardStore
from SchemGpt.pcb_schematic.store import SchematicStore


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.library = Library(self.root / "library")
        self.card = self.library.save_component({
            "mpn": "WORKSPACE-TEST", "manufacturer": "Fixture", "description": "Fixture", "category": "passives",
            "footprint": {"name": "Two pins", "pads": [
                {"number": str(n), "kind": "smd", "basis": "land", "x": x, "y": 0, "width": 1, "height": 1}
                for n, x in ((1, -1.5), (2, 1.5))]},
        }, "fr4-2l-standard", 1)

    def test_library_view_merges_updates_from_separate_connections(self):
        window = Library(self.library.root)
        self.library.set_view(component_id=self.card["id"], mode="symbol", zoom=1.5)
        window.set_view(layers=["silk", "holes"])
        self.assertEqual(self.library.get_view(), window.get_view())
        self.assertEqual(window.get_view()["component_id"], self.card["id"])
        self.assertEqual(self.library.get_view()["layers"], ["silk", "holes"])
        with self.assertRaises(ValueError):
            self.library.set_view(unit_id="missing", mode="pspice")
        self.assertEqual(window.get_view()["mode"], "symbol")

    def test_schematic_view_belongs_to_one_sheet_and_keeps_the_revision(self):
        store = SchematicStore(self.root / "schemes", self.library.root)
        project = store.create("Workspace fixture")
        store.add_sheet(project["id"], project["revision"], title="Second sheet")
        second = store.state()["sheet"]
        current_revision = store.state()["project"]["revision"]
        store.set_schematic_view(project["id"], "main", card_id=self.card["id"], zoom=2, pan=[10, 12])
        self.assertEqual(store.get_schematic_view(project["id"], second)["zoom"], 1)
        window = SchematicStore(store.root, self.library.root)
        window.select(project["id"], "main")
        view = window.state()["workspace_view"]
        self.assertEqual((view["zoom"], view["card_id"]), (2, self.card["id"]))
        self.assertEqual(window.state()["project"]["revision"], current_revision)

    def test_board_view_rejects_an_invalid_batch_without_hiding_layers(self):
        store = BoardStore(self.root / "boards", self.library.root)
        board = store.create("Workspace fixture")
        store.set_board_view(board["id"], ["top"], zoom=1.75, probe_mode="measure")
        with self.assertRaises(ValueError):
            store.set_board_view(board["id"], ["bottom"], component_ref="R1")
        window = BoardStore(store.root, self.library.root)
        view = window.get_board_view(board["id"])
        self.assertEqual((view["visible"], view["probe_mode"], view["zoom"]), (["top"], "measure", 1.75))
        self.assertEqual(window.state()["project"]["revision"], board["revision"])

    def test_board_3d_view_shares_camera_and_keeps_board_revisions(self):
        store = BoardStore(self.root / "boards", self.library.root)
        other = store.create("Other board")
        board = store.create("3D preview", activate=False)
        project_id = board["id"]
        self.assertEqual(store.get_board_3d_view(project_id)["thickness_mm"], 1.5)
        store.set_board_3d_view(project_id, visible=True, elevation=-45, thickness_mm=2)
        window = BoardStore(store.root, self.library.root)
        window.set_board_3d_view(project_id, zoom=2, pan=[.3,-.1])
        view = store.state()["view_3d"]
        self.assertEqual((view["state"],view["elevation"],view["thickness_mm"],view["zoom"]), ("loading",-45,2,2))
        with self.assertRaises(ValueError):
            store.set_board_3d_view(project_id, visible=False, thickness_mm=0)
        self.assertTrue(store.get_board_3d_view(project_id)["visible"])
        window.report_board_3d(project_id,board["revision"],state="ready",modeled_components=0)
        self.assertEqual(store.get_board_3d_view(project_id)["state"], "ready")
        store.select(other["id"])
        self.assertEqual(store.get_board_3d_view(other["id"])["thickness_mm"], 1.5)
        self.assertEqual(store.get_board_3d_view(project_id)["state"], "closed")
        self.assertEqual(store.get_board_3d_view(project_id)["revision"], board["revision"])

    def test_statistics_window_selects_the_board_and_shares_its_state(self):
        store = BoardStore(self.root / "boards",self.library.root)
        first = store.create("First board")
        other = store.create("Statistics fixture",activate=False)
        project_id = other["id"]
        result = store.set_board_statistics_window(project_id,True)
        editor = BoardStore(store.root, self.library.root)
        self.assertEqual(editor.state()["project"]["id"],project_id)
        self.assertEqual(editor.state()["statistics_window"],{"visible":True,"request":result["request"],
                                                             "sort_by":"diameter_mm","descending":False})
        self.assertFalse(editor.get_board_statistics(project_id,editor_pid=getpid()+1)["window"]["visible"])
        self.assertFalse(editor.get_board_statistics(first["id"])["window"]["visible"])
        self.assertEqual(editor.get_board_statistics(project_id)["revision"],other["revision"])
        editor.set_board_statistics_window(project_id,sort_by="total",descending=True)
        self.assertEqual(store.state()["statistics_window"],{"visible":True,"request":result["request"],
                                                            "sort_by":"total","descending":True})
        self.assertEqual(editor.get_board_statistics(first["id"])["window"]["sort_by"],"diameter_mm")
        editor.set_board_statistics_window(project_id,False)
        state = store.get_board_statistics(project_id)["window"]
        self.assertFalse(state["visible"])
        self.assertEqual((state["sort_by"],state["descending"]),("total",True))
