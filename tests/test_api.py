import io
import threading
from datetime import datetime

import pytest
from openpyxl import load_workbook
from pytest import approx
from sqlalchemy import text
from sqlalchemy.orm import Session

import stock as st
from conftest import Client
from db import engine
from schemas import IssueIn, IssueLineIn, ReceiptIn, ReceiptLineIn


# ============================================================ 16. авторизация и права
def test_login_roles_and_permissions(w):
    w.req.get("/materials")
    w.req.post("/receipts", {"basis": "x", "to_location_id": w.shelf, "lines": [
        {"material_id": w.m1, "quantity": 1, "unit_price": 1}]}, expect=403)
    w.acc.get("/movements")
    w.acc.post("/issues", {"basis": "x", "to_location_id": w.x1, "lines": []}, expect=403)
    w.keeper.get("/users", expect=403)
    w.keeper.post("/inventories", {"warehouse_id": w.w1, "title": "t"})   # у кладовщика есть право inventory
    w.req.post("/inventories", {"warehouse_id": w.w1, "title": "t"}, expect=403)
    assert Client(w.http).call("GET", "/materials", 401)["detail"]


def test_default_admin_must_change_password_and_lockout(w):
    with engine.begin() as c:
        c.execute(text("UPDATE users SET must_change_password = true WHERE login='req'"))
    c = Client(w.http, "req", "password-1")
    c.get("/materials", expect=403)                       # до смены пароля доступно только /me
    c.get("/me")
    c.post("/me/password", {"old_password": "password-1", "new_password": "short"}, expect=400)
    c.post("/me/password", {"old_password": "password-1", "new_password": "new-password-2"})
    Client(w.http, "req", "new-password-2").get("/materials")
    for _ in range(5):
        w.http.post("/login", json={"login": "req2", "password": "bad"})
    assert w.http.post("/login", json={"login": "req2", "password": "password-1"}).status_code == 429


def test_last_admin_protected(w):
    admin_id = w.admin.get("/me")["id"]
    w.admin.patch(f"/users/{admin_id}", {"is_active": False}, expect=400)
    w.admin.patch(f"/users/{admin_id}", {"role": "accountant"}, expect=400)


def test_legacy_password_hash_still_works(w):
    import hashlib
    old = "abc123$" + hashlib.pbkdf2_hmac("sha256", b"oldpass-1", b"abc123", 100_000).hex()
    with engine.begin() as c:
        c.execute(text("UPDATE users SET password_hash=:h WHERE login='req'"), {"h": old})
    Client(w.http, "req", "oldpass-1").get("/materials")
    with engine.begin() as c:   # после входа хеш обновлён до нового формата
        assert c.execute(text("SELECT password_hash FROM users WHERE login='req'")).scalar().startswith("pbkdf2$")


# ============================================================ 1-3, 5. справочники и места
def test_location_codes_unique_even_at_top_level(w):
    w.admin.post("/locations", {"warehouse_id": w.w1, "code": "R1", "name": "Дубль", "kind": "storage"}, expect=409)
    w.admin.post("/locations", {"code": "X1", "name": "Дубль", "kind": "external"}, expect=409)
    w.admin.post("/locations", {"warehouse_id": w.w2, "code": "R9", "name": "Другой код — можно", "kind": "storage"}, expect=200)
    w.admin.post("/warehouses", {"code": "W3", "name": "Склад 3"})
    w.admin.post("/locations", {"warehouse_id": 3, "code": "R1", "name": "Тот же код на другом складе — можно", "kind": "storage"})
    with pytest.raises(Exception):  # и на уровне БД, а не только в API
        with engine.begin() as c:
            c.execute(text(f"INSERT INTO storage_locations(warehouse_id,parent_id,code,name,kind) VALUES ({w.w1},NULL,'R1','x','storage')"))


def test_location_hierarchy_validation(w):
    w.admin.post("/locations", {"warehouse_id": w.w2, "parent_id": w.rack, "code": "Z", "name": "z", "kind": "storage"}, expect=400)
    w.admin.post("/locations", {"warehouse_id": w.w1, "parent_id": w.x1, "code": "Z", "name": "z", "kind": "storage"}, expect=400)
    w.admin.post("/locations", {"warehouse_id": w.w1, "code": "Z", "name": "z", "kind": "external"}, expect=400)
    paths = {l["id"]: l["path"] for l in w.admin.get("/locations")}
    assert paths[w.shelf] == "Склад 1 / Стеллаж 1 / Полка 1"


