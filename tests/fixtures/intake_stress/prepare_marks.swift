import AppKit
import CoreGraphics
import Foundation
import ImageIO

let root = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
let canvasWidth = 870
let canvasHeight = 210
let insetX = 26
let insetY = 18
let threshold = 0.5
var bounds: [String: [Int]] = [:]

for name in ["lincoln", "washington"] {
    let inputURL = root.appendingPathComponent(name + "_autograph.png")
    let outputURL = root.appendingPathComponent(name + "_signature.png")
    guard let source = NSImage(contentsOf: inputURL),
          let sourceCG = source.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
        fatalError("could not read \(inputURL.path)")
    }
    let scale = min(Double(canvasWidth - insetX * 2) / Double(sourceCG.width),
                    Double(canvasHeight - insetY * 2) / Double(sourceCG.height))
    let width = Int((Double(sourceCG.width) * scale).rounded())
    let height = Int((Double(sourceCG.height) * scale).rounded())
    let x = (canvasWidth - width) / 2
    let y = (canvasHeight - height) / 2
    guard let context = CGContext(data: nil, width: canvasWidth, height: canvasHeight,
                                  bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGBitmapInfo.byteOrder32Big.rawValue |
                                      CGImageAlphaInfo.noneSkipLast.rawValue) else {
        fatalError("could not create signature canvas")
    }
    context.setFillColor(NSColor.white.cgColor)
    context.fill(CGRect(x: 0, y: 0, width: canvasWidth, height: canvasHeight))
    context.interpolationQuality = .high
    context.draw(sourceCG, in: CGRect(x: x, y: y, width: width, height: height))
    guard let scanned = context.makeImage() else { fatalError("could not rasterize signature") }
    let bitmap = NSBitmapImageRep(cgImage: scanned)
    var minX = canvasWidth
    var minY = canvasHeight
    var maxX = -1
    var maxY = -1
    for row in 0..<canvasHeight {
        for column in 0..<canvasWidth {
            guard let color = bitmap.colorAt(x: column, y: row)?.usingColorSpace(.deviceRGB) else {
                fatalError("could not inspect signature pixels")
            }
            let luminance = 0.2126 * color.redComponent + 0.7152 * color.greenComponent + 0.0722 * color.blueComponent
            if luminance < threshold {
                minX = min(minX, column)
                minY = min(minY, row)
                maxX = max(maxX, column)
                maxY = max(maxY, row)
            }
        }
    }
    guard maxX >= minX, maxY >= minY,
          let destination = CGImageDestinationCreateWithURL(outputURL as CFURL, "public.png" as CFString, 1, nil) else {
        fatalError("could not encode signature-only image")
    }
    CGImageDestinationAddImage(destination, scanned, nil)
    guard CGImageDestinationFinalize(destination) else { fatalError("could not write \(outputURL.path)") }
bounds[name + "_signature.png"] = [minX, minY, maxX + 1, maxY + 1]
}
let encoded = try JSONSerialization.data(withJSONObject: bounds, options: [.sortedKeys])
print(String(data: encoded, encoding: .utf8)!)
