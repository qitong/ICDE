import os
from pathlib import Path

# Base directory
BASE_DIR = Path(__file__).resolve().parent.parent

# Database
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{BASE_DIR}/icde.db")

# File uploads
UPLOAD_DIR = Path(os.getenv("ICDE_UPLOAD_DIR", str(BASE_DIR / "uploads")))
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

# Frontend static build directory (for single-port same-origin hosting)
STATIC_DIR = Path(os.getenv("ICDE_STATIC_DIR", str(BASE_DIR.parent / "frontend" / "dist")))

# Allowed CORS origins (comma-separated)
CORS_ORIGINS = [
    origin.strip()
    for origin in os.getenv(
        "ICDE_CORS_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173",
    ).split(",")
    if origin.strip()
]

# Persistent encryption key file for LLM API keys (fallback when LLM_ENCRYPTION_KEY env var is unset)
SECRET_KEY_FILE = Path(os.getenv("LLM_SECRET_KEY_FILE", str(BASE_DIR / ".icde_secret_key")))

# Allowed tabular dataset file extensions
DATASET_JSON_TYPES = frozenset({"json", "ndjson"})
DATASET_JSON_EXTENSIONS = frozenset(f".{name}" for name in DATASET_JSON_TYPES)
ALLOWED_EXTENSIONS = {".csv", ".xlsx", ".xls", ".sas7bdat", ".xpt", ".parquet"} | DATASET_JSON_EXTENSIONS

# File size & multi-file upload limits (50MB per file, 20 files / 100MB aggregate per request)
MAX_FILE_SIZE = 50 * 1024 * 1024
MAX_DATASET_UPLOAD_BYTES: int = MAX_FILE_SIZE
MAX_DATASET_FILES_PER_UPLOAD: int = 20
MAX_DATASET_TOTAL_UPLOAD_BYTES: int = 100 * 1024 * 1024

# Preview settings
PREVIEW_ROWS = 10
DEFAULT_PREVIEW_LIMIT = 50
MAX_PREVIEW_LIMIT = 500
MAX_SAMPLE_VALUES = 5
