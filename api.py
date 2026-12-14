"""Система учёта расходных материалов ЗИП — HTTP API (FastAPI).

Запуск: uvicorn api:app. Структура проекта:
  db.py        — подключение, типы, миграция схемы        models.py  — модели БД
  security.py  — JWT, пароли, права ролей                 schemas.py — входные схемы
  stock.py     — бизнес-логика склада (весь учёт здесь)   reports.py — отчёты и Excel
"""
import logging
import os
from contextlib import asynccontextmanager
from datetime import date
from typing import Optional
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import reports as rp
import stock as st
from ruerrors import humanize
from db import db_retry, engine, upgrade_schema
from models import (Balance, Category, Document, InventoryCount, InventoryLine, IssueLine, Location, Material,
                    Movement, Request, RequestLine, Reservation, Unit, User, Warehouse)
from schemas import *  # noqa: F403
from security import (DEFAULT_SECRET, SECRET, authenticate, check_password_strength, current_user, hash_pw, need,
                      verify_pw)

log = logging.getLogger("zip")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@asynccontextmanager
async def lifespan(_):
    if SECRET == DEFAULT_SECRET:
        log.warning("Используется SECRET по умолчанию — задайте переменную окружения SECRET!")
    startup()
    yield


@db_retry
def startup():
    upgrade_schema()
    with Session(engine) as s, s.begin():
        if not s.scalar(select(User).limit(1)):
            pw = os.getenv("ADMIN_PASSWORD")
            s.add(User(login="admin", password_hash=hash_pw(pw or "admin123"), full_name="Администратор", role="admin",
                       must_change_password=not pw))  # встроенный пароль обязательно сменить при первом входе
        if not s.scalar(select(Unit).limit(1)):
            s.add_all([Unit(name="шт.", allow_fraction=False), Unit(name="компл.", allow_fraction=False),
                       Unit(name="упак.", allow_fraction=False), Unit(name="кг"), Unit(name="м"), Unit(name="л")])
        if not s.scalar(select(Category).limit(1)):
            s.add(Category(name="Общее"))


