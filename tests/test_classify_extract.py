"""Testes do card M5 (parte 2) com uma PDM em miniatura, sem depender das planilhas."""

import pandas as pd
import pytest

from src.pipeline import classify, extract, normalize, quality
from src.pipeline.pdm import Pdm

VOCAB = ("PARAFUSO", "VALVULA", "FLANGE", "TE", "COTOVELO", "CABO", "TAMPA")


def norm(text: str) -> str:
    return normalize.normalize_text(normalize.fold(text), VOCAB)[0]


def run(pdm: Pdm, cid: str, text: str, **ctx) -> pd.DataFrame:
    """Extrai e avalia um registro; devolve a tabela longa indexada por atributo."""
    tn = norm(text)
    vals = extract.extract_record(pdm.classes[cid], tn, ctx)
    rows = [("r1", 1, cid, k, v.status, v.value, v.source, v.evidence, " | ".join(v.candidates))
            for k, v in vals.items()]
    long = pd.DataFrame(rows, columns=["_record_id", "CODIGO_MATERIAL", "ID_PDM", "ATRIBUTO",
                                       "STATUS", "VALOR", "FONTE", "EVIDENCIA", "CANDIDATOS"])
    return quality.assess(long, pd.Series({"r1": tn}), pdm).set_index("ATRIBUTO")


# --- classificacao ------------------------------------------------------------------------

@pytest.mark.parametrize(("text", "expected", "method"), [
    ("PARAFUSO SEXTAVADO M12X50 8.8", "PDM001", "cabecalho"),
    ("PARAF. CAB SEXTAVADA ALLEN CILINDRICA M12", "PDM002", "cabecalho"),
    ("VALVULA RETENCAO, TIPO: ESFERA, 2POL", "PDM043", "cabecalho"),  # qualificador mais perto
    ("CABO ELETRICO 2,5MM2", "PDM060", "cabecalho"),
    ("TAMPA DESCARGA GA90", "PDM110", "cabecalho"),
    ("FLANGE SOBREPOSTO SO DN100", "PDM050", "substantivo"),
    ("PARAFUSO M12, TIPO CABECA: ESCAREADA", "PDM002", "pista"),
])
def test_classificacao_por_regras(pdm, text, expected, method):
    d = classify.classify_rules(norm(text), None, classify.build_heads(pdm))
    assert (d.id_pdm, d.method) == (expected, method)
    assert d.reason


def test_substantivo_ambiguo_fica_indeterminado(pdm):
    d = classify.classify_rules(norm("VALVULA 2POL 150#"), "VAL01", classify.build_heads(pdm))
    assert d.id_pdm is None and d.method == "indeterminada"
    assert "PDM040" in d.reason and "PDM043" in d.reason


def test_substantivo_fora_da_pdm(pdm):
    d = classify.classify_rules("XYZW 123", None, classify.build_heads(pdm))
    assert d.id_pdm is None and "fora da PDM" in d.reason


# --- os quatro casos exigidos pelo card M5 --------------------------------------------------

def test_obrigatorio_presente(pdm):
    r = run(pdm, "PDM001", "PARAFUSO SEXTAVADO; ROSCA: METRICA GROSSA; BITOLA: M12; "
            "COMPRIMENTO: 50MM; CLASSE RESISTENCIA: 8.8; MATERIAL: ACO CARBONO; "
            "ACABAMENTO: ZINCADO BRANCO")
    assert (r["STATUS_FINAL"] == "presente").all()
    assert r.loc["BITOLA", "VALOR"] == "M12" and r.loc["COMPRIMENTO", "VALOR"] == "50MM"
    assert r["REGRA"].str.startswith("PDM001.").all() and r["MOTIVO"].str.len().gt(0).all()


def test_obrigatorio_ausente(pdm):
    r = run(pdm, "PDM001", "PARAFUSO SEXTAVADO M12X50 8.8 ACO CARBONO")
    assert r.loc["ACABAMENTO", "STATUS_FINAL"] == "ausente"
    assert r.loc["ACABAMENTO", "MOTIVO"] == "atributo obrigatorio nao encontrado no texto"
    assert r.loc["ACABAMENTO", "REGRA"] == "PDM001.ACABAMENTO obrigatorio (sempre)"
    # sem passo na bitola: rosca metrica grossa e inferida pela regra 2 da PDM, nao inventada
    assert r.loc["ROSCA", "STATUS_FINAL"] == "inferido"
    assert r.loc["ROSCA", "VALOR"] == "METRICA GROSSA"


def test_condicional_nao_se_aplica(pdm):
    cabo = run(pdm, "PDM060", "CABO ELETRICO, SECAO: 2,5MM2, NUMERO CONDUTORES: 3")
    assert cabo.loc["COR", "STATUS_FINAL"] == "nao se aplica"
    assert cabo.loc["COR", "REGRA"] == "PDM060.COR obrigatorio (somente cabos de 1 condutor)"
    te = run(pdm, "PDM050", "TE 1POL 3000# ROSCA NPT")
    assert te.loc["TIPO", "STATUS_FINAL"] == "nao se aplica"  # somente FLANGE
    assert te.loc["SCHEDULE", "STATUS_FINAL"] == "nao se aplica"  # so para BW
    assert te.loc["CLASSE PRESSAO", "STATUS_FINAL"] == "presente"
    bw = run(pdm, "PDM050", "COTOVELO 90 GRAUS 2POL SCH 40 SOLDA TOPO BW")
    assert bw.loc["CLASSE PRESSAO", "STATUS_FINAL"] == "nao se aplica"
    assert bw.loc["SCHEDULE", "VALOR"] == "SCH 40"


