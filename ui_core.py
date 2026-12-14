"""Ядро Desktop-клиента: сеть (в фоновых потоках), форматирование, диалоги, универсальная таблица."""
import os
import re
import tempfile
from datetime import datetime
from decimal import Decimal

import httpx
from PySide6.QtCore import QDate, QObject, QRunnable, Qt, QThreadPool, Signal, Slot
from PySide6.QtGui import QBrush, QColor, QGuiApplication
from PySide6.QtWidgets import *

from ui_text import NETWORK_DOWN
from ui_theme import PALETTES

BASE_URL = os.getenv("ZIP_API", "http://127.0.0.1:8000")
http = httpx.Client(base_url=BASE_URL, timeout=httpx.Timeout(20, connect=4), trust_env=False)


class State:
    """Глобальное состояние окна: текущая палитра и ссылка на главное окно (для сообщений об ошибках)."""
    palette = PALETTES["light"]
    win = None


STATE = State()


class ApiError(Exception):
    def __init__(self, message, status=0):
        super().__init__(message)
        self.status = status


class UiError(Exception):
    """Ошибка ввода пользователя (показывается как предупреждение, без обращения к серверу)."""


# ---------------------------------------------------------------------------- сеть
def req(method, url, **kw):
    try:
        r = http.request(method, url, **kw)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        raise ApiError(NETWORK_DOWN)
    except httpx.TimeoutException:
        raise ApiError("Сервер не ответил за отведённое время. Операция могла не выполниться — проверьте журнал и повторите попытку.")
    except httpx.HTTPError as e:
        raise ApiError(f"Ошибка соединения с сервером: {e}")
    if r.status_code >= 400:
        try:
            detail = r.json()["detail"]
        except Exception:
            detail = r.text[:300] or f"HTTP {r.status_code}"
        if isinstance(detail, list):
            detail = "; ".join(map(str, detail))
        if r.status_code == 401 and "Authorization" in http.headers:
            detail = "Сессия истекла. Войдите в систему заново."
        elif r.status_code == 403 and detail == "Недостаточно прав":
            detail = "Недостаточно прав для этого действия."
        elif r.status_code >= 500:
            detail = f"Внутренняя ошибка сервера ({r.status_code}). Подробности: {detail}"
        raise ApiError(str(detail), r.status_code)
    return r


get = lambda url, **kw: req("GET", url, **kw).json()
post = lambda url, body=None: req("POST", url, json=body or {}).json()
patch = lambda url, body: req("PATCH", url, json=body).json()
put = lambda url, body: req("PUT", url, json=body).json()
clean = lambda d: {k: v for k, v in d.items() if v not in ("", None)}

PENDING = [0]          # число выполняющихся фоновых запросов (для индикатора и тестов)
_jobs = set()


class _Bridge(QObject):
    done = Signal(object, bool, object)

    def __init__(self):
        super().__init__()
        self.done.connect(self._on_done)

    @Slot(object, bool, object)
    def _on_done(self, job, ok, payload):
        _jobs.discard(job)
        PENDING[0] -= 1
        cb = job.ok if ok else job.fail
        try:
            if cb:
                cb(payload)
            elif not ok and STATE.win:
                STATE.win.report_error(payload)
        except (ApiError, UiError) as e:  # ошибки, возникшие в обработчике результата (например, пустой выбор)
            if STATE.win:
                STATE.win.report_error(e)
        finally:
            if STATE.win:
                STATE.win.busy_changed()


_bridge = None


class _Job(QRunnable):
    def __init__(self, fn, ok, fail):
        super().__init__()
        self.fn, self.ok, self.fail = fn, ok, fail
        self.setAutoDelete(False)

    def run(self):
        try:
            result = self.fn()
        except (ApiError, UiError) as e:
            _bridge.done.emit(self, False, e)
        except Exception as e:  # любая непредвиденная ошибка в потоке не должна «потеряться»
            _bridge.done.emit(self, False, ApiError(f"Непредвиденная ошибка: {e}"))
        else:
            _bridge.done.emit(self, True, result)


