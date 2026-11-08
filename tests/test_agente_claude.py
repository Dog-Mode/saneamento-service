"""Agente com o provedor Claude (Messages API da Anthropic). O modelo e simulado; o servidor MCP roda
de verdade, como subprocesso, e a auditoria vai para um S3 simulado (moto)."""

from __future__ import annotations

import asyncio
import copy
import itertools
import json
from types import SimpleNamespace

from test_agente import AUDITORIA, aws, eventos  # noqa: F401 - aws e uma fixture

from src import storage
from src.agent import agente, modelos

_ids = itertools.count(1)


def ferramenta(nome, args):
    return SimpleNamespace(type="tool_use", id=f"toolu_{next(_ids)}", name=nome, input=args)


def texto(t):
    return SimpleNamespace(type="text", text=t)


def resposta(*blocos, stop=None):
    usa = any(b.type == "tool_use" for b in blocos)
    return SimpleNamespace(content=list(blocos), stop_reason=stop or ("tool_use" if usa else
                                                                      "end_turn"),
                           usage=SimpleNamespace(input_tokens=200, output_tokens=40,
                                                 cache_read_input_tokens=800,
                                                 cache_creation_input_tokens=0))


class FakeClaude:
    def __init__(self, roteiro):
        self.roteiro, self.recebido = list(roteiro), []
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **kwargs):
        self.recebido.append(copy.deepcopy(kwargs))
        return self.roteiro.pop(0) if len(self.roteiro) > 1 else self.roteiro[0]


def rodar(pedido, fake, **kw):
    return asyncio.run(agente.executar(pedido, provedor="claude", cliente=fake,
                                       auditoria=AUDITORIA, **kw))


def test_claude_saneia_e_audita(files, aws):  # noqa: F811
    pensamento = SimpleNamespace(type="thinking", thinking="", signature="assinatura")
    sanear = ferramenta("sanear_arquivo", {
        "entrada": str(files / "base.xlsx"), "pdm": str(files / "pdm.xlsx"),
        "saida": str(files / "saida" / "c1"), "justificativa": "sanear a base pedida"})
    fake = FakeClaude([resposta(pensamento, sanear),
                       resposta(texto("Concluído: 6 → 5 materiais."))])
    out = rodar("saneie a base", fake)

    assert out["status"] == "concluido" and out["resposta"] == "Concluído: 6 → 5 materiais."
    (san,) = out["saneamentos"]
    assert san["verificacao"]["valido"] and san["depois"]["materiais"] == 5

    primeiro, segundo = fake.recebido
    assert primeiro["model"] == modelos.PADRAO["claude"] and primeiro["max_tokens"] == 16000
    assert "regra 10 da PDM" in primeiro["system"] and out["sessao"] in primeiro["system"]
    assert primeiro["cache_control"] == {"type": "ephemeral"}
    assert all("justificativa" in t["input_schema"]["required"] for t in primeiro["tools"])
    assert primeiro["messages"] == [{"role": "user", "content": "saneie a base"}]
    # a resposta do modelo volta inteira (inclusive o raciocinio) e os resultados vem em seguida
    _usuario, assistente, resultados = segundo["messages"]
    assert [b.type for b in assistente["content"]] == ["thinking", "tool_use"]
    assert assistente["content"][0].signature == "assinatura"
    (res,) = resultados["content"]
    assert res["type"] == "tool_result" and res["tool_use_id"] == sanear.id
    assert res["is_error"] is False and json.loads(res["content"])["verificacao"]["valido"]

    ev = eventos(out["auditoria"])
    assert ev[0]["provedor"] == "claude" and ev[0]["modelo"] == modelos.PADRAO["claude"]
    assert ev[-1]["estado"]["tokens_entrada"] == 2000  # 2 x (200 + 800 do cache)
    resumo = json.loads(storage.read(f"{out['auditoria']}/sessao.json"))
    assert resumo["provedor"] == "claude" and agente.verificar_sessao(out["auditoria"])["valido"]


