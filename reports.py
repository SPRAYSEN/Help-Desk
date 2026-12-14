"""Отчёты на основе журнала движений и экспорт в Excel (OpenPyXL).

Годовая выписка (ведомость движения материалов) считается из журнала:
    остаток на конец = остаток на начало + поступило + возвращено + излишки − выдано − недостача ± перемещения
Остаток на начало = сумма проведённых до начала года операций. Потребление (списание у получателя)
в складской остаток не входит — оно показано отдельно в разрезе получателей.
"""
import io
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Optional

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session, aliased

from security import PERMS
from models import (Balance, Category, Document, InventoryCount, InventoryLine, IssueLine, Location, Material, Movement,
                    Request, RequestLine, Reservation, Unit, User, Warehouse)
from stock import OPEN_STATUSES, STOCK_TYPES, ZERO, loc_paths, money, number

TYPE_TITLES = {"receipt": "Поступление", "transfer": "Перемещение", "issue": "Выдача", "return": "Возврат",
               "consumption": "Потребление", "reserve": "Резервирование", "unreserve": "Снятие резерва",
               "inventory_surplus": "Инвентаризация: излишек", "inventory_shortage": "Инвентаризация: недостача"}
STATUS_TITLES = {"new": "Новая", "partially_reserved": "Частично зарезервирована", "reserved": "Зарезервирована",
                 "partially_issued": "Частично выдана", "issued": "Выдана", "closed": "Закрыта", "cancelled": "Отменена",
                 "open": "Открыта для инвентаризации", "completed": "Завершена"}


# ------------------------------------------------------------------ расчёт
def _scope(L, warehouse_id):
    cond = L.kind == "storage"
    return and_(cond, L.warehouse_id == warehouse_id) if warehouse_id else cond


def _flows(s: Session, warehouse_id: Optional[int], start: Optional[datetime], end: Optional[datetime]) -> dict:
    """{(material_id, type): (количество, сумма)} с учётом направления относительно области учёта
    (все склады или один склад): + если материал поступил в область, − если ушёл из неё."""
    LF, LT = aliased(Location), aliased(Location)
    sign = case((_scope(LT, warehouse_id), 1), else_=0) - case((_scope(LF, warehouse_id), 1), else_=0)
    q = (select(Movement.material_id, Movement.type, func.sum(Movement.quantity * sign), func.sum(Movement.amount * sign))
         .select_from(Movement).outerjoin(LT, LT.id == Movement.to_location_id)
         .outerjoin(LF, LF.id == Movement.from_location_id)
         .where(Movement.type.in_(STOCK_TYPES)).group_by(Movement.material_id, Movement.type))
    if start:
        q = q.where(Movement.created_at >= start)
    if end:
        q = q.where(Movement.created_at < end)
    return {(m, t): (qty or ZERO, amt or ZERO) for m, t, qty, amt in s.execute(q)}


def annual_statement(s: Session, year: int, warehouse_id: Optional[int] = None) -> dict:
    start, end = datetime(year, 1, 1), datetime(year + 1, 1, 1)
    before = _flows(s, warehouse_id, None, start)
    period = _flows(s, warehouse_id, start, end)
    mats = {m.id: (m, c, u) for m, c, u in s.execute(
        select(Material, Category.name, Unit.name).join(Category, Category.id == Material.category_id)
        .join(Unit, Unit.id == Material.unit_id))}
    ids = {m for m, _ in before} | {m for m, _ in period}
    rows = []
    for mid in sorted(ids, key=lambda i: mats[i][0].code):
        m, cat, unit = mats[mid]
        open_q = sum((before.get((mid, t), (ZERO, ZERO))[0] for t in STOCK_TYPES), ZERO)
        open_a = sum((before.get((mid, t), (ZERO, ZERO))[1] for t in STOCK_TYPES), ZERO)
        g = lambda t, i: period.get((mid, t), (ZERO, ZERO))[i]  # noqa: E731
        row = {"code": m.code, "material": m.name, "category": cat, "unit": unit,
               "opening_qty": open_q, "opening_amount": open_a,
               "receipt_qty": g("receipt", 0), "receipt_amount": g("receipt", 1),
               "return_qty": g("return", 0), "return_amount": g("return", 1),
               "surplus_qty": g("inventory_surplus", 0), "surplus_amount": g("inventory_surplus", 1),
               "issue_qty": -g("issue", 0), "issue_amount": -g("issue", 1),
               "shortage_qty": -g("inventory_shortage", 0), "shortage_amount": -g("inventory_shortage", 1),
               "transfer_qty": g("transfer", 0), "transfer_amount": g("transfer", 1)}
        row["closing_qty"] = (open_q + row["receipt_qty"] + row["return_qty"] + row["surplus_qty"]
                              - row["issue_qty"] - row["shortage_qty"] + row["transfer_qty"])
        row["closing_amount"] = (open_a + row["receipt_amount"] + row["return_amount"] + row["surplus_amount"]
                                 - row["issue_amount"] - row["shortage_amount"] + row["transfer_amount"])
        if any(v for k, v in row.items() if k not in ("code", "material", "category", "unit")):
            rows.append(row)
    return {"year": year, "warehouse_id": warehouse_id, "summary": rows,
            "recipients": recipients_rows(s, start, end)}


