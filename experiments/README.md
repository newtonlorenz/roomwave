# Measuring Roomwave

The lower-latency profile was chosen from capture-to-microphone measurements on a Mac Studio and a Sonos One stereo pair. Each run used eight irregularly spaced 1,373 Hz pulses. The Mac muted local playback from the test process and the microphone reported detection times. Latency starts when a 10 ms block reaches the capture process. It includes the sender queue, LAN, speaker buffering and acoustic path. The detector resolves on roughly 10 ms windows. These short trials establish responsiveness on this setup. They do not measure music quality or long-session stability.

See the [0.3.0 transport and fidelity trials](transport-trials.md) for packed 24-bit WAV, alternate sender clocks, live silence and FLAC startup framing.

The [0.4.0 Minimum delay measurements](minimum-delay.md) cover 5 ms capture, the split between Mac and speaker delay, and stereo fidelity down to −102 dBFS.

The [0.4.1 startup and CPU trials](startup.md) measure the first audible sound, interruptions within calibration tones and running sender CPU on identical PCM.

[Can a 24-bit stereo pair hold 118 ms?](stability.md) covers repeated connections, microphone continuity, and checks from captured PCM to HTTP.

## Acoustic trials

| Format | Startup trim | Local cushion | Pulses matched | Median capture to microphone |
| --- | ---: | ---: | ---: | ---: |
| WAV, standard | 350 ms | 80 ms | 8/8 | 249 ms |
| WAV | 350 ms | 40 ms | 8/8 | 207 ms |
| WAV, lower latency | 400 ms | 40 ms | 8/8 | 174 ms |
| WAV | 375 ms | 40 ms | 8/8 | 175 ms |
| FLAC, 24-bit | 350 ms | 40 ms | 1/8 within the initial search window | Inconclusive |
| WAV, lower latency repeat | 400 ms | 40 ms | 8/8 | 175 ms |
| WAV, standard repeat | 350 ms | 80 ms | 8/8 | 243 ms |
| WAV | 425 ms | 40 ms | 7/8 | 168 ms across matched pulses |
| WAV | 450 ms | 40 ms | 0/8 | No acoustic result |
| WAV | 475 ms | 40 ms | 0/8 | No acoustic result |
| FLAC, 24-bit repeat | 350 ms | 40 ms | 8/8 | 3,352 ms |

The first FLAC trial used a 1.5-second matching window. The repeat allowed nine seconds, and all eight distinct onsets matched at 3.348–3.358 seconds. FLAC is feasible for high-resolution playback on this pair but added substantial speaker-path delay in this live configuration. The 450 and 475 ms WAV trials still sent live blocks with zero sender underruns, even though no pulse was detected.

All four standard and lower-latency WAV runs had zero sender underruns and zero dropped capture blocks. The two lower-latency runs covered 16 pulses. A listener has confirmed clean playback on the original standard profile. The listening quality of the experimental profile has yet to be assessed with music.

## Offline comparisons

- **Buffer headroom.** Short loopback trials exercised the production capture and HTTP paths under synthetic capture stalls. At 25 ms periodic stalls, the 80/40/20 ms cushions had 0/1/8 underruns across 1,200 live blocks each. At 70 ms stalls those counts rose to 2/14/21. A 60 ms exploratory cushion had 0 and 9 respectively. An underrun substitutes a 10 ms keepalive for missing audio. Loopback timings exclude the speaker.
- **PCM accuracy.** With the previous scaling, 32,785 of 65,536 signed 16-bit values survived a float round trip exactly. Power-of-two scaling plus saturation preserved all 65,536. On a −3 dBFS 997 Hz tone this reduced RMS conversion error from −95.09 to −101.13 dBFS. These figures describe digital conversion only.
- **Dither.** Seeded triangular dither recovered a −100 dBFS tone that nearest rounding quantised to silence, but added approximately −96 dBFS RMS noise to silence. Roomwave uses the full-range nearest converter and preserves its existing silent-stream keepalive.
- **24-bit FLAC.** The experimental encoder accepts native floats directly and feeds 24-bit samples to libFLAC. Each local round trip reproduced the quantised samples exactly. In three four-second trials with 480-sample frames, steady encoding took a median of about 10 ms from input submission to encoded output availability. Decoder and speaker buffering add to that time. Version 0.2.0 includes the 16-bit WAV engine. FLAC remains a source-only experiment.

Run the offline experiments from the project root. Only the FLAC comparison needs external tools (FFmpeg including ffprobe, the flac CLI, stdbuf for the CLI decoder, and libFLAC for its native backend).

```sh
python3 experiments/fidelity.py
python3 experiments/latency.py --repeats 3 --seconds 4
python3 experiments/flac.py --backend libflac --frames 480 --trials 3 --seconds 4
```

