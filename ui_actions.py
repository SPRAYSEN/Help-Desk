"""Действия пользователя (кнопки под таблицами) и подробные карточки. Правила учёта проверяет сервер."""
from ui_core import *
from ui_text import INVENTORY_STATUS_LABELS, KIND_LABELS, REQUEST_STATUS_LABELS, ROLE_LABELS, STATUS_LABELS, TYPE_LABELS

ROLES = tuple(ROLE_LABELS)
role_choices = lambda: {label: code for code, label in ROLE_LABELS.items()}
OPEN_REQ = ("new", "partially_reserved", "reserved", "partially_issued")


def submit(method, url, body=None, done=None):
    """Отправляет изменение на сервер в фоне; после успеха обновляет все данные на экране."""
    win = STATE.win

    def ok(r):
        win.invalidate()
        if done:
            done(r)
    run_async(lambda: req(method, url, json=body if body is not None else {}).json(), ok=ok, fail=lambda e: win.report_error(e))


def toast(text):
    STATE.win.statusBar().showMessage(text, 6000)


def req_label(r):
    return f"№{r['id']} · {r['destination']} · {r['status_title']} · {r['basis']}"


def with_requests(statuses, fn, only_with_reserve=False):
    """Асинхронно загружает потребности нужных статусов и вызывает fn(список)."""
    def ok(rows):
        rows = [r for r in rows if r["status"] in statuses]
        if not rows:
            raise UiError("Подходящих потребностей нет. Сначала создайте потребность (раздел «Потребности»).")
        fn(rows)
    run_async(lambda: get("/requests"), ok=ok)


def with_card(request_id, fn):
    run_async(lambda: get(f"/requests/{request_id}"), ok=fn)


# ------------------------------------------------------------------ карточки
def material_html(c):
    low = "<span style='color:#B42318'><b> — НИЖЕ НЕСНИЖАЕМОГО ОСТАТКА</b></span>" if c["below_min"] else ""
    head = html_kv([("Код", esc(c["code"])), ("Наименование", esc(c["name"])), ("Категория", esc(c["category"])),
                    ("Единица измерения", esc(c["unit"]) + ("" if c["allow_fraction"] else " (только целые)")),
                    ("Состояние", "Активен" if c["is_active"] else "Выведен из обращения"), ("Производитель", esc(c["manufacturer"])),
                    ("Артикул / партномер", esc(c["part_number"])), ("Применимость", esc(c["applicability"])),
                    ("Условия хранения", esc(c["storage_conditions"])), ("Срок годности, дней", c["shelf_life_days"]),
                    ("Описание", esc(c["description"]))])
    nums = html_kv([("На складах", f"{n(c['on_hand'])} {c['unit']}"), ("В резерве", f"{n(c['reserved'])} {c['unit']}"),
                    ("Доступно", f"{n(c['available'])} {c['unit']}{low}"), ("Неснижаемый остаток", f"{n(c['min_stock'])} {c['unit']}"),
                    ("Средняя цена", f"{money(c['avg_cost'])} ₽"), ("Стоимость остатка", f"{money(c['amount'])} ₽")])
    out = f"<h2>{esc(c['code'])} — {esc(c['name'])}</h2>{head}<h3>Остатки</h3>{nums}"
    out += "<h3>Места хранения</h3>" + html_table(["Место", "Физически", "Резерв", "Доступно"],
                                                 [[esc(s["location"]), n(s["on_hand"]), n(s["reserved"]), n(s["available"])] for s in c["stock"]], {1: "right", 2: "right", 3: "right"})
    out += "<h3>У получателей (выдано, не закрыто)</h3>" + html_table(["Получатель", "Количество"], [[esc(s["recipient"]), n(s["quantity"])] for s in c["at_recipients"]], {1: "right"})
    out += "<h3>Резервы</h3>" + html_table(["Потребность", "Место", "Количество"], [[f"№{r['request_id']}", esc(r["location"]), n(r["quantity"])] for r in c["reservations"]], {2: "right"})
    out += "<h3>Последние операции</h3>" + html_table(["Дата", "Операция", "Количество", "Документ", "Пользователь"],
                                                      [[fdt(m["created_at"]), TYPE_LABELS.get(m["type"], m["type"]), n(m["quantity"]), m["document"], esc(m["user"])] for m in c["recent_movements"]], {2: "right"})
    return out


