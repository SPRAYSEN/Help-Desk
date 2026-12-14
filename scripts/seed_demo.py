#!/usr/bin/env python3
"""Наполнение ДЕМОНСТРАЦИОННОЙ базы реалистичными данными (для показа руководителю и защиты практики).

Скрипт работает ТОЛЬКО через HTTP API системы — то есть через всю бизнес-логику stock.py и её проверки.
Остатки напрямую не вставляются, журнал не подделывается, даты операций — реальное время их создания.

Защита от запуска на рабочей базе (все проверки обязательны):
  1. явное подтверждение:  --confirm-demo  (или ZIP_DEMO_CONFIRM=YES);
  2. адрес API должен быть локальным (или явно разрешён --allow-remote);
  3. сервер должен сообщать demo=true (запущен с ZIP_DEMO=1 — см. docker-compose.demo.yml);
  4. в базе не должно быть материалов, кроме DEMO-*;
  5. скрипт ничего не удаляет и не очищает; повторный запуск не создаёт дублей.
Режим --dry-run показывает, что будет создано, и ничего не меняет.

Примеры:
  python scripts/seed_demo.py --dry-run
  python scripts/seed_demo.py --confirm-demo --api http://127.0.0.1:8001
"""
import argparse
import math
import os
import random
import sys
from datetime import date, timedelta
from urllib.parse import urlparse

import httpx

MARK = "ДЕМО"
PREFIX = "DEMO-"
DEFAULT_API = "http://127.0.0.1:8001"          # порт демо-стенда, а не рабочего (8000)
DEMO_USERS = [("demo_keeper", "stockkeeper", "Демо Кладовщик"), ("demo_requester", "requester", "Демо Инициатор"),
              ("demo_accountant", "accountant", "Демо Бухгалтер")]
DEMO_USER_PASSWORD = "Demo-Pass-2026"
DEFAULT_ADMIN_PASSWORD = "demo-admin-2026"      # совпадает с ADMIN_PASSWORD в docker-compose.demo.yml

UNITS = [("шт.", False), ("м", True), ("кг", True), ("л", True), ("упак.", False), ("компл.", False), ("рулон", False)]
CATEGORIES = ["Кабельная продукция", "Электротехнические материалы", "Крепёжные изделия", "Расходные материалы",
              "Пневматические компоненты", "Изоляционные материалы", "Материалы для обслуживания", "Комплектующие"]

# склад: (код, название, адрес, [зоны]); зона: (код, название, [стеллажи]); стеллаж: (код, название, [полки])
WAREHOUSES = [
    ("DEMO-W1", "Основной склад ЗИП", "Демо-площадка, корпус 1", [
        ("Z-A", "Зона A (крепёж)", [("A1", "Стеллаж A1", ["Полка 1", "Полка 2"]), ("A2", "Стеллаж A2", ["Полка 1", "Полка 2"])]),
        ("Z-B", "Зона B (расходные материалы)", [("B1", "Стеллаж B1", ["Полка 1", "Полка 2"]), ("B2", "Стеллаж B2", ["Полка 1", "Полка 2"])])]),
    ("DEMO-W2", "Склад электротехнических материалов", "Демо-площадка, корпус 2", [
        ("Z-C", "Зона C (кабель и провод)", [("C1", "Стеллаж C1", ["Полка 1", "Полка 2", "Полка 3"]), ("C2", "Стеллаж C2", ["Полка 1", "Полка 2"])])]),
    ("DEMO-W3", "Склад производственного участка", "Демо-площадка, цех 1", [
        ("Z-D", "Зона D (пневматика и обслуживание)", [("D1", "Стеллаж D1", ["Полка 1", "Полка 2"]), ("D2", "Стеллаж D2", ["Ячейка 1", "Ячейка 2"])])]),
]
EXTERNALS = [("DEMO-X1", "Производственный участок № 1"), ("DEMO-X2", "Производственный участок № 2"), ("DEMO-X3", "Электромонтажный участок"),
             ("DEMO-X4", "Ремонтная мастерская"), ("DEMO-X5", "Служба технического обслуживания"), ("DEMO-X6", "Участок автоматизации")]

MAKERS = {"cab": "ООО «Демо-Кабель»", "ele": "АО «Демо-Электро»", "krp": "ООО «Демо-Крепёж»", "pne": "ООО «Демо-Пневматика»", "chem": "ООО «Демо-Химпром»",
          "bear": "АО «Демо-Подшипник»", "iso": "ООО «Демо-Изоляция»"}
