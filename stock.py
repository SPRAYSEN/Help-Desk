"""Бизнес-логика складского учёта.

Правила, на которых держится целостность:
 * Остаток меняется ТОЛЬКО через move() (физическое движение) и reserve()/release() (резерв);
   каждая такая операция пишет строку в неизменяемый журнал Movement.
 * Порядок блокировок везде одинаковый: потребность → материал → остаток (по возрастанию id),
   поэтому конкурентные операции сериализуются по материалу и не создают взаимных блокировок.
 * Стоимость — скользящая средневзвешенная по материалу (по всем складам). Поступление и возврат
   пересчитывают её, выдача/перемещение/инвентаризация списывают по текущей средней,
   возврат и потребление оцениваются по цене выдачи.
"""
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from models import (Balance, Document, InventoryCount, InventoryLine, InventoryLocation, IssueLine, Location,
                    Material, Movement, Request, RequestLine, Reservation, Unit, Warehouse)

ZERO = Decimal(0)
STOCK_TYPES = ("receipt", "transfer", "issue", "return", "consumption", "inventory_surplus", "inventory_shortage")
RESERVE_TYPES = ("reserve", "unreserve")
COST_IN = ("receipt", "return")  # операции, пересчитывающие среднюю цену
DOC_PREFIX = {"receipt": "ПОС", "transfer": "ПЕР", "issue": "ВЫД", "return": "ВОЗ", "consumption": "ПОТ",
              "reserve": "РЕЗ", "unreserve": "СНР", "inventory": "ИНВ"}
OPEN_STATUSES = ("new", "partially_reserved", "reserved", "partially_issued")  # потребность ещё в работе


def err(msg: str, code: int = 400):
    raise HTTPException(code, msg)


def money(x) -> Decimal:
    return Decimal(x).quantize(Decimal("0.01"), ROUND_HALF_UP)


def cost4(x) -> Decimal:
    return Decimal(x).quantize(Decimal("0.0001"), ROUND_HALF_UP)


def number(doc_type: str, doc_id: int) -> str:
    return f"{DOC_PREFIX.get(doc_type, doc_type.upper())}-{doc_id:06d}"


def fmt(x) -> str:
    return f"{Decimal(x).normalize():f}"


# ------------------------------------------------------------------ справочники
def get_or_404(s: Session, model, id, what: str):
    o = s.get(model, id) if id is not None else None
    if not o:
        err(f"{what} не найден(а)", 404)
    return o


def location(s: Session, id: Optional[int], kind: Optional[str] = None, active: bool = True) -> Location:
    loc = s.get(Location, id) if id else None
    if not loc:
        err("Место не найдено", 404)
    if kind and loc.kind != kind:
        err(f"Место «{loc.name}» имеет неверный тип (нужно: "
            f"{'место хранения' if kind == 'storage' else 'получатель/участок'})")
    if active and not loc.is_active:
        err(f"Место «{loc.name}» отключено")
    return loc


def material(s: Session, id: int, lock: bool = False, active: bool = True) -> Material:
    m = s.get(Material, id, with_for_update=True, populate_existing=True) if lock else s.get(Material, id)
    if not m:
        err("Материал не найден", 404)
    if active and not m.is_active:
        err(f"Материал «{m.code}» выведен из обращения")
    return m


def check_qty(s: Session, m: Material, qty: Decimal):
    u = s.get(Unit, m.unit_id)
    if not u.allow_fraction and qty != qty.to_integral_value():
        err(f"«{m.name}» учитывается в «{u.name}» — дробное количество {fmt(qty)} недопустимо")


def loc_paths(s: Session) -> dict:
    """id места → «Склад / Стеллаж / Полка» (для отображения и отчётов)."""
    locs = {l.id: l for l in s.scalars(select(Location))}
    whs = {w.id: w.name for w in s.scalars(select(Warehouse))}
    out = {}

    def path(l):
        parts = []
        while l:
            parts.append(l.name)
            if not l.parent_id and l.warehouse_id:
                parts.append(whs.get(l.warehouse_id, "?"))
            l = locs.get(l.parent_id)
        return " / ".join(reversed(parts))
    for i, l in locs.items():
        out[i] = path(l)
    return out


