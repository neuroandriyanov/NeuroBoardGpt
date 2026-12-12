from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from LibGpt.pcb_library.mcp_server import dispatch
from SchemGpt.pcb_schematic.drawing import render
from SchemGpt.pcb_schematic.mcp import registry
from SchemGpt.pcb_schematic.model import blank
from SchemGpt.pcb_schematic.net_highlight import net_at
from SchemGpt.pcb_schematic.store import SchematicStore


class NetHighlightTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.store = SchematicStore(root / "schemes", root / "library")
        draft = self.store.create("Crossing wires")
        self.project_id = draft["id"]
        self.design = blank()
        self.design["sheets"].append({**self.design["sheets"][0], "id": "second"})
        self.design["nets"] = [
            self.wire("Horizontal", [[40, 50], [60, 50]], "main"),
            self.wire("Vertical", [[50, 40], [50, 60]], "main"),
            self.wire("Other sheet", [[40, 50], [60, 50]], "second"),
        ]
        self.revision = self.store.save(self.project_id, draft["revision"], self.design)["revision"]

    @staticmethod
    def wire(name, points, sheet):
        return {"name": name, "wires": [{"sheet": sheet, "points": points}],
                "ports": [{"sheet": sheet, "at": point, "direction": direction}
                          for point, direction in zip(points, ("left", "right"))]}

    def call(self, tool, **arguments):
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": tool, "arguments": {"project_id": self.project_id, **arguments}}}
        return dispatch(request, registry(self.store), self.store.library)["result"]

    def test_crossing_follows_the_visible_wire_and_has_no_join(self):
        summary, doc = self.store.document(self.project_id)
        scene = render(summary, doc, "main")
        self.assertEqual(net_at(scene, 50, 50, .4), "Vertical")
        self.assertEqual(net_at(scene, 50, 49.08, .4), "Horizontal")
        self.assertEqual(net_at(scene, 38, 48.65, .4), "Horizontal")
        self.assertIsNone(net_at(scene, 55, 55, .4))

    def test_mcp_shares_hover_only_for_its_sheet_and_revision(self):
        window = SchematicStore(self.store.root, self.store.library.root)
        window.set_schematic_view(self.project_id, "main", net_highlight={"name": "horizontal", "at": [45, 50]})
        main = self.call("get_schematic_view", sheet="main")["structuredContent"]
        self.assertEqual(main["net_highlight"], {"name": "Horizontal", "at": [45, 50]})
        self.assertIsNone(self.call("get_schematic_view", sheet="second")["structuredContent"]["net_highlight"])
        rejected = self.call("set_schematic_view", sheet="main", net_highlight={"name": "Other sheet"})
        self.assertTrue(rejected["isError"])
        self.assertEqual(window.state()["project"]["revision"], self.revision)
        result = self.call("set_schematic_view", sheet="main", net_highlight={"name": "Vertical"})
        self.assertEqual(result["structuredContent"]["net_highlight"], {"name": "Vertical", "at": None})
        self.assertEqual(window.state()["workspace_view"]["net_highlight"]["name"], "Vertical")
        self.store.save(self.project_id, self.revision, self.design)
        self.assertIsNone(window.state()["workspace_view"]["net_highlight"])
