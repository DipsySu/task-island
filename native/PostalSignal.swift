import AppKit

/// A single small sign for the system bar; the physical notch keeps its center clear.
enum PostalSignal: CaseIterable, Hashable {
    case idle, working, calling, finished, paused, offline

    init(connected: Bool, status: String?) {
        guard connected else { self = .offline; return }
        switch status {
        case "waiting": self = .calling
        case "running": self = .working
        case "completed": self = .finished
        case "stopped": self = .paused
        default: self = .idle
        }
    }

    private static let signs = Dictionary(uniqueKeysWithValues: allCases.map { ($0, $0.makeImage()) })
    var image: NSImage { Self.signs[self]! }

    private func makeImage() -> NSImage {
        let symbol: String
        let ink: NSColor
        switch self {
        case .calling: (symbol, ink) = ("envelope.badge.fill", .systemOrange)
        case .working: (symbol, ink) = ("book.fill", NSColor(srgbRed: 0.65, green: 0.87, blue: 0.76, alpha: 1))
        case .finished: (symbol, ink) = ("checkmark.seal.fill", .systemGreen)
        case .paused: (symbol, ink) = ("pause.circle.fill", .systemGray)
        case .idle: (symbol, ink) = ("moon.stars.fill", NSColor(srgbRed: 0.89, green: 0.80, blue: 0.62, alpha: 1))
        case .offline: (symbol, ink) = ("antenna.radiowaves.left.and.right.slash", .systemGray)
        }
        let pixelArt: NSImage?
        switch self {
        case .calling: pixelArt = PostalArt.image("calling")
        case .working: pixelArt = PostalArt.image("working")
        default: pixelArt = nil
        }
        let art = pixelArt ?? NSImage(systemSymbolName: symbol, accessibilityDescription: nil)
            ?? NSImage(systemSymbolName: "envelope.fill", accessibilityDescription: nil)!
        let image = NSImage(size: NSSize(width: 19, height: 17), flipped: false) { rect in
            let ratio = min((rect.width - 1) / art.size.width, (rect.height - 1) / art.size.height)
            let size = NSSize(width: art.size.width * ratio, height: art.size.height * ratio)
            let target = NSRect(x: rect.midX - size.width / 2, y: rect.midY - size.height / 2,
                                width: size.width, height: size.height)
            if pixelArt != nil { NSGraphicsContext.current?.imageInterpolation = .none }
            art.draw(in: target)
            if pixelArt == nil {
                ink.setFill()
                target.fill(using: .sourceAtop)
            }
            return true
        }
        image.isTemplate = false
        return image
    }
}
