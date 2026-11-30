import Foundation
import ImageIO
import PDFKit

let args = CommandLine.arguments
if args.count != 4 { fatalError("usage: swift render_preview.swift INPUT.pdf PAGE OUTPUT.png") }
guard let pageNumber = Int(args[2]),
      let document = PDFDocument(url: URL(fileURLWithPath: args[1])),
      pageNumber >= 1, pageNumber <= document.pageCount,
      let page = document.page(at: pageNumber - 1) else {
    fatalError("invalid PDF or page number")
}
let bounds = page.bounds(for: .mediaBox)
guard let image = page.thumbnail(of: CGSize(width: bounds.width * 1.5, height: bounds.height * 1.5),
                                for: .mediaBox).cgImage(forProposedRect: nil, context: nil, hints: nil),
      let destination = CGImageDestinationCreateWithURL(URL(fileURLWithPath: args[3]) as CFURL,
                                                       "public.png" as CFString, 1, nil) else {
    fatalError("could not render page preview")
}
CGImageDestinationAddImage(destination, image, nil)
guard CGImageDestinationFinalize(destination) else { fatalError("could not write preview") }
print("pages=\(document.pageCount) page=\(pageNumber) size=\(Int(bounds.width))x\(Int(bounds.height))pt")
