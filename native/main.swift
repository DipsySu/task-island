import AppKit
import SwiftUI

struct Layout {
    let frame: CGRect
    let row: CGFloat
    let gap: CGFloat
    let leftWidth: CGFloat
    enum Position { case notch, menuBar, floating }
    let position: Position
    var docked: Bool { position == .notch }

    static func measure(screen: CGRect, visible: CGRect, topInset: CGFloat,
                        topLeft: CGRect?, topRight: CGRect?, preferNotch: Bool,
                        bodyHeight: CGFloat, statusAnchor: CGRect? = nil) -> Layout {
        if preferNotch, topInset > 0, let left = topLeft, let right = topRight,
           !left.isEmpty, !right.isEmpty, right.minX > left.maxX {
            let leftWidth = min(99, left.width)
            let rightWidth = min(118, right.width)
            let gap = right.minX - left.maxX
            // Use the vertical band shared by both camera wings. A visible menu bar
            // can reserve a smaller band than the camera inset under display scaling.
            let wingDepth = screen.maxY - max(left.minY, right.minY)
            let reservedTop = screen.maxY - visible.maxY
            // The reveal edge of an auto-hidden menu bar is not a usable menu row.
            // Round inward: NSWindow may round a fractional height up to a whole point.
            let menuDepth = reservedTop > 1 ? reservedTop : topInset
            let row = min(topInset, wingDepth, menuDepth).rounded(.down)
            let height = row + bodyHeight
            let frame = CGRect(x: left.maxX - leftWidth, y: screen.maxY - height,
                               width: leftWidth + gap + rightWidth, height: height)
            return Layout(frame: frame, row: row, gap: gap, leftWidth: leftWidth, position: .notch)
        }
        if preferNotch {
            var frame = CGRect.zero
            if bodyHeight > 0, let anchor = statusAnchor, !anchor.isEmpty {
                let width = min(390, visible.width)
                let height = bodyHeight + 32
                let top = min(anchor.minY, visible.maxY).rounded(.down)
                let x = min(max(anchor.midX - width / 2, visible.minX), visible.maxX - width)
                frame = CGRect(x: x.rounded(), y: top - height, width: width, height: height)
            }
            return Layout(frame: frame, row: 0, gap: 0, leftWidth: 0, position: .menuBar)
        }
        let width = min(bodyHeight > 0 ? 390 : 360, visible.width)
        let height = 35 + bodyHeight
        let top = min(visible.maxY, screen.maxY - topInset) - 7
        return Layout(frame: CGRect(x: visible.midX - width / 2, y: top - height,
                                    width: width, height: height), row: 35,
                      gap: 0, leftWidth: min(102, width / 2), position: .floating)
    }
}

enum IslandPage { case room, activity, requests, usage }
enum RoomStation: String { case door, desk, shelf }

final class Model: ObservableObject {
    @Published var clockReading = PostalClockReading.at(Date())
    var postalShift: PostalShift {
        get { clockReading.shift }
        set { clockReading = PostalClockReading(minuteOfDay: newValue == .day ? 720 : 1260) }
    }
    var lightProgress: Double { clockReading.lightProgress }
    var displayedClockMinutes: Int { Int(clockReading.minuteOfDay) }
    let initialPreviewTime = PostalTimeMode.launchMode(bundleID: Bundle.main.bundleIdentifier,
        value: ProcessInfo.processInfo.environment["TASKISLAND_PREVIEW_CLOCK"])
    var timePreviewEnabled: Bool { initialPreviewTime != nil }
    @Published private(set) var previewTimeMode: PostalTimeMode = .live
    private var playbackStarted: TimeInterval = 0
    var previewTimeSelected: () -> Void = {}

    func selectPreviewTime(_ mode: PostalTimeMode) {
        guard timePreviewEnabled else { return }
        previewTimeMode = mode
        switch mode {
        case .live: clockReading = .at(Date())
        case .day: clockReading = PostalClockReading(minuteOfDay: 720)
        case .dusk: clockReading = PostalClockReading(minuteOfDay: 1095)
        case .night: clockReading = PostalClockReading(minuteOfDay: 1260)
        case .play:
            playbackStarted = ProcessInfo.processInfo.systemUptime
            clockReading = .playback(elapsed: 0)
        }
        previewTimeSelected()
    }

    func tickClock(now: Date, uptime: TimeInterval) -> Date? {
        switch previewTimeMode {
        case .live:
            let reading = PostalClockReading.at(now)
            if clockReading != reading { clockReading = reading }
            return reading.nextLiveUpdate(after: now, showingMinutes: timePreviewEnabled)
        case .play:
            let elapsed = uptime - playbackStarted
            clockReading = .playback(elapsed: elapsed)
            if elapsed >= PostalClockReading.playbackDuration {
                previewTimeMode = .night
                return nil
            }
            return now.addingTimeInterval(1.0 / 15)
        case .day, .dusk, .night: return nil
        }
    }
    @Published var page: IslandPage = .room
    @Published var selectedAgent: String?
    @Published var usagePeriod: UsagePeriod = .day
    var relayout: () -> Void = {}
    func show(_ next: IslandPage) {
        page = next
        relayout()
    }
    func enter(_ station: RoomStation) {
        guard link == .connected, feed != nil else { return }
        switch station {
        case .door: show(.requests)
        case .desk: show(.activity)
        case .shelf: show(.usage)
        }
    }
    @Published var link: LinkState = .connecting
    @Published var feed: Feed?
    @Published var expanded = false
    @Published var diagnostic: String?
    @Published var feedback: String?
    @Published var layout = Layout(frame: .zero, row: 35, gap: 0, leftWidth: 99, position: .floating)
    var toggle: () -> Void = {}
    var showSettings: () -> Void = {}
    var reveal: (LiveTask) -> Void = { _ in }
    var retry: () -> Void = {}

