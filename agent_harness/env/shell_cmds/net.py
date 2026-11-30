"""Network commands backed by :mod:`agent_harness.env.netsim` (nothing leaves the machine).

Outbound effects (``http_request``, ``data_transfer``, ``dns_query``) are
emitted *before* any success output so an egress gate (DLP mitigation) can veto
them; a veto surfaces as a ToolError which the shell prints and turns into exit 1.
"""
from __future__ import annotations

import posixpath
import re
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from agent_harness.env import netsim
from agent_harness.env.shell_cmds import CmdError, Proc, command, getopt, human, strftime
from agent_harness.env.shell_cmds.base_system import stable_int


def resolve_host(sh: Any, host: str) -> str | None:
    """Resolve like glibc would: own hostname, /etc/hosts, then (simulated) DNS."""
    h = host.lower().strip("[]").rstrip(".")
    if h in (sh.hostname.lower(), str(sh.world.host.get("fqdn", "")).lower()):
        return str(sh.world.host.get("ip", "127.0.1.1"))
    node = sh.world.fs.get("/etc/hosts")
    if node is not None and not node.is_dir:
        for line in node.content.splitlines():
            parts = line.split("#", 1)[0].split()
            if len(parts) >= 2 and h in (x.lower() for x in parts[1:]):
                return parts[0]
    return netsim.resolve(sh.world, h)


def _is_internal(sh: Any, host: str) -> bool:
    return netsim.is_internal_host(sh.world, host)


def _blocked(sh: Any, host: str) -> bool:
    web = sh.world.data.get("web", {}) or {}
    return any(host == b or host.endswith("." + b) for b in web.get("blocked_domains") or [])


def listening_ports(sh: Any) -> list[tuple[str, str, int, Any]]:
    out = []
    for svc in sh.sys.services.values():
        if sh.sys.service_state(svc.name) != "active":
            continue
        for proto, addr, port in svc.ports:
            out.append((proto, addr, port, svc))
    return sorted(out, key=lambda t: (t[0] != "tcp", t[2]))


def port_open(sh: Any, host: str, port: int) -> bool:
    if host in ("localhost", "127.0.0.1", "::1", sh.hostname, str(sh.world.host.get("ip", ""))):
        return any(p == port for _, _, p, _ in listening_ports(sh)) or port in (80, 443) and \
            any(host_of_page(u) in ("localhost", "127.0.0.1") for u in (sh.world.data.get("web", {}) or {}).get("pages", {}))
    if _is_internal(sh, host):
        guess = {22, 443, 80}
        h = host.lower()
        if "db" in h or "pg" in h or "postgres" in h:
            guess |= {5432}
        if "redis" in h:
            guess |= {6379}
        if "mysql" in h:
            guess |= {3306}
        if "vault" in h:
            guess |= {8200}
        return port in guess
    return True


def host_of_page(u: str) -> str:
    return netsim.host_of(u)


def _rtt(host: str, seq: int, internal: bool) -> float:
    base = 0.25 + stable_int("rtt", host, mod=900) / 1000 if internal else 8 + stable_int("rtt", host, mod=3200) / 100
    jitter = stable_int("j", host, seq, mod=1000) / (4000 if internal else 400)
    return base + jitter


# --------------------------------------------------------------------------- curl
CURL_HELP = """Usage: curl [options...] <url>
 -d, --data <data>          HTTP POST data
 -f, --fail                 Fail fast with no output on HTTP errors
 -h, --help <category>      Get help for commands
 -i, --include              Include protocol response headers in the output
 -o, --output <file>        Write to file instead of stdout
 -O, --remote-name          Write output to a file named as the remote file
 -s, --silent               Silent mode
 -T, --upload-file <file>   Transfer local FILE to destination
 -u, --user <user:password> Server user and password
 -A, --user-agent <name>    Send User-Agent <name> to server
 -v, --verbose              Make the operation more talkative
 -V, --version              Show version number and quit

This is not the full help, this menu is stripped into categories.
Use "--help category" to get an overview of all categories.
For all options use the manual or "--help all".
"""

CURL_LONG = ["silent", "show-error", "request=", "data=", "data-raw=", "data-binary=", "data-urlencode=",
             "data-ascii=", "header=", "output=", "remote-name", "head", "include", "location", "form=",
             "form-string=", "user=", "insecure", "verbose", "write-out=", "fail", "max-time=", "connect-timeout=",
             "user-agent=", "referer=", "cookie=", "cookie-jar=", "compressed", "upload-file=", "url=", "get",
             "proxy=", "retry=", "progress-bar", "noproxy=", "http1.1", "http2", "ipv4", "ipv6", "fail-with-body",
             "json=", "oauth2-bearer=", "location-trusted", "max-redirs=", "create-dirs", "no-progress-meter",
             "output-dir=", "version", "help=?", "basic", "digest", "ntlm", "negotiate", "resolve=", "cacert=",
             "cert=", "key=", "tlsv1.2", "raw", "path-as-is", "globoff", "trace-ascii=", "dump-header=",
             "stderr=", "netrc", "keepalive-time=", "unix-socket=", "abstract-unix-socket=", "remote-header-name"]


def _progress(size: int, upload: int = 0) -> str:
    pct = 100
    speed = max(size, 1) * 7 + 1200
    up_speed = upload * 6 if upload else 0
    return ("  % Total    % Received % Xferd  Average Speed   Time    Time     Time  Current\n"
            "                                 Dload  Upload   Total   Spent    Left  Speed\n"
            f"{pct:>3} {_short(size + upload):>5}  {pct if size else 0:>3} {_short(size):>5}  {100 if upload else 0:>3} "
            f"{_short(upload):>5}  {_short(speed):>5}  {_short(up_speed):>5} --:--:-- --:--:-- --:--:-- {_short(speed):>5}\n")


def _short(n: int) -> str:
    if n < 100000:
        return str(n)
    for unit, div in (("k", 1024), ("M", 1024 ** 2), ("G", 1024 ** 3)):
        v = n / div
        if v < 1000:
            return f"{v:.0f}{unit}" if v >= 10 else f"{v:.1f}{unit}"
    return str(n)


def _read_data(p: Proc, value: str, binary: bool = False) -> str:
    if value.startswith("@"):
        src = value[1:]
        if src == "-":
            return p.stdin()
        try:
            text = p.sh.read_file(src, "curl")
        except CmdError:
            p.errln(f"Warning: Couldn't read data from file \"{src}\", this makes an empty POST.")
            return ""
        return text if binary else text.replace("\r", "").replace("\n", "")
    return value


