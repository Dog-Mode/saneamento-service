"""Agente de saneamento: um modelo (OpenAI ou Claude) escolhe e chama as ferramentas do servidor MCP.

O agente inicia o servidor MCP (stdio), entrega as ferramentas ao modelo e executa, uma a uma, as
chamadas que ele pedir, ate a resposta final. Quem decide o que e duplicata continua sendo a regra
10 da PDM, dentro de `sanear_arquivo`: o modelo escolhe enderecos, dispara o saneamento e relata.

Guardrails do agente (alem da lista de enderecos permitidos e do bloqueio de sobrescrita, que
ficam no servidor):
- sem auditoria gravada, o agente nao age: o primeiro evento e gravado antes de qualquer acao;
- toda chamada precisa de `justificativa`, que vai para a auditoria;
- ferramenta inexistente ou argumentos invalidos sao recusados sem executar;
- todo saneamento e conferido pelo proprio agente com `verificar_saneamento`;
- limite de passos e de erros seguidos;
- resposta cortada no limite de tokens interrompe a sessao sem executar chamadas;
- o modelo recebe so os resumos das ferramentas, nunca os registros da base; as chaves de API
  nao sao repassadas ao servidor MCP.

O formato de cada API fica em `modelos.py`.

Auditoria: cada evento (pedido, resposta do modelo, chamada, resultado, bloqueio, fim) vira uma
linha com horario, estado do agente e hash encadeado em `<auditoria>/<sessao>/eventos.jsonl`,
regravada a cada evento (local ou S3). No fim, `sessao.json` resume a sessao com o antes e o depois
de cada saneamento.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from src import storage
from src.agent import modelos
from src.agent.modelos import Chamada
from src.pipeline import pipeline

PROMPT = files("src.agent").joinpath("prompt_agente.md").read_text(encoding="utf-8")
MAX_PASSOS = 12  # respostas do modelo por sessao
MAX_ERROS_SEGUIDOS = 3  # chamadas recusadas ou com erro, em sequencia
LIMITE_RESULTADO = 20_000  # caracteres de resultado de ferramenta enviados ao modelo
TIMEOUT_FERRAMENTA = timedelta(minutes=30)


class Auditoria:
    """Eventos da sessao com horario, estado do agente e hash encadeado (local ou S3)."""

    def __init__(self, destino: str, sessao: str):
        self.sessao = sessao
        self.prefixo = storage.join(destino, sessao)
        self.linhas: list[str] = []
        self.hash = pipeline.GENESIS
        self.estado = {"passo": 0, "chamadas": 0, "erros_seguidos": 0, "bloqueios": 0,
                       "saneamentos": 0, "tokens_entrada": 0, "tokens_saida": 0}
        self.saneamentos: list[dict] = []

    def registrar(self, tipo: str, **dados: Any) -> None:
        linha, self.hash = pipeline.chain(self.hash, {
            "seq": len(self.linhas) + 1, "ts": pipeline.now(), "sessao": self.sessao,
            "tipo": tipo, **dados, "estado": dict(self.estado)})
        self.linhas.append(linha)
        # objeto inteiro regravado a cada evento: o S3 nao tem append e nada se perde se cair
        storage.write(storage.join(self.prefixo, "eventos.jsonl"),
                      ("\n".join(self.linhas) + "\n").encode())

    def finalizar(self, **resumo: Any) -> None:
        dados = {"sessao": self.sessao, **resumo, "saneamentos": self.saneamentos,
                 "estado_final": self.estado, "eventos": len(self.linhas),
                 "hash_final": self.hash}
        storage.write(storage.join(self.prefixo, "sessao.json"),
                      json.dumps(dados, ensure_ascii=False, indent=2, default=str).encode())


def verificar_sessao(prefixo: str) -> dict:
    """Recalcula a cadeia de eventos de uma sessao e confere com `sessao.json`."""
    linhas = storage.read(storage.join(prefixo, "eventos.jsonl")).decode().splitlines()
    n, ultimo, problema = pipeline.check_chain(linhas)
    problemas = [f"eventos: {problema}"] if problema else []
    try:
        resumo = json.loads(storage.read(storage.join(prefixo, "sessao.json")))
    except Exception:  # noqa: BLE001 - sessao interrompida antes do fim
        resumo = {}
        problemas.append("sessao.json ausente: a sessao nao terminou")
    if resumo and not problema and (resumo["eventos"] != n or resumo["hash_final"] != ultimo):
        problemas.append("sessao.json nao confere com eventos.jsonl")
    return {"valido": not problemas, "problemas": problemas, "eventos": n,
            "status": resumo.get("status")}


def contexto(sessao: str, inicio: datetime) -> str:
    """Bloco do prompt com a sessao e a configuracao do operador (variaveis de ambiente)."""
    saida = os.environ.get("SANEAMENTO_SAIDA")
    return "\n".join([
        "## Contexto desta sessão",
        f"- Sessão: {sessao}",
        f"- Data e hora (UTC): {inicio.isoformat(timespec='seconds')}",
        f"- Endereços permitidos: {', '.join(storage.allowed_prefixes())}",
        f"- PDM padrão: {os.environ.get('SANEAMENTO_PDM') or 'não configurada'}",
        f"- Pasta de saída padrão: {saida or 'não configurada'}",
        "- Pasta de saída desta sessão: "
        + (storage.join(saida, sessao) if saida else "não configurada; peça ao usuário"),
        "- Banco do Athena para publicar: "
        + (os.environ.get("SANEAMENTO_BANCO_ATHENA") or "nenhum (só publique se o usuário pedir)"),
    ])


def _conteudo(res) -> Any:
    if res.structuredContent is not None:
        sc = res.structuredContent
        return sc["result"] if set(sc) == {"result"} else sc  # listas vem embrulhadas
    return "\n".join(getattr(c, "text", "") for c in res.content)


def antes_depois(r: dict) -> dict:
    saida = r.get("saida")
    return {"antes": {"entrada": r.get("entrada"), "materiais": r.get("materiais_originais")},
            "depois": {"saida": saida, "materiais": r.get("materiais_sanitizados"),
                       "grupos_consolidados": r.get("grupos_consolidados"),
                       "codigos_absorvidos": r.get("codigos_absorvidos"),
                       "pares_para_revisao": r.get("pares_para_revisao"),
                       "detalhe_por_material": storage.join(saida, "antes_depois.jsonl.gz")
                       if saida else None,
                       "manifesto_sha256": r.get("manifesto_sha256"),
                       "arquivos": r.get("arquivos"), "tabelas_athena": r.get("tabelas_athena")}}


class Agente:
    def __init__(self, mcp: ClientSession, llm, audit: Auditoria, nomes: set[str]):
        self.mcp, self.llm, self.audit, self.nomes = mcp, llm, audit, nomes

    def _recusar(self, nome: str, args: Any, motivo: str) -> tuple[str, bool]:
        self.audit.estado["bloqueios"] += 1
        self.audit.estado["erros_seguidos"] += 1
        self.audit.registrar("bloqueio", ferramenta=nome, argumentos=args, motivo=motivo)
        return json.dumps({"erro": f"Chamada recusada pelo agente: {motivo}"},
                          ensure_ascii=False), True

    async def _mcp(self, nome: str, args: dict) -> tuple[Any, str | None]:
        """(resultado, erro) de uma ferramenta MCP."""
        try:
            res = await self.mcp.call_tool(nome, args, read_timeout_seconds=TIMEOUT_FERRAMENTA)
        except Exception as e:  # noqa: BLE001 - timeout ou servidor fora do ar viram erro relatado
            return None, f"{type(e).__name__}: {e}"
        return (None, str(_conteudo(res))) if res.isError else (_conteudo(res), None)

    async def chamar(self, chamada: Chamada) -> tuple[str, bool]:
        """Executa uma chamada pedida pelo modelo; devolve (texto para o modelo, se e erro)."""
        nome, bruto = chamada.nome, chamada.argumentos
        try:
            args = json.loads(bruto or "{}")
        except json.JSONDecodeError:
            args = None
        if not isinstance(args, dict):
            return self._recusar(nome, bruto, "argumentos nao sao um objeto JSON")
        justificativa = str(args.pop("justificativa", "") or "").strip()
        if nome not in self.nomes:
            return self._recusar(nome, args, "ferramenta inexistente; disponiveis: "
                                 + ", ".join(sorted(self.nomes)))
        if not justificativa:
            return self._recusar(nome, args, "chamada sem justificativa; repita explicando o "
                                 "motivo")
        self.audit.estado["chamadas"] += 1
        t0 = time.perf_counter()
        resultado, erro = await self._mcp(nome, args)
        evento = {"ferramenta": nome, "argumentos": args, "justificativa": justificativa,
                  "duracao_s": round(time.perf_counter() - t0, 2)}
        if erro is not None:
            self.audit.estado["erros_seguidos"] += 1
            self.audit.registrar("ferramenta", **evento, erro=erro)
            return json.dumps({"erro": erro}, ensure_ascii=False), True
        self.audit.estado["erros_seguidos"] = 0
        if nome == "sanear_arquivo" and isinstance(resultado, dict):
            mudanca = antes_depois(resultado)
            self.audit.estado["saneamentos"] += 1
            self.audit.registrar("ferramenta", **evento, resultado=resultado, **mudanca)
            resultado["verificacao"] = await self._verificar(resultado.get("saida", ""))
            self.audit.saneamentos.append({"ts": pipeline.now(), "justificativa": justificativa,
                                           **mudanca, "verificacao": resultado["verificacao"]})
        else:
            self.audit.registrar("ferramenta", **evento, resultado=resultado)
        texto = json.dumps(resultado, ensure_ascii=False, default=str)
        if len(texto) > LIMITE_RESULTADO:
            texto = texto[:LIMITE_RESULTADO] + " ... [resultado truncado]"
        return texto, False

    async def _verificar(self, saida: str) -> dict:
        """Guardrail: todo saneamento e conferido antes de o modelo relatar o resultado."""
        resultado, erro = await self._mcp("verificar_saneamento", {"saida": saida})
        if erro is not None or not isinstance(resultado, dict):
            resultado = {"valido": False, "problemas": [erro or "resposta inesperada"]}
        verificacao = {k: resultado.get(k) for k in ("valido", "problemas", "decisoes")}
        self.audit.registrar("verificacao_automatica", saida=saida, resultado=verificacao)
        return verificacao

    async def conversar(self, max_passos: int) -> tuple[str, str]:
        for passo in range(1, max_passos + 1):
            self.audit.estado["passo"] = passo
            t0 = time.perf_counter()
            r = await asyncio.to_thread(self.llm.responder)
            self.audit.estado["tokens_entrada"] += r.tokens_entrada
            self.audit.estado["tokens_saida"] += r.tokens_saida
            self.audit.registrar(
                "modelo", texto=r.texto, motivo_fim=r.motivo_fim,
                duracao_s=round(time.perf_counter() - t0, 2),
                chamadas=[{"id": c.id, "ferramenta": c.nome, "argumentos": c.argumentos}
                          for c in r.chamadas])
            if r.cortada:  # chamadas podem estar incompletas: nao executa nada
                return "interrompido", ("A resposta do modelo foi cortada no limite de tokens. "
                                        "Veja o log da sessao.")
            if not r.chamadas:
                return "concluido", r.texto
            resultados = [(c, *await self.chamar(c)) for c in r.chamadas]
            self.llm.devolver(resultados)
            if self.audit.estado["erros_seguidos"] >= MAX_ERROS_SEGUIDOS:
                return "interrompido", (f"Parei depois de {MAX_ERROS_SEGUIDOS} chamadas seguidas "
                                        "com erro ou recusadas. Veja o log da sessao.")
        return "interrompido", f"Parei no limite de {max_passos} passos sem resposta final."


def _descrever(e: BaseException) -> str:
    """Mensagem da causa real: o cliente MCP embrulha erros em ExceptionGroup."""
    if isinstance(e, BaseExceptionGroup):
        return "; ".join(_descrever(x) for x in e.exceptions)
    return f"{type(e).__name__}: {e}"


def nova_sessao(inicio: datetime | None = None) -> str:
    """Id de sessao: horario UTC + sufixo aleatorio (ex.: 20261108T041412Z-630768)."""
    return f"{inicio or datetime.now(UTC):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"


SESSAO_RE = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{6}")


def auditoria_padrao() -> str:
    return os.environ.get("SANEAMENTO_AUDITORIA", "runs/auditoria")


async def executar(pedido: str, *, provedor: str | None = None, modelo: str | None = None,
                   auditoria: str | None = None, max_passos: int = MAX_PASSOS,
                   cliente=None, sessao: str | None = None) -> dict:
    """Roda uma sessao do agente para `pedido` e devolve status, resposta e auditoria.

    provedor: `openai` ou `claude` (padrao: SANEAMENTO_PROVEDOR ou openai).
    cliente: cliente da API ja criado (testes); sem ele, o provedor cria um com a chave do ambiente.
    sessao: id da sessao (de `nova_sessao`), quando quem chama precisa dele antes (API HTTP).
    """
    provedor = provedor or os.environ.get("SANEAMENTO_PROVEDOR", "openai")
    modelo = modelos.nome_modelo(provedor, modelo)
    inicio = datetime.now(UTC)
    if sessao is not None and not SESSAO_RE.fullmatch(sessao):
        raise ValueError(f"Id de sessao invalido: {sessao!r}")
    sessao = sessao or nova_sessao(inicio)
    audit = Auditoria(auditoria or auditoria_padrao(), sessao)
    sistema = f"{PROMPT}\n\n{contexto(sessao, inicio)}"
    audit.registrar("inicio", pedido=pedido, provedor=provedor, modelo=modelo,
                    prompt_sistema=sistema)
    status, resposta = "erro", "Sessao interrompida antes do fim."
    try:
        env = {k: v for k, v in os.environ.items() if k not in modelos.CHAVES}
        params = StdioServerParameters(command=sys.executable, args=["-m", "src.server"],
                                       env=env)
        async with stdio_client(params) as (leitura, escrita), \
                ClientSession(leitura, escrita) as mcp:
            await mcp.initialize()
            tools = (await mcp.list_tools()).tools
            audit.registrar("ferramentas_mcp", ferramentas=[t.name for t in tools])
            llm = modelos.criar(provedor, sistema, pedido, tools, modelo, cliente)
            agente = Agente(mcp, llm, audit, {t.name for t in tools})
            status, resposta = await agente.conversar(max_passos)
    except Exception as e:  # noqa: BLE001 - o erro vai para a auditoria e para a resposta
        resposta = f"Erro no agente: {_descrever(e)}"
        audit.registrar("erro", erro=resposta)
    finally:
        audit.registrar("fim", status=status, resposta_final=resposta)
        audit.finalizar(inicio=inicio.isoformat(timespec="seconds"), fim=pipeline.now(),
                        status=status, provedor=provedor, modelo=modelo, pedido=pedido,
                        resposta_final=resposta)
    return {"status": status, "resposta": resposta, "sessao": sessao,
            "auditoria": audit.prefixo, "saneamentos": audit.saneamentos}