# ------------------------------------------------------------------ инвентаризация: заморозка мест
def check_frozen(s: Session, loc_id: int):
    q = (select(InventoryCount.id).join(InventoryLocation, InventoryLocation.inventory_id == InventoryCount.id)
         .where(InventoryCount.status == "open", InventoryLocation.location_id == loc_id).limit(1))
    if s.scalar(q):
        err("Место заблокировано: по нему идёт инвентаризация. Завершите или отмените её.", 409)


# ------------------------------------------------------------------ остатки
def lock_balance(s: Session, mat_id: int, loc_id: int, ignore_freeze: bool = False) -> Balance:
    """Строка остатка под FOR UPDATE; создаётся без гонок (ON CONFLICT DO NOTHING вместо IntegrityError)."""
    def fetch():
        return s.scalar(select(Balance).where(Balance.material_id == mat_id, Balance.location_id == loc_id)
                        .with_for_update().execution_options(populate_existing=True))
    b = fetch()
    if not b:
        s.execute(pg_insert(Balance).values(material_id=mat_id, location_id=loc_id, on_hand=0, reserved=0)
                  .on_conflict_do_nothing(index_elements=["material_id", "location_id"]))
        b = fetch()
    if not ignore_freeze:  # проверяем ПОСЛЕ получения блокировки: создание инвентаризации держит эти же блокировки
        check_frozen(s, loc_id)
    return b


def storage_qty(s: Session, mat_id: int) -> Decimal:
    """Физический остаток материала на всех местах хранения (без находящегося у получателей)."""
    return s.scalar(select(func.coalesce(func.sum(Balance.on_hand), 0)).select_from(Balance)
                    .join(Location, Location.id == Balance.location_id)
                    .where(Balance.material_id == mat_id, Location.kind == "storage"))


def new_doc(s: Session, type: str, basis: str, u: dict, **extra) -> Document:
    d = Document(type=type, basis=basis, user_id=u["id"], **extra)
    s.add(d)
    s.flush()
    return d


def done(doc: Document, **extra) -> dict:
    return {"id": doc.id, "number": number(doc.type, doc.id)} | extra


def move(s: Session, doc: Document, u: dict, type: str, mat_id: int, qty: Decimal,
         src: Optional[int] = None, dst: Optional[int] = None, *, unit_cost: Optional[Decimal] = None,
         issue_line: Optional[int] = None, request_id: Optional[int] = None,
         ignore_freeze: bool = False, allow_inactive: bool = False) -> Movement:
    """Единственная точка физического изменения остатков."""
    m = material(s, mat_id, lock=True, active=not allow_inactive)
    check_qty(s, m, qty)
    if unit_cost is None:
        unit_cost = m.avg_cost
    if type in COST_IN:  # средняя считается по остатку ДО операции
        total = storage_qty(s, m.id)
        m.avg_cost = cost4((total * m.avg_cost + qty * unit_cost) / (total + qty))
    if src:
        b = lock_balance(s, m.id, src, ignore_freeze)
        free = b.on_hand - b.reserved
        if free < qty:
            err(f"Недостаточно доступного остатка: «{m.name}», {s.get(Location, src).name}: "
                f"доступно {fmt(free)} (в резерве {fmt(b.reserved)}), требуется {fmt(qty)}")
        b.on_hand -= qty
    if dst:
        lock_balance(s, m.id, dst, ignore_freeze).on_hand += qty
    mv = Movement(material_id=m.id, type=type, quantity=qty, unit_cost=unit_cost, amount=money(qty * unit_cost),
                  from_location_id=src, to_location_id=dst, document_id=doc.id, request_id=request_id,
                  issue_line_id=issue_line, user_id=u["id"])
    s.add(mv)
    return mv


