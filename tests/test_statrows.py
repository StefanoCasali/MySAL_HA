"""Test del calcolo delle righe delle statistiche."""

import importlib.util
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("mysal_statrows", ROOT / "custom_components" / "mysal" / "statrows.py")
statrows = importlib.util.module_from_spec(_spec)
sys.modules["mysal_statrows"] = statrows
_spec.loader.exec_module(statrows)


def d(month, day=1):
    return datetime(2026, month, day)


def rows(result):
    return [(r.start.month, r.start.day, r.state, r.sum) for r in result]


def test_primo_import():
    result = statrows.build_rows([(d(7), 24), (d(8), 17), (d(8, 24), 2)], [], 0)
    assert rows(result) == [(7, 1, 24, 24), (8, 1, 17, 41), (8, 24, 2, 43)]


def test_parte_dalla_somma_prima_della_finestra():
    result = statrows.build_rows([(d(7), 24)], [], 1000)
    assert rows(result) == [(7, 1, 24, 1024)]


def test_stima_corretta_dalla_lettura():
    # prima: 01/09-30/09 stimato 9 e 01/10-31/10 stimato 9
    # poi arriva una lettura al 15/10: settembre reale 12, ottobre diviso in due
    before = statrows.build_rows([(d(9), 9), (d(10), 9)], [], 100)
    assert rows(before) == [(9, 1, 9, 109), (10, 1, 9, 118)]
    after = statrows.build_rows([(d(9), 12), (d(10), 5), (d(10, 15), 4)], [r.start for r in before], 100)
    assert rows(after) == [(9, 1, 12, 112), (10, 1, 5, 117), (10, 15, 4, 121)]


def test_righe_vecchie_senza_periodo_restano_a_zero():
    # una riga stimata al 20/10 non esiste più: viene riscritta senza consumo
    existing = [d(9), d(10), d(10, 20), d(11)]
    result = statrows.build_rows([(d(9), 12), (d(10), 9)], existing, 0)
    assert rows(result) == [(9, 1, 12, 12), (10, 1, 9, 21), (10, 20, 0, 21), (11, 1, 0, 21)]


def test_righe_prima_della_finestra_non_toccate():
    result = statrows.build_rows([(d(9), 12)], [d(8), d(9)], 50)
    assert rows(result) == [(9, 1, 12, 62)]


def test_stesso_inizio_sommato_e_vuoto():
    assert rows(statrows.build_rows([(d(9), 1.25), (d(9), 2)], [], 0)) == [(9, 1, 3.25, 3.25)]
    assert statrows.build_rows([], [d(9)], 10) == []
