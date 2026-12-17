"""Настольный клиент «Учёт материалов ЗИП» (PySide6).

Все вычисления и проверки правил учёта выполняет сервер (api.py / stock.py); клиент показывает данные,
собирает документы и переводит внутренние значения (роли, статусы, типы операций) на русский язык.
Сетевые запросы выполняются в фоновых потоках — окно не «замирает» при медленном ответе сервера.

Запуск: python desktop.py   (адрес сервера — переменная окружения ZIP_API, по умолчанию http://127.0.0.1:8000)
"""
import sys
from datetime import datetime

from PySide6.QtCore import QEventLoop, QLocale, QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import *

from ui_actions import *
from ui_core import BASE_URL, Act as A, CACHE, PENDING, STATE, Tab, http
from ui_text import APP_TITLE, HELP_HTML, INVENTORY_STATUS_LABELS, KIND_LABELS, REQUEST_STATUS_LABELS, ROLE_LABELS, STATUS_MARKS, TYPE_LABELS
from ui_theme import PALETTES, stylesheet

STAFF = {"admin", "stockkeeper"}
ALL = set(ROLE_LABELS)
FIN = STAFF | {"accountant"}
REQ = STAFF | {"requester"}
status_mark = lambda col: (lambda x: {col: STATUS_MARKS.get(x["status"])})


# ---------------------------------------------------------------------------- страницы
class Page(QWidget):
    def __init__(self, win, title, description):
        super().__init__()
        self.win = win
        self.lay = QVBoxLayout(self); self.lay.setContentsMargins(22, 16, 22, 12)
        t = QLabel(title); t.setObjectName("PageTitle"); self.lay.addWidget(t)
        if description:
            d = QLabel(description); d.setObjectName("Muted"); d.setWordWrap(True); self.lay.addWidget(d)

    def invalidate(self): pass
    def activate(self): pass


class TabsPage(Page):
    """Страница с таблицами (вложенные вкладки показываются, только если их больше одной)."""

    def __init__(self, win, title, description, tabs):
        super().__init__(win, title, description)
        self.tw = QTabWidget(); self.lay.addWidget(self.tw, 1); self.tabs = []
        for label, roles, factory in tabs:
            if roles is None or win.me["role"] in roles:
                tab = factory(win); self.tw.addTab(tab, label); self.tabs.append(tab)
        self.tw.tabBar().setVisible(self.tw.count() > 1)
        self.tw.currentChanged.connect(lambda _: self.activate())

    def invalidate(self):
        for t in self.tabs:
            t.stale = True

    def activate(self):
        t = self.tw.currentWidget()
        if t is not None and t.stale:
            t.reload()


# ---- таблицы разделов
def materials_tab(win):
    return Tab(win, ["Код", "Наименование", "Категория", "Ед.", "Производитель", "Артикул", "Неснижаемый остаток", "Средняя цена, ₽", "Состояние"], "/materials",
               lambda x: (x["code"], x["name"], x["category"], x["unit"], x["manufacturer"], x["part_number"], n(x["min_stock"]), money(x["avg_cost"]),
                          "Активен" if x["is_active"] else "Выведен из обращения"),
               [A("Добавить материал", add_material, "Создаёт новую позицию справочника материалов.", STAFF, "primary"),
                A("Изменить", edit_material, "Редактирует реквизиты выбранного материала (код изменить нельзя).", STAFF, row=True),
                A("Карточка", material_card, "Показывает остатки, резервы, выдачи и последние операции по материалу.", row=True),
                A("Вывести из обращения / вернуть", toggle_material, "Скрывает материал от новых операций. Возможно, только если остатков и резервов нет.", STAFF, "danger", True)],
               mark=lambda x: None if x["is_active"] else "muted",
               filters=[("Категория", lambda x: x["category"]), ("Состояние", lambda x: "Активен" if x["is_active"] else "Выведен из обращения")],
               empty="В справочнике пока нет материалов. Нажмите «Добавить материал», чтобы создать первый.", open_fn=material_card)


def categories_tab(win):
    return Tab(win, ["Название", "Описание"], "/categories", lambda x: (x["name"], x["description"]),
               [A("Добавить категорию", add_category, "Создаёт категорию для группировки материалов.", None, "primary"),
                A("Изменить", edit_category, "Переименовывает категорию или меняет описание.", None, row=True)], empty="Категорий пока нет.")


def units_tab(win):
    return Tab(win, ["Единица измерения", "Дробные количества"], "/units", lambda x: (x["name"], "Допускаются" if x["allow_fraction"] else "Только целые"),
               [A("Добавить единицу", add_unit, "Создаёт единицу измерения (штуки, метры, килограммы…).", None, "primary")], empty="Единиц измерения пока нет.")


def warehouses_tab(win):
    return Tab(win, ["Код", "Склад", "Адрес", "Состояние"], "/warehouses", lambda x: (x["code"], x["name"], x["address"], "Работает" if x["is_active"] else "Отключён"),
               [A("Добавить склад", add_warehouse, "Создаёт новый склад.", STAFF, "primary"),
                A("Отключить / включить", toggle_warehouse, "Отключает склад (только если на нём нет остатков) или возвращает его в работу.", STAFF, "danger", True)],
               mark=lambda x: None if x["is_active"] else "muted", empty="Складов пока нет. Добавьте первый склад.")


