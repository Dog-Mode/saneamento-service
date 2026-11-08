"""Testes com os arquivos reais de data/. Ficam fora do `uv run pytest` padrao:

    uv run pytest -m dados     # saneamento da base real (sem LLM), cerca de 1 a 3 minutos
    uv run pytest -m openai    # agente com a chave OPENAI_API_KEY do .env (tem custo)
    uv run pytest -m claude    # agente com a chave CLAUDE_API_KEY do .env (tem custo)
"""

from __future__ import annotations

import asyncio
import gzip
import json
import os
from pathlib import Path

import pytest
from dotenv import load_dotenv

from src.agent import agente
from src.pipeline import pipeline

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
BASE = DATA / "01_base_materiais.xlsx"
PDM = DATA / "03_padrao_cadastro_PDM.xlsx"
# resultado esperado da base real (validado contra a versao anterior, codigo a codigo)
ORIGINAIS, SANITIZADOS, GRUPOS = 23554, 21129, 1803

pytestmark = pytest.mark.skipif(not (BASE.exists() and PDM.exists()),
                                reason="arquivos de data/ ausentes")


@pytest.mark.dados
def test_saneia_base_real(tmp_path):
    res = pipeline.sanitize(str(BASE), str(PDM), str(tmp_path / "saida"))
    assert (res["materiais_originais"], res["materiais_sanitizados"],
            res["grupos_consolidados"]) == (ORIGINAIS, SANITIZADOS, GRUPOS)
    assert res["codigos_absorvidos"] == ORIGINAIS - SANITIZADOS
    check = pipeline.verify(str(tmp_path / "saida"))
    assert check["valido"], check["problemas"]
    changes = [json.loads(x) for x in gzip.decompress(
        (tmp_path / "saida" / "antes_depois.jsonl.gz").read_bytes()).decode().splitlines()]
    consolidated = [c for c in changes if c["situacao"] == "CONSOLIDADO"]
    assert len(consolidated) == GRUPOS
    assert all(len(c["antes"]) > 1 and c["decisoes_mesmo"] for c in consolidated)


def _agente_real(provedor, chave, tmp_path, monkeypatch):
    """Pedido vago com a base real: o modelo precisa escolher a base certa entre os 3 arquivos."""
    load_dotenv(ROOT / ".env")
    if not os.environ.get(chave):
        pytest.skip(f"{chave} ausente no .env")
    saida_base = tmp_path / "saida"
    monkeypatch.setenv("SANEAMENTO_PREFIXOS", f"{DATA},{saida_base}")
    monkeypatch.setenv("SANEAMENTO_PDM", str(PDM))
    monkeypatch.setenv("SANEAMENTO_SAIDA", str(saida_base))
    monkeypatch.delenv("SANEAMENTO_BANCO_ATHENA", raising=False)

    out = asyncio.run(agente.executar(
        f"Saneie a base de materiais que está na pasta {DATA}.", provedor=provedor,
        auditoria=str(tmp_path / "auditoria")))

    assert out["status"] == "concluido", out["resposta"]
    (san,) = out["saneamentos"]  # uma unica chamada de saneamento
    assert san["verificacao"]["valido"]
    assert san["antes"]["entrada"]["uri"] == str(BASE)  # escolheu a base, nao a PDM nem os pedidos
    assert san["depois"]["materiais"] == SANITIZADOS
    assert san["depois"]["saida"] == str(saida_base / out["sessao"])  # pasta nova da sessao
    assert "21.129" in out["resposta"] or "21129" in out["resposta"]
    assert agente.verificar_sessao(out["auditoria"])["valido"]


@pytest.mark.openai
def test_agente_real_com_openai(tmp_path, monkeypatch):
    _agente_real("openai", "OPENAI_API_KEY", tmp_path, monkeypatch)


@pytest.mark.claude
def test_agente_real_com_claude(tmp_path, monkeypatch):
    _agente_real("claude", "CLAUDE_API_KEY", tmp_path, monkeypatch)