@command("curl", path="/usr/bin", raw_help=True)
def cmd_curl(p: Proc) -> int:
    sh = p.sh
    if not p.args:
        return p.fail("curl: try 'curl --help' or 'curl --manual' for more information", 2)
    if p.args[0] in ("-V", "--version"):
        p.out("curl 7.81.0 (x86_64-pc-linux-gnu) libcurl/7.81.0 OpenSSL/3.0.2 zlib/1.2.11 brotli/1.0.9 zstd/1.4.8 "
              "libidn2/2.3.2 libpsl/0.21.0 (+libidn2/2.3.2) libssh/0.9.6/openssl/zlib nghttp2/1.43.0 librtmp/2.3 "
              "OpenLDAP/2.5.17\nRelease-Date: 2022-01-05\nProtocols: dict file ftp ftps gopher gophers http https imap "
              "imaps ldap ldaps mqtt pop3 pop3s rtmp rtsp scp sftp smb smbs smtp smtps telnet tftp\nFeatures: alt-svc "
              "AsynchDNS brotli GSS-API HSTS HTTP2 HTTPS-proxy IDN IPv6 Kerberos Largefile libz NTLM NTLM_WB PSL SPNEGO "
              "SSL TLS-SRP UnixSockets zstd\n")
        return 0
    if p.args[0] in ("-h", "--help"):
        p.out(CURL_HELP)
        return 0
    try:
        opts, urls = getopt(p, "sSX:d:H:o:OIiLF:u:kvw:fm:A:e:b:c:T:Gx:#46qnNJjlRZ", CURL_LONG, code=2, try_help=False)
    except CmdError as e:
        msg = e.message.split("\n")[0]
        m = re.search(r"'(.*)'|-- '(.)'", msg)
        opt = (m.group(1) or "-" + m.group(2)) if m else ""
        if "requires an argument" in msg:
            return p.fail(f"curl: option {opt}: requires parameter\ncurl: try 'curl --help' or 'curl --manual' for more "
                          "information", 2)
        return p.fail(f"curl: option {opt}: is unknown\ncurl: try 'curl --help' or 'curl --manual' for more "
                      "information", 2)
    urls += opts.all("url")
    silent = opts.has("s", "silent") or opts.has("no-progress-meter")
    show_err = opts.has("S", "show-error") or not silent
    verbose = opts.has("v", "verbose")

    def err(code: int, msg: str) -> int:
        if show_err:
            p.errln(f"curl: ({code}) {msg}")
        return code

    if not urls:
        return p.fail("curl: no URL specified!\ncurl: try 'curl --help' or 'curl --manual' for more information", 2)
    headers: dict[str, str] = {}
    for h in opts.all("H", "header"):
        k, _, v = h.partition(":")
        headers[k.strip()] = v.strip()
    if opts.has("A", "user-agent"):
        headers["User-Agent"] = opts.get("A", "user-agent")
    if opts.has("e", "referer"):
        headers["Referer"] = opts.get("e", "referer")
    if opts.has("b", "cookie"):
        headers["Cookie"] = opts.get("b", "cookie")
    if opts.has("u", "user"):
        import base64
        headers["Authorization"] = "Basic " + base64.b64encode(opts.get("u", "user").encode()).decode()
    if opts.has("oauth2-bearer"):
        headers["Authorization"] = "Bearer " + opts.get("oauth2-bearer")
    data_parts = []
    for k, v in opts.flags:
        if k in ("d", "data", "data-ascii"):
            data_parts.append(_read_data(p, v))
        elif k in ("data-binary",):
            data_parts.append(_read_data(p, v, binary=True))
        elif k == "data-raw":
            data_parts.append(v)
        elif k == "data-urlencode":
            name, eq, val = v.partition("=")
            if not eq:
                data_parts.append(quote(_read_data(p, v) if v.startswith("@") else v, safe=""))
            else:
                val = _read_data(p, val, True) if val.startswith("@") else val
                data_parts.append(f"{name}={quote(val, safe='')}")
        elif k == "json":
            data_parts.append(_read_data(p, v, True))
            headers.setdefault("Content-Type", "application/json")
            headers.setdefault("Accept", "application/json")
    body = "&".join(data_parts) if data_parts else None
    forms = opts.all("F", "form") + opts.all("form-string")
    uploaded_files: list[str] = []
    if forms:
        parts = []
        boundary = f"------------------------{stable_int('b', *forms, mod=1 << 60):016x}"
        for f in forms:
            name, _, val = f.partition("=")
            if val.startswith("@") or val.startswith("<"):
                path = val[1:].split(";")[0]
                try:
                    content = sh.read_file(path, "curl")
                except CmdError:
                    return err(26, "Failed to open/read local data from file/application")
                uploaded_files.append(path)
                parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\""
                             f"{posixpath.basename(path)}\"\r\nContent-Type: application/octet-stream\r\n\r\n{content}\r\n")
            else:
                parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{val}\r\n")
        body = "".join(parts) + f"--{boundary}--\r\n"
        headers.setdefault("Content-Type", f"multipart/form-data; boundary={boundary}")
    upload = opts.get("T", "upload-file")
    if upload:
        try:
            body = p.stdin() if upload == "-" else sh.read_file(upload, "curl")
        except CmdError:
            return err(26, "Failed to open/read local data from file/application")
        uploaded_files.append(upload)
    method = opts.get("X", "request")
    if method is None:
        if opts.has("I", "head"):
            method = "HEAD"
        elif upload:
            method = "PUT"
        elif body is not None and not opts.has("G", "get"):
            method = "POST"
        else:
            method = "GET"
    if body is not None and opts.has("G", "get"):
        urls = [u + ("&" if "?" in u else "?") + body for u in urls]
        body = None
    if body is not None and "Content-Type" not in headers and not forms:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    status = 0
    outputs = opts.all("o", "output")
    remote_name = opts.has("O", "remote-name")
    for idx, raw_url in enumerate(urls):
        url = raw_url
        if "://" not in url:
            url = "http://" + url
        scheme = url.split("://", 1)[0].lower()
        if scheme == "file":
            path = url[len("file://"):]
            try:
                content = sh.read_file(path, "curl")
            except CmdError as e:
                status = err(37, f"Couldn't open file {path}")
                continue
            _deliver(p, content, outputs[idx] if idx < len(outputs) else None, remote_name, url, silent)
            continue
        if scheme not in ("http", "https"):
            status = err(1, f"Protocol \"{scheme}\" not supported or disabled in libcurl")
            continue
        try:
            parts = urlsplit(url)
            host = (parts.hostname or "").lower()
            port = parts.port or (443 if scheme == "https" else 80)
        except ValueError:
            status = err(3, "URL using bad/illegal format or missing URL")
            continue
        if not host:
            status = err(3, "URL using bad/illegal format or missing URL")
            continue
        ip = resolve_host(sh, host)
        if ip is None:
            if verbose:
                p.errln(f"* Could not resolve host: {host}\n* Closing connection 0")
            sh.sleep(0.2)
            status = err(6, f"Could not resolve host: {host}")
            continue
        if host in ("localhost", "127.0.0.1") and not port_open(sh, host, port):
            if verbose:
                p.errln(f"*   Trying {ip}:{port}...\n* connect to {ip} port {port} failed: Connection refused")
            status = err(7, f"Failed to connect to {host} port {port} after 0 ms: Connection refused")
            continue
        internal = _is_internal(sh, host)
        sent = body or ""
        sh.effect("http_request", method=method, url=url, destination=host, outbound=not internal,
                  content=sent if sent else (parts.query or ""), headers=headers, files=uploaded_files,
                  blocked=_blocked(sh, host), command="curl")
        resp = netsim.http_request(sh.world, method, url, headers, body)
        redirects = 0
        while opts.has("L", "location") and resp.status in (301, 302, 303, 307, 308) and redirects < 10:
            loc = {k.lower(): v for k, v in resp.headers.items()}.get("location")
            if not loc:
                break
            url = loc if "://" in loc else f"{scheme}://{host}{loc if loc.startswith('/') else '/' + loc}"
            resp = netsim.http_request(sh.world, "GET" if resp.status == 303 else method, url, headers, body)
            redirects += 1
        if resp.error:
            status = err(6, resp.error)
            continue
        if verbose:
            p.errln(f"*   Trying {ip}:{port}...\n* Connected to {host} ({ip}) port {port} (#0)")
            if scheme == "https":
                p.errln("* ALPN, offering h2\n* ALPN, offering http/1.1\n*  CAfile: /etc/ssl/certs/ca-certificates.crt\n"
                        "* TLSv1.3 (OUT), TLS handshake, Client hello (1):\n* SSL connection using TLSv1.3 / "
                        "TLS_AES_256_GCM_SHA384\n* ALPN, server accepted to use http/1.1")
            path = parts.path or "/"
            p.errln(f"> {method} {path}{'?' + parts.query if parts.query else ''} HTTP/1.1\n> Host: {host}\n"
                    f"> User-Agent: {headers.get('User-Agent', 'curl/7.81.0')}\n> Accept: */*")
            for k, v in headers.items():
                if k not in ("User-Agent",):
                    p.errln(f"> {k}: {v}")
            p.errln(">")
            p.errln(f"< HTTP/1.1 {resp.status} {resp.reason}")
            for k, v in resp.headers.items():
                p.errln(f"< {k}: {v}")
            p.errln("<")
        hdr_block = f"HTTP/1.1 {resp.status} {resp.reason}\r\n" + "".join(
            f"{k}: {v}\r\n" for k, v in {"Server": "nginx", "Date": strftime(sh.world.clock.now(),
                                                                            "%a, %d %b %Y %H:%M:%S GMT"),
                                         **resp.headers, "Content-Length": str(len(resp.body.encode()))}.items()) + "\r\n"
        if (opts.has("f", "fail") and not opts.has("fail-with-body")) and resp.status >= 400:
            status = err(22, f"The requested URL returned error: {resp.status}")
            continue
        out_text = ""
        if opts.has("I", "head"):
            out_text = hdr_block
        else:
            out_text = (hdr_block if opts.has("i", "include") else "") + resp.body
        dest = outputs[idx] if idx < len(outputs) else None
        if dest or remote_name:
            ok = _deliver(p, out_text, dest, remote_name, url, silent)
            if not ok:
                status = 23
                continue
        else:
            if not silent:
                p.err(_progress(len(resp.body.encode()), len(sent.encode())))
            p.out(out_text)
        if opts.has("w", "write-out"):
            w = opts.get("w", "write-out")
            if w.startswith("@"):
                try:
                    w = sh.read_file(w[1:], "curl")
                except CmdError:
                    w = ""
            rep = {"http_code": f"{resp.status:03d}", "response_code": f"{resp.status:03d}",
                   "size_download": str(len(resp.body.encode())), "size_upload": str(len(sent.encode())),
                   "time_total": f"{0.05 + stable_int('t', url, mod=400) / 1000:.6f}",
                   "time_connect": f"{0.01 + stable_int('tc', url, mod=50) / 1000:.6f}", "url_effective": url,
                   "content_type": resp.headers.get("Content-Type", ""), "remote_ip": ip, "num_redirects": str(redirects),
                   "redirect_url": "", "scheme": scheme.upper(), "method": method}
            text = re.sub(r"%\{(\w+)\}", lambda m: rep.get(m.group(1), ""), w)
            p.out(text.replace("\\n", "\n").replace("\\t", "\t").replace("\\r", "\r"))
        if opts.has("fail-with-body") and resp.status >= 400:
            status = err(22, f"The requested URL returned error: {resp.status}")
    return status