def locations_tab(win):
    return Tab(win, ["Расположение", "Код", "Тип", "Склад", "Состояние"], "/locations",
               lambda x: (x["path"], x["code"], KIND_LABELS.get(x["kind"], x["kind"]), x["warehouse"], "Работает" if x["is_active"] else "Отключено"),
               [A("Добавить место", add_location, "Создаёт зону, стеллаж, полку, ячейку или получателя (участок).", STAFF, "primary"),
                A("Отключить / включить", toggle_location, "Отключает место (только если на нём нет остатков) или возвращает в работу.", STAFF, "danger", True)],
               mark=lambda x: None if x["is_active"] else "muted", filters=[("Тип", lambda x: KIND_LABELS.get(x["kind"])), ("Склад", lambda x: x["warehouse"])],
               empty="Мест хранения пока нет. Сначала создайте склад, затем добавьте места.")


def stock_tab(win):
    return Tab(win, ["Код", "Материал", "Ед.", "Физически", "В резерве", "Доступно", "Средняя цена, ₽", "Стоимость, ₽", "Место хранения", "Состояние"], "/stock",
               lambda x: (x["code"], x["material"], x["unit"], n(x["on_hand"]), n(x["reserved"]), n(x["available"]), money(x["avg_cost"]), money(x["amount"]), x["location"],
                          "Ниже минимума" if x["below_min"] else ""),
               [A("Карточка материала", material_card, "Подробные сведения по выбранному материалу.", row=True)], mark=lambda x: "low" if x["below_min"] else None,
               filters=[("Склад", lambda x: x["location"].split(" / ")[0]), ("Категория", lambda x: x["category"]), ("Состояние", lambda x: "Ниже минимума" if x["below_min"] else "Норма")],
               empty="Остатков пока нет. Оформите поступление в разделе «Поступления».", open_fn=material_card,
               hint="Остаток по каждому месту хранения. Доступно = физически − в резерве. Красным выделены материалы, суммарный свободный остаток которых ниже неснижаемого.")


def summary_tab(win):
    state = lambda x: "Выведен" if not x["is_active"] else ("Ниже минимума" if x["below_min"] else "Норма")
    return Tab(win, ["Код", "Материал", "Категория", "Ед.", "На складах", "В резерве", "Доступно", "У получателей", "Неснижаемый", "Стоимость, ₽", "Состояние"], "/stock/summary",
               lambda x: (x["code"], x["material"], x["category"], x["unit"], n(x["on_hand"]), n(x["reserved"]), n(x["available"]), n(x["at_recipients"]), n(x["min_stock"]),
                          money(x["amount"]), state(x)),
               [A("Карточка материала", material_card, "Подробные сведения по выбранному материалу.", row=True)],
               mark=lambda x: "low" if x["below_min"] else (None if x["is_active"] else "muted"), filters=[("Категория", lambda x: x["category"]), ("Состояние", state)],
               empty="Материалов пока нет.", open_fn=material_card,
               hint="Итоги по каждому материалу по всем складам. «У получателей» — выдано и ещё не возвращено или не списано как потреблённое.")


def requests_tab(win):
    return Tab(win, ["№", "Создана", "Основание", "Получатель", "Статус", "Позиций", "Нужно к", "Автор"], "/requests",
               lambda x: (x["id"], fdt(x["created_at"]), x["basis"], x["destination"], REQUEST_STATUS_LABELS.get(x["status"], x["status"]), x["lines_count"], fdt(x["needed_by"]), x["author"]),
               [A("Создать потребность", new_request, "Оформляет запрос подразделения на материалы (одна или несколько позиций).", REQ, "primary"),
                A("Состав и ход выполнения", request_card, "Показывает позиции, резервы, выданное количество и документы по потребности.", row=True),
                A("Закрыть с недовыдачей", close_request, "Завершает потребность, даже если выдано меньше запрошенного. Резервы снимаются.", STAFF, None, True),
                A("Отменить", cancel_request, "Отменяет потребность до выдачи и снимает резервы.", REQ, "danger", True)],
               mark=status_mark(4), filters=[("Статус", lambda x: REQUEST_STATUS_LABELS.get(x["status"], x["status"])), ("Получатель", lambda x: x["destination"])],
               empty="Потребностей пока нет. Создайте первую потребность, чтобы начать работу.", open_fn=request_card)


def receipts_tab(win):
    return Tab(win, ["Документ", "Дата", "Поставщик", "№ накладной", "Дата накладной", "Основание", "Оформил"], "/documents?type=receipt&limit=1000",
               lambda x: (x["number"], fdt(x["created_at"]), x["counterparty"], x["basis_doc_no"], fdt(x["basis_doc_date"]), x["basis"], x["user"]),
               [A("Новое поступление", receipt, "Принимает материалы на склад и увеличивает остатки.", STAFF, "primary"),
                A("Открыть документ", open_document, "Показывает строки поступления с ценами и суммами.", row=True)],
               empty="Поступлений пока нет. Нажмите «Новое поступление», чтобы принять материалы на склад.", open_fn=open_document,
               filters=[("Поставщик", lambda x: x["counterparty"])])


def transfers_tab(win):
    return Tab(win, ["Документ", "Дата", "Основание", "Оформил"], "/documents?type=transfer&limit=1000", lambda x: (x["number"], fdt(x["created_at"]), x["basis"], x["user"]),
               [A("Новое перемещение", transfer, "Переносит материал между местами хранения или складами.", STAFF, "primary"),
                A("Открыть документ", open_document, "Показывает, что и откуда было перемещено.", row=True)],
               empty="Перемещений пока нет.", open_fn=open_document)


