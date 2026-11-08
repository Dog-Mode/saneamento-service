"""Resultado da preparacao da base: normalizar -> classificar -> extrair -> avaliar.

Os dados originais nunca sao alterados. O resultado traz versoes de cada etapa para rastrear.
A preparacao em si fica em pipeline.prepare, com a PDM recebida.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from src.pipeline import classify, extract, normalize, quality


@dataclass
class Prepared:
    records: pd.DataFrame  # base + colunas normalizadas + classe, indexada por _record_id
    attributes: pd.DataFrame  # uma linha por (registro, atributo) com STATUS_FINAL e MOTIVO
    summary: pd.DataFrame  # uma linha por registro: completude e defeitos

    @property
    def versions(self) -> dict[str, str]:
        return {"normalizacao": normalize.NORMALIZATION_VERSION,
                "classificacao": classify.CLASSIFY_VERSION,
                "extracao": extract.EXTRACT_VERSION, "qualidade": quality.QUALITY_VERSION}
