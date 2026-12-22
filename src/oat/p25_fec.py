# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
# SPDX-FileCopyrightText: Copyright 2016 Jonathan Naylor G4KLX
# SPDX-FileCopyrightText: Copyright OP25 contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The error control codes of P25 Phase 1 (TIA-102.BAAA-B), both ways: what a
transmitter adds and what a receiver checks and corrects.

Words are Python integers, most significant bit first; the hex-bit
Reed-Solomon codes work on lists of 6-bit symbols. Each decoder returns the
data and how many bit errors it corrected, or -1 when the word is not one
it can correct. Where they come from:

- Golay (24,12,8), (23,12,7) and (18,6,8), BAAA-B 4.7 (printed page 18);
  Hamming (10,6,3) and (15,11,3), 4.8 (page 19); the (16,8,5) cyclic code
  of the low speed data, 4.6 (page 17); Reed-Solomon (24,12,13),
  (24,16,9) and (36,20,17) over GF(2^6), 4.9 (page 20). Their generator
  matrices are those of OP25's p25craft.py (boatbod/op25,
  gr-op25_repeater/apps/tx/p25craft.py, GPL-3.0-or-later), which its
  authors checked against TIA-102.BAAB-B's vectors, as tests/test_p25_fec
  does again.
- The rate 1/2 trellis code and the 98-dibit interleaver, BAAA-B 6.1 and
  6.2 (pages 37-38), as p25craft.py has them; decoded here by Viterbi.
- The CRC-CCITT of a TSBK, BAAA-B 5.3.3 for the polynomial, TIA-102.AABB-B
  5.1 (page 13) for its use.
- An IMBE voice frame's FEC: four Golay (23,12) words, three Hamming
  (15,11), the PN sequence from u_0 and the interleave of BAAA-B 4.3 and
  4.3.1 (pages 13-14). The interleave table is that of MMDVM's P25Audio.cpp
  (G4KLX, GPL-2.0-or-later), as the OpenRTX firmware carries it.
"""

import numpy as np

# Generator matrix rows: the codeword of each data bit, MSB first
# (p25craft.py's golay_24_12_8_encode, after BAAA-B 4.7)
GOLAY_24_ROWS = (0o40006165, 0o20003073, 0o10007550, 0o4003664, 0o2001732,
                 0o1006631, 0o403315, 0o201547, 0o106706, 0o45227, 0o24476,
                 0o14353)
# (p25craft.py's hamming_10_6_3_encode and hamming_15_11_3_encode, 4.8)
HAMMING_10_ROWS = (0x20E, 0x10D, 0x08B, 0x047, 0x023, 0x01C)
HAMMING_15_ROWS = (0x400F, 0x200E, 0x100D, 0x080C, 0x040B, 0x020A, 0x0109,
                   0x0087, 0x0046, 0x0025, 0x0013)
# (p25craft.py's cyclic_16_8_5_encode, 4.6 table 2)
CYCLIC_16_ROWS = (0x804E, 0x4027, 0x208F, 0x10DB, 0x08F1, 0x04E4, 0x0272,
                  0x0139)


def _encode(rows: tuple, data: int, k: int) -> int:
    word = 0
    for i, row in enumerate(rows):
        if (data >> (k - 1 - i)) & 1:
            word ^= row
    return word


class LinearCode:
    """
    A binary block code from its generator rows, decoded by syndrome: the
    nearest codeword within `corrects` bit errors.
    """

    def __init__(self, rows: tuple, n: int, corrects: int):
        self.rows, self.n, self.k = rows, n, len(rows)
        self.corrects = corrects
        self.table: dict[int, int] = {}
        for weight in range(corrects, 0, -1):
            for e in _patterns(n, weight):
                self.table[self.syndrome(e)] = e

    def encode(self, data: int) -> int:
        """The codeword of k data bits."""
        return _encode(self.rows, data, self.k)

    def syndrome(self, word: int) -> int:
        """The parity bits the word's data gives, against those it carries."""
        r = self.n - self.k
        return (self.encode(word >> r) ^ word) & ((1 << r) - 1)

    def decode(self, word: int) -> tuple[int, int]:
        """The k data bits of a received word, and the bits corrected."""
        r = self.n - self.k
        s = self.syndrome(word)
        if s == 0:
            return word >> r, 0
        e = self.table.get(s)
        if e is None:
            return word >> r, -1
        return (word ^ e) >> r, bin(e).count("1")