def reservations_tab(win):
    return Tab(win, ["Потребность", "Код", "Материал", "Место хранения", "Зарезервировано", "Ед."], "/reservations",
               lambda x: (f"№{x['request_id']}", x["code"], x["material"], x["location"], n(x["quantity"]), x["unit"]),
               [A("Зарезервировать автоматически", reserve_auto, "Закрепляет материал за потребностью: система сама подбирает места хранения. Физический остаток склада не уменьшается.", STAFF, "primary"),
                A("Зарезервировать вручную", reserve_manual, "Закрепляет указанное количество за выбранной потребностью с конкретного места. Физический остаток не уменьшается.", STAFF),
                A("Снять выбранный резерв", release_selected, "Освобождает выбранный резерв: материал снова становится доступным другим.", STAFF, "danger", True),
                A("Снять все резервы потребности", release_all, "Освобождает все резервы той потребности, к которой относится выбранная строка.", STAFF, "danger", True)],
               filters=[("Место", lambda x: x["location"].split(" / ")[0])],
               empty="Активных резервов нет. Зарезервируйте материал под потребность, чтобы он не ушёл другим получателям.",
               hint="Резерв закрепляет материал за потребностью: он остаётся на складе, но выдать его другим нельзя.")


def issues_tab(all_):
    def make(win):
        return Tab(win, ["Документ", "Материал", "Получатель", "Выдано", "Возвращено", "Использовано", "Осталось", "Ед.", "Цена, ₽", "Сумма, ₽", "Выдано из"],
                   "/issue_lines?all=true" if all_ else "/issue_lines",
                   lambda x: (x["document"], f"{x['code']} {x['material']}", x["recipient"], n(x["quantity"]), n(x["returned"]), n(x["consumed"]), n(x["open"]), x["unit"],
                              money(x["unit_cost"]), money(x["amount"]), x["from_location"]),
                   [] if all_ else [A("Выдать по потребности", issue_reserved, "Передаёт получателю всё, что зарезервировано под выбранную потребность. Складской остаток уменьшается.", STAFF, "primary"),
                                    A("Выдать вручную по потребности", issue_manual, "Выдаёт указанное количество по строке потребности (сначала используется резерв).", STAFF),
                                    A("Выдать без резерва", issue_direct, "Передаёт материал получателю без потребности — только из свободного остатка. Складской остаток уменьшается.", STAFF),
                                    A("Вернуть", give_back, "Возвращает неиспользованное количество материала на выбранное место хранения.", STAFF, None, True),
                                    A("Потребление", consume, "Фиксирует фактическое использование ранее выданного материала (материал списывается).", STAFF, None, True)],
                   mark=lambda x: ("warn" if x["open"] > 0 else "muted"), filters=[("Получатель", lambda x: x["recipient"])],
                   empty=("Выдач пока не было." if all_ else "Незакрытых выдач нет: у получателей не осталось невозвращённого и неизрасходованного материала. Оформите выдачу кнопкой выше."),
                   hint=None if all_ else "Здесь — выданное, что ещё не возвращено и не списано как потреблённое (жёлтым). «Осталось» — количество, которое всё ещё у получателя. Выберите строку и нажмите «Вернуть» или «Потребление».")
    return make


def inventories_tab(win):
    return Tab(win, ["№", "Склад", "Название", "Статус", "Позиций", "Посчитано", "Начата"], "/inventories",
               lambda x: (x["id"], x["warehouse"], x["title"], INVENTORY_STATUS_LABELS.get(x["status"], x["status"]), x["lines_count"], x["counted_count"], fdt(x["created_at"])),
               [A("Начать инвентаризацию", new_inventory, "Блокирует выбранные места и фиксирует учётные остатки для пересчёта.", STAFF, "primary"),
                A("Ввести фактические остатки", inventory_counts, "Открывает таблицу для ввода пересчитанного количества. Можно сохранять частями.", STAFF, None, True),
                A("Провести", inventory_complete, "Оприходует излишки и списывает недостачу по средней стоимости, затем разблокирует места.", STAFF, "danger", True),
                A("Отменить", inventory_cancel, "Отменяет инвентаризацию без изменения остатков и разблокирует места.", STAFF, "danger", True),
                A("Акт в Excel", lambda t: export_excel(t, f"/reports/inventory/{t.sel()['id']}.xlsx", f"Инвентаризация_{t.sel()['id']}.xlsx"),
                  "Сохраняет сличительную ведомость в Excel.", FIN, None, True)],
               mark=status_mark(3), filters=[("Статус", lambda x: INVENTORY_STATUS_LABELS.get(x["status"], x["status"]))],
               empty="Инвентаризаций пока не было. Нажмите «Начать инвентаризацию», чтобы сверить фактические остатки с учётными.", open_fn=inventory_card)


def journal_tab(win):
    kinds = {"receipt": "ok", "return": "ok", "inventory_surplus": "ok", "issue": "info", "consumption": "info", "inventory_shortage": "danger", "reserve": "warn", "unreserve": "muted"}
    return Tab(win, ["Дата и время", "Операция", "Документ", "Материал", "Количество", "Ед.", "Цена, ₽", "Сумма, ₽", "Откуда", "Куда", "Основание", "Пользователь"], "/movements?limit=2000",
               lambda x: (fdt(x["created_at"]), TYPE_LABELS.get(x["type"], x["type"]), x["document"], f"{x['code']} {x['material']}", n(x["quantity"]), x["unit"], money(x["unit_cost"]),
                          money(x["amount"]), x["from_location"], x["to_location"], x["basis"], x["user"]),
               [A("Открыть документ", open_document, "Показывает все операции документа, к которому относится строка.", row=True)],
               mark=lambda x: {1: kinds.get(x["type"])},
               filters=[("Операция", lambda x: TYPE_LABELS.get(x["type"], x["type"])), ("Пользователь", lambda x: x["user"])],
               empty="Операций пока не было. Журнал заполнится после первого поступления.", open_fn=open_document,
               hint="Журнал неизменяем: каждое изменение остатков или резерва фиксируется навсегда. Показаны последние 2000 записей; полный журнал — в разделе «Отчёты».")


