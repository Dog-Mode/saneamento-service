import pandas as pd
import pytest

from src.pipeline import normalize as nz

VOCAB = ("PARAFUSO", "PORCA", "VALVULA", "ANEL", "FILTRO", "COTOVELO", "DISJUNTOR", "CABO",
         "MANGUEIRA", "TAMPA", "MANCAL", "BUCHA", "TE", "CALCADO")


def norm(text: str) -> str:
    return nz.normalize_text(nz.fold(text), VOCAB)[0]


@pytest.mark.parametrize(("raw", "expected"), [
    ("1/2\"", "1/2POL"), ("1/2 POL", "1/2POL"), ("1 1/4\"", "1.1/4POL"), ("1-1/4 POL", "1.1/4POL"),
    ("1.1/4 IN", "1.1/4POL"), ("3/4 IN", "3/4POL"), ("6\"", "6POL"), ("2 POLEGADAS", "2POL"),
    ("110 MM", "110MM"), ("120,0MM", "120MM"), ("3.2MM", "3,2MM"), ("16,25 MM", "16,25MM"),
    ("1,5 MM2", "1,5MM2"), ("M-12", "M12"), ("M 20", "M20"), ("3000 #", "3000#"),
    ("9 W", "9W"), ("20 A", "20A"), ("0,6 KV", "0,6KV"),
])
def test_medidas(raw, expected):
    assert nz.normalize_measures(raw) == expected


@pytest.mark.parametrize(("raw", "expected"), [
    ("M12X50", "M12 50MM"),  # bitola x comprimento
    ("M12X1,5", "M12X1,5"),  # bitola x passo
    ("M8X1", "M8X1"),  # passo sem virgula
    ("M10X1,25X80", "M10X1,25 80MM"),  # bitola x passo x comprimento
    ("M24X2X130", "M24X2 130MM"),
    ("M 8X1X35", "M8X1 35MM"),
    ("M-20X70", "M20 70MM"),
    ("M-16X1,5", "M16X1,5"),
])
def test_notacao_compacta_de_parafuso(raw, expected):
    assert nz.normalize_measures(raw) == expected


def test_medidas_nao_mexem_em_codigos_e_modelos():
    assert nz.normalize_measures("PN 396.362 SANDVIK") == "PN 396.362 SANDVIK"
    assert nz.normalize_measures("CESTARI M250") == "CESTARI M250"
    assert nz.normalize_measures("INOX 316") == "INOX 316"


@pytest.mark.parametrize(("raw", "noun", "origin"), [
    ("PARAF. SEXT M12", "PARAFUSO", "abreviacao"),
    ("PCA SEXTAVADA M12", "PORCA", "abreviacao"),
    ("PARFAUSO SEXTAVADO", "PARAFUSO", "erro de digitacao"),
    ("ELEMENTO FILTRANTE AR", "FILTRO", "abreviacao"),
    ("O RING 140X3", "ANEL", "abreviacao"),
    ("EXPULSOR BOMBA POLPA", "ANEL", "abreviacao"),
    ("JOELHO 90 GRAUS", "COTOVELO", "abreviacao"),
    ("VALVULA ESFERA", "VALVULA", "pdm"),
    ("XYZW QUALQUER", "XYZW", "desconhecido"),
])
def test_substantivo(raw, noun, origin):
    text, got_origin = nz.normalize_noun(nz.fold(raw), VOCAB)
    assert text.split()[0] == noun and got_origin == origin


def test_exemplo_do_usuario_curta_e_longa_convergem():
    curta = norm("PARAF CAB SEXTAVADA ALLEN - CILINDRICA")
    longa = norm("PARAFUSO CAB SEXTAVADA ALLEN - CILINDRICA")
    assert curta == longa == "PARAFUSO SEXTAVADO INTERNO - CILINDRICA"


