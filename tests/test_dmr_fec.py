# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

from itertools import combinations

import numpy as np
import pytest

from oat import dmr_fec, fsk4

# Bursts MMDVMHost builds for a group call from 3100001 to talkgroup 91 on
# colour code 1, syncs left at zero, as the tests of the ai5us software
# DMR layer 2 (OpenRTX branch ai5us/master, tests/unit/dmr_protocol.cpp)
# record them: the voice LC header, then voice bursts B to F
MMDVM_HEADER = ("03C30FD218701F4042101540446000000000000E31500A702520"
                "0AA066C1750354")
MMDVM_VOICE_B_TO_F = (
    "00000000000000000000000000013050F0C0691000000000000000000000000000",
    "000000000000000000000000000170A0C000074000000000000000000000000000",
    "000000000000000000000000000170C17050074000000000000000000000000000",
    "00000000000000000000000000015141E091B07000000000000000000000000000",
    "0000000000000000000000000001100000000E2000000000000000000000000000",
)
MMDVM_LC = bytes.fromhex("00000000005B2F4D61")

# The idle message's information bits (TS 102 361-1 table D.2) and its
# BPTC(196,96) encode matrix after R(3), 13 rows of 15 (figure D.1)
IDLE_INFO = bytes.fromhex("ff83df1732094ed1e7cd8a91")
IDLE_MATRIX = """
    0 0 0 1 1 1 1 1 1 1 1 0 1 0 0
    1 0 0 0 0 0 1 1 1 1 0 1 1 0 1
    1 1 1 1 1 0 0 0 1 0 1 1 1 0 1
    1 1 0 0 1 1 0 0 1 0 0 0 1 0 1
    0 0 0 1 0 0 1 0 1 0 0 0 1 1 1
    1 1 1 0 1 1 0 1 0 0 0 1 1 0 1
    1 1 1 1 0 0 1 1 1 1 1 0 0 1 0
    0 0 1 1 0 1 1 0 0 0 1 1 1 0 1
    0 1 0 1 0 0 1 0 0 0 1 0 1 0 1
    0 1 0 0 1 1 1 0 0 1 0 0 0 1 1
    1 0 1 1 0 0 1 1 1 1 0 1 1 0 0
    0 0 1 0 0 0 0 1 0 0 0 0 1 0 0
    0 1 0 0 1 0 1 0 1 1 1 0 1 1 0
"""


def bits_of(octets: bytes) -> np.ndarray:
    return np.unpackbits(np.frombuffer(bytes(octets), dtype=np.uint8))


def hex_bits(text: str) -> np.ndarray:
    return bits_of(bytes.fromhex(text))


@pytest.mark.parametrize("code, corrects", [
    (dmr_fec.GOLAY_20_8, 3), (dmr_fec.QR_16_7, 2),
    (dmr_fec.HAMMING_7_4, 1), (dmr_fec.HAMMING_13_9, 1),
    (dmr_fec.HAMMING_15_11, 1), (dmr_fec.HAMMING_16_11, 1),
    (dmr_fec.HAMMING_17_12, 1)])
def test_each_block_code_corrects_what_it_should(code, corrects):
    rng = np.random.default_rng(code.n)
    for _ in range(20):
        data = rng.integers(0, 2, code.k, dtype=np.uint8)
        word = code.encode(data)
        out, errors = code.decode(word)
        assert np.array_equal(out, data) and errors == 0
        for weight in range(1, corrects + 1):
            where = rng.choice(code.n, weight, replace=False)
            bad = word.copy()
            bad[where] ^= 1
            out, errors = code.decode(bad)
            assert np.array_equal(out, data) and errors == weight


def test_the_codes_have_their_minimum_distances():
    # Every error a code corrects has a syndrome of its own
    for code, corrects in ((dmr_fec.GOLAY_20_8, 3), (dmr_fec.QR_16_7, 2)):
        patterns = sum(len(list(combinations(range(code.n), w)))
                       for w in range(1, corrects + 1))
        assert len(code.errors) == patterns


def test_hamming_16_11_detects_two_errors():
    code = dmr_fec.HAMMING_16_11
    word = code.encode(np.array([1, 0, 1, 1, 0, 0, 1, 0, 1, 1, 1],
                                dtype=np.uint8))
    for a, b in combinations(range(16), 2):
        bad = word.copy()
        bad[[a, b]] ^= 1
        assert code.correct(bad)[1] == -1


def test_golay_reads_the_slot_type_of_an_mmdvm_header():
    b = hex_bits(MMDVM_HEADER)
    slot_type = np.concatenate([b[98:108], b[156:166]])
    data, errors = dmr_fec.GOLAY_20_8.decode(slot_type)
    assert (fsk4.number(data[:4]), fsk4.number(data[4:]), errors) == (1, 1,
                                                                       0)
    assert np.array_equal(dmr_fec.GOLAY_20_8.encode(data), slot_type)


def test_bptc_encodes_the_idle_message_as_the_spec_prints_it():
    sent = dmr_fec.bptc_196_96_encode(bits_of(IDLE_INFO))
    matrix = sent[[(i * 181) % 196 for i in range(196)]]
    expected = np.array(IDLE_MATRIX.split(), dtype=np.uint8)
    assert matrix[0] == 0 and np.array_equal(matrix[1:], expected)


