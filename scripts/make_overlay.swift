import Foundation
import AppKit
import CoreGraphics

// Usage: make_overlay <out.png> <style> <headline> <subline> <footerline> <is_light:0|1>
guard CommandLine.arguments.count >= 7 else {
    fputs("Usage: make_overlay <out.png> <style> <headline> <subline> <footerline> <is_light>\n", stderr)
    exit(1)
}

let outPath = CommandLine.arguments[1]
let style = CommandLine.arguments[2]
let headline = CommandLine.arguments[3]
let subline = CommandLine.arguments[4]
let footerline = CommandLine.arguments[5]
let isLight = CommandLine.arguments[6] == "1"

let width = 1080
let height = 1920
let W = CGFloat(width)
let H = CGFloat(height)

guard let rep = NSBitmapImageRep(
    bitmapDataPlanes: nil,
    pixelsWide: width,
    pixelsHigh: height,
    bitsPerSample: 8,
    samplesPerPixel: 4,
    hasAlpha: true,
    isPlanar: false,
    colorSpaceName: .calibratedRGB,
    bytesPerRow: 0,
    bitsPerPixel: 0
) else {
    fputs("Failed to create bitmap rep\n", stderr)
    exit(1)
}

NSGraphicsContext.saveGraphicsState()
guard let nsCtx = NSGraphicsContext(bitmapImageRep: rep) else {
    fputs("Failed to create graphics context\n", stderr)
    exit(1)
}
NSGraphicsContext.current = nsCtx
let cg = nsCtx.cgContext
cg.setAllowsAntialiasing(true)
cg.setShouldAntialias(true)
cg.setAllowsFontSmoothing(true)
cg.setShouldSmoothFonts(true)

// Clear transparent (standard AppKit bottom-left origin: y=0 at BOTTOM, y=H at TOP)
cg.clear(CGRect(x: 0, y: 0, width: W, height: H))

/// Convert top-down rectangle (x, yTop, w, h) into AppKit bottom-left coordinates.
func topRect(_ x: CGFloat, _ yTop: CGFloat, _ w: CGFloat, _ h: CGFloat) -> CGRect {
    return CGRect(x: x, y: H - yTop - h, width: w, height: h)
}

func topPoint(_ x: CGFloat, _ yTop: CGFloat) -> CGPoint {
    return CGPoint(x: x, y: H - yTop)
}

func loadFont(names: [String], size: CGFloat, fallbackWeight: NSFont.Weight) -> NSFont {
    for n in names {
        if let f = NSFont(name: n, size: size) {
            return f
        }
    }
    return NSFont.systemFont(ofSize: size, weight: fallbackWeight)
}

let fontBold = loadFont(names: ["DINAlternate-Bold", "AvenirNext-Heavy", "HelveticaNeue-Bold"], size: 60, fallbackWeight: .heavy)
let fontMonoSub = loadFont(names: ["SFMono-Medium", "Menlo-Regular", "Courier"], size: 24, fallbackWeight: .medium)
let fontMonoFoot = loadFont(names: ["SFMono-Regular", "Menlo-Regular", "Courier"], size: 22, fallbackWeight: .regular)

func drawCenteredText(
    _ text: String,
    yCenterTop: CGFloat,
    font: NSFont,
    color: NSColor,
    kern: CGFloat = 0,
    shadowAlpha: CGFloat = 0
) {
    let para = NSMutableParagraphStyle()
    para.alignment = .center
    var attrs: [NSAttributedString.Key: Any] = [
        .font: font,
        .foregroundColor: color,
        .kern: kern,
        .paragraphStyle: para
    ]
    if shadowAlpha > 0 {
        let sh = NSShadow()
        sh.shadowColor = NSColor(calibratedWhite: 0, alpha: shadowAlpha)
        sh.shadowBlurRadius = 10
        sh.shadowOffset = NSSize(width: 0, height: -3)
        attrs[.shadow] = sh
    }
    let attrStr = NSAttributedString(string: text, attributes: attrs)
    let sz = attrStr.size()
    let rect = topRect(0, yCenterTop - sz.height / 2, W, sz.height + 4)
    attrStr.draw(in: rect)
}

func drawPill(centerX: CGFloat, yCenterTop: CGFloat, w: CGFloat, h: CGFloat, fill: NSColor, stroke: NSColor?) {
    let rect = topRect(centerX - w / 2, yCenterTop - h / 2, w, h)
    let path = CGPath(roundedRect: rect, cornerWidth: h / 2, cornerHeight: h / 2, transform: nil)
    cg.saveGState()
    cg.addPath(path)
    cg.setFillColor(fill.cgColor)
    cg.fillPath()
    if let stroke = stroke {
        cg.addPath(path)
        cg.setStrokeColor(stroke.cgColor)
        cg.setLineWidth(1.5)
        cg.strokePath()
    }
    cg.restoreGState()
}

