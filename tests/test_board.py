import re
import unittest
from math import cos, radians, sin
from unittest.mock import patch

from LibGpt.pcb_library.geometry import LibraryError
from LibGpt.pcb_library.stroke_font import lettering
from PcbGpt.pcb_board.cam import gerber_files, preview_scene, preview_layers
from PcbGpt.pcb_board.checks import copper, drill_data, inspect, mask_data
from PcbGpt.pcb_board.contours import profile
from PcbGpt.pcb_board.geometry_runtime import geometry
from PcbGpt.pcb_board.model import Board, blank
from PcbGpt.pcb_board.probe import BoardProbe, measure
from PcbGpt.pcb_board.silkscreen import layout_silkscreen, physical
from PcbGpt.pcb_board.signals import impedance
from PcbGpt.pcb_board.view import board_scene, layer_data, snapshot, staging
from PcbGpt.pcb_board.zones import Island, fill_zones, zone_summary


class BoardGeometryTests(unittest.TestCase):
    def board(self):
        design = blank()
        design["outline"] = [[0, 0], [50, 0], [50, 40], [0, 40]]
        design["nets"] = {"SIG": {"class": "signal", "pads": []},
                          "RET": {"class": "ground", "pads": []}}
        design["tracks"] = {
            "sig": {"net": "SIG", "layer": "top", "points": [[5, 10], [35, 10]]},
            "ret": {"net": "RET", "layer": "top", "points": [[15, 5], [15, 25]]},
        }
        return design

    def test_board_markings_use_the_same_strokes_in_the_view_and_gerber(self):
        design = blank()
        design["silk_markings"] = {
            "name": {"kind":"text","text":"https://example.org/","at":[50,40],"height_mm":2.4},
            "jumper": {"kind":"line","points":[[20,25],[23,25],[23,21],[20,21]],"width_mm":.24},
        }
        board = Board(design,{})
        layout = layout_silkscreen(board)
        self.assertEqual(layout["issues"],[])
        self.assertTrue(all(row["placed"] for row in layout["markings"].values()))
        self.assertEqual(layer_data(board,include_zone_faces=False)["silk_top"],layout["artwork"]["top"])
        scene = board_scene(board,layers=["silk_top"])
        self.assertGreater(len(scene.items),10)
        files = gerber_files(board,layers=["silk_top"],include_drill=False,gerber_format="rs274x")
        self.assertIn(b"D01*",files["board.GTO"])

    def test_board_jumper_graphic_crossing_a_drill_is_flagged_without_clipping(self):
        design = blank()
        design["holes"] = {"mount":{"at":[25,20],"drill_mm":3}}
        design["silk_markings"] = {
            "jumper":{"kind":"line","points":[[21,20],[29,20]],"width_mm":.24},
        }
        board = Board(design,{})
        layout = layout_silkscreen(board)
        self.assertEqual(layout["artwork"]["top"],[])
        self.assertFalse(layout["markings"]["jumper"]["placed"])
        report,_ = inspect(board)
        self.assertTrue(any(i["code"]=="silk_marking" and i["objects"]==["jumper"] for i in report["issues"]))

    def test_board_marking_respects_clearance_to_a_large_round_mask_opening(self):
        design = blank()
        design["holes"] = {"mount":{"at":[50,40],"drill_mm":20}}
        angle = radians(3.75)
        radius = 10 + design["fabrication"]["mask_expansion_mm"] + .1 + .145
        x,y = 50+radius*cos(angle),40+radius*sin(angle)
        dx,dy = .06*sin(angle),.06*cos(angle)
        design["silk_markings"] = {"line":{"kind":"line","points":[[x-dx,y+dy],[x+dx,y-dy]]}}
        layout = layout_silkscreen(Board(design,{}))
        self.assertFalse(layout["markings"]["line"]["placed"])
        self.assertEqual([issue["code"] for issue in layout["issues"]],["silk_marking"])

    def test_automatic_pin_label_moves_around_fixed_board_marking(self):
        design = blank()
        design["components"] = {"X1":{}}
        design["placements"] = {"X1":{"x":20,"y":20}}
        design["holes"] = {"mount":{"at":[20,18.15],"drill_mm":1.4}}
        marker = {"text":"1","x":0,"y":-2,"height_mm":1.6,"width_mm":.2}
        pad = {"number":"1","kind":"smd","shape":"rect","x":0,"y":0,"width":.5,"height":.5,"angle_deg":0}
        cards = {"X1":{"design":{"footprint":{"silkscreen_text":[marker]}},
                       "footprint":{"pads":[pad],"holes":[],"silkscreen":lettering("1",0,-2,1.6,.2,0,"center")}}}
        baseline = layout_silkscreen(Board(design,cards))
        x,y = baseline["labels"]["X1:1"]["at"]
        design["silk_markings"] = {"line":{"kind":"line","points":[[x-.6,y+.4],[x+.6,y+.4]]}}
        result = layout_silkscreen(Board(design,cards))
        self.assertTrue(result["markings"]["line"]["placed"])
        self.assertTrue(result["labels"]["X1:1"]["placed"])
        self.assertNotEqual(result["labels"]["X1:1"]["at"],(x,y))

    def test_collapsed_gerber_aperture_is_rejected_in_preview_and_export(self):
        design = blank()
        design["components"] = {"X1":{}}
        design["placements"] = {"X1":{"x":20,"y":20}}
        design["fabrication"]["paste_reduction_mm"] = .249999
        design["export_settings"]["units"] = "inch"
        pad = {"number":"1","kind":"smd","shape":"rect","x":0,"y":0,"width":.5,"height":.5,"angle_deg":0,"paste":True}
        cards = {"X1":{"footprint":{"pads":[pad],"holes":[],"silkscreen":[]}}}
        board = Board(design,cards)
        with self.assertRaisesRegex(LibraryError,r"X1\.1"):
            preview_scene(board,"paste_top")
        with self.assertRaisesRegex(LibraryError,r"X1\.1"):
            gerber_files(board,layers=["paste_top"],include_drill=False)
        design["export_settings"]["units"] = "mm"
        board = Board(design,cards)
        self.assertEqual(preview_scene(board,"paste_top")[1],1)
        self.assertIn(b"G36*",gerber_files(board,layers=["paste_top"],include_drill=False)["paste_top.gbr"])

    def test_zone_drc_checks_clearance_on_the_finished_copper(self):
        design = self.board()
        design["tracks"] = {}
        design["keepouts"] = {
            "passage": {"outline":[[20,10],[23,10],[23,30],[20,30]],"kinds":["zone"],"visible":False},
        }
        design["zones"] = {"ground":{"net":"RET","layer":"top","outline_mode":"board",
                                     "keepout_clearance_mm":.4,"keepout_clearances_mm":{"passage":1}}}
        board = Board(design,{})
        geo = geometry()
        island = Island("ground","top","RET",0,geo.box(5,15,19.5,25),())
        with patch("PcbGpt.pcb_board.zones.fill_zones",return_value=([island],())):
            report,_ = inspect(board)
        violation, = [row for row in report["issues"] if row["code"] == "copper_keepout"]
        self.assertEqual(violation["level"],"error")
        self.assertEqual(violation["objects"],["ground","passage"])
        self.assertEqual(violation["layer"],"top")
        self.assertEqual((violation["actual_mm"],violation["required_mm"]),(.5,1))
        self.assertEqual(violation["at"][0],19.5)

    def test_3d_substrate_has_the_drill_and_renders_thickness_edge_on(self):
        from PcbGpt.pcb_board.view3d import BACKGROUND, DEFAULT_VIEW_3D, prepare_scene, render_frame

        design = self.board()
        design["holes"] = {"mount":{"at":[12,20],"drill_mm":3}}
        scene = prepare_scene(Board(design, {}),None)
        from PIL import Image, ImageChops
        x,y = (round(axes*scene.texture_scale) for axes in (12,20))
        self.assertEqual(scene.textures[1].getpixel((x,y))[3], 0)
        self.assertEqual(scene.textures[0].getpixel((x+round(3*scene.texture_scale),y))[3], 255)

        camera = {**DEFAULT_VIEW_3D,"azimuth":0,"elevation":0}
        thin = render_frame(scene,camera,(400,280))
        thick = render_frame(scene,{**camera,"thickness_mm":3},thin.size)
        ground = Image.new("RGB",thin.size,BACKGROUND)
        edges = [ImageChops.difference(image,ground).getbbox() for image in (thin,thick)]
        self.assertGreater(edges[1][3]-edges[1][1],edges[0][3]-edges[0][1])

    def test_statistics_counts_placed_lands_slots_and_drill_types(self):
        from PcbGpt.pcb_board.statistics import board_statistics, sort_drills

        design = self.board()
        design["components"] = {ref:{} for ref in ("U1","R1","X1","X2")}
        design["placements"] = {ref:{"x":x,"y":10} for ref,x in (("U1",10),("R1",20),("X1",30))}
        design["holes"] = {"hole":{"at":[5,20],"drill_mm":.6}}
        design["vias"] = {"v1":{"net":"SIG","at":[15,20],"style":"standard"}}
        design["via_styles"]["standard"].update(drill_mm=.6,diameter_mm=1.1)
        surface = {"number":"1","kind":"smd","shape":"rect","x":0,"y":0,"width":1,"height":1,"angle_deg":0}
        through = {**surface,"kind":"tht","shape":"circle","drill":.6}
        hole = {"kind":"npth","shape":"circle","x":3,"y":3,"width":1.2,"drill":1.2,"angle_deg":0}
        footprints = {
            "U1":{"mount_type":"mixed","pads":[surface,{**surface,"x":2},
                                               {**through,"number":"2","y":3,"drill_length":1.2}],"holes":[]},
            "R1":{"pads":[surface],"holes":[]},
            "X1":{"mount_type":"tht","pads":[through],"holes":[hole]},
            "X2":{"mount_type":"tht","pads":[through],"holes":[hole]},
        }
        cards = {ref:{"footprint":footprint} for ref,footprint in footprints.items()}
        stats = board_statistics(Board(design,cards))
        self.assertEqual(stats["components"],{"total":4,"placed":3,"unplaced":1,"smd":1,"tht":2,"mixed":1})
        self.assertEqual(stats["solder_pads"],{"total":5,"smd":3,"tht":2})
        self.assertEqual((stats["nets"],stats["vias"]),(2,1))
        drills = stats["drills"]
        self.assertEqual((drills["total"],drills["round"],drills["slots"],drills["diameter_count"]),(5,4,1,2))
        self.assertEqual(drills["by_diameter"],[
            {"diameter_mm":.6,"total":4,"tht":2,"vias":1,"nonplated":1,"slots":1},
            {"diameter_mm":1.2,"total":1,"tht":0,"vias":0,"nonplated":1,"slots":0},
        ])
        self.assertEqual([row["diameter_mm"] for row in sort_drills(drills["by_diameter"],"diameter_mm",True)],
                         [1.2,.6])
        self.assertEqual([row["total"] for row in sort_drills(drills["by_diameter"],"total",False)],[1,4])

    def test_crossing_is_a_short_only_on_common_copper(self):
        design = self.board()
        same_layer, _ = inspect(Board(design, {}))
        self.assertTrue(any(i["code"] == "short" for i in same_layer["issues"]))
        design["tracks"]["ret"]["layer"] = "bottom"
        different_layers, _ = inspect(Board(design, {}))
        self.assertFalse(any(i["code"] == "short" for i in different_layers["issues"]))

    def test_correction_snapshot_shows_only_actual_airwires_and_filled_copper(self):
        from SchemGpt.pcb_schematic.corrections import WIDTH

        design = self.board()
        design["components"] = {"X1": {}, "X2": {}}
        design["placements"] = {"X1": {"x": 5, "y": 10}, "X2": {"x": 35, "y": 10}}
        design["nets"]["SIG"]["pads"] = [("X1", "1"), ("X2", "1")]
        pad = {"number": "1", "kind": "smd", "shape": "rect", "x": 0, "y": 0,
               "width": 1.5, "height": 1.5, "angle_deg": 0}
        card = {"footprint": {"pads": [pad], "holes": [], "silkscreen": []}}
        cards = {"X1": card, "X2": card}
        del design["tracks"]["ret"]

        def paths(board):
            view = snapshot(board, "Test", 20, 15, ["top", "airwires"])
            return [row for row in view["items"] if row[0] == "path"]

        def airwires(rows):
            return [row for row in rows if abs(row[3] - .09 * WIDTH / 84) < 1e-8]

        connected = paths(Board(design, cards))
        self.assertFalse(airwires(connected))
        self.assertEqual(sum(row[-1] for row in connected), 2)
        del design["tracks"]["sig"]
        self.assertEqual(len(airwires(paths(Board(design, cards)))), 1)

    def test_mirror_moves_copper_and_drill_together(self):
        design = self.board()
        design["vias"] = {"v1": {"net": "SIG", "at": [5, 10]}}
        board = Board(design, {})
        for mirrored, x in ((False, 15), (True, 55)):
            with self.subTest(mirrored=mirrored):
                files = gerber_files(board, mirror=mirrored)
                self.assertIn(f"X{x*1000000}Y20000000D03*".encode(), files["L01_top.gbr"])
                self.assertIn(f"X{x:.6f}Y20.000000".encode(), files["plated.drl"])
                self.assertIn(b"%TF.FilePolarity,Negative*%", files["mask_top.gbr"])

    def test_production_alignment_and_tenting_stay_in_copper_and_drill(self):
        design = self.board()
        design["tracks"].pop("ret")
        design["vias"] = {"V1":{"net":"SIG","at":[5,10]}}
        design["holes"] = {"M1":{"at":[5,20],"drill_mm":2}}
        settings = design["export_settings"]
        settings["layers"] = {"bottom":{"mirror":True,"objects":{"via":False}}}
        board = Board(design,{})
        files = gerber_files(board,production=True)
        for layer in ("L01_top.gbr","L02_bottom.gbr"):
            self.assertIn(b"X15000000Y20000000D03*",files[layer])
            self.assertIn(b"TF.SameCoordinates",files[layer])
            self.assertNotIn(b"G54",files[layer])
        for layer in ("mask_top.gbr","mask_bottom.gbr"):
            self.assertNotIn(b"X15000000Y20000000D03*",files[layer])
            self.assertIn(b"X15000000Y30000000D03*",files[layer])
        self.assertIn(b"X15.000000Y20.000000",files["plated.drl"])
        self.assertIn(b"0.140000",files["outline.gbr"])
        self.assertNotIn(b"X15000000Y20000000D03*",gerber_files(board)["L02_bottom.gbr"])
        self.assertIn("drill_npth",preview_layers(board))

        compatible = gerber_files(board,production=True,gerber_format="rs274x")
        for layer in ("board.GTL","board.GBL"):
            self.assertIn(b"X15000000Y20000000D03*",compatible[layer])
            self.assertIn(b"%FSLAX46Y46*%\n%MOMM*%",compatible[layer])
            self.assertNotIn(b"%TF.",compatible[layer])
        self.assertEqual(compatible["board-PTH.drl"],files["plated.drl"])
        self.assertEqual(compatible["board-NPTH.drl"],files["nonplated.drl"])
        self.assertIn(b"X15000000Y30000000D03*",compatible["board.GTS"])
        self.assertIn("board.GKO",compatible)

        design["via_styles"]["standard"]["tented"] = {"top":True,"bottom":False}
        design["fabrication"]["mask_expansion_mm"] = .04
        exposed = Board(design,{})
        shapes = mask_data(exposed)
        self.assertFalse(any(row.key[0]=="via" for row in shapes["top"]))
        radius = next(row.radius for row in shapes["bottom"] if row.key[0]=="via")
        self.assertAlmostEqual(radius,.39)
        before = preview_scene(board,"mask_bottom")[1]
        self.assertEqual(preview_scene(exposed,"mask_bottom")[1],before+1)

    def test_inch_origin_and_apertures_use_one_transform(self):
        design = blank()
        design["outline"] = [[25.4,25.4],[50.8,25.4],[50.8,50.8],[25.4,50.8]]
        design["nets"] = {"SIG":{"class":"signal","pads":[]}}
        design["tracks"] = {"signal":{"net":"SIG","layer":"top","points":[[30,30],[37,30]]}}
        design["vias"] = {"V1":{"net":"SIG","at":[38.1,38.1]}}
        design["export_settings"].update(units="inch",origin="project",g54=True)
        files = gerber_files(Board(design,{}),production=True)
        self.assertIn(b"%MOIN*%",files["L01_top.gbr"])
        self.assertIn(b"G54D",files["L01_top.gbr"])
        self.assertIn(b"X1500000Y1500000D03*",files["L01_top.gbr"])
        self.assertIn(b"INCH",files["plated.drl"])
        self.assertIn(b"X1.500000Y1.500000",files["plated.drl"])

    def test_segment_width_drives_drc_and_gerber(self):
        design = self.board()
        design["trace_styles"]["signal"]["min_width_mm"] = .20
        design["tracks"]["sig"].update(points=[[5, 10], [7, 10], [35, 10]], widths_mm=[.20, .60])
        design["tracks"]["ret"].update(points=[[15, 10.6], [35, 10.6]], width_mm=.60)
        board = Board(design, {})
        self.assertEqual([row.radius for row in copper(board)["top"]], [.10, .30, .30])
        report, _ = inspect(board)
        self.assertTrue(any(issue["code"] == "short" for issue in report["issues"]))
        self.assertFalse(any(issue["code"] == "track_width" for issue in report["issues"]))
        files = gerber_files(board)
        self.assertIn(b"C,0.200000", files["L01_top.gbr"])
        self.assertIn(b"C,0.600000", files["L01_top.gbr"])
        design["tracks"]["sig"]["widths_mm"][0] = .19
        report, _ = inspect(Board(design, {}))
        self.assertTrue(any(issue["code"] == "track_width" and issue["objects"] == ["sig", "1"]
                            for issue in report["issues"]))

    def test_staged_footprint_respects_visible_layers(self):
        design = blank()
        design["components"] = {"X1":{}}
        footprint = {
            "mount_type":"mixed", "holes":[], "silkscreen":[{"points":[[-2,3],[2,3]], "width_mm":.16, "closed":False}],
            "pads":[{"number":"1","kind":"tht","shape":"circle","x":0,"y":0,"width":1.8,"height":1.8,
                     "angle_deg":0,"drill":.8},
                    {"number":"2","kind":"smd","shape":"rect","x":3,"y":0,"width":1.2,"height":1.3,
                     "angle_deg":0,"paste":True}],
        }
        card = {"footprint":footprint,"profile":{"parameters":{"mask_expansion_mm":.05,"paste_reduction_mm":0}}}
        board = Board(design, {"X1":card})
        positions = staging(board)
        data = layer_data(board, positions, board.placed_pads(positions))
        self.assertEqual([p.key[-1] for p in data["top"]], ["1", "2"])
        self.assertEqual([p.key[-1] for p in data["bottom"]], ["1"])
        self.assertEqual(len(data["silk_top"]), 1)
        self.assertFalse(data["silk_bottom"])
        self.assertFalse(board_scene(board, layers=[]).items)
        bottom = board_scene(board, layers=["bottom"])
        self.assertEqual(len(bottom.items), 1)
        self.assertEqual(bottom.items[0][0], "dot")
        self.assertIn(bottom.colors["paper"], bottom.svg())
        design["placements"] = {"X1":{"x":30,"y":20,"side":"bottom"}}
        flipped = Board(design, {"X1":card})
        data = layer_data(flipped)
        self.assertEqual([p.key[-1] for p in data["top"]], ["1"])
        self.assertEqual([p.key[-1] for p in data["bottom"]], ["1","2"])
        self.assertEqual(flipped.pads["X1","2"]["x"], 27)
        self.assertFalse(data["silk_top"])
        self.assertEqual(sum(shape.key[0] == "silk" for shape in data["silk_bottom"]),1)
        self.assertTrue(any(shape.key == ("text","X1","reference") for shape in data["silk_bottom"]))

    def test_shared_pin_keeps_both_physical_lands_in_production(self):
        design = blank()
        design["export_settings"]["origin"] = "project"
        design["components"] = {"X1": {}, "X2": {}}
        design["placements"] = {"X1": {"x": 20, "y": 20}, "X2": {"x": 45, "y": 20}}
        design["nets"] = {"SHIELD": {"class": "signal", "pads": [("X1", "5"), ("X2", "5")]}}
        pad = {"number": "5", "kind": "tht", "shape": "circle", "x": -6, "y": 0,
               "width": 3.2, "height": 3.2, "angle_deg": 0, "drill": 2.3}
        base = {"holes": [], "silkscreen": []}
        cards = {"X1": {"footprint": {**base, "pads": [pad, {**pad, "x": 6}]}},
                 "X2": {"footprint": {**base, "pads": [pad]}}}
        board = Board(design, cards)
        expected = {14, 26, 39}
        self.assertEqual({drill[3] for drill in drill_data(board)}, {((x, 20), (x, 20)) for x in expected})
        probe = BoardProbe(*board_scene(board, inspectable=True).probe_data)
        for x in expected:
            self.assertEqual(probe.pick((x, 20), .1, "measure").info()["drill_mm"], 2.3)
        exported = gerber_files(board, production=True)
        for x in expected:
            for layer in ("L01_top.gbr", "L02_bottom.gbr", "mask_top.gbr", "mask_bottom.gbr"):
                self.assertIn(f"X{x*1000000}Y20000000D03*".encode(), exported[layer])
            self.assertIn(f"X{x:.6f}Y20.000000".encode(), exported["plated.drl"])
        report, _ = inspect(board, include_air=True)
        self.assertEqual(report["airwires"], [{"net": "SHIELD", "from": (39, 20), "to": (26, 20)}])
        design["tracks"] = {"shield": {
            "net": "SHIELD", "layer": "bottom",
            "points": [{"ref": "X1", "number": "5", "occurrence": 1}, [14, 26], [39, 26],
                       {"ref": "X2", "number": "5"}],
        }}
        routed = Board(design, cards)
        self.assertEqual(routed.design["tracks"]["shield"]["points"][0], (14, 20))
        report, _ = inspect(routed)
        self.assertEqual((report["errors"], report["unrouted"]), (0, 0))

    def test_printed_references_respect_masks_artwork_and_each_other(self):
        design = blank()
        design["components"] = {"R1":{},"R2":{}}
        design["placements"] = {"R1":{"x":10,"y":12},"R2":{"x":14,"y":12}}
        footprint = {"pads":[{"number":"1","kind":"smd","shape":"rect","x":0,"y":0,"width":1.6,"height":1,
                              "angle_deg":0}],"holes":[],"silkscreen":[
                                  {"points":[[-1.5,2],[1.5,2]],"width_mm":.15,"closed":False}]}
        cards = dict.fromkeys(design["components"],{"footprint":footprint})
        board = Board(design,cards)
        layout = layout_silkscreen(board)
        self.assertEqual(set(layout["references"]),{"R1","R2"})
        self.assertFalse(layout["issues"])
        for label in layout["references"].values():
            self.assertGreaterEqual(label["height_mm"],1.6)
            self.assertGreaterEqual(label["width_mm"],.2)
        geo = geometry()
        ink = layout["artwork"]["top"]
        self.assertTrue(all(shape.radius>=.1 for shape in ink))
        one,two = [geo.union_all([physical(shape,geo) for shape in ink if shape.key==("text",ref,"reference")])
                   for ref in ("R1","R2")]
        obstacles = geo.union_all([physical(shape,geo) for shape in ink if shape.key[0]=="silk"])
        mask = geo.union_all([physical(shape,geo) for shape in mask_data(board)["top"]])
        self.assertGreaterEqual(one.distance(two),.2)
        self.assertGreaterEqual(min(one.distance(obstacles),two.distance(obstacles)),.2)
        self.assertGreaterEqual(min(one.distance(mask),two.distance(mask)),.15)
        self.assertIn(b"C,0.200000",gerber_files(board,layers=["silk_top"],include_drill=False)["silk_top.gbr"])
        design["silk_references"] = {"R1":{"at":[10,12]}}
        self.assertTrue(any(row["code"]=="silk_reference" and row["level"]=="error"
                            for row in inspect(Board(design,cards))[0]["issues"]))

    def test_round_profile_and_cutout_appear_in_cam_and_drc(self):
        design = self.board()
        design["outline"] = {"type":"circle","center":[25,20],"radius_mm":19}
        design["cutouts"] = {"opening":{"type":"circle","center":[15,10],"radius_mm":2}}
        design["tracks"].pop("ret")
        design["tracks"]["sig"]["points"] = [[12,10],[20,10]]
        design["holes"] = {"mount":{"at":[28,15],"drill_mm":2}}
        board = Board(design,{})
        self.assertTrue(any(row["code"]=="copper_edge" for row in inspect(board)[0]["issues"]))
        self.assertEqual(gerber_files(board)["outline.gbr"].count(b"D02*"),2)
        scene, count = preview_scene(board,"outline",mirror=True)
        self.assertEqual((len(scene.items),count),(2,2))
        drill, count = preview_scene(board,"drill_npth",mirror=True)
        self.assertEqual(count,1)
        self.assertEqual(drill.items[-1][1:],(17.5,25.5,1.0,"npth"))
        arc, _ = profile({"type":"path","start":[0,0],"segments":[
            {"to":[20,0]}, {"via":[25,5],"to":[20,10]}, {"to":[0,10]}]})
        self.assertAlmostEqual(max(x for x,_ in arc),25)

    def test_npth_has_a_visible_bore_outline_on_the_working_canvas(self):
        design = blank()
        design["holes"] = {"mount":{"at":[20,20],"drill_mm":3.6}}
        board = Board(design,{})
        work = board_scene(board,layers=["drill"])
        self.assertEqual(len(work.items),2)
        kind, ring, tone, _, closed, filled = work.items[-1]
        self.assertEqual((kind,closed,filled),("path",True,False))
        self.assertNotEqual(work.colors[tone],work.background)
        self.assertAlmostEqual(max(x for x,_ in ring)-min(x for x,_ in ring),3.6)
        self.assertFalse(board_scene(board,layers=[]).items)
        self.assertEqual(len(board_scene(board,layers=["top"],view=False).items),1)

    def test_component_gap_override_stays_local_to_the_selected_package(self):
        design = blank()
        refs = ("DA1","DA2")
        design["components"] = {ref:{} for ref in refs}
        design["placements"] = {"DA1":{"x":10,"y":10},"DA2":{"x":20,"y":10}}
        design["nets"] = {"PWR":{"class":"power","pads":[[r,"1"] for r in refs]},
                          "SIG":{"class":"signal","pads":[[r,"2"] for r in refs]}}
        design["tracks"] = {"lead":{"net":"SIG","layer":"top","points":[[9.43,8],[9.43,12]]}}
        card = {"design":{"mpn":"HVSSOP-TEST"},"footprint":{"pads":[
            {"number":n,"kind":"smd","shape":"rect","x":x,"y":0,"width":.45,"height":1.4,"angle_deg":0}
            for n,x in (("1",0),("2",.65))],"holes":[],"silkscreen":[]}}
        cards = dict.fromkeys(refs,card)

        def errors():
            issues = inspect(Board(design,cards))[0]["issues"]
            return {tuple(row["objects"]) for row in issues if row["code"]=="clearance"}

        self.assertEqual(errors(),{("DA1.1","DA1.2"),("DA2.1","DA2.2"),("DA1.1","lead")})
        design["component_clearances"] = [{"mpn":"hvssop-*","inside_gap_mm":.21},
                                         {"ref":"da1","inside_gap_mm":.20}]
        self.assertEqual(errors(),{("DA2.1","DA2.2"),("DA1.1","lead")})
        design["component_clearances"][1]["pad_clearance_mm"] = .20
        self.assertEqual(errors(),{("DA2.1","DA2.2")})

    def test_probe_reports_trace_width_and_nearest_edges(self):
        design = self.board()
        design["tracks"]["sig"].update(points=[[5,10],[35,10]],width_mm=.4)
        design["tracks"]["ret"].update(points=[[5,11],[35,11]],width_mm=.3)
        board = Board(design,{})
        scene = board_scene(board,layers=["top"],inspectable=True)
        probe = BoardProbe(*scene.probe_data)
        first,second = probe.subject((20,10.5),.5)
        self.assertEqual({first.copper.name,second.copper.name},{"sig","ret"})
        measurement = measure(first,second,(20,10.5))
        self.assertAlmostEqual(measurement["gap_mm"],.65)
        self.assertEqual(measurement["common_layers"],["top"])
        self.assertTrue(all(x == 20 for x,_ in measurement["edge_points"]))
        hit = probe.pick((20,10),.5,"net")
        self.assertEqual(hit.copper.net,"SIG")
        self.assertAlmostEqual(hit.info()["width_mm"],.4)
        self.assertEqual(probe.net_features["SIG"],[hit])

    def test_probe_measures_visible_hole_to_the_actual_outline(self):
        design = blank()
        design["outline"] = [[0,0],[40,0],[40,20],[20,20],[20,10],[0,10]]
        design["holes"] = {"mount":{"at":[23,15],"drill_mm":3},"edge":{"at":[12,1],"drill_mm":3}}
        board = Board(design,{})
        probe = BoardProbe(*board_scene(board,layers=["drill"],inspectable=True).probe_data)
        self.assertEqual(probe.dimensions,{"bounds_mm":[0,0,40,20],"width_mm":40,"height_mm":20})
        hole = probe.hole_at((23,15))
        self.assertEqual(hole["id"],["hole","mount"])
        self.assertFalse(hole["plated"])
        self.assertEqual((hole["diameter_mm"],hole["edge_to_outline_mm"],hole["center_to_outline_mm"]),(3,1.5,3))
        self.assertEqual(hole["edge_points"],((21.5,15),(20,15)))
        self.assertIsNone(probe.hole_at((23,16.6)))
        touching = probe.hole_at((12,1))
        self.assertEqual(touching["edge_to_outline_mm"],0)
        self.assertNotIn("edge_points",touching)
        hidden = BoardProbe(*board_scene(board,layers=["outline"],inspectable=True).probe_data)
        self.assertEqual(hidden.dimensions,probe.dimensions)
        self.assertIsNone(hidden.hole_at((23,15)))

    def test_probe_uses_the_rotated_slot_axis_for_edge_clearance(self):
        design = blank()
        design["components"] = {"X1":{}}
        design["placements"] = {"X1":{"x":10,"y":3,"rotation":90}}
        pad = {"number":"1","kind":"tht","shape":"rect","x":0,"y":0,"width":4,"height":2,
               "drill":1,"drill_length":3,"angle_deg":0}
        cards = {"X1":{"footprint":{"pads":[pad],"holes":[],"silkscreen":[]}}}
        scene = board_scene(Board(design,cards),layers=["top","drill"],inspectable=True)
        probe = BoardProbe(*scene.probe_data)
        slot = probe.hole_at((10,2.2))
        self.assertEqual(slot["id"],["pad","X1","1"])
        self.assertTrue(slot["plated"])
        self.assertEqual((slot["width_mm"],slot["length_mm"],slot["edge_to_outline_mm"],slot["center_to_outline_mm"]),
                         (1,3,1.5,3))
        self.assertEqual(probe.pick((10,3),.1,"measure").info()["drill_length_mm"],3)

    def test_thermal_solid_and_foreign_pour_use_correct_copper(self):
        design = blank()
        refs = ("R1","R2","R3","R4")
        design["components"] = {ref:{} for ref in refs}
        design["placements"] = {ref:{"x":x,"y":20} for ref,x in zip(refs,(15,32,48,78))}
        design["nets"] = {"GND":{"class":"ground","pads":[[r,"1"] for r in refs[:3]]},
                          "SIG":{"class":"signal","pads":[["R4","1"]]}}
        board_area = [[5,5],[95,5],[95,35],[5,35]]
        design["zones"] = {
            "ground":{"net":"GND","layer":"top","outline":board_area,
                      "thermal":{"spokes":2,"angle":0},
                      "connections":{"R2.1":{"mode":"solid"},"R3.1":{"mode":"none"}}},
            "local":{"net":"SIG","layer":"top","outline":[[70,12],[90,12],[90,28],[70,28]],
                     "priority":2,"thermal":{"mode":"solid"}},
        }
        card = {"footprint":{"pads":[{"number":"1","kind":"smd","shape":"rect","x":0,"y":0,"width":2,
                                     "height":2,"angle_deg":0}],"holes":[],"silkscreen":[]},
                "profile":{"parameters":{"mask_expansion_mm":.05}}}
        board = Board(design,{ref:card for ref in refs})
        islands, issues = fill_zones(board)
        self.assertFalse(issues)
        areas = {island.zone:island.area for island in islands}
        ground, local = areas["ground"],areas["local"]
        p = geometry().Point
        self.assertTrue(ground.covers(p(16.15,20)))
        self.assertFalse(ground.covers(p(15,21.15)))
        self.assertTrue(ground.covers(p(32,21.15)))
        self.assertFalse(ground.covers(p(48,20)))
        self.assertGreaterEqual(ground.distance(local),.25)
        report, _ = inspect(board)
        self.assertEqual((report["errors"],report["unrouted"]),(0,1))
        self.assertIn(b"G36*",gerber_files(board)["L01_top.gbr"])

        layers = ["top", "outline", "refs"]
        scene = board_scene(board,layers=layers,inspectable=True,compact_zones=True)
        self.assertGreaterEqual(sum(row[0] == "region" for row in scene.items),2)
        self.assertEqual(snapshot(board,"Test",78,20,scene=scene),snapshot(board,"Test",78,20,layers))

        with patch("PcbGpt.pcb_board.zones.zone_faces",side_effect=AssertionError("triangulated CAM preview")):
            preview,count = preview_scene(board,"top",production=True)
        regions = [rings for kind,rings,*_ in preview.items if kind == "region"]
        self.assertEqual(len(regions),len(islands))
        self.assertTrue(any(len(rings)>1 for rings in regions))
        self.assertEqual(count,len(board.pads)+len(islands))
        self.assertIn('fill-rule="evenodd"',preview.svg())

    def test_gerber_regions_keep_nested_islands_and_copper_in_cutouts(self):
        geo = geometry()
        design = self.board()
        design["tracks"] = {}
        design["vias"] = {"V1":{"net":"SIG","at":[6,5]}}
        design["export_settings"]["origin"] = "project"
        board = Board(design,{})
        rim = geo.box(1,1,39,39).difference(geo.box(2,2,38,38))
        inner = geo.box(7,7,25,25).difference(geo.box(12,12,18,18))
        areas = [inner,geo.box(13,13,15,15),rim,geo.box(1,2,4,8)]
        islands = [Island("pour","top","RET",index,area,()) for index,area in enumerate(areas)]
        with patch("PcbGpt.pcb_board.zones.fill_zones",return_value=(islands,())), \
                patch("PcbGpt.pcb_board.zones.zone_faces",side_effect=AssertionError("triangulated Gerber")):
            copper = gerber_files(board,layers=["top"],include_drill=False,production=True,
                                  gerber_format="rs274x")["board.GTL"]

        image = geo.Polygon()
        dark = True
        for item in re.finditer(rb"%LP[CD]\*%|G36\*\n(.*?)G37\*\n",copper,re.DOTALL):
            if item[1] is None:
                dark = item[0] == b"%LPD*%"
                continue
            points = []
            x = y = 0
            for dx,dy in re.findall(rb"(?:X(-?\d+))?(?:Y(-?\d+))?D0[12]\*",item[1]):
                x = int(dx) if dx else x
                y = int(dy) if dy else y
                points.append((x/1e6,y/1e6))
            self.assertEqual(points[0],points[-1])
            contour = geo.Polygon(points)
            self.assertTrue(contour.is_valid)
            image = image.union(contour) if dark else image.difference(contour)
        self.assertTrue(image.equals(geo.union_all(areas)))
        before_via = copper.split(b"X6000000Y5000000D03*")[0]
        self.assertIn(b"X6000000Y5000000D03*",copper)
        self.assertGreater(before_via.rfind(b"%LPD*%"),before_via.rfind(b"%LPC*%"))
        self.assertIn(b"G37*",before_via)

    def test_zone_min_width_trims_tongue_and_preserves_thermal_spokes(self):
        design = self.board()
        design["tracks"] = {}
        design["components"] = {"X1": {}}
        design["placements"] = {"X1": {"x": 15, "y": 20}}
        design["nets"]["RET"]["pads"] = [("X1", "1")]
        design["zones"] = {"ground": {
            "net": "RET", "layer": "top", "thermal": {"spokes": 2, "angle": 0},
            "outline": [[5,5],[30,5],[30,19.8],[42,19.8],
                        [42,20.2],[30,20.2],[30,35],[5,35]],
        }}
        pad = {"number": "1", "kind": "smd", "shape": "rect", "x": 0, "y": 0,
               "width": 2, "height": 2, "angle_deg": 0}
        card = {"footprint": {"pads": [pad], "holes": [], "silkscreen": []}}
        cards = {"X1": card}
        point = geometry().Point
        old, _ = fill_zones(Board(design, cards))
        self.assertTrue(old[0].area.covers(point(40,20)))

        design["zones"]["ground"]["min_width_mm"] = .8
        clean, issues = fill_zones(Board(design, cards))
        self.assertFalse(issues)
        self.assertFalse(clean[0].area.covers(point(40,20)))
        self.assertTrue(clean[0].area.covers(point(16.15,20)))
        self.assertFalse(clean[0].area.covers(point(15,21.15)))
        self.assertLess(clean[0].area.difference(old[0].area).area, 1e-7)

    def test_overlapping_zones_and_via_join_before_disconnected_islands_are_removed(self):
        design = blank()
        design["components"] = {"X1":{}}
        design["placements"] = {"X1":{"x":40,"y":20}}
        design["nets"] = {"GND":{"class":"ground","pads":[("X1","1")]}}
        card = {"footprint":{"pads":[{"number":"1","kind":"smd","shape":"rect","x":0,"y":0,
                                     "width":2,"height":2,"angle_deg":0}],"holes":[],"silkscreen":[]}}
        base = {"net":"GND","layer":"top","thermal":{"mode":"solid"}}
        design["vias"] = {"stitch":{"net":"GND","at":[15,20],"style":"standard"}}
        left = [[5,10],[25,10],[25,30],[5,30]]
        right = [[20,10],[50,10],[50,30],[20,30]]
        for left_priority, right_priority in ((2,1),(1,2)):
            design["zones"] = {"left":{**base,"outline":left,"priority":left_priority},
                               "right":{**base,"outline":right,"priority":right_priority},
                               "back":{**base,"layer":"bottom","outline":left}}
            board = Board(design,{"X1":card})
            report = zone_summary(board,with_details=True)
            self.assertEqual({name for name,row in report.items() if row["islands"]},{"left","right","back"})
            self.assertTrue(report["back"]["retained_islands"][0]["connected"])
            self.assertEqual(report["back"]["contacts"][0]["id"],["via","stitch"])
        design["zones"]["back"]["via_connections"] = {"stitch":{"mode":"none","gap_mm":.4}}
        board = Board(design,{"X1":card})
        disconnected = zone_summary(board,with_details=True)["back"]
        self.assertEqual(disconnected["islands"],0)
        self.assertEqual(disconnected["dropped_islands"][0]["reason"],"unconnected")

    def test_spoke_partly_cut_by_keepout_is_not_counted_or_poured(self):
        design = blank()
        design["components"] = {"X1":{}}
        design["placements"] = {"X1":{"x":20,"y":20}}
        design["nets"] = {"GND":{"class":"ground","pads":[("X1","1")]}}
        card = {"footprint":{"pads":[{"number":"1","kind":"tht","shape":"rect","x":0,"y":0,"drill":1,
                                     "width":2,"height":2,"angle_deg":0}],"holes":[],"silkscreen":[]}}
        design["zones"] = {"plane":{"net":"GND","layer":"top","outline_mode":"board",
                                    "thermal":{"spokes":2,"min_spokes":2,"angle":0,"gap_mm":.4,"spoke_width_mm":.36}}}
        design["keepouts"] = {"trim":{"outline":[[21.08,20.1],[21.65,20.1],[21.65,21],[21.08,21]],
                                      "kinds":["zone"],"layers":["top"]}}
        board = Board(design,{"X1":card})
        contact = zone_summary(board,with_details=True)["plane"]["contacts"][0]
        self.assertEqual((contact["spokes_actual"],contact["spoke_angles"],contact["spoke_width_mm"]),(1,[180],.36))
        islands, issues = fill_zones(board)
        self.assertIn("zone_thermal",{row[0] for row in issues})
        point = geometry().Point
        self.assertFalse(islands[0].area.covers(point(21.25,20)))
        self.assertTrue(islands[0].area.covers(point(18.75,20)))

    def test_track_clearance_is_respected_at_the_rounded_track_end(self):
        design = blank()
        design["components"] = {"X1":{}}
        design["placements"] = {"X1":{"x":20,"y":20}}
        design["nets"] = {"GND":{"class":"ground","pads":[("X1","1")]},
                          "PWR":{"class":"power","pads":[]}}
        card = {"footprint":{"pads":[{"number":"1","kind":"smd","shape":"rect","x":0,"y":0,
                                     "width":2,"height":2,"angle_deg":0}],"holes":[],"silkscreen":[]}}
        points = [[49,40],[62,53]]
        design["tracks"] = {"foreign":{"layer":"top","net":"PWR","points":points,"width_mm":2}}
        design["zones"] = {"plane":{"net":"GND","layer":"top","outline_mode":"board","track_clearance_mm":2.4,
                                    "thermal":{"mode":"solid"}}}
        board = Board(design,{"X1":card})
        islands, _ = fill_zones(board)
        true_gap = islands[0].area.distance(geometry().LineString(points))-1
        self.assertGreaterEqual(true_gap,2.4)

    def test_impedance_targets_and_delay(self):
        stack = {"kind":"microstrip","er":4.2,"height_mm":.18,"thickness_mm":.035}
        line = impedance(**stack, target_ohm=50, length_mm=100)
        self.assertAlmostEqual(line["impedance_ohm"],50)
        self.assertAlmostEqual(impedance(**stack,width_mm=line["width_mm"])["impedance_ohm"],50,places=3)
        self.assertTrue(530<line["delay_ps"]<650)
        pair = impedance(**stack,target_ohm=100,gap_mm=.18)
        self.assertLess(pair["width_mm"], line["width_mm"])
        centered = impedance("stripline",4,.18,width_mm=.15)
        self.assertAlmostEqual(centered["delay_ps_per_mm"],2/.299792458,places=5)