def show_material_card(parent, mid):
    run_async(lambda: get(f"/materials/{mid}"), ok=lambda c: show_html(parent, f"Карточка материала {c['code']}", material_html(c)))


def request_html(c):
    st = REQUEST_STATUS_LABELS.get(c["status"], c["status"])
    out = f"<h2>Потребность №{c['id']} — {st}</h2>" + html_kv([("Основание", esc(c["basis"])), ("Получатель", esc(c["destination"])), ("Автор", esc(c["author"])),
                                                              ("Создана", fdt(c["created_at"])), ("Нужно к дате", fdt(c["needed_by"])), ("Комментарий", esc(c["comment"]))])
    out += "<h3>Состав</h3>" + html_table(["Материал", "Нужно", "В резерве", "Выдано", "Осталось выдать", "Ед."],
                                          [[esc(f"{l['code']} · {l['material']}"), n(l["quantity"]), n(l["reserved"]), n(l["issued"]), n(l["outstanding"]), esc(l["unit"])] for l in c["lines"]],
                                          {1: "right", 2: "right", 3: "right", 4: "right"})
    out += "<h3>Резервы</h3>" + html_table(["Место хранения", "Количество"], [[esc(r["location"]), n(r["quantity"])] for r in c["reservations"]], {1: "right"})
    out += "<h3>Документы</h3>" + html_table(["Номер", "Дата", "Основание"], [[d["number"], fdt(d["created_at"]), esc(d["basis"])] for d in c["documents"]])
    return out


def show_request_card(parent, rid):
    run_async(lambda: get(f"/requests/{rid}"), ok=lambda c: show_html(parent, f"Потребность №{rid}", request_html(c), 900, 640))


def document_html(d):
    out = f"<h2>{d['number']} — {TYPE_LABELS.get(d['type'], d['type'])}</h2>" + html_kv([
        ("Дата", fdt(d["created_at"])), ("Основание", esc(d["basis"])), ("Поставщик", esc(d["counterparty"])),
        ("Первичный документ", esc(" ".join(filter(None, [d["basis_doc_no"], fdt(d["basis_doc_date"])])))), ("Комментарий", esc(d["comment"]))])
    out += "<h3>Операции документа</h3>" + html_table(["Операция", "Материал", "Количество", "Цена", "Сумма", "Откуда", "Куда"],
                                                      [[TYPE_LABELS.get(m["type"], m["type"]), esc(f"{m['code']} · {m['material']}"), f"{n(m['quantity'])} {esc(m['unit'])}",
                                                        money(m["unit_cost"]), money(m["amount"]), esc(m["from_location"]), esc(m["to_location"])] for m in d["movements"]], {2: "right", 3: "right", 4: "right"})
    return out


def show_document(parent, doc_id):
    run_async(lambda: get(f"/documents/{doc_id}"), ok=lambda d: show_html(parent, "Документ", document_html(d), 1000, 560))


def open_document(t):
    x = t.sel()
    show_document(t, x["document_id"] if "document_id" in x else x["id"])


