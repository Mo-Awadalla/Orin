import AppKit
import CoreGraphics
import CoreText
import Foundation
import ImageIO
import PDFKit

let args = CommandLine.arguments
if args.count != 6 {
    fatalError("usage: swift rasterize.swift INPUT.pdf OUTPUT.pdf DPI JPEG_QUALITY MODE")
}
let inputURL = URL(fileURLWithPath: args[1])
let outputURL = URL(fileURLWithPath: args[2])
let mode = args[5]
guard let dpi = Double(args[3]), let quality = Double(args[4]),
      let document = PDFDocument(url: inputURL), document.pageCount > 0,
      let source = CGPDFDocument(inputURL as CFURL) else {
    fatalError("invalid input PDF or raster settings")
}
let consumer = CGDataConsumer(url: outputURL as CFURL)!
var initialBox = CGRect(x: 0, y: 0, width: 612, height: 792)
guard let destination = CGContext(consumer: consumer, mediaBox: &initialBox, nil) else {
    fatalError("could not create PDF output")
}
for index in 0..<document.pageCount {
    guard let page = document.page(at: index),
          let sourcePage = source.page(at: index + 1) else {
        fatalError("missing page \(index + 1)")
    }
    let box = page.bounds(for: .mediaBox)
    let isMixedCover = mode == "mixed-cover" && index == 0
    let rasterize = mode == "all" || isMixedCover
    destination.beginPDFPage([kCGPDFContextMediaBox as String: NSValue(rect: box)] as CFDictionary)
    if rasterize {
        let pixelWidth = Int((box.width * CGFloat(dpi) / 72).rounded())
        let pixelHeight = Int((box.height * CGFloat(dpi) / 72).rounded())
        guard let context = CGContext(data: nil, width: pixelWidth, height: pixelHeight,
                                      bitsPerComponent: 8, bytesPerRow: 0,
                                      space: CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else {
            fatalError("could not rasterize page \(index + 1)")
        }
        context.setFillColor(NSColor.white.cgColor)
        context.fill(CGRect(x: 0, y: 0, width: pixelWidth, height: pixelHeight))
        context.saveGState()
        context.scaleBy(x: CGFloat(pixelWidth) / box.width, y: CGFloat(pixelHeight) / box.height)
        page.draw(with: .mediaBox, to: context)
        if isMixedCover {
            context.setFillColor(NSColor.white.cgColor)
            context.fill(CGRect(x: 0, y: box.height - 52, width: box.width, height: 52))
        }
        context.restoreGState()
        guard let image = context.makeImage(),
              let bitmap = NSBitmapImageRep(cgImage: image).representation(using: .jpeg,
                        properties: [.compressionFactor: quality]),
              let imageSource = CGImageSourceCreateWithData(bitmap as CFData, nil),
              let compressedImage = CGImageSourceCreateImageAtIndex(imageSource, 0, nil) else {
            fatalError("could not encode page \(index + 1)")
        }
        destination.draw(compressedImage, in: box)
        if isMixedCover {
            let font = CTFontCreateWithName("Helvetica" as CFString, 9, nil)
            let attributes = [NSAttributedString.Key(kCTFontAttributeName as String): font]
            let left = CTLineCreateWithAttributedString(NSAttributedString(
                string: "NORTHSTAR / CONTRACTS OPERATIONS", attributes: attributes))
            let right = CTLineCreateWithAttributedString(NSAttributedString(
                string: "RECORD NS-2025-0417", attributes: attributes))
            destination.textPosition = CGPoint(x: box.minX + 59, y: box.maxY - 25)
            CTLineDraw(left, destination)
            destination.textPosition = CGPoint(x: box.maxX - 165, y: box.maxY - 25)
            CTLineDraw(right, destination)
            destination.setStrokeColor(NSColor.black.withAlphaComponent(0.35).cgColor)
            destination.setLineWidth(0.35)
            destination.move(to: CGPoint(x: box.minX + 59, y: box.maxY - 42))
            destination.addLine(to: CGPoint(x: box.maxX - 59, y: box.maxY - 42))
            destination.strokePath()
        }
    } else {
        destination.drawPDFPage(sourcePage)
    }
    destination.endPDFPage()
}
destination.closePDF()
