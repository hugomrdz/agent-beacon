import AppKit
import QuartzCore
import SwiftUI

struct Session: Decodable, Identifiable {
    let key, id, name, provider, state, cwd: String
    let children: [String]
    var folder: String { (cwd as NSString).lastPathComponent }
}

struct Snapshot: Decodable {
    let state, usb: String
    let count, jobs: Int
    let muted: Bool
    let sources: [String: String]
    let rows: [Session]
    var active: [Session] { rows.filter { $0.state != "idle" } }
    var idle: [Session] { rows.filter { $0.state == "idle" } }
    var attention: [Session] { active.filter { $0.state != "work" } }
    var working: [Session] { active.filter { $0.state == "work" } }
}

func beaconColor(_ status: String) -> NSColor {
    switch status {
    case "approval": return .systemOrange
    case "input": return NSColor(srgbRed: 0.76, green: 0.49, blue: 1, alpha: 1)
    case "work": return .systemCyan
    case "error": return .systemRed
    case "done": return .systemGreen
    case "idle": return .systemBlue
    default: return .systemGray
    }
}

func label(_ state: String) -> String {
    ["approval":"Approval", "input":"Question", "work":"Working", "error":"Error",
     "done":"Finished", "idle":"Idle", "off":"Offline"][state] ?? state
}

func signalHost(_ action: String) {
    FileHandle.standardOutput.write(Data((action + "\n").utf8))
}

final class Model: ObservableObject {
    @Published var value: Snapshot
    let demo: Bool
    init(_ snapshot: Snapshot, demo: Bool) {
        self.value = snapshot
        self.demo = demo
    }
}

struct MenuContent: View {
    @ObservedObject var model: Model
    @State private var showingIdle = false
    @State private var selected: String?
    @State private var sourcesVisible = false
    @State private var copied = false
    @State private var hovered: String?