# ------------------------------------------------------------------ поступление, перемещение, прямая выдача
def do_receipt(s: Session, u: dict, d) -> dict:
    doc = new_doc(s, "receipt", d.basis, u, counterparty=d.counterparty, basis_doc_no=d.basis_doc_no,
                  basis_doc_date=d.basis_doc_date)
    for l in sorted(d.lines, key=lambda l: l.material_id):
        loc_id = l.location_id or d.to_location_id
        if not loc_id:
            err("Для строки не указано место хранения")
        location(s, loc_id, "storage")
        move(s, doc, u, "receipt", l.material_id, l.quantity, dst=loc_id, unit_cost=l.unit_price)
    return done(doc)


def do_transfer(s: Session, u: dict, d) -> dict:
    doc = new_doc(s, "transfer", d.basis, u)
    for l in sorted(d.lines, key=lambda l: (l.material_id, l.from_location_id, l.to_location_id)):
        if l.from_location_id == l.to_location_id:
            err("Место отправления и назначения совпадают")
        location(s, l.from_location_id, "storage")
        location(s, l.to_location_id, "storage")
        move(s, doc, u, "transfer", l.material_id, l.quantity, l.from_location_id, l.to_location_id)
    return done(doc)


def _issue_line(s, doc, u, mat_id, qty, src, dst, request_line=None, request_id=None) -> IssueLine:
    m = material(s, mat_id, lock=True)
    line = IssueLine(document_id=doc.id, material_id=mat_id, from_location_id=src, to_location_id=dst,
                     quantity=qty, unit_cost=m.avg_cost, request_line_id=request_line)
    s.add(line)
    s.flush()
    move(s, doc, u, "issue", mat_id, qty, src, dst, issue_line=line.id, request_id=request_id)
    return line


def do_direct_issue(s: Session, u: dict, d) -> dict:
    location(s, d.to_location_id, "external")
    doc = new_doc(s, "issue", d.basis, u, basis_doc_no=d.basis_doc_no)
    ids = []
    for l in sorted(d.lines, key=lambda l: (l.material_id, l.location_id)):
        location(s, l.location_id, "storage")
        ids.append(_issue_line(s, doc, u, l.material_id, l.quantity, l.location_id, d.to_location_id).id)
    return done(doc, line_ids=ids)


# ------------------------------------------------------------------ потребности
def load_request(s: Session, id: int, lock: bool = False) -> Request:
    r = s.get(Request, id, with_for_update=True, populate_existing=True) if lock else s.get(Request, id)
    if not r:
        err("Потребность не найдена", 404)
    return r


def request_lines(s: Session, request_id: int) -> list[RequestLine]:
    return list(s.scalars(select(RequestLine).where(RequestLine.request_id == request_id).order_by(RequestLine.id)))


def reserved_sums(s: Session, request_id: int) -> dict:
    q = (select(Reservation.request_line_id, func.sum(Reservation.quantity))
         .where(Reservation.request_id == request_id).group_by(Reservation.request_line_id))
    return {k: v for k, v in s.execute(q)}


def refresh_status(s: Session, r: Request):
    if r.status in ("cancelled", "closed"):
        return
    lines, rs = request_lines(s, r.id), reserved_sums(s, r.id)
    if all(l.issued >= l.quantity for l in lines):
        r.status = "issued"
    elif any(l.issued > 0 for l in lines):
        r.status = "partially_issued"
    elif lines and all(l.issued + rs.get(l.id, ZERO) >= l.quantity for l in lines):
        r.status = "reserved"
    elif any(rs.values()):
        r.status = "partially_reserved"
    else:
        r.status = "new"


def create_request(s: Session, u: dict, d) -> Request:
    location(s, d.destination_id, "external")
    if len({l.material_id for l in d.lines}) != len(d.lines):
        err("Материал указан в потребности несколько раз — объедините строки")
    r = Request(author_id=u["id"], basis=d.basis, destination_id=d.destination_id, needed_by=d.needed_by,
                comment=d.comment)
    s.add(r)
    s.flush()
    for l in d.lines:
        material(s, l.material_id)
        check_qty(s, s.get(Material, l.material_id), l.quantity)
        s.add(RequestLine(request_id=r.id, material_id=l.material_id, quantity=l.quantity))
    s.flush()
    return r


