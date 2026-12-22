# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

*** Settings ***
Documentation     The speech level each mode's vocoder understands best, on this computer:
...               no radio. Recorded talkers at each level go through the vocoder and
...               back, and STOI scores what comes out. The transmit suites then set the
...               radio's mic chain to put speech at that level. A radio's file lists its
...               modes (voice.modes); a vocoder this computer lacks is skipped.
Library           oat.voice_library.VoiceLevels    ${RADIO}    ${BENCH}    ${SPEECH}
Test Tags         audio-levels    vocoder    full
Test Template     Vocoder Should Suit The Target

*** Variables ***
${RADIO}          ${EMPTY}
${BENCH}          ${EMPTY}
# WAV recordings, one talker each: the Open Speech Repository's Harvard sentences
${SPEECH}         ${EMPTY}
# Active speech level at the vocoder's input, dBFS
${TARGET_DBFS}    -20

*** Test Cases ***
M17
    m17
DMR
    dmr
P25
    p25
D-STAR
    dstar
NXDN
    nxdn
YSF
    ysf
TETRA
    tetra

*** Keywords ***
Vocoder Should Suit The Target
    [Arguments]    ${mode}
    Radio Should Talk In    ${mode}    tx
    ${window}=    Measure Vocoder Levels    ${mode}
    Vocoder Target Should Suit    ${window}    ${TARGET_DBFS}
