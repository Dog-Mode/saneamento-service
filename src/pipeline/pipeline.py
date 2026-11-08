"""Saneamento da base de materiais: le (local, S3 ou Athena), aplica a PDM e grava o resultado.

Etapas:
1. ler a base (xlsx, csv ou tabela do Athena) e a PDM (xlsx ou tabelas do Athena), com todos os
   valores como texto;
2. preparar: normalizacao (normalize.py), classe da PDM (classify.py), atributos extraidos
   (extract.py) e pendencias (quality.py);
3. gerar pares candidatos (referencia, texto e atributos) e decidir cada par pela regra 10 da PDM;
4. unir so com guardrails: a regra diz MESMO, a classe foi confirmada por regra (nao so pelo
   modelo), a uniao nao cria ponte (ligacao completa: todos os pares do grupo sao MESMO) e o grupo
   nao passa do tamanho maximo;
5. gravar a base sanitizada (xlsx), o antes/depois de cada material (jsonl.gz), o log de cada
   decisao com horario, estado do processamento e hash encadeado (jsonl.gz) e o manifesto com os
   hashes de tudo; opcionalmente, publicar as tabelas no Athena (Parquet no S3 + Glue).

A base original nunca e alterada. Consolidacoes sao propostas para revisao humana.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pandas as pd

from src import __version__, storage
from src.pipeline import candidates as cd
from src.pipeline import classify, extract, normalize, quality
from src.pipeline.pdm import SHEETS as PDM_SHEETS
from src.pipeline.pdm import Pdm
from src.pipeline.prepare import Prepared
from src.pipeline.reference import record_views, rule10
from src.storage import athena

REQUIRED = ("CODIGO_MATERIAL", "DESCRICAO_LONGA")
OPTIONAL = ("DESCRICAO_CURTA", "UNIDADE_MEDIDA", "NCM", "GRUPO_MERCADORIA", "FABRICANTE",
            "REFERENCIA_FABRICANTE", "STATUS", "DATA_ULTIMA_MOVIMENTACAO", "ESTOQUE_ATUAL")
OUTPUTS = ("antes_depois.jsonl.gz", "base_sanitizada.xlsx", "log_decisoes.jsonl.gz",
           "manifest.json", "base_materiais.csv", "mapa_codigos.csv")
MATERIAL_COLUMNS = ("CODIGO_MATERIAL", "DESCRICAO_CURTA", "DESCRICAO_LONGA", "UNIDADE_MEDIDA",
                    "NCM", "GRUPO_MERCADORIA", "FABRICANTE", "REFERENCIA_FABRICANTE", "CENTRO",
                    "STATUS", "DATA_CRIACAO", "USUARIO_CRIACAO", "DATA_ULTIMA_MOVIMENTACAO",
                    "ESTOQUE_ATUAL", "PRECO_MEDIO_UNITARIO")
GENESIS = "0" * 64


@dataclass
class Config:
    k: int = 10  # vizinhos de texto por registro
    k_attr: int = 10  # vizinhos por atributos extraidos
    max_group: int = 100  # tamanho maximo de um grupo consolidado


# --- hash encadeado (log de decisoes e auditoria do agente) --------------------------------
def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def chain(prev: str, body: dict) -> tuple[str, str]:
    """Linha JSON com hash encadeado: hash = sha256(hash anterior + corpo canonico)."""
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = sha256((prev + canonical).encode())
    return json.dumps({**body, "hash": digest}, ensure_ascii=False, separators=(",", ":")), digest


def check_chain(lines: list[str]) -> tuple[int, str, str | None]:
    """Recalcula a cadeia. Devolve (linhas lidas, ultimo hash, problema ou None)."""
    prev = GENESIS
    for n, line in enumerate(lines, 1):
        entry = json.loads(line)
        stored = entry.pop("hash", None)
        _, prev = chain(prev, entry)
        if prev != stored or entry.get("seq") != n:
            return n, prev, f"cadeia quebrada na linha {n}"
    return len(lines), prev, None


# --- leitura ------------------------------------------------------------------------------


def read_base(data: bytes, name: str) -> pd.DataFrame:
    """Base de materiais como texto. Aceita xlsx (primeira aba ou BASE_MATERIAIS) e csv."""
    if name.lower().endswith(".csv"):
        df = pd.read_csv(io.BytesIO(data), dtype=str, keep_default_na=False, na_values=[""],
                         sep=None, engine="python", encoding="utf-8-sig")
    else:
        sheets = pd.ExcelFile(io.BytesIO(data)).sheet_names
        sheet = "BASE_MATERIAIS" if "BASE_MATERIAIS" in sheets else sheets[0]
        df = pd.read_excel(io.BytesIO(data), sheet_name=sheet, dtype=str,
                           keep_default_na=False, na_values=[""])
    return validate_base(df)


def load_base(entrada: str) -> tuple[pd.DataFrame, dict]:
    """Base de um arquivo (local ou s3://) ou de uma tabela (athena://banco/tabela)."""
    if athena.is_athena(entrada):
        df, qid = athena.read_table(entrada)
        canonical = df.to_csv(index=False).encode()  # hash do conteudo lido
        return validate_base(df), {"uri": entrada, "sha256": sha256(canonical),
                                   "consulta_athena": qid}
    raw = storage.read(entrada)
    return read_base(raw, entrada), {"uri": entrada, "sha256": sha256(raw)}


def validate_base(df: pd.DataFrame) -> pd.DataFrame:
    df.columns = [str(c).strip().upper() for c in df.columns]
    missing = [c for c in REQUIRED if c not in df.columns]
    if missing:
        raise ValueError(f"Colunas obrigatorias ausentes na base: {missing}")
    df["CODIGO_MATERIAL"] = df["CODIGO_MATERIAL"].str.strip()
    if df["CODIGO_MATERIAL"].isna().any() or (df["CODIGO_MATERIAL"] == "").any():
        raise ValueError("Ha materiais sem CODIGO_MATERIAL")
    dup = df["CODIGO_MATERIAL"][df["CODIGO_MATERIAL"].duplicated()]
    if not dup.empty:
        raise ValueError(f"{dup.size} codigos repetidos na base, ex.: {dup.iloc[0]}")
    for col in OPTIONAL:
        if col not in df.columns:
            df[col] = pd.NA
    df.insert(0, "_record_id", "base:" + df["CODIGO_MATERIAL"])
    return df


def read_pdm(data: bytes) -> Pdm:
    """PDM de uma planilha .xlsx com as abas de PDM_SHEETS."""
    xls = pd.ExcelFile(io.BytesIO(data))
    missing = [s for s in PDM_SHEETS if s not in xls.sheet_names]
    if missing:
        raise ValueError(f"Abas ausentes na PDM: {missing}")
    return check_pdm(Pdm({s: pd.read_excel(xls, sheet_name=s, dtype=str, keep_default_na=False,
                                           na_values=[""]) for s in PDM_SHEETS}))


def check_pdm(pdm: Pdm) -> Pdm:
    # a classificacao liga as listas de substantivos a estas classes
    for cid, nouns in (("PDM110", pdm.spare_nouns), ("PDM050", pdm.fitting_nouns)):
        if nouns and cid not in pdm.classes:
            raise ValueError(f"A PDM tem lista de substantivos, mas nao a classe {cid}")
    return pdm


def load_pdm(uri: str) -> tuple[Pdm, dict]:
    """PDM de uma planilha (local ou s3://) ou das tabelas de um banco do Athena.

    No Athena (athena://banco ou athena://banco/prefixo), cada aba e uma tabela com o mesmo nome
    em minusculas, com o prefixo na frente se houver: athena://materiais/pdm le pdm_classes,
    pdm_atributos, pdm_substantivos_conexoes etc.
    """
    if athena.is_athena(uri):
        sheets, qids = athena.read_tables(uri, PDM_SHEETS)
        canonical = b"".join(sheets[s].to_csv(index=False).encode() for s in PDM_SHEETS)
        return check_pdm(Pdm(sheets)), {"uri": uri, "sha256": sha256(canonical),
                                        "consultas_athena": qids}
    raw = storage.read(uri)
    return read_pdm(raw), {"uri": uri, "sha256": sha256(raw)}


# --- preparacao ---------------------------------------------------------------------------
def prepare(base: pd.DataFrame, pdm: Pdm) -> Prepared:
    """Normaliza, classifica, extrai e avalia cada registro com a PDM recebida."""
    norm = normalize.normalize_base(base, vocab=normalize.noun_vocab(pdm))
    classes = classify.classify_frame(norm, pdm)
    unknown = classes["ID_PDM"].notna() & ~classes["ID_PDM"].isin(list(pdm.classes))
    classes.loc[unknown, ["ID_PDM", "CABECALHO_PDM"]] = None  # pista para classe fora da PDM
    classes.loc[unknown, "CLASSE_METODO"] = "indeterminada"
    records = norm.join(classes).set_index("_record_id", drop=False)
    attrs = quality.assess(extract.extract_frame(records, records["ID_PDM"], pdm),
                           records["TEXTO_NORM"], pdm)
    return Prepared(records, attrs, quality.record_summary(
        attrs, records[["ID_PDM", "CLASSE_METODO"]]))


def candidate_pairs(prep, cfg: Config) -> list[tuple[str, str, str]]:
    """(rid_a, rid_b, fontes) dos candidatos (candidates.py) + vinculos 'USAR COD' do ERP."""
    rec = prep.records.reset_index(drop=True)
    rec["ATRIBUTOS_TOKENS"] = rec["_record_id"].map(cd.attribute_tokens(prep.attributes, rec))
    found = {(a, b): f for a, b, f in cd.generate(rec, cd.CandidateConfig(
        k=cfg.k, k_attr=cfg.k_attr))[["rid_a", "rid_b", "fontes"]].itertuples(index=False)}
    by_code = dict(zip(rec["CODIGO_MATERIAL"], rec["_record_id"], strict=True))
    for rid, target in zip(rec["_record_id"], rec["ALVO_ERP"], strict=True):
        if isinstance(target, str) and target in by_code and by_code[target] != rid:
            key = tuple(sorted((rid, by_code[target])))
            found[key] = " + ".join(filter(None, [found.get(key), "vinculo erp"]))
    return [(a, b, f) for (a, b), f in sorted(found.items())]


# --- decisao com guardrails -----------------------------------------------------------------
@dataclass
class Groups:
    """Grupos com ligacao completa: A~B e B~C nao autorizam A~C sem conferir A~C.

    `links` guarda, por grupo, as decisoes MESMO (seq do log) que sustentam a uniao.
    """

    members: dict[str, set[str]] = field(default_factory=dict)
    root: dict[str, str] = field(default_factory=dict)
    links: dict[str, list[int]] = field(default_factory=dict)

    def of(self, rid: str) -> set[str]:
        return self.members.get(self.root.get(rid, rid), {rid})

    def links_of(self, rid: str) -> list[int]:
        return self.links.get(self.root.get(rid, rid), [])

    def link(self, rid: str, seq: int) -> None:
        """Decisao MESMO entre dois registros que ja estavam no mesmo grupo."""
        self.links.setdefault(self.root.get(rid, rid), []).append(seq)

    def union(self, a: str, b: str, seq: int | None = None) -> None:
        ma, mb = self.of(a), self.of(b)
        ra, rb = self.root.get(a, a), self.root.get(b, b)
        new_root = min(ma | mb)
        links = self.links.pop(ra, []) + self.links.pop(rb, []) + ([seq] if seq else [])
        for old in {ra, rb}:
            self.members.pop(old, None)
        self.members[new_root] = ma | mb
        self.links[new_root] = sorted(links)
        for rid in ma | mb:
            self.root[rid] = new_root


def decide(prep, pdm, pairs, cfg: Config):
    """Decide cada par e une so o que passa pelos guardrails. Devolve grupos, log e revisao."""
    views = record_views(prep)
    for rid, method in zip(prep.records["_record_id"], prep.records["CLASSE_METODO"],
                           strict=True):
        if method == "modelo":  # classe so pelo modelo: nao confirma identidade
            views[rid].id_pdm = None
    groups, log, review = Groups(), [], []
    counts = {"MESMO": 0, "DIFERENTE": 0, "INSUFICIENTE": 0, "unidos": 0, "bloqueados": 0}
    prev = GENESIS
    for seq, (a, b, sources) in enumerate(pairs, 1):
        r = rule10(views[a], views[b], pdm)
        counts[r.label] += 1
        merged, block = False, None
        if r.label == "MESMO":
            ga, gb = groups.of(a), groups.of(b)
            if ga is gb or a in gb:
                merged = True  # ja estao no mesmo grupo
                groups.link(a, seq)
            elif len(ga) + len(gb) > cfg.max_group:
                block = "tamanho maximo do grupo"
            else:
                bad = next(((x, y) for x in sorted(ga) for y in sorted(gb)
                            if rule10(views[x], views[y], pdm).label != "MESMO"), None)
                if bad:
                    block = f"ligacao completa: {bad[0]} x {bad[1]} nao e MESMO"
                else:
                    groups.union(a, b, seq)
                    merged = True
            counts["unidos" if merged else "bloqueados"] += 1
        elif r.label == "INSUFICIENTE":
            review.append((a, b, r.rationale))
        line, prev = chain(prev, {
            "seq": seq, "ts": now(), "a": a, "b": b, "fontes": sources, "decisao": r.label,
            "motivo": r.rationale, "unido": merged, "bloqueio": block,
            "estado": {**counts, "processados": seq, "grupos": len(groups.members)}})
        log.append(line)
    return groups, log, review, counts, prev


# --- saida --------------------------------------------------------------------------------
def _filled(prep) -> dict[str, dict[str, str]]:
    a = prep.attributes
    ok = a[a["STATUS_FINAL"].isin(["presente", "inferido"])]
    out: dict[str, dict[str, str]] = {}
    for rid, name, value in zip(ok["_record_id"], ok["ATRIBUTO"], ok["VALOR"], strict=True):
        out.setdefault(rid, {})[name] = value
    return out


def _survivor(members: list[dict]) -> dict:
    """Codigo sugerido: alvo de vinculo do ERP > ATIVO > mais completo > estoque > menor codigo."""
    targets = {m["ALVO_ERP"] for m in members if isinstance(m["ALVO_ERP"], str)}

    def stock(m):
        try:
            return float(m["ESTOQUE_ATUAL"])
        except (TypeError, ValueError):
            return 0.0
    return min(members, key=lambda m: (m["CODIGO_MATERIAL"] not in targets,
                                       str(m["STATUS"]).upper() != "ATIVO",
                                       -m["_completude"], -stock(m), m["CODIGO_MATERIAL"]))


def _no_nulls(d: dict) -> dict:
    return {k: v for k, v in d.items() if not (v is None or (pd.api.types.is_scalar(v)
                                                             and pd.isna(v)))}


def build_outputs(prep, pdm, groups: Groups, review, original_cols: list[str]
                  ) -> tuple[dict[str, pd.DataFrame], list[dict]]:
    """Abas da planilha e o antes/depois de cada material da base sanitizada."""
    rec = prep.records
    filled = _filled(prep)
    completeness = prep.summary["completude"].fillna(0.0)
    rows = rec.reset_index(drop=True).to_dict("records")
    by_rid = {r["_record_id"]: {**r, "_completude": float(completeness.get(r["_record_id"], 0))}
              for r in rows}
    order = {cid: [x.name for x in c.attributes] for cid, c in pdm.classes.items()}
    base, mapping, changes = [], [], []
    seen: set[str] = set()
    for rid in rec["_record_id"]:
        if rid in seen:
            continue
        ids = sorted(groups.of(rid))
        seen.update(ids)
        members = [by_rid[i] for i in ids]
        best = _survivor(members)
        cid = best["ID_PDM"] if isinstance(best["ID_PDM"], str) else None
        cls = pdm.classes.get(cid) if cid else None
        values = dict(filled.get(best["_record_id"], {}))
        completed = []
        for name in order.get(cid, []):
            if name not in values:  # completa com outro membro so se houver um unico valor
                opts = {filled.get(m["_record_id"], {}).get(name) for m in members} - {None}
                if len(opts) == 1:
                    values[name] = opts.pop()
                    completed.append(name)
        if cls is not None:
            head = best["CABECALHO_PDM"] if isinstance(best["CABECALHO_PDM"], str) else cls.noun
            desc = "; ".join([head] + [f"{n}: {values[n]}" for n in order[cid] if n in values])
        else:
            desc = best["TEXTO_NORM"]
        missing = [n for n in (x.name for x in cls.required) if n not in values] if cls else []
        codes = [m["CODIGO_MATERIAL"] for m in members]
        base.append({
            "CODIGO_SUGERIDO": best["CODIGO_MATERIAL"], "CODIGOS_ORIGEM": ", ".join(codes),
            "QTD_ORIGEM": len(codes),
            "SITUACAO": "CONSOLIDADO" if len(codes) > 1 else "MANTIDO",
            "ID_PDM": cid, "DESCRICAO_PADRAO_PDM": desc,
            "DESCRICAO_ORIGINAL": best["DESCRICAO_LONGA"],
            "UNIDADE_PDM": cls.unit if cls else None, "UNIDADE_ORIGINAL": best["UNIDADE_MEDIDA"],
            "NCM": best["NCM_NORM"], "GRUPO_MERCADORIA_PDM": cls.group if cls else None,
            "FABRICANTE": best["FABRICANTE_NORM"],
            "REFERENCIA_FABRICANTE": best["REFERENCIA_FABRICANTE"]
            if isinstance(best["REFERENCIA_FABRICANTE"], str) else best["REF_TEXTO"],
            "ATRIBUTOS_COMPLETADOS_DE_OUTRO_CODIGO": ", ".join(completed),
            "ATRIBUTOS_OBRIGATORIOS_FALTANDO": ", ".join(missing),
            "STATUS_ORIGINAL": best["STATUS"]})
        changes.append({"ts": now(), "codigo_sugerido": best["CODIGO_MATERIAL"],
                        "situacao": base[-1]["SITUACAO"],
                        "antes": [_no_nulls({c: m[c] for c in original_cols}) for m in members],
                        "depois": _no_nulls(base[-1]),
                        "decisoes_mesmo": groups.links_of(rid)})
        for m in members:
            mapping.append({"CODIGO_ORIGINAL": m["CODIGO_MATERIAL"],
                            "CODIGO_SUGERIDO": best["CODIGO_MATERIAL"],
                            "SITUACAO": "MANTIDO" if len(codes) == 1 else
                            "SOBREVIVENTE" if m is best else "ABSORVIDO"})
    code = rec.set_index("_record_id")["CODIGO_MATERIAL"]
    text = rec.set_index("_record_id")["DESCRICAO_LONGA"]
    rev = pd.DataFrame([{"CODIGO_A": code[a], "CODIGO_B": code[b], "MOTIVO": why,
                         "DESCRICAO_A": text[a], "DESCRICAO_B": text[b]} for a, b, why in review],
                       columns=["CODIGO_A", "CODIGO_B", "MOTIVO", "DESCRICAO_A", "DESCRICAO_B"])
    return {"BASE_SANITIZADA": pd.DataFrame(base), "MAPA_CODIGOS": pd.DataFrame(mapping),
            "REVISAO": rev}, changes


def material_csv(sheets: dict[str, pd.DataFrame], original: pd.DataFrame) -> bytes:
    """Layout original; estoque e preco permanecem os do sobrevivente, sem soma inferida."""
    originals = original.set_index("CODIGO_MATERIAL").to_dict("index")
    rows = []
    for proposed in sheets["BASE_SANITIZADA"].to_dict("records"):
        code = proposed["CODIGO_SUGERIDO"]
        row = {column: originals[code].get(column) for column in MATERIAL_COLUMNS}
        description = proposed["DESCRICAO_PADRAO_PDM"]
        short = " ".join(part.split(": ", 1)[-1] for part in description.split("; "))
        if len(short) > 40:
            cut = short[:41].rfind(" ")
            short = short[:cut if cut > 0 else 40].rstrip()
        row.update(CODIGO_MATERIAL=code, DESCRICAO_CURTA=short, DESCRICAO_LONGA=description,
                   UNIDADE_MEDIDA=proposed["UNIDADE_PDM"] or proposed["UNIDADE_ORIGINAL"],
                   NCM=proposed["NCM"], FABRICANTE=proposed["FABRICANTE"],
                   REFERENCIA_FABRICANTE=proposed["REFERENCIA_FABRICANTE"],
                   GRUPO_MERCADORIA=proposed["GRUPO_MERCADORIA_PDM"] or row["GRUPO_MERCADORIA"])
        rows.append(row)
    return pd.DataFrame(rows, columns=MATERIAL_COLUMNS).to_csv(index=False, sep=";").encode()


def _excel_safe(df: pd.DataFrame) -> pd.DataFrame:
    """Texto que comeca com = + - @ viraria formula no Excel: prefixa com apostrofo."""
    def fix(v):
        return "'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else v
    return df.apply(lambda col: col.map(fix))


def to_xlsx(sheets: dict[str, pd.DataFrame], resumo: dict) -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        pd.DataFrame(list(resumo.items()), columns=["item", "valor"]).to_excel(
            xw, sheet_name="RESUMO", index=False)
        for name, df in sheets.items():
            _excel_safe(df).to_excel(xw, sheet_name=name, index=False)
    return buf.getvalue()


# --- orquestracao -------------------------------------------------------------------------
def sanitize(entrada: str, pdm_uri: str, saida: str, cfg: Config | None = None,
             athena_db: str | None = None, sobrescrever: bool = False) -> dict:
    """Le `entrada` (arquivo local, s3:// ou athena://banco/tabela) e a PDM (arquivo .xlsx ou
    athena://banco[/prefixo]), saneia e grava os arquivos em `saida`. Com `athena_db`, tambem
    publica as tabelas no Athena (saida no S3).

    Uma pasta com resultado anterior nao e sobrescrita (a menos que `sobrescrever`), para que
    nenhuma trilha de auditoria seja perdida.
    """
    cfg = cfg or Config()
    t0, started = time.perf_counter(), now()
    if athena_db is not None:
        athena.check_name(athena_db)
        if not storage.is_s3(saida):
            raise ValueError("Para publicar no Athena, a saida precisa ser um prefixo s3://")
    if not sobrescrever and storage.exists(storage.join(saida, "manifest.json")):
        raise FileExistsError(f"Ja existe um saneamento em {saida}; use outra pasta de saida")
    base, origem = load_base(entrada)
    pdm, origem_pdm = load_pdm(pdm_uri)
    prep = prepare(base, pdm)
    pairs = candidate_pairs(prep, cfg)
    groups, log, review, counts, head = decide(prep, pdm, pairs, cfg)
    sheets, changes = build_outputs(prep, pdm, groups, review,
                                    [c for c in base.columns if c != "_record_id"])
    out = sheets["BASE_SANITIZADA"]
    resumo = {"materiais_originais": len(base), "materiais_sanitizados": len(out),
              "grupos_consolidados": int((out["QTD_ORIGEM"] > 1).sum()),
              "codigos_absorvidos": int(len(base) - len(out)),
              "pares_avaliados": len(pairs), "pares_mesmo": counts["MESMO"],
              "pares_diferente": counts["DIFERENTE"], "pares_para_revisao": counts["INSUFICIENTE"],
              "unioes_bloqueadas_por_guardrail": counts["bloqueados"],
              "sem_classe_confirmada": int((~prep.records["CLASSE_METODO"].isin(
                  ["cabecalho", "substantivo", "pista"])).sum())}
    def jsonl_gz(lines: list[str]) -> bytes:
        return gzip.compress(("\n".join(lines) + "\n").encode(), mtime=0)

    files = {"base_sanitizada.xlsx": to_xlsx(sheets, resumo),
             "antes_depois.jsonl.gz": jsonl_gz([json.dumps(c, ensure_ascii=False, default=str)
                                                for c in changes]),
             "log_decisoes.jsonl.gz": jsonl_gz(log)}
    files["base_materiais.csv"] = material_csv(sheets, base)
    files["mapa_codigos.csv"] = sheets["MAPA_CODIGOS"].to_csv(index=False, sep=";").encode()
    resumo["estoque"] = "Mantido o estoque do sobrevivente; totais do grupo exigem revisao humana."
    if athena_db is not None:
        files |= athena.parquet_files(sheets)
    publish_file = storage.write if sobrescrever else storage.create
    for name, data in files.items():
        publish_file(storage.join(saida, name), data)
    tables = athena.register(athena_db, saida, sheets) if athena_db is not None else []
    manifest = {"iniciado_em": started, "gerado_em": now(),
                "versao": __version__, "versoes_etapas": prep.versions,
                "entrada": origem, "pdm": origem_pdm,
                "config": cfg.__dict__, "resumo": resumo,
                "log": {"decisoes": len(log), "hash_final": head},
                "arquivos": {n: sha256(d) for n, d in files.items()},
                "tabelas_athena": tables,
                "observacao": "consolidacoes sao propostas para revisao humana; a base original "
                              "nao foi alterada"}
    raw_manifest = json.dumps(manifest, ensure_ascii=False, indent=2).encode()
    publish_file(storage.join(saida, "manifest.json"), raw_manifest)
    return {**resumo, "segundos": round(time.perf_counter() - t0, 1), "entrada": origem,
            "saida": saida, "manifesto_sha256": sha256(raw_manifest),
            "arquivos": {storage.join(saida, n): h for n, h in manifest["arquivos"].items()},
            "tabelas_athena": tables}


def verify(saida: str) -> dict:
    """Confere os hashes do manifesto, a cadeia do log de decisoes e o antes/depois."""
    manifest = json.loads(storage.read(storage.join(saida, "manifest.json")))
    resumo, problems, read = manifest["resumo"], [], {}
    for name, expected in manifest["arquivos"].items():
        try:
            read[name] = storage.read(storage.join(saida, name))
        except Exception:  # noqa: BLE001 - arquivo ausente ou ilegivel vira problema relatado
            problems.append(f"{name}: arquivo ausente")
            continue
        if sha256(read[name]) != expected:
            problems.append(f"{name}: hash diferente do manifesto")
    n = 0
    if "log_decisoes.jsonl.gz" in read:
        n, last, problem = check_chain(
            gzip.decompress(read["log_decisoes.jsonl.gz"]).decode().splitlines())
        if problem:
            problems.append(f"log: {problem}")
        elif n != manifest["log"]["decisoes"] or last != manifest["log"]["hash_final"]:
            problems.append("log: quantidade ou hash final diferente do manifesto")
    if "antes_depois.jsonl.gz" in read:
        changes = [json.loads(x) for x in
                   gzip.decompress(read["antes_depois.jsonl.gz"]).decode().splitlines()]
        if (len(changes) != resumo["materiais_sanitizados"]
                or sum(len(c["antes"]) for c in changes) != resumo["materiais_originais"]):
            problems.append("antes_depois: quantidades diferentes do resumo")
    else:
        problems.append("antes_depois.jsonl.gz: ausente do manifesto")
    return {"valido": not problems, "problemas": problems, "decisoes": n, "resumo": resumo}
