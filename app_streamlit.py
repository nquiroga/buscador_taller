"""
Buscador Académico Avanzado (OpenAlex + Semantic Scholar)
Taller NotebookLM / Humanidades Digitales
Búsquedas booleanas, filtros para Ciencias Sociales y Humanidades, panorama rápido,
exportación a NotebookLM/Zotero y descarga de PDFs OA-first en paralelo.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import io
import os
import tempfile
import zipfile

import pandas as pd
import streamlit as st

from openalex_search import OpenAlexSearcher
from query_utils import (
    analyze_and_normalize_query,
    build_zip_index_markdown,
    convert_to_bibtex,
    convert_to_markdown,
    merge_and_deduplicate_results,
)
from semantic_scholar_search import SemanticScholarSearcher

# Logging anónimo de búsquedas (opcional, no rompe si falla)
try:
    from openalex_logger import count_non_empty_abstracts, log_search_event

    LOGGING_AVAILABLE = True
except ImportError:
    LOGGING_AVAILABLE = False

    def count_non_empty_abstracts(df):
        if df is None or len(df) == 0 or "abstract" not in df.columns:
            return 0
        return int((df["abstract"].fillna("").astype(str).str.strip() != "").sum())


# =====================================================================
# Configuración de la página
# =====================================================================
st.set_page_config(
    page_title="Búsqueda Académica - OpenAlex",
    page_icon="📚",
    layout="wide",
    initial_sidebar_state="expanded",
)

LANGUAGE_OPTIONS = {
    "es": "Español (es)",
    "pt": "Portugués (pt)",
    "en": "Inglés (en)",
    "fr": "Francés (fr)",
    "it": "Italiano (it)",
    "de": "Alemán (de)",
}

WORK_TYPE_OPTIONS = {
    "article": "Artículo",
    "book": "Libro",
    "book-chapter": "Capítulo de libro",
    "dissertation": "Tesis",
    "review": "Revisión",
}


def _csv_safe_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    """Devuelve una copia limpia lista para exportar a CSV (sin columnas internas de listas)."""
    export_cols = [
        c for c in [
            "title", "author", "publication", "year", "citations",
            "language", "work_type", "open_access", "doi", "openalex_id",
            "oa_pdf_url", "oa_landing_url", "source", "abstract", "search_query",
        ]
        if c in df.columns
    ]
    return df[export_cols].copy()


# =====================================================================
# Encabezado y Sidebar
# =====================================================================
st.title("📚 Búsqueda Académica Avanzada")
st.caption("OpenAlex + Semantic Scholar · Taller NotebookLM y Humanidades Digitales")

with st.sidebar:
    st.header("📖 Guía de Uso")

    st.subheader("Operadores Booleanos")
    st.markdown("""
    - `AND` — Ambos términos deben aparecer
    - `OR` — Al menos uno debe aparecer
    - `NOT` — Excluye resultados
    - **Comillas**: `"historia argentina"` (frase exacta)
    - **Comas**: `peronismo, justicialismo` → se convierte a `OR`
    - **Paréntesis**: `(peronismo OR justicialismo) AND argentina`

    *La app normaliza operadores en minúscula y avisa si detecta errores frecuentes (comillas sin cerrar o typos como `ADN`).*
    """)

    st.subheader("Filtros Disponibles")
    st.markdown("""
    - **Tipo de búsqueda**: *Título y Abstract*, *General* o *Solo Título*
    - **Idioma y Tipo de obra**: aplicados nativamente en OpenAlex (artículos, libros, capítulos, tesis)
    - **Rango de años**: selector deslizante `1900–presente`
    - **Acceso abierto**: todos, solo acceso abierto o restringido
    - **Ordenamiento**: relevancia, más citados o más recientes
    """)

    st.subheader("Exportar a NotebookLM y Zotero")
    st.markdown("""
    - **📝 Markdown (.md)**: listo para subir como fuente a **NotebookLM**
    - **📚 BibTeX (.bib)**: importa en **Zotero** *todos* los resultados, incluso libros y revistas sin DOI
    - **🔖 DOIs (.txt)**: lista separada por comas para la *varita mágica* de Zotero
    - **📊 CSV (.csv)**: tabla completa para Excel / Google Sheets
    """)

    st.subheader("Descarga de PDFs (OA-first)")
    st.markdown("""
    1. Prueba primero las URLs abiertas de **OpenAlex** y **Semantic Scholar** (repositorios, SciELO, Redalyc, CONICET, arXiv)
    2. Si no hay enlace directo, analiza la landing OA y luego `doi.org` (meta tags, OJS `/view/` → `/download/`)
    3. Verifica firma `%PDF` y descarga en paralelo
    4. Empaqueta un **ZIP** con nombres `001-Apellido-Titulo.pdf` + `000-INDICE.md` y `000-INDICE.csv`
    """)

    st.caption(
        "ℹ️ Esta aplicación registra un **log anónimo** de estadísticas generales de búsquedas y descargas, sin datos personales."
    )


# =====================================================================
# Formulario de búsqueda
# =====================================================================
st.header("🔍 Nueva Búsqueda")

col1, col2 = st.columns([2.5, 1.2])

with col1:
    query = st.text_input(
        "Ingrese su consulta de búsqueda",
        placeholder='Ej: (peronismo OR justicialismo) AND argentina',
        help="Use operadores booleanos (AND, OR, NOT), comillas para frases exactas o comas para OR automático",
    )

with col2:
    search_type = st.selectbox(
        "Tipo de búsqueda",
        ["title_abstract", "general", "title_only"],
        format_func=lambda x: {
            "title_abstract": "Título y Abstract",
            "general": "General",
            "title_only": "Solo Título",
        }[x],
    )

# Validación y asistente de consulta en vivo
query_check = analyze_and_normalize_query(query)
if query.strip():
    for warn in query_check["warnings"]:
        st.warning(f"⚠️ {warn}")
    if query_check["changed"]:
        st.caption(f"✨ Consulta normalizada: `{query_check['normalized']}`")

col3, col4, col5 = st.columns(3)

with col3:
    max_results = st.number_input(
        "Cantidad de resultados",
        min_value=10,
        max_value=1000,
        value=100,
        step=10,
        help="Máximo total de resultados devueltos (hasta 1000)",
    )

with col4:
    sort_by = st.selectbox(
        "Ordenar por",
        ["relevance_score:desc", "cited_by_count:desc", "publication_year:desc"],
        format_func=lambda x: {
            "relevance_score:desc": "Relevancia",
            "cited_by_count:desc": "Más citados",
            "publication_year:desc": "Más recientes",
        }[x],
    )

with col5:
    open_access_filter = st.selectbox(
        "Filtro de acceso",
        ["all", "open_access_only", "closed_only"],
        format_func=lambda x: {
            "all": "Todos",
            "open_access_only": "Solo acceso abierto",
            "closed_only": "Solo restringido",
        }[x],
        help="Filtrar por disponibilidad en acceso abierto",
    )

# Segunda fila: Fuentes y filtros específicos para CSH
col6, col7, col8 = st.columns([1.5, 1, 1])

with col6:
    if hasattr(st, "pills"):
        selected_sources = st.pills(
            "Fuentes a consultar",
            options=["OpenAlex", "Semantic Scholar"],
            selection_mode="multi",
            default=["OpenAlex", "Semantic Scholar"],
            help="OpenAlex soporta sintaxis booleana completa, idioma y tipo de obra; Semantic Scholar amplía cobertura.",
        )
    else:
        selected_sources = st.multiselect(
            "Fuentes a consultar",
            options=["OpenAlex", "Semantic Scholar"],
            default=["OpenAlex", "Semantic Scholar"],
            help="OpenAlex soporta sintaxis booleana completa, idioma y tipo de obra; Semantic Scholar amplía cobertura.",
        )

with col7:
    selected_languages = st.multiselect(
        "Idioma (OpenAlex)",
        options=list(LANGUAGE_OPTIONS.keys()),
        default=[],
        format_func=lambda code: LANGUAGE_OPTIONS[code],
        placeholder="Todos los idiomas",
        help="Filtra por idioma en OpenAlex (dejar vacío para incluir todos)",
    )

with col8:
    selected_work_types = st.multiselect(
        "Tipo de obra (OpenAlex)",
        options=list(WORK_TYPE_OPTIONS.keys()),
        default=[],
        format_func=lambda code: WORK_TYPE_OPTIONS[code],
        placeholder="Todos los tipos",
        help="Filtra artículos, libros, capítulos o tesis en OpenAlex",
    )

current_year = datetime.now().year
st.subheader("📅 Filtro por Año de Publicación")
year_range = st.slider(
    "Seleccione el rango de años",
    min_value=1900,
    max_value=current_year,
    value=(2000, current_year),
    step=1,
    help="Arrastra los extremos para filtrar por año de publicación",
)
year_from, year_to = year_range

search_button = st.button("🔍 Buscar", type="primary", width="stretch")


# =====================================================================
# Ejecución de la búsqueda
# =====================================================================
if search_button:
    if not query.strip():
        st.error("⚠️ Por favor ingrese una consulta de búsqueda")
    elif not selected_sources:
        st.error("⚠️ Seleccione al menos una fuente académica (OpenAlex o Semantic Scholar)")
    else:
        effective_query = query_check["normalized"] or query.strip()

        # Limpiar cualquier ZIP de una búsqueda anterior
        for stale_key in ("pdf_zip", "pdf_zip_name", "pdf_stats", "selected_mask"):
            st.session_state.pop(stale_key, None)

        spinner_sources = " y ".join(selected_sources)
        with st.spinner(f"🔄 Buscando en {spinner_sources}..."):
            try:
                oa_results = []
                s2_results = []
                source_errors = []
                oa_total_available = None
                s2_total_available = None

                oa_searcher = OpenAlexSearcher()
                s2_searcher = SemanticScholarSearcher()

                # Si se filtró idioma o tipo de obra, avisamos si Semantic Scholar también está activo
                with ThreadPoolExecutor(max_workers=len(selected_sources)) as executor:
                    futures = {}
                    if "OpenAlex" in selected_sources:
                        futures[
                            executor.submit(
                                oa_searcher.get_all_results,
                                query=effective_query,
                                max_results=int(max_results),
                                search_type=search_type,
                                open_access_filter=open_access_filter,
                                year_from=year_from,
                                year_to=year_to,
                                sort_by=sort_by,
                                languages=selected_languages or None,
                                work_types=selected_work_types or None,
                            )
                        ] = "OpenAlex"

                    if "Semantic Scholar" in selected_sources:
                        futures[
                            executor.submit(
                                s2_searcher.get_all_results,
                                query=effective_query,
                                max_results=int(max_results),
                                open_access_filter=open_access_filter,
                                year_from=year_from,
                                year_to=year_to,
                                search_type=search_type,
                            )
                        ] = "Semantic Scholar"

                    for future in as_completed(futures):
                        source = futures[future]
                        try:
                            res = future.result()
                            if source == "OpenAlex":
                                oa_results = res
                                oa_total_available = oa_searcher.last_total_count
                            else:
                                s2_results = res
                                s2_total_available = s2_searcher.last_total_count
                        except Exception as error:
                            source_errors.append(f"{source}: {error}")

                merged_results = merge_and_deduplicate_results(
                    openalex_results=oa_results,
                    s2_results=s2_results,
                    sort_by=sort_by,
                    max_results=int(max_results),
                )

                df = pd.DataFrame(merged_results) if merged_results else pd.DataFrame()

                # Logging anónimo (incluye también búsquedas con 0 resultados para detectar fricciones)
                if LOGGING_AVAILABLE:
                    try:
                        log_search_event(
                            query=effective_query,
                            search_params={
                                "search_type": search_type,
                                "max_results": int(max_results),
                                "open_access_filter": open_access_filter,
                                "year_from": year_from,
                                "year_to": year_to,
                                "sort_by": sort_by,
                            },
                            results_df=df,
                        )
                    except Exception:
                        pass

                if df.empty:
                    st.session_state["results"] = None
                    st.warning("No se encontraron resultados con los criterios ingresados.")
                else:
                    st.session_state["results"] = df
                    st.session_state["query"] = effective_query
                    st.session_state["oa_total_available"] = oa_total_available
                    st.session_state["s2_total_available"] = s2_total_available
                    st.session_state["selected_mask"] = [True] * len(df)
                    st.session_state["search_meta"] = {
                        "sources": list(selected_sources),
                        "languages": list(selected_languages),
                        "work_types": list(selected_work_types),
                        "source_errors": source_errors,
                    }

                if source_errors and not df.empty:
                    st.warning("Una fuente no respondió; se muestran los resultados de la fuente disponible.")
                    with st.expander("Detalle técnico de la fuente que falló"):
                        for err_txt in source_errors:
                            st.text(err_txt)

            except Exception as e:
                st.error(f"❌ Error durante la búsqueda: {str(e)}")


# =====================================================================
# Visualización de resultados
# =====================================================================
if st.session_state.get("results") is not None and len(st.session_state["results"]) > 0:
    df = st.session_state["results"]
    active_query = st.session_state.get("query", "")
    oa_total_available = st.session_state.get("oa_total_available")
    search_meta = st.session_state.get("search_meta") or {}

    st.divider()
    st.header("📊 Resultados")

    # Banner de contexto
    if oa_total_available is not None and oa_total_available > 0:
        st.success(
            f"✅ Se recuperaron **{len(df)}** resultados únicos "
            f"(OpenAlex reporta **{oa_total_available:,}** obras totales para esta consulta)."
            .replace(",", ".")
        )
    else:
        st.success(f"✅ Se recuperaron **{len(df)}** resultados únicos.")

    if (search_meta.get("languages") or search_meta.get("work_types")) and "Semantic Scholar" in search_meta.get("sources", []):
        st.caption(
            "ℹ️ Los filtros de **idioma** y **tipo de obra** se aplican en OpenAlex; Semantic Scholar no expone esos filtros nativamente."
        )

    # KPIs reales
    n_total = len(df)
    n_abstract = count_non_empty_abstracts(df)
    n_oa = int(df["open_access"].fillna(False).astype(bool).sum()) if "open_access" in df.columns else 0
    n_direct_pdf = (
        int((df["oa_pdf_url"].fillna("").astype(str).str.strip() != "").sum())
        if "oa_pdf_url" in df.columns
        else 0
    )
    cit_series = df["citations"].fillna(0).astype(float) if "citations" in df.columns else pd.Series([0.0])
    avg_cit = cit_series.mean()
    med_cit = cit_series.median()

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Total recuperados", n_total)
    m2.metric("Con abstract (real)", f"{n_abstract} ({n_abstract / n_total * 100:.0f}%)")
    m3.metric("Acceso abierto", f"{n_oa} ({n_oa / n_total * 100:.0f}%)")
    m4.metric("Con PDF OA directo", f"{n_direct_pdf} ({n_direct_pdf / n_total * 100:.0f}%)")
    m5.metric("Citas (med. / prom.)", f"{med_cit:.0f} / {avg_cit:.1f}")

    tab_results, tab_overview, tab_export = st.tabs([
        "📋 Resultados y Selección",
        "📊 Panorama Rápido",
        "💾 Exportar y Descargar PDFs",
    ])

    # -----------------------------------------------------------------
    # TAB 1: Resultados y Selección
    # -----------------------------------------------------------------
    with tab_results:
        # Asegurar máscara de selección sincronizada con el largo del DataFrame
        if "selected_mask" not in st.session_state or len(st.session_state["selected_mask"]) != n_total:
            st.session_state["selected_mask"] = [True] * n_total

        b_all, b_pdf, b_none, b_info = st.columns([1.2, 1.5, 1.2, 2.5])
        if b_all.button("☑️ Seleccionar todos", width="stretch"):
            st.session_state["selected_mask"] = [True] * n_total
        if b_pdf.button("⚡ Solo con PDF OA directo", width="stretch"):
            st.session_state["selected_mask"] = [
                bool(str(v or "").strip()) for v in df["oa_pdf_url"].tolist()
            ]
        if b_none.button("☐ Limpiar selección", width="stretch"):
            st.session_state["selected_mask"] = [False] * n_total

        editor_df = pd.DataFrame({
            "Seleccionar": st.session_state["selected_mask"],
            "Título": df["title"].fillna("(sin título)").astype(str),
            "Autores": df["author"].fillna("").astype(str),
            "Publicación": df["publication"].fillna("").astype(str),
            "Año": df["year"].fillna("").astype(str),
            "Citas": df["citations"].fillna(0).astype(int),
            "Idioma": df["language"].fillna("").astype(str) if "language" in df.columns else "",
            "Tipo": df["work_type"].fillna("").astype(str) if "work_type" in df.columns else "",
            "OA": df["open_access"].fillna(False).map({True: "✅", False: "❌"}),
            "PDF directo": df["oa_pdf_url"].fillna("").astype(str).apply(lambda u: "📄" if u.strip() else "—"),
            "Fuente": df["source"].fillna("OpenAlex").astype(str) if "source" in df.columns else "OpenAlex",
        })

        edited_df = st.data_editor(
            editor_df,
            width="stretch",
            height=420,
            hide_index=False,
            disabled=[c for c in editor_df.columns if c != "Seleccionar"],
            column_config={
                "Seleccionar": st.column_config.CheckboxColumn("Sel.", help="Incluir en exportaciones y descarga de PDFs"),
                "Título": st.column_config.TextColumn("Título", width="large"),
                "Citas": st.column_config.NumberColumn("Citas", format="%d"),
            },
            key="results_selector_editor",
        )
        selected_mask = edited_df["Seleccionar"].tolist()
        st.session_state["selected_mask"] = selected_mask
        n_selected = sum(1 for flag in selected_mask if flag)
        b_info.caption(f"Seleccionados para exportar/descargar: **{n_selected}** de **{n_total}** artículos.")

        # Detalle individual
        st.subheader("🔍 Ver Detalle Individual")
        titles_clean = (
            df["title"]
            .apply(lambda v: v[0] if isinstance(v, list) and v else v)
            .fillna("(sin título)")
            .astype(str)
            .str.strip()
            .replace("", "(sin título)")
            .tolist()
        )
        selected_index = st.selectbox(
            "Seleccione un resultado para ver el detalle completo",
            options=range(n_total),
            format_func=lambda i: f"{i + 1}. {titles_clean[i][:90]}{'…' if len(titles_clean[i]) > 90 else ''}",
        )

        if selected_index is not None:
            row = df.iloc[selected_index]
            with st.expander("📄 Detalle Completo", expanded=True):
                st.markdown(f"### {titles_clean[selected_index]}")
                st.markdown(f"**Autores:** {row.get('author') or 'N/A'}")
                st.markdown(f"**Publicación:** {row.get('publication') or 'N/A'}")
                st.markdown(
                    f"**Año:** {row.get('year') or 'N/A'} · "
                    f"**Citaciones:** {row.get('citations', 0)} · "
                    f"**Idioma:** {row.get('language') or 'N/D'} · "
                    f"**Tipo:** {row.get('work_type') or 'N/D'} · "
                    f"**Fuente:** {row.get('source') or 'OpenAlex'}"
                )
                doi_val = str(row.get("doi") or "").strip()
                if doi_val:
                    doi_url = doi_val if doi_val.startswith("http") else f"https://doi.org/{doi_val}"
                    st.markdown(f"**DOI:** [{doi_val}]({doi_url})")
                else:
                    st.markdown("**DOI:** N/A")

                oa_id = str(row.get("openalex_id") or "").strip()
                if oa_id.startswith("http"):
                    st.markdown(f"**OpenAlex ID:** [{oa_id}]({oa_id})")
                elif oa_id:
                    st.markdown(f"**ID de fuente:** `{oa_id}`")

                pdf_direct = str(row.get("oa_pdf_url") or "").strip()
                if pdf_direct:
                    st.markdown(f"**PDF Acceso Abierto directo:** [Abrir PDF]({pdf_direct})")

                st.markdown(f"**Acceso Abierto:** {'Sí' if row.get('open_access') else 'No'}")
                st.markdown("#### Abstract")
                abs_text = str(row.get("abstract") or "").strip()
                st.write(abs_text if abs_text else "No disponible")

    # -----------------------------------------------------------------
    # TAB 2: Panorama Rápido (Bibliometría de taller)
    # -----------------------------------------------------------------
    with tab_overview:
        st.caption("Resumen visual del lote recuperado para evaluar el recorte antes de exportar o bajar PDFs.")

        p1, p2 = st.columns(2)

        with p1:
            st.subheader("📅 Publicaciones por año")
            years_num = pd.to_numeric(df["year"], errors="coerce").dropna().astype(int)
            if len(years_num) > 0:
                yr_counts = years_num.value_counts().sort_index()
                st.bar_chart(yr_counts, width="stretch")
            else:
                st.info("Sin datos de año disponibles.")

        with p2:
            st.subheader("📰 Top 10 revistas / publicaciones")
            pubs = df["publication"].fillna("").astype(str).str.strip()
            pubs = pubs[pubs != ""]
            if len(pubs) > 0:
                top_pubs = pubs.value_counts().head(10).rename_axis("Publicación").reset_index(name="Artículos")
                st.dataframe(top_pubs, width="stretch", hide_index=True)
            else:
                st.info("Sin nombres de publicación disponibles.")

        p3, p4 = st.columns(2)

        with p3:
            st.subheader("🌐 Distribución por idioma")
            if "language" in df.columns:
                langs = df["language"].fillna("").astype(str).str.strip().replace("", "N/D")
                st.bar_chart(langs.value_counts().head(8), width="stretch")
            else:
                st.info("Sin datos de idioma.")

        with p4:
            st.subheader("🔎 Cobertura por fuente")
            if "source" in df.columns:
                src_counts = df["source"].fillna("OpenAlex").value_counts()
                st.bar_chart(src_counts, width="stretch")

    # -----------------------------------------------------------------
    # TAB 3: Exportar (NotebookLM, Zotero, CSV y PDFs)
    # -----------------------------------------------------------------
    with tab_export:
        selected_mask = st.session_state.get("selected_mask") or [True] * n_total
        df_selected = df.iloc[[i for i, keep in enumerate(selected_mask) if keep]].copy()

        if len(df_selected) == 0:
            st.warning("⚠️ No hay artículos seleccionados. Marca al menos uno en la pestaña **Resultados y Selección**.")
        else:
            scope_label = (
                f"todos los {len(df_selected)} resultados"
                if len(df_selected) == n_total
                else f"{len(df_selected)} resultados seleccionados (de {n_total})"
            )
            st.info(f"🎯 Las exportaciones y descargas de abajo se aplicarán a **{scope_label}**.")

            ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")

            st.subheader("📦 Exportar metadatos y textos")
            e1, e2, e3, e4 = st.columns(4)

            with e1:
                md_data = convert_to_markdown(df_selected, query_label=active_query)
                st.download_button(
                    label="📝 Markdown (NotebookLM)",
                    data=md_data.encode("utf-8"),
                    file_name=f"notebooklm_{ts_tag}.md",
                    mime="text/markdown",
                    help="Archivo Markdown estructurado con metadatos y abstracts listo para NotebookLM",
                    width="stretch",
                )

            with e2:
                csv_data = _csv_safe_dataframe(df_selected).to_csv(index=False).encode("utf-8-sig")
                st.download_button(
                    label="📊 Tabla completa (.csv)",
                    data=csv_data,
                    file_name=f"resultados_{ts_tag}.csv",
                    mime="text/csv",
                    help="CSV compatible con Excel y Google Sheets",
                    width="stretch",
                )

            with e3:
                bib_data = convert_to_bibtex(df_selected).encode("utf-8")
                st.download_button(
                    label="📚 BibTeX (Zotero completo)",
                    data=bib_data,
                    file_name=f"referencias_{ts_tag}.bib",
                    mime="application/x-bibtex",
                    help="Importa TODOS los artículos en Zotero (Archivo → Importar), incluidos los que no tienen DOI",
                    width="stretch",
                )

            with e4:
                valid_dois = (
                    df_selected["doi"]
                    .fillna("")
                    .astype(str)
                    .str.strip()
                )
                valid_dois = [d for d in valid_dois.unique().tolist() if d]
                if valid_dois:
                    st.download_button(
                        label=f"🔖 DOIs Zotero ({len(valid_dois)})",
                        data=",".join(valid_dois),
                        file_name=f"dois_zotero_{ts_tag}.txt",
                        mime="text/plain",
                        help="DOIs separados por comas para pegar en la 'varita mágica' de Zotero",
                        width="stretch",
                    )
                else:
                    st.button(
                        "🔖 DOIs Zotero (0)",
                        disabled=True,
                        help="No hay DOIs disponibles en la selección actual",
                        width="stretch",
                    )

            st.divider()
            st.subheader("📄 Descarga masiva de PDFs (OA-first en paralelo)")

            # Preparar ítems descargables: cualquier artículo con DOI O con URL OA directa/landing
            downloadable_items = []
            for orig_idx, row in df_selected.iterrows():
                doi_val = str(row.get("doi") or "").strip()
                oa_pdf = str(row.get("oa_pdf_url") or "").strip()
                oa_pdfs = row.get("oa_pdf_urls") if isinstance(row.get("oa_pdf_urls"), list) else ([oa_pdf] if oa_pdf else [])
                oa_landing = str(row.get("oa_landing_url") or "").strip()
                oa_landings = row.get("oa_landing_urls") if isinstance(row.get("oa_landing_urls"), list) else ([oa_landing] if oa_landing else [])

                if doi_val or oa_pdfs or oa_landings:
                    downloadable_items.append({
                        "index": int(orig_idx) + 1,
                        "doi": doi_val,
                        "title": str(row.get("title") or ""),
                        "author": str(row.get("author") or ""),
                        "year": str(row.get("year") or ""),
                        "oa_pdf_url": oa_pdf,
                        "oa_pdf_urls": oa_pdfs,
                        "oa_landing_url": oa_landing,
                        "oa_landing_urls": oa_landings,
                    })

            st.caption(
                f"Artículos candidatos con enlace OA o DOI en tu selección: **{len(downloadable_items)}** "
                f"(el ZIP incluirá `000-INDICE.md` y `000-INDICE.csv`)."
            )

            if st.button(
                f"📄 Descargar PDFs ({len(downloadable_items)} artículos)",
                type="primary",
                disabled=len(downloadable_items) == 0,
                width="stretch",
                help="Intenta primero las URLs de acceso abierto de OpenAlex/Semantic Scholar y luego doi.org/OJS",
            ):
                progress_bar = st.progress(0.0)
                status_text = st.empty()

                def update_progress(current, total, downloaded):
                    progress_bar.progress(current / max(total, 1))
                    status_text.text(f"Procesando {current}/{total} | PDFs descargados: {downloaded}")

                with st.spinner("🔄 Resolviendo y descargando PDFs en paralelo..."):
                    with tempfile.TemporaryDirectory(prefix="openalex_pdfs_") as tmp_pdf_dir:
                        searcher = OpenAlexSearcher()
                        stats = searcher.download_pdfs_from_items(
                            downloadable_items,
                            output_dir=tmp_pdf_dir,
                            progress_callback=update_progress,
                            debug=False,
                            max_workers=4,
                        )

                        progress_bar.empty()
                        status_text.empty()

                        if stats["downloaded"] > 0:
                            zip_buffer = io.BytesIO()
                            with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
                                # Agregar índice Markdown y CSV dentro del ZIP
                                idx_md = build_zip_index_markdown(stats["log"], query_label=active_query)
                                zf.writestr("000-INDICE.md", idx_md.encode("utf-8"))
                                idx_csv = _csv_safe_dataframe(df_selected).to_csv(index=False).encode("utf-8-sig")
                                zf.writestr("000-INDICE.csv", idx_csv)

                                for pdf_file in sorted(os.listdir(tmp_pdf_dir)):
                                    if pdf_file.lower().endswith(".pdf"):
                                        zf.write(os.path.join(tmp_pdf_dir, pdf_file), pdf_file)

                            zip_buffer.seek(0)
                            st.session_state["pdf_zip"] = zip_buffer.getvalue()
                            st.session_state["pdf_zip_name"] = f"pdfs_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
                            st.session_state["pdf_stats"] = stats
                        else:
                            st.session_state.pop("pdf_zip", None)
                            st.session_state["pdf_stats"] = stats

                        # Logging de descarga de PDFs
                        if LOGGING_AVAILABLE:
                            try:
                                log_search_event(
                                    query=active_query or "N/A",
                                    search_params={
                                        "search_type": "pdf_download",
                                        "max_results": len(downloadable_items),
                                        "open_access_filter": "N/A",
                                        "year_from": "",
                                        "year_to": "",
                                        "sort_by": "N/A",
                                    },
                                    results_df=df_selected,
                                    pdf_stats=stats,
                                )
                            except Exception:
                                pass

            # Renderizado PERSISTENTE del resultado de descarga (fuera del `if st.button` para no perderse en reruns)
            if "pdf_stats" in st.session_state:
                stats = st.session_state["pdf_stats"]
                if stats.get("downloaded", 0) > 0:
                    st.success("✅ Descarga completada")
                else:
                    st.warning("⚠️ No se pudo descargar ningún PDF abierto de los artículos seleccionados.")

                c_a, c_b, c_c = st.columns(3)
                c_a.metric("✅ PDFs descargados", stats.get("downloaded", 0))
                c_b.metric("❌ Sin PDF disponible", stats.get("no_pdf", 0))
                c_c.metric("⚠️ Errores", stats.get("failed", 0))

                if stats.get("methods"):
                    methods_str = " · ".join(f"`{k}`: {v}" for k, v in sorted(stats["methods"].items(), key=lambda x: -x[1]))
                    st.caption(f"Origen de los PDFs obtenidos: {methods_str}")

                if "pdf_zip" in st.session_state:
                    st.download_button(
                        label=f"📦 Descargar ZIP ({stats.get('downloaded', 0)} PDFs + Índice)",
                        data=st.session_state["pdf_zip"],
                        file_name=st.session_state["pdf_zip_name"],
                        mime="application/zip",
                        width="stretch",
                    )
                    st.info("💡 **Tip:** Descomprime el ZIP y sube los PDFs junto con `000-INDICE.md` a NotebookLM.")

                if stats.get("errors"):
                    with st.expander(f"⚠️ Ver detalles de errores ({len(stats['errors'])} total)"):
                        for error in stats["errors"][:20]:
                            st.text(error)


# =====================================================================
# Footer
# =====================================================================
st.divider()
st.caption("Taller NotebookLM · Datos de OpenAlex API y Semantic Scholar API")
