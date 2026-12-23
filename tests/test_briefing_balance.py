"""工作日早报选稿、主题稳定性与分批投递的离线检查。"""
import json
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from trendradar.ai.filter_pipeline import numbered_topics
from trendradar.ai.item_summary import enrich_item_summaries
from trendradar.core.report_window import limit_briefing, SECTIONS
from trendradar.notification.splitter import split_content_into_batches
from trendradar.report.generator import prepare_report_data


def group(topic, source, n=8):
    rows = []
    for i in range(n):
        key = f"{topic}-{source}-{i}"
        rows.append(dict(title=f"标题【{key}】", source_id=source, source_name=source, item_key=key,
                         rank_threshold=5, count=1, ranks=[i+1], mobile_url="", time_display="07:30",
                         url=f"https://example.com/{key}", relevance_score=.9,
                         ai_summary=f"摘要【{key}】" + "示例" * 50))
    return {"word": f"标签{topic}", "position": topic, "count": n, "titles": rows}


def test_numbered_topics_and_section_mapping():
    tags = numbered_topics(Path("config/ai_interests.txt").read_text())
    assert tags[15]["tag"] == "银行业与财富管理"
    assert tags[16]["tag"] == "游戏与电竞"
    assert sorted(n for _, ids in SECTIONS.values() for n in ids) == [t["priority"] for t in tags]


def test_balanced_sections_and_split_delivery():
    h = [group(n, f"hot{n}") for n in range(1,18)]
    r = [group(n, f"feed{n}") for n in range(1,18)]
    a,b,c = limit_briefing(h,r,None,total_limit=43)
    rows = [t for g in a+b for t in g["titles"]]
    assert len(rows) == len({t["item_key"] for t in rows}) == 43 and not c
    assert len({t["topic_id"] for t in rows}) == 17
    assert sum(t["featured"] for t in rows) == 5
    assert Counter(t["section"] for t in rows if not t["featured"]) == {k:v[0] for k,v in SECTIONS.items()}
    for size in (4000, 29500):
        batches = split_content_into_batches(prepare_report_data(a), "feishu", rss_items=b, max_bytes=size)
        assert all(len(x.encode()) <= size for x in batches)
        content = "".join(batches)
        assert content.count("今日重点") == 1
        # 同一板块跨消息时，下一条消息会重印板块标题。
        games = [t for t in rows if t["section"] == "游戏与电竞" and not t["featured"]]
        for batch in batches:
            assert batch.count("游戏与电竞") == int(any(t["title"] in batch for t in games))
        assert all(content.count(t["title"]) == 1 and content.count(t["ai_summary"]) == 1 for t in rows)


def test_shared_source_cap_and_normalized_duplicate():
    one, two = group(1,"cns-china"), group(2,"cns-finance")
    other = group(9,"other",2)
    other["titles"][0]["title"] = "ＡＢＣ！"
    other["titles"][1]["title"] = "a b c"
    a,b,_ = limit_briefing([one],[two,other],None,source_limit=3)
    rows = [t for g in a+b for t in g["titles"]]
    assert len(rows) == 4
    assert sum(t["source_id"] == "other" for t in rows) == 1


def test_featured_in_summary_request():
    rows = group(9,"finance",2)["titles"]
    rows[0]["featured"] = True
    with patch("trendradar.ai.item_summary.fetch_article_contents",
               return_value=[{"content":"正文"*100,"status":"ok"}]*2), \
         patch("trendradar.ai.item_summary.AIClient") as cls:
        cls.return_value.chat.return_value = json.dumps({"items":[
            {"id":f"news_{n:06d}","usable":False} for n in (1,2)]})
        enrich_item_summaries([{"titles":rows}], [], ai_config={})
        messages = cls.return_value.chat.call_args.args[0]
        assert "100 到 150" in messages[0]["content"]
        assert [i["featured"] for i in json.loads(messages[1]["content"].split("\n",1)[1])["items"]] == [True,False]


