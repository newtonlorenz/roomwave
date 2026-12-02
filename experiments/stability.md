# Can 24-bit stereo hold 118 ms?

A bonded Sonos One pair reached **118.7 ms** from Mac capture to microphone, with **32/32** tone onsets matched. Within-tone checks flagged dips in **11** of those tones. Longer runs also missed onsets. The 375 ms startup trim stays experimental. Roomwave 0.4.1 uses 350 ms of trim in its 24-bit Minimum delay setting.

## Playback results

Across 21 connections we scheduled 520 tones. Five ordinary two-stage 375 ms stereo runs matched 166 of 168 onsets, with 82 tones passing continuity. Their medians ranged from 118.7 to 131.0 ms. The released Minimum delay setting also varied, with 71 of 104 tones passing continuity in five connections. The two Conservative runs passed all 32.

Every row below represents a new connection on the same Mac Studio and stereo pair at the same room volume. Each tone was 100 ms. “Continuous” means that the microphone detected the onset and the tone passed the existing 5 ms window test. A median uses matched onsets only. “Trim” is the amount of startup buffering the sender tries to remove.

| Startup and transport | Trim | Median | Onsets matched | Continuous tones |
|---|---:|---:|---:|---:|
| Released Minimum delay, first control | 350 ms | 145.4 ms | 12/16 | 4/16 |
| Earlier two-stage schedule, first repeat | 375 ms | 130.1 ms | 32/32 | 8/32 |
| Two-stage, stereo programme between tones | 375 ms | 118.7 ms | 32/32 | 21/32 |
| Two-stage, longer programme | 375 ms | 124.7 ms | 63/64 | 35/64 |
| Same longer programme, macOS responsive audiovisual service | 375 ms | 119.0 ms | 61/64 | 20/64 |
| 5 ms sender lead and deeper trim | 380 ms | 110.4 ms | 13/16 | 3/16 |
| Gradual buffer drain over 2.5 seconds | 375 ms | 124.8 ms | 24/24 | 9/24 |
| Released Minimum delay, 32-tone repeat | 350 ms | 134.8 ms | 32/32 | 31/32 |
| Conservative reference, two starts | 0 ms | 612.3 / 614.3 ms | 32/32 | 32/32 |

The responsive audiovisual experiment applied a service hint only to the Mac's outgoing room stream. The socket confirmed the setting. The two 64-tone trials provide one comparison. Network treatment further along the path was unmeasured. [Apple socket service definitions](https://github.com/apple/darwin-xnu/blob/main/bsd/sys/socket.h)

Single-channel calibration at 375 ms trim yielded 121.3 ms and 11/16 continuous tones on the left, then 142.3 ms and 4/16 on the right. The underlying programme remained stereo. These were successive connections observed by one microphone, so the difference also includes startup and room variability.

## Following the samples

The synthetic source included real low-bit detail at 48 kHz on both channels. The optional programme starts with five seconds of silence followed by a quiet stereo signal that peaks near −52.5 dBFS. In both 64-tone trials, every completed live HTTP payload matched a contiguous span of the Mac’s converted 24-bit capture. The sender reported zero dropped blocks, underruns or reconnects. A successful write measures the Mac’s side of the socket. An additional comparison started at the original generated WAV, before the Mac audio mixer. The marker landmarks did not establish a unique, independently corroborated alignment, including in two fresh 24-tone runs. Byte identity across that earlier stage, speaker decoding and internal processing precision remain unverified.

The optional microphone envelope check stores narrow-band power features and writes only timing and classification data. A second version moved the background check further away from the test tone to allow for reflections. Both versions returned many inconclusive results, including on the Conservative reference. The continuity column uses the original detector throughout. Microphone flags describe the observed sound at one position. They cannot by themselves locate a dip in the renderer, room or microphone.

[All trial counts, settings, sender statistics and comparison outcomes](stability-results.json) · [Earlier startup measurements and detector criteria](startup.md)

## Repeat a comparison

Build and authorise the microphone meter as described in the [experiment guide](README.md). Select an idle room explicitly. Use the same microphone, speaker volume and test signal for the control and candidate.

```sh
python3 experiments/acoustic.py --room '<chosen room ID>' \
  --tap ~/Applications/Roomwave.app/Contents/Resources/audiotee \
  --meter build/roomwave-meter --format wav24 --microframes --trim-ms 375 \
  --programme-bed --wire-timing --source-pcm --envelope-audit --pulse-sets 8
```

For the released control, replace `--microframes --trim-ms 375` with `--product-profile immediate`. Add `--responsive-av` to test the per-socket service hint. The other sender candidates use `--dejitter-ms 5` or `--warmup gradual`. The trials tap only the generated calibration player, use the normal room identity and grouping checks, and retain no microphone recording.
