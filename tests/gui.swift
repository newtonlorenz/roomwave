import AppKit

// Drive the same menu items and workspace notifications as a user. The test
// bundle contains only mock room and audio helpers, and uses its own defaults.
func runGuiChecks(on delegate: AppDelegate) {
    precondition(Bundle.main.bundleIdentifier == "org.roomwave.tests.gui")
    let defaults = UserDefaults.standard
    let domain = Bundle.main.bundleIdentifier!
    defaults.removePersistentDomain(forName: domain)
    defer { defaults.removePersistentDomain(forName: domain) }

    let directory = URL(fileURLWithPath: ProcessInfo.processInfo.environment["ROOMWAVE_GUI_TEST_DIR"]!)
    let root = delegate.menu
    let notifications = NSWorkspace.shared.notificationCenter
    func expect(_ message: String, _ predicate: () -> Bool) {
        let deadline = Date().addingTimeInterval(30)
        while !predicate() && Date() < deadline {
            RunLoop.main.run(until: Date().addingTimeInterval(0.02))
        }
        precondition(predicate(), message)
    }
    func activate(_ title: String, in menu: NSMenu) {
        let index = menu.indexOfItem(withTitle: title)
        precondition(index >= 0 && menu.items[index].isEnabled, title)
        menu.performActionForItem(at: index)
    }
    func mode(_ value: String) {
        try! value.write(to: directory.appendingPathComponent("mode"), atomically: true, encoding: .utf8)
    }
    func arguments() -> [[String]] {
        let data = try! Data(contentsOf: directory.appendingPathComponent("args"))
        return data.split(separator: 10).map { try! JSONDecoder().decode([String].self, from: Data($0)) }
    }

    delegate.trimSaveDelay = 0.1
    var nativeLevel: OutputLevel? = OutputLevel(device: 100, percent: 63, muted: false)
    delegate.readOutputLevel = { nativeLevel }
    struct VolumeCommand: Decodable, Equatable { let delta: Int; let mute: Bool? }
    func volumeCommands() -> [VolumeCommand] {
        let data = (try? Data(contentsOf: directory.appendingPathComponent("system-volume"))) ?? Data()
        return data.split(separator: 10).compactMap { try? JSONDecoder().decode(VolumeCommand.self, from: Data($0)) }
    }
    func waitForVolumeSample() {
        RunLoop.main.run(until: Date().addingTimeInterval(0.25))
    }

    func reportMute(_ value: String, generation: Int = 2) {
        let event = #"{"event":"room_mute","generation":\#(generation),"muted":\#(value)}"#
        try! event.write(to: directory.appendingPathComponent("mute-event"), atomically: true, encoding: .utf8)
    }

    let minimum = "Minimum delay (experimental)"
    let standard = "Standard (16-bit WAV)"
    let higher = "Higher resolution (24-bit WAV, experimental)"
    defaults.set(["other-room": "wav24"], forKey: "formatByRoom")
    defaults.set(["other-room"], forKey: "minimumDelayRooms")
    defaults.set(false, forKey: "adaptive")
    delegate.applicationDidFinishLaunching(Notification(name: NSApplication.didFinishLaunchingNotification))
    expect("Room discovery") { root.item(withTitle: "Choose a room")?.submenu?.item(withTitle: "Studio fixture") != nil }
    precondition(root.item(withTitle: "Buffering")?.submenu?.item(withTitle: "Conservative")?.state == .on)
    precondition(defaults.string(forKey: "room") == nil && root.item(withTitle: "Connect")?.isEnabled == false)
    precondition(root.item(withTitle: "Audio format")?.isEnabled == false)
    precondition(root.item(withTitle: "Buffering")?.submenu?.item(withTitle: minimum)?.isEnabled == false)
    activate("Studio fixture", in: root.item(withTitle: "Choose a room")!.submenu!)
    expect("Volume read") {
        root.items.compactMap { ($0.view as? NSStackView)?.arrangedSubviews.last as? NSSlider }
            .contains { $0.isEnabled && $0.integerValue == 20 }
    }
    activate("Conservative", in: root.item(withTitle: "Buffering")!.submenu!)
    precondition(!defaults.bool(forKey: "adaptive"))
    activate("Adaptive", in: root.item(withTitle: "Buffering")!.submenu!)
    precondition(defaults.bool(forKey: "adaptive"))
    let volumeSlider = root.items.compactMap { ($0.view as? NSStackView)?.arrangedSubviews.last as? NSSlider }.first!
    volumeSlider.integerValue = 15
    volumeSlider.sendAction(volumeSlider.action, to: volumeSlider.target)
    expect("Volume write") {
        root.items.compactMap { ($0.view as? NSStackView)?.arrangedSubviews.last as? NSSlider }
            .contains { $0.isEnabled && $0.integerValue == 15 }
    }
    precondition(root.item(withTitle: "Audio format")?.submenu?.item(withTitle: standard)?.state == .on)
    mode("transient")
    activate("Connect", in: root)
    expect("First retry") { root.items.first?.title == "Retry 1 of 3 in 2s" }
    activate("Disconnect", in: root)
    mode("live")
    activate("Connect", in: root)
    expect("Connected") { root.items.first?.title == "Connected" }
    expect("Current-generation sender mean") { root.item(withTitle: "Mac sender delay · 71.4 ms avg") != nil }
    precondition(root.item(withTitle: "Measure speaker delay with microphone…")?.isEnabled == true)
    precondition(root.item(withTitle: "Speaker delay · unmeasured") != nil)
    let delayRow = root.item(withTitle: "Mac sender delay · 71.4 ms avg")!
    // Mac output is unmuted. The receiver can still be silent at nonzero volume.
    reportMute("true")
    expect("Room muted at connection") {
        delegate.badgeText == "Muted" && root.item(withTitle: "Sonos muted · Studio fixture") != nil &&
            root.item(withTitle: "Unmute Sonos")?.isEnabled == true
    }
    precondition(volumeCommands().isEmpty)
    reportMute("false", generation: 1)
    waitForVolumeSample()
    precondition(delegate.badgeText == "Muted", "Ignore a previous stream's mute state")
    reportMute("null")
    expect("Unknown is not unmuted") {
        root.item(withTitle: "Sonos mute status unavailable") != nil && delegate.badgeText == ""
    }
    reportMute("false")
    expect("Sonos app unmuted") {
        root.item(withTitle: "Sonos unmuted") != nil && root.item(withTitle: "Unmute Sonos")?.isHidden == true
    }
    precondition(root.item(withTitle: "Mac sender delay · 71.4 ms avg") === delayRow)
    try! Data().write(to: directory.appendingPathComponent("empty-window"))
    expect("Idle periods expire while the menu is displayed") {
        root.item(withTitle: "Mac sender delay · Waiting for audio") === delayRow
    }
    func saved(_ format: String) -> Int? {
        let trims = defaults.dictionary(forKey: "adaptiveTrimByRoom")?["test-room"] as? [String: Int]
        return trims?[format]
    }
    expect("Remembers actual per-format trim") { saved("wav16") == 225 }
    precondition(saved("wav24") == nil && defaults.object(forKey: "trimByRoom") == nil)
    waitForVolumeSample()
    precondition(volumeCommands().isEmpty, "A new connection preserves room gain")
    nativeLevel = OutputLevel(device: 100, percent: 58, muted: false)
    expect("Native volume decrease reaches the private engine input") {
        volumeCommands() == [VolumeCommand(delta: -5, mute: nil)]
    }
    nativeLevel = OutputLevel(device: 100, percent: 58, muted: true)
    expect("Native mute reaches the private engine input") {
        volumeCommands().last == VolumeCommand(delta: 0, mute: true)
    }
    nativeLevel = OutputLevel(device: 200, percent: 20, muted: false)
    waitForVolumeSample()
    precondition(volumeCommands().count == 2, "Switching Mac output does not jump room volume")
    activate("Use Mac volume controls", in: root)
    nativeLevel = OutputLevel(device: 200, percent: 40, muted: true)
    waitForVolumeSample()
    precondition(volumeCommands().count == 2, "Opting out stops native volume controls")
    activate("Use Mac volume controls", in: root)
    waitForVolumeSample()
    precondition(volumeCommands().count == 2, "Opting in establishes a baseline without writing")
    reportMute("true")
    expect("Mute returns") { delegate.badgeText == "Muted" }
    activate("Unmute Sonos", in: root)
    expect("Explicit unmute only, without changing gain") {
        volumeCommands().count == 3 && volumeCommands().last == VolumeCommand(delta: 0, mute: false)
    }
    precondition(delegate.badgeText == "Muted", "Keep warning until speaker confirms")
    notifications.post(name: NSWorkspace.willSleepNotification, object: nil)
    precondition(delegate.badgeText == "")
    try! FileManager.default.removeItem(at: directory.appendingPathComponent("mute-event"))
    mode("takeover")
    notifications.post(name: NSWorkspace.didWakeNotification, object: nil)
    expect("Wake yields to competing playback") { root.items.first?.title == "Another source is playing" }
    var runs = arguments()
    precondition(runs.last?.suffix(2) == ["--trim-ms", "225"])
    precondition(runs.count == 3 && !runs[0].contains("--recover") && !runs[1].contains("--recover") && runs[2].contains("--recover"))

    activate("Lower latency (experimental)", in: root.item(withTitle: "Buffering")!.submenu!)
    precondition(defaults.string(forKey: "bufferProfile") == "fast")
    defaults.set(["test-room": 175], forKey: "trimByRoom")
    defaults.set(["test-room": ["wav16": 175]], forKey: "adaptiveTrimByRoom")
    mode("live")
    activate("Connect", in: root)
    expect("Fast manual connect") { root.items.first?.title == "Connected" }
    precondition(arguments().last?.suffix(4) == ["--profile", "fast", "--trim-ms", "175"])
    notifications.post(name: NSWorkspace.willSleepNotification, object: nil)
    notifications.post(name: NSWorkspace.didWakeNotification, object: nil)
    expect("Fast wake falls back to adaptive") { root.items.first?.title == "Connected · adaptive recovery" }
    let recovered = arguments().last!
    precondition(recovered.suffix(5) == ["--profile", "adaptive", "--recover", "--trim-ms", "175"])
    activate("Disconnect", in: root)
    expect("Manual disconnect") { root.items.first?.title == "Disconnected" }
    precondition(!root.items.contains { $0.title.hasPrefix("Mac sender delay") })
    precondition(root.item(withTitle: "Measure speaker delay with microphone…") == nil)
    activate("Adaptive", in: root.item(withTitle: "Buffering")!.submenu!)
    mode("transient")
    activate("Connect", in: root)
    expect("Recovery budget exhausted") { root.items.first?.title == "Room unavailable · reconnect manually" }
    runs = arguments()
    precondition(runs.count == 9 && !runs[5].contains("--recover") && runs[6...].allSatisfy { $0.contains("--recover") })
    precondition(runs.allSatisfy { !$0.contains("--format") })
    activate(higher, in: root.item(withTitle: "Audio format")!.submenu!)
    precondition(defaults.dictionary(forKey: "formatByRoom")?["test-room"] as? String == "wav24")
    precondition(root.item(withTitle: "Audio format")?.submenu?.item(withTitle: higher)?.state == .on)
    mode("live")
    activate("Connect", in: root)
    expect("Manual higher resolution") { root.items.first?.title == "Connected · 24-bit WAV" }
    precondition(root.item(withTitle: "Audio format")?.isEnabled == false)
    let manual = arguments().last!
    let index = manual.firstIndex(of: "--format")!
    precondition(manual[index + 1] == "wav24" && !manual.contains("--recover"))
    notifications.post(name: NSWorkspace.willSleepNotification, object: nil)
    notifications.post(name: NSWorkspace.didWakeNotification, object: nil)
    expect("Recovery displays negotiated standard format") { root.items.first?.title == "Connected · 16-bit WAV recovery" }
    let standardRecovery = arguments().last!
    precondition(standardRecovery.contains("--recover") && !standardRecovery.contains("--format"))
    activate("Disconnect", in: root)
    expect("Stop higher-resolution test") { root.items.first?.title == "Disconnected" }
    precondition(root.item(withTitle: "Audio format")?.submenu?.item(withTitle: higher)?.state == .on)
    defaults.set(["test-room": 225], forKey: "trimByRoom")
    defaults.set(["test-room": ["wav16": 225]], forKey: "adaptiveTrimByRoom")
    activate(minimum, in: root.item(withTitle: "Buffering")!.submenu!)
    precondition(Set(defaults.stringArray(forKey: "minimumDelayRooms") ?? []) == ["other-room", "test-room"])
    precondition(defaults.string(forKey: "bufferProfile") == "adaptive")
    activate("Connect", in: root)
    expect("Explicit per-room minimum delay with chosen audio format") { root.items.first?.title == "Connected · 24-bit WAV" }
    let minimumRun = arguments().last!
    precondition(minimumRun.contains("immediate") && minimumRun.contains("wav24") && minimumRun.suffix(2) == ["--trim-ms", "225"])
    precondition(root.item(withTitle: "Buffering")?.isEnabled == false)
    notifications.post(name: NSWorkspace.willSleepNotification, object: nil)
    notifications.post(name: NSWorkspace.didWakeNotification, object: nil)
    expect("Minimum delay recovers in 16-bit Adaptive") {
        root.items.first?.title == "Connected · 16-bit WAV · adaptive recovery"
    }
    let minimumRecovery = arguments().last!
    precondition(minimumRecovery.contains("--recover") && !minimumRecovery.contains("immediate") &&
                 !minimumRecovery.contains("--format") && minimumRecovery.contains("adaptive"))
    activate("Disconnect", in: root)
    expect("Stop minimum-delay test") { root.items.first?.title == "Disconnected" }
    precondition(root.item(withTitle: "Buffering")?.submenu?.item(withTitle: minimum)?.state == .on)
    activate(standard, in: root.item(withTitle: "Audio format")!.submenu!)
    activate("Connect", in: root)
    expect("Explicit per-room minimum delay with standard audio") { root.items.first?.title == "Connected" }
    precondition(arguments().last?.contains("immediate") == true && arguments().last?.suffix(2) == ["--trim-ms", "225"])
    activate("Disconnect", in: root)
    expect("Stop standard minimum-delay test") { root.items.first?.title == "Disconnected" }
    activate("Conservative", in: root.item(withTitle: "Buffering")!.submenu!)
    precondition(defaults.stringArray(forKey: "minimumDelayRooms") == ["other-room"])
    precondition(defaults.dictionary(forKey: "formatByRoom")?["other-room"] as? String == "wav24")
    precondition(defaults.dictionary(forKey: "formatByRoom")?["test-room"] as? String == "wav16")
    let trial = "355 ms listening trial (24-bit WAV)"
    let buffering = { root.item(withTitle: "Buffering")!.submenu! }
    precondition(buffering().item(withTitle: trial)?.isEnabled == false)
    activate(higher, in: root.item(withTitle: "Audio format")!.submenu!)
    activate(trial, in: buffering())
    precondition(buffering().item(withTitle: trial)?.state == .on)
    precondition(defaults.stringArray(forKey: "trial355Rooms") == ["test-room"])
    defaults.set(["test-room": 175], forKey: "trimByRoom")
    defaults.set(["test-room": ["wav16": 175]], forKey: "adaptiveTrimByRoom")
    activate("Connect", in: root)
    expect("Explicit listening trial") { root.items.first?.title == "Connected · 24-bit WAV · 355 ms trim trial" }
    precondition(arguments().last?.suffix(4) == ["--profile", "trial355", "--format", "wav24"])
    waitForVolumeSample()
    precondition(defaults.dictionary(forKey: "trimByRoom")?["test-room"] as? Int == 175)
    notifications.post(name: NSWorkspace.willSleepNotification, object: nil)
    notifications.post(name: NSWorkspace.didWakeNotification, object: nil)
    expect("Trial wake uses Adaptive") { root.items.first?.title == "Connected · 16-bit WAV · Adaptive" }
    precondition(arguments().last?.suffix(5) == ["--profile", "adaptive", "--recover", "--trim-ms", "175"])
    activate("Disconnect", in: root)
    expect("Stop trial recovery") { root.items.first?.title == "Disconnected" }
    let music = "Adaptive music (24-bit WAV)"
    let shorter = "Shorter speaker buffer"
    let quick = "Quick start (experimental)"
    defaults.set(["other-room"], forKey: "shorterMusicRooms")
    defaults.set(["other-room"], forKey: "quickStartRooms")
    precondition(buffering().item(withTitle: shorter) == nil)
    activate(music, in: buffering())
    precondition(buffering().item(withTitle: shorter)?.state == .off)
    precondition(buffering().item(withTitle: quick) == nil)
    precondition(defaults.stringArray(forKey: "musicRooms") == ["test-room"])
    precondition(defaults.stringArray(forKey: "trial355Rooms") == [])
    activate("Connect", in: root)
    expect("Music uses its own 24-bit policy") {
        root.items.first?.title == "Connected · 24-bit WAV · Adaptive music" &&
            root.item(withTitle: "Mac buffer · 44 ms target · 300 ms trim") != nil
    }
    precondition(arguments().last?.suffix(4) == ["--profile", "music", "--format", "wav24"])
    notifications.post(name: NSWorkspace.willSleepNotification, object: nil)
    notifications.post(name: NSWorkspace.didWakeNotification, object: nil)
    expect("First music retry retains 24 bits") { root.items.first?.title == "Connected · 24-bit WAV · protected retry" }
    precondition(arguments().last?.suffix(4) == ["--profile", "music-safe", "--format", "wav24"])
    waitForVolumeSample()
    precondition(saved("wav16") == 175 && saved("wav24") == nil)
    activate("Disconnect", in: root)
    expect("Music stopped") { root.items.first?.title == "Disconnected" }
    activate(shorter, in: buffering())
    precondition(buffering().item(withTitle: shorter)?.state == .on)
    precondition(buffering().item(withTitle: quick)?.state == .off)
    precondition(defaults.stringArray(forKey: "shorterMusicRooms") == ["other-room", "test-room"])
    activate(quick, in: buffering())
    precondition(buffering().item(withTitle: quick)?.state == .on)
    precondition(defaults.stringArray(forKey: "quickStartRooms") == ["other-room", "test-room"])
    activate("Connect", in: root)
    expect("Quick start has its own trim, format and reserve") {
        root.items.first?.title == "Connected · 24-bit WAV · Quick start" &&
            root.item(withTitle: "Mac buffer · 54 ms target · 360 ms trim") != nil
    }
    precondition(arguments().last?.suffix(4) == ["--profile", "music-quick", "--format", "wav24"])
    notifications.post(name: NSWorkspace.willSleepNotification, object: nil)
    notifications.post(name: NSWorkspace.didWakeNotification, object: nil)
    expect("Quick start wake uses protected WAV24") {
        root.items.first?.title == "Connected · 24-bit WAV · protected retry"
    }
    precondition(arguments().last?.suffix(4) == ["--profile", "music-safe", "--format", "wav24"])
    activate("Disconnect", in: root)
    expect("Stop quick start") { root.items.first?.title == "Disconnected" }
    activate(quick, in: buffering())
    precondition(buffering().item(withTitle: shorter)?.state == .on)
    precondition(buffering().item(withTitle: quick)?.state == .off)
    activate(quick, in: buffering())
    activate(shorter, in: buffering())
    precondition(defaults.stringArray(forKey: "shorterMusicRooms") == ["other-room"])
    precondition(defaults.stringArray(forKey: "quickStartRooms") == ["other-room"])
    precondition(buffering().item(withTitle: quick) == nil)
    activate(shorter, in: buffering())
    mode("music-fail")
    activate("Connect", in: root)
    expect("Shorter speaker buffer and adaptive reserve") {
        root.items.first?.title == "Connected · 24-bit WAV · Adaptive music" &&
            root.item(withTitle: "Mac buffer · 54 ms target · 345 ms trim") != nil
    }
    precondition(arguments().last?.suffix(4) == ["--profile", "music-low", "--format", "wav24"])
    notifications.post(name: NSWorkspace.willSleepNotification, object: nil)
    notifications.post(name: NSWorkspace.didWakeNotification, object: nil)
    expect("Failed music retry falls back to WAV16") {
        root.items.first?.title == "Connected · 16-bit WAV · adaptive recovery"
    }
    waitForVolumeSample()
    precondition(saved("wav16") == 175 && saved("wav24") == nil, "Recovery cannot replace saved trim")
    precondition(arguments().dropLast().last?.contains("music-safe") == true)
    precondition(arguments().last?.contains("--recover") == true)
    activate("Disconnect", in: root)
    expect("Stop music fallback") { root.items.first?.title == "Disconnected" }
    activate(trial, in: buffering())
    precondition(defaults.stringArray(forKey: "musicRooms") == [])
    let launchOption = "Connect to saved room on launch"
    precondition(root.item(withTitle: launchOption)?.state == .off)
    activate(launchOption, in: root)
    precondition(root.item(withTitle: launchOption)?.state == .on)
    let launch = Notification(name: NSApplication.didFinishLaunchingNotification)

    mode("takeover")
    var startCount = arguments().count
    let occupied = AppDelegate()
    occupied.applicationDidFinishLaunching(launch)
    expect("Automatic start respects an occupied room") {
        occupied.menu.items.first?.title == "Another source is playing"
    }
    precondition(arguments().count == startCount + 1)
    precondition(arguments().last?.contains("--auto-connect") == true)
    precondition(arguments().last?.contains("--recover") == false)
    precondition(arguments().last?.contains("adaptive") == true && arguments().last?.contains("trial355") == false)

    activate(music, in: buffering())
    let musicLogin = AppDelegate()
    musicLogin.applicationDidFinishLaunching(launch)
    expect("Music login yields to another source") { musicLogin.menu.items.first?.title == "Another source is playing" }
    precondition(arguments().last?.contains("--auto-connect") == true && arguments().last?.contains("music-low") == true)
    activate(quick, in: buffering())
    let quickLogin = AppDelegate()
    quickLogin.applicationDidFinishLaunching(launch)
    expect("Quick start login respects other sources") {
        quickLogin.menu.items.first?.title == "Another source is playing"
    }
    precondition(arguments().last?.contains("--auto-connect") == true && arguments().last?.contains("music-quick") == true)
    activate(standard, in: root.item(withTitle: "Audio format")!.submenu!)
    precondition(defaults.stringArray(forKey: "quickStartRooms") == ["other-room"])
    precondition(defaults.stringArray(forKey: "shorterMusicRooms") == ["other-room"])
    precondition(buffering().item(withTitle: shorter) == nil)
    precondition(defaults.stringArray(forKey: "musicRooms") == [])
    precondition(buffering().item(withTitle: music)?.isEnabled == false)
    precondition(defaults.stringArray(forKey: "trial355Rooms") == [])
    precondition(buffering().item(withTitle: trial)?.isEnabled == false)
    precondition(buffering().item(withTitle: "Conservative")?.state == .on)

    mode("transient")
    startCount = arguments().count
    let offline = AppDelegate()
    offline.applicationDidFinishLaunching(launch)
    expect("Automatic start allows more time for network availability") {
        offline.menu.items.first?.title == "Retry 1 of 4 in 2s"
    }
    activate(launchOption, in: offline.menu)
    waitForVolumeSample()
    precondition(offline.menu.items.first?.title == "Disconnected")
    precondition(offline.menu.item(withTitle: launchOption)?.state == .off)
    precondition(arguments().count == startCount + 1)

    activate(launchOption, in: root)
    mode("live")
    let available = AppDelegate()
    available.readOutputLevel = { nativeLevel }
    available.applicationDidFinishLaunching(launch)
    expect("Saved room plays on app launch") { available.menu.items.first?.title == "Connected" }
    precondition(arguments().last?.contains("--auto-connect") == true)
    precondition(arguments().last?.contains("test-room") == true)
    activate("Disconnect", in: available.menu)
    expect("Disconnect stops the automatic session") { available.menu.items.first?.title == "Disconnected" }
    precondition(available.menu.item(withTitle: launchOption)?.state == .on)
    print("GUI checks passed: room, volume, profiles, per-room format, manual connect, recovery format, ownership, retry budget and guarded login reconnect.")
}