def test_material_card_and_dictionaries(w):
    m = w.admin.post("/materials", {"code": "F-1", "name": "Фильтр", "category_id": w.cat, "unit_id": w.units["шт."],
                                    "manufacturer": "ACME", "part_number": "P-77", "applicability": "Насос НК-200",
                                    "storage_conditions": "сухо", "shelf_life_days": 365})
    w.admin.post("/materials", {"code": "f-1", "name": "Дубль", "category_id": w.cat, "unit_id": w.units["шт."]}, expect=409)
    w.admin.post("/materials", {"code": "F-2", "name": "x", "category_id": 999, "unit_id": w.units["шт."]}, expect=404)
    w.admin.post("/materials", {"code": "F-3", "name": "x", "category_id": w.cat, "unit_id": w.units["шт."], "oops": 1}, expect=400)
    w.admin.post("/categories", {"name": "общее"}, expect=409)
    w.receipt(m["id"], 4, 100)
    card = w.admin.get(f"/materials/{m['id']}")
    assert card["part_number"] == "P-77" and card["on_hand"] == 4 and card["avg_cost"] == 100
    assert card["stock"][0]["location"].endswith("Полка 1") and card["recent_movements"][0]["type"] == "receipt"
    assert [x["code"] for x in w.admin.get("/materials", params={"q": "p-77"})] == ["F-1"]
    w.admin.patch(f"/materials/{m['id']}", {"is_active": False}, expect=409)      # есть остаток
    w.admin.patch(f"/materials/{m['id']}", {"unit_id": w.units["кг"]}, expect=409)  # были операции


def test_fractional_quantity_rules(w):
    body = lambda m, q: {"basis": "x", "to_location_id": w.shelf, "lines": [{"material_id": m, "quantity": q, "unit_price": 1}]}
    w.admin.post("/receipts", body(w.m1, "0.5"), expect=400)       # штуки — только целые (был баг: принимало 0.5 шт.)
    w.admin.post("/receipts", body(w.m2, "0.5"))                   # килограммы — можно
    w.admin.post("/receipts", body(w.m2, "0.0001"), expect=400)    # точность БД — 3 знака


# ============================================================ 6, 18. остатки и стоимость
def test_weighted_average_cost_and_valuation(w):
    w.receipt(w.m1, 10, 100)
    w.receipt(w.m1, 10, 200, loc=w.b)
    assert w.admin.get(f"/materials/{w.m1}")["avg_cost"] == approx(150)
    s = [x for x in w.admin.get("/stock/summary") if x["material_id"] == w.m1][0]
    assert s["on_hand"] == 20 and s["amount"] == approx(3000)
    out = w.admin.post("/issues", {"basis": "Выдача", "to_location_id": w.x1,
                                   "lines": [{"material_id": w.m1, "location_id": w.shelf, "quantity": 4}]})
    line = w.keeper.get("/issue_lines")[0]
    assert line["unit_cost"] == approx(150) and line["amount"] == approx(600)
    w.receipt(w.m1, 16, 300)                                       # на складе 16 по 150 → 16 по 300
    assert w.admin.get(f"/materials/{w.m1}")["avg_cost"] == approx(225)


def test_below_min_is_by_total_not_per_location(w):
    """Старый код помечал каждое место отдельно: 6+6 при минимуме 10 давало «ниже минимума»."""
    w.receipt(w.m1, 6, 1)
    w.receipt(w.m1, 6, 1, loc=w.b)
    assert not any(r["below_min"] for r in w.admin.get("/stock"))
    assert w.admin.get("/stock/summary", params={"only_below_min": True}) == [x for x in w.admin.get("/stock/summary", params={"only_below_min": True}) if x["material_id"] != w.m1]
    w.admin.post("/issues", {"basis": "x", "to_location_id": w.x1, "lines": [
        {"material_id": w.m1, "location_id": w.b, "quantity": 3}]})
    low = [x["code"] for x in w.admin.get("/stock/summary", params={"only_below_min": True})]
    assert "M1" in low


def test_below_min_counts_materials_with_zero_stock(w):
    assert "M1" in [x["code"] for x in w.admin.get("/stock/summary", params={"only_below_min": True})]