    private var data: Snapshot { model.value }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Image(systemName: "wave.3.right.circle").font(.system(size: 18))
                Text("Agent Beacon").font(.system(size: 15, weight: .semibold))
                Spacer()
                if model.demo { Text("Preview").foregroundStyle(.secondary) }
                Text("\(data.count) active").monospacedDigit().foregroundStyle(.secondary)
            }
            .padding(.horizontal, 16).frame(height: 46)
            Divider()
            if let item = data.rows.first(where: { $0.key == selected }) {
                detail(item)
            } else {
                let list = showingIdle ? data.idle : data.active
                let extra = showingIdle ? 0 : (data.jobs > 0 ? 1 : 0)
                let sections = showingIdle ? 1 : (data.attention.isEmpty ? 0 : 1)
                    + ((data.working.isEmpty && extra == 0) ? 0 : 1)
                if list.isEmpty && extra == 0 {
                    VStack(spacing: 6) {
                        Text(showingIdle ? "No idle sessions" : data.state == "off"
                             ? "No agents connected" : "No active threads").fontWeight(.medium)
                        Text(showingIdle ? "Idle sessions appear here while loaded." :
                                data.state == "off" ? "Check the sources below." :
                                "New work will appear here automatically.")
                            .font(.system(size: 12)).foregroundStyle(.secondary)
                    }.frame(maxWidth: .infinity).frame(height: 94)
                } else {
                    let height = CGFloat((list.count + extra) * 52 + sections * 30)
                    let content =
                        VStack(alignment: .leading, spacing: 0) {
                            if showingIdle {
                                heading("Idle sessions")
                                rows(data.idle)
                            } else {
                                if !data.attention.isEmpty {
                                    heading("Needs attention")
                                    rows(data.attention)
                                }
                                if !data.working.isEmpty || extra == 1 {
                                    heading("In progress")
                                    rows(data.working)
                                    if extra == 1 {
                                        HStack(spacing: 10) {
                                            dot("work")
                                            Text("\(data.jobs) terminal " + (data.jobs == 1 ? "command" : "commands"))
                                        }.padding(.leading, 16).frame(height: 52)
                                    }
                                }
                            }
                        }
                    if height > 330 {
                        ScrollView { content }.frame(height: 330)
                    } else {
                        content
                    }
                }
                Button {
                    showingIdle.toggle()
                } label: {
                    HStack {
                        Text(showingIdle ? "Show current work" : "Idle sessions (\(data.idle.count))")
                        Spacer()
                        Image(systemName: showingIdle ? "chevron.left" : "chevron.right")
                            .font(.system(size: 10, weight: .semibold))
                    }.contentShape(Rectangle()).frame(height: 34)
                }.padding(.horizontal, 16).foregroundStyle(.secondary)
            }
            Divider()
            HStack(spacing: 8) {
                Button { sourcesVisible.toggle() } label: {
                    HStack(spacing: 6) {
                        Image(systemName: sourcesVisible ? "chevron.down" : "chevron.right")
                            .font(.system(size: 10, weight: .semibold))
                        Text("Sources")
                    }
                }.help("Show the connection status of each agent")
                Spacer()
                Image(systemName: "cable.connector")
                Text(data.usb == "connected" ? (data.muted ? "LED muted" : "USB connected") :
                     data.usb == "disconnected" ? "USB disconnected" : "Menu only")
            }
            .foregroundStyle(.secondary).font(.system(size: 12))
            .padding(.horizontal, 16).frame(height: 36)
            if sourcesVisible {
                VStack(spacing: 6) {
                    ForEach(data.sources.keys.sorted(), id: \.self) { key in
                        HStack {
                            Text(key)
                            Spacer()
                            Text(data.sources[key] ?? "").foregroundStyle(.secondary)
                                .lineLimit(2).multilineTextAlignment(.trailing)
                        }
                    }
                }.font(.system(size: 12)).padding(.horizontal, 16).padding(.bottom, 12)
            }
            Divider()
            HStack {
                if model.demo {
                    Button("Next example") { signalHost("next") }
                } else if data.usb != "none" {
                    Button(data.muted ? "Unmute desk LED" : "Mute desk LED") {
                        signalHost(data.muted ? "unmute" : "mute")
                    }
                }
                Spacer()
                Button(model.demo ? "Close preview" : "Quit Beacon") { signalHost("quit") }
            }.padding(.horizontal, 16).frame(height: 40)
        }
        .buttonStyle(.plain)
        .frame(width: 370)
        .fixedSize(horizontal: false, vertical: true)
    }

    private func heading(_ title: String) -> some View {
        Text(title).font(.system(size: 12, weight: .semibold)).foregroundStyle(.secondary)
            .padding(.leading, 16).frame(height: 30)
    }

    private func dot(_ state: String) -> some View {
        Circle().fill(Color(nsColor: beaconColor(state))).frame(width: 9, height: 9)
    }

    private func rows(_ items: [Session]) -> some View {
        ForEach(items, id: \.key) { item in
            Button {
                selected = item.key
                copied = false
            } label: {
                HStack(spacing: 10) {
                    dot(item.state)
                    VStack(alignment: .leading, spacing: 3) {
                        Text(item.name).font(.system(size: 13, weight: .medium))
                            .lineLimit(1).truncationMode(.tail)
                        let sub = [item.provider, item.folder == item.name ? "" : item.folder,
                                   item.children.isEmpty ? "" : "+\(item.children.count) agents"]
                        Text(sub.filter { !$0.isEmpty }.joined(separator: " · "))
                            .lineLimit(1).truncationMode(.middle)
                            .font(.system(size: 12)).foregroundStyle(.secondary)
                    }
                    Spacer(minLength: 0)
                    Text(label(item.state)).font(.system(size: 12)).foregroundStyle(.secondary)
                    Image(systemName: "chevron.right").font(.system(size: 10)).foregroundStyle(.tertiary)
                }.padding(.horizontal, 9).frame(height: 52)
                    .background(RoundedRectangle(cornerRadius: 8)
                        .fill(hovered == item.key ? Color.primary.opacity(0.08) : .clear))
                    .contentShape(Rectangle())
            }.padding(.horizontal, 7).onHover { hovered = $0 ? item.key : nil }
        }
    }

    private func detail(_ item: Session) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Button { selected = nil } label: {
                Label("All sessions", systemImage: "chevron.left").foregroundStyle(.secondary)
            }
            HStack { dot(item.state); Text(item.provider + " · " + label(item.state)) }
            Text(item.name).font(.system(size: 15, weight: .medium)).lineLimit(3)
            if !item.cwd.isEmpty {
                Text((item.cwd as NSString).abbreviatingWithTildeInPath)
                    .lineLimit(2).truncationMode(.middle).foregroundStyle(.secondary)
            }
            if !item.children.isEmpty {
                Text("Subagents").fontWeight(.medium)
                ScrollView {
                    VStack(alignment: .leading, spacing: 5) {
                        ForEach(item.children.indices, id: \.self) { idx in
                            Text(item.children[idx]).lineLimit(1)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }.frame(height: min(104, CGFloat(22 * item.children.count)))
            }
            HStack(spacing: 18) {
                Button(copied ? "ID copied" : "Copy session ID") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(item.id, forType: .string)
                    copied = true
                }
                if !item.cwd.isEmpty && !model.demo {
                    Button("Show in Finder") {
                        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: item.cwd)])
                    }
                }
            }
        }.padding(16)
    }
}