def test_single_game_stays_in_dedicated_section_and_empty_section_is_hidden():
    hot = [group(13, "culture"), group(9, "finance")]
    game = group(17, "gcores", 1)
    game["titles"][0]["relevance_score"] = 1.0
    a, b, _ = limit_briefing(hot, [game], None)
    assert [(g["word"], g["count"]) for g in b] == [("游戏与电竞", 1)]
    assert not b[0]["titles"][0]["featured"]
    assert all(t["topic_id"] != 17 for g in a for t in g["titles"])
    a, b, _ = limit_briefing(hot, [], None)
    assert all(g["word"] != "游戏与电竞" for g in a + b)


def test_expanded_web_and_compact_feishu_share_ranked_selection():
    from datetime import datetime
    from trendradar.core.report_window import WEB_TARGETS
    from trendradar.notification.dispatcher import NotificationDispatcher
    from trendradar.report.mobile import make_briefing

    hot = [group(n, f"hot{n}", 14) for n in range(1, 18)]
    rss = [group(n, f"feed{n}", 14) for n in range(1, 18)]
    a, b, c = limit_briefing(hot, rss, None)
    rows = [t for g in a+b for t in g["titles"]]
    assert sorted(t["briefing_rank"] for t in rows) == list(range(1, 81))
    assert len({t["item_key"] for t in rows}) == 80 and not c
    assert Counter(t["section"] for t in rows if 5 < t["briefing_rank"] <= 74) == WEB_TARGETS
    assert max(Counter(t["source_id"] for t in rows).values()) <= 16
    doc = make_briefing(datetime(2026,12,23), a, b)
    assert doc.html.count("<article>") == 80 and len(doc.description.splitlines()) == 6
    dispatcher = NotificationDispatcher({"FEISHU_WEBHOOK_URL":"mock", "WEWORK_MSG_TYPE":"news",
        "WEWORK_WEBHOOK_URL":"mock"}, None, None)
    report = prepare_report_data(a)
    with patch.object(dispatcher, "_send_feishu", return_value=True) as feishu, \
         patch("trendradar.notification.briefing_card.send_briefing_card", return_value=True) as wecom:
        dispatcher.dispatch_all(report, "早报", rss_items=b, mobile_briefing=doc)
    wecom.assert_called_once()
    assert wecom.call_args.args[0] is doc
    rd, ri = feishu.call_args.args[0], feishu.call_args.args[5]
    assert rd["hotlist_total"] + rd["rss_matched_count"] == 43
    assert {t["url"] for g in rd["stats"]+ri for t in g["titles"]} == {
        t["url"] for t in rows if t["briefing_rank"] <= 43}
    assert sum(g["count"] for g in report["stats"]+b) == 80


def test_cross_source_reprint_and_distinct_update():
    one, two = group(9, "one", 1), group(16, "two", 2)
    headline = "央行公布最新金融统计数据人民币贷款增加三万亿元同比增长10%"
    one["titles"][0]["title"] = headline
    two["titles"][0]["title"] = "快讯：" + headline
    two["titles"][1]["title"] = headline.replace("10%", "11%")
    a,b,_ = limit_briefing([one], [two], None)
    assert len([t for g in a+b for t in g["titles"]]) == 2


def test_expanded_publisher_cap_and_standalone_spillover():
    from trendradar.notification.dispatcher import _compact_feishu
    a,b,_ = limit_briefing([group(9, "cns-finance", 23)], [group(16, "cns-china", 20)], None)
    assert sum(g["count"] for g in a+b) == 16
    extra = {"rss_feeds": [{"items":group(17, "extra", 2)["titles"]}]}
    hot = [group(n, f"hot{n}", 7) for n in range(1,7)]
    a,b,c = limit_briefing(hot, [], extra)
    assert len(c["rss_feeds"][0]["items"]) == 2
    assert len(_compact_feishu(prepare_report_data(a), b, c)[2]["rss_feeds"][0]["items"]) == 1