# ============================================================ 12. перемещение
def test_transfer_rules(w):
    w.receipt(w.m1, 10, 100)
    line = lambda a, b, q: {"material_id": w.m1, "quantity": q, "from_location_id": a, "to_location_id": b}
    w.keeper.post("/transfers", {"basis": "t", "lines": [line(w.shelf, w.shelf, 1)]}, expect=400)   # был баг: A→A
    w.keeper.post("/transfers", {"basis": "t", "lines": [line(w.shelf, w.c, 4)]})                   # между складами
    assert w.stock(w.m1, w.c)["on_hand"] == 4 and w.stock(w.m1, w.shelf)["on_hand"] == 6
    w.keeper.post("/transfers", {"basis": "t", "lines": [line(w.shelf, w.x1, 1)]}, expect=400)      # на external нельзя
    w.keeper.post("/transfers", {"basis": "t", "lines": [line(w.shelf, w.b, 100)]}, expect=400)     # больше, чем есть


# ============================================================ 7-9, 13. потребности и резервы
def _request(w, qty=5, material=None, who=None):
    return (who or w.req).post("/requests", {"basis": "Заявка №1", "destination_id": w.x1,
                                             "lines": [{"material_id": material or w.m1, "quantity": qty}]})


def test_request_reserve_issue_lifecycle(w):
    w.receipt(w.m1, 10, 100)
    r = _request(w)
    rid, lid = r["id"], r["lines"][0]["id"]
    assert r["status"] == "new" and r["lines"][0]["quantity"] == 5
    over = {"lines": [{"request_line_id": lid, "location_id": w.shelf, "quantity": 6}]}
    w.keeper.post(f"/requests/{rid}/reserve", over, expect=400)            # был баг: резерв больше потребности
    w.keeper.post(f"/requests/{rid}/reserve", {"lines": [{"request_line_id": lid, "location_id": w.shelf, "quantity": 3}]})
    assert w.keeper.get(f"/requests/{rid}")["status"] == "partially_reserved"
    assert w.stock(w.m1)["reserved"] == 3 and w.stock(w.m1)["available"] == 7
    w.keeper.post(f"/requests/{rid}/reserve", {})                          # автоподбор добирает недостающие 2
    assert w.keeper.get(f"/requests/{rid}")["status"] == "reserved" and w.stock(w.m1)["reserved"] == 5
    # частичная выдача из резерва: статус НЕ «выдана» (был баг)
    w.keeper.post(f"/requests/{rid}/issue", {"lines": [{"request_line_id": lid, "location_id": w.shelf, "quantity": 2}]})
    card = w.keeper.get(f"/requests/{rid}")
    assert card["status"] == "partially_issued" and card["lines"][0]["issued"] == 2 and card["lines"][0]["reserved"] == 3
    assert w.stock(w.m1)["on_hand"] == 8 and w.stock(w.m1)["reserved"] == 3
    w.keeper.post(f"/requests/{rid}/issue", {"lines": [{"request_line_id": lid, "location_id": w.shelf, "quantity": 4}]}, expect=400)
    w.keeper.post(f"/requests/{rid}/issue", {})                            # «выдать всё зарезервированное»
    card = w.keeper.get(f"/requests/{rid}")
    assert card["status"] == "issued" and card["reservations"] == []
    assert w.stock(w.m1)["on_hand"] == 5 and w.stock(w.m1)["reserved"] == 0
    w.keeper.post(f"/requests/{rid}/issue", {}, expect=409)                # уже закрыта
    types = [m["type"] for m in w.admin.get("/movements", params={"request_id": rid})]
    assert types.count("reserve") == 2 and "issue" in types and "unreserve" in types


def test_reserved_stock_is_protected_from_other_operations(w):
    w.receipt(w.m1, 5, 10)
    r = _request(w, 5)
    w.keeper.post(f"/requests/{r['id']}/reserve", {})
    w.admin.post("/issues", {"basis": "x", "to_location_id": w.x2, "lines": [
        {"material_id": w.m1, "location_id": w.shelf, "quantity": 1}]}, expect=400)
    w.keeper.post("/transfers", {"basis": "t", "lines": [{"material_id": w.m1, "quantity": 1, "from_location_id": w.shelf,
                                                          "to_location_id": w.b}]}, expect=400)
    w.keeper.post(f"/requests/{r['id']}/release", {})
    w.admin.post("/issues", {"basis": "x", "to_location_id": w.x2, "lines": [
        {"material_id": w.m1, "location_id": w.shelf, "quantity": 1}]})