def test_allen_e_hexagonal_interno_viram_sextavado_interno():
    assert norm("PARAF. SEXT ALLEN CILINDRICA") == "PARAFUSO SEXTAVADO INTERNO CILINDRICA"
    assert norm("PARAFUSO HEXAGONAL INTERNO, TIPO CABECA: CILINDRICA").startswith(
        "PARAFUSO SEXTAVADO INTERNO, TIPO CABECA: CILINDRICA")
    assert norm("PARAFUSO ALLEN CAB SEXTAVADA ESCAREADA M12X50") == \
        "PARAFUSO SEXTAVADO INTERNO ESCAREADA M12 50MM"


def test_chaves_abreviadas_so_antes_de_dois_pontos():
    assert norm("RETENTOR, EIXO:70MM, L:15MM") == "RETENTOR, EIXO: 70MM, LARGURA: 15MM"
    assert norm("PARAFUSO SEXTAVADO, C:70 MM, CL:8.8") == \
        "PARAFUSO SEXTAVADO, COMPRIMENTO: 70MM, CLASSE: 8.8"
    assert norm("ANEL O-RING, D.I.:105MM") == "ANEL O-RING, DIAMETRO INTERNO: 105MM"
    assert "LARGURA" not in norm("CABO L 2")  # "L" sem ':' nao e chave


def test_porca_sextavada_mantem_valor_da_pdm():
    assert norm("PORCA, TIPO:SEXTAVADA, M12") == "PORCA, TIPO: SEXTAVADA, M12"


@pytest.mark.parametrize(("text", "ref"), [
    ("TELA LUDOWICI 3.6X8.5 REF 9861634567 FLSMIDTH", "9861634567"),
    ("RODA GUIA ESCAVADEIRA COD 5428667-00 HITACHI", "5428667-00"),
    ("TAMPA DESCARGA GA90 PN 6550 9751 20 ATLAS COPCO", "6550 9751 20"),
    ("FILTRO HIDRAULICO; FABRICANTE: MANN; PN: HD 997/4", "HD 997/4"),
    ("BUCHA MANCAL GUIA, PN 225.644.789 REV A", "225.644.789"),
    ("ROLAMENTO RIGIDO ESFERA CODIGO 6302 D.E. 42MM", "6302"),
    ("FILTRO HIDRAULICO - PN: 381 D 050 BN4HC - FABRICANTE: HYDAC", "381 D 050 BN4HC"),
    ("TE REDUCAO, DN40 - REFERENCIA ANTIGA", None),
    ("ADAPTADOR, PN: 708-11-93371, REFERENCIA ANTIGA", "708-11-93371"),
    ("REFRIGERACAO COBRE 15MM", None),
])
def test_extrai_referencia(text, ref):
    assert nz.extract_reference(text) == ref


@pytest.mark.parametrize(("f", "t", "expected"), [
    ("HB403036", "HB403036", "iguais"), ("0014480353", "14480353", "iguais sem zeros a esquerda"),
    ("225644789REVA", "225644789", "uma contem a outra (sufixo)"), ("A1", "B2", "divergentes"),
    ("A1", None, "so no campo"), (None, None, "ausente"),
])
def test_compara_referencias(f, t, expected):
    assert nz.compare_refs(f, t) == expected


def test_rotulos_de_referencia_e_fabricante():
    t = norm("FILTRO HIDRAULICO, FABR: FLEETGUARD, PART NUMBER: HF6639")
    assert t == "FILTRO HIDRAULICO, FABRICANTE: FLEETGUARD, PN: HF6639"
    assert norm("LEVANTADOR COD FABRICANTE 8094592777") == "LEVANTADOR PN 8094592777"


def test_rosca_e_materiais():
    assert norm("PARAFUSO SEXTAVADO; ROSCA:MF; BITOLA:M10X1,25") == \
        "PARAFUSO SEXTAVADO; ROSCA: METRICA FINA; BITOLA: M10X1,25"
    assert norm("PORCA, ROSCA:MA, M12, AC CARBONO") == \
        "PORCA, ROSCA: METRICA GROSSA, M12, ACO CARBONO"
    assert norm("PARAFUSO, MAT:ACO CARB, ZINC") == "PARAFUSO, MATERIAL: ACO CARBONO, ZINCADO"


