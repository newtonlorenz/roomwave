# Roomwave verification history

## 0.9.2 Quick start

On one bonded Sonos One pair, the 360 ms Quick start setting averaged **156.1 ms from capture to microphone** across two fresh connections. The 0.9.1 shorter buffer averaged 198.2 ms in the same comparison. The difference was about 42 ms. The same 0.9.1 setting averaged 218 ms in an earlier session, so room conditions and connection timing matter.

| Connection | HTTP stream to live | Mean write to mic | Mean capture to mic | Matched sweeps |
|---|---:|---:|---:|---:|
| 0.9.1, 345 ms trim | 2.947 s | 165.0 ms | 198.2 ms | 8/8 |
| 370 ms trial | 2.052 s | 128.3 ms | 160.2 ms | 7/8 |
| 370 ms reconnect | 2.054 s | 119.6 ms | 158.8 ms | 8/8 |
| Quick start, 360 ms trim | 2.043 s | 119.4 ms | 153.2 ms | 8/8 |
| Quick start reconnect | 2.045 s | 128.3 ms | 159.1 ms | 8/8 |

These are short acoustic tests of the timing schedules on the same pair at the same volume, using the same synthetic stereo music, microphone and 48 kHz WAV24 transport. The startup column runs from the beginning of WAV delivery to the transition to live capture. Discovery, connection setup and the subsequent time to audible sound are excluded. The other columns average matched onsets. Timing starts when a complete capture block reaches the bridge or when the corresponding socket write finishes.

The 370 ms trial missed a marker and offered no clear timing advantage. The two 360 ms runs matched all 16 onsets. The microphone could not resolve the music pattern reliably between markers in this comparison, including the control. Sweep detection also leaves within-marker continuity unverified. These tests establish timing on this setup. Listening quality over a long Spotify session remains open.

### Keeping the reserve

The previous startup sent 260 quiet blocks. Quick start sends 170, spreading 340 ms of trim over the warm-up. It starts live playback with the two newest 10 ms capture blocks. For the next 40 intervals it adds half a millisecond to the nominal send schedule. This builds the reserve back to 40 ms and brings total trim to 360 ms without changing any live samples. A deterministic test checks all transition timestamps, the reserve and the order of every numbered live block.

