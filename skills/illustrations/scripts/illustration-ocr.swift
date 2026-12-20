// Apple Vision text recognition for illustration review. macOS only.
//
// Usage: swift illustration-ocr.swift <image>...
// Stdout: one JSON array in input order, with {lines: [string]} or {error: string}
// per image. Diagnostics about invocation or serialization go to stderr (exit 2).
import Foundation
import Vision

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(2)
}

let images = CommandLine.arguments.dropFirst()
guard !images.isEmpty else { fail("usage: illustration-ocr.swift <image>...") }

var rows: [[String: Any]] = []
for path in images {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false
    do {
        try VNImageRequestHandler(url: URL(fileURLWithPath: path), options: [:]).perform([request])
        let lines = (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }
        rows.append(["lines": lines])
    } catch {
        rows.append(["error": String(describing: error)])
    }
}

do {
    FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject: rows, options: [.sortedKeys]))
} catch {
    fail("cannot encode OCR results: \(error)")
}
