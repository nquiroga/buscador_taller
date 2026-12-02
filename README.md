# 📚 Buscador Académico Avanzado (OpenAlex + Semantic Scholar)

> **Versión última / vigente:** `v2.0` (diciembre 2026 · rama `main`)  
> **App en producción:** https://buscador-openalex.streamlit.app/  
> **Repositorio GitHub:** https://github.com/nquiroga/buscador_taller  
> **Copia local canónica:** `F:\proyecto\buscador_taller_github` (rama `main`)

Aplicación web desarrollada en **Streamlit** para talleres de investigación, Humanidades Digitales y flujos con **NotebookLM** y **Zotero**. Combina búsquedas en **OpenAlex** y **Semantic Scholar**, aplica filtros específicos para Ciencias Sociales y Humanidades, ofrece un panorama bibliométrico rápido del lote recuperado y descarga PDFs abiertos en paralelo con índice automático.

---

## ✨ Novedades principales de la versión `v2.0` (última)

- **Búsqueda multi-fuente determinista (OpenAlex + Semantic Scholar):** selector en interfaz (`st.pills`), deduplicación por DOI y título+año priorizando metadatos de OpenAlex, enriquecimiento de abstracts/PDFs OA faltantes desde Semantic Scholar y cumplimiento estricto de `max_results`.
- **Filtros reales y completos:** `Tipo de búsqueda` (`Título y Abstract`, `General`, `Solo Título`), `Ordenar por` (`Relevancia`, `Más citados`, `Más recientes`), `Acceso abierto`, rango de años (`1900–presente`), y nuevos filtros nativos de OpenAlex por **Idioma** (`es`, `pt`, `en`, `fr`, `it`, `de`) y **Tipo de obra** (`Artículo`, `Libro`, `Capítulo de libro`, `Tesis`, `Revisión`).
- **Asistente de consultas booleanas en vivo:** convierte comas fuera de comillas en `OR`, normaliza `and`/`or`/`not` a mayúsculas, separa operadores pegados (`antiperonismoANDactivismo`), avisa por comillas/paréntesis sin cerrar y advierte typos frecuentes de taller (como `ADN`), además de filtrar correctamente los términos excluidos con `NOT` en Semantic Scholar.
- **Tres pestañas de trabajo sobre resultados:**
  1. **📋 Resultados y Selección:** tabla interactiva (`st.data_editor`) con checkboxes para elegir exactamente qué obras exportar o bajar, botones rápidos (*Seleccionar todos*, *Solo con PDF OA directo*, *Limpiar*) y vista de detalle con enlaces clicables.
  2. **📊 Panorama Rápido:** gráficos por año de publicación, top 10 revistas/publicaciones, idioma y cobertura por fuente.
  3. **💾 Exportar y Descargar PDFs:** descarga directa al navegador en **Markdown para NotebookLM (`.md`)**, **CSV (`.csv`)**, **BibTeX para Zotero (`.bib`, incluye obras sin DOI)** y **DOIs para la varita mágica de Zotero (`.txt`)**.
- **Descarga de PDFs OA-first en paralelo:** intenta primero todas las URLs abiertas reportadas por OpenAlex (`best_oa_location` + `locations[]`) y Semantic Scholar antes de raspar `doi.org`/OJS; funciona incluso en obras **sin DOI**, corre en 4 hilos y empaqueta un `.zip` con `001-Apellido-Titulo.pdf` + `000-INDICE.md` y `000-INDICE.csv`.
- **Resiliencia en talleres y telemetría limpia:** lectura de `OPENALEX_MAILTO`, `OPENALEX_API_KEY` y `SEMANTIC_SCHOLAR_API_KEY` desde `st.secrets` (Polite Pool), conteo real de abstracts (descartando cadenas vacías), cliente de Google Sheets cacheado con `@st.cache_resource` y registro también de búsquedas sin resultados.

Para el historial detallado de cambios y correcciones, ver [CHANGELOG.md](CHANGELOG.md).

---

## 🛠️ Estructura del proyecto

