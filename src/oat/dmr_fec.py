# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The error control codes of DMR (ETSI TS 102 361-1 Annex B), both ways: what
a transmitter adds and what a receiver checks and corrects.

Bits are numpy uint8 arrays, most significant first, as oat.fsk4 has them.
The block codes are built from their generator matrices as Annex B prints
them (tables B.11 to B.17) and decoded by syndrome: each decoder returns
the data and how many bit errors it corrected, or -1 when the word is not
one the code can correct (detected, not corrected). The product codes,
BPTC(196,96) and the embedded and CACH variable BPTCs, correct row by row
and column by column. The CRCs (B.3.7 to B.3.9, B.3.11) and the data type
CRC masks (table B.21) are here too, and Reed-Solomon (12,9) over GF(2^8)
(B.3.6) for the full link control.
"""

from itertools import combinations

import numpy as np

from oat import fsk4


class BlockCode:
    """
    A systematic linear block code: the data bits, then parity bits, from
    the parity columns of its generator matrix (k rows of n - k bits).
    Decoding corrects up to `corrects` bit errors.
    """

    def __init__(self, parity_rows: str, corrects: int):
        self.parity = np.array([[int(c) for c in row.split()]
                                for row in parity_rows.strip().splitlines()],
                               dtype=np.uint8)
        self.k, self.r = self.parity.shape
        self.n = self.k + self.r
        # Parity check matrix [P^T | I], one row per syndrome bit
        self.check = np.concatenate(
            [self.parity.T, np.eye(self.r, dtype=np.uint8)], axis=1)
        self.errors: dict[int, np.ndarray] = {}
        for weight in range(corrects, 0, -1):
            for where in combinations(range(self.n), weight):
                e = np.zeros(self.n, dtype=np.uint8)
                e[list(where)] = 1
                self.errors[self._syndrome(e)] = e

    def _syndrome(self, word: np.ndarray) -> int:
        return fsk4.number(self.check.dot(word) % 2)

    def encode(self, data) -> np.ndarray:
        """The code word of k data bits."""
        data = np.asarray(data, dtype=np.uint8)
        return np.concatenate([data, data.dot(self.parity) % 2]).astype(
            np.uint8)

    def correct(self, word) -> tuple[np.ndarray, int]:
        """
        The code word nearest a received word of n bits, and how many bits
        were corrected; the word as received and -1 if it can't be.
        """
        word = np.asarray(word, dtype=np.uint8)
        s = self._syndrome(word)
        if s == 0:
            return word.copy(), 0
        e = self.errors.get(s)
        if e is None:
            return word.copy(), -1
        return word ^ e, int(e.sum())

    def decode(self, word) -> tuple[np.ndarray, int]:
        """The k data bits of a received word, and the bits corrected."""
        fixed, errors = self.correct(word)
        return fixed[:self.k], errors


# Golay (20,8,7), table B.11: the slot type
GOLAY_20_8 = BlockCode("""
    0 0 1 1 1 1 0 1 1 0 1 0
    1 1 0 1 1 0 0 1 1 0 0 1
    0 1 1 0 1 1 0 0 1 1 0 1
    0 0 1 1 0 1 1 0 0 1 1 1
    1 1 0 1 1 1 0 0 0 1 1 0
    1 0 1 0 1 0 0 1 0 1 1 1
    1 0 0 1 0 0 1 1 1 1 1 0
    1 0 0 0 1 1 1 0 1 0 1 1
""", corrects=3)

# Quadratic residue (16,7,6), table B.12: the EMB
QR_16_7 = BlockCode("""
    0 0 1 0 0 1 1 1 1
    1 0 0 0 1 1 1 1 0
    1 1 0 1 1 0 1 1 1
    1 1 1 1 0 0 0 1 0
    1 1 1 0 0 1 0 0 1
    0 1 1 1 0 0 1 0 1
    0 0 1 1 1 0 0 1 1
""", corrects=2)

# Hamming (17,12,3), table B.13: the rows of the CACH's BPTC
HAMMING_17_12 = BlockCode("""
    1 1 0 1 1
    1 1 1 1 1
    1 1 1 0 1
    1 1 1 0 0
    0 1 1 1 0
    0 0 1 1 1
    1 0 0 0 1
    1 1 0 1 0
    0 1 1 0 1
    1 0 1 0 0
    0 1 0 1 0
    0 0 1 0 1