def _patterns(n: int, weight: int):
    """Every n-bit word of `weight` ones."""
    if weight == 0:
        yield 0
        return
    for top in range(weight - 1, n):
        for rest in _patterns(top, weight - 1):
            yield (1 << top) | rest


GOLAY_24 = LinearCode(GOLAY_24_ROWS, 24, 3)
HAMMING_10 = LinearCode(HAMMING_10_ROWS, 10, 1)
HAMMING_15 = LinearCode(HAMMING_15_ROWS, 15, 1)
CYCLIC_16 = LinearCode(CYCLIC_16_ROWS, 16, 2)


def golay23_encode(data: int) -> int:
    """Golay (23,12,7): the (24,12,8) codeword without its last bit."""
    return GOLAY_24.encode(data) >> 1


def golay23_decode(word: int) -> tuple[int, int]:
    """A Golay (23,12,7) word: decoded with each value of the dropped bit."""
    best = (word >> 11, -1)
    for last in (0, 1):
        data, errors = GOLAY_24.decode((word << 1) | last)
        errors -= errors > 0 and (GOLAY_24.encode(data) & 1) != last
        if errors >= 0 and (best[1] < 0 or errors < best[1]):
            best = (data, errors)
    return best


def golay18_encode(data: int) -> int:
    """Golay (18,6,8): (24,12,8) shortened by six leading zeros."""
    return GOLAY_24.encode(data)


def golay18_decode(word: int) -> tuple[int, int]:
    data, errors = GOLAY_24.decode(word)
    return (data, errors) if data < 64 else (data & 63, -1)