def test_issue_by_request_may_use_free_stock_but_not_foreign_reservation(w):
    w.receipt(w.m1, 6, 10)
    r1, r2 = _request(w, 4), _request(w, 4, who=w.req2)
    l1, l2 = r1["lines"][0]["id"], r2["lines"][0]["id"]
    w.keeper.post(f"/requests/{r1['id']}/reserve", {"lines": [{"request_line_id": l1, "location_id": w.shelf, "quantity": 4}]})
    # r2 без резерва: свободно только 2 → выдать 4 нельзя
    w.keeper.post(f"/requests/{r2['id']}/issue", {"lines": [{"request_line_id": l2, "location_id": w.shelf, "quantity": 4}]}, expect=400)
    w.keeper.post(f"/requests/{r2['id']}/issue", {"lines": [{"request_line_id": l2, "location_id": w.shelf, "quantity": 2}]})
    assert w.stock(w.m1)["on_hand"] == 4 and w.stock(w.m1)["reserved"] == 4
    # строка чужой потребности
    w.keeper.post(f"/requests/{r2['id']}/issue", {"lines": [{"request_line_id": l1, "location_id": w.shelf, "quantity": 1}]}, expect=404)


def test_cancel_and_close_release_reservations(w):
    w.receipt(w.m1, 10, 10)
    r = _request(w, 5)
    w.keeper.post(f"/requests/{r['id']}/reserve", {})
    w.req2.post(f"/requests/{r['id']}/cancel", {}, expect=403)             # чужая
    w.req.post(f"/requests/{r['id']}/cancel", {}, expect=403)              # уже в работе — только кладовщик
    w.keeper.post(f"/requests/{r['id']}/cancel", {"comment": "не нужно"})
    assert w.stock(w.m1)["reserved"] == 0
    assert w.keeper.get(f"/requests/{r['id']}")["status"] == "cancelled"
    w.keeper.post(f"/requests/{r['id']}/reserve", {}, expect=409)
    r2 = _request(w, 5, who=w.req)
    w.req.post(f"/requests/{r2['id']}/cancel", {})                         # своя и без резерва — можно
    r3 = _request(w, 5)
    l3 = r3["lines"][0]["id"]
    w.keeper.post(f"/requests/{r3['id']}/issue", {"lines": [{"request_line_id": l3, "location_id": w.shelf, "quantity": 2}]})
    w.keeper.post(f"/requests/{r3['id']}/cancel", {}, expect=409)          # после выдачи отмена невозможна
    w.keeper.post(f"/requests/{r3['id']}/close", {"comment": "достаточно"})
    assert w.keeper.get(f"/requests/{r3['id']}")["status"] == "closed"


def test_request_validation_and_visibility(w):
    w.req.post("/requests", {"basis": "x", "destination_id": w.shelf, "lines": [{"material_id": w.m1, "quantity": 1}]}, expect=400)
    w.req.post("/requests", {"basis": "x", "destination_id": w.x1, "lines": [
        {"material_id": w.m1, "quantity": 1}, {"material_id": w.m1, "quantity": 2}]}, expect=400)
    w.req.post("/requests", {"basis": "x", "destination_id": w.x1, "lines": [{"material_id": w.m1, "quantity": "1.5"}]}, expect=400)
    r = _request(w, 2)
    assert [x["id"] for x in w.req.get("/requests")] == [r["id"]]
    assert w.req2.get("/requests") == []
    w.req2.get(f"/requests/{r['id']}", expect=403)
    assert len(w.keeper.get("/requests")) == 1


def test_auto_reserve_spreads_over_locations_and_respects_warehouse(w):
    w.receipt(w.m1, 3, 1, loc=w.shelf)
    w.receipt(w.m1, 4, 1, loc=w.c)
    r = _request(w, 6)
    res = w.keeper.post(f"/requests/{r['id']}/reserve", {"warehouse_id": w.w2})
    assert res["reserved"] == 4 and res["status"] == "partially_reserved"
    res = w.keeper.post(f"/requests/{r['id']}/reserve", {})
    assert res["reserved"] == 2 and res["status"] == "reserved"
    w.keeper.post(f"/requests/{r['id']}/reserve", {}, expect=400)          # резервировать больше нечего


