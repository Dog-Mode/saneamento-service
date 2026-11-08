"""Classificacao de cada registro numa classe da PDM (card M5, parte 2).

Duas camadas:
1. **Regras** sobre o texto normalizado: substantivo (primeira palavra) e qualificadores da
   PDM nas palavras seguintes. Empates sao desfeitos pela posicao do qualificador (mais perto
   do substantivo vence) e, so depois, pelo grupo de mercadoria (evidencia fraca: a EDA mostrou
   804 registros com grupo incoerente).
2. **Modelo** (TF-IDF de caracteres + regressao logistica) treinado nos registros que as
   regras resolveram, usado so para o que as regras deixaram em aberto e so com probabilidade
   alta. Abaixo do limiar, a classe fica indeterminada: nao se chuta.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np
import pandas as pd

from src.pipeline.pdm import Pdm

CLASSIFY_VERSION = "4"
WINDOW = 10  # palavras apos o substantivo onde os qualificadores sao procurados

# Pistas fora do cabecalho: (classe resolvida, padrao no texto, classe corrigida)
HINTS: list[tuple[str, str, str]] = [
    ("PDM010", r"\bTERMINAL [AB]\b|\bTERMINAIS\b|\bMONTADA\b", "PDM011"),
]
# Substantivo ambiguo sem qualificador: (substantivo, padrao no texto, classe)
NOUN_HINTS: list[tuple[str, str, str]] = [
    ("PARAFUSO", r"\bTIPO CABECA\b|\b(?:CILINDRICA|ABAULADA|ESCAREADA)\b", "PDM002"),
    ("PARAFUSO", r"\b(?:DIN 93[13]|ASME B18\.2\.1)\b", "PDM001"),
    ("ROLAMENTO", r"\bRIGIDO\b", "PDM020"),
    ("ROLAMENTO", r"\bAUTOCOMPENSADOR\b", "PDM021"),
    ("ROLAMENTO", r"\bCONICOS?\b", "PDM022"),
    ("JUNTA", r"\bESPIRAL", "PDM033"),
    ("JUNTA", r"\bTIPO FACE\b|\b(?:FF|RF)\b", "PDM034"),  # so a junta plana tem face
    # serie da referencia do rolamento (ISO 15): 6xxx rigido de esferas, 22xxx/23xxx
    # autocompensador de rolos, 302xx/303xx/322xx/323xx rolos conicos
    ("ROLAMENTO", r"\b6[0-4]\d{2}(?![\d])", "PDM020"),
    ("ROLAMENTO", r"\b2[23]\d{3}(?![\d])", "PDM021"),
    ("ROLAMENTO", r"\b3[02][23]\d{2}(?![\d])", "PDM022"),
    ("MANGUEIRA", r"\bSAE 100R|\bEN 85[36]\b", "PDM010"),
]


@dataclass(frozen=True)
class Head:
    noun: str
    qualifiers: tuple[str, ...]
    id_pdm: str
    group: str


def build_heads(pdm: Pdm) -> dict[str, list[Head]]:
    heads: dict[str, list[Head]] = {}
    for name, id_pdm in pdm.heads().items():
        words = name.split()
        group = pdm.classes[id_pdm].group
        heads.setdefault(words[0], []).append(Head(words[0], tuple(words[1:]), id_pdm, group))
    return heads


def _token_match(q: str, token: str) -> bool:
    """Qualificador presente: igual, plural (ESFERA~ESFERAS) ou forma longa de radical com
    6+ letras (ESPIRAL~ESPIRALADA). Genero diferente nao casa (INTERNO != INTERNA)."""
    if q == token or q + "S" == token or token + "S" == q:
        return True
    short, long_ = sorted((q, token), key=len)
    return len(short) >= 6 and long_.startswith(short) and len(long_) - len(short) >= 3


def _positions(qualifiers: tuple[str, ...], window: list[str]) -> list[int] | None:
    """Posicoes dos qualificadores na janela, em ordem e no maximo 1 palavra entre eles."""
    out: list[int] = []
    start = 0
    for q in qualifiers:
        hit = next((i for i in range(start, len(window)) if _token_match(q, window[i])), None)
        if hit is None or (out and hit - out[-1] > 2):
            return None
        out.append(hit)
        start = hit + 1
    return out


@dataclass
class Decision:
    id_pdm: str | None
    method: str  # cabecalho | substantivo | pista | modelo | indeterminada
    confidence: float
    reason: str
    head: str | None = None  # "SUBSTANTIVO QUALIFICADOR" reconhecido (regra 10 da PDM)


def classify_rules(text_norm: str, group: str | None, heads: dict[str, list[Head]]) -> Decision:
    tokens = re.findall(r"[A-Z0-9][A-Z0-9\-/]*", text_norm)
    if not tokens:
        return Decision(None, "indeterminada", 0.0, "texto vazio")
    noun, window = tokens[0], tokens[1: 1 + WINDOW]
    cands = heads.get(noun)
    if not cands:
        return Decision(None, "indeterminada", 0.0, f"substantivo '{noun}' fora da PDM")

    matched = []
    for h in cands:
        pos = _positions(h.qualifiers, window)
        if pos is not None:
            first = min(pos) if pos else WINDOW
            matched.append((len(h.qualifiers), -first, h.group == group, h))
    specific = [m for m in matched if m[0] > 0]
    if specific:
        specific.sort(key=lambda m: (m[0], m[1], m[2]), reverse=True)
        best = specific[0]
        ties = {m[3].id_pdm for m in specific if m[:2] == best[:2]}
        if len(ties) > 1:
            same_group = {m[3].id_pdm for m in specific if m[:2] == best[:2] and m[2]}
            if len(same_group) == 1:
                cid = same_group.pop()
                head = next(m[3] for m in specific
                            if m[:2] == best[:2] and m[2] and m[3].id_pdm == cid)
                return Decision(cid, "cabecalho", 0.8,
                                f"empate de qualificadores desfeito pelo grupo {group}",
                                " ".join((noun, *head.qualifiers)))
            return Decision(None, "indeterminada", 0.0,
                            f"qualificadores empatados entre {sorted(ties)}")
        cid = best[3].id_pdm
        head_txt = " ".join((noun, *best[3].qualifiers))
        decision = Decision(cid, "cabecalho", 1.0, f"'{head_txt}' no inicio do texto", head_txt)
    else:
        bare = {m[3].id_pdm for m in matched}  # cabecalhos so com o substantivo (PORCA, LUVA)
        all_ids = {h.id_pdm for h in cands}
        if len(all_ids) == 1:
            cid = all_ids.pop()
            decision = Decision(cid, "substantivo", 0.9, f"'{noun}' so existe em {cid}", noun)
        else:
            hinted = [c for n, pat, c in NOUN_HINTS if n == noun and re.search(pat, text_norm)]
            if len(set(hinted)) == 1:
                decision = Decision(hinted[0], "pista", 0.8,
                                    f"'{noun}' ambiguo; pista no texto indica {hinted[0]}", noun)
            elif len(bare) == 1:
                cid = bare.pop()
                decision = Decision(cid, "substantivo", 0.7,
                                    f"'{noun}' sem qualificador; classe sem qualificador {cid}",
                                    noun)
            else:
                return Decision(None, "indeterminada", 0.0,
                                f"'{noun}' sem qualificador; candidatas {sorted(all_ids)}")
    for src, pat, dst in HINTS:
        if decision.id_pdm == src and re.search(pat, text_norm):
            dst_heads = [h for h in cands if h.id_pdm == dst]
            head = max(dst_heads, key=lambda h: len(h.qualifiers), default=None)
            return Decision(dst, "pista", 0.9, f"{src} com pista '{pat}' no texto -> {dst}",
                            " ".join((head.noun, *head.qualifiers)) if head else noun)
    return decision


def classify_frame(df: pd.DataFrame, pdm: Pdm, use_model: bool = True,
                   min_proba: float = 0.9, seed: int = 42) -> pd.DataFrame:
    """Devolve ID_PDM, CLASSE_METODO, CLASSE_CONFIANCA, CLASSE_MOTIVO para cada linha de df.

    df precisa das colunas TEXTO_NORM, TEXTO_CANON e GRUPO_MERCADORIA (ver normalize_base).
    """
    heads = build_heads(pdm)
    decisions = [classify_rules(t, g, heads)
                 for t, g in zip(df["TEXTO_NORM"], df["GRUPO_MERCADORIA"], strict=True)]
    out = pd.DataFrame({
        "ID_PDM": [d.id_pdm for d in decisions],
        "CLASSE_METODO": [d.method for d in decisions],
        "CLASSE_CONFIANCA": [d.confidence for d in decisions],
        "CLASSE_MOTIVO": [d.reason for d in decisions],
        "CABECALHO_PDM": [d.head for d in decisions],
    }, index=df.index)
    if use_model:
        open_ = out["ID_PDM"].isna()
        train = out["CLASSE_METODO"].isin(["cabecalho", "substantivo", "pista"])
        if open_.any() and train.sum() > 50:
            model = ClassModel(seed=seed).fit(df.loc[train], out.loc[train, "ID_PDM"])
            pred, proba = model.predict(df.loc[open_])
            accept = proba >= min_proba
            idx = df.index[open_]
            out.loc[idx[accept], "ID_PDM"] = pred[accept]
            out.loc[idx[accept], "CLASSE_METODO"] = "modelo"
            out.loc[idx[accept], "CLASSE_CONFIANCA"] = proba[accept].round(3)
            out.loc[idx[accept], "CLASSE_MOTIVO"] = [
                f"modelo TF-IDF+LogReg, probabilidade {p:.2f}" for p in proba[accept]]
            out.loc[idx[accept], "CABECALHO_PDM"] = None  # modelo nao reconhece o cabecalho
            out.loc[idx[~accept], "CLASSE_MOTIVO"] += [
                f"; modelo abaixo do limiar ({p:.2f} < {min_proba})" for p in proba[~accept]]
    out["CLASSE_VERSAO"] = CLASSIFY_VERSION
    return out


class ClassModel:
    """TF-IDF de caracteres do texto canonico + token do grupo -> regressao logistica."""

    def __init__(self, seed: int = 42):
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.linear_model import LogisticRegression

        self.vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), min_df=2,
                                   sublinear_tf=True)
        self.clf = LogisticRegression(max_iter=2000, C=5.0, random_state=seed)

    @staticmethod
    def _text(df: pd.DataFrame) -> pd.Series:
        return df["TEXTO_CANON"] + " GRUPO_" + df["GRUPO_MERCADORIA"].fillna("NA")

    def fit(self, df: pd.DataFrame, y: pd.Series) -> ClassModel:
        self.clf.fit(self.vec.fit_transform(self._text(df)), y)
        return self

    def predict(self, df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        proba = self.clf.predict_proba(self.vec.transform(self._text(df)))
        best = proba.argmax(axis=1)
        return self.clf.classes_[best], proba.max(axis=1)
