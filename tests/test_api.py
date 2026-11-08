"""API HTTP do front: enviar arquivos, apertar "Sanitizar", acompanhar e baixar o resultado.

No modo agente, o agente e o servidor MCP rodam de verdade (subprocesso); so o LLM e simulado.
"""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient
from test_agente import FakeOpenAI, resposta
from test_saneamento import check_result, sheets

from src import api

CABECALHOS = {"X-Internal-Token": "teste", "X-User-Id": "analista",
              "X-User-Role": "cadastrista"}


@pytest.fixture
def ambiente(files, monkeypatch):
    monkeypatch.setenv("INTERNAL_SERVICE_TOKEN", "teste")
    monkeypatch.setenv("SANEAMENTO_ENVIO_ARQUIVOS", "1")
    monkeypatch.setenv("SANEAMENTO_PREFIXOS", str(files))
    monkeypatch.setenv("SANEAMENTO_SAIDA", str(files / "saida"))
    monkeypatch.setenv("SANEAMENTO_UPLOADS", str(files / "uploads"))
    monkeypatch.setenv("SANEAMENTO_AUDITORIA", str(files / "auditoria"))
    monkeypatch.delenv("SANEAMENTO_PDM", raising=False)
    monkeypatch.delenv("SANEAMENTO_PROVEDOR", raising=False)
    return files


def esperar(c: TestClient, id_: str, segundos: float = 120) -> dict:
    """Consulta a situacao como o front faria, ate o saneamento terminar."""
    fim = time.monotonic() + segundos
    while time.monotonic() < fim:
        r = c.get(f"/api/saneamentos/{id_}").json()
        if r["status"] in api.FINAIS:
            return r
        time.sleep(0.2)
    raise AssertionError(f"saneamento {id_} nao terminou: {r['status']}")


def enviar(c: TestClient, caminho) -> str:
    with open(caminho, "rb") as f:
        r = c.post("/api/arquivos", files={"arquivo": (caminho.name, f)})
    assert r.status_code == 201, r.text
    return r.json()["caminho"]


