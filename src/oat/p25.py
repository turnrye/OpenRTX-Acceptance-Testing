# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
P25 Phase 1 on the air (TIA-102.BAAA): what a radio transmits, measured from
an SDR capture, and calls the simulated bench sends.

C4FM sends 4800 symbols/s, outer symbols at +-1800 Hz and inner at +-600 Hz,
through a raised cosine and a shaping filter that make the symbol instants
read those levels after the receiver's integrate and dump, a one-symbol
average (TIA-102.BAAA-B sections 8.3, 8.4 and 8.6). Read without it, each
instant has some of its neighbours taken off: an outer symbol reads about
1.18 times its level, and a payload that isn't random moves the ratio of
outer to inner. The measurement reads them after it. A
call is a run of data units without gaps: a header (HDU), logical link
data units 1 and 2 (LDU1, LDU2) in turn every 180 ms, and a terminator
(TDU, or TDULC with link control). Each starts with a 48-bit frame sync
and the 64-bit network ID: the 12-bit NAC, the 4-bit data unit ID and its
BCH parity. A status symbol stands after every 35 dibits of a data unit,
counted from its frame sync.

The measurement reads what this bench needs: NAC and data unit IDs, how
many LDUs went out, the order they came in, the deviation, how far the
symbols sit from their levels, and how long the carrier is up before the
first frame sync (the preamble). Each NID is checked against its
BCH(63,16,23) code: the bits that differ from the codeword of the NAC and
data unit ID read. A receiver corrects up to 11; a clean transmission has
none. The payload's coding is not checked, and the encoder, for the
simulated radio and the tests, leaves it at zero.
"""

from dataclasses import asdict, dataclass, field

import numpy as np

from oat import fsk4
from oat.analysis import occupied_bandwidth, to_analysis_rate

NOMINAL_OUTER_HZ = 1800.0
# The C4FM pulse: raised cosine, alpha 0.2, and inverse sinc (fsk4.c4fm_taps)
ALPHA = 0.2
FRAME_SYNC = 0x5575F5FF77FF
SYNC_PATTERNS = {"frame": fsk4.sync_symbols(FRAME_SYNC)}
SYNC_SYMBOLS = 24
NID_SYMBOLS = 32
# A status symbol follows every 35 dibits, counted from the frame sync
STATUS_EVERY = 36
# Data unit IDs (TIA-102.BAAA table 3)
DUIDS = {0x0: "HDU", 0x3: "TDU", 0x5: "LDU1", 0x7: "TSDU", 0xA: "LDU2",
         0xC: "PDU", 0xF: "TDULC"}
HDU, TDU, LDU1, TSDU, LDU2, TDULC = 0x0, 0x3, 0x5, 0x7, 0xA, 0xF
# Symbols of each data unit, status symbols included
UNIT_SYMBOLS = {HDU: 396, LDU1: 864, LDU2: 864, TDU: 72, TDULC: 216}
# Generator polynomial of the NID's BCH(63,16,23) code, degree 47, bit i the
# coefficient of x^i (TIA-102.BAAA 7.5.1: 6331 1413 6723 5453 in octal)
BCH_GENERATOR = 0xCD930BDD3B2B
# Shifts tried on a sync's instant, in samples at fsk4.BASEBAND_RATE
TIMING_SHIFTS = np.linspace(-1, 1, 21)
# Symbols before the carrier drops that its ramp may spoil
RAMP_SYMBOLS = 2
# The NAC that receives any (TIA-102.BAAA 7.1)
NAC_ANY = 0xF7E
# The status symbol the encoder sends: 01, "unknown, talk-around"
STATUS = 3
_PAYLOAD = np.random.default_rng(0x025).choice([-3, -1, 1, 3], 1000)


def status_positions(count: int) -> np.ndarray:
    """Which of a data unit's first `count` symbols are status symbols."""
    return np.arange(count) % STATUS_EVERY == STATUS_EVERY - 1


