# Sending audio as soon as the Mac captures it

Roomwave’s Minimum delay mode sends 240 stereo frames at a time. At 48 kHz that is 5 ms of audio. The Mac writes each chunk when the capture helper delivers it, including digital silence. It keeps the original startup keepalive and uses a separate startup trim for each bit depth. It does not build a deliberate live reservoir. The LAN, Sonos playback clock and acoustic path still contribute to the delay you hear.

## Speaker measurements

A Mac Studio sent a generated 24-bit stereo file to one Sonos One stereo pair. Each group of eight 1,373 Hz pulses had uneven spacing. Local playback of the test process was muted. We timed each pulse at native block arrival, after the socket write, and at a microphone beside the speakers. The microphone reported detections and did not store room audio. Network-write time marks when the Mac finished the call, before delivery to the speaker. Capture timestamps use 5 or 10 ms chunks depending on the sender. The microphone detector uses roughly 10 ms windows.

| Build / test | Format | Mode | Trim (ms) | Extra silence (s) | Pulses matched | Median capture to mic (ms) | Median capture to write (ms) | Outcome |
|---|---|---|---:|---:|---:|---:|---:|---|
| Release candidate | WAV16 | Lower latency | 400 | 0 | 16/16 | 166.5 | 40.3 | one sender underrun |
| Release candidate | WAV16 | Minimum delay | 375 | 0 | 32/32 | 143.2 | 0.5 | complete |
| Release candidate | WAV24 | Minimum delay | 350 | 0 | 32/32 | 140.1 | 0.5 | complete |
| Release candidate | WAV24 | Lower latency | 350 | 0 | 16/16 | 175.9 | 37.1 | complete |
| Release candidate | WAV24 | Minimum delay | 350 | 12 | 8/8 | 138.6 | 0.6 | complete |
| Release candidate | WAV16 | Minimum delay | 375 | 8 | 8/8 | 144.9 | 0.5 | complete |
| Final archive | WAV24 | Minimum delay | 350 | 0 | 8/8 | 137.2 | 0.3 | complete |
| Final archive | WAV16 | Minimum delay | 375 | 0 | 7/8 | 154.2 | — | 8 heard, 7 matched |
| Trim comparison | WAV16 | 5 ms arrival | 350 | 0 | 32/32 | 170.2 | 0.2 | complete |
| Trim comparison | WAV16 | Minimum delay | 375 | 0 | 32/32 | 140.7 | 0.2 | complete |
| Trim comparison | WAV16 | 5 ms arrival | 350 | 8 | 16/16 | 168.2 | 0.2 | complete |

On the longer 24-bit run the median time from capture to the socket write fell from 37.1 ms to 0.5 ms. The corresponding write-to-microphone medians were 138.1 and 139.6 ms. On this setup most remaining delay was downstream of the Mac’s socket write. On the final archive, one short 16-bit run detected eight tones and matched seven within the timing window. The longer follow-up at the same 375 ms trim matched all 32 at 140.7 ms. At 350 ms trim, the same arrival sender matched 32/32 at 170.2 ms. We retained the faster 375 ms setting as a per-room opt-in.

A complete run required every pulse to match, one live start, zero sender drops or underruns and no retry. The individual delays and failed trials are available in the [measurement data](minimum-delay-results.json). The trials cover one room, one Mac and short sessions. A full music session or a different speaker may behave differently.

## Quiet passages and sample precision

A second test used a fresh, process-muted native capture of a generated 4.32-second stereo programme. Two localhost HTTP receivers decoded WAV16 and WAV24 from the same native input. The programme included independent left and right signals, fades and stereo sections from −6 to −102 dBFS peak. Comparing decoded samples with the actual capture avoids mistaking playback-clock drift for a conversion error. Both outputs matched independent quantisation across all 207,360 stereo frames. Both streams sent 1,624 blocks with zero drops or underruns.

| Programme peak | WAV16 RMS conversion error | WAV24 RMS conversion error |
|---:|---:|---:|
| −6 dBFS | −101.13 dBFS | −149.02 dBFS |
| −36 dBFS | −101.09 dBFS | −149.27 dBFS |
| −72 dBFS | −101.10 dBFS | −149.26 dBFS |
| −90 dBFS | −101.83 dBFS | −149.27 dBFS |
| −102 dBFS | −112.36 dBFS | −149.27 dBFS |

The previous paced 16-bit sender inserted its idle keepalive when an entire 10 ms block of quiet programme rounded to zero. At −102 dBFS peak, only 13.01% of its samples matched independent rounding. The fixed sender recognises idle from the original floating-point capture. At that same level, 100% of samples matched, and the error relative to the generated file fell from −82.16 to −112.01 dBFS RMS. The 24-bit stream retained detail that rounds away at 16 bits. The error in that stream was 37.16 dB below the native signal at the lowest test level. These figures describe the audio sent by the Mac. The speaker’s internal precision and the audibility of these differences remain unmeasured.

## Other experiments

* **More aggressive startup trim.** The 16-bit arrival sender at 400 ms trim produced a 116.7 ms median among five matched pulses in an eight-pulse trial. The released profile uses 375 ms. A single 24-bit trial at 375 ms trim reached 122.9 ms with all eight pulses. Its repeat could not start because the room still held a stopped trial source. The 24-bit profile uses 350 ms.
* **Different containers and sample formats.** At 350 ms trim and a 40 ms cushion, uncompressed AIFF16 measured 218.8 ms and 32-bit integer WAV measured 163.1 ms (eight pulses each). AIFF24 was interrupted and floating-point WAV failed to sustain a stream. Independent decoder tests verified the generated files. The 32-bit integer trial establishes physical playback of the pulses. The amount of precision reproduced by the speaker is unknown.
* **A 10 ms reserve.** We also paced 5 ms writes with two fresh chunks held in reserve. The receiver stopped before a complete acoustic measurement at both depths, even though the sender preserved sample order in local tests. This variant stays in the experiment harness.
* **16-bit noise shaping.** On a −100 dBFS coherent sine, nearest rounding produced silence. First-order noise shaping recovered the tone at −100.03 dBFS. Compared with conventional triangular dither, it reduced 20 Hz–8 kHz error by 5.51 dB while raising total error by 1.21 dB. It remains an offline experiment. The shipped 24-bit option preserves extra precision without applying the noise shaper.

## Reproduce the measurements

Follow the [acoustic setup](README.md#repeat-the-speaker-measurement) on an explicitly selected idle room. To exercise a product mode use `--format wav24 --product-profile immediate --wire-timing --pulse-sets 4`. Change the format to `wav16` or the profile to `fast` to compare. `--quiet-gap 12` inserts a longer pause between pulses four and five. The acoustic script rejects combinations beyond the detector’s recording window. For the buffered 5 ms experiment, use `--format wav24 --microframes --frame-reserve-ms 10 --trim-ms 350 --wire-timing`.

`python3 experiments/shaping.py` runs the offline noise-shaping sweep. `python3 experiments/signal_probe.py --tap /path/to/audiotee` runs the muted localhost fidelity check on a Mac with System Audio Recording permission. The fidelity probe uses NumPy in the experiment environment. The app has no NumPy, FLAC or FFmpeg dependency. Keep the system output at 48 kHz stereo for all comparisons.