# Reed-Solomon over GF(2^6), primitive polynomial x^6 + x + 1. The
# generator matrices' parity columns, in octal, as p25craft.py has them
# (rs_24_12_13_encode, rs_24_16_9_encode and rs_36_20_17_encode) after
# BAAA-B 4.9: the data hex-bits themselves come first.
RS_24_12_PARITY = (
    (0o62, 0o44, 0o03, 0o25, 0o14, 0o16, 0o27, 0o03, 0o53, 0o04, 0o36, 0o47),
    (0o11, 0o12, 0o11, 0o11, 0o16, 0o64, 0o67, 0o55, 0o01, 0o76, 0o26, 0o73),
    (0o03, 0o01, 0o05, 0o75, 0o14, 0o06, 0o20, 0o44, 0o66, 0o06, 0o70, 0o66),
    (0o21, 0o70, 0o27, 0o45, 0o16, 0o67, 0o23, 0o64, 0o73, 0o33, 0o44, 0o21),
    (0o30, 0o22, 0o03, 0o75, 0o15, 0o15, 0o33, 0o15, 0o51, 0o03, 0o53, 0o50),
    (0o01, 0o41, 0o27, 0o56, 0o76, 0o64, 0o21, 0o53, 0o04, 0o25, 0o01, 0o12),
    (0o61, 0o76, 0o21, 0o55, 0o76, 0o01, 0o63, 0o35, 0o30, 0o13, 0o64, 0o70),
    (0o24, 0o22, 0o71, 0o56, 0o21, 0o35, 0o73, 0o42, 0o57, 0o74, 0o43, 0o76),
    (0o72, 0o42, 0o05, 0o20, 0o43, 0o47, 0o33, 0o56, 0o01, 0o16, 0o13, 0o76),
    (0o72, 0o14, 0o65, 0o54, 0o35, 0o25, 0o41, 0o16, 0o15, 0o40, 0o71, 0o26),
    (0o73, 0o65, 0o36, 0o61, 0o42, 0o22, 0o17, 0o04, 0o44, 0o20, 0o25, 0o05),
    (0o71, 0o05, 0o55, 0o03, 0o71, 0o34, 0o60, 0o11, 0o74, 0o02, 0o41, 0o50),
)
RS_24_16_PARITY = (
    (0o51, 0o45, 0o67, 0o15, 0o64, 0o67, 0o52, 0o12),
    (0o57, 0o25, 0o63, 0o73, 0o71, 0o22, 0o40, 0o15),
    (0o05, 0o01, 0o31, 0o04, 0o16, 0o54, 0o25, 0o76),
    (0o73, 0o07, 0o47, 0o14, 0o41, 0o77, 0o47, 0o11),
    (0o75, 0o15, 0o51, 0o51, 0o17, 0o67, 0o17, 0o57),
    (0o20, 0o32, 0o14, 0o42, 0o75, 0o42, 0o70, 0o54),
    (0o02, 0o75, 0o43, 0o05, 0o01, 0o40, 0o12, 0o64),
    (0o24, 0o74, 0o15, 0o72, 0o24, 0o26, 0o74, 0o61),
    (0o42, 0o64, 0o07, 0o22, 0o61, 0o20, 0o40, 0o65),
    (0o32, 0o32, 0o55, 0o41, 0o57, 0o66, 0o21, 0o77),
    (0o65, 0o36, 0o25, 0o07, 0o50, 0o16, 0o40, 0o51),
    (0o64, 0o06, 0o54, 0o32, 0o76, 0o46, 0o14, 0o36),
    (0o62, 0o63, 0o74, 0o70, 0o05, 0o27, 0o37, 0o46),
    (0o55, 0o43, 0o34, 0o71, 0o57, 0o76, 0o50, 0o64),
    (0o24, 0o23, 0o23, 0o05, 0o50, 0o70, 0o42, 0o23),
    (0o67, 0o75, 0o45, 0o60, 0o57, 0o24, 0o06, 0o26),
)
RS_36_20_PARITY = (
    (0o74, 0o37, 0o34, 0o06, 0o02, 0o07, 0o44, 0o64, 0o26, 0o14, 0o26, 0o44,
     0o54, 0o13, 0o77, 0o05),
    (0o04, 0o17, 0o50, 0o24, 0o11, 0o05, 0o30, 0o57, 0o33, 0o03, 0o02, 0o02,
     0o15, 0o16, 0o25, 0o26),
    (0o07, 0o23, 0o37, 0o46, 0o56, 0o75, 0o43, 0o45, 0o55, 0o21, 0o50, 0o31,
     0o45, 0o27, 0o71, 0o62),
    (0o26, 0o05, 0o07, 0o63, 0o63, 0o27, 0o63, 0o40, 0o06, 0o04, 0o40, 0o45,
     0o47, 0o30, 0o75, 0o07),
    (0o23, 0o73, 0o73, 0o41, 0o72, 0o34, 0o21, 0o51, 0o67, 0o16, 0o31, 0o74,
     0o11, 0o21, 0o12, 0o21),
    (0o24, 0o51, 0o25, 0o23, 0o22, 0o41, 0o74, 0o66, 0o74, 0o65, 0o70, 0o36,
     0o67, 0o45, 0o64, 0o01),
    (0o52, 0o33, 0o14, 0o02, 0o20, 0o06, 0o14, 0o25, 0o52, 0o23, 0o35, 0o74,
     0o75, 0o75, 0o43, 0o27),
    (0o55, 0o62, 0o56, 0o25, 0o73, 0o60, 0o15, 0o30, 0o13, 0o17, 0o20, 0o02,
     0o70, 0o55, 0o14, 0o47),
    (0o54, 0o51, 0o32, 0o65, 0o77, 0o12, 0o54, 0o13, 0o35, 0o32, 0o56, 0o12,
     0o75, 0o01, 0o72, 0o63),
    (0o74, 0o41, 0o30, 0o41, 0o43, 0o22, 0o51, 0o06, 0o64, 0o33, 0o03, 0o47,
     0o27, 0o12, 0o55, 0o47),
    (0o54, 0o70, 0o11, 0o03, 0o13, 0o22, 0o16, 0o57, 0o03, 0o45, 0o72, 0o31,
     0o30, 0o56, 0o35, 0o22),
    (0o51, 0o07, 0o72, 0o30, 0o65, 0o54, 0o06, 0o21, 0o36, 0o63, 0o50, 0o61,
     0o64, 0o52, 0o01, 0o60),
    (0o01, 0o65, 0o32, 0o70, 0o13, 0o44, 0o73, 0o24, 0o12, 0o52, 0o21, 0o55,
     0o12, 0o35, 0o14, 0o72),
    (0o11, 0o70, 0o05, 0o10, 0o65, 0o24, 0o15, 0o77, 0o22, 0o24, 0o24, 0o74,
     0o07, 0o44, 0o07, 0o46),
    (0o06, 0o02, 0o65, 0o11, 0o41, 0o20, 0o45, 0o42, 0o46, 0o54, 0o35, 0o12,
     0o40, 0o64, 0o65, 0o33),
    (0o34, 0o31, 0o01, 0o15, 0o44, 0o64, 0o16, 0o24, 0o52, 0o16, 0o06, 0o62,
     0o20, 0o13, 0o55, 0o57),
    (0o63, 0o43, 0o25, 0o44, 0o77, 0o63, 0o17, 0o17, 0o64, 0o14, 0o40, 0o74,
     0o31, 0o72, 0o54, 0o06),
    (0o71, 0o21, 0o70, 0o44, 0o56, 0o04, 0o30, 0o74, 0o04, 0o23, 0o71, 0o70,
     0o63, 0o45, 0o56, 0o43),
    (0o02, 0o01, 0o53, 0o74, 0o02, 0o14, 0o52, 0o74, 0o12, 0o57, 0o24, 0o63,
     0o15, 0o42, 0o52, 0o33),
    (0o34, 0o35, 0o02, 0o23, 0o21, 0o27, 0o22, 0o33, 0o64, 0o42, 0o05, 0o73,
     0o51, 0o46, 0o73, 0o60),
)