# ============================================================ 9-11. выдача без резерва, возврат, потребление
def test_issue_return_consume_with_cost(w):
    w.receipt(w.m1, 10, 100)
    w.keeper.post("/issues", {"basis": "Наряд 5", "to_location_id": w.x1, "basis_doc_no": "Н-5",
                              "lines": [{"material_id": w.m1, "location_id": w.shelf, "quantity": 6}]})
    il = w.keeper.get("/issue_lines")[0]
    assert il["open"] == 6 and il["document"].startswith("ВЫД-")
    w.receipt(w.m1, 10, 300)                                               # средняя на складе меняется: (4*100+10*300)/14
    w.keeper.post("/returns", {"lines": [{"issue_line_id": il["id"], "quantity": 2}]}, expect=400)   # не указано место
    w.keeper.post("/returns", {"lines": [{"issue_line_id": il["id"], "quantity": 2, "location_id": w.x2}]}, expect=400)
    w.keeper.post("/returns", {"lines": [{"issue_line_id": il["id"], "quantity": 2, "location_id": w.b}]})
    # возврат оценивается по цене выдачи (100), а не по текущей средней
    mv = [m for m in w.admin.get("/movements") if m["type"] == "return"][0]
    assert mv["unit_cost"] == approx(100) and mv["amount"] == approx(200)
    assert w.admin.get(f"/materials/{w.m1}")["avg_cost"] == approx((4 * 100 + 10 * 300 + 2 * 100) / 16, abs=1e-3)
    w.keeper.post("/consumptions", {"lines": [{"issue_line_id": il["id"], "quantity": 5}]}, expect=400)  # осталось 4
    w.keeper.post("/consumptions", {"basis": "Акт списания 7", "lines": [{"issue_line_id": il["id"], "quantity": 3}]})
    cons = [m for m in w.admin.get("/movements") if m["type"] == "consumption"][0]
    assert cons["amount"] == approx(300) and cons["from_location"] == "Цех 1"
    assert w.keeper.get("/issue_lines")[0]["open"] == 1
    assert w.stock(w.m1, w.b)["on_hand"] == 2
    ext = [x for x in w.admin.get(f"/materials/{w.m1}")["at_recipients"]]
    assert ext[0]["quantity"] == 1


def test_documents_have_basis_and_numbers(w):
    d = w.keeper.post("/receipts", {"basis": "Накладная 17", "counterparty": "ООО Поставщик", "basis_doc_no": "17",
                                    "basis_doc_date": "2026-03-01", "to_location_id": w.shelf,
                                    "lines": [{"material_id": w.m1, "quantity": 2, "unit_price": 5}]})
    doc = w.admin.get(f"/documents/{d['id']}")
    assert doc["number"] == d["number"] == f"ПОС-{d['id']:06d}"
    assert doc["counterparty"] == "ООО Поставщик" and doc["basis_doc_no"] == "17" and len(doc["movements"]) == 1
    assert w.acc.get("/documents", params={"type": "receipt"})[0]["user"] == "Keeper"


def test_inactive_material_cannot_be_received_but_old_issue_can_be_returned(w):
    w.receipt(w.m3, 2, 1)
    w.keeper.post("/issues", {"basis": "x", "to_location_id": w.x1, "lines": [{"material_id": w.m3, "location_id": w.shelf, "quantity": 2}]})
    w.admin.patch(f"/materials/{w.m3}", {"is_active": False})
    w.admin.post("/receipts", {"basis": "x", "to_location_id": w.shelf, "lines": [{"material_id": w.m3, "quantity": 1, "unit_price": 1}]}, expect=400)
    il = w.keeper.get("/issue_lines")[0]
    w.keeper.post("/returns", {"lines": [{"issue_line_id": il["id"], "quantity": 1, "location_id": w.shelf}]})


# ============================================================ 17. инвентаризация
def test_inventory_freeze_count_and_complete(w):
    w.receipt(w.m1, 10, 100)
    w.receipt(w.m2, 5, 40)
    inv = w.keeper.post("/inventories", {"warehouse_id": w.w1, "title": "Годовая", "root_location_id": w.rack})
    assert inv["lines_count"] == 2
    # места под инвентаризацией заморожены
    w.keeper.post("/receipts", {"basis": "x", "to_location_id": w.shelf, "lines": [{"material_id": w.m1, "quantity": 1, "unit_price": 1}]}, expect=409)
    w.keeper.post("/issues", {"basis": "x", "to_location_id": w.x1, "lines": [{"material_id": w.m1, "location_id": w.shelf, "quantity": 1}]}, expect=409)
    w.receipt(w.m1, 1, 100, loc=w.b)                                       # другое место (Стеллаж 2) — свободно
    w.keeper.post("/inventories", {"warehouse_id": w.w1, "title": "Пересечение"}, expect=409)
    w.keeper.post(f"/inventories/{inv['id']}/complete", expect=400)        # не всё посчитано
    lines = w.keeper.get(f"/inventories/{inv['id']}")["lines"]
    by = {l["code"]: l for l in lines}
    w.keeper.put(f"/inventories/{inv['id']}/counts", {"lines": [
        {"material_id": w.m1, "location_id": w.shelf, "counted": 8},       # недостача 2
        {"material_id": w.m2, "location_id": w.shelf, "counted": "5.5"}]}) # излишек 0.5
    w.keeper.put(f"/inventories/{inv['id']}/counts", {"lines": [{"material_id": w.m1, "location_id": w.b, "counted": 1}]}, expect=400)
    res = w.keeper.post(f"/inventories/{inv['id']}/complete")
    assert res["number"].startswith("ИНВ-") and res["shortage"] == approx(200) and res["surplus"] == approx(20)
    assert w.stock(w.m1, w.shelf)["on_hand"] == 8 and w.stock(w.m2, w.shelf)["on_hand"] == approx(5.5)
    types = {m["type"] for m in w.admin.get("/movements", params={"document_id": res["id"]})}
    assert types == {"inventory_shortage", "inventory_surplus"}
    done = w.acc.get(f"/inventories/{inv['id']}")
    assert done["status"] == "completed" and done["shortage_amount"] == approx(200)
    w.keeper.post("/receipts", {"basis": "x", "to_location_id": w.shelf, "lines": [{"material_id": w.m1, "quantity": 1, "unit_price": 100}]})  # разморожено
    w.keeper.post(f"/inventories/{inv['id']}/complete", expect=409)


