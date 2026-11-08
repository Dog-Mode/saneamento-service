"""Base e PDM sinteticas pequenas, no formato das planilhas reais."""

from __future__ import annotations

import io

import pandas as pd
import pytest

SPEC = "ESPECIFICACAO TECNICA (ATRIBUTOS OBRIGATORIOS)"
PDM = {
    "CLASSES": [
        ["PDM001", "PARAFUSO", "SEXTAVADO", "FIX01", "PC", "7318.15.00", SPEC],
        ["PDM020", "ROLAMENTO", "RIGIDO ESFERAS", "ROL01", "PC", "8482.10.10", SPEC],
        ["PDM050", "(ver aba SUBSTANTIVOS_CONEXOES)", "(conforme substantivo)", "TUB01", "PC",
         "ver aba NCM_REFERENCIA", SPEC],
        ["PDM110", "(ver aba SUBSTANTIVOS_SOBRESSALENTES)", "(conforme substantivo)", "SOB01",
         "PC", "ver aba NCM_REFERENCIA", "REFERENCIA DO FABRICANTE (FABRICANTE + PART NUMBER)"],
    ],
    "ATRIBUTOS": [
        ["PDM001", "1", "ROSCA", "S", "sempre", "lista de valores",
         "METRICA FINA | METRICA GROSSA | UNC | UNF"],
        ["PDM001", "2", "BITOLA", "S", "sempre", "M + diametro em mm (M12)",
         "M10 | M12 | M16 | M20"],
        ["PDM001", "3", "COMPRIMENTO", "S", "sempre", "numero + MM (50MM)", None],
        ["PDM001", "4", "CLASSE RESISTENCIA", "S", "sempre", "lista de valores",
         "5.8 | 8.8 | 10.9"],
        ["PDM001", "5", "MATERIAL", "S", "sempre", "lista de valores",
         "ACO CARBONO | ACO INOX 304 | ACO INOX 316"],
        ["PDM001", "6", "ACABAMENTO", "S", "sempre", "lista de valores",
         "NATURAL | ZINCADO BRANCO"],
        ["PDM001", "7", "NORMA", "S", "sempre", "lista de valores", "DIN 931 | DIN 933"],
        ["PDM020", "1", "REFERENCIA", "S", "sempre", "serie + sufixo + folga (6205-2RS/C3)",
         None],
        ["PDM020", "2", "DIAMETRO INTERNO", "N", "sempre", "numero + MM", None],
        ["PDM020", "3", "VEDACAO", "S", "sempre", "lista de valores",
         "ABERTO | BORRACHA AMBOS LADOS | METALICA AMBOS LADOS"],
        ["PDM020", "4", "FOLGA", "S", "sempre", "lista de valores", "C3 | NORMAL"],
        ["PDM050", "1", "DIAMETRO NOMINAL", "S", "sempre", "fracao + POL", None],
        ["PDM050", "2", "MATERIAL", "S", "sempre", "lista de valores",
         "ACO CARBONO FORJADO A105 | FERRO MALEAVEL GALVANIZADO"],
        ["PDM110", "1", "FABRICANTE", "S", "sempre", "lista de valores", "METSO | WEIR"],
        ["PDM110", "2", "REFERENCIA FABRICANTE", "S", "sempre", "codigo do fabricante", None],
    ],
    "GRUPOS_MERCADORIA": [["FIX01", "FIXADORES"], ["ROL01", "ROLAMENTOS"],
                          ["TUB01", "CONEXOES"], ["SOB01", "SOBRESSALENTES"]],
    "UNIDADES": [["PC", "Peca"]],
    "NCM_REFERENCIA": [["PDM001", "7318.15.00", "unico para a classe"],
                       ["PDM020", "8482.10.10", "unico para a classe"]],
    "SUBSTANTIVOS_SOBRESSALENTES": [["ANEL DESGASTE"]],
    "SUBSTANTIVOS_CONEXOES": [["CAP"]],
    "REGRAS_GERAIS": [["2. Sem passo, a rosca e metrica grossa."]],
}
COLUMNS = {
    "CLASSES": ["ID_PDM", "SUBSTANTIVO", "QUALIFICADOR", "GRUPO_MERCADORIA", "UNIDADE_PADRAO",
                "NCM", "CRITERIO_IDENTIDADE"],
    "ATRIBUTOS": ["ID_PDM", "ORDEM", "ATRIBUTO", "OBRIGATORIO", "QUANDO_SE_APLICA", "FORMATO",
                  "VALORES_PERMITIDOS"],
    "GRUPOS_MERCADORIA": ["GRUPO_MERCADORIA", "DESCRICAO"],
    "UNIDADES": ["UNIDADE", "DESCRICAO"],
    "NCM_REFERENCIA": ["ID_PDM", "NCM", "REGRA"],
    "SUBSTANTIVOS_SOBRESSALENTES": ["SUBSTANTIVO_E_QUALIFICADOR"],
    "SUBSTANTIVOS_CONEXOES": ["SUBSTANTIVO_E_QUALIFICADOR"],
    "REGRAS_GERAIS": ["REGRA"],
}
FULL = "ROSCA METRICA GROSSA CLASSE 8.8 ACO CARBONO ZINCADO BRANCO DIN 933"
BASE = [  # codigo, descricao longa, status, estoque
    ("100", f"PARAFUSO SEXTAVADO M12 X 50MM {FULL}", "ATIVO", "10"),
    ("101", f"PARAF SEXT M12X50MM {FULL}", "ATIVO", "3"),  # mesmo material que 100
    ("102", f"PARAFUSO SEXTAVADO M16 X 60MM {FULL}", "ATIVO", "5"),  # outra bitola
    ("103", "PARAFUSO SEXTAVADO M12 X 50MM ACO CARBONO", "ATIVO", "0"),  # incompleto
    ("200", "ROLAMENTO RIGIDO ESFERAS 6205-2RS/C3 VEDACAO BORRACHA AMBOS LADOS FOLGA C3",
     "ATIVO", "4"),
    ("300", "@SUCATA DIVERSA", "BLOQUEADO", "0"),  # sem classe; viraria formula no Excel
]


def xlsx(sheets: dict[str, pd.DataFrame]) -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        for name, df in sheets.items():
            df.to_excel(xw, sheet_name=name, index=False)
    return buf.getvalue()


def pdm_bytes() -> bytes:
    return xlsx({n: pd.DataFrame(rows, columns=COLUMNS[n]) for n, rows in PDM.items()})


def base_frame() -> pd.DataFrame:
    df = pd.DataFrame(BASE, columns=["CODIGO_MATERIAL", "DESCRICAO_LONGA", "STATUS",
                                     "ESTOQUE_ATUAL"])
    df["DESCRICAO_CURTA"] = df["DESCRICAO_LONGA"].str[:40]
    df["UNIDADE_MEDIDA"] = "PC"
    return df


@pytest.fixture
def files(tmp_path):
    """Base (xlsx) e PDM gravadas numa pasta local."""
    (tmp_path / "base.xlsx").write_bytes(xlsx({"BASE_MATERIAIS": base_frame()}))
    (tmp_path / "pdm.xlsx").write_bytes(pdm_bytes())
    return tmp_path
