"""Подключение к БД, общие типы и идемпотентная миграция схемы.

create_all() создаёт только отсутствующие таблицы и не добавляет колонки в существующие,
поэтому upgrade_schema() доводит БД, созданную прежней версией проекта, до текущей схемы
(данные сохраняются). При пустой БД она ничего не ломает.
"""
import logging
import os
from decimal import Decimal

from sqlalchemy import Numeric, create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

log = logging.getLogger("zip")

engine = create_engine(os.getenv("DATABASE_URL", "postgresql+psycopg://hd:hd@db/helpdesk"), pool_pre_ping=True)

# Повторяем только сетевые сбои и взаимные блокировки (deadlock) — бизнес-ошибки не повторяются.
db_retry = retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=0.5),
                 retry=retry_if_exception_type(OperationalError), reraise=True)

Q = Numeric(14, 3)   # количество
C = Numeric(16, 4)   # цена / себестоимость единицы
M = Numeric(18, 2)   # денежная сумма


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------- миграция
_ADD_COLUMNS = [  # (таблица, колонка, определение) — всё с безопасными значениями по умолчанию
    ("users", "must_change_password", "boolean NOT NULL DEFAULT false"),
    ("users", "failed_attempts", "integer NOT NULL DEFAULT 0"),
    ("users", "locked_until", "timestamp"),
    ("users", "created_at", "timestamp NOT NULL DEFAULT now()"),
    ("units", "allow_fraction", "boolean NOT NULL DEFAULT true"),
    ("material_categories", "description", "text"),
    ("materials", "description", "text"),
    ("materials", "manufacturer", "text"),
    ("materials", "part_number", "text"),
    ("materials", "applicability", "text"),
    ("materials", "storage_conditions", "text"),
    ("materials", "shelf_life_days", "integer"),
    ("materials", "avg_cost", "numeric(16,4) NOT NULL DEFAULT 0"),
    ("materials", "created_at", "timestamp NOT NULL DEFAULT now()"),
    ("warehouses", "address", "text"),
    ("warehouses", "is_active", "boolean NOT NULL DEFAULT true"),
    ("storage_locations", "is_active", "boolean NOT NULL DEFAULT true"),
    ("stock_balances", "updated_at", "timestamp NOT NULL DEFAULT now()"),
    ("material_requests", "needed_by", "date"),
    ("material_requests", "comment", "text"),
    ("documents", "request_id", "integer"),
    ("documents", "counterparty", "text"),
    ("documents", "basis_doc_no", "text"),
    ("documents", "basis_doc_date", "date"),
    ("documents", "comment", "text"),
    ("issue_lines", "request_line_id", "integer"),
    ("issue_lines", "from_location_id", "integer"),
    ("issue_lines", "unit_cost", "numeric(16,4) NOT NULL DEFAULT 0"),
    ("stock_movements", "unit_cost", "numeric(16,4) NOT NULL DEFAULT 0"),
    ("stock_movements", "amount", "numeric(18,2) NOT NULL DEFAULT 0"),
    ("stock_movements", "request_id", "integer"),
    ("reservations", "request_line_id", "integer"),
]

_CONSTRAINTS = [  # (таблица, имя, условие) — добавляются, только если их ещё нет
    ("issue_lines", "ck_issue_lines_balance", "returned >= 0 AND consumed >= 0 AND returned + consumed <= quantity"),
    ("reservations", "ck_reservations_qty", "quantity >= 0"),
    ("stock_movements", "ck_movements_qty", "quantity > 0"),
    ("storage_locations", "ck_locations_kind",
     "(kind = 'storage' AND warehouse_id IS NOT NULL) OR (kind = 'external' AND warehouse_id IS NULL)"),
]

_IMMUTABLE_JOURNAL = """
CREATE OR REPLACE FUNCTION stock_movements_immutable() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Журнал движений неизменяем: UPDATE и DELETE запрещены';
END; $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_stock_movements_immutable ON stock_movements;
CREATE TRIGGER trg_stock_movements_immutable BEFORE UPDATE OR DELETE ON stock_movements
    FOR EACH ROW EXECUTE FUNCTION stock_movements_immutable();
"""


def _has_column(conn, table, column):
    return conn.execute(text("SELECT 1 FROM information_schema.columns WHERE table_name=:t AND column_name=:c"),
                        {"t": table, "c": column}).first() is not None


def _migrate_legacy_requests(conn):
    """Старая схема хранила строки потребности текстом «материал:кол-во;...» — переносим в request_lines."""
    if not _has_column(conn, "material_requests", "lines"):
        return
    rows = conn.execute(text("SELECT id, lines, status FROM material_requests ORDER BY id")).all()
    for rid, lines, status in rows:
        if conn.execute(text("SELECT 1 FROM request_lines WHERE request_id=:r LIMIT 1"), {"r": rid}).first():
            continue
        merged = {}  # в старой схеме один материал мог встретиться в потребности несколько раз
        for part in filter(None, (lines or "").split(";")):
            try:
                mid, qty = part.split(":")
                merged[int(mid)] = merged.get(int(mid), 0) + Decimal(qty)
            except (ValueError, ArithmeticError):
                log.warning("Потребность %s: не удалось разобрать строку %r", rid, part)
        for mid, qty in merged.items():
            conn.execute(text("INSERT INTO request_lines(request_id, material_id, quantity, issued) "
                              "VALUES (:r, :m, :q, 0)"), {"r": rid, "m": mid, "q": qty})
    # В старой версии статус issued ставился при ЛЮБОЙ выдаче, даже частичной, и фактическое выданное
    # количество по потребности не хранилось — достоверно «выполнено» не утверждаем, закрываем.
    # Если у такой потребности остались резервы, оставляем её «в работе» (reserved), чтобы кладовщик мог их
    # выдать или снять; иначе остаток оказался бы заблокирован навсегда.
    conn.execute(text("""UPDATE material_requests r SET status = CASE WHEN EXISTS
        (SELECT 1 FROM reservations v WHERE v.request_id = r.id AND v.quantity > 0) THEN 'reserved' ELSE 'closed' END
        WHERE r.status = 'issued'"""))
    conn.execute(text("ALTER TABLE material_requests ALTER COLUMN lines DROP NOT NULL"))
    conn.execute(text("ALTER TABLE material_requests RENAME COLUMN lines TO lines_legacy"))


