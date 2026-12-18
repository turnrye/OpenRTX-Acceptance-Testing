# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

*** Settings ***
Documentation     Flashing a kit onto the radio before the other suites run: an
...               optional first step, selected with --include flash. A kit is a folder
...               of ~/workspace/id5100-kits with a SHA256SUMS that every file must
...               match. A kit with a main or head image must report a QEMU pass in its
...               README (N/M at least the radio file's qemu_min_ratio, each failure
...               named as known or pre-existing); a DSP kit must name its flash CRC,
...               which the radio's DSP must then report, and list the host self-test
...               hashes, which the self-test suite checks on the radio. The radio goes
...               to FM first, and the DSP is flashed before the main and the head.
...
...               Pass the kits as -v DSP_KIT:<folder> and -v MAIN_KIT:<folder>; a test
...               whose kit isn't given skips.
Library           oat.robot_library.OpenRTXAcceptance
Resource          id5100.resource
Suite Setup       Open ID-5100 Bench
Suite Teardown    Close Bench
Test Tags         flash    needs:control    needs:flasher

*** Variables ***
${DSP_KIT}        ${EMPTY}
${MAIN_KIT}       ${EMPTY}
${MAIN_PARTS}     main,head

*** Test Cases ***
Flash The DSP Kit
    [Documentation]    FLASH-1: the DSP kit's Image B and Codec 2 overlay, then the
    ...                DSP's own flash CRC is the README's.
    Skip If    not $DSP_KIT    No DSP kit: -v DSP_KIT:<folder>
    Flash Kit    ${DSP_KIT}    dsp
    DSP Codec 2 Overlay Should Be OK

Flash The Main And Head Kit
    [Documentation]    FLASH-2: the main kit's main (and head) images, gated on its
    ...                README's QEMU result.
    Skip If    not $MAIN_KIT    No main kit: -v MAIN_KIT:<folder>
    Flash Kit    ${MAIN_KIT}    ${MAIN_PARTS}
    Radio Console    st
