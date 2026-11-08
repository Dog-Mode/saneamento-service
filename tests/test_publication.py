import json

import pytest

from src import storage
from src.pipeline import pipeline, publication


@pytest.fixture
def published(files, monkeypatch):
    monkeypatch.setenv("SANEAMENTO_PREFIXOS", str(files))
    monkeypatch.setenv("SANEAMENTO_VIGENTE", str(files / "vigente"))
    monkeypatch.setenv("SANEAMENTO_NOVOS_CADASTROS", str(files / "novos"))
    monkeypatch.setenv("SANEAMENTO_SAIDA", str(files / "runs"))
    output = str(files / "runs" / "first")
    pipeline.sanitize(str(files / "base.xlsx"), str(files / "pdm.xlsx"), output)
    return files, output


def test_approval_is_explicit_verified_and_compare_and_swap(published):
    files, output = published
    assert publication.current() == (None, None)
    first = publication.promote(output, "trusted-user", None, "Revisado")
    assert first["versao"] == 1 and first["aprovado_por"] == "trusted-user"
    assert first["materiais"] == 5
    with pytest.raises(FileExistsError):
        publication.promote(output, "another-user", None)
    assert publication.current()[0] == first
    storage.write(storage.join(first["prefixo"], "base_materiais.csv"), b"tampered")
    with pytest.raises(ValueError, match="Hash"):
        publication.verified_file(first, "base_materiais.csv")


def test_modified_execution_is_never_approved(published):
    _, output = published
    storage.write(storage.join(output, "base_materiais.csv"), b"tampered")
    with pytest.raises(ValueError):
        publication.promote(output, "trusted-user", None)
    assert publication.current() == (None, None)


def test_consolidation_consumes_exact_objects_and_includes_late_delivery(published):
    files, output = published
    first = publication.promote(output, "trusted-user", None)
    sample = publication.read_csv(publication.verified_file(first, "base_materiais.csv")).iloc[0].to_dict()
    sample["CODIGO_MATERIAL"] = "999"
    uri = str(files / "novos" / "2020" / "999.json")
    storage.create(uri, json.dumps({"material": sample}).encode())
    second = publication.consolidate("trusted-user", publication.current()[1])
    assert second["materiais"] == 6 and uri in second["incorporados"]
    assert publication.consolidate("trusted-user", publication.current()[1]) == second
    sample["CODIGO_MATERIAL"] = "998"
    storage.create(str(files / "novos" / "2019" / "998.json"), json.dumps({"material": sample}).encode())
    third = publication.consolidate("trusted-user", publication.current()[1])
    assert third["materiais"] == 7 and len(third["incorporados"]) == 2
    storage.write(uri, b"tampered")
    with pytest.raises(ValueError, match="alterado"):
        publication.consolidate("trusted-user", publication.current()[1])


def test_absorbed_code_cannot_be_registered_again(published):
    files, output = published
    first = publication.promote(output, "trusted-user", None)
    sample = publication.read_csv(publication.verified_file(first, "base_materiais.csv")).iloc[0].to_dict()
    sample["CODIGO_MATERIAL"] = "101"
    storage.create(str(files / "novos" / "101.json"), json.dumps({"material": sample}).encode())
    with pytest.raises(ValueError, match="absorvido"):
        publication.consolidate("trusted-user", publication.current()[1])


def test_s3_pointer_uses_create_and_compare_and_swap(monkeypatch):
    import boto3
    from moto import mock_aws
    from src.storage import s3
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        client = boto3.client("s3")
        client.create_bucket(Bucket="publication-test")
        uri = "s3://publication-test/vigente/vigente.json"
        assert s3.read_version(uri) == (None, None)
        s3.replace(uri, b"first", None)
        raw, etag = s3.read_version(uri)
        assert raw == b"first" and etag
        with pytest.raises(FileExistsError):
            s3.replace(uri, b"loser", None)
        s3.replace(uri, b"second", etag)
        with pytest.raises(FileExistsError):
            s3.replace(uri, b"stale", etag)
        assert s3.read(uri) == b"second"
