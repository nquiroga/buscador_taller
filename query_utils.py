"""Utilidades de normalización/validación de consultas y exportación bibliográfica."""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from typing import Any, Dict, List, Tuple


# Typos reales detectados en talleres (p. ej. "ADN" por "AND")
_TYPO_OPERATORS = {
    "ADN": "AND",
    "NAD": "AND",
    "AN": None,  # demasiado ambiguo en inglés; no auto-reemplazar
}


def split_outside_quotes(text: str, delimiter: str = ",") -> List[str]:
    """Divide una cadena por `delimiter` ignorando ocurrencias dentro de comillas dobles."""
    parts: List[str] = []
    buf: List[str] = []
    in_quotes = False
    for ch in text:
        if ch == '"':
            in_quotes = not in_quotes
            buf.append(ch)
        elif ch == delimiter and not in_quotes:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


def _transform_outside_quotes(text: str, transform_fn) -> str:
    """Aplica `transform_fn` solo a los segmentos fuera de comillas dobles."""
    segments = re.split(r'(".*?")', text)
    out: List[str] = []
    for idx, seg in enumerate(segments):
        if idx % 2 == 1:
            # Segmento entre comillas: preservar intacto
            out.append(seg)
        else:
            out.append(transform_fn(seg))
    return "".join(out)


def analyze_and_normalize_query(raw_query: str) -> Dict[str, Any]:
    """
    Valida y normaliza una consulta académica booleana para talleres.

    Detecta y corrige errores frecuentes observados en logs reales:
    - Comas fuera de comillas convertidas a `OR` (según la Guía de Uso)
    - Operadores pegados a palabras (ej. `antiperonismoANDactivismo`)
    - Operadores booleanos en minúscula (`and`, `or`, `not` -> `AND`, `OR`, `NOT`)
    - Typos frecuentes como `ADN` en mayúsculas entre términos (`A ADN B`)
    - Comillas dobles o paréntesis desbalanceados (solo advierte, no rompe la consulta)

    Returns:
        dict con:
          - normalized: str (consulta lista para enviar a la API)
          - changed: bool (si hubo normalización respecto al texto original)
          - warnings: list[str] (avisos de sintaxis para mostrar al usuario)
          - fixes: list[str] (correcciones aplicadas automáticamente)
    """
    original = (raw_query or "").strip()
    if not original:
        return {"normalized": "", "changed": False, "warnings": [], "fixes": []}

    warnings: List[str] = []
    fixes: List[str] = []
    q = original

    # 1. Comillas desbalanceadas
    if q.count('"') % 2 != 0:
        warnings.append('Hay comillas dobles (`"`) sin cerrar. Revisa que cada frase exacta tenga apertura y cierre.')

    # 2. Paréntesis desbalanceados
    depth = 0
    unbalanced_parens = False
    for ch in q:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                unbalanced_parens = True
                break
    if depth != 0 or unbalanced_parens:
        warnings.append("Los paréntesis `(` `)` están desbalanceados. Revisa las agrupaciones.")

    # 3. Separar operadores pegados a palabras en mayúsculas (ej. antiperonismoANDactivismo)
    stuck_pattern = re.compile(r'([a-záéíóúüñ0-9")]+)(AND|OR|NOT)([a-záéíóúüñ0-9"(]+)')
    q_unstuck = _transform_outside_quotes(q, lambda s: stuck_pattern.sub(r"\1 \2 \3", s))
    if q_unstuck != q:
        fixes.append("Se agregaron espacios alrededor de operadores booleanos pegados a palabras.")
        q = q_unstuck

    # 4. Detectar `ADN` en mayúsculas usado como typo de `AND` (entre dos términos o comillas)
    adn_pattern = re.compile(r'(?<=\s)ADN(?=\s)')
    outside_segments = re.split(r'(".*?")', q)[::2]
    if any(adn_pattern.search(seg) for seg in outside_segments):
        # Solo advertimos (no auto-reemplazamos) porque en biología/genética ADN es un término real
        warnings.append(
            "Se detectó `ADN` en mayúsculas entre términos. Si quisiste usar el operador lógico, reemplázalo por `AND`."
        )

    # 5. Convertir comas fuera de comillas a OR (documentado en la Guía de Uso)
    comma_parts = [p.strip() for p in split_outside_quotes(q, ",") if p.strip()]
    if len(comma_parts) > 1:
        q = " OR ".join(comma_parts)
        fixes.append("Se convirtieron las comas fuera de comillas en el operador `OR`.")

    # 6. Normalizar operadores booleanos en minúscula/mixta (`and`, `or`, `not`) fuera de comillas
    #    Solo cuando aparecen rodeados de espacios entre términos (no al inicio salvo NOT).
    def _upper_ops(seg: str) -> str:
        seg = re.sub(r'(?<=\s)(and|or|not)(?=\s)', lambda m: m.group(1).upper(), seg, flags=re.IGNORECASE)
        seg = re.sub(r'\(\s*(not)(?=\s)', lambda m: "(" + m.group(1).upper(), seg, flags=re.IGNORECASE)
        return seg

    q_upper = _transform_outside_quotes(q, _upper_ops)
    if q_upper != q:
        fixes.append("Se normalizaron operadores booleanos a mayúsculas (`AND` / `OR` / `NOT`).")
        q = q_upper

    # 7. Colapsar espacios múltiples
    q = re.sub(r"\s+", " ", q).strip()

    return {
        "normalized": q,
        "changed": q != original,
        "warnings": warnings,
        "fixes": fixes,
    }