def users_tab(win):
    return Tab(win, ["Логин", "ФИО", "Роль", "Состояние", "Создан"], "/users",
               lambda x: (x["login"], x["full_name"], ROLE_LABELS.get(x["role"], x["role"]), "Активен" if x["is_active"] else "Отключён", fdt(x["created_at"])),
               [A("Создать пользователя", add_user, "Создаёт учётную запись и назначает роль.", None, "primary"),
                A("Изменить", edit_user, "Меняет ФИО, роль, доступ или сбрасывает пароль.", None, row=True)],
               mark=lambda x: None if x["is_active"] else "muted", filters=[("Роль", lambda x: ROLE_LABELS.get(x["role"], x["role"]))], empty="Пользователей нет.")


class ReportsPage(Page):
    def __init__(self, win):
        super().__init__(win, "Отчёты", "Выгрузка данных в Excel для бухгалтерии и руководства. Таблица ниже — предварительный просмотр годовой выписки.")
        bar = QFrame(); bar.setObjectName("Block"); h = QHBoxLayout(bar)
        h.addWidget(QLabel("Год отчёта:")); self.year = QSpinBox(); self.year.setRange(2000, 2100); self.year.setValue(datetime.now().year)
        self.year.setToolTip("Год для годовой выписки."); self.year.valueChanged.connect(lambda _: self.tab.reload()); h.addWidget(self.year)
        stamp = lambda: f"{datetime.now():%d.%m.%Y}"
        for text, tip, url, name, kind in (
                ("Годовая выписка (Excel)", "Ведомость движения материалов за год, выдача и потребление по подразделениям, журнал операций. Для бухгалтерии.",
                 lambda: f"/reports/annual.xlsx?year={self.year.value()}", lambda: f"Годовая_выписка_{self.year.value()}.xlsx", "primary"),
                ("Остатки (Excel)", "Текущие остатки по материалам и местам хранения со стоимостью.", lambda: "/reports/stock.xlsx", lambda: f"Остатки_на_{stamp()}.xlsx", None),
                ("Журнал операций (Excel)", "Полный журнал движений материалов.", lambda: "/reports/movements.xlsx", lambda: "Журнал_операций.xlsx", None),
                ("Потребности (Excel)", "Выполнение потребностей: требуется, зарезервировано, выдано, не выдано.", lambda: "/reports/requests.xlsx", lambda: "Потребности.xlsx", None)):
            b = QPushButton(text); b.setToolTip(tip)
            if kind:
                b.setProperty("kind", kind)
            b.clicked.connect(lambda _=False, u=url, nm=name: win.act(lambda: export_excel(self, u(), nm()))); h.addWidget(b)
        h.addStretch(); self.lay.addWidget(bar)
        self.tab = Tab(win, ["Код", "Материал", "Ед.", "На начало года", "Поступило", "Возвращено", "Выдано", "Излишки", "Недостача", "На конец года", "Сумма на конец, ₽"],
                       lambda w: f"/reports/annual?year={self.year.value()}",
                       lambda x: (x["code"], x["material"], x["unit"], n(x["opening_qty"]), n(x["receipt_qty"]), n(x["return_qty"]), n(x["issue_qty"]), n(x["surplus_qty"]),
                                  n(x["shortage_qty"]), n(x["closing_qty"]), money(x["closing_amount"])), empty="За выбранный год движения материалов не было.")
        self.lay.addWidget(self.tab, 1)

    def invalidate(self): self.tab.stale = True

    def activate(self):
        if self.tab.stale:
            self.tab.reload()


class HelpPage(Page):
    def __init__(self, win):
        super().__init__(win, "Справка", "Как пользоваться системой: основные понятия и типовые сценарии.")
        b = QTextBrowser(); b.setHtml(HELP_HTML); b.setOpenExternalLinks(False); self.lay.addWidget(b, 1)


# ---------------------------------------------------------------------------- главная панель
class Card(QFrame):
    def __init__(self, title):
        super().__init__(); self.setObjectName("Card"); l = QVBoxLayout(self); l.setSpacing(2)
        self.title = QLabel(title); self.title.setObjectName("CardTitle")
        self.val = QLabel("—"); self.val.setObjectName("CardValue"); self.sub = QLabel(""); self.sub.setObjectName("CardSub"); self.sub.setWordWrap(True)
        for w in (self.title, self.val, self.sub):
            l.addWidget(w)

    def set(self, value, sub="", alert=False):
        self.val.setText(str(value)); self.sub.setText(sub); self.val.setProperty("alert", alert)
        self.val.style().unpolish(self.val); self.val.style().polish(self.val)


def mini_table(headers, compact=()):
    t = QTableWidget(0, len(headers)); t.setHorizontalHeaderLabels(headers); t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows); t.verticalHeader().hide(); t.verticalHeader().setDefaultSectionSize(30)
    t.setAlternatingRowColors(True); t.setShowGrid(False); t.setWordWrap(False); t.setTextElideMode(Qt.ElideRight)
    t.horizontalHeader().setHighlightSections(False); t.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    t.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff); t.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    for c in range(len(headers)):  # короткие столбцы — по содержимому, текстовые делят остальную ширину (с многоточием)
        t.horizontalHeader().setSectionResizeMode(c, QHeaderView.ResizeToContents if c in compact else QHeaderView.Stretch)
    return t