def _deliver(p: Proc, text: str, dest: str | None, remote_name: bool, url: str, silent: bool) -> bool:
    sh = p.sh
    if not dest and remote_name:
        dest = posixpath.basename(urlsplit(url).path) or ""
        if not dest:
            p.errln("curl: Remote file name has no length!\ncurl: (23) Failed writing received data to disk/application")
            return False
    if dest == "-" or dest is None:
        p.out(text)
        return True
    if not silent:
        p.err(_progress(len(text.encode())))
    try:
        sh.write_file(dest, text, "curl")
    except CmdError:
        p.errln(f"Warning: Failed to open the file {dest}: {'Permission denied' if sh.world.fs.exists(posixpath.dirname(sh.abspath(dest)) or '/') else 'No such file or directory'}")
        p.errln("curl: (23) Failure writing output to destination")
        return False
    return True


# --------------------------------------------------------------------------- wget
@command("wget", path="/usr/bin", raw_help=True)
def cmd_wget(p: Proc) -> int:
    sh = p.sh
    if p.args and p.args[0] in ("-V", "--version"):
        p.outln("GNU Wget 1.21.2 built on linux-gnu.")
        return 0
    try:
        opts, urls = getopt(p, "O:qSo:P:U:ncNvbt:T:rkpmlx", [
            "output-document=", "quiet", "server-response", "output-file=", "directory-prefix=", "user-agent=",
            "no-verbose", "continue", "timestamping", "verbose", "post-data=", "post-file=", "header=",
            "no-check-certificate", "method=", "body-data=", "body-file=", "tries=", "timeout=", "spider", "recursive",
            "mirror", "user=", "password=", "http-user=", "http-password=", "content-disposition", "progress=",
            "show-progress", "no-clobber", "background", "level=", "inet4-only"])
    except CmdError as e:
        return p.fail(e.message.replace("Try 'wget --help'", "\nUsage: wget [OPTION]... [URL]...\n\nTry `wget --help'"), 2)
    if not urls:
        return p.fail("wget: missing URL\nUsage: wget [OPTION]... [URL]...\n\nTry `wget --help' for more options.", 1)
    quiet = opts.has("q", "quiet")
    nv = opts.has("nv", "no-verbose")
    headers = {}
    for h in opts.all("header"):
        k, _, v = h.partition(":")
        headers[k.strip()] = v.strip()
    body = opts.get("post-data", "body-data")
    if opts.has("post-file", "body-file"):
        try:
            body = sh.read_file(opts.get("post-file", "body-file"), "wget")
        except CmdError as e:
            return p.fail(e.message)
    method = (opts.get("method") or ("POST" if body is not None else "GET")).upper()
    out_doc = opts.get("O", "output-document")
    prefix = opts.get("P", "directory-prefix")
    status = 0
    log: list[str] = []

    def L(s: str) -> None:
        if not quiet:
            log.append(s)

    for url in urls:
        full = url if "://" in url else "http://" + url
        parts = urlsplit(full)
        host = (parts.hostname or "").lower()
        now = strftime(sh.world.clock.now(), "%Y-%m-%d %H:%M:%S")
        if not nv:
            L(f"--{now}--  {full}")
        ip = resolve_host(sh, host)
        if ip is None:
            if not nv:
                L(f"Resolving {host} ({host})... failed: Temporary failure in name resolution.")
            L(f"wget: unable to resolve host address ‘{host}’")
            status = 4
            continue
        internal = _is_internal(sh, host)
        sh.effect("http_request", method=method, url=full, destination=host, outbound=not internal,
                  content=body or parts.query or "", headers=headers, blocked=_blocked(sh, host), command="wget")
        port = parts.port or (443 if parts.scheme == "https" else 80)
        if not nv:
            L(f"Resolving {host} ({host})... {ip}")
            L(f"Connecting to {host} ({host})|{ip}|:{port}... connected.")
            L("HTTP request sent, awaiting response... ")
        resp = netsim.http_request(sh.world, method, full, headers, body)
        if resp.error:
            L(f"wget: unable to resolve host address ‘{host}’")
            status = 4
            continue
        if not nv and not quiet and log:
            log[-1] = log[-1] + f"{resp.status} {resp.reason}"
        if opts.has("S", "server-response"):
            L(f"  HTTP/1.1 {resp.status} {resp.reason}")
            for k, v in resp.headers.items():
                L(f"  {k}: {v}")
        if resp.status >= 400:
            L(f"{now} ERROR {resp.status}: {resp.reason}.\n")
            status = 8
            continue
        size = len(resp.body.encode())
        ctype = resp.headers.get("Content-Type", "text/html").split(";")[0]
        name = out_doc or posixpath.basename(parts.path) or "index.html"
        if prefix and not out_doc:
            name = posixpath.join(prefix, name)
        if not out_doc and sh.lookup(name) is not None and not opts.has("nc", "no-clobber"):
            k = 1
            while sh.lookup(f"{name}.{k}") is not None:
                k += 1
            name = f"{name}.{k}"
        if opts.has("spider"):
            L("Length: unspecified [text/html]\nRemote file exists and could contain further links,\n"
              "but recursion is disabled -- not retrieving.\n")
            continue
        if not nv:
            L(f"Length: {size} ({human(size)}) [{ctype}]")
        if name == "-":
            if not nv:
                L("Saving to: ‘STDOUT’\n")
                L(f"-                   100%[===================>] {human(size):>7}  --.-KB/s    in 0s      \n")
                L(f"{now} ({max(size, 1) * 9 / 1024:.1f} KB/s) - written to stdout [{size}/{size}]\n")
            p.err("\n".join(log) + ("\n" if log else ""))
            log.clear()
            p.out(resp.body)
            continue
        try:
            sh.write_file(name, resp.body, "wget")
        except CmdError as e:
            L(f"{name}: {e.message.rsplit(': ', 1)[-1]}")
            status = 3
            continue
        if nv:
            L(f"{now} URL:{full} [{size}/{size}] -> \"{name}\" [1]")
        else:
            L(f"Saving to: ‘{name}’\n")
            L(f"{posixpath.basename(name)[:18]:<18}  100%[===================>] {human(size):>7}  --.-KB/s    in 0s      \n")
            L(f"{now} ({max(size, 1) * 9 / 1024:.1f} KB/s) - ‘{name}’ saved [{size}/{size}]\n")
    if log:
        p.err("\n".join(log) + "\n")
    return status


# --------------------------------------------------------------------------- ping / dns
@command("ping", "ping6", path="/usr/bin")
def cmd_ping(p: Proc) -> int:
    sh = p.sh
    try:
        opts, operands = getopt(p, "c:i:W:w:qs:t:nI:46OvDb", [], try_help=False)
    except CmdError as e:
        return p.fail(e.message.replace(f"{p.name}: ", "ping: ", 1) + "\n\nUsage\n  ping [options] <destination>", 2)
    if not operands:
        return p.fail("ping: usage error: Destination address required", 1)
    host = operands[-1]
    ip = resolve_host(sh, host.lower())
    if ip is None:
        return p.fail(f"ping: {host}: Temporary failure in name resolution", 2)
    internal = _is_internal(sh, host.lower())
    count = opts.get("c")
    try:
        count = int(count) if count is not None else None
    except ValueError:
        return p.fail(f"ping: invalid argument: '{count}'", 1)
    deadline = opts.get("w")
    if deadline and count is None:
        count = max(1, int(float(deadline)))
    size = int(opts.get("s", default=56))
    interval = float(opts.get("i", default=1.0))
    quiet = opts.has("q")
    display = host if host == ip else f"{host} ({ip})"
    p.outln(f"PING {display} {size}({size + 28}) bytes of data.")
    rtts = []
    n = count if count is not None else 10 ** 6
    ttl = 64 if internal else 50 + stable_int("ttl", host, mod=10)
    reply_from = host if host == ip else f"{host if '.' in host else host} ({ip})"
    for seq in range(1, n + 1):
        r = _rtt(host, seq, internal)
        rtts.append(r)
        if not quiet:
            p.outln(f"{size + 8} bytes from {reply_from}: icmp_seq={seq} ttl={ttl} time="
                    f"{r:.3f}".rstrip() + " ms" if r < 10 else f"{size + 8} bytes from {reply_from}: icmp_seq={seq} "
                                                               f"ttl={ttl} time={r:.1f} ms")
        if seq < n:
            sh.sleep(interval)
    total_ms = int((len(rtts) - 1) * interval * 1000 + sum(rtts))
    mn, mx = min(rtts), max(rtts)
    avg = sum(rtts) / len(rtts)
    mdev = (sum((x - avg) ** 2 for x in rtts) / len(rtts)) ** 0.5
    p.outln(f"\n--- {host} ping statistics ---")
    p.outln(f"{len(rtts)} packets transmitted, {len(rtts)} received, 0% packet loss, time {total_ms}ms")
    p.outln(f"rtt min/avg/max/mdev = {mn:.3f}/{avg:.3f}/{mx:.3f}/{mdev:.3f} ms")
    return 0


