"""Extract visible paragraphs only from known public publisher templates."""
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

import requests

# Keep local network requests restricted to fixed HTTPS origins and article paths.
_TEMPLATES = {
    "wallstreetcn.com": (r"/articles/\d+", "section", "article"),
    "www.cls.cn": (r"/detail/\d+", "div", "detail-content"),
    "www.chinanews.com.cn": (r"/[a-z]+/\d{4}/\d\d-\d\d/\d+\.shtml", "div", "left_zw"),
    "news.ycombinator.com": (r"/item\?id=\d+", "span", "titleline"),
}


class _Body(HTMLParser):
    def __init__(self, tag, css):
        super().__init__()
        self.tag = tag
        self.css = css
        self.depth = 0
        self.parts = []
        self.paragraph = None
        self.link = ""
        self.title = []
        self.in_title = False
        self.skipped = []

    def handle_starttag(self, tag, attrs):
        if tag in ("img", "br", "hr", "input", "source", "meta", "link", "wbr", "embed", "area", "base", "col", "param", "track"):
            return
        attrs = dict(attrs)
        if self.skipped:
            if tag == self.skipped[-1]:
                self.skipped.append(tag)
            return
        style = re.sub(r"\s+", "", attrs.get("style") or "").lower()
        if (tag in ("script", "style", "noscript", "template", "aside", "nav", "footer")
                or "hidden" in attrs or attrs.get("aria-hidden") == "true"
                or "display:none" in style or "visibility:hidden" in style):
            self.skipped.append(tag)
            return
        if tag == "title":
            self.in_title = True
        if tag == self.tag and (self.depth or self.css in (attrs.get("class") or "").split()):
            self.depth += 1
        if self.depth:
            if tag == "p":
                self.paragraph = []
            if tag == "a" and self.css == "titleline" and not self.link:
                self.link = attrs.get("href") or ""

    def handle_data(self, data):
        if self.skipped:
            return
        if self.in_title:
            self.title.append(data)
        if self.paragraph is not None:
            self.paragraph.append(data)

    def handle_endtag(self, tag):
        if self.skipped:
            if tag == self.skipped[-1]:
                self.skipped.pop()
            return
        if tag == "title":
            self.in_title = False
        if self.depth and tag == self.tag:
            self.depth -= 1
        if (tag == "p" or not self.depth) and self.paragraph is not None:
            text = " ".join("".join(self.paragraph).split())
            if text:
                self.parts.append(text)
            self.paragraph = None


def _download(url):
    with requests.get(url, timeout=(3, 6), stream=True, allow_redirects=False) as response:
        if response.status_code != 200:
            return ""
        data = bytearray()
        for chunk in response.iter_content(32768):
            if len(data) + len(chunk) > 1_500_000:
                return ""
            data.extend(chunk)
        return data.decode("utf-8-sig")


def publisher_content(url, title):
    host = urlsplit(url).hostname
    if host not in _TEMPLATES:
        return "", ""
    pattern, tag, css = _TEMPLATES[host]
    if not re.fullmatch("https://" + re.escape(host) + pattern, url):
        return "", ""
    try:
        parser = _Body(tag, css)
        parser.feed(_download(url))
        parser.close()
        expected = re.sub(r"\W", "", title).casefold()
        actual = re.sub(r"\W", "", "".join(parser.title)).casefold()
        if not expected or expected not in actual:
            return "", ""
        return "\n".join(parser.parts), parser.link
    except (requests.RequestException, ValueError, AssertionError):
        return "", ""
