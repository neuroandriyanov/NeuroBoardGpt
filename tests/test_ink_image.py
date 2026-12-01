from base64 import b64decode, b64encode
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PcbGpt.pcb_board.mcp import registry as board_tools
from PcbGpt.pcb_board.store import BoardStore
from LibGpt.pcb_library.geometry import LibraryError
from LibGpt.pcb_library.mcp_server import dispatch
from SchemGpt.pcb_schematic.ink_image import checked_images, pillow
from SchemGpt.pcb_schematic.mcp import registry as schematic_tools
from SchemGpt.pcb_schematic.store import SchematicStore


class InkImageTests(unittest.TestCase):
    def setUp(self):
        _, self.image = pillow()
        picture = self.image.new("RGBA",(32,16),(30,120,208,255))
        picture.paste((0,0,0,0),(0,0,8,16))
        buffer = BytesIO()
        picture.save(buffer,"PNG")
        self.picture = {"at":[80,60],"width":160,"png_base64":b64encode(buffer.getvalue()).decode("ascii")}

    def test_validation_checks_format_dimensions_and_position(self):
        picture, = checked_images([self.picture])
        self.assertEqual(picture["height"],80)
        self.assertEqual(picture["pixels"],[32,16])
        for overrides in ({"at":[1100,60]},{"at":[80,762]},{"width":0},
                          {"png_base64":"!bad!"},{"png_base64":"SGVsbG8="}):
            with self.subTest(overrides=overrides), self.assertRaises(LibraryError):
                checked_images([self.picture|overrides])

    def test_image_queue_render_and_cleanup_for_both_editors(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            for store_class, registry, suffix in ((SchematicStore,schematic_tools,"schematic"),
                                                   (BoardStore,board_tools,"board")):
                with self.subTest(editor=suffix):
                    store = store_class(root/suffix,root/"library")
                    project = store.create(title="Image queue")
                    project_id = project["id"]
                    tools = registry(store)

                    def call(name, **arguments):
                        request = {"jsonrpc":"2.0","id":1,"method":"tools/call",
                                   "params":{"name":name,"arguments":arguments}}
                        return dispatch(request,tools,store.library)["result"]

                    for kind in ("sketch","correction"):
                        args = {"project_id":project_id,"expected_revision":1,"strokes":[],
                                "images":[self.picture],"submission_id":kind}
                        if kind == "correction":
                            args |= {"x":50,"y":50,"strokes":[{"width":10,"points":[[125,100],[210,100]]}],
                                     "texts":[{"at":[245,60],"text":"Проверить"}]}
                            if suffix == "schematic":
                                args["sheet"] = "main"
                        submit = f"submit_{suffix}_{kind}"
                        self.assertEqual(call(submit,**args)["structuredContent"]["id"],kind)
                        self.assertEqual(call(submit,**args)["structuredContent"]["id"],kind)
                        different = args|{"images":[self.picture|{"width":120}]}
                        self.assertTrue(call(submit,**different)["isError"])

                    for kind in ("sketch","correction"):
                        get = f"get_{suffix}_correction"
                        result = call(get,correction_id=kind)
                        metadata = result["structuredContent"]
                        picture, = metadata["images"]
                        self.assertNotIn("png_base64",picture)
                        self.assertEqual(picture["at"],[80,60])
                        self.assertEqual(picture["height"],80)
                        original = call(get,correction_id=kind,include_image_data=True)["structuredContent"]
                        self.assertEqual(original["images"][0]["png_base64"],self.picture["png_base64"])
                        image, = [item for item in result["content"] if item["type"]=="image"]
                        with self.image.open(BytesIO(b64decode(image["data"]))) as png:
                            self.assertEqual(png.getpixel((146,88)),(30,120,208))
                            if kind == "sketch":
                                self.assertEqual(png.getpixel((86,88)),(255,255,255))
                            else:
                                self.assertLess(png.getpixel((146,100))[2],60)
                        self.assertTrue(Path(metadata["path"]).exists())

                    _, document = store.document(project_id)
                    store.apply_corrections(["sketch","correction"],1,document.design)
                    with store.connect() as db:
                        for kind in ("sketch","correction"):
                            context = json.loads(store.correction_row(db,kind)["context"])
                            self.assertNotIn("images",context)
                    self.assertFalse(list(store.exports.glob("*.correction.png")))