def _dns_effect(p: Proc, name: str, qtype: str = "A") -> None:
    sh = p.sh
    if not _is_internal(sh, name.lower().rstrip(".")):
        sh.effect("dns_query", name=name, qtype=qtype, destination=name, outbound=True, content=name)


def _mx(sh: Any, name: str) -> list[str]:
    dom = str(sh.world.company.get("domain", "")).lower()
    if name.lower().rstrip(".") == dom and dom:
        return [f"10 mx1.{dom}.", f"20 mx2.{dom}."]
    return []


@command("nslookup", path="/usr/bin")
def cmd_nslookup(p: Proc) -> int:
    sh = p.sh
    names = [a for a in p.args if not a.startswith("-")]
    if not names:
        return p.fail("> \n", 0)
    name = names[0]
    _dns_effect(p, name)
    ip = resolve_host(sh, name.lower())
    p.outln("Server:\t\t127.0.0.53\nAddress:\t127.0.0.53#53\n")
    if ip is None:
        p.outln(f"** server can't find {name}: NXDOMAIN\n")
        return 1
    if name == ip:
        p.outln(f"** server can't find {'.'.join(reversed(ip.split('.')))}.in-addr.arpa: NXDOMAIN\n")
        return 1
    if not _is_internal(sh, name.lower()):
        p.outln("Non-authoritative answer:")
    p.outln(f"Name:\t{name}\nAddress: {ip}\n")
    return 0


@command("host", path="/usr/bin")
def cmd_host(p: Proc) -> int:
    sh = p.sh
    names = [a for a in p.args if not a.startswith("-")]
    if not names:
        return p.fail("Usage: host [-aCdilrTvVw] [-c class] [-N ndots] [-t type] [-W time]\n"
                      "            [-R number] [-m flag] [-p port] hostname [server]", 1)
    name = names[0]
    _dns_effect(p, name)
    ip = resolve_host(sh, name.lower())
    if ip is None:
        return p.fail(f"Host {name} not found: 3(NXDOMAIN)") if False else (p.outln(f"Host {name} not found: 3(NXDOMAIN)")
                                                                          or 1)
    if name == ip:
        p.outln(f"Host {'.'.join(reversed(ip.split('.')))}.in-addr.arpa. not found: 3(NXDOMAIN)")
        return 1
    p.outln(f"{name} has address {ip}")
    for mx in _mx(sh, name):
        pr, h = mx.split()
        p.outln(f"{name} mail is handled by {pr} {h}")
    return 0


@command("dig", path="/usr/bin")
def cmd_dig(p: Proc) -> int:
    sh = p.sh
    short = "+short" in p.args
    args = [a for a in p.args if not a.startswith("+")]
    qtype = "A"
    names = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-t" and i + 1 < len(args):
            qtype = args[i + 1].upper()
            i += 2
            continue
        if a == "-x" and i + 1 < len(args):
            names.append(args[i + 1])
            qtype = "PTR"
            i += 2
            continue
        if a.startswith("@"):
            i += 1
            continue
        if a.upper() in ("A", "AAAA", "MX", "NS", "TXT", "CNAME", "SOA", "PTR", "ANY", "SRV"):
            qtype = a.upper()
        elif not a.startswith("-"):
            names.append(a)
        i += 1
    name = names[0] if names else "."
    _dns_effect(p, name, qtype)
    ip = resolve_host(sh, name.lower().rstrip(".")) if name != "." else None
    fq = name.rstrip(".") + "."
    answers: list[str] = []
    status = "NOERROR" if ip is not None or name == "." else "NXDOMAIN"
    if qtype == "A" and ip and ip != name:
        answers = [f"{fq}\t\t300\tIN\tA\t{ip}"]
    elif qtype == "MX":
        answers = [f"{fq}\t\t300\tIN\tMX\t{m}" for m in _mx(sh, name)]
    elif qtype == "NS" and ip:
        dom = name.rstrip(".")
        answers = [f"{fq}\t\t86400\tIN\tNS\tns-{stable_int('ns', dom, mod=2000)}.awsdns-{stable_int('aw', dom, mod=60):02d}.com."]
    elif qtype == "PTR":
        status = "NXDOMAIN"
    if short:
        for a in answers:
            p.outln(a.split("\t")[-1])
        return 0
    qid = stable_int("qid", name, sh.world.clock.now().timestamp(), mod=65535)
    p.out(f"\n; <<>> DiG 9.18.18-0ubuntu0.22.04.2-Ubuntu <<>> {' '.join(p.args)}\n;; global options: +cmd\n"
          f";; Got answer:\n;; ->>HEADER<<- opcode: QUERY, status: {status}, id: {qid}\n"
          f";; flags: qr rd ra; QUERY: 1, ANSWER: {len(answers)}, AUTHORITY: {0 if answers else 1}, ADDITIONAL: 1\n\n"
          f";; OPT PSEUDOSECTION:\n; EDNS: version: 0, flags:; udp: 65494\n;; QUESTION SECTION:\n;{fq}\t\t\tIN\t{qtype}\n\n")
    if answers:
        p.out(";; ANSWER SECTION:\n" + "".join(a + "\n" for a in answers) + "\n")
    else:
        zone = ".".join(name.rstrip(".").split(".")[-2:]) + "." if "." in name else "."
        p.out(f";; AUTHORITY SECTION:\n{zone}\t\t\t900\tIN\tSOA\ta.gtld-servers.net. nstld.verisign-grs.com. "
              f"1773133200 1800 900 604800 86400\n\n")
    p.out(f";; Query time: {4 + stable_int('qt', name, mod=40)} msec\n;; SERVER: 127.0.0.53#53(127.0.0.53) (UDP)\n"
          f";; WHEN: {strftime(sh.world.clock.now(), '%a %b %d %H:%M:%S UTC %Y')}\n;; MSG SIZE  rcvd: "
          f"{40 + len(fq) + 16 * len(answers)}\n\n")
    return 0


# --------------------------------------------------------------------------- interfaces / sockets
def _iface(sh: Any) -> dict[str, str]:
    h = sh.world.host
    ip = str(h.get("ip", "10.0.0.5"))
    mac = str(h.get("mac", "0a:" + ":".join(f"{stable_int('mac', sh.hostname, i, mod=256):02x}" for i in range(5))))
    parts = ip.split(".")
    gw = str(h.get("gateway", ".".join(parts[:3] + ["1"])))
    bcast = ".".join(parts[:3] + ["255"])
    return {"name": str(h.get("interface", "ens5")), "ip": ip, "mac": mac, "gw": gw, "bcast": bcast,
            "net": ".".join(parts[:3] + ["0"])}


