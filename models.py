"""Модели БД.

Контур учёта:
  Balance (остаток по материалу и месту: физический + резерв)  ← изменяется только через stock.move()/reserve()
  Movement (неизменяемый журнал; БД-триггер запрещает UPDATE/DELETE) — источник истины для отчётов
  Document (основание операции) ← Movement.document_id
Стоимость: средневзвешенная по материалу (Material.avg_cost), в журнале у каждой операции unit_cost и amount.
"""
from datetime import date, datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import CheckConstraint, ForeignKey, Index, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from db import Base, C, M, Q

now = func.now()


def fk(t, **kw):
    return mapped_column(ForeignKey(t), **kw)


# ------------------------------------------------------------ пользователи
class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    login: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]
    full_name: Mapped[str]
    role: Mapped[str]
    is_active: Mapped[bool] = mapped_column(default=True)
    must_change_password: Mapped[bool] = mapped_column(default=False)
    failed_attempts: Mapped[int] = mapped_column(default=0)
    locked_until: Mapped[Optional[datetime]]
    created_at: Mapped[datetime] = mapped_column(server_default=now)


# ------------------------------------------------------------ справочники
class Unit(Base):
    __tablename__ = "units"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    allow_fraction: Mapped[bool] = mapped_column(default=True)  # False для штучных единиц


class Category(Base):
    __tablename__ = "material_categories"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    description: Mapped[Optional[str]]


class Material(Base):  # карточка материала
    __tablename__ = "materials"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    category_id: Mapped[int] = fk("material_categories.id")
    unit_id: Mapped[int] = fk("units.id")
    min_stock: Mapped[Decimal] = mapped_column(Q, default=0)           # неснижаемый остаток (по всем складам)
    is_active: Mapped[bool] = mapped_column(default=True)
    description: Mapped[Optional[str]]
    manufacturer: Mapped[Optional[str]]
    part_number: Mapped[Optional[str]]                                 # артикул / партномер производителя
    applicability: Mapped[Optional[str]]                               # к какому оборудованию применяется
    storage_conditions: Mapped[Optional[str]]
    shelf_life_days: Mapped[Optional[int]]
    avg_cost: Mapped[Decimal] = mapped_column(C, default=0)            # текущая средневзвешенная цена единицы
    created_at: Mapped[datetime] = mapped_column(server_default=now)


class Warehouse(Base):
    __tablename__ = "warehouses"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    address: Mapped[Optional[str]]
    is_active: Mapped[bool] = mapped_column(default=True)


