# Roomwave user guide

## Install

1. Download the ZIP for your Mac’s architecture from [Releases](https://github.com/newtonlorenz/roomwave/releases). To check the download, put its companion checksum in the same folder and run `shasum -a 256 -c Roomwave-*.zip.sha256`.
2. Unzip and move **Roomwave.app** to your personal Applications folder (`~/Applications`). Open it from Finder. The release includes the audio helper and Python runtime. It requires macOS 14.2 or later.
3. Choose the speaker icon in the menu bar, select a room and click **Connect**. Connecting replaces the room’s current source. macOS may request Local Network and System Audio Recording access. If capture is denied, review Privacy & Security in System Settings, quit Roomwave and open it again.
4. In 0.5.0 and later, adjust volume with the Mac’s usual controls. The menu’s **Volume** slider sets the room’s absolute level. **Disconnect** releases the capture tap and restores local output.

## Mac volume and background operation

In Spotify’s device picker, choose your Mac as the playback device. Leave your usual local output selected in macOS Sound and choose the Sonos room in Roomwave. If Spotify Connect is playing directly on a Sonos speaker, use Spotify or Sonos to adjust that session.

Once connected, a change in the Mac’s output volume raises or lowers the selected room’s level by the same number of percentage points. The adjustment happens on the speaker and leaves the streamed PCM samples untouched. The levels can start at different positions. Connecting and switching Mac audio devices preserve the room’s current level. The mute key follows the Mac output’s mute state when that device exposes a separate mute control. On HDMI and other outputs without a system volume control, use Roomwave’s slider. It also lets you set the room’s level when the Mac slider reaches an end. Turn off **Use Mac volume controls** in the Roomwave menu to unlink them.

**Open at login** opens Roomwave in your macOS session. In 0.6.0, also turn on **Connect to saved room on launch** to connect to the selected room each time Roomwave starts. Roomwave connects when the room is idle or is still on its previous Roomwave stream. If the network or speaker is temporarily unavailable, it tries again after 2, 5, 12 and 30 seconds. A room with another source or a paused stream is left alone. Selecting a different room clears the automatic connection preference.

Use the menu bar for room selection, status, disconnect and audio settings. Mac volume and mute work after connection. Audio capture and streaming run only while connected, under the signed-in user.

Roomwave is built for background listening. Current wake and connection recovery is bounded. An individual 48 kHz stereo WAV24 stream has a roughly 4 hour 8 minute RIFF length limit, and 16-bit streams reach theirs after roughly 6 hours 13 minutes. The bridge can reconnect when playback ends, with an audible gap and possible fallback to 16-bit. Continuous multi-hour playback, physical wake and unattended recovery are still unverified.

The downloadable build uses local ad-hoc code signatures. Gatekeeper may require approval through Privacy & Security. You can also build from source. There is no Developer ID signature or Apple notarisation for this release.

## Audio and buffering

Set the default output device to 48,000 Hz stereo in Audio MIDI Setup. Roomwave requests native floating-point audio from Core Audio and converts it directly to the chosen PCM depth without resampling. During warm-up it sends a very quiet keepalive and drains part of the speaker’s startup buffer before switching to live audio. The speaker still controls its playback clock and part of the delay.

**Audio format → Higher resolution (24-bit WAV, experimental)** keeps eight additional sample bits on the wire when the source supplies them. The choice is saved for the selected room. Roomwave uses 16-bit WAV by default and for automatic recovery. The menu shows the format after connection. Playback has been confirmed acoustically on one Sonos One pair. Internal speaker processing precision and compatibility with other models remain unverified.

**Minimum delay (experimental)** sends each 5 ms chunk as it arrives, with no added live queue and exact digital silence during pauses. While disconnected, select a room and choose **Buffering → Minimum delay (experimental)**. Pair it with **Audio format → Higher resolution** for the measured 24-bit setting. The choice is saved for that room. A failed minimum-delay session can recover using adaptive 16-bit playback.

**Lower latency (experimental)** sends 10 ms blocks, starts with a 40 ms local cushion and uses a format-specific trim (400 ms for 16-bit, 350 ms for 24-bit). On instability it steps back to standard buffering. Automatic reconnection also uses adaptive buffering.

**Adaptive** starts with the lab’s 350 ms startup trim and 80 ms local cushion on a new room. Repeated underruns, overflows or transport stalls trigger a more conservative restart. After two clean minutes on a downgraded setting, Roomwave remembers a 25 ms increase in trim for the next connection, up to 350 ms. **Conservative** starts with zero trim and a 120 ms cushion. The trim setting describes how much startup buffering Roomwave tries to remove. It is not a measurement of listening delay.

A transient failure can trigger three new connection attempts after 2, 5 and 12 seconds. Wake recovery applies only to a previously requested session. Disconnect cancels pending recovery. A grouped room, identity change or competing source stops recovery. If retries run out, select Connect again when the room is available.

## Network and privacy

Use a trusted, directly attached IPv4 LAN with SSDP multicast enabled and Sonos local UPnP control available. Guest Wi-Fi isolation, routed VLANs, VPN-only paths and blocked multicast can prevent discovery. Both the Mac and the speaker need to accept local connections. IPv6-only networks are unsupported.

Roomwave discovers room coordinators, checks speaker identity and validates the room topology before control operations and repeatedly during playback. A second visible room is refused even when it has the same name. Invisible bonded members must match the coordinator’s explicit channel map. The bridge never groups or ungroups speakers.

The stream listens on the selected LAN interface, accepts the selected coordinator’s address and requires a fresh random URL. The speaker fetches WAV over plain HTTP. If checks stop succeeding, the stream’s authorisation expires within 1.5 seconds. Audio already fetched by a speaker can still play, including during a group change. The local network and speaker must be trusted.

Room selection and buffer preferences stay in macOS user preferences. The service uses a per-user lock and a short-lived session record to recognise its stream during recovery. The app has no cloud service, telemetry or audio recording. Manual disconnect stops the bridge’s stream. Previous music must be resumed in Sonos.

## Uninstall

Turn off **Open at login** if enabled, choose **Quit Roomwave**, then move Roomwave.app to the Bin. To erase local preferences, run `defaults delete io.github.newtonlorenz.roomwave` after quitting. In Finder, use Go to Folder to open `~/Library/Application Support` and move the Roomwave folder to the Bin. The app installs no system driver or privileged helper.
