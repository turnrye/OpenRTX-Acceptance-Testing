# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

*** Settings ***
Documentation     APRS on the DSP's AFSK1200 modem: packets received on the selected
...               tuner, and on the other one in the background while the selected
...               tuner stays in FM (the data band), then packets sent at Low into the
...               pad and decoded by Dire Wolf. Every packet is numbered and compared
...               byte for byte with what the radio's modem gave, so that a stale or
...               damaged one doesn't count. Nobody touches the radio.
Library           oat.robot_library.OpenRTXAcceptance
Library           Collections
Resource          id5100.resource
Suite Setup       Open ID-5100 Bench
Suite Teardown    Run Keywords    Leave APRS    AND    Leave Radio As Found    AND    Close Bench
Test Tags         mode:aprs    needs:control    needs:sdr    full

*** Variables ***
${COUNT}          10
# Dire Wolf and TNCs expect 3 to 3.5 kHz in a 25 kHz channel
${DEV_MIN_HZ}     2500
${DEV_MAX_HZ}     4000
${MAX_ERROR_HZ}    1500

*** Keywords ***
# No argument here may be named ${band}: Use Band sets the test's ${BAND},
# the same variable to Robot
Leave APRS
    Put Other Tuner On    145500000    fm

Other Tuner In FM On
    [Arguments]    ${on}    ${tuner}
    Tune    ${on}    fm    ${tuner}

Packets Should Arrive
    [Arguments]    ${receiver}    &{options}
    ${r}=    Send APRS Frames To The Radio    ${receiver}    ${COUNT}    &{options}
    Should Be Empty    ${r}[wrong_receiver]    packets came from the other receiver
    APRS Frames Should Be Heard    ${r}    1.0
    Should Be Equal As Integers    ${r}[link_lost]    0    packets lost on the way to the head
    RETURN    ${r}

Selected Tuner Hears Packets
    [Arguments]    ${tuner}    ${on}    ${other_on}
    Other Tuner In FM On    ${other_on}    ${{ 'b' if $tuner == 'a' else 'a' }}
    Tune    ${on}    aprs    ${tuner}
    ${r}=    Packets Should Arrive    ${tuner}
    Should Be Equal As Integers    ${r}[link_rx]    ${COUNT}    the head didn't get every packet

Data Band Hears Packets
    [Documentation]    ${tuner} selected in FM on ${fm_on}, the other in APRS on ${on}.
    [Arguments]    ${tuner}    ${fm_on}    ${on}
    ${data}=    Set Variable    ${{ 'b' if $tuner == 'a' else 'a' }}
    Tune    ${fm_on}    fm    ${tuner}
    Use Band    ${on}
    ${hz}=    Evaluate    {'70cm': 446000000, '2m': 145500000}[$on]
    Put Other Tuner On    ${hz}    aprs
    ${r}=    Packets Should Arrive    ${data}
    Should Be Equal As Integers    ${r}[link_rx]    ${COUNT}    the head didn't get every packet
    ${st}=    Radio Status
    Should Be Equal As Strings    ${st}[active]    ${{ $tuner.upper() }}    the selected tuner changed

Send Packets On
    [Arguments]    ${tuner}    ${on}    ${other_on}
    Other Tuner In FM On    ${other_on}    ${{ 'b' if $tuner == 'a' else 'a' }}
    Tune    ${on}    aprs    ${tuner}
    ${run}=    Run Tag
    ${message}=    APRS Message    N9OAT    acceptance ${run}    01
    ${tx}=    Capture APRS Key-Up    >oat${run} one    ${message}    =3903.50N/09434.00W>oat${run}
    FOR    ${k}    IN    @{tx}[keyups]
        Record Value    ${tuner} ${on} APRS peak deviation    ${k}[peak_deviation_hz]    Hz
        Record Value    ${tuner} ${on} APRS frequency error    ${k}[frequency_error_hz]    Hz
        Should Be True    ${DEV_MIN_HZ} <= $k['peak_deviation_hz'] <= ${DEV_MAX_HZ}
        ...    peak deviation ${k}[peak_deviation_hz] Hz
        Should Be True    abs($k['frequency_error_hz']) < ${MAX_ERROR_HZ}    off frequency
    END
    APRS Packets Should Decode    ${tx}
    Should Be Equal As Integers    ${tx}[naks]    0    the DSP refused a packet