    var tasks: [LiveTask] { feed?.orderedTasks ?? [] }
    var primary: LiveTask? { tasks.first }
    var activeCount: Int { tasks.filter { $0.waiting || $0.status == "running" }.count }
    var waitingTasks: [LiveTask] { tasks.filter(\.waiting) }
    var runningCount: Int { tasks.filter { $0.status == "running" }.count }
    var firstRunning: LiveTask? { tasks.first { $0.status == "running" } }
    func sourceLabel(_ task: LiveTask) -> String {
        feed?.sources.first { $0.id == task.sourceID }?.label ?? task.sourceID
    }
    var roomPeriod: UsagePeriod { feed?.usage.periods == nil ? .day : usagePeriod }
    static let spoolIDs = ["codex", "claude", "grok", "agy"]
    var spoolUsage: [Int?] {
        Self.spoolIDs.map { id in feed?.sources.first { $0.id == id }?.stats(roomPeriod)?.total }
    }
    var title: String { primary?.title ?? "任务岛" }
    var activity: String {
        guard link == .connected else { return link.message }
        return primary?.activity ?? "暂无活动"
    }
    var summary: String { title + " · " + activity }
    var bodyHeight: CGFloat {
        guard expanded else { return 0 }
        if link != .connected || page == .room { return PostalDashboard.height(model: self) }
        if page == .usage { return UsageDetailConsole.height(model: self) }
        if page == .requests { return 45 + CGFloat(min(max(waitingTasks.count, 1), 4)) * 42 + (feedback == nil ? 0 : 18) }
        let rows = CGFloat(min(max(tasks.count, 1), 4))
        return 64 + rows * 42 + (feedback == nil ? 0 : 18)
    }
}

private let softText = Color(white: 0.78)

func tokenText(_ count: Int?) -> String {
    guard let count = count else { return "—" }
    guard count >= 1_000 else { return String(count) }
    for (unit, suffix) in [(1_000_000_000, "B"), (1_000_000, "M"), (1_000, "K")] where count >= unit {
        let figure = Double(count) / Double(unit)
        let places = figure < 10 ? 2 : (figure < 100 ? 1 : 0)
        return figure.formatted(.number.precision(.fractionLength(0...places))) + suffix
    }
    return String(count)
}

struct IslandView: View {
    @ObservedObject var model: Model
    private var palette: PostalPalette { model.postalPalette }

    private var topBand: Color {
        if model.layout.docked { return .black }
        return palette.tint(0x24362E, model.expanded ? 0x1A1B30 : 0x0B0B13)
    }

