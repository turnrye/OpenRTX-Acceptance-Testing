# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

import numpy as np
import pytest

from oat import audio, speech, vocoders
from oat.voice_library import best_window


@pytest.fixture
def talk():
    return speech.to_8k(audio.speech_like(6.0, rate=48000), 48000)


def test_at_level_sets_the_active_level(talk):
    for level in (-40.0, -25.0):
        got = speech.levels(speech.at_level(talk, level))
        assert got["active_dbfs"] == pytest.approx(level, abs=0.1)
    assert speech.levels(speech.at_level(talk, 0.0))["clip_fraction"] > 0


def test_align_finds_a_delay_either_way(talk):
    late = np.r_[np.zeros(400), talk]
    a, b = speech.align(talk, late)
    assert np.allclose(a, b)
    a, b = speech.align(late, talk)
    assert np.allclose(a, b)


def test_stoi_ignores_the_level_and_listening_stoi_does_not(talk):
    loud, quiet = speech.at_level(talk, -20), speech.at_level(talk, -50)
    assert speech.stoi(talk, quiet) == pytest.approx(1.0, abs=0.01)
    assert speech.listening_stoi(talk, quiet) < \
        speech.listening_stoi(talk, loud) - 0.2


def test_best_window_stops_at_the_first_loss():
    s = [0.70, 0.79, 0.60, 0.79, 0.80, 0.79, 0.70, 0.80]
    w = best_window([{"level_dbfs": -40 + 4 * i, "stoi": v}
                     for i, v in enumerate(s)])
    assert (w["low_dbfs"], w["best_dbfs"], w["high_dbfs"]) == (-28, -24, -20)


def test_a_vocoder_is_a_command_from_the_bench_file(talk):
    cmds = vocoders.commands({"vocoders": {"copy": ["cp {in} {out}"]}})
    x = speech.at_level(talk, -20)
    assert np.allclose(vocoders.through(x, "copy", cmds), x, atol=1e-4)
    with pytest.raises(KeyError, match="vocoders section"):
        vocoders.through(x, "nothing", cmds)
