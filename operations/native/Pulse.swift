// Mini only. The ping URL never enters arguments, command output, state or logs.
import Foundation
import LocalAuthentication
import Security

let item: [String:Any] = [
    kSecClass as String:kSecClassGenericPassword,
    kSecAttrService as String:"com.popsedge.heartbeat.v1",
    kSecAttrAccount as String:"Pops Edge Healthchecks UUID"
]
let base = "https://hc-ping.com/"
func checked(_ value:String) -> String? {
    guard value.hasPrefix(base), value.utf8.count == base.utf8.count + 36,
          let uuid = UUID(uuidString:String(value.dropFirst(base.count))),
          value.lowercased() == base + uuid.uuidString.lowercased() else { return nil }
    return value.lowercased()
}
func readURL(_ interactive:Bool = false) -> String? {
    var query = item
    if !interactive {
        let ctx = LAContext()
        ctx.interactionNotAllowed = true
        query[kSecUseAuthenticationContext as String] = ctx
    }
    query[kSecReturnData as String] = true
    var value:CFTypeRef?
    guard SecItemCopyMatching(query as CFDictionary,&value) == errSecSuccess,
          let data = value as? Data, let s = String(data:data,encoding:.utf8) else { return nil }
    return checked(s)
}
func storeURL(_ link:String) -> Bool {
    guard let url = checked(link) else { return false }
    let data = Data(url.utf8)
    var record = item
    record[kSecValueData as String] = data
    let rc = SecItemAdd(record as CFDictionary,nil)
    if rc == errSecDuplicateItem {
        guard SecItemUpdate(item as CFDictionary,
                            [kSecValueData as String:data] as CFDictionary) == errSecSuccess else { return false }
    } else if rc != errSecSuccess { return false }
    return readURL(true) == url
}
final class NoRedirect: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping @Sendable (URLRequest?) -> Void) { completionHandler(nil) }
}
func classify(_ code:Int,_ body:Data) -> String {
    let reply = String(data:body,encoding:.utf8)?.trimmingCharacters(in:.whitespacesAndNewlines)
    if code == 200 && reply == "OK" { return "accepted" }
    if code == 429 || reply == "OK (rate limited)" { return "limited" }
    if (500...599).contains(code) { return "temporary" }
    return "rejected"
}
func ping(_ value:String) async -> String {
    guard let link = checked(value), let url = URL(string:link) else { return "invalid" }
    let cfg = URLSessionConfiguration.ephemeral
    cfg.urlCache = nil
    cfg.httpCookieStorage = nil
    cfg.urlCredentialStorage = nil
    cfg.timeoutIntervalForResource = 15
    cfg.timeoutIntervalForRequest = 10
    let session = URLSession(configuration:cfg,delegate:NoRedirect(),delegateQueue:nil)
    defer { session.invalidateAndCancel() }
    var req = URLRequest(url:url,cachePolicy:.reloadIgnoringLocalCacheData)
    req.httpMethod = "POST"
    req.httpBody = Data()
    req.setValue("Heartbeat/1",forHTTPHeaderField:"User-Agent")
    do {
        let (body,response) = try await session.data(for:req)
        return classify((response as? HTTPURLResponse)?.statusCode ?? 0,body)
    } catch { return "unconfirmed" }
}
func run() async -> String {
    switch CommandLine.arguments.last {
    case "self-test":
        let id = "12345678-1234-4567-8000-000000000000"
        let link = base + id
        let invalid = ["http://hc-ping.com/"+id,"https://hc-ping.com.example.org/"+id,
                       base+"../"+id,link+"?create=1",link+"/fail",link+"#foo",
                       "https://hc-ping.com@localhost/"+id,base+"bad",link+"\n"]
        let replies = [(200,"OK","accepted"),(200,"OK\n","accepted"),(200,"OK (not found)","rejected"),
                       (200,"OK (rate limited)","limited"),(200,"","rejected"),(429,"","limited"),
                       (302,"OK","rejected"),(403,"OK","rejected"),(503,"OK","temporary")]
        return checked(link) == link && invalid.allSatisfy{checked($0)==nil}
            && replies.allSatisfy{classify($0.0,Data($0.1.utf8))==$0.2} ? "passed" : "failed"
    case "pair":
        guard let line = readLine(), let url = checked(line) else { return "invalid" }
        return storeURL(url) ? "saved" : "keychain"
    case "tick":
        guard let url = readURL() else { return "keychain" }
        return await ping(url)
    default: return "invalid"
    }
}
print(await run())
