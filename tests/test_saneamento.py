from __future__ import annotations

import asyncio
import gzip
import io
import json

import boto3
import openpyxl
import pandas as pd
import pytest
from conftest import base_frame, pdm_bytes, xlsx
from mcp.shared.memory import create_connected_server_and_client_session
from moto import mock_aws

from src import client as cli
from src import storage
from src.pipeline import pipeline

BUCKET = "materiais"


def sheets(data: bytes) -> dict[str, pd.DataFrame]:
    return pd.read_excel(io.BytesIO(data), sheet_name=None, dtype=str)


def check_result(out: dict[str, pd.DataFrame]) -> None:
    base = out["BASE_SANITIZADA"].set_index("CODIGO_SUGERIDO")
    assert base.loc["100", "CODIGOS_ORIGEM"] == "100, 101"  # par MESMO consolidado
    assert base.loc["100", "SITUACAO"] == "CONSOLIDADO"
    assert base.loc["100", "DESCRICAO_PADRAO_PDM"].startswith(
        "PARAFUSO SEXTAVADO; ROSCA: METRICA GROSSA; BITOLA: M12; COMPRIMENTO: 50MM")
    assert {"102", "103", "200", "300"} <= set(base.index)  # nada mais foi unido
    assert base.loc["103", "ATRIBUTOS_OBRIGATORIOS_FALTANDO"] == \
        "CLASSE RESISTENCIA, ACABAMENTO, NORMA"
    assert base.loc["300", "DESCRICAO_ORIGINAL"] == "'@SUCATA DIVERSA"  # escapado
    mapa = out["MAPA_CODIGOS"].set_index("CODIGO_ORIGINAL")
    assert len(mapa) == 6
    assert mapa.loc["101", "CODIGO_SUGERIDO"] == "100"
    assert mapa.loc["101", "SITUACAO"] == "ABSORVIDO"
    revisao = set(zip(out["REVISAO"]["CODIGO_A"], out["REVISAO"]["CODIGO_B"], strict=True))
    assert revisao == {("100", "103"), ("101", "103")}
    resumo = dict(zip(out["RESUMO"]["item"], out["RESUMO"]["valor"], strict=True))
    assert resumo["materiais_originais"] == "6"
    assert resumo["materiais_sanitizados"] == "5"


# --- storage ------------------------------------------------------------------------------
def test_storage_local(tmp_path):
    target = str(tmp_path / "a" / "b.txt")
    storage.write(target, b"ola")
    assert storage.read(target) == b"ola"
    assert storage.list_files(str(tmp_path)) == [target]
    assert not list(tmp_path.rglob("*.tmp"))


def test_allowlist(tmp_path):
    allowed = [str(tmp_path), "s3://materiais/saida", "athena://materiais"]
    storage.check_allowed(str(tmp_path / "x.xlsx"), allowed)
    storage.check_allowed("s3://materiais/saida/run1/x.xlsx", allowed)
    storage.check_allowed("athena://materiais/base", allowed)
    storage.check_allowed("athena://materiais", allowed)
    for bad in ("s3://materiais/saida2/x", "s3://outro/saida/x", str(tmp_path / ".." / "x"),
                "/etc/passwd", "athena://materiais_rh/x", "athena://outro"):
        with pytest.raises(PermissionError):
            storage.check_allowed(bad, allowed)


# --- pipeline local -----------------------------------------------------------------------
def test_sanear_local(files):
    res = pipeline.sanitize(str(files / "base.xlsx"), str(files / "pdm.xlsx"),
                            str(files / "saida"))
    assert res["materiais_sanitizados"] == 5
    assert res["pares_mesmo"] == 1
    check_result(sheets((files / "saida" / "base_sanitizada.xlsx").read_bytes()))
    manifest = json.loads((files / "saida" / "manifest.json").read_text())
    assert manifest["entrada"]["sha256"] == pipeline.sha256((files / "base.xlsx").read_bytes())
    assert manifest["log"]["decisoes"] == res["pares_avaliados"]
    assert pipeline.verify(str(files / "saida"))["valido"]


