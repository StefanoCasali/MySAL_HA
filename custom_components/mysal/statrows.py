"""Calcolo delle righe da scrivere nelle statistiche esterne.

Senza dipendenze da Home Assistant, così si può testare da solo.

A ogni aggiornamento si riscrive tutta la finestra di periodi letta dal
portale: una riga con lo stesso inizio sostituisce quella già nel database,
quindi un consumo stimato viene corretto quando il portale lo rende reale.
Le righe già scritte che non corrispondono più a nessun periodo (per esempio
uno stimato che il portale ha ridiviso alla data di una lettura nuova)
vengono riscritte senza consumo, per non contarle due volte.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class Row:
    start: datetime
    state: float  # valore del periodo
    sum: float  # totale progressivo


def build_rows(
    periods: list[tuple[datetime, float]],
    existing_starts: list[datetime],
    base_sum: float,
    digits: int = 3,
) -> list[Row]:
    """Righe per la finestra che parte dal primo dei `periods`.

    `periods` sono (inizio, valore) dei periodi da importare, `existing_starts`
    gli inizi delle righe già nel database dentro la finestra, `base_sum` la
    somma dell'ultima riga prima della finestra (0 se non ce ne sono).
    """
    if not periods:
        return []
    values: dict[datetime, float] = {}
    for start, value in periods:
        values[start] = values.get(start, 0.0) + value
    window_start = min(values)
    for start in existing_starts:
        if start >= window_start:
            values.setdefault(start, 0.0)

    rows: list[Row] = []
    total = base_sum
    for start in sorted(values):
        total = round(total + values[start], digits)
        rows.append(Row(start=start, state=round(values[start], digits), sum=total))
    return rows