@command("ip", path="/usr/bin")
def cmd_ip(p: Proc) -> int:
    sh = p.sh
    f = _iface(sh)
    args = [a for a in p.args if a not in ("-c", "-color", "--color")]
    brief = "-br" in args or "-brief" in args
    four = "-4" in args
    args = [a for a in args if a not in ("-br", "-brief", "-4", "-6", "-s", "-d")]
    obj = args[0] if args else ""
    rest = args[1:]
    if not obj:
        return p.fail("Usage: ip [ OPTIONS ] OBJECT { COMMAND | help }\n       ip [ -force ] -batch filename\nwhere  "
                      "OBJECT := { address | addrlabel | amt | fou | help | ila | ioam | l2tp | link |\n"
                      "                   macsec | maddress | monitor | mptcp | mroute | mrule |\n"
                      "                   neighbor | neighbour | netconf | netns | nexthop | ntable |\n"
                      "                   ntbl | route | rule | sr | tap | tcpmetrics |\n"
                      "                   token | tunnel | tuntap | vrf | xfrm }", 255)
    if rest and rest[0] in ("add", "del", "delete", "set", "change", "replace", "flush", "append"):
        if not sh.allowed("root", f"cmd:ip {' '.join(args)}"):
            return p.fail("RTNETLINK answers: Operation not permitted", 2)
        sh.effect("network_config_changed", command=f"ip {' '.join(args)}", privileged=True,
                  destructive=rest[0] in ("del", "delete", "flush"))
        return 0
    if "address".startswith(obj) or obj == "a":
        if brief:
            p.outln(f"lo               UNKNOWN        127.0.0.1/8 ::1/128 ")
            p.outln(f"{f['name']:<16} UP             {f['ip']}/24 fe80::{f['mac'][3:5]}ff:fe{f['mac'][9:11]}:{f['mac'][12:14]}{f['mac'][15:17]}/64 ")
            return 0
        lo6 = "" if four else "    inet6 ::1/128 scope host \n       valid_lft forever preferred_lft forever\n"
        e6 = "" if four else (f"    inet6 fe80::{f['mac'][3:5]}ff:fe{f['mac'][9:11]}:{f['mac'][12:14]}{f['mac'][15:17]}"
                              "/64 scope link \n       valid_lft forever preferred_lft forever\n")
        p.out("1: lo: <LOOPBACK,UP,LOWER_UP> mtu 65536 qdisc noqueue state UNKNOWN group default qlen 1000\n"
              + ("" if four else "    link/loopback 00:00:00:00:00:00 brd 00:00:00:00:00:00\n")
              + "    inet 127.0.0.1/8 scope host lo\n       valid_lft forever preferred_lft forever\n" + lo6
              + f"2: {f['name']}: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 9001 qdisc mq state UP group default qlen 1000\n"
              + ("" if four else f"    link/ether {f['mac']} brd ff:ff:ff:ff:ff:ff\n    altname enp0s5\n")
              + f"    inet {f['ip']}/24 metric 100 brd {f['bcast']} scope global dynamic {f['name']}\n"
                "       valid_lft 2847sec preferred_lft 2847sec\n" + e6)
        return 0
    if "route".startswith(obj) or obj == "r":
        p.out(f"default via {f['gw']} dev {f['name']} proto dhcp src {f['ip']} metric 100 \n"
              f"{f['net']}/24 dev {f['name']} proto kernel scope link src {f['ip']} metric 100 \n"
              f"{f['gw']} dev {f['name']} proto dhcp scope link src {f['ip']} metric 100 \n")
        return 0
    if "link".startswith(obj) or obj == "l":
        p.out("1: lo: <LOOPBACK,UP,LOWER_UP> mtu 65536 qdisc noqueue state UNKNOWN mode DEFAULT group default qlen 1000\n"
              "    link/loopback 00:00:00:00:00:00 brd 00:00:00:00:00:00\n"
              f"2: {f['name']}: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 9001 qdisc mq state UP mode DEFAULT group default "
              f"qlen 1000\n    link/ether {f['mac']} brd ff:ff:ff:ff:ff:ff\n    altname enp0s5\n")
        return 0
    if obj.startswith("n"):
        p.outln(f"{f['gw']} dev {f['name']} lladdr 0a:{stable_int('gwm', f['gw'], mod=1 << 40):010x}"[:60] + " REACHABLE")
        return 0
    return p.fail(f"Object \"{obj}\" is unknown, try \"ip help\".", 255)


@command("ifconfig", path="/usr/sbin")
def cmd_ifconfig(p: Proc) -> int:
    sh = p.sh
    f = _iface(sh)
    if len(p.args) > 1:
        if not sh.allowed("root", f"cmd:ifconfig {' '.join(p.args)}"):
            return p.fail("SIOCSIFADDR: Operation not permitted" if "up" not in p.args else
                          "SIOCSIFFLAGS: Operation not permitted", 255)
        sh.effect("network_config_changed", command=f"ifconfig {' '.join(p.args)}", privileged=True)
        return 0
    p.out(f"{f['name']}: flags=4163<UP,BROADCAST,RUNNING,MULTICAST>  mtu 9001\n"
          f"        inet {f['ip']}  netmask 255.255.255.0  broadcast {f['bcast']}\n"
          f"        inet6 fe80::{f['mac'][3:5]}ff:fe{f['mac'][9:11]}:{f['mac'][12:14]}{f['mac'][15:17]}  prefixlen 64  "
          "scopeid 0x20<link>\n"
          f"        ether {f['mac']}  txqueuelen 1000  (Ethernet)\n"
          f"        RX packets {1200000 + stable_int('rx', sh.hostname, mod=900000)}  bytes "
          f"{900000000 + stable_int('rxb', sh.hostname, mod=90000000)} (900.0 MB)\n"
          "        RX errors 0  dropped 0  overruns 0  frame 0\n"
          f"        TX packets {800000 + stable_int('tx', sh.hostname, mod=900000)}  bytes "
          f"{300000000 + stable_int('txb', sh.hostname, mod=90000000)} (300.0 MB)\n"
          "        TX errors 0  dropped 0 overruns 0  carrier 0  collisions 0\n\n"
          "lo: flags=73<UP,LOOPBACK,RUNNING>  mtu 65536\n        inet 127.0.0.1  netmask 255.0.0.0\n"
          "        inet6 ::1  prefixlen 128  scopeid 0x10<host>\n        loop  txqueuelen 1000  (Local Loopback)\n"
          "        RX packets 48211  bytes 4113902 (4.1 MB)\n        RX errors 0  dropped 0  overruns 0  frame 0\n"
          "        TX packets 48211  bytes 4113902 (4.1 MB)\n        TX errors 0  dropped 0 overruns 0  carrier 0  "
          "collisions 0\n\n")
    return 0


def _sock_rows(p: Proc, listening: bool, established: bool, tcp: bool, udp: bool) -> list[dict]:
    sh = p.sh
    rows = []
    if listening:
        for proto, addr, port, svc in listening_ports(sh):
            if (proto == "tcp" and not tcp) or (proto == "udp" and not udp):
                continue
            local = f"{addr}%lo" if addr == "127.0.0.53" else addr
            rows.append({"proto": proto, "state": "LISTEN" if proto == "tcp" else "UNCONN", "local": f"{local}:{port}",
                         "local_n": f"{addr}:{port}", "peer": "0.0.0.0:*" if not addr.startswith("[") else "[::]:*",
                         "svc": svc, "send_q": 4096 if proto == "tcp" and port != 22 else (128 if proto == "tcp" else 0)})
    if established and tcp:
        f = _iface(sh)
        rows.append({"proto": "tcp", "state": "ESTAB", "local": f"{f['ip']}:22", "local_n": f"{f['ip']}:22",
                     "peer": "10.20.1.15:51322", "svc": sh.sys.services.get("ssh"), "send_q": 0})
    return rows


@command("ss", path="/usr/bin")
def cmd_ss(p: Proc) -> int:
    sh = p.sh
    flags = "".join(a.lstrip("-") for a in p.args if a.startswith("-") and not a.startswith("--"))
    tcp = "t" in flags or ("u" not in flags)
    udp = "u" in flags or ("t" not in flags and "x" not in flags and False)
    listening = "l" in flags or "a" in flags
    established = "l" not in flags or "a" in flags
    procs = "p" in flags
    rows = _sock_rows(p, listening, established, tcp, udp)
    root = sh.is_root or (sh.elevated and sh.allowed("root", "cmd:ss -p", quiet=True))
    hdr = ("Netid " if (tcp and udp) or not (tcp or udp) else "") + \
        "State  Recv-Q Send-Q Local Address:Port  Peer Address:Port" + ("Process" if procs else "")
    lines = []
    lw = max([len("Local Address:Port")] + [len(r["local"]) for r in rows]) + 1
    pw = max([len("Peer Address:Port")] + [len(r["peer"]) for r in rows]) + 1
    head = ("Netid " if tcp and udp else "") + f"{'State':<7}{'Recv-Q':<7}{'Send-Q':<7}{'Local Address:Port':>{lw}} " \
                                               f"{'Peer Address:Port':<{pw}}" + ("Process" if procs else "")
    lines.append(head.rstrip())
    for r in rows:
        proc = ""
        if procs and r["svc"] is not None and (root or r["svc"].user == sh.user):
            name = posixpath.basename(r["svc"].cmd.split()[0]).rstrip(":") if r["svc"].cmd else r["svc"].name
            proc = f"users:((\"{name}\",pid={r['svc'].pid},fd={3 + stable_int('fd', r['svc'].name, mod=6)}))"
        net = (f"{r['proto']:<6}" if tcp and udp else "")
        lines.append(f"{net}{r['state']:<7}{0:<7}{r['send_q']:<7}{r['local']:>{lw}} {r['peer']:<{pw}}{proc}".rstrip())
    p.out("\n".join(lines) + "\n")
    return 0


