# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
One recording of speech as a transmission of each voice mode, so a receiver's
loudness can be compared between them. The speech comes at 8 kHz, at the level
a well set transmitter gives its vocoder; FM gets the same speech, deviated as
a well set FM transmitter deviates it.
"""

import subprocess
import tempfile
from pathlib import Path

import numpy as np
from scipy import signal

from oat import dmr, dmr_pdu, fsk4, p25, p25_units
from oat.m17 import codec as m17_codec
from oat.m17 import phy as m17_phy
from oat.m17 import tools as m17_tools

SPEECH_RATE = 8000
FRAME = 160
# An FM talker's peaks (the loudest 0.1 % of samples) on a 25 kHz channel,
# just under the 5 kHz limit
FM_PEAK_HZ = 4500.0
FM_CORNER_HZ = (300.0, 3000.0)
IMBE_WIDTHS = (12, 12, 12, 12, 11, 11, 11, 7)
AMBE2_SILENCE = bytes.fromhex("b9e881526173002a6b")


def pcm16(speech: np.ndarray) -> np.ndarray:
    return np.clip(np.round(speech * 32768), -32768, 32767).astype("<i2")


def _run(argv: list[str], data: bytes) -> bytes:
    with tempfile.TemporaryDirectory() as d:
        src, dst = Path(d) / "in", Path(d) / "out"
        src.write_bytes(data)
        args = [str(Path(a).expanduser()) if a.startswith("~")
                else a.format(**{"in": src, "out": dst}) for a in argv]
        r = subprocess.run(args, capture_output=True, text=True, timeout=120)
        if r.returncode != 0 or not dst.exists():
            raise RuntimeError(f"{' '.join(args)}: {(r.stderr or r.stdout)[:300]}")
        return dst.read_bytes()


def fm_iq(speech: np.ndarray, rate: float, offset_hz: float = 0.0,
          peak_hz: float = FM_PEAK_HZ) -> np.ndarray:
    """
    Speech as FM: 300 to 3000 Hz, pre-emphasised 6 dB an octave, its peaks
    at peak_hz and limited there.
    """
    sos = signal.butter(4, FM_CORNER_HZ, "bandpass", fs=SPEECH_RATE,
                        output="sos")
    x = signal.sosfilt(sos, speech)
    x = np.diff(x, prepend=0.0)
    x = np.clip(x / np.quantile(np.abs(x), 0.999), -1, 1)
    return fsk4.to_iq(signal.resample_poly(
        x, int(fsk4.BASEBAND_RATE) // SPEECH_RATE, 1) * peak_hz,
        rate, offset_hz)


def m17_iq(speech: np.ndarray, rate: float, offset_hz: float = 0.0
           ) -> np.ndarray:
    payloads = m17_tools.stream_payloads(
        m17_tools.codec2_encode(pcm16(speech)))
    return m17_phy.m17_iq(m17_codec.stream_symbols(m17_codec.Lsf(), payloads),
                          rate, offset_hz=offset_hz)


def dmr_iq(speech: np.ndarray, rate: float, encoder: list[str],
           offset_hz: float = 0.0, source: int = 1234567,
           talkgroup: int = 9) -> np.ndarray:
    """
    A direct mode call on colour code 1. `encoder` is a command from {in},
    8 kHz s16le, to {out}, 9 octets of AMBE+2 a frame with its FEC, as sent.
    """
    data = _run(encoder, pcm16(speech).tobytes())
    frames = [data[i:i + 9] for i in range(0, len(data) - 8, 9)]
    frames += [AMBE2_SILENCE] * (-len(frames) % 18)
    lc = dmr_pdu.voice_lc(source, talkgroup, True)
    bursts = dmr.voice_call_bits(lc, superframes=len(frames) // 18)
    out, n = [], 0
    for b in bursts[3:-1]:
        voice = np.unpackbits(np.frombuffer(b"".join(frames[n:n + 3]),
                                            np.uint8))
        out.append(np.concatenate([voice[:108], b[108:156], voice[108:]]))
        n += 3
    bits = bursts[:3] + out + bursts[-1:]
    return dmr.call_iq([fsk4.bits_to_symbols(b) for b in bits], rate,
                       offset_hz)


def imbe_words(frame: bytes) -> tuple:
    """u_0 to u_7 of an 11 octet frame, u_0 first."""
    v, left, out = int.from_bytes(frame, "big"), 88, []
    for n in IMBE_WIDTHS:
        left -= n
        out.append((v >> left) & ((1 << n) - 1))
    return tuple(out)


def p25_iq(speech: np.ndarray, rate: float, encoder: list[str],
           offset_hz: float = 0.0, nac: int = 0x293, source: int = 1234567,
           talkgroup: int = 1234) -> np.ndarray:
    """
    A group call. `encoder` is a command from {in}, 8 kHz s16le, to {out}, 11
    octets of IMBE a frame.
    """
    data = _run(encoder, pcm16(speech).tobytes())
    frames = [imbe_words(data[i:i + 11]) for i in range(0, len(data) - 10, 11)]
    frames += p25_units.frames("silence")[:1] * (-len(frames) % 18)
    lc = p25_units.LinkControl(source=source, talkgroup=talkgroup)
    es = p25_units.EncryptionSync()
    units = [p25_units.hdu(nac, talkgroup)]
    for i in range(0, len(frames), 18):
        units += [p25_units.ldu1(nac, lc, frames[i:i + 9]),
                  p25_units.ldu2(nac, es, frames[i + 9:i + 18])]
    units.append(p25_units.tdu(nac))
    symbols = fsk4.bits_to_symbols(np.concatenate(units))
    return p25.call_iq(symbols, rate, offset_hz)


# Each mode's transmission; the modes missing here have no generator yet
MAKERS = {"fm": fm_iq, "m17": m17_iq, "dmr": dmr_iq, "p25": p25_iq}
# The codecs whose encoder the bench file must name, vocoder_encoders
ENCODER = {"dmr": "ambe2-2450", "p25": "imbe-4400"}

