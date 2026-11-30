import json
import re
import requests

from io import BytesIO
from difflib import SequenceMatcher
from openpyxl import load_workbook

OLLAMA_URL = "http://localhost:11434/api/generate"
MODEL_NAME = "qwen3:1.7b"


def normalize_text(value):
    if value is None:
        return ""
    value = str(value).lower()
    value = re.sub(r"[^a-zа-яіїєґ0-9\s]", " ", value)
    return " ".join(value.split())


class CatalogTools:
    """Python tools для пошуку та читання локального каталогу Prodboard."""

    def __init__(self, workbook_bytes):
        self.records = []
        self.sku_index = {}

        workbook = load_workbook(
            BytesIO(workbook_bytes),
            read_only=True,
            data_only=True
        )
        try:
            for sheet_name in ("Items", "Materials"):
                if sheet_name not in workbook.sheetnames:
                    continue

                sheet = workbook[sheet_name]
                headers = {
                    str(cell.value).strip(): cell.column - 1
                    for cell in sheet[1]
                    if cell.value is not None
                }
                if "Name" not in headers:
                    continue

                for row in sheet.iter_rows(min_row=2, values_only=True):
                    name = row[headers["Name"]]
                    if not name:
                        continue

                    record = {
                        field: (row[index] if index < len(row) else None)
                        for field, index in headers.items()
                    }
                    record["_sheet"] = sheet_name
                    record["_normalized"] = normalize_text(name)
                    record["_tokens"] = set(record["_normalized"].split())
                    self.records.append(record)

                    sku = record.get("SKU")
                    if sku is not None:
                        self.sku_index[str(sku).strip()] = record
        finally:
            workbook.close()

    def search_catalog(self, position_name, limit=5):
        query = normalize_text(position_name)
        query_tokens = set(query.split())
        if not query_tokens:
            return []

        preliminary = []
        for record in self.records:
            tokens = record["_tokens"]
            if not tokens:
                continue

            intersection = len(query_tokens & tokens)
            if not intersection:
                continue

            union = len(query_tokens | tokens)
            jaccard = intersection / union if union else 0
            preliminary.append((jaccard, record))

        preliminary.sort(key=lambda item: item[0], reverse=True)

        candidates = []
        for jaccard, record in preliminary[:40]:
            sequence_score = SequenceMatcher(
                None, query, record["_normalized"]
            ).ratio()
            score = round((jaccard * 0.6 + sequence_score * 0.4) * 100, 2)

            if score < 15:
                continue

            candidates.append({
                "Аркуш": record["_sheet"],
                "SKU": str(record.get("SKU") or ""),
                "Назва": str(record.get("Name") or ""),
                "Категорія": str(record.get("Category") or ""),
                "Code": str(record.get("Code") or ""),
                "Схожість": score
            })

        candidates.sort(key=lambda item: item["Схожість"], reverse=True)
        return candidates[:limit]

    def get_position_details(self, sku):
        record = self.sku_index.get(str(sku).strip())
        if not record:
            return None
        return {
            key: value for key, value in record.items()
            if not key.startswith("_")
        }

    def check_sku(self, sku):
        sku = str(sku).strip()
        return {"SKU": sku, "exists": sku in self.sku_index}


def _call_ollama(prompt, num_ctx=4096):
    response = requests.post(
        OLLAMA_URL,
        json={
            "model": MODEL_NAME,
            "prompt": prompt,
            "stream": False,
            "format": "json",
            "options": {
                "temperature": 0,
                "num_ctx": num_ctx,
                "num_predict": 1200
            },
            "keep_alive": "10m"
        },
        timeout=240
    )
    response.raise_for_status()
    return response.json().get("response", "{}")