def recipients_rows(s: Session, start: datetime, end: datetime) -> list[dict]:
    """Выдано / возвращено / потреблено за период в разрезе получателей и материалов."""
    ext = aliased(Location)
    recipient = case((Movement.type == "issue", Movement.to_location_id), else_=Movement.from_location_id)
    q = (select(ext.name, Material.code, Material.name, Unit.name,
                func.sum(case((Movement.type == "issue", Movement.quantity), else_=0)),
                func.sum(case((Movement.type == "issue", Movement.amount), else_=0)),
                func.sum(case((Movement.type == "return", Movement.quantity), else_=0)),
                func.sum(case((Movement.type == "return", Movement.amount), else_=0)),
                func.sum(case((Movement.type == "consumption", Movement.quantity), else_=0)),
                func.sum(case((Movement.type == "consumption", Movement.amount), else_=0)))
         .select_from(Movement).join(ext, ext.id == recipient).join(Material, Material.id == Movement.material_id)
         .join(Unit, Unit.id == Material.unit_id)
         .where(Movement.type.in_(("issue", "return", "consumption")), Movement.created_at >= start,
                Movement.created_at < end)
         .group_by(ext.name, Material.code, Material.name, Unit.name).order_by(ext.name, Material.code))
    keys = ("recipient", "code", "material", "unit", "issued_qty", "issued_amount", "returned_qty", "returned_amount",
            "consumed_qty", "consumed_amount")
    return [dict(zip(keys, r)) for r in s.execute(q)]


def movements_rows(s: Session, *, material_id=None, location_id=None, type=None, document_id=None, request_id=None,
                   date_from: Optional[date] = None, date_to: Optional[date] = None, limit=500, offset=0) -> list[dict]:
    paths = loc_paths(s)
    q = (select(Movement, Document.type, Document.basis, Document.basis_doc_no, Material.code, Material.name,
                Unit.name, User.full_name)
         .join(Document, Document.id == Movement.document_id).join(Material, Material.id == Movement.material_id)
         .join(Unit, Unit.id == Material.unit_id).join(User, User.id == Movement.user_id)
         .order_by(Movement.id.desc()))
    if material_id:
        q = q.where(Movement.material_id == material_id)
    if location_id:
        q = q.where((Movement.from_location_id == location_id) | (Movement.to_location_id == location_id))
    if type:
        q = q.where(Movement.type == type)
    if document_id:
        q = q.where(Movement.document_id == document_id)
    if request_id:
        q = q.where(Movement.request_id == request_id)
    if date_from:
        q = q.where(Movement.created_at >= datetime.combine(date_from, time.min))
    if date_to:
        q = q.where(Movement.created_at < datetime.combine(date_to + timedelta(days=1), time.min))  # включительно
    if limit:
        q = q.limit(limit).offset(offset)
    out = []
    for mv, dtype, basis, doc_no, code, name, unit, user in s.execute(q):
        out.append({"id": mv.id, "created_at": mv.created_at, "type": mv.type, "type_title": TYPE_TITLES.get(mv.type, mv.type),
                    "document_id": mv.document_id, "document": number(dtype, mv.document_id), "basis": basis,
                    "basis_doc_no": doc_no, "material_id": mv.material_id, "code": code, "material": name, "unit": unit,
                    "quantity": mv.quantity, "unit_cost": mv.unit_cost, "amount": mv.amount,
                    "from_location_id": mv.from_location_id, "from_location": paths.get(mv.from_location_id, ""),
                    "to_location_id": mv.to_location_id, "to_location": paths.get(mv.to_location_id, ""),
                    "request_id": mv.request_id, "issue_line_id": mv.issue_line_id, "user": user})
    return out