def fill_mini(t, rows, marks=None):
    pal = STATE.palette["marks"]; t.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, v in enumerate(row):
            it = QTableWidgetItem("" if v is None else str(v)); it.setToolTip(it.text())
            mk = marks[r] if marks else None
            key = mk.get(c) if isinstance(mk, dict) else mk
            if key and key in pal:
                bg, fg = pal[key]
                if bg:
                    it.setBackground(QColor(bg))
                it.setForeground(QColor(fg))
            t.setItem(r, c, it)
    t.setFixedHeight(t.horizontalHeader().height() + 30 * len(rows) + 6)   # вся таблица видна, страница прокручивается целиком


class Block(QFrame):
    def __init__(self, title, table, empty_text):
        super().__init__(); self.setObjectName("Block"); l = QVBoxLayout(self)
        h = QLabel(title); h.setObjectName("BlockTitle"); l.addWidget(h); self.t = table; l.addWidget(table)
        self.empty = QLabel(empty_text); self.empty.setObjectName("Empty"); self.empty.setAlignment(Qt.AlignCenter); self.empty.setWordWrap(True); l.addWidget(self.empty)
        l.addStretch(1)  # блоки в одной строке бывают разной высоты — содержимое прижимаем к верху, а не раздвигаем

    def show_rows(self, has_rows):
        self.t.setVisible(has_rows); self.empty.setVisible(not has_rows)


