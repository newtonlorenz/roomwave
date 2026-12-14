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

print(json.dumps([{"name": "Studio fixture", "id": "test-room"}] if "list" in sys.argv else {"volume": int(sys.argv[-1]) if "--set" in sys.argv else 20, "muted": False}))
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
if mode == "music-fail" and "music-safe" not in sys.argv and "--recover" not in sys.argv:
    mode = "live"
if mode == "music-fail":
    mode = "live" if "--recover" in sys.argv else "transient"
if mode == "live":
    def record_volume():
        for line in sys.stdin:
            with (directory / "system-volume").open("a") as output:
                print(json.dumps(json.loads(line)), file=output)

    threading.Thread(target=record_volume, daemon=True).start()
    quick = "music-quick" in sys.argv
    shorter = quick or "music-low" in sys.argv
    music, retry = shorter or "music" in sys.argv, "music-safe" in sys.argv
    trim, cushion = (345, 40) if shorter else ((300, 30) if music else (225, 80))
    print(json.dumps({"event": "live_ready", "generation": 2, "trim_ms": 360 if quick else trim,
                      "quick_start": quick,
                      "cushion_ms": cushion, "recovering": retry or "--recover" in sys.argv}), flush=True)
    if music:
        print(json.dumps({"event": "sender_delay", "generation": 2, "mean_ms": 33, "samples": 90, "extra_ms": 14}), flush=True)
    print(json.dumps({"event": "sender_delay", "generation": 2, "mean_ms": 71.4, "samples": 90}), flush=True)
    print(json.dumps({"event": "sender_delay", "generation": 1, "mean_ms": 999, "samples": 10}), flush=True)
    def report_mute():
        last = None
        while True:
            try:
                entry = (directory / "mute-event").read_text()
            except FileNotFoundError:
                entry = None
            if entry and entry != last:
                print(entry, flush=True)
                last = entry
            time.sleep(.025)
    threading.Thread(target=report_mute, daemon=True).start()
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
