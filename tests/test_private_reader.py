"""Exercise the publisher and VPS app together without a bot or public network."""
from io import BytesIO
from pathlib import Path
from datetime import datetime
import json
import time
from unittest.mock import patch

import pytest
from requests import Response
from deploy.reader.reader import create_app, WEEK
from trendradar.report.mobile import make_briefing
from trendradar.notification import briefing_card

BASE = "https://news.example.com"
TOKEN = "X" * 48


@pytest.fixture
def http(tmp_path):
    cover = Path(briefing_card.__file__).parents[1]/"report/briefing-cover.png"
    (tmp_path/"cover.png").write_bytes(cover.read_bytes())
    app = create_app(tmp_path, TOKEN)

    def call(url, data=None, headers=None, **kwargs):
        headers = headers or {}
        response = Response()
        def start(status, fields):
            response.status_code = int(status.split()[0])
            response.headers.update(fields)
        response._content = b"".join(app({
            "PATH_INFO":url.removeprefix(BASE), "REQUEST_METHOD":"POST" if data else "GET",
            "CONTENT_LENGTH":str(len(data or b"")), "CONTENT_TYPE":headers.get("Content-Type",""),
            "HTTP_AUTHORIZATION":headers.get("Authorization",""), "wsgi.input":BytesIO(data or b"")
        }, start))
        return response
    return call


def test_reader_end_to_end(http, monkeypatch):
    monkeypatch.setenv("BRIEFING_READER_URL", BASE)
    monkeypatch.setenv("BRIEFING_UPLOAD_TOKEN", TOKEN)
    doc = make_briefing(datetime(2026,12,23,8), [{"word":"游戏","titles":[{"title":"测试"}]}], [])
    now = int(time.time())
    with patch.object(briefing_card.requests, "get", http), patch.object(briefing_card.requests, "post", http), \
         patch("time.time",return_value=now):
        card = briefing_card._publish(doc)["news"]["articles"][0]
    assert TOKEN not in json.dumps(card)
    assert http(BASE+"/api/editions",data=b"unauthorized").status_code == 401
    assert http(card["picurl"].replace("/cover/","/read/")).status_code == 404
    with patch("time.time",return_value=now+WEEK-1):
        assert http(card["url"]).content == doc.html.encode()
        assert http(card["url"]).headers["Referrer-Policy"] == "no-referrer"
    with patch("time.time",return_value=now+WEEK):
        assert http(card["url"]).status_code == http(card["picurl"]).status_code == 404


def test_reader_never_sends_credentials_to_http_or_falls_back_to_s3(monkeypatch):
    monkeypatch.setenv("BRIEFING_READER_URL", "http://news.example.com")
    monkeypatch.setenv("BRIEFING_UPLOAD_TOKEN", TOKEN)
    with patch.object(briefing_card.requests,"post") as post, patch.object(briefing_card,"_storage") as storage:
        with pytest.raises(ValueError):
            briefing_card._publish(None)
        post.assert_not_called()
        storage.assert_not_called()
