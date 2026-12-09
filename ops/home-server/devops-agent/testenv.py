"""Shared test environment: import first in every test module.

The modules under test read their paths from the environment once, at import time, and a test
run imports each module once. So all test modules must agree on one temporary root, laid out like
the server (/etc/home-server-devops -> etc, /var/lib/home-server-devops -> var, ...).
"""
import os
import tempfile
from pathlib import Path

ROOT = Path(os.environ.setdefault("DEVOPS_TEST_ROOT", tempfile.mkdtemp(prefix="devops-test-")))
LAYOUT = {
    "OPS_ETC": "etc", "ELEV_ETC": "etc", "CHAT_CONFIG": "etc/chat.json", "DEVOPS_STAGE": "etc/stage",
    "OPS_VAR": "var", "DEVOPS_VAR": "var",
    "OPS_LOG": "log", "CHAT_AUDIT": "log/chat.log", "DEVOPS_INCIDENTS": "incidents",
    "OPS_BACKUPS": "bk", "OPS_LOCK": "lock", "OPS_OPT": "opt", "OPS_PROPOSALS": "prop",
    "CHAT_SPOOL": "spool", "CHAT_STATE": "state", "ELEV_GRANTS": "grants", "ELEV_SPOOL": "aspool",
    "DEVOPS_NOTEBOOK": "agent/notebook", "CURATOR_ETC": "etc", "CLAUDE_AUTH_ETC": "etc", "CURATOR_VAR": "curvar", "CURATOR_DESK": "curagent/desk", "CURATOR_LOG": "log/curator.log",
}
os.environ.setdefault("MARVIN_QUIET_HOURS", "off")  # tests must not depend on the wall clock; test_attention sets hours itself
for key, rel in LAYOUT.items():
    os.environ.setdefault(key, str(ROOT / rel))
for rel in ("etc", "var", "log", "incidents", "spool/inbox", "spool/outbox", "spool/tmp", "state", "grants",
            "aspool/pending", "aspool/decisions", "aspool/tmp"):
    (ROOT / rel).mkdir(parents=True, exist_ok=True)
