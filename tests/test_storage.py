from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from src import storage
from src.storage import local, s3


def test_local(tmp_path):
    target = str(tmp_path / "a" / "b.txt")
    assert not local.exists(target)
    local.write(target, b"ola")
    assert local.exists(target) and local.read(target) == b"ola"
    assert local.join(str(tmp_path), "x.txt") == str(tmp_path / "x.txt")
    assert local.list_files(str(tmp_path)) == [target]
    assert local.list_files(target) == [target]  # um arquivo lista ele mesmo
    assert local.list_files(str(tmp_path / "nao_existe")) == []
    local.write(target, b"novo")  # sobrescreve sem deixar o temporario
    assert local.read(target) == b"novo" and not list(tmp_path.rglob("*.tmp"))


def test_fachada_escolhe_o_backend(tmp_path, monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "teste")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "teste")
    with mock_aws():
        boto3.client("s3").create_bucket(Bucket="materiais")
        for prefix in (str(tmp_path), "s3://materiais/pasta"):
            uri = storage.join(prefix, "arq.bin")
            assert not storage.exists(uri)
            storage.write(uri, b"123")
            assert storage.exists(uri) and storage.read(uri) == b"123"
            assert storage.list_files(prefix) == [uri]
        assert storage.join("s3://materiais/pasta/", "x") == "s3://materiais/pasta/x"
        assert s3.list_files("s3://materiais/outra") == []


def test_uri_s3_invalida():
    with pytest.raises(ValueError, match="URI S3 invalida"):
        s3.read("s3:///sem-bucket")
