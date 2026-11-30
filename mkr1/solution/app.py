
import requests
import streamlit as st
import pandas as pd
from io import BytesIO
from excel_processor import process_nomenclature
from ai_assistant import analyze_position

st.set_page_config(
    page_title="Prodboard AI Assistant",
    page_icon="🪑",
    layout="wide"
)

st.title("🪑 Prodboard AI Assistant")
st.caption("Інтелектуальна система управління виробничою номенклатурою")

st.divider()

# 1. Завантаження файлів
st.subheader("📂 Завантаження Excel-файлів")

col1, col2 = st.columns(2)

with col1:
    main_file = st.file_uploader(
        "Основний файл Prodboard",
        type=["xlsx", "xls"],
        key="main"
    )

    delete_file = st.file_uploader(
        "Файл із позиціями на видалення",
        type=["xlsx", "xls"],
        key="delete"
    )

with col2:
    add_file = st.file_uploader(
        "Файл із новими позиціями",
        type=["xlsx", "xls"],
        key="add"
    )

st.divider()

# 2. Інформація про завантажені файли
st.subheader("📊 Інформація про файли")

files = {
    "Основний файл": main_file,
    "Файл на видалення": delete_file,
    "Файл на додавання": add_file
}

for name, file in files.items():
    if file:
        st.success(f"✅ {name}: {file.name}")
    else:
        st.info(f"Очікується завантаження: {name}")

st.divider()

# 3. Перегляд основної номенклатури
if main_file:
    st.subheader("🔍 Перегляд основної номенклатури")

    try:
        excel = pd.ExcelFile(BytesIO(main_file.getvalue()))

        st.write("Знайдені аркуші:")
        st.write(", ".join(excel.sheet_names))

        selected_sheet = st.selectbox(
            "Оберіть аркуш для перегляду",
            excel.sheet_names
        )

        df = pd.read_excel(
            BytesIO(main_file.getvalue()),
            sheet_name=selected_sheet
        )

        col1, col2 = st.columns(2)

        col1.metric("Кількість рядків", len(df))
        col2.metric("Кількість колонок", len(df.columns))

        st.dataframe(
            df.head(10),
            use_container_width=True
        )

    except Exception as e:
        st.error(f"Помилка читання Excel: {e}")

st.divider()

# 4. Спільна обробка номенклатури
st.subheader("⚙️ Обробка номенклатури")

st.write(
    "Програма послідовно видаляє непотрібні позиції "
    "та додає нові до основного файлу Prodboard."
)

col1, col2 = st.columns(2)

with col1:
    st.info("🗑️ Видалення позицій за кодами РО")

with col2:
    st.info("➕ Додавання нових позицій із Excel")

if main_file and (delete_file or add_file):

    if st.button(
        "🚀 Обробити номенклатуру",
        type="primary",
        use_container_width=True
    ):

        try:
            with st.spinner("Обробляємо номенклатуру..."):

                result, reports = process_nomenclature(
                    main_file.getvalue(),
                    delete_file.getvalue() if delete_file else None,
                    add_file.getvalue() if add_file else None
                )

            st.session_state["final_result"] = result
            st.session_state["final_reports"] = reports

            st.success("Номенклатуру успішно оброблено!")

        except Exception as e:
            st.error(f"Помилка обробки: {e}")

elif not main_file:
    st.warning("Спочатку завантаж основний файл Prodboard.")

else:
    st.info(
        "Завантаж файл із позиціями на видалення "
        "або файл із новими позиціями."
    )

# 5. Загальний звіт
if "final_reports" in st.session_state:

    reports = st.session_state["final_reports"]

    st.divider()
    st.subheader("📊 Загальний звіт обробки")

    # Звіт про видалення
    if "Видалення" in reports:

        st.markdown("#### 🗑️ Видалення позицій")

        report = reports["Видалення"]

        col1, col2, col3 = st.columns(3)

        col1.metric(
            "Видалено рядків",
            report["Видалено рядків"]
        )

        col2.metric(
            "Знайдено кодів",
            report["Знайдено кодів"]
        )

        col3.metric(
            "Не знайдено кодів",
            report["Не знайдено кодів"]
        )

        if report["Видалені позиції"]:
            st.write("Видалені позиції:")

            st.dataframe(
                pd.DataFrame(report["Видалені позиції"]),
                use_container_width=True
            )

        if report["Не знайдені коди"]:
            st.warning(
                "Не знайдені коди: "
                + ", ".join(report["Не знайдені коди"])
            )

    # Звіт про додавання
    if "Додавання" in reports:

        st.markdown("#### ➕ Додавання позицій")

        report = reports["Додавання"]

        col1, col2 = st.columns(2)

        col1.metric(
            "Додано позицій",
            report["Додано"]
        )

        col2.metric(
            "Пропущено позицій",
            report["Пропущено"]
        )

        if report["Додані позиції"]:
            st.write("Додані позиції:")

            st.dataframe(
                pd.DataFrame(report["Додані позиції"]),
                use_container_width=True
            )

        if report["Пропущені позиції"]:
            st.write("Пропущені позиції:")

            st.dataframe(
                pd.DataFrame(report["Пропущені позиції"]),
                use_container_width=True
            )

    st.divider()

    # Завантаження результату
    st.subheader("📥 Результат")

    st.download_button(
        label="Завантажити оновлений Excel",
        data=st.session_state["final_result"],
        file_name="Prodboard_updated.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        use_container_width=True
    )

st.divider()

# 6. AI-модуль

st.subheader("🤖 AI-асистент")

st.write(
    "AI-аналіз допомагає знаходити схожі позиції "
    "у виробничій номенклатурі Prodboard."
)

position_name = st.text_input(
    "Введіть найменування позиції для аналізу",
    placeholder="Наприклад: Ніжний короб 50-100х780 Gola Білий"
)

if st.button("🔍 Проаналізувати позицію", type="primary"):

    if not main_file:
        st.warning("Спочатку завантажте основний файл Prodboard.")

    elif not position_name.strip():
        st.warning("Введіть найменування позиції.")

    else:
        try:
            with st.spinner(
                "AI аналізує номенклатуру. Це може зайняти деякий час..."
            ):

                ai_result = analyze_position(
                    main_file.getvalue(),
                    position_name
                )

            st.success("AI-аналіз завершено!")

            st.markdown("### 🧠 Висновок AI")

            st.write(ai_result["analysis"])

            st.markdown("### 🔎 Знайдені схожі позиції")

            if ai_result["candidates"]:

                st.dataframe(
                    pd.DataFrame(ai_result["candidates"]),
                    use_container_width=True
                )

            else:
                st.info("Схожих позицій у каталозі не знайдено.")

        except requests.exceptions.ConnectionError:
            st.error(
                "Не вдалося підключитися до Ollama. "
                "Перевірте, чи запущений Ollama."
            )

        except Exception as e:
            st.error(f"Помилка AI-аналізу: {e}")

st.caption(
    "Локальна AI-модель: Qwen3 1.7B | Ollama"
)