    private func symbol(_ task: LiveTask?) -> String {
        switch task?.status {
        case "waiting": return "questionmark.circle.fill"
        case "running": return "chart.bar.fill"
        case "completed": return "checkmark.circle"
        case "stopped": return "pause.circle"
        default: return model.link == .connected ? "circle.dotted" : "antenna.radiowaves.left.and.right"
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            if model.layout.position != .menuBar { primaryTask.background(topBand) }
            if model.expanded {
                Group {
                    if model.link != .connected || model.page == .room {
                        PostalDashboard(model: model)
                    } else if let feed = model.feed, model.page == .usage {
                        UsageDetailConsole(model: model, feed: feed)
                    } else if let feed = model.feed {
                        VStack(alignment: .leading, spacing: 0) {
                            switcher
                            if model.page == .requests { requestsList }
                            else { activityList(feed) }
                        }.padding(.horizontal, 13).padding(.top, 8)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .frame(height: model.bodyHeight, alignment: .top)
                if model.layout.position == .menuBar {
                    HStack {
                        Spacer()
                        Button(action: model.showSettings) {
                            Label("设置", systemImage: "gearshape").font(.system(size: 12))
                        }.buttonStyle(.plain)
                    }.foregroundColor(palette.secondaryInk).padding(.horizontal, 14).frame(height: 32)
                }
            }
        }
        .foregroundColor(palette.ink).lineLimit(1)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .background(model.expanded ? palette.surface : topBand)
        .clipShape(ShellShape(attached: model.layout.docked))
        .ignoresSafeArea()
        .environment(\.colorScheme, palette.scheme)
    }

    private var primaryTask: some View {
        let docked = model.layout.docked
        let glyph = PostalSignal(connected: model.link == .connected, status: model.primary?.status)
        let titleColor = Color(red: 0.97, green: 0.92, blue: 0.84)
        let activityColor = glyph == .calling ? Color(red: 1.0, green: 0.79, blue: 0.48) : softText
        return Button(action: model.toggle) {
            HStack(spacing: 0) {
                HStack(spacing: docked ? 4 : 8) {
                    Image(nsImage: glyph.image).resizable()
                        .interpolation(glyph == .calling || glyph == .working ? .none : .high)
                        .frame(width: docked ? 17 : 21, height: docked ? 16 : 20)
                        .accessibilityHidden(true)
                    Text(model.title).font(.system(size: docked ? 12 : 13, weight: .semibold))
                        .foregroundColor(titleColor).truncationMode(.tail)
                }
                .padding(.leading, docked ? 6 : 9).padding(.trailing, docked ? 3 : 8)
                .frame(width: docked ? model.layout.leftWidth : model.layout.frame.width * 0.52, alignment: .leading)
                .clipped()
                if docked {
                    Color.clear.frame(width: model.layout.gap).accessibilityHidden(true)
                }
                HStack(spacing: 4) {
                    if docked, let task = model.firstRunning {
                        PostalImage(PostalArt.workingPose(task.activity))
                            .frame(width: 17, height: min(22, model.layout.row))
                            .accessibilityHidden(true)
                    }
                    Text(model.activity).font(.system(size: 12))
                        .foregroundColor(activityColor).minimumScaleFactor(0.83)
                    Spacer(minLength: 0)
                    if model.activeCount > 1 {
                        Text("+\(model.activeCount - 1)").font(.system(size: 10, weight: .medium))
                            .foregroundColor(titleColor).monospacedDigit()
                    }
                    if !docked {
                        Image(systemName: model.expanded ? "chevron.up" : "chevron.down")
                            .font(.system(size: 9, weight: .semibold)).foregroundColor(softText)
                            .accessibilityHidden(true)
                    }
                }.padding(.leading, 5).padding(.trailing, docked ? 8 : 12)
            }
            .frame(height: model.layout.row).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(model.summary)
        .accessibilityHint(model.expanded ? "收起详情" : "展开详情")
    }

    private func agentColor(_ id: String) -> Color {
        switch id {
        case "claude": return palette.text(0x874029, 0xF5A885)
        case "grok": return palette.text(0x574D66, 0xC9CEE3)
        case "agy": return palette.text(0x2E5E85, 0x91BAFF)
        default: return palette.workInk
        }
    }

    private func tab(_ page: IslandPage, _ title: String) -> some View {
        Button(title) { model.show(page) }
            .buttonStyle(.plain)
            .font(.system(size: 11, weight: .semibold))
            .padding(.horizontal, 9).padding(.vertical, 3)
            .foregroundColor(model.page == page ? palette.ink : palette.secondaryInk)
            .background(Capsule().fill(model.page == page ? palette.ink.opacity(0.12) : Color.clear))
            .accessibilityAddTraits(model.page == page ? .isSelected : [])
    }

    private var switcher: some View {
        HStack(spacing: 2) {
            Button(action: { model.show(.room) }) {
                HStack(spacing: 3) {
                    Image(systemName: "chevron.left").font(.system(size: 10, weight: .semibold))
                    Text("邮局").font(.system(size: 11, weight: .medium))
                }.padding(.horizontal, 3).frame(minHeight: 22).contentShape(Rectangle())
            }.buttonStyle(.plain).foregroundColor(palette.secondaryInk)
                .accessibilityLabel("返回" + model.postalTitle).help("返回" + model.postalTitle)
            Divider().frame(height: 11).padding(.horizontal, 5)
            if model.page == .requests {
                Image(systemName: "bell").font(.system(size: 10)).foregroundColor(palette.attentionInk)
                Text("待签收").font(.system(size: 12, weight: .semibold))
            } else {
                tab(.activity, "活动")
                tab(.usage, "用量")
            }
            Spacer()
            Circle().fill(palette.workInk).frame(width: 5, height: 5).accessibilityHidden(true)
            Text("已连接").font(.system(size: 10)).foregroundColor(palette.secondaryInk).padding(.leading, 3)
        }.frame(height: 24)
    }

    private var requestsList: some View {
        VStack(alignment: .leading, spacing: 0) {
            if model.waitingTasks.isEmpty {
                Label("当前没有待处理请求", systemImage: "bell.slash")
                    .font(.system(size: 12)).foregroundColor(palette.secondaryInk).frame(height: 42)
            } else {
                ScrollView(.vertical, showsIndicators: model.waitingTasks.count > 4) {
                    VStack(spacing: 0) {
                        ForEach(model.waitingTasks) { task in taskRow(task) }
                    }
                }.frame(height: CGFloat(min(4, model.waitingTasks.count)) * 42)
            }
            if let feedback = model.feedback {
                Text(feedback).font(.system(size: 11)).foregroundColor(palette.secondaryInk).frame(height: 18)
            }
        }.frame(maxWidth: .infinity, alignment: .leading)
    }

    private func activityList(_ feed: Feed) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            if model.tasks.isEmpty {
                Text("还没有最近的任务").font(.system(size: 12)).foregroundColor(palette.secondaryInk).frame(height: 42)
            } else {
                ScrollView(.vertical, showsIndicators: model.tasks.count > 4) {
                    VStack(spacing: 0) {
                        ForEach(model.tasks) { task in taskRow(task) }
                    }
                }.frame(height: CGFloat(min(4, model.tasks.count)) * 42)
            }
            if let feedback = model.feedback {
                Text(feedback).font(.system(size: 11)).foregroundColor(palette.secondaryInk).frame(height: 18)
            }
            Divider()
            Button(action: { model.usagePeriod = .day; model.show(.usage) }) {
                HStack {
                    Text(feed.usage.partial == true ? "今日已统计 Token" : "今日 Token")
                        .foregroundColor(palette.secondaryInk)
                    Spacer()
                    Text(tokenText(feed.usage.today?.total)).fontWeight(.semibold).monospacedDigit()
                    Image(systemName: "chevron.right").font(.system(size: 9))
                }.font(.system(size: 12)).frame(height: 28).contentShape(Rectangle())
            }.buttonStyle(.plain)
        }
    }

    private func taskRow(_ task: LiveTask) -> some View {
        HStack(spacing: 7) {
            Image(systemName: symbol(task)).font(.system(size: 12, weight: .medium))
                .foregroundColor(task.waiting ? palette.attentionInk : task.status == "running" ? palette.workInk : palette.secondaryInk)
                .frame(width: 16)
            VStack(alignment: .leading, spacing: 3) {
                Text(task.title).font(.system(size: 12, weight: .semibold)).help(task.title)
                HStack(spacing: 4) {
                    Text(model.feed?.sources.first { $0.id == task.sourceID }?.label ?? task.sourceID)
                        .foregroundColor(agentColor(task.sourceID))
                    Text(task.activity).foregroundColor(task.waiting ? palette.attentionInk : palette.secondaryInk)
                        .layoutPriority(1)
                    if task.title != task.project {
                        Text("· " + task.project).foregroundColor(palette.secondaryInk)
                    }
                }.font(.system(size: 11))
            }.frame(maxWidth: .infinity, alignment: .leading)
            VStack(alignment: .trailing, spacing: 1) {
                if task.canReveal {
                    Button(action: { model.reveal(task) }) {
                    if task.waiting {
                        Text("在来源 Mac 打开").font(.system(size: 11, weight: .medium))
                            .foregroundColor(palette.attentionInk).padding(.horizontal, 6).padding(.vertical, 2)
                            .background(RoundedRectangle(cornerRadius: 5).fill(palette.attentionInk.opacity(0.12)))
                    } else {
                        Image(systemName: "arrow.up.right.square").font(.system(size: 13))
                            .foregroundColor(palette.secondaryInk).padding(.horizontal, 2)
                    }
                }.buttonStyle(.plain)
                .help("在来源 Mac 打开这条 Codex 对话")
                .accessibilityLabel("在来源 Mac 打开" + task.title)
                } else if task.waiting {
                    Text("在原会话处理").font(.system(size: 10)).foregroundColor(palette.attentionInk)
                }
                Text(task.tokens?.total == nil ? "用量未上报" : tokenText(task.tokens?.total) + " Token")
                    .foregroundColor(palette.secondaryInk).font(.system(size: 10)).monospacedDigit()
                    .help(task.tokens?.total.map { "此对话共 " + String($0) + " 个 Token" } ?? "此会话未报告用量")
            }
        }.frame(height: 42)
    }
}

struct ShellShape: Shape {
    let attached: Bool
    func path(in rect: CGRect) -> Path {
        let radius = min(14, rect.height / 2)
        if !attached {
            return Path(roundedRect: rect, cornerRadius: radius)
        }
        var path = Path()
        path.move(to: CGPoint(x: rect.minX, y: rect.minY))
        path.addLine(to: CGPoint(x: rect.maxX, y: rect.minY))
        path.addLine(to: CGPoint(x: rect.maxX, y: rect.maxY - radius))
        path.addQuadCurve(to: CGPoint(x: rect.maxX - radius, y: rect.maxY),
                          control: CGPoint(x: rect.maxX, y: rect.maxY))
        path.addLine(to: CGPoint(x: rect.minX + radius, y: rect.maxY))
        path.addQuadCurve(to: CGPoint(x: rect.minX, y: rect.maxY - radius),
                          control: CGPoint(x: rect.minX, y: rect.maxY))
        path.closeSubpath()
        return path
    }
}

final class IslandPanel: NSPanel {
    var allowsDetailFocus = false
    var dismiss: () -> Void = {}
    override var canBecomeKey: Bool { allowsDetailFocus }
    override func cancelOperation(_ sender: Any?) { dismiss() }
    override var canBecomeMain: Bool { false }

