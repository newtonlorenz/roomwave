# How much speaker buffering can a stereo pair give up?

On a Mac Studio and a bonded Sonos One pair, **355 ms of startup trim was the best candidate for a listening trial**. The number describes how much startup audio the sender tries to drain from the speaker. Downstream delay is the measured time from the Mac finishing a socket write containing a timing tone to a microphone hearing that tone. It includes the LAN, speaker buffering and processing, and the acoustic and microphone paths.

## Three fresh connections at 355 ms

Each connection carried the same synthetic stereo programme as uncompressed 48 kHz WAV24. The Mac used 10 ms writes and an 80 ms buffer. In this series the music between timing tones was 6.718 dB stronger than in the initial screen. Speaker volume stayed at the same setting throughout the sixteen qualification runs.

| Run | Live audio | Mean downstream delay | Continuous tones | Music between tones |
|---|---:|---:|---:|---|
| Initial screen | 24.35 s | 134.6 ms | 16/16 | Zero deep dips in 12.69 s assessed |
| Longer session | 231.09 s | 129.2 ms | 195/200 | Zero deep dips in 182.89 s assessed |
| Reconnect | 60.37 s | 132.5 ms | 46/48 | Inconclusive |

All 264 tone onsets matched downstream across the three runs. Five tones during the longer run had 10–25 ms weak passages. Two on the reconnect had 10–15 ms weak passages. The detector flags an inter-tone music dip when all three monitored frequency bands fall by more than 12 dB for at least 10 ms. Quiet conditions, reflections and microphone placement affect detection. At 225 ms trim some control tones also failed. The acoustic observations alone cannot locate a fault in the speaker.

## Other settings

- At **350 ms**, all 24 tones in the initial screen passed. Across the next 186 seconds, only 139 of 160 passed, followed by 42 of 48 on a fresh connection.
- At **360 ms**, 20 of 24 tones passed the initial screen, with a 129.7 ms mean among matched onsets. At **365 ms**, the initial screen reached 121.5 ms with 20 of 24 passing.
- Across all **16 qualification runs**, the sender counted zero dropped blocks and zero underruns. None of the four settings passed the full acoustic checks across a longer run and a reconnect. The app offers 355 ms for manual listening trials.
- Six earlier comparisons isolated the effect of startup trim. With 10 ms writes, mean downstream delay moved from 260.9–268.0 ms at 225 ms trim to 119.1–121.1 ms at 365–375 ms trim. The 5 ms write experiments passed fewer tone-continuity checks. The measured median TCP round-trip on the 10 ms write runs was 1 ms.

## Reproduce and inspect the results

Use the [acoustic music probe](README.md#check-the-music-between-timing-tones) on an explicitly selected idle room. Each trial uses a new connection. Keep the speaker volume, microphone position, format, write duration and Mac buffer fixed within a series. Compare all matched onsets, within-tone continuity, inter-tone music coverage, and the sender’s drops and underruns. The published means use matched socket-write and microphone onsets. A missing match or inconclusive music check makes a clean-playback claim unwarranted.

[All 16 qualification runs](music-trim-trials.csv) · [Earlier six-run downstream comparison](downstream-comparison.csv)
