import AppKit
import SwiftUI

// Isolated visual regression fixtures, available with --check-room OUTPUT_DIRECTORY.
// No Source or Controller is created; the native view receives a deterministic feed.
private func fixtureFeed(states: [String], zero: Bool) -> Feed {
    func count(_ total: Int) -> Tokens {
        let output = total / 5
        return Tokens(input: total - output, cached: total / 2, cacheWrite: nil,
                      output: output, reasoning: nil, total: total)
    }
    func windows(_ total: Int) -> PeriodValues {
        return PeriodValues(day: count(total), week: count(total * 3),
                            month: count(total * 5), all: count(total * 8))
    }
    let sources = [("codex", "Codex", 820_000), ("claude", "Claude Code", 420_000),
                   ("grok", "Grok Build", 0), ("agy", "Antigravity", 0)]
    let agents = sources.map { id, name, total -> AgentUsage in
        let values = windows(zero ? 0 : total)
        return AgentUsage(id: id, label: name, status: "ready", note: "", today: values.day,
                          periods: values, partialPeriods: id == "claude" ? ["all"] : [])
    }
    let amounts = windows(agents.compactMap { $0.today?.total }.reduce(0, +))
    let usage = Feed.Usage(today: amounts.day, partial: false, timezone: "Asia/Taipei",
                           periods: amounts, partialPeriods: ["all"],
                           rangeLabels: ["day": "2026/12/01", "week": "11/30 – 12/01",
                                         "month": "12/01 – 12/01", "all": "本机留存记录"])
    let tasks = states.enumerated().map { index, state in
        let waiting = state == "waiting"
        return LiveTask(id: "fixture-\(index)", project: "夜班邮局",
                        name: waiting ? "校对工作报告" : "整理项目记录",
                        status: state, activity: waiting ? "需要你确认" : "正在读取文件",
                        updatedAt: "2026-12-01T00:00:00Z",
                        requestId: waiting ? "request" : nil, tokens: count(6_400),
                        agent: waiting ? "codex" : "claude")
    }
    return Feed(schema: 2, tasks: tasks, usage: usage, agents: agents)
}

private func roomPNG(_ model: Model, notch: Bool, scale: Int) throws -> Data {
    let screen = NSRect(x: -1_512, y: 0, width: 1_512, height: 982)
    let visible = NSRect(x: screen.minX, y: screen.minY, width: screen.width, height: screen.height - 25)
    let left = NSRect(x: screen.minX, y: screen.maxY - 37.5, width: 652, height: 37.5)
    let right = NSRect(x: screen.maxX - 658, y: screen.maxY - 38, width: 658, height: 38)
    let layout = Layout.measure(screen: screen, visible: visible, topInset: 38,
                                topLeft: left, topRight: right, preferNotch: notch,
                                bodyHeight: model.bodyHeight)
    model.layout = layout
    if notch {
        precondition(layout.position == .notch && layout.row == 25 && layout.gap > 0)
        precondition(layout.frame.minX + layout.leftWidth == left.maxX)
        precondition(layout.frame.minX + layout.leftWidth + layout.gap == right.minX)
    }
    let panel = IslandPanel(contentRect: layout.frame, styleMask: [.borderless, .nonactivatingPanel],
                            backing: .buffered, defer: false)
    panel.isOpaque = false
    panel.backgroundColor = .clear
    panel.install(IslandView(model: model))
    panel.apply(layout, expanded: model.expanded, display: false)
    guard let host = panel.contentView?.subviews.first else { throw CocoaError(.fileReadCorruptFile) }
    host.layoutSubtreeIfNeeded()
    host.displayIfNeeded()
    precondition(!panel.isVisible && host.bounds.size == layout.frame.size)
    let size = host.bounds.size
    guard let image = NSBitmapImageRep(bitmapDataPlanes: nil,
                                       pixelsWide: Int(size.width) * scale, pixelsHigh: Int(size.height) * scale,
                                       bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                                       bytesPerRow: 0, bitsPerPixel: 0) else { throw CocoaError(.fileWriteUnknown) }
    image.size = size
    host.cacheDisplay(in: host.bounds, to: image)
    guard let result = image.representation(using: .png, properties: [:]) else { throw CocoaError(.fileWriteUnknown) }
    return result
}

