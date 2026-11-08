"""Linha de comando: `uv run saneamento agente|sanear|verificar|verificar-sessao|listar|mcp|api`.

Le o `.env` da pasta atual (ou de uma pasta acima): OPENAI_API_KEY, CLAUDE_API_KEY e SANEAMENTO_*.
Variaveis ja definidas no ambiente tem prioridade sobre o `.env`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

from dotenv import find_dotenv, load_dotenv

from src import storage
from src.agent import agente, modelos
from src.pipeline import pipeline
from src.storage import athena


def main(argv: list[str] | None = None) -> int:
    load_dotenv(find_dotenv(usecwd=True))
    p = argparse.ArgumentParser(prog="saneamento", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    ag = sub.add_parser("agente", help="agente (OpenAI ou Claude) que usa as ferramentas MCP")
    ag.add_argument("pedido", help='o que fazer, ex.: "saneie s3://bucket/entrada/base.xlsx"')
    ag.add_argument("--provedor", choices=sorted(modelos.PADRAO),
                    help="openai ou claude (padrao: SANEAMENTO_PROVEDOR ou openai)")
    ag.add_argument("--modelo", help="modelo (padrao: OPENAI_MODEL ou "
                                     f"{modelos.PADRAO['openai']}; CLAUDE_MODEL ou "
                                     f"{modelos.PADRAO['claude']})")
    ag.add_argument("--auditoria", help="pasta ou prefixo dos logs da sessao (padrao: "
                                        "SANEAMENTO_AUDITORIA ou runs/auditoria)")
    ag.add_argument("--max-passos", type=int, default=agente.MAX_PASSOS)

    s = sub.add_parser("sanear", help="saneia a base e grava o resultado (sem LLM)")
    s.add_argument("--entrada", required=True,
                   help="base .xlsx/.csv (local ou s3://) ou tabela athena://banco/tabela")
    s.add_argument("--pdm", required=True,
                   help="PDM .xlsx (local ou s3://) ou athena://banco[/prefixo]")
    s.add_argument("--saida", required=True, help="pasta ou prefixo de saida (local ou s3://)")
    s.add_argument("--banco-athena", help="publica as tabelas do resultado nesse banco do Athena")
    s.add_argument("--max-grupo", type=int, default=pipeline.Config.max_group)
    s.add_argument("--sobrescrever", action="store_true",
                   help="permite gravar numa pasta que ja tem resultado")

    v = sub.add_parser("verificar", help="confere hashes, log de decisoes e antes/depois")
    v.add_argument("--saida", required=True)
    vs = sub.add_parser("verificar-sessao", help="confere a auditoria de uma sessao do agente")
    vs.add_argument("prefixo", help="pasta ou prefixo da sessao, ex.: s3://bucket/auditoria/<id>")
    ls = sub.add_parser("listar", help="lista arquivos (pasta ou s3://) ou tabelas (athena://banco)")
    ls.add_argument("prefixo")
    sub.add_parser("mcp", help="inicia o servidor MCP (stdio)")
    web = sub.add_parser("api", help="inicia a API HTTP para o front (POST /api/saneamentos)")
    web.add_argument("--host", default=os.environ.get("SANEAMENTO_API_HOST", "127.0.0.1"))
    web.add_argument("--porta", type=int,
                     default=int(os.environ.get("SANEAMENTO_API_PORTA", "8000")))
    a = p.parse_args(argv)

    if a.cmd == "agente":
        try:
            out = asyncio.run(agente.executar(a.pedido, provedor=a.provedor, modelo=a.modelo,
                                              auditoria=a.auditoria, max_passos=a.max_passos))
        except ValueError as e:  # provedor desconhecido em SANEAMENTO_PROVEDOR
            print(f"Erro: {e}", file=sys.stderr)
            return 2
        except Exception as e:  # noqa: BLE001 - so chega aqui se a auditoria nao puder ser gravada
            print(f"Erro: a sessao nao comecou porque a auditoria falhou: {e}", file=sys.stderr)
            return 2
        print(out["resposta"])
        print(f"\nSessao {out['sessao']} ({out['status']}). Auditoria: {out['auditoria']}")
        return 0 if out["status"] == "concluido" else 1
    if a.cmd == "mcp":
        from src.server import main as serve

        serve()
        return 0
    if a.cmd == "api":
        from src.api import servir

        servir(a.host, a.porta)
        return 0
    try:
        if a.cmd == "sanear":
            out = pipeline.sanitize(a.entrada, a.pdm, a.saida,
                                    pipeline.Config(max_group=a.max_grupo),
                                    athena_db=a.banco_athena, sobrescrever=a.sobrescrever)
        elif a.cmd == "verificar":
            out = pipeline.verify(a.saida)
        elif a.cmd == "verificar-sessao":
            out = agente.verificar_sessao(a.prefixo)
        elif athena.is_athena(a.prefixo):
            out = athena.list_tables(a.prefixo[len(athena.PREFIX):].strip("/"))
        else:
            out = storage.list_files(a.prefixo)
    except (FileExistsError, FileNotFoundError, PermissionError, ValueError) as e:
        print(f"Erro: {e}", file=sys.stderr)  # erro esperado: mensagem, sem traceback
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if not isinstance(out, dict) or out.get("valido", True) else 1


if __name__ == "__main__":
    sys.exit(main())
