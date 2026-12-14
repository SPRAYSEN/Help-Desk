"""Схемы входных данных API."""
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
OptText = Optional[Annotated[str, StringConstraints(strip_whitespace=True)]]
Qty = Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=3)]
Price = Annotated[Decimal, Field(ge=0, max_digits=16, decimal_places=4)]
Role = Literal["admin", "stockkeeper", "requester", "accountant"]


class In(BaseModel):
    model_config = ConfigDict(extra="forbid")  # опечатка в имени поля — ошибка, а не молча проигнорированное поле


# ---- пользователи
class LoginIn(In):
    login: Text
    password: str


class UserIn(LoginIn):
    full_name: Text
    role: Role
    must_change_password: bool = True


class UserPatch(In):
    full_name: Optional[Text] = None
    role: Optional[Role] = None
    is_active: Optional[bool] = None
    password: Optional[str] = None  # сброс пароля администратором (пользователь обязан сменить его при входе)


class PasswordIn(In):
    old_password: str
    new_password: str


# ---- справочники
class UnitIn(In):
    name: Text
    allow_fraction: bool = True


class CategoryIn(In):
    name: Text
    description: OptText = None


class MaterialIn(In):
    code: Text
    name: Text
    category_id: int
    unit_id: int
    min_stock: Decimal = Field(default=Decimal(0), ge=0, max_digits=14, decimal_places=3)
    description: OptText = None
    manufacturer: OptText = None
    part_number: OptText = None
    applicability: OptText = None
    storage_conditions: OptText = None
    shelf_life_days: Optional[int] = Field(default=None, gt=0)


class MaterialPatch(In):
    name: Optional[Text] = None
    category_id: Optional[int] = None
    unit_id: Optional[int] = None
    min_stock: Optional[Decimal] = Field(default=None, ge=0, max_digits=14, decimal_places=3)
    is_active: Optional[bool] = None
    description: OptText = None
    manufacturer: OptText = None
    part_number: OptText = None
    applicability: OptText = None
    storage_conditions: OptText = None
    shelf_life_days: Optional[int] = Field(default=None, gt=0)


class WarehouseIn(In):
    code: Text
    name: Text
    address: OptText = None


class WarehousePatch(In):
    name: Optional[Text] = None
    address: OptText = None
    is_active: Optional[bool] = None


class LocationIn(In):
    warehouse_id: Optional[int] = None
    parent_id: Optional[int] = None
    code: Text
    name: Text
    kind: Literal["storage", "external"]


class LocationPatch(In):
    name: Optional[Text] = None
    is_active: Optional[bool] = None


# ---- складские документы
class ReceiptLineIn(In):
    material_id: int
    quantity: Qty
    unit_price: Price                      # цена за единицу без НДС — основа учёта стоимости
    location_id: Optional[int] = None      # если не указано — берётся to_location_id документа


class ReceiptIn(In):
    basis: Text
    to_location_id: Optional[int] = None
    counterparty: OptText = None
    basis_doc_no: OptText = None
    basis_doc_date: Optional[date] = None
    lines: list[ReceiptLineIn] = Field(min_length=1)


class TransferLineIn(In):
    material_id: int
    quantity: Qty
    from_location_id: int
    to_location_id: int


class TransferIn(In):
    basis: Text
    lines: list[TransferLineIn] = Field(min_length=1)


class IssueLineIn(In):
    material_id: int
    location_id: int                       # откуда выдаём
    quantity: Qty


class IssueIn(In):                          # выдача без потребности и без резерва
    basis: Text
    to_location_id: int
    basis_doc_no: OptText = None
    lines: list[IssueLineIn] = Field(min_length=1)


class SettleLineIn(In):
    issue_line_id: int
    quantity: Qty
    location_id: Optional[int] = None       # куда вернуть (обязательно для возврата)


class SettleIn(In):
    basis: Text = "Фактическая операция"
    lines: list[SettleLineIn] = Field(min_length=1)


# ---- потребности и резервы
class RequestLineIn(In):
    material_id: int
    quantity: Qty


class RequestIn(In):
    basis: Text
    destination_id: int                     # получатель / участок (external)
    needed_by: Optional[date] = None
    comment: OptText = None
    lines: list[RequestLineIn] = Field(min_length=1)


class ReserveLineIn(In):
    request_line_id: int
    location_id: int
    quantity: Qty


class ReserveIn(In):
    lines: Optional[list[ReserveLineIn]] = None   # не указано — автоматический подбор по остаткам
    warehouse_id: Optional[int] = None            # ограничить автоподбор складом


class ReleaseLineIn(In):
    reservation_id: int
    quantity: Optional[Qty] = None                # не указано — снять весь резерв


class ReleaseIn(In):
    lines: Optional[list[ReleaseLineIn]] = None   # не указано — снять все резервы потребности


class RequestIssueLineIn(In):
    request_line_id: int
    location_id: int
    quantity: Qty


class RequestIssueIn(In):
    lines: Optional[list[RequestIssueLineIn]] = None  # не указано — выдать всё зарезервированное
    comment: OptText = None


class RequestCloseIn(In):
    comment: OptText = None


# ---- инвентаризация
class InventoryIn(In):
    warehouse_id: int
    root_location_id: Optional[int] = None    # не указано — весь склад
    title: Text
    comment: OptText = None


class CountLineIn(In):
    material_id: int
    location_id: int
    counted: Decimal = Field(ge=0, max_digits=14, decimal_places=3)


class CountsIn(In):
    lines: list[CountLineIn] = Field(min_length=1)