def inventory_card(t):
    iid = t.sel()["id"]

    def show(inv):
        done = inv["status"] == "completed"
        out = f"<h2>Инвентаризация №{inv['id']}: {esc(inv['title'])}</h2>" + html_kv([
            ("Склад", esc(inv["warehouse"])), ("Статус", INVENTORY_STATUS_LABELS.get(inv["status"], inv["status"])), ("Начата", fdt(inv["created_at"])),
            ("Документ", inv["document"]), ("Излишки, ₽", money(inv["surplus_amount"]) if done else None), ("Недостача, ₽", money(inv["shortage_amount"]) if done else None)])
        out += "<h3>Позиции</h3>" + html_table(["Материал", "Место", "По учёту", "Фактически", "Расхождение", "Ед."],
                                               [[esc(f"{l['code']} · {l['material']}"), esc(l["location"]), n(l["expected"]), n(l["counted"]) if l["counted"] is not None else "—",
                                                 (n(l["difference"]) if l["difference"] is not None else "—"), esc(l["unit"])] for l in inv["lines"]], {2: "right", 3: "right", 4: "right"})
        show_html(t, f"Инвентаризация №{iid}", out, 1000, 640)
    run_async(lambda: get(f"/inventories/{iid}"), ok=show)


# ------------------------------------------------------------------ материалы и справочники
def material_fields(m=None):
    m = m or {}
    return [("name", "Наименование *", "t", m.get("name")), ("category_id", "Категория *", cat_choices(), m.get("category_id")),
            ("unit_id", "Единица измерения *", unit_choices(), m.get("unit_id")),
            ("min_stock", "Неснижаемый остаток", "num0", m.get("min_stock")),
            ("manufacturer", "Производитель", "t", m.get("manufacturer")), ("part_number", "Артикул / партномер", "t", m.get("part_number")),
            ("applicability", "Применимость (оборудование)", "t", m.get("applicability")),
            ("storage_conditions", "Условия хранения", "t", m.get("storage_conditions")),
            ("shelf_life_days", "Срок годности, дней", "int", m.get("shelf_life_days")), ("description", "Описание", "t", m.get("description"))]


def add_material(t):
    f = ask(t, "Новый материал", [("code", "Код *", "t")] + material_fields(), "Код должен быть уникальным и не меняется после создания.")
    if f:
        submit("POST", "/materials", clean(f), lambda r: toast(f"Материал {r['code']} добавлен"))


def edit_material(t):
    m = t.sel(); f = ask(t, f"Материал {m['code']}", material_fields(m))
    if f:
        submit("PATCH", f"/materials/{m['id']}", f, lambda r: toast(f"Материал {r['code']} сохранён"))


def toggle_material(t):
    m = t.sel()
    if m["is_active"] and not confirm(t, f"Вывести материал {m['code']} из обращения? Его нельзя будет принимать, выдавать и резервировать.", danger=True, yes="Вывести"):
        return
    submit("PATCH", f"/materials/{m['id']}", {"is_active": not m["is_active"]}, lambda r: toast("Состояние материала изменено"))


def material_card(t):
    x = t.sel()
    show_material_card(t, x["material_id"] if "material_id" in x else x["id"])  # справочник: id; остатки и сводка: material_id


def add_category(t):
    f = ask(t, "Новая категория", [("name", "Название *", "t"), ("description", "Описание", "t")])
    if f:
        submit("POST", "/categories", clean(f), lambda r: toast("Категория добавлена"))


def edit_category(t):
    c = t.sel(); f = ask(t, "Категория", [("name", "Название *", "t", c["name"]), ("description", "Описание", "t", c["description"])])
    if f:
        submit("PATCH", f"/categories/{c['id']}", f, lambda r: toast("Категория сохранена"))


def add_unit(t):
    f = ask(t, "Новая единица измерения", [("name", "Название *", "t"), ("allow_fraction", "Допускать дробные количества", "check", True)],
            "Для штучных единиц (шт., упак., компл.) дробные количества лучше запретить.")
    if f:
        submit("POST", "/units", f, lambda r: toast("Единица измерения добавлена"))


def add_warehouse(t):
    f = ask(t, "Новый склад", [("code", "Код *", "t"), ("name", "Название *", "t"), ("address", "Адрес", "t")])
    if f:
        submit("POST", "/warehouses", clean(f), lambda r: toast("Склад добавлен"))