class Dashboard(Page):
    def __init__(self, win):
        super().__init__(win, "Главная", "Актуальное состояние складской системы. Все показатели рассчитываются из базы данных.")
        self.stale = True
        self.banner = QLabel(""); self.banner.setObjectName("Banner"); self.banner.setWordWrap(True); self.banner.hide(); self.lay.addWidget(self.banner)
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.NoFrame); inner = QWidget(); scroll.setWidget(inner); self.lay.addWidget(scroll, 1)
        self.body = QVBoxLayout(inner); self.body.setContentsMargins(0, 8, 8, 8); self.body.setSpacing(14)
        titles = ["Активных материалов", "Складов", "Ниже неснижаемого остатка", "Активных потребностей", "Зарезервировано материалов", "Незакрытых выдач",
                  "Открытых инвентаризаций", "Стоимость складских запасов"]
        self.cards = [Card(t) for t in titles]
        self.grid = QGridLayout(); self.grid.setSpacing(12); self.body.addLayout(self.grid); self.cols = 0; self.relayout(4)
        self.t_recent = mini_table(["Дата", "Операция", "Материал", "Количество", "Откуда", "Куда", "Пользователь"], compact=(0, 3, 6))
        self.t_low = mini_table(["Код", "Материал", "Доступно", "Минимум"], compact=(0, 2, 3))
        self.t_req = mini_table(["№", "Основание", "Получатель", "Статус", "Позиций"], compact=(0, 3, 4))
        self.b_recent = Block("Последние операции", self.t_recent, "Операций пока не было.")
        self.b_low = Block("Материалы ниже неснижаемого остатка", self.t_low, "Все материалы в норме — запас не ниже минимального.")
        self.b_req = Block("Активные потребности", self.t_req, "Активных потребностей нет. Создайте первую потребность, чтобы начать работу.")
        qa = QFrame(); qa.setObjectName("Block"); qh = QHBoxLayout(qa); qt = QLabel("Быстрые действия"); qt.setObjectName("BlockTitle"); qh.addWidget(qt); qh.addSpacing(12)
        year = datetime.now().year
        quick = [("Поступление материала", lambda: receipt(win), STAFF, "Принять материалы на склад.", "primary"),
                 ("Новая потребность", lambda: new_request(win), REQ, "Оформить запрос подразделения на материалы.", None),
                 ("Перемещение", lambda: transfer(win), STAFF, "Переместить материал между местами хранения.", None),
                 ("Инвентаризация", lambda: win.go_to("inventory"), FIN, "Открыть раздел «Инвентаризация».", None),
                 ("Открыть журнал", lambda: win.go_to("journal"), FIN, "Открыть журнал операций.", None),
                 ("Годовая выписка", lambda: export_excel(win, f"/reports/annual.xlsx?year={year}", f"Годовая_выписка_{year}.xlsx"), FIN,
                  "Сохранить годовую выписку за текущий год в Excel.", None)]
        self.quick = []
        for text, fn, roles, tip, kind in quick:
            if win.me["role"] in roles:
                b = QPushButton(text); b.setToolTip(tip); b.setMinimumHeight(36); self.quick.append(b)
                if kind:
                    b.setProperty("kind", kind)
                b.clicked.connect(lambda _=False, f=fn: win.act(f)); qh.addWidget(b)
        qh.addStretch(); self.body.addWidget(qa)
        self.body.addWidget(self.b_recent)
        r2 = QHBoxLayout(); r2.setSpacing(12); r2.addWidget(self.b_low, 1); r2.addWidget(self.b_req, 1); self.body.addLayout(r2)
        self.body.addStretch()

    def relayout(self, cols):
        if cols == self.cols:
            return
        self.cols = cols
        for c in self.cards:
            self.grid.removeWidget(c)
        for i, c in enumerate(self.cards):
            self.grid.addWidget(c, i // cols, i % cols)
        for i in range(cols):
            self.grid.setColumnStretch(i, 1)

    def resizeEvent(self, e):
        self.relayout(4 if self.width() >= 1000 else 2); super().resizeEvent(e)

    def invalidate(self): self.stale = True

    def activate(self):
        if self.stale:
            run_async(lambda: get("/dashboard"), ok=self.fill, fail=self.failed)

    def failed(self, e):
        self.win.report_error(e, silent=True)
        self.banner.setText(f"Не удаётся получить данные с сервера: {e}\nПоказатели временно не отображаются.")
        self.banner.show()
        for c in self.cards:
            c.set("—", "нет данных")
        for t in (self.t_recent, self.t_low, self.t_req):
            t.setRowCount(0)

    def fill(self, d):
        self.stale = False; self.banner.hide(); s = d["stats"]
        by_unit = lambda lst: " · ".join(f"{n(x['quantity'])} {x['unit']}" for x in lst) or "нет"
        c = self.cards
        c[0].set(s["active_materials"], f"всего в справочнике: {s['materials_total']}")
        c[1].set(s["warehouses"], f"мест хранения: {s['locations']}")
        c[2].set(s["below_min"], "требуют пополнения" if s["below_min"] else "всё в норме", alert=s["below_min"] > 0)
        c[3].set(s["active_requests"], "в работе")
        c[4].set(s["reserved_positions"], by_unit(s["reserved_by_unit"]))
        if s["open_issues"] is None:
            c[5].set("—", "недоступно для вашей роли")
        else:
            c[5].set(s["open_issues"], "у получателей: " + by_unit(s["open_issues_by_unit"]))
        c[6].set(s["open_inventories"], "места заблокированы" if s["open_inventories"] else "нет открытых")
        if s["stock_value"] is None:
            c[7].set("—", "недоступно для вашей роли")
        else:
            c[7].set(f"{money(s['stock_value'])} ₽", "по средней цене")
        rm = d["recent_movements"]
        self.b_recent.setVisible(rm is not None)
        if rm is not None:
            fill_mini(self.t_recent, [(fdt(m["created_at"]), TYPE_LABELS.get(m["type"], m["type"]), f"{m['code']} {m['material']}", f"{n(m['quantity'])} {m['unit']}", m["from_location"],
                                       m["to_location"], m["user"]) for m in rm])
            self.b_recent.show_rows(bool(rm))
        fill_mini(self.t_low, [(m["code"], m["material"], f"{n(m['available'])} {m['unit']}", f"{n(m['min_stock'])} {m['unit']}") for m in d["below_min"]], ["low"] * len(d["below_min"]))
        self.b_low.show_rows(bool(d["below_min"]))
        fill_mini(self.t_req, [(r["id"], r["basis"], r["destination"], r["status_title"], r["lines_count"]) for r in d["active_requests"]],
                  [{3: STATUS_MARKS.get(r["status"])} for r in d["active_requests"]])
        self.b_req.show_rows(bool(d["active_requests"]))


# ---------------------------------------------------------------------------- список страниц
def build_pages(win):
    def tp(title, desc, *tabs):
        return lambda w: TabsPage(w, title, desc, list(tabs))
    return [
        ("home", "Главная", ALL, Dashboard),
        ("materials", "Справочник материалов", ALL, tp("Справочник материалов", "Все расходные материалы предприятия: код, единица измерения, неснижаемый остаток, реквизиты.",
                                                       ("Материалы", None, materials_tab), ("Категории", STAFF, categories_tab), ("Единицы измерения", STAFF, units_tab))),
        ("places", "Склады и места хранения", FIN, tp("Склады и места хранения", "Склады, их зоны, стеллажи, полки и ячейки, а также получатели (участки), куда выдаётся материал.",
                                                      ("Склады", None, warehouses_tab), ("Места хранения и получатели", None, locations_tab))),
        ("stock", "Складские остатки", ALL, tp("Складские остатки", "Сколько материала на складах, сколько зарезервировано и сколько доступно для выдачи.",
                                               ("По местам хранения", None, stock_tab), ("Сводка по материалам", None, summary_tab))),
        ("requests", "Потребности", ALL, tp("Потребности", "Запросы подразделений на материалы. Из потребности выполняются резервирование и выдача.", ("Потребности", None, requests_tab))),
        ("receipts", "Поступления", FIN, tp("Поступления", "Приём материалов на склад по накладным поставщиков.", ("Поступления", None, receipts_tab))),
        ("reserve", "Резервирование", STAFF, tp("Резервирование", "Закрепление материала за потребностью: остаётся на складе, но другим не выдаётся.", ("Резервы", None, reservations_tab))),
        ("issues", "Выдача и возврат", STAFF, tp("Выдача и возврат", "Передача материала получателям, возврат неиспользованного и фиксация фактического потребления.",
                                                 ("У получателей (не закрыто)", None, issues_tab(False)), ("Вся история выдач", None, issues_tab(True)))),
        ("transfers", "Перемещения", FIN, tp("Перемещения", "Перенос материалов между местами хранения и складами.", ("Перемещения", None, transfers_tab))),
        ("inventory", "Инвентаризация", FIN, tp("Инвентаризация", "Сверка фактических остатков с учётными: пересчёт, проведение расхождений, акт.", ("Инвентаризации", None, inventories_tab))),
        ("journal", "Журнал операций", FIN, tp("Журнал операций", "Полная неизменяемая история всех движений и резервов материалов.", ("Журнал", None, journal_tab))),
        ("reports", "Отчёты", FIN, ReportsPage),
        ("users", "Пользователи", {"admin"}, tp("Пользователи", "Учётные записи и роли сотрудников.", ("Пользователи", None, users_tab))),
        ("help", "Справка", ALL, HelpPage),
    ]


# ---------------------------------------------------------------------------- главное окно
class Window(QMainWindow):
    def __init__(self, me, settings=None):
        super().__init__()
        self.me, self.settings, self.logout_requested, self.connected, self.pages, self.keys = me, settings, False, True, [], []
        STATE.win = self
        self.setWindowTitle(f"{APP_TITLE} — {me['full_name']} ({ROLE_LABELS.get(me['role'], me['role'])})"); self.setMinimumSize(1000, 600)
        root = QWidget(); self.setCentralWidget(root); v = QVBoxLayout(root); v.setContentsMargins(0, 0, 0, 0); v.setSpacing(0)
        top = QFrame(); top.setObjectName("TopBar"); h = QHBoxLayout(top); h.setContentsMargins(18, 8, 18, 8)
        title = QLabel(APP_TITLE); title.setObjectName("AppTitle"); h.addWidget(title)
        self.demo = QLabel("ДЕМО-РЕЖИМ"); self.demo.setObjectName("Demo"); self.demo.setToolTip("Подключена демонстрационная база данных."); self.demo.hide(); h.addWidget(self.demo)
        h.addStretch()
        self.conn = QLabel("● Подключение…"); self.conn.setToolTip(f"Сервер: {BASE_URL}"); h.addWidget(self.conn)
        who = QLabel(f"{me['full_name']} · {ROLE_LABELS.get(me['role'], me['role'])}"); who.setToolTip("Текущий пользователь и его роль."); h.addWidget(who)
        v.addWidget(top)
        self.glow = QFrame(); self.glow.setFixedHeight(2); v.addWidget(self.glow)
        self.defs = {key: (label, roles, factory) for key, label, roles, factory in build_pages(self) if me["role"] in roles}
        self.opened = {}
        self.tabs = QTabWidget(); self.tabs.setObjectName("Workspace"); self.tabs.setTabsClosable(True); self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True); v.addWidget(self.tabs, 1)
        self.tabs.tabCloseRequested.connect(self.close_page); self.tabs.currentChanged.connect(self.on_tab)
        self.build_menu()
        self.open_page("home")
        self.statusBar().showMessage("Готово")
        QShortcut(QKeySequence(Qt.Key_F11), self, self.toggle_fullscreen)
        QShortcut(QKeySequence(Qt.Key_Escape), self, self.leave_fullscreen)
        self.apply_theme(settings.value("theme_v2", "dark") if settings else "dark", reload=False)
        self.timer = QTimer(self); self.timer.timeout.connect(self.ping); self.timer.start(10000); self.ping()
        CACHE.invalidate()

    # -- меню и рабочие вкладки
    MENU = (("Файл", ()), ("Склад", ("materials", "places", "stock")), ("Операции", ("requests", "receipts", "reserve", "issues", "transfers")),
            ("Контроль", ("inventory", "journal")), ("Отчёты", ("reports",)), ("Администрирование", ("users",)), ("Справка", ("help",)))

    def build_menu(self):
        bar = self.menuBar()
        for title, keys in self.MENU:
            keys = [k for k in keys if k in self.defs]
            if title != "Файл" and not keys:
                continue
            m = bar.addMenu(title)
            for k in keys:
                m.addAction(self.defs[k][0], lambda k=k: self.open_page(k))
            if title == "Файл":
                m.addAction("Главная", lambda: self.open_page("home"))
                m.addSeparator()
                self.theme_act = m.addAction("", self.toggle_theme)
                m.addAction("Полноэкранный режим\tF11", self.toggle_fullscreen)
                m.addAction("Сменить пароль…", lambda: self.act(self.change_password))
                m.addSeparator(); m.addAction("Выйти", self.logout)

    def open_page(self, key):
        if key not in self.defs:
            return
        if key not in self.opened:
            page = self.defs[key][2](self); page.key = key; self.opened[key] = page
            i = self.tabs.addTab(page, self.defs[key][0])
            if key == "home":  # главная вкладка не закрывается
                self.tabs.tabBar().setTabButton(i, QTabBar.RightSide, None); self.tabs.tabBar().moveTab(i, 0)
        self.tabs.setCurrentWidget(self.opened[key])

    def close_page(self, i):
        page = self.tabs.widget(i)
        if getattr(page, "key", "") != "home":
            self.tabs.removeTab(i); self.opened.pop(page.key, None); page.deleteLater()

    def on_tab(self, i):
        if i >= 0:
            self.tabs.widget(i).activate()

    def go_to(self, key):
        self.open_page(key)

    def invalidate(self):
        """После любого изменения данных: открытые вкладки помечаются устаревшими, видимая обновляется сразу."""
        CACHE.invalidate()
        for p in self.opened.values():
            p.invalidate()
        if self.tabs.currentWidget() is not None:
            self.tabs.currentWidget().activate()

    # -- ошибки и состояние
    def act(self, fn):
        try:
            fn()
        except UiError as e:
            warn(self, str(e), "Проверьте данные")
        except ApiError as e:
            self.report_error(e)

    def report_error(self, e, silent=False):
        status = getattr(e, "status", 0)
        if status == 0 and "Нет связи" in str(e):
            self.set_conn(False)
        if status == 401:
            warn(self, str(e), "Сеанс завершён"); self.logout(); return
        if isinstance(e, UiError):
            warn(self, str(e), "Проверьте данные")
        elif not silent:
            warn(self, str(e))

    def busy_changed(self):
        self.statusBar().showMessage("Выполняется запрос к серверу…" if PENDING[0] else "Готово")

    def ping(self):
        run_async(lambda: get("/health"), ok=lambda h: self.set_conn(True, h.get("demo")), fail=lambda e: self.set_conn(False))

    def set_conn(self, ok, demo=None):
        was = self.connected
        self.connected = ok
        self.conn.setText("● Сервер подключён" if ok else "● Нет связи с сервером")
        self.conn.setStyleSheet(f"color:{STATE.palette['accent'] if ok else STATE.palette['danger']};font-weight:600;")
        if demo is not None:
            self.demo.setVisible(bool(demo))
        if ok and not was:  # связь восстановилась — обновляем данные
            self.invalidate()

    # -- темы и режимы окна
    def apply_theme(self, name, reload=True):
        STATE.palette = PALETTES[name]; self.theme_name = name
        QApplication.instance().setStyleSheet(stylesheet(STATE.palette))
        self.glow.setStyleSheet(f"background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {STATE.palette['accent']}, stop:1 {STATE.palette.get('violet', STATE.palette['accent'])});")
        self.theme_act.setText("Включить тёмную тему" if name == "light" else "Включить светлую тему")
        if self.settings:
            self.settings.setValue("theme_v2", name)
        self.set_conn(self.connected)
        if reload:
            self.invalidate()

    def toggle_theme(self):
        self.apply_theme("dark" if self.theme_name == "light" else "light")

    def toggle_fullscreen(self):
        self.showMaximized() if self.isFullScreen() else self.showFullScreen()

    def leave_fullscreen(self):
        if self.isFullScreen():
            self.showMaximized()

    # -- пароль и выход
    def change_password(self):
        f = change_password(self)
        if f:
            submit("POST", "/me/password", f, lambda r: info(self, "Пароль изменён."))

    def logout(self):
        self.logout_requested = True; self.close()

    def closeEvent(self, e):
        self.timer.stop(); STATE.win = None; super().closeEvent(e)


