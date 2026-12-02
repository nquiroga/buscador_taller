# Changelog — Buscador Académico Avanzado (`buscador_taller`)

Este archivo registra la evolución del proyecto e identifica la **versión última / vigente** alojada en `F:\proyecto\buscador_taller_github` (rama `main` de `https://github.com/nquiroga/buscador_taller`).

---

## [v2.0] — 2026-12-02 *(Versión última / vigente)*

Revisión integral basada en el análisis de 13 meses de uso real en `openalex_logs` (706 eventos, 634 búsquedas, 72 descargas de PDF, 291 sesiones).

### Correcciones críticas (`dc6e723`)
- **Filtros que no se aplicaban en OpenAlex:** `search_type` (`title_and_abstract.search`, `title.search`, `search`) y `sort_by` (`relevance_score:desc`, `cited_by_count:desc`, `publication_year:desc`) ahora se envían y aplican realmente, con fallback limpio si OpenAlex rechaza una sintaxis compleja en filtro de campo.
- **Conteo real de abstracts:** se reemplazó `df['abstract'].notna().sum()` por `count_non_empty_abstracts(df)` tanto en la UI como en `openalex_logger.py`, corrigiendo el falso `100%` generado por strings vacíos `""`.
- **Integración con Semantic Scholar:**
  - Corrección del operador `NOT`: se extraen los términos excluidos fuera de la consulta positiva y se filtran localmente sobre título y abstract (antes `NOT` se eliminaba dejando el término como búsqueda positiva).
  - Fusión determinista OpenAlex-first (`merge_and_deduplicate_results`) con deduplicación por DOI y título+año, enriquecimiento de `oa_pdf_url`/abstract faltantes desde Semantic Scholar y respeto estricto de `max_results`.
- **Lectura de credenciales desde `st.secrets`:** `OPENALEX_MAILTO`, `OPENALEX_API_KEY` y `SEMANTIC_SCHOLAR_API_KEY` ahora se leen tanto de `st.secrets` como de variables de entorno (Polite Pool activo en Streamlit Cloud).
- **Estabilidad del ZIP y limpieza de disco:** el botón `📦 Descargar ZIP` se renderiza fuera del `if st.button(...)` para persistir en reruns, los PDFs temporales usan `tempfile.TemporaryDirectory`, `debug=False` por defecto y ya no se escriben CSVs huérfanos en el servidor.
- **Logger de Google Sheets:** conexión cacheada con `@st.cache_resource`, soporte para registrar búsquedas con `0` resultados y conservación exacta del esquema histórico de 18 columnas.

### Nuevas funciones para talleres (`dc6e723`, `bc0ecc2`)
- **Descarga de PDFs OA-first en paralelo (`download_pdfs_from_items`):** prueba primero todas las URLs OA (`best_oa_location` + `locations[]` + Semantic Scholar), luego landings OA y finalmente `doi.org`/OJS; admite obras sin DOI, corre en 4 hilos con sesiones aisladas por hilo y empaqueta `000-INDICE.md` y `000-INDICE.csv` dentro del ZIP.
- **Validador y normalizador de consultas en vivo (`query_utils.py`):** comas fuera de comillas → `OR`, normalización de `and`/`or`/`not`, separación de operadores pegados, aviso de comillas/paréntesis sin cerrar y alerta por typo `ADN`.
- **Filtros específicos para Ciencias Sociales y Humanidades:** selectores de **Idioma** y **Tipo de obra** en OpenAlex, y selector de **Fuentes a consultar** con `st.pills` (`bc0ecc2`).
- **Interfaz en 3 pestañas:** `📋 Resultados y Selección` (con `st.data_editor` y selección manual), `📊 Panorama Rápido` (gráficos por año, revistas, idioma y fuente) y `💾 Exportar y Descargar PDFs` (botones directos de Markdown para NotebookLM, CSV, BibTeX para Zotero y DOIs `.txt`).
- **Suite de tests automatizados:** `tests/test_buscador.py` con 16 tests unitarios.

---

## [v1.x] — 2025-11 a 2026-08 *(Versiones anteriores)*

- `90b2bbb` (2026-08-13): Integración inicial de Semantic Scholar junto a OpenAlex.
- `b5f283b` (2026-08): Restauración del buscador base y registro anónimo en Google Sheets (`openalex_logs`).
- `c030183` / `8527687`: Modernización de búsqueda OpenAlex, exportación de DOIs para Zotero y pipeline de scraping `doi.org`/OJS para PDFs.
