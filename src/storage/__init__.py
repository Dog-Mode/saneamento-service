"""Armazenamento com a mesma interface para disco local e S3.

Um endereco e um caminho local (`data/base.xlsx`) ou uma URI S3 (`s3://bucket/pasta/base.xlsx`);
cada funcao escolhe o backend pelo endereco: `local.py` ou `s3.py`. Tabelas do Athena ficam em
`athena.py`. Aqui tambem fica a lista de enderecos que o operador libera para o LLM.
"""

from __future__ import annotations

import os
from pathlib import Path

from src.storage import local, s3


def _backend(uri: str):
    return s3 if s3.is_s3(uri) else local


def is_s3(uri: str) -> bool:
    return s3.is_s3(uri)


def join(prefix: str, name: str) -> str:
    """`pasta` + `arquivo`, para caminho local ou S3."""
    return _backend(prefix).join(prefix, name)


def read(uri: str) -> bytes:
    return _backend(uri).read(uri)


def exists(uri: str) -> bool:
    return _backend(uri).exists(uri)


def write(uri: str, data: bytes) -> None:
    _backend(uri).write(uri, data)


def create(uri: str, data: bytes) -> None:
    _backend(uri).create(uri, data)


def list_files(prefix: str) -> list[str]:
    return _backend(prefix).list_files(prefix)


def check_allowed(uri: str, allowed: list[str]) -> None:
    """Garante que o endereco esta dentro de um dos prefixos permitidos pelo operador.

    Vale para caminhos locais, `s3://bucket/prefixo` e `athena://banco` (ou `athena://banco/tabela`).
    """
    if "://" in uri:
        if any("://" in p and (uri == p.rstrip("/") or uri.startswith(p.rstrip("/") + "/"))
               for p in allowed):
            return
    else:
        target = Path(uri).resolve()
        for p in allowed:
            if "://" not in p and (target == Path(p).resolve()
                                   or Path(p).resolve() in target.parents):
                return
    raise PermissionError(f"Endereco fora dos prefixos permitidos: {uri}")


def allowed_prefixes() -> list[str]:
    """Prefixos de SANEAMENTO_PREFIXOS (separados por virgula). Padrao: pasta atual."""
    raw = os.environ.get("SANEAMENTO_PREFIXOS", "")
    return [p.strip() for p in raw.split(",") if p.strip()] or [str(Path.cwd())]


def read_version(uri: str) -> tuple[bytes | None, str | None]:
    return _backend(uri).read_version(uri)


def replace(uri: str, data: bytes, etag: str | None) -> None:
    _backend(uri).replace(uri, data, etag)


def latest(prefix: str) -> list[str]:
    return _backend(prefix).latest(prefix)
