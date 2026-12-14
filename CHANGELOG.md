# Changelog

## 0.9.2 preview (source build)

- Build 13 shows **Muted** in the menu bar when the Sonos room is muted. Choose **Unmute Sonos** in the menu to hear the room again. Connecting preserves the existing mute setting.
- Added **Quick start (experimental)** as a per-room option for Adaptive music with the shorter speaker buffer. In a short test on one stereo pair, live transmission began about 0.9 seconds sooner and mean capture-to-microphone delay fell from 198 to 156 ms. [Measurement limits](docs/verification.md#092-quick-start)
- The sender starts with two recent capture blocks and gradually builds its 40 ms Mac buffer. It keeps 48 kHz stereo WAV24, 480 frames per write and the protected 24-bit retry.

## 0.9.1 preview (source build)

- Added **Shorter speaker buffer** for individual rooms using Adaptive music. This shifts some protection against late audio to the Mac and retains the 24-bit protected retry.
- The new setting averaged about 218 ms from capture to microphone over two short connections on one stereo pair. Standard Adaptive music averaged 252 ms in the same comparison. [Measurements and limitations](docs/verification.md#091-shorter-speaker-buffer)

## 0.9.0 preview (source build)

- Added **Adaptive music (24-bit WAV)** for individual rooms. It starts with a 30 ms Mac buffer, adjusts to late capture and keeps 24-bit audio on the first protected retry.
- Fixed a second WAV header request interrupting playback during startup or live music. A valid request to resume at a recent byte offset can continue on the same audio clock.
- Show the current Mac buffer target and speaker trim in the menu. Save new Adaptive settings separately for each room and format, with a check for audio before saving.
- Added [speaker timing and loopback checks](docs/verification.md#090-adaptive-music) for the new mode.

## [0.8.0 preview](https://github.com/newtonlorenz/roomwave/releases/tag/v0.8.0)

- Try 355 ms of speaker startup trim on a selected room with 24-bit WAV, 10 ms writes and an 80 ms Mac buffer. Adaptive remains the default.
- Added results from six downstream comparisons and sixteen longer-session, screening and reconnect trials, plus a stronger synthetic music fixture for reproducing the measurements. [Trial results](experiments/music-trim.md)

## [0.7.0 preview](https://github.com/newtonlorenz/roomwave/releases/tag/v0.7.0)

- See the five-second average Mac sender delay or request a short, local microphone estimate of playback delay during music.
- Faster modes honour the selected room’s Adaptive trim. Lower latency waits briefly for late capture callbacks to preserve the music samples.
- Check continuous stereo playback between calibration tones with the optional music probe.

## [0.6.0 preview](https://github.com/newtonlorenz/roomwave/releases/tag/v0.6.0)

- Opt in to reconnect to a selected Sonos room when Roomwave opens, including at login.
- Startup retries allow time for the network to return and yield to competing playback.

## [0.5.0 preview](https://github.com/newtonlorenz/roomwave/releases/tag/v0.5.0)

- Use macOS volume and mute to adjust the selected Sonos room during Roomwave playback.
- Verified during Spotify playback on a Mac Studio and a Sonos One stereo pair.

## [0.4.1](https://github.com/newtonlorenz/roomwave/releases/tag/v0.4.1)

- Faster WAV24 startup and lower PCM conversion CPU cost.
- Measured 138.7 ms median playback delay with 32 of 32 tones passing continuity in the published WAV24 trial.

[Earlier releases](https://github.com/newtonlorenz/roomwave/releases)