def toggle_warehouse(t):
    w = t.sel()
    if w["is_active"] and not confirm(t, f"Отключить склад «{w['name']}»? Это возможно только если на нём нет остатков.", danger=True, yes="Отключить"):
        return
    submit("PATCH", f"/warehouses/{w['id']}", {"is_active": not w["is_active"]}, lambda r: toast("Состояние склада изменено"))


def add_location(t):
    f = ask(t, "Новое место", [("kind", "Тип *", {label: code for code, label in KIND_LABELS.items()}),
                               ("wh", "Склад (для места хранения)", {"— выберите —": None} | wh_choices()),
                               ("parent", "Родитель (стеллаж, полка…)", {"— верхний уровень —": None} | loc_choices("storage")),
                               ("code", "Код *", "t"), ("name", "Название *", "t")],
            "Место хранения создаётся внутри склада (можно вложить в стеллаж или зону). Получатель / участок — это место, куда выдаётся материал.")
    if not f:
        return
    storage = f["kind"] == "storage"
    if storage and f["parent"]:  # склад определяется по родителю
        f["wh"] = next(l["warehouse_id"] for l in CACHE.get("locations") if l["id"] == f["parent"])
    if storage and not f["wh"]:
        raise UiError("Для места хранения выберите склад или родительское место.")
    submit("POST", "/locations", clean({"warehouse_id": f["wh"] if storage else None, "parent_id": f["parent"] if storage else None,
                                        "code": f["code"], "name": f["name"], "kind": f["kind"]}), lambda r: toast(f"Место «{r['name']}» добавлено"))


def toggle_location(t):
    x = t.sel()
    if x["is_active"] and not confirm(t, f"Отключить «{x['path']}»? Это возможно только если на месте нет остатков.", danger=True, yes="Отключить"):
        return
    submit("PATCH", f"/locations/{x['id']}", {"is_active": not x["is_active"]}, lambda r: toast("Состояние места изменено"))


# ------------------------------------------------------------------ поступления, перемещения
def receipt(t):
    r = lines_dialog(t, "Новое поступление", [("to_location_id", "Место хранения *", loc_choices("storage")), ("basis", "Основание *", "t"),
                                              ("counterparty", "Поставщик", "t"), ("basis_doc_no", "№ накладной / акта", "t"), ("basis_doc_date", "Дата документа", "date")],
                     [("material_id", "Материал *", mat_choices()), ("quantity", "Количество *", "qty"), ("unit_price", "Цена за ед., ₽ *", "num", 0)],
                     "Поступление увеличивает остаток на выбранном месте. Цена за единицу — без НДС; по ней рассчитывается стоимость запасов.")
    if r:
        submit("POST", "/receipts", clean(r[0]) | {"lines": r[1]}, lambda d: info(t, f"Поступление оформлено. Документ {d['number']}."))


def transfer(t):
    r = lines_dialog(t, "Новое перемещение", [("basis", "Основание *", "t")],
                     [("material_id", "Материал *", mat_choices()), ("from_location_id", "Откуда *", loc_choices("storage")),
                      ("to_location_id", "Куда *", loc_choices("storage")), ("quantity", "Количество *", "qty")],
                     "Переместить можно только свободный остаток (за вычетом резерва).")
    if r:
        submit("POST", "/transfers", r[0] | {"lines": r[1]}, lambda d: info(t, f"Перемещение оформлено. Документ {d['number']}."))


