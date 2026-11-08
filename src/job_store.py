"""Estado duravel das execucoes HTTP e deteccao de workers sem heartbeat."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pydantic import TypeAdapter

from src import storage
from src.agent import agente
from src.pipeline import pipeline

logger = logging.getLogger(__name__)
FINAIS = ("concluido", "interrompido", "erro")
INTERVALO_HEARTBEAT = 30
EXPIRACAO_HEARTBEAT = 120
ERRO_EXECUCAO = "Nao foi possivel concluir o saneamento. Consulte o responsavel."


@dataclass
class Execucao:
    id: str
    modo: str
    pedido: str
    status: str = "na_fila"  # na_fila | executando | concluido | interrompido | erro
    criado_em: str = field(default_factory=pipeline.now)
    iniciado_em: str | None = None
    terminado_em: str | None = None
    resposta: str | None = None
    saneamentos: list[dict] = field(default_factory=list)  # antes, depois e verificacao
    auditoria: str | None = None
    erro: str | None = None
    vigente_etag: str | None = None

    @property
    def saida(self) -> str | None:
        saidas = [s["depois"]["saida"] for s in self.saneamentos
                  if (s.get("depois") or {}).get("saida")]
        return saidas[-1] if saidas else None


_EXECUCAO = TypeAdapter(Execucao)


class EstadoIndisponivel(Exception):
    """O registro nao pode ser lido ou gravado com seguranca."""


class RegistroExecucoes:
    def __init__(self, prefixo: str):
        self.prefixo = storage.join(prefixo, "_http")

    def caminho(self, id_: str) -> str:
        if not agente.SESSAO_RE.fullmatch(id_):
            raise ValueError("Id de execucao invalido")
        return storage.join(self.prefixo, id_ + ".json")

    def salvar(self, dados: dict, *, criar: bool = False) -> None:
        try:
            uri = self.caminho(dados["id"])
            registro = json.dumps({"versao": 1, "atualizado_em": pipeline.now(),
                                   "execucao": dados}, ensure_ascii=False).encode()
            (storage.create if criar else storage.write)(uri, registro)
        except FileExistsError:
            raise
        except Exception as erro:  # noqa: BLE001 - falha de storage ou formato vira indisponibilidade
            logger.error("Execution state write failed: %s", type(erro).__name__)
            raise EstadoIndisponivel from None

    def ler(self, id_: str) -> Execucao | None:
        try:
            uri = self.caminho(id_)
            if not storage.exists(uri):
                return None
            registro = json.loads(storage.read(uri))
            if registro["versao"] != 1:
                raise ValueError("Versao invalida")
            ex = _EXECUCAO.validate_python(registro["execucao"])
            if (ex.id != id_ or ex.status not in (*FINAIS, "na_fila", "executando")
                    or ex.modo not in ("agente", "direto")):
                raise ValueError("Estado invalido")
            atualizado = datetime.fromisoformat(registro["atualizado_em"])
            if atualizado.tzinfo is None:
                raise ValueError("Horario sem fuso")
            if (ex.status not in FINAIS
                    and (datetime.now(UTC) - atualizado).total_seconds() > EXPIRACAO_HEARTBEAT):
                ex.status = "interrompido"
                ex.erro = "O worker deixou de responder. Inicie uma nova execucao."
                ex.terminado_em = pipeline.now()
            return ex
        except Exception as erro:  # noqa: BLE001 - falha de storage ou formato vira indisponibilidade
            logger.error("Execution state read failed: %s", type(erro).__name__)
            raise EstadoIndisponivel from None

    def listar(self) -> list[str]:
        try:
            return [uri.rsplit("/", 1)[-1][:-5] for uri in storage.list_files(self.prefixo + "/")
                    if uri.endswith(".json")
                    and agente.SESSAO_RE.fullmatch(uri.rsplit("/", 1)[-1][:-5])]
        except Exception as erro:  # noqa: BLE001 - falha de storage ou formato vira indisponibilidade
            logger.error("Execution state listing failed: %s", type(erro).__name__)
            raise EstadoIndisponivel from None