def test_log_tem_estado_a_cada_decisao(files):
    pipeline.sanitize(str(files / "base.xlsx"), str(files / "pdm.xlsx"), str(files / "saida"))
    lines = gzip.decompress((files / "saida" / "log_decisoes.jsonl.gz").read_bytes())
    entries = [json.loads(x) for x in lines.decode().splitlines()]
    assert [e["seq"] for e in entries] == list(range(1, len(entries) + 1))
    assert entries[-1]["estado"]["processados"] == len(entries)
    assert sum(e["unido"] for e in entries) == entries[-1]["estado"]["unidos"] == 1
    assert all(len(e["hash"]) == 64 and e["ts"].endswith("+00:00") for e in entries)

    changes = [json.loads(x) for x in gzip.decompress(
        (files / "saida" / "antes_depois.jsonl.gz").read_bytes()).decode().splitlines()]
    assert len(changes) == 5 and sum(len(c["antes"]) for c in changes) == 6
    group = next(c for c in changes if c["codigo_sugerido"] == "100")
    assert group["situacao"] == "CONSOLIDADO"
    assert [a["CODIGO_MATERIAL"] for a in group["antes"]] == ["100", "101"]
    assert group["antes"][1]["DESCRICAO_LONGA"].startswith("PARAF SEXT M12X50MM")
    assert group["depois"]["CODIGOS_ORIGEM"] == "100, 101"
    union = next(e for e in entries if e["unido"])
    assert group["decisoes_mesmo"] == [union["seq"]]


def test_nao_sobrescreve_resultado(files):
    args = (str(files / "base.xlsx"), str(files / "pdm.xlsx"), str(files / "saida"))
    pipeline.sanitize(*args)
    with pytest.raises(FileExistsError, match="outra pasta"):
        pipeline.sanitize(*args)
    assert pipeline.sanitize(*args, sobrescrever=True)["materiais_sanitizados"] == 5


def test_csv_e_formula(tmp_path):
    df = base_frame()
    df.loc[df["CODIGO_MATERIAL"] == "300", "DESCRICAO_LONGA"] = '=HYPERLINK("http://x")'
    (tmp_path / "base.csv").write_text(df.to_csv(index=False, sep=";"), encoding="utf-8")
    (tmp_path / "pdm.xlsx").write_bytes(pdm_bytes())
    pipeline.sanitize(str(tmp_path / "base.csv"), str(tmp_path / "pdm.xlsx"),
                      str(tmp_path / "out"))
    wb = openpyxl.load_workbook(tmp_path / "out" / "base_sanitizada.xlsx")
    assert not any(c.data_type == "f" for ws in wb for row in ws.iter_rows() for c in row)


def test_verificar_detecta_alteracao(files):
    out = files / "saida"
    pipeline.sanitize(str(files / "base.xlsx"), str(files / "pdm.xlsx"), str(out))
    raw = gzip.decompress((out / "log_decisoes.jsonl.gz").read_bytes()).decode()
    (out / "log_decisoes.jsonl.gz").write_bytes(
        gzip.compress(raw.replace('"DIFERENTE"', '"MESMO"', 1).encode()))
    res = pipeline.verify(str(out))
    assert not res["valido"]
    assert any("log_decisoes" in p for p in res["problemas"])
    assert any("cadeia quebrada" in p for p in res["problemas"])


def test_base_invalida(tmp_path):
    bad = base_frame().drop(columns=["DESCRICAO_LONGA"])
    with pytest.raises(ValueError, match="DESCRICAO_LONGA"):
        pipeline.read_base(xlsx({"BASE_MATERIAIS": bad}), "x.xlsx")
    dup = pd.concat([base_frame(), base_frame().head(1)])
    with pytest.raises(ValueError, match="repetidos"):
        pipeline.read_base(xlsx({"BASE_MATERIAIS": dup}), "x.xlsx")


def test_guardrail_ligacao_completa():
    g = pipeline.Groups()
    g.union("a", "b")
    g.union("c", "d")
    assert g.of("a") == {"a", "b"}
    g.union("b", "c")
    assert g.of("d") == {"a", "b", "c", "d"}
    assert len(g.members) == 1


def test_guardrail_tamanho_do_grupo(files):
    res = pipeline.sanitize(str(files / "base.xlsx"), str(files / "pdm.xlsx"),
                            str(files / "saida"), pipeline.Config(max_group=1))
    assert res["materiais_sanitizados"] == 6
    assert res["unioes_bloqueadas_por_guardrail"] == 1


# --- S3 (simulado com moto) ---------------------------------------------------------------
@pytest.fixture
def s3(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "teste")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "teste")
    with mock_aws():
        client = boto3.client("s3")
        client.create_bucket(Bucket=BUCKET)
        client.put_object(Bucket=BUCKET, Key="entrada/base.xlsx",
                          Body=xlsx({"BASE_MATERIAIS": base_frame()}))
        client.put_object(Bucket=BUCKET, Key="entrada/pdm.xlsx", Body=pdm_bytes())
        yield client