def stock_rows(s: Session, warehouse_id: Optional[int] = None) -> list[dict]:
    """Остатки по материалам и местам с оценкой по средней цене (только места хранения)."""
    paths = loc_paths(s)
    q = (select(Balance, Material, Category.name, Unit.name, Location.warehouse_id)
         .join(Material, Material.id == Balance.material_id).join(Category, Category.id == Material.category_id)
         .join(Unit, Unit.id == Material.unit_id).join(Location, Location.id == Balance.location_id)
         .where(Location.kind == "storage", (Balance.on_hand > 0) | (Balance.reserved > 0))
         .order_by(Material.code, Balance.location_id))
    if warehouse_id:
        q = q.where(Location.warehouse_id == warehouse_id)
    return [{"material_id": m.id, "code": m.code, "material": m.name, "category": c, "unit": u,
             "location_id": b.location_id, "location": paths[b.location_id], "on_hand": b.on_hand, "reserved": b.reserved,
             "available": b.on_hand - b.reserved, "avg_cost": m.avg_cost, "amount": money(b.on_hand * m.avg_cost)}
            for b, m, c, u, _ in s.execute(q)]


def stock_summary(s: Session, warehouse_id: Optional[int] = None, only_below_min: bool = False) -> list[dict]:
    """Сводка по материалам (включая материалы с нулевым остатком) и признак «ниже неснижаемого остатка»."""
    q = (select(Balance.material_id, func.sum(case((Location.kind == "storage", Balance.on_hand), else_=0)),
                func.sum(case((Location.kind == "storage", Balance.reserved), else_=0)),
                func.sum(case((Location.kind == "external", Balance.on_hand), else_=0)))
         .join(Location, Location.id == Balance.location_id).group_by(Balance.material_id))
    if warehouse_id:
        q = q.where((Location.warehouse_id == warehouse_id) | (Location.kind == "external"))
    tot = {m: (a, b, c) for m, a, b, c in s.execute(q)}
    out = []
    for m, cat, unit in s.execute(select(Material, Category.name, Unit.name)
                                  .join(Category, Category.id == Material.category_id)
                                  .join(Unit, Unit.id == Material.unit_id).order_by(Material.code)):
        on_hand, reserved, outside = tot.get(m.id, (ZERO, ZERO, ZERO))
        below = m.is_active and (on_hand - reserved) < m.min_stock
        if only_below_min and not below:
            continue
        out.append({"material_id": m.id, "code": m.code, "material": m.name, "category": cat, "unit": unit,
                    "is_active": m.is_active, "min_stock": m.min_stock, "on_hand": on_hand, "reserved": reserved,
                    "available": on_hand - reserved, "at_recipients": outside, "avg_cost": m.avg_cost,
                    "amount": money(on_hand * m.avg_cost), "below_min": bool(below)})
    return out


def requests_rows(s: Session) -> list[dict]:
    paths = loc_paths(s)
    rs = {k: v for k, v in s.execute(select(Reservation.request_line_id, func.sum(Reservation.quantity))
                                     .group_by(Reservation.request_line_id))}
    q = (select(Request, RequestLine, Material.code, Material.name, Unit.name, User.full_name)
         .join(RequestLine, RequestLine.request_id == Request.id).join(Material, Material.id == RequestLine.material_id)
         .join(Unit, Unit.id == Material.unit_id).join(User, User.id == Request.author_id)
         .order_by(Request.id, RequestLine.id))
    return [{"request_id": r.id, "created_at": r.created_at, "status": STATUS_TITLES.get(r.status, r.status),
             "basis": r.basis, "destination": paths.get(r.destination_id, ""), "needed_by": r.needed_by, "author": a,
             "code": c, "material": n, "unit": u, "required": l.quantity, "reserved": rs.get(l.id, ZERO),
             "issued": l.issued, "outstanding": l.quantity - l.issued}
            for r, l, c, n, u, a in s.execute(q)]


# ------------------------------------------------------------------ Excel
_HEAD_FILL = PatternFill("solid", fgColor="1F4E78")
_TOTAL_FILL = PatternFill("solid", fgColor="DDEBF7")
_THIN = Side(style="thin", color="BFBFBF")
QTY_FMT, MONEY_FMT = "#,##0.###", "#,##0.00"


