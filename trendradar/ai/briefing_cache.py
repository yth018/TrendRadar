"""同一截止日期内复用早报分析。缓存不含密钥、正文或通知状态。"""
import hashlib
import json


def enrich_with_cache(hot, rss, *, path, ai_config, enrich, preparing=False):
    cache = {}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("date") == path.stem and data.get("model") == ai_config.get("MODEL"):
            cache = data["results"]

    fields = ("ai_summary", "summary_basis", "analysis_url", "summary_evidence")
    pending = []

    def missing(groups):
        result = []
        for group in groups:
            titles = []
            for row in group["titles"]:
                identity = [row.get(k) for k in ("item_key", "title", "url", "summary", "featured")]
                key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
                if key in cache:
                    row.update({k: cache[key][k] for k in fields})
                    row["read_status"] = cache[key].get("read_status", "cached")
                else:
                    titles.append(row)
                    pending.append((key, row))
            if titles:
                result.append({**group, "titles": titles, "count": len(titles)})
        return result

    remaining_hot, remaining_rss = missing(hot), missing(rss)
    print(f"[早报] 需分析 {len(pending)} 条", flush=True)
    if pending:
        enrich(remaining_hot, remaining_rss, ai_config=ai_config)
    if preparing:
        for key, row in pending:
            if row.get("summary_basis") in ("article", "rss_summary", "discussion"):
                cache[key] = {k: row[k] for k in fields}
                cache[key]["read_status"] = row.get("read_status", "cached")
        path.parent.mkdir(parents=True, exist_ok=True)
        for old in path.parent.glob("????-??-??.json"):
            if old.stem < path.stem:
                old.unlink()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"date": path.stem, "model": ai_config.get("MODEL"), "results": cache}, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        print(f"[早报] 已缓存 {len(cache)} 条有效分析")
