"""Servidor MCP do saneamento (stdio).

O LLM escolhe os enderecos, mas so dentro dos prefixos que o operador liberou em
SANEAMENTO_PREFIXOS (ex.: `athena://materiais,s3://bucket/entrada,s3://bucket/saida,/dados`).
Todas as decisoes de identidade sao da regra 10 da PDM; o LLM so dispara o processo e le o
resultado.
"""

from __future__ import annotations

import os
from typing import Any

from mcp.server.fastmcp import FastMCP

from src import storage
from src.pipeline import pipeline
from src.storage import athena

# o FastMCP ignora FASTMCP_LOG_LEVEL quando log_level nao e passado; padrao: so avisos e erros
mcp = FastMCP("saneamento", log_level=os.environ.get("FASTMCP_LOG_LEVEL", "WARNING"))


def _allowed(*uris: str) -> None:
    prefixes = storage.allowed_prefixes()
    for uri in uris:
        storage.check_allowed(uri, prefixes)


@mcp.tool()
def sanear_arquivo(entrada: str, pdm: str, saida: str,
                   banco_athena: str | None = None) -> dict[str, Any]:
    """Saneia uma base de materiais e grava o resultado.

    entrada: planilha .xlsx ou .csv (caminho local ou s3://bucket/chave) ou tabela do Athena
    (athena://banco/tabela).
    pdm: PDM (padrao de cadastro): planilha .xlsx (local ou s3://) ou tabelas do Athena
    (athena://banco ou athena://banco/prefixo, uma tabela por aba: classes, atributos...).
    saida: pasta ou prefixo onde gravar base_sanitizada.xlsx, log_decisoes.jsonl.gz e
    manifest.json.
    banco_athena: opcional; publica as tabelas saneamento_base_sanitizada,
    saneamento_mapa_codigos e saneamento_revisao nesse banco do Athena (exige saida s3://).
    Devolve o resumo (materiais antes e depois, grupos consolidados, pares para revisao).
    """
    _allowed(entrada, pdm, saida, *([f"{athena.PREFIX}{banco_athena}"] if banco_athena else []))
    return pipeline.sanitize(entrada, pdm, saida, athena_db=banco_athena)


@mcp.tool()
def verificar_saneamento(saida: str) -> dict[str, Any]:
    """Confere os hashes do manifesto e a cadeia do log de decisoes de um saneamento."""
    _allowed(saida)
    return pipeline.verify(saida)


@mcp.tool()
def listar_arquivos(prefixo: str) -> list[str]:
    """Lista os arquivos de uma pasta local ou prefixo s3://."""
    _allowed(prefixo)
    return storage.list_files(prefixo)


@mcp.tool()
def listar_tabelas_athena(banco: str) -> list[str]:
    """Lista as tabelas de um banco do Athena, no formato athena://banco/tabela."""
    _allowed(f"{athena.PREFIX}{banco}")
    return athena.list_tables(banco)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
