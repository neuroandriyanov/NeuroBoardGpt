from io import BytesIO
import re
from textwrap import wrap
from xml.etree.ElementTree import Element, SubElement, tostring
from zipfile import ZIP_DEFLATED, ZipFile


SHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
DOC_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")

STYLES = f"""
<styleSheet xmlns="{SHEET_NS}">
  <fonts count="4">
    <font><sz val="11"/><color rgb="FF243847"/><name val="Segoe UI"/></font>
    <font><b/><sz val="16"/><color rgb="FFFFFFFF"/><name val="Segoe UI"/></font>
    <font><sz val="10"/><color rgb="FF516977"/><name val="Segoe UI"/></font>
    <font><b/><sz val="11"/><color rgb="FF154B47"/><name val="Segoe UI"/></font>
  </fonts>
  <fills count="5">
    <fill><patternFill patternType="none"/></fill>
    <fill><patternFill patternType="gray125"/></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FF176560"/><bgColor indexed="64"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFE9F3F1"/><bgColor indexed="64"/></patternFill></fill>
    <fill><patternFill patternType="solid"><fgColor rgb="FFF2F8FF"/><bgColor indexed="64"/></patternFill></fill>
  </fills>
  <borders count="2">
    <border><left/><right/><top/><bottom/><diagonal/></border>
    <border><left/><right/><top/><bottom style="thin"><color rgb="FFDBE5E9"/></bottom><diagonal/></border>
  </borders>
  <cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
  <cellXfs count="9">
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>
    <xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="center" indent="1"/></xf>
    <xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="center" indent="1"/></xf>
    <xf numFmtId="0" fontId="3" fillId="3" borderId="1" xfId="0" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>
    <xf numFmtId="2" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyAlignment="1"><alignment vertical="center"/></xf>
    <xf numFmtId="2" fontId="0" fillId="4" borderId="1" xfId="0" applyNumberFormat="1" applyAlignment="1"><alignment vertical="center"/></xf>
    <xf numFmtId="0" fontId="3" fillId="3" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="center"/></xf>
    <xf numFmtId="2" fontId="3" fillId="3" borderId="0" xfId="0" applyNumberFormat="1" applyAlignment="1"><alignment vertical="center"/></xf>
    <xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyAlignment="1"><alignment horizontal="center" vertical="center"/></xf>
  </cellXfs>
  <cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>
"""


def relationships(*entries):
    root = Element("Relationships", xmlns=PACKAGE_REL)
    for index, (kind, target) in enumerate(entries, 1):
        SubElement(root, "Relationship", Id=f"rId{index}", Type=f"{DOC_REL}/{kind}", Target=target)
    return root


