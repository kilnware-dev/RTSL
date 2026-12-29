"""Exercise the RTSL language server over its real stdio JSON-RPC transport."""
import json
from pathlib import Path
import queue
import subprocess
import sys
import threading

exe = Path(sys.argv[1]).resolve()
fixtures = Path(__file__).parent / "fixtures"


def frame(payload, headers=b"Content-Type: application/vscode-jsonrpc; charset=utf-8\r\n"):
    if not isinstance(payload, bytes):
        payload = json.dumps(payload, ensure_ascii=True).encode("utf-8")
    return b"content-length: " + str(len(payload)).encode("ascii") + b"\r\n" + headers + b"\r\n" + payload


def message(method, **kwargs):
    return {"jsonrpc": "2.0", "method": method, **kwargs}


def read_messages(stream, messages):
    try:
        while True:
            header = stream.readline()
            if not header:
                return
            assert header.startswith(b"Content-Length: "), header
            count = int(header[len(b"Content-Length: "):].strip())
            assert stream.readline() == b"\r\n"
            body = stream.read(count)
            assert len(body) == count
            messages.put(json.loads(body))
    except BaseException as error:
        messages.put(error)


class Client:
    def __init__(self):
        self.process = subprocess.Popen([str(exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE)
        self.messages = queue.Queue()
        self.reader = threading.Thread(target=read_messages, args=(self.process.stdout, self.messages),
                                       daemon=True)
        self.reader.start()

    def send(self, payload):
        self.process.stdin.write(frame(payload))
        self.process.stdin.flush()

    def read(self):
        value = self.messages.get(timeout=15)
        if isinstance(value, BaseException):
            raise value
        assert value["jsonrpc"] == "2.0", value
        return value

    def request(self, method, request_id, params=None):
        self.send(message(method, id=request_id, params=params))
        result = self.read()
        assert result["id"] == request_id, result
        return result

    def notify(self, method, params=None):
        self.send(message(method, params=params))

    def stop(self):
        self.process.stdin.close()
        assert self.process.wait(timeout=15) == 0
        self.reader.join(timeout=15)
        assert not self.reader.is_alive()
        assert self.messages.empty()
        assert self.process.stderr.read() == b""

    def abort(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=15)


def diagnostics(client, uri, version):
    result = client.read()
    assert result["method"] == "textDocument/publishDiagnostics", result
    params = result["params"]
    assert params["uri"] == uri
    assert params.get("version") == version
    return params["diagnostics"]


def text_document(uri):
    return {"uri": uri}


def did_open(client, uri, source, version=1):
    client.notify("textDocument/didOpen", {"textDocument": {
        "uri": uri, "languageId": "rtsl", "version": version, "text": source}})


def did_change(client, uri, source, version):
    client.notify("textDocument/didChange", {"textDocument": {
        "uri": uri, "version": version}, "contentChanges": [{"text": source}]})


def utf16_length(text):
    return len(text.encode("utf-16-le")) // 2


def highlighted(source, result, legend):
    data = result["data"]
    assert len(data) % 5 == 0
    line = column = 0
    previous_line = previous_end = 0
    lines = source.splitlines()
    for delta_line, delta_column, length, kind, modifiers in zip(*[iter(data)] * 5):
        line += delta_line
        column = delta_column if delta_line else column + delta_column
        assert line > previous_line or column >= previous_end
        assert modifiers == 0 and length > 0
        assert column + length <= utf16_length(lines[line])
        encoded = lines[line].encode("utf-16-le")
        value = encoded[column * 2:(column + length) * 2].decode("utf-16-le")
        yield (value, legend[kind])
        previous_line, previous_end = line, column + length


client = Client()
try:
    uri = "file:///unsaved shader \U0001f600.rtsl"
    other_uri = "file:///other.rtsl"
    params = {"textDocument": text_document(uri)}
    assert client.request("textDocument/documentSymbol", 0, params)["error"]["code"] == -32002

    # Parse errors are framed responses; the following request remains usable.
    for invalid in (b'{', b'{"value":trfalse}', b'{"value":"\\uD800"}', b'[] trailing'):
        client.send(invalid)
        response = client.read()
        assert response["id"] is None and response["error"]["code"] == -32700

    # Invalid UTF-8 bytes and invalid escaped scalar sequences are parse errors,
    # and a valid frame immediately following must still be readable.
    for value in (b"\x80", b"\xc0\x80", b"\xe0\x80\x80", b"\xed\xa0\x80",
                  b"\xf4\x90\x80\x80", b"\xf0\x9f", b"\xf5\x80\x80\x80"):
        client.send(b'{"jsonrpc":"2.0","method":"x","value":"' + value + b'"}')
        assert client.read()["error"]["code"] == -32700
    for value in (b"\\uDC00", b"\\uD800\\u0041", b"\\uDFFF"):
        client.send(b'{"value":"' + value + b'"}')
        assert client.read()["error"]["code"] == -32700
    for invalid_id in (None, 1.5, 2147483648, -2147483649, True, [], {}):
        client.send(message("initialize", id=invalid_id, params={}))
        result = client.read()
        assert result["id"] is None and result["error"]["code"] == -32600, result

    response = client.request("initialize", "init \U0001f680", {"capabilities": {"general": {"positionEncodings": ["utf-8", "utf-16"]}}, "rootUri": None})
    capabilities = response["result"]["capabilities"]
    assert capabilities["textDocumentSync"] == {"openClose": True, "change": 1}
    assert capabilities["positionEncoding"] == "utf-16"
    assert capabilities["documentSymbolProvider"]
    legend = capabilities["semanticTokensProvider"]["legend"]["tokenTypes"]
    client.notify("initialized", {})

    # The URI does not exist on disk: all results are from the editor text.
    source = (fixtures / "triangle.rtsl").read_text()
    did_open(client, uri, source)
    assert diagnostics(client, uri, 1) == []
    outline = client.request("textDocument/documentSymbol", 1, params)["result"]
    assert [symbol["name"] for symbol in outline] == ["scene", "Point", "Vertex", "main", "main"]
    assert [symbol["name"] for symbol in outline[1]["children"]] == ["position", "color", "normal"]
    assert [symbol["detail"] for symbol in outline[-2:]] == ["vertex", "fragment"]
    for symbol in outline:
        selection = symbol["selectionRange"]
        assert selection["start"]["line"] == selection["end"]["line"]
        assert symbol["range"]["start"]["line"] <= selection["start"]["line"]
        line = source.splitlines()[selection["start"]["line"]]
        assert line[selection["start"]["character"]:selection["end"]["character"]] == symbol["name"]

    tokens = client.request("textDocument/semanticTokens/full", 2, params)["result"]
    names = set(highlighted(source, tokens, legend))
    for value in (("uniform", "keyword"), ("mat4", "type"), ("Point", "type"),
                  ("main", "function"), ("position", "property"), ("point", "parameter"),
                  ('"stage"', "string"), ('"vertex"', "string"), ("#", "decorator"), (":", "decorator"), ("[", "decorator"), ("]", "decorator"),
                  ("dot", "function"), ("if", "controlKeyword"), ("return", "controlKeyword"), ("1.0", "number")):
        assert value in names, (value, names)

    # Multiple open documents have independent snapshots and diagnostics.
    did_open(client, other_uri, "fn broken() -> f32 { return unknown; }")
    bad = diagnostics(client, other_uri, 1)
    assert bad[0]["message"] == "unknown value"
    assert bad[0]["source"] == "rtslc" and bad[0]["severity"] == 1
    assert client.request("textDocument/documentSymbol", 3, params)["result"] == outline

    # CRLF and non-BMP UTF-16 positions are measured from the editor snapshot,
    # not from byte columns or an on-disk file.
    invalid_prefix = "/* \U0001f600 */ "
    lexical = invalid_prefix + "@"
    did_change(client, uri, "\r\n" + lexical, 2)
    bad = diagnostics(client, uri, 2)
    assert bad[0]["message"] == "invalid source character"
    assert bad[0]["range"] == {
        "start": {"line": 1, "character": utf16_length(invalid_prefix)},
        "end": {"line": 1, "character": utf16_length(lexical)}}
    assert client.request("textDocument/semanticTokens/full", 4, params)["result"] == {"data": []}

    did_change(client, uri, "fn broken() -> f32 { return 1.0 }", 3)
    assert diagnostics(client, uri, 3)[0]["message"] == "expected semicolon"
    did_change(client, uri, "fn broken() -> f32 { return unknown; }", 4)
    assert diagnostics(client, uri, 4)[0]["message"] == "unknown value"
    did_change(client, uri, source, 5)
    assert diagnostics(client, uri, 5) == []

    # Invalid, duplicate and stale versions cannot replace a newer snapshot.
    for version in (5, 4, 1.5, 2147483648, -2147483649, None, True):
        did_change(client, uri, "fn stale() -> f32 { return unknown; }", version)
        assert client.request("textDocument/documentSymbol", "stale", params)["result"] == outline
    # An escaped string ID is returned losslessly as its decoded JSON value.
    client.send(b'{"jsonrpc":"2.0","id":"escaped\\uD83D\\uDE00","method":"unknown/method"}')
    assert client.read()["id"] == "escaped\U0001f600"
    # Signed boundary IDs and versions are valid LSP integers.
    assert client.request("unknown/method", -2147483648)["error"]["code"] == -32601
    assert client.request("unknown/method", 2147483647)["error"]["code"] == -32601
    edge_uri = "file:///edge.rtsl"
    did_open(client, edge_uri, source, -2147483648)
    assert diagnostics(client, edge_uri, -2147483648) == []
    did_change(client, edge_uri, source, 2147483647)
    assert diagnostics(client, edge_uri, 2147483647) == []
    client.notify("textDocument/didClose", {"textDocument": text_document(edge_uri)})
    assert diagnostics(client, edge_uri, None) == []

    # Ranged changes are not accepted after negotiating full sync, and unknown
    # notifications produce no response. A subsequent request still finds the
    # unmodified full snapshot.
    client.notify("textDocument/didChange", {"textDocument": {"uri": uri, "version": 6},
                  "contentChanges": [{"range": {"start": {"line": 0, "character": 0},
                                                "end": {"line": 0, "character": 1}},
                                      "text": "x"}]})
    client.notify("$/cancelRequest", {"id": 99})
    assert client.request("textDocument/documentSymbol", 7, params)["result"] == outline

    client.notify("textDocument/didClose", params)
    assert diagnostics(client, uri, None) == []
    assert client.request("textDocument/documentSymbol", 8, params)["result"] == []
    assert client.request("textDocument/semanticTokens/full", 9, params)["result"] == {"data": []}
    assert client.request("textDocument/documentSymbol", 10,
                          {"textDocument": text_document(other_uri)})["result"][0]["name"] == "broken"
    assert client.request("unknown/method", 11)["error"]["code"] == -32601
    client.notify("textDocument/didClose", {"textDocument": text_document(other_uri)})
    assert diagnostics(client, other_uri, None) == []

    assert client.request("shutdown", "done")["result"] is None
    assert client.request("textDocument/documentSymbol", 12, params)["error"]["code"] == -32600
    client.notify("exit")
    client.stop()
finally:
    client.abort()

# Visual Studio opts in to native semantic snapshots. Verify the packet
# matches the ordinary request, has a precise UTF-8 snapshot fingerprint,
# and is explicitly cleared on close. Standard LSP clients see no extras.
client = Client()
try:
    response = client.request("initialize", 1, {"initializationOptions": {"rtslVisualStudio": True}})
    legend = response["result"]["capabilities"]["semanticTokensProvider"]["legend"]["tokenTypes"]
    uri = "file:///shader.rtsl"
    params = {"textDocument": text_document(uri)}
    source = "/* 😀 */\r\n" + '#["numeric": 42, "flag": true]\n' + (fixtures / "triangle.rtsl").read_text()
    did_open(client, uri, source)
    assert diagnostics(client, uri, 1) == []
    packet = client.read()
    assert packet["method"] == "rtsl/semanticTokens"
    tokens = packet["params"]
    assert tokens["uri"] == uri and tokens["version"] == 1 and tokens["legend"] == legend
    value = 14695981039346656037
    for byte in source.encode("utf-8"):
        value = ((value ^ byte) * 1099511628211) & ((1 << 64) - 1)
    assert tokens["fingerprint"] == str(value)
    assert tokens["tokens"] == client.request("textDocument/semanticTokens/full", 2, params)["result"]
    colors = set(highlighted(source, tokens["tokens"], legend))
    for value in (("if", "controlKeyword"), ("return", "controlKeyword"),
                  ("main", "function"), ("dot", "function"),
                  ('"stage"', "string"), ('"vertex"', "string"),
                  ("42", "number"), ("true", "keyword"), (":", "decorator")):
        assert value in colors, (value, colors)

    did_change(client, uri, source.replace("light", "brightness"), 2)
    assert diagnostics(client, uri, 2) == []
    changed = client.read()["params"]
    assert changed["version"] == 2 and changed["fingerprint"] != tokens["fingerprint"]
    client.notify("textDocument/didClose", params)
    assert diagnostics(client, uri, None) == []
    assert client.read()["params"] == {"uri": uri, "closed": True}
    assert client.request("shutdown", 3)["result"] is None
    client.notify("exit")
    client.stop()
finally:
    client.abort()

for invalid in (b"\r\n", b"Content-Length: 16777217\r\n\r\n",
                b"Invalid Header: x\r\nContent-Length: 2\r\n\r\n{}",
                b"Content-Length: 2\r\nMissingColon\r\n\r\n{}",
                b"Content-Length: +2\r\n\r\n{}",
                b"Content-Length: 2\r\nContent-Length: 2\r\n\r\n{}",
                b"Content-Length: 10\r\n\r\n{}",
                frame(message("exit"))):
    failed = subprocess.run([str(exe)], input=invalid, capture_output=True, timeout=15)
    assert failed.returncode == 1, failed
    assert failed.stdout == b"" and failed.stderr == b"", failed

print("RTSL LSP integration tests passed")
