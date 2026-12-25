"""Registries: YAML entries checked against JSON schemas. The files are the source of truth; SQLite keeps the history.

An entry that fails its schema is never handed to an agent. An agent record inherits from its `base` and changes
only what differs. Rules that must hold for everyone are not in agent records at all: they are in policy.py.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
from contextlib import contextmanager, nullcontext
from pathlib import Path

import jsonschema
import yaml

FOLDERS = {"agent": "agents", "owner": "owner", "product": "products"}


Loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)  # the same safe parser in C, about ten times faster
Dumper = getattr(yaml, "CSafeDumper", yaml.SafeDumper)


class RegistryError(ValueError):
    pass


def merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


class Registry:
    def __init__(self, root: str | Path, store=None, now=lambda: ""):
        self.root, self.store, self.now = Path(root), store, now
        self._cache: dict[Path, tuple[tuple, dict]] = {}
        self._lock = threading.RLock()
        self.schemas = {k: json.loads((self.root / "schemas" / f"{k}.json").read_text()) for k in FOLDERS}

    def _path(self, kind: str, id_: str) -> Path:
        path = self.root / FOLDERS[kind] / f"{id_}.yaml"
        if path.parent != self.root / FOLDERS[kind] or not path.exists():
            raise RegistryError(f"no {kind} entry {id_!r}")
        return path

    def _raw(self, kind: str, id_: str) -> dict:
        path = self._path(kind, id_)
        st = path.stat()
        stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
        with self._lock:
            hit = self._cache.get(path)
            if hit and hit[0] == stamp:
                return copy.deepcopy(hit[1])
            body = yaml.load(path.read_text(), Loader)
            self._cache[path] = (stamp, body)
            return copy.deepcopy(body)

    def get(self, kind: str, id_: str) -> dict:
        """The live entry, read from the file each time it changed. There is no second copy of a price or a rule."""
        body = self._raw(kind, id_)
        if kind == "agent":
            seen = [id_]
            while body.get("base"):
                parent = body.pop("base")
                if parent in seen:
                    raise RegistryError(f"agent {id_}: inheritance loop {seen + [parent]}")
                seen.append(parent)
                body = merge(self._raw("agent", parent), body)
            if not self._raw("agent", id_).get("abstract"):
                body.pop("abstract", None)  # the parent's flag, not this record's
        self.check(kind, body)
        if body["id"] != id_:
            raise RegistryError(f"{kind} file {id_}.yaml holds id {body['id']!r}")
        self._record(kind, body)
        return body

    def check(self, kind: str, body: dict) -> None:
        errors = sorted(jsonschema.Draft202012Validator(self.schemas[kind]).iter_errors(body), key=str)
        if errors:
            where = "/".join(map(str, errors[0].absolute_path)) or "(top)"
            raise RegistryError(f"{kind} entry {body.get('id')!r} fails its schema at {where}: {errors[0].message}")

    def ids(self, kind: str) -> list[str]:
        out = []
        for p in sorted((self.root / FOLDERS[kind]).glob("*.yaml")):
            if not self._raw(kind, p.stem).get("abstract"):
                out.append(p.stem)
        return out

    def all(self, kind: str) -> list[dict]:
        return [self.get(kind, i) for i in self.ids(kind)]

    def owner(self) -> dict:
        ids = self.ids("owner")
        if len(ids) != 1:
            raise RegistryError(f"expected one owner entry, found {ids}")
        return self.get("owner", ids[0])

    @contextmanager
    def changing(self):
        """Read an entry and write it back with nobody in between. The database lock comes first, as in every tool that runs in a
        transaction: taken the other way round, two threads could wait for each other for ever."""
        with self.store.tx() if self.store else nullcontext(), self._lock:
            yield

    def update(self, kind: str, id_: str, patch: dict, by: str, why: str) -> dict:
        """Writes a new version: schema checked first, then replaced in one step, with who and why in its lineage."""
        with self.changing():
            body = merge(self._raw(kind, id_), patch)
            body["version"] = self._raw(kind, id_)["version"] + 1
            body.setdefault("lineage", []).append(
                {"version": body["version"], "by": by, "why": why, "at": self.now() or "unknown"})
            if kind != "agent":
                self.check(kind, body)
            path = self._path(kind, id_)
            old, tmp = path.read_text(), path.with_suffix(".tmp")
            tmp.write_text(yaml.dump(body, Dumper=Dumper, sort_keys=False, allow_unicode=True))
            os.replace(tmp, path)
            try:
                return self.get(kind, id_)
            except RegistryError:
                path.write_text(old)
                raise

    def _record(self, kind: str, body: dict) -> None:
        if self.store is None:
            return
        text = json.dumps(body, sort_keys=True, ensure_ascii=False, default=str)
        self.store.insert("registry_versions", _ignore=True, kind=kind, id=body["id"], version=body["version"],
                          hash=hashlib.sha256(text.encode()).hexdigest()[:16], body=text, at=self.now())