def _build_prompt(batch):
    compact_batch = []
    for local_index, item in enumerate(batch):
        compact_batch.append({
            "index": local_index,
            "new_position": item["name"],
            "candidates": [
                {
                    "SKU": c["SKU"],
                    "sheet": c["Аркуш"],
                    "name": c["Назва"],
                    "category": c["Категорія"],
                    "Code": c["Code"],
                    "similarity": c["Схожість"]
                }
                for c in item["candidates"]
            ]
        })

    return f"""
Ти аналізуєш виробничу номенклатуру Prodboard.
Для КОЖНОЇ позиції вибери найкращий аналог тільки зі списку її кандидатів.
Враховуй тип виробу, категорію, Code, назву та розміри.
Не обирай аналог лише через спільні загальні слова.
Не вигадуй SKU.
Якщо надійного аналога немає, поверни selected_sku як null
і recommendation як "manual_review".

Поверни рівно одне рішення для кожного індексу з вхідних даних.
Індекси мають бути саме такими, як у вхідному JSON.
Не пропускай індекси та не додавай інших.

Вхідні дані:
{json.dumps(compact_batch, ensure_ascii=False)}

Формат відповіді:
{{
  "decisions": [
    {{
      "index": 0,
      "selected_sku": "SKU зі списку або null",
      "recommendation": "use_template або manual_review",
      "reason": "коротке пояснення українською"
    }}
  ]
}}
"""


def _parse_decisions(raw):
    parsed = json.loads(raw)
    decisions = parsed.get("decisions", [])
    if not isinstance(decisions, list):
        return {}

    decision_map = {}
    for item in decisions:
        if not isinstance(item, dict):
            continue
        try:
            index = int(item["index"])
        except (KeyError, TypeError, ValueError):
            continue
        decision_map[index] = item

    return decision_map


def _analyze_batch(batch):
    """Аналізує пакет; відсутні рішення повторно запитує окремо."""
    decisions = {}

    try:
        raw = _call_ollama(_build_prompt(batch))
        decisions = _parse_decisions(raw)
    except Exception:
        decisions = {}

    # Повторюємо лише для тих позицій, для яких модель не повернула рішення.
    missing = [
        local_index
        for local_index in range(len(batch))
        if local_index not in decisions
    ]

    for local_index in missing:
        item = batch[local_index]
        single_batch = [item]

        try:
            raw = _call_ollama(_build_prompt(single_batch), num_ctx=2048)
            single_decisions = _parse_decisions(raw)
            if 0 in single_decisions:
                decisions[local_index] = single_decisions[0]
        except Exception:
            pass

    return decisions


def analyze_positions_batch(workbook_bytes, positions, catalog_tools=None,
                            batch_size=8):
    """
    Пакетний RAG:
    1. Python знаходить аналоги в локальному каталозі.
    2. Qwen аналізує кандидатів пакетами.
    3. Python перевіряє, що обраний SKU належить списку кандидатів.
    """

    if catalog_tools is None:
        catalog_tools = CatalogTools(workbook_bytes)

    prepared = []
    results = [None] * len(positions)

    for index, position in enumerate(positions):
        name = position["Name"] if isinstance(position, dict) else str(position)
        candidates = catalog_tools.search_catalog(name, limit=5)

        if not candidates:
            results[index] = {
                "analysis": "Схожих позицій у каталозі не знайдено.",
                "candidates": [],
                "selected": None,
                "recommendation": "manual_review"
            }
            continue

        prepared.append({
            "index": index,
            "name": name,
            "candidates": candidates
        })

    for start in range(0, len(prepared), batch_size):
        batch = prepared[start:start + batch_size]
        decision_map = _analyze_batch(batch)

        for local_index, item in enumerate(batch):
            original_index = item["index"]
            decision = decision_map.get(local_index, {})

            selected_sku = decision.get("selected_sku")
            if selected_sku is not None:
                selected_sku = str(selected_sku).strip()

            allowed = {c["SKU"] for c in item["candidates"]}
            selected = next(
                (
                    candidate for candidate in item["candidates"]
                    if candidate["SKU"] == selected_sku
                    and selected_sku in allowed
                ),
                None
            )

            recommendation = decision.get(
                "recommendation", "manual_review"
            )
            if selected is None or recommendation != "use_template":
                recommendation = "manual_review"
                selected = None

            results[original_index] = {
                "analysis": decision.get(
                    "reason",
                    "AI не повернула коректне рішення після повторного запиту."
                ),
                "candidates": item["candidates"],
                "selected": selected,
                "recommendation": recommendation
            }

    return results


def analyze_position(workbook_bytes, position_name, catalog_tools=None):
    """Сумісність зі старим викликом для аналізу однієї позиції."""
    result = analyze_positions_batch(
        workbook_bytes,
        [{"Name": position_name}],
        catalog_tools=catalog_tools,
        batch_size=1
    )[0]
    return result