def extract_not_terms(query: str) -> Tuple[str, List[str]]:
    """
    Separa una consulta booleana en (parte_positiva, lista_de_terminos_excluidos_con_NOT).
    Útil para motores como Semantic Scholar que no soportan `NOT` de forma nativa.
    """
    excluded: List[str] = []

    def _capture_not(match: re.Match) -> str:
        group_expr = match.group(1) or ""
        quoted = match.group(2) or ""
        word = match.group(3) or ""
        if group_expr:
            # Extraer frases entre comillas o palabras dentro de NOT (a OR b)
            for item in re.findall(r'"([^"]+)"|([a-zA-Z0-9áéíóúüñÁÉÍÓÚÜÑ_-]+)', group_expr):
                tok = (item[0] or item[1]).strip()
                if tok and tok.upper() not in ("AND", "OR", "NOT"):
                    excluded.append(tok.lower())
        elif quoted:
            excluded.append(quoted.strip().lower())
        elif word:
            excluded.append(word.strip().lower())
        return " "

    pattern = re.compile(
        r'\bNOT\s+(?:\(([^)]+)\)|"([^"]+)"|([^\s()]+))',
        flags=re.IGNORECASE,
    )
    positive = pattern.sub(_capture_not, query or "")
    return positive, excluded


def normalize_title_key(title: str, year: Any = "") -> str:
    """Genera una clave normalizada (título sin tildes/puntuación + año) para deduplicar obras sin DOI."""
    if not title:
        return ""
    norm = unicodedata.normalize("NFKD", str(title).lower())
    norm = "".join(ch for ch in norm if not unicodedata.combining(ch))
    norm = re.sub(r"[^a-z0-9]+", " ", norm).strip()
    yr = str(year).strip() if year not in (None, "") else ""
    return f"{norm}|{yr}" if norm else ""


def merge_and_deduplicate_results(
    openalex_results: List[Dict[str, Any]],
    s2_results: List[Dict[str, Any]],
    sort_by: str = "relevance_score:desc",
    max_results: int = 100,
) -> List[Dict[str, Any]]:
    """
    Combina resultados de forma determinista priorizando metadatos de OpenAlex,
    enriqueciendo URLs OA/abstracts faltantes con Semantic Scholar, ordenando según
    `sort_by` y respetando `max_results`.
    """
    merged: List[Dict[str, Any]] = []
    doi_index: Dict[str, int] = {}
    title_index: Dict[str, int] = {}

    def _add_or_enrich(item: Dict[str, Any], rank: int):
        row = dict(item)
        row.setdefault("_rank", rank)
        doi = (row.get("doi") or "").replace("https://doi.org/", "").replace("http://doi.org/", "").strip().lower()
        tkey = normalize_title_key(row.get("title", ""), row.get("year", ""))

        existing_idx = None
        if doi and doi in doi_index:
            existing_idx = doi_index[doi]
        elif tkey and tkey in title_index:
            existing_idx = title_index[tkey]

        if existing_idx is not None:
            existing = merged[existing_idx]
            # Enriquecer campos faltantes en el registro existente (ej. PDF OA o abstract de Semantic Scholar)
            if not (existing.get("abstract") or "").strip() and (row.get("abstract") or "").strip():
                existing["abstract"] = row["abstract"]
            existing_pdfs = list(existing.get("oa_pdf_urls") or [])
            if existing.get("oa_pdf_url") and existing["oa_pdf_url"] not in existing_pdfs:
                existing_pdfs.insert(0, existing["oa_pdf_url"])
            for cand in [row.get("oa_pdf_url")] + list(row.get("oa_pdf_urls") or []):
                if cand and cand not in existing_pdfs:
                    existing_pdfs.append(cand)
            if existing_pdfs:
                existing["oa_pdf_urls"] = existing_pdfs
                if not existing.get("oa_pdf_url"):
                    existing["oa_pdf_url"] = existing_pdfs[0]
                    existing["open_access"] = True
            if row.get("source") and row["source"] not in str(existing.get("source", "")):
                existing["source"] = f"{existing.get('source', '')} + {row['source']}".strip(" +")
            return

        idx = len(merged)
        # Asegurar oa_pdf_urls lista coherente
        pdfs = list(row.get("oa_pdf_urls") or [])
        if row.get("oa_pdf_url") and row["oa_pdf_url"] not in pdfs:
            pdfs.insert(0, row["oa_pdf_url"])
        row["oa_pdf_urls"] = pdfs
        merged.append(row)
        if doi:
            doi_index[doi] = idx
        if tkey:
            title_index[tkey] = idx

    # Intercalar deterministamente o priorizar OpenAlex (OpenAlex primero para preservar su metadata en duplicados)
    for i, r in enumerate(openalex_results):
        _add_or_enrich(r, rank=i)
    for i, r in enumerate(s2_results):
        _add_or_enrich(r, rank=i + 0.5)

    # Ordenamiento explícito según sort_by
    def _safe_int(val: Any) -> int:
        try:
            return int(float(val))
        except (TypeError, ValueError):
            return 0

    if sort_by == "cited_by_count:desc":
        merged.sort(key=lambda r: (-_safe_int(r.get("citations")), r.get("_rank", 0)))
    elif sort_by == "publication_year:desc":
        merged.sort(key=lambda r: (-_safe_int(r.get("year")), -_safe_int(r.get("citations")), r.get("_rank", 0)))
    else:
        # relevance_score:desc -> orden natural intercalado (OpenAlex #1, S2 #1, OpenAlex #2...)
        merged.sort(key=lambda r: r.get("_rank", 0))

    trimmed = merged[:max_results]
    for r in trimmed:
        r.pop("_rank", None)
    return trimmed


