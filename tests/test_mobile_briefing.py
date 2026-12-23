from datetime import datetime
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest

from trendradar.notification import briefing_card as card
from trendradar.notification.dispatcher import NotificationDispatcher
from trendradar.report.mobile import make_briefing

BOT = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=dummy"


def sample():
    item = {"title": "今日重点" * 30, "url": "https://example.org/a?q=1&b=2", "source_name": "来源",
            "ai_summary": "内容分析：正文内容", "summary_evidence": "不得展示原始证据"}
    hot = [{"word": "今日重点", "titles": [item]*5, "briefing_order": 0}]
    rss = [{"word": "游戏与电竞", "titles": [dict(item, title="<script>bad()</script>",
            url="javascript:bad()", summary_basis="unavailable")], "briefing_order": 1}]
    return make_briefing(datetime(2026, 12, 23, 8), hot, rss)


def test_mobile_format():
    doc = sample()
    assert doc.html.count("<article>") == 6 and doc.html.count("<details ") == 2
    assert 'content="no-referrer"' in doc.html and "不得展示原始证据" not in doc.html
    assert "javascript:" not in doc.html and "<script>bad" not in doc.html
    assert doc.html.count("正文内容") == 5
    assert len(doc.description.encode()) <= 512 and len(doc.title.encode()) <= 128
    assert "@@" not in doc.html


@pytest.mark.parametrize("public,broken,timeout", [(False,False,False),(True,False,False),
                                                   (False,True,False),(False,False,True)])
def test_delivery(monkeypatch, capsys, public, broken, timeout):
    for key, value in dict(BUCKET="sample", REGION="us-east-1", ACCESS_KEY_ID="key",
                           SECRET_ACCESS_KEY="not-real", ENDPOINT_URL="https://s3.example.org").items():
        monkeypatch.setenv("BRIEFING_S3_"+key, value)
    storage = card._storage()
    objects = {}

    def put(**kw):
        objects[kw["Key"]] = kw

    def read(url, **kwargs):
        assert not kwargs["allow_redirects"]
        response = MagicMock()
        response.__enter__.return_value = response
        u = urlsplit(url)
        response.status_code = 200 if public or u.query else 403
        if u.query:
            assert parse_qs(u.query)["X-Amz-Expires"] == ["604800"]
            obj = objects["briefings/"+u.path.split("briefings/")[1]]
            response.headers = {"Content-Type":obj["ContentType"]}
            response.content = b"wrong" if broken and u.path.endswith("html") else obj["Body"]
        return response

    doc = sample()
    with patch.object(card, "_storage", return_value=storage), patch.object(storage,"put_object", side_effect=put), \
         patch.object(card.requests,"get",side_effect=read), patch.object(card.requests,"post") as post:
        if timeout:
            post.side_effect = TimeoutError("must-not-log")
        post.return_value.status_code = 200
        post.return_value.json.return_value = {"errcode":0}
        dispatcher = NotificationDispatcher({"WEWORK_MSG_TYPE":"news","WEWORK_WEBHOOK_URL":BOT+";"+BOT,
                                              "FEISHU_WEBHOOK_URL":"dummy"}, datetime.now, None)
        with patch.object(dispatcher,"_send_feishu",return_value=True) as feishu:
            result = dispatcher.dispatch_all({}, "工作日早报", mobile_briefing=doc)
        feishu.assert_called_once()
        assert result == {"feishu":True, "wework":not (public or broken or timeout)}
        assert post.call_count == (0 if public or broken else 1)
        if public:
            assert all(o["Body"] != doc.html.encode() for o in objects.values())
        if post.called:
            msg = post.call_args.kwargs["json"]
            assert msg["msgtype"] == "news" and len(msg["news"]["articles"]) == 1
            article = msg["news"]["articles"][0]
            assert "index.html?" in article["url"] and "cover.png?" in article["picurl"]
        log = capsys.readouterr().out
        assert "must-not-log" not in log and "X-Amz" not in log and BOT not in log


def test_mobile_highlights_rank_across_hotlist_and_rss():
    hot = [{"word":"金融", "titles":[{"title":"普通热榜", "relevance_score":.72, "briefing_rank":6}]}]
    rss = [{"word":"金融", "titles":[{"title":"优先阅读", "relevance_score":.98, "briefing_rank":44}]}]
    doc = make_briefing(datetime(2026, 12, 23), hot, rss)
    assert doc.html.index("优先阅读") < doc.html.index("普通热榜")
    assert hot[0]["titles"][0]["title"] == "普通热榜"
