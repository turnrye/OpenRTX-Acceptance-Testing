# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

import numpy as np
import pytest

from oat import p25, p25_units

RATE = 250000
OFFSET = -75000.0


def capture(symbols, offset=OFFSET, noise=0.01, seed=2):
    """A call on the air, with silence around it and a little noise."""
    iq = p25.call_iq(symbols, RATE, offset)
    pad = np.zeros(int(0.5 * RATE), dtype=np.complex64)
    iq = np.concatenate([pad, iq, pad])
    rng = np.random.default_rng(seed)
    iq = iq + noise * (rng.standard_normal(len(iq))
                       + 1j * rng.standard_normal(len(iq)))
    return iq.astype(np.complex64)


def test_a_data_unit_has_its_status_symbols_every_36():
    unit = p25.data_unit(0x293, p25.LDU1)
    assert len(unit) == p25.UNIT_SYMBOLS[p25.LDU1]
    status = p25.status_positions(len(unit))
    assert np.all(unit[status] == p25.STATUS)
    assert np.flatnonzero(status)[0] == 35


def test_a_call_decodes_its_units_nac_and_timing():
    (m,) = p25.measure_p25_capture(
        capture(p25.call_symbols(0x293, 6), OFFSET + 250), RATE, OFFSET)
    assert m.units == ["HDU", "LDU1", "LDU2", "LDU1", "LDU2", "LDU1",
                       "LDU2", "TDU"]
    assert m.nacs == [0x293]
    assert m.hdu_found and m.ldus_in_order and m.terminator == "TDU"
    assert m.unit_period_s == pytest.approx(0.18, abs=1e-3)
    assert m.outer_deviation_hz == pytest.approx(1800, rel=0.03)
    assert m.deviation_ratio == pytest.approx(3, rel=0.03)
    assert m.carrier_offset_hz - OFFSET == pytest.approx(250, abs=20)
    assert m.polarity == "normal"


@pytest.mark.parametrize("payload", ["random", "silence", "tone"])
def test_a_standard_call_reads_the_standard_deviation(payload):
    # The silence and tone IMBE frames repeat: read at the raw symbol
    # centres, without the integrate and dump, this ideal transmitter's
    # ratio comes out 3.04 and 2.87
    preamble = p25.preamble_symbols("tia", 200)
    if payload == "random":
        symbols = p25.call_symbols(0x293, 6, preamble=preamble)
    else:
        symbols = p25_units.Call(nac=0x293, source=3106123, talkgroup=101,
                                 ldus=6, voice=payload).symbols(preamble)
    (m,) = p25.measure_p25_capture(capture(symbols), RATE, OFFSET)
    assert m.nid_bit_errors == 0
    assert m.outer_deviation_hz == pytest.approx(1800, rel=0.01)
    assert m.deviation_ratio == pytest.approx(3, abs=0.02)


def test_the_carrier_after_the_terminator_is_not_read_as_symbols():
    # Some radios keep the carrier up after the TDU, here unmodulated
    symbols = np.concatenate([
        p25.call_symbols(0x293, 2, preamble=p25.preamble_symbols("tia", 200)),
        p25.preamble_symbols("carrier", 400)])
    (m,) = p25.measure_p25_capture(capture(symbols), RATE, OFFSET)
    assert m.terminator == "TDU"
    assert m.inner_deviation_hz == pytest.approx(600, rel=0.01)
    assert m.symbol_error_percent < 1


def test_an_inverted_call_reads_inverted():
    (m,) = p25.measure_p25_capture(
        np.conj(capture(p25.call_symbols(0xF7E, 2, p25.TDULC))), RATE,
        -OFFSET)
    assert m.polarity == "inverted"
    assert m.nacs == [0xF7E] and m.terminator == "TDULC"


def test_ldus_out_of_turn_are_seen():
    units = [p25.data_unit(0x123, d) for d in (p25.HDU, p25.LDU1, p25.LDU1,
                                                p25.TDU)]
    (m,) = p25.measure_p25_capture(capture(np.concatenate(units)), RATE,
                                   OFFSET)
    assert m.ldus == 2 and not m.ldus_in_order


# NIDs as OpenRTX's encoder writes them (openrtx/src/protocols/P25/modem/
# Nid.cpp, P25::Nid::encode): NAC, DUID, codeword
FIRMWARE_NIDS = [(0x293, 0x0, 0x29300F3B5DF801C2),
                 (0x293, 0x5, 0x293555EF2C653437),
                 (0x293, 0xA, 0x293ABA93BEC26A2B),
                 (0x293, 0x3, 0x29333977728CED6E),
                 (0x293, 0xF, 0x293FE047CF5F5FDE),
                 (0xF7E, 0x5, 0xF7E5904E33C07705),
                 (0x123, 0x0, 0x123042BF5D8DCF8E),
                 (0x123, 0xA, 0x123AF717BEB7A467),
                 (0x000, 0x7, 0x0007F7BE4953AF0E),
                 (0xFFF, 0xC, 0xFFFCC9B3D08B1352)]


@pytest.mark.parametrize("nac,duid,word", FIRMWARE_NIDS)
def test_a_nid_is_the_firmwares_codeword(nac, duid, word):
    from oat import fsk4
    assert fsk4.number(p25.nid_bits(nac, duid)) == word


def test_nid_errors_count_the_bits_off_the_codeword():
    nid = p25.nid_bits(0x293, p25.LDU1)
    assert p25.nid_errors(nid) == 0
    nid[20] ^= 1
    nid[47] ^= 1
    assert p25.nid_errors(nid) == 2


def test_a_clean_call_has_clean_nids_and_symbols():
    (m,) = p25.measure_p25_capture(
        capture(p25.call_symbols(0x293, 4)), RATE, OFFSET)
    assert m.nid_bit_errors == 0 and m.nid_worst_errors == 0
    assert m.symbol_error_percent < 4
    (noisy,) = p25.measure_p25_capture(
        capture(p25.call_symbols(0x293, 4), noise=0.15), RATE, OFFSET)
    assert noisy.symbol_error_percent > m.symbol_error_percent


@pytest.mark.parametrize("pattern", ["tia", "kenwood", "carrier"])
def test_a_preamble_shows_as_time_to_the_first_sync(pattern):
    symbols = p25.call_symbols(
        0x293, 2, preamble=p25.preamble_symbols(pattern, 576))
    (m,) = p25.measure_p25_capture(capture(symbols), RATE, OFFSET)
    assert m.units[0] == "HDU" and m.nid_bit_errors == 0
    assert m.first_sync_s == pytest.approx(576 / 4800, abs=0.01)



def test_a_carrier_without_a_frame_sync_has_no_polarity():
    (m,) = p25.measure_p25_capture(
        capture(p25.preamble_symbols("tia", 2000)), RATE, OFFSET)
    assert m.units == [] and m.polarity == "unknown"