def _migrate_legacy_links(conn):
    # резервы старой версии не были привязаны к строке потребности
    conn.execute(text("""
        INSERT INTO request_lines(request_id, material_id, quantity, issued)
        SELECT r.request_id, r.material_id, sum(r.quantity), 0 FROM reservations r
        WHERE r.request_line_id IS NULL AND NOT EXISTS
              (SELECT 1 FROM request_lines l WHERE l.request_id=r.request_id AND l.material_id=r.material_id)
        GROUP BY r.request_id, r.material_id"""))
    conn.execute(text("""
        UPDATE reservations r SET request_line_id = (SELECT min(l.id) FROM request_lines l
               WHERE l.request_id=r.request_id AND l.material_id=r.material_id)
        WHERE r.request_line_id IS NULL"""))
    # одна строка резерва на (строка потребности, место)
    conn.execute(text("""
        WITH d AS (SELECT min(id) keep, request_line_id, location_id, sum(quantity) q FROM reservations
                   WHERE request_line_id IS NOT NULL GROUP BY request_line_id, location_id HAVING count(*) > 1)
        UPDATE reservations r SET quantity = d.q FROM d WHERE r.id = d.keep"""))
    conn.execute(text("""
        DELETE FROM reservations r USING (SELECT min(id) keep, request_line_id, location_id FROM reservations
               WHERE request_line_id IS NOT NULL GROUP BY request_line_id, location_id HAVING count(*) > 1) d
        WHERE r.request_line_id = d.request_line_id AND r.location_id = d.location_id AND r.id <> d.keep"""))
    # откуда выдано — из журнала
    conn.execute(text("""
        UPDATE issue_lines il SET from_location_id = m.from_location_id FROM stock_movements m
        WHERE m.issue_line_id = il.id AND m.type = 'issue' AND il.from_location_id IS NULL"""))
    # штучный учёт: запрещаем дробные количества, только если в истории их не было
    conn.execute(text("""
        UPDATE units u SET allow_fraction = false WHERE u.name IN ('шт.', 'шт', 'компл.', 'упак.')
        AND NOT EXISTS (SELECT 1 FROM stock_movements m JOIN materials x ON x.id = m.material_id
                        WHERE x.unit_id = u.id AND m.quantity <> trunc(m.quantity))"""))


def _dedupe_location_codes(conn):
    """В старой схеме UNIQUE не работал для верхнего уровня (NULL ≠ NULL) — дубли кодов возможны.
    Более поздним дублям добавляем суффикс -id (ничего не удаляется), иначе уникальный индекс не создать."""
    n = conn.execute(text("""
        UPDATE storage_locations l SET code = l.code || '-' || l.id
        WHERE EXISTS (SELECT 1 FROM storage_locations e WHERE e.id < l.id AND e.code = l.code
                      AND coalesce(e.warehouse_id, 0) = coalesce(l.warehouse_id, 0)
                      AND coalesce(e.parent_id, 0) = coalesce(l.parent_id, 0))""")).rowcount
    if n:
        log.warning("Миграция: переименовано %s мест с повторяющимся кодом (добавлен суффикс -id)", n)


def upgrade_schema():
    from sqlalchemy import inspect
    import models  # noqa: F401  (регистрация моделей в Base.metadata)
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(727001)"))  # один мигрирующий процесс за раз
        fresh = not inspect(conn).has_table("users")
        Base.metadata.create_all(conn)
        if not fresh:
            for table, col, ddl in _ADD_COLUMNS:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {ddl}"))
            _migrate_legacy_requests(conn)
            _migrate_legacy_links(conn)
            _dedupe_location_codes(conn)
            for table in Base.metadata.sorted_tables:       # индексы, которых нет в старых таблицах
                for ix in table.indexes:
                    sp = conn.begin_nested()
                    try:
                        ix.create(conn, checkfirst=True)
                        sp.commit()
                    except Exception as e:  # например, дубли в старых данных мешают UNIQUE-индексу
                        sp.rollback()
                        log.warning("Индекс %s не создан: %s", ix.name, str(e).splitlines()[0])
            for table, name, cond in _CONSTRAINTS:
                if not conn.execute(text("SELECT 1 FROM pg_constraint WHERE conname=:n"), {"n": name}).first():
                    sp = conn.begin_nested()
                    try:
                        conn.execute(text(f"ALTER TABLE {table} ADD CONSTRAINT {name} CHECK ({cond})"))
                        sp.commit()
                    except Exception as e:
                        sp.rollback()
                        log.warning("Ограничение %s не добавлено (данные не проходят): %s", name, str(e).splitlines()[0])
        conn.execute(text(_IMMUTABLE_JOURNAL))