# ------------------------------------------------------------------ потребности
def new_request(t):
    r = lines_dialog(t, "Новая потребность", [("destination_id", "Получатель / участок *", loc_choices("external")), ("basis", "Основание *", "t"),
                                              ("needed_by", "Нужно к дате", "date"), ("comment", "Комментарий", "t")],
                     [("material_id", "Материал *", mat_choices()), ("quantity", "Количество *", "qty")],
                     "Потребность — запрос на материалы. Материал при этом не резервируется и не выдаётся: это следующие шаги.", ok_text="Создать")
    if r:
        submit("POST", "/requests", clean(r[0]) | {"lines": r[1]}, lambda d: info(t, f"Потребность №{d['id']} создана."))


def request_card(t):
    show_request_card(t, t.sel()["id"])


def close_request(t):
    r = t.sel(); f = ask(t, f"Закрыть потребность №{r['id']}", [("comment", "Причина закрытия", "t")],
                         "Потребность закрывается с недовыдачей: оставшиеся резервы будут сняты. Отменить закрытие нельзя.", "Закрыть потребность")
    if f:
        submit("POST", f"/requests/{r['id']}/close", clean(f), lambda d: toast(f"Потребность №{r['id']} закрыта"))


def cancel_request(t):
    r = t.sel()
    if confirm(t, f"Отменить потребность №{r['id']}? Резервы будут сняты. Отмена возможна, только если выдачи ещё не было.", danger=True, yes="Отменить потребность"):
        submit("POST", f"/requests/{r['id']}/cancel", {}, lambda d: toast(f"Потребность №{r['id']} отменена"))


# ------------------------------------------------------------------ резервирование
def _pick_request(t, statuses, title, then, extra=(), hint=None):
    def show(rows):
        f = ask(t, title, [("request_id", "Потребность *", {req_label(r): r["id"] for r in rows})] + list(extra), hint, "Далее")
        if f:
            then(f)
    with_requests(statuses, show)


def reserve_auto(t):
    def go(f):
        submit("POST", f"/requests/{f['request_id']}/reserve", clean({"warehouse_id": f.get("warehouse_id")}),
               lambda d: info(t, f"Зарезервировано: {n(d['reserved'])}. Документ {d['number']}. Статус потребности: {REQUEST_STATUS_LABELS.get(d['status'], d['status'])}."))
    _pick_request(t, OPEN_REQ, "Резервирование автоматически", go, [("warehouse_id", "Склад", {"Все склады": None} | wh_choices())],
                  "Система сама подберёт места хранения со свободным остатком и зарезервирует недостающее количество.")


def reserve_manual(t):
    def go(f):
        def with_c(c):
            lines = {f"{l['code']} · {l['material']} (не зарезервировано {n(l['outstanding'] - l['reserved'])} {l['unit']})": l["id"] for l in c["lines"] if l["outstanding"] - l["reserved"] > 0}
            if not lines:
                raise UiError("По этой потребности резервировать нечего: всё уже зарезервировано или выдано.")
            g = ask(t, f"Резерв вручную — потребность №{c['id']}", [("request_line_id", "Строка потребности *", lines), ("location_id", "Из места *", loc_choices("storage")),
                                                                   ("quantity", "Количество *", "qty")], "Закрепляет количество за потребностью. Физический остаток не уменьшается.", "Зарезервировать")
            if g:
                submit("POST", f"/requests/{c['id']}/reserve", {"lines": [g]}, lambda d: toast(f"Зарезервировано {n(d['reserved'])}. Документ {d['number']}"))
        with_card(f["request_id"], with_c)
    _pick_request(t, OPEN_REQ, "Резерв вручную", go)


def release_selected(t):
    r = t.sel()
    if confirm(t, f"Снять резерв: потребность №{r['request_id']}, {r['material']}, {n(r['quantity'])} {r['unit']} ({r['location']})?", danger=True, yes="Снять резерв"):
        submit("POST", f"/requests/{r['request_id']}/release", {"lines": [{"reservation_id": r["id"]}]}, lambda d: toast("Резерв снят"))


