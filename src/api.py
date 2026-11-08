"""API HTTP para o front: o botao "Sanitizar" chama POST /api/saneamentos e o agente roda.

Fluxo do front:
1. POST /api/arquivos (multipart, campo `arquivo`) envia a base e a PDM; cada resposta traz o
   `caminho` do arquivo no servidor;
2. POST /api/saneamentos com {"entrada": <caminho da base>, "pdm": <caminho da PDM>} ou com um
   `pedido` em texto. A resposta (202) traz o `id` e nao espera o saneamento terminar;
3. GET /api/saneamentos/{id} a cada poucos segundos, ate `status` ser concluido, interrompido ou
   erro. GET /api/saneamentos/{id}/eventos mostra os passos do agente ate agora;
4. GET /api/saneamentos/{id}/arquivos/base_sanitizada.xlsx baixa o resultado.

O `id` e o mesmo da sessao do agente: a auditoria fica em <SANEAMENTO_AUDITORIA>/<id>/. Os caminhos
relativos valem a partir da pasta onde o servidor foi iniciado. Documentacao interativa em /docs.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import unicodedata
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from typing import Annotated, Literal

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, model_validator

from src import __version__, storage
from src.agent import agente
from src.job_store import (
    ERRO_EXECUCAO,
    FINAIS,
    INTERVALO_HEARTBEAT,
    EstadoIndisponivel,
    Execucao,
    RegistroExecucoes,
)
from src.pipeline import pipeline, publication

logger = logging.getLogger(__name__)

EXTENSOES = (".xlsx", ".csv")
MAX_UPLOAD = 50 * 1024 * 1024  # bytes por arquivo
TIPOS = {".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         ".csv": "text/csv; charset=utf-8", ".gz": "application/gzip", ".json": "application/json"}
CHAVES = {"claude": ("CLAUDE_API_KEY", "ANTHROPIC_API_KEY"), "openai": ("OPENAI_API_KEY",)}
# campos dos eventos da auditoria que vao para o front (o prompt e os resultados inteiros nao)
CAMPOS_EVENTO = ("seq", "ts", "tipo", "ferramenta", "argumentos", "justificativa", "texto",
                 "motivo", "erro", "duracao_s", "antes", "depois", "status", "resposta_final")


class Aprovacao(BaseModel):
    observacao: str = Field("", max_length=2000)
    etag: str | None = Field(None, max_length=128)


class PedidoSaneamento(BaseModel):
    pedido: str | None = Field(None, description="Texto livre para o agente, ex.: 'Saneie a "
                                                 "base de materiais da pasta data'.")
    entrada: str | None = Field(None, description="Base: caminho (ex.: o de POST /api/arquivos), "
                                                  "s3://bucket/chave ou athena://banco/tabela.")
    pdm: str | None = Field(None, description="PDM: caminho, s3://bucket/chave ou "
                                              "athena://banco[/prefixo]. Padrao: SANEAMENTO_PDM.")
    provedor: Literal["claude", "openai"] | None = Field(
        None, description="Modelo do agente. Padrao: SANEAMENTO_PROVEDOR.")
    modo: Literal["agente", "direto"] = Field(
        "agente", description="agente: o LLM escolhe os arquivos e chama as ferramentas MCP; "
                              "direto: saneia `entrada` com a `pdm`, sem LLM.")

    @model_validator(mode="after")
    def _algo_para_fazer(self) -> PedidoSaneamento:
        if not (self.pedido or "").strip() and not self.entrada:
            raise ValueError("informe `pedido` ou `entrada`")
        if self.modo == "direto" and not self.entrada:
            raise ValueError("o modo direto precisa de `entrada`")
        return self

    def texto(self) -> str:
        """Pedido para o agente: o texto recebido ou um montado com a entrada e a PDM."""
        if (self.pedido or "").strip():
            return self.pedido.strip()
        return f"Saneie a base de materiais {self.entrada}" + (
            f" usando a PDM {self.pdm}." if self.pdm else ".")




def _nome_seguro(nome: str) -> str:
    nome = unicodedata.normalize("NFKD", os.path.basename(nome)).encode("ascii", "ignore").decode()
    nome = re.sub(r"[^A-Za-z0-9._-]+", "_", nome).strip("._")
    return nome or "arquivo"


def _resumo(ex: Execucao) -> str | None:
    """Resposta do modo direto, no mesmo formato curto do agente."""
    if not ex.saneamentos:
        return None
    s = ex.saneamentos[-1]
    a, d = s["antes"], s["depois"]
    valido = "valida" if s["verificacao"]["valido"] else "NAO valida"
    return (f"Concluido: {a['materiais']} -> {d['materiais']} materiais; "
            f"{d['grupos_consolidados']} grupos consolidados; {d['pares_para_revisao']} pares "
            f"para revisao humana. Verificacao {valido}. Resultado em {d['saida']}. As "
            "consolidacoes sao propostas e precisam de aprovacao humana.")


def criar_app(executar=agente.executar, cliente=None) -> FastAPI:
    """App FastAPI. `executar` e `cliente` existem para os testes trocarem o agente e o LLM."""
    # sem pasta de saida configurada, o agente pergunta em vez de sanear; o botao precisa de uma
    os.environ.setdefault("SANEAMENTO_SAIDA", "runs/saida")
    tarefas: set[asyncio.Task] = set()

    @asynccontextmanager
    async def ciclo(app):
        try:
            yield
        finally:
            pendentes = list(tarefas)
            for tarefa in pendentes:
                tarefa.cancel()
            await asyncio.gather(*pendentes, return_exceptions=True)

    app = FastAPI(lifespan=ciclo, title="saneamento-service", version=__version__,
                  description=__doc__.split("\n\n", 1)[1])
    token = os.environ.get("INTERNAL_SERVICE_TOKEN", "")

    @app.middleware("http")
    async def autenticar(request: Request, call_next):
        if request.url.path == "/health" and request.method == "GET":
            return await call_next(request)
        if not token:
            return JSONResponse({"erro": {"codigo": "AUTH_NAO_CONFIGURADA",
                                "mensagem": "Servico indisponivel", "detalhes": []}},
                                status_code=503)
        recebido = request.headers.get("x-internal-token", "")
        if not hmac.compare_digest(recebido.encode(), token.encode()):
            return JSONResponse({"erro": {"codigo": "NAO_AUTENTICADO",
                                "mensagem": "Autenticacao necessaria", "detalhes": []}},
                                status_code=401)
        if (request.headers.get("x-user-role") != "cadastrista"
                or not request.headers.get("x-user-id", "").strip()):
            return JSONResponse({"erro": {"codigo": "PROIBIDO",
                                "mensagem": "Acesso negado", "detalhes": []}}, status_code=403)
        return await call_next(request)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    origens = [o.strip() for o in os.environ.get("SANEAMENTO_CORS", "").split(",") if o.strip()]
    app.add_middleware(CORSMiddleware, allow_origins=origens, allow_methods=["*"],
                       allow_headers=["*"])
    registro = RegistroExecucoes(agente.auditoria_padrao())

    @app.exception_handler(EstadoIndisponivel)
    async def estado_indisponivel(request, erro):
        return JSONResponse({"detail": "Estado das execucoes indisponivel"}, status_code=503)

    execucoes: dict[str, Execucao] = {}
    estado: dict = {}

    def limite() -> asyncio.Semaphore:  # criado no loop do servidor, na primeira execucao
        if "limite" not in estado:
            estado["limite"] = asyncio.Semaphore(
                max(1, int(os.environ.get("SANEAMENTO_MAX_EXECUCOES", "1"))))
        return estado["limite"]

    def visao(ex: Execucao) -> dict:
        d = asdict(ex)
        if ex.status == "erro":
            d["erro"], d["resposta"] = ERRO_EXECUCAO, None
        pronto = ex.status in FINAIS and ex.saida
        d["arquivos"] = [{"nome": n, "url": f"/api/saneamentos/{ex.id}/arquivos/{n}"}
                         for n in pipeline.OUTPUTS] if pronto else []
        return d

    def buscar(id_: str) -> Execucao:
        if id_ in execucoes and execucoes[id_].status not in FINAIS:
            return execucoes[id_]
        if not agente.SESSAO_RE.fullmatch(id_):
            raise HTTPException(404, "saneamento nao encontrado")
        persistido = registro.ler(id_)
        if persistido is not None:
            return persistido
        # sessao de outra execucao do servidor ou da linha de comando: le a auditoria gravada
        prefixo = storage.join(agente.auditoria_padrao(), id_)
        try:
            r = json.loads(storage.read(storage.join(prefixo, "sessao.json")))
        except Exception:  # noqa: BLE001 - ausente ou ilegivel: para o front, nao existe
            raise HTTPException(404, "saneamento nao encontrado") from None
        return Execucao(id=id_, modo="agente", pedido=r.get("pedido", ""),
                        status=r.get("status", "erro"), criado_em=r.get("inicio", ""),
                        iniciado_em=r.get("inicio"), terminado_em=r.get("fim"),
                        resposta=r.get("resposta_final"), saneamentos=r.get("saneamentos", []),
                        auditoria=prefixo)

    async def salvar(ex: Execucao, *, criar: bool = False) -> None:
        dados = asdict(ex)
        io = asyncio.create_task(asyncio.to_thread(registro.salvar, dados, criar=criar))
        try:
            await asyncio.shield(io)
        except asyncio.CancelledError:
            await io
            raise

    async def renovar(ex: Execucao, fim: asyncio.Event) -> None:
        while not fim.is_set():
            try:
                await asyncio.wait_for(fim.wait(), timeout=INTERVALO_HEARTBEAT)
            except TimeoutError:
                try:
                    await salvar(ex)
                except EstadoIndisponivel:
                    logger.error("Execution heartbeat could not be persisted")

    async def rodar(ex: Execucao, p: PedidoSaneamento) -> None:
        fim = asyncio.Event()
        heartbeat = asyncio.create_task(renovar(ex, fim))
        try:
            async with limite():
                ex.status, ex.iniciado_em = "executando", pipeline.now()
                await salvar(ex)
                if ex.modo == "agente":
                    extra = {"cliente": cliente} if cliente is not None else {}
                    out = await executar(ex.pedido, provedor=p.provedor, sessao=ex.id, **extra)
                    ex.status, ex.resposta = out["status"], out["resposta"]
                    ex.saneamentos, ex.auditoria = out["saneamentos"], out["auditoria"]
                else:
                    await rodar_direto(ex, p)
        except asyncio.CancelledError:
            ex.status, ex.erro = "interrompido", "O worker foi encerrado. Inicie uma nova execucao."
            raise
        except Exception as erro:  # noqa: BLE001 - falha termina o job sem expor detalhes
            logger.error("Execution failed: %s", type(erro).__name__)
            ex.status, ex.erro = "erro", ERRO_EXECUCAO
        finally:
            fim.set()
            await heartbeat
            ex.terminado_em = pipeline.now()
            try:
                await salvar(ex)
            except EstadoIndisponivel:
                logger.error("Terminal execution state could not be persisted")
                ex.status, ex.erro = "erro", ERRO_EXECUCAO
            execucoes.pop(ex.id, None)

    async def rodar_direto(ex: Execucao, p: PedidoSaneamento) -> None:
        pdm = p.pdm or os.environ.get("SANEAMENTO_PDM")
        if not pdm:
            raise ValueError("informe `pdm` ou configure SANEAMENTO_PDM")
        saida = storage.join(os.environ["SANEAMENTO_SAIDA"], ex.id)
        prefixos = storage.allowed_prefixes()
        for uri in (p.entrada, pdm, saida):  # mesma regra do servidor MCP
            storage.check_allowed(uri, prefixos)
        res = await asyncio.to_thread(pipeline.sanitize, p.entrada, pdm, saida)
        verif = await asyncio.to_thread(pipeline.verify, saida)
        ex.saneamentos = [{**agente.antes_depois(res), "verificacao": {
            k: verif.get(k) for k in ("valido", "problemas", "decisoes")}}]
        ex.status = "concluido" if verif["valido"] else "erro"
        ex.resposta = _resumo(ex)

    @app.get("/api/saude")
    def saude() -> dict:
        """Situacao do servidor e se ha chave de API para o provedor padrao."""
        provedor = os.environ.get("SANEAMENTO_PROVEDOR", "openai")
        return {"status": "ok", "versao": __version__, "provedor_padrao": provedor,
                "chave_configurada": any(os.environ.get(k) for k in CHAVES.get(provedor, ())),
                "saida": os.environ["SANEAMENTO_SAIDA"],
                "prefixos_permitidos": storage.allowed_prefixes()}

    @app.get("/api/fontes")
    def fontes() -> dict:
        try:
            return publication.sources()
        except Exception as error:  # noqa: BLE001 - do not expose storage/provider details
            logger.error("Source listing unavailable: %s", type(error).__name__)
            raise HTTPException(503, "Fontes indisponiveis") from None

    @app.get("/api/vigente")
    def vigente() -> dict:
        pointer, etag = publication.current()
        return {"vigente": pointer, "etag": etag}

    @app.post("/api/saneamentos/{id}/aprovar")
    def aprovar(id: str, body: Aprovacao, request: Request) -> dict:
        ex = buscar(id)
        if ex.status != "concluido" or not ex.saida:
            raise HTTPException(422, "Execucao sem resultado verificado")
        try:
            return publication.promote(ex.saida, request.headers["x-user-id"], ex.vigente_etag,
                                       body.observacao)
        except FileExistsError:
            raise HTTPException(409, "A base vigente mudou; recarregue e execute novamente") from None
        except ValueError:
            raise HTTPException(422, "A execucao nao pode ser promovida com seguranca") from None

    @app.post("/api/consolidacoes")
    def consolidar(body: Aprovacao, request: Request) -> dict:
        try:
            return publication.consolidate(request.headers["x-user-id"], body.etag)
        except FileExistsError:
            raise HTTPException(409, "A base vigente mudou; recarregue") from None
        except ValueError:
            raise HTTPException(422, "Consolidacao rejeitada; confira os cadastros publicados") from None

    @app.post("/api/arquivos", status_code=201)
    async def enviar_arquivo(arquivo: Annotated[UploadFile, File()]) -> dict:
        """Guarda uma planilha (.xlsx ou .csv) em SANEAMENTO_UPLOADS e devolve o caminho."""
        if os.environ.get("SANEAMENTO_ENVIO_ARQUIVOS", "0") != "1":
            raise HTTPException(404, "Envio de arquivos desativado; selecione uma fonte existente")
        nome = _nome_seguro(arquivo.filename or "")
        if not nome.lower().endswith(EXTENSOES):
            raise HTTPException(400, "envie uma planilha .xlsx ou .csv")
        dados = await arquivo.read(MAX_UPLOAD + 1)
        if not dados:
            raise HTTPException(400, "arquivo vazio")
        if len(dados) > MAX_UPLOAD:
            raise HTTPException(413, f"arquivo maior que {MAX_UPLOAD // 2**20} MB")
        pasta = os.environ.get("SANEAMENTO_UPLOADS", "runs/uploads")
        destino = storage.join(storage.join(pasta, uuid.uuid4().hex[:12]), nome)
        try:
            storage.check_allowed(destino, storage.allowed_prefixes())
        except PermissionError:
            raise HTTPException(400, f"a pasta de uploads ({pasta}) nao esta em "
                                     "SANEAMENTO_PREFIXOS") from None
        await asyncio.to_thread(storage.write, destino, dados)
        return {"caminho": destino, "nome": arquivo.filename, "bytes": len(dados)}

    @app.post("/api/saneamentos", status_code=202)
    async def iniciar(p: PedidoSaneamento) -> dict:
        """Inicia um saneamento em segundo plano. E o que o botao "Sanitizar" chama."""
        if p.entrada:
            for uri in (p.entrada, p.pdm or os.environ.get("SANEAMENTO_PDM", "")):
                try:
                    storage.check_allowed(uri, storage.allowed_prefixes())
                except PermissionError:
                    raise HTTPException(400, "Fonte fora dos prefixos permitidos") from None
        etag = publication.current()[1] if os.environ.get("SANEAMENTO_VIGENTE") else None
        ex = Execucao(id=agente.nova_sessao(), modo=p.modo, pedido=p.texto(), vigente_etag=etag)
        if p.modo == "agente":
            ex.auditoria = storage.join(agente.auditoria_padrao(), ex.id)
        try:
            await salvar(ex, criar=True)
        except FileExistsError:
            logger.warning("Execution id already reserved")
            raise HTTPException(409, "Tente iniciar a execucao novamente") from None
        execucoes[ex.id] = ex
        tarefa = asyncio.create_task(rodar(ex, p))
        tarefas.add(tarefa)
        tarefa.add_done_callback(tarefas.discard)
        return visao(ex)

    @app.get("/api/saneamentos")
    def listar() -> list[dict]:
        """Execucoes persistidas e locais, da mais recente a mais antiga."""
        # shortcut: historico completo; paginar quando o workspace acumular execucoes.
        ids = set(registro.listar()) | set(execucoes)
        return [visao(e) for e in sorted((buscar(id_) for id_ in ids),
                                         key=lambda e: e.criado_em, reverse=True)]

    @app.get("/api/saneamentos/{id}")
    def consultar(id: str) -> dict:
        """Situacao, resposta do agente, antes e depois, e links dos arquivos quando terminar."""
        return visao(buscar(id))

    @app.get("/api/saneamentos/{id}/eventos")
    def eventos(id: str) -> list[dict]:
        """Passos do agente ate agora, com horario (vazio no modo direto ou antes de comecar)."""
        ex = buscar(id)
        if ex.auditoria is None:
            return []
        try:
            linhas = storage.read(storage.join(ex.auditoria, "eventos.jsonl")).decode()
        except Exception:  # noqa: BLE001 - a sessao ainda nao gravou o primeiro evento
            return []
        out = []
        for linha in linhas.splitlines():
            e = json.loads(linha)
            d = {k: e[k] for k in CAMPOS_EVENTO if e.get(k) is not None}
            if d.get("erro"):
                d["erro"] = ERRO_EXECUCAO
            if e.get("status") == "erro":
                d["resposta_final"] = ERRO_EXECUCAO
            if e.get("chamadas"):
                d["chamadas"] = [c["ferramenta"] for c in e["chamadas"]]
            out.append(d)
        return out

    @app.get("/api/saneamentos/{id}/arquivos/{nome}")
    def baixar(id: str, nome: str) -> Response:
        """Baixa um arquivo da saida: base_sanitizada.xlsx, log_decisoes.jsonl.gz..."""
        if nome not in pipeline.OUTPUTS:
            raise HTTPException(404, f"arquivo desconhecido; use um de {list(pipeline.OUTPUTS)}")
        ex = buscar(id)
        if ex.saida is None:
            raise HTTPException(404, "este saneamento ainda nao tem resultado")
        try:
            storage.check_allowed(ex.saida, storage.allowed_prefixes())
            dados = storage.read(storage.join(ex.saida, nome))
        except Exception:  # noqa: BLE001 - apagado ou inacessivel
            raise HTTPException(404, "arquivo nao encontrado na saida") from None
        tipo = TIPOS.get(os.path.splitext(nome)[1], "application/octet-stream")
        return Response(dados, media_type=tipo,
                        headers={"Content-Disposition": f'attachment; filename="{nome}"'})

    return app


def servir(host: str = "127.0.0.1", porta: int = 8000) -> None:
    import uvicorn

    uvicorn.run(criar_app(), host=host, port=porta)


def main(argv: list[str] | None = None) -> None:
    import argparse

    from dotenv import find_dotenv, load_dotenv

    load_dotenv(find_dotenv(usecwd=True))
    p = argparse.ArgumentParser(prog="saneamento-api", description="API HTTP para o front")
    p.add_argument("--host", default=os.environ.get("SANEAMENTO_API_HOST", "127.0.0.1"))
    p.add_argument("--porta", type=int, default=int(os.environ.get("SANEAMENTO_API_PORTA", "8000")))
    a = p.parse_args(argv)
    servir(a.host, a.porta)


if __name__ == "__main__":
    main()