# =====================================================================
# EXPORTADORES (Markdown NotebookLM, BibTeX, RIS, Índice ZIP)
# =====================================================================

def convert_to_markdown(results_df, query_label: str = "") -> str:
    """Convierte los resultados a formato Markdown limpio optimizado para NotebookLM."""
    if results_df is None or len(results_df) == 0:
        return "# Resultados de Búsqueda Académica\n\nSin resultados.\n"

    q = query_label or (
        str(results_df["search_query"].iloc[0])
        if "search_query" in results_df.columns and len(results_df) > 0
        else "N/A"
    )
    sources = (
        ", ".join(sorted(set(str(s) for s in results_df["source"].dropna().unique())))
        if "source" in results_df.columns
        else "OpenAlex API"
    )

    lines = [
        "# Resultados de Búsqueda Académica",
        "",
        f"**Consulta:** {q}",
        f"**Fecha de búsqueda:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"**Total de resultados:** {len(results_df)}",
        f"**Fuentes:** {sources}",
        "",
        "---",
        "",
    ]

    for pos, (_, row) in enumerate(results_df.iterrows(), start=1):
        title = str(row.get("title") or "(Sin título)").strip()
        author = str(row.get("author") or "N/A").strip()
        pub = str(row.get("publication") or "N/A").strip()
        year = row.get("year") or "N/A"
        citations = row.get("citations", 0)
        doi = str(row.get("doi") or "").strip()
        doi_link = f"https://doi.org/{doi}" if doi and not doi.startswith("http") else (doi or "N/A")
        oa_id = str(row.get("openalex_id") or "N/A").strip()
        oa_pdf = str(row.get("oa_pdf_url") or "").strip()
        lang = str(row.get("language") or "").strip()
        wtype = str(row.get("work_type") or "").strip()
        abstract = str(row.get("abstract") or "").strip() or "No disponible"

        lines.extend([
            f"## {pos}. {title}",
            "",
            f"- **Autores:** {author}",
            f"- **Publicación:** {pub}",
            f"- **Año:** {year} | **Citaciones:** {citations} | **Acceso Abierto:** {'Sí' if row.get('open_access') else 'No'}",
            f"- **Idioma:** {lang or 'N/D'} | **Tipo:** {wtype or 'N/D'} | **Fuente:** {row.get('source', 'OpenAlex')}",
            f"- **DOI:** {doi_link}",
            f"- **ID:** {oa_id}",
        ])
        if oa_pdf:
            lines.append(f"- **PDF Acceso Abierto:** {oa_pdf}")
        lines.extend([
            "",
            "### Abstract",
            "",
            abstract,
            "",
            "---",
            "",
        ])

    return "\n".join(lines)


def _bibtex_escape(val: Any) -> str:
    text = str(val or "").strip()
    text = text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")
    return re.sub(r"\s+", " ", text)


