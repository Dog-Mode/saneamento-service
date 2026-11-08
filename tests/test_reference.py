"""Regra 10 da PDM aplicada a pares, com a PDM em miniatura do conftest."""

from src.pipeline import reference as rf
from src.pipeline.reference import DIFERENTE, INSUFICIENTE, MESMO, RecordView

P = "presente"


def view(rid, cid, head=None, **attrs):
    vals = {}
    for k, v in attrs.items():
        name = k.replace("_", " ")
        if isinstance(v, tuple):  # ("ambiguo", (candidatos))
            vals[name] = (v[0], None, v[1])
        else:
            vals[name] = (P, v, ())
    return RecordView(rid, cid, head, vals)


def bolt(rid, classe=None, **extra):
    base = {"ROSCA": "METRICA GROSSA", "BITOLA": "M12", "COMPRIMENTO": "50MM",
            "MATERIAL": "ACO CARBONO", "ACABAMENTO": "ZINCADO BRANCO"}
    if classe:
        base["CLASSE_RESISTENCIA"] = classe
    base.update(extra)
    return view(rid, "PDM001", "PARAFUSO SEXTAVADO", **base)


def test_caso_do_card_m12x50_88_x_109_x_incompleto(pdm):
    a, b, c = bolt("A", "8.8"), bolt("B"), bolt("C", "10.9")
    assert rf.rule10(a, c, pdm).label == DIFERENTE
    assert rf.rule10(a, c, pdm).conflicts == ["CLASSE RESISTENCIA"]
    # o registro sem classe de resistencia nao decide: nao pode servir de ponte entre A e C
    assert rf.rule10(a, b, pdm).label == INSUFICIENTE
    assert rf.rule10(b, c, pdm).label == INSUFICIENTE
    assert "CLASSE RESISTENCIA" in rf.rule10(a, b, pdm).missing


def test_mesmo_quando_todos_os_obrigatorios_sao_iguais(pdm):
    r = rf.rule10(bolt("A", "8.8"), bolt("B", "8.8"), pdm)
    assert r.label == MESMO and len(r.equal) == 6


def test_ambiguo_compativel_e_insuficiente_incompativel_e_diferente(pdm):
    inox = bolt("A", "8.8", MATERIAL=("ambiguo", ("ACO INOX 304", "ACO INOX 316")))
    assert rf.rule10(inox, bolt("B", "8.8", MATERIAL="ACO INOX 316"), pdm).label == INSUFICIENTE
    assert rf.rule10(inox, bolt("C", "8.8", MATERIAL="ACO CARBONO"), pdm).label == DIFERENTE


def test_classe_diferente_ou_indeterminada(pdm):
    allen = view("X", "PDM002", "PARAFUSO SEXTAVADO INTERNO", BITOLA="M12")
    assert rf.rule10(bolt("A", "8.8"), allen, pdm).label == DIFERENTE
    assert rf.rule10(bolt("A", "8.8"), view("Y", None), pdm).label == INSUFICIENTE


def ref_item(rid, fab, ref, head="TAMPA DESCARGA"):
    attrs = {}
    if fab:
        attrs["FABRICANTE"] = fab
    if ref:
        attrs["REFERENCIA_FABRICANTE"] = ref
    return view(rid, "PDM110", head, **attrs)


def test_classes_por_referencia(pdm):
    same = rf.rule10(ref_item("A", "METSO", "MM0365492"), ref_item("B", "METSO", "MM-0365492"),
                     pdm)
    assert same.label == MESMO
    zeros = rf.rule10(ref_item("A", "SANDVIK", "0014480353"), ref_item("B", "SANDVIK",
                                                                      "14 4803 53"), pdm)
    assert zeros.label == MESMO and "zeros" in zeros.rationale
    suffix = rf.rule10(ref_item("A", "SANDVIK", "HF5220"), ref_item("B", "SANDVIK", "HF5220-00"),
                       pdm)
    assert suffix.label == INSUFICIENTE and "sufixo" in suffix.rationale
    other = rf.rule10(ref_item("A", "METSO", "N1"), ref_item("B", "METSO", "N2"), pdm)
    assert other.label == DIFERENTE
    equivalent = rf.rule10(ref_item("A", "METSO", "N1"), ref_item("B", "SANDVIK", "N1"), pdm)
    assert equivalent.label == DIFERENTE and "regra 13" in equivalent.rationale
    no_fab = rf.rule10(ref_item("A", None, "N1"), ref_item("B", "METSO", "N1"), pdm)
    assert no_fab.label == INSUFICIENTE


def test_cabecalho_generico_nao_decide_especifico_diferente_decide(pdm):
    generic = rf.rule10(ref_item("A", "KSB", "N1", head="TAMPA"),
                        ref_item("B", "KSB", "N1", head="TAMPA DESCARGA"), pdm)
    assert generic.label == INSUFICIENTE
    other = rf.rule10(ref_item("A", "KSB", "N1", head="TAMPA SUCCAO"),
                      ref_item("B", "KSB", "N1", head="TAMPA DESCARGA"), pdm)
    assert other.label == DIFERENTE


def test_terminais_sao_par_sem_ordem(pdm):
    def hose(rid, a, b):
        return view(rid, "PDM011", "MANGUEIRA HIDRAULICA MONTADA", DIAMETRO_INTERNO="3/8POL",
                    TERMINAL_A=a, TERMINAL_B=b)

    swapped = rf.rule10(hose("A", "FEMEA RETA JIC", "FEMEA RETA ORFS"),
                        hose("B", "FEMEA RETA ORFS", "FEMEA RETA JIC"), pdm)
    assert swapped.label == MESMO
    other = rf.rule10(hose("A", "FEMEA RETA JIC", "FEMEA RETA ORFS"),
                      hose("B", "FEMEA RETA JIC", "MACHO RETO NPT"), pdm)
    assert other.label == DIFERENTE


def test_dn_e_polegada_sao_o_mesmo_diametro(pdm):
    def hose(rid, d):
        return view(rid, "PDM011", "MANGUEIRA HIDRAULICA MONTADA", DIAMETRO_INTERNO=d,
                    TERMINAL_A="FEMEA RETA JIC", TERMINAL_B="FEMEA RETA JIC")

    assert rf.rule10(hose("A", "DN10"), hose("B", "3/8POL"), pdm).label == MESMO
    assert rf.rule10(hose("A", "-20"), hose("B", "1.1/4POL"), pdm).label == MESMO
    assert rf.rule10(hose("A", "DN10"), hose("B", "1/2POL"), pdm).label == DIFERENTE


def test_dn_de_tubulacao_e_diferente_de_mangueira(pdm):
    from src.pipeline.extract import canonical_value

    assert canonical_value("DIAMETRO NOMINAL", "DN8") == "1/4POL"  # tubo
    assert canonical_value("DIAMETRO INTERNO", "DN8") == "5/16POL"  # mangueira
    assert canonical_value("DIAMETRO NOMINAL", "-20") == "-20"  # bitola de traco so em mangueira


def test_valor_x_candidatos_ambiguos_compara_na_forma_canonica(pdm):
    def hose(rid, d):
        return view(rid, "PDM011", "MANGUEIRA HIDRAULICA MONTADA", DIAMETRO_INTERNO=d,
                    TERMINAL_A="FEMEA RETA JIC", TERMINAL_B="FEMEA RETA JIC")

    amb = hose("B", ("ambiguo", ("3/8POL", "1/2POL")))
    assert rf.rule10(hose("A", "DN10"), amb, pdm).label == INSUFICIENTE