def release_all(t):
    r = t.sel()
    if confirm(t, f"Снять все резервы по потребности №{r['request_id']}?", danger=True, yes="Снять все резервы"):
        submit("POST", f"/requests/{r['request_id']}/release", {}, lambda d: toast(f"Резервы по потребности №{r['request_id']} сняты"))


# ------------------------------------------------------------------ выдача, возврат, потребление
def issue_reserved(t):
    def go(f):
        submit("POST", f"/requests/{f['request_id']}/issue", {}, lambda d: info(t, f"Выдача оформлена. Документ {d['number']}. Статус потребности: {REQUEST_STATUS_LABELS.get(d['status'], d['status'])}."))
    _pick_request(t, ("reserved", "partially_reserved", "partially_issued"), "Выдача по потребности", go,
                  hint="Будет выдано всё, что зарезервировано под выбранную потребность. Материал передаётся получателю, остаток склада уменьшается.")


def issue_manual(t):
    def go(f):
        def with_c(c):
            lines = {f"{l['code']} · {l['material']} (осталось выдать {n(l['outstanding'])} {l['unit']})": l["id"] for l in c["lines"] if l["outstanding"] > 0}
            if not lines:
                raise UiError("По этой потребности всё уже выдано.")
            g = ask(t, f"Выдача вручную — потребность №{c['id']}", [("request_line_id", "Строка потребности *", lines), ("location_id", "Из места *", loc_choices("storage")),
                                                                   ("quantity", "Количество *", "qty")], "Сначала используется резерв этой потребности в выбранном месте, остальное берётся из свободного остатка.", "Выдать")
            if g:
                submit("POST", f"/requests/{c['id']}/issue", {"lines": [g]}, lambda d: info(t, f"Выдача оформлена. Документ {d['number']}."))
        with_card(f["request_id"], with_c)
    _pick_request(t, OPEN_REQ, "Выдача вручную", go)


def issue_direct(t):
    r = lines_dialog(t, "Выдача без резерва", [("to_location_id", "Получатель / участок *", loc_choices("external")), ("basis", "Основание *", "t"), ("basis_doc_no", "№ документа (наряд, заявка)", "t")],
                     [("material_id", "Материал *", mat_choices()), ("location_id", "Из места *", loc_choices("storage")), ("quantity", "Количество *", "qty")],
                     "Выдача без потребности и резерва. Выдать можно только свободный остаток.", "Выдать")
    if r:
        submit("POST", "/issues", clean(r[0]) | {"lines": r[1]}, lambda d: info(t, f"Выдача оформлена. Документ {d['number']}."))


def give_back(t):
    il = t.sel()
    f = ask(t, "Возврат на склад", [("location_id", "На место хранения *", loc_choices("storage")), ("quantity", f"Количество, {il['unit']} *", "qty", il["open"]),
                                    ("basis", "Основание *", "t", "Возврат неиспользованного материала")],
            f"{il['material']}: у получателя «{il['recipient']}» осталось {n(il['open'])} {il['unit']}.", "Вернуть")
    if f:
        submit("POST", "/returns", {"basis": f["basis"], "lines": [{"issue_line_id": il["id"], "location_id": f["location_id"], "quantity": f["quantity"]}]},
               lambda d: info(t, f"Возврат оформлен. Документ {d['number']}."))


def consume(t):
    il = t.sel()
    f = ask(t, "Фактическое потребление", [("quantity", f"Количество, {il['unit']} *", "qty", il["open"]), ("basis", "Основание *", "t", "Акт расхода материалов")],
            f"{il['material']}: у получателя «{il['recipient']}» осталось {n(il['open'])} {il['unit']}. Потреблённый материал списывается окончательно.", "Зафиксировать")
    if f and confirm(t, f"Зафиксировать потребление {n(f['quantity'])} {il['unit']}? Исправить это можно только инвентаризацией.", yes="Зафиксировать"):
        submit("POST", "/consumptions", {"basis": f["basis"], "lines": [{"issue_line_id": il["id"], "quantity": f["quantity"]}]}, lambda d: info(t, f"Потребление зафиксировано. Документ {d['number']}."))