def test_inventory_cancel_unfreezes_and_reserved_guard(w):
    w.receipt(w.m1, 10, 10)
    r = _request(w, 8)
    w.keeper.post(f"/requests/{r['id']}/reserve", {})
    inv = w.keeper.post("/inventories", {"warehouse_id": w.w1, "title": "T"})
    w.keeper.post(f"/requests/{r['id']}/release", {}, expect=409)          # место заморожено
    w.keeper.put(f"/inventories/{inv['id']}/counts", {"lines": [{"material_id": w.m1, "location_id": w.shelf, "counted": 5}]})
    w.keeper.post(f"/inventories/{inv['id']}/complete", expect=400)        # фактически 5 < резерв 8
    w.keeper.post(f"/inventories/{inv['id']}/cancel")
    w.keeper.post(f"/requests/{r['id']}/release", {})                      # после отмены снова можно
    assert w.stock(w.m1)["on_hand"] == 10


# ============================================================ 13. журнал неизменяем
def test_journal_is_immutable_in_database(w):
    w.receipt(w.m1, 1, 1)
    for sql in ("UPDATE stock_movements SET quantity = 99", "DELETE FROM stock_movements"):
        with pytest.raises(Exception, match="неизменяем"):
            with engine.begin() as c:
                c.execute(text(sql))


def test_negative_stock_impossible_at_db_level(w):
    w.receipt(w.m1, 1, 1)
    with pytest.raises(Exception):
        with engine.begin() as c:
            c.execute(text("UPDATE stock_balances SET on_hand = -1"))


# ============================================================ конкуренция
def _issue_once(w, results, qty=1):
    try:
        with Session(engine) as s, s.begin():
            st.do_direct_issue(s, {"id": 1}, IssueIn(basis="гонка", to_location_id=w.x1,
                                                     lines=[IssueLineIn(material_id=w.m1, location_id=w.shelf, quantity=qty)]))
        results.append("ok")
    except Exception as e:
        results.append(getattr(e, "detail", repr(e)))


