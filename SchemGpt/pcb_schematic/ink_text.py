from textwrap import TextWrapper

from LibGpt.pcb_library.geometry import LibraryError

from .corrections import HEIGHT, WIDTH
from .model import items, mapping, number


FONT_PX = 18
LINE_PX = 24
MAX_TEXT = 1200
WRAP = TextWrapper(width=44, break_on_hyphens=False)
TEXTS_SCHEMA = {"type":"array", "items":{"type":"object", "properties":{
    "at":{"type":"array","items":{"type":"number"}, "minItems":2, "maxItems":2},
    "text":{"type":"string","maxLength":MAX_TEXT},
}, "required":["at","text"], "additionalProperties":False},
    "description":"Печатные примечания. at — [X,Y] в поле 1200×800, начало блока текста."}


def lines_for(text):
    return [line for paragraph in text.split("\n") for line in (WRAP.wrap(paragraph) or [""])]


def checked_texts(notes):
    result = []
    for row in items(notes, "Текстовые примечания", 64):
        row = mapping(row, "Примечание")
        if row.keys() != {"at","text"}:
            raise LibraryError("Для примечания укажите at и text.")
        at = items(row["at"],"Координаты примечания",2)
        if len(at) != 2:
            raise LibraryError("Примечание задаётся координатами [X,Y].")
        x = number(at[0],"X примечания",0,WIDTH)
        y = number(at[1],"Y примечания",0,HEIGHT)
        text = row["text"]
        if not isinstance(text,str):
            raise LibraryError("Примечание должно быть текстом.")
        text = text.replace("\r\n","\n").replace("\r","\n")
        if not text.strip() or len(text) > MAX_TEXT:
            raise LibraryError(f"Введите текст примечания до {MAX_TEXT} символов.")
        if any((ord(char)<32 and char not in "\n\t") or 0xd800<=ord(char)<=0xdfff for char in text):
            raise LibraryError("В тексте примечания есть недопустимый символ.")
        lines = lines_for(text)
        if len(lines)>32:
            raise LibraryError("Разбейте примечание на несколько блоков по 32 строки.")
        width = max(map(len,lines))*FONT_PX
        height = len(lines)*LINE_PX
        result.append({"at":[round(min(x,WIDTH-width-6),2),round(min(y,HEIGHT-height-6),2)],"text":text})
    return result