# ------------------------------------------------------------------ инвентаризация
def new_inventory(t):
    f = ask(t, "Начать инвентаризацию", [("warehouse_id", "Склад *", wh_choices()), ("root_location_id", "Область", {"Весь склад": None} | loc_choices("storage", False)),
                                         ("title", "Название *", "t", "Плановая инвентаризация"), ("comment", "Комментарий", "t")],
            "Выбранные места будут заблокированы для любых операций, пока инвентаризация не завершена или не отменена. Для проверки части склада укажите стеллаж или зону.", "Начать")
    if f:
        if confirm(t, "Места выбранной области будут заблокированы для операций. Начать инвентаризацию?", yes="Начать"):
            submit("POST", "/inventories", clean(f), lambda d: info(t, f"Инвентаризация №{d['id']} начата. Позиций для подсчёта: {d['lines_count']}."))


def inventory_counts(t):
    iid = t.sel()["id"]

    def show(inv):
        if inv["status"] != "open":
            raise UiError("Инвентаризация уже завершена или отменена — вводить факт нельзя.")
        d = QDialog(t); d.setWindowTitle(f"Инвентаризация №{inv['id']} — ввод фактических остатков"); fit(d, 1050, 620); lay = QVBoxLayout(d)
        hint = QLabel("Введите фактическое количество по каждой позиции (0, если материала нет). Пустые строки не сохраняются; сохранить можно частично и вернуться позже.")
        hint.setObjectName("Muted"); hint.setWordWrap(True); lay.addWidget(hint)
        tb = QTableWidget(0, 6); tb.setHorizontalHeaderLabels(["Код", "Материал", "Место", "По учёту", "Ед.", "Фактически"])
        tb.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch); tb.verticalHeader().setDefaultSectionSize(36); lay.addWidget(tb); items = []

        def add(l=None):
            r = tb.rowCount(); tb.insertRow(r); e = QLineEdit(n(l["counted"]) if l and l["counted"] is not None else ""); e.setPlaceholderText("факт"); e.setAlignment(Qt.AlignRight)
            if l:
                for c, v in enumerate((l["code"], l["material"], l["location"], n(l["expected"]), l["unit"])):
                    tb.setItem(r, c, QTableWidgetItem(v))
                items.append((l["material_id"], l["location_id"], e, None, None))
            else:
                m, lc = make_widget(mat_choices(False)), make_widget(loc_choices("storage", False))
                tb.setCellWidget(r, 0, m); tb.setSpan(r, 0, 1, 2); tb.setCellWidget(r, 2, lc); tb.setItem(r, 3, QTableWidgetItem("нет в учёте"))
                items.append((None, None, e, m, lc))
            tb.setCellWidget(r, 5, e)
        for l in inv["lines"]:
            add(l)
        bar = QHBoxLayout(); lay.addLayout(bar)
        b = QPushButton("+ Найден материал, которого нет в учёте"); b.setToolTip("Добавляет строку для излишка: материал есть на месте, но в системе его там нет."); b.clicked.connect(lambda: add()); bar.addWidget(b); bar.addStretch()
        bb = QDialogButtonBox(); ok = bb.addButton("Сохранить", QDialogButtonBox.AcceptRole); ok.setProperty("kind", "primary"); bb.addButton("Отмена", QDialogButtonBox.RejectRole)
        bb.accepted.connect(d.accept); bb.rejected.connect(d.reject); bar.addWidget(bb)
        if not d.exec():
            return
        out = []
        for mid, lid, e, mw, lw in items:
            txt = e.text().strip().replace(",", ".").replace(NBSP, "").replace(" ", "")
            if txt:
                try:
                    v = float(txt)
                except ValueError:
                    raise UiError(f"Некорректное число: «{e.text()}».")
                if v < 0:
                    raise UiError("Фактическое количество не может быть отрицательным.")
                out.append({"material_id": mid or value(mw), "location_id": lid or value(lw), "counted": v})
        if not out:
            raise UiError("Не введено ни одного фактического количества.")
        submit("PUT", f"/inventories/{inv['id']}/counts", {"lines": out}, lambda r: toast(f"Сохранено позиций: {r['saved']}"))
    run_async(lambda: get(f"/inventories/{iid}"), ok=show)