def test_bptc_matches_mmdvm_and_corrects_an_error_in_each_row():
    b = hex_bits(MMDVM_HEADER)
    info = np.concatenate([b[:98], b[166:]])
    assert np.array_equal(dmr_fec.bptc_196_96_encode(
        dmr_fec.bptc_196_96_decode(info)[0]), info)
    bad = info.copy()
    for r in range(9):
        at = 1 + 15 * r + 5  # row r, column 5 of the encode matrix
        bad[(at * 181) % 196] ^= 1
    data, ok, fixed = dmr_fec.bptc_196_96_decode(bad)
    assert ok and fixed == 9
    assert np.packbits(data).tobytes()[:9] == MMDVM_LC


def test_bptc_beyond_correction_does_not_check():
    sent = dmr_fec.bptc_196_96_encode(bits_of(IDLE_INFO))
    bad = sent.copy()
    bad[:40] ^= 1
    assert not dmr_fec.bptc_196_96_decode(bad)[1]


def test_reed_solomon_matches_mmdvm_and_corrects_one_octet():
    b = hex_bits(MMDVM_HEADER)
    data, _, _ = dmr_fec.bptc_196_96_decode(np.concatenate([b[:98],
                                                            b[166:]]))
    octets = np.packbits(data).tobytes()
    parity = int.from_bytes(octets[9:], "big") ^ dmr_fec.MASK_VOICE_LC_HEADER
    assert dmr_fec.rs_12_9_parity(MMDVM_LC) == parity.to_bytes(3, "big")
    word = MMDVM_LC + dmr_fec.rs_12_9_parity(MMDVM_LC)
    assert dmr_fec.rs_12_9_decode(word) == (MMDVM_LC, 0)
    for at in range(12):
        bad = bytearray(word)
        bad[at] ^= 0x5A
        assert dmr_fec.rs_12_9_decode(bytes(bad)) == (MMDVM_LC, 1)
    bad = bytearray(word)
    bad[1] ^= 0x01
    bad[7] ^= 0x80
    assert dmr_fec.rs_12_9_decode(bytes(bad))[1] == -1


def test_the_crcs_give_their_catalogue_check_values():
    check = bits_of(b"123456789")
    # CRC-16/GSM: 0x1021, from zero, inverted
    assert dmr_fec.crc_ccitt(check) == 0xCE3C
    # CRC-8/SMBUS: 0x07, from zero
    assert dmr_fec.crc8(check) == 0xF4
    # CRC-32/CKSUM without its final inversion: 0x04C11DB7, from zero
    assert dmr_fec.crc(check, 0x04C11DB7, 32) == 0x765E7680 ^ 0xFFFFFFFF


def test_the_message_crc_swaps_each_word_and_goes_out_low_octet_first():
    data = bytes(range(1, 9))
    swapped = bytes([2, 1, 4, 3, 6, 5, 8, 7])
    value = dmr_fec.crc(bits_of(swapped), 0x04C11DB7, 32)
    assert dmr_fec.crc32_octets(data) == value.to_bytes(4, "little")
    with pytest.raises(ValueError):
        dmr_fec.crc32_octets(b"\x01\x02\x03")


def test_the_embedded_lc_of_mmdvm_voice_bursts():
    frags = [hex_bits(v)[116:148] for v in MMDVM_VOICE_B_TO_F]
    sent = np.concatenate(frags[:4])
    lc, ok, fixed = dmr_fec.embedded_lc_decode(sent)
    assert ok and fixed == 0 and np.packbits(lc).tobytes() == MMDVM_LC
    assert np.array_equal(dmr_fec.embedded_lc_encode(lc), sent)
    # Burst F carries the Null embedded message (table D.1)
    assert not np.any(frags[4])


def test_the_embedded_lc_corrects_one_error_a_row_and_checks_its_sum():
    lc = bits_of(bytes.fromhex("0400005B2F4D61ABCD"))
    sent = dmr_fec.embedded_lc_encode(lc)
    bad = sent.copy()
    for r in range(7):
        bad[(3 + r) * 8 + r] ^= 1  # column 3 + r, row r
    out, ok, fixed = dmr_fec.embedded_lc_decode(bad)
    assert ok and fixed == 7 and np.array_equal(out, lc)
    # Two errors in a row: detected
    bad = sent.copy()
    bad[[0, 8]] ^= 1
    assert not dmr_fec.embedded_lc_decode(bad)[1]


def test_the_short_lc_round_trips_with_an_error_a_row():
    slc = np.random.default_rng(5).integers(0, 2, 28, dtype=np.uint8)
    sent = dmr_fec.short_lc_encode(slc)
    assert len(sent) == 68
    bad = sent.copy()
    for r in range(3):
        bad[(2 + r) * 4 + r] ^= 1
    out, ok, fixed = dmr_fec.short_lc_decode(bad)
    assert ok and fixed == 3 and np.array_equal(out, slc)


def test_the_crc9_masks_by_rate_and_covers_the_serial_number():
    data = bytes(range(10))
    half = dmr_fec.crc9(data, 3)
    assert dmr_fec.crc9(data, 3, dmr_fec.MASK_RATE_3_4) == \
        half ^ dmr_fec.MASK_RATE_1_2 ^ dmr_fec.MASK_RATE_3_4
    assert dmr_fec.crc9(data, 4) != half
    assert 0 <= half < 512
