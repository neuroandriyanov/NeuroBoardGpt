import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PcbGpt.pcb_board.mcp import registry
from PcbGpt.pcb_board.geometry_runtime import geometry
from PcbGpt.pcb_board.silkscreen import glyph
from PcbGpt.pcb_board.store import BoardStore
from LibGpt.pcb_library.mcp_server import dispatch


class BoardSyncTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        self.store = BoardStore(root/"boards", root/"library")
        self.tools = registry(self.store)
        card = self.store.library.save_component({
            "mpn":"SYNC-TEST", "manufacturer":"Fixture", "description":"Fixture", "category":"passives",
            "footprint":{"name":"Two pins", "pads":[
                {"number":str(n), "kind":"smd", "basis":"land", "x":x, "y":0, "width":1, "height":1}
                for n,x in ((1,-1.5),(2,1.5))], "silkscreen_text":[{"text":"P","x":0,"y":-2.8}]},
        }, "fr4-2l-standard", 1)
        self.parts = {ref:{"ref":ref,"library_id":card["id"],"library_revision":card["revision"],"value":"10k"}
                      for ref in ("R1","R2","R3","R4","R5")}
        self.content = {"format":"pcb-schematic-handoff","schema_version":1,"units":"mm","footprint_view":"top_y_up",
                        "source":{"id":"sync-fixture","title":"Sync fixture","revision":1},
                        "components":[self.parts[r] for r in ("R1","R2","R3","R4")],
                        "nets":[self.net("A", ("R1","2"), ("R2","1")), self.net("B", ("R3","2"), ("R4","1"))]}
        self.path = root/"test.pcb-net.json"
        self.write_source()
        result = self.call("import_board_schematic", path=str(self.path))
        self.key = {"project_id":result["id"]}
        self.call("edit_board", **self.key, expected_revision=1, preview=False, changes={
            "placements":{ref:{"x":x,"y":20} for ref,x in zip(self.parts,(10,20,40,55))},
            "tracks":{"p":{"net":"A","layer":"top","points":[[11.5,20],[18.5,20]]},
                      "s":{"net":"B","layer":"top","points":[[41.5,20],[53.5,20]]}},
            "vias":{"p1":{"net":"A","at":[15,20]},"s1":{"net":"B","at":[47,20]}},
        })

    @staticmethod
    def net(name, *pads):
        return {"name":name,"class":"signal","pads":[{"ref":ref,"number":pin} for ref,pin in pads]}

    def write_source(self):
        self.path.write_text(json.dumps(self.content),encoding="utf-8")

    def call(self, tool, *, failure=None, **arguments):
        request = {"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":tool,"arguments":arguments}}
        result = dispatch(request,self.tools,self.store.library)["result"]
        if failure:
            self.assertTrue(result.get("isError"))
            self.assertIn(failure,result["content"][0]["text"])
            return
        self.assertFalse(result.get("isError"),result)
        return result["structuredContent"]

    def test_board_marking_preview_edit_and_save_share_the_same_data(self):
        changes = {"silk_markings":{
            "channel":{"kind":"text","text":"IN0","at":[25,30]},
            "jumper":{"kind":"line","points":[[31,29],[32,29],[32,26],[31,26]],"width_mm":.23},
        }}
        edit = self.key | {"expected_revision":2,"changes":changes}
        preview = self.call("edit_board",**edit,preview=True)
        self.assertEqual(preview["errors"],0)
        self.assertEqual(self.call("get_board_silkscreen",**self.key)["markings"],{})
        saved = self.call("edit_board",**edit,preview=False)
        self.assertEqual(saved["revision"],3)
        silk = self.call("get_board_silkscreen",**self.key,with_strokes=True)
        self.assertEqual(set(silk["markings"]),{"channel","jumper"})
        self.assertTrue(all(row["placed"] for row in silk["markings"].values()))
        self.assertTrue(any(stroke["id"]==("silk","jumper","board") for stroke in silk["layers"]["silk_top"]))
        target = self.path.with_name("markings.pcbboard")
        self.call("save_board_file",**self.key,expected_revision=3,path=str(target))
        self.assertEqual(json.loads(target.read_text(encoding="utf-8"))["design"]["silk_markings"]["channel"]["text"],"IN0")

    def test_hide_one_library_label_and_restore_its_placement(self):
        self.call("edit_board",**self.key,expected_revision=2,preview=False,
                  changes={"silk_labels":{"R1:1":{"at":[10,26],"angle_deg":90}}})
        before = self.call("get_board_silkscreen",**self.key)
        hide = {"silk_labels":{"R1:1":{"visible":False}}}
        self.assertEqual(self.call("edit_board",**self.key,expected_revision=3,changes=hide)["errors"],0)
        self.assertEqual(self.call("get_board_silkscreen",**self.key)["labels"],before["labels"])
        self.call("edit_board",**self.key,expected_revision=3,changes=hide,preview=False)
        silk = self.call("get_board_silkscreen",**self.key,with_strokes=True)
        self.assertEqual(silk["labels"]["R1:1"],
                         {"ref":"R1","side":"top","text":"P","placed":False,"visible":False})
        self.assertEqual(silk["labels"]["R2:1"],before["labels"]["R2:1"])
        self.assertEqual(silk["references"],before["references"])
        self.assertFalse(silk["issues"] or silk["omitted_text"])
        self.assertFalse(any(stroke["id"]==("text","R1","footprint") for stroke in silk["layers"]["silk_top"]))
        self.call("edit_board",**self.key,expected_revision=4,preview=False,
                  changes={"silk_labels":{"R1:1":{"visible":True}}})
        self.assertEqual(self.call("get_board_silkscreen",**self.key)["labels"],before["labels"])

    def test_contact_check_classifies_entries_by_geometry(self):
        for revision, x, status in ((2,12.16,"near_gap"),(3,12.125,"tangent"),(4,12.105,"shallow"),
                                    (5,11.8,"off_center"),(6,11.5,None)):
            self.call("edit_board",**self.key,expected_revision=revision,preview=False,
                      changes={"tracks":{"p":{"points":[[x,20],[18.5,20]]}}})
            report = self.call("check_board_contacts",**self.key,kind="pad",layer="top")
            rows = [r for r in report["items"] if r["objects"] == ["p","R1.2"]]
            self.assertEqual([r["status"] for r in rows], [status] if status else [])
        self.call("edit_board",**self.key,expected_revision=7,preview=False,changes={
            "tracks":{"p":{"points":[[11.5,20],[11.5,18],[12.16,18],[12.16,20.7],[18.5,20.7],[18.5,20]]}},
        })
        report = self.call("check_board_contacts",**self.key,kind="pad")
        self.assertTrue(any(r["objects"] == ["p","R1.2"] and r["status"]=="near_gap" for r in report["items"]))

    def test_copper_neck_can_fail_despite_positive_overlap(self):
        self.call("edit_board",**self.key,expected_revision=2,preview=False,changes={
            "trace_styles":{"signal":{"min_width_mm":.2}},
            "tracks":{"p":{"points":[[11.5,20],[12.97,20]],"width_mm":.2},
                      "tail":{"net":"A","layer":"top","points":[[13.03,20],[18.5,20]],"width_mm":.2}},
        })
        report = self.call("check_board_contacts",**self.key,kind="track")
        self.assertEqual(report["total"],1)
        self.assertEqual(report["items"][0]["status"],"shallow")
        self.assertGreater(report["items"][0]["overlap_mm"],report["thresholds"]["shallow_overlap_mm"])
        self.assertEqual(report["items"][0]["required_mm"],.2)

    def test_contact_alignment_remains_strict_until_the_board_opts_out(self):
        self.call("edit_board", **self.key, expected_revision=2, preview=False,
                  changes={"tracks":{"p":{"points":[[11.8,20],[18.5,20]]}}})
        before = self.call("get_board", **self.key)
        self.assertNotIn("strict_contact_alignment", before["design"]["fabrication"])

        def contact():
            report = self.call("check_board_contacts", **self.key, kind="pad", layer="top")
            return next(row for row in report["items"] if row["objects"] == ["p","R1.2"])

        strict = contact()
        self.assertEqual((strict["status"], strict["level"]), ("off_center", "error"))
        self.call("edit_board", **self.key, expected_revision=3, preview=False,
                  changes={"fabrication":{"strict_contact_alignment":False}})
        after = contact()
        self.assertEqual((after["status"], after["level"]), ("off_center", "warning"))

    def test_narrow_via_gap_blocks_release_and_can_be_repaired_through_preview(self):
        _, board = self.store.document(self.key["project_id"])
        radius = board.via_style(board.design["vias"]["p1"])["diameter_mm"]/2
        offset = radius + board.track_style(board.design["tracks"]["p"])["width_mm"]/2 + .0743
        self.call("edit_board",**self.key,expected_revision=2,preview=False,changes={
            "vias":{"near":{"net":"A","at":[13.25,20+offset]}},
            "tracks":{"tie":{"net":"A","layer":"bottom","points":[[13.25,20+offset],[13.25+offset,20],[15,20]]}},
        })
        result = self.call("check_board_contacts",**self.key,layer="top",kind="via")
        issue = next(row for row in result["items"] if row["objects"]==["p","near"])
        self.assertEqual((issue["status"],issue["gap_mm"]),("near_gap",.0743))
        context = {key:issue[key] for key in ("id","layer","at")} | {"revision":3}
        self.call("set_board_view",**self.key,contact_context=context)
        self.assertEqual(self.call("get_board_view",**self.key)["contact_context"]["id"],issue["id"])
        target = self.path.with_name("production.zip")
        self.call("export_board_gerber",**self.key,expected_revision=3,path=str(target),
                  failure="устраните ошибки DRC")
        self.assertFalse(target.exists())
        proposal = self.call("preview_board_contact_repair",**self.key,expected_revision=3,contact_id=issue["id"])
        self.assertTrue(proposal["safe_to_apply"])
        self.assertEqual(self.call("check_board_contacts",**self.key,layer="top",kind="via")["total"],1)
        self.call("edit_board",**self.key,expected_revision=3,changes=proposal["changes"],preview=False)
        after = self.call("check_board_contacts",**self.key,kind="via",layer="top")
        self.assertEqual(after["total"],0)
        self.assertEqual(after["layers"]["top"]["via"]["centered"],3)

    def test_component_search_shares_selection_and_prefers_an_exact_reference(self):
        self.content["components"].insert(0,{**self.parts["R2"],"ref":"R20","value":"4.7k"})
        self.write_source()
        board = self.call("import_board_schematic",path=str(self.path))
        key = {"project_id":board["id"]}
        exact = self.call("set_board_view",**key,component_query=" r2 ")
        self.assertEqual((exact["component_query"],exact["component_ref"]),(" r2 ","R2"))
        self.assertEqual(exact["component_highlight"],{"ref":"R2","color":"#ff3131"})
        request = exact["component_search_request"]
        repeat = self.call("set_board_view",**key,component_query=" r2 ")
        self.assertGreater(repeat["component_search_request"],request)
        by_value = self.call("set_board_view",**key,component_query="4.7K")
        self.assertEqual(by_value["component_ref"],"R20")
        workspace = self.store.state()["workspace_view"]
        self.assertEqual((workspace["component_query"],workspace["component_ref"]),("4.7K","R20"))
        cleared = self.call("set_board_view",**key,component_query="")
        self.assertEqual((cleared["component_query"],cleared["component_ref"],cleared["component_highlight"]),("",None,None))
        self.assertIsNone(self.call("get_board_view",**key)["component_highlight"])
        missed = self.call("set_board_view",**key,component_query="U9000")
        self.assertIsNone(missed["component_ref"])
        selected = self.call("set_board_view",**key,component_ref="r3")
        self.assertEqual((selected["component_query"],selected["component_ref"]),("","R3"))
        self.assertEqual(self.call("get_board",**key)["revision"],board["revision"])

    def test_rebuild_moves_only_affected_parts_and_keeps_existing_routes_on_an_extended_net(self):
        update = self.key | {"expected_revision":2}
        self.assertTrue(self.call("rebuild_board_from_schematic",**update)["unchanged"])
        before = self.call("get_board",**self.key)
        self.content["source"]["revision"] = 2
        self.content["components"].append(self.parts["R5"])
        self.content["nets"] = [self.net("A",("R2","1")), self.net("B",("R3","2"),("R4","1"),("R5","1")),
                                self.net("NEW",("R1","2"))]
        self.write_source()
        check = self.call("check_board",**self.key)
        self.assertEqual(check["source_check"]["status"],"different")
        self.assertIn("schematic_mismatch",{row["code"] for row in check["items"]})
        preview = self.call("rebuild_board_from_schematic",**update)
        diff = preview["changes"]
        self.assertEqual(diff["staged_components"],["R1","R5"])
        self.assertEqual(diff["changed_components"],{"R1":["pin_nets"]})
        self.assertEqual(diff["removed_copper"],{"tracks":["p"],"vias":["p1"],"zones":[]})
        self.assertEqual(self.call("get_board",**self.key)["design"]["placements"],before["design"]["placements"])
        self.content["source"]["revision"] = 3
        self.write_source()
        self.call("rebuild_board_from_schematic",**update,preview=False,source_token=preview["source_token"],
                  failure="изменилась после предпросмотра")
        self.assertEqual(self.call("get_board",**self.key)["revision"],2)
        preview = self.call("rebuild_board_from_schematic",**update)
        applied = self.call("rebuild_board_from_schematic",**update,preview=False,source_token=preview["source_token"])
        state = self.call("get_board",**self.key)
        self.assertEqual(applied["revision"],3)
        self.assertEqual(set(state["staging"]),{"R1","R5"})
        self.assertEqual(state["design"]["placements"],
                         {ref:before["design"]["placements"][ref] for ref in ("R2","R3","R4")})
        self.assertEqual(state["design"]["tracks"],{"s":before["design"]["tracks"]["s"]})
        self.assertEqual(state["design"]["vias"],{"s1":before["design"]["vias"]["s1"]})
        self.assertEqual(state["connectivity"]["B"]["unplaced_pads"],[("R5","1")])
        self.assertEqual(state["unrouted"],1)
        self.assertEqual(state["source_check"]["status"],"match")
        self.assertTrue(self.call("rebuild_board_from_schematic",**self.key,expected_revision=3)["unchanged"])

    def test_rebuild_keeps_placement_and_routing_when_round_drills_change(self):
        profile = "fr4-2l-standard"
        design = {"mpn":"SYNC-THT", "manufacturer":"Fixture", "description":"Fixture", "category":"passives",
                  "footprint":{"name":"Two through holes", "pads":[
                      {"number":str(n),"kind":"tht","basis":"finished_hole","x":x,"y":0,
                       "diameter_mm":.9,"pad_diameter_mm":1.8} for n,x in ((1,-1.5),(2,1.5))],
                      "silkscreen_text":[{"text":"P","x":0,"y":-2.8}]}}
        card = self.store.library.save_component(design,profile,1)
        through = {**self.parts["R1"],"library_id":card["id"],"library_revision":card["revision"]}
        self.content["components"] = [through,self.parts["R2"]]
        self.content["nets"] = [self.net("A",("R1","2"),("R2","1"))]
        self.write_source()
        initial = self.call("import_board_schematic",path=str(self.path))
        key = {"project_id":initial["id"]}
        self.call("edit_board",**key,expected_revision=1,preview=False,changes={
            "placements":{"R1":{"x":10,"y":20},"R2":{"x":20,"y":20}},
            "tracks":{"line":{"net":"A","layer":"top","points":[[11.5,20],[18.5,20]]}},
            "vias":{"v1":{"net":"A","at":[15,20]}},
            "silk_references":{"R1":{"at":[10,27]}},
            "silk_labels":{"R1:1":{"at":[10,28]}},
        })
        before = self.call("get_board",**key)
        for pad in design["footprint"]["pads"]:
            pad["diameter_mm"] = 1.2
        updated = self.store.library.save_component(design,profile,1,card["id"],card["revision"])
        through["library_revision"] = updated["revision"]
        self.content["source"]["revision"] = 2
        self.write_source()
        preview = self.call("rebuild_board_from_schematic",**key,expected_revision=2)
        self.assertEqual(preview["changes"]["changed_components"],{"R1":["footprint"]})
        self.assertEqual(preview["changes"]["staged_components"],[])
        self.assertEqual(preview["changes"]["removed_copper"],{"tracks":[],"vias":[],"zones":[]})
        self.call("rebuild_board_from_schematic",**key,expected_revision=2,preview=False,
                  source_token=preview["source_token"])
        after = self.call("get_board",**key)
        for field in ("placements","tracks","vias","silk_references","silk_labels"):
            self.assertEqual(after["design"][field],before["design"][field])
        self.assertEqual({pad["drill"] for pad in after["pads"] if pad["ref"] == "R1"},{1.2})
        self.assertEqual((after["unrouted"],after["source_check"]["status"]),(0,"match"))

    def test_physical_break_and_reference_transform(self):
        self.call("edit_board",**self.key,expected_revision=2,preview=False,changes={
            "tracks":{"s":None,"left":{"net":"B","layer":"top","points":[[41.5,20],[45,20]]},
                      "right":{"net":"B","layer":"top","points":[[49,20],[53.5,20]]}},
            "silk_references":{"R1":{"at":[10,27],"angle_deg":90,"scale":1.25,"mirror_x":True}},
            "silk_labels":{"R1:1":{"at":[17,28],"angle_deg":180,"scale":1.5}},
        })
        report = self.call("check_board",**self.key,with_connectivity=True)
        self.assertEqual(report["source_check"]["status"],"match")
        self.assertEqual(report["connectivity"]["B"]["groups"],[[("R3","2")],[("R4","1")]])
        self.assertEqual(report["unrouted"],1)
        self.assertTrue({"unrouted","isolated_copper"} <= {row["code"] for row in report["items"]})
        silk = self.call("get_board_silkscreen",**self.key)
        ref = silk["references"]["R1"]
        self.assertEqual((ref["angle_deg"],ref["mirror_x"],ref["height_mm"],ref["width_mm"]),(90,True,2,.25))
        self.assertTrue(silk["labels"]["R1:1"]["placed"])
        self.assertEqual(silk["labels"]["R1:1"]["angle_deg"],180)
        self.call("edit_board",**self.key,expected_revision=3,changes={"silk_references":{"R1":{"scale":.5}}},
                  failure="за пределы техпрофиля")
        self.call("edit_board",**self.key,expected_revision=3,preview=False,
                  changes={"silk_references":{"R1":{"at":None}}},snap=True)
        self.assertFalse(self.call("get_board_silkscreen",**self.key)["references"]["R1"]["fixed"])
        strokes = glyph("R1","top",0,2,.25)[0]
        reflected = glyph("R1","top",0,2,.25,mirror_x=True)[0]
        for original, mirror in zip(strokes,reflected):
            for (x,y),(mx,my) in zip(original,mirror):
                self.assertAlmostEqual(x,-mx)
                self.assertAlmostEqual(y,my)

    def test_keepout_blocks_multilayer_copper_and_clips_pours(self):
        outline = [[25,0],[35,0],[35,80],[25,80]]
        self.call("edit_board",**self.key,expected_revision=2,preview=False,changes={
            "keepouts":{"barrier":{"outline":outline}},
            "zones":{"plane":{"net":"A","layer":"top","outline":[[7,6],[48,6],[48,32],[7,32]],
                              "keep_islands":True}},
        })
        geo = geometry()
        barrier = geo.Polygon(outline)
        rings = self.call("get_board_zones",**self.key,with_rings=True)["copper"]["plane"]["rings"]
        self.assertTrue(rings)
        self.assertTrue(all(not geo.Polygon(r["outer"],r["holes"]).intersects(barrier) for r in rings))
        self.assertEqual(self.call("get_board_keepouts",**self.key)["layers"],["top","bottom"])

        copper = {
            "placements":{"R1":{"x":24}},
            "vias":{"cross_via":{"net":"B","at":[30,41]}},
            "tracks":{"cross_track":{"net":"A","layer":"bottom","points":[[23,35],[38,35]]}},
        }
        preview = self.call("edit_board",**self.key,expected_revision=3,changes=copper)
        violations = {(row["objects"][0], row["layer"]) for row in preview["issues"]
                      if row["code"]=="copper_keepout"}
        self.assertTrue({("R1.2","top"),("cross_via","top"),("cross_via","bottom"),
                         ("cross_track","bottom")} <= violations)
        self.call("edit_board",**self.key,expected_revision=3,changes=copper,preview=False,failure="запретной зоне")
        self.assertEqual(self.call("get_board",**self.key)["revision"],3)
        payload = self.call("export_board_routing",**self.key,expected_revision=3)
        route_job = json.loads(Path(payload["path"]).read_bytes())
        self.assertIn("barrier",route_job["keepouts"])

    def test_zone_preview_matches_saved_mcp_geometry_and_reports_full_spokes(self):
        board = self.call("edit_board",**self.key,expected_revision=2,preview=False,changes={
            "cutouts":{"slot":{"type":"circle","center":[25,30],"radius_mm":1}},
            "tracks":{"branch":{"net":"B","layer":"top","points":[[8,12],[24,12]]}},
        })
        zones = {
            "ground":{"net":"A","layer":"top","outline_mode":"board","region_point":[14,24],
                      "priority":5,"edge_clearance_mm":.7,"cutout_clearance_mm":.85,
                      "track_clearance_mm":.65,"keepout_clearances_mm":{"barrier":.55},
                      "thermal":{"mode":"solid"},"min_width_mm":.45,"corner_radius_mm":.3,"min_area_mm2":2},
            "local":{"net":"B","layer":"top","outline_mode":"board","region_point":[45,21],
                     "thermal":{"mode":"solid"}},
            "inner":{"net":"A","layer":"bottom","outline_mode":"board","thermal":{"mode":"solid"},
                     "via_connections":{"p1":{"mode":"thermal","gap_mm":.3,"spokes":2,"min_spokes":2,
                                              "spoke_width_mm":.30,"angle":0}}},
        }
        changes = {"zones":zones,"keepouts":{"barrier":{"outline":[[30,0],[33,0],[33,80],[30,80]],
                                                       "layers":["top"],"kinds":["zone"]}}}
        update = {**self.key,"expected_revision":board["revision"],"changes":changes}
        proof = self.call("preview_board_zones",**update)
        self.assertTrue(proof["preview"])
        self.assertEqual(self.call("get_board_zones",**self.key)["zones"],{})
        ground = proof["copper"]["ground"]
        self.assertGreater(ground["trimmed_mm2"],0)
        for name, size in (("edge",.7),("cutout",.85),("track",.65),("keepout",.55)):
            self.assertEqual(ground["clearances"][name]["required_mm"],size)
            self.assertGreaterEqual(ground["clearances"][name]["actual_mm"],size)
        self.assertTrue(all(x<30 for ring in ground["rings"] for x,y in ring["outer"]))
        self.assertTrue(all(x>33 for ring in proof["copper"]["local"]["rings"] for x,y in ring["outer"]))
        back = proof["copper"]["inner"]
        self.assertGreater(back["area_mm2"],ground["area_mm2"])
        p1 = next(contact for contact in back["contacts"] if contact["id"]==["via","p1"])
        self.assertEqual((p1["spokes_actual"],p1["spoke_width_mm"],p1["gap_mm"]),(2,.30,.3))
        saved = self.call("edit_board",**update,preview=False)
        current = self.call("get_board_zones",**self.key,with_details=True,with_rings=True)
        self.assertEqual(current["copper"],proof["copper"])
        self.assertEqual(current["revision"],saved["revision"])
        self.assertEqual(set(self.call("get_board_net",**self.key,name="A")["zones"]),{"ground","inner"})
        changed = self.call("preview_board_zones",**self.key,expected_revision=saved["revision"],
                            changes={"zones":{"inner":{"via_connections":{"p1":{"spoke_width_mm":.4}}}}})
        override = changed["zones"]["inner"]["via_connections"]["p1"]
        self.assertEqual((override["spokes"],override["gap_mm"],override["spoke_width_mm"]),(2,.3,.4))

    def test_net_filters_and_complete_routing_import(self):
        barrier = [[25,0],[35,0],[35,80],[25,80]]
        far = [[65,0],[75,0],[75,80],[65,80]]
        plan = self.call("edit_board",**self.key,expected_revision=2,changes={
            "keepouts":{"logic_only":{"outline":barrier,"nets":["b"],"kinds":["track"]},
                        "mains_only":{"outline":far,"except_nets":["A"],"kinds":["track"]}},
            "tracks":{
                "permitted_left":{"net":"A","layer":"top","points":[[23,40],[38,40]]},
                "forbidden_left":{"net":"B","layer":"bottom","points":[[23,42],[38,42]]},
                "permitted_right":{"net":"A","layer":"top","points":[[62,40],[77,40]]},
                "forbidden_right":{"net":"B","layer":"bottom","points":[[62,42],[77,42]]},
            },
        })
        self.assertEqual({row["objects"][0] for row in plan["issues"] if row["code"]=="copper_keepout"},
                         {"forbidden_left","forbidden_right"})

        export = self.call("export_board_routing",**self.key,expected_revision=2)
        result = export["result"]
        result["tracks"]["s"] = None
        path = self.path.with_name("test.route-result.json")
        path.write_text(json.dumps(result),encoding="utf-8")
        refused = self.call("import_board_routing",**self.key,expected_revision=2,
                            path=str(path),preview=False,require_complete=True)
        self.assertFalse(refused["applied"])
        self.assertFalse(refused["complete"])
        self.assertEqual(refused["unrouted"],1)
        self.assertEqual(self.call("get_board",**self.key)["revision"],2)

    def test_routing_exception_does_not_admit_pour_into_the_passage(self):
        outline = [[13,8],[17,8],[17,32],[13,32]]
        board = self.call("edit_board",**self.key,expected_revision=2,preview=False,changes={
            "tracks":{"return":{"net":"A","layer":"bottom","points":[[15,20],[15,35]]}},
        })
        changes = {
            "keepouts":{
                "route_passage":{"outline":outline,"kinds":["pad","track","via"],"except_nets":["A"]},
                "pour_barrier":{"outline":outline,"kinds":["zone"],"visible":False},
            },
            "zones":{
                layer:{"net":"A","layer":layer,"outline_mode":"board","thermal":{"mode":"solid"},
                       "keepout_clearance_mm":1} for layer in ("top","bottom")
            },
        }
        request = self.key | {"expected_revision":board["revision"],"changes":changes}
        preview = self.call("preview_board_zones",**request,with_details=False)
        self.assertEqual((preview["errors"],preview["unrouted"]),(0,0))
        saved = self.call("edit_board",**request,preview=False)
        current = self.call("get_board_zones",**self.key,with_rings=True)
        self.assertEqual(current["revision"],saved["revision"])
        self.assertEqual(current["copper"],preview["copper"])
        geo = geometry()
        barrier = geo.Polygon(outline)
        for pour in current["copper"].values():
            self.assertTrue(pour["rings"])
            for ring in pour["rings"]:
                self.assertGreaterEqual(geo.Polygon(ring["outer"],ring["holes"]).distance(barrier),1)

    def test_rebuild_with_plated_mounts_keeps_routing_and_applies_correction(self):
        card_design = {
            "mpn":"MOUNT-TEST","manufacturer":"Fixture","description":"Connector","category":"interconnect",
            "footprint":{"name":"Mount fixture",
                         "pads":[{"number":"1","kind":"tht","basis":"finished_hole","diameter_mm":.8,"x":0,"y":0}],
                         "holes":[{"x":0,"y":-4,"diameter_mm":3.2}]},
        }
        card = self.store.library.save_component(card_design,"fr4-2l-standard",1)
        self.content["components"] = [
            {"ref":ref,"library_id":card["id"],"library_revision":1,"value":"Connector"}
            for ref in ("X1","X2")
        ]
        self.content["nets"] = [self.net("A",("X1","1"),("X2","1"))]
        self.write_source()
        project = self.call("import_board_schematic",path=str(self.path))
        key = {"project_id":project["id"]}
        self.call("edit_board",**key,expected_revision=1,preview=False,changes={
            "placements":{"X1":{"x":10,"y":20},"X2":{"x":20,"y":20}},
            "tracks":{"link":{"net":"A","layer":"top","points":[[10,20],[20,20]]}},
            "zones":{"plane":{"net":"A","layer":"top","outline_mode":"board","thermal":{"mode":"solid"}}},
        })
        correction = self.call("submit_board_correction",**key,expected_revision=2,x=10,y=16,strokes=[],
                               texts=[{"at":[30,30],"text":"Plated mount"}])
        fp = card_design["footprint"]
        fp["pads"].append({**fp["holes"].pop(),"number":"MP","kind":"tht","basis":"finished_hole",
                           "shape":"circle","pad_diameter_mm":3.8})
        card = self.store.library.save_component(card_design,"fr4-2l-standard",1,card["id"],1)
        self.content["source"]["revision"] = 2
        for part in self.content["components"]:
            part["library_revision"] = card["revision"]
        self.write_source()

        request = {**key,"expected_revision":2,"correction_id":correction["id"]}
        bad = {"link":{"points":[[10,20],[10,16],[20,16],[20,20]]}}
        blocked = self.call("rebuild_board_from_schematic",**request,tracks=bad)
        error = next(item["message"] for item in blocked["issues"] if item["level"] == "error")
        self.call("rebuild_board_from_schematic",**request,tracks=bad,preview=False,
                  source_token=blocked["source_token"],failure=error)
        self.assertEqual(self.store.document(project["id"])[0]["revision"],2)

        tracks = {"link":{"points":[[10,20],[12,20],[13,21],[17,21],[18,20],[20,20]]}}
        preview = self.call("rebuild_board_from_schematic",**request,tracks=tracks)
        self.assertEqual((preview["errors"],preview["unrouted"]),(0,0))
        self.assertEqual(preview["changes"]["plated_mounts"],["X1","X2"])
        self.assertEqual(preview["changes"]["staged_components"],[])
        self.assertFalse(any(preview["changes"]["removed_copper"].values()))
        self.call("rebuild_board_from_schematic",**request,tracks=bad,preview=False,
                  source_token=preview["source_token"],failure="дорожки изменились")
        applied = self.call("rebuild_board_from_schematic",**request,tracks=tracks,preview=False,
                            source_token=preview["source_token"])
        self.assertEqual((applied["revision"],applied["correction"]["status"]),(3,"applied"))
        _, board = self.store.document(project["id"])
        self.assertEqual(board.design["tracks"]["link"]["points"],[tuple(p) for p in tracks["link"]["points"]])
        self.assertIn("plane",board.design["zones"])
        self.assertEqual(board.pads[("X1","MP")]["drill"],3.2)
        retry = self.call("rebuild_board_from_schematic",**request,tracks=tracks,preview=False,
                          source_token=preview["source_token"])
        self.assertEqual(retry["revision"],3)