All five acoustic runs reported zero sender drops and underruns. Completed writes matched the converted capture under the idle keepalive policy. A separate one-minute loopback test delayed capture by 100 ms once a second. All 2,880,000 live stereo frames matched the original samples in order. [How to repeat the checks](../experiments/README.md#adaptive-music)

Two muted connections using the installed 0.9.2 engine sent 6,820 and 4,303 live blocks with zero sender drops or underruns. On reconnect, hashes matched all 1,924,800 programme frames from converted 24-bit capture through completed Mac writes. The remaining 140,640 frames carried the usual keepalive during digital silence. These checks cover the sender only.

## 0.9.1 shorter speaker buffer

On the same bonded Sonos One pair, moving some buffering to the Mac saved about **34 ms** from capture to microphone. The Mac held audio for about 10 ms longer before writing it. Delay after the write fell by roughly 44 ms. Only one speaker reported an Ethernet link.

| Connection | Trim / Mac target | Capture to write | Write to mic | Capture to mic | Matched |
|---|---:|---:|---:|---:|---:|
| Adaptive music | 300 / 30 ms | 27.7 ms | 224.7 ms | 252.3 ms | 8/8 |
| Shorter buffer | 345 / 40 ms | 31.8 ms | 182.8 ms | 214.6 ms | 8/8 |
| Shorter buffer, reconnected | 345 / 40 ms | 44.4 ms | 177.5 ms | 221.9 ms | 8/8 |

These are means from three short, consecutive tests with the same microphone, speaker volume and synthetic stereo programme. All used 48 kHz WAV24 and 10 ms writes. All matched the converted capture under the idle keepalive policy. The three-band meter found no deep dips in 5.29 seconds between sweeps per run, or 10.58 seconds across the two shorter-buffer runs. The sweeps measure onset timing only. Within-sweep continuity, long music sessions and Spotify listening remain unverified.

This comparison tested the buffer settings before the final late-input handling changes. The longest interval between writes in the three runs was 16.2 ms. Separate tests exercised delayed capture and the updated deadlines.

### Late audio

An early version stopped during repeated synthetic 100 ms capture stalls on a busy Mac. A single fixed deadline could reject queued audio after a late timer wake. The shorter setting now checks two limits before releasing each block. It allows up to 100 ms since the previous completed write and up to 120 ms of slip against the original block schedule, whichever expires first. These are limits on waiting for input. They exclude the time a subsequent socket write may take. A missed deadline ends that stream so the app can check ownership before retrying.

On loopback the revised sender delivered all 2,880,000 stereo frames in a minute of synthetic music with a 100 ms capture stall every second. All samples matched, with zero substituted or dropped blocks. The earlier version also passed one repeat, so the test alone cannot establish reliability under every load. A separate 170 ms stall forced a stop after 188 ordered blocks. The GUI tests exercised the protected 24-bit retry and the subsequent 16-bit fallback with simulated room and audio helpers.

The installed engine repeated the one-minute sample check successfully. Two muted connections from the installed bundle to the stereo pair sent 9,236 and 3,332 live blocks. The first recorded 29 late input waits, with up to 25 ms added to the buffer target at the observed reporting intervals. Both held one stream through an extra header request and reported zero sender drops and underruns. Muted runs cannot establish audible continuity.

[Repeat the acoustic and sample checks](../experiments/README.md#adaptive-music)

## 0.9.0 Adaptive music

The test room had **zero speaker trim** saved. We compared its saved Adaptive settings with Adaptive music on the same Mac Studio and bonded Sonos One pair. Both senders included the fix for repeated WAV header requests. The comparison used 48 kHz stereo WAV24, 10 ms writes, a synthetic music programme and eight frequency sweeps per connection. Only one of the two speakers reported an Ethernet link.

| Connection | Startup trim | Mac target | Matched sweeps | Mean capture to mic | Mean socket write to mic |
|---|---:|---:|---:|---:|---:|
| Saved Adaptive settings | 0 ms | 80 ms | 8/8 | 599.5 ms | 524.9 ms |
| Adaptive music | 300 ms | 30 ms | 7/8 | 247.0 ms | 221.9 ms |
| Adaptive music, fresh connection | 300 ms | 30 ms | 8/8 | 247.5 ms | 215.7 ms |

These are averages of matched onsets. Most of the reduction came after the socket write. The control used an unusually conservative saved setting, so the difference applies to that case. All three senders reported zero drops and underruns. One onset was missing and the microphone could not resolve continuity between markers. None of the runs establishes clean Spotify playback, long-term stability or a new minimum delay. A separate 350 ms trim trial with the 30 ms target exhausted the available reserve and stopped.

### Sender and reconnect checks

A loopback receiver compared 60 seconds of indexed stereo music with the original 24-bit samples. The test replayed capture timing with and without 22 delayed deliveries of 25, 50 or 70 ms. Delivery delay here starts at the nominal completion of a block and ends when the local HTTP client reads it. It excludes the speaker.

| Capture cadence | Saved settings, median | Adaptive music, median | Underruns, saved / music |
|---|---:|---:|---:|
| Recorded cadence | 78.78 ms | 19.91 ms | 0 / 0 |
| With extra stalls | 79.78 ms | 58.41 ms | 4 / 0 |

All 2,880,000 stereo frames per Adaptive music run matched the original samples in order. With stalls, the longest observed gap between received blocks was 56.35 ms. The speaker still needs enough audio buffered to cover that gap.

During testing, the player sometimes requested the WAV header again before asking for the next byte. The previous sender restarted its clock. A regression test now covers the extra request during warm-up as well as live playback. Socket tests exercise precise byte offsets, a bounded replay window and revocation. The physical checks observed header requests. The ability to continue a ranged request was verified on loopback.

The repeatable loopback test below uses a regular source clock and a 70 ms capture stall every second. All 2,880,000 frames matched over 60 seconds with zero drops or underruns. This is a separate trial from the recorded cadence comparison above.

After installation, two muted connections to the same pair used the bundled capture helper and bridge with a synthetic music player. The first sent 12,218 live blocks and the second sent 3,734. Both handled one extra header request without restarting and reported zero drops and underruns. These tests cover the sender and a fresh connection. They do not measure audible output.

[Repeat the loopback stress test and acoustic measurements](../experiments/README.md#adaptive-music)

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
