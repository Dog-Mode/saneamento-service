"""Regra 10 da PDM aplicada a um par de registros.

Rotulos:
- MESMO: mesma classe e cabecalho, atributos obrigatorios iguais; nas classes por referencia,
  mesmo fabricante e mesma referencia;
- DIFERENTE: classe ou cabecalho diferentes, ou conflito num atributo obrigatorio, ou
  referencias diferentes do mesmo fabricante, ou fabricantes diferentes (equivalencia nao e
  duplicidade, regra 13);
- INSUFICIENTE: sem conflito, mas falta informacao para decidir (ausente, ambiguo...).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from src.pipeline.extract import POSITIONAL, canonical_value
from src.pipeline.normalize import compare_refs, fold, ref_key
from src.pipeline.pdm import Pdm
from src.pipeline.prepare import Prepared
from src.pipeline.quality import FILLED

MESMO, DIFERENTE, INSUFICIENTE = "MESMO", "DIFERENTE", "INSUFICIENTE"


@dataclass
class RecordView:
    """O que a regra 10 precisa saber de um registro."""

    rid: str
    id_pdm: str | None
    head: str | None
    attrs: dict[str, tuple[str, str | None, tuple[str, ...]]] = field(default_factory=dict)


@dataclass
class RuleResult:
    label: str
    rationale: str
    equal: list[str]
    conflicts: list[str]
    missing: list[str]


def _same_value(name: str, a: str, b: str) -> bool:
    if name in ("REFERENCIA FABRICANTE", "REFERENCIA"):
        return ref_key(a) == ref_key(b)
    return canonical_value(name, fold(a)) == canonical_value(name, fold(b))


def rule10(a: RecordView, b: RecordView, pdm: Pdm) -> RuleResult:
    """Aplica a regra 10 da PDM a um par. Valor desconhecido nunca conta como concordancia."""
    if a.id_pdm is None or b.id_pdm is None:
        return RuleResult(INSUFICIENTE, "classe indeterminada em pelo menos um registro", [], [],
                          ["classe"])
    if a.id_pdm != b.id_pdm:
        return RuleResult(DIFERENTE, f"classes diferentes ({a.id_pdm} x {b.id_pdm})", [],
                          ["classe"], [])
    cls = pdm.classes[a.id_pdm]
    head_missing = []
    if cls.noun.startswith("(") and a.head and b.head and a.head != b.head:
        specific = len(a.head.split()) > 1 and len(b.head.split()) > 1
        if specific or a.head.split()[0] != b.head.split()[0]:
            return RuleResult(DIFERENTE, f"substantivos diferentes ({a.head} x {b.head})", [],
                              ["cabecalho"], [])
        head_missing = ["cabecalho"]  # TAMPA x TAMPA PRESSAO: o generico nao decide
    if cls.by_reference:
        r = _rule_reference(a, b)
        if head_missing and r.label == MESMO:
            return RuleResult(INSUFICIENTE, f"{r.rationale}, mas cabecalho generico de um lado "
                              f"({a.head} x {b.head})", r.equal, r.conflicts, head_missing)
        return r
    equal, conflicts, missing = [], [], list(head_missing)
    names = {x.name for x in cls.required}
    unordered = tuple(sorted(POSITIONAL)) if POSITIONAL <= names else ()  # terminais: sem ordem
    if unordered:
        ta = [a.attrs.get(n, ("ausente", None, ())) for n in unordered]
        tb = [b.attrs.get(n, ("ausente", None, ())) for n in unordered]
        if all(s in FILLED for s, _, _ in ta + tb):
            sa = sorted(fold(v) for _, v, _ in ta)
            sb = sorted(fold(v) for _, v, _ in tb)
            (equal if sa == sb else conflicts).append(" + ".join(unordered))
        else:
            missing.append(" + ".join(unordered))
    for attr in cls.required:
        if attr.name in unordered:
            continue
        sa, va, ca = a.attrs.get(attr.name, ("ausente", None, ()))
        sb, vb, cb = b.attrs.get(attr.name, ("ausente", None, ()))
        if sa == "nao se aplica" and sb == "nao se aplica":
            continue
        if sa in FILLED and sb in FILLED:
            (equal if _same_value(attr.name, va, vb) else conflicts).append(attr.name)
        elif sa in FILLED and cb:  # 304 x {304,316}: falta; 304 x {CARBONO}: conflito
            compatible = any(_same_value(attr.name, va, c) for c in cb)
            (missing if compatible else conflicts).append(attr.name)
        elif sb in FILLED and ca:
            compatible = any(_same_value(attr.name, vb, c) for c in ca)
            (missing if compatible else conflicts).append(attr.name)
        else:
            missing.append(attr.name)
    if conflicts:
        return RuleResult(DIFERENTE, "conflito em atributo obrigatorio: " + ", ".join(conflicts),
                          equal, conflicts, missing)
    if missing:
        return RuleResult(INSUFICIENTE, "sem conflito, mas falta: " + ", ".join(missing),
                          equal, conflicts, missing)
    return RuleResult(MESMO, f"mesma classe e {len(equal)} atributos obrigatorios iguais",
                      equal, conflicts, missing)


def _rule_reference(a: RecordView, b: RecordView) -> RuleResult:
    fa = a.attrs.get("FABRICANTE", ("ausente", None, ()))
    fb = b.attrs.get("FABRICANTE", ("ausente", None, ()))
    ra = a.attrs.get("REFERENCIA FABRICANTE", ("ausente", None, ()))
    rb = b.attrs.get("REFERENCIA FABRICANTE", ("ausente", None, ()))
    fab_ok = fa[0] in FILLED and fb[0] in FILLED
    ref_ok = ra[0] in FILLED and rb[0] in FILLED
    if fab_ok and fold(fa[1]) != fold(fb[1]):
        return RuleResult(DIFERENTE, f"fabricantes diferentes ({fa[1]} x {fb[1]}); equivalencia "
                          "nao e duplicidade (regra 13)", [], ["FABRICANTE"], [])
    if not ref_ok:
        return RuleResult(INSUFICIENTE, "referencia do fabricante ausente em pelo menos um", [],
                          [], ["REFERENCIA FABRICANTE"])
    cmp = compare_refs(ref_key(ra[1]), ref_key(rb[1]))
    if cmp == "divergentes":
        return RuleResult(DIFERENTE, f"referencias diferentes ({ra[1]} x {rb[1]})",
                          ["FABRICANTE"] if fab_ok else [], ["REFERENCIA FABRICANTE"], [])
    if cmp == "uma contem a outra (sufixo)":
        return RuleResult(INSUFICIENTE, f"referencias diferem so no sufixo ({ra[1]} x {rb[1]}); "
                          "revisar se o sufixo muda o item", ["FABRICANTE"] if fab_ok else [],
                          [], ["REFERENCIA FABRICANTE"])
    if not fab_ok:
        return RuleResult(INSUFICIENTE, f"mesma referencia ({cmp}), mas fabricante ausente",
                          ["REFERENCIA FABRICANTE"], [], ["FABRICANTE"])
    return RuleResult(MESMO, f"mesmo fabricante e mesma referencia ({cmp})",
                      ["FABRICANTE", "REFERENCIA FABRICANTE"], [], [])


def record_views(prep: Prepared) -> dict[str, RecordView]:
    a = prep.attributes
    attrs: dict[str, dict] = {}
    for rid, name, status, value, cands in zip(a["_record_id"], a["ATRIBUTO"], a["STATUS_FINAL"],
                                               a["VALOR"], a["CANDIDATOS"], strict=True):
        cand = tuple(c for c in str(cands).split(" | ") if c) if isinstance(cands, str) else ()
        attrs.setdefault(rid, {})[name] = (status, value if isinstance(value, str) else None,
                                           cand)
    rec = prep.records
    return {rid: RecordView(rid, cid if isinstance(cid, str) else None,
                            head if isinstance(head, str) else None, attrs.get(rid, {}))
            for rid, cid, head in zip(rec["_record_id"], rec["ID_PDM"], rec["CABECALHO_PDM"],
                                      strict=True)}
