#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
temp=$(mktemp -d)
trap 'rm -rf "$temp"' EXIT
app="$temp/GuiTests.app"
resources="$app/Contents/Resources"
mkdir -p "$resources/engine" "$app/Contents/MacOS"
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>CFBundleExecutable</key><string>GuiTests</string>
<key>CFBundleIdentifier</key><string>org.roomwave.tests.gui</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>LSUIElement</key><true/>
</dict></plist>
PLIST
ln -s "$(command -v python3)" "$resources/python"
cat > "$resources/engine/rooms.py" <<'PY'
import json
import sys

print(json.dumps([{"name": "Studio fixture", "id": "test-room"}] if "list" in sys.argv else {"volume": int(sys.argv[-1]) if "--set" in sys.argv else 20}))
PY
cat > "$resources/engine/bridge.py" <<'PY'
import json
import os
from pathlib import Path
import sys
import threading
import time

directory = Path(os.environ["ROOMWAVE_GUI_TEST_DIR"])
with (directory / "args").open("a") as output:
    print(json.dumps(sys.argv[1:]), file=output)
mode = (directory / "mode").read_text()
if mode == "live":
    def record_volume():
        for line in sys.stdin:
            with (directory / "system-volume").open("a") as output:
                print(json.dumps(json.loads(line)), file=output)

    threading.Thread(target=record_volume, daemon=True).start()
    print(json.dumps({"event": "live_ready", "generation": 2, "trim_ms": 225}), flush=True)
    print(json.dumps({"event": "sender_delay", "generation": 2, "mean_ms": 71.4, "samples": 90}), flush=True)
    print(json.dumps({"event": "sender_delay", "generation": 1, "mean_ms": 999, "samples": 10}), flush=True)
    while not (directory / "empty-window").exists():
        time.sleep(.025)
    print(json.dumps({"event": "sender_delay", "generation": 2, "mean_ms": None, "samples": 0}), flush=True)
    time.sleep(120)
if mode == "takeover":
    print(json.dumps({"event": "external_source_changed"}), flush=True)
sys.exit(2 if mode == "transient" else 0)
PY
xcrun swiftc -D ROOMWAVE_GUI_TEST -target "$(uname -m)-apple-macos14.2" App/*.swift tests/gui.swift -o "$app/Contents/MacOS/GuiTests"
ROOMWAVE_GUI_TEST_DIR="$temp" "$app/Contents/MacOS/GuiTests"
