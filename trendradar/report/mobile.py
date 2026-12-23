"""自包含的手机早报。不把正文证据、签名链接或整份原始数据嵌入页面。"""
from dataclasses import dataclass
from datetime import datetime
from html import escape
from pathlib import Path
from urllib.parse import urlsplit
import re


@dataclass(frozen=True)
class MobileBriefing:
    date: str
    title: str
    description: str
    html: str

    def card(self, url: str, picture: str) -> dict:
        return {"msgtype": "news", "news": {"articles": [{
            "title": self.title, "description": self.description, "url": url, "picurl": picture,
        }]}}


def _link(url):
    try:
        parts = urlsplit(url)
        if parts.scheme in ("http", "https") and parts.hostname and not parts.username:
            return escape(url, quote=True)
    except ValueError:
        pass
    return ""


def _short(text, budget):
    text = " ".join(text.split())
    # 超长标题优先在完整分句后收尾。
    if len(text.encode()) > budget:
        for i in reversed([m.start() for m in re.finditer("[，；：。]", text)]):
            if 24 <= len(text[:i].encode()) <= budget:
                return text[:i]
    raw = text.encode()
    return text if len(raw) <= budget else raw[:budget-3].decode(errors="ignore").rstrip() + "…"


def _story(row, index):
    title = escape(row["title"])
    url = _link(row.get("url") or row.get("mobile_url") or "")
    if url:
        title = f'<a href="{url}" target="_blank" rel="noopener noreferrer">{title}<i>↗</i></a>'
    source = escape(row.get("source_name", ""))
    time = escape(row.get("time_display") or row.get("first_time", ""))
    summary = ""
    if row.get("ai_summary") and row.get("summary_basis") != "unavailable":
        label = "据来源摘要 · " if row.get("summary_basis") == "rss_summary" else ""
        body = re.sub(r"^(内容分析|来源摘要分析)：", "", row["ai_summary"])
        summary = f'<p>{label}{escape(body)}</p>'
    return (f'<article><small><b>{index:02}</b>{source}　{time}</small>'
            f'<h3>{title}</h3>{summary}</article>')


def make_briefing(cutoff: datetime, stats, rss, standalone=None, regions=None) -> MobileBriefing:
    regions = regions or {}
    groups = {}
    parts = list(stats if regions.get("HOTLIST", True) else [])
    if regions.get("RSS", True):
        parts.extend(rss or [])
    for group in sorted(parts, key=lambda x: x.get("briefing_order", 999)):
        if group.get("titles"):
            groups.setdefault(group["word"], []).extend(group["titles"])
    if regions.get("STANDALONE", True):
        for feeds in (standalone or {}).values():
            for feed in feeds:
                for item in feed["items"]:
                    groups.setdefault("独立订阅", []).append({"source_name": feed.get("name", ""), **item})

    # 热榜和 RSS 分开存储，展示时按真实选入顺序交错，避免 RSS 总在末尾。
    for name, items in groups.items():
        if name == "今日重点":
            items.sort(key=lambda item: item.get("briefing_rank", 0))
        else:
            items.sort(key=lambda item: (-item.get("relevance_score", 0), item.get("briefing_rank", 0)))
    rows = [item for group in groups.values() for item in group]
    sources = len({t["source_name"] for t in rows if t.get("source_name")})
    day = f'{cutoff.month}月{cutoff.day}日'
    weekday = "星期" + "一二三四五六日"[cutoff.weekday()]
    title = f'{day}早报 · {len(rows)} 条精选'
    leads = groups.get("今日重点") or rows
    description = "\n".join(f'{n}. {_short(t["title"], 80)}' for n,t in enumerate(leads[:5], 1))
    description += f'\n共 {len(groups)} 个板块 · 点击阅读全文 · 链接 7 天有效'
    menu, sections = [], []
    for n, (name, items) in enumerate(groups.items()):
        label = escape(name)
        menu.append(f'<a href="#s{n}">{label}</a>')
        stories = "".join(_story(item, i) for i, item in enumerate(items, 1))
        sections.append(f'<details id="s{n}" {"open" if not n else ""}>'
                        f'<summary>{label}<span>{len(items)} 条</span></summary>{stories}</details>')
    template = Path(__file__).with_name("mobile.html").read_text(encoding="utf-8")
    fields = dict(title=title, date=day, year=cutoff.year, weekday=weekday,
                  time=cutoff.strftime("%H:%M"), count=len(rows), sections=len(groups),
                  sources=sources, menu="".join(menu), content="".join(sections))
    html = re.sub(r"@@(\w+)@@", lambda m: str(fields[m[1]]), template)
    return MobileBriefing(cutoff.date().isoformat(), title, description, html)
