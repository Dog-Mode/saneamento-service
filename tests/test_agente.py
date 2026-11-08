"""Agente com o modelo da OpenAI simulado (respostas roteirizadas). O servidor MCP roda de verdade,
como subprocesso; a auditoria vai para um S3 simulado (moto)."""

from __future__ import annotations

import asyncio
import copy
import gzip
import itertools
import json
from types import SimpleNamespace

import boto3
import pytest
from moto import mock_aws

from src import storage
from src.agent import agente

BUCKET = "materiais"
AUDITORIA = f"s3://{BUCKET}/auditoria"
_ids = itertools.count(1)


def resposta(texto=None, *chamadas):
    """Resposta no formato do Chat Completions; chamadas = (ferramenta, argumentos)."""
    calls = [SimpleNamespace(id=f"call_{next(_ids)}", type="function", function=SimpleNamespace(
        name=nome, arguments=args if isinstance(args, str) else json.dumps(args)))
        for nome, args in chamadas]
    msg = SimpleNamespace(content=texto, tool_calls=calls or None, refusal=None)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=msg, finish_reason="tool_calls" if calls else "stop")],
        usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=50))


class FakeOpenAI:
    def __init__(self, roteiro):
        self.roteiro, self.recebido = list(roteiro), []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.recebido.append(copy.deepcopy(kwargs))
        passo = self.roteiro.pop(0) if len(self.roteiro) > 1 else self.roteiro[0]
        return passo


def rodar(pedido, fake, **kw):
    return asyncio.run(agente.executar(pedido, cliente=fake, **kw))


def eventos(prefixo):
    return [json.loads(x) for x in storage.read(storage.join(prefixo, "eventos.jsonl"))
            .decode().splitlines()]


@pytest.fixture
def aws(monkeypatch, files):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "teste")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "teste")
    monkeypatch.setenv("SANEAMENTO_PREFIXOS", str(files))
    monkeypatch.setenv("SANEAMENTO_PDM", str(files / "pdm.xlsx"))
    monkeypatch.setenv("SANEAMENTO_SAIDA", str(files / "saida"))
    with mock_aws():
        boto3.client("s3").create_bucket(Bucket=BUCKET)
        yield


def test_agente_saneia_e_audita_no_s3(files, aws):
    saida = str(files / "saida" / "rodada1")
    fake = FakeOpenAI([
        resposta(None, ("listar_arquivos", {"prefixo": str(files),
                                            "justificativa": "localizar a base pedida"})),
        resposta(None, ("sanear_arquivo", {
            "entrada": str(files / "base.xlsx"), "pdm": str(files / "pdm.xlsx"), "saida": saida,
            "justificativa": "sanear a base com a PDM padrao"})),
        resposta("Concluído: 6 → 5 materiais; 1 grupo consolidado."),
    ])
    out = rodar("saneie a base base.xlsx", fake, auditoria=AUDITORIA)

    assert out["status"] == "concluido"
    assert out["resposta"].startswith("Concluído")
    (san,) = out["saneamentos"]
    assert san["antes"]["materiais"] == 6 and san["depois"]["materiais"] == 5
    assert san["depois"]["grupos_consolidados"] == 1
    assert san["verificacao"]["valido"]
    assert san["justificativa"] == "sanear a base com a PDM padrao"

    # prompt: regras + contexto do operador; toda ferramenta exige justificativa
    sistema = fake.recebido[0]["messages"][0]["content"]
    assert "regra 10 da PDM" in sistema and "Contexto desta sessão" in sistema
    assert str(files / "pdm.xlsx") in sistema and out["sessao"] in sistema
    assert all("justificativa" in t["function"]["parameters"]["required"]
               for t in fake.recebido[0]["tools"])
    # o modelo recebe o resultado ja verificado pelo agente
    devolvido = json.loads(fake.recebido[2]["messages"][-1]["content"])
    assert devolvido["verificacao"]["valido"] and devolvido["materiais_sanitizados"] == 5

    # auditoria no S3: eventos com horario, estado e hash encadeado
    ev = eventos(out["auditoria"])
    assert out["auditoria"] == f"{AUDITORIA}/{out['sessao']}"
    assert [e["tipo"] for e in ev] == ["inicio", "ferramentas_mcp", "modelo", "ferramenta",
                                       "modelo", "ferramenta", "verificacao_automatica",
                                       "modelo", "fim"]
    assert [e["seq"] for e in ev] == list(range(1, len(ev) + 1))
    assert all(e["ts"] and len(e["hash"]) == 64 and "estado" in e for e in ev)
    sanear = ev[5]
    assert sanear["ferramenta"] == "sanear_arquivo"
    assert sanear["justificativa"] == "sanear a base com a PDM padrao"
    assert sanear["antes"]["materiais"] == 6 and sanear["depois"]["materiais"] == 5
    assert sanear["depois"]["detalhe_por_material"].endswith("antes_depois.jsonl.gz")
    assert ev[-1]["estado"]["tokens_entrada"] == 3000
    resumo = json.loads(storage.read(f"{out['auditoria']}/sessao.json"))
    assert resumo["status"] == "concluido" and resumo["hash_final"] == ev[-1]["hash"]
    assert agente.verificar_sessao(out["auditoria"])["valido"]

    # antes e depois de cada material, ligado as decisoes que justificam a uniao
    linhas = gzip.decompress((files / "saida" / "rodada1" / "antes_depois.jsonl.gz")
                             .read_bytes()).decode().splitlines()
    grupo = next(json.loads(x) for x in linhas if json.loads(x)["codigo_sugerido"] == "100")
    assert {a["CODIGO_MATERIAL"] for a in grupo["antes"]} == {"100", "101"}
    assert grupo["depois"]["DESCRICAO_PADRAO_PDM"].startswith("PARAFUSO SEXTAVADO")
    assert grupo["decisoes_mesmo"]


