# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

*** Settings ***
Documentation     The radio's speaker heard by the bench's microphone (the laptop's
...               own, by name: its index moves when a phone connects). The start of an
...               M17 call must not chirp: with the other tuner in FM on the same
...               channel, M17's 2.4 kHz preamble used to play through it before the
...               call's voice. And a 1 kHz FM tone in FM must be heard. Keep the room
...               quiet; the radio's volume as it is.
Library           oat.robot_library.OpenRTXAcceptance
Resource          id5100.resource
Suite Setup       Open ID-5100 Bench
Suite Teardown    Run Keywords    Leave Radio As Found    AND    Close Bench
Test Tags         rx    needs:control    needs:sdr    needs:mic    full

*** Test Cases ***
Speaker References
    [Documentation]    AUDIO-R: the speaker's level references in this room at this
    ...                volume: an FM 1 kHz tone (the analog path) and the DSP's own
    ...                1 kHz tone (`tone`), both by the microphone. The audibility
    ...                checks after it compare calls with them, so "quiet" and
    ...                "absent" read differently.
    [Tags]    mode:fm    smoke    guard
    Use Band    70cm
    Measure Speaker References

M17 Call Is Audible
    [Documentation]    AUDIO-0: an M17 call received on tuner A is played by the
    ...                speaker: the microphone hears it at least the radio file's
    ...                audible_min_db over the room. The guard that keeps a silent
    ...                speaker out of the smoke tag; the speaker's state mid-call is
    ...                in the call's record (speaker_seen).
    [Tags]    mode:m17    smoke    guard
    Tune    70cm    fm    b
    Tune    70cm    m17    a
    ${wav}=    Start Mic Recording    16    m17-audible
    Wait Seconds    1
    Receive Call Vector    m17_call
    ${wav}=    Wait Mic Recording
    Call Should Be Audible    ${wav}

M17 Call Starts Without A Chirp
    [Documentation]    AUDIO-1: tuner B in FM and tuner A in M17 on one channel; in the
    ...                first 300 ms of the call the microphone hears, no 2.4 kHz tone.
    [Tags]    mode:m17    mode:fm
    Tune    70cm    fm    b
    Tune    70cm    m17    a
    ${wav}=    Start Mic Recording    18    chirp
    Wait Seconds    1
    ${r}=    Receive Call Vector    m17_call
    ${wav}=    Wait Mic Recording
    Call Start Should Have No Preamble Tone    ${wav}

Speaker Level Tracks The Volume
    [Documentation]    AUDIO-3: received M17 at two volume settings: the louder
    ...                setting must be louder by the radio file's
    ...                volume_tracking.min_db. Audio that only leaks past the
    ...                speaker amplifier doesn't follow the volume.
    [Tags]    mode:m17    guard
    Tune    70cm    fm    b
    Tune    70cm    m17    a
    Speaker Level Should Track Volume

FM Tone Is Heard
    [Documentation]    AUDIO-2: a 1 kHz tone at 3 kHz deviation in FM, from the bench's
    ...                transmitter: the microphone hears it over the voice band.
    [Tags]    mode:fm
    Tune    70cm    fm
    Start Transmitting FM Tone    3000    1000
    TRY
        Wait Seconds    1
        ${wav}=    Start Mic Recording    4    fm-tone
        ${wav}=    Wait Mic Recording
    FINALLY
        Stop Transmitting
    END
    Recording Should Have Tone    ${wav}    1000
