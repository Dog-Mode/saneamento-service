"""Extracao dos atributos da PDM a partir do texto normalizado (card M5, parte 2).

Para cada registro com classe definida, cada atributo da classe recebe um valor e um status:
- presente: valor encontrado e aceito (na lista de valores permitidos, quando existe);
- inferido: deduzido por regra explicita da PDM (ex.: sem passo, a rosca e metrica grossa);
- ambiguo: o texto indica mais de um valor permitido sem dizer qual (ex.: INOX = 304 ou 316?);
- conflitante: o texto traz valores diferentes para o mesmo atributo;
- nao interpretavel: ha um valor rotulado, mas fora da lista e sem sinonimo conhecido;
- ausente: o atributo nao aparece no texto.

A aplicabilidade (QUANDO_SE_APLICA) e decidida depois, em `quality.py`.

Ordem das fontes: 1) `CHAVE: VALOR` com a chave mapeada ao atributo; 2) valores permitidos (e
sinonimos) encontrados no texto livre; 3) padroes especificos da classe (medidas, codigos).
Valor desconhecido nunca vira concordancia: na duvida o status e ambiguo ou ausente.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

import pandas as pd

from src.pipeline.normalize import ref_key
from src.pipeline.pdm import Attribute, Pdm, PdmClass

EXTRACT_VERSION = "6"

# --- chaves: nome usado no texto -> atributos possiveis (o primeiro que existir na classe e
# aceitar o valor vence) -----------------------------------------------------------------
KEY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "ROSCA": ("ROSCA", "BITOLA"),
    "BITOLA": ("BITOLA", "DIAMETRO NOMINAL", "SECAO"),
    "DIAMETRO": ("BITOLA", "DIAMETRO NOMINAL", "DIAMETRO INTERNO", "DIAMETRO", "DIAMETRO EIXO"),
    "COMPRIMENTO": ("COMPRIMENTO", "COMPRIMENTO EXTERNO"),
    "CLASSE": ("CLASSE RESISTENCIA", "CLASSE PRESSAO", "CLASSE"),
    "RESISTENCIA": ("CLASSE RESISTENCIA",),
    "GRAU": ("CLASSE RESISTENCIA", "GRAO"),
    "CLASSE RESISTENCIA": ("CLASSE RESISTENCIA",),
    "MATERIAL": ("MATERIAL", "MATERIAL CORPO", "MATERIAL FITA", "MATERIAL COBERTURA"),
    "CORPO": ("MATERIAL CORPO", "TIPO CORPO"),
    "ACABAMENTO": ("ACABAMENTO",), "TRATAMENTO": ("ACABAMENTO", "TRATAMENTO"),
    "REVESTIMENTO": ("ACABAMENTO", "REVESTIMENTO"),
    "NORMA": ("NORMA",), "NORMA CONSTRUCAO": ("NORMA",), "CONF": ("NORMA",),
    "PADRAO": ("NORMA",),
    "CABECA": ("TIPO CABECA",), "TIPO CABECA": ("TIPO CABECA",),
    "DIAMETRO NOMINAL": ("DIAMETRO NOMINAL",), "DN": ("DIAMETRO NOMINAL",),
    "CLASSE PRESSAO": ("CLASSE PRESSAO",), "PRESSAO NOMINAL": ("CLASSE PRESSAO",),
    "RATING": ("CLASSE PRESSAO",),
    "PRESSAO": ("PRESSAO TRABALHO", "CLASSE PRESSAO"),
    "PRESSAO MAX": ("PRESSAO TRABALHO",),
    "CONEXAO": ("CONEXAO",), "TIPO CONEXAO": ("CONEXAO",), "LIGACAO": ("CONEXAO",),
    "EXTREMIDADE": ("CONEXAO", "EXTREMIDADES"), "EXTREMIDADES": ("EXTREMIDADES", "CONEXAO"),
    "EIXO": ("DIAMETRO EIXO",), "FURO": ("DIAMETRO EIXO", "FURO"),
    "ALOJAMENTO": ("DIAMETRO ALOJAMENTO",),
    "ESPESSURA": ("ESPESSURA", "LARGURA"), "ESP": ("ESPESSURA", "LARGURA"),
    "E": ("ESPESSURA", "LARGURA"), "ALTURA": ("LARGURA", "ALTURA"),
    "MODELO": ("REFERENCIA", "MODELO EQUIPAMENTO"),
    "CODIGO": ("REFERENCIA",), "REFERENCIA": ("REFERENCIA", "REFERENCIA FABRICANTE"),
    "PN": ("REFERENCIA FABRICANTE", "REFERENCIA"),
    "EQUIPAMENTO": ("MODELO EQUIPAMENTO",), "MODELO EQUIPAMENTO": ("MODELO EQUIPAMENTO",),
    "USO": ("APLICACAO",), "PARA": ("APLICACAO", "PARA PARAFUSO"),
    "VIAS": ("NUMERO CONDUTORES",), "CONDUTORES": ("NUMERO CONDUTORES",),
    "ISOLAMENTO": ("TENSAO ISOLAMENTO",), "CLASSE TENSAO": ("TENSAO ISOLAMENTO",),
    "TENSAO": ("TENSAO ISOLAMENTO", "TENSAO", "TENSAO BOBINA"),
    "SECAO NOMINAL": ("SECAO", "SECAO CABO"), "SECAO": ("SECAO", "SECAO CABO"),
    "ISOL": ("ISOLACAO",),
    "VEDACAO": ("VEDACAO", "VEDACAO SEDE"), "PROTECAO": ("VEDACAO",),
    "FOLGA INTERNA": ("FOLGA",),
    "CORRENTE": ("CORRENTE NOMINAL", "CORRENTE AC3"),
    "IE AC3": ("CORRENTE AC3",), "TENSAO COMANDO": ("TENSAO BOBINA",),
    "POTENCIA": ("POTENCIA",), "V": ("TENSAO",),
    "BICO": ("BIQUEIRA",),
}

# --- sinonimos de valores: valor permitido da PDM -> formas encontradas no texto --------
VALUE_SYNONYMS: dict[str, tuple[str, ...]] = {
    "ACO INOX 304": ("AISI 304", "INOX 304", "SS304", "SS 304", "ACO INOX AISI 304"),
    "ACO INOX 316": ("AISI 316", "INOX 316", "SS316", "SS 316", "ACO INOX AISI 316"),
    "ACO CARBONO": ("ACO CARBONO",),
    "ACO LIGA": ("ACO LIGA", "ACO ESPECIAL"),
    "ACO MOLA": ("ACO MOLA",),
    "ZINCADO BRANCO": ("ZINCADO BRANCO", "ZB"),
    "ZINCADO AMARELO": ("ZINCADO AMARELO", "ZA", "BICROMATIZADO"),
    "OXIDADO PRETO": ("OXIDADO PRETO", "OXIDADO NEGRO", "OXIDADO", "PRETO"),
    "GALVANIZADO A FOGO": ("GALVANIZADO A FOGO", "GALVANIZADO FOGO", "GALVANIZADO", "GALV A FOGO"),
    "ORGANOMETALICO": ("ORGANOMETALICO", "DACROMET", "GEOMET"),
    "SEM ACABAMENTO": ("SEM ACABAMENTO", "SEM TRATAMENTO", "SEM REVESTIMENTO", "S/ACAB",
                       "S/ ACABAMENTO", "S/ACABAMENTO"),
    "SAE GRAU 2": ("SAE GRAU 2", "GRAU 2", "SAE 2"),
    "SAE GRAU 5": ("SAE GRAU 5", "GRAU 5", "SAE 5"),
    "SAE GRAU 8": ("SAE GRAU 8", "GRAU 8", "SAE 8"),
    "METRICA GROSSA": ("METRICA GROSSA", "ROSCA METRICA GROSSA"),
    "METRICA FINA": ("METRICA FINA", "ROSCA METRICA FINA"),
    "NBR": ("NBR", "NITRILICA", "BORRACHA NITRILICA", "BUNA-N", "BUNA N", "BUNA"),
    "FKM (VITON)": ("FKM", "VITON", "FKM VITON"),
    "EPDM": ("EPDM", "ETILENO PROPILENO"),
    "PTFE": ("PTFE", "TEFLON"),
    "RPTFE": ("RPTFE", "TEFLON REFORCADO", "PTFE REFORCADO"),
    "PTFE EXPANDIDO": ("PTFE EXPANDIDO", "TEFLON EXPANDIDO"),
    "GRAFITE FLEXIVEL": ("GRAFITE FLEXIVEL", "GRAFOIL", "GRAFITE"),
    "ACO CARBONO FUNDIDO A216 WCB": ("A216 WCB", "WCB", "ACO CARBONO FUNDIDO A216 WCB"),
    "ACO CARBONO FORJADO A105": ("A105", "ACO CARBONO FORJADO A105", "ACO FORJADO A105"),
    "ACO INOX FORJADO A182 F316": ("A182 F316", "F316", "ACO INOX FORJADO A182 F316"),
    "ACO INOX FUNDIDO A351 CF8M": ("A351 CF8M", "CF8M", "ACO INOX FUNDIDO A351 CF8M"),
    "ACO CARBONO A234 WPB": ("A234 WPB", "WPB"), "ACO INOX A403 WP316": ("A403 WP316", "WP316"),
    "FLANGE RF": ("FLANGE RF", "FLANGEADA RF", "FLANGES RF", "FLG RF"),
    "FLANGE FF": ("FLANGE FF", "FLANGEADA FF", "FLANGES FF", "FLG FF"),
    "ROSCA NPT": ("ROSCA NPT", "NPT", "ROSCADA NPT"), "ROSCA BSP": ("ROSCA BSP", "BSP"),
    "SOLDA ENCAIXE SW": ("SOLDA ENCAIXE SW", "SOLDA ENCAIXE", "ENCAIXE SOLDA", "SOCKET WELD",
                         "SW"),
    "SOLDA TOPO BW": ("SOLDA TOPO BW", "SOLDA DE TOPO", "SOLDA TOPO", "BUTT WELD", "BW",
                      "PONTAS CHANFRADAS"),
    "FERRO MALEAVEL GALVANIZADO": ("FERRO MALEAVEL GALVANIZADO", "FM GALVANIZADO",
                                   "MALEAVEL GALVANIZADO", "FERRO MALEAVEL"),
    "PLENA": ("PLENA", "PASSAGEM PLENA", "FULL BORE", "INTEGRAL"),
    "REDUZIDA": ("REDUZIDA", "PASSAGEM REDUZIDA"),
    "ALAVANCA": ("ALAVANCA", "MANOPLA"), "REDUTOR": ("REDUTOR", "CAIXA REDUTORA"),
    "BORRACHA AMBOS LADOS": ("BORRACHA AMBOS LADOS", "2RS", "2RSH", "2RS1", "DDU", "VEDADO"),
    "METALICA AMBOS LADOS": ("METALICA AMBOS LADOS", "ZZ", "2Z"),
    "ABERTO": ("ABERTO", "SEM VEDACAO"),
    "COM ANEL INTERNO": ("COM ANEL INTERNO",), "SEM ANEL INTERNO": ("SEM ANEL INTERNO",),
    # "DIN" sozinho tambem aparece em "TRILHO DIN" e em normas; so vale colado a DISJUNTOR
    "MINIDISJUNTOR DIN": ("MINIDISJUNTOR DIN", "MINIDISJUNTOR", "TERMOMAGNETICO DIN",
                          "DISJUNTOR DIN"),
    "CAIXA MOLDADA": ("CAIXA MOLDADA",), "MOTOR": ("MOTOR", "MOTOR PROTETOR"),
    "VERDE/AMARELO": ("VERDE/AMARELO", "VERDE-AMARELO", "VERDE AMARELO"),
}
NUMBER_WORDS = {"UNIPOLAR": "1", "BIPOLAR": "2", "TRIPOLAR": "3", "TETRAPOLAR": "4"}
FILLER = {"DE", "COM", "CURVA", "CURVO", "GRAUS", "GRAU", "G", "GIRATORIA", "GIRATORIO",
          "FIXO", "FIXA"}
TOKEN_ALIASES = {"FEM": "FEMEA", "90G": "90", "45G": "45", "FLG": "FLANGE", "DKOL": "DKO"}
STRAIGHT = {"RETA", "RETO"}
# termos que indicam mais de um valor permitido, sem decidir
AMBIGUOUS: dict[str, tuple[str, ...]] = {
    "INOX 316": ("ACO INOX FORJADO A182 F316", "ACO INOX FUNDIDO A351 CF8M",
                 "ACO INOX A403 WP316"),
    "ACO CARBONO": ("ACO CARBONO FORJADO A105", "ACO CARBONO FUNDIDO A216 WCB",
                    "ACO CARBONO A234 WPB", "ACO CARBONO A106 GR B", "ACO CARBONO API 5L GR B"),
    "INOX": ("ACO INOX 304", "ACO INOX 316", "ACO INOX FORJADO A182 F316",
             "ACO INOX FUNDIDO A351 CF8M", "ACO INOX A403 WP316"),
    "ZINCADO": ("ZINCADO BRANCO", "ZINCADO AMARELO"),
    "METRICA": ("METRICA GROSSA", "METRICA FINA"),
    "FLANGEADA": ("FLANGE FF", "FLANGE RF"),
    "FLANGES": ("FLANGE FF", "FLANGE RF"),
    "FLANGE": ("FLANGE FF", "FLANGE RF"),
    "ROSCADA": ("ROSCA BSP", "ROSCA NPT"),
    "ROSCA": ("ROSCA BSP", "ROSCA NPT"),
    "ACO FORJADO": ("ACO CARBONO FORJADO A105", "ACO INOX FORJADO A182 F316"),
}

MEASURE = r"\d+(?:,\d+)?"

# DN -> polegadas. Tubulacao (diametro nominal de tubos, valvulas e conexoes, ASME B36.10) e
# mangueira hidraulica (diametro interno, EN 853/856) usam tabelas diferentes: DN8 e 1/4" num
# tubo e 5/16" numa mangueira.
PIPE_DN_TO_POL = {6: "1/8POL", 8: "1/4POL", 10: "3/8POL", 15: "1/2POL", 20: "3/4POL",
                  25: "1POL", 32: "1.1/4POL", 40: "1.1/2POL", 50: "2POL", 65: "2.1/2POL",
                  80: "3POL", 90: "3.1/2POL", 100: "4POL", 125: "5POL", 150: "6POL",
                  200: "8POL", 250: "10POL", 300: "12POL", 350: "14POL", 400: "16POL",
                  450: "18POL", 500: "20POL", 600: "24POL"}
HOSE_DN_TO_POL = {5: "3/16POL", 6: "1/4POL", 8: "5/16POL", 10: "3/8POL", 12: "1/2POL",
                  16: "5/8POL", 19: "3/4POL", 25: "1POL", 31: "1.1/4POL", 38: "1.1/2POL",
                  51: "2POL"}
DASH_TO_POL = {3: "3/16POL", 4: "1/4POL", 5: "5/16POL", 6: "3/8POL", 8: "1/2POL",
               10: "5/8POL", 12: "3/4POL", 16: "1POL", 20: "1.1/4POL", 24: "1.1/2POL",
               32: "2POL"}
DN_TABLE = {"DIAMETRO NOMINAL": PIPE_DN_TO_POL, "DIAMETRO REDUZIDO": PIPE_DN_TO_POL,
            "DIAMETRO INTERNO": HOSE_DN_TO_POL}
DIAMETER_ATTRS = set(DN_TABLE)
# atributos com a mesma lista de valores, distinguidos so pela posicao no texto: no texto livre
# sao lidos pelo padrao da classe (ordem), nunca pela busca de valor permitido
POSITIONAL = {"TERMINAL A", "TERMINAL B"}


def canonical_value(name: str, value: str | None) -> str | None:
    """Forma canonica para comparar valores do mesmo atributo (DN100 = 4POL; -20 = 1.1/4POL;
    secao de cabo 2,5MM = 2,5MM2). Nao altera o valor registrado, so a comparacao."""
    if value is None:
        return None
    v = value.replace(" ", "")
    if name in DIAMETER_ATTRS:
        table = DN_TABLE[name]
        if (m := re.fullmatch(r"DN(\d+)", v)) and int(m.group(1)) in table:
            return table[int(m.group(1))]
        if name == "DIAMETRO INTERNO" and (m := re.fullmatch(r"-(\d+)", v)) \
                and int(m.group(1)) in DASH_TO_POL:
            return DASH_TO_POL[int(m.group(1))]
    if name in ("SECAO", "SECAO CABO") and re.fullmatch(rf"{MEASURE}MM", v):
        return v + "2"
    return v


@dataclass
class Value:
    attribute: str
    status: str = "ausente"
    value: str | None = None
    source: str = ""
    evidence: str = ""
    candidates: tuple[str, ...] = field(default=())


def _flex(text: str) -> str:
    """Regex de um valor aceitando espaco/hifen/ponto variaveis entre as partes."""
    parts = re.split(r"[\s\-]+", text)
    return r"[\s\-]?".join(re.escape(p) for p in parts)


@lru_cache(maxsize=4096)
def _value_pattern(form: str) -> re.Pattern:
    return re.compile(r"(?<![A-Z0-9])" + _flex(form) + r"(?![A-Z0-9])")


@lru_cache(maxsize=1024)
def _allowed_forms(attr: Attribute) -> list[tuple[str, str]]:
    """(valor permitido, forma no texto), formas mais longas primeiro."""
    forms = []
    for v in attr.allowed:
        forms.append((v, v))
        forms.extend((v, s) for s in VALUE_SYNONYMS.get(v, ()))
    return sorted(set(forms), key=lambda f: len(f[1]), reverse=True)


def match_allowed(attr: Attribute, text: str) -> tuple[list[str], list[str]]:
    """Valores permitidos citados em `text`. Devolve (valores, evidencias).

    Formas contidas em formas mais longas ja encontradas sao ignoradas (ACO INOX 316 nao conta
    tambem como ACO CARBONO; SEXTAVADA FLANGEADA nao conta tambem como SEXTAVADA).
    """
    found: dict[str, str] = {}
    spans: list[tuple[int, int]] = []
    for value, form in _allowed_forms(attr):
        for m in _value_pattern(form).finditer(text):
            if any(a <= m.start() and m.end() <= b for a, b in spans):
                continue
            spans.append(m.span())
            found.setdefault(value, m.group(0))
    return list(found), list(found.values())


def _ambiguous(attr: Attribute, text: str) -> tuple[str, ...]:
    for term, options in AMBIGUOUS.items():
        cands = tuple(o for o in options if o in attr.allowed)
        if len(cands) > 1 and _value_pattern(term).search(text):
            return cands
    return ()


SEGMENT_SPLIT = re.compile(r";|(?<!\d),|,(?!\d)| - ")


def segments(text_norm: str) -> list[tuple[str | None, str]]:
    """Divide o texto em (chave, valor). Trechos sem ':' tem chave None."""
    out = []
    for seg in SEGMENT_SPLIT.split(text_norm):
        seg = seg.strip()
        if not seg:
            continue
        if ":" in seg:
            k, v = seg.split(":", 1)
            k = re.sub(r"^(?:COM |DE )", "", k.strip())
            out.append((k, v.strip()))
        else:
            out.append((None, seg))
    return out


# --- validadores de formato para atributos de valor livre ----------------------------------
FORMAT_RE: dict[str, str] = {
    "COMPRIMENTO": rf"^{MEASURE}MM$|^\d+(?:\.\d+/\d+|/\d+)?POL$",
    "COMPRIMENTO EXTERNO": rf"^{MEASURE}MM$",
    "DIAMETRO EXTERNO": rf"^{MEASURE}MM$|^\d+(?:\.\d+/\d+|/\d+)?POL$",
    "DIAMETRO NOMINAL": r"^\d+(?:\.\d+/\d+|/\d+)?POL$|^DN\s?\d+$",
    "DIAMETRO INTERNO": rf"^{MEASURE}MM$|^\d+(?:\.\d+/\d+|/\d+)?POL$|^DN\s?\d+$|^-\d+$",
    "DIAMETRO EIXO": rf"^{MEASURE}MM$", "DIAMETRO ALOJAMENTO": rf"^{MEASURE}MM$",
    "DIAMETRO REDUZIDO": r"^\d+(?:\.\d+/\d+|/\d+)?POL$|^DN\s?\d+$",
    "LARGURA": rf"^{MEASURE}MM$", "ESPESSURA": rf"^{MEASURE}MM$", "SECAO": rf"^{MEASURE}MM2?$",
    "SECAO CABO": rf"^{MEASURE}MM2$", "PRESSAO TRABALHO": rf"^{MEASURE}(?:BAR|PSI)$",
    "NUMERO CONDUTORES": r"^\d+$", "CA": r"^\d{3,6}$", "POTENCIA": rf"^{MEASURE}W$",
    "CORRENTE NOMINAL": rf"^{MEASURE}A$", "CORRENTE AC3": rf"^{MEASURE}A$",
    "DIAMETRO": rf"^{MEASURE}MM$", "DIAMETRO VISOR": rf"^{MEASURE}MM$",
    "DISTANCIA SENSORA": rf"^{MEASURE}MM$",
}


def _tokens(text: str) -> set[str]:
    toks = (TOKEN_ALIASES.get(t, t) for t in re.findall(r"[A-Z0-9/]+", text))
    return {t for t in toks if t not in FILLER}


def token_set_match(attr: Attribute, raw: str) -> list[str]:
    """Valores permitidos com as mesmas palavras em outra ordem ('JIC FEMEA 90' ->
    'FEMEA CURVA 90 GRAUS JIC'). So 'RETA/RETO' pode faltar no texto."""
    raw_t = _tokens(raw)
    if len(raw_t) < 2:
        return []
    hits = []
    for v in attr.allowed:
        vt = _tokens(v)
        if raw_t <= vt and (vt - raw_t) <= STRAIGHT:
            hits.append(v)
    return hits


def _accept(attr: Attribute, raw: str) -> Value | None:
    """Valida o valor rotulado para o atributo. None = nao serve para este atributo."""
    raw = re.sub(r"\([^)]*\)", "", raw).strip()  # "1POL (-16)" -> "1POL"
    if not raw:
        return None
    if attr.allowed:
        values, ev = match_allowed(attr, raw)
        if len(values) == 1:
            return Value(attr.name, "presente", values[0], "chave:valor", ev[0])
        if len(values) > 1:
            return Value(attr.name, "conflitante", None, "chave:valor", raw, tuple(values))
        hits = token_set_match(attr, raw)
        if len(hits) == 1:
            return Value(attr.name, "presente", hits[0], "chave:valor (palavras)", raw)
        if len(hits) > 1:
            return Value(attr.name, "ambiguo", None, "chave:valor (palavras)", raw, tuple(hits))
        cands = _ambiguous(attr, raw)
        if cands:
            return Value(attr.name, "ambiguo", None, "chave:valor", raw, cands)
        return None
    if attr.name == "NUMERO CONDUTORES" and raw in NUMBER_WORDS:
        return Value(attr.name, "presente", NUMBER_WORDS[raw], "chave:valor", raw)
    pat = FORMAT_RE.get(attr.name)
    if pat is None or re.match(pat, raw):
        return Value(attr.name, "presente", raw, "chave:valor", raw)
    return None


def _merge(cur: Value, new: Value) -> Value:
    """Junta duas leituras do mesmo atributo; valores diferentes viram conflito."""
    if cur.status == "ausente":
        return new
    if new.status == "ausente":
        return cur
    if cur.status == "presente" and new.status == "presente":
        if canonical_value(cur.attribute, cur.value) == canonical_value(new.attribute, new.value) \
                or ref_key(cur.value) == ref_key(new.value):
            return cur
        return Value(cur.attribute, "conflitante", None, f"{cur.source} + {new.source}",
                     f"{cur.evidence} | {new.evidence}", (cur.value, new.value))
    if cur.status == "presente" and new.status == "ambiguo":
        return cur if cur.value in new.candidates else Value(
            cur.attribute, "conflitante", None, cur.source, cur.evidence,
            (cur.value, *new.candidates))
    if new.status == "presente" and cur.status == "ambiguo":
        return _merge(new, cur)
    if "conflitante" in (cur.status, new.status):  # conflito nunca e descartado
        cands = tuple(dict.fromkeys(
            [*(cur.candidates or ([cur.value] if cur.value else [])),
             *(new.candidates or ([new.value] if new.value else []))]))
        return Value(cur.attribute, "conflitante", None, f"{cur.source} + {new.source}",
                     f"{cur.evidence} | {new.evidence}", cands)
    return cur if cur.status == "presente" else new


# --- padroes especificos por classe --------------------------------------------------------
BITOLA_M = r"(?<![A-Z0-9])(M\d{1,2}(?:X\d(?:,\d{1,2})?)?)(?![A-Z0-9,])"
INCH = r"(\d+(?:\.\d+/\d+|/\d+)?POL)"


def _fastener_patterns(cls: PdmClass, text: str, vals: dict[str, Value]) -> None:
    names = {a.name for a in cls.attributes}
    if "BITOLA" in names and vals["BITOLA"].status == "ausente":
        m = re.search(BITOLA_M, text) or (re.search(INCH, text)
                                          if re.search(r"\bUN[CF]\b", text) else None)
        if m:
            vals["BITOLA"] = _checked(cls, "BITOLA", m.group(1), "padrao", m.group(0))
    if "COMPRIMENTO" in names and vals["COMPRIMENTO"].status == "ausente":
        m = re.search(BITOLA_M + rf"\s+({MEASURE}MM)", text)
        if m:
            vals["COMPRIMENTO"] = Value("COMPRIMENTO", "presente", m.group(2), "padrao",
                                        m.group(0))
        elif re.search(r"\bUN[CF]\b", text):
            inches = re.findall(INCH, text)
            if len(inches) >= 2:
                vals["COMPRIMENTO"] = Value("COMPRIMENTO", "presente", inches[1], "padrao",
                                            " ".join(inches[:2]))
    if "PARA PARAFUSO" in names and vals["PARA PARAFUSO"].status == "ausente":
        m = re.search(BITOLA_M, text)
        if m:
            vals["PARA PARAFUSO"] = _checked(cls, "PARA PARAFUSO", m.group(1), "padrao",
                                             m.group(0))
    if "ROSCA" in names and vals["ROSCA"].status in ("ausente", "ambiguo"):
        bit = vals.get("BITOLA")
        # a rosca segue a bitola lida, mesmo que o passo nao esteja na lista (M12X1,25)
        if bit and bit.value and bit.status in ("presente", "nao interpretavel") \
                and re.fullmatch(r"M\d{1,2}(?:X\d(?:,\d{1,2})?)?", bit.value):
            fine = "X" in bit.value
            vals["ROSCA"] = Value("ROSCA", "inferido", "METRICA FINA" if fine else
                                  "METRICA GROSSA", "regra PDM",
                                  f"bitola {bit.value}: " + ("passo explicito" if fine else
                                  "sem passo -> metrica grossa (regra 2 da PDM)"))


def _checked(cls: PdmClass, name: str, raw: str, source: str, ev: str) -> Value:
    attr = next(a for a in cls.attributes if a.name == name)
    if attr.allowed and raw not in attr.allowed:
        return Value(name, "nao interpretavel", raw, source, ev)
    return Value(name, "presente", raw, source, ev)


def _first(text: str, pat: str) -> re.Match | None:
    return re.search(pat, text)


def _class_patterns(cls: PdmClass, text: str, vals: dict[str, Value], row: dict) -> None:
    cid = cls.id_pdm
    miss = {k for k, v in vals.items() if v.status == "ausente"}
    if cid in ("PDM001", "PDM002", "PDM003", "PDM004", "PDM005", "PDM006"):
        _fastener_patterns(cls, text, vals)
    elif cid in ("PDM020", "PDM021", "PDM022", "PDM023"):
        if "REFERENCIA" in miss and (m := _first(
                text, r"(?<![A-Z0-9])((?:UCP)?\d{4,5}[A-Z0-9]*(?:[\-/][A-Z0-9]+)*)")):
            vals["REFERENCIA"] = _checked(cls, "REFERENCIA", m.group(1), "padrao", m.group(0))
            ref = vals["REFERENCIA"].value or ""
            for v, forms in (("BORRACHA AMBOS LADOS", ("2RS",)), ("METALICA AMBOS LADOS",
                                                                 ("ZZ", "2Z"))):
                if ("VEDACAO" in vals and vals["VEDACAO"].status == "ausente"
                        and any(f in ref for f in forms)):
                    vals["VEDACAO"] = Value("VEDACAO", "presente", v, "padrao",
                                            f"sufixo da referencia {ref}")
            if "FOLGA" in vals and vals["FOLGA"].status == "ausente" and "C3" in ref:
                vals["FOLGA"] = Value("FOLGA", "presente", "C3", "padrao", f"referencia {ref}")
    elif cid == "PDM031":
        if {"DIAMETRO INTERNO", "SECAO"} & miss and (m := _first(
                text, rf"(?<![A-Z0-9])({MEASURE})\s?X\s?({MEASURE})(?:MM)?(?![A-Z0-9])")):
            if "DIAMETRO INTERNO" in miss:
                vals["DIAMETRO INTERNO"] = Value("DIAMETRO INTERNO", "presente",
                                                 m.group(1) + "MM", "padrao", m.group(0))
            if "SECAO" in miss:
                vals["SECAO"] = Value("SECAO", "presente", m.group(2) + "MM", "padrao",
                                      m.group(0))
        if "DUREZA" in miss and (m := _first(text, r"\b(70|90)\s?SHORE(?: A)?\b")):
            vals["DUREZA"] = Value("DUREZA", "presente", f"{m.group(1)} SHORE A", "padrao",
                                   m.group(0))
    elif cid == "PDM032":
        keys = ["DIAMETRO EIXO", "DIAMETRO ALOJAMENTO", "LARGURA"]
        if set(keys) & miss:
            m = _first(text, rf"(?<![A-Z0-9])({MEASURE})X({MEASURE})X({MEASURE})(?![A-Z0-9])")
            nums = list(m.groups()) if m else re.findall(rf"(?<![A-Z0-9,])({MEASURE})MM", text)
            if len(nums) >= 3:
                for k, n in zip(keys, nums[:3], strict=True):
                    if k in miss:
                        vals[k] = Value(k, "presente", n + "MM", "padrao",
                                        m.group(0) if m else " ".join(nums[:3]))
    elif cid in ("PDM040", "PDM041", "PDM042", "PDM043", "PDM044", "PDM033", "PDM034",
                 "PDM050", "PDM051"):
        if "DIAMETRO NOMINAL" in miss and (m := _first(text, INCH + r"|\b(DN\s?\d+)\b")):
            vals["DIAMETRO NOMINAL"] = Value("DIAMETRO NOMINAL", "presente",
                                             m.group(1) or m.group(2), "padrao", m.group(0))
        if "CLASSE PRESSAO" in miss and (m := _first(text, r"(?<!\d)(\d{3,4}#|PN \d{2})(?!\w)")):
            vals["CLASSE PRESSAO"] = _checked(cls, "CLASSE PRESSAO", m.group(1), "padrao",
                                              m.group(0))
    elif cid in ("PDM060", "PDM061"):
        if "SECAO CABO" in miss and (m := _first(text, rf"(?<![A-Z0-9,])({MEASURE}MM2)")):
            vals["SECAO CABO"] = Value("SECAO CABO", "presente", m.group(1), "padrao", m.group(0))
        if "NUMERO CONDUTORES" in miss and (m := _first(text, r"\b(UNIPOLAR|BIPOLAR|TRIPOLAR|"
                                                              r"TETRAPOLAR)\b")):
            vals["NUMERO CONDUTORES"] = Value("NUMERO CONDUTORES", "presente",
                                              NUMBER_WORDS[m.group(1)], "padrao", m.group(0))
            miss.discard("NUMERO CONDUTORES")
        if "SECAO" in miss and (m := _first(text, rf"(?:(?<=X)|(?<![A-Z0-9,]))({MEASURE}MM2)")):
            vals["SECAO"] = Value("SECAO", "presente", m.group(1), "padrao", m.group(0))
        if "NUMERO CONDUTORES" in miss and (m := _first(
                text, r"\b(\d{1,2})\s?(?:VIAS|CONDUTORES)\b|\bVIAS\s(\d{1,2})\b|"
                      r"(?<![A-Z0-9,])(\d{1,2})X\d+(?:,\d+)?MM2")):
            n = next(g for g in m.groups() if g)
            vals["NUMERO CONDUTORES"] = Value("NUMERO CONDUTORES", "presente", n, "padrao",
                                              m.group(0))
    elif cid in ("PDM062", "PDM063", "PDM064"):
        if "FAIXA AJUSTE" in miss and (m := _first(text, rf"(?<![A-Z0-9,])({MEASURE}-{MEASURE}A)")):
            vals["FAIXA AJUSTE"] = _checked(cls, "FAIXA AJUSTE", m.group(1), "padrao", m.group(0))
        for name in ("CORRENTE NOMINAL", "CORRENTE AC3"):
            if name in miss and (m := _first(text, rf"(?<![A-Z0-9,\-])({MEASURE})\s?(?:A|AMP)\b")):
                vals[name] = Value(name, "presente", m.group(1) + "A", "padrao", m.group(0))
    elif cid in ("PDM010", "PDM011", "PDM012", "PDM013", "PDM014"):
        if POSITIONAL <= set(vals) and POSITIONAL & miss:
            attr = next(a for a in cls.attributes if a.name == "TERMINAL A")
            term = (r"(?:(?:MACHO|FEMEA|FEM)(?: (?:RETA|RETO|CURVA|GIRATORIA|FIXO))?(?: (?:45|90)"
                    r"(?:G| GRAUS)?)? (?:JIC|NPT|BSP|ORFS|DKO)|(?:JIC|NPT|BSP|ORFS|DKO) "
                    r"(?:MACHO|FEMEA|FEM)(?: (?:RETA|RETO|CURVA|GIRATORIA))?(?: (?:45|90)"
                    r"(?:G| GRAUS)?)?)")
            found = [m.group(0) for m in re.finditer(r"(?<![A-Z0-9])" + term + r"(?![A-Z0-9])",
                                                    text)]
            taken = [vals[n].value for n in ("TERMINAL A", "TERMINAL B") if n not in miss]
            for t in taken:  # terminal ja lido por chave nao e relido para a outra posicao
                hit = next((f for f in found if token_set_match(attr, f) == [t]), None)
                if hit is not None:
                    found.remove(hit)
            slots = [n for n in ("TERMINAL A", "TERMINAL B") if n in miss]
            for name, raw in zip(slots, found, strict=False):
                hits = token_set_match(attr, raw)
                vals[name] = (Value(name, "presente", hits[0], "padrao (ordem no texto)", raw)
                              if len(hits) == 1 else
                              Value(name, "ambiguo", None, "padrao", raw, tuple(hits))
                              if hits else Value(name, "nao interpretavel", raw, "padrao", raw))
        if "DIAMETRO INTERNO" in miss and (m := _first(text, INCH)):
            vals["DIAMETRO INTERNO"] = Value("DIAMETRO INTERNO", "presente", m.group(1), "padrao",
                                             m.group(0))
        if "PRESSAO TRABALHO" in miss and (m := _first(text, rf"(?<![A-Z0-9,])({MEASURE}(?:BAR|PSI))")):
            vals["PRESSAO TRABALHO"] = Value("PRESSAO TRABALHO", "presente", m.group(1), "padrao",
                                             m.group(0))
        if "COMPRIMENTO" in miss and (m := _first(text, r"(?<![A-Z0-9,])(\d{3,5}MM)")):
            vals["COMPRIMENTO"] = Value("COMPRIMENTO", "presente", m.group(1), "padrao",
                                        m.group(0))
    elif cid in ("PDM065",):
        if "POTENCIA" in miss and (m := _first(text, rf"(?<![A-Z0-9,])({MEASURE}W)\b")):
            vals["POTENCIA"] = Value("POTENCIA", "presente", m.group(1), "padrao", m.group(0))
    elif cid in ("PDM080", "PDM081", "PDM082", "PDM066", "PDM067"):
        mms = re.findall(rf"(?<![A-Z0-9,])({MEASURE}MM)(?![A-Z0-9])", text)
        first_name = {"PDM066": "DISTANCIA SENSORA", "PDM067": "DIAMETRO VISOR"}.get(cid,
                                                                                   "DIAMETRO")
        if first_name in miss and mms:
            vals[first_name] = Value(first_name, "presente", mms[0], "padrao", mms[0])
        if cid == "PDM081" and "ESPESSURA" in miss and len(mms) >= 2:
            vals["ESPESSURA"] = Value("ESPESSURA", "presente", mms[1], "padrao", " ".join(mms[:2]))
        if cid == "PDM067" and "FAIXA" in miss and (m := _first(
                text, rf"(?<![A-Z0-9,])({MEASURE}\s?(?:A|-)\s?{MEASURE}\s?(?:BAR|PSI|KGF/CM2))")):
            vals["FAIXA"] = Value("FAIXA", "presente", m.group(1), "padrao", m.group(0))
    elif cid in ("PDM100", "PDM110"):
        if "FABRICANTE" in vals and vals["FABRICANTE"].status == "ausente" and row.get("fab"):
            vals["FABRICANTE"] = _checked(cls, "FABRICANTE", row["fab"], row["fab_src"],
                                          row["fab"])
        if ("REFERENCIA FABRICANTE" in vals and vals["REFERENCIA FABRICANTE"].status == "ausente"
                and row.get("ref")):
            vals["REFERENCIA FABRICANTE"] = Value("REFERENCIA FABRICANTE", "presente",
                                                  row["ref"], row["ref_src"], row["ref"])
        if "MODELO EQUIPAMENTO" in vals and vals["MODELO EQUIPAMENTO"].status == "ausente":
            attr = next(a for a in cls.attributes if a.name == "MODELO EQUIPAMENTO")
            tkey = ref_key(text)
            hits = [v for v in attr.allowed if len(ref_key(v)) >= 4 and ref_key(v) in tkey]
            hits = [h for h in hits if not any(h != o and ref_key(h) in ref_key(o) for o in hits)]
            if len(hits) == 1:
                vals["MODELO EQUIPAMENTO"] = Value("MODELO EQUIPAMENTO", "presente", hits[0],
                                                   "valor permitido no texto", hits[0])
            elif len(hits) > 1:
                vals["MODELO EQUIPAMENTO"] = Value("MODELO EQUIPAMENTO", "conflitante", None,
                                                   "valor permitido no texto", ", ".join(hits),
                                                   tuple(hits))


def extract_record(cls: PdmClass, text_norm: str, row: dict | None = None) -> dict[str, Value]:
    """Atributos de um registro ja classificado. `row` traz fabricante e referencia
    normalizados (fab, fab_src, ref, ref_src) para as classes por referencia."""
    row = row or {}
    vals = {a.name: Value(a.name) for a in cls.attributes}
    attrs = {a.name: a for a in cls.attributes}
    free: list[str] = []
    for key, raw in segments(text_norm):
        if key is None:
            free.append(raw)
            continue
        targets = [t for t in (*KEY_SYNONYMS.get(key, ()), key) if t in attrs]
        accepted = None
        for t in dict.fromkeys(targets):
            accepted = _accept(attrs[t], raw)
            if accepted:
                vals[t] = _merge(vals[t], accepted)
                break
        if accepted is None:
            if targets:
                t = targets[0]
                if vals[t].status == "ausente":
                    vals[t] = Value(t, "nao interpretavel", raw, "chave:valor", f"{key}: {raw}")
            free.append(raw)  # valor pode citar outro atributo (ex.: ROSCA: M12)
    free_text = " ; ".join(free)
    for name, attr in attrs.items():
        if not attr.allowed or vals[name].status in ("conflitante",) or (
                name in POSITIONAL and POSITIONAL <= set(attrs)):
            continue
        values, ev = match_allowed(attr, free_text)
        if len(values) == 1:
            new = Value(name, "presente", values[0], "valor permitido no texto", ev[0])
        elif len(values) > 1:
            new = Value(name, "conflitante", None, "valor permitido no texto", " | ".join(ev),
                        tuple(values))
        else:
            cands = _ambiguous(attr, free_text)
            new = Value(name, "ambiguo", None, "texto", free_text[:60], cands) if cands \
                else Value(name)
        if vals[name].status == "nao interpretavel" and new.status == "presente":
            vals[name] = new
        elif vals[name].status != "nao interpretavel":
            vals[name] = _merge(vals[name], new)
    _class_patterns(cls, text_norm, vals, row)
    return vals


def extract_frame(df: pd.DataFrame, classes: pd.Series, pdm: Pdm) -> pd.DataFrame:
    """Tabela longa: uma linha por (registro, atributo da classe)."""
    rows = []
    for idx, cid in classes.dropna().items():
        cls = pdm.classes[cid]
        r = df.loc[idx]
        field_ref, text_ref = r.get("REFERENCIA_FABRICANTE"), r.get("REF_TEXTO")
        field_ref = field_ref if isinstance(field_ref, str) and field_ref.strip() else None
        text_ref = text_ref if isinstance(text_ref, str) and text_ref.strip() else None
        ref, ref_src = (field_ref, "referencia (campo)") if field_ref else \
            (text_ref, "referencia (texto)") if text_ref else (None, "")
        fab = r.get("FABRICANTE_NORM")
        ctx = {"fab": fab if isinstance(fab, str) else None,
               "fab_src": f"fabricante ({r.get('FABRICANTE_ORIGEM')})",
               "ref": ref, "ref_src": ref_src}
        for name, v in extract_record(cls, r["TEXTO_NORM"], ctx).items():
            rows.append((r["_record_id"], r["CODIGO_MATERIAL"], cid, name, v.status, v.value,
                         v.source, v.evidence[:120], " | ".join(v.candidates)))
    return pd.DataFrame(rows, columns=["_record_id", "CODIGO_MATERIAL", "ID_PDM", "ATRIBUTO",
                                       "STATUS", "VALOR", "FONTE", "EVIDENCIA", "CANDIDATOS"])

