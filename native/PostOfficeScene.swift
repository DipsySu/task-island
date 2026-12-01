import SwiftUI

enum PostalArt {
    static let poses = ["call", "sort", "rest", "read", "work", "idle"]
    private static let images: [String: NSImage] = {
        var images = [String: NSImage]()
        let gestureFrames = Set(PostalGesture.allCases.flatMap { $0.timing.frames.map(\.name) })
        let buildings = PostalBuildingLight.stages.map { $0.image }
        for name in poses + gestureFrames + ["postmark", "day-stamp", "ledger", "calling", "working"] + buildings {
            let directory: String? = buildings.contains(name) ? nil : "PostalArt"
            if let url = Bundle.main.url(forResource: name, withExtension: "png", subdirectory: directory),
               let image = NSImage(contentsOf: url) { images[name] = image }
        }
        return images
    }()
    static func image(_ name: String) -> NSImage? { images[name] }
    static func workingPose(_ activity: String) -> String {
        ["读取", "查看", "搜索", "查找", "查资料", "整理上下文", "思考"].contains(where: activity.contains) ? "read" : "work"
    }
}

enum PostalGesture: String, CaseIterable {
    case wave = "call", turnPage = "read"

    typealias Frame = (name: String, hold: UInt64)

    // Milliseconds. Each sprite sleeps through its rest, then wakes only at frame boundaries.
    var timing: (lead: UInt64, frames: [Frame], rest: UInt64) {
        switch self {
        case .wave:
            return (650, [("call-1", 160), ("call-2", 270), ("call-1", 180)], 8_000)
        case .turnPage:
            return (3_450, [("read-1", 210), ("read-2", 300), ("read-3", 240)], 11_000)
        }
    }

    static func matching(pose: String, task: LiveTask) -> PostalGesture? {
        if pose == "call", task.waiting { return .wave }
        if pose == "read", task.status == "running",
           ["读", "阅", "查看文件"].contains(where: task.activity.contains) { return .turnPage }
        return nil
    }
}

private struct AnimatedPostalClerk: View {
    let gesture: PostalGesture
    @State private var frame: String?

    var body: some View {
        PostalImage(frame ?? gesture.rawValue)
            .task {
                let timing = gesture.timing
                do {
                    try await Task.sleep(nanoseconds: timing.lead * 1_000_000)
                    while !Task.isCancelled {
                        for step in timing.frames {
                            frame = step.name
                            try await Task.sleep(nanoseconds: step.hold * 1_000_000)
                        }
                        frame = nil
                        try await Task.sleep(nanoseconds: timing.rest * 1_000_000)
                    }
                } catch { /* Leaving the room or replacing this task cancels its sleep. */ }
            }
    }
}

struct PostalImage: View {
    let name: String
    init(_ name: String) { self.name = name }
    var body: some View {
        if let image = PostalArt.image(name) {
            Image(nsImage: image).resizable()
                .interpolation(name.hasPrefix("post-office-") ? .high : .none).scaledToFit()
        }
    }
}

/// Registered lighting studies of one building. Each successive lamp lights its own bay.
struct PostalBuildingLight: View {
    static let stages: [(progress: Double, image: String)] = [
        (0, PostalShift.day.resource),
        (0.24, "post-office-sunset"),
        (0.42, "post-office-blue-hour"),
        (0.58, "post-office-door-lit"),
        (0.76, "post-office-sorting-lit"),
        (1, PostalShift.night.resource)
    ]
    let progress: Double

    var body: some View {
        let stops = Self.stages
        let upperIndex = stops.firstIndex { $0.progress > progress } ?? stops.count
        let lower = stops[max(0, upperIndex - 1)]
        ZStack {
            PostalImage(lower.image)
            if upperIndex < stops.count, progress > lower.progress {
                let upper = stops[upperIndex]
                let t = (progress - lower.progress) / (upper.progress - lower.progress)
                PostalImage(upper.image).opacity(t * t * (3 - 2 * t))
            }
        }.accessibilityHidden(true).allowsHitTesting(false)
    }
}