    func install(_ content: IslandView) {
        // A root NSHostingView can propagate the previous expanded minimum height to
        // the window during collapse. Let the measured window size drive the host.
        let container = NSView(frame: .zero)
        container.wantsLayer = true
        container.layer?.masksToBounds = true
        let host = IslandHost(rootView: content)
        if #available(macOS 13.0, *) { host.sizingOptions = [] }
        host.frame = container.bounds
        host.autoresizingMask = [.width, .height]
        container.addSubview(host)
        contentView = container
    }

    func apply(_ layout: Layout, expanded: Bool, display: Bool = true) {
        hasShadow = !layout.docked || expanded
        setFrame(layout.frame, display: display, animate: false)
    }

    // AppKit normally moves a window out of the menu bar, including the camera's side areas.
    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect { frameRect }
}

final class IslandHost: NSHostingView<IslandView> {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

final class Controller: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private let model = Model()
    private let panel = IslandPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                                   backing: .buffered, defer: false)
    private var status: NSStatusItem!
    private var preferredDisplay: NSNumber?
    private var collapseJob: DispatchWorkItem?
    private var shiftTimer: Timer?
    private var chime: NSSound?
    private let source = Source()
    private var notified = UserDefaults.standard.stringArray(forKey: "notifiedRequestIDs") ?? []
    private var feedbackJob: DispatchWorkItem?
    private var shown = true
    private var globalClickMonitor: Any?
    private var localEventMonitor: Any?
    private var statusAnchor: CGRect? {
        guard let button = status?.button, let window = button.window else { return nil }
        return window.convertToScreen(button.convert(button.bounds, to: nil))
    }
    private var inNotch = UserDefaults.standard.object(forKey: "preferNotch") as? Bool ?? true
    private var soundOn = UserDefaults.standard.object(forKey: "soundOn") as? Bool ?? true
    private let menu = NSMenu()

