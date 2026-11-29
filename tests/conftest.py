"""Tests run with sign-in switched off unless a test switches it on (see test_auth.py), on an
in-memory MongoDB (mongomock), with AI off and files stored in a temporary folder."""
import os
import tempfile

os.environ.setdefault("AUTH_ENABLED", "false")
os.environ.setdefault("MONGO_URI", "mongomock://")
os.environ.setdefault("AI_ENABLED", "false")
os.environ.setdefault("AUDIT_ANCHOR_ENABLED", "false")
os.environ.setdefault("STORAGE_BACKEND", "local")
os.environ.setdefault("STORAGE_DIR", tempfile.mkdtemp(prefix="pioneer-test-storage-"))
