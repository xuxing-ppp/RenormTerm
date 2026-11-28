import AppKit
import Darwin

struct Failure: Error, CustomStringConvertible {
    let description: String
    init(_ message: String) { description = message }
}

func identity(_ path: String, follow: Bool = false) throws -> String {
    var info = stat()
    let result = follow ? stat(path, &info) : lstat(path, &info)
    guard result == 0 else { throw Failure("\(path): \(String(cString: strerror(errno)))") }
    return "\(info.st_dev):\(info.st_ino)"
}

func emit(_ object: [String: String]) throws {
    FileHandle.standardOutput.write(try JSONSerialization.data(withJSONObject: object))
}

func rasterize(_ path: String, _ maxWidth: Int, _ maxHeight: Int) throws {
    guard maxWidth > 0, maxHeight > 0, let image = NSImage(contentsOfFile: path),
          image.size.width > 0, image.size.height > 0 else {
        throw Failure("Cannot decode image: \(path)")
    }
    let scale = min(Double(maxWidth) / image.size.width, Double(maxHeight) / image.size.height, 1)
    let width = max(1, Int(image.size.width * scale))
    let height = max(1, Int(image.size.height * scale))
    guard let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: width, pixelsHigh: height,
          bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
          bytesPerRow: 0, bitsPerPixel: 0),
          let context = NSGraphicsContext(bitmapImageRep: bitmap) else {
        throw Failure("Cannot allocate image preview")
    }
    let rect = NSRect(x: 0, y: 0, width: width, height: height)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = context
    NSColor.clear.setFill()
    rect.fill()
    image.draw(in: rect)
    NSGraphicsContext.restoreGraphicsState()
    guard let data = bitmap.representation(using: .png, properties: [:]) else {
        throw Failure("Cannot encode image preview")
    }
    FileHandle.standardOutput.write(data)
}

do {
    let args = Array(CommandLine.arguments.dropFirst())
    switch args.first {
    case "probe" where args.count == 1:
        print("renorm-macos 1")
    case "image" where args.count == 4:
        try rasterize(args[1], Int(args[2]) ?? 0, Int(args[3]) ?? 0)
    case "trash" where args.count == 3:
        let path = URL(fileURLWithPath: args[1])
        let original = try identity(path.path)
        guard original == args[2] else { throw Failure("The deletion target changed") }
        let parent = try identity(path.deletingLastPathComponent().path)
        var moved: NSURL?
        try FileManager.default.trashItem(at: path, resultingItemURL: &moved)
        guard let file = moved?.path, (try? identity(file)) == original else {
            try emit(["warning": "Moved to Trash, but could not verify the undo entry"])
            break
        }
        try emit(["file": file, "identity": original, "parent": parent])
    case "restore" where args.count == 5:
        let source = URL(fileURLWithPath: args[1])
        let target = URL(fileURLWithPath: args[2])
        let parent = target.deletingLastPathComponent().path
        let targetFD = open(parent, O_RDONLY | O_DIRECTORY | O_NOFOLLOW)
        guard targetFD >= 0 else { throw Failure("Original directory is unavailable") }
        defer { close(targetFD) }
        var original = stat(), destination = stat()
        guard lstat(source.path, &original) == 0,
              "\(original.st_dev):\(original.st_ino)" == args[3],
              fstat(targetFD, &destination) == 0,
              "\(destination.st_dev):\(destination.st_ino)" == args[4] else {
            throw Failure("Trash entry or original directory changed")
        }
        guard renameatx_np(AT_FDCWD, source.path, targetFD, target.lastPathComponent, UInt32(RENAME_EXCL)) == 0 else {
            throw Failure("Could not restore: \(String(cString: strerror(errno)))")
        }
    default:
        throw Failure("Invalid RenormTerm macOS helper arguments")
    }
} catch {
    FileHandle.standardError.write(Data("\(error)\n".utf8))
    exit(1)
}
