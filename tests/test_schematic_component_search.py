from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from LibGpt.pcb_library.mcp_server import dispatch
from SchemGpt.pcb_schematic.drawing import render
from SchemGpt.pcb_schematic.mcp import registry
from SchemGpt.pcb_schematic.store import SchematicStore


class SchematicComponentSearchTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.store = SchematicStore(root / "schematics", root / "library")
        self.view_store = SchematicStore(self.store.root, self.store.library.root)
        self.tools = registry(self.store)
        self.path = root / "fixture.pcbsch"
        project = self.call("create_schematic", title="Search fixture", path=str(self.path))
        self.key = {"project_id": project["id"]}
        self.second_sheet = self.call("add_schematic_sheet", **self.key, expected_revision=1,
                                      title="Second sheet")["sheet"]
        pads = [
            {"number": str(number), "kind": "smd", "basis": "land", "x": x, "y": 0, "width": 1, "height": 1}
            for number, x in ((1, -1.5), (2, 1.5))
        ]
        component = {"manufacturer": "Fixture", "description": "Fixture",
                     "footprint": {"name": "Two pins", "pads": pads}}
        pins = [{"number": str(n), "name": str(n), "x": x, "y": 0} for n, x in ((1, -5), (2, 5))]
        resistor = self.store.library.save_component(
            {**component, "mpn": "SAMPLE-RESISTOR", "category": "passives", "symbol": {"pins": pins}},
            "fr4-2l-standard", 1,
        )
        ic = self.store.library.save_component(
            {**component, "mpn": "SAMPLE-DUAL", "category": "logic",
             "symbol": {"units": [{"id": key, "pins": [pin]} for key, pin in zip(("A", "B"), pins)]}},
            "fr4-2l-standard", 1,
        )
        self.call("edit_schematic", **self.key, expected_revision=2, sheet="main", preview=False,
                  changes={"components": [
                      {"ref": "R10", "card_id": resistor["id"], "value": "10 kΩ",
                       "units": {"1": {"x": 100, "y": 50}}},
                      {"ref": "DD1", "card_id": ic["id"], "units": {"A": {"x": 50, "y": 60}}},
                  ]})
        self.call("edit_schematic", **self.key, expected_revision=3, sheet=self.second_sheet, preview=False,
                  changes={"components": [
                      {"ref": "R1", "card_id": resistor["id"], "value": "10 kΩ",
                       "units": {"1": {"x": 50, "y": 55}}},
                      {"ref": "DD1", "units": {"B": {"x": 110, "y": 85}}},
                  ]})
        self.call("save_schematic_file", **self.key, expected_revision=4, path=str(self.path))
        self.saved = self.path.read_bytes()

    def call(self, tool, **arguments):
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": tool, "arguments": arguments}}
        result = dispatch(request, self.tools, self.store.library)["result"]
        self.assertFalse(result.get("isError"), result)
        return result["structuredContent"]

    def test_search_selects_exact_reference_or_section_on_another_sheet(self):
        self.call("select_schematic", **self.key, sheet="main", mode="correction")
        found = self.call("find_schematic_component", **self.key, query=" r1 ")
        self.assertEqual((found["match"]["ref"], found["total"]), ("R1", 1))
        self.assertEqual(self.view_store.state()["sheet"], self.second_sheet)
        self.assertEqual(self.view_store.state()["mode"], "sheet")
        found = self.call("find_schematic_component", **self.key, query="dd1.b")
        self.assertEqual(found["match"]["designation"], "DD1.B")
        self.assertEqual(found["match"]["at"], [110.0, 85.0])
        self.assertEqual(self.view_store.state()["component_search"]["match"], found["match"])
        summary, doc = self.store.document(self.key["project_id"])
        self.assertIn(("DD1", "B"), render(summary, doc, self.second_sheet).component_bounds)
        self.assertEqual(self.path.read_bytes(), self.saved)
        self.assertEqual(summary["revision"], 4)

    def test_search_cycles_results_and_clears_without_changing_the_viewed_sheet(self):
        first = self.call("find_schematic_component", **self.key, query="10 kΩ", sheet="main")
        second = self.call("find_schematic_component", **self.key, query="10 kΩ", next_match=True)
        self.assertEqual((first["match"]["ref"], second["match"]["ref"]), ("R10", "R1"))
        cleared = self.call("find_schematic_component", **self.key, query="")
        self.assertIsNone(cleared["match"])
        self.assertEqual(self.view_store.state()["sheet"], self.second_sheet)
        self.assertEqual(self.call("get_schematic_component_search", **self.key), cleared)
        self.assertEqual(self.path.read_bytes(), self.saved)

    def test_search_results_do_not_survive_a_geometry_revision(self):
        before = self.call("find_schematic_component", **self.key, query="SAMPLE-DUAL")
        self.assertEqual(before["total"], 2)
        self.call("edit_schematic", **self.key, expected_revision=4, sheet=self.second_sheet, preview=False,
                  changes={"components": [{"ref": "DD1", "units": {"B": {"x": 150}}}]})
        after = self.call("get_schematic_component_search", **self.key)
        self.assertEqual((after["revision"], after["match"]), (5, None))


if __name__ == "__main__":
    unittest.main()
