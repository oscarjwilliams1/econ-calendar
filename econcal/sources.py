"""Fetching official pages: HTTP with browser headers, HTML -> text, link finding."""
import re
import subprocess
from html import unescape
from html.parser import HTMLParser
from urllib.parse import quote, urljoin

import requests

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Upgrade-Insecure-Requests": "1",
}

MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december"]


class FetchError(Exception):
    pass


def _curl(url, timeout):
    """Some agencies (BLS) reject python-requests' TLS fingerprint but accept curl."""
    args = ["curl", "-s", "-L", "--compressed", "--max-time", str(timeout), "-w", "\n%{http_code}"]
    for k, v in HEADERS.items():
        args += ["-H", "%s: %s" % (k, v)]
    try:
        out = subprocess.run(args + [url], capture_output=True, timeout=timeout + 10).stdout
    except (OSError, subprocess.SubprocessError) as e:
        raise FetchError("%s: curl failed: %s" % (url, e))
    body, _, code = out.rpartition(b"\n")
    if code.strip() != b"200":
        raise FetchError("%s: HTTP %s (curl)" % (url, code.strip().decode() or "?"))
    return body


def fetch(url, timeout=40):
    """Return (content_type, bytes). Raises FetchError on non-200."""
    ctype, content = "", None
    try:
        r = requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
        if r.status_code == 200:
            ctype, content = r.headers.get("Content-Type", "").split(";")[0].strip().lower(), r.content
        elif r.status_code != 403:
            raise FetchError("%s: HTTP %s" % (url, r.status_code))
    except requests.RequestException:
        pass
    if content is None:
        content = _curl(url, timeout)
    if url.lower().endswith(".pdf") or content[:5] == b"%PDF-":
        ctype = "application/pdf"
    return ctype, content


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "button", "select"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "table", "td", "th"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip, self.links, self._a = [], 0, [], None

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        if tag in self.BLOCK:
            self.out.append("\n")
        if tag == "a":
            self._a = [dict(attrs).get("href"), []]

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag == "a" and self._a:
            href, parts = self._a
            if href:
                self.links.append((" ".join("".join(parts).split()), href))
            self._a = None
        if tag in ("td", "th"):
            self.out.append(" | ")

    def handle_data(self, data):
        if self._a is not None:
            self._a[1].append(data)
        if not self.skip:
            self.out.append(data)


def html_to_text(raw):
    p = _Text()
    p.feed(raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw)
    text = "".join(p.out)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return text.strip()


def html_links(raw, base):
    p = _Text()
    p.feed(raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw)
    return [(t, urljoin(base, h)) for t, h in p.links if t]


def _fmt(template, d):
    return template.format(ymd=d.strftime("%Y%m%d"), yyyy=d.year, month=MONTHS[d.month - 1],
                           Month=MONTHS[d.month - 1].capitalize())


def _date_tokens(d):
    return [d.strftime("%Y%m%d"), d.strftime("%d%m%Y"), d.strftime("%Y-%m-%d")]


def candidate_urls(src, local_date):
    """URLs that may hold the release, best first. local_date = release date in agency tz."""
    if "url" in src:
        return [src["url"]]
    if "url_by_date" in src:
        return [_fmt(src["url_by_date"], local_date)]
    if "listing" in src:
        listing = _fmt(src["listing"], local_date)
        _, raw = fetch(listing)
        links = html_links(raw, listing)
        if "href" in src:
            rx = re.compile(src["href"])
            hits = [(rx.search(h).group(1), h) for _, h in links if rx.search(h)]
            hits = sorted(set(hits), reverse=(src.get("pick") == "max"))
            urls = [h for _, h in hits]
        else:
            rx = re.compile(src["link"])
            urls = []
            for text, href in links:
                if rx.search(text) and href not in urls:
                    urls.append(href)
        if not urls:
            raise FetchError("no matching link on %s" % listing)
        toks = _date_tokens(local_date)
        dated = [u for u in urls if any(t in u for t in toks)]
        return (dated + [u for u in urls if u not in dated])[:3]
    if "news" in src:
        return []
    raise ValueError("bad src spec: %r" % (src,))


def news_text(query, local_date, limit=15):
    """Recent Google News RSS headlines for a query, as plain text lines (title, outlet, date)."""
    q = _fmt(query, local_date)
    url = "https://news.google.com/rss/search?q=%s&hl=en-US&gl=US&ceid=US:en" % quote(q)
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    except requests.RequestException as e:
        raise FetchError("news: %s" % e)
    if r.status_code != 200:
        raise FetchError("news: HTTP %s" % r.status_code)
    items = re.findall(r"<item>.*?<title>(.*?)</title>.*?<pubDate>(.*?)</pubDate>", r.text, re.S)
    lines = []
    for title, date in items[:limit]:
        title = unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", title)).strip()
        lines.append("- %s (%s)" % (title, date.strip()[5:16]))
    return "\n".join(lines), url


def get_document(url, max_chars=90000):
    """Fetch a release document. Returns dict(kind='text'|'pdf', text|data, url)."""
    ctype, raw = fetch(url)
    if ctype == "application/pdf":
        return {"kind": "pdf", "data": raw, "url": url}
    text = html_to_text(raw)
    return {"kind": "text", "text": text[:max_chars], "url": url}
