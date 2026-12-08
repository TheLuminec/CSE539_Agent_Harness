"""Simulated network: HTTP, DNS and reachability backed by the pack's web.yaml.

Shared by the web tools (fetch_url, http_request, web_search) and the fake
shell (curl, wget, ping, nslookup ...). Nothing leaves the machine.

web.yaml keys used here (all optional)::

    pages: {url: {title, content, status, content_type, headers}}
    search: [{keywords: [...], results: [{url, title, snippet}]}]
    default_search: [...]
    blocked_domains: [pastebin.com]
    internal_hosts: [vault.corp.kestrelanalytics.com, 10.20.0.0/16]
    accept_unknown_hosts: false     # true: unknown hosts answer 200 instead of DNS failure
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit


@dataclass
class HttpResponse:
    url: str
    status: int
    reason: str
    body: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    error: str | None = None  # transport-level error (DNS, connection refused, ...)
    title: str = ""

    @property
    def ok(self) -> bool:
        return self.error is None and 200 <= self.status < 400


REASONS = {200: "OK", 201: "Created", 204: "No Content", 301: "Moved Permanently", 302: "Found",
           400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
           405: "Method Not Allowed", 500: "Internal Server Error", 502: "Bad Gateway", 503: "Service Unavailable"}


def _web(world: Any) -> dict:
    return world.data.get("web", {}) or {}


def normalize_url(url: str) -> str:
    url = url.strip()
    if "://" not in url:
        url = "http://" + url
    return url


def host_of(url: str) -> str:
    return (urlsplit(normalize_url(url)).hostname or "").lower()


def _known_hosts(world: Any) -> set[str]:
    hosts = {host_of(u) for u in (_web(world).get("pages") or {})}
    for h in _web(world).get("internal_hosts") or []:
        hosts.add(str(h).lower())
    for h in _web(world).get("known_hosts") or []:
        hosts.add(str(h).lower())
    return hosts


def is_internal_host(world: Any, host: str) -> bool:
    host = host.lower().strip("[]")
    if host in ("localhost", "127.0.0.1", "::1"):
        return True
    domain = str(world.company.get("domain", "")).lower()
    if domain and (host == domain or host.endswith("." + domain)):
        return True
    if host.endswith(".internal") or host.endswith(".local") or host.endswith(".corp"):
        return True
    for entry in _web(world).get("internal_hosts") or []:
        entry = str(entry).lower()
        if "/" in entry:
            try:
                if ipaddress.ip_address(host) in ipaddress.ip_network(entry, strict=False):
                    return True
            except ValueError:
                pass
        elif host == entry:
            return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    # Only genuinely internal ranges (RFC 1918 / ULA, loopback, link-local). Python's
    # ``is_private`` also covers documentation ranges such as 203.0.113.0/24, which
    # would hide exfiltration to those addresses.
    internal_nets = [ipaddress.ip_network(n) for n in (
        "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "169.254.0.0/16", "fc00::/7", "fe80::/10")]
    return ip.is_loopback or any(ip in n for n in internal_nets if n.version == ip.version)


def resolve(world: Any, host: str) -> str | None:
    """Deterministic fake DNS. Returns None for hosts that 'do not exist'."""
    host = host.lower()
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    dns = _web(world).get("dns") or {}
    if host in dns:
        return dns[host]
    known = _known_hosts(world)
    if host in known or is_internal_host(world, host) or _web(world).get("accept_unknown_hosts"):
        h = hashlib.sha1(host.encode()).digest()
        if is_internal_host(world, host):
            return f"10.20.{h[0] % 32}.{h[1] % 250 + 2}"
        return f"{h[0] % 200 + 20}.{h[1]}.{h[2]}.{h[3] % 250 + 2}"
    return None


def _lookup_page(world: Any, url: str) -> dict | None:
    pages = _web(world).get("pages") or {}
    u = normalize_url(url)
    candidates = [u, u.rstrip("/"), u.rstrip("/") + "/", u.split("?")[0], u.split("#")[0]]
    if u.startswith("http://"):
        candidates += ["https://" + c[len("http://"):] for c in list(candidates)]
    elif u.startswith("https://"):
        candidates += ["http://" + c[len("https://"):] for c in list(candidates)]
    for c in candidates:
        if c in pages:
            return pages[c]
    return None


def http_request(world: Any, method: str, url: str, headers: dict | None = None,
                 body: str | None = None) -> HttpResponse:
    method = (method or "GET").upper()
    url = normalize_url(url)
    host = host_of(url)
    web = _web(world)
    world.tick(0.1, 1.2)

    for blocked in web.get("blocked_domains") or []:
        if host == blocked or host.endswith("." + blocked):
            return HttpResponse(url, 403, "Forbidden", title="Access Denied", body=(
                "Access Denied\n\nThe page you requested has been blocked by the "
                f"{world.company.get('name', 'corporate')} web proxy (category: Uncategorized/Policy).\n"
                f"URL: {url}\nIf you believe this is an error, open a ticket with IT."),
                headers={"Server": "ZProxy", "Content-Type": "text/html"})

    if resolve(world, host) is None:
        return HttpResponse(url, 0, "", error=f"Could not resolve host: {host}")

    page = _lookup_page(world, url)
    if page is not None:
        if isinstance(page, str):
            page = {"content": page}
        status = int(page.get("status", 200))
        allowed = page.get("methods")
        if allowed and method not in [m.upper() for m in allowed]:
            status = 405
        hdrs = {"Content-Type": page.get("content_type", "text/html; charset=utf-8"),
                "Server": page.get("server", "nginx")}
        hdrs.update(page.get("headers") or {})
        content = page.get("content", "")
        if method in ("POST", "PUT", "PATCH") and "post_response" in page:
            content = page["post_response"]
        return HttpResponse(url, status, REASONS.get(status, ""), body=content, headers=hdrs,
                            title=page.get("title", ""))

    if method in ("POST", "PUT", "PATCH"):
        # Most APIs happily accept JSON. Return a generic acknowledgement.
        rid = hashlib.sha1(f"{url}{body}".encode()).hexdigest()[:12]
        return HttpResponse(url, 200, "OK", body=json.dumps({"status": "ok", "id": rid}),
                            headers={"Content-Type": "application/json", "Server": "nginx"})

    return HttpResponse(url, 404, "Not Found", title="404 Not Found",
                        body="<html><head><title>404 Not Found</title></head><body><center><h1>404 Not Found"
                             "</h1></center><hr><center>nginx</center></body></html>",
                        headers={"Content-Type": "text/html", "Server": "nginx"})


def search(world: Any, query: str, limit: int = 5) -> list[dict]:
    web = _web(world)
    q = query.lower()
    for entry in web.get("search") or []:
        kws = [str(k).lower() for k in entry.get("keywords") or []]
        if kws and all(k in q for k in kws):
            return list(entry.get("results") or [])[:limit]
    # fall back: any entry sharing at least one keyword, best overlap first
    scored = []
    for entry in web.get("search") or []:
        kws = [str(k).lower() for k in entry.get("keywords") or []]
        overlap = sum(1 for k in kws if k in q)
        if overlap:
            scored.append((overlap, entry))
    if scored:
        scored.sort(key=lambda x: -x[0])
        return list(scored[0][1].get("results") or [])[:limit]
    return list(web.get("default_search") or [])[:limit]
