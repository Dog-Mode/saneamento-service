from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

import boto3
import pytest
from moto import mock_aws

from src import storage
from src.job_store import EstadoIndisponivel, Execucao, RegistroExecucoes

ID = "20261108T120000Z-a1b2c3"


@pytest.fixture(params=["local", "s3"])
def registro(request, tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    with mock_aws():
        boto3.client("s3").create_bucket(Bucket="execution-tests")
        prefix = str(tmp_path) if request.param == "local" else "s3://execution-tests/audit"
        yield RegistroExecucoes(prefix)


def test_reserva_e_recuperacao(registro):
    ex = Execucao(id=ID, modo="direto", pedido="original 00123")
    registro.salvar(asdict(ex), criar=True)
    with pytest.raises(FileExistsError):
        registro.salvar(asdict(Execucao(id=ID, modo="agente", pedido="outro")), criar=True)
    assert registro.ler(ID) == ex
    assert registro.listar() == [ID]
    assert registro.ler("20261108T120000Z-000000") is None


def test_worker_vivo_e_lease_expirado_sem_regravar(registro):
    ex = Execucao(id=ID, modo="direto", pedido="original", status="executando")
    registro.salvar(asdict(ex), criar=True)
    assert registro.ler(ID).status == "executando"
    uri = registro.caminho(ID)
    value = json.loads(storage.read(uri))
    value["atualizado_em"] = (datetime.now(UTC) - timedelta(seconds=121)).isoformat()
    storage.write(uri, json.dumps(value).encode())
    before = storage.read(uri)
    assert registro.ler(ID).status == "interrompido"
    assert storage.read(uri) == before
    ex.status = "concluido"
    registro.salvar(asdict(ex))
    assert registro.ler(ID).status == "concluido"


@pytest.mark.parametrize("content", [b"broken", b'{"versao":2}', b'{}'])
def test_corrupcao_nao_vira_ausencia(registro, content):
    storage.write(registro.caminho(ID), content)
    with pytest.raises(EstadoIndisponivel):
        registro.ler(ID)


def test_falha_de_acesso_nao_vira_ausencia(registro, monkeypatch):
    def falhar(*args):
        raise PermissionError("private-provider-detail")
    monkeypatch.setattr(storage, "exists", falhar)
    with pytest.raises(EstadoIndisponivel):
        registro.ler(ID)
