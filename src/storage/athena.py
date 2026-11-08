"""Athena: le a base e a PDM de tabelas e publica o resultado como tabelas consultaveis.

Endereco de tabela: `athena://banco/tabela`; da PDM: `athena://banco[/prefixo]` (uma tabela por
aba). A leitura e um `SELECT *` em cada tabela (sem SQL livre); a publicacao grava Parquet no S3 e
registra as tabelas no catalogo do Glue, que o Athena consulta.

Configuracao por variaveis de ambiente (credenciais e regiao seguem a cadeia padrao da AWS):
- ATHENA_WORKGROUP: workgroup das consultas (padrao `primary`);
- ATHENA_OUTPUT: onde o Athena grava o resultado das consultas (`s3://...`), se o workgroup nao
  tiver um local configurado;
- ATHENA_TIMEOUT: segundos maximos de espera por uma consulta (padrao 600).
"""

from __future__ import annotations

import io
import os
import re
import time

import pandas as pd

PREFIX = "athena://"
TABLE_PREFIX = "saneamento_"  # tabelas publicadas: saneamento_base_sanitizada etc.
_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,127}$")  # nomes aceitos pelo Glue; impede injecao de SQL
_PARQUET = {
    "InputFormat": "org.apache.hadoop.hive.ql.io.parquet.MapredParquetInputFormat",
    "OutputFormat": "org.apache.hadoop.hive.ql.io.parquet.MapredParquetOutputFormat",
    "SerdeInfo": {"SerializationLibrary":
                  "org.apache.hadoop.hive.ql.io.parquet.serde.ParquetHiveSerDe"},
}


def is_athena(uri: str) -> bool:
    return uri.startswith(PREFIX)


def check_name(name: str) -> str:
    if not _NAME.match(name):
        raise ValueError(f"Nome invalido para o Athena: {name!r} (use letras minusculas, "
                         "numeros e _)")
    return name


def parse(uri: str) -> tuple[str, str]:
    """`athena://banco/tabela` -> (banco, tabela)."""
    db, _, table = uri[len(PREFIX):].partition("/")
    return check_name(db), check_name(table)


def _client(service: str):
    import boto3

    return boto3.client(service)


def query(sql: str, database: str) -> tuple[pd.DataFrame, str]:
    """Executa a consulta e devolve (resultado como texto, id da execucao)."""
    athena = _client("athena")
    params = {"QueryString": sql, "QueryExecutionContext": {"Database": database},
              "WorkGroup": os.environ.get("ATHENA_WORKGROUP", "primary")}
    if out := os.environ.get("ATHENA_OUTPUT"):
        params["ResultConfiguration"] = {"OutputLocation": out}
    qid = athena.start_query_execution(**params)["QueryExecutionId"]
    deadline = time.monotonic() + float(os.environ.get("ATHENA_TIMEOUT", "600"))
    delay = 0.2
    while True:
        status = athena.get_query_execution(QueryExecutionId=qid)["QueryExecution"]["Status"]
        if status["State"] == "SUCCEEDED":
            break
        if status["State"] in ("FAILED", "CANCELLED"):
            raise RuntimeError(f"Consulta Athena {qid} {status['State']}: "
                               f"{status.get('StateChangeReason', 'sem motivo informado')}")
        if time.monotonic() > deadline:
            athena.stop_query_execution(QueryExecutionId=qid)
            raise TimeoutError(f"Consulta Athena {qid} passou do tempo limite")
        time.sleep(delay)
        delay = min(delay * 2, 5.0)
    names: list[str] = []
    rows: list[list[str | None]] = []
    for page in athena.get_paginator("get_query_results").paginate(QueryExecutionId=qid):
        if not names:
            names = [c["Name"] for c in page["ResultSet"]["ResultSetMetadata"]["ColumnInfo"]]
        rows += [[d.get("VarCharValue") for d in r["Data"]] for r in page["ResultSet"]["Rows"]]
    if rows and rows[0] == names:  # no SELECT, a primeira linha repete os nomes das colunas
        rows = rows[1:]
    df = pd.DataFrame(rows, columns=names, dtype=object)
    return df.replace({"": None}), qid  # vazio = nulo, como na leitura de planilhas