""", corrects=1)

# Hamming (13,9,3), table B.14: the columns of BPTC(196,96)
HAMMING_13_9 = BlockCode("""
    1 1 1 1
    1 1 1 0
    0 1 1 1
    1 0 1 0
    0 1 0 1
    1 0 1 1
    1 1 0 0
    0 1 1 0
    0 0 1 1
""", corrects=1)

# Hamming (15,11,3), table B.15: the rows of BPTC(196,96)
HAMMING_15_11 = BlockCode("""
    1 0 0 1
    1 1 0 1
    1 1 1 1
    1 1 1 0
    0 1 1 1
    1 0 1 0
    0 1 0 1
    1 0 1 1
    1 1 0 0
    0 1 1 0
    0 0 1 1
""", corrects=1)

# Hamming (16,11,4), table B.16: the rows of the embedded LC's BPTC. It
# corrects one error and detects two
HAMMING_16_11 = BlockCode("""
    1 0 0 1 1
    1 1 0 1 0
    1 1 1 1 1
    1 1 1 0 0
    0 1 1 1 0
    1 0 1 0 1
    0 1 0 1 1
    1 0 1 1 0
    1 1 0 0 1
    0 1 1 0 1
    0 0 1 1 1
""", corrects=1)

# Hamming (7,4,3), table B.17: the CACH's TACT
HAMMING_7_4 = BlockCode("""
    1 0 1
    1 1 1
    1 1 0
    0 1 1
""", corrects=1)


# CRCs ------------------------------------------------------------------------

def crc(bits, poly: int, width: int, init: int = 0) -> int:
    """
    The remainder of x^width M(x) divided by the generator (poly, without
    its x^width term), M(x) the bits most significant first.
    """
    reg = init
    top = 1 << (width - 1)
    mask = (1 << width) - 1
    for b in bits:
        feedback = bool(reg & top) ^ bool(b)
        reg = (reg << 1) & mask
        if feedback:
            reg ^= poly
    return reg


def crc_ccitt(bits) -> int:
    """CRC-CCITT (B.3.8): generator x^16+x^12+x^5+1, inverted."""
    return crc(bits, 0x1021, 16) ^ 0xFFFF


def crc8(bits) -> int:
    """The 8-bit CRC of the Short LC (B.3.7): x^8+x^2+x+1."""
    return crc(bits, 0x07, 8)


def crc32_octets(octets: bytes) -> bytes:
    """
    The message CRC of a packet's user data and pad octets (B.3.9), as the
    four octets sent after them. The octets go in as 16-bit words each
    least significant octet first (figure B.8B); the CRC goes out least
    significant octet first (figure B.8C).
    """
    octets = bytes(octets)
    if len(octets) % 2:
        raise ValueError("the message CRC covers whole 16-bit words")
    swapped = bytearray()
    for i in range(0, len(octets), 2):
        swapped += bytes([octets[i + 1], octets[i]])
    bits = np.unpackbits(np.frombuffer(bytes(swapped), dtype=np.uint8))
    value = crc(bits, 0x04C11DB7, 32)
    return value.to_bytes(4, "little")


def checksum5(octets: bytes) -> int:
    """The embedded LC's 5-bit checksum (B.3.11): octet sum modulo 31."""
    return sum(octets) % 31


# Data type CRC masks, table B.21
MASK_PI_HEADER = 0x6969
MASK_VOICE_LC_HEADER = 0x969696
MASK_TERMINATOR_LC = 0x999999
MASK_CSBK = 0xA5A5
MASK_MBC_HEADER = 0xAAAA
MASK_DATA_HEADER = 0xCCCC
MASK_RATE_1_2 = 0x0F0
MASK_RATE_3_4 = 0x1FF
MASK_RATE_1 = 0x10F


def crc9(data: bytes, serial: int, mask: int = MASK_RATE_1_2) -> int:
    """
    The CRC-9 of a confirmed data block (B.3.10): its data octets, then its
    7-bit serial number, generator x^9+x^6+x^4+x^3+1, inverted, then masked
    for the block's rate (table B.21).
    """
    serial_bits = np.unpackbits(np.array([serial & 0x7F], dtype=np.uint8))
    bits = np.concatenate([np.unpackbits(np.frombuffer(bytes(data),
                                                       dtype=np.uint8)),
                           serial_bits[1:]])
    return crc(bits, 0x059, 9) ^ 0x1FF ^ mask


# Reed-Solomon (12,9) over GF(2^8) -----------------------------------------

