from copy import copy
from openpyxl import load_workbook
from io import BytesIO
from pathlib import Path
from datetime import datetime
import csv
import time
import pandas as pd
import re
import requests

from ai_assistant import CatalogTools, analyze_position


# ============================================================
# 1. ВИТЯГУВАННЯ КОДІВ ДЛЯ ВИДАЛЕННЯ
# ============================================================

def extract_ro_codes(file_bytes):
    workbook = load_workbook(BytesIO(file_bytes), data_only=True)
    codes = set()
    pattern = re.compile(r"РО\d+", re.IGNORECASE)

    try:
        for sheet in workbook.worksheets:
            for row in sheet.iter_rows():
                for cell in row:
                    if cell.value is not None:
                        codes.update(
                            code.upper()
                            for code in pattern.findall(str(cell.value))
                        )
    finally:
        workbook.close()

    return codes


# ============================================================
# 2. ВИДАЛЕННЯ ПОЗИЦІЙ ЗА ТОЧНИМ КОДОМ
# ============================================================

def remove_positions(main_bytes, delete_bytes):
    codes = extract_ro_codes(delete_bytes)

    if not codes:
        raise ValueError("У файлі видалення не знайдено кодів РО.")

    workbook = load_workbook(BytesIO(main_bytes))
    removed = []
    found_codes = set()

    try:
        for sheet in workbook.worksheets:
            rows_to_delete = []

            for row in sheet.iter_rows():
                row_codes = set()

                for cell in row:
                    if cell.value is not None:
                        matches = re.findall(
                            r"РО\d+",
                            str(cell.value),
                            re.IGNORECASE
                        )
                        row_codes.update(code.upper() for code in matches)

                matching = row_codes.intersection(codes)
                if matching:
                    rows_to_delete.append(row[0].row)
                    found_codes.update(matching)
                    removed.append({
                        "Аркуш": sheet.title,
                        "Рядок": row[0].row,
                        "Коди": ", ".join(sorted(matching))
                    })

            for row_number in reversed(rows_to_delete):
                sheet.delete_rows(row_number, 1)

        not_found = codes - found_codes

        output = BytesIO()
        workbook.save(output)
        result_bytes = output.getvalue()
    finally:
        workbook.close()

    report = {
        "Кодів у списку": len(codes),
        "Знайдено кодів": len(found_codes),
        "Не знайдено кодів": len(not_found),
        "Видалено рядків": len(removed),
        "Видалені позиції": removed,
        "Не знайдені коди": sorted(not_found)
    }

    return result_bytes, report


# ============================================================
# 3. ЧИТАННЯ ФАЙЛУ НОВОЇ НОМЕНКЛАТУРИ
# ============================================================

def _read_new_positions(add_bytes):
    source = pd.read_excel(
        BytesIO(add_bytes),
        header=None,
        dtype=str
    )

    def normalize(value):
        if pd.isna(value):
            return ""
        return " ".join(str(value).lower().strip().split())

    code_col = None
    name_col = None
    header_row = -1

    for i in range(min(30, len(source))):
        values = [normalize(v) for v in source.iloc[i].tolist()]

        for j, value in enumerate(values):
            if value == "код":
                code_col = j
            elif value == "повне найменування":
                name_col = j

        if code_col is not None and name_col is not None:
            header_row = i
            break

    # Формат відомого файлу: A — Код, C — Повне найменування
    if code_col is None or name_col is None:
        code_col, name_col, header_row = 0, 2, -1

    positions = []
    for _, row in source.iloc[header_row + 1:].iterrows():
        if len(row) <= max(code_col, name_col):
            continue

        code = row.iloc[code_col]
        full_name = row.iloc[name_col]

        if pd.isna(code) or pd.isna(full_name):
            continue

        code = str(code).strip()
        full_name = str(full_name).strip()

        if not code or not full_name:
            continue
        if code.lower() == "nan" or full_name.lower() == "nan":
            continue

        positions.append({
            "SKU": code,
            "Name": full_name
        })

    if not positions:
        raise ValueError("У файлі немає позицій для додавання.")

    return positions


