"""On-disk archive of raw provider responses (gzip JSON and downloaded files)."""

from __future__ import annotations

import gzip
import json
import os
import re
from pathlib import Path
from typing import Any

_SAFE = re.compile(r"^[A-Za-z0-9._-]+$")


def _safe(part: str) -> str:
    if not _SAFE.fullmatch(part) or part in {".", ".."}:
        raise ValueError(f"unsafe cache path component: {part!r}")
    return part


class RawCache:
    def __init__(self, root: Path) -> None:
        self.root = root

    def _dir(self, kind: str) -> Path:
        d = self.root.joinpath(*(_safe(p) for p in kind.split("/")))
        d.mkdir(parents=True, exist_ok=True)
        return d

    def path(self, kind: str, name: str) -> Path:
        return self._dir(kind) / _safe(name)

    def put_json(self, kind: str, key: str, data: Any) -> Path:
        p = self.path(kind, f"{key}.json.gz")
        tmp = p.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"))
        os.replace(tmp, p)
        return p

    def get_json(self, kind: str, key: str) -> Any | None:
        p = self.path(kind, f"{key}.json.gz")
        if not p.exists():
            return None
        with gzip.open(p, "rt", encoding="utf-8") as f:
            return json.load(f)

    def put_bytes(self, kind: str, name: str, content: bytes) -> Path:
        p = self.path(kind, name)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_bytes(content)
        os.replace(tmp, p)
        return p
