"""Тесты генератора демонстрационных данных: защита от запуска на рабочей базе, идемпотентность,
корректность (всё через бизнес-логику), реальные даты, эталон 150/30/120."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

import api
from db import Base, engine
from scripts import seed_demo as sd


@pytest.fixture()
def demo(http, monkeypatch):
    with engine.begin() as c:
        c.execute(text("TRUNCATE " + ", ".join(t.name for t in Base.metadata.sorted_tables) + " RESTART IDENTITY CASCADE"))
    monkeypatch.setenv("ADMIN_PASSWORD", sd.DEFAULT_ADMIN_PASSWORD)
    monkeypatch.setenv("ZIP_DEMO", "1")
    api.startup()
    out = []
    return sd.Seeder(http, out=out.append), out


def count(sql):
    with engine.begin() as c:
        return c.execute(text(sql)).scalar()


def test_refuses_without_confirmation_or_demo_flag_or_remote(demo, monkeypatch):
    s, _ = demo
    with pytest.raises(sd.SeedError, match="Не подтверждён"):
        s.run(False, "http://testserver", False)
    with pytest.raises(sd.SeedError, match="не локальный"):
        s.run(True, "https://zip.example-company.ru", False)
    monkeypatch.setenv("ZIP_DEMO", "0")
    with pytest.raises(sd.SeedError, match="demo=false"):
        s.run(True, "http://testserver", False)
    assert count("select count(*) from materials") == 0 and count("select count(*) from stock_movements") == 0


def test_refuses_database_with_real_materials_and_changes_nothing(demo):
    s, _ = demo
    s.login("admin", "admin", sd.DEFAULT_ADMIN_PASSWORD)
    cat = s.api("GET", "/categories")[0]["id"]; unit = s.api("GET", "/units")[0]["id"]
    s.api("POST", "/materials", json={"code": "REAL-001", "name": "Рабочий материал", "category_id": cat, "unit_id": unit})
    s2 = sd.Seeder(s.c, out=lambda *_: None)
    with pytest.raises(sd.SeedError, match="рабочую базу"):
        s2.run(True, "http://testserver", False)
    assert count("select count(*) from materials") == 1 and count("select count(*) from warehouses") == 0


def test_dry_run_changes_nothing(demo):
    s, out = demo
    assert s.run(False, "http://testserver", False, dry_run=True) == "dry-run"
    assert any("ничего не будет изменено" in l for l in out)
    assert count("select count(*) from materials") == 0 and count("select count(*) from users") == 1


def test_full_seed_volumes_scenarios_and_integrity(demo):
    started = datetime.now() - timedelta(seconds=5)
    s, out = demo
    assert s.run(True, "http://testserver", False) == "created"
    assert count("select count(*) from materials where code like 'DEMO-%'") == len(sd.MATERIALS) >= 30
    assert count("select count(*) from material_categories") >= 8 and count("select count(*) from units") >= 7
    assert count("select count(*) from warehouses") == 3
    assert count("select count(*) from storage_locations where kind='storage'") >= 20
    assert count("select count(*) from storage_locations where kind='external'") >= 6
    types = dict(__import__("collections").Counter(r[0] for r in engine.connect().execute(text("select type from documents"))))
    assert types["receipt"] >= 15 and types["transfer"] >= 8 and types["issue"] >= 15 and types["return"] >= 5 and types["consumption"] >= 10 and types["inventory"] == 1
    statuses = {r[0] for r in engine.connect().execute(text("select status from material_requests"))}
    assert statuses == {"new", "partially_reserved", "reserved", "partially_issued", "issued", "closed", "cancelled"}
    assert count("select count(*) from material_requests") >= 15
    # эталонный пример: выдано 150 м, возвращено 30 м, израсходовано 120 м
    row = engine.connect().execute(text("select i.quantity, i.returned, i.consumed from issue_lines i join materials m on m.id=i.material_id "
                                        "where m.code='DEMO-CAB-001' and i.quantity=150")).one()
    assert tuple(map(float, row)) == (150, 30, 120)
    # даты реальные: все операции созданы во время этого запуска (ничего не «подделано» задним числом)
    assert count("select count(*) from stock_movements where created_at < now() - interval '5 minutes'") == 0
    assert engine.connect().execute(text("select min(created_at) from stock_movements")).scalar() >= started
    # журнал соответствует остаткам (баланс не вставлялся напрямую): остаток = сумма движений
    bad = count("""select count(*) from stock_balances b where b.on_hand <> coalesce((select sum(case when m.to_location_id=b.location_id then m.quantity else 0 end)
                   - sum(case when m.from_location_id=b.location_id then m.quantity else 0 end) from stock_movements m
                   where m.material_id=b.material_id and m.type not in ('reserve','unreserve')),0)""")
    assert bad == 0
    assert count("select count(*) from stock_balances where reserved > on_hand or on_hand < 0") == 0
    # есть и материалы ниже минимума, и незавершённые выдачи для демонстрации
    assert len(s.api("GET", "/stock/summary?only_below_min=true")) >= 3
    assert any(l["open"] > 0 for l in s.api("GET", "/issue_lines", role="stockkeeper"))
    assert any("Контроль пройден" in l for l in out)


def test_open_inventory_does_not_block_whole_warehouse(demo):
    s, _ = demo
    s.run(True, "http://testserver", False)
    inv = [i for i in s.api("GET", "/inventories") if i["status"] == "open"]
    assert len(inv) == 1 and inv[0]["lines_count"] >= 1 and inv[0]["counted_count"] < inv[0]["lines_count"] + 1
    frozen = count("select count(*) from inventory_locations il join inventory_counts c on c.id=il.inventory_id where c.status='open'")
    w3 = count("select count(*) from storage_locations l join warehouses w on w.id=l.warehouse_id where w.code='DEMO-W3'")
    assert 0 < frozen < w3                                    # заморожен один стеллаж, а не весь склад
    # операция в незамороженном месте склада №3 проходит
    free = [l for l in s.loc_of_wh["DEMO-W3"] if count(f"select count(*) from inventory_locations where location_id={l}") == 0][0]
    s.api("POST", "/receipts", role="stockkeeper", json={"basis": "проверка", "to_location_id": free, "lines": [{"material_id": s.mat["PNE-002"], "quantity": 1, "unit_price": 1}]})


def test_second_run_creates_no_duplicates(demo):
    s, out = demo
    s.run(True, "http://testserver", False)
    snap = lambda: (count("select count(*) from stock_movements"), count("select count(*) from documents"), count("select count(*) from materials"),
                    count("select count(*) from storage_locations"), count("select count(*) from material_requests"), count("select sum(on_hand) from stock_balances"))
    before = snap()
    assert sd.Seeder(s.c, out=out.append).run(True, "http://testserver", False) == "done"
    assert snap() == before


def test_partial_previous_run_is_not_continued(demo):
    s, _ = demo
    s.login("admin", "admin", sd.DEFAULT_ADMIN_PASSWORD)
    s.reference_data()
    s.api("POST", "/receipts", role="stockkeeper", json={"basis": "ДЕМО: одиночный документ", "to_location_id": s.loc_of_wh["DEMO-W1"][0],
                                                          "lines": [{"material_id": s.mat["KRP-001"], "quantity": 1, "unit_price": 1}]})
    with pytest.raises(sd.SeedError, match="незавершённый"):
        sd.Seeder(s.c, out=lambda *_: None).run(True, "http://testserver", False)
    assert count("select count(*) from material_requests") == 0
