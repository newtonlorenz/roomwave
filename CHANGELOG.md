# Changelog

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