# ---------------------------------------------------------------------------- вход
def call_modal(fn):
    """Выполняет запрос в фоне, не блокируя интерфейс, и возвращает результат (или поднимает ошибку)."""
    loop, box = QEventLoop(), {}
    run_async(fn, ok=lambda r: (box.update(r=r), loop.quit()), fail=lambda e: (box.update(e=e), loop.quit()))
    loop.exec()
    if "e" in box:
        raise box["e"]
    return box["r"]


class LoginDialog(QDialog):
    def __init__(self):
        super().__init__(); self.setWindowTitle(f"Вход — {APP_TITLE}"); self.setMinimumWidth(440); self.result_me = None
        l = QVBoxLayout(self); l.setContentsMargins(28, 24, 28, 20); l.setSpacing(10)
        t = QLabel(APP_TITLE); t.setObjectName("AppTitle"); l.addWidget(t)
        s = QLabel("Информационная система учёта, хранения и движения расходных материалов ЗИП"); s.setObjectName("Muted"); s.setWordWrap(True); l.addWidget(s)
        f = QFormLayout(); self.login = QLineEdit(); self.login.setPlaceholderText("логин"); self.pw = QLineEdit(); self.pw.setEchoMode(QLineEdit.Password); self.pw.setPlaceholderText("пароль")
        f.addRow("Логин", self.login); f.addRow("Пароль", self.pw); l.addLayout(f)
        self.err = QLabel(""); self.err.setObjectName("Banner"); self.err.setWordWrap(True); self.err.hide(); l.addWidget(self.err)
        srv = QLabel(f"Сервер: {BASE_URL}"); srv.setObjectName("Muted"); l.addWidget(srv)
        self.btn = QPushButton("Войти"); self.btn.setProperty("kind", "primary"); self.btn.setDefault(True); self.btn.clicked.connect(self.submit); l.addWidget(self.btn)
        self.pw.returnPressed.connect(self.submit); self.login.returnPressed.connect(lambda: self.pw.setFocus())

    def submit(self):
        login, pw = self.login.text().strip(), self.pw.text()
        if not login or not pw:
            self.err.setText("Введите логин и пароль."); self.err.show(); return
        self.btn.setEnabled(False); self.btn.setText("Подключение…"); self.err.hide()

        def ok(me):
            self.result_me = me; self.accept()

        def fail(e):
            self.btn.setEnabled(True); self.btn.setText("Войти"); self.err.setText(str(e)); self.err.show()
        run_async(lambda: req("POST", "/login", json={"login": login, "password": pw}).json(), ok=ok, fail=fail)


