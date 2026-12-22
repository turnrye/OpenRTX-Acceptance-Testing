# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

import numpy as np
import pytest

from oat import dmr, dmr_fec, dmr_pdu, fsk4

RATE = 250000
OFFSET = -75000.0


def capture(bursts, offset=OFFSET, noise=0.01, outer=dmr.NOMINAL_OUTER_HZ,
            seed=1):
    """A call on the air, with silence around it and a little noise."""
    iq = dmr.call_iq(bursts, RATE, offset, outer)
    pad = np.zeros(int(0.5 * RATE), dtype=np.complex64)
    iq = np.concatenate([pad, iq, pad])
    rng = np.random.default_rng(seed)
    iq = iq + noise * (rng.standard_normal(len(iq))
                       + 1j * rng.standard_normal(len(iq)))
    return iq.astype(np.complex64)


def test_bptc_data_comes_back_out_of_its_interleave():
    data = np.random.default_rng(3).integers(0, 2, 96, dtype=np.uint8)
    assert np.array_equal(dmr.bptc_data(dmr.bptc_encode(data)), data)


def test_link_control_carries_its_ids():
    lc = dmr.link_control(dmr.FLCO_PRIVATE, 3106123, 91)
    assert dmr.parse_link_control(lc) == {
        "flco": 3, "fid": 0, "destination_id": 91, "source_id": 3106123}


def test_each_voice_sync_is_its_data_sync_upside_down():
    for name, other in dmr.COMPLEMENT.items():
        assert np.array_equal(dmr.SYNC_PATTERNS[name],
                              -dmr.SYNC_PATTERNS[other])


def test_a_call_decodes_with_its_link_control_and_timing():
    bursts = dmr.call_bursts(3106123, 91, colour_code=5, superframes=4)
    (m,) = dmr.measure_dmr_capture(capture(bursts, OFFSET + 300), RATE,
                                   OFFSET)
    assert (m.lc_headers, m.terminators, m.voice_syncs) == (3, 1, 4)
    assert m.colour_codes == [5]
    assert (m.source_id, m.destination_id, m.group_call) == (3106123, 91,
                                                             True)
    assert m.sync_family == "ms" and m.polarity == "normal"
    assert m.burst_period_s == pytest.approx(0.06, abs=1e-4)
    assert m.outer_deviation_hz == pytest.approx(1944, rel=0.03)
    assert m.deviation_ratio == pytest.approx(3, rel=0.03)
    assert m.carrier_offset_hz - OFFSET == pytest.approx(300, abs=20)


def test_an_inverted_call_reads_inverted_with_the_same_contents():
    bursts = dmr.call_bursts(1234567, 7654321, colour_code=3, group=False,
                             superframes=2)
    (m,) = dmr.measure_dmr_capture(np.conj(capture(bursts)), RATE, -OFFSET)
    assert m.polarity == "inverted"
    assert (m.source_id, m.destination_id, m.group_call) == (1234567,
                                                             7654321, False)


def test_direct_mode_syncs_decode_as_well():
    bursts = dmr.call_bursts(1, 2, colour_code=1, superframes=1,
                             family="ts1")
    (m,) = dmr.measure_dmr_capture(capture(bursts), RATE, OFFSET)
    assert m.sync_family == "ts1" and m.lc_found


def test_one_burst_read_wrong_is_outvoted():
    bursts = dmr.call_bursts(1234567, 91, colour_code=3, superframes=2)
    bad = fsk4.symbols_to_bits(bursts[0])
    bad[:40] ^= 1  # the first header's information, around its sync
    bursts[0] = fsk4.bits_to_symbols(bad)
    (m,) = dmr.measure_dmr_capture(capture(bursts), RATE, OFFSET)
    assert (m.source_id, m.destination_id) == (1234567, 91)


def test_bursts_are_one_transmission_and_two_calls_are_two():
    a = dmr.call_iq(dmr.call_bursts(1, 2, superframes=1), RATE, OFFSET)
    gap = np.zeros(int(0.5 * RATE), dtype=np.complex64)
    iq = np.concatenate([gap, a, gap, a, gap])
    assert len(dmr.measure_dmr_capture(iq, RATE, OFFSET)) == 2


def test_generated_lc_bursts_match_mmdvm():
    from test_dmr_fec import MMDVM_HEADER, MMDVM_LC
    sent = dmr.info_burst("ms_data", 1, dmr.VOICE_LC_HEADER,
                          dmr.bits_octets(dmr.lc_info(
                              MMDVM_LC, dmr.VOICE_LC_HEADER)))
    sent[108:156] = 0  # MMDVMHost's sync left at zero
    assert dmr.bits_octets(sent).hex().upper() == MMDVM_HEADER


