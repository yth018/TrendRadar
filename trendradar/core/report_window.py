"""跨日早报的数据选择；沿用日库、AI 筛选及报告数据结构。"""

import copy
import hashlib
import json
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unicodedata import normalize

from trendradar.ai.filter_pipeline import AIFilterPipeline


def item_key(item):
    """跨来源 URL 去重；缺少 URL 时按标题去重。"""
    value = item.get("url") or "title:" + item.get("title", "").strip()
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def window_bounds(now, settings):
    hour, minute = map(int, settings.get("cutoff", "08:00").split(":"))
    end = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    start = (end - timedelta(days=1)).replace(hour=0, minute=0)
    return start, end


def _timestamp(value, day, tz, assume_utc=False):
    if not value:
        return None
    try:
        if len(value) <= 5:
            value = day + "T" + value.replace("-", ":")
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            # RSS dates without an offset came from feedparser's UTC struct_time.
            # Treat them as UTC so legacy rows stay aligned with the local window.
            source_tz = timezone.utc if assume_utc else tz
            parsed = (source_tz.localize(parsed) if hasattr(source_tz, "localize")
                      else parsed.replace(tzinfo=source_tz))
        return parsed.astimezone(tz)
    except (ValueError, TypeError):
        return None


def select_window_items(storage, now, settings, sent_keys=()):
    """读取保留的七天日库，避免跨日重复上榜被误判为新增。"""
    start, end = window_bounds(now, settings)
    first_seen = {}
    candidates = {}
    for offset in range(6, -1, -1):
        day = (now - timedelta(days=offset)).strftime("%Y-%m-%d")
        for kind, data in (("hotlist", storage.get_today_all_data(day)),
                           ("rss", storage.get_rss_data(day))):
            if not data:
                continue
            for source_id, items in data.items.items():
                for item in items:
                    row = {"title": item.title, "url": item.url, "source_id": source_id,
                           "source_type": kind, "summary": getattr(item, "summary", ""),
                           "source_name": data.id_to_name.get(source_id, source_id),
                           "ranks": getattr(item, "ranks", []), "rank": getattr(item, "rank", 0)}
                    key = item_key(row)
                    observed = _timestamp(item.first_time or item.crawl_time, day, now.tzinfo)
                    if observed is None:
                        continue
                    first_seen[key] = min(first_seen.get(key, observed), observed)
                    published = _timestamp(
                        getattr(item, "published_at", ""), day, now.tzinfo, assume_utc=True
                    )
                    stamp = published if kind == "rss" and published else first_seen[key]
                    basis = "发布时间" if kind == "rss" and published else "首次采集"
                    if start <= stamp <= end and key not in sent_keys:
                        row.update(key=key, timestamp=stamp, time_basis=basis)
                        lookup = (kind, source_id, item.url or item.title)
                        # Prefer a source summary when the same RSS entry appears on both days.
                        if lookup not in candidates or row["summary"]:
                            candidates[lookup] = row
    return candidates