# Field generator, B.11: a^8 + a^4 + a^3 + a^2 + 1
_GF_POLY = 0x11D
_EXP = np.zeros(512, dtype=np.int64)
_LOG = np.zeros(256, dtype=np.int64)
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= _GF_POLY
_EXP[255:510] = _EXP[:255]
# g(x) = x^3 + 0e x^2 + 38 x + 40 (B.7), highest power first
RS_GENERATOR = (0x01, 0x0E, 0x38, 0x40)


def gf_mul(a: int, b: int) -> int:
    """Product in GF(2^8)."""
    if a == 0 or b == 0:
        return 0
    return int(_EXP[_LOG[a] + _LOG[b]])


def gf_div(a: int, b: int) -> int:
    """Quotient in GF(2^8)."""
    if a == 0:
        return 0
    return int(_EXP[(_LOG[a] - _LOG[b]) % 255])


def rs_12_9_parity(message: bytes) -> bytes:
    """The three parity octets of nine message octets."""
    reg = [0, 0, 0]
    for m in message:
        feedback = m ^ reg[0]
        reg = [reg[1] ^ gf_mul(feedback, RS_GENERATOR[1]),
               reg[2] ^ gf_mul(feedback, RS_GENERATOR[2]),
               gf_mul(feedback, RS_GENERATOR[3])]
    return bytes(reg)


def _rs_syndromes(word: bytes) -> list[int]:
    """The code word, highest power first, evaluated at a, a^2 and a^3."""
    out = []
    for j in (1, 2, 3):
        s = 0
        for c in word:
            s = gf_mul(s, int(_EXP[j])) ^ c
        out.append(s)
    return out


def rs_12_9_decode(word: bytes) -> tuple[bytes, int]:
    """
    The nine message octets of a 12-octet code word, and how many octets
    were corrected: one at most, -1 when the word can't be corrected.
    """
    word = bytearray(word)
    s1, s2, s3 = _rs_syndromes(word)
    if s1 == s2 == s3 == 0:
        return bytes(word[:9]), 0
    if s1 == 0 or s2 == 0:
        return bytes(word[:9]), -1
    # One error of value e at power p: S_j = e a^(jp)
    locator = gf_div(s2, s1)
    value = gf_div(gf_mul(s1, s1), s2)
    if gf_mul(s2, locator) != s3:
        return bytes(word[:9]), -1
    power = int(_LOG[locator])
    if power > 11:
        return bytes(word[:9]), -1
    word[11 - power] ^= value
    return bytes(word[:9]), 1


# BPTC (196,96), B.1.1 -------------------------------------------------------

# The encode matrix: 13 rows of 15 bits after the one reserved bit R(3),
# nine rows of data with Hamming (15,11) parity, then four rows of Hamming
# (13,9) column parity
_BPTC_ROWS, _BPTC_COLUMNS = 13, 15
# Matrix index of each of the 96 data bits, I(95) first: rows 0 to 8,
# columns 0 to 10, except the three reserved bits leading row 0
_BPTC_DATA_AT = np.array([1 + 15 * r + c for r in range(9) for c in range(11)
                          if not (r == 0 and c < 3)])
_BPTC_TO_SENT = np.array([(i * 181) % 196 for i in range(196)])


def bptc_196_96_encode(data) -> np.ndarray:
    """A BPTC(196,96) block as sent, interleaved, from 96 data bits."""
    matrix = np.zeros(196, dtype=np.uint8)
    matrix[_BPTC_DATA_AT] = np.asarray(data, dtype=np.uint8)
    grid = matrix[1:].reshape(_BPTC_ROWS, _BPTC_COLUMNS)
    for r in range(9):
        grid[r] = HAMMING_15_11.encode(grid[r, :11])
    for c in range(_BPTC_COLUMNS):
        grid[:, c] = HAMMING_13_9.encode(grid[:9, c])
    matrix[1:] = grid.reshape(-1)
    sent = np.empty(196, dtype=np.uint8)
    sent[_BPTC_TO_SENT] = matrix
    return sent


