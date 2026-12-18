#!/bin/sh
# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Build callgen, the call vectors' encoder and receiver, which txdecode.py
# runs, from the callvectors kit's own sources and the pinned public ones it
# names (OpenRTX bd96ff963 with its mbelib-fx patches, imbe_vocoder):
#
#   scripts/id5100/build-callgen.sh [<dest>] [<callvectors kit>]
#
# <dest> defaults to ~/workspace/id5100-bench-tools: the sources go under
# <dest>/src, the binary to <dest>/bin/callgen. Needs git and a C++17
# compiler; nothing here touches a radio.
set -e
DEST=${1:-$HOME/workspace/id5100-bench-tools}
KIT=${2:-$HOME/workspace/id5100-kits/callvectors}
S=$DEST/src
mkdir -p "$S" "$DEST/bin"
[ -d "$S/openrtx" ] || { git clone -q https://github.com/turnrye/OpenRTX.git "$S/openrtx"
  git -C "$S/openrtx" checkout -q bd96ff963; }
[ -d "$S/mbelib_fx" ] || { git clone -q https://github.com/AI5US/mbelib-fx.git "$S/mbelib_fx"
  git -C "$S/mbelib_fx" checkout -q 1fcf34e53b947b185d504f8777eaa2973046889c
  for p in decoder_only golay_core; do
    git -C "$S/mbelib_fx" apply "$S/openrtx/subprojects/packagefiles/mbelib_fx/$p.patch"
  done; }
# Upstream rewrote its history after the pin: fetch the pinned commit by its
# hash, which GitHub still serves
[ -d "$S/imbe_vocoder" ] || git clone -q https://github.com/imostlylurk/imbe_embedded.git "$S/imbe_vocoder"
git -C "$S/imbe_vocoder" fetch -q origin b49c753b9d6a8b1221138fc29ac3e10fd49f7e8a
git -C "$S/imbe_vocoder" checkout -q b49c753b9d6a8b1221138fc29ac3e10fd49f7e8a
sh "$KIT/tools/build.sh" "$S/openrtx" "$S/mbelib_fx" "$S/imbe_vocoder" "$DEST/bin/callgen"
echo "built $DEST/bin/callgen"
