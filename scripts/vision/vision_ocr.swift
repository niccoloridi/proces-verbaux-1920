// Apple Vision OCR for one PDF (adapted from ICJeocities_Platinum .worktrees/layout-pdf-20261109/.../vision_ocr.swift).
// Each page is rendered with PDFKit and recognised with VNRecognizeTextRequest (accurate, language correction on).
// Added: optional horizontal crop (fractions of page width) so each column of the bilingual layout is recognised alone
// with its own language priority; boxes are mapped back to full-page coordinates.
// Output: one JSON line per page {"page":1-based,"w":pts,"h":pts,"crop":[x0f,x1f],"scale":s,"langs":[...],
//   "lines":[{"t":text,"c":conf,"b":[x0,y0,x1,y1],"words":[{"t":word,"b":[x0,y0,x1,y1]}]}]}
// Boxes in PDF points, origin top-left (as PyMuPDF uses).
// usage: vision_ocr PDF SCALE FIRST LAST LANGS [CROP_X0 CROP_X1]
import Foundation
import PDFKit
import Vision
import CoreGraphics

let a = CommandLine.arguments
guard a.count >= 6, let doc = PDFDocument(url: URL(fileURLWithPath: a[1])) else {
    FileHandle.standardError.write("usage: vision_ocr PDF SCALE FIRST LAST LANGS [CROP_X0 CROP_X1]\n".data(using: .utf8)!); exit(2)
}
let scale = CGFloat(Double(a[2]) ?? 4.0)
let first = max(1, Int(a[3]) ?? 1)
let last = min(doc.pageCount, Int(a[4]) ?? doc.pageCount)
let langs = a[5].split(separator: ",").map(String.init)
let cx0 = a.count > 7 ? CGFloat(Double(a[6]) ?? 0) : 0
let cx1 = a.count > 7 ? CGFloat(Double(a[7]) ?? 1) : 1

func esc(_ s: String) -> String {
    let d = try! JSONSerialization.data(withJSONObject: [s], options: [])
    let j = String(data: d, encoding: .utf8)!
    return String(j.dropFirst().dropLast())
}
func r(_ v: CGFloat) -> String { String(format: "%.1f", Double(v)) }

if first <= last {
for i in (first - 1)..<last {
    autoreleasepool {
        guard let page = doc.page(at: i) else { return }
        let box = page.bounds(for: .cropBox)
        let W = box.width, H = box.height
        let pw = Int(W * scale), ph = Int(H * scale)
        let cs = CGColorSpaceCreateDeviceRGB()
        guard let ctx = CGContext(data: nil, width: pw, height: ph, bitsPerComponent: 8, bytesPerRow: 0, space: cs,
                                  bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return }
        ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1)); ctx.fill(CGRect(x: 0, y: 0, width: pw, height: ph))
        ctx.scaleBy(x: scale, y: scale)
        page.draw(with: .cropBox, to: ctx)
        guard let full = ctx.makeImage() else { return }
        var img = full
        if cx0 > 0 || cx1 < 1 {
            let rect = CGRect(x: (cx0 * CGFloat(pw)).rounded(), y: 0, width: ((cx1 - cx0) * CGFloat(pw)).rounded(), height: CGFloat(ph))
            guard let c = full.cropping(to: rect) else { return }
            img = c
        }
        let req = VNRecognizeTextRequest()
        req.recognitionLevel = .accurate
        req.usesLanguageCorrection = true
        req.recognitionLanguages = langs
        let h = VNImageRequestHandler(cgImage: img, options: [:])
        try? h.perform([req])
        var lines: [String] = []
        // normalised Vision box in the (cropped) image, origin bottom-left -> full-page PDF points, origin top-left
        func pts(_ b: CGRect) -> String {
            let x0 = (cx0 + b.minX * (cx1 - cx0)) * W, x1 = (cx0 + b.maxX * (cx1 - cx0)) * W
            let y0 = (1 - b.maxY) * H, y1 = (1 - b.minY) * H
            return "[\(r(x0)),\(r(y0)),\(r(x1)),\(r(y1))]"
        }
        for obs in (req.results ?? []) {
            guard let cand = obs.topCandidates(1).first else { continue }
            let s = cand.string
            var words: [String] = []
            s.enumerateSubstrings(in: s.startIndex..<s.endIndex, options: .byWords) { sub, range, _, _ in
                guard let sub = sub, let wb = try? cand.boundingBox(for: range) else { return }
                words.append("{\"t\":\(esc(sub)),\"b\":\(pts(wb.boundingBox))}")
            }
            lines.append("{\"t\":\(esc(s)),\"c\":\(String(format: "%.3f", cand.confidence)),\"b\":\(pts(obs.boundingBox)),\"words\":[\(words.joined(separator: ","))]}")
        }
        let lj = langs.map { "\"\($0)\"" }.joined(separator: ",")
        print("{\"page\":\(i + 1),\"w\":\(r(W)),\"h\":\(r(H)),\"crop\":[\(cx0),\(cx1)],\"scale\":\(scale),\"langs\":[\(lj)],\"lines\":[\(lines.joined(separator: ","))]}")
        fflush(stdout)
    }
}
}
