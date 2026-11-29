"""Object store for original files, addressed by SHA-256 (DESIGN.md section 4).

    put(data, classification)  -> {"sha256", "size", "uri", "restricted"}
    get(sha256)                -> bytes
    exists(sha256)             -> bool

Layout: `sha256/<first two hex chars>/<hash>`. The same bytes are stored once. CUI and
ITAR / export-controlled files go to a separate restricted location (its own GCS bucket with
tighter IAM; a separate folder on local disk). If a file already stored is later classified
higher, it is moved to the restricted location.

Two backends with the same interface, chosen by STORAGE_BACKEND:

* local  files under STORAGE_DIR (development, tests, single-VM demos)
* gcs    Google Cloud Storage: GCS_BUCKET and GCS_BUCKET_RESTRICTED (uniform access,
         optional CMEK and object retention are set on the buckets, see docs/DEPLOY_GCP.md)

Named objects (put_named / get_named / list_named) hold things that are not documents, such as
the daily audit anchors. A named object written with retention=True cannot be overwritten.
"""
import hashlib
import stat
from functools import lru_cache
from pathlib import Path
from typing import Optional

from . import config

RESTRICTED = {"CUI", "ITAR"}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def key_for(digest: str) -> str:
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("not a sha256 hex digest")
    return f"sha256/{digest[:2]}/{digest}"


def is_restricted(classification: Optional[str]) -> bool:
    return (classification or "") in RESTRICTED


class LocalStore:
    name = "local"

    def __init__(self, root: str):
        self.root = Path(root)

    def _path(self, digest: str, restricted: bool) -> Path:
        return self.root / ("restricted" if restricted else "standard") / key_for(digest)

    def uri(self, digest: str, restricted: bool) -> str:
        return "file://" + str(self._path(digest, restricted))

    def _where(self, digest: str) -> Optional[bool]:
        for r in (True, False):
            if self._path(digest, r).exists():
                return r
        return None

    def put(self, data: bytes, classification: Optional[str] = None) -> dict:
        digest, restricted = sha256(data), is_restricted(classification)
        cur = self._where(digest)
        target = self._path(digest, restricted or bool(cur))
        if cur is None or (restricted and cur is False):
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(target)
            if cur is False and restricted:          # raised to CUI/ITAR: move out of the standard area
                self._path(digest, False).unlink(missing_ok=True)
        restricted = restricted or bool(cur)
        return {"sha256": digest, "size": len(data), "uri": self.uri(digest, restricted), "restricted": restricted,
                "backend": self.name}

    def get(self, digest: str) -> bytes:
        where = self._where(digest)
        if where is None:
            raise KeyError(digest)
        return self._path(digest, where).read_bytes()

    def exists(self, digest: str) -> bool:
        return self._where(digest) is not None

    # named objects
    def _named(self, name: str) -> Path:
        if ".." in Path(name).parts or name.startswith("/"):
            raise ValueError("bad object name")
        return self.root / "named" / name

    def put_named(self, name: str, data: bytes, retention: bool = False) -> None:
        p = self._named(name)
        if p.exists() and not (p.stat().st_mode & stat.S_IWUSR):   # mode bits, so it holds for root too
            raise PermissionError(f"{name} is under retention and cannot be overwritten")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        if retention:
            p.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)

    def get_named(self, name: str) -> bytes:
        return self._named(name).read_bytes()

    def exists_named(self, name: str) -> bool:
        return self._named(name).exists()

    def list_named(self, prefix: str) -> list[str]:
        base = self.root / "named"
        if not base.exists():
            return []
        return sorted(str(p.relative_to(base)) for p in base.rglob("*") if p.is_file() and str(p.relative_to(base)).startswith(prefix))


class GcsStore:
    name = "gcs"

    def __init__(self, bucket: str, restricted_bucket: str):
        from google.cloud import storage as gcs   # only needed when this backend is used
        if not bucket:
            raise RuntimeError("STORAGE_BACKEND=gcs needs GCS_BUCKET")
        self.client = gcs.Client()
        self.bucket = self.client.bucket(bucket)
        # without a restricted bucket, CUI/ITAR files are refused rather than mixed in
        self.restricted = self.client.bucket(restricted_bucket) if restricted_bucket else None

    def _bucket(self, restricted: bool):
        if restricted and self.restricted is None:
            raise RuntimeError("CUI/ITAR files need GCS_BUCKET_RESTRICTED (a separate bucket with tighter IAM)")
        return self.restricted if restricted else self.bucket

    def uri(self, digest: str, restricted: bool) -> str:
        return f"gs://{self._bucket(restricted).name}/{key_for(digest)}"

    def _where(self, digest: str) -> Optional[bool]:
        if self.restricted is not None and self.restricted.blob(key_for(digest)).exists():
            return True
        if self.bucket.blob(key_for(digest)).exists():
            return False
        return None

    def put(self, data: bytes, classification: Optional[str] = None) -> dict:
        digest, restricted = sha256(data), is_restricted(classification)
        cur = self._where(digest)
        if cur is None or (restricted and cur is False):
            blob = self._bucket(restricted).blob(key_for(digest))
            if not blob.exists():
                blob.upload_from_string(data, if_generation_match=0)
            if cur is False and restricted:
                self.bucket.blob(key_for(digest)).delete()
        restricted = restricted or bool(cur)
        return {"sha256": digest, "size": len(data), "uri": self.uri(digest, restricted), "restricted": restricted,
                "backend": self.name}

    def get(self, digest: str) -> bytes:
        where = self._where(digest)
        if where is None:
            raise KeyError(digest)
        return self._bucket(where).blob(key_for(digest)).download_as_bytes()

    def exists(self, digest: str) -> bool:
        return self._where(digest) is not None

    def put_named(self, name: str, data: bytes, retention: bool = False) -> None:
        blob = self.bucket.blob(name)
        # retention: never overwrite (the bucket's retention policy also locks the object)
        blob.upload_from_string(data, if_generation_match=0 if retention else None)

    def get_named(self, name: str) -> bytes:
        return self.bucket.blob(name).download_as_bytes()

    def exists_named(self, name: str) -> bool:
        return self.bucket.blob(name).exists()

    def list_named(self, prefix: str) -> list[str]:
        return sorted(b.name for b in self.client.list_blobs(self.bucket, prefix=prefix))


@lru_cache
def _backend(kind: str, root: str, bucket: str, restricted: str):
    if kind == "gcs":
        return GcsStore(bucket, restricted)
    if kind == "local":
        return LocalStore(root)
    raise RuntimeError(f"Unknown STORAGE_BACKEND {kind!r} (local or gcs)")


def backend():
    """The configured store (re-read from the environment, so tests can point it at a temp folder)."""
    return _backend(config.storage_backend(), config.storage_dir(), config.gcs_bucket(), config.gcs_bucket_restricted())


def put(data: bytes, classification: Optional[str] = None) -> dict:
    return backend().put(data, classification)


def get(digest: str) -> bytes:
    return backend().get(digest)


def exists(digest: str) -> bool:
    return backend().exists(digest)
