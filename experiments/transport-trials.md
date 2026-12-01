# Trying faster and higher-resolution Sonos playback

The 0.3.0 app adds packed 24-bit WAV as a per-room option. Capture, sample conversion and network transport preserve 24-bit values at 48 kHz. A microphone beside a Sonos One stereo pair detected all eight pulses in a release-build test at 177 ms median. A repeat detected all eight pulses at 162 ms median but recorded one 10 ms sender underrun, so it failed our complete-run criterion. Standard 24-bit buffering measured 213 ms with all eight pulses and no underruns. These were short tests on one pair. Its internal processing depth and the audibility of the extra bits remain unknown.

## What changed the result

- **Packed PCM.** Sending each signed sample as three little-endian bytes inside WAV worked. Sending those samples as raw big-endian L24 returned a speaker control error. The 24-bit fast profile uses 350 ms of startup trim and a 40 ms local cushion. At 400 ms of trim the sender could report perfect delivery even as the microphone missed pulses.
- **Pacing.** Clocking writes from capture arrivals with a 20 ms reservoir preserved their sequence in synthetic stall tests. On the pair it yielded medians of 164 and 161 ms, within the variation of the existing fast sender. Spreading the startup trim over three seconds still lost pulses at 425 ms trim, and the 450 ms ramp produced no detectable pulses. Both variants remain experiments.
- **FLAC buffering.** A 64 KiB FLAC metadata padding block added no media time and had little effect on latency. Encoding the 260 startup blocks as full-width verbatim FLAC frames increased initial bytes from approximately 119 KB to 752 KB. It kept the same PCM values and left subsequent compressed frames byte-identical. The pair played much sooner: 582 and 598 ms with full-width startup versus 3,344 ms on plain FLAC. Keeping full-width frames for the entire trial yielded 587 ms, close to the startup-only results. This is evidence that the representation of the startup audio affects this renderer. Its internal buffering algorithm remains unknown.
- **Quiet passages.** A sparse one-unit, opposite-polarity impulse in each channel reduced the digital keepalive from −82.07 to −114.11 dBFS RMS. It had zero DC and cancelled when averaged to mono. Playback resumed after the extended silent interval. A second test retained the normal keepalive at startup and sent exact digital zero during live silence. All eight WAV16 pulses arrived across an added 20-second gap. This measures the generated signal and speaker continuity, not an audible improvement. Silence treatments remain experimental.

## Physical measurements

“Trim / cushion” is the requested startup trim and sender queue in milliseconds. “Gap” is extra silence inserted between pulses four and five, in seconds. Runs used eight unevenly spaced pulses from a generated stereo 24-bit WAV file. Capture was restricted to that player. The meter reported tone timestamps without storing microphone audio. Delays run from the arrival of a capture block to acoustic detection. The detector uses roughly 10 ms windows. Medians in incomplete rows cover only matched pulses and cannot qualify a setting for release.

| Series | Format | Sender | Trim / cushion | Gap | Matched | Median (ms) | Outcome |
|---|---|---|---:|---:|---:|---:|---|
| Exploration | wav16 | standard | 400 / 40 | 0 | 8/8 | 162.7 | complete |
| Exploration | wav24 | standard | 350 / 40 | 0 | 8/8 | 180.7 | complete |
| Exploration | l24 | standard | 350 / 40 | 0 | 0/8 | — | rejected |
| Exploration | wav16 | sparse keepalive | 400 / 40 | 16 | 8/8 | 178.7 | complete |
| Exploration | wav16 | ramp | 425 / 40 | 0 | 7/8 | 162.1 | incomplete |
| Exploration | wav16 | pull | 400 / 20 | 0 | 8/8 | 164.2 | complete |
| Exploration | wav16 | ramp | 450 / 20 | 0 | 0/8 | — | incomplete |
| Exploration | flac-pad | standard | 350 / 40 | 0 | 8/8 | 3359.6 | complete |
| Exploration | wav16 | pull | 400 / 20 | 16 | 8/8 | 161.4 | complete |
| Exploration | wav24 | standard | 400 / 40 | 0 | 4/8 | — | incomplete |
| Exploration | wav16 | standard | 400 / 20 | 0 | 8/8 | 162.7 | complete |
| Exploration | wav16 | standard | 425 / 40 | 0 | 5/8 | 164.4 | incomplete |
| Exploration | wav24 | standard | 400 / 20 | 0 | 2/8 | — | incomplete |
| Exploration | wav24 | standard | 425 / 20 | 0 | 6/8 | 346.2 | incomplete |
| Exploration | wav24 | standard | 400 / 20 | 12 | 2/8 | — | incomplete |
| Exploration | flac24 | standard | 350 / 40 | 0 | 8/8 | 3343.8 | complete |
| Exploration | flac-preroll | standard | 350 / 40 | 0 | 8/8 | 582 | complete |
| Exploration | flac-both | standard | 350 / 40 | 0 | 8/8 | 587.6 | complete |
| Exploration | wav16 | standard | 400 / 40 | 0 | 8/8 | 170.9 | complete |
| Release check | wav24 | standard | 350 / 40 | 0 | 8/8 | 176.9 | complete |
| Release check | wav16 | digital silence | 400 / 40 | 20 | 8/8 | 175.1 | complete |
| Release check | wav24 | standard | 350 / 80 | 0 | 8/8 | 212.7 | complete |
| Release check | flac-preroll | standard | 350 / 40 | 0 | 8/8 | 597.5 | complete |
| Release check | flac-fixed | standard | 350 / 40 | 0 | 8/8 | 586.8 | complete |
| Release check | wav24 | digital silence | 350 / 40 | 12 | 8/8 | 185.2 | complete |
| Release check | wav24 | standard | 350 / 40 | 0 | 8/8 | 162.4 | incomplete |

The release checks used the Python runtime, capture helper and engine extracted from the release ZIP. The harness supplied a test-player restriction, capture timestamps and the reported buffer settings. The added capture check detected nonzero low-order bits before encoding. Separate HTTP and codec tests verified the low-order bits at a decoder. All 16,777,216 signed 24-bit codes passed through the production converter exactly in an exhaustive digital test (`python3 experiments/fidelity.py --check-24bit-grid`). The acoustic meter cannot resolve those bits. The “digital silence” and FLAC manipulations in the release-check series were test adapters around that engine. The menu exposes WAV formats only.

[Individual pulse delays and stream statistics](transport-results.json)

## Reproduce

Follow the [acoustic setup](README.md#repeat-the-speaker-measurement), then add the options for the trial:

- `--format wav24 --trim-ms 350 --cushion-ms 40` exercises the product's 24-bit encoder.
- `--pacing pull --trim-ms 400 --cushion-ms 20` and `--pacing ramp --trim-ms 425 --cushion-ms 40` exercise the two WAV16 schedulers.
- `--quiet --quiet-gap 16` uses sparse filler. `--live-zero --quiet-gap 20` keeps the standard startup filler and sends digital zero during live silence.
- `--format flac24` is the FLAC control. `flac-pad` adds metadata only, `flac-preroll` uses full-width frames for the startup audio, `flac-both` combines the two, and `flac-fixed` uses full-width frames for the first 40 seconds. These require libFLAC on the experiment host.

To measure the sparse signal offline, run `python3 experiments/quiet.py`. The app and its users do not need the FLAC experiment dependencies.
