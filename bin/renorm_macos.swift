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

struct ProcessSample {
    let pid: Int32
    let info: proc_bsdinfo
    let start: UInt64

    var identity: String { "\(pid):\(start)" }
    var alive: Bool { info.pbi_status != SZOMB && info.pbi_flags & UInt32(PROC_FLAG_INEXIT) == 0 }

    static func startTime(_ pid: Int32) -> UInt64 {
        var usage = rusage_info_v0()
        let result = withUnsafeMutablePointer(to: &usage) {
            proc_pid_rusage(pid, RUSAGE_INFO_V0,
                            UnsafeMutableRawPointer($0).assumingMemoryBound(to: rusage_info_t?.self))
        }
        return result == 0 ? usage.ri_proc_start_abstime : 0
    }

    init?(_ pid: Int32) {
        guard pid > 1 else { return nil }
        let start = Self.startTime(pid)
        var bsd = proc_bsdinfo()
        let size = Int32(MemoryLayout<proc_bsdinfo>.size)
        guard start > 0,
              proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, &bsd, size) == size,
              start == Self.startTime(pid),
              bsd.pbi_uid == getuid(), bsd.pbi_ruid == getuid() else { return nil }
        self.pid = pid
        info = bsd
        self.start = start
    }
}

func shellState(_ identity: String, _ tty: String) throws -> String {
    var device = stat()
    var task = proc_taskinfo()
    let taskSize = Int32(MemoryLayout<proc_taskinfo>.size)
    var executable = [CChar](repeating: 0, count: 4 * Int(MAXPATHLEN))
    guard let pid = identity.split(separator: ":").first.flatMap({ Int32($0) }),
          stat(tty, &device) == 0, device.st_mode & S_IFMT == S_IFCHR,
          proc_pidpath(pid, &executable, UInt32(executable.count)) > 0,
          String(cString: executable) == "/bin/zsh",
          proc_pidinfo(pid, PROC_PIDTASKINFO, 0, &task, taskSize) == taskSize,
          let shell = ProcessSample(pid), shell.identity == identity, shell.alive,
          shell.info.pbi_flags & UInt32(PROC_FLAG_CONTROLT) != 0,
          shell.info.e_tdev == UInt32(bitPattern: device.st_rdev),
          shell.info.e_tpgid > 0 else {
        throw Failure("Could not verify the shell and its foreground terminal")
    }
    var child: Int32 = 0
    errno = 0
    let count = proc_listchildpids(pid, &child, Int32(MemoryLayout<Int32>.size))
    if count > 0 || shell.info.e_tpgid != shell.info.pbi_pgid { return "busy" }
    guard count == 0, errno == 0 else { throw Failure("Could not check current shell jobs") }
    // Darwin can report SRUN for a process whose threads are all waiting.
    return shell.info.pbi_status != SSTOP && task.pti_numrunning == 0 ? "waiting" : "other"
}

func rasterize(_ path: String, _ maxWidth: Int, _ maxHeight: Int, reportSize: Bool) throws {
    guard maxWidth > 0, maxHeight > 0, let image = NSImage(contentsOfFile: path),
          image.size.width > 0, image.size.height > 0 else {
        throw Failure("Cannot decode image: \(path)")
    }
    let source = image.representations.first { $0 is NSBitmapImageRep }
    let sourceWidth = source?.pixelsWide ?? Int(image.size.width.rounded(.up))
    let sourceHeight = source?.pixelsHigh ?? Int(image.size.height.rounded(.up))
    let scale = min(Double(maxWidth) / Double(sourceWidth), Double(maxHeight) / Double(sourceHeight), 1)
    let width = max(1, Int(Double(sourceWidth) * scale))
    let height = max(1, Int(Double(sourceHeight) * scale))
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
    if reportSize {
        FileHandle.standardOutput.write(Data("\(sourceWidth)x\(sourceHeight)\n".utf8))
    }
    FileHandle.standardOutput.write(data)
}

do {
    let args = Array(CommandLine.arguments.dropFirst())
    switch args.first {
    case "probe" where args.count == 1:
        print("renorm-macos 4")
    case "process" where args.count == 2:
        guard let pid = Int32(args[1]), let sample = ProcessSample(pid), sample.alive else {
            throw Failure("Process identity is unavailable")
        }
        print(sample.identity)
    case "shell-state" where args.count == 3:
        print(try shellState(args[1], args[2]))
    case "can-release" where args.count == 2:
        alarm(1)
        guard let parent = ProcessSample(getppid()), parent.alive, parent.identity == args[1] else { exit(1) }
        var children = [Int32](repeating: 0, count: 8)
        let count = proc_listchildpids(getppid(), &children, Int32(children.count * MemoryLayout<Int32>.size))
        guard count == 1, children[0] == getpid() else { exit(1) }
    case "image" where args.count == 4:
        try rasterize(args[1], Int(args[2]) ?? 0, Int(args[3]) ?? 0,
                      reportSize: ProcessInfo.processInfo.environment["RENORM_IMAGE_SIZE"] == "1")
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