def test_aplicabilidade_indeterminada_quando_depende_de_atributo_ausente(pdm):
    cabo = run(pdm, "PDM060", "CABO ELETRICO, SECAO: 2,5MM2")  # sem numero de condutores
    assert cabo.loc["COR", "STATUS_FINAL"] == "aplicabilidade indeterminada"


def test_valores_conflitantes(pdm):
    r = run(pdm, "PDM001", "PARAFUSO SEXTAVADO M12X50 8.8 MATERIAL: ACO INOX 304, AISI 316")
    assert r.loc["MATERIAL", "STATUS_FINAL"] == "conflitante"
    assert "ACO INOX 304" in r.loc["MATERIAL", "MOTIVO"]
    assert "ACO INOX 316" in r.loc["MATERIAL", "MOTIVO"]


def test_inox_sozinho_e_ambiguo_nunca_vira_palpite(pdm):
    r = run(pdm, "PDM001", "PARAFUSO SEXTAVADO M12X50 8.8 INOX NATURAL")
    assert r.loc["MATERIAL", "STATUS_FINAL"] == "ambiguo"
    assert pd.isna(r.loc["MATERIAL", "VALOR"])


def test_valor_fora_da_lista_e_nao_interpretavel(pdm):
    r = run(pdm, "PDM001", "PARAFUSO SEXTAVADO, BITOLA: M99, COMPRIMENTO: 50MM")
    assert r.loc["BITOLA", "STATUS_FINAL"] == "nao interpretavel"
    assert "M99" in r.loc["BITOLA", "MOTIVO"]


def test_classe_por_referencia_usa_fabricante_e_referencia_normalizados(pdm):
    r = run(pdm, "PDM110", "TAMPA DESCARGA GA90 6550 9751 20",
            fab="SANDVIK", fab_src="fabricante (texto)", ref="6550 9751 20",
            ref_src="referencia (texto)")
    assert r.loc["FABRICANTE", "VALOR"] == "SANDVIK"
    assert r.loc["REFERENCIA FABRICANTE", "VALOR"] == "6550 9751 20"


def test_resumo_marca_classe_indeterminada(pdm):
    classes = pd.DataFrame({"ID_PDM": ["PDM060", None], "CLASSE_METODO": ["cabecalho",
                                                                         "indeterminada"]},
                           index=["r1", "r2"])
    long = run(pdm, "PDM060", "CABO ELETRICO, SECAO: 2,5MM2, NUMERO CONDUTORES: 1, COR: AZUL")
    summary = quality.record_summary(long.reset_index(), classes)
    assert summary.loc["r1", "STATUS_REGISTRO"] == "completo"
    assert summary.loc["r1", "completude"] == 1.0
    assert summary.loc["r2", "STATUS_REGISTRO"] == "classe indeterminada"


# --- achados da revisao do PR #5 ------------------------------------------------------------

def test_terceiro_valor_mantem_o_conflito(pdm):
    r = run(pdm, "PDM001", "PARAFUSO SEXTAVADO M12 50MM, MATERIAL: ACO INOX 304, "
            "ACO CARBONO ACO INOX 316")
    assert r.loc["MATERIAL", "STATUS_FINAL"] == "conflitante"


def test_secao_de_cabo_no_formato_nxs(pdm):
    r = run(pdm, "PDM060", "CABO ELETRICO 1X2,5MM2 750V PRETO")
    assert r.loc["SECAO", "VALOR"] == "2,5MM2"
    assert r.loc["NUMERO CONDUTORES", "VALOR"] == "1"


def test_passo_fora_da_lista_ainda_define_a_rosca(pdm):
    r = run(pdm, "PDM001", "PARAFUSO SEXTAVADO M12X1,25 50MM")
    assert r.loc["BITOLA", "STATUS_FINAL"] == "nao interpretavel"
    assert (r.loc["ROSCA", "STATUS_FINAL"], r.loc["ROSCA", "VALOR"]) == ("inferido",
                                                                       "METRICA FINA")


def test_rosca_interna_nao_vira_parafuso_allen(pdm):
    d = classify.classify_rules(norm("PARAFUSO SEXTAVADO M12 50MM ROSCA INTERNA"), None,
                                classify.build_heads(pdm))
    assert d.id_pdm == "PDM001"


def test_classe_pressao_seguida_de_espaco_ou_fim(pdm):
    te = run(pdm, "PDM050", "TE 1POL 150# ROSCA NPT")
    assert te.loc["CLASSE PRESSAO", "VALOR"] == "150#"


def test_pista_de_rolamento_nao_casa_numero_longo():
    import re

    pattern = next(p for n, p, c in classify.NOUN_HINTS if c == "PDM021" and "2[23]" in p)
    assert re.search(pattern, "ROLAMENTO 22308E") and not re.search(pattern, "ROLAMENTO 230000")