def test_generated_voice_bursts_embed_the_lc_as_mmdvm_does():
    from test_dmr_fec import MMDVM_LC, MMDVM_VOICE_B_TO_F
    bursts = dmr.superframe("ms", 1, MMDVM_LC)
    assert np.array_equal(bursts[0][108:156],
                          fsk4.bits(dmr.SYNCS["ms_voice"], 48))
    for burst, ref in zip(bursts[1:], MMDVM_VOICE_B_TO_F):
        ref_bits = dmr.octet_bits(bytes.fromhex(ref))
        assert np.array_equal(burst[108:156], ref_bits[108:156])


def test_burst_fields_round_trip_through_their_codes():
    for cc in range(16):
        for dt in range(11):
            assert dmr.read_slot_type(dmr.slot_type_bits(cc, dt)) == (cc, dt,
                                                                      0)
        for lcss in range(4):
            bits = dmr.emb_bits(cc, lcss, pi=bool(cc & 1))
            bits[3] ^= 1
            bits[12] ^= 1
            assert dmr.read_emb(bits) == (cc, bool(cc & 1), lcss, 2)
    for at in (False, True):
        for tc in (0, 1):
            for lcss in range(4):
                tact = dmr.tact_bits(at, tc, lcss)
                cach = dmr.cach_bits(tact, np.ones(17, dtype=np.uint8))
                bad = cach.copy()
                bad[dmr.CACH_TACT_AT[(tc + 2 * lcss) % 7]] ^= 1
                got, payload = dmr.split_cach(bad)
                assert dmr.read_tact(got) == (at, tc, lcss, 1)
                assert payload.all()


def test_the_cach_puts_the_tact_where_mmdvm_does():
    # MMDVM's createCACH (DMRTX.cpp), as the ai5us branch's
    # tests/unit/dmr_repeater.cpp restates it: AT, TC, LCSS(1), LCSS(0) at
    # bits 0, 4, 8, 12, parity at 14, 18 and 22
    for at in (0, 1):
        for tc in (0, 1):
            for ls1 in (0, 1):
                for ls0 in (0, 1):
                    cach = dmr.cach_bits(dmr.tact_bits(at, tc,
                                                       2 * ls1 + ls0),
                                         np.zeros(17, dtype=np.uint8))
                    assert list(np.flatnonzero(cach)) == [
                        i for i, v in ((0, at), (4, tc), (8, ls1),
                                       (12, ls0), (14, at ^ tc ^ ls1),
                                       (18, tc ^ ls1 ^ ls0),
                                       (22, at ^ tc ^ ls0)) if v]


def test_lc_info_is_checked_by_its_own_mask_only():
    lc = dmr_pdu.voice_lc(3106123, 91)
    info = dmr.lc_info(lc, dmr.VOICE_LC_HEADER)
    assert dmr.read_lc_info(info, dmr.VOICE_LC_HEADER) == (lc, 0)
    assert dmr.read_lc_info(info, dmr.TERMINATOR_LC)[1] == -1


def test_a_call_embeds_its_lc_then_alias_and_position_in_turn():
    bits = dmr.voice_call_bits(dmr_pdu.voice_lc(1, 2), superframes=4,
                               embedded=[b"\x00" * 9, b"\x04" + bytes(8)])
    assert len(bits) == 3 + 4 * 6 + 1
    a = dmr_fec.embedded_lc_decode(np.concatenate(
        [b[116:148] for b in bits[4:8]]))
    b = dmr_fec.embedded_lc_decode(np.concatenate(
        [b[116:148] for b in bits[10:14]]))
    assert a[1] and b[1]
    assert dmr.bits_octets(a[0])[0] == 0 and dmr.bits_octets(b[0])[0] == 4
    # Burst F: LCSS single fragment, the Null embedded message
    f = bits[8]
    assert dmr.read_emb(np.concatenate([f[108:116], f[148:156]]))[2] == 0
    assert not f[116:148].any()


def test_tdma_iq_keys_each_slot_or_fills_the_downlink():
    rate = 96000
    burst = dmr.idle_bits(1, "ts1")
    direct = dmr.tdma_iq(([burst, burst], [None, burst]), rate)
    slot = int(0.03 * rate)
    assert len(direct) == pytest.approx(6 * slot, abs=2)
    power = np.abs(direct) ** 2
    # TS2 of the first frame is silent; TS1 and TS2 of the second are not
    assert power[2 * slot + slot // 2] < 1e-6
    assert power[3 * slot + slot // 2] > 0.1
    assert power[4 * slot + slot // 2] > 0.1
    down = dmr.tdma_iq(([burst], []), rate, downlink=True)
    assert np.all(np.abs(down[slot + 50:3 * slot - 50]) > 0.1)