def test_saude(ambiente, monkeypatch):
    monkeypatch.setenv("SANEAMENTO_PROVEDOR", "claude")
    monkeypatch.delenv("CLAUDE_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with TestClient(api.criar_app(), headers=CABECALHOS) as c:
        r = c.get("/api/saude").json()
    assert r["status"] == "ok" and r["provedor_padrao"] == "claude"
    assert r["chave_configurada"] is False
    assert r["prefixos_permitidos"] == [str(ambiente)]


def test_botao_sanitizar_modo_direto(ambiente):
    with TestClient(api.criar_app(), headers=CABECALHOS) as c:
        base, pdm = enviar(c, ambiente / "base.xlsx"), enviar(c, ambiente / "pdm.xlsx")
        assert base.startswith(str(ambiente / "uploads")) and base.endswith("base.xlsx")
        r = c.post("/api/saneamentos", json={"entrada": base, "pdm": pdm, "modo": "direto"})
        assert r.status_code == 202 and r.json()["status"] in ("na_fila", "executando")
        out = esperar(c, r.json()["id"])
        assert out["status"] == "concluido", out
        (san,) = out["saneamentos"]
        assert san["antes"]["materiais"] == 6 and san["depois"]["materiais"] == 5
        assert san["verificacao"]["valido"] and "6 -> 5 materiais" in out["resposta"]
        assert {a["nome"] for a in out["arquivos"]} == set(api.pipeline.OUTPUTS)
        xlsx = c.get(out["arquivos"][1]["url"])
        assert xlsx.headers["content-type"].startswith("application/vnd.openxmlformats")
        check_result(sheets(xlsx.content))
        assert c.get(f"/api/saneamentos/{out['id']}/eventos").json() == []  # sem agente
        assert [e["id"] for e in c.get("/api/saneamentos").json()] == [out["id"]]


def test_botao_sanitizar_com_agente(ambiente):
    saida = str(ambiente / "saida" / "agente")
    fake = FakeOpenAI([
        resposta(None, ("listar_arquivos", {"prefixo": str(ambiente / "uploads"),
                                            "justificativa": "achar a base enviada"})),
        resposta(None, ("sanear_arquivo", {"entrada": "BASE", "pdm": "PDM", "saida": saida,
                                           "justificativa": "sanear a base enviada"})),
        resposta("Concluído: 6 → 5 materiais."),
    ])
    with TestClient(api.criar_app(cliente=fake), headers=CABECALHOS) as c:
        base, pdm = enviar(c, ambiente / "base.xlsx"), enviar(c, ambiente / "pdm.xlsx")
        args = fake.roteiro[1].choices[0].message.tool_calls[0].function
        args.arguments = args.arguments.replace("BASE", base).replace("PDM", pdm)
        r = c.post("/api/saneamentos", json={"entrada": base, "pdm": pdm})
        id_ = r.json()["id"]
        assert r.json()["pedido"] == f"Saneie a base de materiais {base} usando a PDM {pdm}."
        out = esperar(c, id_)
        assert out["status"] == "concluido" and out["resposta"].startswith("Concluído")
        assert out["auditoria"] == str(ambiente / "auditoria" / id_)  # id = sessao do agente
        assert out["saneamentos"][0]["depois"]["materiais"] == 5
        ev = c.get(f"/api/saneamentos/{id_}/eventos").json()
        assert [e["tipo"] for e in ev] == ["inicio", "ferramentas_mcp", "modelo", "ferramenta",
                                           "modelo", "ferramenta", "verificacao_automatica",
                                           "modelo", "fim"]
        assert ev[5]["ferramenta"] == "sanear_arquivo" and ev[5]["depois"]["materiais"] == 5
        assert all(e["ts"] and "prompt_sistema" not in e for e in ev)
        assert c.get(f"/api/saneamentos/{id_}/arquivos/log_decisoes.jsonl.gz").status_code == 200
    # outro processo do servidor (ou depois de reiniciar): le a sessao gravada na auditoria
    with TestClient(api.criar_app(), headers=CABECALHOS) as c:
        depois = c.get(f"/api/saneamentos/{id_}").json()
        assert depois["status"] == "concluido" and len(depois["arquivos"]) == len(api.pipeline.OUTPUTS)
        check_result(sheets(c.get(f"/api/saneamentos/{id_}/arquivos/base_sanitizada.xlsx")
                            .content))


def test_validacoes(ambiente, monkeypatch, tmp_path_factory):
    with TestClient(api.criar_app(), headers=CABECALHOS) as c:
        assert c.post("/api/saneamentos", json={}).status_code == 422
        assert c.post("/api/saneamentos", json={"pedido": "x", "modo": "direto"}).status_code \
            == 422
        assert c.post("/api/arquivos", files={"arquivo": ("a.txt", b"x")}).status_code == 400
        assert c.post("/api/arquivos", files={"arquivo": ("a.xlsx", b"")}).status_code == 400
        r = c.post("/api/arquivos", files={"arquivo": ("../../fora.xlsx", b"x")})
        assert r.status_code == 201 and r.json()["caminho"].endswith("/fora.xlsx")
        assert str(ambiente / "uploads") in r.json()["caminho"]  # o nome nao sai da pasta
        assert c.get("/api/saneamentos/nao-existe").status_code == 404
        assert c.get("/api/saneamentos/20261108T000000Z-abcdef").status_code == 404
        # saneamento fora dos prefixos liberados termina com erro, sem gravar nada
        r = c.post("/api/saneamentos", json={"entrada": "/etc/base.xlsx",
                                             "pdm": str(ambiente / "pdm.xlsx"), "modo": "direto"})
        assert r.status_code == 400
    outra = tmp_path_factory.mktemp("outra")
    monkeypatch.setenv("SANEAMENTO_UPLOADS", str(outra))
    with TestClient(api.criar_app(), headers=CABECALHOS) as c:
        r = c.post("/api/arquivos", files={"arquivo": ("a.xlsx", b"x")})
        assert r.status_code == 400 and "SANEAMENTO_PREFIXOS" in r.json()["detail"]


def test_cors_para_o_front(ambiente, monkeypatch):
    monkeypatch.setenv("SANEAMENTO_CORS", "http://localhost:5173")
    with TestClient(api.criar_app(), headers=CABECALHOS) as c:
        r = c.options("/api/saneamentos", headers={
            "Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"})
        assert r.headers["access-control-allow-origin"] == "http://localhost:5173"
        r = c.options("/api/saneamentos", headers={
            "Origin": "http://intruso.com", "Access-Control-Request-Method": "POST"})
        assert "access-control-allow-origin" not in r.headers


def test_modo_direto_recupera_listagem_e_download_apos_restart(ambiente):
    with TestClient(api.criar_app(), headers=CABECALHOS) as c:
        response = c.post("/api/saneamentos", json={"entrada": str(ambiente / "base.xlsx"),
                                                  "pdm": str(ambiente / "pdm.xlsx"),
                                                  "modo": "direto"})
        assert response.status_code == 202
        id_ = response.json()["id"]
        assert esperar(c, id_)["status"] == "concluido"
    with TestClient(api.criar_app(), headers=CABECALHOS) as c:
        out = c.get(f"/api/saneamentos/{id_}").json()
        assert out["status"] == "concluido" and out["modo"] == "direto"
        assert c.get("/api/saneamentos").json()[0]["id"] == id_
        assert c.get(out["arquivos"][1]["url"]).status_code == 200


def test_nao_aceita_job_sem_persistencia(ambiente, monkeypatch):
    from src.job_store import EstadoIndisponivel, RegistroExecucoes
    chamados = []
    async def executar(*args, **kwargs):
        chamados.append(True)
    def falhar(*args, **kwargs):
        raise EstadoIndisponivel
    monkeypatch.setattr(RegistroExecucoes, "salvar", falhar)
    with TestClient(api.criar_app(executar=executar), headers=CABECALHOS) as c:
        response = c.post("/api/saneamentos", json={"pedido": "testar"})
        assert response.status_code == 503
        assert chamados == []


def test_erro_do_worker_nao_expoe_detalhes(ambiente):
    async def falhar(*args, **kwargs):
        raise RuntimeError("provider-secret-do-not-expose")
    with TestClient(api.criar_app(executar=falhar), headers=CABECALHOS) as c:
        response = c.post("/api/saneamentos", json={"pedido": "testar"})
        out = esperar(c, response.json()["id"])
        assert out["status"] == "erro" and out["erro"] == api.ERRO_EXECUCAO
        assert "provider-secret" not in str(out)
    with TestClient(api.criar_app(), headers=CABECALHOS) as c:
        out = c.get(f"/api/saneamentos/{out['id']}").json()
        assert out["status"] == "erro" and "provider-secret" not in str(out)


def test_falha_terminal_nao_anuncia_conclusao(ambiente, monkeypatch):
    from src.job_store import EstadoIndisponivel, RegistroExecucoes
    original = RegistroExecucoes.salvar
    async def executar(*args, **kwargs):
        return {"status": "concluido", "resposta": "ok", "saneamentos": [], "auditoria": None}
    def salvar(self, dados, **kwargs):
        if dados["status"] == "concluido":
            raise EstadoIndisponivel
        return original(self, dados, **kwargs)
    monkeypatch.setattr(RegistroExecucoes, "salvar", salvar)
    with TestClient(api.criar_app(executar=executar), headers=CABECALHOS) as c:
        response = c.post("/api/saneamentos", json={"pedido": "testar"})
        id_ = response.json()["id"]
        time.sleep(0.1)
        out = c.get(f"/api/saneamentos/{id_}").json()
        assert out["status"] != "concluido"


def test_job_em_execucao_mantem_heartbeat_e_recupera_cancelamento(ambiente, monkeypatch):
    import asyncio
    import threading

    from src.job_store import RegistroExecucoes
    original = RegistroExecucoes.salvar
    salvos = []
    renovado = threading.Event()
    monkeypatch.setattr(api, "INTERVALO_HEARTBEAT", 0.02)
    def salvar(self, dados, **kwargs):
        result = original(self, dados, **kwargs)
        salvos.append(dados["status"])
        if salvos.count("executando") >= 2:
            renovado.set()
        return result
    async def executar(*args, **kwargs):
        await asyncio.Event().wait()
    monkeypatch.setattr(RegistroExecucoes, "salvar", salvar)
    with TestClient(api.criar_app(executar=executar), headers=CABECALHOS) as c:
        response = c.post("/api/saneamentos", json={"pedido": "testar"})
        id_ = response.json()["id"]
        assert renovado.wait(5)
        assert c.get(f"/api/saneamentos/{id_}").json()["status"] == "executando"
    with TestClient(api.criar_app(), headers=CABECALHOS) as c:
        out = c.get(f"/api/saneamentos/{id_}").json()
        assert out["status"] == "interrompido"


def test_approval_uses_trusted_identity_and_rejects_stale_run(ambiente, monkeypatch):
    monkeypatch.setenv("SANEAMENTO_VIGENTE", str(ambiente / "vigente"))
    with TestClient(api.criar_app(), headers=CABECALHOS) as c:
        created = c.post("/api/saneamentos", json={"entrada": str(ambiente / "base.xlsx"), "pdm": str(ambiente / "pdm.xlsx"), "modo": "direto"})
        result = esperar(c, created.json()["id"])
        assert result["status"] == "concluido"
        uri = f"/api/saneamentos/{result['id']}/aprovar"
        response = c.post(uri, json={"observacao": "Revisado", "aprovado_por": "forged-user"})
        assert response.status_code == 200
        assert response.json()["aprovado_por"] == "analista"
        assert c.post(uri, json={}).status_code == 409
        assert c.get("/api/vigente").json()["vigente"]["versao"] == 1
