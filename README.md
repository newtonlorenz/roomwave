<p align="center">
  <img src="docs/media/roomwave-banner.jpg" alt="Roomwave wordmark beside two wireless speakers with coral and lilac sound waves" width="100%">
</p>

<h1 align="center">Play your Mac through your Sonos speakers</h1>

<p align="center">
  Spotify, browser audio and podcasts in uncompressed 48 kHz stereo.<br>
  Pick a room from the menu bar and use the Mac’s usual volume and mute controls.
</p>

<p align="center">
  <a href="https://github.com/newtonlorenz/roomwave/releases/tag/v0.8.0"><img alt="Download the 0.8.0 preview for Apple silicon" src="https://img.shields.io/badge/Download-0.8.0%20preview-eb7863?style=for-the-badge"></a>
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

1. Download the [Apple silicon preview](https://github.com/newtonlorenz/roomwave/releases/tag/v0.8.0), unzip it and move **Roomwave.app** to `~/Applications`. Open it and allow Local Network and System Audio Recording when macOS asks.
2. Open the **Roomwave** menu, select your Sonos room and choose **Connect**. A manual connection replaces the selected room’s current source.
3. Play something on your Mac. In Spotify’s device picker, select the Mac. Use your Mac’s volume keys or Control Centre to adjust the room.

> [!TIP]
> Enable **Open at login** and **Connect to saved room on launch** to reconnect automatically. Roomwave leaves a paused room or another source alone.

For Intel builds, checksum verification and Gatekeeper details, see the [installation guide](docs/usage.md#install). The preview uses ad-hoc signing and requires macOS 14.2 or newer.

## What you get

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
