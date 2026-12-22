# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

*** Settings ***
Documentation     Analog FM on both tuners and both bands: receive by the speaker line,
...               the squelch and the S-meter, then transmit at Low into the pad, keyed by
...               the audio interface's PTT on the mic jack, with its tone at the mic:
...               power, frequency, deviation, bandwidth, CTCSS and splits. The radio is
...               set up through its console, CTCSS through its CAT (CN and CT). Nobody
...               touches the radio.
Library           oat.robot_library.OpenRTXAcceptance
Library           Collections
Resource          id5100.resource
Suite Setup       Open ID-5100 Bench
Suite Teardown    Run Keywords    Radio CAT    CT00;    AND    Leave Radio As Found    AND    Close Bench
Test Tags         mode:fm    needs:control    needs:sdr    full

*** Variables ***
# The tone at the mic, and the speaker volume, for every test here
${MIC_DBFS}       -20
${VOLUME}         90
# Low is 5 W; what the pads and cables are off by is in this, too
${LOW_MIN_DBM}    34
${LOW_MAX_DBM}    40
${MAX_ERROR_HZ}    1500
# CTCSS deviation of a wide channel (TIA-603-E: 500 to 1000 Hz) and its tone
${CTCSS_MIN_HZ}    500
${CTCSS_MAX_HZ}    1000

*** Keywords ***
Receive Tone On
    [Arguments]    ${tuner}    ${band}
    ${st}=    Tune    ${band}    fm    ${tuner}
    Radio Console    vol ${tuner} ${VOLUME}
    # Which receiver hears it: `st` names them A and B
    ${rx}=    Set Variable    ${{ $tuner.upper() }}
    Start Transmitting FM Tone    3000    1000
    TRY
        Wait Seconds    1.5
        ${open}=    Radio Status
        ${audio}=    Capture Radio Audio    2    1000
    FINALLY
        Stop Transmitting
    END
    Wait Seconds    1.5
    ${closed}=    Radio Status
    ${idle}=    Capture Radio Audio    1
    Record Value    ${tuner} ${band} idle speaker level    ${idle}[level_dbfs]    dBFS
    Record Value    ${tuner} ${band} RX RSSI    ${open}[${rx}][rssi]    dBm
    Record Value    ${tuner} ${band} RX SINAD    ${audio}[sinad_db]    dB
    Should Be Equal    ${open}[${rx}][audio]    open    the squelch stayed closed on a carrier
    Should Be Equal    ${closed}[${rx}][audio]    closed    the squelch stayed open without one
    Should Be True    $audio['level_dbfs'] - $idle['level_dbfs'] > 30    the speaker isn't quiet without a signal
    Audio SINAD Should Be At Least    ${audio}    20

Transmit On
    [Arguments]    ${tuner}    ${band}
    Tune    ${band}    fm    ${tuner}
    Radio CAT    CT00;
    ${tx}=    Capture FM Key-Up    3    1000    ${MIC_DBFS}
    # Absolute only against a receiver whose levels were measured; without,
    # the key-up's level as received, for one run to be held against another
    Record Value    ${tuner} ${band} TX level received    ${tx}[0][power_db]    dBFS
    IF    'radio_power_dbm' in $tx[0]
        Record Value    ${tuner} ${band} TX power    ${tx}[0][radio_power_dbm]    dBm
        Radio Power Should Be Between    ${tx}[0]    ${LOW_MIN_DBM}    ${LOW_MAX_DBM}
    ELSE
        Log    TX power not measured: no levels.receiver table for this receiver    WARN
    END
    Record Value    ${tuner} ${band} TX frequency error    ${tx}[0][frequency_error_hz]    Hz
    Record Value    ${tuner} ${band} TX 1 kHz deviation    ${tx}[0][tone_deviation_hz]    Hz
    Record Value    ${tuner} ${band} TX sub-audible    ${tx}[0][ctcss_deviation_hz]    Hz
    Should Be True    abs($tx[0]['frequency_error_hz']) < ${MAX_ERROR_HZ}    off frequency
    Should Be True    abs($tx[0]['tone_hz'] - 1000) < 5    no 1 kHz tone on the air
    Should Be True    $tx[0]['peak_deviation_hz'] < 5500    over-deviated
    RETURN    ${tx}[0]

CTCSS On The Air
    [Documentation]    Key up ${count} times with CTCSS tone ${index} set by CAT.
    [Arguments]    ${band}    ${index}    ${hz}    ${count}=3
    Tune    ${band}    fm    a
    ${tx}=    Capture FM Key-Up    2    none    count=${count}    tone_index=${index}
    ${got}=    Evaluate    [(round(t['ctcss_hz'], 1), round(t['ctcss_deviation_hz'])) for t in $tx]
    Set Test Message    ${hz} Hz: ${got}
    Record Value    ${band} CTCSS ${hz} deviation    ${tx}[0][ctcss_deviation_hz]    Hz
    FOR    ${t}    IN    @{tx}
        Should Be True    abs($t['ctcss_hz'] - ${hz}) < 0.6    key-ups sent ${got}
        Should Be True    ${CTCSS_MIN_HZ} <= $t['ctcss_deviation_hz'] <= ${CTCSS_MAX_HZ}
        ...    key-ups sent ${got}
    END

