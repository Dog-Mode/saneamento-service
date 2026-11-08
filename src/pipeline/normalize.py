"""Normalizacao deterministica do cadastro (card M5, parte 1).

Regras gerais, que nao dependem da classe do item. Os sinonimos que dependem da classe
(ex.: `CLASSE:` e resistencia num parafuso e pressao numa valvula) ficam para a extracao.

Nada aqui altera as colunas originais: `normalize_base` so acrescenta colunas novas.

Colunas produzidas:
- TEXTO: descricao longa em maiusculas, sem acento e sem o prefixo de bloqueio;
- TEXTO_NORM: TEXTO com abreviacoes expandidas, substantivo corrigido e medidas no formato da
  PDM (1/2POL, 16,25MM, M12). Mantem a estrutura `CHAVE: VALOR` para a extracao;
- TEXTO_CANON: TEXTO_NORM sem pontuacao, rotulos e palavras vazias, para similaridade;
- SUBSTANTIVO_NORM e SUBSTANTIVO_ORIGEM (pdm | abreviacao | erro de digitacao | desconhecido);
- REF_CAMPO_KEY, REF_TEXTO, REF_KEY, REF_ORIGEM, REF_COMPARACAO: referencia do fabricante;
- FABRICANTE_NORM, FABRICANTE_ORIGEM;
- UNIDADE_NORM, UNIDADE_SITUACAO; NCM_NORM, NCM_SITUACAO.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

import numpy as np
import pandas as pd

NORMALIZATION_VERSION = "7"

BLOCK_RE = re.compile(r"^\s*NAO UTILIZAR\s*-\s*USAR COD\s*(\d+)\s*-\s*")
_B = r"(?<![A-Z0-9])"  # inicio de termo
_E = r"(?![A-Z0-9])"  # fim de termo


def fold(text: object) -> str:
    """Maiusculas, sem acento, espacos simples. Valor ausente vira ''."""
    if text is None or (isinstance(text, float) and np.isnan(text)):
        return ""
    s = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s.upper()).strip()


def ref_key(text: object) -> str:
    """Referencia sem separadores (espaco, hifen, ponto, barra). Nada mais e removido."""
    return re.sub(r"[^A-Z0-9]", "", fold(text))


def strip_block(text: str) -> tuple[str, str | None]:
    """Remove o prefixo 'NAO UTILIZAR - USAR COD <alvo> - ' e devolve (texto, alvo)."""
    m = BLOCK_RE.match(text)
    return (text[m.end():], m.group(1)) if m else (text, None)


# --- substantivo (primeira palavra) ------------------------------------------------------

NOUN_ALIASES: dict[str, str] = {
    "PARAF": "PARAFUSO", "PARAF.": "PARAFUSO", "MANG": "MANGUEIRA", "MANG.": "MANGUEIRA",
    "VALV": "VALVULA", "VALV.": "VALVULA", "JTA": "JUNTA", "PCA": "PORCA", "ARR": "ARRUELA",
    "ROL": "ROLAMENTO", "ROL.": "ROLAMENTO", "FILT": "FILTRO", "FILT.": "FILTRO",
    "LAMP": "LAMPADA", "LAMP.": "LAMPADA", "DISJ": "DISJUNTOR", "DISJ.": "DISJUNTOR",
    "CONTACTOR": "CONTATOR", "CONT": "CONTATOR", "CONT.": "CONTATOR", "RET.": "RETENTOR",
    "MANOM": "MANOMETRO", "MANOM.": "MANOMETRO", "COTOV": "COTOVELO", "COTOV.": "COTOVELO",
    "JOELHO": "COTOVELO", "CURVA": "COTOVELO", "CONDUTOR": "CABO", "FLG": "FLANGE",
    "COR.": "CORREIA", "T": "TE", "BOTINA": "CALCADO", "BOTA": "CALCADO", "TERM": "TERMINAL",
    "TERM.": "TERMINAL", "NIPPLE": "NIPLE", "FUS": "FUSIVEL", "FUS.": "FUSIVEL",
    "TAMPAO": "CAP", "VERGALHAO": "BARRA", "ELETR": "ELETRODO", "ELETR.": "ELETRODO",
    "HEXAGONAL": "PARAFUSO HEXAGONAL",  # substantivo omitido; HEXAGONAL vira SEXTAVADO depois
}
# frases no inicio da descricao (antes da troca palavra a palavra)
HEAD_PHRASES: list[tuple[str, str]] = [
    (r"^ELEMENTO FILTRANTE\b", "FILTRO"),
    (r"^(?:ANEL )?O[\s\-]?RING\b", "ANEL O-RING"),
    (r"^O\s?RING\b", "ANEL O-RING"),
    (r"^CAIXA MANCAL\b", "MANCAL"),
    # so substantivos que na PDM existem apenas como "ANEL ..." (VEDACAO EIXO e outro item)
    (r"^(DESGASTE|EXPULSOR|LABIRINTO)\b", r"ANEL \1"),
    (r"^ANEL RETENTOR\b", "RETENTOR"),
    # sinonimos de cabecalho (substantivo + qualificador da PDM)
    (r"^ARRUELA (?:PLANA|CHATA)\b", "ARRUELA LISA"),
    (r"^ARRUELA (?:DE )?(?:MOLA|PRESSAO)\b", "ARRUELA PRESSAO"),
    (r"^DISCO (?:DE )?(CORTE|DESBASTE|FLAP)\b", r"DISCO ABRASIVO \1"),
    (r"^MANG(?:UEIRA|\.)? (?:DE )?SUCCAO\b", "MANGOTE SUCCAO"),
    (r"^MANG(?:UEIRA|\.)? MULTIUSO\b", "MANGUEIRA INDUSTRIAL MULTIUSO"),
]


def noun_vocab(pdm) -> tuple[str, ...]:
    """Substantivos da PDM recebida, para corrigir erros de digitacao no inicio da descricao."""
    words = {c.noun for c in pdm.classes.values() if not c.noun.startswith("(")}
    words |= {n.split()[0] for n in (*pdm.spare_nouns, *pdm.fitting_nouns)}
    return tuple(sorted(words))


@lru_cache(maxsize=8)
def _typo_targets(vocab: tuple[str, ...]) -> tuple[str, ...]:
    return (*vocab, *(k for k in NOUN_ALIASES if len(k) >= 4))


def normalize_noun(text: str, vocab: tuple[str, ...] | None = None) -> tuple[str, str]:
    """Corrige o inicio da descricao. Devolve (texto, origem da correcao).

    1) a primeira palavra: abreviacao/sinonimo (NOUN_ALIASES) ou erro de digitacao;
    2) depois, frases de cabecalho (HEAD_PHRASES) sobre o resultado, para que "ARR PLANA"
       vire "ARRUELA PLANA" e entao "ARRUELA LISA".
    """
    from rapidfuzz import fuzz, process

    vocab = vocab if vocab is not None else ()  # sem PDM: so abreviacoes conhecidas
    origin = "desconhecido"
    m = re.match(r"^([A-Z][A-Z\-\.]*)", text)
    if m:
        word = m.group(1)
        if word in vocab:
            origin = "pdm"
        elif word in NOUN_ALIASES:
            text, origin = NOUN_ALIASES[word] + text[m.end():], "abreviacao"
        elif len(word) >= 4:
            hit = process.extractOne(word.rstrip("."), _typo_targets(vocab), scorer=fuzz.ratio,
                                     score_cutoff=80)
            if hit:
                fixed = NOUN_ALIASES.get(hit[0], hit[0])  # CNDUTOR -> CONDUTOR -> CABO
                text, origin = fixed + text[m.end():], "erro de digitacao"
    for pat, repl in HEAD_PHRASES:
        new = re.sub(pat, repl, text)
        if new != text:
            text = new
            origin = "abreviacao" if origin in ("pdm", "desconhecido") else origin
    return text, origin


# --- abreviacoes gerais (qualquer posicao) -------------------------------------------------

# (padrao, substituicao). Ordem importa: frases antes de palavras.
TEXT_RULES: list[tuple[str, str]] = [
    # parafuso Allen = sextavado interno
    (_B + r"(?:CAB(?:ECA)?\.? )?(?:SEXT(?:AVAD[OA])?\.?|HEXAGONAL) (?:ALLEN|INTERNO)" + _E,
     "SEXTAVADO INTERNO"),
    (_B + r"ALLEN (?:CAB(?:ECA)?\.? )?SEXT(?:AVAD[OA])?\.?" + _E, "SEXTAVADO INTERNO"),
    (_B + r"ALLEN" + _E, "SEXTAVADO INTERNO"),
    (_B + r"CAB(?:ECA)?\.? SEXTAVADA" + _E, "SEXTAVADO"),  # porca "SEXTAVADA" fica
    (_B + r"(?:SEXTAVADO|SEXT\.?|HEXAGONAL) INT\.?" + _E, "SEXTAVADO INTERNO"),
    (_B + r"(?:SEXT\.?|HEXAGONAL)" + _E, "SEXTAVADO"),
    # qualificadores abreviados
    (r"(?<=^VALVULA )RET\.?" + _E, "RETENCAO"),
    (r"(?<=^VALVULA )GAV\.?" + _E, "GAVETA"),
    (r"(?<=^VALVULA )BORB\.?" + _E, "BORBOLETA"),
    (_B + r"RIG\.?" + _E, "RIGIDO"),
    (_B + r"AUTO[\s\-]?COMP(?:ENSADOR)?\.?" + _E, "AUTOCOMPENSADOR"),
    (r"(?<=^ROLAMENTO )(.{0,30}?)ROLETES" + _E, r"\1ROLOS"),
    (r"(?<=^ROLAMENTO )ROL\.? (?=AUTOCOMPENSADOR|CONICOS?)", "ROLOS "),
    # HID so depois de substantivos conhecidos (LAMPADA HID e outra coisa); genero segue o nome
    (_B + r"(MANGUEIRA|ESCAVADEIRA|UNIDADE|TURBINA|BOMBA) HID\.?" + _E, r"\1 HIDRAULICA"),
    (_B + r"(FILTRO|OLEO|CILINDRO|SISTEMA|MOTOR) HID\.?" + _E, r"\1 HIDRAULICO"),
    (r"(?<=^MANGUEIRA )IND\.?" + _E, "INDUSTRIAL"),
    (r"(?<=^DISCO )ABRAS\.?" + _E, "ABRASIVO"),
    (r"(?<=^BARRA )(?:ROSC\.?|ROSCA TOTAL)" + _E, "ROSCADA"),
    (r"(?<=^ARRUELA )PRES\.?" + _E, "PRESSAO"),
    # rotulos de referencia -> PN
    (_B + r"(?:P/N|PART NUMBER|COD(?:IGO)?\.? (?:DO )?FABRIC(?:ANTE)?|REF(?:ERENCIA)?\.? "
     r"(?:DO )?FABRIC(?:ANTE)?|REF(?:ERENCIA)? FBRICANTE)" + _E, "PN"),
    # rotulos de fabricante
    (_B + r"(?:FABR?\.?|MARCA)(?=\s*:|\s+[A-Z])" + _E, "FABRICANTE"),
    # chaves abreviadas (so quando seguidas de ':')
    (_B + r"(?:COMPR?\.?|C)(?=\s*:)", "COMPRIMENTO"),
    (_B + r"(?:D\.I\.|DI|DIAM\.? INT(?:ERNO)?\.?)(?=\s*:)", "DIAMETRO INTERNO"),
    (_B + r"(?:D\.E\.|DIAM\.? EXT(?:ERNO)?\.?)(?=\s*:)", "DIAMETRO EXTERNO"),
    (_B + r"(?:DN|DIAM\.? NOMINAL)(?=\s*:)", "DIAMETRO NOMINAL"),
    (_B + r"DIAM\.? ALOJ(?:AMENTO)?\.?(?=\s*:)", "DIAMETRO ALOJAMENTO"),
    (_B + r"DIAM\.? EIXO(?=\s*:)", "DIAMETRO EIXO"),
    (_B + r"(?:L|LARG\.?)(?=\s*:)", "LARGURA"),
    (_B + r"(?:PT|PRESS\.? TRAB\.?|PRESSAO TRAB\.?)(?=\s*:)", "PRESSAO TRABALHO"),
    (_B + r"(?:TERM\.?|LADO) ([AB])(?=\s*:)", r"TERMINAL \1"),
    (_B + r"TERM(?:INAL|\.)? 1(?=\s*:|\s+[A-Z])", "TERMINAL A"),
    (_B + r"TERM(?:INAL|\.)? 2(?=\s*:|\s+[A-Z])", "TERMINAL B"),
    (_B + r"MAT\.? (TERMINAIS|CORPO|DISCO|CAIXA|FITA)(?=\s*:)", r"MATERIAL \1"),
    (_B + r"(?:C\.A\.|CA NR|CERT\.? APROVACAO)(?=\s*:)", "CA"),
    (_B + r"ACAB\.?(?=\s*:)", "ACABAMENTO"),
    (_B + r"TAM\.?(?=\s*:)", "TAMANHO"),
    (_B + r"SECAO TRANSV\.?(?=\s*:)", "SECAO"),
    (_B + r"CL\.?(?=\s*:)", "CLASSE"),
    (_B + r"N\.? VIAS(?=\s*:)", "NUMERO CONDUTORES"),
    # palavras abreviadas em qualquer posicao
    (_B + r"DIAM\.?" + _E, "DIAMETRO"),
    (_B + r"MAT\.?" + _E, "MATERIAL"),
    (_B + r"APLIC\.?" + _E, "APLICACAO"),
    (_B + r"MOD\.?" + _E, "MODELO"),
    (_B + r"EQUIP\.?" + _E, "EQUIPAMENTO"),
    (_B + r"REF\.?" + _E, "REFERENCIA"),
    (_B + r"(?:AC\.? |ACO )?CARB(?:ONO)?\.?" + _E, "ACO CARBONO"),
    (_B + r"AC\.? (INOX|LIGA)" + _E, r"ACO \1"),
    (_B + r"ZINC\.?" + _E, "ZINCADO"),
    (_B + r"GALV\.?" + _E, "GALVANIZADO"),
    (_B + r"OXID\.?" + _E, "OXIDADO"),
    (_B + r"ESF\.?" + _E, "ESFERA"),
    (_B + r"HIDR\.?" + _E, "HIDRAULICA"),
    (_B + r"PNEUM\.?" + _E, "PNEUMATICA"),
    (_B + r"ELET\.?" + _E, "ELETRICO"),
    (_B + r"SEG\.?" + _E, "SEGURANCA"),
    (_B + r"MONT\.?" + _E, "MONTADA"),
    (_B + r"CAB\.?" + _E, "CABECA"),
    (_B + r"POT\.?" + _E, "POTENCIA"),
    (_B + r"TENS\.?" + _E, "TENSAO"),
    (_B + r"LUBR\.?" + _E, "LUBRIFICANTE"),
    (_B + r"O[\s\-]?RING" + _E, "O-RING"),
    (r"(ROSCA\s*:\s*)(?:MF|ROSCA FINA)" + _E, r"\1METRICA FINA"),
    (r"(ROSCA\s*:\s*)(?:MA|ROSCA GROSSA)" + _E, r"\1METRICA GROSSA"),
    (_B + r"ROSCA (?:MF|FINA)" + _E, "ROSCA METRICA FINA"),
    (_B + r"ROSCA (?:MA|GROSSA)" + _E, "ROSCA METRICA GROSSA"),
]
_TEXT_RULES = [(re.compile(p), r) for p, r in TEXT_RULES]


# --- medidas -------------------------------------------------------------------------------

def _decimal(num: str) -> str:
    """'120,0' -> '120'; '3.2' -> '3,2'; '1.5' -> '1,5'; '1.000' -> '1000' (milhar)."""
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", num):  # ponto como separador de milhar
        return num.replace(".", "")
    num = num.replace(".", ",")
    if "," in num:
        whole, frac = num.split(",", 1)
        frac = frac.rstrip("0")
        return f"{whole},{frac}" if frac else whole
    return num


def normalize_measures(text: str) -> str:
    s = re.sub(r"(POL|\")X(?=\d)", r"\1 X ", text)  # 3/4 POLX2.1/4POL -> 3/4 POL X 2.1/4POL
    # polegadas: 1 1/4" | 1-1/4 POL | 1.1/4 IN -> 1.1/4POL ; 1/2" -> 1/2POL ; 2" -> 2POL
    s = re.sub(r"(?<![\d./])(\d+)[ \-](\d+/\d+)\s?(?:\"|(?:POL(?:EGADAS?)?|IN)" + _E + ")",
               r"\1.\2POL", s)
    s = re.sub(r"(?<![\d/])(\d+(?:\.\d+/\d+|/\d+)?)\s?(?:\"|POL(?:EGADAS?)?\b|IN\b)", r"\1POL", s)
    s = re.sub(r"POL\"", "POL", s)
    # secao de cabo e milimetros (decimal com virgula, sem ',0')
    num = r"(\d{1,3}(?:\.\d{3})+|\d+(?:[.,]\d+)?)"
    s = re.sub(r"(?<![\d,.])" + num + r"\s?MM2" + _E, lambda m: _decimal(m[1]) + "MM2", s)
    s = re.sub(r"(?<![\d,.])" + num + r"\s?MM" + _E, lambda m: _decimal(m[1]) + "MM", s)
    # bitola metrica: M-12 | M 12 -> M12 (so com 1-2 digitos e nao seguido de outra letra)
    s = re.sub(_B + r"M\s?-\s?(\d{1,2})(?=X|[^A-Z0-9]|$)", r"M\1", s)
    s = re.sub(_B + r"M\s(\d{1,2})(?=[X\s,;]|$)", r"M\1", s)
    # MxPasso x Comprimento: M10X1,25X80 -> M10X1,25 80MM ; M24X2X130 -> M24X2 130MM
    s = re.sub(_B + r"(M\d{1,2})\s?X\s?([1-3](?:,\d{1,2})?)\s?X\s?(\d+(?:,\d+)?)(?:\s?MM)?"
               + _E, r"\1X\2 \3MM", s)
    # MxN: N ate 3 e passo de rosca (M8X1, M12X1,5); acima disso e comprimento (M12X50)
    s = re.sub(_B + r"(M\d{1,2})\s?X\s?(\d+(?:,\d+)?)(?:\s?MM)?" + _E,
               lambda m: f"{m[1]}X{m[2]}" if float(m[2].replace(",", ".")) <= 3
               else f"{m[1]} {_decimal(m[2])}MM", s)
    # classe de pressao e unidades eletricas coladas ao numero
    s = re.sub(r"(\d)\s+#", r"\1#", s)
    # unidades eletricas/pressao coladas ao numero; "A", "V" e "K" sozinhos so quando nao ha
    # outro numero em seguida ("DE 10 A 20MM" e faixa, nao corrente)
    s = re.sub(r"(?<![\d,.])(\d{1,3}(?:\.\d{3})+|\d+(?:[.,]\d+)?)\s"
               r"(W|VCA|VCC|KA|KV|BAR|PSI|(?:A|V|K)(?!\s*\d))" + _E,
               lambda m: _decimal(m[1]) + m[2], s)
    return s


# --- texto completo ----------------------------------------------------------------------

def tidy_punctuation(text: str) -> str:
    s = re.sub(r"\s*:\s*", ": ", text)
    s = re.sub(r"\s*;\s*", "; ", s)
    s = re.sub(r"\s*,\s*(?=[^\d])", ", ", s)  # nao separa decimais (1,5)
    s = re.sub(r"\s+", " ", s)
    return s.strip(" ;,-")


def normalize_text(text: str, vocab: tuple[str, ...] | None = None) -> tuple[str, str]:
    """TEXTO (ja dobrado e sem prefixo) -> (TEXTO_NORM, origem do substantivo)."""
    s, origin = normalize_noun(text, vocab)
    for pat, repl in _TEXT_RULES:
        s = pat.sub(repl, s)
    s = normalize_measures(s)
    return tidy_punctuation(s), origin


CANON_STOPWORDS = {
    "DE", "DA", "DO", "COM", "PARA", "P/", "E", "EM", "A", "O", "TIPO", "USO", "APLICACAO",
    "MODELO", "EQUIPAMENTO", "FABRICANTE", "PN", "REFERENCIA", "CODIGO", "COD", "MATERIAL",
    "NORMA", "CONSTRUCAO", "CONF", "PADRAO", "CLASSE", "BITOLA", "COMPRIMENTO", "DIAMETRO",
    "NOMINAL", "ACABAMENTO", "TRATAMENTO", "REVESTIMENTO", "RESISTENCIA", "GRAU",
}


def canonical(text_norm: str) -> str:
    """Texto para similaridade: sem pontuacao estrutural, sem rotulos e palavras vazias."""
    s = re.sub(r"[;:()]| - |(?<!\d),|,(?!\d)", " ", text_norm)  # mantem virgula decimal
    return " ".join(t for t in s.split() if t not in CANON_STOPWORDS)


# --- referencia, fabricante, unidade, NCM -------------------------------------------------

# Rotulo de referencia. REFERENCIA tambem e atributo de rolamento na PDM, entao o texto nao e
# reescrito: so a extracao aceita esses rotulos.
REF_LABEL_RE = re.compile(r"(?<![A-Z0-9])(?:PN|REFERENCIA|REF|CODIGO|COD)(?=[\s:\.])[\s:\.]*")
_NUM_GROUP = re.compile(r"^\d[\d\-\./]*$")


def extract_reference(text: str) -> str | None:
    """Primeira referencia rotulada no texto (PN, REF, COD...).

    O primeiro termo precisa parecer codigo: ter digito, ou ser prefixo curto de letras seguido
    de numero ("HD 997/4", "W 950"). Os termos seguintes so entram se forem grupos numericos
    ("1927 7714 88"). Medidas (42MM), palavras (ANTIGA, ATLAS) e rotulos (D.E.) encerram.
    """
    for m in REF_LABEL_RE.finditer(text):
        rest = re.split(r"[,;]| - ", text[m.end():], maxsplit=1)[0].split()
        if not rest:
            continue
        first = rest[0].rstrip(".:")
        nxt = rest[1] if len(rest) > 1 else ""
        if any(ch.isdigit() for ch in first) and re.fullmatch(r"[A-Z0-9][A-Z0-9\-\./]*", first):
            if re.fullmatch(r"\d+(?:[.,]\d+)?(?:MM|POL|MM2)", first):
                continue  # medida, nao codigo
            parts = [first]
        elif re.fullmatch(r"[A-Z]{1,3}", first) and _NUM_GROUP.match(nxt):
            parts, rest = [first, nxt], rest[1:]
        else:
            continue
        tail = rest[1:]
        i, lettered = 0, False
        while i < len(tail):
            tok = tail[i]
            if _NUM_GROUP.match(tok) or (lettered and re.fullmatch(r"[A-Z0-9]*\d[A-Z0-9]*", tok)):
                parts.append(tok)
            elif (re.fullmatch(r"[B-DF-NP-Z]", tok) and i + 1 < len(tail)  # nao E/A/O
                  and re.fullmatch(r"[A-Z0-9]*\d[A-Z0-9]*", tail[i + 1])):
                parts += [tok, tail[i + 1]]  # letra isolada no meio: "0381 D 050 BN4HC"
                i, lettered = i + 1, True
            else:
                break
            i += 1
        return " ".join(parts).rstrip(".-/")
    return None


def compare_refs(field_key: object, text_key: object) -> str:
    field_key = field_key if isinstance(field_key, str) and field_key else None
    text_key = text_key if isinstance(text_key, str) and text_key else None
    if not field_key and not text_key:
        return "ausente"
    if not field_key or not text_key:
        return "so no campo" if field_key else "so no texto"
    if field_key == text_key:
        return "iguais"
    if field_key.lstrip("0") == text_key.lstrip("0"):
        return "iguais sem zeros a esquerda"
    if field_key.startswith(text_key) or text_key.startswith(field_key):
        return "uma contem a outra (sufixo)"
    return "divergentes"


UNIT_MAP = {"PC": "PC", "PCA": "PC", "PC.": "PC", "PECA": "PC", "UN": "PC", "UND": "PC",
            "M": "M", "MT": "M", "MTS": "M", "METRO": "M", "PR": "PR", "PAR": "PR",
            "KG": "KG", "L": "L", "LT": "L", "LITRO": "L"}


def normalize_unit(raw: object) -> tuple[str | None, str]:
    u = fold(raw)
    if not u:
        return None, "ausente"
    if str(raw).strip().upper() in ("PC", "M", "PR", "KG", "L"):  # sem dobrar: PÇ nao e PC
        return u, "pdm"
    if u in UNIT_MAP:
        return UNIT_MAP[u], "sinonimo"
    return None, f"fora da PDM ({u})"


def normalize_ncm(raw: object) -> tuple[str | None, str]:
    s = fold(raw)
    if not s:
        return None, "ausente"
    digits = re.sub(r"\D", "", s)
    if len(digits) != 8:
        return None, "nao interpretavel"
    norm = f"{digits[:4]}.{digits[4:6]}.{digits[6:]}"
    return norm, "pdm" if norm == s else "formato corrigido"


def _manufacturer_pattern(names: list[str]) -> re.Pattern | None:
    names = sorted({fold(n) for n in names if fold(n)}, key=len, reverse=True)
    if not names:
        return None
    return re.compile(_B + "(" + "|".join(map(re.escape, names)) + ")" + _E)


def normalize_base(base: pd.DataFrame, manufacturers: list[str] | None = None,
                   vocab: tuple[str, ...] | None = None) -> pd.DataFrame:
    """Acrescenta as colunas normalizadas ao DataFrame da base. Originais intocados."""
    df = base.copy()
    folded = df["DESCRICAO_LONGA"].map(fold)
    parts = folded.map(strip_block)
    df["TEXTO"] = parts.str[0]
    df["ALVO_ERP"] = parts.str[1]
    normed = df["TEXTO"].map(lambda t: normalize_text(t, vocab))
    df["TEXTO_NORM"] = normed.str[0]
    df["SUBSTANTIVO_ORIGEM"] = normed.str[1]
    df["SUBSTANTIVO_NORM"] = df["TEXTO_NORM"].str.extract(r"^([A-Z][A-Z\-]*)")[0]
    df["TEXTO_CANON"] = df["TEXTO_NORM"].map(canonical)

    df["REF_CAMPO_KEY"] = df["REFERENCIA_FABRICANTE"].map(ref_key).replace("", None)
    df["REF_TEXTO"] = df["TEXTO_NORM"].map(extract_reference)
    text_key = df["REF_TEXTO"].map(ref_key).replace("", None)
    df["REF_COMPARACAO"] = [compare_refs(f, t) for f, t in
                            zip(df["REF_CAMPO_KEY"], text_key, strict=True)]
    df["REF_KEY"] = df["REF_CAMPO_KEY"].fillna(text_key)
    df["REF_ORIGEM"] = np.where(df["REF_CAMPO_KEY"].notna(), "campo",
                                np.where(text_key.notna(), "texto", "ausente"))

    names = manufacturers if manufacturers is not None else \
        df["FABRICANTE"].dropna().unique().tolist()
    pat = _manufacturer_pattern(names)
    in_text = df["TEXTO_NORM"].map(
        lambda t: (m.group(1) if pat and (m := pat.search(t)) else None))
    field = df["FABRICANTE"].map(fold).replace("", None)
    df["FABRICANTE_NORM"] = field.fillna(in_text)
    df["FABRICANTE_ORIGEM"] = np.where(field.notna(), "campo",
                                       np.where(in_text.notna(), "texto", "ausente"))

    unit = df["UNIDADE_MEDIDA"].map(normalize_unit)
    df["UNIDADE_NORM"], df["UNIDADE_SITUACAO"] = unit.str[0], unit.str[1]
    ncm = df["NCM"].map(normalize_ncm)
    df["NCM_NORM"], df["NCM_SITUACAO"] = ncm.str[0], ncm.str[1]
    df["NORMALIZACAO_VERSAO"] = NORMALIZATION_VERSION
    return df
