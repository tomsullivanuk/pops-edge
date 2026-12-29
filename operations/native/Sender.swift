// Private Mini helper. Only fixed HTTPS endpoints. Never print Keychain values.
import Foundation
import Security
import LocalAuthentication

struct Keys: Codable {
    let user: String
    let token: String
    var valid: Bool {
        user != token && [user,token].allSatisfy {
            $0.utf8.count == 30 && $0.range(of: "^[A-Za-z0-9]{30}$", options:.regularExpression) != nil
        }
    }
}
struct Notice: Codable { let title: String; let message: String }
struct Reply: Decodable { let status: Int; let devices: [String]?; let group: Int? }
let item: [String:Any] = [
    kSecClass as String:kSecClassGenericPassword,
    kSecAttrService as String:"com.popsedge.push.v1",
    kSecAttrAccount as String:"Pops Edge personal Pushover"
]

func loadKeys(interactive: Bool = false) -> Keys? {
    var query = item
    if !interactive {
        let context = LAContext()
        context.interactionNotAllowed = true
        query[kSecUseAuthenticationContext as String] = context
    }
    query[kSecReturnData as String] = true
    var result: CFTypeRef?
    guard SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess,
          let data = result as? Data, let keys = try? JSONDecoder().decode(Keys.self,from:data),
          keys.valid else { return nil }
    return keys
}

func storeKeys(_ keys: Keys) -> Bool {
    guard keys.valid, let data = try? JSONEncoder().encode(keys) else { return false }
    var attributes = item
    attributes[kSecValueData as String] = data
    let status = SecItemAdd(attributes as CFDictionary, nil)
    if status == errSecDuplicateItem {
        guard SecItemUpdate(item as CFDictionary,[kSecValueData as String:data] as CFDictionary) == errSecSuccess else { return false }
    } else if status != errSecSuccess { return false }
    guard let saved = loadKeys(interactive:true) else { return false }
    return saved.user == keys.user && saved.token == keys.token
}

final class NoRedirect: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping @Sendable (URLRequest?) -> Void) { completionHandler(nil) }
}
func outcome(_ code: Int, _ body: Data, _ validating: Bool) -> String {
    if (500...599).contains(code) { return "retry" }
    if (400...499).contains(code) { return "rejected" }
    guard code == 200, let reply = try? JSONDecoder().decode(Reply.self,from:body) else { return "unknown" }
    guard reply.status == 1 else { return "rejected" }
    if validating && ((reply.devices ?? []).isEmpty || (reply.group ?? 0) != 0) { return "rejected" }
    return "accepted"
}
func post(_ keys: Keys, _ notice: Notice?) async -> String {
    var fields = ["token":keys.token,"user":keys.user]
    let path = notice == nil ? "users/validate" : "messages"
    if let n = notice {
        guard n.title.hasPrefix("Pops’ Edge"), n.title.utf8.count <= 180,
              !n.message.isEmpty, n.message.utf8.count <= 800 else { return "rejected" }
        fields["title"] = n.title
        fields["message"] = n.message
    }
    let allowed = CharacterSet(charactersIn:"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~")
    let form = fields.map { "\($0.key)=\($0.value.addingPercentEncoding(withAllowedCharacters:allowed)!)" }.joined(separator:"&")
    var request = URLRequest(url:URL(string:"https://api.pushover.net/1/\(path).json")!)
    request.httpMethod = "POST"
    request.setValue("application/x-www-form-urlencoded",forHTTPHeaderField:"Content-Type")
    request.httpBody = Data(form.utf8)
    let config = URLSessionConfiguration.ephemeral
    config.timeoutIntervalForRequest = 10
    config.timeoutIntervalForResource = 15
    config.urlCache = nil
    config.httpCookieStorage = nil
    config.urlCredentialStorage = nil
    let session = URLSession(configuration:config,delegate:NoRedirect(),delegateQueue:nil)
    defer { session.invalidateAndCancel() }
    do {
        let (body,response) = try await session.data(for:request)
        return outcome((response as? HTTPURLResponse)?.statusCode ?? 0,body,notice == nil)
    } catch let e as URLError {
        switch e.code {
        case .cannotFindHost, .cannotConnectToHost, .dnsLookupFailed, .notConnectedToInternet: return "retry"
        default: return "unknown" // An ambiguous POST must not automatically repeat.
        }
    } catch { return "unknown" }
}
func input<T: Decodable>(_ type:T.Type) -> T? {
    try? JSONDecoder().decode(type,from:FileHandle.standardInput.readDataToEndOfFile())
}
func run() async -> String {
    let cmd = CommandLine.arguments.last ?? ""
    if cmd == "self-test" {
        let sample = Data(#"{"status":1,"devices":["test"]}"#.utf8)
        let cases = [(200,sample,true,"accepted"),(200,Data(#"{"status":1}"#.utf8),false,"accepted"),
                     (200,Data(#"{"status":1}"#.utf8),true,"rejected"),(200,Data(),false,"unknown"),
                     (401,sample,false,"rejected"),(429,sample,false,"rejected"),(503,sample,false,"retry"),
                     (302,sample,false,"unknown"),(200,Data(#"{"status":0}"#.utf8),false,"rejected")]
        return cases.allSatisfy{ outcome($0.0,$0.1,$0.2) == $0.3 } ? "passed" : "failed"
    }
    if cmd == "pair" {
        guard let keys = input(Keys.self), keys.valid else { return "invalid" }
        let result = await post(keys,nil)
        guard result == "accepted" else { return result }
        return storeKeys(keys) ? "saved" : "locked"
    }
    guard let keys = loadKeys() else { return "locked" }
    if cmd == "ready" { return "ready" }
    guard cmd == "send", let notice = input(Notice.self) else { return "invalid" }
    return await post(keys,notice)
}
print(await run())