app = FastAPI(title="Система учёта ЗИП", version="2.0", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
def bad_request(_, exc):
    return JSONResponse({"detail": humanize(exc.errors())}, status_code=400)


@app.exception_handler(IntegrityError)
def integrity(_, exc):
    code = getattr(exc.orig, "sqlstate", "")
    msg = {"23505": "Такая запись уже существует (нарушена уникальность)",
           "23514": "Недопустимое значение: нарушено ограничение целостности (например, остаток стал бы отрицательным)",
           "23503": "Связанная запись не найдена или используется другими данными"}.get(code, "Ошибка целостности данных")
    return JSONResponse({"detail": msg}, status_code=400)


@app.get("/health")
def health():
    with Session(engine) as s:
        s.execute(text("SELECT 1"))
    # demo=true только если сервер запущен с ZIP_DEMO=1 (отдельная демонстрационная БД) — скрипт seed_demo.py проверяет это
    return {"status": "ok", "demo": os.getenv("ZIP_DEMO") == "1", "version": app.version}


# ------------------------------------------------------------------ помощники
def row(o, *skip):
    return {c.name: getattr(o, c.name) for c in o.__table__.columns if c.name not in ("password_hash", *skip)}


def patch(o, d, *fields):
    """Применяет только переданные поля; пустая строка очищает необязательное текстовое поле."""
    for f, v in d.model_dump(exclude_unset=True).items():
        if f in fields:
            setattr(o, f, None if v == "" else v)


def session():
    return Session(engine)


def xlsx(buf, name):
    ascii_name = name.encode("ascii", "ignore").decode() or "report.xlsx"
    return StreamingResponse(buf, media_type=XLSX, headers={
        "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"})


# ------------------------------------------------------------------ вход и пользователи
@app.post("/login")
@db_retry
def login(d: LoginIn):
    return authenticate(d.login, d.password)


@app.get("/me")
def me(u=Depends(current_user(True))):
    with session() as s:
        x = s.get(User, u["id"])
        return {"id": x.id, "login": x.login, "full_name": x.full_name, "role": x.role,
                "must_change_password": x.must_change_password}


@app.post("/me/password")
@db_retry
def change_password(d: PasswordIn, u=Depends(current_user(True))):
    with session() as s, s.begin():
        x = s.get(User, u["id"], with_for_update=True)
        if not verify_pw(d.old_password, x.password_hash):
            raise HTTPException(400, "Текущий пароль указан неверно")
        check_password_strength(d.new_password)
        if d.new_password == d.old_password:
            raise HTTPException(400, "Новый пароль должен отличаться от текущего")
        x.password_hash, x.must_change_password = hash_pw(d.new_password), False
        return {"status": "ok"}


@app.post("/users")
@db_retry
def add_user(d: UserIn, u=Depends(need("users"))):
    check_password_strength(d.password)
    with session() as s, s.begin():
        if s.scalar(select(User.id).where(User.login == d.login)):
            raise HTTPException(409, "Пользователь с таким логином уже есть")
        x = User(login=d.login, password_hash=hash_pw(d.password), full_name=d.full_name, role=d.role,
                 must_change_password=d.must_change_password)
        s.add(x)
        s.flush()
        return row(x)


@app.get("/users")
@db_retry
def users(u=Depends(need("users"))):
    with session() as s:
        return [row(x) for x in s.scalars(select(User).order_by(User.id))]


@app.patch("/users/{id}")
@db_retry
def patch_user(id: int, d: UserPatch, u=Depends(need("users"))):
    with session() as s, s.begin():
        x = st.get_or_404(s, User, id, "Пользователь")
        was_admin = x.role == "admin" and x.is_active
        patch(x, d, "full_name", "role", "is_active")
        if was_admin and not (x.role == "admin" and x.is_active):
            others = s.scalar(select(func.count()).select_from(User).where(User.role == "admin", User.is_active,
                                                                           User.id != x.id))
            if not others:
                raise HTTPException(400, "Нельзя лишить прав или отключить последнего администратора")
        if d.password:
            check_password_strength(d.password)
            x.password_hash, x.must_change_password = hash_pw(d.password), True
            x.failed_attempts, x.locked_until = 0, None
        s.flush()
        return row(x)


# ------------------------------------------------------------------ справочники: единицы, категории
@app.get("/units")
@db_retry
def units(u=Depends(need("read"))):
    with session() as s:
        return [row(x) for x in s.scalars(select(Unit).order_by(Unit.name))]


@app.post("/units")
@db_retry
def add_unit(d: UnitIn, u=Depends(need("dict"))):
    with session() as s, s.begin():
        if s.scalar(select(Unit.id).where(func.lower(Unit.name) == d.name.lower())):
            raise HTTPException(409, "Такая единица измерения уже есть")
        x = Unit(name=d.name, allow_fraction=d.allow_fraction)
        s.add(x)
        s.flush()
        return row(x)


@app.patch("/units/{id}")
@db_retry
def patch_unit(id: int, d: UnitIn, u=Depends(need("dict"))):
    with session() as s, s.begin():
        x = st.get_or_404(s, Unit, id, "Единица измерения")
        if x.allow_fraction and not d.allow_fraction:
            frac = s.scalar(select(Balance.id).join(Material, Material.id == Balance.material_id)
                            .where(Material.unit_id == id, Balance.on_hand != func.trunc(Balance.on_hand)).limit(1))
            if frac:
                raise HTTPException(409, "Нельзя запретить дробные количества: есть дробные остатки")
        x.name, x.allow_fraction = d.name, d.allow_fraction
        s.flush()
        return row(x)


@app.get("/categories")
@db_retry
def categories(u=Depends(need("read"))):
    with session() as s:
        return [row(x) for x in s.scalars(select(Category).order_by(Category.name))]


@app.post("/categories")
@db_retry
def add_category(d: CategoryIn, u=Depends(need("dict"))):
    with session() as s, s.begin():
        if s.scalar(select(Category.id).where(func.lower(Category.name) == d.name.lower())):
            raise HTTPException(409, "Такая категория уже есть")
        x = Category(name=d.name, description=d.description)
        s.add(x)
        s.flush()
        return row(x)


@app.patch("/categories/{id}")
@db_retry
def patch_category(id: int, d: CategoryIn, u=Depends(need("dict"))):
    with session() as s, s.begin():
        x = st.get_or_404(s, Category, id, "Категория")
        x.name, x.description = d.name, d.description
        s.flush()
        return row(x)


# ------------------------------------------------------------------ материалы
@app.post("/materials")
@db_retry
def add_material(d: MaterialIn, u=Depends(need("dict"))):
    with session() as s, s.begin():
        st.get_or_404(s, Category, d.category_id, "Категория")
        st.get_or_404(s, Unit, d.unit_id, "Единица измерения")
        if s.scalar(select(Material.id).where(func.lower(Material.code) == d.code.lower())):
            raise HTTPException(409, f"Материал с кодом «{d.code}» уже есть")
        x = Material(**d.model_dump())
        s.add(x)
        s.flush()
        return row(x)


@app.get("/materials")
@db_retry
def materials(q: Optional[str] = None, category_id: Optional[int] = None, active: Optional[bool] = None,
              u=Depends(need("read"))):
    sel = (select(Material, Category.name, Unit.name, Unit.allow_fraction).join(Category, Category.id == Material.category_id)
           .join(Unit, Unit.id == Material.unit_id).order_by(Material.code))
    if q:
        like = f"%{q}%"
        sel = sel.where(Material.code.ilike(like) | Material.name.ilike(like) | Material.part_number.ilike(like))
    if category_id:
        sel = sel.where(Material.category_id == category_id)
    if active is not None:
        sel = sel.where(Material.is_active == active)
    with session() as s:
        return [row(m) | {"category": c, "unit": un, "allow_fraction": fr} for m, c, un, fr in s.execute(sel)]


@app.get("/materials/{id}")
@db_retry
def material_card(id: int, u=Depends(need("read"))):
    """Карточка материала: реквизиты, остатки по местам, у получателей, резервы, последние операции."""
    with session() as s:
        m = st.get_or_404(s, Material, id, "Материал")
        paths = st.loc_paths(s)
        un, cat = s.get(Unit, m.unit_id), s.get(Category, m.category_id)
        bal = [(b, l.kind) for b, l in s.execute(select(Balance, Location).join(Location, Location.id == Balance.location_id)
                                                 .where(Balance.material_id == id, (Balance.on_hand > 0) | (Balance.reserved > 0))
                                                 .order_by(Balance.location_id))]
        on_hand = sum((b.on_hand for b, k in bal if k == "storage"), st.ZERO)
        reserved = sum((b.reserved for b, k in bal if k == "storage"), st.ZERO)
        rvs = s.execute(select(Reservation).where(Reservation.material_id == id, Reservation.quantity > 0)
                        .order_by(Reservation.id)).scalars()
        return row(m) | {
            "category": cat.name, "unit": un.name, "allow_fraction": un.allow_fraction,
            "on_hand": on_hand, "reserved": reserved, "available": on_hand - reserved,
            "amount": st.money(on_hand * m.avg_cost), "below_min": m.is_active and on_hand - reserved < m.min_stock,
            "stock": [{"location_id": b.location_id, "location": paths[b.location_id], "on_hand": b.on_hand,
                       "reserved": b.reserved, "available": b.on_hand - b.reserved} for b, k in bal if k == "storage"],
            "at_recipients": [{"location_id": b.location_id, "recipient": paths[b.location_id], "quantity": b.on_hand}
                              for b, k in bal if k == "external" and b.on_hand > 0],
            "reservations": [{"id": r.id, "request_id": r.request_id, "location": paths[r.location_id],
                              "quantity": r.quantity} for r in rvs],
            "recent_movements": rp.movements_rows(s, material_id=id, limit=20)}


@app.patch("/materials/{id}")
@db_retry
def patch_material(id: int, d: MaterialPatch, u=Depends(need("dict"))):
    with session() as s, s.begin():
        m = st.material(s, id, lock=True, active=False)
        given = d.model_dump(exclude_unset=True)
        if "category_id" in given:
            st.get_or_404(s, Category, d.category_id, "Категория")
        if "unit_id" in given and d.unit_id != m.unit_id:
            st.get_or_404(s, Unit, d.unit_id, "Единица измерения")
            if s.scalar(select(Movement.id).where(Movement.material_id == id).limit(1)):
                raise HTTPException(409, "Единицу измерения нельзя менять, если по материалу уже были операции")
        if given.get("is_active") is False and m.is_active:
            busy = s.scalar(select(Balance.id).join(Location, Location.id == Balance.location_id)
                            .where(Balance.material_id == id, (Balance.on_hand > 0) | (Balance.reserved > 0),
                                   Location.kind == "storage").limit(1))
            if busy:
                raise HTTPException(409, "У материала есть остатки или резервы — сначала спишите/выдайте их")
        patch(m, d, "name", "category_id", "unit_id", "min_stock", "is_active", "description", "manufacturer",
              "part_number", "applicability", "storage_conditions", "shelf_life_days")
        s.flush()
        return row(m)


# ------------------------------------------------------------------ склады и места хранения
@app.post("/warehouses")
@db_retry
def add_warehouse(d: WarehouseIn, u=Depends(need("dict"))):
    with session() as s, s.begin():
        if s.scalar(select(Warehouse.id).where(Warehouse.code == d.code)):
            raise HTTPException(409, f"Склад с кодом «{d.code}» уже есть")
        w = Warehouse(**d.model_dump())
        s.add(w)
        s.flush()
        return row(w)


@app.get("/warehouses")
@db_retry
def warehouses(u=Depends(need("read"))):
    with session() as s:
        return [row(w) for w in s.scalars(select(Warehouse).order_by(Warehouse.id))]


def _has_stock(s, *where):
    return s.scalar(select(Balance.id).join(Location, Location.id == Balance.location_id)
                    .where((Balance.on_hand > 0) | (Balance.reserved > 0), *where).limit(1))


@app.patch("/warehouses/{id}")
@db_retry
def patch_warehouse(id: int, d: WarehousePatch, u=Depends(need("dict"))):
    with session() as s, s.begin():
        w = st.get_or_404(s, Warehouse, id, "Склад")
        if d.is_active is False and _has_stock(s, Location.warehouse_id == id):
            raise HTTPException(409, "На складе есть остатки — перенесите их перед отключением")
        patch(w, d, "name", "address", "is_active")
        s.flush()
        return row(w)


@app.post("/locations")
@db_retry
def add_location(d: LocationIn, u=Depends(need("dict"))):
    with session() as s, s.begin():
        parent = st.location(s, d.parent_id, d.kind) if d.parent_id else None
        if d.kind == "storage":
            if not d.warehouse_id:
                raise HTTPException(400, "Для места хранения укажите склад")
            wh = st.get_or_404(s, Warehouse, d.warehouse_id, "Склад")
            if not wh.is_active:
                raise HTTPException(400, "Склад отключён")
            if parent and parent.warehouse_id != d.warehouse_id:
                raise HTTPException(400, "Родительское место принадлежит другому складу")
        elif d.warehouse_id:
            raise HTTPException(400, "Получатель/участок не привязывается к складу")
        if s.scalar(select(Location.id).where(func.coalesce(Location.warehouse_id, 0) == (d.warehouse_id or 0),
                                              func.coalesce(Location.parent_id, 0) == (d.parent_id or 0),
                                              Location.code == d.code)):
            raise HTTPException(409, f"Код «{d.code}» уже занят на этом уровне")
        x = Location(**d.model_dump())
        s.add(x)
        s.flush()
        return row(x) | {"path": st.loc_paths(s)[x.id]}


@app.get("/locations")
@db_retry
def locations(kind: Optional[str] = None, warehouse_id: Optional[int] = None, active: Optional[bool] = None,
              u=Depends(need("read"))):
    with session() as s:
        paths = st.loc_paths(s)
        wh = {w.id: w.name for w in s.scalars(select(Warehouse))}
        q = select(Location).order_by(Location.id)
        if kind:
            q = q.where(Location.kind == kind)
        if warehouse_id:
            q = q.where(Location.warehouse_id == warehouse_id)
        if active is not None:
            q = q.where(Location.is_active == active)
        return [row(x) | {"path": paths[x.id], "warehouse": wh.get(x.warehouse_id, "")} for x in s.scalars(q)]


@app.patch("/locations/{id}")
@db_retry
def patch_location(id: int, d: LocationPatch, u=Depends(need("dict"))):
    with session() as s, s.begin():
        x = st.location(s, id, active=False)
        if d.is_active is False and x.is_active:
            if _has_stock(s, Balance.location_id == id):
                raise HTTPException(409, "На месте есть остатки или резервы — переместите их перед отключением")
            if s.scalar(select(Location.id).where(Location.parent_id == id, Location.is_active).limit(1)):
                raise HTTPException(409, "Сначала отключите вложенные места")
        patch(x, d, "name", "is_active")
        s.flush()
        return row(x)


# ------------------------------------------------------------------ остатки
@app.get("/stock")
@db_retry
def stock(warehouse_id: Optional[int] = None, material_id: Optional[int] = None, location_id: Optional[int] = None,
          u=Depends(need("read"))):
    with session() as s:
        below = {r["material_id"] for r in rp.stock_summary(s, warehouse_id, only_below_min=True)}
        out = rp.stock_rows(s, warehouse_id)
        return [r | {"below_min": r["material_id"] in below} for r in out
                if (not material_id or r["material_id"] == material_id) and (not location_id or r["location_id"] == location_id)]


@app.get("/stock/summary")
@db_retry
def stock_summary(warehouse_id: Optional[int] = None, only_below_min: bool = False, u=Depends(need("read"))):
    with session() as s:
        return rp.stock_summary(s, warehouse_id, only_below_min)


@app.get("/movements")
@db_retry
def movements(material_id: Optional[int] = None, location_id: Optional[int] = None, type: Optional[str] = None,
              document_id: Optional[int] = None, request_id: Optional[int] = None, date_from: Optional[date] = None,
              date_to: Optional[date] = None, limit: int = Query(500, ge=1, le=5000), offset: int = Query(0, ge=0),
              u=Depends(need("report"))):
    with session() as s:
        return rp.movements_rows(s, material_id=material_id, location_id=location_id, type=type, document_id=document_id,
                                 request_id=request_id, date_from=date_from, date_to=date_to, limit=limit, offset=offset)


@app.get("/documents")
@db_retry
def documents(type: Optional[str] = None, limit: int = Query(200, ge=1, le=2000), offset: int = Query(0, ge=0),
              u=Depends(need("report"))):
    q = (select(Document, User.full_name).join(User, User.id == Document.user_id).order_by(Document.id.desc())
         .limit(limit).offset(offset))
    if type:
        q = q.where(Document.type == type)
    with session() as s:
        return [row(d) | {"number": st.number(d.type, d.id), "user": n} for d, n in s.execute(q)]


@app.get("/documents/{id}")
@db_retry
def document(id: int, u=Depends(need("report"))):
    with session() as s:
        d = st.get_or_404(s, Document, id, "Документ")
        return row(d) | {"number": st.number(d.type, d.id), "movements": rp.movements_rows(s, document_id=id, limit=0)[::-1]}


# ------------------------------------------------------------------ поступление, перемещение, выдача
@app.post("/receipts")
@db_retry
def receipt(d: ReceiptIn, u=Depends(need("stock"))):
    with session() as s, s.begin():
        return st.do_receipt(s, u, d)


@app.post("/transfers")
@db_retry
def transfer(d: TransferIn, u=Depends(need("stock"))):
    with session() as s, s.begin():
        return st.do_transfer(s, u, d)


@app.post("/issues")
@db_retry
def issue(d: IssueIn, u=Depends(need("stock"))):
    """Выдача без потребности и без резерва — только из свободного остатка."""
    with session() as s, s.begin():
        return st.do_direct_issue(s, u, d)


@app.post("/returns")
@db_retry
def make_return(d: SettleIn, u=Depends(need("stock"))):
    with session() as s, s.begin():
        return st.do_settle(s, u, d, "return")


@app.post("/consumptions")
@db_retry
def consume(d: SettleIn, u=Depends(need("stock"))):
    with session() as s, s.begin():
        return st.do_settle(s, u, d, "consumption")


@app.get("/issue_lines")
@db_retry
def issue_lines(all: bool = False, recipient_id: Optional[int] = None, material_id: Optional[int] = None,
                u=Depends(need("stock"))):
    q = (select(IssueLine, Material.code, Material.name, Unit.name, Document.type)
         .join(Material, Material.id == IssueLine.material_id).join(Unit, Unit.id == Material.unit_id)
         .join(Document, Document.id == IssueLine.document_id).order_by(IssueLine.id.desc()))
    if not all:
        q = q.where(IssueLine.quantity > IssueLine.returned + IssueLine.consumed)
    if recipient_id:
        q = q.where(IssueLine.to_location_id == recipient_id)
    if material_id:
        q = q.where(IssueLine.material_id == material_id)
    with session() as s:
        paths = st.loc_paths(s)
        return [row(i) | {"code": c, "material": n, "unit": un, "recipient": paths[i.to_location_id],
                          "from_location": paths.get(i.from_location_id, ""), "document": st.number(dt, i.document_id),
                          "amount": st.money(i.quantity * i.unit_cost),
                          "open": i.quantity - i.returned - i.consumed} for i, c, n, un, dt in s.execute(q)]


# ------------------------------------------------------------------ потребности и резервы
def _request_card(s, r: Request) -> dict:
    paths = st.loc_paths(s)
    rs = st.reserved_sums(s, r.id)
    lines = []
    for l, code, name, unit in s.execute(select(RequestLine, Material.code, Material.name, Unit.name)
                                         .join(Material, Material.id == RequestLine.material_id)
                                         .join(Unit, Unit.id == Material.unit_id)
                                         .where(RequestLine.request_id == r.id).order_by(RequestLine.id)):
        lines.append({"id": l.id, "material_id": l.material_id, "code": code, "material": name, "unit": unit,
                      "quantity": l.quantity, "reserved": rs.get(l.id, st.ZERO), "issued": l.issued,
                      "outstanding": l.quantity - l.issued})
    rvs = [{"id": x.id, "request_line_id": x.request_line_id, "material_id": x.material_id, "location_id": x.location_id,
            "location": paths[x.location_id], "quantity": x.quantity}
           for x in s.scalars(select(Reservation).where(Reservation.request_id == r.id).order_by(Reservation.id))]
    author = s.get(User, r.author_id).full_name
    docs = [row(d) | {"number": st.number(d.type, d.id)}
            for d in s.scalars(select(Document).where(Document.request_id == r.id).order_by(Document.id))]
    return row(r) | {"destination": paths[r.destination_id], "author": author, "lines": lines, "reservations": rvs,
                     "documents": docs}


def _own_request(s, id: int, u: dict) -> Request:
    r = st.load_request(s, id)
    if u["role"] == "requester" and r.author_id != u["id"]:
        raise HTTPException(403, "Это чужая потребность")
    return r


@app.post("/requests")
@db_retry
def create_request(d: RequestIn, u=Depends(need("request"))):
    with session() as s, s.begin():
        r = st.create_request(s, u, d)
        return _request_card(s, r)


@app.get("/requests")
@db_retry
def requests(status: Optional[str] = None, u=Depends(need("read"))):
    with session() as s:
        paths = st.loc_paths(s)
        q = select(Request, User.full_name).join(User, User.id == Request.author_id).order_by(Request.id.desc())
        if u["role"] == "requester":
            q = q.where(Request.author_id == u["id"])
        if status:
            q = q.where(Request.status == status)
        counts = {k: v for k, v in s.execute(select(RequestLine.request_id, func.count()).group_by(RequestLine.request_id))}
        return [row(r) | {"author": a, "destination": paths.get(r.destination_id, ""), "lines_count": counts.get(r.id, 0),
                          "status_title": rp.STATUS_TITLES.get(r.status, r.status)} for r, a in s.execute(q)]


@app.get("/requests/{id}")
@db_retry
def request_card(id: int, u=Depends(need("read"))):
    with session() as s:
        return _request_card(s, _own_request(s, id, u))


@app.post("/requests/{id}/reserve")
@db_retry
def reserve(id: int, d: ReserveIn, u=Depends(need("stock"))):
    with session() as s, s.begin():
        return st.do_reserve(s, u, id, d)


@app.post("/requests/{id}/release")
@db_retry
def release(id: int, d: ReleaseIn, u=Depends(need("stock"))):
    with session() as s, s.begin():
        return st.do_release(s, u, id, d)


@app.post("/requests/{id}/issue")
@db_retry
def issue_request(id: int, d: RequestIssueIn, u=Depends(need("stock"))):
    with session() as s, s.begin():
        return st.do_request_issue(s, u, id, d)


@app.post("/requests/{id}/close")
@db_retry
def close_request(id: int, d: RequestCloseIn, u=Depends(need("stock"))):
    """Закрыть потребность с недовыдачей: резервы снимаются, потребность выходит из работы."""
    with session() as s, s.begin():
        return st.close_request(s, u, id, d, cancel=False)


@app.post("/requests/{id}/cancel")
@db_retry
def cancel_request(id: int, d: RequestCloseIn, u=Depends(need("request"))):
    """Отменить потребность (до выдачи). Заявитель — только свою и только пока по ней нет резервов."""
    with session() as s, s.begin():
        r = _own_request(s, id, u)
        if u["role"] == "requester" and r.status != "new":
            raise HTTPException(403, "По потребности уже идёт работа — обратитесь к кладовщику")
        return st.close_request(s, u, id, d, cancel=True)


@app.get("/reservations")
@db_retry
def reservations(request_id: Optional[int] = None, material_id: Optional[int] = None, u=Depends(need("stock"))):
    q = (select(Reservation, Material.code, Material.name, Unit.name)
         .join(Material, Material.id == Reservation.material_id).join(Unit, Unit.id == Material.unit_id)
         .where(Reservation.quantity > 0).order_by(Reservation.id))
    if request_id:
        q = q.where(Reservation.request_id == request_id)
    if material_id:
        q = q.where(Reservation.material_id == material_id)
    with session() as s:
        paths = st.loc_paths(s)
        return [row(r) | {"code": c, "material": n, "unit": un, "location": paths[r.location_id]}
                for r, c, n, un in s.execute(q)]


# ------------------------------------------------------------------ инвентаризация
@app.post("/inventories")
@db_retry
def create_inventory(d: InventoryIn, u=Depends(need("inventory"))):
    with session() as s, s.begin():
        inv = st.inv_create(s, u, d)
        return row(inv) | {"lines_count": s.scalar(select(func.count()).select_from(InventoryLine)
                                                  .where(InventoryLine.inventory_id == inv.id))}


@app.get("/inventories")
@db_retry
def inventories(u=Depends(need("read"))):
    with session() as s:
        wh = {w.id: w.name for w in s.scalars(select(Warehouse))}
        stats = {i: (n, c) for i, n, c in s.execute(select(
            InventoryLine.inventory_id, func.count(), func.count(InventoryLine.counted)).group_by(InventoryLine.inventory_id))}
        return [row(i) | {"warehouse": wh[i.warehouse_id], "lines_count": stats.get(i.id, (0, 0))[0],
                          "counted_count": stats.get(i.id, (0, 0))[1]}
                for i in s.scalars(select(InventoryCount).order_by(InventoryCount.id.desc()))]


@app.get("/inventories/{id}")
@db_retry
def inventory(id: int, u=Depends(need("read"))):
    with session() as s:
        st.get_or_404(s, InventoryCount, id, "Инвентаризация")
        inv, lines = rp.inventory_data(s, id)
        done = inv.status == "completed"
        return row(inv) | {"warehouse": s.get(Warehouse, inv.warehouse_id).name, "lines": lines,
                           "surplus_amount": sum((l["amount"] for l in lines if (l["difference"] or 0) > 0), st.ZERO) if done else None,
                           "shortage_amount": -sum((l["amount"] for l in lines if (l["difference"] or 0) < 0), st.ZERO) if done else None,
                           "document": st.number("inventory", inv.document_id) if inv.document_id else None}


@app.put("/inventories/{id}/counts")
@db_retry
def inventory_counts(id: int, d: CountsIn, u=Depends(need("inventory"))):
    with session() as s, s.begin():
        inv = st.inv_open(s, id)
        return {"saved": st.inv_set_counts(s, inv, d.lines)}


@app.post("/inventories/{id}/complete")
@db_retry
def inventory_complete(id: int, u=Depends(need("inventory"))):
    """Проводит расхождения: излишки — оприходование, недостача — списание, по средней стоимости."""
    with session() as s, s.begin():
        return st.inv_complete(s, u, st.inv_open(s, id))


@app.post("/inventories/{id}/cancel")
@db_retry
def inventory_cancel(id: int, u=Depends(need("inventory"))):
    with session() as s, s.begin():
        inv = st.inv_open(s, id)
        inv.status = "cancelled"
        return {"id": id, "status": inv.status}


# ------------------------------------------------------------------ главная панель
@app.get("/dashboard")
@db_retry
def dashboard(u=Depends(need("read"))):
    """Показатели главной панели — всё считается из БД с учётом прав роли (None — раздел недоступен роли)."""
    with session() as s:
        return rp.dashboard(s, u)


# ------------------------------------------------------------------ отчёты
@app.get("/reports/annual")
@db_retry
def annual(year: int = Query(ge=2000, le=2100), warehouse_id: Optional[int] = None, u=Depends(need("report"))):
    with session() as s:
        return rp.annual_statement(s, year, warehouse_id)


@app.get("/reports/annual.xlsx")
@db_retry
def annual_xlsx(year: int = Query(ge=2000, le=2100), warehouse_id: Optional[int] = None, u=Depends(need("report"))):
    with session() as s:
        return xlsx(rp.annual_xlsx(s, year, warehouse_id), f"Годовая_выписка_{year}.xlsx")


@app.get("/reports/stock.xlsx")
@db_retry
def stock_xlsx(warehouse_id: Optional[int] = None, u=Depends(need("report"))):
    with session() as s:
        return xlsx(rp.stock_xlsx(s, warehouse_id), f"Остатки_на_{date.today():%d.%m.%Y}.xlsx")


@app.get("/reports/movements.xlsx")
@db_retry
def movements_xlsx(material_id: Optional[int] = None, type: Optional[str] = None, date_from: Optional[date] = None,
                   date_to: Optional[date] = None, u=Depends(need("report"))):
    with session() as s:
        return xlsx(rp.movements_xlsx(s, material_id=material_id, type=type, date_from=date_from, date_to=date_to),
                    "Журнал_операций.xlsx")


@app.get("/reports/requests.xlsx")
@db_retry
def requests_xlsx(u=Depends(need("report"))):
    with session() as s:
        return xlsx(rp.requests_xlsx(s), "Потребности.xlsx")


@app.get("/reports/inventory/{id}.xlsx")
@db_retry
def inventory_xlsx(id: int, u=Depends(need("report"))):
    with session() as s:
        st.get_or_404(s, InventoryCount, id, "Инвентаризация")
        return xlsx(rp.inventory_xlsx(s, id), f"Инвентаризация_{id}.xlsx")
