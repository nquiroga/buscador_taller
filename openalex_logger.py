"""
Sistema de Logging Anónimo para Búsquedas OpenAlex
Registra búsquedas y resultados en Google Sheets sin datos personales
GDPR-compliant: solo queries, parámetros y cifras agregadas
"""

import hashlib
import json
import os
from datetime import datetime
from typing import Any, Dict, Optional

import streamlit as st

# Importaciones opcionales (no rompen si faltan)
try:
    import gspread
    from google.oauth2.service_account import Credentials

    GSPREAD_AVAILABLE = True
except ImportError:
    GSPREAD_AVAILABLE = False


# =============================================================================
# Intentar usar loader externo (secrets_loader.py). Si no existe, usar fallback.
# =============================================================================
try:
    from secrets_loader import load_google_sheets_secrets  # type: ignore
except Exception:

    class _SecretsError(RuntimeError):
        pass

    def _from_st_secrets():
        if "google_sheets" in st.secrets:
            cfg = dict(st.secrets["google_sheets"])
            sheet_name = st.secrets.get("google_sheets_name", "openalex_logs")
            return sheet_name, cfg
        if "GOOGLE_SERVICE_ACCOUNT_JSON" in st.secrets:
            cfg = json.loads(st.secrets["GOOGLE_SERVICE_ACCOUNT_JSON"])
            sheet_name = st.secrets.get("google_sheets_name", "openalex_logs")
            return sheet_name, cfg
        raise _SecretsError(
            "No se encontraron claves 'google_sheets' ni 'GOOGLE_SERVICE_ACCOUNT_JSON' en st.secrets."
        )

    def _from_env():
        if os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON"):
            cfg = json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"])
            sheet_name = os.getenv("GOOGLE_SHEETS_NAME", "openalex_logs")
            return sheet_name, cfg
        raise _SecretsError("Sin variables de entorno para Google (GOOGLE_SERVICE_ACCOUNT_JSON).")

    def load_google_sheets_secrets():
        try:
            return _from_st_secrets()
        except Exception:
            return _from_env()


def _open_worksheet():
    """Autentica con Google Sheets y devuelve la hoja activa."""
    spreadsheet_name, creds_dict = load_google_sheets_secrets()
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_info(creds_dict, scopes=scopes)
    client = gspread.authorize(creds)

    sheet_key = ""
    try:
        sheet_key = str(st.secrets.get("google_sheets_key", "")).strip()
    except Exception:
        sheet_key = os.getenv("GOOGLE_SHEETS_KEY", "").strip()

    if sheet_key:
        return client.open_by_key(sheet_key).sheet1
    return client.open(spreadsheet_name).sheet1


@st.cache_resource(show_spinner=False)
def _get_cached_worksheet():
    """Cachea el cliente de Google Sheets entre ejecuciones para evitar reautenticar en cada búsqueda."""
    return _open_worksheet()


def count_non_empty_abstracts(results_df: Any) -> int:
    """Cuenta solo abstracts realmente presentes (descarta NaN, None y strings vacíos)."""
    if results_df is None or len(results_df) == 0 or "abstract" not in results_df.columns:
        return 0
    return int((results_df["abstract"].fillna("").astype(str).str.strip() != "").sum())


class OpenAlexLogger:
    """
    Logger anónimo para estadísticas de búsqueda.

    Conserva exactamente el esquema de 18 columnas de `openalex_logs` para
    mantener compatibilidad total con el histórico.
    """

    def __init__(self, enabled: bool = True, use_cache: bool = True):
        self.enabled = enabled and GSPREAD_AVAILABLE
        self.use_cache = use_cache
        self.sheet = None
        self._initialized = False

        if self.enabled:
            self._initialize()

    def _initialize(self):
        try:
            self.sheet = _get_cached_worksheet() if self.use_cache else _open_worksheet()
            self._initialized = self.sheet is not None
        except Exception as e:
            self.enabled = False
            print(f"⚠️ Logger deshabilitado: {e}")

    def build_row(
        self,
        query: str,
        search_params: Dict[str, Any],
        results_df: Any,
        pdf_stats: Optional[Dict[str, int]] = None,
        session_id: Optional[str] = None,
    ):
        """Construye la fila de 18 columnas lista para `append_row` (también facilita tests)."""
        total_found = len(results_df) if results_df is not None else 0
        with_abstract = count_non_empty_abstracts(results_df)

        if results_df is not None and total_found and "open_access" in results_df.columns:
            open_access_count = int(results_df["open_access"].fillna(False).astype(bool).sum())
        else:
            open_access_count = 0

        if results_df is not None and total_found and "citations" in results_df.columns:
            citations = results_df["citations"].fillna(0).astype(float)
            avg_citations = round(float(citations.mean()), 2)
        else:
            avg_citations = 0.0

        sid = session_id or self._get_session_id()

        return [
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            sid,
            str(query or "")[:500],
            search_params.get("search_type", "N/A"),
            search_params.get("max_results", 0),
            search_params.get("open_access_filter", "all"),
            search_params.get("year_from", ""),
            search_params.get("year_to", ""),
            search_params.get("sort_by", "relevance_score:desc"),
            total_found,
            with_abstract,
            open_access_count,
            avg_citations,
            bool(pdf_stats),
            (pdf_stats or {}).get("downloaded", 0),
            (pdf_stats or {}).get("failed", 0),
            (pdf_stats or {}).get("no_pdf", 0),
            (pdf_stats or {}).get("total", 0),
        ]

    def log_search(
        self,
        query: str,
        search_params: Dict[str, Any],
        results_df: Any,
        pdf_stats: Optional[Dict[str, int]] = None,
    ):
        if not self.enabled or not self._initialized:
            return

        try:
            row = self.build_row(query=query, search_params=search_params, results_df=results_df, pdf_stats=pdf_stats)
            self.sheet.append_row(row, value_input_option="USER_ENTERED")
        except Exception as e:
            print(f"⚠️ Error en logging (no crítico): {e}")

    def _get_session_id(self) -> str:
        try:
            if "anonymous_session_id" not in st.session_state:
                raw_data = f"{datetime.now().timestamp()}{os.urandom(16).hex()}"
                st.session_state["anonymous_session_id"] = hashlib.sha256(raw_data.encode()).hexdigest()[:16]
            return st.session_state["anonymous_session_id"]
        except Exception:
            raw_data = f"{datetime.now().timestamp()}{os.urandom(16).hex()}"
            return hashlib.sha256(raw_data.encode()).hexdigest()[:16]

    @staticmethod
    def create_spreadsheet_header():
        return [
            "timestamp",
            "session_id",
            "query",
            "search_type",
            "max_results",
            "open_access_filter",
            "year_from",
            "year_to",
            "sort_by",
            "total_found",
            "with_abstract",
            "open_access_count",
            "avg_citations",
            "pdf_download_attempted",
            "pdfs_downloaded",
            "pdfs_failed",
            "pdfs_no_available",
            "pdfs_total_processed",
        ]


def log_search_event(query, search_params, results_df, pdf_stats=None):
    """Helper estable para registrar búsquedas y descargas sin bloquear la UI."""
    try:
        logger = OpenAlexLogger()
        logger.log_search(query, search_params, results_df, pdf_stats)
    except Exception:
        pass