# (код, название, категория, ед., производитель, артикул, мин., цена ₽, начальное кол-во, склад(1-3), срок годности дн., применимость, условия хранения, описание)
_C, _E, _K, _R, _P, _I, _T, _Q = CATEGORIES[0], CATEGORIES[1], CATEGORIES[2], CATEGORIES[3], CATEGORIES[4], CATEGORIES[5], CATEGORIES[6], CATEGORIES[7]
MATERIALS = [
    ("CAB-001", "Кабель силовой ВВГнг(А)-LS 3×2,5", _C, "м", "cab", "DK-VV325", 300, 62.40, 1200, 2, None, "Силовые линии цехового освещения и розеток", "Сухое помещение, барабан или бухта", "Кабель с медными жилами, не распространяющий горение"),
    ("CAB-002", "Кабель контрольный КВВГнг(А)-LS 7×1,5", _C, "м", "cab", "DK-KV715", 200, 48.90, 800, 2, None, "Цепи управления и сигнализации", "Сухое помещение", "Контрольный кабель с медными жилами"),
    ("CAB-003", "Провод монтажный ПуГВ 1×2,5", _C, "м", "cab", "DK-PUGV25", 500, 14.20, 2500, 2, None, "Монтаж шкафов управления", "Сухое помещение", "Гибкий монтажный провод"),
    ("CAB-004", "Кабель витая пара UTP кат.5e", _C, "м", "cab", "DK-UTP5E", 300, 17.80, 150, 2, None, "Сети диагностики и связи", "Сухое помещение", "Четыре витые пары"),
    ("ELE-001", "Автоматический выключатель 1P 16 А (C)", _E, "шт.", "ele", "DE-AV1P16", 20, 185.00, 60, 2, None, "Щиты освещения и розеточных сетей", "Сухое помещение", "Однополюсный, характеристика C"),
    ("ELE-002", "Автоматический выключатель 3P 25 А (C)", _E, "шт.", "ele", "DE-AV3P25", 10, 690.00, 24, 2, None, "Силовые щиты станков", "Сухое помещение", "Трёхполюсный, характеристика C"),
    ("ELE-003", "Контактор 25 А, катушка 220 В", _E, "шт.", "ele", "DE-KM25", 8, 1450.00, 6, 2, None, "Пускатели электродвигателей", "Сухое помещение", "Три силовых контакта, один вспомогательный"),
    ("ELE-004", "Предохранитель плавкий 10 А 5×20 (100 шт.)", _E, "упак.", "ele", "DE-PR10", 10, 120.00, 40, 2, None, "Защита цепей управления", "Сухое помещение", "Упаковка 100 штук"),
    ("ELE-005", "Клеммник винтовой 6 мм²", _E, "шт.", "ele", "DE-KL6", 100, 18.50, 400, 2, None, "Шкафы управления", "Сухое помещение", "Винтовой, на DIN-рейку"),
    ("ELE-006", "Клеммный блок 12-полюсный", _E, "шт.", "ele", "DE-KB12", 15, 95.00, 80, 2, None, "Соединение проводов в коробках", "Сухое помещение", "Двенадцать полюсов, до 4 мм²"),
    ("ISO-001", "Термоусадочная трубка 6/3 мм", _I, "м", "iso", "DI-TU63", 50, 22.00, 120, 2, None, "Изоляция соединений проводов", "Вдали от нагрева", "Коэффициент усадки 2:1"),
    ("ISO-002", "Изолента ПВХ 19 мм", _I, "рулон", "iso", "DI-IZ19", 30, 48.00, 25, 2, 1095, "Изоляция и маркировка проводов", "При +5…+30 °C", "Рулон 20 м"),
    ("ISO-003", "Гофрированная труба ПВХ 20 мм", _I, "м", "iso", "DI-GT20", 100, 16.50, 350, 2, None, "Прокладка кабеля по стенам", "Сухое помещение", "С протяжкой, лёгкая серия"),
    ("KOM-001", "Наконечник кабельный НКИ 2,5 (100 шт.)", _Q, "упак.", "ele", "DE-NKI25", 10, 280.00, 30, 2, None, "Опрессовка проводов", "Сухое помещение", "Изолированный, упаковка 100 штук"),
    ("KOM-002", "Стяжка кабельная 200×3,6 (100 шт.)", _Q, "упак.", "cab", "DK-SK200", 20, 140.00, 90, 2, None, "Крепление кабельных трасс", "Сухое помещение", "Нейлон, упаковка 100 штук"),
    ("KOM-003", "Маркировочная бирка кабельная (100 шт.)", _Q, "упак.", "cab", "DK-MB100", 10, 210.00, 35, 2, None, "Маркировка кабелей", "Сухое помещение", "Белая, упаковка 100 штук"),
    ("KOM-004", "Разъём штыревой 2PIN", _Q, "шт.", "ele", "DE-RSH2", 30, 42.00, 150, 2, None, "Подключение датчиков", "Сухое помещение", "Двухконтактный"),
    ("KOM-005", "Патрон для лампы Е27", _Q, "шт.", "ele", "DE-PE27", 20, 76.00, 70, 2, None, "Светильники цеха", "Сухое помещение", "Керамика, с клеммами"),
    ("KOM-006", "Светодиодная лампа 10 Вт Е27", _Q, "шт.", "ele", "DE-LED10", 40, 135.00, 200, 2, None, "Освещение рабочих мест", "Беречь от ударов", "4000 К, 900 лм"),
    ("KRP-001", "Болт М8×40 оцинкованный", _K, "шт.", "krp", "DKR-B840", 200, 6.80, 1500, 1, None, "Крепление оборудования", "Сухое помещение", "Класс прочности 8.8"),
    ("KRP-002", "Гайка М8 оцинкованная", _K, "шт.", "krp", "DKR-G8", 200, 2.40, 2000, 1, None, "Крепление оборудования", "Сухое помещение", "Шестигранная"),
    ("KRP-003", "Шайба М8 плоская", _K, "шт.", "krp", "DKR-SH8", 200, 1.10, 2500, 1, None, "Крепление оборудования", "Сухое помещение", "Оцинкованная"),
    ("KRP-004", "Винт М4×16 с потайной головкой", _K, "шт.", "krp", "DKR-V416", 300, 1.60, 1800, 1, None, "Сборка панелей и кожухов", "Сухое помещение", "Шлиц крестовой"),
    ("RSH-001", "Смазка техническая пластичная", _R, "кг", "chem", "DH-SM3", 10, 420.00, 45.5, 1, 730, "Смазывание узлов трения", "При +5…+30 °C", "Литиевая, банка 1 кг"),
    ("RSH-002", "Очиститель контактов, аэрозоль 400 мл", _R, "шт.", "chem", "DH-OK400", 12, 380.00, 30, 1, 1095, "Обслуживание контактов и реле", "Вдали от огня", "Быстросохнущий, не оставляет следов"),
    ("RSH-003", "Шкурка абразивная P120", _R, "рулон", "chem", "DH-SH120", 6, 640.00, 14, 1, None, "Зачистка поверхностей", "Сухое помещение", "Рулон 5 м"),
    ("PNE-001", "Шланг пневматический 8×12 мм", _P, "м", "pne", "DP-SH812", 50, 58.00, 200, 3, None, "Линии сжатого воздуха", "Вдали от нагрева", "Полиуретан"),
    ("PNE-002", "Фитинг пневматический быстросъёмный", _P, "шт.", "pne", "DP-FB8", 40, 96.00, 180, 3, None, "Подключение пневмоинструмента", "Сухое помещение", "Для трубки 8 мм"),
    ("TO-001", "Подшипник 6204-2RS", _T, "шт.", "bear", "DB-6204", 10, 310.00, 40, 3, None, "Электродвигатели и конвейеры", "Сухое помещение", "Закрытый, с двумя уплотнениями"),
    ("TO-002", "Фильтр масляный", _T, "шт.", "bear", "DB-FM1", 8, 540.00, 7, 3, 1825, "Компрессорное оборудование", "Сухое помещение", "Сменный элемент"),
    ("TO-003", "Кольцо уплотнительное NBR 20×3 (50 шт.)", _T, "упак.", "bear", "DB-UK203", 5, 260.00, 30, 3, 1460, "Уплотнение пневмо- и гидроузлов", "При +5…+25 °C", "Резина NBR, упаковка 50 штук"),
]
SUPPLIERS = ["ООО «Демо-Поставщик №1»", "АО «Демо-Снаб»", "ООО «Демо-Торг»", "ИП Демо-Поставщиков", "ООО «Демо-Комплект»"]
RECEIPT_SIZES = [3, 2, 4, 3, 2, 3, 2, 4, 2, 2, 3, 1]   # первичные поступления: покрывают все 31 материал
LOW = {"CAB-004", "ELE-003", "ISO-002", "TO-002"}        # намеренно ниже неснижаемого остатка (для главной панели)