def _bibtex_citekey(author: str, year: Any, idx: int) -> str:
    surname = "anon"
    if author:
        first = author.split(";")[0].strip()
        if "," in first:
            first = first.split(",")[0].strip()
        parts = first.split()
        if parts:
            raw = unicodedata.normalize("NFKD", parts[-1].lower())
            cleaned = re.sub(r"[^a-z0-9]", "", "".join(c for c in raw if not unicodedata.combining(c)))
            if cleaned:
                surname = cleaned[:18]
    yr = re.sub(r"[^0-9]", "", str(year or ""))[:4] or "nd"
    return f"{surname}{yr}_{idx:03d}"


def _map_bibtex_type(work_type: str) -> str:
    wt = (work_type or "").lower()
    if wt in ("book", "monograph", "edited-book"):
        return "book"
    if wt in ("book-chapter", "book-section"):
        return "incollection"
    if wt in ("dissertation", "thesis"):
        return "phdthesis"
    if wt in ("proceedings-article", "conference-paper"):
        return "inproceedings"
    return "article"


def convert_to_bibtex(results_df) -> str:
    """Genera un archivo BibTeX (.bib) compatible con Zotero (incluye obras con y sin DOI)."""
    if results_df is None or len(results_df) == 0:
        return ""

    entries: List[str] = []
    for pos, (_, row) in enumerate(results_df.iterrows(), start=1):
        entry_type = _map_bibtex_type(str(row.get("work_type") or ""))
        author_raw = str(row.get("author") or "").strip()
        authors_bib = " and ".join(a.strip() for a in author_raw.split(";") if a.strip())
        key = _bibtex_citekey(author_raw, row.get("year"), pos)
        doi = str(row.get("doi") or "").replace("https://doi.org/", "").replace("http://doi.org/", "").strip()
        url = str(row.get("oa_pdf_url") or row.get("oa_landing_url") or row.get("openalex_id") or "").strip()
        abstract = str(row.get("abstract") or "").strip()
        pub = str(row.get("publication") or "").strip()
        year = str(row.get("year") or "").strip()

        fields = [
            f"  title = {{{_bibtex_escape(row.get('title', ''))}}}",
        ]
        if authors_bib:
            fields.append(f"  author = {{{_bibtex_escape(authors_bib)}}}")
        if year:
            fields.append(f"  year = {{{_bibtex_escape(year)}}}")
        if pub:
            pub_field = "booktitle" if entry_type in ("incollection", "inproceedings") else "journal"
            fields.append(f"  {pub_field} = {{{_bibtex_escape(pub)}}}")
        if doi:
            fields.append(f"  doi = {{{_bibtex_escape(doi)}}}")
        if url:
            fields.append(f"  url = {{{_bibtex_escape(url)}}}")
        if abstract:
            fields.append(f"  abstract = {{{_bibtex_escape(abstract)}}}")

        entries.append(f"@{entry_type}{{{key},\n" + ",\n".join(fields) + "\n}")

    return "\n\n".join(entries) + "\n"


def build_zip_index_markdown(download_log: List[Dict[str, Any]], query_label: str = "") -> str:
    """Genera un índice Markdown (`000-INDICE.md`) para incluir dentro del ZIP de PDFs."""
    downloaded = [e for e in download_log if e.get("status") == "downloaded"]
    not_found = [e for e in download_log if e.get("status") != "downloaded"]

    lines = [
        "# Índice de PDFs Descargados",
        "",
        f"**Consulta:** {query_label or 'N/A'}",
        f"**Fecha:** {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"**Descargados:** {len(downloaded)} | **Sin PDF / Fallidos:** {len(not_found)}",
        "",
        "## Archivos incluidos en este ZIP",
        "",
        "| Archivo | Año | Autores | Título | Método | DOI / URL |",
        "| --- | --- | --- | --- | --- | --- |",
    ]

    def _cell(text: Any, limit: int = 90) -> str:
        s = re.sub(r"\s+", " ", str(text or "")).replace("|", " ").strip()
        return (s[:limit] + "…") if len(s) > limit else s

    for e in downloaded:
        fname = _cell(e.get("filename", ""), 80)
        year = _cell(e.get("year", ""), 10)
        author = _cell(e.get("author", ""), 45)
        title = _cell(e.get("title", ""), 80)
        method = _cell(e.get("method", ""), 25)
        ref = _cell(e.get("doi") or e.get("url", ""), 60)
        lines.append(f"| `{fname}` | {year} | {author} | {title} | {method} | {ref} |")

    if not_found:
        lines.extend([
            "",
            "## Artículos sin PDF descargado",
            "",
        ])
        for e in not_found:
            idx = e.get("index", "")
            title = _cell(e.get("title") or e.get("doi") or "(sin título)", 100)
            doi = e.get("doi") or ""
            suffix = f" — https://doi.org/{doi}" if doi else ""
            lines.append(f"- [{idx}] {title} (`{e.get('status', 'no_pdf')}`){suffix}")

    return "\n".join(lines) + "\n"
