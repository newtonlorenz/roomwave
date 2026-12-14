# Roomwave user guide

## Install

1. Download the Apple silicon ZIP from [Releases](https://github.com/newtonlorenz/roomwave/releases): choose 0.4.1 for basic playback or 0.8.0 to try the newer controls and buffering. Intel Macs need to [build from source](../README.md#build-it-yourself). To check the download, put its companion checksum in the same folder and run `shasum -a 256 -c Roomwave-*.zip.sha256`.
2. Unzip and move **Roomwave.app** to your personal Applications folder (`~/Applications`). Open it from Finder. The release includes the audio helper and Python runtime. It requires macOS 14.2 or later.
3. Choose the speaker icon in the menu bar, select a room and click **Connect**. Connecting replaces the room’s current source. macOS may request Local Network and System Audio Recording access. If capture is denied, review Privacy & Security in System Settings, quit Roomwave and open it again.
4. In 0.5.0 and later, adjust volume with the Mac’s usual controls. The menu’s **Volume** slider sets the room’s absolute level. **Disconnect** releases the capture tap and restores local output.

## Mac volume and background operation

In Spotify’s device picker, choose your Mac as the playback device. Leave your usual local output selected in macOS Sound and choose the Sonos room in Roomwave. If Spotify Connect is playing directly on a Sonos speaker, use Spotify or Sonos to adjust that session.

Once connected, a change in the Mac’s output volume raises or lowers the selected room’s level by the same number of percentage points. The adjustment happens on the speaker and leaves the streamed PCM samples untouched. The levels can start at different positions. Connecting and switching Mac audio devices preserve the room’s current level. The mute key follows the Mac output’s mute state when that device exposes a separate mute control. On HDMI and other outputs without a system volume control, use Roomwave’s slider. It also lets you set the room’s level when the Mac slider reaches an end. Turn off **Use Mac volume controls** in the Roomwave menu to unlink them.

**Open at login** opens Roomwave in your macOS session. Also turn on **Connect to saved room on launch** to connect to the selected room each time Roomwave starts. Roomwave connects when the room is idle or is still on its previous Roomwave stream. If the network or speaker is temporarily unavailable, it tries again after 2, 5, 12 and 30 seconds. A room with another source or a paused stream is left alone. Selecting a different room clears the automatic connection preference.

Use the menu bar for room selection, status, disconnect and audio settings.

In the 0.9.2 source build (build 13), a crossed-out speaker and **Muted** in the menu bar mean the Sonos room itself is muted. A positive volume percentage can still be silent. Open Roomwave to see the room name, lower the slider if needed, then choose **Unmute Sonos**. Roomwave checks the speaker every two seconds, even with **Use Mac volume controls** off. Connecting preserves the speaker’s mute setting. Mac volume and mute work after connection. Audio capture and streaming run only while connected, under the signed-in user.

Roomwave is built for background listening. Current wake and connection recovery is bounded. An individual 48 kHz stereo WAV24 stream has a roughly 4 hour 8 minute RIFF length limit, and 16-bit streams reach theirs after roughly 6 hours 13 minutes. The bridge can reconnect when playback ends, with an audible gap and possible fallback to 16-bit. Continuous multi-hour playback, physical wake and unattended recovery are still unverified.

The downloadable build uses local ad-hoc code signatures. Gatekeeper may require approval through Privacy & Security. You can also build from source. There is no Developer ID signature or Apple notarisation for this release.

## Audio and buffering

Set the default output device to 48,000 Hz stereo in Audio MIDI Setup. Roomwave requests native floating-point audio from Core Audio and converts it directly to the chosen PCM depth without resampling. During warm-up it sends a very quiet keepalive and drains part of the speaker’s startup buffer before switching to live audio. The speaker still controls its playback clock and part of the delay.

**Audio format → Higher resolution (24-bit WAV, experimental)** keeps eight additional sample bits on the wire when the source supplies them. The choice is saved for the selected room. Roomwave defaults to 16-bit WAV and can return to it during recovery. The menu shows the format after connection. Playback has been confirmed acoustically on one Sonos One pair. Internal speaker processing precision and compatibility with other models remain unverified.

On a new room **Adaptive** starts with 350 ms of startup trim and an 80 ms Mac buffer. After a disruption it can reconnect more conservatively. In 0.9.0 the app saves Adaptive trim separately for each room and audio format after 30 seconds on a connection that has carried audio without recovery. Older saved values remain available until replaced. **Conservative** keeps the speaker's full startup buffer and starts with a 120 ms Mac buffer.

The two experimental modes in 0.7.0 use the selected room's saved Adaptive trim when available. They used to override it with a fixed, more aggressive value. A room with no saved trim starts at 350 ms. Trim is how much startup audio Roomwave tries to drain from the speaker, in milliseconds.

- **Lower latency (experimental)** halves the initial Mac buffer to 40 ms. If capture arrives late, the sender can wait up to 60 ms for the real samples and briefly catch up at up to twice normal speed. A longer starvation triggers bounded recovery.
- **Minimum delay (experimental)** sends each 5 ms chunk as it arrives with no deliberate Mac buffer. This leaves less protection against jitter. Choose it only for a room where you have checked continuity with music.

Select a mode while disconnected. If music breaks up, return to **Adaptive**. A speaker can have audible gaps while the Mac reports clean writes. The app no longer tightens speaker buffering solely because the Mac sender has gone two minutes without an error.

### Adaptive music in the 0.9.0 source build

Disconnect, select the room and choose **Audio format → Higher resolution (24-bit WAV, experimental)**. Choose **Buffering → Adaptive music (24-bit WAV)** and connect. The setting follows that room on manual connection and at login. Selecting 16-bit WAV clears it.

Adaptive music uses 300 ms of startup trim even if an earlier Adaptive session saved a lower figure. It sends 480 stereo frames per write at 48 kHz. The Mac starts with a 30 ms buffer target and can increase it to 70 ms when capture runs late. It holds the extra reserve for 1.5 seconds and gradually releases it. The menu shows the current target and trim. Neither figure measures speaker delay.

The first protected retry keeps 24-bit WAV with a larger 80 ms Mac buffer and 225 ms trim. Subsequent recovery attempts use Adaptive 16-bit WAV within the same retry limit. If playback breaks up, disconnect and select **Adaptive**. [What we measured](verification.md#090-adaptive-music)

### Shorter speaker buffer in 0.9.1

With **Adaptive music** selected and Roomwave disconnected, tick **Buffering → Shorter speaker buffer**. Reconnect and check the menu for **345 ms trim**. The Mac starts with a 40 ms target and can increase it to 80 ms if capture arrives late. The speaker starts with less queued audio. The format, 10 ms writes and protected retry stay the same.

The choice applies only to Adaptive music in the selected room, including at login. To return to the original 300 ms trim, disconnect and untick **Shorter speaker buffer**. Choosing 16-bit WAV also clears it for that room. [Comparison with the original setting](verification.md#091-shorter-speaker-buffer)

### Quick start in 0.9.2

Disconnect, choose **Adaptive music (24-bit WAV)** and enable **Shorter speaker buffer**. Tick **Buffering → Quick start (experimental)** and reconnect. The menu shows **Quick start** and **360 ms trim** while the faster connection is active.

The sender spends about 0.9 seconds less time warming up. It starts with the latest two 10 ms blocks and builds the normal 40 ms Mac buffer during the first 40 live writes. Each write still carries 480 stereo frames. The 360 ms figure describes the total startup trim. To check delay at your listening position, use the microphone measurement below.

Quick start is saved for this room, including connections at login. To return to the 0.9.1 timing, disconnect and untick **Quick start (experimental)**. Turning off **Shorter speaker buffer** or choosing 16-bit audio also clears Quick start for this room. The automatic retry keeps its larger buffer. [Test results and limitations](verification.md#092-quick-start)

### Try the 355 ms listening setting

Disconnect Roomwave, select the room, and choose **Audio format → Higher resolution (24-bit WAV, experimental)**. Under **Buffering**, select **355 ms listening trial (24-bit WAV)**, then choose **Connect**. The app remembers the trial for manual connections to that room and yields if another source owns it. Selecting 16-bit audio clears the trial. Login and recovery use Adaptive buffering.

The setting keeps the 80 ms Mac buffer and sends 10 ms chunks. It requests 355 ms of speaker startup trim. In tests on one Sonos One pair, matched tone onsets averaged 129–135 ms from the socket write to the microphone over three connections with the stronger synthetic programme. The long run and reconnect both had brief tone dips. Return to Adaptive if you hear breakup. [Trial results](../experiments/music-trim.md)

## Read the latency while music plays

Open Roomwave’s menu while connected. **Mac sender delay** shows the average over the last five seconds, from a complete block reaching the bridge to the Mac finishing its socket write. It includes local buffering and conversion. Warm-up, substituted filler and blocks from previous connections are excluded. The LAN and the speaker add further delay.

For the delay you actually hear, play music on your Mac and choose **Measure speaker delay with microphone…**. Allow microphone access if macOS asks and use a microphone that can hear the selected room. Playback continues during the roughly nine-second check. The app matches changes in the music at capture against changes heard by the microphone. It reports the average of at least three consistent passages, rounded to the nearest 5 ms. The result includes the acoustic path to the microphone and stays in the menu until the stream changes or you measure again. Silence, repetitive music, a distant mic or other audio in the room can give an inconclusive result. Try a passage with clear changes in rhythm or dynamics.

The microphone is used only for the requested check. Roomwave analyses short-lived level changes locally and discards the samples. No recording is saved or sent to a service.

## Connection recovery

A transient failure can trigger three new connection attempts after 2, 5 and 12 seconds. Wake recovery applies only to a previously requested session. Disconnect cancels pending recovery. A grouped room, identity change or competing source stops recovery. If retries run out, select Connect again when the room is available.

## Network and privacy

Use a trusted, directly attached IPv4 LAN with SSDP multicast enabled and Sonos local UPnP control available. Guest Wi-Fi isolation, routed VLANs, VPN-only paths and blocked multicast can prevent discovery. Both the Mac and the speaker need to accept local connections. IPv6-only networks are unsupported.

Roomwave discovers room coordinators, checks speaker identity and validates the room topology before control operations and repeatedly during playback. A second visible room is refused even when it has the same name. Invisible bonded members must match the coordinator’s explicit channel map. The bridge never groups or ungroups speakers.

The stream listens on the selected LAN interface, accepts the selected coordinator’s address and requires a fresh random URL. The speaker fetches WAV over plain HTTP. If checks stop succeeding, the stream’s authorisation expires within 1.5 seconds. Audio already fetched by a speaker can still play, including during a group change. The local network and speaker must be trusted.

Room selection and buffer preferences stay in macOS user preferences. The service uses a per-user lock and a short-lived session record to recognise its stream during recovery. The app has no cloud service or remote telemetry. Manual disconnect stops the bridge’s stream. Previous music must be resumed in Sonos.

## Uninstall

Turn off **Open at login** if enabled, choose **Quit Roomwave**, then move Roomwave.app to the Bin. To erase local preferences, run `defaults delete io.github.newtonlorenz.roomwave` after quitting. In Finder, use Go to Folder to open `~/Library/Application Support` and move the Roomwave folder to the Bin. The app installs no system driver or privileged helper.