# ============================================================
# 4. ДОДАВАННЯ ПОЗИЦІЙ ЗА RAG-АНАЛІЗОМ
# ============================================================

def add_positions(main_bytes, add_bytes):
    """
    Індексує каталог один раз.
    Python Tools шукають аналоги й отримують повні поля.
    Qwen3 аналізує RAG-контекст і вибирає SKU аналога.
    Рядок додається лише якщо AI вибрала допустимого кандидата,
    а його текстова схожість проходить мінімальний поріг.
    """

    new_positions = _read_new_positions(add_bytes)

    # Один індекс на весь пакет нових позицій
    catalog_tools = CatalogTools(main_bytes)

    workbook = load_workbook(BytesIO(main_bytes))

    if "Items" not in workbook.sheetnames and "Materials" not in workbook.sheetnames:
        workbook.close()
        raise ValueError("Не знайдено аркушів Items або Materials.")

    added = []
    skipped = []

    try:
        for position in new_positions:
            sku = position["SKU"]
            name = position["Name"]

            # Tool: перевірка дубліката
            if catalog_tools.check_sku(sku)["exists"]:
                skipped.append({
                    "SKU": sku,
                    "Name": name,
                    "Причина": "Такий SKU вже існує"
                })
                continue

            try:
                # RAG: пошук, отримання повних полів і аналіз Qwen3
                ai_result = analyze_position(
                    main_bytes,
                    name,
                    catalog_tools=catalog_tools
                )

                if ai_result["recommendation"] != "use_template":
                    raise ValueError(
                        "AI рекомендує ручну перевірку: "
                        + ai_result["analysis"]
                    )

                best = ai_result.get("selected")
                if not best:
                    raise ValueError("AI не вибрала допустимий аналог.")

                if best["Схожість"] < 55:
                    raise ValueError(
                        f"Недостатня текстова схожість: "
                        f"{best['Схожість']}%"
                    )

                sheet_name = best["Аркуш"]
                if sheet_name not in workbook.sheetnames:
                    raise ValueError("Аркуш аналога не знайдено.")

                sheet = workbook[sheet_name]
                headers = {
                    str(cell.value).strip(): cell.column
                    for cell in sheet[1]
                    if cell.value is not None
                }

                sku_col = headers.get("SKU")
                name_col = headers.get("Name")

                if not sku_col or not name_col:
                    raise ValueError("Не знайдено колонки SKU або Name.")

                # Знаходимо оригінальний рядок шаблону
                template_row = None
                for row_number in range(2, sheet.max_row + 1):
                    value = sheet.cell(row_number, sku_col).value
                    if str(value).strip() == str(best["SKU"]).strip():
                        template_row = row_number
                        break

                if template_row is None:
                    raise ValueError("Не вдалося знайти рядок аналога.")

                new_row = sheet.max_row + 1

                # Копіюємо значення, стилі та форматування аналога
                for col in range(1, sheet.max_column + 1):
                    source_cell = sheet.cell(template_row, col)
                    target_cell = sheet.cell(new_row, col)

                    target_cell.value = source_cell.value

                    if source_cell.has_style:
                        target_cell._style = copy(source_cell._style)

                    if source_cell.number_format:
                        target_cell.number_format = source_cell.number_format

                    if source_cell.alignment:
                        target_cell.alignment = copy(source_cell.alignment)

                    if source_cell.protection:
                        target_cell.protection = copy(source_cell.protection)

                # Перезаписуємо лише новий код та повну назву
                sheet.cell(new_row, sku_col).value = sku
                sheet.cell(new_row, name_col).value = name

                # Оновлюємо індекс, щоб наступні позиції бачили новий SKU
                catalog_tools.sku_index[sku] = {
                    "SKU": sku,
                    "Name": name,
                    "_sheet": sheet_name
                }

                added.append({
                    "SKU": sku,
                    "Name": name,
                    "Аркуш": sheet_name,
                    "Аналог": best["Назва"],
                    "SKU аналога": best["SKU"],
                    "Схожість": best["Схожість"],
                    "Пояснення AI": ai_result["analysis"]
                })

            except requests.exceptions.RequestException as error:
                skipped.append({
                    "SKU": sku,
                    "Name": name,
                    "Причина": f"Помилка підключення до Ollama: {error}"
                })
            except Exception as error:
                skipped.append({
                    "SKU": sku,
                    "Name": name,
                    "Причина": str(error)
                })

        output = BytesIO()
        workbook.save(output)
        result_bytes = output.getvalue()

    finally:
        workbook.close()

    report = {
        "Додано": len(added),
        "Пропущено": len(skipped),
        "Додані позиції": added,
        "Пропущені позиції": skipped
    }

    return result_bytes, report


