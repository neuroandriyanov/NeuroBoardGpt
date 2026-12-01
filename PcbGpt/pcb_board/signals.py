from math import cosh, dist, e, exp, hypot, log, pi, sqrt, tanh

from LibGpt.pcb_library.geometry import LibraryError
from SchemGpt.pcb_schematic.model import choice, identifier, items, mapping, number
from SchemGpt.pcb_schematic.store import revision

from .geometry_runtime import geometry
from .model import boolean, metric, xy


def impedance(kind, er, height_mm, thickness_mm=.035, width_mm=None, gap_mm=None,
              target_ohm=None, length_mm=None):
    """Uncoated microstrip or centered stripline between two planes."""
    choice(kind, ("microstrip", "stripline"), "Геометрия линии")
    er = number(er, "Относительная диэлектрическая проницаемость", 1, 30)
    h = number(height_mm, "Зазор от меди до опорного слоя, мм", .01, 20)
    t = number(thickness_mm, "Толщина меди, мм", 0, h*.5)
    gap = None if gap_mm is None else number(gap_mm, "Просвет между дорожками, мм", .01*h, 20*h)
    if (width_mm is None) == (target_ohm is None):
        raise LibraryError("Укажите одно из полей width_mm или target_ohm.")
    if length_mm is not None:
        length_mm = number(length_mm, "Длина дорожки, мм", 0, 100000)

    def air_impedance(u):
        factor = 6+(2*pi-6)*exp(-(30.666/u)**.7528)
        return 376.730313668/(2*pi)*log(factor/u+sqrt(1+(2/u)**2))

    def at(w):
        if kind == "microstrip":
            u = w/h
            normalized_t = t/h
            delta = (normalized_t/pi*log(1+4*e*tanh(sqrt(6.517*u))**2/normalized_t)
                     if normalized_t else 0)
            u_air = u+delta
            u_er = u+delta*(1+1/cosh(sqrt(er-1)))/2
            a = 1+log((u_er**4+(u_er/52)**2)/(u_er**4+.432))/49+log(1+(u_er/18.1)**3)/18.7
            b = .564*((er-.9)/(er+3))**.053
            eff = (er+1)/2+(er-1)/2*(1+10/u_er)**(-a*b)
            single = air_impedance(u_er)/sqrt(eff)
            eff *= (air_impedance(u_air)/air_impedance(u_er))**2
            coupling, decay = .48, .96
        else:
            single = 60/sqrt(er)*log(1.98*(2*h+t)/(.8*w+t))
            eff = er
            coupling, decay = .347, 2.9
        result = single if gap is None else 2*single*(1-coupling*exp(-decay*gap/h))
        return result, single, sqrt(eff)/.299792458

    lower, upper = .1*h, (10 if kind == "microstrip" else 3)*h
    if width_mm is not None:
        w = number(width_mm, "Ширина дорожки, мм", lower, upper)
    else:
        target = number(target_ohm, "Целевой импеданс, Ом", 1, 600)
        if not at(upper)[0] <= target <= at(lower)[0]:
            raise LibraryError(f"Для заданного стека модель даёт диапазон {at(upper)[0]:.1f}–{at(lower)[0]:.1f} Ом.")
        for _ in range(48):
            middle = (lower+upper)/2
            if at(middle)[0] < target:
                upper = middle
            else:
                lower = middle
        w = (lower+upper)/2
    result, single, ps_per_mm = at(w)
    answer = {"kind":kind, "width_mm":round(w,6), "gap_mm":gap, "impedance_ohm":round(result,4),
              "single_ohm":round(single,4), "delay_ps_per_mm":round(ps_per_mm,6),
              "is_differential":gap is not None}
    if length_mm is not None:
        answer["delay_ps"] = round(ps_per_mm*length_mm,4)
    return answer


def unit(a, b):
    dx, dy = b[0]-a[0], b[1]-a[1]
    length = hypot(dx,dy)
    if length < 1e-6:
        raise LibraryError("Последовательные точки маршрута должны различаться.")
    return dx/length, dy/length


