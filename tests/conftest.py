"""Тесты идут на РЕАЛЬНОМ PostgreSQL (блокировки, триггеры и ON CONFLICT нельзя проверить на SQLite).
БД по умолчанию: postgresql+psycopg://hd:hd@127.0.0.1/helpdesk_test (переменная TEST_DATABASE_URL).
Внимание: перед каждым тестом все таблицы этой БД очищаются."""
import os
import sys

os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL", "postgresql+psycopg://hd:hd@127.0.0.1/helpdesk_test")
os.environ["PBKDF2_ITERATIONS"] = "1000"
os.environ.pop("ADMIN_PASSWORD", None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

import api
from db import Base, engine


class Client:
    def __init__(self, http, login=None, password=None):
        self.http, self.h = http, {}
        if login:
            r = http.post("/login", json={"login": login, "password": password})
            assert r.status_code == 200, r.text
            self.h = {"Authorization": "Bearer " + r.json()["token"]}

    def call(self, method, url, expect=200, **kw):
        r = self.http.request(method, url, headers=self.h, **kw)
        assert r.status_code == expect, f"{method} {url} -> {r.status_code} (ожидали {expect}): {r.text}"
        return r.json() if r.headers.get("content-type", "").startswith("application/json") else r

    get = lambda self, url, expect=200, **kw: self.call("GET", url, expect, **kw)
    post = lambda self, url, body=None, expect=200, **kw: self.call("POST", url, expect, json=body or {}, **kw)
    patch = lambda self, url, body, expect=200: self.call("PATCH", url, expect, json=body)
    put = lambda self, url, body, expect=200: self.call("PUT", url, expect, json=body)


@pytest.fixture(scope="session")
def http():
    with TestClient(api.app) as c:
        yield c


@pytest.fixture()
def w(http):
    """Чистая БД + типовой набор данных. Возвращает объект с клиентами ролей и идентификаторами."""
    with engine.begin() as c:
        tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
        c.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    api.startup()
    admin = Client(http)
    admin = Client(http, "admin", "admin123")
    admin.post("/me/password", {"old_password": "admin123", "new_password": "admin-pass-1"})
    admin = Client(http, "admin", "admin-pass-1")

    class W: pass
    o = W()
    o.http, o.admin = http, admin
    for login, role in (("keeper", "stockkeeper"), ("req", "requester"), ("acc", "accountant"), ("req2", "requester")):
        admin.post("/users", {"login": login, "password": "password-1", "full_name": login.title(), "role": role,
                              "must_change_password": False})
        setattr(o, login, Client(http, login, "password-1"))
    o.units = {u["name"]: u["id"] for u in admin.get("/units")}
    o.cat = admin.get("/categories")[0]["id"]
    o.w1 = admin.post("/warehouses", {"code": "W1", "name": "Склад 1"})["id"]
    o.w2 = admin.post("/warehouses", {"code": "W2", "name": "Склад 2"})["id"]
    loc = lambda **k: admin.post("/locations", k)["id"]
    o.rack = loc(warehouse_id=o.w1, code="R1", name="Стеллаж 1", kind="storage")
    o.shelf = loc(warehouse_id=o.w1, parent_id=o.rack, code="S1", name="Полка 1", kind="storage")
    o.b = loc(warehouse_id=o.w1, code="R2", name="Стеллаж 2", kind="storage")
    o.c = loc(warehouse_id=o.w2, code="R1", name="Стеллаж", kind="storage")
    o.x1 = loc(code="X1", name="Цех 1", kind="external")
    o.x2 = loc(code="X2", name="Цех 2", kind="external")
    mat = lambda code, unit, **k: admin.post("/materials", {"code": code, "name": "Материал " + code, "category_id": o.cat,
                                                            "unit_id": o.units[unit], **k})["id"]
    o.m1 = mat("M1", "шт.", min_stock=10)
    o.m2 = mat("M2", "кг")
    o.m3 = mat("M3", "шт.")

    def receipt(mat, qty, price, loc=None, who=None):
        return (who or admin).post("/receipts", {"basis": "Накладная", "to_location_id": loc or o.shelf,
                                                 "lines": [{"material_id": mat, "quantity": qty, "unit_price": price}]})
    o.receipt = receipt
    o.stock = lambda mat, loc=None: next((r for r in admin.get("/stock", params={"material_id": mat}) if loc is None or r["location_id"] == loc), None)
    return o