private func verifyShiftClock() {
    var taipei = Calendar(identifier: .gregorian)
    taipei.timeZone = TimeZone(identifier: "Asia/Taipei")!
    var losAngeles = Calendar(identifier: .gregorian)
    losAngeles.timeZone = TimeZone(identifier: "America/Los_Angeles")!
    let formatter = ISO8601DateFormatter()
    func check(_ localTime: String, _ calendar: Calendar, _ shift: PostalShift, next: String) {
        let instant = formatter.date(from: localTime)!
        let expectedBoundary = formatter.date(from: next)!
        precondition(PostalShift.at(instant, calendar: calendar) == shift, localTime)
        precondition(PostalShift.nextBoundary(after: instant, calendar: calendar) == expectedBoundary, next)
    }
    check("2026-12-01T06:59:59+08:00", taipei, .night, next: "2026-12-01T07:00:00+08:00")
    check("2026-12-01T07:00:00+08:00", taipei, .day, next: "2026-12-01T19:00:00+08:00")
    check("2026-12-01T18:59:59+08:00", taipei, .day, next: "2026-12-01T19:00:00+08:00")
    check("2026-12-01T19:00:00+08:00", taipei, .night, next: "2026-12-02T07:00:00+08:00")
    // The same instant is noon in Taipei and the previous evening in Los Angeles.
    check("2026-12-01T04:00:00Z", taipei, .day, next: "2026-12-01T19:00:00+08:00")
    check("2026-12-01T04:00:00Z", losAngeles, .night, next: "2026-12-01T07:00:00-08:00")
    // These two nights last eleven and thirteen hours on the local civil clock.
    check("2026-03-07T19:00:00-08:00", losAngeles, .night, next: "2026-03-08T07:00:00-07:00")
    check("2026-10-31T19:00:00-07:00", losAngeles, .night, next: "2026-11-01T07:00:00-08:00")
}

private func verifyTwilight() {
    for step in 0...100 {
        let progress = Double(step) / 100
        let dusk = PostalClockReading(minuteOfDay: 1050 + 90 * progress)
        let dawn = PostalClockReading(minuteOfDay: 420 - 60 * progress)
        let replay = PostalClockReading.playback(elapsed: PostalClockReading.playbackDuration * progress)
        precondition(abs(dusk.lightProgress - progress) < 0.00001)
        precondition(abs(dawn.lightProgress - progress) < 0.00001)
        precondition(abs(dusk.minuteOfDay - replay.minuteOfDay) < 0.00001)
    }
    let production = "local.prototype.task-island"
    let demo = production + ".attention-preview"
    precondition(PostalTimeMode.launchMode(bundleID: production, value: "play") == nil)
    precondition(PostalTimeMode.launchMode(bundleID: demo, value: nil) == nil)
    precondition(PostalTimeMode.launchMode(bundleID: demo, value: "dusk") == .dusk)
}

private func verifyPostalArt() throws {
    var previousSize: CGSize?
    var sceneData = Set<Data>()
    for shift in PostalShift.allCases {
        guard let sceneURL = Bundle.main.url(forResource: shift.resource, withExtension: "png") else {
            throw CocoaError(.fileNoSuchFile, userInfo: [NSFilePathErrorKey: shift.resource])
        }
        let data = try Data(contentsOf: sceneURL)
        guard let scene = NSBitmapImageRep(data: data), scene.pixelsHigh > 0 else {
            throw CocoaError(.fileReadCorruptFile, userInfo: [NSFilePathErrorKey: shift.resource])
        }
        let size = CGSize(width: scene.pixelsWide, height: scene.pixelsHigh)
        precondition((2.5...2.7).contains(size.width / size.height))
        precondition(previousSize == nil || previousSize == size, "The building must keep its framing at shift change")
        previousSize = size
        sceneData.insert(data)
    }
    precondition(sceneData.count == 2, "The shifts require distinct building artwork")
    for name in ["call", "sort", "rest", "read", "work", "idle", "postmark", "ledger", "calling", "working"] {
        guard let url = Bundle.main.url(forResource: name, withExtension: "png", subdirectory: "PostalArt"),
              let sprite = NSImage(contentsOf: url), sprite.isValid else {
            throw CocoaError(.fileReadCorruptFile, userInfo: [NSFilePathErrorKey: "PostalArt/\(name).png"])
        }
    }
}