def content_types():
    root = Element("Types", xmlns=CONTENT_NS)
    SubElement(root, "Default", Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml")
    SubElement(root, "Default", Extension="xml", ContentType="application/xml")
    for path, kind in (
        ("/xl/workbook.xml", "sheet.main"), ("/xl/styles.xml", "styles"), ("/xl/worksheets/sheet1.xml", "worksheet"),
    ):
        SubElement(root, "Override", PartName=path, ContentType=f"application/vnd.openxmlformats-officedocument.spreadsheetml.{kind}+xml")
    return root


class Workbook:
    """An XLSX report with one printable sheet. The editor runs on portable Python."""

    def __init__(self, name, columns):
        self.name = name
        self.columns = columns
        self.data = Element("sheetData")
        self.row_number = 3
        self.last_detail = 3

    @staticmethod
    def add_cell(row, address, value, style, formula=None):
        cell = SubElement(row, "c", r=address, s=str(style))
        if isinstance(value, int):
            if formula:
                SubElement(cell, "f").text = formula
            SubElement(cell, "v").text = str(value)
        else:
            cell.set("t", "inlineStr")
            text = SubElement(SubElement(cell, "is"), "t", {"xml:space": "preserve"})
            text.text = INVALID_XML.sub("", value)

    def add_row(self, values, *, prices=(), inputs=(), formulas=None, total=False):
        self.row_number += 1
        if not total:
            self.last_detail = self.row_number
        lines = max(
            sum(max(1, len(wrap(line, width - 2))) for line in value.split("\n"))
            for value, (_, width) in zip(values, self.columns) if isinstance(value, str)
        )
        row = SubElement(self.data, "row", r=str(self.row_number), ht=str(max(20, lines * 14 + 6)), customHeight="1")
        for index, value in enumerate(values, 1):
            if total:
                style = 7 if index in prices else 6
            elif index in inputs:
                style = 5
            elif index in prices:
                style = 4
            else:
                style = 8 if isinstance(value, int) else 0
            address = f"{chr(64 + index)}{self.row_number}"
            self.add_cell(row, address, value, style, (formulas or {}).get(index))

    def worksheet(self, title, caption):
        root = Element("worksheet", xmlns=SHEET_NS)
        SubElement(SubElement(root, "sheetPr"), "pageSetUpPr", fitToPage="1")
        view = SubElement(SubElement(root, "sheetViews"), "sheetView", workbookViewId="0", showGridLines="0")
        SubElement(view, "pane", ySplit="3", topLeftCell="A4", activePane="bottomLeft", state="frozen")
        SubElement(view, "selection", pane="bottomLeft", activeCell="A4", sqref="A4")
        SubElement(root, "sheetFormatPr", defaultRowHeight="19")
        cols = SubElement(root, "cols")
        for index, (_, width) in enumerate(self.columns, 1):
            SubElement(cols, "col", min=str(index), max=str(index), width=str(width), customWidth="1")
        data = SubElement(root, "sheetData")
        last_column = chr(64 + len(self.columns))
        for index, value, height in ((1, title, 32), (2, caption, 23)):
            row = SubElement(data, "row", r=str(index), ht=str(height), customHeight="1")
            self.add_cell(row, f"A{index}", value, index)
        header = SubElement(data, "row", r="3", ht="25", customHeight="1")
        for index, (label, _) in enumerate(self.columns, 1):
            self.add_cell(header, f"{chr(64 + index)}3", label, 3)
        data.extend(self.data)
        SubElement(root, "autoFilter", ref=f"A3:{last_column}{self.last_detail}")
        merges = SubElement(root, "mergeCells", count="2")
        for index in (1, 2):
            SubElement(merges, "mergeCell", ref=f"A{index}:{last_column}{index}")
        SubElement(root, "pageMargins", left="0.30", right="0.30", top="0.40", bottom="0.40", header="0.20", footer="0.20")
        SubElement(root, "pageSetup", paperSize="9", orientation="landscape", fitToWidth="1", fitToHeight="0")
        return root

    def to_bytes(self, title, caption):
        book = Element("workbook", {"xmlns": SHEET_NS, "xmlns:r": DOC_REL})
        SubElement(SubElement(book, "bookViews"), "workbookView", activeTab="0")
        SubElement(SubElement(book, "sheets"), "sheet", {"name": self.name, "sheetId": "1", "r:id": "rId1"})
        titles = SubElement(SubElement(book, "definedNames"), "definedName", name="_xlnm.Print_Titles", localSheetId="0")
        titles.text = f"'{self.name}'!$1:$3"
        buffer = BytesIO()
        with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
            for path, xml in (
                ("[Content_Types].xml", content_types()),
                ("_rels/.rels", relationships(("officeDocument", "xl/workbook.xml"))),
                ("xl/workbook.xml", book),
                ("xl/_rels/workbook.xml.rels", relationships(("worksheet", "worksheets/sheet1.xml"), ("styles", "styles.xml"))),
                ("xl/worksheets/sheet1.xml", self.worksheet(title, caption)),
            ):
                archive.writestr(path, tostring(xml, encoding="utf-8", xml_declaration=True))
            archive.writestr("xl/styles.xml", STYLES.strip())
        return buffer.getvalue()
