from functools import cache
from pathlib import Path
import sys
import sysconfig

from neuroboard.paths import PROJECT_ROOT

from LibGpt.pcb_library.geometry import LibraryError


@cache
def geometry():
    abi = f"cp{sys.version_info.major}{sys.version_info.minor}-{sysconfig.get_platform()}"
    target = PROJECT_ROOT / ".runtime" / "geometry" / abi
    if target.is_dir():
        sys.path.insert(0, str(target))
    try:
        import shapely
    except ImportError as error:
        raise LibraryError("Для полигонов запустите setup-library.cmd из папки проекта.") from error
    if not hasattr(shapely, "constrained_delaunay_triangles") or shapely.geos_version < (3, 10):
        raise LibraryError("Для полигонов требуется Shapely 2.1+ с GEOS 3.10+. Запустите setup-library.cmd.")
    return shapely
