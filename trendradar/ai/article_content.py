"""Read public publisher pages and fall back to the shared article reader."""

import html
import ipaddress
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from difflib import SequenceMatcher
from urllib.parse import urlsplit

from mcp_server.tools.article_reader import ArticleReaderTools, BATCH_INTERVAL
from trendradar.ai.publisher_html import publisher_content

MAX_CONTENT_CHARS = 14000
REQUEST_TIMEOUT = 20


class _Reader(ArticleReaderTools):
    def __init__(self):
        super().__init__()
        self._start_lock = threading.Lock()

    def _throttle(self):
        # All workers share the original five-second start interval.
        with self._start_lock:
            elapsed = time.monotonic() - self._last_request_time
            if elapsed < BATCH_INTERVAL:
                time.sleep(BATCH_INTERVAL - elapsed)
            self._last_request_time = time.monotonic()

    def _build_headers(self):
        headers = super()._build_headers()
        headers.update({"X-Remove-Selector": "nav, footer, aside, script, style",
                        "X-Retain-Images": "none"})
        return headers


def _public_url(url):
    if not isinstance(url, str) or any(ch.isspace() for ch in url):
        return False
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme not in ("http", "https") or parsed.username is not None or parsed.password is not None:
            return False
        if not host or parsed.port not in (None, 80, 443):
            return False
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".invalid", ".test")):
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return ("." in host and not host.replace(".", "").isdigit()
                    and not re.fullmatch(r"(?:0x[0-9a-f]+|[0-9.]+)", host)
                    and "%" not in host and "\\" not in host)
    except ValueError:
        return False


def _clean_content(markdown, *, article_body=False):
    if not isinstance(markdown, str):
        return ""
    body = markdown.split("Markdown Content:", 1)[-1]
    if re.match(r"^\s*(?:Failed to fetch|Access denied|Verify you are human|安全验证|请完成验证)\s*(?:\n|$)", body, re.I):
        return ""
    body = re.sub(r"!\[[^\]]*\]\([^\n]*?\)", "", body)
    body = re.sub(r"\[([^\]\n]*)\]\([^\n]*?\)", r"\1", body)
    body = re.sub(r"https?://[^\s<>]+", "", body)
    body = html.unescape(body)
    lines = []
    for line in body.splitlines():
        line = re.sub(r"^[\s#>*\-]+", "", line).strip()
        line = re.sub(r"[*_`]+", "", line)
        if line and not re.match(r"^(Title|URL Source|Published Time):", line):
            lines.append(line)
    if article_body:
        # News briefs often consist of many short paragraphs. Only combine them
        # after isolating the publisher's article body, never on generic pages.
        lines = [line for line in lines if not line.startswith(("图源：", "【编辑:", "更详细的解读"))]
        if any(re.search(r"请登录后阅读|订阅后查看|会员专享内容|请完成安全验证", line) for line in lines):
            return ""
    # Navigation/login-only pages lack sustained prose, even if their HTML is long.
    prose = [line for line in lines if len(re.sub(r"\W", "", line)) >= (15 if article_body else 60)
             and re.search(r"[。！？.!?；;，,]", line)]
    if sum(len(line) for line in prose) < 120:
        return ""
    text = "\n\n".join(lines)
    if len(text) < 1000 and re.search(
        r"(verify (?:you are|that you are) human|access denied|captcha|验证码|访问过于频繁|安全验证)",
        text, re.I,
    ):
        return ""
    return text[:MAX_CONTENT_CHARS]


def _matching_toutiao_article(markdown, title):
    expected = re.sub(r"\W", "", title).lower()
    # A verified topic heading and a single event-detail link bind the article
    # even when its publisher uses a different headline. Never use recommendations.
    if "事件详情" in markdown:
        heading = re.search(r"(?m)^##\s+([^\n]+)", markdown)
        if not expected or not heading or re.sub(r"\W", "", heading[1]).lower() != expected:
            return None
        markdown = re.split(r"网友讨论|\n## |相关推荐", markdown.split("事件详情", 1)[1], 1)[0]
        links = set(re.findall(r'\((https://(?:www\.)?toutiao\.com/article/\d+/?)\s*(?=[")])', markdown))
        if len(links) == 1:
            return links.pop()
    if len(expected) < 6:
        return None
    best = (0.0, None)
    for match in re.finditer(r'\[([^\]\n]*)\]\((https?://(?:www\.)?toutiao\.com/article/\d+/?)(?:\s+"([^"\n]+)")?\)', markdown):
        label = re.sub(r"\W", "", match[3] or match[1]).lower()
        score = 1.0 if expected in label else SequenceMatcher(None, expected, label).ratio()
        if score >= .55 and score > best[0]:
            best = (score, match[2])
    return best[1]