private func verifyPostalGestures() throws {
    let feed = fixtureFeed(states: ["waiting", "running"], zero: false)
    precondition(PostalGesture.matching(pose: "call", task: feed.tasks[0]) == .wave)
    precondition(PostalGesture.matching(pose: "read", task: feed.tasks[1]) == .turnPage)
    precondition(PostalGesture.matching(pose: "read", task: feed.tasks[0]) == nil)
    precondition(PostalGesture.matching(pose: "idle", task: feed.tasks[1]) == nil)
    let thinking = try JSONDecoder().decode(LiveTask.self, from: Data(#"{"id":"test","project":"test","status":"running","activity":"正在思考","updatedAt":""}"#.utf8))
    precondition(PostalGesture.matching(pose: PostalArt.workingPose(thinking.activity), task: thinking) == nil)

    let wave = PostalGesture.wave.timing
    let turn = PostalGesture.turnPage.timing
    precondition(wave.frames.map(\.name) == ["call-1", "call-2", "call-1"])
    precondition(turn.frames.map(\.name) == ["read-1", "read-2", "read-3"])
    precondition(wave.lead + wave.frames.reduce(0) { $0 + $1.hold } < turn.lead)
    precondition(turn.lead + turn.frames.reduce(0) { $0 + $1.hold } < 8_000)
    for gesture in PostalGesture.allCases {
        let timing = gesture.timing
        precondition(timing.rest > 9 * timing.frames.reduce(0) { $0 + $1.hold })
        let assets = Set([gesture.rawValue] + timing.frames.map(\.name))
        var frames = Set<Data>()
        var feet = Set<Data>()
        for asset in assets {
            guard let image = PostalArt.image(asset)?.cgImage(forProposedRect: nil, context: nil, hints: nil),
                  image.width == 64, image.height == 80,
                  let bitmap = CGContext(data: nil, width: 64, height: 80, bitsPerComponent: 8,
                                         bytesPerRow: 256, space: CGColorSpaceCreateDeviceRGB(),
                                         bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue),
                  let pixels = bitmap.data else { throw CocoaError(.fileReadCorruptFile, userInfo: [NSFilePathErrorKey: asset]) }
            bitmap.draw(image, in: CGRect(x: 0, y: 0, width: 64, height: 80))
            let rgba = Data(bytes: pixels, count: 256 * 80)
            frames.insert(rgba)
            feet.insert(Data(rgba.suffix(256 * 18)))
        }
        precondition(frames.count == assets.count && feet.count == 1, "Frames must move the prop and keep both feet planted")
    }
}

private func saveDetail(_ model: Model, as filename: String, in directory: URL) throws -> Data {
    model.expanded = true
    model.enter(.shelf)
    precondition(model.page == .usage)
    let data = try roomPNG(model, notch: false, scale: 2)
    try data.write(to: directory.appendingPathComponent(filename), options: .atomic)
    model.show(.room)
    return data
}

func checkRoom(at directory: URL) throws {
    NSApplication.shared.setActivationPolicy(.prohibited)
    verifyShiftClock()
    verifyTwilight()
    try verifyPostalArt()
    try verifyPostalGestures()
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    let legacyData = Data(#"{"schema":1,"tasks":[],"usage":{"timezone":"Asia/Taipei","today":{"total":24}}}"#.utf8)
    let legacy = Model()
    legacy.postalShift = .night
    legacy.feed = try JSONDecoder().decode(Feed.self, from: legacyData)
    legacy.link = .connected
    legacy.usagePeriod = .all
    precondition(legacy.roomPeriod == .day && legacy.spoolUsage == [24, nil, nil, nil])
    _ = try saveDetail(legacy, as: "detail-legacy.png", in: directory)
    var detailImages = Set<Data>()
    let states = [("running", ["running"]), ("waiting", ["running", "waiting"]),
                  ("waiting-only", ["waiting"]), ("idle", []), ("offline", [])]
    var images = Set<Data>()
    for (name, statuses) in states {
        let model = Model()
        model.postalShift = .night
        model.expanded = true
        model.link = name == "offline" ? .unavailable : .connected
        model.feed = name == "offline" ? nil : fixtureFeed(states: statuses, zero: statuses.isEmpty)
        precondition(model.activeCount == statuses.count)
        if name == "waiting" {
            precondition(model.primary?.requestKey == "fixture-1:request" && model.primary?.canReveal == true)
            precondition(model.primary?.sourceID == "codex" && model.firstRunning?.sourceID == "claude")
            precondition(model.waitingTasks.map(\.id) == ["fixture-1"] && model.runningCount == 1)
            var shiftImages = Set<Data>()
            for shift in [PostalShift.day, .night] {
                model.postalShift = shift
                precondition(model.page == .room && model.expanded)
                precondition(model.primary?.sourceID == "codex" && model.firstRunning?.sourceID == "claude")
                precondition(model.primary?.requestKey == "fixture-1:request" && model.spoolUsage == [820_000, 420_000, 0, 0])
                let phaseImage = try roomPNG(model, notch: false, scale: 2)
                try phaseImage.write(to: directory.appendingPathComponent("postal-\(shift.rawValue).png"), options: .atomic)
                shiftImages.insert(phaseImage)
            }
            for stage in PostalBuildingLight.stages.dropFirst().dropLast() {
                model.clockReading = PostalClockReading(minuteOfDay: 1050 + 90 * stage.progress)
                precondition(model.primary?.requestKey == "fixture-1:request" && model.firstRunning?.sourceID == "claude")
                let image = try roomPNG(model, notch: false, scale: 2)
                try image.write(to: directory.appendingPathComponent(stage.image + ".png"), options: .atomic)
                shiftImages.insert(image)
            }
            precondition(shiftImages.count == PostalBuildingLight.stages.count, "Each lighting stage must render distinctly")
            model.enter(.shelf)
            model.selectedAgent = "claude"
            model.usagePeriod = .week
            model.postalShift = .day
            precondition(model.page == .usage && model.selectedAgent == "claude" && model.roomPeriod == .week)
            precondition(model.spoolUsage == [2_460_000, 1_260_000, 0, 0])
            model.selectedAgent = nil
            model.postalShift = .night
            model.show(.room)
            for (period, factor) in [(UsagePeriod.day, 1), (.week, 3), (.month, 5), (.all, 8)] {
                model.usagePeriod = period
                precondition(model.spoolUsage == [820_000 * factor, 420_000 * factor, 0, 0])
                precondition(model.feed?.usage.stats(period)?.total == 1_240_000 * factor)
                if period == .day || period == .all {
                    detailImages.insert(try saveDetail(model, as: "detail-\(period.rawValue).png", in: directory))
                }
            }
            let claude = model.feed?.sources.first { $0.id == "claude" }
            precondition(claude?.partialPeriods == ["all"] && claude?.stats(.all)?.total == 3_360_000)
            precondition(model.feed?.sources.first { $0.id == "codex" }?.partialPeriods == [])
            model.selectedAgent = "claude"
            detailImages.insert(try saveDetail(model, as: "detail-claude-partial.png", in: directory))
            model.selectedAgent = nil
            model.usagePeriod = .day
            precondition(model.page == .room)
            for (station, destination) in [(RoomStation.door, IslandPage.requests), (.desk, .activity), (.shelf, .usage)] {
                model.enter(station)
                precondition(model.page == destination)
                model.show(.room)
                precondition(model.page == .room)
            }
        }
        if name == "idle" { precondition(model.spoolUsage == [0, 0, 0, 0] && model.waitingTasks.isEmpty) }
        if name == "offline" {
            model.enter(.shelf)
            precondition(model.page == .room && model.spoolUsage == [nil, nil, nil, nil])
            precondition(model.feed == nil && model.activity == LinkState.unavailable.message)
        }
        let data = try roomPNG(model, notch: false, scale: 2)
        try data.write(to: directory.appendingPathComponent("\(name).png"), options: .atomic)
        images.insert(data)
        if name == "waiting" {
            for expanded in [true, false] {
                model.expanded = expanded
                let notch = try roomPNG(model, notch: true, scale: 2)
                try notch.write(to: directory.appendingPathComponent(expanded ? "notch-open.png" : "notch-compact.png"),
                                options: .atomic)
            }
        }
    }
    precondition(images.count == states.count, "Room states must render distinct images")
    precondition(detailImages.count == 3, "Day, all-time and single-source detail must render distinct images")
    print("Verified local day/night boundaries, DST and both native postal shifts, dashboard states, scaled notch and usage details.")
}
