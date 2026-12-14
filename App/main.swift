import AppKit
import Darwin
import ServiceManagement

private enum BufferProfile: String, CaseIterable {
    case adaptive, music, stable, fast, immediate, trial355

    var usesAdaptiveRecovery: Bool { self == .fast || self == .immediate || self == .trial355 || self == .music }

    var title: String {
        switch self {
        case .adaptive: return "Adaptive"
        case .music: return "Adaptive music (24-bit WAV)"
        case .stable: return "Conservative"
        case .fast: return "Lower latency (experimental)"
        case .immediate: return "Minimum delay (experimental)"
        case .trial355: return "355 ms listening trial (24-bit WAV)"
        }
    }
}

private enum AudioFormat: String, CaseIterable {
    case standard = "wav16"
    case higherResolution = "wav24"

    var title: String {
        switch self {
        case .standard: return "Standard (16-bit WAV)"
        case .higherResolution: return "Higher resolution (24-bit WAV, experimental)"
        }
    }

    static func preference(for room: String?, in defaults: UserDefaults) -> Self {
        guard let room, let value = defaults.dictionary(forKey: "formatByRoom")?[room] as? String
        else { return .standard }
        return Self(rawValue: value) ?? .standard
    }
}

private struct Room: Decodable {
    let id: String
    let name: String
}

// Launch the exact helper installed with this app. Keep device output out of
// Console, and ignore user Python packages and environment overrides.
private enum Helpers {
    static func process(_ script: String, _ arguments: [String], input: Pipe? = nil) throws -> (Process, Pipe) {
        guard let resources = Bundle.main.resourceURL else { throw CocoaError(.fileNoSuchFile) }
        let bundledPython = resources.appendingPathComponent("python")
        let process = Process()
        process.executableURL = bundledPython
        process.arguments = ["-E", "-s", "-B", "-u",
                             resources.appendingPathComponent("engine/\(script).py").path] + arguments
        var environment = ProcessInfo.processInfo.environment
        environment["ROOMWAVE_PARENT_PID"] = String(ProcessInfo.processInfo.processIdentifier)
        process.environment = environment
        let output = Pipe()
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        process.standardInput = input.map { $0 as Any } ?? FileHandle.nullDevice
        try process.run()
        return (process, output)
    }

    static func rooms(_ arguments: [String], completion: @escaping (Data?) -> Void) {
        DispatchQueue.global(qos: .userInitiated).async {
            var result: Data?
            if let (process, output) = try? process("rooms", arguments) {
                let data = output.fileHandleForReading.readDataToEndOfFile()
                process.waitUntilExit()
                if process.terminationStatus == 0 { result = data }
            }
            let response = result
            DispatchQueue.main.async { completion(response) }
        }
    }
}

private enum LoginReconnect {
    static let roomKey = "connectOnLaunchRoom"

    static func enable(for room: String, in defaults: UserDefaults) throws -> SMAppService.Status {
        let service = SMAppService.mainApp
        if service.status != .enabled && service.status != .requiresApproval {
            try service.register()
        }
        let status = service.status
        guard status == .enabled || status == .requiresApproval else {
            throw CocoaError(.featureUnsupported)
        }
        defaults.set(room, forKey: roomKey)
        return status
    }