def _open_request(s: Session, id: int) -> Request:
    r = load_request(s, id, lock=True)
    if r.status not in OPEN_STATUSES:
        err(f"Потребность №{r.id} в статусе «{r.status}» — операция недоступна", 409)
    return r


def _reserve_one(s, doc, u, r: Request, line: RequestLine, loc_id: int, qty: Decimal):
    m = material(s, line.material_id, lock=True)
    rs = reserved_sums(s, r.id).get(line.id, ZERO)
    need = line.quantity - line.issued - rs
    if qty > need:
        err(f"«{m.name}»: потребность {fmt(line.quantity)}, выдано {fmt(line.issued)}, уже в резерве {fmt(rs)} — "
            f"можно зарезервировать не более {fmt(max(need, ZERO))}")
    b = lock_balance(s, m.id, loc_id)
    if b.on_hand - b.reserved < qty:
        err(f"Недостаточно доступного остатка: «{m.name}», {s.get(Location, loc_id).name}: "
            f"доступно {fmt(b.on_hand - b.reserved)}, требуется {fmt(qty)}")
    b.reserved += qty
    rv = s.scalar(select(Reservation).where(Reservation.request_line_id == line.id, Reservation.location_id == loc_id)
                  .with_for_update())
    if rv:
        rv.quantity += qty
    else:
        s.add(Reservation(request_id=r.id, request_line_id=line.id, material_id=m.id, location_id=loc_id, quantity=qty))
    s.add(Movement(material_id=m.id, type="reserve", quantity=qty, unit_cost=m.avg_cost, amount=money(qty * m.avg_cost),
                   from_location_id=loc_id, document_id=doc.id, request_id=r.id, user_id=u["id"]))


def do_reserve(s: Session, u: dict, request_id: int, d) -> dict:
    r = _open_request(s, request_id)
    lines = {l.id: l for l in request_lines(s, r.id)}
    doc = new_doc(s, "reserve", f"Резерв по потребности №{r.id}: {r.basis}", u, request_id=r.id)
    total = ZERO
    if d.lines:
        for l in sorted(d.lines, key=lambda l: (l.request_line_id, l.location_id)):
            line = lines.get(l.request_line_id) or err("Строка не относится к этой потребности", 404)
            location(s, l.location_id, "storage")
            _reserve_one(s, doc, u, r, line, l.location_id, l.quantity)
            total += l.quantity
    else:  # автоподбор: наибольшие доступные остатки первыми (меньше дробления по местам)
        for line in lines.values():
            m = material(s, line.material_id, lock=True, active=False)
            need = line.quantity - line.issued - reserved_sums(s, r.id).get(line.id, ZERO)
            if need <= 0 or not m.is_active:
                continue
            q = (select(Balance).join(Location, Location.id == Balance.location_id)
                 .where(Balance.material_id == m.id, Location.kind == "storage", Location.is_active,
                        Balance.on_hand > Balance.reserved)
                 .order_by((Balance.on_hand - Balance.reserved).desc(), Balance.location_id))
            if d.warehouse_id:
                q = q.where(Location.warehouse_id == d.warehouse_id)
            for b in list(s.scalars(q)):
                if need <= 0:
                    break
                try:
                    check_frozen(s, b.location_id)
                except HTTPException:
                    continue  # места на инвентаризации пропускаем
                take = min(need, b.on_hand - b.reserved)
                _reserve_one(s, doc, u, r, line, b.location_id, take)
                need, total = need - take, total + take
        if total == 0:
            err("Нет свободных остатков для резервирования")
    refresh_status(s, r)
    return done(doc, request_id=r.id, reserved=total, status=r.status)