def run_async(fn, ok=None, fail=None):
    """Выполняет fn в фоновом потоке; ok/fail вызываются в потоке интерфейса."""
    global _bridge
    if _bridge is None:
        _bridge = _Bridge()
    job = _Job(fn, ok, fail)
    _jobs.add(job)
    PENDING[0] += 1
    if STATE.win:
        STATE.win.busy_changed()
    QThreadPool.globalInstance().start(job)


def save_bytes_atomic(path, content: bytes):
    """Файл появляется на диске только целиком: пишем во временный и переименовываем."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), suffix=".part")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


# ---------------------------------------------------------------------------- форматирование (ru_RU)
NBSP = "\u00a0"


def n(v):
    """Количество: «1 234,5», без хвостовых нулей."""
    if v is None or v == "":
        return ""
    s = f"{Decimal(str(v)).normalize():f}"
    ip, _, fp = s.partition(".")
    neg = ip.startswith("-")
    ip = f"{int(ip.lstrip('-') or 0):,}".replace(",", NBSP)
    return ("-" if neg else "") + ip + ("," + fp if fp else "")


def money(v):
    if v is None or v == "":
        return ""
    return f"{Decimal(str(v)):,.2f}".replace(",", NBSP).replace(".", ",")


def qty_unit(v, unit):
    return f"{n(v)} {unit}" if unit else n(v)


def fdt(v):
    if not v:
        return ""
    try:
        d = datetime.fromisoformat(str(v))
    except ValueError:
        return str(v)
    return d.strftime("%d.%m.%Y %H:%M") if "T" in str(v) or " " in str(v) else d.strftime("%d.%m.%Y")


def yes_no(v):
    return "Да" if v else "Нет"


_num_re = re.compile(r"^-?\d+([.,]\d+)?$")
_date_re = re.compile(r"^(\d{2})\.(\d{2})\.(\d{4})(?: (\d{2}):(\d{2}))?$")


def sort_key(text: str):
    t = text.replace(NBSP, "").replace(" ", "").replace("₽", "")
    if _num_re.match(t):
        return (0, float(t.replace(",", ".")))
    m = _date_re.match(text.strip())
    if m:
        d, mo, y, h, mi = (int(x or 0) for x in m.groups())
        return (1, float(y * 100000000 + mo * 1000000 + d * 10000 + h * 100 + mi))
    return (2, text.casefold())


class SortItem(QTableWidgetItem):
    """Элемент таблицы с «человеческой» сортировкой: числа — по значению, даты — по времени."""

    def __lt__(self, other):
        return sort_key(self.text()) < sort_key(other.text())


# ---------------------------------------------------------------------------- справочники для списков выбора
class Cache:
    URLS = {"materials": "/materials", "locations": "/locations", "categories": "/categories", "units": "/units",
            "warehouses": "/warehouses"}

    def __init__(self):
        self.data, self.gen = {}, 0

    def get(self, name):
        if name not in self.data:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                self.data[name] = get(self.URLS[name])
            finally:
                QApplication.restoreOverrideCursor()
        return self.data[name]

    def invalidate(self):
        self.data.clear()
        self.gen += 1
        gen = self.gen
        for name in self.URLS:
            run_async(lambda u=self.URLS[name]: get(u), ok=lambda r, nm=name: self.data.__setitem__(nm, r) if gen == self.gen else None,
                      fail=lambda e: None)


CACHE = Cache()


def mat_choices(active=True):
    return {f"{m['code']} · {m['name']} ({m['unit']})": m["id"] for m in CACHE.get("materials") if m["is_active"] or not active}


def mat_meta():
    """id материала → (единица измерения, допускаются ли дробные количества)."""
    return {m["id"]: (m["unit"], m["allow_fraction"]) for m in CACHE.get("materials")}


def loc_choices(kind, active=True):
    return {x["path"]: x["id"] for x in CACHE.get("locations") if x["kind"] == kind and (x["is_active"] or not active)}


def cat_choices():
    return {c["name"]: c["id"] for c in CACHE.get("categories")}


def unit_choices():
    return {u["name"]: u["id"] for u in CACHE.get("units")}


def wh_choices():
    return {w["name"]: w["id"] for w in CACHE.get("warehouses") if w["is_active"]}


# ---------------------------------------------------------------------------- сообщения
def _box(parent, icon, title, text, buttons):
    b = QMessageBox(parent or STATE.win)
    b.setIcon(icon); b.setWindowTitle(title); b.setText(text); b.setTextInteractionFlags(Qt.TextSelectableByMouse)
    out = {}
    for label, role, default, kind in buttons:
        btn = b.addButton(label, role)
        out[label] = btn
        if kind:
            btn.setProperty("kind", kind)
        if default:
            b.setDefaultButton(btn)
    b.exec()
    return b.clickedButton(), out


def info(parent, text, title="Готово"):
    _box(parent, QMessageBox.Information, title, text, [("OK", QMessageBox.AcceptRole, True, "primary")])


def warn(parent, text, title="Не удалось выполнить"):
    _box(parent, QMessageBox.Warning, title, text, [("Закрыть", QMessageBox.AcceptRole, True, None)])


def confirm(parent, text, danger=False, yes="Да, выполнить", title="Подтверждение"):
    clicked, btns = _box(parent, QMessageBox.Warning if danger else QMessageBox.Question, title, text,
                         [(yes, QMessageBox.YesRole, False, "danger" if danger else "primary"), ("Отмена", QMessageBox.RejectRole, True, None)])
    return clicked is btns[yes]


# ---------------------------------------------------------------------------- формы
def fit(d, w, h):
    scr = QGuiApplication.primaryScreen().availableGeometry()
    d.resize(min(w, int(scr.width() * .92)), min(h, int(scr.height() * .9)))


def make_widget(kind, default=None):
    """kind: 't' | 'pass' | 'num' | 'num0' | 'qty' | 'int' | 'date' | 'check' | {подпись: значение}"""
    if isinstance(kind, dict):
        x = QComboBox()
        for k, v in kind.items():
            x.addItem(k, v)
        if len(kind) > 6:  # длинные списки — с поиском по любой части текста
            x.setEditable(True); x.setInsertPolicy(QComboBox.NoInsert)
            x.completer().setFilterMode(Qt.MatchContains); x.completer().setCaseSensitivity(Qt.CaseInsensitive)
            x.lineEdit().setPlaceholderText("начните вводить код или название…")
            x.currentIndexChanged.connect(lambda _=0, cb=x: cb.lineEdit().setCursorPosition(0))
        x.setMinimumContentsLength(24)
        if default is not None and x.findData(default) >= 0:
            x.setCurrentIndex(x.findData(default))
        elif default is None and x.count():
            x.setCurrentIndex(0)
        if x.isEditable():
            x.lineEdit().setCursorPosition(0)
        return x
    if kind in ("num", "num0", "qty"):
        x = QDoubleSpinBox(); x.setDecimals(3); x.setRange(0, 1e9); x.setGroupSeparatorShown(True)
        x.setValue(float(default) if default is not None else (1 if kind in ("num", "qty") else 0))
        x.setAlignment(Qt.AlignRight); x.setMinimumWidth(130)
        return x
    if kind == "int":
        x = QSpinBox(); x.setRange(0, 36500); x.setSpecialValueText("не указан"); x.setValue(int(default or 0))
        return x
    if kind == "date":
        x = QDateEdit(); x.setCalendarPopup(True); x.setDisplayFormat("dd.MM.yyyy")
        x.setMinimumDate(QDate(2000, 1, 1)); x.setSpecialValueText("не указана")
        x.setDate(QDate.fromString(default, "yyyy-MM-dd") if default else x.minimumDate())
        return x
    if kind == "check":
        x = QCheckBox(); x.setChecked(bool(default)); return x
    x = QLineEdit(str(default) if default not in (None, "") else "")
    if kind == "pass":
        x.setEchoMode(QLineEdit.Password)
    return x


def value(x):
    if isinstance(x, QComboBox):
        if x.isEditable():  # введённый текст должен совпадать с пунктом списка
            i = x.findText(x.currentText())
            if i < 0:
                raise UiError("Выберите значение из выпадающего списка (введённого текста в нём нет).")
            return x.itemData(i)
        return x.currentData()
    if isinstance(x, QDoubleSpinBox):
        return round(x.value(), 3)
    if isinstance(x, QSpinBox):
        return x.value() or None
    if isinstance(x, QDateEdit):
        return None if x.date() == x.minimumDate() else x.date().toString("yyyy-MM-dd")
    if isinstance(x, QCheckBox):
        return x.isChecked()
    return x.text().strip()


def _required(label):
    return label.rstrip().endswith("*")


def _plain(label):
    return label.rstrip().rstrip("*").rstrip()


def check_value(label, kind, v):
    """Проверка обязательного поля; возвращает текст ошибки или None."""
    if not _required(label):
        return None
    if v in (None, "") or (kind in ("num", "qty") and not v):
        return f"Заполните поле «{_plain(label)}»."
    return None


def ask(parent, title, fields, hint=None, ok_text="Сохранить"):
    """fields: (ключ, подпись[*], вид[, значение по умолчанию]). Подпись со звёздочкой — обязательное поле."""
    d = QDialog(parent or STATE.win); d.setWindowTitle(title); d.setMinimumWidth(460)
    lay = QVBoxLayout(d); form = QFormLayout(); form.setLabelAlignment(Qt.AlignRight); w = {}
    if hint:
        h = QLabel(hint); h.setObjectName("Muted"); h.setWordWrap(True); lay.addWidget(h)
    lay.addLayout(form)
    for key, label, kind, *default in fields:
        w[key] = make_widget(kind, default[0] if default else None)
        form.addRow(label, w[key])
    err = QLabel(""); err.setObjectName("Banner"); err.setWordWrap(True); err.hide(); lay.addWidget(err)
    bb = QDialogButtonBox(); ok = bb.addButton(ok_text, QDialogButtonBox.AcceptRole); ok.setProperty("kind", "primary")
    bb.addButton("Отмена", QDialogButtonBox.RejectRole); lay.addWidget(bb)
    result = {}

    def try_accept():
        try:
            vals = {k: value(x) for k, x in w.items()}
            for key, label, kind, *_ in fields:
                msg = check_value(label, kind, vals[key])
                if msg:
                    raise UiError(msg)
        except UiError as e:
            err.setText(str(e)); err.show(); return
        result.update(vals); d.accept()
    bb.accepted.connect(try_accept); bb.rejected.connect(d.reject)
    return dict(result) if d.exec() and result else None


def lines_dialog(parent, title, header, cols, hint=None, ok_text="Провести"):
    """Документ: шапка + таблица строк. cols: (ключ, заголовок[*], вид[, по умолчанию]). Возвращает (шапка, строки)."""
    d = QDialog(parent or STATE.win); d.setWindowTitle(title); fit(d, 1050, 600); lay = QVBoxLayout(d)
    if hint:
        h = QLabel(hint); h.setObjectName("Muted"); h.setWordWrap(True); lay.addWidget(h)
    form = QFormLayout(); lay.addLayout(form); hw = {}
    for key, label, kind, *default in header:
        hw[key] = make_widget(kind, default[0] if default else None); form.addRow(label, hw[key])
    t = QTableWidget(0, len(cols)); t.setHorizontalHeaderLabels([_plain(c[1]) + (" *" if _required(c[1]) else "") for c in cols])
    hh = t.horizontalHeader(); t.verticalHeader().setDefaultSectionSize(40); lay.addWidget(t)
    for i, c in enumerate(cols):          # столбцы выбора (материал, место) растягиваются, числовые — фиксированной ширины
        hh.setSectionResizeMode(i, QHeaderView.Stretch if isinstance(c[2], dict) else QHeaderView.Fixed)
        if not isinstance(c[2], dict):
            t.setColumnWidth(i, 170)
    meta = mat_meta() if any(c[0] == "material_id" for c in cols) else {}
    mat_col = next((i for i, c in enumerate(cols) if c[0] == "material_id"), None)

    def sync_unit(row):  # единица измерения и допустимая точность по выбранному материалу
        combo = t.cellWidget(row, mat_col)
        for c, col in enumerate(cols):
            if col[2] in ("qty", "num"):
                sp = t.cellWidget(row, c)
                try:
                    unit, frac = meta.get(value(combo), ("", True))
                except UiError:
                    continue
                sp.setSuffix(f" {unit}" if unit else ""); sp.setDecimals(3 if frac else 0)

    def add_row():
        r = t.rowCount(); t.insertRow(r)
        for c, (key, label, kind, *default) in enumerate(cols):
            t.setCellWidget(r, c, make_widget(kind, default[0] if default else None))
        if mat_col is not None:
            t.cellWidget(r, mat_col).currentIndexChanged.connect(lambda _=0, rr=r: sync_unit(rr))
            t.cellWidget(r, mat_col).editTextChanged.connect(lambda _=0, rr=r: sync_unit(rr)) if t.cellWidget(r, mat_col).isEditable() else None
            sync_unit(r)

    def del_row():
        if t.currentRow() >= 0 and t.rowCount() > 1:
            t.removeRow(t.currentRow())
            if mat_col is not None:  # индексы строк в замыканиях сместились — пересинхронизируем
                for r in range(t.rowCount()):
                    sync_unit(r)
    bar = QHBoxLayout(); lay.addLayout(bar)
    for text, fn, tip in (("+ Добавить строку", add_row, "Добавляет ещё одну позицию в документ."),
                          ("− Удалить строку", del_row, "Удаляет выбранную строку (в документе должна остаться хотя бы одна).")):
        b = QPushButton(text); b.setToolTip(tip); b.clicked.connect(fn); bar.addWidget(b)
    err = QLabel(""); err.setObjectName("Banner"); err.setWordWrap(True); err.hide(); lay.addWidget(err)
    bb = QDialogButtonBox(); ok = bb.addButton(ok_text, QDialogButtonBox.AcceptRole); ok.setProperty("kind", "primary")
    bb.addButton("Отмена", QDialogButtonBox.RejectRole); bar.addStretch(); bar.addWidget(bb); add_row()
    result = {}

    def try_accept():
        try:
            head = {k: value(x) for k, x in hw.items()}
            for key, label, kind, *_ in header:
                msg = check_value(label, kind, head[key])
                if msg:
                    raise UiError(msg)
            rows = []
            for r in range(t.rowCount()):
                row = {c[0]: value(t.cellWidget(r, i)) for i, c in enumerate(cols)}
                for i, (key, label, kind, *_) in enumerate(cols):
                    msg = check_value(label, kind, row[key])
                    if msg:
                        raise UiError(f"Строка {r + 1}: {msg}")
                rows.append(row)
            if not rows:
                raise UiError("Добавьте хотя бы одну строку.")
        except UiError as e:
            err.setText(str(e)); err.show(); return
        result["v"] = (head, rows); d.accept()
    bb.accepted.connect(try_accept); bb.rejected.connect(d.reject)
    return result["v"] if d.exec() and "v" in result else None


def show_html(parent, title, html, w=860, h=620):
    d = QDialog(parent or STATE.win); d.setWindowTitle(title); fit(d, w, h); lay = QVBoxLayout(d)
    e = QTextBrowser(); e.setHtml(html); e.setOpenExternalLinks(False); lay.addWidget(e)
    bb = QDialogButtonBox(); c = bb.addButton("Закрыть", QDialogButtonBox.RejectRole); c.setProperty("kind", "primary")
    bb.rejected.connect(d.reject); lay.addWidget(bb); d.exec()


def html_table(headers, rows, aligns=None):
    p = STATE.palette
    th = "".join(f"<th align='left' style='padding:4px 10px;background:{p['header']}'>{h}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td style='padding:4px 10px;border-bottom:1px solid {p['border']}' "
                                    f"align='{(aligns or {}).get(i, 'left')}'>{c}</td>" for i, c in enumerate(r)) + "</tr>" for r in rows)
    return f"<table cellspacing='0' width='100%'><tr>{th}</tr>{body}</table>" if rows else "<p style='color:#667085'>— нет данных —</p>"


def html_kv(pairs):
    return "<table cellpadding='3'>" + "".join(f"<tr><td style='color:{STATE.palette['muted']}'>{k}</td><td><b>{v if v not in (None, '') else '—'}</b></td></tr>"
                                               for k, v in pairs) + "</table>"


def esc(x):
    return "" if x is None else str(x).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ---------------------------------------------------------------------------- универсальная таблица
class Act:
    """Кнопка действия под таблицей. row=True — доступна только при выбранной строке."""

    def __init__(self, text, fn, tip, roles=None, kind=None, row=False):
        self.text, self.fn, self.tip, self.roles, self.kind, self.row = text, fn, tip, roles, kind, row


class Tab(QWidget):
    PAGE_TABLE, PAGE_MESSAGE = 0, 1

    def __init__(self, win, headers, url, to_row, actions=(), mark=None, filters=(), empty="Данных пока нет.", open_fn=None,
                 hint=None):
        super().__init__()
        self.win, self.url, self.to_row, self.mark, self.filters_spec = win, url, to_row, mark, filters
        self.empty, self.open_fn, self.data, self.stale, self._ticket, self.loaded = empty, open_fn, [], True, 0, False
        lay = QVBoxLayout(self); lay.setContentsMargins(0, 8, 0, 0)
        top = QHBoxLayout(); lay.addLayout(top)
        if hint:
            h = QLabel(hint); h.setObjectName("Muted"); h.setWordWrap(True); lay.insertWidget(0, h)
        self.search = QLineEdit(); self.search.setPlaceholderText("Поиск по таблице…"); self.search.setClearButtonEnabled(True)
        self.search.setToolTip("Показывает только строки, в которых есть введённый текст (в любом столбце).")
        self.search.textChanged.connect(self.apply_filter); self.search.setMinimumWidth(260); top.addWidget(self.search)
        self.combos = []
        for label, _getter in filters:
            cb = QComboBox(); cb.setToolTip(f"Фильтр: {label.lower()}"); cb.addItem(f"{label}: все", None)
            cb.currentIndexChanged.connect(self.apply_filter); top.addWidget(cb); self.combos.append(cb)
        top.addStretch()
        self.count = QLabel(""); self.count.setObjectName("Muted"); top.addWidget(self.count)
        rb = QPushButton("Обновить"); rb.setToolTip("Загрузить актуальные данные с сервера."); rb.clicked.connect(self.reload); top.addWidget(rb)
        self.t = QTableWidget(0, len(headers)); self.t.setHorizontalHeaderLabels(headers)
        self.t.setSelectionBehavior(QAbstractItemView.SelectRows); self.t.setSelectionMode(QAbstractItemView.SingleSelection)
        self.t.setEditTriggers(QAbstractItemView.NoEditTriggers); self.t.setAlternatingRowColors(True)
        self.t.verticalHeader().hide(); self.t.verticalHeader().setDefaultSectionSize(34); self.t.setSortingEnabled(True)
        self.t.setWordWrap(False); self.t.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.t.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.t.horizontalHeader().setHighlightSections(False); self.t.setShowGrid(False)
        self.msg = QLabel(""); self.msg.setObjectName("Empty"); self.msg.setAlignment(Qt.AlignCenter); self.msg.setWordWrap(True)
        self.stack = QStackedWidget(); self.stack.addWidget(self.t); self.stack.addWidget(self.msg); lay.addWidget(self.stack, 1)
        bar = QHBoxLayout(); lay.addLayout(bar); self.buttons = []
        for a in actions:
            if a.roles and win.me["role"] not in a.roles:
                continue
            b = QPushButton(a.text); b.setToolTip(a.tip)
            if a.kind:
                b.setProperty("kind", a.kind)
            b.clicked.connect(lambda _=False, f=a.fn: win.act(lambda: f(self)))
            bar.addWidget(b); self.buttons.append((a, b))
        bar.addStretch()
        if open_fn:
            hint_l = QLabel("Двойной щелчок по строке — подробная карточка"); hint_l.setObjectName("Muted"); bar.addWidget(hint_l)
            self.t.cellDoubleClicked.connect(lambda r, c: win.act(lambda: self.open_fn(self)))
        self.t.itemSelectionChanged.connect(self.update_buttons); self.update_buttons()

    # -- загрузка
    def reload(self):
        self._ticket += 1
        ticket = self._ticket
        if not self.loaded:
            self.show_message("Загрузка данных…")
        url = self.url(self.win) if callable(self.url) else self.url
        run_async(lambda: get(url), ok=lambda d: self._fill(d, ticket), fail=lambda e: self._failed(e, ticket))

    def _failed(self, e, ticket):
        if ticket != self._ticket:
            return
        self.win.report_error(e, silent=True)
        if not self.loaded:
            self.show_message(f"Не удалось загрузить данные.\n{e}")

    def show_message(self, text):
        self.msg.setText(text); self.stack.setCurrentIndex(self.PAGE_MESSAGE)

    def _fill(self, data, ticket):
        if ticket != self._ticket:  # пришёл устаревший ответ
            return
        self.data = data.get("summary", []) if isinstance(data, dict) else data
        self.loaded, self.stale = True, False
        pal = STATE.palette["marks"]
        self.t.setUpdatesEnabled(False)
        sorting = self.t.isSortingEnabled()
        self.t.setSortingEnabled(False); self.t.setRowCount(len(self.data))
        for r, x in enumerate(self.data):
            mk = self.mark(x) if self.mark else None
            for c, v in enumerate(self.to_row(x)):
                it = SortItem("" if v is None else str(v)); it.setData(Qt.UserRole, r)
                if it.text() and sort_key(it.text())[0] == 0:        # числа выравниваем по правому краю
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                key = mk.get(c) if isinstance(mk, dict) else mk
                if key and key in pal:
                    bg, fg = pal[key]
                    if bg:
                        it.setBackground(QBrush(QColor(bg)))
                    it.setForeground(QBrush(QColor(fg)))
                self.t.setItem(r, c, it)
        for cb, (label, getter) in zip(self.combos, self.filters_spec):  # фильтры: значения из загруженных данных
            cur = cb.currentData(); vals = sorted({str(getter(x)) for x in self.data if getter(x) not in (None, "")})
            cb.blockSignals(True); cb.clear(); cb.addItem(f"{label}: все", None)
            for v in vals:
                cb.addItem(v, v)
            i = cb.findData(cur); cb.setCurrentIndex(i if i >= 0 else 0); cb.blockSignals(False)
        for c in range(self.t.columnCount()):                         # заголовки числовых столбцов — тоже справа
            vals = [self.t.item(r, c).text() for r in range(min(self.t.rowCount(), 40)) if self.t.item(r, c) and self.t.item(r, c).text()]
            if vals and all(sort_key(v)[0] == 0 for v in vals):
                self.t.horizontalHeaderItem(c).setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.t.resizeColumnsToContents()
        hdr = self.t.horizontalHeader()
        for c in range(self.t.columnCount()):  # слишком длинные тексты не растягивают столбец бесконечно
            hdr.setSectionResizeMode(c, QHeaderView.Interactive)
            self.t.setColumnWidth(c, min(max(self.t.columnWidth(c) + 12, 70), 300))
        hdr.setStretchLastSection(True)
        self.t.setSortingEnabled(sorting)  # при включении Qt сам применяет текущий порядок сортировки
        self.t.setUpdatesEnabled(True)
        self.apply_filter()

    def apply_filter(self):
        if not self.loaded:
            return
        q = self.search.text().strip().lower(); visible = 0
        picks = [(cb.currentData(), g) for cb, (_, g) in zip(self.combos, self.filters_spec)]
        for r in range(self.t.rowCount()):
            idx = self.t.item(r, 0).data(Qt.UserRole); x = self.data[idx]
            ok = all(v is None or str(g(x)) == v for v, g in picks)
            if ok and q:
                ok = any(q in (self.t.item(r, c).text().lower()) for c in range(self.t.columnCount()))
            self.t.setRowHidden(r, not ok); visible += ok
        total = len(self.data)
        self.count.setText(f"Записей: {visible}" + (f" из {total}" if visible != total else ""))
        if total == 0:
            self.show_message(self.empty)
        elif visible == 0:
            self.show_message("Ничего не найдено. Измените условия поиска или фильтры.")
        else:
            self.stack.setCurrentIndex(self.PAGE_TABLE)
        self.update_buttons()

    def update_buttons(self):
        has = self.t.currentRow() >= 0 and not self.t.isRowHidden(self.t.currentRow()) and self.stack.currentIndex() == self.PAGE_TABLE
        for a, b in self.buttons:
            b.setEnabled(has or not a.row)
            if a.row and not has:
                b.setToolTip(a.tip + "\n(Сначала выберите строку в таблице.)")
            else:
                b.setToolTip(a.tip)

    def sel(self):
        r = self.t.currentRow()
        if r < 0 or self.t.item(r, 0) is None:
            raise UiError("Выберите строку в таблице.")
        return self.data[self.t.item(r, 0).data(Qt.UserRole)]
