import SwiftUI

struct PostalDashboard: View {
    @ObservedObject var model: Model
    private var palette: PostalPalette { model.postalPalette }
    private var online: Bool { model.link == .connected && model.feed != nil }
    private var pending: LiveTask? { model.waitingTasks.first }
    private var working: LiveTask? { model.firstRunning }

    static func height(model: Model) -> CGFloat {
        250 + (model.timePreviewEnabled ? 34 : 0) + (model.feedback == nil ? 0 : 18)
            + (model.link != .connected && model.diagnostic != nil ? 17 : 0)
    }

    private var dateLabel: String {
        model.feed?.usage.rangeLabels?["day"]?.replacingOccurrences(of: "/", with: "-") ?? model.link.message
    }

    private var usageLabel: String {
        guard let usage = model.feed?.usage, let total = usage.stats(model.roomPeriod)?.total else { return "用量未上报" }
        let partial = usage.partialPeriods?.contains(model.roomPeriod.rawValue) ?? (usage.partial == true)
        let names: [UsagePeriod: String] = [.day: "今日", .week: "本周", .month: "本月", .all: "累计"]
        return (names[model.roomPeriod] ?? "今日") + (partial ? "已计 " : " ") + tokenText(total) + " Token"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 6) {
                ZStack {
                    PostalImage("day-stamp").opacity(1 - palette.progress)
                    PostalImage("postmark").opacity(palette.progress)
                }.frame(width: 23, height: 23).accessibilityHidden(true)
                Text(model.postalTitle).font(.system(size: 15, weight: .semibold))
                Spacer(minLength: 5)
                Text(online ? dateLabel : model.link.message)
                    .font(.system(size: 10, weight: .medium, design: .monospaced))
                    .foregroundColor(palette.secondaryInk).help(model.link.detail)
            }.frame(height: 27)
            PostOfficeScene(model: model).frame(height: 149)
            rule
            if online {
                inbox.frame(height: 32)
                rule
                HStack(spacing: 5) {
                    Button(action: { model.enter(.desk) }) {
                        HStack(spacing: 5) {
                            Image(systemName: working == nil ? "clock" : "book.fill").foregroundColor(palette.workInk)
                            Text(working.map { model.sourceLabel($0) + " " + $0.activity } ?? "查看近期活动")
                                .truncationMode(.tail)
                            if model.runningCount > 1 { Text("+\(model.runningCount - 1)").foregroundColor(palette.secondaryInk) }
                        }.frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
                    }.accessibilityLabel("工作台，" + (working.map { model.sourceLabel($0) + " " + $0.activity } ?? "查看近期活动"))
                    Divider().frame(height: 13)
                    Button(action: { model.enter(.shelf) }) {
                        HStack(spacing: 4) {
                            PostalImage("ledger").frame(width: 22, height: 16).accessibilityHidden(true)
                            Text(usageLabel).monospacedDigit()
                            Image(systemName: "chevron.right").font(.system(size: 8, weight: .bold))
                        }.frame(minHeight: 27).contentShape(Rectangle())
                    }.accessibilityLabel("邮票账本，" + usageLabel).help("打开四轨仪表台")
                }.buttonStyle(.plain).font(.system(size: 11, weight: .medium)).frame(height: 30)
            } else {
                HStack {
                    Label(model.link.message, systemImage: "envelope").font(.system(size: 12, weight: .semibold))
                    Spacer()
                    Button("重新连接", action: model.retry).buttonStyle(.plain).foregroundColor(palette.attentionInk)
                }.frame(height: 32)
                Text(model.link.detail).font(.system(size: 11)).lineLimit(2).foregroundColor(palette.secondaryInk)
                    .frame(height: 30, alignment: .topLeading)
                if let diagnostic = model.diagnostic {
                    Text(diagnostic).font(.system(size: 10)).foregroundColor(palette.secondaryInk).frame(height: 17).help(diagnostic)
                }
            }
            if let feedback = model.feedback {
                Text(feedback).font(.system(size: 11)).foregroundColor(palette.secondaryInk).frame(height: 18)
            }
            if model.timePreviewEnabled {
                rule
                timeControls.frame(height: 33)
            }
        }
        .padding(.horizontal, 12).padding(.top, 5).foregroundColor(palette.ink)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(palette.surface)
    }

    private var rule: some View { Rectangle().fill(palette.secondaryInk.opacity(0.28)).frame(height: 1) }

    private var timeControls: some View {
        let minutes = model.displayedClockMinutes
        let time = String(format: "%02d:%02d", minutes / 60, minutes % 60)
        return HStack(spacing: 5) {
            Label(time, systemImage: "clock")
                .font(.system(size: 11, weight: .semibold, design: .monospaced))
                .accessibilityLabel("演示时间 " + time).help("演示时间")
            Spacer(minLength: 2)
            HStack(spacing: 0) {
                timePreset(.live, "本机", help: "跟随本机时间")
                timePreset(.day, "日间", help: "预览日间")
                timePreset(.dusk, "黄昏", help: "预览黄昏")
                timePreset(.night, "夜间", help: "预览夜间")
            }.padding(2).background(RoundedRectangle(cornerRadius: 6).fill(Color.primary.opacity(0.055)))
            Button { model.selectPreviewTime(.play) } label: {
                Label(model.previewTimeMode == .play ? "重播" : "播放", systemImage: "play.fill")
                    .frame(minWidth: 43, minHeight: 23).contentShape(Rectangle())
            }.accessibilityLabel("播放黄昏过渡").help("从傍晚开始播放")
            Button { NSApp.terminate(nil) } label: {
                Image(systemName: "xmark.circle").frame(width: 18, height: 23).contentShape(Rectangle())
            }.accessibilityLabel("结束演示").help("结束演示")
        }.buttonStyle(.plain).font(.system(size: 10, weight: .medium))
    }

    private func timePreset(_ mode: PostalTimeMode, _ title: String, help: String) -> some View {
        let selected = model.previewTimeMode == mode
        return Button { model.selectPreviewTime(mode) } label: {
            Text(title).fontWeight(selected ? .bold : .regular)
                .padding(.horizontal, 6).frame(height: 21)
                .background(RoundedRectangle(cornerRadius: 4).fill(Color.primary.opacity(selected ? 0.15 : 0)))
                .contentShape(Rectangle())
        }.accessibilityAddTraits(selected ? .isSelected : []).help(help)
    }

    private var inbox: some View {
        HStack(spacing: 6) {
            Button(action: { model.enter(.door) }) {
                HStack(spacing: 5) {
                    Image(systemName: pending == nil ? "tray" : "envelope.fill").foregroundColor(pending == nil ? palette.secondaryInk : palette.attentionInk)
                    if let task = pending {
                        Text(model.sourceLabel(task) + (task.activity.contains("回答") ? " 等你回答" : " 等你确认"))
                            .fontWeight(.semibold).fixedSize()
                        Text("· " + task.title).truncationMode(.tail).foregroundColor(palette.secondaryInk).help(task.title)
                        if model.waitingTasks.count > 1 { Text("+\(model.waitingTasks.count - 1)").foregroundColor(palette.attentionInk) }
                    } else {
                        Text("暂无待签收").foregroundColor(palette.secondaryInk)
                    }
                }.frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
            }.buttonStyle(.plain)
            if let task = pending, task.canReveal {
                Button(action: { model.reveal(task) }) {
                    HStack(spacing: 4) {
                        Text("打开会话")
                        Image(systemName: "arrow.up.right").font(.system(size: 9, weight: .bold))
                    }.font(.system(size: 11, weight: .semibold))
                    .padding(.horizontal, 8).frame(height: 21)
                    .foregroundColor(palette.actionLabel)
                    .background(RoundedRectangle(cornerRadius: 5).fill(palette.attentionInk))
                }.buttonStyle(.plain).accessibilityLabel("在来源 Mac 打开" + task.title)
            } else {
                Button(pending == nil ? "查看收件箱 ›" : "查看请求 ›") { model.enter(.door) }
                    .buttonStyle(.plain).foregroundColor(pending == nil ? palette.secondaryInk : palette.attentionInk)
            }
        }.font(.system(size: 11))
    }
}