*** Test Cases ***
FM Receive On Tuner A 70cm
    [Documentation]    FM-RX-1: a 1 kHz tone opens the squelch and is heard clean.
    [Tags]    rx    needs:mic
    Receive Tone On    a    70cm

FM Receive On Tuner A 2m
    [Tags]    rx    needs:mic
    Receive Tone On    a    2m

FM Receive On Tuner B 70cm
    [Tags]    rx    needs:mic
    Receive Tone On    b    70cm

FM Receive On Tuner B 2m
    [Tags]    rx    needs:mic
    Receive Tone On    b    2m

S-Meter Follows The Level
    [Documentation]    FM-RX-5: each 10 dB down reads lower, 6 to 14 dB each.
    [Tags]    rx
    Tune    70cm    fm    a
    ${read}=    Create List
    FOR    ${db}    IN    0    -10    -20
        Transmit Carrier At    ${db}
        Wait Seconds    1.5
        ${st}=    Radio Status
        Stop Transmitting
        Append To List    ${read}    ${st}[A][rssi]
    END
    Set Test Message    RSSI at 0, -10, -20 dB: ${read}
    ${steps}=    Evaluate    [a - b for a, b in zip($read, $read[1:])]
    Should Be True    all(6 <= s <= 14 for s in $steps)    RSSI ${read}

Both Receivers At Once
    [Documentation]    FM-RX-6: A on 70cm and B on 2m; a carrier on either opens only
    ...                that receiver.
    [Tags]    rx
    Tune    2m    fm    b
    Tune    70cm    fm    a
    Start Transmitting FM Tone    3000    1000
    Wait Seconds    1.5
    ${on_a}=    Radio Status
    Stop Transmitting
    Use Band    2m
    Start Transmitting FM Tone    3000    1000
    Wait Seconds    1.5
    ${on_b}=    Radio Status
    Stop Transmitting
    Set Test Message    70cm: ${on_a}[A] ${on_a}[B]; 2m: ${on_b}[A] ${on_b}[B]
    Should Be Equal    ${on_a}[A][audio]    open
    Should Be Equal    ${on_a}[B][audio]    closed
    Should Be Equal    ${on_b}[A][audio]    closed
    Should Be Equal    ${on_b}[B][audio]    open

FM Transmit From Tuner A 70cm
    [Documentation]    FM-TX-1: Low power, on frequency, the mic's tone on the air.
    [Tags]    tx    needs:audio
    Transmit On    a    70cm

FM Transmit From Tuner A 2m
    [Tags]    tx    needs:audio
    Transmit On    a    2m

FM Transmit From Tuner B 70cm
    [Tags]    tx    needs:audio
    Transmit On    b    70cm

FM Transmit From Tuner B 2m
    [Tags]    tx    needs:audio
    Transmit On    b    2m

CTCSS On 70cm
    [Documentation]    FM-TX-5: 88.5 Hz on every one of three key-ups.
    [Tags]    tx    needs:audio    ctcss
    CTCSS On The Air    70cm    8    88.5

CTCSS On 2m
    [Tags]    tx    needs:audio    ctcss
    CTCSS On The Air    2m    8    88.5

CTCSS Lowest Tone
    [Tags]    tx    needs:audio    ctcss
    CTCSS On The Air    70cm    0    67.0    1

CTCSS Highest Tone
    [Tags]    tx    needs:audio    ctcss
    CTCSS On The Air    70cm    49    254.1    1

No CTCSS When Off
    [Documentation]    FM-TX-9: with the tone off, under 50 Hz of anything sub-audible.
    [Tags]    tx    needs:audio    ctcss
    Tune    70cm    fm    a
    Radio CAT    CT00;
    ${tx}=    Capture FM Key-Up    2    none
    Record Value    70cm sub-audible with CTCSS off    ${tx}[0][ctcss_deviation_hz]    Hz
    Should Be True    $tx[0]['ctcss_deviation_hz'] < 50

Transmit On A Split
    [Documentation]    FM-TX-10: listening on the band's frequency, it transmits 1 MHz
    ...                under it: the capture there has the carrier.
    [Tags]    tx    needs:audio
    Use Band    70cm
    ${rx}=    Evaluate    int(float($FREQUENCY_MHZ) * 1e6)
    Set Up Radio    fm    ${{ $rx + 500000 }}    tx_hz=${rx}
    ${st}=    Radio Status
    Should Be Equal As Integers    ${st}[A][hz]    ${{ $rx + 500000 }}
    ${tx}=    Capture FM Key-Up    2    1000    ${MIC_DBFS}
    Should Be True    abs($tx[0]['frequency_error_hz']) < ${MAX_ERROR_HZ}

Tuners Survive A Reboot
    [Documentation]    FM-STATE-1: both tuners' frequencies and the selected one come back
    ...                after the console's reboot, and hold for 10 s of the head linking.
    [Tags]    state
    Set Up Radio    fm    145350000    tuner=b
    Set Up Radio    fm    445925000    tuner=a
    Wait Seconds    6
    ${before}=    Radio Status
    ${ok}=    Reboot Radio
    Should Be True    ${ok}    the console has no reboot
    Wait Seconds    10
    ${after}=    Radio Status
    Set Test Message    before ${before}; after ${after}
    Should Be Equal    ${after}[channel_hz]    ${before}[channel_hz]
    Should Be Equal    ${after}[alt_channel_hz]    ${before}[alt_channel_hz]
    Should Be Equal    ${after}[active]    ${before}[active]