## Repeat the speaker measurement

Use macOS, a nearby microphone, the Roomwave capture helper and an idle, ungrouped room. The experiment plays audible tones and leaves the room stopped. The microphone meter retains detection times and discards microphone samples. Roomwave's usual LAN, identity and topology checks apply. The test refuses to take over an occupied source or a running Roomwave session.

```sh
mkdir -p build
swiftc experiments/meter.swift -o build/roomwave-meter \
  -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist \
  -Xlinker experiments/MeterInfo.plist
build/roomwave-meter --request
python3 engine/rooms.py list
python3 experiments/acoustic.py --room '<chosen room ID>' \
  --tap ~/Applications/Roomwave.app/Contents/Resources/audiotee \
  --meter build/roomwave-meter --trim-ms 400 --cushion-ms 40
```

The JSON field `complete` retains the historical onset and sender-health checks. `single_run_evidence.passed` additionally requires exactly the expected microphone detections, continuous measured pulse cores and every requested wire stage. For native PCM24, the transport check accepts exact converted capture or a verified idle keepalive under the standard sender policy. With `--source-pcm`, separate checks require exact generated-file bytes across the compared span and coverage of all live frames. Startup and socket-service probes must also return their requested evidence. Each check describes one synthetic run on the measured setup. The optional envelope estimate is reported separately.

Use the same volume and microphone position for each run. Include a standard-profile run before and after the candidate. Compare counts, medians, individual delays, sender drops and underruns. A run with missing pulses, reconnection or no acoustic result cannot establish an improvement. The optional `--format flac24` requires a local libFLAC installation.

## Check the music between timing tones

Add `--music-probe` to an acoustic trial to play a synthetic 48 kHz stereo rhythm with independent dynamics in three registers. The programme starts at five seconds and plays through the timing pips. The pips measure capture-to-microphone delay. Between them the meter looks for brief losses that a pip-only run can miss. This option supports both native WAV formats and all product buffering profiles.

With the current meter built as above and an idle room explicitly selected, this tests the actual Adaptive sender in 24-bit mode over sixteen pips.

```sh
python3 experiments/acoustic.py --room '<chosen room ID>' \
  --tap ~/Applications/Roomwave.app/Contents/Resources/audiotee \
  --meter build/roomwave-meter --product-profile adaptive --format wav24 \
  --wire-timing --music-probe --pulse-sets 2
```

To repeat the 355 ms listening trial, keep the same room volume and microphone position for each connection. In the following macOS shell example, set `room` to an explicitly selected idle room ID. Each invocation connects afresh. With 48 kHz WAV24, Adaptive uses 10 ms live writes and an 80 ms local cushion. The trial changes the startup trim to 355 ms.

```sh
room='<chosen room ID>'
trial() {
  python3 experiments/acoustic.py --room "$room" \
    --tap ~/Applications/Roomwave.app/Contents/Resources/audiotee \
    --meter build/roomwave-meter --product-profile adaptive --trim-ms 355 \
    --format wav24 --wire-timing --music-probe "$@"
}
trial --pulse-sets 3
trial --stronger-music --pulse-sets 2
trial --stronger-music --pulse-sets 25
trial --stronger-music --pulse-sets 6
```

The optional stronger fixture raises the synthetic music bed by 6.72 dB. The timing tones, room volume and detector thresholds stay fixed. For the other screened settings, substitute 350, 360 or 365 for 355. For a reference, use 225 ms before and after the trials.

With `--wire-timing`, `downstream_timing.mean_ms` is the mean from completed socket write to microphone onset, independently paired within a 1.2 second search window. The diagnostic includes individual delays and `matched`, so a partial run can still provide timings. Compare this count with `expected` and inspect `single_run_evidence` before treating a run as clean.

The JSON reports the arithmetic mean and median capture-to-microphone delay across matched pips when at least five match. Check `matched_onsets` against `expected`. A fast average can coexist with missing sound. The separate `music_probe` result includes the time actually assessed between pips and the longest deep dip. A pass requires the level pattern to track in all three measured bands and complete microphone coverage. A dip requires a drop of more than 12 dB in all three bands for two consecutive 5 ms windows. Room reflections and ambient sound can mask losses. A single microphone can also miss a fault affecting just one speaker. Use a repeat from a fresh connection and a music listening check before selecting a setting.

The meter sends three narrow-band magnitudes per window to the local analysis process. The result contains summary counts, durations and a correlation score. It contains no microphone samples. Run `python3 -m unittest discover -s tests -p test_music_probe.py` to exercise the Swift meter entirely offline with clean delayed PCM, an injected 30 ms mute between pips, and missing microphone data.
