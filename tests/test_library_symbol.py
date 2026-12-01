import unittest

from LibGpt.pcb_library.geometry import LibraryError, symbol_geometry


class LibrarySymbolTests(unittest.TestCase):
    def test_unused_pads_account_for_omitted_physical_contacts(self):
        pin = {"number":"1","name":"PULS+","x":0,"y":0}
        pads = {"1","2"}
        layouts = ({"pins":[pin]}, {"units":[{"id":"1","pins":[pin]}]})
        for layout in layouts:
            with self.subTest(layout=layout):
                valid = symbol_geometry({**layout,"unused_pads":["2"]},pads)
                self.assertEqual(valid["unused_pads"],["2"])
                symbol = valid["units"][0] if "units" in valid else valid
                self.assertEqual([pin["number"] for pin in symbol["pins"]],["1"])
                for invalid in ([],["1","2"],["2","2"],["2","3"]):
                    with self.assertRaises(LibraryError):
                        symbol_geometry({**layout,"unused_pads":invalid},pads)