    static func configureFromCommandLine() -> Int32 {
        let defaults = UserDefaults.standard
        guard let room = defaults.string(forKey: "room"), !room.isEmpty else {
            print("Select a room in Roomwave first.")
            return 1
        }
        do {
            let status = try enable(for: room, in: defaults)
            print(status == .enabled ? "Login reconnect enabled." : "Approve Roomwave in System Settings → Login Items.")
            return status == .enabled ? 0 : 2
        } catch {
            print("Couldn’t enable Roomwave at login. " + error.localizedDescription)
            return 1
        }
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let defaults = UserDefaults.standard
    let menu = NSMenu()
    private var item: NSStatusItem!
    private var rooms = [Room]()
    private var selected: String? { defaults.string(forKey: "room") }
    private var trialRooms: Set<String> {
        get { Set(defaults.stringArray(forKey: "trial355Rooms") ?? []) }
        set { defaults.set(newValue.sorted(), forKey: "trial355Rooms") }
    }
    private var musicRooms: Set<String> {
        get { Set(defaults.stringArray(forKey: "musicRooms") ?? []) }
        set { defaults.set(newValue.sorted(), forKey: "musicRooms") }
    }
    private var shorterMusicRooms: Set<String> {
        get { Set(defaults.stringArray(forKey: "shorterMusicRooms") ?? []) }
        set { defaults.set(newValue.sorted(), forKey: "shorterMusicRooms") }
    }
    private var quickStartRooms: Set<String> {
        get { Set(defaults.stringArray(forKey: "quickStartRooms") ?? []) }
        set { defaults.set(newValue.sorted(), forKey: "quickStartRooms") }
    }

    private func savedTrim(room: String, format: AudioFormat) -> Int? {
        // Preserve the old preference until this room and format have their own entry.
        let rooms = defaults.dictionary(forKey: "adaptiveTrimByRoom") ?? [:]
        let levels = rooms[room] as? [String: Any]
        let saved = levels?[format.rawValue] ?? defaults.dictionary(forKey: "trimByRoom")?[room]
        guard let trim = saved as? Int, (0...350).contains(trim), trim % 25 == 0 else { return nil }
        return trim
    }

    private var bufferProfile: BufferProfile {
        if let room = selected, musicRooms.contains(room),
           AudioFormat.preference(for: room, in: defaults) == .higherResolution {
            return .music
        }
        if let room = selected, trialRooms.contains(room),
           AudioFormat.preference(for: room, in: defaults) == .higherResolution {
            return .trial355
        }
        if let room = selected, (defaults.stringArray(forKey: "minimumDelayRooms") ?? []).contains(room) {
            return .immediate
        }
        if let saved = defaults.string(forKey: "bufferProfile"),
           let profile = BufferProfile(rawValue: saved), profile != .immediate, profile != .trial355, profile != .music {
            return profile
        }
        // Earlier releases stored Adaptive/Conservative as a boolean.
        return defaults.object(forKey: "adaptive") as? Bool == false ? .stable : .adaptive
    }
    private var status = "Disconnected"
    private var scanning = false
    private var discoveryNote: String?
    private var volume: Int?
    private var speakerMuted: Bool?
    private weak var speakerStateItem: NSMenuItem?
    private weak var unmuteItem: NSMenuItem?
    private var liveRoom: Bool { streamGeneration != nil && intent == selected && intent != nil && !sleeping }
    #if ROOMWAVE_GUI_TEST
    var badgeText: String? { item.button?.title }
    #endif
    private var volumeBusy = false
    private var settingVolume = false
    private var volumeVersion = 0
    private var volumeInput: FileHandle?
    private var volumeTimer: Timer?
    private var systemVolumeFailed = false
    private var lastOutputLevel: OutputLevel?
    var readOutputLevel = OutputLevel.read
    private var useSystemVolume: Bool { defaults.object(forKey: "useSystemVolume") as? Bool ?? true }

    private let playbackMeasurement = PlaybackMeasurement()
    private var streamGeneration: Int?
    private var senderDelayTitle = "Mac sender delay · Measuring…"
    private weak var senderDelayItem: NSMenuItem?
    private weak var reserveItem: NSMenuItem?
    private var reserveTitle: String?
    private var reserveBase = 0
    private var reserveTrim = 0
    private var sawProgramme = false
    private var isRecoveryRun = false
    private var activeFormat: AudioFormat?
    private var engine: Process?
    private var intent: String?
    private var retry: DispatchWorkItem?
    private var attempts = 0
    private var connectingOnLaunch = false
    private var sleeping = false
    private var interruptedForSleep = false
    private var needsQuit = false
    private var engineError: String?
    var trimSaveDelay: TimeInterval = 30
    private var saveTrim: DispatchWorkItem?
    private let delays = [2, 5, 12]
    private let launchDelays = [2, 5, 12, 30]

    func applicationDidFinishLaunching(_ notification: Notification) {
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        item.menu = menu
        menu.autoenablesItems = false
        menu.delegate = self
        let center = NSWorkspace.shared.notificationCenter
        center.addObserver(self, selector: #selector(willSleep), name: NSWorkspace.willSleepNotification, object: nil)
        center.addObserver(self, selector: #selector(didWake), name: NSWorkspace.didWakeNotification, object: nil)
        render()
        if !CommandLine.arguments.contains("--start-disconnected"),
           let room = selected, room == defaults.string(forKey: LoginReconnect.roomKey) {
            connectingOnLaunch = true
            intent = room
            launch(room, recovering: false)
        }
        scan()
    }

    func menuWillOpen(_ menu: NSMenu) {
        if selected != nil { readVolume() }
        render()
    }

    @discardableResult
    private func row(_ title: String, _ action: Selector? = nil, in parent: NSMenu? = nil) -> NSMenuItem {
        let entry = NSMenuItem(title: title, action: action, keyEquivalent: "")
        entry.target = self
        entry.isEnabled = action != nil
        (parent ?? menu).addItem(entry)
        return entry
    }

    private func updateSpeakerStatus() {
        let name = rooms.first { $0.id == selected }?.name ?? defaults.string(forKey: "roomName")
        let warning = liveRoom && speakerMuted == true
        let title: String
        switch speakerMuted {
        case .some(true): title = "Sonos muted" + (name.map { " · " + $0 } ?? "")
        case .some(false): title = "Sonos unmuted"
        case nil: title = "Sonos mute status unavailable"
        }
        let label = "Roomwave · " + status + (liveRoom ? " · " + title : "")
        speakerStateItem?.title = title
        unmuteItem?.isHidden = !warning || volumeInput == nil
        unmuteItem?.isEnabled = warning && !settingVolume
        item.length = warning ? NSStatusItem.variableLength : NSStatusItem.squareLength
        if let button = item.button {
            button.image = NSImage(systemSymbolName: warning ? "speaker.slash.fill" : "hifispeaker.2",
                                   accessibilityDescription: warning ? "Sonos muted" : "Roomwave")
            button.imagePosition = warning ? .imageLeading : .imageOnly
            button.title = warning ? "Muted" : ""
            button.toolTip = label
            button.setAccessibilityLabel(label)
        }
    }

    @objc private func unmuteSonos() {
        guard liveRoom, speakerMuted == true, !settingVolume else { return }
        // Only a deliberate click writes mute. The engine rechecks stream ownership.
        if !sendControl(["delta": 0, "mute": false]) { NSSound.beep() }
    }

    private func render() {
        menu.removeAllItems()
        row(status)
        if selected != nil && !sleeping && (liveRoom || speakerMuted != nil) {
            speakerStateItem = row("Sonos")
            unmuteItem = row("Unmute Sonos", #selector(unmuteSonos))
        }
        updateSpeakerStatus()
        if activeFormat != nil && intent != nil && !sleeping {
            let delay = row(senderDelayTitle)
            delay.toolTip = "Mean over the last five seconds from a complete audio block reaching Roomwave to its socket write finishing. Network and speaker buffering add delay."
            senderDelayItem = delay
            if let reserveTitle {
                let info = row(reserveTitle)
                info.toolTip = "Target Mac buffer and the amount removed from speaker startup buffering. These are settings, not measured playback delay."
                reserveItem = info
            }
            let speakerDelay = row(playbackMeasurement.title)
            speakerDelay.toolTip = "Average delay from captured music to the sound reaching the Mac’s default microphone, including the speaker, room and microphone path."
            let measure = row("Measure speaker delay with microphone…", #selector(measureSpeakerDelay))
            measure.isEnabled = volumeInput != nil && streamGeneration != nil && !playbackMeasurement.isMeasuring
            measure.toolTip = "Play music the default microphone can hear for about eight seconds. Roomwave compares sound levels locally."
        }
        let active = intent != nil || engine != nil
        let name = rooms.first { $0.id == selected }?.name ?? defaults.string(forKey: "roomName")
        let chooser = row(name.map { "Room · " + $0 } ?? "Choose a room")
        let choices = NSMenu()
        choices.autoenablesItems = false
        chooser.submenu = choices
        chooser.isEnabled = !active
        for room in rooms {
            let option = row(room.name, #selector(selectRoom(_:)), in: choices)
            option.representedObject = room.id
            option.state = room.id == selected ? .on : .off
        }
        if let message = discoveryNote { row(message, in: choices) }
        if !rooms.isEmpty { choices.addItem(.separator()) }
        row(scanning ? "Searching…" : "Refresh rooms", #selector(scan), in: choices).isEnabled = !scanning

        if active {
            row("Disconnect", #selector(disconnect)).isEnabled = intent != nil
        } else {
            row("Connect", #selector(connect)).isEnabled = selected != nil && !sleeping
        }

        let sliderItem = NSMenuItem()
        let box = NSStackView()
        box.orientation = .horizontal
        box.spacing = 10
        box.edgeInsets = NSEdgeInsets(top: 3, left: 16, bottom: 3, right: 12)
        let label = NSTextField(labelWithString: volume.map { "Volume \($0)%" } ?? "Volume")
        label.font = .systemFont(ofSize: 13)
        label.widthAnchor.constraint(equalToConstant: 92).isActive = true
        let slider = NSSlider(value: Double(volume ?? 0), minValue: 0, maxValue: 100,
                              target: self, action: #selector(changeVolume(_:)))
        slider.setAccessibilityLabel("Selected room volume")
        slider.isContinuous = false
        slider.isEnabled = selected != nil && volume != nil && !volumeBusy
        box.addArrangedSubview(label)
        box.addArrangedSubview(slider)
        box.frame = NSRect(x: 0, y: 0, width: 265, height: 30)
        sliderItem.view = box
        menu.addItem(sliderItem)
        let nativeVolume = row("Use Mac volume controls", #selector(toggleSystemVolume))
        nativeVolume.state = useSystemVolume ? .on : .off
        nativeVolume.toolTip = "During Roomwave playback, changes adjust the Sonos room relative to its current level."
        if volumeTimer != nil && (lastOutputLevel == nil || systemVolumeFailed) {
            row("Mac volume unavailable · use the slider")
        }
        menu.addItem(.separator())

        let formats = row("Audio format")
        let formatOptions = NSMenu()
        formatOptions.autoenablesItems = false
        formats.submenu = formatOptions
        formats.isEnabled = !active && selected != nil
        let preferred = AudioFormat.preference(for: selected, in: defaults)
        for format in AudioFormat.allCases {
            let option = row(format.title, #selector(selectFormat(_:)), in: formatOptions)
            option.representedObject = format.rawValue
            option.state = format == preferred ? .on : .off
        }

        let profiles = row("Buffering")
        let options = NSMenu()
        options.autoenablesItems = false
        profiles.submenu = options
        profiles.isEnabled = !active
        for profile in BufferProfile.allCases {
            let option = row(profile.title, #selector(selectProfile(_:)), in: options)
            option.representedObject = profile.rawValue
            option.state = profile == bufferProfile ? .on : .off
            if profile == .immediate { option.isEnabled = selected != nil }
            if profile == .music {
                option.isEnabled = selected != nil && preferred == .higherResolution
                option.toolTip = "Choose 24-bit WAV first. Starts with a small Mac buffer and adds reserve only when audio arrives late."
            }
            if profile == .trial355 {
                option.isEnabled = selected != nil && preferred == .higherResolution
                option.toolTip = "For manual connections. Choose 24-bit WAV first. The trial drains 355 ms at startup and keeps an 80 ms Mac buffer."
            }
        }
        if bufferProfile == .music, let room = selected {
            options.addItem(.separator())
            let shorter = row("Shorter speaker buffer", #selector(toggleShorterMusicBuffer), in: options)
            shorter.state = shorterMusicRooms.contains(room) ? .on : .off
            shorter.toolTip = "Use 345 ms trim and a 40 ms Mac buffer, with an optional quicker start for this room."
            if shorterMusicRooms.contains(room) {
                let quick = row("Quick start (experimental)", #selector(toggleQuickStart), in: options)
                quick.state = quickStartRooms.contains(room) ? .on : .off
                quick.toolTip = "Start about 0.9 seconds sooner with 360 ms total trim. Turn this off to return to 345 ms if playback breaks up."
            }
        }
        let login = row("Open at login", #selector(toggleLogin))
        switch SMAppService.mainApp.status {
        case .enabled: login.state = .on
        case .requiresApproval: login.title = "Approve login item in System Settings…"
        default: break
        }
        let launchConnect = row("Connect to saved room on launch", #selector(toggleLaunchConnect))
        launchConnect.isEnabled = selected != nil
        launchConnect.state = selected != nil && selected == defaults.string(forKey: LoginReconnect.roomKey) ? .on : .off
        menu.addItem(.separator())
        row("Quit Roomwave", #selector(quit)).keyEquivalent = "q"
    }

    @objc private func scan() {
        guard !scanning else { return }
        scanning = true
        discoveryNote = nil
        render()
        Helpers.rooms(["list"]) { [weak self] data in
            guard let self else { return }
            self.scanning = false
            if let data, let list = try? JSONDecoder().decode([Room].self, from: data) {
                self.rooms = list.sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
                self.discoveryNote = list.isEmpty ? "No eligible rooms found" : nil
            } else {
                self.discoveryNote = "Room discovery failed"
            }
            self.render()
        }
    }

    @objc private func selectRoom(_ sender: NSMenuItem) {
        guard engine == nil, intent == nil, let id = sender.representedObject as? String,
              let room = rooms.first(where: { $0.id == id }) else { return }
        defaults.set(id, forKey: "room")
        defaults.set(room.name, forKey: "roomName")
        if id != defaults.string(forKey: LoginReconnect.roomKey) {
            defaults.removeObject(forKey: LoginReconnect.roomKey)
        }
        volumeVersion += 1
        volumeBusy = false
        settingVolume = false
        volume = nil
        speakerMuted = nil
        status = "Disconnected"
        readVolume()
        render()
    }

    private func readVolume() { volumeCommand(nil) }

    @objc private func changeVolume(_ sender: NSSlider) {
        volumeCommand(Int(sender.doubleValue.rounded()))
    }

    private func volumeCommand(_ newVolume: Int?) {
        guard let id = selected, !volumeBusy else { return }
        let version = volumeVersion
        volumeBusy = true
        settingVolume = newVolume != nil
        if settingVolume { unmuteItem?.isEnabled = false }
        var args = ["volume", "--room", id]
        if let value = newVolume { args += ["--set", String(value)] }
        Helpers.rooms(args) { [weak self] data in
            guard let self, self.volumeVersion == version, self.selected == id else { return }
            self.volumeBusy = false
            self.settingVolume = false
            let object = data.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
            self.volume = object?["volume"] as? Int
            // An older menu read must not overwrite live observations.
            if !self.liveRoom { self.speakerMuted = object?["muted"] as? Bool }
            if self.volume == nil && newVolume != nil { NSSound.beep() }
            self.render()
        }
    }

    @objc private func toggleSystemVolume() {
        defaults.set(!useSystemVolume, forKey: "useSystemVolume")
        stopVolumeMonitoring()
        if activeFormat != nil && intent != nil && !sleeping { startVolumeMonitoring() }
        render()
    }

    private func startVolumeMonitoring() {
        guard useSystemVolume, volumeInput != nil, volumeTimer == nil else { return }
        systemVolumeFailed = false
        lastOutputLevel = readOutputLevel()
        let timer = Timer(timeInterval: 0.1, repeats: true) { [weak self] _ in self?.sampleVolume() }
        timer.tolerance = 0.025
        RunLoop.main.add(timer, forMode: .common)
        volumeTimer = timer
    }

    private func stopVolumeMonitoring() {
        volumeTimer?.invalidate()
        volumeTimer = nil
        lastOutputLevel = nil
    }

    @objc private func measureSpeakerDelay() {
        guard let generation = streamGeneration, activeFormat != nil, intent != nil,
              !sleeping, volumeInput != nil else { return }
        playbackMeasurement.start(requestReference: { [weak self] token in
            self?.sendControl(["measure_music": token, "generation": generation]) ?? false
        }, changed: { [weak self] in self?.render() })
    }

    private func resetMeasurements() {
        streamGeneration = nil
        speakerMuted = nil
        senderDelayTitle = "Mac sender delay · Measuring…"
        playbackMeasurement.cancel()
    }

    private func sampleVolume() {
        guard let level = readOutputLevel() else {
            lastOutputLevel = nil
            return
        }
        let change = level.change(from: lastOutputLevel)
        lastOutputLevel = level
        guard let change else { return }
        var command: [String: Any] = ["delta": change.delta]
        if let mute = change.mute { command["mute"] = mute }
        _ = sendControl(command)
    }

    private func sendControl(_ command: [String: Any]) -> Bool {
        guard let input = volumeInput,
              var data = try? JSONSerialization.data(withJSONObject: command) else { return false }
        data.append(10)
        // The small non-blocking write is atomic. Discard controls if the
        // engine exits or is too busy to receive them.
        return data.withUnsafeBytes { write(input.fileDescriptor, $0.baseAddress, $0.count) } == data.count
    }

    @objc private func selectFormat(_ sender: NSMenuItem) {
        guard intent == nil, engine == nil, let room = selected,
              let value = sender.representedObject as? String, let format = AudioFormat(rawValue: value)
        else { return }
        var values = defaults.dictionary(forKey: "formatByRoom") ?? [:]
        if format == .standard {
            trialRooms.remove(room)
            musicRooms.remove(room)
            shorterMusicRooms.remove(room)
            quickStartRooms.remove(room)
        }
        values[room] = format.rawValue
        defaults.set(values, forKey: "formatByRoom")
        render()
    }

    @objc private func toggleShorterMusicBuffer() {
        guard intent == nil, engine == nil, let room = selected, bufferProfile == .music else { return }
        if shorterMusicRooms.contains(room) {
            shorterMusicRooms.remove(room)
            quickStartRooms.remove(room)
        } else {
            shorterMusicRooms.insert(room)
        }
        render()
    }

    @objc private func toggleQuickStart() {
        guard intent == nil, engine == nil, let room = selected, bufferProfile == .music,
              shorterMusicRooms.contains(room) else { return }
        if quickStartRooms.contains(room) {
            quickStartRooms.remove(room)
        } else {
            quickStartRooms.insert(room)
        }
        render()
    }

    @objc private func selectProfile(_ sender: NSMenuItem) {
        guard intent == nil, engine == nil, let value = sender.representedObject as? String,
              let profile = BufferProfile(rawValue: value) else { return }
        // This override belongs to one room. Existing global profiles keep their
        // original behaviour when a different room is selected.
        var minimumDelayRooms = Set(defaults.stringArray(forKey: "minimumDelayRooms") ?? [])
        if profile == .trial355 || profile == .music {
            guard let room = selected, AudioFormat.preference(for: room, in: defaults) == .higherResolution else { return }
            minimumDelayRooms.remove(room)
            if profile == .music {
                trialRooms.remove(room)
                musicRooms.insert(room)
            } else {
                musicRooms.remove(room)
                trialRooms.insert(room)
            }
        } else if profile == .immediate {
            guard let room = selected else { return }
            trialRooms.remove(room)
            musicRooms.remove(room)
            minimumDelayRooms.insert(room)
        } else {
            if let room = selected {
                minimumDelayRooms.remove(room)
                musicRooms.remove(room)
                trialRooms.remove(room)
            }
            defaults.set(profile.rawValue, forKey: "bufferProfile")
            if profile != .fast { defaults.set(profile == .adaptive, forKey: "adaptive") }
        }
        defaults.set(minimumDelayRooms.sorted(), forKey: "minimumDelayRooms")
        render()
    }

    @objc private func toggleLogin() {
        do {
            switch SMAppService.mainApp.status {
            case .enabled: try SMAppService.mainApp.unregister()
            case .requiresApproval: SMAppService.openSystemSettingsLoginItems()
            default: try SMAppService.mainApp.register()
            }
        } catch {
            let alert = NSAlert(error: error)
            alert.messageText = "Couldn’t change the login setting"
            alert.runModal()
        }
        render()
    }

    @objc private func toggleLaunchConnect() {
        guard let room = selected else { return }
        if room == defaults.string(forKey: LoginReconnect.roomKey) {
            defaults.removeObject(forKey: LoginReconnect.roomKey)
            if connectingOnLaunch { disconnect() }
        } else {
            defaults.set(room, forKey: LoginReconnect.roomKey)
        }
        render()
    }

    @objc private func connect() {
        guard engine == nil, intent == nil, !sleeping, let room = selected else { return }
        intent = room
        attempts = 0
        launch(room, recovering: false)
    }

    private func launch(_ room: String, recovering: Bool) {
        guard engine == nil, intent == room, !sleeping, !needsQuit else { return }
        retry = nil
        engineError = nil
        activeFormat = nil
        resetMeasurements()
        status = (recovering || connectingOnLaunch) ? "Reconnecting…" : "Connecting…"
        render()
        guard let tap = Bundle.main.resourceURL?.appendingPathComponent("audiotee") else {
            finish("Capture helper missing"); return
        }
        let chosenProfile = bufferProfile
        // One guarded retry stays at 24 bits, then use the existing bounded
        // Adaptive 16-bit fallback. Reuse the same retry budget throughout.
        let musicRetry = recovering && chosenProfile == .music && attempts == 1
        isRecoveryRun = recovering
        let useAdaptive = (recovering && !musicRetry && chosenProfile.usesAdaptiveRecovery) ||
            (connectingOnLaunch && chosenProfile == .trial355)
        let profile: BufferProfile = useAdaptive ? .adaptive : chosenProfile
        let transport: String
        if musicRetry {
            transport = "music-safe"
        } else if profile == .music && shorterMusicRooms.contains(room) {
            transport = quickStartRooms.contains(room) ? "music-quick" : "music-low"
        } else {
            transport = profile.rawValue
        }
        var arguments = ["run", "--room", room, "--tap", tap.path, "--profile", transport]
        let preferred = AudioFormat.preference(for: room, in: defaults)
        let requestedFormat: AudioFormat = recovering && !musicRetry ? .standard : preferred
        if requestedFormat == .higherResolution { arguments += ["--format", requestedFormat.rawValue] }
        if recovering && !musicRetry { arguments.append("--recover") }
        if connectingOnLaunch { arguments.append("--auto-connect") }
        if profile != .stable, profile != .trial355, profile != .music,
           let trim = savedTrim(room: room, format: requestedFormat) {
            arguments += ["--trim-ms", String(trim)]
        }
        do {
            let input = Pipe()
            let writer = input.fileHandleForWriting
            let descriptor = writer.fileDescriptor
            let configured = fcntl(descriptor, F_SETNOSIGPIPE, 1) != -1 &&
                fcntl(descriptor, F_SETFL, O_NONBLOCK) != -1
            if configured { arguments.insert("--system-volume-input", at: 1) }
            let (process, output) = try Helpers.process("bridge", arguments, input: configured ? input : nil)
            volumeInput = configured ? writer : nil
            engine = process
            DispatchQueue.global(qos: .userInitiated).async { [weak self] in
                var pending = Data()
                let reader = output.fileHandleForReading
                while true {
                    let chunk = reader.availableData
                    if chunk.isEmpty { break }
                    pending.append(chunk)
                    while let delimiter = pending.firstIndex(of: 10) {
                        let line = Data(pending[..<delimiter])
                        pending.removeSubrange(...delimiter)
                        DispatchQueue.main.async { self?.event(line, from: process, room: room,
                                                               profile: profile, requestedFormat: requestedFormat) }
                    }
                    if pending.count > 16384 { pending.removeAll() }
                }
                process.waitUntilExit()
                DispatchQueue.main.async { self?.ended(process) }
            }
        } catch {
            finish("Couldn’t start the audio service")
        }
    }

    private func event(_ line: Data, from process: Process, room: String, profile: BufferProfile,
                       requestedFormat: AudioFormat) {
        guard engine === process, intent == room, !interruptedForSleep,
              let json = (try? JSONSerialization.jsonObject(with: line)) as? [String: Any],
              let kind = json["event"] as? String else { return }
        switch kind {
        case "live_ready":
            if connectingOnLaunch {
                connectingOnLaunch = false
                attempts = 0
            }
            resetMeasurements()
            streamGeneration = json["generation"] as? Int
            activeFormat = (json["format"] as? String).flatMap(AudioFormat.init(rawValue:)) ?? requestedFormat
            startVolumeMonitoring()
            let adaptiveRecovery = bufferProfile.usesAdaptiveRecovery && profile == .adaptive
            status = "Connected"
            if activeFormat == .higherResolution {
                status += " · 24-bit WAV"
            } else if activeFormat == .standard && AudioFormat.preference(for: room, in: defaults) == .higherResolution {
                status += adaptiveRecovery ? " · 16-bit WAV" : " · 16-bit WAV recovery"
            }
            isRecoveryRun = isRecoveryRun || (json["recovering"] as? Bool == true)
            sawProgramme = false
            reserveTitle = nil
            if let trim = json["trim_ms"] as? Int, let cushion = json["cushion_ms"] as? Int {
                reserveBase = cushion
                reserveTrim = trim
                reserveTitle = "Mac buffer · \(cushion) ms target · \(trim) ms trim"
            }
            if profile == .music {
                if json["recovering"] as? Bool == true {
                    status += " · protected retry"
                } else {
                    status += json["quick_start"] as? Bool == true ? " · Quick start" : " · Adaptive music"
                }
            }
            if profile == .trial355 { status += " · 355 ms trim trial" }
            if adaptiveRecovery {
                status += bufferProfile == .trial355 ? " · Adaptive" : " · adaptive recovery"
            }
            saveTrim?.cancel()
            if profile == .adaptive, !isRecoveryRun, let format = activeFormat, let generation = streamGeneration,
               let trim = json["trim_ms"] as? Int, (0...350).contains(trim), trim % 25 == 0 {
                // A short-lived stream is poor evidence for remembering a setting.
                let save = DispatchWorkItem { [weak self] in
                    guard let self, self.engine === process, self.intent == room, !self.isRecoveryRun,
                          self.streamGeneration == generation, self.activeFormat == format, self.sawProgramme else { return }
                    var values = self.defaults.dictionary(forKey: "adaptiveTrimByRoom") ?? [:]
                    var levels = values[room] as? [String: Any] ?? [:]
                    levels[format.rawValue] = trim
                    values[room] = levels
                    self.defaults.set(values, forKey: "adaptiveTrimByRoom")
                }
                saveTrim = save
                DispatchQueue.main.asyncAfter(deadline: .now() + trimSaveDelay, execute: save)
            }
        case "sender_delay":
            guard activeFormat != nil, let generation = json["generation"] as? Int,
                  generation == streamGeneration else { return }
            if let samples = json["samples"] as? Int, samples > 0,
               let average = json["mean_ms"] as? Double, average.isFinite, average >= 0 {
                sawProgramme = true
                senderDelayTitle = String(format: "Mac sender delay · %.1f ms avg", average)
            } else {
                senderDelayTitle = "Mac sender delay · Waiting for audio"
            }
            // Update in place so the user's slider and submenus stay interactive.
            senderDelayItem?.title = senderDelayTitle
            if profile == .music, let extra = json["extra_ms"] as? Int, (0...40).contains(extra) {
                let title = "Mac buffer · \(reserveBase + extra) ms target · \(reserveTrim) ms trim"
                reserveTitle = title
                reserveItem?.title = title
            }
            return
        case "music_reference":
            if activeFormat != nil { playbackMeasurement.receive(json) }
            return
        case "reconnecting", "stream_disconnected":
            if kind == "reconnecting" || activeFormat != nil { isRecoveryRun = true }
            activeFormat = nil
            resetMeasurements()
            stopVolumeMonitoring()
            saveTrim?.cancel()
            status = "Waiting for speaker…"
        case "room_mute":
            guard liveRoom, let generation = json["generation"] as? Int,
                  generation == streamGeneration else { return }
            let muted = json["muted"] as? Bool
            if muted != speakerMuted {
                speakerMuted = muted
                updateSpeakerStatus()
            }
            return
        case "system_volume":
            systemVolumeFailed = false
            if !volumeBusy, let newVolume = json["volume"] as? Int { volume = newVolume }
            // Rebuilding an open menu during a user's adjustment disrupts tracking.
            return
        case "system_volume_unavailable":
            systemVolumeFailed = true
            return
        case "error":
            engineError = json["message"] as? String
        case "external_source_changed": engineError = "Another source is playing"
        case "speaker_stopped": engineError = "Playback stopped on the speaker"
        default: return
        }
        render()
    }

    private func ended(_ process: Process) {
        guard engine === process else { return }
        engine = nil
        activeFormat = nil
        resetMeasurements()
        stopVolumeMonitoring()
        try? volumeInput?.close()
        volumeInput = nil
        saveTrim?.cancel()
        if needsQuit { NSApp.reply(toApplicationShouldTerminate: true); return }
        guard intent != nil else { finish("Disconnected"); return }
        if interruptedForSleep {
            interruptedForSleep = false
            if !sleeping { scheduleRetry() }
        } else if process.terminationReason == .exit && process.terminationStatus == 2 {
            scheduleRetry()
        } else {
            finish(engineError ?? (process.terminationStatus == 0 ? "Disconnected" : "Connection stopped"))
        }
    }

    private func scheduleRetry() {
        guard let room = intent, !sleeping, retry == nil, !needsQuit else { return }
        let retryDelays = connectingOnLaunch ? launchDelays : delays
        guard attempts < retryDelays.count else { finish(engineError ?? "Room unavailable · reconnect manually"); return }
        let delay = retryDelays[attempts]
        attempts += 1
        status = "Retry \(attempts) of \(retryDelays.count) in \(delay)s"
        let task = DispatchWorkItem { [weak self] in self?.launch(room, recovering: true) }
        retry = task
        DispatchQueue.main.asyncAfter(deadline: .now() + .seconds(delay), execute: task)
        render()
    }

    private func finish(_ message: String) {
        resetMeasurements()
        stopVolumeMonitoring()
        retry?.cancel()
        retry = nil
        intent = nil
        connectingOnLaunch = false
        interruptedForSleep = false
        status = String(message.prefix(120))
        render()
    }

    @objc private func disconnect() {
        finish(engine == nil ? "Disconnected" : "Disconnecting…")
        saveTrim?.cancel()
        if let engine, engine.isRunning { engine.terminate() }
    }

    @objc private func willSleep() {
        sleeping = true
        resetMeasurements()
        stopVolumeMonitoring()
        guard intent != nil else { return }
        retry?.cancel()
        retry = nil
        saveTrim?.cancel()
        status = "Sleeping"
        if let engine {
            interruptedForSleep = true
            if engine.isRunning { engine.terminate() }
        }
        render()
    }

    @objc private func didWake() {
        sleeping = false
        if intent != nil && engine == nil { scheduleRetry() }
        render()
    }

    @objc private func quit() { NSApp.terminate(nil) }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        needsQuit = true
        resetMeasurements()
        stopVolumeMonitoring()
        retry?.cancel()
        saveTrim?.cancel()
        intent = nil
        guard let engine else { return .terminateNow }
        if engine.isRunning { engine.terminate() }
        return .terminateLater
    }
}

#if !ROOMWAVE_GUI_TEST
if CommandLine.arguments.dropFirst().elementsEqual(["--enable-login-reconnect"]) {
    exit(LoginReconnect.configureFromCommandLine())
}
#endif

let app = NSApplication.shared
private let delegate = AppDelegate()
app.setActivationPolicy(.accessory)
app.delegate = delegate
#if ROOMWAVE_GUI_TEST
runGuiChecks(on: delegate)
#else
app.run()
#endif
