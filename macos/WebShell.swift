// WebShell: a native macOS window around a local web app (the macOS stand-in for a GTK + WebKit window).
// Reads Contents/Resources/shell.json, starts the app's local server as a child process, waits for the
// first line it prints on stdout (the page URL, token in the fragment: the token travels through a
// private pipe, never on a command line), and shows that page. Links leaving the server open in the
// default browser. Closing the window stops the server.
import Cocoa
import WebKit

struct ShellConfig: Decodable {
    let title: String
    let argv: [String]
    let cwd: String?
    let env: [String: String]?
    let log: String
    let width: Double
    let height: Double
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate,
                         WKScriptMessageHandler {
    private var window: NSWindow?
    private var log: FileHandle?
    private var server: Process?
    private var base = ""
    private var stdoutBuffer = Data()
    private var opened = false
    private var quitting = false
    // The app's name for menus and dialogs: the executable's name until shell.json (its title) is read.
    private var title = ProcessInfo.processInfo.processName

    func applicationDidFinishLaunching(_ notification: Notification) {
        let cfg: ShellConfig
        do {
            guard let url = Bundle.main.url(forResource: "shell", withExtension: "json") else {
                return fatal("shell.json is missing from the app bundle.")
            }
            cfg = try JSONDecoder().decode(ShellConfig.self, from: Data(contentsOf: url))
        } catch {
            return fatal("shell.json cannot be read: \(error.localizedDescription)")
        }
        title = cfg.title
        buildMenu()
        startServer(cfg)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func startServer(_ cfg: ShellConfig) {
        let logURL = URL(fileURLWithPath: (cfg.log as NSString).expandingTildeInPath)
        do {
            try FileManager.default.createDirectory(at: logURL.deletingLastPathComponent(), withIntermediateDirectories: true)
            if !FileManager.default.fileExists(atPath: logURL.path) {
                FileManager.default.createFile(atPath: logURL.path, contents: nil)
            }
        } catch {
            return fatal("Cannot create the log \(logURL.path): \(error.localizedDescription)")
        }
        guard let log = try? FileHandle(forWritingTo: logURL) else {
            return fatal("Cannot open the log \(logURL.path).")
        }
        log.seekToEndOfFile()
        self.log = log

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: (cfg.argv[0] as NSString).expandingTildeInPath)
        proc.arguments = Array(cfg.argv.dropFirst())
        if let cwd = cfg.cwd { proc.currentDirectoryURL = URL(fileURLWithPath: (cwd as NSString).expandingTildeInPath) }
        var env = ProcessInfo.processInfo.environment
        for (k, v) in cfg.env ?? [:] { env[k] = (v as NSString).expandingTildeInPath }
        proc.environment = env
        let out = Pipe()
        proc.standardOutput = out
        proc.standardError = log
        proc.standardInput = FileHandle.nullDevice
        out.fileHandleForReading.readabilityHandler = { [weak self] h in
            let chunk = h.availableData
            // End of the stream (the server is gone): without this the handler is called again forever.
            if chunk.isEmpty { h.readabilityHandler = nil; return }
            DispatchQueue.main.async { self?.serverPrinted(chunk, cfg: cfg) }
        }
        proc.terminationHandler = { [weak self] p in
            DispatchQueue.main.async {
                guard let self = self, !self.quitting else { return }
                self.fatal("The server stopped (exit \(p.terminationStatus)). Details: \(logURL.path)")
            }
        }
        do { try proc.run() } catch {
            return fatal("Cannot start \(cfg.argv[0]): \(error.localizedDescription)")
        }
        server = proc
        DispatchQueue.main.asyncAfter(deadline: .now() + 20) { [weak self] in
            guard let self = self, !self.opened, !self.quitting else { return }
            self.fatal("The server did not answer in 20 seconds. Details: \(logURL.path)")
        }
    }

    private func serverPrinted(_ chunk: Data, cfg: ShellConfig) {
        if opened || chunk.isEmpty { return }
        stdoutBuffer.append(chunk)
        guard let nl = stdoutBuffer.firstIndex(of: 0x0A) else { return }
        let line = String(decoding: stdoutBuffer[..<nl], as: UTF8.self).trimmingCharacters(in: .whitespaces)
        stdoutBuffer.removeAll()
        guard let url = URL(string: line), url.scheme == "http", url.host == "127.0.0.1", let port = url.port else {
            return fatal("The server printed something that is not its local address.")
        }
        opened = true
        base = "http://127.0.0.1:\(port)/"
        note("window: server is on \(base)")
        openWindow(cfg, url: url)
    }

    private func openWindow(_ cfg: ShellConfig, url: URL) {
        let conf = WKWebViewConfiguration()
        conf.websiteDataStore = .nonPersistent()
        // The page's errors go to the app log (there is no console to read them in).
        let hook = """
        (() => {
          const send = (kind, text) => window.webkit.messageHandlers.shell.postMessage(kind + ": " + text);
          addEventListener("error", e => send("page error", `${e.message} (${e.filename}:${e.lineno})`));
          addEventListener("unhandledrejection", e => send("unhandled rejection", String(e.reason)));
          const original = console.error.bind(console);
          console.error = (...a) => { send("console.error", a.map(String).join(" ")); original(...a); };
        })();
        """
        conf.userContentController.addUserScript(WKUserScript(source: hook, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        conf.userContentController.add(self, name: "shell")
        let web = WKWebView(frame: .zero, configuration: conf)
        web.navigationDelegate = self
        web.uiDelegate = self
        let win = NSWindow(contentRect: NSRect(x: 0, y: 0, width: cfg.width, height: cfg.height),
                           styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        win.title = cfg.title
        win.contentView = web
        win.delegate = self
        win.setFrameAutosaveName(cfg.title)
        if !win.setFrameUsingName(cfg.title) { win.center() }
        win.makeKeyAndOrderFront(nil)
        window = win
        web.load(URLRequest(url: url))
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        note("\(message.body)")
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        webView.evaluateJavaScript("document.title + ' | ' + document.body.innerText.length + ' characters'") { [weak self] r, _ in
            self?.note("window: page loaded (\(r ?? "?"))")
        }
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        note("window: page failed: \(error.localizedDescription)")
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        note("window: page failed to start: \(error.localizedDescription)")
    }

    private func note(_ text: String) {
        let stamp = ISO8601DateFormatter().string(from: Date())
        log?.write(Data("\(stamp) WebShell \(text)\n".utf8))
    }

    // Pages of the local server stay in the window; everything else goes to the default browser.
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { return decisionHandler(.cancel) }
        if url.absoluteString.hasPrefix(base) || url.scheme == "about" { return decisionHandler(.allow) }
        NSWorkspace.shared.open(url)
        decisionHandler(.cancel)
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url { NSWorkspace.shared.open(url) }
        return nil
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = NSAlert(); a.messageText = message; a.runModal(); completionHandler()
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let a = NSAlert(); a.messageText = message
        a.addButton(withTitle: "OK"); a.addButton(withTitle: "Anulează")
        completionHandler(a.runModal() == .alertFirstButtonReturn)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationWillTerminate(_ notification: Notification) { stopServer() }

    private func stopServer() {
        quitting = true
        guard let p = server, p.isRunning else { return }
        p.terminate()
        let deadline = Date().addingTimeInterval(3)
        while p.isRunning && Date() < deadline { usleep(50_000) }
        if p.isRunning { kill(p.processIdentifier, SIGKILL) }
    }

    private func fatal(_ message: String) {
        if quitting { return }
        note("fatal: \(message)")
        stopServer()
        let a = NSAlert()
        a.alertStyle = .critical
        a.messageText = title
        a.informativeText = message
        a.runModal()
        NSApp.terminate(nil)
    }

    // Without an Edit menu, Cmd+C / Cmd+V / Cmd+A do nothing inside the page.
    private func buildMenu() {
        let name = title
        let main = NSMenu()
        let appItem = NSMenuItem(); main.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "Ascunde \(name)", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Închide \(name)", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        let editItem = NSMenuItem(); main.addItem(editItem)
        let edit = NSMenu(title: "Editare")
        edit.addItem(withTitle: "Anulează", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(withTitle: "Refă", action: Selector(("redo:")), keyEquivalent: "Z")
        edit.addItem(.separator())
        edit.addItem(withTitle: "Taie", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copiază", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Lipește", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Selectează tot", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit
        let winItem = NSMenuItem(); main.addItem(winItem)
        let win = NSMenu(title: "Fereastră")
        win.addItem(withTitle: "Minimizează", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        win.addItem(withTitle: "Închide fereastra", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        winItem.submenu = win
        NSApp.mainMenu = main
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
