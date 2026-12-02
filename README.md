# Roomwave

**Use your Sonos speakers as wireless speakers for your Mac.**

Play a track in your music app, open a mix in your browser or put on a podcast. Pick your Sonos room from the Mac menu bar and the sound goes there, including to a bonded stereo pair. One volume slider controls the room. Disconnect to bring the sound back to your Mac.

Roomwave is built for **clean stereo with less playback delay**. It sends uncompressed 48 kHz stereo over your LAN. Choose standard 16-bit WAV or enable experimental 24-bit playback for a room. Roomwave trims the speaker’s startup buffer before the music begins. If playback becomes unstable, adaptive buffering gives the speaker more headroom.

**Measured at about 140 ms from Mac capture to speaker sound.** On a Mac Studio and a Sonos One stereo pair, the 0.4.1 release measured **138.7 ms** in 24-bit Minimum delay. All 32 tones matched and passed a within-tone continuity check. The first calibration pip arrived about **2.62 seconds** after room discovery, down from 3.59 seconds. Later trials reached 118.7 ms on the same pair with dips inside 11 of 32 tones. Playback delay and continuity vary between connections. [Release measurements](experiments/startup.md) · [Testing the 118 ms setting](experiments/stability.md)

[Read the 24-bit and latency experiments](experiments/transport-trials.md)

[Compare 16-bit and 24-bit Minimum delay](experiments/minimum-delay.md)

[Download for Apple silicon](https://github.com/newtonlorenz/roomwave/releases/latest) · macOS 14.2 or newer · Open source under MIT

## Install

1. Download the ZIP for your Mac’s architecture from [Releases](https://github.com/newtonlorenz/roomwave/releases). To check the download, put its companion checksum in the same folder and run `shasum -a 256 -c Roomwave-*.zip.sha256`.
2. Unzip and move **Roomwave.app** to your personal Applications folder (`~/Applications`). Open it from Finder. The release includes the audio helper and Python runtime. It requires macOS 14.2 or later.
3. Choose the speaker icon in the menu bar, select a room and click **Connect**. Connecting replaces the room’s current source. macOS may request Local Network and System Audio Recording access. If capture is denied, review Privacy & Security in System Settings, quit Roomwave and open it again.
4. Adjust **Volume** to change the selected room’s master volume. **Disconnect** releases the capture tap and restores local output. Choose **Open at login** to start the menu bar controls at sign-in. Each new launch starts disconnected.

The downloadable build uses local ad-hoc code signatures. Gatekeeper may require approval through Privacy & Security. You can also build from source. There is no Developer ID signature or Apple notarisation for this release.

## Audio and buffering

Set the default output device to 48,000 Hz stereo in Audio MIDI Setup. Roomwave requests native floating-point audio from Core Audio and converts it directly to the chosen PCM depth without resampling. During warm-up it sends a very quiet keepalive and drains part of the speaker’s startup buffer before switching to live audio. The speaker still controls its playback clock and part of the delay.

**Audio format → Higher resolution (24-bit WAV, experimental)** keeps eight additional sample bits on the wire when the source supplies them. The choice is saved for the selected room. Roomwave uses 16-bit WAV by default and for automatic recovery. The menu shows the format after connection. Playback has been confirmed acoustically on one Sonos One pair. Internal speaker processing precision and compatibility with other models remain unverified.

**Minimum delay (experimental)** sends each 5 ms chunk as it arrives, with no added live queue and exact digital silence during pauses. While disconnected, select a room and choose **Buffering → Minimum delay (experimental)**. Pair it with **Audio format → Higher resolution** for the measured 24-bit setting. The choice is saved for that room. A failed minimum-delay session can recover using adaptive 16-bit playback.

**Lower latency (experimental)** sends 10 ms blocks, starts with a 40 ms local cushion and uses a format-specific trim (400 ms for 16-bit, 350 ms for 24-bit). On instability it steps back to standard buffering. Automatic reconnection also uses adaptive buffering.

**Adaptive** starts with the lab’s 350 ms startup trim and 80 ms local cushion on a new room. Repeated underruns, overflows or transport stalls trigger a more conservative restart. After two clean minutes on a downgraded setting, Roomwave remembers a 25 ms increase in trim for the next connection, up to 350 ms. **Conservative** starts with zero trim and a 120 ms cushion. The trim setting describes how much startup buffering Roomwave tries to remove. It is not a measurement of listening delay.

A transient failure can trigger three new connection attempts after 2, 5 and 12 seconds. Wake recovery applies only to a previously requested session. Disconnect cancels pending recovery. A grouped room, identity change or competing source stops recovery. If retries run out, select Connect again when the room is available.

## Network and privacy

Use a trusted, directly attached IPv4 LAN with SSDP multicast enabled and Sonos local UPnP control available. Guest Wi-Fi isolation, routed VLANs, VPN-only paths and blocked multicast can prevent discovery. Both the Mac and the speaker need to accept local connections. IPv6-only networks are unsupported.

Roomwave discovers room coordinators, checks speaker identity and validates the room topology before control operations and repeatedly during playback. A second visible room is refused even when it has the same name. Invisible bonded members must match the coordinator’s explicit channel map. The bridge never groups or ungroups speakers.

The stream listens on the selected LAN interface, accepts the selected coordinator’s address and requires a fresh random URL. The speaker fetches WAV over plain HTTP. If checks stop succeeding, the stream’s authorisation expires within 1.5 seconds. Audio already fetched by a speaker can still play, including during a group change. The local network and speaker must be trusted.

Room selection and buffer preferences stay in macOS user preferences. The service uses a per-user lock and a short-lived session record to recognise its stream during recovery. The app has no cloud service, telemetry or audio recording. Manual disconnect stops the bridge’s stream. Previous music must be resumed in Sonos.

## Build and test

On a Mac with Git, Xcode or the Command Line Tools, and internet access:

```sh
git clone https://github.com/newtonlorenz/roomwave.git
cd roomwave
python3 -m unittest discover -s tests -v
tests/gui.sh
scripts/build
```

The build produces a native-architecture ZIP and SHA-256 file in `dist/`. The builder fetches the pinned AudioTee source and checks the bundled runtime against its pinned SHA-256. Build on Intel to produce an Intel ZIP. Source and release archives are distributed separately. [Third-party notices](THIRD_PARTY.md)

## Uninstall

Turn off **Open at login** if enabled, choose **Quit Roomwave**, then move Roomwave.app to the Bin. To erase local preferences, run `defaults delete io.github.newtonlorenz.roomwave` after quitting. In Finder, use Go to Folder to open `~/Library/Application Support` and move the Roomwave folder to the Bin. The app installs no system driver or privileged helper.

## Verification

The original 48 kHz prototype measured **241.6 ms median capture-to-microphone delay** on a Sonos One stereo pair, with five matched calibration pulses. The listener confirmed clean playback. This is a prototype measurement on one setup. The 0.2.0 engine was tested separately in the acoustic trials linked above.

The 0.1.0 Mac Studio checks covered room discovery, read-only volume on the real stereo pair, byte-for-byte conversion against the lab across 960,000 samples, and the compiled menu controls. Automated tests exercised changing topology during an actual HTTP stream with a simulated speaker, wake notifications, source takeover and retry exhaustion. An installed Apple silicon release build streamed 525 live blocks from its bundled native capture helper to a local test receiver, with zero underruns and zero dropped blocks. The helper captured only a silent test player during this check. The real stereo pair continued playing its existing source. Physical sleep, speaker reboot, login at sign-in and Intel hardware remain untested.

Roomwave is independent of Sonos. [Licence](LICENSE)