def test_claude_erro_volta_como_is_error(files, aws):  # noqa: F811
    fora = ferramenta("listar_arquivos", {"prefixo": "/etc", "justificativa": "procurar"})
    fake = FakeClaude([resposta(fora), resposta(texto("Não tenho acesso a /etc."))])
    out = rodar("liste /etc", fake)
    assert out["status"] == "concluido"
    (res,) = fake.recebido[1]["messages"][2]["content"]
    assert res["is_error"] is True and "fora dos prefixos" in res["content"]


def test_claude_resposta_cortada_nao_executa(files, aws):  # noqa: F811
    sanear = ferramenta("sanear_arquivo", {"entrada": str(files / "base.xlsx"),
                                           "pdm": str(files / "pdm.xlsx"),
                                           "saida": str(files / "saida" / "x"),
                                           "justificativa": "sanear"})
    out = rodar("saneie", FakeClaude([resposta(sanear, stop="max_tokens")]))
    assert out["status"] == "interrompido" and "cortada" in out["resposta"]
    assert not any(e["tipo"] == "ferramenta" for e in eventos(out["auditoria"]))
    assert not (files / "saida").exists()


def test_claude_com_sdk_anthropic(files, aws):  # noqa: F811
    """SDK oficial da Anthropic com a rede trocada por respostas no formato da API."""
    import anthropic
    import httpx2

    args = {"entrada": str(files / "base.xlsx"), "pdm": str(files / "pdm.xlsx"),
            "saida": str(files / "saida" / "sdk"), "justificativa": "sanear a base pedida"}
    conteudos = [
        ([{"type": "thinking", "thinking": "", "signature": "sig123"},
          {"type": "tool_use", "id": "toolu_01", "name": "sanear_arquivo", "input": args}],
         "tool_use"),
        ([{"type": "text", "text": "Concluído: 6 → 5 materiais."}], "end_turn"),
    ]
    enviados = []

    def api(request):
        assert request.url.path.endswith("/v1/messages")
        assert request.headers["x-api-key"] == "sk-ant-teste"
        enviados.append(json.loads(request.content))
        content, stop = conteudos[len(enviados) - 1]
        return httpx2.Response(200, json={
            "id": f"msg_{len(enviados)}", "type": "message", "role": "assistant",
            "model": modelos.PADRAO["claude"], "content": content, "stop_reason": stop,
            "stop_sequence": None,
            "usage": {"input_tokens": 300, "output_tokens": 60,
                      "cache_creation_input_tokens": 1400, "cache_read_input_tokens": 0}})

    cliente = anthropic.Anthropic(
        api_key="sk-ant-teste", base_url="https://api.teste", max_retries=0,
        http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(api)))
    out = rodar("saneie a base", cliente)

    assert out["status"] == "concluido" and out["saneamentos"][0]["verificacao"]["valido"]
    primeiro, segundo = enviados
    assert primeiro["system"].startswith("# Agente de saneamento")
    assert {t["name"] for t in primeiro["tools"]} == {
        "sanear_arquivo", "verificar_saneamento", "listar_arquivos", "listar_tabelas_athena"}
    assert [m["role"] for m in segundo["messages"]] == ["user", "assistant", "user"]
    assert segundo["messages"][1]["content"][0] == {"type": "thinking", "thinking": "",
                                                    "signature": "sig123"}
    assert segundo["messages"][1]["content"][1]["id"] == "toolu_01"
    resultado = segundo["messages"][2]["content"][0]
    assert resultado["tool_use_id"] == "toolu_01" and resultado["is_error"] is False


def test_claude_le_a_chave_claude_api_key(monkeypatch):
    monkeypatch.setenv("CLAUDE_API_KEY", "sk-ant-do-env")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    llm = modelos.ClaudeModelo("sistema", "pedido", [], modelos.PADRAO["claude"])
    assert llm.cliente.api_key == "sk-ant-do-env"
    assert {"CLAUDE_API_KEY", "OPENAI_API_KEY"} <= set(modelos.CHAVES)  # fora do servidor MCP
