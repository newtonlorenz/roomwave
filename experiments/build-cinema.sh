#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build/cinema
flags=(-std=c++17 -O2 -Wall -Wextra -fobjc-arc -mmacosx-version-min=14.2 -framework Foundation -framework CoreAudio)
xcrun clang++ "${flags[@]}" -Wl,-sectcreate,__TEXT,__info_plist,experiments/CinemaInfo.plist \
  experiments/cinema.mm -o build/cinema/roomwave-cinema
xcrun clang++ "${flags[@]}" -Wno-unused-function experiments/cinema_test.mm -o build/cinema/router-tests
build/cinema/router-tests
