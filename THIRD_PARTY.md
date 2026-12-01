# Third-party notices

Roomwave's own Swift and Python code is released under the MIT licence in LICENSE.

**AudioTee** provides the native Core Audio process tap. The build fetches its source at commit `56ac954369a09318e46b88a6eec33c2d2b0d32a3` and compiles the helper locally. That revision identifies its licence as MIT and credits Copyright (C) 2025 Nick Payne. The application includes the copyright and MIT terms in Notices/AudioTee.txt. [Upstream source and licence declaration](https://github.com/makeusabrew/audiotee/tree/56ac954369a09318e46b88a6eec33c2d2b0d32a3)

**CPython** is bundled from the python-build-standalone 20261124 full distribution of CPython 3.13.18. Each architecture is pinned by SHA-256. The build copies the upstream licence collection into Notices/python and retains the standard library's licence. Third-party components retain their individual terms. The application does not install pip packages. [Runtime distribution](https://github.com/astral-sh/python-build-standalone/releases/tag/20261124)

Roomwave uses Apple system frameworks supplied by macOS. Sonos is a trademark of Sonos, Inc. Roomwave is an independent project.

The source-only fidelity experiment imports NumPy from the developer’s environment. Decoder checks can use a locally installed FFmpeg or Apple’s audio utilities. None of those tools or libraries is bundled in the app.

The two-stage startup pacing in the original lab was independently implemented after studying the approach described by [StreamToSpeaker](https://github.com/Mihonarium/StreamToSpeaker/tree/4079a78729623ed59116acd761a0a3a5a9aa73df). No source files or binaries from that project are distributed here.
