from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from functools import cache
from io import BytesIO
from pathlib import Path
import sys
import sysconfig

from neuroboard.paths import PROJECT_ROOT

from LibGpt.pcb_library.geometry import LibraryError

from .corrections import HEIGHT, WIDTH
from .model import items, mapping, number


MAX_IMAGES = 4
MAX_IMAGE_BYTES = 4 * 1024**2
MAX_IMAGE_EDGE = 4096
MAX_IMAGE_PIXELS = 12_000_000
MAX_IMAGE_BASE64 = 4 * ((MAX_IMAGE_BYTES + 2) // 3)
IMAGES_SCHEMA = {
    "type":"array","maxItems":MAX_IMAGES,
    "description":"Изображения PNG, до 4 МиБ суммарно. at — левый верхний угол в поле 1200×800; высота пропорциональна ширине.",
    "items":{"type":"object","properties":{
        "at":{"type":"array","items":{"type":"number"},"minItems":2,"maxItems":2},
        "width":{"type":"number","minimum":1,"maximum":WIDTH},
        "png_base64":{"type":"string","maxLength":MAX_IMAGE_BASE64},
    },"required":["at","width","png_base64"],"additionalProperties":False},
}


@cache
def pillow():
    abi = f"cp{sys.version_info.major}{sys.version_info.minor}-{sysconfig.get_platform()}"
    directory = PROJECT_ROOT/".runtime"/"images"/abi
    if directory.is_dir():
        sys.path.insert(0,str(directory))
    try:
        import PIL
        from PIL import Image
    except ImportError as error:
        raise LibraryError("Для работы с картинками запустите setup-library.cmd.") from error
    return PIL,Image


def load_png(raw):
    _, image = pillow()
    try:
        with image.open(BytesIO(raw),formats=["PNG"]) as png:
            w,h = png.size
            if max(w,h)>MAX_IMAGE_EDGE or w*h>MAX_IMAGE_PIXELS or getattr(png,"is_animated",False):
                raise LibraryError("Нужен обычный PNG до 4096 пикселей по стороне и 12 мегапикселей.")
            return png.convert("RGBA")
    except (OSError,SyntaxError,image.DecompressionBombError) as error:
        raise LibraryError("Изображение не удалось прочитать как PNG.") from error


def checked_images(rows):
    result = []
    total = 0
    for row in items(rows,"Изображения",MAX_IMAGES):
        row = mapping(row,"Изображение")
        if row.keys() != {"at","width","png_base64"}:
            raise LibraryError("Для изображения укажите at, width и png_base64.")
        position = items(row["at"],"Положение изображения",2)
        if len(position)!=2:
            raise LibraryError("Положение изображения задаётся [X,Y].")
        x = number(position[0],"X изображения",0,WIDTH)
        y = number(position[1],"Y изображения",0,HEIGHT)
        width = number(row["width"],"Ширина изображения",1,WIDTH)
        data = row["png_base64"]
        if not isinstance(data,str) or not data or len(data)>MAX_IMAGE_BASE64:
            raise LibraryError("Укажите PNG в base64. Общий размер картинок до 4 МиБ.")
        try:
            raw = b64decode(data,validate=True)
        except (Base64Error,ValueError) as error:
            raise LibraryError("Некорректный base64 изображения.") from error
        total += len(raw)
        if total>MAX_IMAGE_BYTES:
            raise LibraryError("Общий размер картинок до 4 МиБ.")
        png = load_png(raw)
        height = width*png.height/png.width
        if x+width>WIDTH+1e-7 or y+height>HEIGHT+1e-7:
            raise LibraryError("Изображение должно целиком помещаться в поле 1200×800.")
        result.append({"at":[x,y],"width":width,"height":height,"pixels":[png.width,png.height],
                       "png_base64":b64encode(raw).decode("ascii")})
    return result


def grab_clipboard():
    _, image = pillow()
    from PIL import ImageGrab

    try:
        data = ImageGrab.grabclipboard()
        if not isinstance(data,image.Image):
            return None
        if data.width*data.height>40_000_000:
            raise LibraryError("Картинка в буфере больше 40 мегапикселей.")
        data.thumbnail((2400,1600),image.Resampling.LANCZOS)
        return data.convert("RGBA")
    except (SyntaxError,image.DecompressionBombError) as error:
        raise LibraryError("Картинку из буфера не удалось прочитать.") from error


def encode_clipboard(image,remaining):
    _, pil = pillow()
    while True:
        stream = BytesIO()
        image.save(stream,"PNG")
        raw = stream.getvalue()
        if len(raw)<=remaining:
            return image,b64encode(raw).decode("ascii"),len(raw)
        if max(image.size)<=128:
            break
        image = image.resize(tuple(max(1,round(side*.75)) for side in image.size),pil.Resampling.LANCZOS)
    raise LibraryError("В рисунке осталось мало места для ещё одной картинки.")