def bptc_196_96_decode(sent, passes: int = 4) -> tuple[np.ndarray, bool, int]:
    """
    The 96 data bits of a BPTC(196,96) block as sent, whether every row and
    column then checks, and how many bits were corrected: columns, then
    rows, again until nothing changes.
    """
    matrix = np.asarray(sent, dtype=np.uint8)[_BPTC_TO_SENT].copy()
    grid = matrix[1:].reshape(_BPTC_ROWS, _BPTC_COLUMNS)
    fixed = 0
    for _ in range(passes):
        changed = 0
        for c in range(_BPTC_COLUMNS):
            word, n = HAMMING_13_9.correct(grid[:, c])
            if n > 0:
                grid[:, c] = word
                changed += n
        for r in range(9):
            word, n = HAMMING_15_11.correct(grid[r])
            if n > 0:
                grid[r] = word
                changed += n
        fixed += changed
        if not changed:
            break
    ok = all(HAMMING_13_9.correct(grid[:, c])[1] == 0
             for c in range(_BPTC_COLUMNS)) and all(
        HAMMING_15_11.correct(grid[r])[1] == 0 for r in range(9))
    matrix[1:] = grid.reshape(-1)
    return matrix[_BPTC_DATA_AT], ok, fixed


# Variable length BPTC, embedded signalling (B.2.1) ------------------------

def embedded_lc_encode(lc) -> np.ndarray:
    """
    The 128 bits of a 72-bit LC in the embedded field, as the four 32-bit
    fragments of bursts B to E in a row: the LC and its 5-bit checksum in
    seven rows of Hamming (16,11,4), a row of column parity, read out
    column by column.
    """
    lc = np.asarray(lc, dtype=np.uint8)
    cs = fsk4.bits(checksum5(np.packbits(lc).tobytes()), 5)
    grid = np.zeros((8, 16), dtype=np.uint8)
    grid[0] = HAMMING_16_11.encode(lc[0:11])
    grid[1] = HAMMING_16_11.encode(lc[11:22])
    for r in range(2, 7):
        a = 22 + 10 * (r - 2)
        grid[r] = HAMMING_16_11.encode(np.concatenate([lc[a:a + 10],
                                                       [cs[r - 2]]]))
    grid[7] = grid[:7].sum(axis=0) % 2
    return grid.T.reshape(-1).astype(np.uint8)


def embedded_lc_decode(sent) -> tuple[np.ndarray, bool, int]:
    """
    The 72 LC bits of four embedded fragments (128 bits in order), whether
    every row, the column parity and the checksum check, and how many bits
    were corrected.
    """
    grid = np.asarray(sent, dtype=np.uint8).reshape(16, 8).T.copy()
    ok, fixed = True, 0
    for r in range(7):
        word, n = HAMMING_16_11.correct(grid[r])
        if n < 0:
            ok = False
        else:
            grid[r] = word
            fixed += n
    if np.any(grid.sum(axis=0) % 2):
        ok = False
    lc = np.concatenate([grid[0, :11], grid[1, :11]]
                        + [grid[r, :10] for r in range(2, 7)])
    cs = fsk4.number(grid[2:7, 10])
    if checksum5(np.packbits(lc).tobytes()) != cs:
        ok = False
    return lc.astype(np.uint8), ok, fixed


# Variable length BPTC, CACH signalling (B.2.3) ----------------------------

def short_lc_encode(slc) -> np.ndarray:
    """
    The 68 bits of a 28-bit Short LC over four CACH bursts (17 each): the
    Short LC and its CRC-8 in three rows of Hamming (17,12,3), a row of
    column parity, read out column by column.
    """
    slc = np.asarray(slc, dtype=np.uint8)
    info = np.concatenate([slc, fsk4.bits(crc8(slc), 8)])
    grid = np.zeros((4, 17), dtype=np.uint8)
    for r in range(3):
        grid[r] = HAMMING_17_12.encode(info[12 * r:12 * r + 12])
    grid[3] = grid[:3].sum(axis=0) % 2
    return grid.T.reshape(-1).astype(np.uint8)


def short_lc_decode(sent) -> tuple[np.ndarray, bool, int]:
    """
    The 28 Short LC bits of four CACH payloads (68 bits in order), whether
    rows, column parity and CRC check, and the bits corrected.
    """
    grid = np.asarray(sent, dtype=np.uint8).reshape(17, 4).T.copy()
    ok, fixed = True, 0
    for r in range(3):
        word, n = HAMMING_17_12.correct(grid[r])
        if n < 0:
            ok = False
        else:
            grid[r] = word
            fixed += n
    if np.any(grid.sum(axis=0) % 2):
        ok = False
    info = grid[:3, :12].reshape(-1)
    if crc8(info[:28]) != fsk4.number(info[28:]):
        ok = False
    return info[:28].astype(np.uint8), ok, fixed
