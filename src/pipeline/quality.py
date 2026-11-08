"""Ausencias, conflitos e aplicabilidade dos atributos segundo a PDM (card M5, parte 2).

Para cada registro classificado e cada atributo da classe, decide o status final:
- presente / inferido: valor aceito (inferido = por regra explicita da PDM);
- ausente: obrigatorio e aplicavel, mas nao encontrado;
- conflitante / ambiguo / nao interpretavel: ver `extract.py`;
- nao se aplica: a condicao QUANDO_SE_APLICA da PDM exclui o atributo para este item;
- aplicabilidade indeterminada: a condicao depende de outro atributo que nao foi encontrado;
- opcional ausente: atributo opcional nao informado (nao e defeito).

Classe desconhecida gera status explicito `classe indeterminada` no resumo do registro.
Nenhum valor e preenchido aqui: os status sao evidencias para revisao, nao correcoes.
"""

from __future__ import annotations

from collections.abc import Callable

import pandas as pd

from src.pipeline.pdm import Pdm

QUALITY_VERSION = "1"
FILLED = ("presente", "inferido")
DEFECTS = ("ausente", "conflitante", "ambiguo", "nao interpretavel",
           "aplicabilidade indeterminada")


def _val(values: dict[str, tuple[str, str | None]], name: str) -> str | None:
    status, value = values.get(name, ("ausente", None))
    return value if status in FILLED else None


def _tipo_in(*options: str) -> Callable:
    def check(values, head):
        tipo = _val(values, "TIPO")
        return None if tipo is None else any(o in tipo for o in options)
    return check


def _material_in(*options: str) -> Callable:
    def check(values, head):
        mat = _val(values, "MATERIAL")
        return None if mat is None else mat in options
    return check


def _bw(expect: bool) -> Callable:
    def check(values, head):
        if head.startswith("FLANGE"):
            return not expect  # flange nao tem CONEXAO: vale a regra "todas, exceto BW"
        con = _val(values, "CONEXAO")
        return None if con is None else (con == "SOLDA TOPO BW") == expect
    return check


def _one_conductor(values, head):
    n = _val(values, "NUMERO CONDUTORES")
    return None if n is None else n.strip() == "1"


# condicao (texto exato da aba ATRIBUTOS) -> funcao(valores extraidos, cabecalho) -> bool|None
CONDITIONS: dict[str, Callable] = {
    "somente FLANGE": lambda v, h: h.startswith("FLANGE"),
    "todas, exceto FLANGE": lambda v, h: not h.startswith("FLANGE"),
    "somente TE REDUCAO, LUVA REDUCAO e BUCHA REDUCAO":
        lambda v, h: h.startswith(("TE REDUCAO", "LUVA REDUCAO", "BUCHA REDUCAO")),
    "todas, exceto conexões para solda de topo (BW)": _bw(False),
    "somente conexões para solda de topo (BW)": _bw(True),
    "somente cabos de 1 condutor": _one_conductor,
    "somente terminais de OLHAL e FORQUILHA": _tipo_in("OLHAL", "FORQUILHA"),
    "somente MINIDISJUNTOR DIN e CAIXA MOLDADA": _tipo_in("MINIDISJUNTOR DIN", "CAIXA MOLDADA"),
    "somente disjuntor MOTOR": _tipo_in("MOTOR"),
    "somente MINIDISJUNTOR DIN": _tipo_in("MINIDISJUNTOR DIN"),
    "somente VAQUETA e RASPA": _material_in("VAQUETA", "RASPA"),
    "somente CORTE e DESBASTE": _tipo_in("CORTE", "DESBASTE"),
    "somente FLAP": _tipo_in("FLAP"),
    "quando informado pelo fabricante": lambda v, h: None,  # opcional: vale se informado
}


def applies(condition: str, values: dict, head: str) -> bool | None:
    if condition.strip().lower() == "sempre":
        return True
    fn = CONDITIONS.get(condition)
    return fn(values, head) if fn else None


