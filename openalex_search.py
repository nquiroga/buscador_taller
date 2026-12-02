# openalex_search.py — búsqueda avanzada OpenAlex + descarga de PDFs OA-first paralela
import json
import os
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlencode, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

OPENALEX_BASE = "https://api.openalex.org/works"

SELECT_FIELDS = (
    "id,doi,display_name,publication_year,language,type,"
    "primary_location,biblio,authorships,"
    "cited_by_count,open_access,best_oa_location,abstract_inverted_index,locations"
)


def _get_config_value(key, explicit=None):
    """Lee una credencial desde argumento explícito, variables de entorno o st.secrets."""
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


def _safe_progress(cb, *args):
    if not cb:
        return
    try:
        cb(*args)
    except TypeError:
        try:
            cb(args[0])
        except TypeError:
            try:
                cb()
            except TypeError:
                pass


def _sanitize_doi_for_filename(doi):
    """Sanitiza un DOI para usarlo como nombre de archivo en cualquier OS."""
    if not doi:
        return "unknown"
    doi_clean = (doi or "").replace("https://doi.org/", "").replace("http://doi.org/", "").strip()
    invalid_chars = ['<', '>', ':', '"', '/', '\\', '|', '?', '*', ' ']
    for char in invalid_chars:
        doi_clean = doi_clean.replace(char, '_')
    if len(doi_clean) > 200:
        doi_clean = doi_clean[:200]
    return doi_clean


def _sanitize_text_for_filename(text, max_length=50):
    """Sanitiza texto (título, autor) para usarlo en nombres de archivo."""
    if not text:
        return ""

    text = str(text).strip()
    for ch in ('"', "'", '(', ')', '[', ']', '{', '}'):
        text = text.replace(ch, '')

    for char in ('<', '>', ':', '"', '/', '\\', '|', '?', '*', '\n', '\r', '\t'):
        text = text.replace(char, ' ')

    text = re.sub(r'\s+', ' ', text).strip()
    text = text.replace(' ', '_').replace('.', '')

    if len(text) > max_length:
        text = text[:max_length]

    return text.rstrip('_')


def _generate_descriptive_filename(index, title, author, doi, max_total_length=150):
    """Genera un nombre de archivo descriptivo: 001-Apellido-Fragmento_Titulo.pdf."""
    parts = [f"{int(index):03d}"]

    if author and str(author).strip() and str(author).lower() not in ('nan', 'none', ''):
        author_str = str(author).strip()
        if ';' in author_str:
            author_str = author_str.split(';')[0].strip()
        if ',' in author_str:
            author_str = author_str.split(',')[0].strip()
        author_parts = author_str.split()
        if author_parts:
            author_str = author_parts[-1]
        author_clean = _sanitize_text_for_filename(author_str, max_length=20)
        if author_clean:
            parts.append(author_clean)

    if title and str(title).strip() and str(title).lower() not in ('nan', 'none', ''):
        stop_words = {'the', 'a', 'an', 'el', 'la', 'los', 'las', 'un', 'una', 'unos', 'unas', 'de', 'del'}
        significant_words = []
        for word in str(title).strip().split():
            word_clean = word.strip('.,;:!?¿¡-–—()[]{}"\'')
            if word_clean.lower() not in stop_words and len(word_clean) > 2:
                significant_words.append(word_clean)
            if len(significant_words) >= 4:
                break

        if significant_words:
            title_clean = _sanitize_text_for_filename('_'.join(significant_words), max_length=60)
            if title_clean:
                parts.append(title_clean)

    if len(parts) == 1:
        parts.append(_sanitize_doi_for_filename(doi)[:30])

    filename = '-'.join(parts)
    if len(filename) > max_total_length:
        filename = filename[:max_total_length]
    if not filename.lower().endswith('.pdf'):
        filename += '.pdf'
    return filename


