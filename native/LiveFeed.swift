import Foundation

struct Tokens: Decodable, Equatable {
    let input: Int?
    let cached: Int?
    let cacheWrite: Int?
    let output: Int?
    let reasoning: Int?
    let total: Int?

}

enum UsagePeriod: String, CaseIterable {
    case day, week, month, all

    var title: String {
        switch self {
        case .day: return "日"
        case .week: return "周"
        case .month: return "月"
        case .all: return "总计"
        }
    }

    var help: String {
        switch self {
        case .day: return "来源 Mac 的今天"
        case .week: return "本周一至今"
        case .month: return "本月一日至今"
        case .all: return "来源 Mac 仍保留的全部用量记录"
        }
    }
}

struct PeriodValues: Decodable, Equatable {
    let day: Tokens?
    let week: Tokens?
    let month: Tokens?
    let all: Tokens?

    subscript(_ period: UsagePeriod) -> Tokens? {
        switch period {
        case .day: return day
        case .week: return week
        case .month: return month
        case .all: return all
        }
    }
}

struct LiveTask: Decodable, Identifiable, Equatable {
    let id: String
    let project: String
    let name: String?
    let status: String
    let activity: String
    let updatedAt: String
    let requestId: String?
    let tokens: Tokens?
    let agent: String?
    var sourceID: String { agent ?? "codex" }
    var canReveal: Bool { sourceID == "codex" }

    var title: String {
        guard let name = name, !name.isEmpty else { return project }
        return name
    }
    var waiting: Bool { status == "waiting" }
    var requestKey: String? {
        guard waiting, let requestId = requestId, !requestId.isEmpty else { return nil }
        return id + ":" + requestId
    }
}

struct AgentUsage: Decodable, Equatable, Identifiable {
    let id: String
    let label: String
    let status: String
    let note: String
    let today: Tokens?
    let periods: PeriodValues?
    let partialPeriods: [String]?

    func stats(_ period: UsagePeriod) -> Tokens? {
        if let periods = periods { return periods[period] }
        return period == .day ? today : nil
    }
}

struct Feed: Decodable, Equatable {
    struct Usage: Decodable, Equatable {
        let today: Tokens?
        let partial: Bool?
        let timezone: String
        let periods: PeriodValues?
        let partialPeriods: [String]?
        let rangeLabels: [String: String]?

        func stats(_ period: UsagePeriod) -> Tokens? {
            if let periods = periods { return periods[period] }
            return period == .day ? today : nil
        }
    }
    let schema: Int
    let tasks: [LiveTask]
    let usage: Usage
    let agents: [AgentUsage]?
    var sources: [AgentUsage] {
        agents ?? [AgentUsage(id: "codex", label: "Codex", status: "ready", note: "Codex 会话用量记录", today: usage.today, periods: usage.periods, partialPeriods: usage.partialPeriods)]
    }
    // Date changes on each poll even for identical events. Compare only displayed fields.
    var orderedTasks: [LiveTask] {
        func priority(_ task: LiveTask) -> Int {
            if task.waiting { return 0 }
            return task.status == "running" ? 1 : 2
        }
        return tasks.sorted {
            if priority($0) != priority($1) { return priority($0) < priority($1) }
            if $0.updatedAt != $1.updatedAt { return $0.updatedAt > $1.updatedAt }
            return $0.id < $1.id
        }
    }
}

enum LinkState: Equatable {
    case connecting, connected, missing, rejected, unavailable, incompatible
    var message: String {
        switch self {
        case .connecting: return "正在连接"
        case .connected: return "已连接"
        case .missing: return "等待配置"
        case .rejected: return "配对已失效"
        case .unavailable: return "来源离线"
        case .incompatible: return "数据不可用"
        }
    }
    var detail: String {
        switch self {
        case .connecting: return "正在读取来源 Mac 的 Agent 状态。"
        case .connected: return "已连接来源 Mac。"
        case .missing: return "连接配置尚未就绪。"
        case .rejected: return "来源 Mac 拒绝了当前连接凭据。"
        case .unavailable: return "暂时连不到来源 Mac，恢复后会自动更新。"
        case .incompatible: return "来源返回的数据暂时无法读取。"
        }
    }
}

struct SourceResult {
    let state: LinkState
    let feed: Feed?
    var diagnostic: String? = nil
}

final class Source: NSObject, URLSessionTaskDelegate {
    struct Connection: Codable { let url: URL; let token: String }
    struct PairHint: Decodable { let url: URL }
    private var session: URLSession!
    private var polling = false
    private var timer: Timer?
    var onUpdate: (SourceResult) -> Void = { _ in }
    private let configURL = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Application Support/TaskIsland/connection.json")

