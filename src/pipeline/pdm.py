"""Leitura estruturada da PDM (Padrao Descritivo de Materiais) a partir das abas recebidas.

A PDM e a autoridade do que e um cadastro correto. Este modulo so le e organiza; nao altera.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cached_property

import pandas as pd

SHEETS = ("CLASSES", "ATRIBUTOS", "GRUPOS_MERCADORIA", "UNIDADES", "NCM_REFERENCIA",
          "SUBSTANTIVOS_SOBRESSALENTES", "SUBSTANTIVOS_CONEXOES", "REGRAS_GERAIS")
NCM_RE = re.compile(r"\d{4}\.\d{2}\.\d{2}")


@dataclass(frozen=True)
class Attribute:
    id_pdm: str
    order: int
    name: str
    required: bool
    when: str  # texto de QUANDO_SE_APLICA ("sempre" = sempre aplicavel)
    format: str | None
    allowed: tuple[str, ...]  # vazio = valor livre (numero, referencia...)

    @property
    def always_applies(self) -> bool:
        return self.when.strip().lower() == "sempre"


@dataclass(frozen=True)
class PdmClass:
    id_pdm: str
    noun: str  # SUBSTANTIVO
    qualifiers: tuple[str, ...]  # QUALIFICADOR (pode haver varios separados por " | ")
    group: str
    unit: str
    ncm: tuple[str, ...]
    identity: str  # ESPECIFICACAO TECNICA | REFERENCIA DO FABRICANTE
    attributes: tuple[Attribute, ...] = field(default=())

    @property
    def by_reference(self) -> bool:
        return self.identity.startswith("REFERENCIA")

    @property
    def required(self) -> tuple[Attribute, ...]:
        return tuple(a for a in self.attributes if a.required)


class Pdm:
    """Acesso as abas da PDM (planilha .xlsx ou tabelas do Athena, ver pipeline.load_pdm)."""

    def __init__(self, sheets: dict[str, pd.DataFrame]):
        self.sheets = sheets

    @cached_property
    def classes(self) -> dict[str, PdmClass]:
        attrs: dict[str, list[Attribute]] = {}
        for r in self.sheets["ATRIBUTOS"].itertuples():
            allowed = tuple(v.strip() for v in str(r.VALORES_PERMITIDOS).split("|")) \
                if pd.notna(r.VALORES_PERMITIDOS) else ()
            attrs.setdefault(r.ID_PDM, []).append(Attribute(
                r.ID_PDM, int(r.ORDEM), r.ATRIBUTO, r.OBRIGATORIO == "S",
                str(r.QUANDO_SE_APLICA), r.FORMATO if pd.notna(r.FORMATO) else None, allowed))
        ncm_ref: dict[str, list[str]] = {}
        for r in self.sheets["NCM_REFERENCIA"].itertuples():
            ncm_ref.setdefault(r.ID_PDM, []).extend(NCM_RE.findall(str(r.NCM)))
        out = {}
        for r in self.sheets["CLASSES"].itertuples():
            quals = tuple(q.strip() for q in str(r.QUALIFICADOR).split("|")) \
                if pd.notna(r.QUALIFICADOR) else ()
            ncm = tuple(dict.fromkeys(NCM_RE.findall(str(r.NCM)) or ncm_ref.get(r.ID_PDM, [])))
            out[r.ID_PDM] = PdmClass(
                r.ID_PDM, r.SUBSTANTIVO, quals, r.GRUPO_MERCADORIA, r.UNIDADE_PADRAO, ncm,
                r.CRITERIO_IDENTIDADE,
                tuple(sorted(attrs.get(r.ID_PDM, []), key=lambda a: a.order)))
        return out

    @cached_property
    def spare_nouns(self) -> tuple[str, ...]:
        return tuple(self.sheets["SUBSTANTIVOS_SOBRESSALENTES"]["SUBSTANTIVO_E_QUALIFICADOR"])

    @cached_property
    def fitting_nouns(self) -> tuple[str, ...]:
        return tuple(self.sheets["SUBSTANTIVOS_CONEXOES"]["SUBSTANTIVO_E_QUALIFICADOR"])

    @cached_property
    def groups(self) -> dict[str, str]:
        g = self.sheets["GRUPOS_MERCADORIA"]
        return dict(zip(g["GRUPO_MERCADORIA"], g["DESCRICAO"], strict=True))

    @cached_property
    def units(self) -> dict[str, str]:
        u = self.sheets["UNIDADES"]
        return dict(zip(u["UNIDADE"], u["DESCRICAO"], strict=True))

    @cached_property
    def all_ncm(self) -> dict[str, set[str]]:
        """NCM citados pela PDM, por classe (abas CLASSES e NCM_REFERENCIA)."""
        out: dict[str, set[str]] = {}
        for r in self.sheets["NCM_REFERENCIA"].itertuples():
            out.setdefault(r.ID_PDM, set()).update(NCM_RE.findall(f"{r.NCM} {r.REGRA}"))
        for c in self.classes.values():
            out.setdefault(c.id_pdm, set()).update(c.ncm)
        return out

    def heads(self) -> dict[str, str]:
        """'SUBSTANTIVO QUALIFICADOR' -> ID_PDM, incluindo as listas de substantivos."""
        out: dict[str, str] = {}
        for c in self.classes.values():
            if c.noun.startswith("("):
                continue
            for q in c.qualifiers or ("",):
                out[f"{c.noun} {q}".strip()] = c.id_pdm
        for n in self.spare_nouns:
            out.setdefault(n, "PDM110")
        for n in self.fitting_nouns:
            out.setdefault(n, "PDM050")
        return out

    def groups_by_identity(self) -> dict[str, str]:
        """Grupo de mercadoria -> criterio de identidade da maioria das suas classes."""
        from collections import Counter

        votes: dict[str, Counter] = {}
        for c in self.classes.values():
            votes.setdefault(c.group, Counter())[c.identity] += 1
        return {g: v.most_common(1)[0][0] for g, v in votes.items()}
