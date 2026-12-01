# Faster starts and cheaper lossless conversion

When a room was already resolved, the first audible calibration pip arrived about a second sooner with the shorter 24-bit startup. Median delay during playback was 138.7 ms in the release build.

## Speaker trials

A Mac Studio fed a generated, process-muted 48 kHz stereo WAV to a bonded Sonos One pair. Each programme used irregularly spaced 100 ms tones. Some runs added a quiet interval. We kept the room, volume and microphone position fixed. Nothing recorded microphone audio. Public results contain timings, detection counts and stream statistics. The original source was restored after the sessions.

For time to first sound, 80 ms calibration pips played every 320 ms across the transition to live audio. The first live HTTP pip had to match one microphone detection within 55 ms of the downstream delay measured independently from the main programme in that run. Timing includes capture initialisation and room control after the room has been resolved. Three separate read-only room lookups took 1.83, 1.88 and 1.86 seconds on this LAN. A menu-bar connection also incurs that discovery time. It depends on the phase of the pips, so differences well below 320 ms in this metric should be interpreted cautiously.

The continuity check examines fifteen 5 ms windows in the core of each matched tone. It flags two consecutive weak windows or three weak windows in total. A window is weak if the target tone disappears or its energy falls at least 12 dB below the median strong window in that pulse. Missing microphone coverage or a missing association is unverified. A flagged dip can come from the sender, speaker, room or detection conditions. These measurements do not establish listening quality across an hour of music or every Sonos model.

The release keeps 350 ms of startup trim for 24-bit Minimum delay. It begins draining after 800 ms and hands over to live PCM after 170 warm-up blocks. The previous schedule used 260 blocks and two drain periods. The change removes 900 ms of transmitted warm-up audio. In the first-audible-pip tests the gain was about 960 ms. The two schedules had similar steady playback delay on this pair. Adaptive, Conservative, the older Lower latency mode and 16-bit Minimum delay retain their previous startup behaviour.

| WAV24 schedule and trim | Median playback delay per run (ms) | First pip in connection phase, after discovery (s) | Onsets matched | Tones passing continuity |
|---|---|---|---:|---:|
| standard · 350 ms | 136.1, 141.3, 139.8 | 3.58, 3.59, 3.57 | 48/48 | 47/48 assessed |
| short · 350 ms | 137.9, 140.5 | 2.62, 2.62 | 48/48 | 48/48 assessed |
| short · 360 ms | 130.2, 127.8 | 2.60, 2.60 | 48/48 | 45/48 assessed |
| short · 365 ms | 130.4 | 2.61 | 16/16 | 13/16 assessed |
| paired · 365 ms | 126.7 | 2.92 | 16/16 | 15/16 assessed |
| standard · 370 ms | 130.0 | 3.57 | 16/16 | 15/16 assessed |
| standard · 375 ms | 116.6, 118.0 | —, 3.56 | 47/48 | 16/16 assessed, 32 unverified |

A 375 ms trim reached 118.0 ms with 16/16 continuous pulses after a long quiet gap. In the longer run the microphone detected 32 tones and only 31 met the timing criterion. Pairing those 32 detections chronologically places one at about 199 ms. The 360 ms short schedule reached 127.8–130.2 ms and matched every onset, but the meter flagged dips inside three of the longer run’s tones. A 16 KiB WAV header pad gave 138.1 ms, while the 64 KiB pad failed to sustain the stream. The late-drain 395 ms schedule matched four of eight tones. The shipped schedule prioritises the combination of faster first sound and continuous measured pulses.

### Final ZIP

| Format | Extra quiet interval | Pulses matched and continuous | Median playback delay | First pip, after discovery |
|---|---:|---:|---:|---:|
| WAV24 | 0 s | 32/32 | 138.7 ms | 2.62 s |
| WAV16 | 0 s | 8/8 | 157.5 ms | 3.60 s |
| WAV24 | 8 s | 16/16 | 140.2 ms | 2.62 s |

[Individual pulse delays and complete, incomplete and interrupted trials](startup-results.json)

## CPU and sample integrity

Instead of rounding and packing each sample separately, Roomwave places float32 samples on a binary64 grid whose adjacent values are one output code apart. IEEE nearest-even rounding converts the sample, and the sender gathers two or three low-order bytes for each output sample. The converter handles clipping, infinities and NaNs explicitly. Exhaustive comparison recovered all 65,536 PCM16 codes and all 16,777,216 PCM24 codes exactly. Random float32 bit patterns, subnormals, half steps and their neighbouring values also matched an independent scalar reference.

| Format | 0.4.0 conversion per 5 ms music block | New converter | 0.4.0 live sender CPU | New live sender CPU |
|---|---:|---:|---:|---:|
| WAV16 | 40.19 µs | 16.49 µs | 4.420% of one core | 3.069% |
| WAV24 | 52.14 µs | 15.72 µs | 5.628% of one core | 3.701% |

Both experiments used the bundled arm64 CPython 3.13.18 runtime. The conversion figures are medians from seven paired rounds on precomputed stereo programme blocks. For the live sender we compared three alternating-order pairs per bit depth, each carrying four seconds through the 5 ms capture pipe, conversion, queue and loopback HTTP writer. The worker's CPU clock excludes the synthetic producer, receiver, GUI, native Core Audio tap, room control and startup. Across all twelve runs each decoded payload contained exactly 192,000 stereo frames, matched an independently computed checksum, and recorded zero sender drops and underruns. Median running CPU fell 30.6% for WAV16 and 34.2% for WAV24. These are sender-process measurements on this Mac.

## Reproduction

Follow the [acoustic setup](README.md#repeat-the-speaker-measurement), then use `--format wav24 --microframes --trim-ms 350 --warmup standard --wire-timing --startup-probe --pulse-sets 2` for the previous 24-bit sender. Set `--warmup short`, `paired` or `tail` to compare schedules. Add `--riff-padding 16384` to insert a 16 KiB JUNK payload ahead of the PCM. Use `--product-profile immediate` in place of `--microframes` and the warm-up settings to check the packaged profile. A meter built from this revision reports both onset and pulse continuity. Earlier versions supply onset only.

`python3 experiments/pcm_cpu.py --verify-grid` runs the conversion comparison. `python3 experiments/stream_cpu.py` runs the process-level benchmark on loopback. Run both with the app’s Python binary to reproduce the runtime. Neither CPU benchmark uses a speaker or microphone.