def _release(s, doc, u, rv: Reservation, qty: Decimal):
    b = lock_balance(s, rv.material_id, rv.location_id)
    b.reserved -= qty
    rv.quantity -= qty
    m = s.get(Material, rv.material_id)
    s.add(Movement(material_id=rv.material_id, type="unreserve", quantity=qty, unit_cost=m.avg_cost,
                   amount=money(qty * m.avg_cost), from_location_id=rv.location_id, document_id=doc.id,
                   request_id=rv.request_id, user_id=u["id"]))
    if rv.quantity == 0:
        s.delete(rv)


def do_release(s: Session, u: dict, request_id: int, d, status_after: Optional[str] = None, why: str = "") -> dict:
    r = load_request(s, request_id, lock=True)
    q = select(Reservation).where(Reservation.request_id == r.id).order_by(Reservation.material_id, Reservation.id)
    rvs = {rv.id: rv for rv in s.scalars(q.with_for_update())}
    if status_after is None and r.status not in OPEN_STATUSES and not rvs:
        err(f"Потребность №{r.id} в статусе «{r.status}» — снимать резерв нечего", 409)
    # (резервы закрытой/отменённой потребности, если они вдруг остались, снять можно — остаток не должен зависать)
    todo = []  # (резерв, сколько снять)
    if d is not None and d.lines:
        for l in d.lines:
            rv = rvs.get(l.reservation_id) or err("Резерв не найден в этой потребности", 404)
            qty = l.quantity or rv.quantity
            if qty > rv.quantity:
                err(f"В резерве только {fmt(rv.quantity)}")
            todo.append((rv, qty))
    else:
        todo = [(rv, rv.quantity) for rv in rvs.values()]
    if not todo and status_after is None:
        err("Нет резервов для снятия")
    doc = None
    if todo:
        doc = new_doc(s, "unreserve", why or f"Снятие резерва по потребности №{r.id}", u, request_id=r.id)
        for rv, qty in todo:
            _release(s, doc, u, rv, qty)
    if status_after:
        r.status = status_after
    else:
        s.flush()
        refresh_status(s, r)
    return {"request_id": r.id, "status": r.status, "released": sum((q for _, q in todo), ZERO)} | (
        done(doc) if doc else {})


def close_request(s: Session, u: dict, request_id: int, d, cancel: bool) -> dict:
    r = load_request(s, request_id, lock=True)
    lines = request_lines(s, r.id)
    if r.status not in OPEN_STATUSES:
        err(f"Потребность №{r.id} уже в статусе «{r.status}»", 409)
    if cancel and any(l.issued > 0 for l in lines):
        err("По потребности уже была выдача — её можно только закрыть, а не отменить", 409)
    why = f"{'Отмена' if cancel else 'Закрытие'} потребности №{r.id}" + (f": {d.comment}" if d and d.comment else "")
    return do_release(s, u, request_id, None, status_after="cancelled" if cancel else "closed", why=why)


def do_request_issue(s: Session, u: dict, request_id: int, d) -> dict:
    """Выдача по потребности: сначала используется резерв этой потребности в данном месте, остальное — из свободного."""
    r = _open_request(s, request_id)
    dest = location(s, r.destination_id, "external")
    lines = {l.id: l for l in request_lines(s, r.id)}
    items = d.lines
    if not items:  # «выдать всё зарезервированное»
        items = [SimpleNamespace(request_line_id=rv.request_line_id, location_id=rv.location_id, quantity=rv.quantity)
                 for rv in s.scalars(select(Reservation).where(Reservation.request_id == r.id, Reservation.quantity > 0))]
        if not items:
            err("По потребности нет резервов — укажите строки выдачи явно")
    doc = new_doc(s, "issue", f"Выдача по потребности №{r.id}: {r.basis}", u, request_id=r.id,
                  comment=d.comment)
    ids = []
    for l in sorted(items, key=lambda l: (l.request_line_id, l.location_id)):
        line = lines.get(l.request_line_id) or err("Строка не относится к этой потребности", 404)
        location(s, l.location_id, "storage")
        material(s, line.material_id, lock=True)
        if l.quantity > line.quantity - line.issued:
            err(f"Выдача {fmt(l.quantity)} превышает невыданный остаток потребности "
                f"({fmt(line.quantity - line.issued)}) по «{s.get(Material, line.material_id).name}»")
        left = l.quantity  # 1) снимаем резерв этой потребности в этом месте
        rv = s.scalar(select(Reservation).where(Reservation.request_line_id == line.id,
                                                Reservation.location_id == l.location_id).with_for_update())
        if rv:
            _release(s, doc, u, rv, min(left, rv.quantity))
        # 2) физическая выдача (move проверит, что хватает остатка, не занятого чужими резервами)
        il = _issue_line(s, doc, u, line.material_id, l.quantity, l.location_id, dest.id, line.id, r.id)
        line.issued += l.quantity
        ids.append(il.id)
    s.flush()
    refresh_status(s, r)
    return done(doc, line_ids=ids, status=r.status)


