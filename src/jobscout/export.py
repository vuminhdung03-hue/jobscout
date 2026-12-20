"""Write the static website: one self-contained index.html (plus jobs.json) per run.

Everything shown comes from job boards, i.e. untrusted input. The page therefore:
- embeds the data as JSON that can't break out of its <script> element,
- only ever inserts it with textContent (never innerHTML),
- links only http(s) URLs,
- ships a Content-Security-Policy that allows no script but its own (by hash).
"""
from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

_TEMPLATE = Path(__file__).with_name("site_template.html")


def _safe_url(url: str | None) -> str:
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return ""
    return url if parts.scheme in ("http", "https") and parts.netloc else ""


def _json_for_script(data: dict) -> str:
    """JSON that is inert inside <script type="application/json">."""
    raw = json.dumps(data, default=lambda o: o.isoformat() if isinstance(o, datetime) else str(o),
                     ensure_ascii=False, separators=(",", ":"))
    return (raw.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
               .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def _csp_hash(code: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(code.encode()).digest()).decode() + "'"


def _clean(snapshot: dict, generated_at: datetime) -> dict:
    return {**snapshot, "generated_at": generated_at,
            "jobs": [{**j, "url": _safe_url(j.get("url"))} for j in snapshot["jobs"]]}


def render_site(snapshot: dict, generated_at: datetime) -> str:
    snapshot = _clean(snapshot, generated_at)
    template = _TEMPLATE.read_text(encoding="utf-8")
    style = template.split("<style>", 1)[1].split("</style>", 1)[0]
    script = template.split("<script>", 1)[1].split("</script>", 1)[0]
    csp = (f"default-src 'none'; script-src {_csp_hash(script)}; style-src {_csp_hash(style)}; "
           "base-uri 'none'; form-action 'none'")
    return (template.replace("__CSP__", csp)
                    .replace("__DATA__", _json_for_script(snapshot)))


def write_site(snapshot: dict, out_dir: Path, generated_at: datetime) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    index = out_dir / "index.html"
    index.write_text(render_site(snapshot, generated_at), encoding="utf-8")
    (out_dir / "jobs.json").write_text(
        json.dumps(_clean(snapshot, generated_at),
                   default=lambda o: o.isoformat() if isinstance(o, datetime) else str(o),
                   ensure_ascii=False), encoding="utf-8")
    (out_dir / ".nojekyll").write_text("")  # serve files as-is on GitHub Pages
    return index