struct PostOfficeScene: View {
    @ObservedObject var model: Model
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var panelVisible = false
    private var waiting: LiveTask? { model.waitingTasks.first }
    private var working: LiveTask? { model.firstRunning }
    private var secondWorker: LiveTask? {
        guard waiting == nil else { return nil }
        return model.tasks.lazy.filter { $0.status == "running" }.dropFirst().first
    }
    private var connected: Bool { model.link == .connected && model.feed != nil }

    var body: some View {
        GeometryReader { box in
            let ratio: CGFloat = 366.0 / 141
            let width = min(box.size.width, box.size.height * ratio)
            let height = width / ratio
            ZStack(alignment: .topLeading) {
                PostalBuildingLight(progress: model.lightProgress).frame(width: width, height: height)
                if connected {
                    clerk(waiting != nil ? "call" : (secondWorker == nil ? "rest" : "sort"),
                          task: waiting ?? secondWorker, fallback: "收件处",
                          x: 0.30, foot: 0.88, size: CGSize(width: width, height: height))
                    clerk(working.map { PostalArt.workingPose($0.activity) } ?? "idle",
                          task: working, fallback: "阅览席",
                          x: 0.71, foot: 0.87, size: CGSize(width: width, height: height))
                }
                HStack(spacing: 0) {
                    sceneButton(secondWorker == nil ? "查看待签收请求" : "查看并行活动",
                                help: (waiting ?? secondWorker)?.title ?? "当前没有待签收请求",
                                action: { model.enter(secondWorker == nil ? .door : .desk) })
                    sceneButton("查看会话活动", help: working.map { model.sourceLabel($0) + " · " + $0.activity } ?? "查看最近活动",
                                action: { model.enter(.desk) })
                }.frame(width: width, height: height).disabled(!connected)
            }
            .saturation(connected ? 1 : 0.17).opacity(connected ? 1 : 0.62)
            .position(x: box.size.width / 2, y: box.size.height / 2)
        }
        .onAppear {
            panelVisible = NSApp.windows.contains { $0 is IslandPanel && $0.occlusionState.contains(.visible) }
        }
        .onReceive(NotificationCenter.default.publisher(for: NSWindow.didChangeOcclusionStateNotification)) { note in
            if let panel = note.object as? IslandPanel { panelVisible = panel.occlusionState.contains(.visible) }
        }
    }

    private func clerk(_ pose: String, task: LiveTask?, fallback: String, x: CGFloat, foot: CGFloat,
                       size: CGSize) -> some View {
        let h = size.height * 0.53
        return ZStack(alignment: .topLeading) {
            Ellipse()
                .fill(Color(red: 0.09, green: 0.06, blue: 0.11).opacity(0.62))
                .frame(width: h * 0.39, height: h * 0.075)
                .blur(radius: 1)
                .position(x: size.width * x - h * 0.035, y: size.height * foot - h * 0.04)
            Group {
                if panelVisible, !reduceMotion, let task = task, let gesture = PostalGesture.matching(pose: pose, task: task) {
                    AnimatedPostalClerk(gesture: gesture)
                        .id([task.sourceID, task.id, task.requestId ?? "", gesture.rawValue])
                } else {
                    PostalImage(pose)
                }
            }
                .frame(width: size.width * 0.255, height: h, alignment: .bottom)
                .position(x: size.width * x, y: size.height * foot - h / 2)
            Text(task.map(model.sourceLabel) ?? fallback).font(.system(size: 10, weight: .semibold, design: .monospaced))
                .foregroundColor(Color(red: 0.18, green: 0.12, blue: 0.13))
                .padding(.horizontal, 5).padding(.vertical, 2)
                .background(RoundedRectangle(cornerRadius: 2).fill(Color(red: 0.94, green: 0.77, blue: 0.58)))
                .overlay(RoundedRectangle(cornerRadius: 2).strokeBorder(Color(red: 0.43, green: 0.28, blue: 0.20), lineWidth: 1))
                .position(x: size.width * x, y: size.height * 0.21)
        }.accessibilityHidden(true).allowsHitTesting(false)
    }

    private func sceneButton(_ label: String, help: String, action: @escaping () -> Void) -> some View {
        Button(action: action) { Color.clear.contentShape(Rectangle()) }
            .buttonStyle(.plain).accessibilityLabel(label).help(help)
    }
}
