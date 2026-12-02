"""Every browser script parses (web/*.js and the inline scripts of web/*.html): a syntax error in one
of them silently breaks whole screens. Needs Node.js; skipped where it isn't installed."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parent.parent / "web"
NODE = shutil.which("node")


def scripts():
    for f in sorted(WEB.glob("*.js")):
        yield f.name, f.read_text()
    for f in sorted(WEB.glob("*.html")):
        for i, m in enumerate(re.finditer(r"<script>(.*?)</script>", f.read_text(), re.S)):
            yield f"{f.name} inline #{i + 1}", m.group(1)


@pytest.mark.skipif(not NODE, reason="Node.js is not installed")
@pytest.mark.parametrize("name,src", list(scripts()), ids=[n for n, _ in scripts()])
def test_script_parses(name, src):
    r = subprocess.run([NODE, "-e", "new Function(require('fs').readFileSync(0, 'utf8'))"], input=src, capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, f"{name}: {r.stderr.strip().splitlines()[-1] if r.stderr.strip() else r.stderr}"