# Потребности: (получатель, основание, [(материал, количество)], состояние, резерв вручную {материал: кол-во}, выдать часть {материал: кол-во})
# состояния: new, part_reserved, reserved, part_issued, issued, closed, cancel_new, cancel_reserved
REQUESTS = [
    ("X3", "прокладка кабеля на электромонтажном участке", [("CAB-001", 150)], "issued", {}, {}),
    ("X1", "ремонт щита освещения участка", [("ELE-001", 10), ("ELE-005", 50), ("KOM-002", 5)], "issued", {}, {}),
    ("X4", "плановый ремонт оборудования мастерской", [("KRP-001", 100), ("KRP-002", 100), ("KRP-003", 200)], "issued", {}, {}),
    ("X6", "монтаж пневмолинии участка автоматизации", [("PNE-001", 40), ("PNE-002", 30)], "issued", {}, {}),
    ("X2", "замена автоматов в силовом щите", [("ELE-002", 6), ("ELE-006", 20), ("KOM-004", 10)], "part_issued", {}, {"ELE-002": 3}),
    ("X5", "плановое техническое обслуживание линии", [("RSH-001", 8.5), ("RSH-002", 6), ("RSH-003", 3)], "part_issued", {}, {"RSH-001": 4}),
    ("X3", "прокладка контрольных цепей", [("CAB-002", 200), ("CAB-003", 400)], "part_issued", {}, {"CAB-002": 80}),
    ("X4", "замена подшипников конвейера", [("TO-001", 10), ("KRP-004", 150)], "reserved", {}, {}),
    ("X1", "ремонт кабельной трассы участка", [("ISO-001", 40), ("ISO-003", 100), ("KOM-001", 8)], "reserved", {}, {}),
    ("X5", "обновление освещения службы ТО", [("KOM-005", 10), ("KOM-006", 40)], "reserved", {}, {}),
    ("X2", "подготовка шкафа управления", [("ELE-004", 10), ("KOM-003", 6), ("CAB-003", 300)], "part_reserved", {"ELE-004": 6}, {}),
    ("X4", "крепёж для монтажа станка", [("KRP-001", 200), ("KRP-004", 100)], "part_reserved", {"KRP-001": 120}, {}),
    ("X6", "замена пневмофитингов", [("PNE-002", 40), ("TO-001", 8)], "part_reserved", {"PNE-002": 24}, {}),
    ("X1", "запас электроустановочных изделий", [("ELE-001", 20), ("ELE-005", 100)], "new", {}, {}),
    ("X3", "расходные материалы электромонтажа", [("ISO-002", 5), ("CAB-004", 50)], "new", {}, {}),
    ("X5", "расходники для обслуживания", [("RSH-003", 4), ("KRP-003", 300)], "new", {}, {}),
    ("X2", "доукомплектация щита (закрыта по факту)", [("ELE-006", 30), ("KOM-005", 15)], "closed", {}, {"ELE-006": 15}),
    ("X6", "пневмолиния (закрыта по факту)", [("PNE-001", 60), ("RSH-001", 5)], "closed", {}, {"PNE-001": 30}),
    ("X1", "заявка оформлена ошибочно", [("TO-002", 2)], "cancel_new", {}, {}),
    ("X5", "работы перенесены (резерв снят)", [("KOM-004", 20)], "cancel_reserved", {}, {}),
]
# Выдача без резерва: (получатель, основание, [(материал, количество)])
DIRECT = [("X3", "срочная замена провода в щите", [("CAB-003", 100)]), ("X4", "ремонт крепления кожуха", [("KRP-002", 50), ("KRP-004", 100)]),
          ("X1", "изоляция соединений", [("ISO-002", 3)]), ("X5", "замена ламп в подсобном помещении", [("KOM-006", 12)]),
          ("X4", "замена подшипника насоса", [("TO-001", 4)]), ("X5", "очистка контактов реле", [("RSH-002", 5)]),
          ("X3", "подключение щита учёта", [("ELE-004", 6), ("KOM-002", 4)]), ("X6", "ремонт пневмолинии", [("PNE-001", 25)])]


