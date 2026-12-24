from unittest.mock import Mock

from trendradar.ai.briefing_cache import enrich_with_cache


def test_preparation_reuses_only_matching_valid_analysis(tmp_path):
    def fill(hot, rss, **kwargs):
        for group in hot + rss:
            for row in group["titles"]:
                row.update(ai_summary="摘要", summary_basis="article" if row["title"] != "失败" else "unavailable",
                           summary_evidence="原文片段", analysis_url="https://example.org")
    enrich = Mock(side_effect=fill)
    path = tmp_path / "2026-12-24.json"
    def run(*titles, preparing=False, featured=False):
        rows = [dict(item_key=t, title=t, featured=featured) for t in titles]
        enrich_with_cache([], [{"titles":rows}], path=path, ai_config={"key":"private-token"},
                          enrich=enrich, preparing=preparing)
        return rows
    run("旧", "失败", preparing=True)
    assert "private-token" not in path.read_text()
    rows = run("旧", "失败", "新", preparing=True)
    assert [t["title"] for t in enrich.call_args.args[1][0]["titles"]] == ["失败", "新"]
    assert rows[0]["ai_summary"] == "摘要"
    enrich.reset_mock()
    run("旧", "新")
    enrich.assert_not_called()
    run("旧", featured=True)
    enrich.assert_called_once()