def gf64_mul(a: int, b: int) -> int:
    """Multiply in GF(2^6), x^6 + x + 1."""
    p = 0
    for _ in range(6):
        if b & 1:
            p ^= a
        a <<= 1
        if a & 0x40:
            a ^= 0x43
        b >>= 1
    return p


class ReedSolomon:
    """
    A systematic hex-bit Reed-Solomon code from its parity matrix. The
    receiver here checks the word (detects), it doesn't correct it: the
    Golay or Hamming code under each hex-bit corrects the bit errors.
    """

    def __init__(self, parity: tuple):
        self.parity = parity
        self.k, self.r = len(parity), len(parity[0])

    def encode(self, data: list[int]) -> list[int]:
        """k data hex-bits, then their parity."""
        if len(data) != self.k:
            raise ValueError(f"{self.k} hex-bits, not {len(data)}")
        out = [0] * self.r
        for d, row in zip(data, self.parity):
            for i, p in enumerate(row):
                out[i] ^= gf64_mul(d, p)
        return list(data) + out

    def check(self, word: list[int]) -> bool:
        """Whether the word is a codeword."""
        return self.encode(list(word[:self.k])) == list(word)


RS_24_12 = ReedSolomon(RS_24_12_PARITY)
RS_24_16 = ReedSolomon(RS_24_16_PARITY)
RS_36_20 = ReedSolomon(RS_36_20_PARITY)