    override init() {
        super.init()
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 5
        config.timeoutIntervalForResource = 8
        config.httpShouldSetCookies = false
        // Both supported sources are private device addresses. Use the direct
        // route even on Macs with a system web proxy or a PAC configuration.
        config.connectionProxyDictionary = [
            "HTTPEnable": 0, "HTTPSEnable": 0, "SOCKSEnable": 0,
            "ProxyAutoConfigEnable": 0, "ProxyAutoDiscoveryEnable": 0
        ]
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.urlCache = nil
        session = URLSession(configuration: config, delegate: self, delegateQueue: nil)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }

    func start() {
        poll()
        let timer = Timer(timeInterval: 2, repeats: true) { [weak self] _ in self?.poll() }
        RunLoop.main.add(timer, forMode: .common)
        self.timer = timer
    }

    private func connection() -> Connection? {
        guard let data = try? Data(contentsOf: configURL),
              let c = try? JSONDecoder().decode(Connection.self, from: data),
              ["http", "https"].contains(c.url.scheme?.lowercased() ?? ""),
              c.url.host != nil, c.url.user == nil, c.url.password == nil, !c.token.isEmpty
        else { return nil }
        return c
    }

    private static func diagnostic(_ code: Int?, _ error: Error?) -> String? {
        if let code = code { return "HTTP " + String(code) }
        if let error = error as NSError? { return error.domain + " " + String(error.code) }
        return nil
    }

    private func pairIfNeeded() {
        guard !FileManager.default.fileExists(atPath: configURL.path),
              let path = Bundle.main.url(forResource: "source", withExtension: "json"),
              let data = try? Data(contentsOf: path),
              let hint = try? JSONDecoder().decode(PairHint.self, from: data),
              ["https", "http"].contains(hint.url.scheme?.lowercased() ?? ""), hint.url.host != nil
        else { onUpdate(SourceResult(state: .missing, feed: nil)); return }
        polling = true
        var req = URLRequest(url: hint.url.deletingLastPathComponent().appendingPathComponent("pair"))
        req.httpMethod = "POST"
        session.dataTask(with: req) { [weak self] data, response, error in
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.polling = false
                let code = (response as? HTTPURLResponse)?.statusCode
                guard code == 200 || code == 201,
                      let data = data, let c = try? JSONDecoder().decode(Connection.self, from: data),
                      c.url == hint.url, !c.token.isEmpty else {
                    self.onUpdate(SourceResult(state: code == 403 || code == 401 ? .rejected : .unavailable,
                                               feed: nil, diagnostic: Self.diagnostic(code, error)))
                    return
                }
                do {
                    let fm = FileManager.default
                    try fm.createDirectory(at: self.configURL.deletingLastPathComponent(),
                                           withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
                    if !fm.fileExists(atPath: self.configURL.path) {
                        let dir = self.configURL.deletingLastPathComponent()
                        let temp = dir.appendingPathComponent(UUID().uuidString)
                        guard fm.createFile(atPath: temp.path, contents: data,
                                            attributes: [.posixPermissions: 0o600]) else { throw CocoaError(.fileWriteUnknown) }
                        defer { try? fm.removeItem(at: temp) }
                        try fm.moveItem(at: temp, to: self.configURL)
                    }
                    self.poll()
                } catch { self.onUpdate(SourceResult(state: .missing, feed: nil)) }
            }
        }.resume()
    }

    private func request(_ url: URL, token: String) -> URLRequest {
        var request = URLRequest(url: url)
        request.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        return request
    }

    func poll() {
        guard !polling else { return }
        guard let c = connection() else { pairIfNeeded(); return }
        polling = true
        var stateRequest = request(c.url, token: c.token)
        stateRequest.setValue("2", forHTTPHeaderField: "X-TaskIsland-Schema")
        session.dataTask(with: stateRequest) { [weak self] data, response, error in
            let result: SourceResult
            let code = (response as? HTTPURLResponse)?.statusCode
            if code == 401 || code == 403 {
                result = SourceResult(state: .rejected, feed: nil)
            } else if code == 200 {
                if let data = data, let feed = try? JSONDecoder().decode(Feed.self, from: data), [1, 2].contains(feed.schema) {
                    result = SourceResult(state: .connected, feed: feed)
                } else {
                    result = SourceResult(state: .incompatible, feed: nil)
                }
            } else {
                result = SourceResult(state: .unavailable, feed: nil, diagnostic: Self.diagnostic(code, error))
            }
            DispatchQueue.main.async {
                self?.polling = false
                self?.onUpdate(result)
            }
        }.resume()
    }

    func reveal(_ task: LiveTask, completion: @escaping (Bool) -> Void) {
        guard task.canReveal, UUID(uuidString: task.id) != nil, let c = connection() else { completion(false); return }
        let endpoint = c.url.deletingLastPathComponent().appendingPathComponent("open")
        var req = request(endpoint, token: c.token)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONEncoder().encode(["id": task.id])
        session.dataTask(with: req) { _, response, _ in
            let code = (response as? HTTPURLResponse)?.statusCode ?? 0
            DispatchQueue.main.async { completion((200..<300).contains(code)) }
        }.resume()
    }
}
