<p align="center">
  <img src="docs/media/roomwave-banner.jpg" alt="Roomwave wordmark beside two wireless speakers with coral and lilac sound waves" width="100%">
</p>

<h1 align="center">Play your Mac through your Sonos speakers</h1>

<p align="center">
  Spotify, browser audio and podcasts in uncompressed 48 kHz stereo.<br>
  Pick a room from the menu bar and use the Mac’s usual volume and mute controls.
</p>

<p align="center">
  <a href="https://github.com/newtonlorenz/roomwave/releases/tag/v0.4.1"><img alt="Download Roomwave 0.4.1 for Apple silicon" src="https://img.shields.io/badge/Download-0.4.1%20release-eb7863?style=for-the-badge"></a>
  <a href="https://github.com/newtonlorenz/roomwave/releases/tag/v0.8.0"><img alt="Try the Roomwave 0.8.0 preview for Apple silicon" src="https://img.shields.io/badge/Try-0.8.0%20preview-76528e?style=for-the-badge"></a>
</p>

<p align="center">
  <a href="docs/usage.md#install"><img alt="Requires macOS 14.2 or newer" src="https://img.shields.io/badge/macOS-14.2+-302134"></a>
  <a href="https://github.com/newtonlorenz/roomwave/actions/workflows/check.yml"><img alt="GitHub macOS build and test status" src="https://github.com/newtonlorenz/roomwave/actions/workflows/check.yml/badge.svg?branch=main"></a>
  <a href="LICENSE"><img alt="MIT licence" src="https://img.shields.io/badge/licence-MIT-76528e"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#measured-performance">Benchmarks</a> ·
  <a href="docs/usage.md">User guide</a> ·
  <a href="CONTRIBUTING.md">Contribute</a> ·
  <a href="https://github.com/newtonlorenz/roomwave/releases">All releases</a>
</p>

## Quick start

**Before downloading:** You'll need macOS 14.2 or newer and a Sonos room on the same trusted IPv4 network. Playback has been tested on a Sonos One stereo pair; other models may behave differently. Roomwave is for listening to Mac audio, not for latency-critical gaming or guaranteed video lip-sync.

1. Choose the [0.4.1 release](https://github.com/newtonlorenz/roomwave/releases/tag/v0.4.1) for basic playback, or the [0.8.0 preview](https://github.com/newtonlorenz/roomwave/releases/tag/v0.8.0) if you want to try Mac volume controls, reconnect at login or experimental buffering. The downloadable ZIPs are Apple silicon only. On Intel, [build from source](#build-it-yourself).
2. Unzip, move **Roomwave.app** to `~/Applications`, and open it. The download is ad-hoc signed, not notarized. See [installation and checksum instructions](docs/usage.md#install) before opening it. Allow Local Network and System Audio Recording if prompted.
3. Open the **Roomwave** menu, select your Sonos room and choose **Connect**. A manual connection replaces the selected room’s current source. Play something on your Mac; in Spotify’s device picker, select the Mac rather than the speaker.

## What you get

The table describes the 0.8.0 preview. The 0.4.1 release supports basic playback.

The [0.9.2 source build](#build-it-yourself) also shows **Muted** in the menu bar when the Sonos room itself is muted, even with the Mac volume turned up. Open the menu and choose **Unmute Sonos** to hear it again.

| Feature | What it does |
|---|---|
| **Mac volume and mute** | Use your keyboard or Control Centre. Roomwave adjusts the room’s own volume, preserving the streamed PCM samples. |
| **Playback delay** | See average Mac sender delay live. During music, use the optional microphone check to estimate how long the sound takes to reach you. |
| **Uncompressed stereo** | Stream at 48 kHz over your local network. Choose standard 16-bit WAV or opt into experimental 24-bit WAV. |
| **A room you choose** | Use one verified Sonos room, including a bonded stereo pair. Roomwave checks the speaker identity and group before connecting. |
| **Bounded recovery** | Reconnect after transient failures and wake. Opt in to connect when the app opens. |

## Measured performance

<img src="docs/media/roomwave-benchmarks.png" alt="Roomwave 0.4.1 measured 138.7 milliseconds from capture to microphone and passed continuity on 32 of 32 tones. Time to first sound after discovery was 3.58 seconds with the earlier schedule and 2.62 seconds with the 0.4.1 release." width="100%">

These 48 kHz WAV24 measurements come from one Mac Studio and one Sonos One stereo pair. Room and network conditions affect results. In a separate fast trial, 118.7 ms came with dips in 11 of 32 tones. Follow the [release measurements](experiments/startup.md), [stability trials](experiments/stability.md) and [raw trial data](experiments/startup-results.json).

The 0.8.0 preview includes a 355 ms startup-trim listening trial. On the same pair it averaged **129.2 ms from Mac socket write to microphone** over a 3 min 51 s stream. Five of 200 test tones had brief dips. [Long-session and reconnect results](experiments/music-trim.md)

Building from source? The 0.9.2 preview adds [Quick start](docs/usage.md#quick-start-in-092) to Adaptive music. Live streaming started about 0.9 seconds sooner on one stereo pair. Across two short connections, capture-to-microphone delay averaged 156 ms. Music continuity was inconclusive. [Timing and sample checks](docs/verification.md#092-quick-start)

## How it works

```mermaid
flowchart LR
    Apps["Mac apps"] --> Tap["Core Audio capture"]
    Tap --> Bridge["Roomwave"]
    Bridge -->|"48 kHz WAV over your LAN"| Sonos["Selected Sonos room"]
    Controls["Mac volume and mute"] -.-> Bridge
    Bridge -.->|"Room volume and mute"| Sonos
```

Roomwave captures and streams audio locally while connected. Measurements stay on the Mac. The optional microphone check discards audio after extracting timing features. Use it on a trusted IPv4 LAN. For supported topologies, audio formats, recovery limits and uninstall instructions, see the [user guide](docs/usage.md).

## Build it yourself

```sh
git clone https://github.com/newtonlorenz/roomwave.git
cd roomwave
python3 -m unittest discover -s tests -v
tests/gui.sh
scripts/build
```

Builds require Xcode or the Command Line Tools on macOS and produce a native-architecture ZIP and checksum in `dist/`. Find [contributor instructions](CONTRIBUTING.md), [known security boundaries](SECURITY.md), [third-party notices](THIRD_PARTY.md) and the [verification history](docs/verification.md).

Roomwave is an independent open-source project and is unaffiliated with Sonos.