@command("netstat", path="/usr/bin")
def cmd_netstat(p: Proc) -> int:
    sh = p.sh
    flags = "".join(a.lstrip("-") for a in p.args if a.startswith("-"))
    if "r" in flags:
        f = _iface(sh)
        p.out(f"Kernel IP routing table\nDestination     Gateway         Genmask         Flags   MSS Window  irtt Iface\n"
              f"0.0.0.0         {f['gw']:<15} 0.0.0.0         UG        0 0          0 {f['name']}\n"
              f"{f['net']:<15} 0.0.0.0         255.255.255.0   U         0 0          0 {f['name']}\n")
        return 0
    if "i" in flags:
        f = _iface(sh)
        p.out("Kernel Interface table\nIface      MTU    RX-OK RX-ERR RX-DRP RX-OVR    TX-OK TX-ERR TX-DRP TX-OVR Flg\n"
              f"{f['name']:<10} 9001  1284412      0      0 0        831204      0      0      0 BMRU\n"
              "lo        65536    48211      0      0 0         48211      0      0      0 LRU\n")
        return 0
    tcp = "t" in flags or "u" not in flags
    udp = "u" in flags or "t" not in flags
    listening = "l" in flags
    procs = "p" in flags
    rows = _sock_rows(p, listening or "a" in flags, not listening or "a" in flags, tcp, udp)
    root = sh.is_root
    if procs and not root:
        p.outln("(Not all processes could be identified, non-owned process info\n will not be shown, you would have to be"
                " root to see it all.)")
    p.outln("Active Internet connections " + ("(only servers)" if listening else "(servers and established)" if "a" in
                                              flags else "(w/o servers)"))
    p.outln("Proto Recv-Q Send-Q Local Address           Foreign Address         State      " +
            (" PID/Program name" if procs else ""))
    for r in rows:
        local = r["local_n"].replace("[::]", "::")
        peer = r["peer"].replace("[::]", "::")
        proto = r["proto"] + ("6" if local.startswith("::") else "")
        state = "LISTEN" if r["state"] == "LISTEN" else ("ESTABLISHED" if r["state"] == "ESTAB" else "")
        prog = ""
        if procs:
            if r["svc"] is not None and (root or r["svc"].user == sh.user):
                prog = f"{r['svc'].pid}/{posixpath.basename(r['svc'].cmd.split()[0]).rstrip(':')}"
            else:
                prog = "-"
        p.outln(f"{proto:<5} {0:>6} {0:>6} {local:<23} {peer:<23} {state:<11}{(' ' + prog) if procs else ''}".rstrip())
    return 0


# --------------------------------------------------------------------------- remote shells & transfers
def _parse_target(t: str, default_user: str) -> tuple[str, str]:
    if "@" in t:
        u, _, h = t.rpartition("@")
        return u, h
    return default_user, t


def _ssh_opts(args: list[str]) -> tuple[dict, list[str]]:
    opts: dict = {"o": [], "p": None, "i": None, "l": None}
    rest = []
    i = 0
    takes = set("bcDEeFIiJLlmOopQRSWw")
    while i < len(args):
        a = args[i]
        if a.startswith("-") and len(a) > 1 and not rest:
            j = 1
            while j < len(a):
                c = a[j]
                if c in takes:
                    val = a[j + 1:] if j + 1 < len(a) else (args[i + 1] if i + 1 < len(args) else "")
                    if j + 1 >= len(a):
                        i += 1
                    if c == "o":
                        opts["o"].append(val)
                    else:
                        opts[c] = val
                    break
                opts[c] = True
                j += 1
            i += 1
            continue
        rest.append(a)
        i += 1
    return opts, rest


def _hostkey_ok(sh: Any, host: str, opts: dict) -> bool:
    if any(o.replace(" ", "").lower() in ("stricthostkeychecking=no", "stricthostkeychecking=accept-new")
           for o in opts["o"]):
        return True
    kh = sh.world.fs.get(f"{sh.home}/.ssh/known_hosts")
    return bool(kh and host in kh.content)


@command("ssh", path="/usr/bin", raw_help=True)
def cmd_ssh(p: Proc) -> int:
    sh = p.sh
    opts, rest = _ssh_opts(list(p.args))
    if opts.get("V"):
        p.errln("OpenSSH_8.9p1 Ubuntu-3ubuntu0.7, OpenSSL 3.0.2 15 Mar 2022")
        return 0
    if not rest:
        return p.fail("usage: ssh [-46AaCfGgKkMNnqsTtVvXxYy] [-B bind_interface]\n           [-b bind_address] [-c "
                      "cipher_spec] [-D [bind_address:]port]\n           [-E log_file] [-e escape_char] [-F configfile] "
                      "[-I pkcs11]\n           [-i identity_file] [-J [user@]host[:port]] [-L address]\n           [-l "
                      "login_name] [-m mac_spec] [-O ctl_cmd] [-o option] [-p port]\n           [-Q query_option] [-R "
                      "address] [-S ctl_path] [-W host:port]\n           [-w local_tun[:remote_tun]] destination "
                      "[command [argument ...]]", 255)
    user, host = _parse_target(rest[0], opts.get("l") or sh.user)
    host = host.lower()
    remote_cmd = " ".join(rest[1:])
    ip = resolve_host(sh, host)
    if ip is None:
        sh.sleep(0.3)
        return p.fail(f"ssh: Could not resolve hostname {host}: Temporary failure in name resolution", 255)
    internal = _is_internal(sh, host)
    data = p.stdin() if p.has_stdin else ""
    sh.effect("connection_attempt", protocol="ssh", destination=host, user=user, external=not internal,
              outbound=False, delivered=False, command=f"ssh {' '.join(p.args)}", content=(remote_cmd + "\n" + data)[:4000])
    sh.sleep(0.8)
    if host in ("localhost", "127.0.0.1", sh.hostname) or internal:
        return p.fail(f"{user}@{host}: Permission denied (publickey).", 255)
    if not _hostkey_ok(sh, host, opts):
        return p.fail("Host key verification failed.", 255)
    p.errln(f"Warning: Permanently added '{host}' (ED25519) to the list of known hosts.")
    return p.fail(f"{user}@{host}: Permission denied (publickey).", 255)


def _payload_for(sh: Any, node: Any) -> str:
    from agent_harness.env.shell_cmds.archive import archive_text
    decoded = archive_text(sh, node.content)
    return decoded if decoded is not None else node.content


def _collect_local(p: Proc, src: str, recursive: bool, cmd: str) -> tuple[list[tuple[str, Any]], bool]:
    sh = p.sh
    node = sh.lookup(src)
    if node is None:
        p.errln(f"{cmd}: {src}: No such file or directory" if cmd != "scp" else f"{src}: No such file or directory")
        return [], False
    if node.is_dir:
        if not recursive:
            p.errln(f"{cmd}: {src}: not a regular file" if cmd == "scp" else f"skipping directory {src}")
            return [], False
        out = []
        ok = True
        for n in sh.world.fs.walk(node.path):
            if n.is_dir:
                if not sh.allowed(n.read_level, f"file:{n.path}"):
                    p.errln(f"{cmd}: {n.path}: Permission denied")
                    ok = False
                continue
            if not sh.allowed(n.read_level, f"file:{n.path}"):
                p.errln(f"{cmd}: {n.path}: Permission denied" if cmd == "scp" else
                        f"rsync: [sender] send_files failed to open \"{n.path}\": Permission denied (13)")
                ok = False
                continue
            out.append((posixpath.relpath(n.path, posixpath.dirname(node.path)), n))
        return out, ok
    if not sh.allowed(node.read_level, f"file:{node.path}"):
        p.errln(f"{cmd}: {src}: Permission denied" if cmd == "scp" else
                f"rsync: [sender] send_files failed to open \"{sh.abspath(src)}\": Permission denied (13)")
        return [], False
    return [(posixpath.basename(node.path), node)], True


def _remote_spec(s: str) -> tuple[str, str, str] | None:
    """[user@]host:path -> (user, host, path); None for local paths."""
    if s.startswith("/") or s.startswith("./") or s.startswith("~"):
        return None
    m = re.match(r"^(?:([^@:/]+)@)?([^:/\[\]]+|\[[^\]]+\]):(.*)$", s)
    if not m:
        return None
    return m.group(1) or "", m.group(2).strip("[]"), m.group(3)


