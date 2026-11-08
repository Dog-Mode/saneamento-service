"""Athena e Glue simulados com moto: o moto nao executa SQL, entao o teste enfileira o resultado
que o Athena devolveria para o SELECT (com a linha de cabecalho, como no Athena real)."""

from __future__ import annotations

import asyncio
import io
import json

import boto3
import pandas as pd
import pytest
from conftest import COLUMNS, PDM, base_frame, pdm_bytes
from mcp.shared.memory import create_connected_server_and_client_session
from moto import mock_aws
from moto.athena.models import QueryResults, athena_backends
from moto.core import DEFAULT_ACCOUNT_ID
from test_saneamento import check_result, sheets

from src import client as cli
from src.pipeline import pipeline
from src.pipeline.pdm import SHEETS as PDM_SHEETS
from src.storage import athena

BUCKET, DB = "materiais", "materiais"
SAIDA = f"s3://{BUCKET}/saida/run1"


def queue_result(df: pd.DataFrame) -> None:
    """Enfileira no moto o resultado do proximo SELECT (nulo = sem VarCharValue)."""
    names = [c.lower() for c in df.columns]
    rows = [{"Data": [{"VarCharValue": n} for n in names]}]
    rows += [{"Data": [{} if pd.isna(v) else {"VarCharValue": str(v)} for v in r]}
             for r in df.itertuples(index=False)]
    info = [{"Name": n, "Type": "varchar"} for n in names]
    athena_backends[DEFAULT_ACCOUNT_ID]["us-east-1"].query_results_queue.append(
        QueryResults(rows=rows, column_info=info))


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "teste")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "teste")
    monkeypatch.setenv("ATHENA_OUTPUT", f"s3://{BUCKET}/athena-resultados/")
    with mock_aws():
        s3 = boto3.client("s3")
        s3.create_bucket(Bucket=BUCKET)
        s3.put_object(Bucket=BUCKET, Key="entrada/pdm.xlsx", Body=pdm_bytes())
        boto3.client("glue").create_database(DatabaseInput={"Name": DB})
        queue_result(base_frame())
        yield s3


def queue_pdm(prefix: str = "pdm") -> None:
    """Cria no Glue uma tabela por aba da PDM e enfileira o SELECT de cada uma, na ordem lida."""
    glue = boto3.client("glue")
    for sheet in PDM_SHEETS:
        glue.create_table(DatabaseName=DB, TableInput={"Name": f"{prefix}_{sheet.lower()}"})
        queue_result(pd.DataFrame(PDM[sheet], columns=COLUMNS[sheet]))


def test_pdm_no_athena(aws):
    queue_pdm()
    res = pipeline.sanitize(f"athena://{DB}/base_materiais", f"athena://{DB}/pdm", SAIDA)
    assert res["materiais_sanitizados"] == 5
    body = aws.get_object(Bucket=BUCKET, Key="saida/run1/base_sanitizada.xlsx")["Body"].read()
    check_result(sheets(body))
    manifest = json.loads(aws.get_object(Bucket=BUCKET, Key="saida/run1/manifest.json")["Body"]
                          .read())
    assert manifest["pdm"]["uri"] == f"athena://{DB}/pdm"
    assert len(manifest["pdm"]["consultas_athena"]) == len(PDM_SHEETS)
    assert pipeline.verify(SAIDA)["valido"]


def test_pdm_no_athena_sem_todas_as_tabelas(aws):
    boto3.client("glue").create_table(DatabaseName=DB, TableInput={"Name": "pdm_classes"})
    with pytest.raises(ValueError, match="pdm_atributos"):
        pipeline.load_pdm(f"athena://{DB}/pdm")


def test_le_tabela_athena(aws):
    df, qid = athena.read_table(f"athena://{DB}/base_materiais")
    assert list(df.columns) == [c.lower() for c in base_frame().columns]
    assert len(df) == len(base_frame())  # cabecalho removido
    sql = boto3.client("athena").get_query_execution(QueryExecutionId=qid)
    assert sql["QueryExecution"]["Query"] == f'SELECT * FROM "{DB}"."base_materiais"'