def build_window_stats(ctx, now, settings, interests_file=None, sent_keys=()):
    """复用原有兴趣、分类提示词、分数门槛、标签排序及日库分类缓存。"""
    start, end = window_bounds(now, settings)
    storage = ctx.get_storage_manager()
    candidates = select_window_items(storage, now, settings, sent_keys)
    platforms = {p["id"] for p in ctx.config.get("PLATFORMS", [])}
    feeds = {f["id"] for f in ctx.config.get("RSS", {}).get("FEEDS", []) if f.get("enabled", True)}
    candidates = {k: v for k, v in candidates.items()
                  if (k[0] == "hotlist" and k[1] in platforms and ctx.config.get("ENABLE_CRAWLER", True))
                  or (k[0] == "rss" and k[1] in feeds and ctx.config.get("RSS", {}).get("ENABLED", False))}
    config = copy.deepcopy(ctx.config)
    # 精确窗口代替 RSS 滚动 N 天过滤，避免遗漏昨日 00:00—08:00。
    config.setdefault("RSS", {}).setdefault("FRESHNESS_FILTER", {})["ENABLED"] = False
    pipeline = AIFilterPipeline(config, storage, ctx.get_time)
    groups = {}
    seen = set()
    for day in (start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")):
        result = pipeline.run(interests_file, date=day)
        if not result or not result.success:
            raise RuntimeError("早报 AI 筛选未完成，保留数据等待下次运行")
        for tag in result.tags:
            selected = []
            for item in tag["items"]:
                lookup = (item.get("source_type", "hotlist"), item["source_id"],
                          item.get("url") or item["title"])
                source = candidates.get(lookup)
                if not source or source["key"] in seen:
                    continue
                if item.get("relevance_score", 0) < config.get("AI_FILTER", {}).get("MIN_SCORE", 0):
                    continue
                seen.add(source["key"])
                source["relevance_score"] = item.get("relevance_score", 0)
                selected.append(item)
            tag["items"] = selected
            tag["count"] = len(selected)
        hotlist, rss, _ = pipeline.convert_to_report_data(result, mode="daily")
        for kind, stats in (("hotlist", hotlist), ("rss", rss)):
            for group in stats:
                key = (kind, group["word"])
                target = groups.setdefault(key, {**group, "titles": [], "count": 0})
                for title in group["titles"]:
                    source = candidates[(kind, title["source_id"], title.get("url") or title["title"])]
                    title["relevance_score"] = source["relevance_score"]
                    title["window_timestamp"] = source["timestamp"].isoformat()
                    title["summary"] = source["summary"]
                    title["item_key"] = source["key"]
                    title["time_display"] = source["time_basis"] + " " + source["timestamp"].strftime("%m-%d %H:%M")
                    target["titles"].append(title)
                target["count"] = len(target["titles"])
    hotlist = [g for (kind, _), g in groups.items() if kind == "hotlist"]
    rss = [g for (kind, _), g in groups.items() if kind == "rss"]
    priority = config.get("FILTER", {}).get("PRIORITY_SORT_ENABLED", False)
    for stats in (hotlist, rss):
        stats.sort(key=lambda g: (g.get("position", 9999), -g["count"]) if priority
                   else (-g["count"], g.get("position", 9999)))
    return hotlist, rss


# 主题编号来自 ai_interests.txt。今日重点独占名额，不在普通板块重复。
GAMES = "游戏与电竞"
# 精简版的板块名额，同时定义两版共用的主题归属。
SECTIONS = {
    "金融市场与宏观经济": (6, (9,)),
    "银行业与财富管理": (4, (16,)),
    "国际局势与国内政策": (5, (8, 15)),
    "AI与科技互联网": (7, (1, 2, 7)),
    "芯片、算力与前沿科技": (4, (3, 4, 11, 12)),
    "汽车、机器人与新能源": (4, (5, 6, 10)),
    "消费、商业与社会热点": (4, (13, 14)),
    GAMES: (4, (17,)),
}
FEATURED = "今日重点"
COMPACT_TOTAL = 5 + sum(quota for quota, _ in SECTIONS.values())
WEB_TARGETS = {
    "金融市场与宏观经济": 12, "银行业与财富管理": 10,
    "国际局势与国内政策": 8, "AI与科技互联网": 12,
    "芯片、算力与前沿科技": 8, "汽车、机器人与新能源": 6,
    "消费、商业与社会热点": 5, GAMES: 8,
}
DEFAULT_TOTAL = 80


def _normalized_title(title):
    text = normalize("NFKC", title).casefold()
    # 避免把 1.5% 和 15%、正负收益等不同数据归成同一条。
    text = re.sub(r"(?<=\d)\.(?=\d)", "点", text)
    text = re.sub(r"[-−](?=\d)", "负", text)
    return re.sub(r"[\W_]+", "", text)


def _event_signature(title):
    # 只合并长标题的近乎逐字转载，保留数字、涨跌方向和否定词不同的后续报道。
    if len(title) < 16:
        return None
    facts = tuple(re.findall(r"\d+|负|增长|下降|上涨|下跌|上调|下调|增|减|涨|跌|不|未|否认|辟谣", title))
    return facts, frozenset(title[i:i+3] for i in range(len(title) - 2))


def limit_briefing(hotlist, rss, standalone, total_limit=DEFAULT_TOTAL, source_limit=16):
    """按板块分配名额，跨来源轮选，剩余位置用于补充其他有内容的板块。"""
    if total_limit < 1 or source_limit < 1:
        raise ValueError("早报总条数与单来源上限必须为正数")
    sections = {topic: name for name, (_, topics) in SECTIONS.items() for topic in topics}
    pool = []
    for kind, groups in enumerate((hotlist, rss)):
        for group in groups:
            topic = group.get("position", group["word"])
            section = sections.get(topic, group["word"])
            for item in group["titles"]:
                title = _normalized_title(item["title"])
                source = item.get("source_id") or item.get("source_name", "")
                pool.append((kind, topic, section, source, title, item))

    # 同一媒体的不同频道共用来源上限。
    def publisher(source):
        return source.split("-", 1)[0] if source.startswith(("cns-", "bbc-")) else source

    counts, topics, sources = Counter(), Counter(), Counter()
    chosen, seen, keys = [], set(), set()

    signatures = {title: _event_signature(title) for _, _, _, _, title, _ in pool}
    for groups in (standalone or {}).values():
        for group in groups:
            for item in group["items"]:
                title = _normalized_title(item["title"])
                signatures[title] = _event_signature(title)
    duplicates = set()
    cap = min(source_limit, 11) if total_limit > COMPACT_TOTAL else source_limit

    def available(source, title, item):
        return (title not in seen and title not in duplicates and item["item_key"] not in keys
                and sources[publisher(source)] < cap)

    def record(source, title, item):
        seen.add(title)
        keys.add(item["item_key"])
        sources[publisher(source)] += 1
        signature = signatures.get(title)
        if signature:
            facts, grams = signature
            for other, candidate in signatures.items():
                if candidate and facts == candidate[0]:
                    other_grams = candidate[1]
                    if len(grams & other_grams) >= .8 * max(len(grams), len(other_grams)):
                        duplicates.add(other)

    def score(row):
        _, _, _, _, _, item = row
        # 同分时优先榜位靠前、时间较新的条目。RSS 无榜位时按中性值处理。
        rank = min(item.get("ranks") or [10])
        return (item.get("relevance_score", 0), -rank, item.get("window_timestamp", ""))

    def take(row, heading):
        kind, topic, section, source, title, item = row
        record(source, title, item)
        counts[heading] += 1
        topics[topic] += 1
        chosen.append((kind, heading, dict(item, featured=heading == FEATURED,
                                           topic_id=topic, section=section, briefing_rank=len(chosen) + 1)))

    # 重点先覆盖不同领域，再按相关度补足五条。
    featured_sections = set()
    while len(chosen) < min(5, total_limit):
        options = [r for r in pool if available(*r[3:])]
        # 游戏候选较少时留给专栏，避免唯一一条进入重点后专栏消失。
        if len({r[4] for r in options if r[2] == GAMES}) <= SECTIONS[GAMES][0]:
            options = [r for r in options if r[2] != GAMES]
        if not options:
            break
        best = max(options, key=lambda r: (r[2] not in featured_sections,
                                            sources[publisher(r[3])] == 0, score(r)))
        take(best, FEATURED)
        featured_sections.add(best[2])

    # 优先覆盖尚未出现的细分主题；同等条件优先较少出现的来源。
    order = list(dict.fromkeys([*SECTIONS, *(r[2] for r in pool)]))
    # 先锁定飞书精简版，再扩充网页。两版共享同一批正文、摘要及去重结果。
    def fill(targets, ceiling):
        while len(chosen) < min(ceiling, total_limit):
            before = len(chosen)
            for section in order:
                if len(chosen) >= min(ceiling, total_limit):
                    break
                if targets and counts[section] >= targets.get(section, 1):
                    continue
                options = [r for r in pool if r[2] == section and available(*r[3:])]
                if options:
                    best = max(options, key=lambda r: (-topics[r[1]], -sources[publisher(r[3])], score(r)))
                    take(best, section)
            if len(chosen) == before:
                break

    fill({name: quota for name, (quota, _) in SECTIONS.items()}, COMPACT_TOTAL)
    fill(None, COMPACT_TOTAL)
    cap = source_limit
    fill(WEB_TARGETS, total_limit)
    # 达标后的浮动名额及缺额按相关度、榜位和发布时间分配。
    while len(chosen) < total_limit:
        best = max((r for r in pool if available(*r[3:])), key=score, default=None)
        if best is None:
            break
        take(best, best[2])

    # 未经兴趣筛选的独立订阅只补空位，不挤占已经入选的主题。
    extra = {}
    slots = min(2, total_limit - len(chosen))
    for kind, groups in (standalone or {}).items():
        for group in groups:
            accepted = []
            for item in group["items"]:
                source = item.get("source_id") or group.get("id", "")
                title = _normalized_title(item["title"])
                if slots and available(source, title, item):
                    record(source, title, item)
                    accepted.append(dict(item, briefing_rank=len(keys)))
                    slots -= 1
            if accepted:
                extra.setdefault(kind, []).append({**group, "items": accepted})

    result = ([], [])
    for position, heading in enumerate([FEATURED, *order]):
        for kind in (0, 1):
            titles = [t for k, h, t in chosen if k == kind and h == heading]
            if titles:
                result[kind].append({"word": heading, "position": position, "briefing_order": position,
                                     "titles": titles, "count": len(titles)})
    print(f"[早报] 候选 {len(pool)} 条，选入 {len(keys)} 条，主题 {len(topics)} 个，来源 {len(sources)} 个")
    return result[0], result[1], extra or None


def build_window_standalone(ctx, now, settings, excluded_keys):
    """保留原独立源配置与条数上限，但同样受时间窗口和已发去重约束。"""
    display = ctx.config.get("DISPLAY", {})
    if not display.get("REGIONS", {}).get("STANDALONE", False):
        return None
    settings_sa = display.get("STANDALONE", {})
    sources = {"hotlist": settings_sa.get("PLATFORMS", []),
               "rss": settings_sa.get("RSS_FEEDS", [])}
    candidates = select_window_items(ctx.get_storage_manager(), now, settings, excluded_keys)
    result = {"platforms": [], "rss_feeds": []}
    seen = set(excluded_keys)
    for kind, target in (("hotlist", "platforms"), ("rss", "rss_feeds")):
        for source_id in sources[kind]:
            rows = [r for r in candidates.values() if r["source_type"] == kind and r["source_id"] == source_id]
            rows.sort(key=lambda r: r["timestamp"], reverse=True)
            limit = settings_sa.get("MAX_ITEMS", 20)
            items = []
            for row in rows:
                if row["key"] in seen:
                    continue
                seen.add(row["key"])
                stamp = row["timestamp"].isoformat()
                item = {k: v for k, v in row.items() if k not in {"timestamp", "key"}}
                items.append({**item, "item_key": row["key"], "published_at": stamp,
                              "first_time": row["timestamp"].strftime("%H:%M"), "count": 1})
                if limit > 0 and len(items) >= limit:
                    break
            if items:
                result[target].append({"id": source_id, "name": rows[0]["source_name"], "items": items})
    return result if any(result.values()) else None


def read_sent_keys(directory):
    """发送中/结果不明也不自动重发，交由人工核实后处理。"""
    keys = set()
    for path in Path(directory).glob("*.json"):
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("status") in {"attempted", "sent", "uncertain"}:
            keys.update(record.get("item_keys", []))
    return keys


def write_delivery_record(path, status, keys):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps({"status": status, "item_keys": sorted(keys)}, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)
