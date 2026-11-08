"""Versoes imutaveis da base compartilhada e promocao condicional apos aprovacao."""
from __future__ import annotations

import io
import json
import os
import uuid

import pandas as pd

from src import storage
from src.pipeline import pipeline


def prefix() -> str:
    value = os.environ.get("SANEAMENTO_VIGENTE", "")
    if not value:
        raise ValueError("Base vigente nao configurada")
    storage.check_allowed(value, storage.allowed_prefixes())
    return value.rstrip("/")


def current(root: str | None = None) -> tuple[dict | None, str | None]:
    root = root or prefix()
    data, etag = storage.read_version(storage.join(root, "vigente.json"))
    if data is None:
        return None, None
    value = json.loads(data)
    storage.check_allowed(value["prefixo"], [storage.join(root, "versoes")])
    if not isinstance(value["versao"], int) or value["versao"] < 1:
        raise ValueError("Versao da base invalida")
    return value, etag


def verified_file(pointer: dict, name: str) -> bytes:
    if name not in ("base_materiais.csv", "mapa_codigos.csv"):
        raise ValueError("Arquivo da vigente invalido")
    raw = storage.read(storage.join(pointer["prefixo"], name))
    if pipeline.sha256(raw) != pointer["arquivos"][name]:
        raise ValueError("Hash da base vigente invalido")
    return raw


def sources() -> dict:
    original = os.environ.get("SANEAMENTO_ORIGINAIS", "")
    if not original:
        return {"base": None, "pdm": None, "bases": [], "pdms": [],
                "envio_permitido": os.environ.get("SANEAMENTO_ENVIO_ARQUIVOS", "0") == "1"}
    storage.check_allowed(original, storage.allowed_prefixes())
    bases = [uri for uri in storage.latest(storage.join(original, "base_materiais"))
             if uri.lower().endswith((".csv", ".xlsx"))]
    pdms = [uri for uri in storage.latest(storage.join(original, "pdm"))
            if uri.lower().endswith(".xlsx")]
    pointer, _ = current() if os.environ.get("SANEAMENTO_VIGENTE") else (None, None)
    if pointer:
        verified_file(pointer, "base_materiais.csv")
        bases.insert(0, storage.join(pointer["prefixo"], "base_materiais.csv"))
    return {"base": bases[0] if bases else None, "pdm": pdms[0] if pdms else None,
            "bases": bases, "pdms": pdms,
            "envio_permitido": os.environ.get("SANEAMENTO_ENVIO_ARQUIVOS", "0") == "1"}


def read_csv(raw: bytes) -> pd.DataFrame:
    frame = pd.read_csv(io.BytesIO(raw), sep=";", dtype=str, keep_default_na=False)
    if tuple(frame.columns) != pipeline.MATERIAL_COLUMNS:
        raise ValueError("Layout compartilhado invalido")
    if frame["CODIGO_MATERIAL"].duplicated().any() or (frame["CODIGO_MATERIAL"] == "").any():
        raise ValueError("Codigos repetidos ou vazios")
    return frame


def _map(raw: bytes) -> pd.DataFrame:
    frame = pd.read_csv(io.BytesIO(raw), sep=";", dtype=str, keep_default_na=False)
    if tuple(frame.columns) != ("CODIGO_ORIGINAL", "CODIGO_SUGERIDO", "SITUACAO"):
        raise ValueError("Mapa de codigos invalido")
    if frame["CODIGO_ORIGINAL"].duplicated().any():
        raise ValueError("Codigo original repetido no mapa")
    return frame