def nid_bits(nac: int, duid: int) -> np.ndarray:
    """
    The 64 bits of a network ID: NAC, DUID, the 47 parity bits of
    BCH(63,16,23), and a last bit set on the voice units (LDU1 and LDU2).
    """
    info = (nac << 4) | duid
    rem = info << 47
    for degree in range(62, 46, -1):
        if (rem >> degree) & 1:
            rem ^= BCH_GENERATOR << (degree - 47)
    last = int(duid in (LDU1, LDU2))
    return fsk4.bits((info << 48) | (rem << 1) | last, 64)


def nid_errors(nid: np.ndarray) -> int:
    """
    Bits of a received NID's BCH codeword (its first 63) that differ from
    the codeword of the NAC and DUID it reads as.
    """
    expected = nid_bits(fsk4.number(nid[:12]), fsk4.number(nid[12:16]))
    return int(np.sum(np.asarray(nid[:63]) != expected[:63]))


def nid_symbols(nac: int, duid: int) -> np.ndarray:
    """The network ID's symbols."""
    return fsk4.bits_to_symbols(nid_bits(nac, duid))


def data_unit(nac: int, duid: int) -> np.ndarray:
    """A data unit's symbols: sync, NID and payload, status symbols in."""
    total = UNIT_SYMBOLS[duid]
    status = status_positions(total)
    body = np.concatenate([SYNC_PATTERNS["frame"], nid_symbols(nac, duid),
                           _PAYLOAD])
    out = np.empty(total, dtype=np.int8)
    out[status] = STATUS
    out[~status] = body[:int(np.sum(~status))]
    return out


# Preamble patterns ahead of the header: the alternating outer symbols of
# TIA-102, the +3,+3,-3,-3 some radios send, and an unmodulated carrier
PREAMBLES = {"tia": (3, -3), "kenwood": (3, 3, -3, -3), "carrier": (0,)}


def preamble_symbols(pattern: str, count: int) -> np.ndarray:
    """`count` symbols of a preamble pattern of PREAMBLES."""
    return np.resize(np.array(PREAMBLES[pattern], dtype=np.int8), count)


def call_symbols(nac: int, ldus: int = 6, terminator: int = TDU,
                 preamble: np.ndarray | None = None) -> np.ndarray:
    """
    A voice call: the preamble if any, HDU, `ldus` LDUs (LDU1 first), then
    the terminator.
    """
    units = [] if preamble is None else [np.asarray(preamble, dtype=np.int8)]
    units.append(data_unit(nac, HDU))
    units += [data_unit(nac, LDU1 if i % 2 == 0 else LDU2)
              for i in range(ldus)]
    units.append(data_unit(nac, terminator))
    return np.concatenate(units)


def call_iq(symbols: np.ndarray, rate: float, offset_hz: float = 0.0,
            outer_deviation_hz: float = NOMINAL_OUTER_HZ) -> np.ndarray:
    """
    A call's symbols on the air, C4FM as TIA-102.BAAA-B section 8.4 shapes
    it: a steady outer symbol at outer_deviation_hz.
    """
    dev = fsk4.deviation(symbols, outer_deviation_hz, "c4fm", ALPHA)
    return fsk4.to_iq(dev, rate, offset_hz)


# Measurement ----------------------------------------------------------------

@dataclass
class P25Unit:
    """A data unit found by its frame sync."""

    start_s: float
    nac: int
    duid: int

    @property
    def name(self) -> str:
        """The DUID's name, or its number in hex."""
        return DUIDS.get(self.duid, f"0x{self.duid:X}")


