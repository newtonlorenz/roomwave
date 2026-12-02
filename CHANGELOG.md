# Changelog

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