def read_table(uri: str) -> tuple[pd.DataFrame, str]:
    db, table = parse(uri)
    return query(f'SELECT * FROM "{db}"."{table}"', db)


def read_tables(uri: str, sheets: tuple[str, ...]) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """Abas de uma planilha guardadas como tabelas (usado pela PDM).

    `athena://banco` le as tabelas classes, atributos...; `athena://banco/prefixo` le
    prefixo_classes, prefixo_atributos... Devolve ({ABA: DataFrame}, ids das consultas).
    """
    db, _, prefix = uri[len(PREFIX):].strip("/").partition("/")
    check_name(db)
    if prefix:
        check_name(prefix)
    existing = {t.rsplit("/", 1)[-1] for t in list_tables(db)}
    names = {s: f"{prefix}_{s.lower()}" if prefix else s.lower() for s in sheets}
    missing = [t for t in names.values() if t not in existing]
    if missing:
        raise ValueError(f"Tabelas ausentes no banco {db} do Athena: {missing}")
    out, qids = {}, []
    for sheet, table in names.items():
        df, qid = query(f'SELECT * FROM "{db}"."{table}"', db)
        df.columns = [str(c).upper() for c in df.columns]
        out[sheet] = df
        qids.append(qid)
    return out, qids


def list_tables(database: str) -> list[str]:
    glue = _client("glue")
    pages = glue.get_paginator("get_tables").paginate(DatabaseName=check_name(database))
    return sorted(f"{PREFIX}{database}/{t['Name']}" for p in pages for t in p["TableList"])


# --- publicacao -----------------------------------------------------------------------------
def _typed(df: pd.DataFrame) -> pd.DataFrame:
    """Colunas inteiras ficam bigint; o resto vira texto (nulo continua nulo)."""
    out = pd.DataFrame(index=df.index)
    for col in df.columns:
        s = df[col]
        out[col.lower()] = s.astype("int64") if pd.api.types.is_integer_dtype(s) else \
            s.map(lambda v: None if pd.isna(v) else str(v)).astype("string")
    return out


def parquet_files(sheets: dict[str, pd.DataFrame]) -> dict[str, bytes]:
    """{'tabelas/<tabela>/dados.parquet': bytes} para cada aba publicada."""
    files = {}
    for name, df in sheets.items():
        buf = io.BytesIO()
        _typed(df).to_parquet(buf, index=False)
        files[f"tabelas/{TABLE_PREFIX}{name.lower()}/dados.parquet"] = buf.getvalue()
    return files


def register(database: str, saida: str, sheets: dict[str, pd.DataFrame]) -> list[str]:
    """Cria ou atualiza as tabelas no Glue apontando para os Parquet desta execucao."""
    glue = _client("glue")
    glue.get_database(Name=check_name(database))  # falha cedo se o banco nao existir
    tables = []
    for name, df in sheets.items():
        table = check_name(f"{TABLE_PREFIX}{name.lower()}")
        typed = _typed(df)
        columns = [{"Name": c, "Type": "bigint" if typed[c].dtype == "int64" else "string"}
                   for c in typed.columns]
        table_input = {
            "Name": table, "TableType": "EXTERNAL_TABLE",
            "Description": f"Saneamento de materiais: {name} (execucao em {saida})",
            "Parameters": {"classification": "parquet", "EXTERNAL": "TRUE"},
            "StorageDescriptor": {"Columns": columns,
                                  "Location": f"{saida.rstrip('/')}/tabelas/{table}/",
                                  **_PARQUET}}
        try:
            glue.update_table(DatabaseName=database, TableInput=table_input)
        except glue.exceptions.EntityNotFoundException:
            glue.create_table(DatabaseName=database, TableInput=table_input)
        tables.append(f"{PREFIX}{database}/{table}")
    return tables
