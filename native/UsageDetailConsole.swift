import SwiftUI

/// The rows and the illuminated meter always use the same source-Mac period.
struct UsageDetailConsole: View {
    @ObservedObject var model: Model
    let feed: Feed

    private var palette: PostalPalette { model.postalPalette }
    private var hairline: Color { palette.secondaryInk.opacity(0.32) }
    private var selectorFill: Color { palette.tint(0x576440, 0x5C6182) }
    private var faceplate: [Color] { [palette.surface, palette.instrumentEdge] }
    private var meterWell: [Color] {
        [palette.tint(0xA6A38F, 0x121721), palette.tint(0xBFBDAA, 0x242936)]
    }
    private var unlit: Color { palette.tint(0xCCCABA, 0x38404D) }
    private let stripBackground = Color(red: 0.12, green: 0.13, blue: 0.10)

    static func height(model: Model) -> CGFloat { 246 }

    private var period: UsagePeriod { feed.usage.periods == nil ? .day : model.usagePeriod }
    private var selectedID: String? {
        model.selectedAgent.flatMap { Model.spoolIDs.contains($0) ? $0 : nil }
    }
    private func source(_ id: String) -> AgentUsage? { feed.sources.first { $0.id == id } }
    private var stats: Tokens? {
        if let id = selectedID { return source(id)?.stats(period) }
        return feed.usage.stats(period)
    }
    private var partial: Bool {
        if let id = selectedID {
            guard let agent = source(id), agent.stats(period)?.total != nil else { return true }
            return agent.partialPeriods?.contains(period.rawValue) ?? (agent.status == "partial")
        }
        return feed.usage.partialPeriods?.contains(period.rawValue) ?? (feed.usage.partial == true)
    }
    private var periodName: String {
        switch period {
        case .day: return "今日"
        case .week: return "本周"
        case .month: return "本月"
        case .all: return "累计"
        }
    }
    private func shortName(_ id: String) -> String {
        switch id {
        case "codex": return "Codex"
        case "claude": return "Claude"
        case "grok": return "Grok"
        case "agy": return "AGY"
        default: return id
        }
    }
    private func glow(_ id: String) -> Color {
        switch id {
        case "codex": return Color(red: 1.00, green: 0.80, blue: 0.35)
        case "claude": return Color(red: 0.72, green: 0.81, blue: 0.39)
        case "grok": return Color(red: 0.50, green: 0.75, blue: 0.69)
        default: return Color(red: 0.57, green: 0.71, blue: 0.90)
        }
    }
    private func exact(_ count: Int?) -> String {
        count.map { $0.formatted() + " Token" } ?? "未上报"
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 5) {
                Button(action: { model.show(.room) }) {
                    HStack(spacing: 3) {
                        Image(systemName: "chevron.left").font(.system(size: 9, weight: .bold))
                        Text("四轨仪表台").font(.system(size: 12, weight: .bold))
                    }.frame(height: 25).contentShape(Rectangle())
                }.buttonStyle(.plain).help("返回" + model.postalTitle).accessibilityLabel("返回" + model.postalTitle)
                Rectangle().fill(hairline).frame(width: 1, height: 16)
                VStack(alignment: .leading, spacing: 0) {
                    Text(tokenText(stats?.total)).font(.system(size: 21, weight: .heavy))
                        .monospacedDigit().minimumScaleFactor(0.7)
                    Text((selectedID.map(shortName) ?? periodName) + (partial ? " 已计 Token" : " Token"))
                        .font(.system(size: 9, weight: .medium)).foregroundColor(palette.secondaryInk)
                }.accessibilityElement(children: .ignore)
                    .accessibilityLabel((selectedID.flatMap { source($0)?.label } ?? (selectedID.map(shortName) ?? "全部 Agent")) + " " + periodName)
                    .accessibilityValue(exact(stats?.total)).help(exact(stats?.total))
                Spacer(minLength: 1)
                if feed.usage.periods != nil { picker }
            }.frame(height: 32)
            Rectangle().fill(hairline).frame(height: 1).padding(.top, 4)
            HStack(spacing: 0) {
                ForEach(Model.spoolIDs, id: \.self) { id in
                    if id != Model.spoolIDs.first {
                        Rectangle().fill(hairline).frame(width: 0.7, height: 90).accessibilityHidden(true)
                    }
                    track(id)
                }
            }.frame(height: 105)
            Rectangle().fill(hairline).frame(height: 1)
            HStack(spacing: 2) {
                metric("输入", stats?.input)
                metric("输出", stats?.output)
                metric("缓存读", stats?.cached)
                metric("缓存写", stats?.cacheWrite)
                metric("推理", stats?.reasoning)
            }.frame(height: 29)
            HStack(spacing: 4) {
                if let id = selectedID {
                    Button(action: { model.selectedAgent = nil }) {
                        HStack(spacing: 3) {
                            Image(systemName: "xmark.circle.fill")
                            Text(shortName(id))
                        }
                    }.buttonStyle(.plain).help("返回全部 Agent").accessibilityLabel("返回全部 Agent")
                } else { Text("全部 Agent") }
                if partial {
                    Text("· 已上报部分").help("仅汇总本机已上报的用量")
                        .accessibilityLabel("仅汇总本机已上报的用量")
                }
                Spacer(minLength: 2)
                Text(feed.usage.rangeLabels?[period.rawValue] ?? period.help)
                    .help(period.help)
            }.font(.system(size: 9, weight: .medium)).foregroundColor(palette.secondaryInk).frame(height: 16)
            activityStrip
        }
        .lineLimit(1).foregroundColor(palette.ink)
        .padding(.horizontal, 14).padding(.vertical, 9)
        .frame(maxWidth: .infinity).frame(height: Self.height(model: model))
        .background {
            LinearGradient(colors: faceplate, startPoint: .topLeading, endPoint: .bottomTrailing)
        }
        .overlay {
            ZStack {
                RoundedRectangle(cornerRadius: 9, style: .continuous)
                    .inset(by: 1).strokeBorder(Color.white.opacity(0.65 - 0.46 * palette.progress), lineWidth: 0.75)
                VStack {
                    mountingPins
                    Spacer()
                    mountingPins
                }.padding(4)
            }.allowsHitTesting(false).accessibilityHidden(true)
        }
        .environment(\.colorScheme, palette.scheme)
    }

    private var mountingPins: some View {
        HStack {
            pin
            Spacer()
            pin
        }
    }

    private var pin: some View {
        Circle().fill(palette.secondaryInk.opacity(0.45)).frame(width: 3.5, height: 3.5)
            .overlay(Rectangle().fill(palette.ink.opacity(0.65)).frame(width: 2.5, height: 0.55)
                .rotationEffect(.degrees(-50)))
            .shadow(color: .white, radius: 0.3, x: 0, y: 0.4)
    }

    private var picker: some View {
        HStack(spacing: 0) {
            ForEach(UsagePeriod.allCases, id: \.self) { item in
                let chosen = period == item
                Button(action: { model.usagePeriod = item }) {
                    Text(item.title).font(.system(size: 11, weight: chosen ? .bold : .medium))
                        .frame(width: item == .all ? 32 : 24, height: 23)
                        .foregroundColor(chosen ? .white : palette.ink)
                        .background(chosen ? selectorFill : Color.clear)
                        .contentShape(Rectangle())
                }.buttonStyle(.plain).help(item.help)
                    .accessibilityAddTraits(chosen ? .isSelected : [])
            }
        }.clipShape(RoundedRectangle(cornerRadius: 4)).overlay(
            RoundedRectangle(cornerRadius: 4).strokeBorder(palette.secondaryInk.opacity(0.55), lineWidth: 0.75)
                .allowsHitTesting(false))
    }

    private func track(_ id: String) -> some View {
        let agent = source(id)
        let value = agent?.stats(period)?.total
        let task = model.tasks.first { $0.sourceID == id && ($0.waiting || $0.status == "running") }
        let selected = selectedID == id
        let name = agent?.label ?? shortName(id)
        // All four meters share the measured sum as their full-scale reference.
        let sum = max(1, feed.usage.stats(period)?.total ?? 0)
        let fraction = min(1, max(0, Double(value ?? 0) / Double(sum)))
        let lit = fraction > 0 ? max(1, Int((fraction * 10).rounded())) : 0
        return Button(action: { model.selectedAgent = selected ? nil : id }) {
            VStack(spacing: 2) {
                HStack(spacing: 3) {
                    if let task = task {
                        Image(systemName: task.waiting ? "exclamationmark.triangle.fill" : "doc.text")
                            .font(.system(size: 9, weight: .bold))
                            .foregroundColor(task.waiting ? palette.attentionInk : palette.workInk)
                    }
                    Text(shortName(id)).font(.system(size: 12, weight: .semibold))
                }
                Text(value == nil ? "未上报" : tokenText(value))
                    .font(.system(size: value == nil ? 12 : 17, weight: .bold)).monospacedDigit()
                    .foregroundColor(value == nil ? palette.secondaryInk : palette.ink).frame(height: 20)
                VStack(spacing: 1.5) {
                    ForEach((0..<10).reversed(), id: \.self) { segment in
                        let on = segment < lit
                        RoundedRectangle(cornerRadius: 1.1)
                            .fill(on ? glow(id) : unlit)
                            .overlay(alignment: .top) {
                                Color.white.opacity(on ? 0.52 : 0.12).frame(height: 0.5)
                            }
                            .shadow(color: on ? glow(id).opacity(0.7) : .clear, radius: 1)
                    }
                }.padding(.horizontal, 4).padding(.vertical, 4)
                    .frame(width: 25, height: 57)
                    .background(RoundedRectangle(cornerRadius: 5)
                        .fill(LinearGradient(colors: meterWell,
                                            startPoint: .top, endPoint: .bottom)))
                    .overlay(RoundedRectangle(cornerRadius: 5).strokeBorder(palette.secondaryInk.opacity(0.42), lineWidth: 0.6))
                    .accessibilityHidden(true)
            }
            .frame(maxWidth: .infinity).padding(.vertical, 2)
            .background(RoundedRectangle(cornerRadius: 5)
                .fill(selected ? palette.workInk.opacity(0.12) : .clear))
            .contentShape(Rectangle())
        }.buttonStyle(.plain).accessibilityLabel(name)
            .accessibilityValue(exact(value) + (task.map { "，" + $0.activity } ?? ""))
            .accessibilityHint(selected ? "返回全部 Agent" : "查看这个来源的用量明细")
            .accessibilityAddTraits(selected ? .isSelected : [])
            .help(name + " · " + exact(value) + "。亮格表示该来源在本期已统计总量中的占比。" + (agent?.note ?? ""))
    }

    private func metric(_ title: String, _ count: Int?) -> some View {
        VStack(spacing: 1) {
            Text(title).font(.system(size: 9)).foregroundColor(palette.secondaryInk)
            Text(tokenText(count)).font(.system(size: 11, weight: .semibold)).monospacedDigit()
        }.frame(maxWidth: .infinity)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(title).accessibilityValue(exact(count))
            .help(title + " · " + exact(count))
    }

    private var activityStrip: some View {
        let pending = model.waitingTasks.first
        let running = model.tasks.first { $0.status == "running" }
        return VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 4) {
                if let task = pending {
                    Button(action: { model.show(.requests) }) {
                        HStack(spacing: 4) {
                            Image(systemName: "envelope.badge.fill")
                            Text(shortName(task.sourceID) + " " + task.activity + " · " + task.title)
                        }.frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
                    }.buttonStyle(.plain).help("查看等待中的请求")
                    if task.canReveal {
                        Button(action: { model.reveal(task) }) {
                            Label("打开会话", systemImage: "arrow.up.right")
                                .foregroundColor(stripBackground).padding(.horizontal, 5).padding(.vertical, 2)
                                .background(RoundedRectangle(cornerRadius: 4).fill(glow("codex")))
                        }.buttonStyle(.plain).accessibilityLabel("打开会话，" + task.title)
                            .help("在来源 Mac 打开这条 Codex 会话")
                    } else {
                        Text("在原会话处理").foregroundColor(glow("codex")).fixedSize()
                    }
                } else {
                    Button(action: { model.show(.activity) }) {
                        HStack(spacing: 5) {
                            Image(systemName: running == nil ? "clock" : "doc.text")
                            Text(running.map { shortName($0.sourceID) + " " + $0.activity } ?? "暂无进行中的任务")
                            Spacer()
                            Image(systemName: "chevron.right").font(.system(size: 8, weight: .bold))
                        }.contentShape(Rectangle())
                    }.buttonStyle(.plain).help("查看 Agent 活动")
                }
            }.font(.system(size: 10, weight: .semibold)).foregroundColor(.white)
                .padding(.horizontal, 7).frame(height: 23)
                .background(RoundedRectangle(cornerRadius: 5).fill(stripBackground))
            if let feedback = model.feedback {
                Text(feedback).font(.system(size: 10)).foregroundColor(palette.secondaryInk)
            } else if pending != nil, let task = running {
                Button(action: { model.show(.activity) }) {
                    HStack(spacing: 4) {
                        Circle().fill(palette.workInk).frame(width: 5, height: 5)
                        Text(shortName(task.sourceID) + " " + task.activity)
                    }
                }.buttonStyle(.plain).font(.system(size: 10, weight: .medium)).help("查看并行活动")
            } else if let id = selectedID, let note = source(id)?.note, !note.isEmpty {
                Text(note).font(.system(size: 9)).foregroundColor(palette.secondaryInk).help(note)
            }
        }.frame(maxWidth: .infinity, alignment: .leading).frame(height: 39, alignment: .top)
    }
}