# ------------------------------------------------------------------ возврат и потребление
def do_settle(s: Session, u: dict, d, kind: str) -> dict:
    """kind='return' — вернуть на склад; kind='consumption' — зафиксировать фактическое потребление."""
    doc = new_doc(s, kind, d.basis, u)
    for l in sorted(d.lines, key=lambda l: l.issue_line_id):
        il = s.get(IssueLine, l.issue_line_id, with_for_update=True, populate_existing=True)
        if not il:
            err("Строка выдачи не найдена", 404)
        open_qty = il.quantity - il.returned - il.consumed
        if l.quantity > open_qty:
            err(f"Превышено выданное количество: у получателя осталось {fmt(open_qty)}, указано {fmt(l.quantity)}")
        if kind == "return":
            if not l.location_id:
                err("Для возврата укажите место хранения")
            location(s, l.location_id, "storage")
            il.returned += l.quantity
            move(s, doc, u, "return", il.material_id, l.quantity, il.to_location_id, l.location_id,
                 unit_cost=il.unit_cost, issue_line=il.id, allow_inactive=True)
        else:
            il.consumed += l.quantity
            move(s, doc, u, "consumption", il.material_id, l.quantity, il.to_location_id, None,
                 unit_cost=il.unit_cost, issue_line=il.id, allow_inactive=True)
    return done(doc)


# ------------------------------------------------------------------ инвентаризация
def inv_create(s: Session, u: dict, d) -> InventoryCount:
    wh = get_or_404(s, Warehouse, d.warehouse_id, "Склад")
    root = location(s, d.root_location_id, "storage", active=False) if d.root_location_id else None
    if root and root.warehouse_id != wh.id:
        err("Место не относится к выбранному складу")
    locs = list(s.scalars(select(Location).where(Location.warehouse_id == wh.id, Location.kind == "storage")))
    kids = {}
    for l in locs:
        kids.setdefault(l.parent_id, []).append(l.id)
    scope, stack = set(), [root.id] if root else list(kids.get(None, []))
    while stack:
        i = stack.pop()
        scope.add(i)
        stack.extend(kids.get(i, []))
    if not scope:
        err("В выбранной области нет мест хранения")
    clash = s.scalar(select(InventoryCount.id).join(InventoryLocation, InventoryLocation.inventory_id == InventoryCount.id)
                     .where(InventoryCount.status == "open", InventoryLocation.location_id.in_(scope)).limit(1))
    if clash:
        err(f"Часть мест уже участвует в открытой инвентаризации №{clash}", 409)
    inv = InventoryCount(warehouse_id=wh.id, root_location_id=d.root_location_id, title=d.title, comment=d.comment,
                         created_by=u["id"])
    s.add(inv)
    s.flush()
    s.add_all(InventoryLocation(inventory_id=inv.id, location_id=i) for i in scope)
    s.flush()  # с этого момента (после commit) места заморожены
    # фиксируем остатки: блокируем материалы и остатки в том же порядке, что и обычные операции
    mat_ids = sorted({m for (m,) in s.execute(select(Balance.material_id).where(Balance.location_id.in_(scope)))})
    for mid in mat_ids:
        s.get(Material, mid, with_for_update=True, populate_existing=True)
    bals = s.scalars(select(Balance).where(Balance.location_id.in_(scope), Balance.on_hand > 0)
                     .order_by(Balance.material_id, Balance.location_id).with_for_update())
    s.add_all(InventoryLine(inventory_id=inv.id, material_id=b.material_id, location_id=b.location_id,
                            expected=b.on_hand) for b in bals)
    s.flush()
    return inv