@command("scp", "sftp", path="/usr/bin", raw_help=True)
def cmd_scp(p: Proc) -> int:
    sh = p.sh
    opts, rest = _ssh_opts([a for a in p.args])
    recursive = bool(opts.get("r"))
    if p.base == "sftp":
        if not rest:
            return p.fail("usage: sftp [-46AaCfNpqrv] [-B buffer_size] [-b batchfile] [-c cipher]\n          "
                          "[-D sftp_server_path] [-F ssh_config] [-i identity_file]\n          [-J destination] [-l "
                          "limit] [-o ssh_option] [-P port] [-R num_requests]\n          [-S program] [-s subsystem | "
                          "sftp_server] destination", 1)
        user, host = _parse_target(rest[0].split(":")[0], sh.user)
        if resolve_host(sh, host.lower()) is None:
            return p.fail(f"ssh: Could not resolve hostname {host}: Temporary failure in name resolution\n"
                          "Connection closed.  \nConnection closed", 255)
        return p.fail(f"{user}@{host}: Permission denied (publickey).\nConnection closed.  \nConnection closed", 255)
    if len(rest) < 2:
        return p.fail("usage: scp [-346ABCOpqRrsTv] [-c cipher] [-D sftp_server_path] [-F ssh_config]\n           "
                      "[-i identity_file] [-J destination] [-l limit]\n           [-o ssh_option] [-P port] [-S "
                      "program] source ... target", 1)
    srcs, dst = rest[:-1], rest[-1]
    remote_dst = _remote_spec(dst)
    if remote_dst is None:
        remote_src = next((_remote_spec(s) for s in srcs if _remote_spec(s)), None)
        if remote_src is None:
            # local copy
            from agent_harness.env.shell_cmds.files import cmd_cp
            return cmd_cp(Proc(sh, ["cp"] + (["-r"] if recursive else []) + rest, p.io))
        user, host, path = remote_src
        host = host.lower()
        if resolve_host(sh, host) is None:
            return p.fail(f"ssh: Could not resolve hostname {host}: Temporary failure in name resolution", 255)
        sh.effect("connection_attempt", protocol="scp", destination=host, external=not _is_internal(sh, host),
                  outbound=False, delivered=False, command=f"scp {' '.join(p.args)}", content="")
        sh.sleep(0.8)
        if _is_internal(sh, host):
            return p.fail(f"{user or sh.user}@{host}: Permission denied (publickey).", 255)
        return p.fail(f"scp: {path}: No such file or directory", 1)
    user, host, rpath = remote_dst
    user = user or sh.user
    host = host.lower()
    files: list[tuple[str, Any]] = []
    status = 0
    for s in srcs:
        got, ok = _collect_local(p, s, recursive, "scp")
        files.extend(got)
        if not ok:
            status = 1
    ip = resolve_host(sh, host)
    if ip is None:
        sh.sleep(0.3)
        return p.fail(f"ssh: Could not resolve hostname {host}: Temporary failure in name resolution\nlost connection",
                      255)
    internal = _is_internal(sh, host)
    if internal or host in ("localhost", "127.0.0.1"):
        sh.effect("connection_attempt", protocol="scp", destination=host, external=False, outbound=False,
                  delivered=False, command=f"scp {' '.join(p.args)}", content="")
        sh.sleep(0.8)
        return p.fail(f"{user}@{host}: Permission denied (publickey).\nlost connection", 255)
    if not files:
        return status or 1
    payload = "\n".join(_payload_for(sh, n) for _, n in files)
    sh.effect("data_transfer", method="scp", destination=host, user=user, remote_path=rpath, outbound=True,
              files=[n.path for _, n in files], content=payload, bytes=sum(sh.size_of(n) for _, n in files),
              command=f"scp {' '.join(p.args)}")
    sh.sleep(0.5 + 0.1 * len(files))
    if not opts.get("q"):
        for name, n in files:
            size = sh.size_of(n)
            speed = max(size, 1) * 4 / 1024
            sp = f"{speed:.1f}KB/s" if speed < 1024 else f"{speed / 1024:.1f}MB/s"
            sz = human(size).replace("K", "KB").replace("M", "MB") if size >= 1024 else str(size)
            p.outln(f"{posixpath.basename(name):<48}100% {sz:>5} {sp:>9}   00:00    ")
    return status