def inventory_complete(t):
    i = t.sel()
    if confirm(t, f"Провести инвентаризацию №{i['id']}?\nИзлишки будут оприходованы, недостача — списана по средней стоимости. Это изменит складские остатки.", danger=True, yes="Провести инвентаризацию"):
        submit("POST", f"/inventories/{i['id']}/complete", {}, lambda r: info(t, f"Инвентаризация проведена. Документ {r['number']}.\nИзлишки: {money(r['surplus'])} ₽\nНедостача: {money(r['shortage'])} ₽"))


def inventory_cancel(t):
    i = t.sel()
    if confirm(t, f"Отменить инвентаризацию №{i['id']}? Места будут разблокированы, остатки не изменятся.", danger=True, yes="Отменить инвентаризацию"):
        submit("POST", f"/inventories/{i['id']}/cancel", {}, lambda r: toast("Инвентаризация отменена"))


# ------------------------------------------------------------------ пользователи, пароль
def add_user(t):
    f = ask(t, "Новый пользователь", [("login", "Логин *", "t"), ("password", "Пароль (не короче 8 символов) *", "pass"), ("full_name", "ФИО *", "t"), ("role", "Роль *", role_choices())],
            "При первом входе пользователь обязан сменить пароль.", "Создать")
    if f:
        submit("POST", "/users", f, lambda r: toast(f"Пользователь {r['login']} создан"))


def edit_user(t):
    u = t.sel()
    f = ask(t, f"Пользователь {u['login']}", [("full_name", "ФИО *", "t", u["full_name"]), ("role", "Роль *", role_choices(), u["role"]), ("is_active", "Учётная запись активна", "check", u["is_active"]),
                                              ("password", "Новый пароль (пусто — не менять)", "pass")], "Если задать новый пароль, пользователь обязан сменить его при следующем входе.")
    if f:
        submit("PATCH", f"/users/{u['id']}", clean(f) | {"is_active": f["is_active"]}, lambda r: toast("Пользователь сохранён"))


def change_password(parent):
    f = ask(parent, "Смена пароля", [("old_password", "Текущий пароль *", "pass"), ("new_password", "Новый пароль (не короче 8 символов) *", "pass")], ok_text="Сменить пароль")
    return f


# ------------------------------------------------------------------ Excel
def export_excel(parent, url, default_name):
    """Скачивает отчёт в фоне и сохраняет файл целиком; при ошибке файл не создаётся."""
    base = os.path.join(os.path.expanduser("~"), default_name)
    path, _ = QFileDialog.getSaveFileName(parent, "Сохранить отчёт в Excel", base, "Excel (*.xlsx)")
    if not path:
        return
    if not path.lower().endswith(".xlsx"):
        path += ".xlsx"

    def work():
        r = req("GET", url)
        if "spreadsheetml" not in r.headers.get("content-type", "") or len(r.content) < 200:
            raise ApiError("Сервер вернул не Excel-файл. Файл не сохранён.")
        try:
            save_bytes_atomic(path, r.content)
        except OSError as e:
            raise ApiError(f"Не удалось записать файл: {e}. Закройте файл в Excel, если он открыт, или выберите другую папку.")
        return path
    run_async(work, ok=lambda p: info(parent, f"Отчёт сохранён:\n{p}"), fail=lambda e: warn(parent, f"Файл не создан.\n{e}", "Ошибка выгрузки"))
