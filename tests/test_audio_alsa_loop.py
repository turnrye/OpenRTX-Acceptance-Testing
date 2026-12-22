# SPDX-FileCopyrightText: Copyright 2020-2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""The looping ALSA player, with a stand-in aplay that holds the device."""
import time

import pytest

from oat.audio import AlsaAudio

# Holds the "device" (a directory) while it plays and a moment past SIGTERM,
# as aplay does; fails when another one holds it
APLAY = """#!/bin/sh
mkdir "{lock}" 2>/dev/null || {{ echo "device busy" >&2; exit 1; }}
trap 'sleep 0.3; rmdir "{lock}"; exit 1' TERM
echo x >> "{log}"
i=0
while [ $i -lt 100 ]; do sleep 0.05; i=$((i + 1)); done
rmdir "{lock}"
"""


@pytest.fixture
def player(tmp_path, monkeypatch):
    fake = tmp_path / "aplay"
    fake.write_text(APLAY.format(lock=tmp_path / "busy",
                                 log=tmp_path / "log"))
    fake.chmod(0o755)
    monkeypatch.setattr(AlsaAudio, "_tool",
                        staticmethod(lambda name: str(fake)))
    return AlsaAudio("default", "default")


def started(tmp_path, count):
    end = time.monotonic() + 3
    while time.monotonic() < end:
        log = tmp_path / "log"
        if log.exists() and len(log.read_text().split()) >= count:
            return True
        time.sleep(0.02)
    return False


def test_a_loop_stopped_frees_the_device_for_the_next(player, tmp_path):
    for n in range(1, 4):
        player.play(tmp_path / "tone.wav", repeat=True)
        assert started(tmp_path, n)
    player.stop_playing()
    assert not (tmp_path / "busy").exists()


def test_a_loop_that_died_is_reported(player, tmp_path):
    (tmp_path / "busy").mkdir()
    player.play(tmp_path / "tone.wav", repeat=True)
    player._proc.wait(3)
    with pytest.raises(RuntimeError, match="device busy"):
        player.stop_playing()
    player.stop_playing()   # reported once
