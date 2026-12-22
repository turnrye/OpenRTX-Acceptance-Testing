# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

import numpy as np
import pytest

from oat import fsk4, p25

RATE = 250000
OFFSET = -75000.0


def test_the_carrier_stays_up_through_a_transmission_without_gaps():
    iq = p25.call_iq(p25.call_symbols(0x293, 4), RATE, OFFSET)
    pad = np.zeros(int(0.5 * RATE), dtype=np.complex64)
    rng = np.random.default_rng(2)
    iq = np.concatenate([pad, iq, pad])
    iq = (iq + 0.01 * (rng.standard_normal(len(iq))
                       + 1j * rng.standard_normal(len(iq)))
          ).astype(np.complex64)
    ((start, stop),) = fsk4.find_keyed_spans(iq, RATE, OFFSET)
    carrier = fsk4.demodulate(iq, RATE, start, stop, OFFSET).carrier
    assert carrier.mean() > 0.98
    # Up once, down once
    assert np.count_nonzero(np.diff(carrier.astype(int))) <= 2


def test_c4fm_holds_a_steady_symbol_at_its_level():
    # TIA-102.BAAA-B 8.4: the pulse's gain at 0 Hz is the raised cosine's
    dev = fsk4.deviation(np.full(400, 3), 1800, "c4fm", p25.ALPHA)
    assert np.allclose(dev[1000:3000], 1800, rtol=0.005)


def test_c4fm_peaks_at_pi_over_2_of_the_outer_level_on_the_test_pattern():
    # TIA-102.BAAA-B 8.4.1: +3, +3, -3, -3 comes out as a 1.2 kHz sine of
    # peak deviation pi/2 times the outer level, about 2827 Hz
    dev = fsk4.deviation(p25.preamble_symbols("kenwood", 400), 1800, "c4fm",
                         p25.ALPHA)
    assert np.max(np.abs(dev[1000:3000])) == pytest.approx(
        np.pi / 2 * 1800, rel=0.01)


def test_c4fm_reads_its_levels_only_after_the_integrate_and_dump():
    symbols = np.random.default_rng(5).choice([-3, -1, 1, 3], 2000)
    dev = fsk4.deviation(symbols, 1800, "c4fm", p25.ALPHA)
    kept = slice(20, -20)

    def levels(d, first):
        values = fsk4.read_symbols(d, first, len(symbols))[kept]
        return fsk4.deviation_levels(values, symbols[kept])

    raw_outer, _ = levels(dev, 0)
    # The integrate and dump reads half a sample late
    outer, inner = levels(fsk4.integrate_and_dump(dev), 0.5)
    # The symbol centres read about 1.18 times the level before it
    assert raw_outer / 1800 == pytest.approx(1.18, abs=0.02)
    assert outer == pytest.approx(1800, rel=0.005)
    assert outer / inner == pytest.approx(3, abs=0.01)
