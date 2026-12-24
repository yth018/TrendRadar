from unittest.mock import Mock, patch

import pytest

from trendradar.ai.article_content import _fetch_one
from trendradar.ai.publisher_html import publisher_content

TITLE = "A股市场盘中震荡回落"
SHORT = "今日市场震荡回落，三大指数均出现不同程度下跌。"
BODY = SHORT * 7
NEWS = "https://www.chinanews.com.cn/cj/2026/12-23/12345.shtml"


def page(text, provider="jina"):
    return {"success": True, "data": {"provider": provider, "content": text}}


@pytest.mark.parametrize("url,tag,css", [
    (NEWS, "div", "left_zw"),
    ("https://www.cls.cn/detail/1234", "div", "detail-content"),
    ("https://wallstreetcn.com/articles/1234", "section", "article"),
])
def test_publisher_reads_only_body_and_combines_short_paragraphs(url, tag, css):
    template = (f'<title>{TITLE} — 报道</title><p>广告</p><{tag} class="extra {css}">'
                '<div><script>脚本</script>' + f'<p><strong>{SHORT}</strong></p>' * 7 +
                f'</div></{tag}><p>无关推荐</p>')
    reader = Mock()
    with patch("trendradar.ai.publisher_html._download", return_value=template):
        result = _fetch_one(reader, {"title":TITLE, "url":url})
        assert result["content"].replace("\n", "") == BODY
        assert publisher_content(url, "不同标题") == ("", "")
    reader.read_article.assert_not_called()


@pytest.mark.parametrize("url", ["https://www.cls.cn@127.0.0.1/detail/123",
    "https://www.cls.cn/detail/123?url=https://example.com", "https://wallstreetcn.com.evil.com/articles/123",
    "https://www.cls.cn:8443/detail/123", "http://www.cls.cn/detail/123"])
def test_no_untrusted_direct_request(url):
    with patch("trendradar.ai.publisher_html.requests.get") as get:
        assert publisher_content(url, TITLE) == ("","")
        get.assert_not_called()


@pytest.mark.parametrize("code,size", [(302,10), (200,1500001)])
def test_bad_origin_response_uses_reader(code,size):
    reader = Mock()
    reader.read_article.return_value = page(BODY)
    with patch("trendradar.ai.publisher_html.requests.get") as get:
        response = get.return_value.__enter__.return_value
        response.status_code = code
        response.iter_content.return_value = [b'x' * size]
        assert _fetch_one(reader, {"title":TITLE, "url":NEWS})["method"] == "reader"
        assert get.call_args.kwargs["allow_redirects"] is False


def test_deepseek_shell_falls_back_once():
    reader = Mock()
    reader.read_article.side_effect = [page("首页 推荐 登录", "deepseek"), page(BODY)]
    result = _fetch_one(reader, {"url":"https://example.org/news"})
    assert result["content"] == BODY
    assert reader.read_article.call_args.kwargs["provider"] == "jina"
    assert reader.read_article.call_count == 2


def test_toutiao_heading_binds_only_event_detail_and_discards_comments():
    reader = Mock()
    topic = f"## {TITLE}\n事件详情\n[收盘情况](https://www.toutiao.com/article/123/)\n网友讨论\n"
    topic += f"[{TITLE}](https://www.toutiao.com/article/456/)"
    reader.read_article.side_effect = [page(topic), page("# 新闻\n"+BODY+"\n举报\n不可靠评论"+BODY)]
    result = _fetch_one(reader, {"title":TITLE,"url":"https://www.toutiao.com/trending/123/"})
    assert result["url"].endswith("/article/123/")
    assert result["content"] == BODY


@pytest.mark.parametrize("heading,kind", [(TITLE,"video"), ("另一话题","article")])
def test_skip_video_or_unmatched_topic(heading, kind):
    reader = Mock()
    reader.read_article.return_value = page(f"## {heading}\n事件详情\n[{TITLE}](https://www.toutiao.com/{kind}/123/)")
    result = _fetch_one(reader, {"title":TITLE,"url":"https://www.toutiao.com/trending/123/"})
    assert result["status"] == "unavailable"
    reader.read_article.assert_called_once()


@pytest.mark.parametrize("link,expected", [("https://example.org/report","ok"),("http://localhost/a","unavailable")])
def test_hn_only_uses_original(link,expected):
    reader = Mock()
    reader.read_article.return_value = page(BODY)
    html = f'<title>{TITLE} | Hacker News</title><span class="titleline"><a href="{link}">{TITLE}</a></span>'
    with patch("trendradar.ai.publisher_html._download", return_value=html):
        result = _fetch_one(reader, {"title":TITLE,"url":"https://news.ycombinator.com/item?id=123"})
    assert result["status"] == expected
    if expected == "ok":
        reader.read_article.assert_called_once_with(link,timeout=20)
    else:
        reader.read_article.assert_not_called()


def test_hn_failed_original_keeps_discussion_separate():
    url = "https://news.ycombinator.com/item?id=99"
    reader = Mock()
    reader.read_article.side_effect = [{"success":False}, page(BODY)]
    with patch("trendradar.ai.article_content.publisher_content", return_value=("", "https://example.org/article")):
        result = _fetch_one(reader, {"title": TITLE, "url": url})
    assert result["url"] == url and result["method"] == "discussion"


def test_hidden_and_recommended_text_never_becomes_publisher_body():
    template = (f'<title>{TITLE}</title><div class="left_zw"><p>短标题</p>'
                f'<div hidden><div><p>{BODY}</p></div></div><aside><p>{BODY}</p></aside></div>')
    with patch("trendradar.ai.publisher_html._download", return_value=template):
        assert publisher_content(NEWS,TITLE) == ("短标题", "")