def test_agente_com_sdk_openai(files, aws):
    """SDK oficial da OpenAI com a rede trocada por respostas no formato da API: confere o que o
    agente envia e que ele entende a resposta real (tool_calls tipados)."""
    import httpx
    from openai import OpenAI

    saida = str(files / "saida" / "sdk")
    args = json.dumps({"entrada": str(files / "base.xlsx"), "pdm": str(files / "pdm.xlsx"),
                       "saida": saida, "justificativa": "sanear a base pedida"})
    respostas = [
        {"role": "assistant", "content": None, "refusal": None, "tool_calls": [
            {"id": "call_abc", "type": "function",
             "function": {"name": "sanear_arquivo", "arguments": args}}]},
        {"role": "assistant", "content": "Concluído: 6 → 5 materiais.", "refusal": None},
    ]
    enviados = []

    def api(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/chat/completions")
        assert request.headers["authorization"] == "Bearer sk-teste"
        enviados.append(json.loads(request.content))
        msg = respostas[len(enviados) - 1]
        return httpx.Response(200, json={
            "id": f"chatcmpl-{len(enviados)}", "object": "chat.completion", "created": 1,
            "model": "gpt-5-mini", "choices": [{
                "index": 0, "message": msg,
                "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}],
            "usage": {"prompt_tokens": 1200, "completion_tokens": 80, "total_tokens": 1280}})

    cliente = OpenAI(api_key="sk-teste", base_url="https://api.teste/v1", max_retries=0,
                     http_client=httpx.Client(transport=httpx.MockTransport(api)))
    out = asyncio.run(agente.executar("saneie a base", cliente=cliente, auditoria=AUDITORIA))

    assert out["status"] == "concluido" and out["saneamentos"][0]["verificacao"]["valido"]
    primeiro, segundo = enviados
    assert primeiro["model"] == "gpt-5-mini"
    assert [m["role"] for m in primeiro["messages"]] == ["system", "user"]
    assert {t["function"]["name"] for t in primeiro["tools"]} == {
        "sanear_arquivo", "verificar_saneamento", "listar_arquivos", "listar_tabelas_athena"}
    assert [m["role"] for m in segundo["messages"]] == ["system", "user", "assistant", "tool"]
    assert segundo["messages"][2]["tool_calls"][0]["id"] == "call_abc"
    assert segundo["messages"][3]["tool_call_id"] == "call_abc"
    assert json.loads(segundo["messages"][3]["content"])["verificacao"]["valido"]
    assert eventos(out["auditoria"])[-1]["estado"]["tokens_entrada"] == 2400


def test_guardrails_recusam_sem_executar(files, aws):
    fake = FakeOpenAI([
        resposta(None, ("apagar_base", {"justificativa": "limpar"}),
                 ("sanear_arquivo", {"entrada": str(files / "base.xlsx"),
                                     "pdm": str(files / "pdm.xlsx"),
                                     "saida": str(files / "saida" / "x")})),
        resposta("Não executei nada."),
    ])
    out = rodar("saneie", fake, auditoria=AUDITORIA)
    assert out["status"] == "concluido" and not out["saneamentos"]
    tool_msgs = [m for m in fake.recebido[1]["messages"] if m["role"] == "tool"]
    assert len(tool_msgs) == 2
    assert all("recusada pelo agente" in m["content"] for m in tool_msgs)
    ev = eventos(out["auditoria"])
    bloqueios = [e for e in ev if e["tipo"] == "bloqueio"]
    assert [b["ferramenta"] for b in bloqueios] == ["apagar_base", "sanear_arquivo"]
    assert "justificativa" in bloqueios[1]["motivo"]
    assert not any(e["tipo"] == "ferramenta" for e in ev)
    assert not (files / "saida").exists()


def test_para_apos_erros_seguidos(files, aws):
    fora = resposta(None, ("listar_arquivos", {"prefixo": "/etc", "justificativa": "procurar"}))
    out = rodar("liste /etc", FakeOpenAI([fora]), auditoria=AUDITORIA)
    assert out["status"] == "interrompido" and "erro" in out["resposta"]
    erros = [e for e in eventos(out["auditoria"]) if e["tipo"] == "ferramenta"]
    assert len(erros) == agente.MAX_ERROS_SEGUIDOS
    assert all("fora dos prefixos" in e["erro"] for e in erros)


def test_para_no_limite_de_passos(files, aws):
    ok = resposta(None, ("listar_arquivos", {"prefixo": str(files), "justificativa": "olhar"}))
    out = rodar("liste", FakeOpenAI([ok]), auditoria=AUDITORIA, max_passos=2)
    assert out["status"] == "interrompido" and "limite de 2 passos" in out["resposta"]


def test_sem_auditoria_o_agente_nao_age(files, aws):
    fake = FakeOpenAI([resposta("nada")])
    with pytest.raises(Exception, match="NoSuchBucket|does not exist"):
        rodar("saneie", fake, auditoria="s3://bucket-que-nao-existe/auditoria")
    assert fake.recebido == []  # o modelo nem foi chamado


def test_verificar_sessao_detecta_alteracao(files, tmp_path):
    out = rodar("oi", FakeOpenAI([resposta("Olá! Diga qual base sanear.")]),
                auditoria=str(tmp_path / "aud"))
    assert agente.verificar_sessao(out["auditoria"])["valido"]
    path = tmp_path / "aud" / out["sessao"] / "eventos.jsonl"
    path.write_text(path.read_text().replace("Diga qual", "Nao diga"))
    check = agente.verificar_sessao(out["auditoria"])
    assert not check["valido"] and "cadeia quebrada" in check["problemas"][0]