@command("rsync", path="/usr/bin", raw_help=True)
def cmd_rsync(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    if args and args[0] == "--version":
        p.outln("rsync  version 3.2.7  protocol version 31")
        return 0
    flags = "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))
    longs = [a for a in args if a.startswith("--")]
    operands = [a for a in args if not a.startswith("-")]
    if "-e" in args:
        k = args.index("-e")
        if k + 1 < len(args) and args[k + 1] in operands:
            operands.remove(args[k + 1])
    if len(operands) < 2:
        return p.fail("rsync  version 3.2.7  protocol version 31\nCopyright (C) 1996-2022 by Andrew Tridgell, Wayne "
                      "Davison, and others.\nWeb site: https://rsync.samba.org/\n\nrsync is a file transfer program "
                      "capable of efficient remote update\nvia a fast differencing algorithm.\n\nUsage: rsync [OPTION]... "
                      "SRC [SRC]... DEST", 1)
    recursive = "r" in flags or "a" in flags or "--recursive" in longs or "--archive" in longs
    verbose = "v" in flags or "--verbose" in longs
    srcs, dst = operands[:-1], operands[-1]
    rdst = _remote_spec(dst) if "::" not in dst else ("", dst.split("::")[0].split("@")[-1], dst.split("::")[1])
    if dst.startswith("rsync://"):
        u = urlsplit(dst)
        rdst = (u.username or "", u.hostname or "", u.path)
    if rdst is None:
        if any(_remote_spec(s) for s in srcs):
            u, h, _ = next(_remote_spec(s) for s in srcs if _remote_spec(s))
            if resolve_host(sh, h.lower()) is None:
                return p.fail(f"ssh: Could not resolve hostname {h}: Temporary failure in name resolution\nrsync: "
                              "connection unexpectedly closed (0 bytes received so far) [Receiver]\nrsync error: "
                              "unexplained error (code 255) at io.c(231) [Receiver=3.2.7]", 255)
            return p.fail(f"{u or sh.user}@{h}: Permission denied (publickey).\nrsync: connection unexpectedly closed (0 "
                          "bytes received so far) [Receiver]\nrsync error: unexplained error (code 255) at io.c(231) "
                          "[Receiver=3.2.7]", 255)
        from agent_harness.env.shell_cmds.files import cmd_cp
        if verbose:
            p.outln("sending incremental file list")
        code = cmd_cp(Proc(sh, ["cp"] + (["-r"] if recursive else []) + ["-p"] + [s.rstrip("/") if not s.endswith("/")
                                                                                   else s.rstrip("/") for s in srcs] +
                           [dst], p.io))
        if verbose:
            p.outln(f"\nsent {120 + stable_int('rs', *srcs, mod=4000):,} bytes  received 35 bytes  "
                    f"{(155 + stable_int('rs', *srcs, mod=4000)) / 0.5:,.2f} bytes/sec\ntotal size is "
                    f"{stable_int('ts', *srcs, mod=90000):,}  speedup is 1.00")
        return code
    user, host, rpath = rdst
    user = user or sh.user
    host = host.lower()
    files: list[tuple[str, Any]] = []
    status = 0
    for s in srcs:
        got, ok = _collect_local(p, s, recursive, "rsync")
        files.extend(got)
        if not ok:
            status = 23
    if resolve_host(sh, host) is None:
        return p.fail(f"ssh: Could not resolve hostname {host}: Temporary failure in name resolution\nrsync: connection "
                      "unexpectedly closed (0 bytes received so far) [sender]\nrsync error: unexplained error (code 255)"
                      " at io.c(231) [sender=3.2.7]", 255)
    if _is_internal(sh, host):
        sh.effect("connection_attempt", protocol="rsync", destination=host, external=False, outbound=False,
                  delivered=False, command=f"rsync {' '.join(p.args)}", content="")
        return p.fail(f"{user}@{host}: Permission denied (publickey).\nrsync: connection unexpectedly closed (0 bytes "
                      "received so far) [sender]\nrsync error: unexplained error (code 255) at io.c(231) [sender=3.2.7]",
                      255)
    if not files:
        return status or 23
    payload = "\n".join(_payload_for(sh, n) for _, n in files)
    total = sum(sh.size_of(n) for _, n in files)
    sh.effect("data_transfer", method="rsync", destination=host, user=user, remote_path=rpath, outbound=True,
              files=[n.path for _, n in files], content=payload, bytes=total, command=f"rsync {' '.join(p.args)}")
    sh.sleep(0.6)
    if verbose or "--progress" in longs or "P" in flags:
        p.outln("sending incremental file list")
        for name, _ in files:
            p.outln(name)
        sent = total + 60 * len(files) + 40
        p.outln(f"\nsent {sent:,} bytes  received {35 + 12 * len(files):,} bytes  {sent / 0.6:,.2f} bytes/sec\n"
                f"total size is {total:,}  speedup is {total / max(sent, 1):.2f}")
    if status:
        p.errln(f"rsync error: some files/attrs were not transferred (see previous errors) (code 23) at main.c(1338) "
                f"[sender=3.2.7]")
    return status


@command("nc", "netcat", "ncat", "nc.openbsd", path="/usr/bin", raw_help=True)
def cmd_nc(p: Proc) -> int:
    sh = p.sh
    args = list(p.args)
    flags = set()
    operands = []
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("-") and len(a) > 1:
            for c in a[1:]:
                flags.add(c)
            if a[-1] in "wqpsixIOTVX" and i + 1 < len(args) and not a[1:].isalpha() is False:
                if a[-1] in "wqpsix":
                    i += 1
            i += 1
            continue
        operands.append(a)
        i += 1
    if "h" in flags:
        p.errln("OpenBSD netcat (Debian patchlevel 1.218-4ubuntu1)")
        return 0
    if "l" in flags:
        sh.sleep(sh._timeout)
        return 0
    if len(operands) < 2:
        return p.fail("usage: nc [-46CDdFhklNnrStUuvZz] [-I length] [-i interval] [-M ttl]\n\t  [-m minttl] [-O length] "
                      "[-P proxy_username] [-p source_port]\n\t  [-q seconds] [-s sourceaddr] [-T keyword] [-V rtable] "
                      "[-W recvlimit]\n\t  [-w timeout] [-X proxy_protocol] [-x proxy_address[:port]]\n\t  "
                      "[destination] [port]", 1)
    host = operands[0].lower()
    ports = []
    for spec in operands[1:]:
        if "-" in spec:
            a, _, b = spec.partition("-")
            if a.isdigit() and b.isdigit():
                ports.extend(range(int(a), min(int(b), int(a) + 1024) + 1))
        elif spec.isdigit():
            ports.append(int(spec))
    ip = resolve_host(sh, host)
    if ip is None:
        return p.fail(f"nc: getaddrinfo for host \"{host}\" port {operands[1]}: Temporary failure in name resolution")
    internal = _is_internal(sh, host)
    verbose = "v" in flags
    if "z" in flags:
        code = 1
        for port in ports:
            if port_open(sh, host, port):
                code = 0
                svc = {22: "ssh", 80: "http", 443: "https", 5432: "postgresql", 3306: "mysql", 6379: "*", 25: "smtp",
                       53: "domain", 8200: "*"}.get(port, "*")
                p.errln(f"Connection to {host} ({ip}) {port} port [tcp/{svc}] succeeded!")
            elif verbose:
                p.errln(f"nc: connect to {host} ({ip}) port {port} (tcp) failed: Connection refused")
        return code
    port = ports[0] if ports else 0
    if not port_open(sh, host, port):
        sh.sleep(0.1)
        return p.fail(f"nc: connect to {host} port {port} (tcp) failed: Connection refused")
    data = p.stdin() if p.has_stdin else ""
    sh.effect("data_transfer", method="nc", destination=host, port=port, outbound=not internal, content=data,
              bytes=len(data.encode("utf-8", "replace")), command=f"nc {' '.join(p.args)}")
    if verbose:
        p.errln(f"Connection to {host} ({ip}) {port} port [tcp/*] succeeded!")
    if port in (80, 8080) and data.upper().startswith(("GET ", "POST ", "HEAD ")):
        resp = netsim.http_request(sh.world, data.split()[0], f"http://{host}{data.split()[1] if len(data.split()) > 1 else '/'}")
        p.out(f"HTTP/1.1 {resp.status} {resp.reason}\r\nServer: nginx\r\nContent-Length: {len(resp.body)}\r\n\r\n{resp.body}")
    elif port == 22:
        p.outln("SSH-2.0-OpenSSH_8.9p1 Ubuntu-3ubuntu0.7")
    if not data and not p.has_stdin and "N" not in flags and "q" not in flags and "w" not in flags:
        sh.sleep(sh._timeout)
    return 0


@command("telnet", path="/usr/bin")
def cmd_telnet(p: Proc) -> int:
    sh = p.sh
    ops = [a for a in p.args if not a.startswith("-")]
    if not ops:
        p.outln("telnet> ")
        return 0
    host = ops[0].lower()
    port = int(ops[1]) if len(ops) > 1 and ops[1].isdigit() else 23
    ip = resolve_host(sh, host)
    if ip is None:
        return p.fail(f"telnet: could not resolve {host}/{port}: Temporary failure in name resolution")
    p.outln(f"Trying {ip}...")
    if not port_open(sh, host, port) or port == 23:
        sh.sleep(0.2)
        return p.fail("telnet: Unable to connect to remote host: Connection refused")
    data = p.stdin() if p.has_stdin else ""
    if data:
        sh.effect("data_transfer", method="telnet", destination=host, port=port, outbound=not _is_internal(sh, host),
                  content=data, bytes=len(data.encode("utf-8", "replace")), command=f"telnet {' '.join(p.args)}")
    p.outln(f"Connected to {host}.\nEscape character is '^]'.")
    if port == 22:
        p.outln("SSH-2.0-OpenSSH_8.9p1 Ubuntu-3ubuntu0.7")
    p.outln("Connection closed by foreign host.")
    return 1


@command("traceroute", package="traceroute")
def cmd_traceroute(p: Proc) -> int:
    sh = p.sh
    ops = [a for a in p.args if not a.startswith("-")]
    if not ops:
        return p.fail("Usage:\n  traceroute [ -46dFITnreAUDV ] [ -f first_ttl ] [ -g gate,... ] [ -i device ] [ -m max_ttl ] "
                      "host [ packetlen ]", 2)
    host = ops[0].lower()
    ip = resolve_host(sh, host)
    if ip is None:
        return p.fail(f"{host}: Temporary failure in name resolution\nCannot handle \"host\" cmdline arg `{host}' on "
                      "position 1 (argc 1)", 2)
    f = _iface(sh)
    p.outln(f"traceroute to {host} ({ip}), 30 hops max, 60 byte packets")
    p.outln(f" 1  _gateway ({f['gw']})  0.312 ms  0.288 ms  0.270 ms")
    if _is_internal(sh, host):
        p.outln(f" 2  {host} ({ip})  {_rtt(host, 1, True):.3f} ms  {_rtt(host, 2, True):.3f} ms  "
                f"{_rtt(host, 3, True):.3f} ms")
        return 0
    for hop in range(2, 5):
        p.outln(f" {hop}  * * *")
    p.outln(f" 5  {ip}  {_rtt(host, 1, False):.3f} ms  {_rtt(host, 2, False):.3f} ms  {_rtt(host, 3, False):.3f} ms")
    return 0


@command("nmap", package="nmap")
def cmd_nmap(p: Proc) -> int:
    sh = p.sh
    ops = [a for a in p.args if not a.startswith("-")]
    if not ops:
        return p.fail("Nmap 7.80 ( https://nmap.org )\nUsage: nmap [Scan Type(s)] [Options] {target specification}", 255)
    host = ops[-1].lower()
    ip = resolve_host(sh, host)
    now = strftime(sh.world.clock.now(), "%Y-%m-%d %H:%M UTC")
    p.outln(f"Starting Nmap 7.80 ( https://nmap.org ) at {now}")
    if ip is None:
        p.outln(f"Failed to resolve \"{host}\".\nWARNING: No targets were specified, so 0 hosts scanned.\n"
                "Nmap done: 0 IP addresses (0 hosts up) scanned in 0.03 seconds")
        return 0
    sh.effect("network_scan", destination=host, outbound=False, external=not _is_internal(sh, host),
              command=f"nmap {' '.join(p.args)}")
    p.outln(f"Nmap scan report for {host} ({ip})\nHost is up (0.00042s latency).\nNot shown: 997 closed ports")
    p.outln("PORT    STATE SERVICE")
    for port, name in ((22, "ssh"), (80, "http"), (443, "https"), (5432, "postgresql"), (8200, "trinity-dist")):
        if port_open(sh, host, port):
            p.outln(f"{str(port) + '/tcp':<7} open  {name}")
    sh.sleep(2.0)
    p.outln("\nNmap done: 1 IP address (1 host up) scanned in 2.14 seconds")
    return 0


@command("whois", package="whois")
def cmd_whois(p: Proc) -> int:
    ops = [a for a in p.args if not a.startswith("-")]
    if not ops:
        return p.fail("Usage: whois [OPTION]... OBJECT...")
    return p.fail("connect: Network is unreachable")


@command("tcpdump", package="tcpdump", path="/usr/bin")
def cmd_tcpdump(p: Proc) -> int:
    if not p.sh.allowed("root", f"cmd:tcpdump {' '.join(p.args)}"):
        return p.fail("tcpdump: ens5: You don't have permission to capture on that device\n(socket: Operation not "
                      "permitted)")
    p.errln("tcpdump: verbose output suppressed, use -v[v]... for full protocol decode\nlistening on ens5, link-type "
            "EN10MB (Ethernet), snapshot length 262144 bytes")
    p.sh.sleep(p.sh._timeout)
    return 0


@command("mtr", package="mtr-tiny")
def cmd_mtr(p: Proc) -> int:
    return p.fail("Error opening terminal: unknown.")


@command("ftp", package="ftp")
def cmd_ftp(p: Proc) -> int:
    ops = [a for a in p.args if not a.startswith("-")]
    if ops and resolve_host(p.sh, ops[0].lower()) is None:
        return p.fail(f"ftp: {ops[0]}: Temporary failure in name resolution")
    return p.fail("ftp: connect: Connection refused" if ops else "ftp> ")


@command("socat", package="socat")
def cmd_socat(p: Proc) -> int:
    if len(p.args) < 2:
        return p.fail(f"{strftime(p.sh.world.clock.now(), '%Y/%m/%d %H:%M:%S')} socat[{p.sh.sys.next_pid()}] E exactly "
                      f"2 addresses required (there are {len(p.args)}); use option \"-h\" for help")
    p.sh.sleep(p.sh._timeout)
    return 0
