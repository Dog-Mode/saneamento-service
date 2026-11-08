"""Arquivos no disco local, com a mesma interface de `s3.py`."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


def join(prefix: str, name: str) -> str:
    return str(Path(prefix) / name)


def read(path: str) -> bytes:
    return Path(path).read_bytes()


def exists(path: str) -> bool:
    return Path(path).exists()


def write(path: str, data: bytes) -> None:
    """Grava de forma atomica: escreve num temporario e renomeia, nunca deixa arquivo pela metade."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)


def list_files(prefix: str) -> list[str]:
    """Arquivos de uma pasta (recursivo) ou o proprio arquivo; vazio se nao existir."""
    root = Path(prefix)
    if root.is_file():
        return [str(root)]
    if not root.is_dir():
        return []
    return sorted(str(p) for p in root.rglob("*") if p.is_file())


def create(path: str, data: bytes) -> None:
    """Publica um arquivo completo sem substituir uma reserva existente."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.link(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
