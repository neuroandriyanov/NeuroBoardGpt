from base64 import b64decode
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from GerbGpt.drill import DrillReader
from GerbGpt.gerber import GerberReader
from GerbGpt.geometry import feature_shape, geometry
from GerbGpt.render import COMPARE_COLORS, raster_tools
from GerbGpt.view import Camera
from neuroboard.paths import PROJECT_ROOT
from PcbGpt.pcb_board.cam import Gerber, xnc


def ignore_progress(_):
    pass


class GerberFormatsTest(unittest.TestCase):
    def test_macro_block_repeat_and_cut_in(self):
        payload = """%FSLAX24Y24*%
%MOMM*%
%AMRing*$2=$1/2*1,1,$1,0,0,0*1,0,$2,0,0,0*%
%ADD10Ring,2*%
%ABD11*%
D10*
X10000Y10000D03*
%AB*%
%SRX2Y2I10J10*%
D11*
X0Y0D03*
%SR*%
G36*
X250000Y0D02*
X350000D01*
Y100000D01*
X250000D01*
Y60000D01*
X270000D01*
Y80000D01*
X320000D01*
Y20000D01*
X270000D01*
Y60000D01*
X250000D01*
Y0D01*
G37*
M02*
"""
        file = GerberReader(ignore_progress).read(payload)
        self.assertEqual([item.path[0] for item in file.features[:4]], [(1, 1), (1, 11), (11, 1), (11, 11)])
        ring = feature_shape(file.features[0])
        self.assertFalse(ring.covers(geometry().Point(1, 1)))
        self.assertTrue(ring.covers(geometry().Point(1.8, 1)))
        region = feature_shape(file.features[-1])
        self.assertAlmostEqual(region.area, 70)
        self.assertFalse(region.covers(geometry().Point(29, 5)))

    def test_coordinate_modes_and_slots(self):
        drill = DrillReader(ignore_progress).read("""M48
INCH,LZ,00.0000
T01C0.04
%
T01
X001Y0005
R2X0.01
X0.2Y0.2G85X0.3Y0.2
M30
""")
        self.assertEqual([item.kind for item in drill.features], ["hole", "hole", "hole", "slot"])
        self.assertAlmostEqual(drill.features[0].path[0][0], .1*25.4)
        self.assertAlmostEqual(drill.features[2].path[0][0], .12*25.4)
        self.assertAlmostEqual(drill.features[3].path[-1][0], .3*25.4)
        self.assertEqual(drill.warnings, {})
        circle = GerberReader(ignore_progress).read("""%FSLAX24Y24*%
%MOMM*%
%ADD10C,1*%
D10*
X20000Y10000D02*
G75*
G03X20000Y10000I-10000J0D01*
M02*
""").features[0]
        self.assertEqual(circle.kind, "arc")
        self.assertEqual(circle.bounds, (-.5, -.5, 2.5, 2.5))


class GerberMcpTest(unittest.TestCase):
    def test_archive_compare_measure_save_and_reopen(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            archive = folder / "sample.zip"
            self.write_archive(archive)
            command = [sys.executable, str(PROJECT_ROOT / "run-library.py"), "--gerber", "--mcp", "--data-dir", str(folder / "viewer")]
            with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8") as process:
                counter = 0

                def request(method, **params):
                    nonlocal counter
                    counter += 1
                    process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": counter, "method": method, "params": params})+"\n")
                    process.stdin.flush()
                    reply = json.loads(process.stdout.readline())
                    self.assertEqual(reply["id"], counter)
                    self.assertNotIn("error", reply)
                    result = reply["result"]
                    self.assertFalse(result.get("isError"), result)
                    return result

                def call(name, **arguments):
                    return request("tools/call", name=name, arguments=arguments)["structuredContent"]

                try:
                    self.assertEqual(request("initialize", protocolVersion="2025-11-25")["serverInfo"]["name"], "gerber-viewer")
                    job = call("open_gerber", paths=[str(archive)])
                    self.assertEqual(call("wait_gerber_load", load_id=job["id"])["state"], "completed")
                    info = call("gerber_info")
                    by_side = {row["side"]: row for row in info["project"]["layers"]}
                    self.assertEqual(set(by_side), {"top", "bottom", "", "pth"})
                    a, b = (by_side[key]["id"] for key in ("top", "bottom"))
                    drill = by_side["pth"]["id"]
                    self.assertEqual(call("get_gerber_layer", layer_id=drill)["layer"]["object_counts"], {"hole": 2, "slot": 1})
                    self.assertEqual(call("check_gerber")["outside_profile"], [])
                    refs = [{"layer_id": drill, "object_id": index} for index in (1, 2)]
                    measurement = call("measure_gerber", mode="clearance", objects=refs, show=False)["measurement"]
                    self.assertAlmostEqual(measurement["clearance_mm"], 3.0)
                    call("set_gerber_view", changes={"compare": [a, b], "grid": False})
                    png = request("tools/call", name="preview_gerber", arguments={"width": 380, "height": 310})
                    bitmap = b64decode(png["content"][1]["data"])
                    image = raster_tools()[0].open(BytesIO(bitmap))
                    view = call("get_gerber_view")["view"]
                    camera = Camera.from_view(view, info["project"]["bounds_mm"], *image.size)
                    rgb = lambda color: tuple(bytes.fromhex(color[1:]))
                    for point, color in zip(((4, 5), (8, 5), (6, 5)), COMPARE_COLORS):
                        self.assertEqual(image.getpixel(tuple(map(round, camera.screen(point)))), rgb(color))
                    call("set_gerber_selection", changes={"objects": refs[:1], "at_mm": [4, 5], "note": "T01"})
                    call("measure_gerber", mode="area", points_mm=[[0, 0], [4, 0], [4, 3]])
                    session = str(folder / "saved.gerbview")
                    call("save_gerber_session", path=session)
                    call("close_gerber")
                    self.assertIsNone(call("gerber_info")["project"])
                    self.assertEqual(call("open_gerber", paths=[session], wait=True)["state"], "completed")
                    restored = call("get_gerber_view")["view"]
                    self.assertEqual(restored["selection"]["objects"], refs[:1])
                    self.assertEqual(restored["selection"]["note"], "T01")
                    self.assertEqual(restored["measurement"]["area_mm2"], 6)
                finally:
                    process.stdin.close()
                    process.wait(timeout=15)

    @staticmethod
    def write_archive(archive):
        top = Gerber("Copper,L1,Top")
        top.aperture(5)
        top.commands.append(top.point((4, 5)) + "D03*")
        bottom = Gerber("Copper,L2,Bot", gerber_format="rs274x")
        bottom.aperture(5)
        bottom.commands.append(bottom.point((8, 5)) + "D03*")
        outline = Gerber("Profile,NP")
        outline.path(((0, 0), (12, 0), (12, 10), (0, 10)), .1, closed=True)
        axes = [((4, 5), (4, 5)), ((8, 5), (8, 5)), ((2, 2), (3, 2))]
        drill = xnc([(None, None, None, axis, 1, True) for axis in axes], lambda p: p, 2, True)
        with ZipFile(archive, "w") as package:
            package.writestr("cam/top.gbr", top.finish())
            package.writestr("cam/board.GBL", bottom.finish())
            package.writestr("cam/outline.gbr", outline.finish())
            package.writestr("cam/board-PTH.drl", drill)
            package.writestr("inspection.json", '{"draft":true,"revision":1}')


if __name__ == "__main__":
    unittest.main()