def _sheet(wb: Workbook, title: str, headers: list[str], rows: list[list], *, qty=(), money=(), totals=(),
           caption: Optional[str] = None):
    """qty/money/totals — номера колонок (с 0). Итоги считаются на стороне Python (значения, не формулы)."""
    ws = wb.create_sheet(title[:31])
    r0 = 1
    if caption:
        ws.cell(1, 1, caption).font = Font(bold=True, size=13)
        r0 = 3
    for c, h in enumerate(headers, 1):
        cell = ws.cell(r0, c, h)
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), _HEAD_FILL
        cell.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
    for i, row in enumerate(rows, r0 + 1):
        for c, v in enumerate(row, 1):
            cell = ws.cell(i, c, v)
            cell.border = Border(bottom=_THIN)
            if c - 1 in qty:
                cell.number_format = QTY_FMT
            elif c - 1 in money:
                cell.number_format = MONEY_FMT
            elif isinstance(v, datetime):
                cell.number_format = "dd.mm.yyyy hh:mm"
            elif isinstance(v, date):
                cell.number_format = "dd.mm.yyyy"
    if totals and rows:
        i = r0 + len(rows) + 1
        ws.cell(i, 1, "ИТОГО").font = Font(bold=True)
        for c in totals:
            cell = ws.cell(i, c + 1, sum((r[c] or 0 for r in rows), Decimal(0)))
            cell.number_format = MONEY_FMT if c in money else QTY_FMT
        for c in range(1, len(headers) + 1):
            ws.cell(i, c).font, ws.cell(i, c).fill = Font(bold=True), _TOTAL_FILL
    for c, h in enumerate(headers, 1):
        width = max([len(str(h)) * 0.9] + [len(str(r[c - 1])) for r in rows[:300] if r[c - 1] is not None])
        ws.column_dimensions[get_column_letter(c)].width = min(max(width + 2, 10), 60)
    ws.freeze_panes = ws.cell(r0 + 1, 1)
    ws.auto_filter.ref = f"A{r0}:{get_column_letter(len(headers))}{r0 + max(len(rows), 1)}"
    return ws


def _book(build) -> io.BytesIO:
    wb = Workbook()
    wb.remove(wb.active)
    build(wb)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def annual_xlsx(s: Session, year: int, warehouse_id: Optional[int] = None) -> io.BytesIO:
    st = annual_statement(s, year, warehouse_id)
    scope = s.get(Warehouse, warehouse_id).name if warehouse_id else "все склады"
    start, end = datetime(year, 1, 1), datetime(year + 1, 1, 1)
    ops = [r for r in movements_rows(s, date_from=date(year, 1, 1), date_to=date(year, 12, 31), limit=0)
           if r["type"] in STOCK_TYPES][::-1]

    def build(wb):
        k = ("code", "material", "category", "unit")
        heads = ["Код", "Материал", "Категория", "Ед."]
        rows, qty, mon = [], [], []
        cols = [("opening", "Остаток на 01.01"), ("receipt", "Поступило"), ("return", "Возвращено"),
                ("surplus", "Излишки (инвент.)"), ("issue", "Выдано"), ("shortage", "Недостача (инвент.)"),
                ("transfer", "Перемещение (нетто)"), ("closing", "Остаток на 31.12")]
        for key, title in cols:
            heads += [f"{title}, кол-во", f"{title}, сумма"]
        for i in range(len(cols)):
            qty.append(4 + 2 * i)
            mon.append(5 + 2 * i)
        for r in st["summary"]:
            rows.append([r[x] for x in k] + [r[f"{key}_{part}"] for key, _ in cols for part in ("qty", "amount")])
        _sheet(wb, "Ведомость движения", heads, rows, qty=qty, money=mon, totals=mon,
               caption=f"Ведомость движения материалов ЗИП за {year} г. ({scope})")
        _sheet(wb, "Выдача и потребление",
               ["Получатель", "Код", "Материал", "Ед.", "Выдано", "Сумма выдачи", "Возвращено", "Сумма возврата",
                "Потреблено", "Сумма потребления"],
               [[r[x] for x in ("recipient", "code", "material", "unit", "issued_qty", "issued_amount", "returned_qty",
                                "returned_amount", "consumed_qty", "consumed_amount")] for r in st["recipients"]],
               qty=(4, 6, 8), money=(5, 7, 9), totals=(5, 7, 9), caption=f"Выдача и фактическое потребление за {year} г.")
        _sheet(wb, "Операции",
               ["Дата", "Документ", "Тип", "Основание", "Первичный док.", "Код", "Материал", "Ед.", "Кол-во",
                "Цена", "Сумма", "Откуда", "Куда", "Пользователь"],
               [[r["created_at"], r["document"], r["type_title"], r["basis"], r["basis_doc_no"], r["code"], r["material"],
                 r["unit"], r["quantity"], r["unit_cost"], r["amount"], r["from_location"], r["to_location"], r["user"]]
                for r in ops], qty=(8,), money=(9, 10), caption=f"Журнал операций за {year} г.")
    return _book(build)