if style == "style_A_blur" {
    // Full-bleed blurred bg + 1080x1080 center at y=360..1440
    cg.setFillColor(NSColor(calibratedWhite: 1.0, alpha: 0.24).cgColor)
    cg.fill(topRect(0, 358, W, 2))
    cg.fill(topRect(0, 1440, W, 2))

    drawPill(
        centerX: 540, yCenterTop: 226, w: 430, h: 82,
        fill: NSColor(calibratedWhite: 0.0, alpha: 0.32),
        stroke: NSColor(calibratedWhite: 1.0, alpha: 0.25)
    )
    drawCenteredText(headline, yCenterTop: 228, font: fontBold, color: NSColor(calibratedWhite: 1.0, alpha: 0.97), kern: 3.5, shadowAlpha: 0.45)
    drawCenteredText(subline, yCenterTop: 306, font: fontMonoSub, color: NSColor(calibratedWhite: 1.0, alpha: 0.82), kern: 3.0, shadowAlpha: 0.50)
    drawCenteredText(footerline, yCenterTop: 1486, font: fontMonoFoot, color: NSColor(calibratedWhite: 1.0, alpha: 0.74), kern: 2.5, shadowAlpha: 0.45)
} else if style == "style_B_gallery" {
    // Dark gallery matte #0D0E12 + 1000x1000 canvas at x=40, y=375..1375
    cg.setStrokeColor(NSColor(calibratedWhite: 1.0, alpha: 0.18).cgColor)
    cg.setLineWidth(2.0)
    cg.stroke(topRect(39, 374, 1002, 1002))

    // Corner tick accents
    cg.setStrokeColor(NSColor(calibratedWhite: 1.0, alpha: 0.48).cgColor)
    cg.setLineWidth(2.5)
    let t: CGFloat = 20
    let bx: CGFloat = 39, by: CGFloat = 374, bw: CGFloat = 1002, bh: CGFloat = 1002
    let corners: [(CGPoint, CGPoint, CGPoint)] = [
        (topPoint(bx, by + t), topPoint(bx, by), topPoint(bx + t, by)),
        (topPoint(bx + bw - t, by), topPoint(bx + bw, by), topPoint(bx + bw, by + t)),
        (topPoint(bx, by + bh - t), topPoint(bx, by + bh), topPoint(bx + t, by + bh)),
        (topPoint(bx + bw - t, by + bh), topPoint(bx + bw, by + bh), topPoint(bx + bw, by + bh - t)),
    ]
    for (p1, p2, p3) in corners {
        cg.beginPath()
        cg.move(to: p1); cg.addLine(to: p2); cg.addLine(to: p3)
        cg.strokePath()
    }

    drawCenteredText(headline, yCenterTop: 238, font: fontBold, color: NSColor(calibratedWhite: 0.96, alpha: 0.95), kern: 4.5, shadowAlpha: 0)
    drawCenteredText(subline, yCenterTop: 310, font: fontMonoSub, color: NSColor(calibratedWhite: 0.85, alpha: 0.60), kern: 3.5, shadowAlpha: 0)
    drawCenteredText(footerline, yCenterTop: 1422, font: fontMonoFoot, color: NSColor(calibratedWhite: 0.85, alpha: 0.54), kern: 3.0, shadowAlpha: 0)
} else if style == "style_C_adaptive" {
    // Soft adaptive color wash + 1016x1016 canvas at x=32, y=370..1386
    let mainColor = isLight
        ? NSColor(calibratedRed: 0.08, green: 0.09, blue: 0.12, alpha: 0.90)
        : NSColor(calibratedWhite: 1.0, alpha: 0.96)
    let subColor = isLight
        ? NSColor(calibratedRed: 0.08, green: 0.09, blue: 0.12, alpha: 0.64)
        : NSColor(calibratedWhite: 1.0, alpha: 0.76)
    let frameColor = isLight
        ? NSColor(calibratedRed: 0.08, green: 0.09, blue: 0.12, alpha: 0.18)
        : NSColor(calibratedWhite: 1.0, alpha: 0.22)
    let shadowAlpha: CGFloat = isLight ? 0.0 : 0.35

    cg.setStrokeColor(frameColor.cgColor)
    cg.setLineWidth(2.0)
    cg.stroke(topRect(31, 369, 1018, 1018))

    // Thin decorative divider
    cg.setFillColor(frameColor.cgColor)
    cg.fill(topRect(490, 276, 100, 2))

    drawCenteredText(headline, yCenterTop: 230, font: fontBold, color: mainColor, kern: 4.0, shadowAlpha: shadowAlpha)
    drawCenteredText(subline, yCenterTop: 314, font: fontMonoSub, color: subColor, kern: 3.2, shadowAlpha: shadowAlpha)
    drawCenteredText(footerline, yCenterTop: 1430, font: fontMonoFoot, color: subColor, kern: 2.8, shadowAlpha: shadowAlpha)
}

NSGraphicsContext.restoreGraphicsState()

guard let pngData = rep.representation(using: .png, properties: [:]) else {
    fputs("Failed to encode PNG\n", stderr)
    exit(1)
}

do {
    try pngData.write(to: URL(fileURLWithPath: outPath))
} catch {
    fputs("Failed to write PNG: \(error)\n", stderr)
    exit(1)
}