def to_hexbits(value: int, count: int) -> list[int]:
    """An integer as `count` hex-bits, most significant first."""
    return [(value >> (6 * (count - 1 - i))) & 63 for i in range(count)]


def from_hexbits(hexbits: list[int]) -> int:
    value = 0
    for h in hexbits:
        value = (value << 6) | h
    return value


# Rate 1/2 trellis (BAAA-B 6.1): from each state (the last input dibit),
# each input dibit's pair of output dibits, as p25craft.py's
# trellis_1_2_encode has them
TRELLIS_HALF = (
    ((0, 2), (3, 0), (0, 1), (3, 3)),
    ((3, 2), (0, 0), (3, 1), (0, 3)),
    ((2, 1), (1, 3), (2, 2), (1, 0)),
    ((1, 1), (2, 3), (1, 2), (2, 0)),
)
# Dibits of a rate 1/2 block: 48 in, a flushing zero, 98 out
BLOCK_DIBITS = 98


def trellis_half_encode(dibits: list[int]) -> list[int]:
    """48 data dibits (a 12-octet block) to 98 coded dibits."""
    out, state = [], 0
    for d in list(dibits) + [0]:
        out.extend(TRELLIS_HALF[state][d])
        state = d
    return out


def _dibit_distance(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def trellis_half_decode(coded: list[int]) -> tuple[list[int], int]:
    """
    98 coded dibits to the 48 data dibits, by Viterbi; the bits the best
    path differs from the received ones by.
    """
    steps = len(coded) // 2
    inf = 1 << 30
    cost = [0, inf, inf, inf]
    paths: list[list[int]] = [[], [], [], []]
    for t in range(steps):
        pair = coded[2 * t], coded[2 * t + 1]
        new_cost, new_paths = [inf] * 4, [None] * 4
        for state in range(4):
            if cost[state] >= inf:
                continue
            for d in range(4):
                out = TRELLIS_HALF[state][d]
                c = cost[state] + _dibit_distance(out[0], pair[0]) \
                    + _dibit_distance(out[1], pair[1])
                if c < new_cost[d]:
                    new_cost[d], new_paths[d] = c, paths[state] + [d]
        cost, paths = new_cost, new_paths
    # The flushing dibit leaves the encoder in state 0
    return paths[0][:steps - 1], cost[0]


def interleave(dibits: list[int]) -> list[int]:
    """The 98-dibit block interleave (BAAA-B 6.2, p25craft.py's order)."""
    out = []
    for j in range(0, 97, 8):
        out.extend(dibits[j:j + 2])
    for i in range(2, 7, 2):
        for j in range(0, 89, 8):
            out.extend(dibits[i + j:i + j + 2])
    return out


_ORDER = interleave(list(range(BLOCK_DIBITS)))


def deinterleave(dibits: list[int]) -> list[int]:
    out = [0] * BLOCK_DIBITS
    for at, src in enumerate(_ORDER):
        out[src] = dibits[at]
    return out


def crc_ccitt(data: int, bits: int = 80) -> int:
    """CRC-CCITT of a TSBK's first 80 bits, inverted (x^16 + x^12 + x^5 + 1)."""
    g = (1 << 12) | (1 << 5) | 1
    crc = 0
    for i in range(bits - 1, -1, -1):
        crc <<= 1
        if ((crc >> 16) ^ (data >> i)) & 1:
            crc ^= g
    return (crc & 0xFFFF) ^ 0xFFFF


# IMBE voice frames (BAAA-B 4.3) -------------------------------------------

# Widths of u_0 to u_7
IMBE_WIDTHS = (12, 12, 12, 12, 11, 11, 11, 7)
IMBE_BITS = 144
# Where each bit of the coded frame (c_0 23 bits, c_1, c_2, c_3, then c_4
# to c_6 15 bits each, c_7 7) goes in the 144 bits sent (MMDVM's
# IMBE_INTERLEAVE)
IMBE_INTERLEAVE = (
    0, 7, 12, 19, 24, 31, 36, 43, 48, 55, 60, 67, 72, 79, 84, 91, 96, 103,
    108, 115, 120, 127, 132, 139, 1, 6, 13, 18, 25, 30, 37, 42, 49, 54, 61,
    66, 73, 78, 85, 90, 97, 102, 109, 114, 121, 126, 133, 138, 2, 9, 14, 21,
    26, 33, 38, 45, 50, 57, 62, 69, 74, 81, 86, 93, 98, 105, 110, 117, 122,
    129, 134, 141, 3, 8, 15, 20, 27, 32, 39, 44, 51, 56, 63, 68, 75, 80, 87,
    92, 99, 104, 111, 116, 123, 128, 135, 140, 4, 11, 16, 23, 28, 35, 40, 47,
    52, 59, 64, 71, 76, 83, 88, 95, 100, 107, 112, 119, 124, 131, 136, 143, 5,
    10, 17, 22, 29, 34, 41, 46, 53, 58, 65, 70, 77, 82, 89, 94, 101, 106, 113,
    118, 125, 130, 137, 142)
# The two fixed frames of TIA-102.BAAB-B 4.6, u_0 to u_7: a 1011 Hz tone
# and silence, the LSB of u_7 as the first frame of an LDU1 has it
IMBE_TONE = (0x09B, 0x088, 0x0CC, 0x621, 0x7B4, 0x02A, 0x04C, 0x00)
IMBE_SILENCE = (0x040, 0xCFD, 0x7BF, 0xB7D, 0x793, 0x6CF, 0x33C, 0x44)


def _pn(u0: int) -> list[int]:
    """The 114-bit PN sequence that u_0 seeds (BAAA-B 4.3)."""
    p, out = 16 * u0, []
    for _ in range(114):
        p = (173 * p + 13849) % 65536
        out.append(p >> 15)
    return out


def _bits(value: int, n: int) -> list[int]:
    return [(value >> (n - 1 - i)) & 1 for i in range(n)]


def _number(bits) -> int:
    value = 0
    for b in bits:
        value = (value << 1) | int(b)
    return value


def imbe_encode(u) -> np.ndarray:
    """A frame's u_0 to u_7 to the 144 bits sent, FEC and interleave in."""
    coded = []
    for i in range(4):
        coded += _bits(golay23_encode(u[i]), 23)
    for i in range(4, 7):
        coded += _bits(HAMMING_15.encode(u[i]), 15)
    coded += _bits(u[7], 7)
    for i, m in enumerate(_pn(u[0])):
        coded[23 + i] ^= m
    out = np.zeros(IMBE_BITS, dtype=np.uint8)
    out[list(IMBE_INTERLEAVE)] = coded
    return out


def imbe_decode(bits) -> tuple[tuple[int, ...], int]:
    """
    The 144 bits of a voice frame to u_0 to u_7, and the bit errors
    corrected (-1 if a word couldn't be).
    """
    coded = [int(b) for b in np.asarray(bits)[list(IMBE_INTERLEAVE)]]
    u0, errors = golay23_decode(_number(coded[:23]))
    for i, m in enumerate(_pn(u0)):
        coded[23 + i] ^= m
    u, total = [u0], errors
    for i in range(1, 4):
        d, e = golay23_decode(_number(coded[23 * i:23 * i + 23]))
        u.append(d)
        total = -1 if e < 0 or total < 0 else total + e
    for i in range(3):
        at = 92 + 15 * i
        d, e = HAMMING_15.decode(_number(coded[at:at + 15]))
        u.append(d)
        total = -1 if e < 0 or total < 0 else total + e
    u.append(_number(coded[137:144]))
    return tuple(u), total
