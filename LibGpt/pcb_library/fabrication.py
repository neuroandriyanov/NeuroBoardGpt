from copy import deepcopy
import json
from pathlib import Path


PROFILE_SECTIONS = {
    "Отверстия и зазоры": {
        "pth_add_mm": "Прибавка к размеру вывода PTH",
        "pth_hole_growth_mm": "Прибавка к готовому отверстию PTH по чертежу",
        "min_drill_mm": "Мин. диаметр готового отверстия PTH",
        "annular_mm": "Медное кольцо PTH на сторону",
        "npth_add_mm": "Прибавка к диаметру NPTH",
        "min_npth_drill_mm": "Мин. диаметр отверстия NPTH",
        "min_hole_spacing_mm": "Зазор между кромками отверстий",
        "min_copper_gap_mm": "Мин. зазор между элементами меди",
        "min_hole_copper_gap_mm": "Зазор от NPTH до меди",
    },
    "SMD, маска и паста": {
        "smd_toe_mm": "Припуск к носку вывода SMD",
        "smd_heel_mm": "Припуск к пятке вывода SMD",
        "smd_side_mm": "Боковой припуск на сторону SMD",
        "smd_land_growth_mm": "Припуск к готовой площадке SMD на сторону",
        "min_smd_pad_mm": "Мин. сторона медной площадки SMD",
        "mask_expansion_mm": "Расширение паяльной маски на сторону",
        "min_mask_web_mm": "Мин. перемычка паяльной маски",
        "paste_reduction_mm": "Уменьшение апертуры пасты на сторону",
    },
    "Плата и маркировка": {
        "board_thickness_mm": "Номинальная толщина платы",
        "min_trace_width_mm": "Мин. ширина дорожки",
        "min_copper_to_board_edge_mm": "Отступ меди от контура платы",
        "via_drill_mm": "Готовый диаметр сквозного via",
        "via_annular_mm": "Медное кольцо via на сторону",
        "min_silk_line_width_mm": "Мин. ширина штриха шелкографии",
        "min_silk_text_height_mm": "Мин. высота текста шелкографии",
        "min_silk_to_pad_mm": "Отступ шелкографии от площадки",
    },
}
PROFILE_FIELDS = {key: label for section in PROFILE_SECTIONS.values() for key, label in section.items()}

# Existing profile clients may omit the fields introduced with the standard profile.
REQUIRED_PROFILE_FIELDS = (
    "pth_add_mm", "npth_add_mm", "min_drill_mm", "annular_mm",
    "smd_toe_mm", "smd_heel_mm", "smd_side_mm", "smd_land_growth_mm",
    "min_copper_gap_mm", "min_hole_copper_gap_mm", "mask_expansion_mm",
    "min_mask_web_mm", "paste_reduction_mm",
)
POSITIVE_PROFILE_FIELDS = {
    "min_drill_mm", "min_npth_drill_mm", "annular_mm", "board_thickness_mm",
    "min_trace_width_mm", "via_drill_mm", "via_annular_mm",
    "min_silk_line_width_mm", "min_silk_text_height_mm",
}

_STANDARD_PROFILE = json.loads(Path(__file__).with_name("standard_profile.json").read_text(encoding="utf-8"))
DEFAULT_PROFILE_ID = _STANDARD_PROFILE["id"]


def standard_profile():
    return deepcopy(_STANDARD_PROFILE)