def test_sanear_s3(s3):
    saida = f"s3://{BUCKET}/saida/run1"
    pipeline.sanitize(f"s3://{BUCKET}/entrada/base.xlsx", f"s3://{BUCKET}/entrada/pdm.xlsx",
                      saida)
    assert storage.list_files(saida) == [f"{saida}/{n}" for n in sorted(pipeline.OUTPUTS)]
    body = s3.get_object(Bucket=BUCKET, Key="saida/run1/base_sanitizada.xlsx")["Body"].read()
    check_result(sheets(body))
    assert pipeline.verify(saida)["valido"]


def test_s3_para_local_e_cli(s3, tmp_path, capsys):
    code = cli.main(["sanear", "--entrada", f"s3://{BUCKET}/entrada/base.xlsx",
                     "--pdm", f"s3://{BUCKET}/entrada/pdm.xlsx", "--saida", str(tmp_path)])
    assert code == 0
    assert json.loads(capsys.readouterr().out)["materiais_sanitizados"] == 5
    assert cli.main(["verificar", "--saida", str(tmp_path)]) == 0


def test_servidor_mcp(s3, monkeypatch):
    from src import server

    monkeypatch.setenv("SANEAMENTO_PREFIXOS", f"s3://{BUCKET}/entrada,s3://{BUCKET}/saida")

    async def session():  # cliente MCP conversando com o servidor, como um LLM faria
        async with create_connected_server_and_client_session(server.mcp) as client:
            tools = {t.name for t in (await client.list_tools()).tools}
            ok = await client.call_tool("sanear_arquivo", {
                "entrada": f"s3://{BUCKET}/entrada/base.xlsx",
                "pdm": f"s3://{BUCKET}/entrada/pdm.xlsx", "saida": f"s3://{BUCKET}/saida/x"})
            check = await client.call_tool("verificar_saneamento",
                                           {"saida": f"s3://{BUCKET}/saida/x"})
            denied = await client.call_tool("listar_arquivos",
                                            {"prefixo": f"s3://{BUCKET}/privado"})
            return tools, ok, check, denied

    tools, ok, check, denied = asyncio.run(session())
    assert tools == {"sanear_arquivo", "verificar_saneamento", "listar_arquivos",
                     "listar_tabelas_athena"}
    assert not ok.isError and ok.structuredContent["materiais_sanitizados"] == 5
    assert check.structuredContent["valido"]
    assert denied.isError and "fora dos prefixos" in denied.content[0].text


def test_exchange_csv_keeps_layout_identity_and_survivor_metadata(files):
    output = str(files / "exchange")
    pipeline.sanitize(str(files / "base.xlsx"), str(files / "pdm.xlsx"), output)
    raw = storage.read(storage.join(output, "base_materiais.csv"))
    assert tuple(raw.decode().splitlines()[0].split(";")) == pipeline.MATERIAL_COLUMNS
    rows = pipeline.read_base(raw, "base_materiais.csv")
    assert len(rows) == 5
    assert rows["CODIGO_MATERIAL"].is_unique
    assert "101" not in set(rows["CODIGO_MATERIAL"])
    assert rows["DESCRICAO_CURTA"].str.len().max() <= 40
    pipeline.sanitize(storage.join(output, "base_materiais.csv"), str(files / "pdm.xlsx"),
                      str(files / "again"))
    assert pipeline.verify(str(files / "again"))["valido"]


def test_exchange_csv_never_converts_stock_unit_without_registered_factor(files):
    path = files / "base.xlsx"
    original = pd.read_excel(path, dtype=str)
    original.loc[original["CODIGO_MATERIAL"] == "100", "UNIDADE_MEDIDA"] = "CX"
    original.loc[original["CODIGO_MATERIAL"] == "100", "ESTOQUE_ATUAL"] = "12"
    original.to_excel(path, index=False)
    output = str(files / "preserved-unit")
    pipeline.sanitize(str(path), str(files / "pdm.xlsx"), output)
    result = pipeline.read_base(storage.read(storage.join(output, "base_materiais.csv")),
                                "base_materiais.csv").set_index("CODIGO_MATERIAL")
    assert result.loc["100", "UNIDADE_MEDIDA"] == "CX"
    assert result.loc["100", "ESTOQUE_ATUAL"] == "12"