def length_of(points):
    return sum(dist(a,b) for a,b in zip(points,points[1:]))


def apply_tracks(store, project_id, expected_revision, tracks, preview, acceptable=True):
    boolean(preview, "Предпросмотр")
    args = (project_id, expected_revision, {"tracks":tracks})
    report = store.edit_board(*args, preview=True)
    diagnostics = {key:report[key] for key in ("errors","warnings","unrouted","issues")}
    if preview or report["errors"] or not acceptable:
        return {"revision":expected_revision, "preview":preview, "applied":False, **diagnostics}
    saved = store.edit_board(*args, preview=False)
    return {"revision":saved["revision"], "preview":False, "applied":True, **diagnostics}


def route_pair(store, project_id, expected_revision, pair_id, positive, negative, layer, centerline,
               width_mm, gap_mm, max_skew_mm=None, preview=True):
    summary, board = store.document(project_id)
    revision(summary["revision"], expected_revision)
    if positive == negative or positive not in board.nets or negative not in board.nets:
        raise LibraryError("Для пары нужны две различные цепи платы.")
    choice(layer, board.layers, "Слой пары")
    ids = [identifier(pair_id+suffix, "Имя пары") for suffix in ("_p","_n")]
    width = metric(width_mm,"Ширина дорожки", high=30)
    gap = metric(gap_mm,"Зазор пары", high=30)
    skew_limit = None if max_skew_mm is None else metric(max_skew_mm,"Предельная разность длин", 0)
    points = [xy(p) for p in items(centerline,"Осевая линия пары",2000)]
    if len(points) < 2:
        raise LibraryError("Для пары нужны минимум две точки осевой линии.")
    directions = [unit(a,b) for a,b in zip(points,points[1:])]
    directions = [directions[0], *directions, directions[-1]]
    tracks, offsets = {}, []
    for key, net, sign in zip(ids, (positive,negative), (1,-1)):
        existing = board.design["tracks"].get(key)
        if existing and existing["net"] != net:
            raise LibraryError(f"Дорожка {key} занята другой цепью.")
        shifted = []
        for (x,y), (ux,uy), (vx,vy) in zip(points,directions,directions[1:]):
            dot = 1+ux*vx+uy*vy
            if dot < .05:
                raise LibraryError("Уберите разворот осевой линии пары.")
            offset = sign*(width+gap)/(2*dot)
            shifted.append(xy([x-offset*(uy+vy),y+offset*(ux+vx)]))
        if any((b[0]-a[0])*ux+(b[1]-a[1])*uy <= 1e-6
               for a,b,(ux,uy) in zip(shifted,shifted[1:],directions[1:-1])):
            raise LibraryError("Увеличьте длину участка между поворотами дифференциальной пары.")
        offsets.append(shifted)
        tracks[key] = {"net":net, "layer":layer, "points":shifted, "width_mm":width, "widths_mm":None}
    geo = geometry()
    first, second = (geo.LineString(line) for line in offsets)
    if not first.is_simple or not second.is_simple or first.distance(second) < width+gap-.000005:
        raise LibraryError("Траектории пары пересекаются или теряют заданный просвет на повороте.")
    lengths = [length_of(line) for line in offsets]
    skew = abs(lengths[0]-lengths[1])
    matched = skew_limit is None or skew <= skew_limit+1e-6
    result = apply_tracks(store,project_id,expected_revision,tracks,preview,matched)
    return {**result, "tracks":tracks, "length_mm":dict(zip(ids,map(lambda v:round(v,6),lengths))),
            "skew_mm":round(skew,6), "min_gap_mm":round(first.distance(second)-width,6),
            "within_skew_limit":matched}


