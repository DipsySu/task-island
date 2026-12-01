import Foundation

enum PostalShift: String, CaseIterable {
    case day, night

    var title: String { self == .day ? "日班邮局" : "夜班邮局" }
    var resource: String { "post-office-" + rawValue }

    static func at(_ date: Date, calendar: Calendar = .autoupdatingCurrent) -> Self {
        PostalClockReading.at(date, calendar: calendar).shift
    }

    static func nextBoundary(after date: Date, calendar: Calendar = .autoupdatingCurrent) -> Date {
        let end = at(date, calendar: calendar) == .day ? PostalClockReading.dusk.upperBound : PostalClockReading.dawn.upperBound
        let wallTime = DateComponents(hour: Int(end) / 60, minute: Int(end) % 60, second: 0)
        return calendar.nextDate(after: date, matching: wallTime, matchingPolicy: .nextTime)
            ?? date.addingTimeInterval(3_600)
    }
}

enum PostalTimeMode: String, CaseIterable {
    case live, day, dusk, night, play

    static func launchMode(bundleID: String?, value: String?) -> Self? {
        let demoID = "local.prototype.task-island.attention-preview"
        guard let id = bundleID,
              id == demoID || id.hasPrefix(demoID + ".") || id.hasPrefix(demoID + "-"),
              let value = value else { return nil }
        return Self(rawValue: value)
    }
}

struct PostalClockReading: Equatable {
    static let dawn = 360.0..<420.0
    static let dusk = 1050.0..<1140.0
    static let playbackDuration: TimeInterval = 12

    let minuteOfDay: Double

    static func at(_ date: Date, calendar: Calendar = .autoupdatingCurrent) -> Self {
        let clock = calendar.dateComponents([.hour, .minute, .second], from: date)
        let wholeMinutes = (clock.hour ?? 0) * 60 + (clock.minute ?? 0)
        return Self(minuteOfDay: Double(wholeMinutes) + Double(clock.second ?? 0) / 60)
    }

    var shift: PostalShift {
        (Self.dawn.upperBound..<Self.dusk.upperBound).contains(minuteOfDay) ? .day : .night
    }

    var lightProgress: Double {
        if Self.dawn.contains(minuteOfDay) {
            return (Self.dawn.upperBound - minuteOfDay) / (Self.dawn.upperBound - Self.dawn.lowerBound)
        }
        if Self.dusk.contains(minuteOfDay) {
            return (minuteOfDay - Self.dusk.lowerBound) / (Self.dusk.upperBound - Self.dusk.lowerBound)
        }
        return shift == .day ? 0 : 1
    }

    static func playback(elapsed: TimeInterval) -> Self {
        let progress = min(1, max(0, elapsed / playbackDuration))
        return Self(minuteOfDay: dusk.lowerBound + (dusk.upperBound - dusk.lowerBound) * progress)
    }

    func nextLiveUpdate(after date: Date, calendar: Calendar = .autoupdatingCurrent,
                        showingMinutes: Bool = false) -> Date {
        let changing = Self.dawn.contains(minuteOfDay) || Self.dusk.contains(minuteOfDay)
        if changing || showingMinutes {
            let interval = changing ? 15.0 : 60.0
            let nextTick = (floor(date.timeIntervalSinceReferenceDate / interval) + 1) * interval
            return Date(timeIntervalSinceReferenceDate: nextTick)
        }
        let minute = minuteOfDay >= Self.dawn.upperBound && minuteOfDay < Self.dusk.lowerBound
            ? Int(Self.dusk.lowerBound) : Int(Self.dawn.lowerBound)
        let components = DateComponents(hour: minute / 60, minute: minute % 60, second: 0)
        return calendar.nextDate(after: date, matching: components, matchingPolicy: .nextTime)
            ?? date.addingTimeInterval(900)
    }
}
