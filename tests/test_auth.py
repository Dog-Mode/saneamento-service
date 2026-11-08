"""Fronteira de autenticacao entre gateway e API interna."""

import pytest
from fastapi.testclient import TestClient

from src.api import criar_app


def test_sem_configuracao_falha_fechado(monkeypatch):
    monkeypatch.delenv("INTERNAL_SERVICE_TOKEN", raising=False)
    with TestClient(criar_app()) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get("/api/saude").status_code == 503
        assert client.post("/api/saneamentos", json={}).status_code == 503


@pytest.mark.parametrize("headers,status", [
    ({}, 401),
    ({"X-Internal-Token": "forjado", "X-User-Role": "cadastrista"}, 401),
    ({"X-Internal-Token": "teste"}, 403),
    ({"X-Internal-Token": "teste", "X-User-Id": "user", "X-User-Role": "servico"}, 403),
    ({"X-Internal-Token": "teste", "X-User-Id": "user", "X-User-Role": "cadastrista"}, 200),
])
def test_identidade_confiavel(monkeypatch, headers, status):
    monkeypatch.setenv("INTERNAL_SERVICE_TOKEN", "teste")
    with TestClient(criar_app()) as client:
        assert client.get("/api/saude", headers=headers).status_code == status
