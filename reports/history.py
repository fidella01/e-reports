"""
history.py - keeps every file you add, so you only add each day once.

Files are stored in a folder called 'history' next to this file, with a small
index.json that remembers what was added and when. Back that folder up!
"""
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path

HISTORY_DIR = Path(__file__).resolve().parent / "history"


def _index_path():
    return HISTORY_DIR / "index.json"


def _read_index():
    """Read the index, and re-add any file found in the folder that the index does not know
    (so a damaged index, or files copied in by hand, never hide your history)."""
    try:
        ix = json.loads(_index_path().read_text(encoding="utf-8"))
        if not isinstance(ix, dict):
            ix = {}
    except Exception:
        ix = {}
    if HISTORY_DIR.exists():
        for p in HISTORY_DIR.iterdir():
            if p.is_file() and p.name not in ix and p.suffix not in (".json", ".tmp"):
                ix[p.name] = {"hash": sha(p.read_bytes()),
                              "added": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds")}
    return ix


def _write_index(ix):
    HISTORY_DIR.mkdir(exist_ok=True)
    tmp = _index_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(ix, indent=1), encoding="utf-8")
    tmp.replace(_index_path())


def _safe(name):
    return re.sub(r'[<>:"/\\|?*]', "_", Path(name).name).strip()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def add_file(name, data):
    """Save a file. Returns 'added', 'updated' (same name, new content),
    'unchanged' (already saved) or 'duplicate:<other name>' (same content, other name)."""
    ix, name, h = _read_index(), _safe(name), sha(data)
    if name in ix and ix[name]["hash"] == h:
        return "unchanged"
    for other, meta in ix.items():
        if meta["hash"] == h and other != name:
            return f"duplicate:{other}"
    status = "updated" if name in ix else "added"
    HISTORY_DIR.mkdir(exist_ok=True)
    (HISTORY_DIR / name).write_bytes(data)
    ix[name] = {"hash": h, "added": datetime.now().isoformat(timespec="seconds")}
    _write_index(ix)
    return status


def list_files():
    """Saved files, oldest added first: [{'name', 'hash', 'added'}]. Files missing on disk are ignored."""
    ix = _read_index()
    rows = [{"name": n, "hash": m["hash"], "added": m["added"]}
            for n, m in ix.items() if (HISTORY_DIR / n).exists()]
    return sorted(rows, key=lambda r: (r["added"], r["name"]))


def read_file(name):
    return (HISTORY_DIR / _safe(name)).read_bytes()


def read_many(names):
    return [(n, read_file(n)) for n in names]


def remove(names):
    ix = _read_index()
    for n in names:
        ix.pop(n, None)
        try:
            (HISTORY_DIR / _safe(n)).unlink()
        except FileNotFoundError:
            pass
    _write_index(ix)
