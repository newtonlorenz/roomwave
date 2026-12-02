# Contributing to Roomwave

Playback reports are especially welcome. Please include the Roomwave version, macOS version, Mac architecture, Sonos model, room configuration, audio format and buffering mode. A small description of what happened and how to reproduce it is enough to start.

- [Report a playback or app bug](https://github.com/newtonlorenz/roomwave/issues/new?template=bug.yml)
- [Suggest a feature](https://github.com/newtonlorenz/roomwave/issues/new?template=feature.yml)
- [Report a security issue privately](SECURITY.md)

## Local checks

On a Mac with Git, Xcode or the Command Line Tools, and internet access, run:

```sh
python3 -m unittest discover -s tests -v
tests/gui.sh
scripts/build
```

The Python and menu-bar tests use fixtures. For playback or buffering changes, report what you heard on hardware and show how you measured latency and continuity. Include a baseline and the number of trials. Follow the [experiment guide](experiments/README.md).

The Swift menu-bar app lives in `App/`. The LAN discovery, capture and HTTP sender are in `engine/`. Packaging is in `scripts/build` and `packaging/`.

Please use generic room names in screenshots and remove device IDs, LAN addresses, stream URLs, credentials and audio recordings from attachments.
