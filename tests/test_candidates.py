"""Geracao de candidatos (card M6)."""

import pandas as pd

from src.pipeline import candidates as cd


def recs(rows):
    df = pd.DataFrame(rows, columns=["_record_id", "ID_PDM", "SUBSTANTIVO_NORM", "TEXTO_CANON",
                                     "REF_KEY", "ATRIBUTOS_TOKENS"])
    return df


BASE = [
    ("a", "PDM110", "TAMPA", "TAMPA DESCARGA GA90 ATLAS COPCO", "6550975120", "CAB=TAMPA"),
    ("b", "PDM110", "TAMPA", "TAMPA DESCARGA COMPRESSOR GA90", "6550975120", "CAB=TAMPA"),
    ("c", "PDM110", "TAMPA", "TAMPA SUCCAO GA90", "6550975121", "CAB=TAMPA"),
    ("d", "PDM100", "FILTRO", "FILTRO HIDRAULICO FLEETGUARD", "HF5220", "CAB=FILTRO"),
    ("e", "PDM100", "FILTRO", "FILTRO HIDRAULICO FLEETGUARD", "HF522000", "CAB=FILTRO"),
    ("f", "PDM100", "FILTRO", "FILTRO AR DONALDSON", "12", "CAB=FILTRO"),
    ("g", "PDM100", "FILTRO", "FILTRO OLEO MANN", "12", "CAB=FILTRO"),
]


def pairs(c, src=None):
    sel = c if src is None else c[c["fontes"].str.contains(src)]
    return set(zip(sel["rid_a"], sel["rid_b"], strict=True))


def test_referencia_exata_sufixo_e_distinta():
    c = cd.generate(recs(BASE), cd.CandidateConfig(k=0, k_attr=0))
    assert ("a", "b") in pairs(c, cd.SRC_REF)
    assert ("a", "c") not in pairs(c, cd.SRC_REF)  # referencias distintas
    assert ("d", "e") in pairs(c, cd.SRC_SUFFIX) and ("d", "e") not in pairs(c, cd.SRC_REF)
    assert ("f", "g") not in pairs(c)  # referencia curta demais nao gera candidato


def test_busca_textual_acha_abreviacao_no_mesmo_bloco():
    rows = [("x", "PDM001", "PARAFUSO", "PARAFUSO SEXTAVADO M12 50MM 8.8", None, ""),
            ("y", "PDM001", "PARAFUSO", "PARAFUSO SEXTAVADO M12 50MM CLASSE 8.8 ZINCADO", None, ""),
            ("z", "PDM060", "CABO", "PARAFUSO SEXTAVADO M12 50MM 8.8", None, "")]  # outro bloco
    c = cd.generate(recs(rows), cd.CandidateConfig(k=1, k_attr=0))
    assert ("x", "y") in pairs(c, cd.SRC_TEXT)
    assert not any("z" in p for p in pairs(c))


def test_busca_por_atributos_acha_texto_muito_diferente():
    rows = [("p", "PDM050", "TE", "TE REDUCAO 2POL 1.1/2POL 3000# INOX ROSCA", None,
             "CAB=TE_REDUCAO DIAMETRO_NOMINAL=2POL DIAMETRO_REDUZIDO=1.1/2POL"),
            ("q", "PDM050", "TE", "TEE RED. DN50 X DN40 A182 F316 RSC NPT", None,
             "CAB=TE_REDUCAO DIAMETRO_NOMINAL=2POL DIAMETRO_REDUZIDO=1.1/2POL"),
            ("r", "PDM050", "TE", "TE REDUCAO 2POL 1.1/2POL 3000# INOX ROSCA BSP", None,
             "CAB=TE_REDUCAO DIAMETRO_NOMINAL=3POL DIAMETRO_REDUZIDO=2POL")]
    c = cd.generate(recs(rows), cd.CandidateConfig(k=0, k_attr=1))
    assert ("p", "q") in pairs(c, cd.SRC_ATTR)


def test_sufixo_so_tipico_e_na_mesma_classe():
    rows = [("a", "PDM100", "FILTRO", "F1", "HF5220", ""),
            ("b", "PDM100", "FILTRO", "F2", "HF5220REVA", ""),
            ("c", "PDM100", "FILTRO", "F3", "1234567", ""),
            ("d", "PDM100", "FILTRO", "F4", "12345678", ""),  # 8 a mais: outra peca
            ("e", "PDM110", "TAMPA", "T1", "HF522000", "")]  # sufixo tipico, outra classe
    c = cd.generate(recs(rows), cd.CandidateConfig(k=0, k_attr=0))
    assert ("a", "b") in pairs(c, cd.SRC_SUFFIX)
    assert ("c", "d") not in pairs(c) and ("a", "e") not in pairs(c)


def test_grupo_exato_grande_e_limitado_e_texto_identico_entra():
    rows = [(f"r{i:02d}", "PDM110", "TAMPA", "TAMPA X", "LIXO0000", "") for i in range(40)]
    c = cd.generate(recs(rows), cd.CandidateConfig(k=0, k_attr=0, max_exact_group=5))
    assert c.attrs["grupos_referencia_limitados"] == 1 and c.attrs["grupos_texto_limitados"] == 1
    assert len(c) < 40 * 39 / 2
    assert ("r00", "r01") in pairs(c, cd.SRC_SAME)


def test_entradas_vazias_nao_derrubam_e_esquema_estavel():
    rows = [("a", "", "TAMPA", "", None, ""), ("b", "", "TAMPA", None, None, "")]
    c = cd.generate(recs(rows))
    assert list(c.columns) == cd.COLUMNS and "segundos" in c.attrs