def assess(attrs: pd.DataFrame, heads: pd.Series, pdm: Pdm) -> pd.DataFrame:
    """Acrescenta APLICAVEL, OBRIGATORIO, STATUS_FINAL, REGRA e MOTIVO a tabela longa de
    `extract_frame`. `heads` e o TEXTO_NORM indexado por _record_id."""
    out = attrs.copy()
    meta = {(c.id_pdm, a.name): a for c in pdm.classes.values() for a in c.attributes}
    by_record = {rid: dict(zip(g["ATRIBUTO"], zip(g["STATUS"], g["VALOR"], strict=True),
                               strict=True))
                 for rid, g in out.groupby("_record_id", sort=False)}
    final, rule, reason, applicable, required = [], [], [], [], []
    for rid, r in zip(out["_record_id"], out.itertuples(index=False), strict=True):
        a = meta[(r.ID_PDM, r.ATRIBUTO)]
        ok = applies(a.when, by_record[rid], heads.get(rid, ""))
        kind = "obrigatorio" if a.required else "opcional"
        rule_txt = f"{r.ID_PDM}.{a.name} {kind} ({a.when})"
        applicable.append(ok)
        required.append(a.required)
        if ok is False:
            final.append("nao se aplica")
            reason.append("condicao da PDM nao atendida" + (
                f"; valor '{r.VALOR}' encontrado mesmo assim" if r.STATUS in FILLED else ""))
        elif r.STATUS in FILLED:
            final.append(r.STATUS)
            reason.append(f"{r.FONTE}: {r.EVIDENCIA}")
        elif ok is None and a.when.strip().lower() != "quando informado pelo fabricante":
            final.append("aplicabilidade indeterminada" if a.required else "opcional ausente")
            reason.append("a condicao depende de um atributo nao encontrado")
        elif not a.required or ok is None:
            final.append("opcional ausente" if r.STATUS == "ausente" else r.STATUS)
            reason.append("opcional" if r.STATUS == "ausente" else f"{r.FONTE}: {r.EVIDENCIA}")
        else:
            final.append(r.STATUS)
            reason.append({
                "ausente": "atributo obrigatorio nao encontrado no texto",
                "conflitante": f"valores diferentes no texto: {r.CANDIDATOS}",
                "ambiguo": f"texto nao decide entre: {r.CANDIDATOS}",
                "nao interpretavel": f"valor fora da lista da PDM: '{r.VALOR}'",
            }.get(r.STATUS, r.STATUS))
        rule.append(rule_txt)
    out["OBRIGATORIO"] = required
    out["APLICAVEL"] = applicable
    out["STATUS_FINAL"] = final
    out["REGRA"] = rule
    out["MOTIVO"] = reason
    out["QUALIDADE_VERSAO"] = QUALITY_VERSION
    return out


def record_summary(assessed: pd.DataFrame, classes: pd.DataFrame) -> pd.DataFrame:
    """Uma linha por registro: completude dos obrigatorios aplicaveis e contagem de defeitos."""
    req = assessed[assessed["OBRIGATORIO"] & (assessed["STATUS_FINAL"] != "nao se aplica")]
    g = req.groupby("_record_id")["STATUS_FINAL"]
    summary = pd.DataFrame({
        "obrigatorios_aplicaveis": g.size(),
        "preenchidos": g.apply(lambda s: int(s.isin(FILLED).sum())),
        **{f"n_{d.replace(' ', '_')}": g.apply(lambda s, d=d: int((s == d).sum()))
           for d in DEFECTS},
    })
    summary["completude"] = (summary["preenchidos"] / summary["obrigatorios_aplicaveis"]).round(3)
    out = classes[["ID_PDM", "CLASSE_METODO"]].join(summary, how="left")
    out["STATUS_REGISTRO"] = "completo"
    defects = out[[c for c in out.columns if c.startswith("n_")]].fillna(0).sum(axis=1)
    out.loc[defects > 0, "STATUS_REGISTRO"] = "com pendencias"
    out.loc[out["ID_PDM"].isna(), "STATUS_REGISTRO"] = "classe indeterminada"
    return out