def inv_open(s: Session, id: int, lock: bool = True) -> InventoryCount:
    inv = s.get(InventoryCount, id, with_for_update=lock or None)
    if not inv:
        err("Инвентаризация не найдена", 404)
    if inv.status != "open":
        err(f"Инвентаризация №{id} уже в статусе «{inv.status}»", 409)
    return inv


def inv_set_counts(s: Session, inv: InventoryCount, items) -> int:
    scope = set(s.scalars(select(InventoryLocation.location_id).where(InventoryLocation.inventory_id == inv.id)))
    for c in items:
        if c.location_id not in scope:
            err(f"Место {c.location_id} не входит в инвентаризацию №{inv.id}")
        m = material(s, c.material_id, active=False)
        check_qty(s, m, c.counted)
        line = s.scalar(select(InventoryLine).where(InventoryLine.inventory_id == inv.id,
                                                    InventoryLine.material_id == c.material_id,
                                                    InventoryLine.location_id == c.location_id).with_for_update())
        if not line:  # материал нашли там, где по учёту его не было
            b = s.scalar(select(Balance.on_hand).where(Balance.material_id == c.material_id,
                                                       Balance.location_id == c.location_id))
            line = InventoryLine(inventory_id=inv.id, material_id=c.material_id, location_id=c.location_id,
                                 expected=b or ZERO)
            s.add(line)
        line.counted = c.counted
    s.flush()
    return len(items)


def inv_complete(s: Session, u: dict, inv: InventoryCount) -> dict:
    lines = list(s.scalars(select(InventoryLine).where(InventoryLine.inventory_id == inv.id)
                           .order_by(InventoryLine.material_id, InventoryLine.location_id).with_for_update()))
    missing = [l for l in lines if l.counted is None]
    if missing:
        err(f"Не введён фактический остаток по {len(missing)} поз. — внесите данные (или 0, если материала нет)")
    doc = new_doc(s, "inventory", f"Инвентаризация №{inv.id}: {inv.title}", u)
    for l in lines:
        m = material(s, l.material_id, lock=True, active=False)
        b = lock_balance(s, l.material_id, l.location_id, ignore_freeze=True)
        l.expected = b.on_hand  # учётный остаток на момент завершения
        l.difference = l.counted - b.on_hand
        l.unit_cost = m.avg_cost
        l.amount = money(l.difference * m.avg_cost)
        if l.difference > 0:
            move(s, doc, u, "inventory_surplus", l.material_id, l.difference, dst=l.location_id,
                 ignore_freeze=True, allow_inactive=True)
        elif l.difference < 0:
            if l.counted < b.reserved:
                err(f"«{m.name}», {s.get(Location, l.location_id).name}: фактически {fmt(l.counted)}, "
                    f"а в резерве {fmt(b.reserved)} — сначала снимите лишние резервы")
            move(s, doc, u, "inventory_shortage", l.material_id, -l.difference, src=l.location_id,
                 ignore_freeze=True, allow_inactive=True)
    inv.status, inv.document_id, inv.completed_by = "completed", doc.id, u["id"]
    inv.completed_at = func.now()
    s.flush()
    return done(doc, inventory_id=inv.id, lines=len(lines),
                surplus=sum(l.amount for l in lines if l.difference > 0) or ZERO,
                shortage=-sum(l.amount for l in lines if l.difference < 0) or ZERO)