    func applicationDidFinishLaunching(_ notification: Notification) {
        let screen = NSScreen.screens.first(where: { $0.safeAreaInsets.top > 0 }) ??
            NSScreen.screens.first(where: { NSMouseInRect(NSEvent.mouseLocation, $0.frame, false) })
        preferredDisplay = screen.flatMap(displayID)
        panel.install(IslandView(model: model))
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.isFloatingPanel = true
        panel.hidesOnDeactivate = false
        panel.isMovable = false
        panel.isReleasedWhenClosed = false
        panel.becomesKeyOnlyIfNeeded = true
        panel.animationBehavior = .none
        panel.level = NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 1)
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.dismiss = { [weak self] in self?.closeDetails() }
        model.relayout = { [weak self] in
            self?.collapseJob?.cancel()
            self?.collapseJob = nil
            self?.refresh()
        }
        model.toggle = { [weak self] in self?.toggleExpansion() }
        model.showSettings = { [weak self] in self?.presentSettings() }
        model.retry = { [weak self] in self?.source.poll() }
        model.reveal = { [weak self] task in self?.reveal(task) }
        source.onUpdate = { [weak self] result in self?.update(result) }
        if let resource = Bundle.main.url(forResource: "attention-chime", withExtension: "wav") {
            chime = NSSound(contentsOf: resource, byReference: false)
        }
        status = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let button = status.button {
            button.image = PostalSignal.offline.image
            button.imagePosition = .imageLeading
            button.toolTip = "任务岛 · 点开详情，右键设置"
            button.target = self
            button.action = #selector(statusClicked(_:))
            button.sendAction(on: [.leftMouseUp, .rightMouseUp])
        }
        menu.delegate = self
        NotificationCenter.default.addObserver(self, selector: #selector(refresh),
                                                name: NSApplication.didChangeScreenParametersNotification, object: nil)
        for name in [Notification.Name.NSSystemTimeZoneDidChange, .NSSystemClockDidChange] {
            NotificationCenter.default.addObserver(self, selector: #selector(clockChanged(_:)), name: name, object: nil)
        }
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(clockChanged(_:)),
                                                         name: NSWorkspace.didWakeNotification, object: nil)
        model.previewTimeSelected = { [weak self] in
            guard let self = self else { return }
            self.model.expanded = true
            self.model.show(.room)
            self.updatePostalShift()
        }
        if let mode = model.initialPreviewTime, mode != .live {
            model.selectPreviewTime(mode)
        } else {
            updatePostalShift()
        }
        refresh()
        source.start()
    }

    @objc private func clockChanged(_ notification: Notification) {
        DispatchQueue.main.async { [weak self] in self?.updatePostalShift() }
    }

    private func updatePostalShift() {
        shiftTimer?.invalidate()
        shiftTimer = nil
        guard let next = model.tickClock(now: Date(), uptime: ProcessInfo.processInfo.systemUptime) else { return }
        let timer = Timer(fire: next, interval: 0, repeats: false) { [weak self] _ in
            self?.updatePostalShift()
        }
        RunLoop.main.add(timer, forMode: .common)
        shiftTimer = timer
    }

    func applicationWillTerminate(_ notification: Notification) {
        shiftTimer?.invalidate()
        NotificationCenter.default.removeObserver(self)
        NSWorkspace.shared.notificationCenter.removeObserver(self)
    }

    private func update(_ result: SourceResult) {
        let changed = result.state != model.link || result.feed != model.feed || result.diagnostic != model.diagnostic
        guard changed else { return }
        model.link = result.state
        model.feed = result.feed
        model.diagnostic = result.diagnostic
        let unseen = (result.feed?.tasks ?? []).compactMap(\.requestKey).filter { !notified.contains($0) }
        if !unseen.isEmpty {
            notified.append(contentsOf: unseen)
            notified = Array(notified.suffix(512))
            UserDefaults.standard.set(notified, forKey: "notifiedRequestIDs")
            if shown {
                let shouldCollapse = !model.expanded || collapseJob != nil
                model.page = .room
                model.expanded = true
                if soundOn { chime?.stop(); _ = chime?.play() }
                if shouldCollapse { collapse(after: 8) }
            }
        }
        refresh()
    }

    private func reveal(_ task: LiveTask) {
        source.reveal(task) { [weak self] ok in
            guard let self = self else { return }
            self.feedbackJob?.cancel()
            self.model.feedback = ok ? "已在来源 Mac 打开对话" : "暂时无法在来源 Mac 打开对话"
            self.refresh()
            let job = DispatchWorkItem { [weak self] in
                self?.model.feedback = nil
                self?.refresh()
            }
            self.feedbackJob = job
            DispatchQueue.main.asyncAfter(deadline: .now() + 3, execute: job)
        }
    }

    private func displayID(_ screen: NSScreen) -> NSNumber? {
        screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber
    }

    private var selectedScreen: NSScreen? {
        NSScreen.screens.first(where: { displayID($0) == preferredDisplay }) ?? NSScreen.main ?? NSScreen.screens.first
    }

    @objc func refresh() {
        guard let screen = selectedScreen else {
            panel.orderOut(nil)
            setDismissMonitors(false)
            return
        }
        let onNotchedDisplay = screen.safeAreaInsets.top > 0 &&
            screen.auxiliaryTopLeftArea != nil && screen.auxiliaryTopRightArea != nil
        let useStatus = inNotch && !onNotchedDisplay
        let summary = String(model.title.prefix(11)) + " · " + model.activity
        if let button = status?.button {
            let glyph = PostalSignal(connected: model.link == .connected, status: model.primary?.status)
            if button.image !== glyph.image { button.image = glyph.image }
            let title = useStatus ? summary : ""
            if button.title != title { button.title = title }
            button.setAccessibilityLabel(useStatus ? model.summary : "任务岛设置")
            button.toolTip = model.summary + " · 点开详情，右键设置"
        }
        let anchor = useStatus ? statusAnchor : nil
        let anchorScreen = anchor.flatMap { rect in NSScreen.screens.first { $0.frame.contains(CGPoint(x: rect.midX, y: rect.midY)) } }
        let layout = Layout.measure(screen: screen.frame, visible: anchorScreen?.visibleFrame ?? screen.visibleFrame,
                                    topInset: screen.safeAreaInsets.top,
                                    topLeft: screen.auxiliaryTopLeftArea, topRight: screen.auxiliaryTopRightArea,
                                    preferNotch: inNotch, bodyHeight: model.bodyHeight, statusAnchor: anchor)
        model.layout = layout
        panel.allowsDetailFocus = layout.position == .menuBar && model.expanded
        guard shown, !layout.frame.isEmpty else {
            panel.orderOut(nil)
            setDismissMonitors(false)
            return
        }
        panel.apply(layout, expanded: model.expanded)
        panel.orderFrontRegardless()
        setDismissMonitors(layout.position == .menuBar)
    }

    @objc private func statusClicked(_ sender: NSStatusBarButton) {
        let event = NSApp.currentEvent
        if event?.type == .rightMouseUp || event?.modifierFlags.contains(.control) == true {
            presentSettings()
        } else if model.layout.position == .menuBar {
            shown = true
            toggleExpansion()
            if model.expanded { panel.makeKeyAndOrderFront(nil) }
        } else {
            presentSettings()
        }
    }

    private func presentSettings() {
        guard let button = status.button else { return }
        if model.layout.position == .menuBar { closeDetails() }
        menu.popUp(positioning: nil, at: NSPoint(x: button.bounds.minX, y: button.bounds.minY), in: button)
    }

    private func closeDetails() {
        guard model.expanded else { return }
        collapseJob?.cancel()
        collapseJob = nil
        model.expanded = false
        refresh()
    }

    private func setDismissMonitors(_ enabled: Bool) {
        if enabled, globalClickMonitor == nil {
            let clicks: NSEvent.EventTypeMask = [.leftMouseDown, .rightMouseDown, .otherMouseDown]
            globalClickMonitor = NSEvent.addGlobalMonitorForEvents(matching: clicks) { [weak self] _ in
                self?.closeDetails()
            }
            localEventMonitor = NSEvent.addLocalMonitorForEvents(matching: [clicks, .keyDown]) { [weak self] event in
                guard let self = self else { return event }
                if event.type == .keyDown {
                    if event.keyCode == 53 {
                        self.closeDetails()
                        return nil
                    }
                } else if event.window !== self.panel && event.window !== self.status.button?.window {
                    self.closeDetails()
                }
                return event
            }
        } else if !enabled {
            if let monitor = globalClickMonitor { NSEvent.removeMonitor(monitor) }
            if let monitor = localEventMonitor { NSEvent.removeMonitor(monitor) }
            globalClickMonitor = nil
            localEventMonitor = nil
        }
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        add("任务岛 · " + model.link.message, nil).isEnabled = false
        if let task = model.primary {
            if task.canReveal { add("在来源 Mac 打开当前对话", #selector(revealPrimary)) }
            add(task.activity, nil).isEnabled = false
        }
        add("立即刷新", #selector(pollNow))
        menu.addItem(.separator())
        add("自动（菜单栏或刘海）", #selector(dock)).state = inNotch ? .on : .off
        add("独立悬浮", #selector(float)).state = inNotch ? .off : .on
        let screenMenu = NSMenu()
        for screen in NSScreen.screens {
            let item = NSMenuItem(title: screen.localizedName, action: #selector(move(_:)), keyEquivalent: "")
            item.target = self
            item.representedObject = displayID(screen)
            item.state = screen == selectedScreen ? .on : .off
            screenMenu.addItem(item)
        }
        add("显示器", nil).submenu = screenMenu
        add("请求提示音", #selector(toggleSound)).state = soundOn ? .on : .off
        menu.addItem(.separator())
        if model.layout.position != .menuBar {
            add(shown ? "隐藏任务岛" : "显示任务岛", #selector(toggleShown))
        }
        add("退出任务岛", #selector(quit))
    }

    @discardableResult
    private func add(_ title: String, _ selector: Selector?) -> NSMenuItem {
        let item = NSMenuItem(title: title, action: selector, keyEquivalent: "")
        item.target = self
        menu.addItem(item)
        return item
    }

    private func toggleExpansion() {
        collapseJob?.cancel()
        collapseJob = nil
        if !model.expanded { model.page = .room }
        model.expanded.toggle()
        refresh()
    }

    private func collapse(after seconds: Double) {
        collapseJob?.cancel()
        let job = DispatchWorkItem { [weak self] in
            guard let self = self else { return }
            self.collapseJob = nil
            self.model.expanded = false
            self.refresh()
        }
        collapseJob = job
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: job)
    }

    @objc private func pollNow() { source.poll() }
    @objc private func revealPrimary() { if let task = model.primary { reveal(task) } }
    @objc private func quit() { NSApp.terminate(nil) }
    @objc private func toggleShown() { shown.toggle(); refresh() }
    @objc private func toggleSound() {
        soundOn.toggle()
        UserDefaults.standard.set(soundOn, forKey: "soundOn")
    }
    @objc private func dock() { setDock(true) }
    @objc private func float() { setDock(false) }
    private func setDock(_ docked: Bool) {
        collapseJob?.cancel()
        collapseJob = nil
        model.expanded = false
        shown = true
        inNotch = docked
        UserDefaults.standard.set(inNotch, forKey: "preferNotch")
        refresh()
    }
    @objc private func move(_ sender: NSMenuItem) {
        preferredDisplay = sender.representedObject as? NSNumber
        shown = true
        refresh()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        shown = true
        if model.layout.position == .menuBar {
            collapseJob?.cancel()
            if !model.expanded { model.page = .room }
            model.expanded = true
        }
        refresh()
        if model.layout.position == .menuBar { panel.makeKeyAndOrderFront(nil) }
        return true
    }
}

if let check = CommandLine.arguments.firstIndex(of: "--check-room") {
    guard CommandLine.arguments.indices.contains(check + 1) else {
        fatalError("--check-room needs an output directory")
    }
    try checkRoom(at: URL(fileURLWithPath: CommandLine.arguments[check + 1], isDirectory: true))
} else if CommandLine.arguments.contains("--check-layout") {
    // Test synthetic displays including one above and one to the left of the primary.
    for origin in [CGPoint.zero, CGPoint(x: -1512, y: 0), CGPoint(x: 100, y: 982)] {
        let frame = CGRect(origin: origin, size: CGSize(width: 1512, height: 982))
        let visible = frame.insetBy(dx: 0, dy: 40)
        let left = CGRect(x: frame.minX, y: frame.maxY - 38, width: 660, height: 38)
        let right = CGRect(x: frame.maxX - 660, y: frame.maxY - 38, width: 660, height: 38)
        for body in [CGFloat(0), 70, 88] {
            let docked = Layout.measure(screen: frame, visible: visible, topInset: 38, topLeft: left, topRight: right,
                                        preferNotch: true, bodyHeight: body)
            precondition(docked.docked && docked.frame.maxY == frame.maxY && docked.row == 38)
            precondition(docked.frame.minX + docked.leftWidth == left.maxX)
            precondition(docked.frame.minX + docked.leftWidth + docked.gap == right.minX)
            let fallback = Layout.measure(screen: frame, visible: visible, topInset: 0, topLeft: nil, topRight: nil,
                                          preferNotch: true, bodyHeight: body)
            precondition(fallback.position == .menuBar && fallback.frame.isEmpty)
            let floating = Layout.measure(screen: frame, visible: visible, topInset: 38, topLeft: left, topRight: right,
                                          preferNotch: false, bodyHeight: body)
            precondition(!floating.docked && floating.frame.maxY < left.minY)
        }
    }
    // Check scaled/unequal screen regions as well as the real AppKit/SwiftUI
    // hosting path. The panel stays ordered out; no test window is shown.
    let app = NSApplication.shared
    app.setActivationPolicy(.prohibited)
    let screen = CGRect(x: -1800, y: 150, width: 1512, height: 982)
    let left = CGRect(x: screen.minX, y: screen.maxY - 38, width: 660, height: 38)
    let right = CGRect(x: screen.maxX - 660, y: screen.maxY - 37.5, width: 660, height: 37.5)
    let model = Model()
    let panel = IslandPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                            backing: .buffered, defer: false)
    panel.install(IslandView(model: model))
    let data = Data(#"{"schema":1,"tasks":[{"id":"019abcde-1111-1111-1111-111111111111","project":"layout-test","status":"waiting","activity":"等你确认","updatedAt":"2026-11-30T01:00:00Z","requestId":"request-1","tokens":{"input":10,"cached":3,"output":2,"reasoning":1,"total":12}}],"usage":{"today":{"input":10,"cached":3,"output":2,"reasoning":1,"total":12},"timezone":"Asia/Taipei"}}"#.utf8)
    model.feed = try! JSONDecoder().decode(Feed.self, from: data)
    model.link = .connected
    precondition(model.primary?.requestKey == "019abcde-1111-1111-1111-111111111111:request-1")
    precondition(model.activity == "等你确认" && model.feed?.usage.today?.total == 12)
    precondition(model.feed?.usage.stats(.day)?.total == 12 && model.feed?.usage.stats(.all) == nil)
    let usageData = Data(#"""
        {"timezone":"Asia/Taipei","today":{"total":12},
         "periods":{"day":null,"week":{"total":21},"month":{"total":34},"all":{"total":55}}}
        """#.utf8)
    let usage = try! JSONDecoder().decode(Feed.Usage.self, from: usageData)
    precondition(UsagePeriod.allCases.map { usage.stats($0)?.total } == [nil, 21, 34, 55])
    for reservedTop in [CGFloat(0), 1, 24, 37.5, 40] {
        let visible = CGRect(x: screen.minX, y: screen.minY, width: screen.width,
                             height: screen.height - reservedTop)
        for expanded in [false, true, false] {
            model.expanded = expanded
            let layout = Layout.measure(screen: screen, visible: visible, topInset: 38,
                                        topLeft: left, topRight: right, preferNotch: true,
                                        bodyHeight: model.bodyHeight)
            model.layout = layout
            panel.apply(layout, expanded: expanded, display: false)
            guard let container = panel.contentView, let host = container.subviews.first else {
                preconditionFailure("Missing island host")
            }
            host.layoutSubtreeIfNeeded()
            precondition(!panel.isVisible && panel.hasShadow == expanded)
            precondition(panel.frame == layout.frame && host.bounds.size == panel.frame.size)
            precondition(panel.contentMinSize.height <= layout.row)
            let rowBottom = screen.maxY - min(37.5, reservedTop <= 1 ? 38 : reservedTop).rounded(.down)
            precondition(panel.frame.maxY == screen.maxY && panel.frame.maxY - layout.row == rowBottom)
            precondition(panel.frame.minY == rowBottom - model.bodyHeight)
        }
    }
    let floating = Layout.measure(screen: screen, visible: screen, topInset: 0,
                                  topLeft: nil, topRight: nil, preferNotch: false, bodyHeight: 0)
    model.layout = floating
    panel.apply(floating, expanded: false, display: false)
    precondition(!panel.isVisible && panel.hasShadow && panel.frame == floating.frame)
    let anchor = CGRect(x: screen.maxX - 105, y: screen.maxY - 25, width: 95, height: 25)
    let visible = CGRect(x: screen.minX, y: screen.minY, width: screen.width, height: screen.height - 25)
    for body in [CGFloat(0), 70, 88] {
        let detail = Layout.measure(screen: screen, visible: visible, topInset: 0, topLeft: nil,
                                    topRight: nil, preferNotch: true, bodyHeight: body, statusAnchor: anchor)
        precondition(detail.position == .menuBar && detail.row == 0)
        if body == 0 { precondition(detail.frame.isEmpty) }
        else {
            precondition(detail.frame.maxY == anchor.minY && visible.contains(detail.frame))
            precondition(detail.frame.height == body + 32 && detail.frame.maxX == visible.maxX)
        }
    }
    print("Passed: native status-item anchoring and collapsed state, notch bounds, manual floating, AppKit panel sizes and shadows.")
} else {
    let app = NSApplication.shared
    let controller = Controller()
    app.setActivationPolicy(.accessory)
    app.delegate = controller
    withExtendedLifetime(controller) { app.run() }
}