def promote(output: str, actor: str, expected: str | None, observation: str = "") -> dict:
    root = prefix()
    storage.check_allowed(output, [os.environ["SANEAMENTO_SAIDA"]])
    previous, etag = current(root)
    if etag != expected:
        raise FileExistsError("A base vigente mudou; recarregue antes de aprovar")
    manifest = json.loads(storage.read(storage.join(output, "manifest.json")))
    if manifest.get("tipo") != "consolidacao" and not pipeline.verify(output)["valido"]:
        raise ValueError("Execucao reprovada pela verificacao")
    files = {name: storage.read(storage.join(output, name))
             for name in ("base_materiais.csv", "mapa_codigos.csv")}
    if any(pipeline.sha256(raw) != manifest["arquivos"][name] for name, raw in files.items()):
        raise ValueError("Hash da execucao invalido")
    base = read_csv(files["base_materiais.csv"])
    mapping = _map(files["mapa_codigos.csv"])
    base_codes = set(base.CODIGO_MATERIAL)
    if previous:
        old = read_csv(verified_file(previous, "base_materiais.csv"))
        old_map = _map(verified_file(previous, "mapa_codigos.csv"))
        absorbed = set(old_map.loc[old_map.SITUACAO == "ABSORVIDO", "CODIGO_ORIGINAL"])
        if absorbed & base_codes:
            raise ValueError("Codigo absorvido nao pode voltar")
        lookup = dict(zip(mapping.CODIGO_ORIGINAL, mapping.CODIGO_SUGERIDO, strict=True))
        if not set(old.CODIGO_MATERIAL) <= base_codes | set(lookup):
            raise ValueError("A execucao descartaria materiais da vigente")
        merged = {row["CODIGO_ORIGINAL"]: row for row in mapping.to_dict("records")}
        for row in old_map.to_dict("records"):
            target = lookup.get(row["CODIGO_SUGERIDO"], row["CODIGO_SUGERIDO"])
            if target not in base_codes:
                raise ValueError("Mapa aponta para codigo ausente")
            row["CODIGO_SUGERIDO"] = target
            if row["CODIGO_ORIGINAL"] != target:
                row["SITUACAO"] = "ABSORVIDO"
            merged.setdefault(row["CODIGO_ORIGINAL"], row)
        files["mapa_codigos.csv"] = pd.DataFrame(merged.values(), columns=mapping.columns).to_csv(index=False, sep=";").encode()
    version = (previous["versao"] if previous else 0) + 1
    target = storage.join(storage.join(root, "versoes"), uuid.uuid4().hex)
    for name, raw in files.items():
        storage.create(storage.join(target, name), raw)
    pointer = {"versao": version, "execucao": output, "tipo": manifest.get("tipo", "saneamento"),
               "prefixo": target, "aprovado_por": actor, "aprovado_em": pipeline.now(),
               "observacao": observation, "materiais": len(base),
               "incorporados": manifest.get("incorporados", previous.get("incorporados", {}) if previous else {}),
               "arquivos": {name: pipeline.sha256(raw) for name, raw in files.items()}}
    raw = json.dumps(pointer, ensure_ascii=False).encode()
    storage.create(storage.join(storage.join(root, "historico"), target.rsplit("/", 1)[-1] + ".json"), raw)
    storage.replace(storage.join(root, "vigente.json"), raw, etag)
    return pointer


def consolidate(actor: str, expected: str | None) -> dict:
    previous, etag = current()
    if previous is None:
        raise ValueError("Aprove a primeira base antes de consolidar cadastros")
    if etag != expected:
        raise FileExistsError("A base vigente mudou")
    base = read_csv(verified_file(previous, "base_materiais.csv"))
    mapping = _map(verified_file(previous, "mapa_codigos.csv"))
    consumed = dict(previous.get("incorporados", {}))
    reserved = set(base.CODIGO_MATERIAL) | set(mapping.CODIGO_ORIGINAL)
    new_prefix = os.environ.get("SANEAMENTO_NOVOS_CADASTROS", "")
    storage.check_allowed(new_prefix, storage.allowed_prefixes())
    rows = []
    for uri in storage.list_files(new_prefix.rstrip("/") + "/"):
        if not uri.endswith(".json"):
            continue
        raw = storage.read(uri)
        digest = pipeline.sha256(raw)
        if uri in consumed:
            if consumed[uri] != digest:
                raise ValueError("Cadastro publicado foi alterado")
            continue
        row = json.loads(raw)["material"]
        if set(row) != set(pipeline.MATERIAL_COLUMNS) or not row["CODIGO_MATERIAL"]:
            raise ValueError("Novo cadastro fora do layout")
        if row["CODIGO_MATERIAL"] in reserved:
            raise ValueError("Codigo novo ja existe ou foi absorvido")
        reserved.add(row["CODIGO_MATERIAL"])
        rows.append(row)
        consumed[uri] = digest
    if not rows:
        return previous
    frame = pd.concat([base, pd.DataFrame(rows)], ignore_index=True)
    files = {"base_materiais.csv": frame.to_csv(index=False, sep=";").encode(),
             "mapa_codigos.csv": mapping.to_csv(index=False, sep=";").encode()}
    output = storage.join(os.environ["SANEAMENTO_SAIDA"], "consolidacao-" + uuid.uuid4().hex)
    for name, raw in files.items():
        storage.create(storage.join(output, name), raw)
    manifest = {"tipo": "consolidacao", "gerado_em": pipeline.now(), "incorporados": consumed,
                "arquivos": {name: pipeline.sha256(raw) for name, raw in files.items()}}
    storage.create(storage.join(output, "manifest.json"), json.dumps(manifest).encode())
    return promote(output, actor, etag, "Consolidacao de cadastros previamente aprovados")
