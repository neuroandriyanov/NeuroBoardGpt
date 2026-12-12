from time import monotonic, sleep

from neuroboard.desktop import WINDOW_ACTION, get_window, set_window
from neuroboard.workspace import CATALOGUE_FIELDS, PAIR, VIEWPORT_FIELDS

from LibGpt.pcb_library.geometry import LibraryError
from LibGpt.pcb_library.mcp_server import BOOLEAN, INTEGER, OBJECT, STRING, ImageResult, registry as library_tools, schema

from .component_search import COMPONENT_QUERY_LIMIT
from .drawing import print_html, print_scene, render
from .ink_image import IMAGES_SCHEMA
from .ink_text import TEXTS_SCHEMA
from .model import ESKD_STAMPS, GRID, MAX_COMPONENTS, MAX_NETS, PAPER, PORTS, STAMPS, choice, net_classes, sheet_style
from .sketch import correction_png, sketch_png
from .store import EVENT_LIMIT, PEN_DEFAULT, PEN_MAX, PEN_MIN, SKETCH_HEIGHT, SKETCH_WIDTH, revision


INSTRUCTIONS = ("Прочтите SchemGpt/SCHEMATIC.md и SchemGpt/SCHEMATIC-DESIGN.md. Начните с schematic_info, чтобы узнать путь базы и активный проект. "
                "Размещайте только активные карточки из этой библиотеки. Если карточки нет, сначала сохраните её через pcb-library. "
                "Эскизы и правки с листа приходят в общей очереди. Используйте wait_schematic_correction, "
                "get_schematic_correction, validate_schematic и apply_schematic_correction. Для нескольких рисунков "
                "одной ревизии используйте apply_schematic_corrections. Выполненные рисунки удаляются. "
                "Статистика и ведомости доступны через get_schematic_statistics, export_schematic_soldering и export_schematic_order.")

INK_SETTINGS_FIELDS = {
    "pen_width": {**INTEGER,"minimum":PEN_MIN,"maximum":PEN_MAX,"default":PEN_DEFAULT},
    "window_geometry": {**STRING,"description":"Размер и положение окна, например 800x615+120+90."},
}


def drawing_result(store,correction_id,include_image_data=False):
    if not isinstance(include_image_data,bool):
        raise LibraryError("include_image_data должно быть true или false.")
    row = store.get_correction(correction_id)
    if row["kind"] == "sketch":
        data = sketch_png({**row,"width":SKETCH_WIDTH,"height":SKETCH_HEIGHT})
    else:
        data = correction_png(row)
    row["stroke_count"] = len(row.pop("strokes"))
    del row["items"]
    if not include_image_data:
        for picture in row["images"]:
            del picture["png_base64"]
    row["path"] = store.write_correction_image(correction_id,data)
    return ImageResult(row,data)


def native_print(store, project_id, sheet=None, *, initial=None, format=None, orientation=None, stamp=None,
                 monochrome=True, owner=0):
    from .win_print import print_pages

    summary,doc = store.document(project_id)
    if sheet is not None and sheet not in doc.sheets:
        raise LibraryError("Лист не найден.")
    sheet_ids = list(doc.sheets) if sheet is None else [sheet]
    scenes, papers = [], []
    for key in sheet_ids:
        row = doc.sheets[key]
        style = sheet_style(row if stamp is None else {"stamp":choice(stamp,STAMPS,"Штамп")},
                            doc.design["stamp"],list(doc.sheets).index(key))
        paper = dict(row,format=choice(format or row["format"],PAPER,"Формат"),
                     orientation=choice(orientation or row["orientation"],("portrait","landscape"),"Ориентация"))
        if paper["format"] == "A4" and style in ESKD_STAMPS:
            paper["orientation"] = "portrait"
        scenes.append(print_scene(summary,doc,key,paper,style))
        papers.append(paper)
    selected = sheet_ids.index(initial) if initial in sheet_ids else 0
    count = print_pages(scenes,papers,summary["title"],selected,owner=owner,monochrome=monochrome)
    if count:
        store.log("info",f"Отправлено на печать · листов {count}",project_id)
    return count


