"""Cliente de Semantic Scholar para el buscador de taller."""

import os
import re
import time

import requests

from query_utils import extract_not_terms


SEMANTIC_SCHOLAR_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
FIELDS = "title,abstract,authors,year,venue,citationCount,externalIds,openAccessPdf,url,publicationTypes"


def _get_s2_secret(key, explicit=None):
    if explicit:
        return str(explicit).strip()
    env_val = os.getenv(key)
    if env_val and str(env_val).strip():
        return str(env_val).strip()
    try:
        import streamlit as st

        val = st.secrets.get(key, "")
        if val and str(val).strip():
            return str(val).strip()
    except Exception:
        pass
    return None


class SemanticScholarSearcher:
    def __init__(self, timeout=25, api_key=None):
        self.timeout = timeout
        self.api_key = _get_s2_secret("SEMANTIC_SCHOLAR_API_KEY", api_key)
        self.last_total_count = 0
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json"})
        if self.api_key:
            self.session.headers["x-api-key"] = self.api_key

    @staticmethod
    def _parse_query(query):
        """
        Convierte una consulta booleana en (texto_positivo, terminos_excluidos).
        Evita el bug donde `NOT termino` se buscaba como término positivo.
        """
        positive_raw, excluded = extract_not_terms(query or "")
        plain = re.sub(
            r"\s+",
            " ",
            re.sub(r'\b(?:AND|OR|NOT)\b|[()"]', " ", positive_raw, flags=re.IGNORECASE),
        ).strip()
        return plain, excluded

    @staticmethod
    def _plain_query(query):
        plain, _ = SemanticScholarSearcher._parse_query(query)
        return plain

    @staticmethod
    def _is_open_access(paper):
        return bool((paper.get("openAccessPdf") or {}).get("url"))

    @staticmethod
    def _matches_exclusions(row, excluded_terms):
        if not excluded_terms:
            return False
        haystack = f"{row.get('title', '')} {row.get('abstract', '')}".lower()
        return any(term in haystack for term in excluded_terms)

    @staticmethod
    def _map_work_type(pub_types):
        if not pub_types:
            return ""
        lowered = [str(p).lower() for p in pub_types if p]
        if any("book" in p for p in lowered):
            return "book"
        if any("review" in p for p in lowered):
            return "review"
        if any("conference" in p for p in lowered):
            return "proceedings-article"
        if any("journal" in p for p in lowered):
            return "article"
        return lowered[0]

    def _request(self, params):
        last_error = None
        for delay in (0, 1, 2):
            if delay:
                time.sleep(delay)
            try:
                response = self.session.get(SEMANTIC_SCHOLAR_URL, params=params, timeout=self.timeout)
                if response.status_code in (429, 500, 502, 503, 504):
                    last_error = RuntimeError(f"Semantic Scholar respondió {response.status_code}")
                    continue
                response.raise_for_status()
                return response.json()
            except requests.RequestException as error:
                last_error = error
        raise RuntimeError(f"Semantic Scholar no respondió: {last_error}")

    def _extract_row(self, paper):
        external_ids = paper.get("externalIds") or {}
        doi = (external_ids.get("DOI") or "").replace("https://doi.org/", "").replace("http://doi.org/", "").strip()
        pdf = ((paper.get("openAccessPdf") or {}).get("url") or "").strip()
        landing = (paper.get("url") or "").strip()
        authors = "; ".join(
            author.get("name", "").strip()
            for author in (paper.get("authors") or [])
            if author.get("name")
        )
        return {
            "title": (paper.get("title") or "").strip(),
            "author": authors,
            "publication": (paper.get("venue") or "").strip(),
            "year": paper.get("year") or "",
            "citations": paper.get("citationCount") or 0,
            "doi": doi,
            "openalex_id": paper.get("paperId") or "",
            "open_access": self._is_open_access(paper),
            "abstract": (paper.get("abstract") or "").strip(),
            "oa_pdf_url": pdf,
            "oa_pdf_urls": [pdf] if pdf else [],
            "oa_landing_url": landing,
            "oa_landing_urls": [landing] if landing else [],
            "language": "",
            "work_type": self._map_work_type(paper.get("publicationTypes")),
            "source": "Semantic Scholar",
        }

    def get_all_results(
        self,
        query,
        max_results=50,
        open_access_filter="all",
        year_from=None,
        year_to=None,
        search_type="title_abstract",
    ):
        plain_query, excluded_terms = self._parse_query(query)
        if not plain_query:
            return []

        rows = []
        offset = 0
        self.last_total_count = 0
        first_page = True

        # Palabras clave positivas para post-filtro si el usuario pidió `title_only`
        title_tokens = [w.lower() for w in re.findall(r"[a-zA-Z0-9áéíóúüñÁÉÍÓÚÜÑ]{3,}", plain_query)]

        while len(rows) < max_results and offset < 1000:
            params = {
                "query": plain_query,
                "fields": FIELDS,
                "limit": min(100, max(max_results - len(rows), 20)),
                "offset": offset,
            }
            if year_from is not None and year_to is not None:
                params["year"] = f"{int(year_from)}-{int(year_to)}"
            elif year_from is not None:
                params["year"] = f"{int(year_from)}-"
            elif year_to is not None:
                params["year"] = f"-{int(year_to)}"
            if open_access_filter == "open_access_only":
                params["openAccessPdf"] = ""

            data = self._request(params)
            if first_page:
                self.last_total_count = int(data.get("total") or 0)
                first_page = False

            batch = data.get("data") or []
            if not batch:
                break

            for paper in batch:
                is_oa = self._is_open_access(paper)
                if open_access_filter == "closed_only" and is_oa:
                    continue
                row = self._extract_row(paper)
                if self._matches_exclusions(row, excluded_terms):
                    continue
                if search_type == "title_only" and title_tokens:
                    low_title = row["title"].lower()
                    if not any(tok in low_title for tok in title_tokens):
                        continue
                row["search_query"] = (query or "").strip()
                rows.append(row)
                if len(rows) >= max_results:
                    break

            offset = data.get("next")
            if offset is None:
                break

        return rows