def stock_xlsx(s: Session, warehouse_id: Optional[int] = None) -> io.BytesIO:
    def build(wb):
        _sheet(wb, "По материалам",
               ["Код", "Материал", "Категория", "Ед.", "Неснижаемый ост.", "На складах", "В резерве", "Доступно",
                "У получателей", "Ср. цена", "Стоимость", "Ниже минимума"],
               [[r["code"], r["material"], r["category"], r["unit"], r["min_stock"], r["on_hand"], r["reserved"],
                 r["available"], r["at_recipients"], r["avg_cost"], r["amount"], "ДА" if r["below_min"] else ""]
                for r in stock_summary(s, warehouse_id)],
               qty=(4, 5, 6, 7, 8), money=(9, 10), totals=(10,),
               caption=f"Остатки материалов ЗИП на {datetime.now():%d.%m.%Y %H:%M}")
        _sheet(wb, "По местам хранения",
               ["Код", "Материал", "Категория", "Ед.", "Место хранения", "Физически", "В резерве", "Доступно",
                "Ср. цена", "Стоимость"],
               [[r["code"], r["material"], r["category"], r["unit"], r["location"], r["on_hand"], r["reserved"],
                 r["available"], r["avg_cost"], r["amount"]] for r in stock_rows(s, warehouse_id)],
               qty=(5, 6, 7), money=(8, 9), totals=(9,))
    return _book(build)


def movements_xlsx(s: Session, **filters) -> io.BytesIO:
    rows = movements_rows(s, limit=0, **filters)

    def build(wb):
        _sheet(wb, "Журнал движений",
               ["Дата", "Документ", "Тип", "Основание", "Код", "Материал", "Ед.", "Кол-во", "Цена", "Сумма", "Откуда",
                "Куда", "Потребность", "Пользователь"],
               [[r["created_at"], r["document"], r["type_title"], r["basis"], r["code"], r["material"], r["unit"],
                 r["quantity"], r["unit_cost"], r["amount"], r["from_location"], r["to_location"], r["request_id"],
                 r["user"]] for r in rows], qty=(7,), money=(8, 9))
    return _book(build)


def requests_xlsx(s: Session) -> io.BytesIO:
    def build(wb):
        _sheet(wb, "Потребности",
               ["№", "Создана", "Статус", "Основание", "Получатель", "Нужно к", "Автор", "Код", "Материал", "Ед.",
                "Требуется", "В резерве", "Выдано", "Не выдано"],
               [[r[x] for x in ("request_id", "created_at", "status", "basis", "destination", "needed_by", "author",
                                "code", "material", "unit", "required", "reserved", "issued", "outstanding")]
                for r in requests_rows(s)], qty=(10, 11, 12, 13), caption="Выполнение потребностей")
    return _book(build)


def inventory_data(s: Session, inv_id: int) -> tuple:
    inv = s.get(InventoryCount, inv_id)
    paths = loc_paths(s)
    q = (select(InventoryLine, Material.code, Material.name, Unit.name)
         .join(Material, Material.id == InventoryLine.material_id).join(Unit, Unit.id == Material.unit_id)
         .where(InventoryLine.inventory_id == inv_id).order_by(Material.code, InventoryLine.location_id))
    lines = [{"id": l.id, "material_id": l.material_id, "code": c, "material": n, "unit": u,
              "location_id": l.location_id, "location": paths[l.location_id], "expected": l.expected,
              "counted": l.counted, "difference": l.difference, "unit_cost": l.unit_cost, "amount": l.amount}
             for l, c, n, u in s.execute(q)]
    return inv, lines