APRS Should Run On
    [Documentation]    The main's packet modem on these receivers: 1 A, 2 B.
    [Arguments]    ${receivers}
    Wait Seconds    3
    ${c}=    APRS Counters
    Should Be Equal As Integers    ${c}[on]    1
    Should Be Equal As Integers    ${c}[bands]    ${receivers}

*** Test Cases ***
APRS Receive On Tuner A 2m
    [Documentation]    APRS-1: the selected tuner in APRS.
    [Tags]    rx
    Selected Tuner Hears Packets    a    2m    70cm

APRS Receive On Tuner B 2m
    [Tags]    rx
    Selected Tuner Hears Packets    b    2m    70cm

APRS Receive On Tuner A 70cm
    [Tags]    rx
    Selected Tuner Hears Packets    a    70cm    2m

APRS Data Band On Tuner B While A Is In FM
    [Documentation]    APRS-2: packets heard in the background, the selected tuner in FM.
    [Tags]    rx
    Data Band Hears Packets    a    70cm    2m

APRS Data Band On Tuner A While B Is In FM
    [Tags]    rx
    Data Band Hears Packets    b    70cm    2m

APRS Receive With Pre-Emphasis And A Low Deviation
    [Documentation]    APRS-3: a radio that pre-emphasizes, at half the usual deviation.
    [Tags]    rx
    Other Tuner In FM On    70cm    b
    Tune    2m    aprs    a
    Packets Should Arrive    a    twist_db=5.3    deviation_hz=1500

APRS Receive Off Frequency
    [Documentation]    APRS-4: a transmitter 1 kHz off frequency.
    [Tags]    rx
    Other Tuner In FM On    70cm    b
    Tune    2m    aprs    a
    Packets Should Arrive    a    offset_hz=1000

APRS Transmit On Tuner A 2m
    [Documentation]    APRS-5: a status, a message and a position, decoded by Dire Wolf.
    [Tags]    tx
    Send Packets On    a    2m    70cm

APRS Transmit On Tuner B 2m
    [Documentation]    APRS-6: with tuner A on 70 cm, the crossed bands whose key-ups
    ...                started over-deviated.
    [Tags]    tx
    Send Packets On    b    2m    70cm

APRS Transmit On Tuner A 70cm
    [Tags]    tx
    Send Packets On    a    70cm    2m

APRS VFO Picked In The Settings
    [Documentation]    APRS-7: APRS > Settings > VFO, on the radio's own menus: A, B
    ...                and off. The main's modem follows onto that receiver, and
    ...                tuner B has its channel back after it. After a restart the
    ...                menus open on their first rows, and the tuners are as saved.
    [Tags]    ui
    Other Tuner In FM On    2m    b
    Tune    70cm    fm    a
    Reboot Radio
    Wait Seconds    12
    ${before}=    Radio Status
    Press Mic Keys    ENT    DOWN*6    ENT    DOWN*3    ENT    ENT
    Press Mic Keys    UP
    APRS Should Run On    1
    Press Mic Keys    UP
    APRS Should Run On    2
    ${st}=    Radio Status
    Should Be Equal As Integers    ${st}[alt_channel_hz]    144390000
    Should Be Equal As Integers    ${st}[channel_hz]    ${before}[channel_hz]
    Press Mic Keys    UP
    Wait Seconds    3
    ${c}=    APRS Counters
    Should Be Equal As Integers    ${c}[on]    0
    ${st}=    Radio Status
    Should Be Equal As Integers    ${st}[alt_channel_hz]    ${before}[alt_channel_hz]
    Should Be Equal As Integers    ${st}[channel_hz]    ${before}[channel_hz]
    [Teardown]    Press Mic Keys    ENT    CLR*3
