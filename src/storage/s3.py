"""Arquivos no S3 (`s3://bucket/chave`), com a mesma interface de `local.py`.

Credenciais e regiao seguem a cadeia padrao da AWS (variaveis AWS_*, ~/.aws, papel IAM).
Para MinIO ou LocalStack, defina AWS_ENDPOINT_URL.
"""

from __future__ import annotations

PREFIX = "s3://"


def is_s3(uri: str) -> bool:
    return uri.startswith(PREFIX)


def _split(uri: str) -> tuple[str, str]:
    bucket, _, key = uri[len(PREFIX):].partition("/")
    if not bucket:
        raise ValueError(f"URI S3 invalida: {uri}")
    return bucket, key


def _client():
    import boto3

    return boto3.client("s3")


def join(prefix: str, name: str) -> str:
    return prefix.rstrip("/") + "/" + name


def read(uri: str) -> bytes:
    bucket, key = _split(uri)
    return _client().get_object(Bucket=bucket, Key=key)["Body"].read()


def exists(uri: str) -> bool:
    from botocore.exceptions import ClientError

    bucket, key = _split(uri)
    try:
        _client().head_object(Bucket=bucket, Key=key)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
            return False
        raise
    return True


def write(uri: str, data: bytes) -> None:
    bucket, key = _split(uri)
    _client().put_object(Bucket=bucket, Key=key, Body=data)


def list_files(prefix: str) -> list[str]:
    bucket, key = _split(prefix)
    pages = _client().get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=key)
    return sorted(f"{PREFIX}{bucket}/{o['Key']}" for p in pages for o in p.get("Contents", []))


def create(uri: str, data: bytes) -> None:
    """Reserva a chave sem sobrescrever uma execucao existente."""
    from botocore.exceptions import ClientError

    bucket, key = _split(uri)
    try:
        _client().put_object(Bucket=bucket, Key=key, Body=data, IfNoneMatch="*")
    except ClientError as erro:
        if erro.response.get("ResponseMetadata", {}).get("HTTPStatusCode") in (409, 412):
            raise FileExistsError from None
        raise