final class Companion: NSObject, NSApplicationDelegate {
    private var status: NSStatusItem!
    private let popup = NSPopover()
    private var model: Model?
    private var lastState = ""
    private var lastCount = -1
    let demo = CommandLine.arguments.contains("--demo")

    func applicationDidFinishLaunching(_ notification: Notification) {
        if CommandLine.arguments.contains("--render"), let path = CommandLine.arguments.last {
            guard let line = readLine(),
                  let example = try? JSONDecoder().decode(Snapshot.self, from: Data(line.utf8))
            else { exit(2) }
            let model = Model(example, demo: true)
            let content = MenuContent(model: model).background(Color(white: 0.12))
                .clipShape(RoundedRectangle(cornerRadius: 15))
                .environment(\.colorScheme, .dark)
            let renderer = ImageRenderer(content: content)
            renderer.scale = 2
            guard let cg = renderer.cgImage,
                  let data = NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:])
            else { exit(3) }
            do { try data.write(to: URL(fileURLWithPath: path)) }
            catch { exit(4) }
            exit(0)
        }
        status = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        guard let button = status.button else { NSApp.terminate(nil); return }
        button.target = self
        button.action = #selector(toggle)
        button.wantsLayer = true
        button.imagePosition = .imageLeading
        button.image = NSImage(systemSymbolName: "circle", accessibilityDescription: "Agent Beacon")
        button.font = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .medium)
        popup.behavior = .transient
        popup.animates = false
        signalHost("ready")
        DispatchQueue.global(qos: .utility).async {
            while let line = readLine() {
                if let value = try? JSONDecoder().decode(Snapshot.self, from: Data(line.utf8)) {
                    DispatchQueue.main.async { self.receive(value) }
                }
            }
            DispatchQueue.main.async { NSApp.terminate(nil) }
        }
    }

    func receive(_ value: Snapshot) {
        let first = model == nil
        if let model = model {
            model.value = value
        } else {
            let created = Model(value, demo: demo)
            model = created
            let content = NSHostingController(rootView: MenuContent(model: created))
            content.sizingOptions = [.preferredContentSize]
            popup.contentViewController = content
        }
        if lastState != value.state || lastCount != value.count {
            lastCount = value.count
            lastState = value.state
            status.button?.title = value.count > 0 ? " \(value.count)" : ""
            status.button?.toolTip = "Agent Beacon · \(label(value.state)) · \(value.count) active"
            refreshDot()
        }
        if first && demo { toggle() }
        if first { signalHost("displayed") }
    }

    func refreshDot() {
        let state = lastState
        let image = NSImage(size: NSSize(width: 16, height: 16), flipped: false) { _ in
            let path = NSBezierPath(ovalIn: NSRect(x: 2.5, y: 2.5, width: 11, height: 11))
            beaconColor(state).setFill()
            path.fill()
            NSColor.white.withAlphaComponent(0.35).setStroke()
            path.lineWidth = 0.7
            path.stroke()
            return true
        }
        image.isTemplate = false
        status.button?.image = image
        // Animate in the compositor. A drawing timer keeps the Mac awake.
        guard let layer = status.button?.layer else { return }
        layer.removeAnimation(forKey: "beacon")
        guard !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion else { return }
        let pulse = CAKeyframeAnimation(keyPath: "opacity")
        pulse.duration = 1.8
        switch state {
        case "approval":
            pulse.values = [1, 1, 0.64, 1, 1, 0.64, 0.64]
            pulse.keyTimes = [0, 0.11, 0.18, 0.23, 0.32, 0.39, 1]
        case "input":
            pulse.values = [1, 1, 0.64, 0.64, 1]
            pulse.keyTimes = [0, 0.42, 0.55, 0.90, 1]
        case "work":
            pulse.duration = 2.8
            pulse.values = [1, 0.73, 1]
            pulse.calculationMode = .cubic
        default:
            return
        }
        pulse.repeatCount = .infinity
        layer.add(pulse, forKey: "beacon")
    }

    @objc func toggle() {
        if popup.isShown { popup.performClose(nil); return }
        guard let button = status.button, model != nil else { return }
        NSApp.activate(ignoringOtherApps: true)
        popup.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
    }
}

let app = NSApplication.shared
_ = app.setActivationPolicy(.accessory)
let delegate = Companion()
app.delegate = delegate
app.run()