@dataclass
class P25Measurement:
    """Measurements of one P25 transmission."""

    start_s: float
    duration_s: float
    carrier_offset_hz: float
    outer_deviation_hz: float
    inner_deviation_hz: float
    deviation_ratio: float
    polarity: str  # normal or inverted; unknown without a frame sync
    units: list[str]  # data unit names in the order sent
    nacs: list[int]  # every NAC read, sorted
    hdu_found: bool
    ldus: int
    ldus_in_order: bool  # LDU1 and LDU2 take turns from an LDU1
    terminator: str  # TDU, TDULC, or "" without one
    unit_period_s: float  # median time between LDUs: 180 ms nominally
    # Bits of the NIDs off their BCH codewords: over all, and the worst NID
    nid_bit_errors: int
    nid_worst_errors: int
    # RMS distance of the symbols from their levels, of the outer deviation
    symbol_error_percent: float
    # Carrier up to the first frame sync: the preamble and the key-up
    first_sync_s: float
    occupied_bandwidth_hz: float
    power_db: float
    baseband: np.ndarray = field(default=None, repr=False)
    carrier: np.ndarray = field(default=None, repr=False)

    def as_dict(self) -> dict:
        """Plain dictionary, for reports: without the signals."""
        d = asdict(self)
        del d["baseband"], d["carrier"]
        return d


def _ldus_in_order(names: list[str]) -> bool:
    """Whether the LDUs alternate, LDU1 first."""
    ldus = [n for n in names if n in ("LDU1", "LDU2")]
    return bool(ldus) and all(n == ("LDU1" if i % 2 == 0 else "LDU2")
                              for i, n in enumerate(ldus))


def _refine(dev: np.ndarray, instant: float, sign: int) -> float:
    """
    A frame sync's instant to a fraction of a sample: where its symbols
    fit their levels best. A sync is found to the sample, a tenth of a
    symbol, and half a sample off reads a transition 5% of the way along.
    """
    pattern = SYNC_PATTERNS["frame"].astype(float)
    best, at = np.inf, instant
    for shift in TIMING_SHIFTS:
        values = sign * fsk4.read_symbols(dev, instant + shift, SYNC_SYMBOLS)
        if np.isnan(values).any():
            continue
        centre, scale = fsk4.fit_levels(values, pattern)
        if scale <= 0:
            continue
        misfit = float(np.sum((values - centre - scale * pattern) ** 2)
                       / scale ** 2)
        if misfit < best:
            best, at = misfit, instant + shift
    return at


