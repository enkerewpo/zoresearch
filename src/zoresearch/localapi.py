"""Writes to the Zotero library through Zotero's own local Web API.

Zotero 10 serves the api.zotero.org v3 API on ``localhost:23119/api/``. Reads
need nothing; writes need a local API key, which Zotero hands out after the
user approves a dialog in the app (POST /api/local/authorize). We keep that key,
together with the server ID it belongs to, in ``~/.zoresearch/local-api.json``.

Edits fetch the current object first and send its version back in
``If-Unmodified-Since-Version``, so a change made in the Zotero window between
our read and our write is never overwritten.
"""
from __future__ import annotations

import json
import os

import httpx

from .config import USER_CONFIG
from .paths import ZOTERO_LOCAL_API

KEY_FILE = USER_CONFIG.parent / "local-api.json"
APP_NAME = "zoresearch"
BASE = f"{ZOTERO_LOCAL_API}/api/users/0"


class LocalAPIError(RuntimeError):
    pass


def _client(timeout: float = 30) -> httpx.Client:
    # trust_env=False: a system HTTP proxy must not see localhost traffic.
    return httpx.Client(timeout=timeout, trust_env=False, headers={"Zotero-API-Version": "3"})


def server_id() -> str:
    with _client(5) as c:
        r = c.get(f"{ZOTERO_LOCAL_API}/api/")
    if r.status_code == 403:
        raise LocalAPIError("Zotero's local API is off: Settings > Advanced > Allow other applications to communicate with Zotero")
    sid = r.headers.get("Zotero-Server-ID")
    if not sid:
        raise LocalAPIError("Zotero did not report a server ID; Zotero 10 or newer is required for writes")
    return sid


def _load_key(sid: str) -> str | None:
    if not KEY_FILE.exists():
        return None
    saved = json.loads(KEY_FILE.read_text())
    return saved.get("key") if saved.get("server_id") == sid else None


def authorize(sid: str) -> str:
    """Ask Zotero for a write key. Blocks until the user answers the dialog in Zotero."""
    with _client(600) as c:
        r = c.post(f"{ZOTERO_LOCAL_API}/api/local/authorize", json={"appName": APP_NAME},
                   headers={"Zotero-Server-ID": sid})
    if r.status_code == 403:
        raise LocalAPIError("write access denied in Zotero")
    if r.status_code != 200:
        raise LocalAPIError(f"authorize failed: {r.status_code} {r.text.strip()}")
    body = r.json()
    if body.get("remember"):
        KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        KEY_FILE.write_text(json.dumps({"server_id": sid, "key": body["key"]}))
        os.chmod(KEY_FILE, 0o600)
    return body["key"]


class Library:
    """The local user's library. One instance per command."""

    def __init__(self) -> None:
        self.sid = server_id()
        self._key = _load_key(self.sid)

    def _write(self, method: str, path: str, *, version: int | None = None, body=None) -> httpx.Response:
        for attempt in range(2):
            if not self._key:
                self._key = authorize(self.sid)
            headers = {"Zotero-Server-ID": self.sid, "Zotero-API-Key": self._key}
            if version is not None:
                headers["If-Unmodified-Since-Version"] = str(version)
            with _client() as c:
                r = c.request(method, f"{BASE}{path}", headers=headers, json=body)
            # A one-time ("Allow") key is spent after one write; a revoked key
            # also gives 401. Either way, ask again once.
            if r.status_code == 401 and attempt == 0:
                self._key = None
                continue
            break
        if r.status_code == 412:
            raise LocalAPIError(f"{path} changed in Zotero while we were editing it; run the command again")
        if r.status_code >= 400:
            raise LocalAPIError(f"{method} {path}: {r.status_code} {r.text.strip()}")
        return r

    def _get(self, path: str, **params) -> httpx.Response:
        with _client() as c:
            r = c.get(f"{BASE}{path}", params={"format": "json", **params})
        if r.status_code == 404:
            raise LocalAPIError(f"not found: {path}")
        r.raise_for_status()
        return r

    # ---- objects ---------------------------------------------------------

    def item(self, key: str) -> dict:
        return self._get(f"/items/{key}").json()

    def patch_item(self, item: dict, changes: dict) -> None:
        self._write("PATCH", f"/items/{item['key']}", version=item["version"], body=changes)

    def collections(self) -> list[dict]:
        out: list[dict] = []
        while True:
            r = self._get("/collections", start=len(out), limit=100)
            batch = r.json()
            out += batch
            if not batch or len(out) >= int(r.headers.get("Total-Results", len(out))):
                return out

    def create_collection(self, name: str, parent: str | None = None) -> str:
        data = {"name": name, "parentCollection": parent or False}
        r = self._write("POST", "/collections", body=[data])
        res = r.json()
        if res.get("failed"):
            raise LocalAPIError(f"create collection failed: {res['failed']}")
        return res["success"]["0"]


# ---- name resolution -------------------------------------------------------


def collection_paths(cols: list[dict]) -> dict[str, str]:
    """key -> "parent/child" path, so same-named collections can be told apart."""
    by_key = {c["key"]: c["data"] for c in cols}

    def path(key: str) -> str:
        d = by_key[key]
        parent = d.get("parentCollection")
        return f"{path(parent)}/{d['name']}" if parent and parent in by_key else d["name"]

    return {k: path(k) for k in by_key}


def resolve_collection(cols: list[dict], ref: str) -> str:
    """Accept a collection key, a name, or a "parent/child" path."""
    paths = collection_paths(cols)
    if ref in paths:
        return ref
    hits = [k for k, p in paths.items() if p == ref] or [k for k, p in paths.items() if p.rsplit("/", 1)[-1] == ref]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise LocalAPIError(f"no collection named {ref!r}")
    raise LocalAPIError(f"{ref!r} is ambiguous: " + ", ".join(sorted(paths[k] for k in hits)))
