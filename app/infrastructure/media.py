"""Снимки на диске (D-109): MediaStore поверх папки MEDIA_DIR."""
from __future__ import annotations

import os
from pathlib import Path


class DiskMedia:
    """Пути — от корня; `..` и абсолютные отвергаются: путь приходит из БД, но не доверяем."""

    def __init__(self, root: str) -> None:
        self._root = Path(root).resolve()

    def _at(self, path: str) -> Path:
        full = (self._root / path).resolve()
        if not full.is_relative_to(self._root):
            raise ValueError(f"путь вне хранилища: {path!r}")
        return full

    def write(self, path: str, data: bytes) -> None:
        full = self._at(path)
        full.parent.mkdir(parents=True, exist_ok=True)
        tmp = full.with_suffix(full.suffix + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, full)  # целиком или никак: оборванный файл не отдаётся

    def read(self, path: str) -> bytes | None:
        try:
            return self._at(path).read_bytes()
        except FileNotFoundError:
            return None

    def remove(self, path: str) -> None:
        self._at(path).unlink(missing_ok=True)