def measure_p25(iq: np.ndarray, rate: float, start: int, stop: int,
                nominal_offset_hz: float) -> P25Measurement:
    """Measure one P25 transmission, iq[start:stop], near nominal_offset_hz."""
    ch = fsk4.demodulate(iq, rate, start, stop, nominal_offset_hz)
    # Syncs, timing, NIDs and levels all read after the integrate and dump,
    # as a receiver reads them
    dev = fsk4.integrate_and_dump(fsk4.lowpass(ch.deviation_hz))
    syncs = fsk4.find_syncs(dev, SYNC_PATTERNS)
    sign = 1 if sum(s.sign * s.match for s in syncs) >= 0 else -1
    syncs = [s for s in syncs if s.sign == sign]
    nid_span = SYNC_SYMBOLS + NID_SYMBOLS + 1  # one status symbol in the NID
    status = status_positions(nid_span)

    units: list[P25Unit] = []
    values_all, decided_all, centres, errors = [], [], [], []
    for i, s in enumerate(syncs):
        # The unit runs to the next sync, or its longest length
        end = syncs[i + 1].instant if i + 1 < len(syncs) \
            else s.instant + UNIT_SYMBOLS[LDU1] * fsk4.SAMPLES_PER_SYMBOL
        count = int(min(UNIT_SYMBOLS[LDU1],
                        (end - s.instant) // fsk4.SAMPLES_PER_SYMBOL))
        instant = _refine(dev, s.instant, sign)
        values = sign * fsk4.read_symbols(dev, instant, max(count, nid_span))
        values = values[~np.isnan(values)]
        # Only while the carrier is up, less its ramp: the last unit is
        # shorter than an LDU, and what follows it is noise
        at = np.round(instant + fsk4.SAMPLES_PER_SYMBOL
                      * np.arange(len(values))).astype(int)
        down = np.flatnonzero(~ch.carrier[np.clip(at, 0,
                                                  len(ch.carrier) - 1)])
        if len(down):
            values = values[:max(int(down[0]) - RAMP_SYMBOLS, 0)]
        if len(values) < nid_span:
            continue
        centre, scale = fsk4.fit_levels(
            values[:SYNC_SYMBOLS], SYNC_PATTERNS["frame"].astype(float))
        if scale <= 0:
            continue
        decided = fsk4.decide(values, centre, scale)
        nid = fsk4.symbols_to_bits(decided[:nid_span][~status]
                                   [SYNC_SYMBOLS:])
        unit = P25Unit(start / rate + s.instant / fsk4.BASEBAND_RATE,
                       fsk4.number(nid[:12]), fsk4.number(nid[12:16]))
        # A unit of known length ends there: after the last, a radio may
        # keep the carrier up with a pattern of its own
        length = UNIT_SYMBOLS.get(unit.duid, len(values))
        values, decided = values[:length], decided[:length]
        units.append(unit)
        errors.append(nid_errors(nid))
        values_all.append(values - centre)
        decided_all.append(decided)
        centres.append(sign * centre)

    outer = inner = symbol_error = float("nan")
    if values_all:
        values = np.concatenate(values_all)
        decided = np.concatenate(decided_all)
        outer, inner = fsk4.deviation_levels(values, decided)
        # Against the levels a third of the outer deviation apart
        ideal = decided * abs(outer) / 3
        symbol_error = float(100 * np.sqrt(np.mean((values - ideal) ** 2))
                             / abs(outer))
    names = [u.name for u in units]
    up = np.flatnonzero(ch.carrier)
    first_sync = (syncs[0].instant - up[0]) / fsk4.BASEBAND_RATE \
        if syncs and len(up) else float("nan")
    ldu_times = np.array([u.start_s for u in units
                          if u.name in ("LDU1", "LDU2")])
    period = float(np.median(np.diff(ldu_times))) if len(ldu_times) > 1 \
        else float("nan")
    last = names[-1] if names else ""
    return P25Measurement(
        start_s=start / rate,
        duration_s=(stop - start) / rate,
        # The coarse estimate leans with the symbols' mean; the levels
        # fitted to each sync don't
        carrier_offset_hz=ch.carrier_offset_hz + (
            float(np.median(centres)) if centres else 0.0),
        outer_deviation_hz=abs(outer),
        inner_deviation_hz=abs(inner),
        deviation_ratio=abs(outer / inner) if inner else float("nan"),
        polarity=("normal" if sign > 0 else "inverted") if syncs
        else "unknown",
        units=names,
        nacs=sorted({u.nac for u in units}),
        hdu_found="HDU" in names,
        ldus=sum(1 for n in names if n in ("LDU1", "LDU2")),
        ldus_in_order=_ldus_in_order(names),
        terminator=last if last in ("TDU", "TDULC") else "",
        unit_period_s=period,
        nid_bit_errors=int(sum(errors)),
        nid_worst_errors=int(max(errors, default=0)),
        symbol_error_percent=symbol_error,
        first_sync_s=float(first_sync),
        occupied_bandwidth_hz=occupied_bandwidth(ch.centred, rate),
        power_db=ch.power_db,
        baseband=ch.deviation_hz,
        carrier=ch.carrier,
    )


def measure_p25_capture(iq, rate: float, nominal_offset_hz: float,
                        min_duration_s: float = fsk4.MIN_DURATION_S
                        ) -> list[P25Measurement]:
    """Measure every P25 transmission in a capture, an array or blocks."""
    iq, rate, offset = to_analysis_rate(iq, rate, nominal_offset_hz)
    results = []
    for a, b in fsk4.find_keyed_spans(iq, rate, offset, min_duration_s):
        m = measure_p25(iq, rate, a, b, offset)
        m.carrier_offset_hz += nominal_offset_hz - offset
        results.append(m)
    return results
