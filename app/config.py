"""Runtime settings, read from environment variables."""
import os

MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
MONGO_DB = os.getenv("MONGO_DB", "pioneer")

# Claude is used for schema mapping, document extraction and Q&A, always behind the
# classification gate (app/ai/gate.py). Credentials come from ANTHROPIC_API_KEY.
AI_MODEL = os.getenv("AI_MODEL", "claude-opus-5-5")
AI_ENABLED = os.getenv("AI_ENABLED", "true").lower() == "true"

# Max characters of unstructured text sent to the model per document.
MAX_DOC_CHARS = int(os.getenv("MAX_DOC_CHARS", "400000"))


# Object storage for original files (app/storage.py). "local" keeps files on disk under
# STORAGE_DIR; "gcs" uses Google Cloud Storage. CUI / ITAR files go to a separate
# restricted location (GCS_BUCKET_RESTRICTED, or STORAGE_DIR/restricted).
def storage_backend() -> str:
    return os.getenv("STORAGE_BACKEND", "local").lower()


def storage_dir() -> str:
    return os.getenv("STORAGE_DIR", os.path.join(os.getcwd(), ".pioneer_storage"))


def gcs_bucket() -> str:
    return os.getenv("GCS_BUCKET", "")


def gcs_bucket_restricted() -> str:
    return os.getenv("GCS_BUCKET_RESTRICTED", "")