def export_print(store, project_id, sheet=None, format=None, orientation=None, stamp=None, monochrome=True, open_dialog=False):
    summary,doc = store.document(project_id)
    if sheet is not None and sheet not in doc.sheets:
        raise LibraryError("Лист не найден.")
    sheet_ids = list(doc.sheets) if sheet is None else [sheet]
    payload = print_html(summary,doc,sheet_ids,format=format,orientation=orientation,stamp=stamp,monochrome=monochrome)
    path = store.write_export(summary,".print.html",payload.encode("utf-8"))
    store.log("info","Подготовлена форма печати схемы",project_id)
    printed = native_print(store,project_id,sheet,format=format,orientation=orientation,stamp=stamp,
                           monochrome=monochrome) if open_dialog else 0
    return {"path":path,"sheets":len(sheet_ids),"opened":open_dialog,"printed":printed}


def registry(store):
    catalogue = library_tools(store.library)
    tools = {name:catalogue[name] for name in ("library_info","list_profiles","search_components","get_component")}
    project = {"project_id": STRING}
    updated = {**project,"expected_revision": INTEGER}
    design = {**OBJECT, "description": "См. SCHEMATIC.md. Содержит sheets, components, nets, no_connect и notes. "
                                       "Координаты листа от левого верхнего угла, шаг 0,5 мм."}

    def add(name, description, fields, required, handler, read_only=False, *, destructive=False):
        tools[name] = ({"name":name,"description":description,"inputSchema":schema(fields,required),
                        "annotations":{"readOnlyHint":read_only,"destructiveHint":destructive,"openWorldHint":False}},handler)

    def info():
        return {"schema_version":1,"data_dir":str(store.root),"library_dir":str(store.library.root),"exports":str(store.exports),
                "guides":["SchemGpt/SCHEMATIC.md","SchemGpt/SCHEMATIC-DESIGN.md"],"sheet_formats":PAPER,"stamp_styles":STAMPS,
                "port_kinds":PORTS,"grid_mm":GRID,"net_classes":net_classes(),"event_limit":EVENT_LIMIT,
                "sketch_size":[SKETCH_WIDTH,SKETCH_HEIGHT],
                "limits":{"components":MAX_COMPONENTS,"nets":MAX_NETS},"active":store.state()}

    def view(project_id, sheet=None, monochrome=False):
        summary,doc = store.document(project_id)
        if sheet is None:
            sheet = next(iter(doc.sheets))
        if sheet not in doc.sheets:
            raise LibraryError("Лист не найден.")
        svg = render(summary,doc,sheet).svg(monochrome=monochrome)
        return {"sheet":sheet,"revision":summary["revision"],
                "path":store.write_export(summary,".svg",svg.encode("utf-8"))}

    def get_sketch(project_id, include_strokes=False):
        result = store.sketch(project_id)
        result["stroke_count"] = len(result["strokes"])
        if not include_strokes:
            del result["strokes"]
        return result

    def image(project_id, expected_revision=None):
        sketch = store.sketch(project_id)
        if expected_revision is not None:
            revision(sketch["revision"],expected_revision)
        data = sketch_png(sketch)
        info = {key:sketch[key] for key in ("project_id","revision","updated","width","height")}
        info["stroke_count"] = len(sketch["strokes"])
        info["path"] = store.write_export(dict(id=project_id,revision=sketch["revision"]),".sketch.png",data)
        return ImageResult(info,data)

    def wait_sketch(project_id, after_revision, timeout_ms=8000):
        if type(after_revision) is not int or after_revision < 0 or type(timeout_ms) is not int or not 0 <= timeout_ms <= 15000:
            raise LibraryError("Укажите целые after_revision от 0 и timeout_ms от 0 до 15000.")
        deadline = monotonic()+timeout_ms/1000
        while True:
            row = store.sketch_status(project_id)
            if row["revision"] > after_revision:
                return dict(row,changed=True)
            remaining = deadline-monotonic()
            if remaining <= 0:
                return dict(row,changed=False)
            sleep(min(.18,remaining))

    def wait_correction(project_id, after_sequence=0, timeout_ms=15000):
        if type(after_sequence) is not int or after_sequence < 0 or type(timeout_ms) is not int or not 0 <= timeout_ms <= 15000:
            raise LibraryError("Укажите целые after_sequence от 0 и timeout_ms от 0 до 15000.")
        deadline = monotonic()+timeout_ms/1000
        while True:
            row = store.next_correction(project_id,after_sequence)
            remaining = deadline-monotonic()
            if row is not None or remaining <= 0:
                return {"correction":row}
            sleep(min(.18,remaining))

    add("schematic_info","Пути проекта и библиотеки, сетка, форматы, классы цепей и открытый в окне документ.",{},(),info,True)
    add("get_schematic_window", "Состояние окна редактора схем.", {}, (), lambda: get_window(store), True)
    add("set_schematic_window", "Показать, скрыть или закрыть окно редактора схем.", {"action": WINDOW_ACTION}, ("action",),
        lambda action: set_window(store, "schematic", action))
    add("list_schematics","Список сохранённых проектов и ревизий.",{},(),store.list,True)
    add("create_schematic","Создать схему. Укажите title или path файла .pcbsch, который запишется при создании.",
        {"title":STRING,"activate":BOOLEAN,"path":STRING,"overwrite":BOOLEAN},(),store.create)
    add("select_schematic","Открыть проект и лист. sketch открывает окно эскиза, correction включает выбор точки для правки.",
        {**project,"sheet":STRING,"mode":{**STRING,"enum":["sheet","sketch","correction"]}},project,store.select)
    add("get_schematic_view", "Масштаб и сдвиг листа, выбранная карточка, секция УГО, запрос каталога и подсвеченная цепь.",
        {**project, "sheet": STRING}, project, store.get_schematic_view, True)
    add("set_schematic_view", "Изменить вид листа, выбрать карточку или подсветить цепь. net_highlight=null снимает подсветку.",
        {**project, "sheet": STRING, **VIEWPORT_FIELDS, **CATALOGUE_FIELDS, "unit_id": {"type": ["string", "null"]},
         "net_highlight": {**schema({"name": STRING, "at": {**PAIR, "type": ["array", "null"]}}, ("name",)),
                           "type": ["object", "null"],
                           "description": "Имя цепи и необязательная точка [X, Y] на листе в миллиметрах."}},
        project, store.set_schematic_view)
    add("get_schematic","Получить документ, координаты выводов на сетке, предупреждения и ошибки.",project,project,store.get,True)
    add("find_schematic_component", "Найти УГО по обозначению, секции, артикулу, названию или номиналу во всей схеме. "
        "Открывает лист результата и отмечает УГО в редакторе. next_match=true переходит к следующему совпадению "
        "того же запроса. Пустой query снимает отметку.",
        {**project, "query": {**STRING, "maxLength": COMPONENT_QUERY_LIMIT}, "sheet": STRING, "next_match": BOOLEAN},
        (*project, "query"), store.find_schematic_component)
    add("get_schematic_component_search", "Прочитать поиск редактора, найденное УГО, лист и координаты.",
        project, project, store.get_schematic_component_search, True)
    add("get_schematic_statistics","Статистика проекта: корпуса, секции УГО, цепи, типы монтажа и разбивка по листам.",
        project,project,store.get_statistics,True)
    add("export_schematic_soldering","Ведомость пайки XLSX с номерами пакетов, позициями, номиналами и количеством.",
        updated,updated,lambda **args:store.export_report(**args,kind="soldering"))
    add("export_schematic_order","Список заказа XLSX с артикулами, корпусами, количеством и нулевой ценой за штуку.",
        updated,updated,lambda **args:store.export_report(**args,kind="order"))
    sheet = {**project,"sheet":STRING}
    add("get_schematic_sheet","Прочитать один лист: компоненты, точки выводов, местные ветви цепей и следующие номера обозначений.",
        sheet,sheet,store.get_sheet,True)
    changes = schema({
        "components":{"type":"array","items":OBJECT,"description":"Записи по ref. Для нового корпуса укажите card_id активной карточки библиотеки, value и units. "
                      "Для перемещения передайте только ref и units с изменившимися x, y, rotation или mirror."},
        "nets":{"type":"array","items":OBJECT,"description":"Записи по name. В wires[] задайте points, в ports[] задайте at, kind, direction. "
                "По умолчанию указанные массивы заменяются на текущем листе. mode=append добавляет ветви и порты. "
                "Остальные листы сохраняются."},
        "notes":{"type":"array","items":OBJECT,"description":"Пометки текущего листа целиком, каждая с at и text."},
    }, ())
    add("edit_schematic","Разместить компоненты и изменить цепи на одном листе. preview=true проверяет без записи и возвращает точки изменённых выводов. "
        "С preview=false сохраняет изменения. С correction_id также закрывает рисунок той же ревизии.",
        {**updated,"sheet":STRING,"changes":changes,"preview":BOOLEAN,"correction_id":STRING,"result":STRING},
        (*updated,"sheet","changes"),store.edit)
    add("check_schematic","Проверка всей схемы по запросу. level=error или warning фильтрует список, offset и limit задают страницу.",
        {**project,"level":STRING,"offset":INTEGER,"limit":INTEGER},project,store.check,True)
    add("validate_schematic","Проверить черновик без записи. project_id использует закреплённые карточки проекта.",
        {**project,"design":design},("design",),store.validate,True)
    add("save_schematic","Сохранить целый документ с ожидаемой ревизией, позициями, цепями и листами.",
        {**updated,"design":design,"title":STRING},(*updated,"design"),store.save)
    page = {"title":STRING,"format":STRING,"orientation":STRING,"stamp":STRING}
    add("add_schematic_sheet","Добавить и открыть новый лист с форматом и штампом.", {**updated,**page},updated,store.add_sheet)
    add("set_schematic_sheet","Изменить название, формат, ориентацию или штамп выбранного листа.",
        {**updated,"sheet":STRING,**page},(*updated,"sheet"),store.set_sheet)
    add("delete_schematic_sheet","Удалить лист и его содержимое. В проекте должен остаться хотя бы один лист.",
        {**updated,"sheet":STRING},(*updated,"sheet"),store.delete_sheet,destructive=True)
    add("save_schematic_file","Записать переносимый файл .pcbsch. Если path опущен, используется связанный файл.",
        {**updated,"path":STRING,"overwrite":BOOLEAN},updated,store.save_file)
    add("open_schematic_file","Открыть .pcbsch с листами и эскизом. Для нового проекта все карточки файла должны быть в общей библиотеке.",
        {"path":STRING},("path",),store.open_file)
    add("get_sketch","Читать эскиз, сохранённый внутри проекта или импортированный из .pcbsch. Для отправленных эскизов используйте общую очередь.",
        {**project,"include_strokes":BOOLEAN},project,get_sketch,True)
    add("set_sketch","Заменить эскиз, сохраняемый в проекте, с его собственной ревизией. В очередь не отправляет.",
        {**updated,"strokes":{"type":"array","items":OBJECT}},(*updated,"strokes"),store.save_sketch)
    add("render_sketch","Получить эскиз из проекта как PNG и локальный файл.",updated,project,image)
    add("wait_sketch","Подождать изменения сохранённого в проекте эскиза через set_sketch до 15 секунд.",
        {**project,"after_revision":INTEGER,"timeout_ms":INTEGER},(*project,"after_revision"),wait_sketch,True)
    add("get_schematic_ink_settings","Получить толщину пера и запомненное положение окон эскиза и правки схемы.",
        {},(),store.ink_settings,True)
    add("set_schematic_ink_settings","Сохранить толщину пера, размер и положение окон эскиза и правки схемы.",
        INK_SETTINGS_FIELDS,(),store.set_ink_settings)
    position = {"type":"number","description":"Координата отметки в мм от левого верхнего угла листа."}
    strokes = {"type":"array","items":OBJECT,"description":"Штрихи в поле рисунка 1200×800."}
    correction = {"correction_id":STRING}
    add("submit_schematic_correction","Поставить в очередь правку со штрихами, текстом или изображениями на указанном листе.",
        {**updated,"sheet":STRING,"x":position,"y":position,"strokes":strokes,"texts":TEXTS_SCHEMA,"images":IMAGES_SCHEMA,
         "submission_id":STRING},
        (*updated,"sheet","x","y","strokes"),store.submit_correction)
    add("submit_schematic_sketch","Поставить эскиз со штрихами, текстом или изображениями в очередь для указанной ревизии схемы.",
        {**updated,"strokes":strokes,"texts":TEXTS_SCHEMA,"images":IMAGES_SCHEMA,"submission_id":STRING},
        (*updated,"strokes"),store.submit_sketch)
    add("list_schematic_corrections","Очередь эскизов и правок после after_sequence. По умолчанию видны необработанные рисунки.",
        {**project,"status":STRING,"after_sequence":INTEGER,"limit":INTEGER},project,store.corrections,True)
    add("wait_schematic_correction","Подождать до 15 секунд эскиз или правку в статусе queued или received после after_sequence.",
        {**project,"after_sequence":INTEGER,"timeout_ms":INTEGER},project,wait_correction,True)
    add("get_schematic_correction","Получить итоговый PNG. include_image_data=true добавляет исходные PNG вставок в images.",
        {**correction,"include_image_data":BOOLEAN},correction,lambda **args:drawing_result(store,**args))
    add("apply_schematic_correction","Сохранить проверенный документ исходной ревизии и удалить рисунок из очереди.",
        {**correction,"expected_revision":INTEGER,"design":design,"result":STRING},
        (*correction,"expected_revision","design"),store.apply_correction)
    add("apply_schematic_corrections","Одной записью сохранить документ и закрыть несколько рисунков одного проекта и ревизии.",
        {"correction_ids":{"type":"array","items":STRING,"minItems":1,"maxItems":100,"uniqueItems":True},
         "expected_revision":INTEGER,"design":design,"result":STRING},
        ("correction_ids","expected_revision","design"),store.apply_corrections)
    add("clarify_schematic_correction","Отметить, что рисунок требует уточнения, например при смене ревизии схемы.",
        correction,correction,store.clarify_correction)
    add("render_schematic","Получить точный векторный SVG-лист и его путь.",
        {**project,"sheet":STRING,"monochrome":BOOLEAN},project,view)
    add("export_schematic_print","Подготовить переносимую векторную форму. open_dialog открывает системное окно принтера Windows.",
        {**project,"sheet":STRING,"format":STRING,"orientation":STRING,"stamp":STRING,"monochrome":BOOLEAN,"open_dialog":BOOLEAN},
        project,lambda **args: export_print(store,**args))
    add("export_pcb_netlist","Подготовить версионированный JSON с посадочными местами и соединениями. Геометрия платы ещё не задаётся.",
        updated,updated,store.export_board)
    add("list_schematic_events","Журнал. archived=true читает файл старых событий. before и next_before служат для постраничного чтения.",
        {"limit":INTEGER,"before":INTEGER,"archived":BOOLEAN},(),store.events,True)
    return tools