def test_canonical_remove_rotulos():
    assert nz.canonical("PARAFUSO SEXTAVADO; BITOLA: M12; COMPRIMENTO: 50MM; MATERIAL: ACO") \
        == "PARAFUSO SEXTAVADO M12 50MM ACO"


@pytest.mark.parametrize(("raw", "expected"), [
    ("PC", ("PC", "pdm")), ("PÇ", ("PC", "sinonimo")), ("UN", ("PC", "sinonimo")),
    ("MTS", ("M", "sinonimo")), ("PAR", ("PR", "sinonimo")), ("CX", (None, "fora da PDM (CX)")),
    (None, (None, "ausente")),
])
def test_unidade(raw, expected):
    assert nz.normalize_unit(raw) == expected


@pytest.mark.parametrize(("raw", "expected"), [
    ("7318.15.00", ("7318.15.00", "pdm")), ("73181500", ("7318.15.00", "formato corrigido")),
    ("7318.1500", ("7318.15.00", "formato corrigido")), ("7318", (None, "nao interpretavel")),
    (None, (None, "ausente")),
])
def test_ncm(raw, expected):
    assert nz.normalize_ncm(raw) == expected


def test_normalize_base_preserva_originais_e_acha_referencia():
    base = pd.DataFrame({
        "DESCRICAO_LONGA": ["NAO UTILIZAR - USAR COD 9 - Filtro óleo, fabr: MANN, P/N: W 950",
                            "TAMPA DESCARGA GA90 PN 6550 9751 20 ATLAS COPCO"],
        "REFERENCIA_FABRICANTE": [None, "6550 9751 20"],
        "FABRICANTE": [None, None], "UNIDADE_MEDIDA": ["UN", "PC"],
        "NCM": ["84212300", "8414.90.39"],
    })
    original = base.copy()
    out = nz.normalize_base(base, manufacturers=["MANN", "ATLAS COPCO"], vocab=VOCAB)
    pd.testing.assert_frame_equal(base, original)
    assert out["ALVO_ERP"].tolist()[0] == "9"
    assert out["TEXTO_NORM"].iloc[0] == "FILTRO OLEO, FABRICANTE: MANN, PN: W 950"
    assert out["REF_KEY"].tolist() == ["W950", "6550975120"]
    assert out["REF_ORIGEM"].tolist() == ["texto", "campo"]
    assert out["FABRICANTE_NORM"].tolist() == ["MANN", "ATLAS COPCO"]
    assert out["FABRICANTE_ORIGEM"].tolist() == ["texto", "texto"]
    assert out["UNIDADE_NORM"].tolist() == ["PC", "PC"]
    assert out["NCM_NORM"].tolist() == ["8421.23.00", "8414.90.39"]


@pytest.mark.parametrize(("raw", "expected"), [
    ("1.000 W", "1000W"), ("1.500 MM", "1500MM"), ("2.000 PSI", "2000PSI"),
    ("1 1/4 INOX", "1 1/4 INOX"), ("DE 10 A 20MM", "DE 10 A 20MM"), ("380 V", "380V"),
])
def test_achados_da_revisao_medidas(raw, expected):
    assert nz.normalize_measures(raw) == expected


def test_canonical_mantem_virgula_decimal():
    assert nz.canonical("CABO, SECAO: 1,5MM2") == "CABO SECAO 1,5MM2"
    assert nz.canonical("CABO 2,5MM2") != nz.canonical("CABO 1,5MM2")


def test_rosca_fina_rotulada_sem_duplicar():
    assert norm("PARAFUSO, ROSCA: ROSCA FINA") == "PARAFUSO, ROSCA: METRICA FINA"
    assert norm("PARAFUSO, ROSCA: ROSCA GROSSA") == "PARAFUSO, ROSCA: METRICA GROSSA"