class Location(Base):
    """kind='storage' — физическое место на складе (склад → стеллаж → полка → ячейка, вложенность через parent_id);
    kind='external' — получатель / участок, где материал находится после выдачи."""
    __tablename__ = "storage_locations"
    __table_args__ = (
        # В PostgreSQL NULL в UNIQUE считаются различными, поэтому код верхнего уровня раньше можно было дублировать.
        Index("uq_location_code", text("coalesce(warehouse_id, 0)"), text("coalesce(parent_id, 0)"), "code", unique=True),
        CheckConstraint("(kind = 'storage' AND warehouse_id IS NOT NULL) OR (kind = 'external' AND warehouse_id IS NULL)",
                        name="ck_locations_kind"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    warehouse_id: Mapped[Optional[int]] = mapped_column(ForeignKey("warehouses.id"))
    parent_id: Mapped[Optional[int]] = mapped_column(ForeignKey("storage_locations.id"))
    code: Mapped[str]
    name: Mapped[str]
    kind: Mapped[str]
    is_active: Mapped[bool] = mapped_column(default=True)


# ------------------------------------------------------------ остатки
class Balance(Base):
    __tablename__ = "stock_balances"
    __table_args__ = (UniqueConstraint("material_id", "location_id"),
                      CheckConstraint("on_hand >= 0 AND reserved >= 0 AND reserved <= on_hand"))
    id: Mapped[int] = mapped_column(primary_key=True)
    material_id: Mapped[int] = fk("materials.id")
    location_id: Mapped[int] = fk("storage_locations.id", index=True)
    on_hand: Mapped[Decimal] = mapped_column(Q, default=0)
    reserved: Mapped[Decimal] = mapped_column(Q, default=0)
    updated_at: Mapped[datetime] = mapped_column(server_default=now, onupdate=now)


# ------------------------------------------------------------ потребности и резервы
class Request(Base):
    """Потребность в материалах. status: new → partially_reserved → reserved → partially_issued → issued;
    а также closed (закрыта с недовыдачей) и cancelled (отменена до выдачи)."""
    __tablename__ = "material_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    author_id: Mapped[int] = fk("users.id")
    basis: Mapped[str]
    destination_id: Mapped[int] = fk("storage_locations.id")
    status: Mapped[str] = mapped_column(default="new")
    needed_by: Mapped[Optional[date]]
    comment: Mapped[Optional[str]]
    created_at: Mapped[datetime] = mapped_column(server_default=now)


class RequestLine(Base):
    __tablename__ = "request_lines"
    __table_args__ = (UniqueConstraint("request_id", "material_id"),
                      CheckConstraint("quantity > 0 AND issued >= 0 AND issued <= quantity"))
    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = fk("material_requests.id", index=True)
    material_id: Mapped[int] = fk("materials.id")
    quantity: Mapped[Decimal] = mapped_column(Q)                       # требуется
    issued: Mapped[Decimal] = mapped_column(Q, default=0)              # выдано нарастающим итогом


class Reservation(Base):
    __tablename__ = "reservations"
    __table_args__ = (UniqueConstraint("request_line_id", "location_id"),
                      CheckConstraint("quantity >= 0", name="ck_reservations_qty"))
    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = fk("material_requests.id", index=True)
    request_line_id: Mapped[int] = fk("request_lines.id")
    material_id: Mapped[int] = fk("materials.id")
    location_id: Mapped[int] = fk("storage_locations.id")
    quantity: Mapped[Decimal] = mapped_column(Q)                       # остаток резерва


# ------------------------------------------------------------ документы и журнал
class Document(Base):
    """Основание операции: receipt, transfer, issue, return, consumption, reserve, unreserve, inventory."""
    __tablename__ = "documents"
    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[str]
    basis: Mapped[str]
    user_id: Mapped[int] = fk("users.id")
    created_at: Mapped[datetime] = mapped_column(server_default=now, index=True)
    request_id: Mapped[Optional[int]] = mapped_column(ForeignKey("material_requests.id"))
    counterparty: Mapped[Optional[str]]        # поставщик (для поступления)
    basis_doc_no: Mapped[Optional[str]]        # номер первичного документа (накладная, акт, заявка)
    basis_doc_date: Mapped[Optional[date]]
    comment: Mapped[Optional[str]]


class IssueLine(Base):
    __tablename__ = "issue_lines"
    __table_args__ = (CheckConstraint("returned >= 0 AND consumed >= 0 AND returned + consumed <= quantity",
                                      name="ck_issue_lines_balance"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = fk("documents.id", index=True)
    request_line_id: Mapped[Optional[int]] = mapped_column(ForeignKey("request_lines.id"))
    material_id: Mapped[int] = fk("materials.id")
    from_location_id: Mapped[Optional[int]] = mapped_column(ForeignKey("storage_locations.id"))
    to_location_id: Mapped[int] = fk("storage_locations.id")
    quantity: Mapped[Decimal] = mapped_column(Q)
    returned: Mapped[Decimal] = mapped_column(Q, default=0)
    consumed: Mapped[Decimal] = mapped_column(Q, default=0)
    unit_cost: Mapped[Decimal] = mapped_column(C, default=0)           # себестоимость единицы на момент выдачи


class Movement(Base):
    """Неизменяемый журнал (триггер в БД). Типы, меняющие остаток: receipt, transfer, issue, return,
    consumption, inventory_surplus, inventory_shortage. reserve/unreserve меняют только резерв."""
    __tablename__ = "stock_movements"
    __table_args__ = (CheckConstraint("quantity > 0", name="ck_movements_qty"),
                      Index("ix_movements_mat_created", "material_id", "created_at"))
    id: Mapped[int] = mapped_column(primary_key=True)
    material_id: Mapped[int] = fk("materials.id")
    type: Mapped[str] = mapped_column(index=True)
    quantity: Mapped[Decimal] = mapped_column(Q)
    unit_cost: Mapped[Decimal] = mapped_column(C, default=0)
    amount: Mapped[Decimal] = mapped_column(M, default=0)
    from_location_id: Mapped[Optional[int]] = mapped_column(ForeignKey("storage_locations.id"))
    to_location_id: Mapped[Optional[int]] = mapped_column(ForeignKey("storage_locations.id"))
    document_id: Mapped[int] = fk("documents.id", index=True)
    request_id: Mapped[Optional[int]] = mapped_column(ForeignKey("material_requests.id"))
    issue_line_id: Mapped[Optional[int]] = mapped_column(ForeignKey("issue_lines.id"))
    user_id: Mapped[int] = fk("users.id")
    created_at: Mapped[datetime] = mapped_column(server_default=now, index=True)


# ------------------------------------------------------------ инвентаризация
class InventoryCount(Base):
    """status: open (места заморожены, идёт подсчёт) → completed | cancelled."""
    __tablename__ = "inventory_counts"
    id: Mapped[int] = mapped_column(primary_key=True)
    warehouse_id: Mapped[int] = fk("warehouses.id")
    root_location_id: Mapped[Optional[int]] = mapped_column(ForeignKey("storage_locations.id"))
    title: Mapped[str]
    comment: Mapped[Optional[str]]
    status: Mapped[str] = mapped_column(default="open", index=True)
    created_by: Mapped[int] = fk("users.id")
    created_at: Mapped[datetime] = mapped_column(server_default=now)
    completed_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"))
    completed_at: Mapped[Optional[datetime]]
    document_id: Mapped[Optional[int]] = mapped_column(ForeignKey("documents.id"))


class InventoryLocation(Base):  # места, входящие в инвентаризацию (заморожены, пока она открыта)
    __tablename__ = "inventory_locations"
    inventory_id: Mapped[int] = mapped_column(ForeignKey("inventory_counts.id"), primary_key=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("storage_locations.id"), primary_key=True, index=True)


class InventoryLine(Base):
    __tablename__ = "inventory_lines"
    __table_args__ = (UniqueConstraint("inventory_id", "material_id", "location_id"),
                      CheckConstraint("counted IS NULL OR counted >= 0"))
    id: Mapped[int] = mapped_column(primary_key=True)
    inventory_id: Mapped[int] = fk("inventory_counts.id", index=True)
    material_id: Mapped[int] = fk("materials.id")
    location_id: Mapped[int] = fk("storage_locations.id")
    expected: Mapped[Decimal] = mapped_column(Q)                       # учётный остаток
    counted: Mapped[Optional[Decimal]] = mapped_column(Q)              # фактический остаток
    difference: Mapped[Optional[Decimal]] = mapped_column(Q)           # заполняется при завершении
    unit_cost: Mapped[Optional[Decimal]] = mapped_column(C)
    amount: Mapped[Optional[Decimal]] = mapped_column(M)               # стоимость расхождения
