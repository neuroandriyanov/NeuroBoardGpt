import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from LibGpt.pcb_library.geometry import LibraryError
from LibGpt.pcb_library.mcp_server import dispatch
from PcbGpt.pcb_board.mcp import registry
from PcbGpt.pcb_board.store import BoardStore


class SpecctraTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.store = BoardStore(self.root / "boards", self.root / "library")
        self.tools = registry(self.store)
        card = self.store.library.save_component({
            "mpn": "SPECCTRA-FIXTURE", "manufacturer": "Fixture", "description": "Fixture", "category": "passives",
            "footprint": {"name": "Two pads", "pads": [
                {"number": str(n), "kind": "smd", "basis": "land", "x": x, "y": 0, "width": 1, "height": 1}
                for n, x in ((1, -2), (2, 2))]},
        }, "fr4-2l-standard", 1)
        self.signal = "SIG (a)"
        self.other = "Other"
        handoff = {"format": "pcb-schematic-handoff", "schema_version": 1, "units": "mm", "footprint_view": "top_y_up",
                   "source": {"id": "fixture", "title": "Fixture", "revision": 1},
                   "components": [{"ref": ref, "library_id": card["id"], "library_revision": card["revision"], "value": "10k"}
                                  for ref in ("R1", "R2")],
                   "nets": [{"name": name, "class": "signal", "pads": [{"ref": ref, "number": number} for ref in ("R1", "R2")]}
                            for name, number in ((self.signal, "1"), (self.other, "2"))]}
        source = self.root / "board.pcb-net.json"
        source.write_text(json.dumps(handoff), encoding="utf-8")
        self.board = self.store.import_schematic(str(source))
        self.board = self.store.edit_board(self.board["id"], self.board["revision"], {
            "placements": {"R1": {"x": 10, "y": 20}, "R2": {"x": 30, "y": 20, "side": "bottom"}},
            "holes": {"mount": {"at": [44, 44], "drill_mm": 3.2}},
            "keepouts": {"away": {"outline": [[45, 10], [48, 10], [48, 14], [45, 14]], "kinds": ["track"]}},
            "tracks": {
                "signal": {"net": self.signal, "layer": "top", "points": [[8, 20], [8, 19], [9, 18]]},
                "other": {"net": self.other, "layer": "top", "points": [[14, 40], [19, 40], [23, 40]],
                          "widths_mm": [.25, .35]},
            },
            "vias": {"seed": {"at": [9, 18], "net": self.signal, "style": "standard"}},
        }, preview=False)

    def call(self, name, **arguments):
        result = dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": name, "arguments": {"project_id": self.board["id"], "expected_revision": self.board["revision"], **arguments},
        }}, self.tools, self.store)["result"]
        self.assertFalse(result.get("isError"), result)
        return result["structuredContent"]

    def write_session(self, bottom="90000 180000 300000 180000 320000 200000"):
        target = self.root / "board.ses"
        target.write_text(f"""(session board.ses
          (base_design board.dsn)
          (placement (resolution um 10)
            (component image_R1 (place R1 100000 200000 front 0))
            (component image_R2 (place R2 300000 200000 back 0)))
          (routes (resolution um 10) (parser (string_quote '))
            (library_out (padstack via_standard (shape (circle top 7000)) (shape (circle bottom 7000))))
            (network_out (net '{self.signal}'
              (wire (path top 2500 80000 200000 80000 190000 90000 180000))
              (wire (path bottom 2500 {bottom}))
              (via via_standard 90000 180000)))))""", encoding="utf-8")
        return target

    def test_clear_routes_preserves_board_and_reopens_connections(self):
        _, before = self.store.document(self.board["id"])
        preview = self.call("clear_board_routes")
        self.assertEqual(preview["removed"], {"tracks": 2, "vias": 1})
        self.assertFalse(preview["applied"])
        self.assertEqual(self.store.state()["project"]["revision"], self.board["revision"])
        result = self.call("clear_board_routes", preview=False)
        _, after = self.store.document(self.board["id"])
        self.assertTrue(result["applied"])
        self.assertEqual(after.design, {**before.design, "tracks": {}, "vias": {}})
        self.assertGreater(result["unrouted"], 0)
        self.assertFalse(self.call("clear_board_routes", preview=False, expected_revision=result["revision"])["applied"])

    def test_export_dsn_do_keeps_layers_rules_and_variable_widths(self):
        target = self.root / "board.dsn"
        result = self.call("export_board_dsn", path=str(target))
        dsn = target.read_text(encoding="utf-8")
        do = Path(result["do_path"]).read_text(encoding="utf-8")
        self.assertIn('(place "R2" 30 20 back 0)', dsn)
        self.assertIn('(net "SIG (a)" (pins "R1-1" "R2-1"))', dsn)
        self.assertIn('(wire_keepout (polygon "signal"', dsn)
        self.assertIn('(circle signal 3.2 44 44)', dsn)
        self.assertIn('(path "top" 0.25 14 40 19 40)', dsn)
        self.assertIn('(path "top" 0.35 19 40 23 40)', dsn)
        self.assertIn('define (class route_1 "SIG (a)" "Other")', do)
        with self.assertRaises(LibraryError):
            self.store.export_board_dsn(self.board["id"], self.board["revision"], target)
        self.assertEqual(target.read_text(encoding="utf-8"), dsn)

    def test_import_ses_scales_copper_and_keeps_other_routing(self):
        path = str(self.write_session())
        preview = self.call("import_board_ses", path=path)
        self.assertEqual(preview["imported"], {"tracks": 2, "vias": 1, "nets": 1})
        self.assertEqual(preview["errors"], 0)
        self.assertFalse(preview["applied"])
        saved = self.call("import_board_ses", path=path, preview=False, source_token=preview["source_token"])
        self.assertTrue(saved["applied"])
        _, board = self.store.document(self.board["id"])
        self.assertEqual(set(board.design["vias"]), {"seed"})
        tracks = board.design["tracks"]
        self.assertEqual(tracks["other"]["widths_mm"], [.25, .35])
        bottom = next(track for track in tracks.values() if track["layer"] == "bottom")
        self.assertEqual(bottom["width_mm"], .25)
        self.assertEqual(bottom["points"], [(9, 18), (30, 18), (32, 20)])

    def test_export_preserves_scoped_keepouts_and_independent_edge_clearance(self):
        self.board = self.store.edit_board(self.board["id"], self.board["revision"], {
            "keepouts": {"selective": {"outline": [[35, 10], [38, 10], [38, 14], [35, 14]],
                                        "except_nets": [self.signal], "kinds": ["track", "via"]}},
            "fabrication": {"min_copper_to_board_edge_mm": 1.0, "min_hole_copper_gap_mm": .3},
        }, preview=False)
        target = self.root / "scoped.dsn"
        result = self.call("export_board_dsn", path=str(target))
        dsn = target.read_text(encoding="utf-8")
        do = Path(result["do_path"]).read_text(encoding="utf-8")
        self.assertIn('(pcb_gpt_nets "Other")', dsn)
        self.assertIn('(pcb_gpt_copper_edge 1)', dsn)
        self.assertIn('(pcb_gpt_clearance 0.3)', dsn)
        self.assertIn('(pcb_gpt_clearance 0)', dsn)
        self.assertNotIn('(clearance 1)', do)
        self.assertTrue(any("pcb_gpt_" in warning for warning in result["warnings"]))

    def test_import_leaves_board_unchanged_on_drc_or_file_conflict(self):
        path = self.write_session()
        preview = self.call("import_board_ses", path=str(path))
        self.write_session("90000 180000 90000 -10000")
        with self.assertRaisesRegex(LibraryError, "изменился"):
            self.store.import_board_ses(self.board["id"], self.board["revision"], path,
                                        preview=False, source_token=preview["source_token"])
        rejected = self.call("import_board_ses", path=str(path), preview=False)
        self.assertFalse(rejected["applied"])
        self.assertTrue(any(item["code"] == "copper_edge" for item in rejected["issues"]))
        self.assertEqual(self.store.state()["project"]["revision"], self.board["revision"])