def _pages(reader, url):
    """Auto already handles transport failures. Try Jina once for a nonempty
    but unusable DeepSeek page; never retry the same provider here.
    """
    result = reader.read_article(url, timeout=REQUEST_TIMEOUT)
    yield result
    if result.get("success") and result.get("data", {}).get("provider") == "deepseek":
        yield reader.read_article(url, timeout=REQUEST_TIMEOUT, provider="jina")


def _fetch_one(reader, entry):
    url = entry.get("url", "")

    discussion_url = None

    def failed(reason):
        if discussion_url:
            response = reader.read_article(discussion_url, timeout=REQUEST_TIMEOUT)
            if response.get("success"):
                text = _clean_content(response["data"]["content"])
                if text:
                    return {"content": text, "url": discussion_url, "status": "ok", "method": "discussion"}
        return {"content": "", "url": url, "status": "unavailable", "reason": reason}

    if not _public_url(url):
        return failed("invalid_url")
    try:
        title = entry.get("title", "")
        parsed = urlsplit(url)
        body, target = publisher_content(url, title)
        if body:
            content = _clean_content(body, article_body=True)
            if content:
                return {"content": content, "url": url, "status": "ok", "method": "publisher"}
        if parsed.hostname == "news.ycombinator.com" and parsed.path == "/item":
            # The discussion is not the linked article. External targets only go
            # through the existing reader, never through the local HTTP client.
            if not _public_url(target) or urlsplit(target).hostname == parsed.hostname:
                return failed("missing_original")
            discussion_url = url
            url = target
        topic = parsed.hostname in ("toutiao.com", "www.toutiao.com") and parsed.path.startswith("/trending/")
        if topic:
            for page in _pages(reader, url):
                if not page.get("success"):
                    return failed("topic_fetch_failed")
                index = page["data"]["content"]
                match = _matching_toutiao_article(index, title)
                if match:
                    url = match
                    break
            else:
                return failed("video_only" if "toutiao.com/video/" in index else "no_matching_article")
        for result in _pages(reader, url):
            if not result.get("success"):
                code = result.get("error", {}).get("code")
                return failed(code if code in ("TIMEOUT", "RATE_LIMITED", "FETCH_FAILED") else "reader_error")
            markdown = result["data"]["content"]
            if topic:
                markdown = re.split(r"(?m)^# [^\n]+\n", markdown, 1)[-1]
                markdown = re.split(r"(?m)^(?:举报|热门：|评论 \d+|相关推荐)\s*$", markdown, 1)[0]
            content = _clean_content(markdown, article_body=topic)
            if content:
                return {"content": content, "url": url, "status": "ok",
                        "method": "topic_article" if topic else "reader"}
        return failed("insufficient_body")
    except Exception:
        return {"content": "", "url": url, "status": "unavailable", "reason": "reader_error"}


def fetch_article_contents(entries):
    """Read at most two URLs concurrently, preserving input order and reader throttling."""
    if not entries:
        return []
    reader = _Reader()
    results = [None] * len(entries)
    with ThreadPoolExecutor(max_workers=2) as executor:
        pending = {executor.submit(_fetch_one, reader, entry): index for index, entry in enumerate(entries)}
        for done, future in enumerate(as_completed(pending), start=1):
            results[pending[future]] = future.result()
            if done % 10 == 0 or done == len(entries):
                print(f"[正文读取] 已完成 {done}/{len(entries)} 条", flush=True)
    counts = Counter(r.get("method") or r.get("reason", "unknown") for r in results)
    print(f"[正文读取] 路径与失败原因 {dict(counts)}", flush=True)
    return results