```text
F:\proyecto\buscador_taller_github\
├── app_streamlit.py              # Aplicación principal Streamlit (UI, pestañas y exportaciones)
├── openalex_search.py            # Cliente OpenAlex (filtros nativos + descargador PDF OA-first paralelo)
├── semantic_scholar_search.py    # Cliente Semantic Scholar (soporte NOT + secrets)
├── query_utils.py                # Validador/normalizador booleano, fusión determinista y exportadores
├── openalex_logger.py            # Logging anónimo en Google Sheets (esquema de 18 columnas)
├── secrets_loader.py             # Carga segura de secretos desde st.secrets o variables de entorno
├── tests/
│   └── test_buscador.py          # Suite de 16 tests unitarios (sin red)
├── .streamlit/
│   └── secrets.toml.example      # Plantilla de configuración de credenciales (no subir secrets.toml)
├── requirements.txt              # Dependencias Python
├── README.md                     # Documentación principal (este archivo)
├── CHANGELOG.md                  # Historial de versiones y mejoras
├── COMO_USAR_DOIS_EN_ZOTERO.md   # Guía rápida de importación de DOIs en Zotero
├── CONFIGURACION_LOGGING.md      # Configuración del registro anónimo en Google Sheets
├── DESPLIEGUE_STREAMLIT_CLOUD.md # Guía de despliegue en Streamlit Community Cloud
└── REACTIVAR_GOOGLE_SHEETS.md    # Notas para reactivar/rotar credenciales de Sheets
```

---

## 💻 Instalación y ejecución local

### 1. Requisitos
- Python 3.10 o superior
- Dependencias de `requirements.txt`:

```powershell
cd "F:\proyecto\buscador_taller_github"
pip install -r requirements.txt
```

### 2. Ejecutar la aplicación

```powershell
cd "F:\proyecto\buscador_taller_github"
streamlit run app_streamlit.py
```

Si el puerto `8501` ya está ocupado por otra aplicación local, indícale otro puerto:

```powershell
streamlit run app_streamlit.py --server.port 8505
```

### 3. Credenciales opcionales (`.streamlit/secrets.toml`)

La aplicación funciona sin secretos en local (en ese caso muestra `Logger deshabilitado` en consola y tus pruebas locales no escriben en la hoja de producción `openalex_logs`).

Si quieres habilitar Polite Pool de OpenAlex, API key de Semantic Scholar o logging a Google Sheets en local, copia `.streamlit/secrets.toml.example` como `.streamlit/secrets.toml` y completa los valores:

```toml
OPENALEX_MAILTO = "tu-email@ejemplo.com"
OPENALEX_API_KEY = ""
SEMANTIC_SCHOLAR_API_KEY = ""
google_sheets_name = "openalex_logs"
google_sheets_key = ""
```

> ⚠️ Nunca subas `.streamlit/secrets.toml` a GitHub (ya está protegido en `.gitignore`). En producción, estos mismos valores se cargan en **Streamlit Cloud → Settings → Secrets**.

---

## 🧪 Tests y verificación

Ejecutar la suite de tests unitarios (sin llamadas externas):

```powershell
cd "F:\proyecto\buscador_taller_github"
python -m unittest tests/test_buscador.py -v
```

---

## 📖 Guía rápida de búsqueda y exportación

### Sintaxis de consultas
- **AND / OR / NOT:** `peronismo AND argentina`, `peronismo NOT militar`, `(peronismo OR justicialismo) AND argentina`
- **Frases exactas:** `"historia digital"`
- **Comas como OR automático:** `peronismo, justicialismo` → `peronismo OR justicialismo`

### Flujo recomendado para talleres
1. **Buscar y revisar el recorte:** ajustar idioma/tipo/años y revisar la pestaña **📊 Panorama Rápido**.
2. **Seleccionar obras relevantes:** filtrar o marcar en **📋 Resultados y Selección** (por ejemplo, con *⚡ Solo con PDF OA directo*).
3. **Exportar según destino:**
   - **NotebookLM:** descargar **📝 Markdown (.md)** y/o el **ZIP de PDFs** (que incluye `000-INDICE.md` y `000-INDICE.csv`).
   - **Zotero:** importar **📚 BibTeX (.bib)** (trae *todas* las obras, tengan o no DOI) o pegar **🔖 DOIs (.txt)** en la *varita mágica*.
   - **Excel / R / Python:** descargar **📊 Tabla completa (.csv)**.

---

## ☁️ Despliegue en Streamlit Cloud

El despliegue en [buscador-openalex.streamlit.app](https://buscador-openalex.streamlit.app/) sigue automáticamente la rama `main` de `https://github.com/nquiroga/buscador_taller` (archivo principal: `app_streamlit.py`).

Para publicar cambios desde este directorio canónico:

```powershell
cd "F:\proyecto\buscador_taller_github"
git status
git push origin main --tags
```
