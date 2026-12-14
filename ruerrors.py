"""Перевод сообщений валидации Pydantic на русский язык (сама причина ошибки сохраняется)."""
FIELDS = {"quantity": "Количество", "unit_price": "Цена", "material_id": "Материал", "location_id": "Место",
          "from_location_id": "Откуда", "to_location_id": "Куда", "destination_id": "Получатель", "lines": "Строки",
          "basis": "Основание", "code": "Код", "name": "Наименование", "login": "Логин", "password": "Пароль",
          "new_password": "Новый пароль", "old_password": "Текущий пароль", "full_name": "ФИО", "role": "Роль",
          "category_id": "Категория", "unit_id": "Единица измерения", "min_stock": "Неснижаемый остаток",
          "warehouse_id": "Склад", "parent_id": "Родитель", "kind": "Тип места", "title": "Название",
          "counted": "Фактическое количество", "request_line_id": "Строка потребности", "issue_line_id": "Строка выдачи",
          "needed_by": "Нужно к дате", "basis_doc_date": "Дата документа", "shelf_life_days": "Срок годности",
          "reservation_id": "Резерв", "year": "Год"}


def _msg(e: dict) -> str:
    t, ctx = e.get("type", ""), e.get("ctx") or {}
    if t == "missing":
        return "обязательное поле не заполнено"
    if t == "greater_than":
        return f"значение должно быть больше {ctx.get('gt')}"
    if t == "greater_than_equal":
        return f"значение не может быть меньше {ctx.get('ge')}"
    if t == "less_than_equal":
        return f"значение не может быть больше {ctx.get('le')}"
    if t == "string_too_short":
        return "поле не может быть пустым"
    if t == "too_short":
        return "нужна хотя бы одна строка"
    if t in ("decimal_max_places", "decimal_whole_digits", "decimal_max_digits"):
        return "слишком много знаков" + (f" (не более {ctx['decimal_places']} после запятой)" if "decimal_places" in ctx else "")
    if t in ("decimal_parsing", "decimal_type", "float_parsing", "float_type"):
        return "должно быть числом"
    if t in ("int_parsing", "int_type", "int_from_float"):
        return "должно быть целым числом"
    if t in ("date_parsing", "date_from_datetime_parsing", "date_type"):
        return "неверная дата (ожидается ГГГГ-ММ-ДД)"
    if t in ("literal_error", "enum"):
        return "недопустимое значение"
    if t == "extra_forbidden":
        return "неизвестное поле"
    if t in ("bool_parsing", "bool_type"):
        return "должно быть «да» или «нет»"
    if t in ("json_invalid", "model_attributes_type", "model_type"):
        return "некорректный формат запроса"
    return e.get("msg", "некорректное значение")


def _where(loc) -> str:
    parts = []
    for x in loc[1:] if loc and loc[0] in ("body", "query", "path") else loc:
        parts.append(f"позиция {x + 1}" if isinstance(x, int) else FIELDS.get(x, str(x)))
    return " → ".join(parts)


def humanize(errors: list) -> str:
    return "Проверьте данные — " + "; ".join(f"{_where(e['loc'])}: {_msg(e)}".strip(": ") for e in errors)