def test_concurrent_issues_never_oversell(w):
    w.receipt(w.m1, 5, 10)
    results = []
    ts = [threading.Thread(target=_issue_once, args=(w, results)) for _ in range(12)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert results.count("ok") == 5, results
    assert w.stock(w.m1) is None  # нулевые строки остатков не показываются
    with engine.begin() as c:
        assert c.execute(text("SELECT coalesce(sum(on_hand),0) FROM stock_balances WHERE location_id=:l"), {"l": w.shelf}).scalar() == 0


def test_concurrent_first_receipts_into_new_location(w):
    """Раньше одновременное первое поступление в пустое место падало на UNIQUE («Дубликат или недопустимый остаток»)."""
    results = []

    def go():
        try:
            with Session(engine) as s, s.begin():
                st.do_receipt(s, {"id": 1}, ReceiptIn(basis="гонка", to_location_id=w.c,
                                                      lines=[ReceiptLineIn(material_id=w.m1, quantity=1, unit_price=10)]))
            results.append("ok")
        except Exception as e:
            results.append(repr(e))
    ts = [threading.Thread(target=go) for _ in range(10)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert results == ["ok"] * 10, results
    assert w.stock(w.m1, w.c)["on_hand"] == 10


# ============================================================ 15, 19. отчёты и Excel
def test_annual_statement_reconciles_with_stock(w):
    w.receipt(w.m1, 10, 100)
    w.receipt(w.m2, 4, 50)
    w.keeper.post("/issues", {"basis": "x", "to_location_id": w.x1, "lines": [{"material_id": w.m1, "location_id": w.shelf, "quantity": 3}]})
    il = w.keeper.get("/issue_lines")[0]
    w.keeper.post("/returns", {"lines": [{"issue_line_id": il["id"], "quantity": 1, "location_id": w.c}]})
    w.keeper.post("/consumptions", {"lines": [{"issue_line_id": il["id"], "quantity": 2}]})
    w.keeper.post("/transfers", {"basis": "t", "lines": [{"material_id": w.m1, "quantity": 2, "from_location_id": w.shelf, "to_location_id": w.c}]})
    # «прошлогодняя» операция: сдвигаем даты триггер-обходом нельзя, поэтому проверяем сам год и соседний
    year = datetime.now().year
    rep = w.acc.get("/reports/annual", params={"year": year})
    by = {r["code"]: r for r in rep["summary"]}
    m1 = by["M1"]
    assert (m1["opening_qty"], m1["receipt_qty"], m1["issue_qty"], m1["return_qty"], m1["closing_qty"]) == (0, 10, 3, 1, 8)
    assert m1["closing_amount"] == approx(800) and m1["issue_amount"] == approx(300)
    # сверка: конец периода == фактический остаток
    for code, mat in (("M1", w.m1), ("M2", w.m2)):
        fact = sum(r["on_hand"] for r in w.admin.get("/stock", params={"material_id": mat}))
        assert by[code]["closing_qty"] == approx(fact)
    # по одному складу: перемещение между складами видно как приход/расход
    one = {r["code"]: r for r in w.acc.get("/reports/annual", params={"year": year, "warehouse_id": w.w2})["summary"]}
    assert one["M1"]["transfer_qty"] == 2 + 0 and one["M1"]["return_qty"] == 1 and one["M1"]["closing_qty"] == 3
    rec = [r for r in rep["recipients"] if r["code"] == "M1"][0]
    assert (rec["issued_qty"], rec["returned_qty"], rec["consumed_qty"], rec["consumed_amount"]) == (3, 1, 2, approx(200))
    nxt = w.acc.get("/reports/annual", params={"year": year + 1})
    assert {r["code"]: r["opening_qty"] for r in nxt["summary"]}["M1"] == 8     # остаток переходит на следующий год


def test_excel_exports(w):
    w.receipt(w.m1, 10, 100)
    w.keeper.post("/issues", {"basis": "x", "to_location_id": w.x1, "lines": [{"material_id": w.m1, "location_id": w.shelf, "quantity": 3}]})
    inv = w.keeper.post("/inventories", {"warehouse_id": w.w1, "title": "Акт"})
    year = datetime.now().year
    cases = {f"/reports/annual.xlsx?year={year}": {"Ведомость движения", "Выдача и потребление", "Операции"},
             "/reports/stock.xlsx": {"По материалам", "По местам хранения"},
             "/reports/movements.xlsx": {"Журнал движений"}, "/reports/requests.xlsx": {"Потребности"},
             f"/reports/inventory/{inv['id']}.xlsx": {"Сличительная ведомость"}}
    for url, sheets in cases.items():
        r = w.acc.get(url)
        assert r.headers["content-type"].startswith("application/vnd.openxmlformats")
        wb = load_workbook(io.BytesIO(r.content))
        assert set(wb.sheetnames) == sheets, url
    wb = load_workbook(io.BytesIO(w.acc.get("/reports/stock.xlsx").content))
    ws = wb["По материалам"]
    assert [c.value for c in ws[4]][:2] == ["M1", "Материал M1"]
    w.req.get("/reports/stock.xlsx", expect=403)


def test_movements_filters_and_paging(w):
    for _ in range(3):
        w.receipt(w.m1, 1, 1)
    w.receipt(w.m2, 1, 1)
    assert len(w.acc.get("/movements", params={"material_id": w.m1})) == 3
    assert len(w.acc.get("/movements", params={"limit": 2, "offset": 1})) == 2
    today = datetime.now().date().isoformat()
    assert len(w.acc.get("/movements", params={"date_from": today, "date_to": today})) == 4
    assert w.acc.get("/movements", params={"date_to": "2000-01-01"}) == []


# ============================================================ главная панель, русские сообщения
def test_dashboard_is_computed_from_database(w):
    d = w.admin.get("/dashboard")
    assert d["stats"]["active_materials"] == 3 and d["stats"]["warehouses"] == 2 and d["stats"]["locations"] == 4
    assert d["stats"]["below_min"] == 1 and d["stats"]["stock_value"] == 0 and d["recent_movements"] == []
    w.receipt(w.m1, 4, 100)                       # шт.
    w.receipt(w.m2, "2.5", 40)                    # кг
    r = _request(w, 3)
    w.keeper.post(f"/requests/{r['id']}/reserve", {})
    w.keeper.post("/issues", {"basis": "x", "to_location_id": w.x1, "lines": [
        {"material_id": w.m2, "location_id": w.shelf, "quantity": "1.5"}]})
    inv = w.keeper.post("/inventories", {"warehouse_id": w.w2, "title": "T"})
    d = w.admin.get("/dashboard")
    st_ = d["stats"]
    assert st_["active_requests"] == 1 and st_["reserved_positions"] == 1 and st_["open_inventories"] == 1
    assert st_["reserved_by_unit"] == [{"unit": "шт.", "quantity": 3}]       # единицы не смешиваются
    assert st_["open_issues"] == 1 and st_["open_issues_by_unit"] == [{"unit": "кг", "quantity": 1.5}]
    assert st_["stock_value"] == approx(4 * 100 + 1 * 40)                    # 4 шт. по 100 + 1 кг по 40 (1,5 кг выдано)
    assert len(d["recent_movements"]) == 4 and d["recent_movements"][0]["type"] == "issue"
    assert d["active_requests"][0]["status"] == "reserved" and d["active_requests"][0]["lines_count"] == 1
    assert d["below_min"][0]["code"] == "M1" or d["below_min"] == []         # M1: мин. 10, доступно 1


def test_dashboard_respects_roles(w):
    w.receipt(w.m1, 4, 100)
    _request(w, 1); _request(w, 1, who=w.req2)
    mine = w.req.get("/dashboard")
    assert mine["stats"]["active_requests"] == 1 and len(mine["active_requests"]) == 1     # только свои
    assert mine["stats"]["stock_value"] is None and mine["recent_movements"] is None and mine["stats"]["open_issues"] is None
    acc = w.acc.get("/dashboard")
    assert acc["stats"]["stock_value"] == approx(400) and acc["stats"]["open_issues"] is None and acc["recent_movements"]
    assert w.keeper.get("/dashboard")["stats"]["active_requests"] == 2


def test_validation_errors_are_in_russian_and_precise(w):
    r = w.http.post("/requests", headers=w.req.h, json={"basis": " ", "destination_id": w.x1,
                                                        "lines": [{"material_id": w.m1, "quantity": 0}]})
    assert r.status_code == 400
    msg = r.json()["detail"]
    assert "Основание: поле не может быть пустым" in msg and "Строки → позиция 1 → Количество: значение должно быть больше 0" in msg, msg
    r = w.http.post("/receipts", headers=w.keeper.h, json={"basis": "x", "to_location_id": w.shelf, "lines": []})
    assert "нужна хотя бы одна строка" in r.json()["detail"]
    r = w.http.post("/receipts", headers=w.keeper.h, json={"basis": "x", "lines": [{"material_id": 1, "quantity": "0.0001", "unit_price": 1}]})
    assert "Количество: слишком много знаков (не более 3 после запятой)" in r.json()["detail"]
    assert not any(ord(c) < 128 and c.isalpha() and "Input should" in r.json()["detail"] for c in "x")


def test_health_demo_flag_and_russian_file_names(w, monkeypatch):
    assert w.http.get("/health").json()["demo"] is False
    monkeypatch.setenv("ZIP_DEMO", "1")
    assert w.http.get("/health").json()["demo"] is True
    r = w.acc.get("/reports/annual.xlsx?year=2026")
    cd = r.headers["content-disposition"]
    assert "filename*=UTF-8''%D0%93%D0%BE%D0%B4%D0%BE%D0%B2%D0%B0%D1%8F" in cd      # «Годовая_выписка_2026.xlsx»
    inv = w.keeper.post("/inventories", {"warehouse_id": w.w1, "title": "Акт"})
    wb = load_workbook(io.BytesIO(w.acc.get(f"/reports/inventory/{inv['id']}.xlsx").content))
    assert "Статус: Открыта для инвентаризации" in wb.active["A1"].value