def inventory_xlsx(s: Session, inv_id: int) -> io.BytesIO:
    inv, lines = inventory_data(s, inv_id)
    wh = s.get(Warehouse, inv.warehouse_id).name

    def build(wb):
        rows = [[l["code"], l["material"], l["unit"], l["location"], l["expected"], l["counted"], l["difference"],
                 l["unit_cost"], l["amount"]] for l in lines]
        ws = _sheet(wb, "Сличительная ведомость",
                    ["Код", "Материал", "Ед.", "Место", "По учёту", "Фактически", "Расхождение", "Цена", "Сумма расхождения"],
                    rows, qty=(4, 5, 6), money=(7, 8),
                    caption=f"Инвентаризация №{inv.id} «{inv.title}» — {wh}. Статус: {STATUS_TITLES.get(inv.status, inv.status)}")
        if inv.status == "completed":
            n = len(rows) + 5
            ws.cell(n + 1, 1, "Излишки, сумма").font = Font(bold=True)
            ws.cell(n + 1, 9, sum((l["amount"] for l in lines if (l["difference"] or 0) > 0), Decimal(0)))
            ws.cell(n + 2, 1, "Недостача, сумма").font = Font(bold=True)
            ws.cell(n + 2, 9, -sum((l["amount"] for l in lines if (l["difference"] or 0) < 0), Decimal(0)))
    return _book(build)


# ------------------------------------------------------------------ главная панель
def _by_unit(rows) -> list[dict]:
    return [{"unit": u, "quantity": q} for u, q in rows if q]


def dashboard(s: Session, user: dict) -> dict:
    """Статистика для главной страницы. Количества не суммируются между разными единицами измерения."""
    can = PERMS.get(user["role"], set())
    summary = stock_summary(s)
    below = sorted((r for r in summary if r["below_min"]), key=lambda r: r["available"] - r["min_stock"])
    req_q = select(Request).where(Request.status.in_(OPEN_STATUSES)).order_by(Request.id.desc())
    if user["role"] == "requester":  # заявитель видит только свои потребности
        req_q = req_q.where(Request.author_id == user["id"])
    reqs = list(s.scalars(req_q))
    counts = {k: v for k, v in s.execute(select(RequestLine.request_id, func.count()).group_by(RequestLine.request_id))}
    paths = loc_paths(s)
    res_rows = s.execute(select(Unit.name, func.sum(Reservation.quantity), func.count(func.distinct(Reservation.material_id)))
                         .join(Material, Material.id == Reservation.material_id).join(Unit, Unit.id == Material.unit_id)
                         .where(Reservation.quantity > 0).group_by(Unit.name).order_by(Unit.name)).all()
    open_expr = IssueLine.quantity - IssueLine.returned - IssueLine.consumed
    iss = s.execute(select(Unit.name, func.sum(open_expr), func.count())
                    .join(Material, Material.id == IssueLine.material_id).join(Unit, Unit.id == Material.unit_id)
                    .where(open_expr > 0).group_by(Unit.name).order_by(Unit.name)).all()
    stats = {
        "active_materials": sum(1 for r in summary if r["is_active"]), "materials_total": len(summary),
        "warehouses": s.scalar(select(func.count()).select_from(Warehouse).where(Warehouse.is_active)),
        "locations": s.scalar(select(func.count()).select_from(Location).where(Location.kind == "storage", Location.is_active)),
        "below_min": len(below), "active_requests": len(reqs),
        "reserved_positions": s.scalar(select(func.count(func.distinct(Reservation.material_id))).where(Reservation.quantity > 0)),
        "reserved_by_unit": _by_unit((u, q) for u, q, _ in res_rows),
        "open_issues": sum(c for _, _, c in iss) if "stock" in can else None,
        "open_issues_by_unit": _by_unit((u, q) for u, q, _ in iss) if "stock" in can else None,
        "open_inventories": s.scalar(select(func.count()).select_from(InventoryCount).where(InventoryCount.status == "open")),
        "stock_value": sum((r["amount"] for r in summary), ZERO) if "report" in can else None,
    }
    return {"stats": stats,
            "recent_movements": movements_rows(s, limit=10) if "report" in can else None,
            "below_min": [{k: r[k] for k in ("material_id", "code", "material", "unit", "available", "min_stock", "on_hand", "reserved")}
                          for r in below[:10]],
            "active_requests": [{"id": r.id, "basis": r.basis, "destination": paths.get(r.destination_id, ""),
                                 "status": r.status, "status_title": STATUS_TITLES.get(r.status, r.status),
                                 "lines_count": counts.get(r.id, 0)} for r in reqs[:10]]}
