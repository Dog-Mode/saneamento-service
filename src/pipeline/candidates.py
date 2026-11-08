"""Geracao de pares candidatos a duplicata (card M6).

Caminhos:
1. referencia do fabricante: mesma chave sem separadores (sufixos preservados: `HF5220` e
   `HF5220-00` nao sao a mesma chave) e, separadamente, variantes que diferem so por um sufixo
   tipico (`00`, `REVA`, uma letra), na mesma classe;
2. texto identico: registros com o mesmo texto canonico no mesmo bloco;
3. busca textual restrita: os k vizinhos mais parecidos (TF-IDF de caracteres do texto
   canonico) dentro do mesmo bloco (classe da PDM; registros sem classe usam o substantivo);
4. busca por atributos: os k vizinhos com mais atributos extraidos iguais (tokens
   `ATRIBUTO=VALOR` na forma canonica, DN = polegada), no mesmo bloco. Recupera duplicatas
   escritas de forma muito diferente que a busca textual perde em classes repetitivas.

Grupos exatos muito grandes (referencia ou texto repetido em dezenas de registros) sao
limitados e contados: costumam ser valores-lixo, e o produto cartesiano explodiria.

Nenhum candidato nao prova que o material e novo.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

import numpy as np
import pandas as pd

CANDIDATES_VERSION = "2"
SRC_REF, SRC_SUFFIX, SRC_TEXT = "referencia exata", "referencia com sufixo", "texto"
SRC_ATTR, SRC_SAME = "atributos", "texto identico"
COLUMNS = ["rid_a", "rid_b", "fontes", "sim_texto"]
SUFFIX_RE = re.compile(r"0{1,2}|REV[A-Z]|[A-Z]")  # o que pode sobrar no fim da chave


@dataclass
class CandidateConfig:
    k: int = 10  # vizinhos por registro na busca textual
    k_attr: int = 10  # vizinhos por registro na busca por atributos (0 desliga)
    min_sim: float = 0.0  # similaridade minima para manter um vizinho (texto e atributos)
    min_ref_len: int = 4  # referencias muito curtas (ex.: "12") nao geram candidatos
    max_exact_group: int = 30  # grupos exatos maiores sao limitados (provavel valor-lixo)


def _block(records: pd.DataFrame) -> pd.Series:
    cls = records["ID_PDM"].replace("", np.nan)
    return cls.fillna("SEM_CLASSE:" + records["SUBSTANTIVO_NORM"].fillna("?"))


def _group_pairs(ids: list[str], src: str, cap: int) -> tuple[list, bool]:
    """Pares de um grupo exato; acima de `cap`, liga cada registro so aos `cap` seguintes."""
    ids = sorted(ids)
    big = len(ids) > cap
    return [(ids[i], ids[j], src, 1.0) for i in range(len(ids))
            for j in range(i + 1, min(len(ids), i + 1 + cap) if big else len(ids))], big


def _ref_pairs(records: pd.DataFrame, cfg: CandidateConfig, stats: dict) -> list:
    keys = records["REF_KEY"].fillna("")
    sub = records.loc[keys.str.len() >= cfg.min_ref_len, ["_record_id"]].assign(
        K=keys, B=_block(records))
    out = []
    for _, grp in sub.groupby("K"):
        pairs, big = _group_pairs(list(grp["_record_id"]), SRC_REF, cfg.max_exact_group)
        out += pairs
        stats["grupos_referencia_limitados"] += int(big)
    for _, blk in sub.groupby("B"):  # variantes de sufixo so na mesma classe
        by_key = blk.groupby("K")["_record_id"].apply(list).to_dict()
        uniq = sorted(by_key)
        for i, key in enumerate(uniq):
            for other in uniq[i + 1:]:
                if not other.startswith(key):
                    break
                if SUFFIX_RE.fullmatch(other[len(key):]):
                    out += [(*sorted((a, b)), SRC_SUFFIX, 1.0) for a in by_key[key]
                            for b in by_key[other]]
    return out


def knn_pairs(texts: pd.Series, ids: np.ndarray, k: int, analyzer: str = "char_wb",
              min_sim: float = 0.0) -> list[tuple[str, str, float]]:
    """(a, b, similaridade) dos k vizinhos de cada texto por TF-IDF + cosseno.

    `analyzer="char_wb"` usa n-gramas de 2 a 4 caracteres; "tokens" usa os termos separados
    por espaco. Textos vazios sao ignorados; um bloco sem vocabulario devolve lista vazia.
    """
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.neighbors import NearestNeighbors

    texts = texts.fillna("")
    keep = (texts.str.strip() != "").to_numpy()
    texts, ids = texts[keep], ids[keep]
    if len(texts) < 2 or k <= 0:
        return []
    vec = (TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), sublinear_tf=True)
           if analyzer == "char_wb" else TfidfVectorizer(token_pattern=r"\S+", lowercase=False))
    try:
        x = vec.fit_transform(texts)
    except ValueError:  # vocabulario vazio
        return []
    nn = NearestNeighbors(n_neighbors=min(k + 1, len(texts)), metric="cosine").fit(x)
    dist, idx = nn.kneighbors(x)
    out = []
    for i in range(len(ids)):
        for d, j in zip(dist[i], idx[i], strict=True):
            sim = 1.0 - float(d)
            if j != i and sim > 0 and sim >= min_sim:
                a, b = sorted((ids[i], ids[j]))
                out.append((a, b, sim))
    return out


def _block_pairs(records: pd.DataFrame, cfg: CandidateConfig, stats: dict) -> list:
    out = []
    for _, grp in records.groupby(_block(records)):
        if len(grp) < 2:
            continue
        ids = grp["_record_id"].to_numpy()
        for _, same in grp[grp["TEXTO_CANON"].fillna("") != ""].groupby("TEXTO_CANON"):
            if len(same) > 1:
                pairs, big = _group_pairs(list(same["_record_id"]), SRC_SAME, cfg.max_exact_group)
                out += pairs
                stats["grupos_texto_limitados"] += int(big)
        out += [(a, b, SRC_TEXT, s) for a, b, s in
                knn_pairs(grp["TEXTO_CANON"], ids, cfg.k, "char_wb", cfg.min_sim)]
        if cfg.k_attr > 0 and "ATRIBUTOS_TOKENS" in grp:
            sel = grp[grp["ATRIBUTOS_TOKENS"].fillna("").str.count("=") >= 2]  # atributos lidos
            out += [(a, b, SRC_ATTR, s) for a, b, s in
                    knn_pairs(sel["ATRIBUTOS_TOKENS"], sel["_record_id"].to_numpy(), cfg.k_attr,
                              "tokens", cfg.min_sim)]
    return out


def attribute_tokens(attributes: pd.DataFrame, records: pd.DataFrame) -> pd.Series:
    """'CAB=CABECALHO ATRIBUTO=VALOR ...' por registro, so com atributos presentes/inferidos."""
    from src.pipeline.extract import canonical_value
    from src.pipeline.quality import FILLED

    a = attributes[attributes["STATUS_FINAL"].isin(FILLED)]
    tok = [f"{n.replace(' ', '_')}={canonical_value(n, str(v)).replace(' ', '_')}"
           for n, v in zip(a["ATRIBUTO"], a["VALOR"], strict=True)]
    joined = pd.Series(tok, index=a.index).groupby(a["_record_id"]).agg(" ".join)
    head = records.set_index("_record_id")["CABECALHO_PDM"].fillna("").str.replace(" ", "_")
    return (("CAB=" + head) + " " + joined.reindex(head.index).fillna("")).str.strip()


def generate(records: pd.DataFrame, cfg: CandidateConfig | None = None) -> pd.DataFrame:
    """Pares candidatos de um conjunto de registros.

    Para a busca por atributos, `records` precisa da coluna ATRIBUTOS_TOKENS
    (ver `attribute_tokens`); sem ela, so referencia e texto sao usados.
    Colunas: rid_a, rid_b, fontes, sim_texto (vazio = sem par por texto).
    """
    cfg = cfg or CandidateConfig()
    t0 = time.perf_counter()
    stats = {"grupos_referencia_limitados": 0, "grupos_texto_limitados": 0}
    rows = _ref_pairs(records, cfg, stats) + _block_pairs(records, cfg, stats)
    df = pd.DataFrame(rows, columns=["rid_a", "rid_b", "fonte", "sim"])
    if df.empty:
        out = pd.DataFrame(columns=COLUMNS)
    else:
        keys = ["rid_a", "rid_b"]
        fontes = df.groupby(keys)["fonte"].agg(lambda s: " + ".join(sorted(set(s))))
        sim = df[df["fonte"] == SRC_TEXT].groupby(keys)["sim"].max().rename("sim_texto")
        out = fontes.rename("fontes").to_frame().join(sim).reset_index()[COLUMNS]
    out.attrs.update(segundos=round(time.perf_counter() - t0, 2), config=cfg, **stats)
    return out