# ============================================================
# 5. ЗАГАЛЬНА ОБРОБКА НОМЕНКЛАТУРИ
# ============================================================

def _append_processing_log(
    task,
    model,
    input_positions,
    added=0,
    deleted=0,
    skipped=0,
    elapsed_seconds=0,
    status="success",
    error=""
):
    """Додає фактичний результат одного етапу обробки до CSV-журналу."""

    # excel_processor.py розташований у solution/, evidence/ — на рівень вище.
    project_dir = Path(__file__).resolve().parent.parent
    log_dir = project_dir / "evidence" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "processing_log.csv"

    fields = [
        "timestamp",
        "task",
        "model",
        "input_positions",
        "added",
        "deleted",
        "skipped",
        "elapsed_seconds",
        "status",
        "error"
    ]

    row = {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "task": task,
        "model": model,
        "input_positions": input_positions,
        "added": added,
        "deleted": deleted,
        "skipped": skipped,
        "elapsed_seconds": round(float(elapsed_seconds), 2),
        "status": status,
        "error": error
    }

    file_exists = log_path.exists() and log_path.stat().st_size > 0
    with log_path.open("a", newline="", encoding="utf-8-sig") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fields)
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)


def process_nomenclature(main_bytes, delete_bytes=None, add_bytes=None):
    """
    Послідовно видаляє старі та додає нові позиції.
    Повертає оновлений Excel та звіт.
    Кожен етап записується окремим рядком у evidence/logs/processing_log.csv.
    """

    result_bytes = main_bytes
    reports = {}

    if delete_bytes is not None:
        started = time.perf_counter()
        input_count = 0
        try:
            input_count = len(extract_ro_codes(delete_bytes))
            result_bytes, delete_report = remove_positions(
                result_bytes,
                delete_bytes
            )
            elapsed = time.perf_counter() - started
            reports["Видалення"] = delete_report
            _append_processing_log(
                task="Видалення",
                model="Python",
                input_positions=input_count,
                deleted=delete_report.get("Знайдено кодів", 0),
                skipped=delete_report.get("Не знайдено кодів", 0),
                elapsed_seconds=elapsed,
                status="success"
            )
        except Exception as error:
            elapsed = time.perf_counter() - started
            _append_processing_log(
                task="Видалення",
                model="Python",
                input_positions=input_count,
                elapsed_seconds=elapsed,
                status="error",
                error=str(error)
            )
            raise

    if add_bytes is not None:
        started = time.perf_counter()
        input_count = 0
        try:
            input_count = len(_read_new_positions(add_bytes))
            result_bytes, add_report = add_positions(
                result_bytes,
                add_bytes
            )
            elapsed = time.perf_counter() - started
            reports["Додавання"] = add_report
            _append_processing_log(
                task="Додавання",
                model="qwen3:1.7b",
                input_positions=input_count,
                added=add_report.get("Додано", 0),
                skipped=add_report.get("Пропущено", 0),
                elapsed_seconds=elapsed,
                status="success"
            )
        except Exception as error:
            elapsed = time.perf_counter() - started
            _append_processing_log(
                task="Додавання",
                model="qwen3:1.7b",
                input_positions=input_count,
                elapsed_seconds=elapsed,
                status="error",
                error=str(error)
            )
            raise

    return result_bytes, reports