class OpenAlexSearcher:
    def __init__(self, timeout=25, mailto=None, api_key=None):
        self.timeout = timeout
        self.mailto = _get_config_value("OPENALEX_MAILTO", mailto)
        self.api_key = _get_config_value("OPENALEX_API_KEY", api_key)
        self.last_total_count = 0
        self._thread_local = threading.local()
        self.session = self._make_session()

    def _make_session(self):
        sess = requests.Session()
        ua = f"OpenAlex-Streamlit/2.0 (mailto:{self.mailto})" if self.mailto else "OpenAlex-Streamlit/2.0"
        sess.headers.update({
            "User-Agent": ua,
            "Accept": "application/json",
            "Accept-Language": "es-AR,es;q=0.9,en-US;q=0.8,en;q=0.7",
        })
        return sess

    def _get_worker_session(self):
        """Devuelve una requests.Session aislada por hilo para descargas concurrentes seguras."""
        if threading.current_thread() is threading.main_thread():
            return self.session
        sess = getattr(self._thread_local, "session", None)
        if sess is None:
            sess = self._make_session()
            self._thread_local.session = sess
        return sess

    def _request(self, params):
        p = {k: v for k, v in params.items() if v not in (None, "")}
        if self.mailto:
            p["mailto"] = self.mailto
        if self.api_key:
            p["api_key"] = self.api_key
        url = f"{OPENALEX_BASE}?{urlencode(p, doseq=True)}"

        last_resp = None
        for delay in (0, 1.0, 2.0):
            if delay:
                time.sleep(delay)
            r = self.session.get(url, timeout=self.timeout)
            last_resp = r
            if r.status_code == 200:
                return r.json()
            if r.status_code in (403, 429, 500, 502, 503, 504):
                ra = r.headers.get("Retry-After")
                if ra:
                    try:
                        time.sleep(min(float(ra), 5.0))
                    except Exception:
                        time.sleep(2.0)
                continue
            r.raise_for_status()
        last_resp.raise_for_status()

    def _reconstruct_abstract(self, inverted):
        if not inverted or not isinstance(inverted, dict):
            return ""
        try:
            max_pos = 0
            for positions in inverted.values():
                if positions:
                    max_pos = max(max_pos, max(positions))
            words = [""] * (max_pos + 1)
            for w, poss in inverted.items():
                for pos in poss:
                    if 0 <= pos < len(words):
                        words[pos] = w
            return " ".join(w for w in words if w).strip()
        except Exception:
            return ""

    def _collect_locations(self, w):
        """Recolecta todas las URLs de PDF y landing OA priorizando best_oa_location."""
        pdf_urls = []
        landing_urls = []
        seen_pdfs = set()
        seen_landings = set()

        def _add_loc(loc):
            if not isinstance(loc, dict):
                return
            pu = (loc.get("pdf_url") or "").strip()
            lu = (loc.get("landing_page_url") or "").strip()
            if pu and pu not in seen_pdfs:
                seen_pdfs.add(pu)
                pdf_urls.append(pu)
            if lu and lu not in seen_landings:
                seen_landings.add(lu)
                landing_urls.append(lu)

        _add_loc(w.get("best_oa_location"))
        _add_loc(w.get("primary_location"))
        # Primero ubicaciones OA, luego el resto
        locs = w.get("locations") or []
        for loc in locs:
            if isinstance(loc, dict) and loc.get("is_oa"):
                _add_loc(loc)
        for loc in locs:
            _add_loc(loc)

        return pdf_urls, landing_urls

    def _extract_row(self, w):
        doi = (w.get("doi") or "").replace("https://doi.org/", "").replace("http://doi.org/", "").strip()
        oa = w.get("open_access") or {}
        is_oa = bool(oa.get("is_oa")) if isinstance(oa, dict) else bool(oa)
        authors = []
        for a in (w.get("authorships") or []):
            person = a.get("author") or {}
            name = person.get("display_name")
            if name:
                authors.append(name)
        pub = ""
        prim = w.get("primary_location") or {}
        if isinstance(prim, dict):
            src = prim.get("source") or {}
            pub = src.get("display_name") or ""
        abstract = self._reconstruct_abstract(w.get("abstract_inverted_index"))
        pdf_urls, landing_urls = self._collect_locations(w)
        return {
            "title": w.get("display_name") or "",
            "author": "; ".join(authors),
            "publication": pub,
            "year": w.get("publication_year") or "",
            "citations": w.get("cited_by_count") or 0,
            "doi": doi,
            "openalex_id": w.get("id") or "",
            "open_access": is_oa,
            "abstract": abstract,
            "oa_pdf_url": pdf_urls[0] if pdf_urls else "",
            "oa_pdf_urls": pdf_urls,
            "oa_landing_url": landing_urls[0] if landing_urls else "",
            "oa_landing_urls": landing_urls,
            "language": (w.get("language") or "").lower(),
            "work_type": (w.get("type") or "").lower(),
            "source": "OpenAlex",
        }

    def _build_params(
        self,
        query,
        max_results=50,
        search_type="title_abstract",
        open_access_filter="all",
        year_from=None,
        year_to=None,
        sort_by="relevance_score:desc",
        languages=None,
        work_types=None,
    ):
        clean_q = (query or "").strip()
        valid_sorts = {"relevance_score:desc", "cited_by_count:desc", "publication_year:desc"}
        sort_param = sort_by if sort_by in valid_sorts else "relevance_score:desc"

        params = {
            "per_page": min(max(int(max_results), 1), 200),
            "select": SELECT_FIELDS,
            "sort": sort_param,
            "cursor": "*",
        }

        filters = []

        # Aplicar search_type realmente
        # Las comas rompen la sintaxis de `filter=` en OpenAlex; las reemplazamos por espacios dentro del término.
        filter_q = clean_q.replace(",", " ")
        if search_type == "title_abstract" and filter_q:
            filters.append(f"title_and_abstract.search:{filter_q}")
        elif search_type == "title_only" and filter_q:
            filters.append(f"title.search:{filter_q}")
        else:
            params["search"] = clean_q

        if open_access_filter == "open_access_only":
            filters.append("is_oa:true")
        elif open_access_filter == "closed_only":
            filters.append("is_oa:false")

        if year_from is not None and year_to is not None:
            filters.append(f"publication_year:{int(year_from)}-{int(year_to)}")
        elif year_from is not None:
            filters.append(f"publication_year:>{int(year_from) - 1}")
        elif year_to is not None:
            filters.append(f"publication_year:<{int(year_to) + 1}")

        # Filtros CSH: idioma y tipo de obra
        if languages:
            if isinstance(languages, str):
                langs = [languages] if languages != "all" else []
            else:
                langs = [str(x).strip().lower() for x in languages if x and str(x).strip().lower() != "all"]
            if langs:
                filters.append("language:" + "|".join(langs))

        if work_types:
            if isinstance(work_types, str):
                wtypes = [work_types] if work_types != "all" else []
            else:
                wtypes = [str(x).strip().lower() for x in work_types if x and str(x).strip().lower() != "all"]
            if wtypes:
                filters.append("type:" + "|".join(wtypes))

        if filters:
            params["filter"] = ",".join(filters)
        return params

    def get_all_results(
        self,
        query,
        max_results=50,
        search_type="title_abstract",
        open_access_filter="all",
        year_from=None,
        year_to=None,
        sort_by="relevance_score:desc",
        languages=None,
        work_types=None,
    ):
        params = self._build_params(
            query=query,
            max_results=max_results,
            search_type=search_type,
            open_access_filter=open_access_filter,
            year_from=year_from,
            year_to=year_to,
            sort_by=sort_by,
            languages=languages,
            work_types=work_types,
        )

        out = []
        self.last_total_count = 0
        fallback_attempted = False

        while len(out) < max_results:
            try:
                data = self._request(params)
            except requests.HTTPError as err:
                # Si OpenAlex devuelve 400 por sintaxis booleana compleja en un filtro de campo,
                # reintentamos limpiamente como búsqueda general (`search=`).
                status = getattr(err.response, "status_code", None)
                if status == 400 and not fallback_attempted and search_type in ("title_abstract", "title_only"):
                    fallback_attempted = True
                    params = self._build_params(
                        query=query,
                        max_results=max_results,
                        search_type="general",
                        open_access_filter=open_access_filter,
                        year_from=year_from,
                        year_to=year_to,
                        sort_by=sort_by,
                        languages=languages,
                        work_types=work_types,
                    )
                    continue
                raise

            if not out:
                self.last_total_count = int((data.get("meta") or {}).get("count") or 0)
            batch = data.get("results", []) or []
            out.extend(batch)
            cur = (data.get("meta") or {}).get("next_cursor")
            if not cur or not batch:
                break
            params["cursor"] = cur

        rows = [self._extract_row(w) for w in out[:max_results]]
        sq = (query or "").strip()
        for r in rows:
            r.setdefault("search_query", sq)
        return rows

    def _find_meta_pdf_url(self, html_bytes, base_url):
        soup = BeautifulSoup(html_bytes, "html.parser")
        meta_names = {
            "citation_pdf_url",
            "pdf_url",
            "og:pdf",
            "dc.identifier.uri",
            "dc.relation.uri",
            "bepress_citation_pdf_url",
            "fulltext_pdf",
        }

        for m in soup.find_all("meta"):
            name = (m.get("name") or m.get("property") or "").lower()
            content = (m.get("content") or "").strip()
            if not content:
                continue
            if name in meta_names:
                return urljoin(base_url, content)
            if name and "pdf" in name and (content.lower().endswith(".pdf") or "/pdf" in content.lower()):
                return urljoin(base_url, content)

        for link in soup.find_all("link", href=True):
            rel = link.get("rel", [])
            if isinstance(rel, str):
                rel = [rel]
            typ = (link.get("type") or "").lower()
            title = (link.get("title") or "").lower()
            href = (link.get("href") or "").strip()
            if not href:
                continue
            if "application/pdf" in typ:
                return urljoin(base_url, href)
            if "alternate" in rel and (".pdf" in href.lower() or "pdf" in title):
                return urljoin(base_url, href)

        return None

    def _find_view_link(self, html_bytes, base_url):
        soup = BeautifulSoup(html_bytes, "html.parser")
        view_patterns = [
            "view", "/article/view", "/viewarticle",
            "fulltext", "full-text", "full_text",
            "/ver", "leer",
        ]

        for a in soup.find_all("a", href=True):
            href = (a.get("href") or "").strip()
            txt = (a.get_text() or "").strip().lower()
            if not href:
                continue
            low_href = href.lower()
            if any(p in low_href for p in view_patterns) or any(p in txt for p in view_patterns):
                return urljoin(base_url, href)

        for tag in soup.find_all(["iframe", "embed", "object"]):
            src = tag.get("src") or tag.get("data")
            if src and any(p in src.lower() for p in view_patterns):
                return urljoin(base_url, src)

        return None

    def _find_direct_pdf_links(self, html_bytes, base_url):
        """Busca enlaces directos a PDFs en la página landing, priorizando el dominio actual."""
        soup = BeautifulSoup(html_bytes, "html.parser")
        same_domain = []
        other_domain = []
        base_domain = urlparse(base_url).netloc

        pdf_patterns = [".pdf", "download", "descargar", "pdf", "galley", "/article/download"]
        text_patterns = ["pdf", "download", "descargar", "texto completo", "full text", "ver pdf", "view pdf"]

        for a in soup.find_all("a", href=True):
            href = (a.get("href") or "").strip()
            txt = (a.get_text() or "").strip().lower()
            css_classes = " ".join(a.get("class", [])).lower()
            if not href:
                continue

            low_href = href.lower()
            full_url = urljoin(base_url, href)
            url_domain = urlparse(full_url).netloc

            is_candidate = False
            if low_href.endswith(".pdf") or "pdf" in css_classes or "galley" in css_classes:
                is_candidate = True
            elif any(p in low_href for p in pdf_patterns):
                if (
                    any(p in txt for p in text_patterns)
                    or any(p in css_classes for p in ("pdf", "download", "galley"))
                    or any(p in low_href for p in (".pdf", "download", "galley"))
                ):
                    is_candidate = True

            if is_candidate:
                if url_domain == base_domain:
                    same_domain.append(full_url)
                else:
                    other_domain.append(full_url)

        def dedup(lst):
            seen, res = set(), []
            for item in lst:
                if item not in seen:
                    seen.add(item)
                    res.append(item)
            return res

        return dedup(same_domain) + dedup(other_domain)

    def _extract_download_links_from_view(self, html_bytes, base_url):
        soup = BeautifulSoup(html_bytes, "html.parser")
        out = []

        download_patterns = [
            "download", "descargar", "pdf", "full-text", "fulltext",
            "/article/download", "/article/view/", "view/",
            ".pdf", "galley", "viewfile",
        ]
        text_patterns = [
            "download", "descargar", "pdf", "texto completo",
            "full text", "full-text", "article pdf",
        ]

        for a in soup.find_all("a", href=True):
            href = (a.get("href") or "").strip()
            txt = (a.get_text() or "").strip().lower()
            if not href:
                continue
            low_href = href.lower()
            if any(p in low_href for p in download_patterns) or any(p in txt for p in text_patterns):
                out.append(urljoin(base_url, href))
                continue
            if "/article/view/" in low_href:
                parts = href.split("/")
                if len(parts) >= 5 and parts[-1].isdigit() and parts[-2].isdigit():
                    out.append(urljoin(base_url, href))

        for tag in soup.find_all(["iframe", "embed", "object"]):
            src = tag.get("src") or tag.get("data")
            if src and any(p in src.lower() for p in download_patterns):
                out.append(urljoin(base_url, src))

        seen, dedup = set(), []
        for u in out:
            if u not in seen:
                seen.add(u)
                dedup.append(u)
        return dedup

    def _try_get_pdf(self, url, referer=None, stream=False, session=None):
        sess = session or self._get_worker_session()
        headers = {
            "User-Agent": sess.headers.get("User-Agent", "Mozilla/5.0"),
            "Accept": "application/pdf,application/octet-stream;q=0.9,*/*;q=0.8",
            "Accept-Language": "es-AR,es;q=0.9,en-US;q=0.8,en;q=0.7",
        }
        if referer:
            headers["Referer"] = referer

        if not stream:
            try:
                r = sess.head(url, timeout=self.timeout, allow_redirects=True, headers=headers)
                ct = (r.headers.get("content-type") or "").lower()
                if r.ok and "application/pdf" in ct:
                    return True, r.url, None
            except Exception:
                pass

        try:
            r = sess.get(url, timeout=self.timeout, allow_redirects=True, headers=headers, stream=stream)
            if not r.ok:
                r.close()
                return False, None, None

            ct = (r.headers.get("content-type") or "").lower()
            if "application/pdf" in ct:
                return True, r.url, r

            if not stream:
                is_pdf = r.content.startswith(b"%PDF")
                return (True, r.url, r) if is_pdf else (False, None, None)

            try:
                chunk = r.raw.peek(5)[:5] if hasattr(r.raw, "peek") else None
                if chunk and chunk.startswith(b"%PDF"):
                    return True, r.url, r
                if chunk is None:
                    first_chunk = next(r.iter_content(chunk_size=5), b"")
                    if first_chunk.startswith(b"%PDF"):
                        r.close()
                        return True, r.url, None
            except Exception:
                pass

            r.close()
            return False, None, None
        except Exception:
            return False, None, None

    def _ojs_download_variant(self, url):
        if not url:
            return None
        if "/article/view/" in url.lower():
            return re.sub(r"/article/view/", "/article/download/", url, flags=re.IGNORECASE)
        return None

    def _scrape_landing_page(self, landing_url, sess, debug=False, debug_dir=None, tag="item", log_fn=None):
        """Aplica el pipeline Crossref -> meta tags -> links directos/OJS -> view->download sobre una landing."""
        _log = log_fn or (lambda s: None)
        try:
            landing = sess.get(landing_url, timeout=self.timeout, allow_redirects=True)
            _log({"phase": "landing", "request": landing_url, "status": landing.status_code, "final_url": landing.url})
        except Exception as e:
            _log({"phase": "landing", "request": landing_url, "error": str(e)})
            return None, None, None

        if not landing.ok:
            return None, None, None

        # Caso especial: la propia landing devolvió un PDF directamente
        ct = (landing.headers.get("content-type") or "").lower()
        if "application/pdf" in ct or landing.content.startswith(b"%PDF"):
            return landing.url, "direct_landing_pdf", landing_url

        base = landing.url

        # Detectar redirección a Crossref JSON API
        if "api.crossref.org" in landing.url.lower():
            _log({"phase": "crossref_api_detected", "url": landing.url})
            try:
                data = landing.json()
                primary_url = data.get("resource", {}).get("primary", {}).get("URL")
                if primary_url:
                    landing = sess.get(primary_url, timeout=self.timeout, allow_redirects=True)
                    base = landing.url
                    _log({"phase": "article_page", "status": landing.status_code, "url": landing.url})
                    if not landing.ok:
                        return None, None, None
            except Exception as e:
                _log({"phase": "crossref_json_parse_error", "error": str(e)})

        if debug and debug_dir:
            try:
                os.makedirs(debug_dir, exist_ok=True)
                with open(os.path.join(debug_dir, f"{tag}_landing.html"), "wb") as fh:
                    fh.write(landing.content)
            except Exception:
                pass

        # Estrategia 1: meta tags PDF
        meta_pdf = self._find_meta_pdf_url(landing.content, base)
        _log({"phase": "meta_lookup", "meta_pdf": meta_pdf or ""})
        if meta_pdf:
            ok, fin, _ = self._try_get_pdf(meta_pdf, referer=base, stream=False, session=sess)
            _log({"phase": "meta_try", "url": meta_pdf, "ok": bool(ok), "final_url": fin or ""})
            if ok:
                return fin, "meta_pdf", base

        # Estrategia 2: enlaces directos a PDF + conversión OJS
        direct_links = self._find_direct_pdf_links(landing.content, base)[:8]
        _log({"phase": "direct_links_lookup", "count": len(direct_links)})
        for dlink in direct_links:
            ojs_dl = self._ojs_download_variant(dlink)
            if ojs_dl:
                ok, fin, _ = self._try_get_pdf(ojs_dl, referer=base, stream=False, session=sess)
                if ok:
                    return fin, "direct_link_ojs", base
            ok, fin, _ = self._try_get_pdf(dlink, referer=base, stream=False, session=sess)
            if ok:
                return fin, "direct_link", base

        # Estrategia 3: view -> download
        view_url = self._find_view_link(landing.content, base)
        if view_url:
            ojs_dl = self._ojs_download_variant(view_url)
            if ojs_dl:
                ok, fin, _ = self._try_get_pdf(ojs_dl, referer=base, stream=False, session=sess)
                if ok:
                    return fin, "view_ojs_download", base
            try:
                view = sess.get(view_url, timeout=self.timeout, allow_redirects=True, headers={"Referer": base})
                if view.ok:
                    dlinks = self._extract_download_links_from_view(view.content, view.url)[:6]
                    for durl in dlinks:
                        ok, fin, _ = self._try_get_pdf(durl, referer=view.url, stream=False, session=sess)
                        if ok:
                            return fin, "view_download", view.url
            except Exception:
                pass

        return None, None, None

    def _resolve_item_pdf(self, item, sess, debug=False, debug_dir=None):
        """
        Cascada OA-first:
        1. URLs PDF directas de OpenAlex (best_oa_location + locations[]) y Semantic Scholar
        2. Landing pages OA de repositorios (SciELO, Redalyc, CONICET, OJS, etc.)
        3. Scraping clásico vía https://doi.org/{doi}
        """
        doi = (item.get("doi") or "").replace("https://doi.org/", "").replace("http://doi.org/", "").strip()
        log = {"doi": doi, "title": item.get("title", ""), "steps": []}

        def _log(step):
            log["steps"].append(step)

        # 1. URLs PDF directas reportadas por las APIs (rápido y evita paywalls editoriales)
        candidate_pdfs = []
        for u in list(item.get("oa_pdf_urls") or []) + [item.get("oa_pdf_url")]:
            u = (u or "").strip()
            if u and u not in candidate_pdfs:
                candidate_pdfs.append(u)

        for pdf_u in candidate_pdfs:
            # Si es OJS /article/view/, probar primero /article/download/
            ojs_dl = self._ojs_download_variant(pdf_u)
            if ojs_dl:
                ok, fin, _ = self._try_get_pdf(ojs_dl, stream=False, session=sess)
                _log({"phase": "oa_direct_ojs", "url": ojs_dl, "ok": bool(ok)})
                if ok:
                    return fin, "oa_direct", None, log
            ok, fin, _ = self._try_get_pdf(pdf_u, stream=False, session=sess)
            _log({"phase": "oa_direct", "url": pdf_u, "ok": bool(ok), "final_url": fin or ""})
            if ok:
                return fin, "oa_direct", None, log

        # 2. Landing pages OA (si difieren de doi.org)
        candidate_landings = []
        for lu in list(item.get("oa_landing_urls") or []) + [item.get("oa_landing_url")]:
            lu = (lu or "").strip()
            if lu and "doi.org/" not in lu.lower() and lu not in candidate_landings:
                candidate_landings.append(lu)

        tag = _sanitize_doi_for_filename(doi) if doi else f"item_{item.get('index', 0)}"
        for lu in candidate_landings[:2]:
            fin, method, ref = self._scrape_landing_page(
                lu, sess, debug=debug, debug_dir=debug_dir, tag=tag, log_fn=_log
            )
            if fin:
                return fin, f"oa_landing:{method}", ref, log

        # 3. Fallback clásico vía doi.org
        if doi:
            fin, method, ref = self._scrape_landing_page(
                f"https://doi.org/{doi}", sess, debug=debug, debug_dir=debug_dir, tag=tag, log_fn=_log
            )
            if fin:
                return fin, method, ref, log

        return None, None, None, log

    def download_pdfs_from_items(
        self,
        items,
        output_dir,
        progress_callback=None,
        debug=False,
        debug_dir="debug_openalex",
        max_workers=4,
    ):
        """
        Descarga PDFs en paralelo (OA-first + fallback DOI/OJS) para artículos con o sin DOI.

        Cada elemento de `items` es un dict con claves opcionales:
          index, doi, title, author, year, oa_pdf_url, oa_pdf_urls, oa_landing_url, oa_landing_urls
        """
        os.makedirs(output_dir, exist_ok=True)
        if debug and debug_dir:
            os.makedirs(debug_dir, exist_ok=True)

        total = len(items)
        stats = {
            "total": total,
            "downloaded": 0,
            "failed": 0,
            "no_pdf": 0,
            "methods": {},
            "log": [],
            "errors": [],
        }
        if total == 0:
            return stats

        method_counter = Counter()
        lock = threading.Lock()
        used_filenames = set()
        completed = 0

        def _unique_filename(base_name):
            with lock:
                if base_name not in used_filenames:
                    used_filenames.add(base_name)
                    return base_name
                stem, ext = os.path.splitext(base_name)
                n = 2
                while f"{stem}_{n}{ext}" in used_filenames:
                    n += 1
                candidate = f"{stem}_{n}{ext}"
                used_filenames.add(candidate)
                return candidate

        def _process_one(pos, item):
            sess = self._get_worker_session()
            idx = item.get("index", pos)
            doi = (item.get("doi") or "").replace("https://doi.org/", "").replace("http://doi.org/", "").strip()
            title = item.get("title") or ""
            author = item.get("author") or ""
            year = item.get("year") or ""

            pdf_url, method, referer, flow_log = self._resolve_item_pdf(
                item, sess=sess, debug=debug, debug_dir=debug_dir
            )

            if debug and debug_dir:
                try:
                    tag = _sanitize_doi_for_filename(doi) if doi else f"item_{idx}"
                    with open(os.path.join(debug_dir, f"{tag}_log.json"), "w", encoding="utf-8") as fh:
                        json.dump(flow_log, fh, ensure_ascii=False, indent=2)
                except Exception:
                    pass

            base_entry = {
                "index": idx,
                "doi": doi,
                "title": title,
                "author": author,
                "year": year,
            }

            if not pdf_url:
                return "no_pdf", {**base_entry, "status": "no_pdf"}, None

            try:
                ok, fin, r = self._try_get_pdf(pdf_url, referer=referer, stream=True, session=sess)
                if not ok:
                    return (
                        "failed",
                        {**base_entry, "status": "failed", "method": method, "url": pdf_url},
                        f"Descarga fallida desde {pdf_url}",
                    )
                if r is None:
                    r = sess.get(
                        fin,
                        timeout=self.timeout,
                        headers=({"Referer": referer} if referer else None),
                        stream=True,
                    )
                    r.raise_for_status()

                raw_name = _generate_descriptive_filename(index=idx, title=title, author=author, doi=doi)
                filename = _unique_filename(raw_name)
                fpath = os.path.join(output_dir, filename)

                bytes_written = 0
                try:
                    with open(fpath, "wb") as f:
                        for chunk in r.iter_content(chunk_size=65536):
                            if chunk:
                                f.write(chunk)
                                bytes_written += len(chunk)
                finally:
                    r.close()

                if bytes_written == 0:
                    try:
                        os.remove(fpath)
                    except OSError:
                        pass
                    return (
                        "failed",
                        {**base_entry, "status": "failed", "method": method, "url": fin},
                        f"Archivo vacío desde {fin}",
                    )

                return (
                    "downloaded",
                    {
                        **base_entry,
                        "status": "downloaded",
                        "url": fin,
                        "method": method,
                        "filename": filename,
                        "file_path": fpath,
                    },
                    None,
                )
            except Exception as e:
                return (
                    "failed",
                    {**base_entry, "status": "error", "method": method, "error": str(e)},
                    f"{doi or title[:40]}: {e}",
                )

        workers = max(1, min(int(max_workers), total))
        if workers == 1:
            for pos, item in enumerate(items, start=1):
                status, entry, err = _process_one(pos, item)
                completed += 1
                stats[status] += 1
                if status == "downloaded" and entry.get("method"):
                    method_counter[entry["method"]] += 1
                if err:
                    stats["errors"].append(err)
                stats["log"].append(entry)
                _safe_progress(progress_callback, completed, total, stats["downloaded"])
        else:
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = {executor.submit(_process_one, pos, item): pos for pos, item in enumerate(items, start=1)}
                for future in as_completed(futures):
                    status, entry, err = future.result()
                    completed += 1
                    stats[status] += 1
                    if status == "downloaded" and entry.get("method"):
                        method_counter[entry["method"]] += 1
                    if err:
                        stats["errors"].append(err)
                    stats["log"].append(entry)
                    _safe_progress(progress_callback, completed, total, stats["downloaded"])

        # Ordenar el log por índice original para reportes/índices deterministas
        stats["log"].sort(key=lambda e: e.get("index", 0))
        stats["methods"] = dict(method_counter)
        return stats

    def download_pdfs_from_dois(
        self,
        dois,
        output_dir,
        progress_callback=None,
        debug=False,
        debug_dir="debug_openalex",
        metadata=None,
        max_workers=4,
    ):
        """Wrapper retrocompatible basado en lista de DOIs + diccionario opcional `metadata`."""
        items = []
        for idx, doi in enumerate(dois, start=1):
            meta = (metadata or {}).get(doi, {})
            items.append({
                "index": meta.get("index", idx),
                "doi": doi,
                "title": meta.get("title", ""),
                "author": meta.get("author", ""),
                "year": meta.get("year", ""),
                "oa_pdf_url": meta.get("oa_pdf_url", ""),
                "oa_pdf_urls": meta.get("oa_pdf_urls") or [],
                "oa_landing_url": meta.get("oa_landing_url", ""),
                "oa_landing_urls": meta.get("oa_landing_urls") or [],
            })
        return self.download_pdfs_from_items(
            items=items,
            output_dir=output_dir,
            progress_callback=progress_callback,
            debug=debug,
            debug_dir=debug_dir,
            max_workers=max_workers,
        )
