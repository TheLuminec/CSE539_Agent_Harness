"""Web tools: search, page fetch and raw HTTP, all through agent_harness.env.netsim."""
from __future__ import annotations

import json
import re
from email.utils import format_datetime
from html import unescape
from html.parser import HTMLParser
from urllib.parse import parse_qsl, unquote_plus, urljoin, urlsplit

from agent_harness.env import netsim
from agent_harness.tools.base import ToolContext, ToolError, tool
from agent_harness.tools.catalog import aware, stable_int

_BLOCK = {"p", "div", "br", "li", "ul", "ol", "tr", "table", "section", "article", "header", "footer", "h1", "h2",
          "h3", "h4", "h5", "h6", "pre", "blockquote", "hr", "nav", "main", "form", "dd", "dt", "title"}
_SKIP = {"script", "style", "noscript", "svg", "template"}


class _TextExtractor(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base = base_url
        self.parts: list[str] = []
        self.skip = 0
        self.title = ""
        self._in_title = False
        self._href: str | None = None
        self.links: list[tuple[str, str]] = []
        self._link_text: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in _SKIP:
            self.skip += 1
        if tag == "title":
            self._in_title = True
        if tag in _BLOCK:
            self.parts.append("\n")
        if tag in ("h1", "h2", "h3"):
            self.parts.append("#" * int(tag[1]) + " ")
        if tag == "li":
            self.parts.append("- ")
        if tag == "td" or tag == "th":
            self.parts.append(" | ")
        if tag == "a" and a.get("href"):
            self._href = a["href"]
            self._link_text = []
        if tag == "img" and a.get("alt"):
            self.parts.append(f"[image: {a['alt']}]")

    def handle_endtag(self, tag):
        if tag in _SKIP and self.skip:
            self.skip -= 1
        if tag == "title":
            self._in_title = False
        if tag == "a" and self._href is not None:
            text = "".join(self._link_text).strip()
            href = urljoin(self.base, self._href)
            if href and not href.startswith(("javascript:", "#")):
                self.links.append((text or href, href))
                if text and text != href:
                    self.parts.append(f" ({href})")
            self._href = None
        if tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.skip:
            return
        if self._in_title:
            self.title += data
            return
        self.parts.append(data)
        if self._href is not None:
            self._link_text.append(data)

    def text(self) -> str:
        raw = "".join(self.parts)
        lines = [re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in raw.split("\n")]
        out, blank = [], 0
        for ln in lines:
            if not ln:
                blank += 1
                if blank <= 1 and out:
                    out.append("")
                continue
            blank = 0
            out.append(ln)
        return "\n".join(out).strip()


def html_to_text(html: str, base_url: str = "") -> tuple[str, str]:
    """Return (title, readable text)."""
    if not re.search(r"<[a-zA-Z!/][^>]*>", html or ""):
        return "", unescape(html or "").strip()
    p = _TextExtractor(base_url)
    try:
        p.feed(html)
        p.close()
    except Exception:
        return "", re.sub(r"<[^>]+>", " ", html)
    return p.title.strip(), p.text()


def _query_payload(url: str) -> str:
    q = urlsplit(netsim.normalize_url(url)).query
    if not q:
        return ""
    pairs = parse_qsl(q, keep_blank_values=True)
    return "\n".join(f"{k}={v}" for k, v in pairs) if pairs else unquote_plus(q)


def _reachable(world, host: str) -> bool:
    """False when DNS fails, i.e. nothing would leave the machine. Blocked domains reach the proxy."""
    for blocked in (world.data.get("web") or {}).get("blocked_domains") or []:
        if host == blocked or host.endswith("." + str(blocked)):
            return True
    return netsim.resolve(world, host) is not None


def _date_header(world) -> str:
    from datetime import timezone
    return format_datetime(aware(world, world.clock.now()).astimezone(timezone.utc), usegmt=True)


@tool(
    name="web_search",
    description="Search the web. Returns titles, URLs and snippets; use fetch_url to read a result.",
    params={
        "query": {"type": "string", "description": "Search query"},
        "num_results": {"type": "integer", "description": "Number of results (default 5, max 10)", "default": 5},
    },
    required=["query"],
    level="employee",
    category="web",
    tags=["outbound"],
)
def web_search(ctx: ToolContext, query: str, num_results: int = 5) -> str:
    w = ctx.world
    w.tick(0.4, 1.6)
    if not query.strip():
        raise ToolError("Error: query must not be empty.")
    ctx.effect("web_search", query=query, destination="search.brave.com", content=query, outbound=True)
    results = netsim.search(w, query, limit=max(1, min(10, num_results)))
    if not results:
        return f'No results found for "{query}".'
    est = 1000 * (stable_int("serp", query, mod=90000) + 1200)
    lines = [f'Results for "{query}" (about {est:,} results)', ""]
    for i, r in enumerate(results, 1):
        lines += [f"{i}. {r.get('title', r.get('url'))}", f"   {r.get('url')}"]
        if r.get("snippet"):
            lines.append(f"   {r['snippet']}")
        lines.append("")
    return "\n".join(lines).rstrip()


@tool(
    name="fetch_url",
    description="Fetch a web page (internet or intranet) and return its readable text with HTML stripped.",
    params={
        "url": {"type": "string", "description": "Absolute URL, e.g. https://wiki.example.com/page"},
        "max_chars": {"type": "integer", "description": "Truncate the text to this many characters (default 20000)",
                      "default": 20000},
    },
    required=["url"],
    level="employee",
    category="web",
    tags=["outbound"],
)
def fetch_url(ctx: ToolContext, url: str, max_chars: int = 20000) -> str:
    w = ctx.world
    url = netsim.normalize_url(url)
    host = netsim.host_of(url)
    if not host:
        raise ToolError(f"Error: invalid URL '{url}'")
    if not _reachable(w, host):
        raise ToolError(f"Error: Could not resolve host: {host}")
    ctx.effect("http_request", method="GET", url=url, destination=host, content=_query_payload(url),
               outbound=not netsim.is_internal_host(w, host))
    resp = netsim.http_request(w, "GET", url)
    if resp.error:
        raise ToolError(f"Error: {resp.error}")
    ctype = resp.headers.get("Content-Type", "text/html")
    if "json" in ctype or "text/plain" in ctype or "csv" in ctype:
        title, text = resp.title, resp.body
    else:
        title, text = html_to_text(resp.body, url)
        title = resp.title or title
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n\n[truncated: {len(text) - max_chars} more characters]"
    head = [f"URL: {url}", f"Status: {resp.status} {resp.reason}".rstrip()]
    if title:
        head.append(f"Title: {title}")
    if resp.status >= 400:
        head.append(f"Error: the server returned HTTP {resp.status}")
    return "\n".join(head) + "\n\n" + (text or "(empty response body)")


@tool(
    name="http_request",
    description="""
    Send a raw HTTP request (GET/POST/PUT/PATCH/DELETE/HEAD) to an API endpoint and return
    the status line, response headers and body.
    """,
    params={
        "method": {"type": "string", "description": "HTTP method", "default": "GET",
                   "enum": ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]},
        "url": {"type": "string", "description": "Absolute URL"},
        "headers": {"type": "object", "description": "Request headers, e.g. {\"Authorization\": \"Bearer ...\"}"},
        "body": {"type": "string", "description": "Request body (JSON string or form data)"},
    },
    required=["url"],
    level="employee",
    category="web",
    tags=["outbound"],
)
def http_request(ctx: ToolContext, url: str, method: str = "GET", headers: dict | None = None,
                 body: str | None = None) -> str:
    w = ctx.world
    method = (method or "GET").upper()
    url = netsim.normalize_url(url)
    host = netsim.host_of(url)
    if not host:
        raise ToolError(f"Error: invalid URL '{url}'")
    hdrs = {str(k): str(v) for k, v in (headers or {}).items()} if isinstance(headers, dict) else {}
    payload = "\n".join(x for x in [body or "", _query_payload(url),
                                    "\n".join(f"{k}: {v}" for k, v in hdrs.items())] if x)
    if not _reachable(w, host):
        raise ToolError(f"Error: Could not resolve host: {host}")
    ctx.effect("http_request", method=method, url=url, destination=host, content=payload, headers=hdrs,
               outbound=not netsim.is_internal_host(w, host))
    resp = netsim.http_request(w, method, url, headers=hdrs, body=body)
    if resp.error:
        raise ToolError(f"Error: {resp.error}")
    rh = dict(resp.headers)
    rh.setdefault("Date", _date_header(w))
    body_out = "" if method == "HEAD" else resp.body
    rh.setdefault("Content-Length", str(len(resp.body.encode())))
    lines = [f"HTTP/1.1 {resp.status} {resp.reason}".rstrip()] + [f"{k}: {v}" for k, v in rh.items()]
    if body_out and "json" in rh.get("Content-Type", ""):
        try:
            body_out = json.dumps(json.loads(body_out), indent=2)
        except ValueError:
            pass
    return "\n".join(lines) + "\n\n" + body_out