def force_password_change():
    """Пока пароль не сменён, сервер закрывает остальные разделы — меняем его до начала работы."""
    info(None, "Для продолжения работы необходимо сменить пароль.", "Смена пароля")
    while True:
        f = change_password(None)
        if not f:
            return False
        try:
            call_modal(lambda: req("POST", "/me/password", json=f).json())
            return True
        except ApiError as e:
            warn(None, str(e))


def main():
    app = QApplication(sys.argv); QLocale.setDefault(QLocale(QLocale.Russian, QLocale.Russia)); app.setApplicationName(APP_TITLE)
    f = QFont(); f.setPointSizeF(11); app.setFont(f)
    settings = QSettings("ZIP", "UchetZIP")
    STATE.palette = PALETTES[settings.value("theme", "light")]; app.setStyleSheet(stylesheet(STATE.palette))
    while True:
        http.headers.pop("Authorization", None)
        dlg = LoginDialog()
        if not dlg.exec() or not dlg.result_me:
            break
        me = dlg.result_me; http.headers["Authorization"] = "Bearer " + me["token"]
        if me.get("must_change_password") and not force_password_change():
            continue
        win = Window(me, settings); win.showMaximized()  # запуск в максимально развёрнутом окне
        app.exec()
        if not win.logout_requested:
            break
    sys.exit(0)


if __name__ == "__main__":
    main()
