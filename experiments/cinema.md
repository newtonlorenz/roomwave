# A live Mac surround routing experiment

Can a Mac deliver stereo audio to the two surround channels of a home theatre system without Roomwave’s HTTP queue? This standalone tool tests the Mac portion of that route. It needs no root access, network connection or persistent audio driver. It does not configure Sonos or change the default output.

**Status** · The Mac routing and silent HDMI checks work on one six-channel display. We have no measurement through an eARC soundbar and its surrounds. An ordinary Sonos stereo pair cannot receive HDMI audio from this tool. Keep using Roomwave for that configuration.

## What the experiment does

A [private Core Audio process tap](https://developer.apple.com/documentation/CoreAudio/capturing-system-audio-with-core-audio-taps) captures a single playing process. A temporary aggregate device uses the selected HDMI output as its clock, with drift compensation for the tap. One I/O callback clears all six outputs and copies left and right samples into the slots labelled Ls and Rs. The other four slots stay silent. There is no queue in the router. Core Audio, the display, the soundbar and the speaker link can each add delay.

The tool requires a non-default, idle HDMI output with one six-channel 48 kHz, 24-bit PCM output stream, explicit channel labels and no physical inputs. It rejects missing or duplicate device names, stereo-only displays, ambiguous labels and unrelated devices in the aggregate. It polls the device format, identity, channel map and source process while running. Errors stop the session. It never switches to another output. The tests cover interleaved and planar buffers, different slot orders, silence on malformed input, and retention of 24-bit sample values in the copy operation. They cannot establish bit-perfect processing by the OS or downstream equipment.

## Build and check without a soundbar

Use macOS 14.2 or later with Xcode command line tools and Python 3. From the repository root, run

```sh
bash experiments/build-cinema.sh
build/cinema/roomwave-cinema --list
```

The build also runs the hardware-free callback tests. Choose a listed output that reports 48 kHz PCM24 and both surround slots. Set `hdmi` to its exact name.

```sh
hdmi='Example HDMI output'
python3 experiments/cinema_check.py "$hdmi"
```

The check uses a temporary, generated 24-bit stereo file with a silent lead-in and two seconds of very low-level test signal. macOS may request system audio recording permission. The tap mutes that player while running. Check mode clears the HDMI buffers again before returning them. A session must see approximately two seconds of active input. No microphone is used. The file is removed after the check.

In three fresh six-second connections on a Mac Studio the callback processed 288,768, 290,304 and 288,768 frames. Each run saw 96,189 nonzero input frames and a **26.21 ms mean difference between the Core Audio input and output host timestamps**. The device used 512 frames per callback. The layout was L, R, LFE, C, Ls, Rs. Another stereo-only display was rejected. These are software timing observations with silent output. They cannot predict the acoustic delay.

## Before trying audible playback

The display or adapter must actually pass multichannel PCM through eARC to a [compatible Sonos home theatre product](https://support.sonos.com/en-us/article/supported-home-theater-audio-formats). The two speakers must already be [configured as compatible surrounds](https://support.sonos.com/en-us/article/surround-sound-guidelines-and-limitations). A six-channel Mac output alone proves neither condition. There is no public virtual soundbar mode in this tool. The Sonos [line-in control](https://docs.sonos.com/reference/playback-loadlinein-groupid) selects a capable player's source and provides no input for Mac PCM samples.

Use only a dedicated test system. Check the physical destination, set the receiver and source levels low and use a quiet local file with a silent lead-in. The router cannot identify the downstream room, detect downmixing or control receiver volume. The selected process resumes ordinary local playback when the tap stops. The menu app’s volume mapping does not apply here.

```sh
# pid is the process actually producing audio. Each run lasts 1–300 seconds.
build/cinema/roomwave-cinema --check "$hdmi" "$pid" 5
# Audible, only on a verified physical route
build/cinema/roomwave-cinema --live "$hdmi" "$pid" 10
```

Stop with Control-C. Confirm that Sonos reports multichannel PCM, check left and right separately and check for sound from the front drivers. A soundbar may process or redirect channels. Measure capture-to-microphone timing and music continuity over repeated connections before comparing this path with HTTP.
