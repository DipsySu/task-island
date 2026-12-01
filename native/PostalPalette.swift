import SwiftUI

private struct SRGB {
    let r: Double
    let g: Double
    let b: Double

    init(_ hex: Int) {
        r = Double((hex >> 16) & 255) / 255
        g = Double((hex >> 8) & 255) / 255
        b = Double(hex & 255) / 255
    }

    private init(_ r: Double, _ g: Double, _ b: Double) {
        self.r = r
        self.g = g
        self.b = b
    }

    func mixed(with other: Self, fraction t: Double) -> Self {
        Self(r + (other.r - r) * t, g + (other.g - g) * t, b + (other.b - b) * t)
    }

    var color: Color { Color(.sRGB, red: r, green: g, blue: b) }

    var luminance: Double {
        func linear(_ channel: Double) -> Double {
            channel <= 0.04045 ? channel / 12.92 : pow((channel + 0.055) / 1.055, 2.4)
        }
        return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b)
    }
}

struct PostalPalette {
    let progress: Double
    private let paper: SRGB
    private let luminance: Double

    init(_ progress: Double) {
        self.progress = min(1, max(0, progress))
        let afternoon = SRGB(0xF5EDDA), sunset = SRGB(0xCDA88D), night = SRGB(0x1A1B30)
        let pivot = 0.32
        if self.progress <= pivot {
            paper = afternoon.mixed(with: sunset, fraction: self.progress / pivot)
        } else {
            paper = sunset.mixed(with: night, fraction: (self.progress - pivot) / (1 - pivot))
        }
        luminance = paper.luminance
    }

    var surface: Color { paper.color }
    var scheme: ColorScheme { luminance >= 0.17913 ? .light : .dark }

    func tint(_ day: Int, _ night: Int) -> Color {
        SRGB(day).mixed(with: SRGB(night), fraction: progress).color
    }

    // Keep small text readable as the surface passes through middle values at twilight.
    func text(_ day: Int, _ night: Int) -> Color {
        let lightSurface = scheme == .light
        let original = SRGB(lightSurface ? day : night)
        func contrast(_ color: SRGB) -> Double {
            let ink = color.luminance
            return (max(luminance, ink) + 0.05) / (min(luminance, ink) + 0.05)
        }
        if contrast(original) >= 4.5 { return original.color }
        let limit = SRGB(lightSurface ? 0x000000 : 0xFFFFFF)
        var low = 0.0, high = 1.0
        for _ in 0..<8 {
            let mid = (low + high) / 2
            if contrast(original.mixed(with: limit, fraction: mid)) >= 4.5 { high = mid }
            else { low = mid }
        }
        return original.mixed(with: limit, fraction: high).color
    }

    var ink: Color { text(0x302921, 0xFAF0DB) }
    var secondaryInk: Color { text(0x574F42, 0xC2C4D1) }
    var attentionInk: Color { text(0x7D3D12, 0xFFBA5E) }
    var workInk: Color { text(0x295947, 0xA3D9B5) }
    var actionLabel: Color { scheme == .light ? .white : Color(red: 0.16, green: 0.10, blue: 0.07) }
    var instrumentEdge: Color {
        paper.mixed(with: SRGB(0x080910), fraction: 0.07 * pow(abs(2 * progress - 1), 3)).color
    }
}

extension Model {
    var postalPalette: PostalPalette { PostalPalette(lightProgress) }
    var postalTitle: String {
        guard lightProgress > 0, lightProgress < 1 else { return postalShift.title }
        return displayedClockMinutes < 720 ? "晨光邮局" : "黄昏邮局"
    }
}
