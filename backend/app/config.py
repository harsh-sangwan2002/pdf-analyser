"""Settings, all overridable with environment variables."""
import os
from importlib.util import find_spec
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data"))
WEB_DIR = Path(os.environ.get("WEB_DIR", ROOT / "frontend" / "dist"))
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = _int("PORT", 8000)

# Online the server is a container with no lasting disk: accounts and text live in Turso, PDFs in a private Vercel Blob store,
# and each file is read by a request the browser makes, not by workers waiting in the background.
CLOUD = os.environ.get("VERCEL") == "1" or os.environ.get("CLOUD") == "1"
DB_URL = os.environ.get("TURSO_DATABASE_URL", "")
DB_TOKEN = os.environ.get("TURSO_AUTH_TOKEN", "")
BLOB_TOKEN = os.environ.get("BLOB_READ_WRITE_TOKEN", "") if CLOUD else ""

# Password reset links go out through any mail account that speaks SMTP. Without one the site offers no reset.
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = _int("SMTP_PORT", 465)
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
MAIL_FROM = os.environ.get("MAIL_FROM", "") or SMTP_USER
# Links are built from this and never from the request, whose host a stranger could choose
SITE_URL = (os.environ.get("SITE_URL") or ("" if CLOUD else f"http://127.0.0.1:{PORT}")).rstrip("/")


def can_mail() -> bool:
    return bool(SMTP_HOST and MAIL_FROM and SITE_URL)


MODELS_DIR = Path(os.environ.get("MODELS_DIR", ROOT / "models"))
BRAIN_PORT = _int("BRAIN_PORT", PORT + 1)  # the language-model process; only reachable from this machine


def claude_ready() -> bool:
    if any(os.environ.get(k) for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE")):
        return True
    return any((Path.home() / ".config" / "anthropic").glob("credentials/*.json"))


def search_model() -> str:
    """Which search model is installed. Vectors made by one model mean nothing to another, so each is stored with its name."""
    f = MODELS_DIR / "embed" / "VERSION"
    return f.read_text().strip() if f.exists() else "original"


LLAMA_SERVER = os.environ.get("LLAMA_SERVER", "")  # llama.cpp's server program, for the fine-tuned answer model


def engine() -> str | None:
    """Which model on this machine writes answers: 'mlx' (Qwen3.5 2B, Apple Silicon) or 'tuned' (our fine-tuned 0.6B, any processor)."""
    if os.environ.get("LOCAL_MODEL", "1") != "1":
        return None
    mlx = (MODELS_DIR / "chat" / "model.safetensors").exists() and find_spec("mlx_lm") is not None
    tuned = bool(LLAMA_SERVER) and Path(LLAMA_SERVER).exists() and (MODELS_DIR / "answer" / "answer.gguf").exists()
    if os.environ.get("LOCAL_ENGINE") == "tuned":
        return "tuned" if tuned else None
    return "mlx" if mlx else "tuned" if tuned else None


def local_ready() -> bool:
    return engine() is not None


def answers_by() -> str | None:
    """Who writes answers: 'claude' if there are credentials, else the model on this machine, else nobody."""
    return "claude" if claude_ready() else "local" if local_ready() else None


_cpus = os.cpu_count() or 4
_ram_gb = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30
# A local model needs about 2 GB, so leave it room on small machines.
_procs = 1 if CLOUD else 2 if _ram_gb < 12 and answers_by() == "local" else min(4, max(2, _cpus // 2))
WEB_WORKERS = _int("WEB_WORKERS", _procs)
PDF_WORKERS = _int("PDF_WORKERS", _procs)

MAX_UPLOAD_MB = _int("MAX_UPLOAD_MB", 30 if CLOUD else 200)
MAX_PAGES = _int("MAX_PAGES", 1000 if CLOUD else 5000)
MAX_OCR_PAGES = _int("MAX_OCR_PAGES", 25 if CLOUD else 300)
MAX_DOCS_PER_USER = _int("MAX_DOCS_PER_USER", 20 if CLOUD else 500)
MAX_QUEUED_PER_USER = _int("MAX_QUEUED_PER_USER", 20)
JOB_TIMEOUT_S = _int("JOB_TIMEOUT_S", 240 if CLOUD else 1200)

SESSION_DAYS = _int("SESSION_DAYS", 14)
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "1" if CLOUD else "0") == "1"
# Online without a database, accounts would vanish with the container that made them, so nobody may sign up
SIGNUPS_OPEN = os.environ.get("SIGNUPS_OPEN", "1") == "1" and (not CLOUD or bool(DB_URL))

CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-6")
CLAUDE_EFFORT = os.environ.get("CLAUDE_EFFORT", "low")
CLAUDE_CONCURRENCY = _int("CLAUDE_CONCURRENCY", 20)  # per web worker
AI_QUESTIONS_PER_HOUR = _int("AI_QUESTIONS_PER_HOUR", 60)  # per user