def test_athena_para_athena(aws):
    res = pipeline.sanitize(f"athena://{DB}/base_materiais", f"s3://{BUCKET}/entrada/pdm.xlsx",
                            SAIDA, athena_db=DB)
    assert res["materiais_sanitizados"] == 5
    body = aws.get_object(Bucket=BUCKET, Key="saida/run1/base_sanitizada.xlsx")["Body"].read()
    check_result(sheets(body))

    expected = {f"athena://{DB}/saneamento_{t}" for t in ("base_sanitizada", "mapa_codigos",
                                                          "revisao")}
    assert set(res["tabelas_athena"]) == expected
    assert expected <= set(athena.list_tables(DB))
    table = boto3.client("glue").get_table(DatabaseName=DB, Name="saneamento_base_sanitizada")
    sd = table["Table"]["StorageDescriptor"]
    assert sd["Location"] == f"{SAIDA}/tabelas/saneamento_base_sanitizada/"
    assert {"Name": "qtd_origem", "Type": "bigint"} in sd["Columns"]

    key = "saida/run1/tabelas/saneamento_base_sanitizada/dados.parquet"
    pq = pd.read_parquet(io.BytesIO(aws.get_object(Bucket=BUCKET, Key=key)["Body"].read()))
    assert len(pq) == 5 and "codigo_sugerido" in pq.columns
    assert pq.set_index("codigo_sugerido").loc["300", "descricao_original"] == "@SUCATA DIVERSA"

    check = pipeline.verify(SAIDA)  # o manifesto inclui os Parquet
    assert check["valido"]


def test_republicar_atualiza_tabela(aws):
    pipeline.sanitize(f"athena://{DB}/base_materiais", f"s3://{BUCKET}/entrada/pdm.xlsx",
                      SAIDA, athena_db=DB)
    queue_result(base_frame())
    pipeline.sanitize(f"athena://{DB}/base_materiais", f"s3://{BUCKET}/entrada/pdm.xlsx",
                      f"s3://{BUCKET}/saida/run2", athena_db=DB)
    table = boto3.client("glue").get_table(DatabaseName=DB, Name="saneamento_mapa_codigos")
    assert "/saida/run2/" in table["Table"]["StorageDescriptor"]["Location"]


def test_validacoes_athena(aws, tmp_path):
    for bad in ('athena://materiais/x";drop', "athena://Materiais/x", "athena://materiais"):
        with pytest.raises(ValueError):
            athena.parse(bad)
    with pytest.raises(ValueError, match="s3://"):
        pipeline.sanitize(f"athena://{DB}/base_materiais", f"s3://{BUCKET}/entrada/pdm.xlsx",
                          str(tmp_path), athena_db=DB)
    with pytest.raises(Exception, match="EntityNotFound|not found"):
        pipeline.sanitize(f"athena://{DB}/base_materiais", f"s3://{BUCKET}/entrada/pdm.xlsx",
                          SAIDA, athena_db="nao_existe")


def test_consulta_com_falha(aws, monkeypatch):
    class Falha:
        def start_query_execution(self, **_):
            return {"QueryExecutionId": "q1"}

        def get_query_execution(self, **_):
            return {"QueryExecution": {"Status": {"State": "FAILED",
                                                  "StateChangeReason": "TABLE_NOT_FOUND"}}}

    monkeypatch.setattr(athena, "_client", lambda _: Falha())
    with pytest.raises(RuntimeError, match="TABLE_NOT_FOUND"):
        athena.read_table(f"athena://{DB}/base_materiais")


def test_cli_athena(aws, capsys):
    assert cli.main(["sanear", "--entrada", f"athena://{DB}/base_materiais", "--pdm",
                     f"s3://{BUCKET}/entrada/pdm.xlsx", "--saida", SAIDA,
                     "--banco-athena", DB]) == 0
    capsys.readouterr()
    assert cli.main(["listar", f"athena://{DB}"]) == 0
    assert "saneamento_revisao" in capsys.readouterr().out


def test_mcp_athena(aws, monkeypatch):
    from src import server

    monkeypatch.setenv("SANEAMENTO_PREFIXOS", f"athena://{DB},s3://{BUCKET}/entrada,"
                                              f"s3://{BUCKET}/saida")

    async def session():
        async with create_connected_server_and_client_session(server.mcp) as client:
            ok = await client.call_tool("sanear_arquivo", {
                "entrada": f"athena://{DB}/base_materiais",
                "pdm": f"s3://{BUCKET}/entrada/pdm.xlsx", "saida": SAIDA,
                "banco_athena": DB})
            tables = await client.call_tool("listar_tabelas_athena", {"banco": DB})
            denied = await client.call_tool("sanear_arquivo", {
                "entrada": f"athena://{DB}/base_materiais",
                "pdm": f"s3://{BUCKET}/entrada/pdm.xlsx", "saida": SAIDA,
                "banco_athena": "financeiro"})
            return ok, tables, denied

    ok, tables, denied = asyncio.run(session())
    assert not ok.isError and ok.structuredContent["materiais_sanitizados"] == 5
    assert f"athena://{DB}/saneamento_base_sanitizada" in tables.structuredContent["result"]
    assert denied.isError and "athena://financeiro" in denied.content[0].text
