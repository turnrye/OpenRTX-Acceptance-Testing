# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""P25's codes correct what they should, and agree with TIA-102.BAAB-B."""

import json
from pathlib import Path

import numpy as np
import pytest

from oat import p25_fec as F
from oat import p25_units as U

VECTORS = json.loads((Path(__file__).parent / "data" / "p25-baab-b.json")
                     .read_text())


def hex_bits(text: str) -> np.ndarray:
    return np.array([int(c, 16) >> s & 1 for c in text for s in (3, 2, 1, 0)],
                    dtype=np.uint8)


@pytest.mark.parametrize("code, flips", [(F.GOLAY_24, 3), (F.HAMMING_10, 1),
                                         (F.HAMMING_15, 1), (F.CYCLIC_16, 2)])
def test_each_code_corrects_up_to_its_errors(code, flips):
    rng = np.random.default_rng(25)
    for _ in range(50):
        data = int(rng.integers(0, 1 << code.k))
        word = code.encode(data)
        for bit in rng.choice(code.n, flips, replace=False):
            word ^= 1 << int(bit)
        assert code.decode(word) == (data, flips)


def test_golay_23_and_18_correct_three():
    for data in (0, 0x5A5, 0xFFF):
        word = F.golay23_encode(data) ^ 0b10000000001000000000001
        assert F.golay23_decode(word) == (data, 3)
    assert F.golay18_decode(F.golay18_encode(0x2B) ^ 0b111) == (0x2B, 3)


def test_reed_solomon_flags_a_changed_hexbit():
    word = F.RS_24_12.encode(F.to_hexbits(0x0100000065000BEEF1, 12))
    assert F.RS_24_12.check(word)
    word[3] ^= 1
    assert not F.RS_24_12.check(word)


def test_the_trellis_corrects_scattered_errors():
    rng = np.random.default_rng(7)
    dibits = [int(d) for d in rng.integers(0, 4, 48)]
    coded = F.trellis_half_encode(dibits)
    for at in (5, 40, 80):
        coded[at] ^= 1
    assert F.trellis_half_decode(coded) == (dibits, 3)
    block = F.interleave(F.trellis_half_encode(dibits))
    assert F.trellis_half_decode(F.deinterleave(block))[0] == dibits


def test_an_imbe_frame_comes_back_through_bit_errors():
    u = F.IMBE_TONE
    bits = F.imbe_encode(u)
    bits[[0, 30, 100]] ^= 1
    got, errors = F.imbe_decode(bits)
    assert got == u and errors == 3


def test_the_unconfirmed_data_blocks_decode_as_baab_prints_them():
    # B.9: each packet's rate 1/2 blocks, header first, the data after it
    for packet in VECTORS["packets"]:
        data, _ = U.without_status(hex_bits(packet["hex"]))
        blocks = []
        for at in range(112, len(data) - 195, 196):
            c = data[at:at + 196]
            dibits = [int(c[i]) << 1 | int(c[i + 1]) for i in range(0, 196, 2)]
            got, errors = F.trellis_half_decode(F.deinterleave(dibits))
            assert errors == 0
            assert F.interleave(F.trellis_half_encode(got)) == dibits
            blocks.append(bytes(int(got[i]) << 6 | int(got[i + 1]) << 4
                                | int(got[i + 2]) << 2 | int(got[i + 3])
                                for i in range(0, 48, 4)).hex())
        assert blocks[1:] == packet["blocks"]


def test_tsbk_crc_matches_the_header_crc_of_an_unconfirmed_packet():
    # The header block of a B.9 packet ends in the same CRC-CCITT
    header = bytes.fromhex("15c000000002000000000df1")
    word = int.from_bytes(header, "big")
    assert F.crc_ccitt(word >> 16) == word & 0xFFFF
