# Roomwave verification history

## 0.8.0 listening trial

The 355 ms startup-trim setting uses the pacing and format tested on a bonded Sonos One pair. The longer run averaged 129.2 ms from Mac socket write to microphone, with five brief tone dips. The first run after it reconnected averaged 132.5 ms, with two dips. [Method, controls and measurements](../experiments/music-trim.md)

## 0.7.0 music and latency checks

On a Mac Studio, a localhost HTTP receiver read two fresh 5-second WAV24 streams per setting and scenario. Each 10 ms block carried a sequence marker and a timestamp from the synthetic source. Both senders used 350 ms of startup trim. The timings run from the source block's nominal completion to the receiver reading it. They exclude the speaker.

| Capture delivery | Adaptive, 80 ms cushion, median | Revised short buffer, 40 ms cushion, median | Substituted blocks, previous → revised 40 ms sender |
|---|---:|---:|---:|
| Regular | 74.9 ms | 34.4 ms | 0 → 0 |
| Injected 25 ms stalls | 74.8 ms | 37.6 ms | 1 → 0 |
| Injected 70 ms stalls | 84.0 ms | 34.8 ms | 10 → 0 |

The revised sender delivered all 1,000 marked blocks per scenario in order. With 70 ms stalls its 95th percentile was 61.0 ms. An earlier candidate allowed only 40 ms of additional waiting and disconnected during the 70 ms stall test. The preview allows up to 60 ms before recovery.

A separate run replaced the timing markers with continuous synthetic stereo music. Across 42 seconds with repeated 70 ms capture stalls, all **2,016,000 stereo frames** at the local HTTP receiver matched the original packed 24-bit samples. The sender recorded zero drops and underruns.

To repeat the marked comparison, run the following command first with an 80 ms cushion, then with `--cushions 40 --short-buffer`. Omit `--short-buffer` at 40 ms to exercise the previous pacing policy. The second command checks the complete music samples.

```sh
python3 experiments/latency.py --format wav24 --repeats 2 --seconds 5 --cushions 80 --json
python3 experiments/latency.py --format wav24 --music-pcm --short-buffer --scenarios stall70 --cushions 40 --seconds 42 --repeats 1
```

The optional menu microphone estimator recovered injected delays of 118, 143, 612 and 1,182 ms within 3 ms in synthetic tests with echo, level changes and timing jitter. It withheld a number for silence, unrelated sound and an ambiguous loop. These fixtures establish how the detector behaves under those conditions. Live accuracy depends on the selected input and room. The [acoustic music probe](../experiments/README.md#check-the-music-between-timing-tones) can independently time pips and check the intervening music for deep dips.

With Spotify playing on a Mac Studio and Roomwave streaming to a Sonos One stereo pair in 16-bit WAV, a five-point reduction in macOS output volume reduced the room’s reported volume by five points. Mute and unmute both took effect on the pair, and the listener confirmed the controls worked during playback. [0.5.0 preview notes](https://github.com/newtonlorenz/roomwave/releases/tag/v0.5.0)

The original 48 kHz prototype measured **241.6 ms median capture-to-microphone delay** on a Sonos One stereo pair, with five matched calibration pulses. The listener confirmed clean playback. This is a prototype measurement on one setup. The 0.2.0 engine was tested separately in the acoustic trials linked above.

The 0.1.0 Mac Studio checks covered room discovery, read-only volume on the real stereo pair, byte-for-byte conversion against the lab across 960,000 samples, and the compiled menu controls. Automated tests exercised changing topology during an actual HTTP stream with a simulated speaker, wake notifications, source takeover and retry exhaustion. An installed Apple silicon release build streamed 525 live blocks from its bundled native capture helper to a local test receiver, with zero underruns and zero dropped blocks. The helper captured only a silent test player during this check. The real stereo pair continued playing its existing source. Physical sleep, speaker reboot, login at sign-in and Intel hardware remain untested.