def test_hexagonal_sem_substantivo_mantem_tipo_de_cabeca():
    assert norm("HEXAGONAL M12X50") == "PARAFUSO SEXTAVADO M12 50MM"


def test_vedacao_nao_vira_anel():
    assert nz.normalize_noun("VEDACAO MECANICA", VOCAB + ("VEDACAO",))[0] == "VEDACAO MECANICA"


def test_referencia_nao_junta_conjuncao():
    assert nz.extract_reference("PN 12345 E 67890") == "12345"


def test_sem_fabricantes_conhecidos():
    base = pd.DataFrame({"DESCRICAO_LONGA": ["PARAFUSO: X"], "REFERENCIA_FABRICANTE": [None],
                         "FABRICANTE": [None], "UNIDADE_MEDIDA": ["PC"], "NCM": [None]})
    out = nz.normalize_base(base, manufacturers=[], vocab=VOCAB)
    assert out["FABRICANTE_ORIGEM"].tolist() == ["ausente"]


@pytest.mark.parametrize(("raw", "expected"), [
    ("VALVULA RET 3/4POL", "VALVULA RETENCAO 3/4POL"),
    ("VALV GAV 2POL", "VALVULA GAVETA 2POL"),
    ("ROLAMENTO RIG ESFERA 6003", "ROLAMENTO RIGIDO ESFERA 6003"),
    ("ARRUELA PLANA M8", "ARRUELA LISA M8"),
    ("ARRUELA MOLA M24", "ARRUELA PRESSAO M24"),
    ("DISCO DESBASTE 115MM", "DISCO ABRASIVO DESBASTE 115MM"),
    ("MANGUEIRA SUCCAO PVC", "MANGOTE SUCCAO PVC"),
    ("ANEL RETENTOR 50X72X8", "RETENTOR 50X72X8"),
    ("ROLAMENTO AUTO-COMPENSADOR ROLETES", "ROLAMENTO AUTOCOMPENSADOR ROLOS"),
])
def test_qualificadores_e_sinonimos_de_cabecalho(raw, expected):
    assert norm(raw) == expected


def test_erro_de_digitacao_em_sinonimo():
    assert nz.normalize_noun("CNDUTOR ELETRICO", VOCAB) == ("CABO ELETRICO", "erro de digitacao")


def test_polegada_colada_no_x():
    assert nz.normalize_measures("UNC 3/4 POLX2.1/4POL") == "UNC 3/4POL X 2.1/4POL"
    assert nz.normalize_measures("UNC 5/8\"X8 POL") == "UNC 5/8POL X 8POL"


def test_hid_so_depois_de_substantivo_conhecido():
    assert norm("LAMPADA HID 70W") == "LAMPADA HID 70W"
    assert norm("FILTRO HID CAT") == "FILTRO HIDRAULICO CAT"
    assert norm("MANGUEIRA HID MONTADA") == "MANGUEIRA HIDRAULICA MONTADA"


@pytest.mark.parametrize(("raw", "expected"), [
    ("ARR PLANA M 8 INOX 304", "ARRUELA LISA M8 INOX 304"),  # frase depois da abreviacao
    ("DISCO ABRAS CORTE 115MM", "DISCO ABRASIVO CORTE 115MM"),
    ("BARRA ROSC M24", "BARRA ROSCADA M24"), ("BARRA ROSCA TOTAL M10", "BARRA ROSCADA M10"),
    ("ARRUELA PRES M10", "ARRUELA PRESSAO M10"),
])
def test_cabecalho_depois_de_corrigir_a_primeira_palavra(raw, expected):
    assert norm(raw) == expected


@pytest.mark.parametrize("raw", ["PARAFUSO SEXTAVADO INT, M8", "PARAFUSO HEXAGONAL INT, M8",
                                 "PARAF. SEXT. INT M8"])
def test_sextavado_int_e_interno(raw):
    assert norm(raw).startswith("PARAFUSO SEXTAVADO INTERNO")