class SeedError(Exception):
    pass


class Seeder:
    def __init__(self, client, out=print, admin_login="admin", admin_password=DEFAULT_ADMIN_PASSWORD):
        self.c, self.out, self.admin = client, out, (admin_login, admin_password)
        self.tokens, self.rng = {}, random.Random(20260101)
        self.stats = dict(categories=0, units=0, warehouses=0, locations=0, materials=0, users=0, requests=0)
        self.doc_ids, self.req_ids, self.mat, self.ext, self.loc_of_wh = set(), [], {}, {}, {}

    # ---- HTTP
    def api(self, method, url, role="admin", **kw):
        r = self.c.request(method, url, headers={"Authorization": f"Bearer {self.tokens[role]}"} if role in self.tokens else {}, **kw)
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except Exception:
                detail = r.text[:200]
            raise SeedError(f"{method} {url} → {r.status_code}: {detail}")
        return r.json()

    def doc(self, result):
        if isinstance(result, dict) and "number" in result:
            self.doc_ids.add(result["id"])
        return result

    # ---- защита
    def safety(self, confirm, api_url, allow_remote):
        if not confirm:
            raise SeedError("Не подтверждён DEMO-режим. Добавьте --confirm-demo (или ZIP_DEMO_CONFIRM=YES), если уверены, что это демонстрационная база.")
        host = urlparse(api_url).hostname or ""
        if host not in ("localhost", "127.0.0.1", "::1", "testserver") and not allow_remote:
            raise SeedError(f"Адрес {api_url} не локальный. Скрипт не запускается на удалённых серверах без --allow-remote.")
        self.check_server_is_demo()

    def check_server_is_demo(self):
        try:
            h = self.c.get("/health").json()
        except Exception as e:
            raise SeedError(f"API недоступен: {e}")
        if not h.get("demo"):
            raise SeedError("Сервер не сообщает признак демонстрационного режима (demo=false). Запустите демо-стенд: docker compose -f docker-compose.demo.yml up "
                            "(переменная ZIP_DEMO=1). Рабочую базу скрипт не трогает.")

    def login(self, role, login, password):
        r = self.c.post("/login", json={"login": login, "password": password})
        if r.status_code != 200:
            raise SeedError(f"Не удалось войти как {login}: {r.json().get('detail', r.text)}")
        self.tokens[role] = r.json()["token"]

    def login_admin(self):
        self.login("admin", *self.admin)
        foreign = [m["code"] for m in self.api("GET", "/materials") if not m["code"].startswith(PREFIX)]
        if foreign:
            raise SeedError(f"В базе есть материалы не из демо-набора (например, {foreign[0]}). Похоже на рабочую базу — остановлено.")

    # ---- справочники (идемпотентно: создаём только отсутствующее)
    def reference_data(self):
        units = {u["name"]: u for u in self.api("GET", "/units")}
        for name, frac in UNITS:
            if name not in units:
                units[name] = self.api("POST", "/units", json={"name": name, "allow_fraction": frac}); self.stats["units"] += 1
        self.units = units
        cats = {c["name"]: c for c in self.api("GET", "/categories")}
        for name in CATEGORIES:
            if name not in cats:
                cats[name] = self.api("POST", "/categories", json={"name": name}); self.stats["categories"] += 1
        self.cats = cats
        existing = {w["code"]: w for w in self.api("GET", "/warehouses")}
        locs = {(l["warehouse_id"], l["parent_id"], l["code"]): l for l in self.api("GET", "/locations")}
        self.wh = {}
        for code, name, addr, zones in WAREHOUSES:
            if code not in existing:
                existing[code] = self.api("POST", "/warehouses", json={"code": code, "name": name, "address": addr}); self.stats["warehouses"] += 1
            w = existing[code]; self.wh[code] = w
            leaves = []

            def ensure(parent, ccode, cname):
                key = (w["id"], parent, ccode)
                if key not in locs:
                    locs[key] = self.api("POST", "/locations", json={"warehouse_id": w["id"], **({"parent_id": parent} if parent else {}), "code": ccode, "name": cname, "kind": "storage"})
                    self.stats["locations"] += 1
                return locs[key]["id"]
            for zc, zn, racks in zones:
                z = ensure(None, zc, zn)
                for rc, rn, shelves in racks:
                    r = ensure(z, rc, rn)
                    for i, sn in enumerate(shelves, 1):
                        leaves.append(ensure(r, f"P{i}", sn))
            self.loc_of_wh[code] = leaves
        for code, name in EXTERNALS:
            key = (None, None, code)
            if key not in locs:
                locs[key] = self.api("POST", "/locations", json={"code": code, "name": name, "kind": "external"}); self.stats["locations"] += 1
            self.ext[code[5:]] = locs[key]["id"]          # "DEMO-X1" -> "X1"
        mats = {m["code"]: m for m in self.api("GET", "/materials")}
        for code, name, cat, unit, mk, part, mn, price, qty, wh, shelf, appl, stor, desc in MATERIALS:
            full = PREFIX + code
            if full not in mats:
                body = {"code": full, "name": name, "category_id": cats[cat]["id"], "unit_id": units[unit]["id"], "min_stock": mn, "manufacturer": MAKERS[mk], "part_number": part,
                        "description": desc, "applicability": appl, "storage_conditions": stor}
                if shelf:
                    body["shelf_life_days"] = shelf
                mats[full] = self.api("POST", "/materials", json=body); self.stats["materials"] += 1
            self.mat[code] = mats[full]["id"]
        users = {u["login"] for u in self.api("GET", "/users")}
        for login, role, full_name in DEMO_USERS:
            if login not in users:
                self.api("POST", "/users", json={"login": login, "password": DEMO_USER_PASSWORD, "full_name": full_name, "role": role, "must_change_password": False}); self.stats["users"] += 1
            self.login(role, login, DEMO_USER_PASSWORD)

    # ---- вспомогательное
    def state(self):
        docs = self.api("GET", "/documents?limit=2000")
        invs = self.api("GET", "/inventories")
        has_docs = any(MARK in d["basis"] for d in docs)   # системные документы (резерв, выдача) тоже содержат маркер в основании
        final = any(MARK in i["title"] and i["status"] == "open" for i in invs)
        return "done" if final else ("partial" if has_docs or any(MARK in i["title"] for i in invs) else "fresh")

    def stock(self):
        return self.api("GET", "/stock", role="stockkeeper")

    def best_location(self, code, need=0):
        """Место с наибольшим свободным остатком материала (для выдачи без резерва)."""
        rows = [r for r in self.stock() if r["material_id"] == self.mat[code]]
        rows.sort(key=lambda r: -r["available"])
        if not rows or rows[0]["available"] < need:
            raise SeedError(f"Недостаточно доступного остатка {PREFIX}{code}: нужно {need}")
        return rows[0]["location_id"]

    def qty(self, code, q):
        unit = next(m for m in MATERIALS if m[0] == code)[3]
        return q if dict(UNITS)[unit] else int(q)

    def today_minus(self, days):
        return (date.today() - timedelta(days=days)).isoformat()

    # ---- операции
    def receipts(self):
        order = [m for m in MATERIALS]
        chunks, i = [], 0
        for size in RECEIPT_SIZES:
            chunks.append(order[i:i + size]); i += size
        for k, chunk in enumerate(chunks):
            lines, rr = [], 0
            for m in chunk:
                shelves = self.loc_of_wh[f"DEMO-W{m[9]}"]
                lines.append({"material_id": self.mat[m[0]], "quantity": m[8], "unit_price": m[7], "location_id": shelves[(rr + k) % len(shelves)]}); rr += 1
            self.doc(self.api("POST", "/receipts", role="stockkeeper", json={
                "basis": f"{MARK}: поступление по накладной {MARK}-ТН-{k + 1:04d}", "counterparty": SUPPLIERS[k % len(SUPPLIERS)], "basis_doc_no": f"{MARK}-ТН-{k + 1:04d}",
                "basis_doc_date": self.today_minus(60 - k * 4), "to_location_id": lines[0]["location_id"], "lines": lines}))
        movable = [m for m in MATERIALS if m[0] not in LOW]
        for k in range(6):  # повторные поставки по другим ценам: показывают пересчёт средней стоимости
            lines = []
            for m in self.rng.sample(movable, 3 if k % 2 else 2):
                shelves = self.loc_of_wh[f"DEMO-W{m[9]}"]
                q = self.qty(m[0], max(1, round(m[8] * self.rng.choice([0.1, 0.15, 0.2]), 1)))
                lines.append({"material_id": self.mat[m[0]], "quantity": q, "unit_price": round(m[7] * self.rng.choice([0.93, 1.05, 1.08]), 2), "location_id": shelves[0]})
            n = len(chunks) + k + 1
            self.doc(self.api("POST", "/receipts", role="stockkeeper", json={
                "basis": f"{MARK}: дополнительная поставка по накладной {MARK}-ТН-{n:04d}", "counterparty": SUPPLIERS[(k + 2) % len(SUPPLIERS)], "basis_doc_no": f"{MARK}-ТН-{n:04d}",
                "basis_doc_date": self.today_minus(30 - k * 3), "to_location_id": lines[0]["location_id"], "lines": lines}))
        self.out(f"  поступления: {len(RECEIPT_SIZES) + 6}")

    def transfers(self):
        rows = [r for r in self.stock() if r["available"] >= 40 and r["code"][len(PREFIX):] not in LOW]
        rows.sort(key=lambda r: (r["code"], r["location_id"]))
        picked, seen = [], set()
        for r in rows:
            if r["material_id"] not in seen:
                seen.add(r["material_id"]); picked.append(r)
        picked = picked[:: max(1, len(picked) // 8)][:8]
        all_leaves = [l for ls in self.loc_of_wh.values() for l in ls]
        for k, r in enumerate(picked):
            code = r["code"][len(PREFIX):]
            others = [l for l in all_leaves if l != r["location_id"]]
            target = others[(k * 5 + 3) % len(others)]
            q = self.qty(code, max(1, math.floor(r["available"] * 0.2)))
            self.doc(self.api("POST", "/transfers", role="stockkeeper", json={"basis": f"{MARK}: перемещение по заявке склада №{k + 1}",
                                                                              "lines": [{"material_id": r["material_id"], "quantity": q, "from_location_id": r["location_id"], "to_location_id": target}]}))
        self.out(f"  перемещения: {len(picked)}")

    def requests(self):
        for k, (dest, basis, lines, state, manual, partial) in enumerate(REQUESTS, 1):
            card = self.api("POST", "/requests", role="requester", json={
                "basis": f"{MARK}: {basis}", "destination_id": self.ext[dest], "needed_by": (date.today() + timedelta(days=7 + k)).isoformat(),
                "comment": f"{MARK}: учебный пример, сценарий «{state}»", "lines": [{"material_id": self.mat[c], "quantity": self.qty(c, q)} for c, q in lines]})
            rid, line_id = card["id"], {l["material_id"]: l["id"] for l in card["lines"]}
            self.req_ids.append(rid)
            if state == "new":
                continue
            if state == "cancel_new":
                self.doc(self.api("POST", f"/requests/{rid}/cancel", role="requester", json={"comment": f"{MARK}: создана по ошибке"})); continue
            if state == "part_reserved":
                self.doc(self.api("POST", f"/requests/{rid}/reserve", role="stockkeeper", json={"lines": [
                    {"request_line_id": line_id[self.mat[c]], "location_id": self.best_location(c, self.qty(c, q)), "quantity": self.qty(c, q)} for c, q in manual.items()]}))
                continue
            self.doc(self.api("POST", f"/requests/{rid}/reserve", role="stockkeeper", json={}))
            if state == "cancel_reserved":
                self.doc(self.api("POST", f"/requests/{rid}/cancel", role="stockkeeper", json={"comment": f"{MARK}: работы перенесены"})); continue
            if state == "issued":
                self.doc(self.api("POST", f"/requests/{rid}/issue", role="stockkeeper", json={})); continue
            if state in ("part_issued", "closed"):
                full = self.api("GET", f"/requests/{rid}", role="stockkeeper")
                issue = []
                for code, q in partial.items():
                    rv = max((r for r in full["reservations"] if r["material_id"] == self.mat[code]), key=lambda r: r["quantity"])
                    issue.append({"request_line_id": line_id[self.mat[code]], "location_id": rv["location_id"], "quantity": self.qty(code, q)})
                self.doc(self.api("POST", f"/requests/{rid}/issue", role="stockkeeper", json={"lines": issue}))
                if state == "closed":
                    self.doc(self.api("POST", f"/requests/{rid}/close", role="stockkeeper", json={"comment": f"{MARK}: остальное не потребовалось"}))
        self.out(f"  потребности: {len(REQUESTS)}")

    def direct_issues(self):
        for k, (dest, basis, lines) in enumerate(DIRECT, 1):
            body = [{"material_id": self.mat[c], "location_id": self.best_location(c, self.qty(c, q)), "quantity": self.qty(c, q)} for c, q in lines]
            self.doc(self.api("POST", "/issues", role="stockkeeper", json={"basis": f"{MARK}: выдача без резерва — {basis}", "to_location_id": self.ext[dest], "basis_doc_no": f"{MARK}-НР-{k:03d}", "lines": body}))
        self.out(f"  выдачи без резерва: {len(DIRECT)}")

    def settle(self):
        """Возвраты и потребление. Эталон: 150 м выдано → 30 м возвращено → 120 м израсходовано."""
        lines = self.api("GET", "/issue_lines", role="stockkeeper")
        cable = next(l for l in lines if l["material_id"] == self.mat["CAB-001"] and l["quantity"] == 150)
        place = cable["from_location_id"]           # возвращаем туда же, откуда выдавали
        self.doc(self.api("POST", "/returns", role="stockkeeper", json={"basis": f"{MARK}: возврат неиспользованного кабеля", "lines": [{"issue_line_id": cable["id"], "quantity": 30, "location_id": place}]}))
        self.doc(self.api("POST", "/consumptions", role="stockkeeper", json={"basis": f"{MARK}: акт расхода кабеля", "lines": [{"issue_line_id": cable["id"], "quantity": 120}]}))
        rest = sorted((l for l in lines if l["id"] != cable["id"]), key=lambda l: l["id"])
        ret = con = 0
        for i, l in enumerate(rest):
            q, frac = l["open"], not float(l["open"]).is_integer()
            cut = lambda x: max(1, math.floor(x)) if not frac else round(x, 1)
            home = l["from_location_id"]
            act = i % 7
            if q < 2 and act in (1, 2, 4):
                act = 0
            if act in (0, 5):
                self.doc(self.api("POST", "/consumptions", role="stockkeeper", json={"basis": f"{MARK}: акт расхода материалов", "lines": [{"issue_line_id": l["id"], "quantity": q}]})); con += 1
            elif act == 1:
                part = cut(q * 0.25)
                self.doc(self.api("POST", "/returns", role="stockkeeper", json={"basis": f"{MARK}: возврат излишка", "lines": [{"issue_line_id": l["id"], "quantity": part, "location_id": home}]}))
                self.doc(self.api("POST", "/consumptions", role="stockkeeper", json={"basis": f"{MARK}: акт расхода материалов", "lines": [{"issue_line_id": l["id"], "quantity": round(q - part, 3)}]})); ret += 1; con += 1
            elif act == 2:
                self.doc(self.api("POST", "/consumptions", role="stockkeeper", json={"basis": f"{MARK}: частичный акт расхода", "lines": [{"issue_line_id": l["id"], "quantity": cut(q * 0.6)}]})); con += 1
            elif act == 3:
                self.doc(self.api("POST", "/returns", role="stockkeeper", json={"basis": f"{MARK}: полный возврат материала", "lines": [{"issue_line_id": l["id"], "quantity": q, "location_id": home}]})); ret += 1
            elif act == 4:
                self.doc(self.api("POST", "/returns", role="stockkeeper", json={"basis": f"{MARK}: частичный возврат", "lines": [{"issue_line_id": l["id"], "quantity": cut(q * 0.3), "location_id": home}]})); ret += 1
            # act == 6 — выдача остаётся незавершённой (материал у получателя)
        self.out(f"  возвраты: {ret + 1}, потребление: {con + 1} (эталон 150 / 30 / 120 выполнен)")

    def inventories(self):
        w2 = self.wh["DEMO-W2"]["id"]; w3 = self.wh["DEMO-W3"]["id"]
        locs = {l["id"]: l for l in self.api("GET", "/locations")}
        stock = self.stock()
        reserved = {(r["material_id"], r["location_id"]): r["reserved"] for r in stock}
        rack2 = next(l for l in locs.values() if l["warehouse_id"] == w2 and l["code"] == "C1")
        inv = self.api("POST", "/inventories", role="stockkeeper", json={"warehouse_id": w2, "root_location_id": rack2["id"], "title": f"{MARK}: инвентаризация стеллажа C1 (завершена)"})
        detail = self.api("GET", f"/inventories/{inv['id']}", role="stockkeeper")
        tweaks = {0: -1, 1: +1, 2: -2}          # небольшие расхождения: недостача, излишек, недостача
        counts = []
        for i, l in enumerate(detail["lines"]):
            counted = l["expected"] + tweaks.get(i, 0)
            if counted < max(reserved.get((l["material_id"], l["location_id"]), 0), 0):   # нельзя ниже резерва
                counted = l["expected"]
            counts.append({"material_id": l["material_id"], "location_id": l["location_id"], "counted": counted})
        self.api("PUT", f"/inventories/{inv['id']}/counts", role="stockkeeper", json={"lines": counts})
        self.doc(self.api("POST", f"/inventories/{inv['id']}/complete", role="stockkeeper"))
        # открытая: один небольшой стеллаж склада участка (остальные места склада не блокируются)
        rack3 = next(l for l in locs.values() if l["warehouse_id"] == w3 and l["code"] == "D1")
        inv2 = self.api("POST", "/inventories", role="stockkeeper", json={"warehouse_id": w3, "root_location_id": rack3["id"], "title": f"{MARK}: инвентаризация стеллажа D1 (ввод факта)"})
        d2 = self.api("GET", f"/inventories/{inv2['id']}", role="stockkeeper")
        half = [{"material_id": l["material_id"], "location_id": l["location_id"], "counted": l["expected"]} for l in d2["lines"][: max(1, len(d2["lines"]) // 2)]]
        if half:
            self.api("PUT", f"/inventories/{inv2['id']}/counts", role="stockkeeper", json={"lines": half})
        self.out("  инвентаризации: 2 (одна проведена, одна открыта на стеллаже D1)")

    def operations(self):
        self.out("Создание демонстрационных операций:")
        for step in (self.receipts, self.transfers, self.requests, self.direct_issues, self.settle, self.inventories):
            step()
        self.stats["requests"] = len(self.req_ids)

    # ---- проверка и отчёт
    def verify(self):
        """Контроль: остаток по журналу (годовая выписка) = фактический остаток; эталон 150/30/120."""
        rep = self.api("GET", f"/reports/annual?year={date.today().year}", role="accountant")
        fact = {}
        for r in self.api("GET", "/stock", role="accountant"):
            fact[r["material_id"]] = fact.get(r["material_id"], 0) + r["on_hand"]
        byc = {PREFIX + m[0]: self.mat[m[0]] for m in MATERIALS}
        bad = [r["code"] for r in rep["summary"] if r["code"] in byc and abs(r["closing_qty"] - fact.get(byc[r["code"]], 0)) > 1e-6]
        if bad:
            raise SeedError(f"Контроль не пройден: остаток по журналу не совпадает с фактическим: {bad[:3]}")
        line = next(l for l in self.api("GET", "/issue_lines?all=true", role="stockkeeper") if l["material_id"] == self.mat["CAB-001"] and l["quantity"] == 150)
        if (line["returned"], line["consumed"], line["open"]) != (30, 120, 0):
            raise SeedError(f"Эталон 150/30/120 не сошёлся: {line}")
        self.out(f"Контроль пройден: остаток по журналу = фактический остаток ({len(rep['summary'])} материалов); пример 150 м / 30 м / 120 м сходится.")

    def final_report(self):
        docs = self.api("GET", "/documents?limit=2000")
        mine = [d for d in docs if MARK in d["basis"]]
        by = {}
        for d in mine:
            by[d["type"]] = by.get(d["type"], 0) + 1
        moves = [m for m in self.api("GET", "/movements?limit=5000", role="accountant") if MARK in m["basis"]]
        reqs = [r for r in self.api("GET", "/requests", role="stockkeeper") if MARK in r["basis"]]
        statuses = {}
        for r in reqs:
            statuses[r["status"]] = statuses.get(r["status"], 0) + 1
        self.out("\n=== Итоги наполнения демо-базы ===")
        self.out(f"Создано в этом запуске: категорий {self.stats['categories']}, единиц {self.stats['units']}, складов {self.stats['warehouses']}, локаций {self.stats['locations']}, "
                 f"материалов {self.stats['materials']}, пользователей {self.stats['users']}")
        self.out(f"В базе: документов {len(mine)} (поступлений {by.get('receipt', 0)}, перемещений {by.get('transfer', 0)}, выдач {by.get('issue', 0)}, возвратов {by.get('return', 0)}, "
                 f"потреблений {by.get('consumption', 0)}, инвентаризаций {by.get('inventory', 0)}), записей журнала {len(moves)}")
        self.out(f"Потребностей {len(reqs)}: " + ", ".join(f"{k} — {v}" for k, v in sorted(statuses.items())))
        done_req = sum(v for k, v in statuses.items() if k in ("issued", "closed", "cancelled"))
        closed_issues = sum(1 for l in self.api("GET", "/issue_lines?all=true", role="stockkeeper") if l["open"] == 0)
        done_inv = sum(1 for i in self.api("GET", "/inventories") if MARK in i["title"] and i["status"] == "completed")
        self.out(f"Завершённых сценариев: {done_req + closed_issues + done_inv} (завершённые потребности {done_req}, закрытые выдачи {closed_issues}, проведённые инвентаризации {done_inv})")
        self.out(f"Демо-пользователи (пароль {DEMO_USER_PASSWORD}): " + ", ".join(u[0] for u in DEMO_USERS))

    def run(self, confirm, api_url, allow_remote, dry_run=False):
        if dry_run:
            return self.dry_run(api_url, allow_remote)
        self.safety(confirm, api_url, allow_remote)
        self.login_admin()
        self.reference_data()
        state = self.state()
        if state == "done":
            self.out("Демонстрационные данные уже созданы — дубликаты не создаются.")
            self.final_report(); return "done"
        if state == "partial":
            raise SeedError("Найден незавершённый прошлый запуск (часть демо-операций уже создана). Чтобы не создавать дубли и не нарушать остатки, запустите скрипт "
                            "на новой демонстрационной базе (docker compose -f docker-compose.demo.yml down -v выполняется только для ДЕМО-стенда).")
        self.operations()
        self.verify()
        self.final_report()
        return "created"

    def dry_run(self, api_url, allow_remote):
        zones = [(c, z) for _, _, _, zs in WAREHOUSES for c, _, racks in zs for z in [racks]]
        storage = sum(1 + sum(1 + len(s) for _, _, s in racks) for _, racks in zones)
        self.out("РЕЖИМ ПРЕДВАРИТЕЛЬНОГО ПРОСМОТРА (--dry-run): ничего не будет изменено.\n")
        self.out(f"Адрес API: {api_url}")
        host = urlparse(api_url).hostname or ""
        self.out(f"  локальный адрес: {'да' if host in ('localhost', '127.0.0.1', '::1', 'testserver') or allow_remote else 'НЕТ — запуск будет отклонён без --allow-remote'}")
        try:
            h = self.c.get("/health").json()
            self.out(f"  сервер доступен; признак демо-режима: {'да' if h.get('demo') else 'НЕТ — запуск будет отклонён'}")
        except Exception as e:
            self.out(f"  сервер недоступен: {e}")
        self.out("\nБудет создано (если ещё отсутствует):")
        self.out(f"  категорий: {len(CATEGORIES)}, единиц измерения: {len(UNITS)}, складов: {len(WAREHOUSES)}, мест хранения: {storage}, получателей: {len(EXTERNALS)}")
        self.out(f"  материалов: {len(MATERIALS)} (коды {PREFIX}…), демо-пользователей: {len(DEMO_USERS)}")
        self.out(f"  поступлений: {len(RECEIPT_SIZES) + 6}, перемещений: 8, потребностей: {len(REQUESTS)}, выдач без резерва: {len(DIRECT)}, инвентаризаций: 2")
        self.out("  плюс резервирования, выдачи по потребностям, возвраты и потребление (эталон: 150 м выдано → 30 м возвращено → 120 м израсходовано)")
        self.out("\nВсе операции выполняются через API системы с реальным временем; существующие данные не изменяются и не удаляются.")
        return "dry-run"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Наполнение демонстрационной базы системы учёта ЗИП (только через API).")
    ap.add_argument("--api", default=os.getenv("ZIP_API", DEFAULT_API), help=f"адрес API (по умолчанию {DEFAULT_API} — демо-стенд)")
    ap.add_argument("--confirm-demo", action="store_true", help="подтверждаю: это демонстрационная база")
    ap.add_argument("--dry-run", action="store_true", help="показать, что будет создано, ничего не меняя")
    ap.add_argument("--allow-remote", action="store_true", help="разрешить нелокальный адрес API")
    ap.add_argument("--admin-login", default="admin")
    ap.add_argument("--admin-password", default=os.getenv("ZIP_ADMIN_PASSWORD", DEFAULT_ADMIN_PASSWORD))
    a = ap.parse_args(argv)
    confirm = a.confirm_demo or os.getenv("ZIP_DEMO_CONFIRM") == "YES"
    with httpx.Client(base_url=a.api, timeout=30, trust_env=False) as client:
        seeder = Seeder(client, admin_login=a.admin_login, admin_password=a.admin_password)
        try:
            seeder.run(confirm, a.api, a.allow_remote, a.dry_run)
        except SeedError as e:
            print(f"ОСТАНОВЛЕНО: {e}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
