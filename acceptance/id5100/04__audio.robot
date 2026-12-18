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