def delay_line(store, project_id, expected_revision, track_id, segment, turns, pitch_mm, side="left",
               added_length_mm=None, target_delay_ps=None, stackup=None, preview=True):
    summary, board = store.document(project_id)
    revision(summary["revision"], expected_revision)
    track = board.design["tracks"].get(track_id)
    if track is None:
        raise LibraryError("Дорожка для подгонки отсутствует.")
    points = track["points"]
    if type(segment) is not int or not 0 <= segment < len(points)-1:
        raise LibraryError("Укажите номер участка дорожки, начиная с нуля.")
    if type(turns) is not int or not 1 <= turns <= 100:
        raise LibraryError("Укажите от 1 до 100 витков.")
    sign = 1 if choice(side,("left","right"),"Сторона меандра") == "left" else -1
    if (added_length_mm is None) == (target_delay_ps is None):
        raise LibraryError("Укажите одно из полей added_length_mm или target_delay_ps.")
    style = board.track_style(track)
    segments = list(board.track_segments(track))
    a,b,width = segments[segment]
    initial = length_of(points)
    delay, time_per_mm = None, None
    if stackup is not None:
        stack = mapping(stackup,"Стек линии")
        stack_args = {k:stack.get(k) for k in ("kind","er","height_mm")}
        stack_args["thickness_mm"] = stack.get("thickness_mm",.035)
        rates = {w:impedance(**stack_args,width_mm=w)["delay_ps_per_mm"] for _,_,w in segments}
        delay = sum(dist(p,q)*rates[w] for p,q,w in segments)
        time_per_mm = rates[width]
    if target_delay_ps is not None:
        if time_per_mm is None:
            raise LibraryError("Для целевой задержки нужен stackup.")
        target = number(target_delay_ps,"Целевая задержка, пс",0,1000000)
        added_length_mm = (target-delay)/time_per_mm
    added = number(added_length_mm,"Добавляемая длина, мм",.001,20000)
    pitch = metric(pitch_mm,"Шаг витка")
    clearance = max(style["clearance_mm"], board.design["fabrication"]["min_copper_gap_mm"])
    space = width+clearance
    length = dist(a,b)
    start = (length-turns*pitch)/2
    if start < space or pitch/2 < space:
        raise LibraryError("Не хватает места для витков. Увеличьте шаг или длину участка либо уменьшите число витков.")
    corner = 0 if style["angle"] == "90" else min(added/(2*turns*(sqrt(2)-1)),(pitch/2-space)/2)
    height = added/(2*turns)+(2-sqrt(2))*corner
    if height < space:
        raise LibraryError("Витки слишком мелкие для ширины дорожки и требуемого зазора. Уменьшите число витков.")
    ux,uy = unit(a,b)

    def point(x,y):
        return xy([a[0]+x*ux-y*uy*sign,a[1]+x*uy+y*ux*sign])

    inserted = []
    for turn in range(turns):
        x = start+turn*pitch+pitch/4
        end = x+pitch/2
        for p in (point(x,0), point(x+corner,corner), point(x+corner,height),
                  point(end-corner,height), point(end-corner,corner), point(end,0)):
            if not inserted or p != inserted[-1]:
                inserted.append(p)
    replacement = points[:segment+1]+inserted+points[segment+1:]
    geo = geometry()
    if not geo.LineString(replacement).is_simple:
        raise LibraryError("Витки пересекают дорожку. Выберите другую сторону или другой участок.")
    meander = geo.LineString(inserted)
    for i,(p,q,w) in enumerate(segments):
        if i == segment:
            continue
        if meander.distance(geo.LineString([p,q])) < (w+width)/2+clearance-.000005:
            raise LibraryError("Витки слишком близко подходят к другому участку этой дорожки.")
    tuned = dict(track,points=replacement)
    if "widths_mm" in track:
        widths = track["widths_mm"]
        tuned["widths_mm"] = widths[:segment]+[widths[segment]]*(len(inserted)+1)+widths[segment+1:]
    actual = length_of(replacement)
    result = apply_tracks(store,project_id,expected_revision,{track_id:tuned},preview)
    return {**result, "track":tuned, "length_mm":round(actual,6), "added_length_mm":round(actual-initial,6),
            "delay_ps":None if delay is None else round(delay+(actual-initial)*time_per_mm,4)}
