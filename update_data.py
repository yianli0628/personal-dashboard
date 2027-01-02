import copy
import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from market_quotes import collect, phase
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

DATA_PATH = Path("data.json")
NOW = datetime.now(timezone.utc)
NOW_ISO = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
S = requests.Session()
retry = Retry(total=3, connect=3, read=3, backoff_factor=0.8, status_forcelist=(429, 500, 502, 503, 504), allowed_methods=frozenset(["GET"]))
S.mount("https://", HTTPAdapter(max_retries=retry))
S.headers.update({"User-Agent": "LCY-financial-dashboard/2.0 (+GitHub Actions)"})

def get_json(url):
    response = S.get(url, timeout=25)
    response.raise_for_status()
    payload = response.json()
    if isinstance(payload, dict) and payload.get("chart", {}).get("error"):
        raise ValueError(str(payload["chart"]["error"]))
    return payload

def num(value):
    if value is None:
        return None
    try:
        result = float(str(value).replace(",", "").replace("+", "").strip())
        return result if result == result and abs(result) != float("inf") else None
    except (TypeError, ValueError):
        return None

def first(row, keys):
    for key in keys:
        if key in row and row[key] not in ("", None, "--", "---"):
            return row[key]
    return None

def parse_twse_date(value):
    text = str(value or "").strip()
    if re.fullmatch(r"\d{7}", text):
        return f"{int(text[:3]) + 1911:04d}-{text[3:5]}-{text[5:7]}"
    if re.fullmatch(r"\d{8}", text):
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    return text

def valid_ohlc(point):
    try:
        o, h, l, c = (float(point[k]) for k in ("open", "high", "low", "close"))
        return all(v > 0 for v in (o, h, l, c)) and l <= min(o, c) <= max(o, c) <= h
    except (KeyError, TypeError, ValueError):
        return False

def valid_history(history):
    if not isinstance(history, dict):
        return False
    for entry in history.values():
        points = entry.get("data", []) if isinstance(entry, dict) else []
        if len(points) < 5 or any(not valid_ohlc(p) for p in points):
            return False
        dates = [p.get("date", "") for p in points]
        if dates != sorted(dates) or len(dates) != len(set(dates)):
            return False
    return True

TRUSTED_NEWS_SOURCES = (
    "reuters", "路透", "bbc", "美聯社", "associated press", "ap news",
    "afp", "法新社", "al jazeera", "半島電視台", "the guardian",
    "衛報", "dw", "德國之聲", "nhk", "日本放送協會"
)

def title_similarity(a, b):
    # Character bigrams work for both Chinese and English headlines and help
    # suppress syndicated rewrites of the same event without external packages.
    def grams(value):
        normalized = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", value.lower())
        if len(normalized) < 2:
            return {normalized} if normalized else set()
        return {normalized[i:i + 2] for i in range(len(normalized) - 1)}
    left, right = grams(a), grams(b)
    return len(left & right) / len(left | right) if left and right else 0.0

def source_priority(source):
    normalized = source.casefold()
    return 0 if any(name in normalized for name in TRUSTED_NEWS_SOURCES) else 1

def parse_rss(url, limit=5, required_any=None, excluded_any=None, source_label="Google News"):
    response = S.get(url, timeout=25)
    response.raise_for_status()
    root = ET.fromstring(response.content)
    candidates = []
    exact_seen = set()
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        raw_date = (item.findtext("pubDate") or "").strip()
        source_node = item.find("source")
        source = (source_node.text or "").strip() if source_node is not None else source_label
        if not title or not link or not link.startswith("https://"):
            continue
        if required_any and not any(term.casefold() in title.casefold() for term in required_any):
            continue
        if excluded_any and any(term.casefold() in title.casefold() for term in excluded_any):
            continue
        clean = re.sub(r"\s+[-–—|]\s+[^-–—|]{2,50}$", "", title).strip()
        key = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", clean.lower())
        if not key or key in exact_seen:
            continue
        try:
            published_dt = parsedate_to_datetime(raw_date)
            if published_dt.tzinfo is None:
                published_dt = published_dt.replace(tzinfo=timezone.utc)
            published_dt = published_dt.astimezone(timezone.utc)
            published = published_dt.strftime("%Y-%m-%d %H:%M UTC")
            published_sort = published_dt.timestamp()
        except (TypeError, ValueError, OverflowError):
            published = raw_date or "時間未提供"
            published_sort = 0
        exact_seen.add(key)
        candidates.append({
            "title": title, "link": link, "source": source,
            "published": published, "_published_sort": published_sort,
            "_source_priority": source_priority(source)
        })
    candidates.sort(key=lambda item: (item["_source_priority"], -item["_published_sort"]))
    deduplicated = []
    for candidate in candidates:
        clean_title = re.sub(r"\s+[-–—|]\s+[^-–—|]{2,50}$", "", candidate["title"]).strip()
        if any(title_similarity(clean_title, prior) >= 0.72 for
               prior in [x["_clean_title"] for x in deduplicated]):
            continue
        candidate["_clean_title"] = clean_title
        deduplicated.append(candidate)
        if len(deduplicated) >= limit:
            break
    for item in deduplicated:
        item.pop("_published_sort", None)
        item.pop("_source_priority", None)
        item.pop("_clean_title", None)
    return deduplicated

def keep_or_update(old, key, value, updated_at_key, errors):
    if value is not None:
        old[key] = value
        old[updated_at_key] = NOW_ISO
    else:
        errors.append(key + " 更新失敗，保留上一版有效資料")
    return old

try:
    previous = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    if not isinstance(previous, dict):
        previous = {}
except (OSError, json.JSONDecodeError):
    previous = {}

# Start from the last known-good document. A failed provider must never erase
# another provider's valid data or the separately maintained AI summaries.
data = copy.deepcopy(previous)
data.setdefault("market", {})
data.setdefault("gold", {})
data.setdefault("news", {})
data["schema_version"] = 2
errors = []
success = []

# TWSE listed-stock daily snapshot.
twse_rows = None
try:
    candidate_rows = get_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL")
    if not isinstance(candidate_rows, list) or not candidate_rows:
        raise ValueError("TWSE returned an empty or invalid list")
    twse_rows = candidate_rows
    def find_stock(code):
        return next((row for row in twse_rows if str(first(row, ["Code", "股票代號", "證券代號"])) == code), None)
    stock_row = find_stock("2330")
    if not stock_row:
        raise ValueError("TWSE response does not contain 2330")
    close = num(first(stock_row, ["ClosingPrice", "收盤價"]))
    change = num(first(stock_row, ["Change", "漲跌價差"]))
    market_date = parse_twse_date(first(stock_row, ["Date", "資料日期"]))
    if close is None or close <= 0 or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", market_date):
        raise ValueError("invalid 2330 close/date")
    if market_date > NOW.astimezone(ZoneInfo("Asia/Taipei")).date().isoformat() or (market_date == NOW.astimezone(ZoneInfo("Asia/Taipei")).date().isoformat() and phase(NOW) != "after_close"):
        raise ValueError("daily close not yet confirmed")
    data["market"]["stock"] = {"close": close, "change": change, "name": first(stock_row, ["Name", "證券名稱"]) or "台積電"}
    data["market"]["date"] = market_date
    data["market"]["updated_at"] = NOW_ISO
    watch_codes = {"2454": "聯發科", "2317": "鴻海", "2308": "台達電", "3711": "日月光投控"}
    watch = []
    for code, name in watch_codes.items():
        row = find_stock(code)
        if row:
            price = num(first(row, ["ClosingPrice", "收盤價"]))
            if price is not None and price > 0:
                watch.append({"code": code, "name": name, "close": price, "change": num(first(row, ["Change", "漲跌價差"]))})
    if watch:
        data["market"]["watchlist"] = watch
    success.append("TWSE daily prices")
except Exception as exc:
    errors.append("TWSE daily prices: " + str(exc))

# Up-to-12-month OHLC history. TWSE public endpoint limits available history; retain valid source data.
taipei_now = NOW.astimezone(ZoneInfo("Asia/Taipei"))
months = []
for offset in range(12, -1, -1):
    year, month = taipei_now.year, taipei_now.month - offset
    if month <= 0:
        year, month = year - 1, month + 12
    months.append(f"{year}{month:02d}01")
history_codes = {"2330": "台積電", "2454": "聯發科", "2317": "鴻海", "2308": "台達電", "3711": "日月光投控"}
old_history = data["market"].get("history", {})
new_history = {}
for code, name in history_codes.items():
    old_entry = old_history.get(code, {})
    is_valid = valid_history({code:old_entry})
    target = data["market"].get("date")
    if is_valid and target and old_entry["data"][-1]["date"] == target:
        new_history[code] = old_entry
        continue
    points_by_date = {p["date"]:p for p in old_entry.get("data", [])} if is_valid else {}
    fetch_months = months[-2:] if is_valid else months
    try:
        for month_date in fetch_months:
            url = f"https://www.twse.com.tw/exchangeReport/STOCK_DAY?response=json&date={month_date}&stockNo={code}"
            payload = get_json(url)
            if payload.get("stat") != "OK":
                continue
            for row in payload.get("data", []):
                if len(row) < 7:
                    continue
                match = re.fullmatch(r"(\d{2,3})/(\d{1,2})/(\d{1,2})", str(row[0]).strip())
                if not match:
                    continue
                day = f"{int(match.group(1)) + 1911:04d}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"
                values = [num(row[i]) for i in (3, 4, 5, 6)]
                volume = num(row[1]) if len(row) > 1 else None
                if all(v is not None for v in values):
                    point = {"date": day, "open": values[0], "high": values[1], "low": values[2], "close": values[3]}
                    if volume is not None and volume >= 0:
                        point["volume"] = volume
                    if valid_ohlc(point) and (not target or day <= target):
                        points_by_date[day] = point
            time.sleep(0.2)
        points = sorted((p for p in points_by_date.values() if p["date"] >= months[0][:4]+"-"+months[0][4:6]+"-01" and (not target or p["date"] <= target)), key=lambda p: p["date"])
        if len(points) >= 5:
            new_history[code] = {"name": name, "data": points}
        elif code in old_history and valid_history({code: old_history[code]}):
            new_history[code] = old_history[code]
            errors.append(f"{code} OHLC 不足，保留舊資料")
        else:
            errors.append(f"{code} OHLC 資料不足")
    except Exception as exc:
        if code in old_history and valid_history({code: old_history[code]}):
            new_history[code] = old_history[code]
        errors.append(f"{code} OHLC: {exc}")
if new_history:
    data["market"]["history"] = new_history
    if new_history != old_history:
        data["market"]["history_updated_at"] = NOW_ISO
    success.append("TWSE OHLC history")

# Dated official daily index report, separate from cash intraday.
try:
    target = data["market"].get("date")
    if not target:
        raise ValueError("stock session date missing")
    payload = get_json("https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?response=json&date="+target.replace("-",""))
    rows = payload.get("data", [])
    row = next((r for r in rows if len(r)>=6 and parse_twse_date(str(r[0]).replace("/",""))==target),None)
    if row is None: raise ValueError("dated index row unavailable")
    close, change = num(row[4]),num(row[5])
    if close is None or close < 5000: raise ValueError("invalid index close")
    data["market"]["index"] = {"close":close,"change":change,"date":target}
    data["market"]["index_updated_at"] = NOW_ISO
    success.append("TWSE weighted index")
except Exception as exc:
    errors.append("TWSE weighted index: "+str(exc))

# Gold spot and FX are independent inputs: preserve each last-good value if one fails.
gold = data["gold"]
try:
    g = get_json("https://api.gold-api.com/price/XAU")
    price = num(g.get("price"))
    if price is None or not 100 <= price <= 20000:
        raise ValueError("implausible spot gold price")
    gold["usd_oz"] = price
    gold["updated_at"] = g.get("updatedAt") or NOW_ISO
    success.append("gold spot")
except Exception as exc:
    errors.append("gold spot: " + str(exc))
try:
    fx = get_json("https://open.er-api.com/v6/latest/USD")
    rate = num(fx.get("rates", {}).get("TWD"))
    if rate is None or not 10 <= rate <= 100:
        raise ValueError("implausible USD/TWD rate")
    gold["usd_twd"] = rate
    gold["fx_updated_at"] = fx.get("time_last_update_utc", NOW_ISO)
    gold["fx_next_update_at"] = fx.get("time_next_update_utc", "")
    gold["fx_provider"] = fx.get("provider", "ExchangeRate-API")
    success.append("USD/TWD FX")
except Exception as exc:
    errors.append("USD/TWD FX: " + str(exc))
if num(gold.get("usd_oz")) and num(gold.get("usd_twd")):
    gold["twd_g"] = num(gold["usd_oz"]) * num(gold["usd_twd"]) / 31.1034768
data["gold"] = gold

# COMEX futures history is deliberately separate from spot.
try:
    hist = get_json("https://query1.finance.yahoo.com/v8/finance/chart/GC=F?range=3mo&interval=1d")
    results = hist.get("chart", {}).get("result") or []
    if not results:
        raise ValueError("Yahoo chart returned no result")
    result = results[0]
    closes = (result.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
    stamps = result.get("timestamp") or []
    series = [{"date": datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%d"), "price": round(float(value), 2)}
              for stamp, value in zip(stamps, closes) if value is not None and float(value) > 0]
    if len(series) < 5:
        raise ValueError("insufficient futures history")
    gold["history"] = series
    gold["history_label"] = "COMEX 黃金期貨近 3 個月（非現貨）"
    gold["history_updated_at"] = NOW_ISO
    success.append("COMEX futures history")
except Exception as exc:
    errors.append("COMEX futures history: " + str(exc))
data["gold"] = gold

# News is sorted by publication time, newest first. Keep previous items on feed failure.
feeds = {
    "world": {
        "url": "https://news.google.com/rss/search?q=%E5%9C%8B%E9%9A%9B+OR+%E7%BE%8E%E5%9C%8B+OR+%E6%AD%90%E6%B4%B2+OR+%E4%B8%AD%E6%9D%B1+OR+%E6%97%A5%E6%9C%AC+OR+%E4%B8%AD%E5%9C%8B+OR+%E7%B6%93%E6%BF%9F+OR+%E8%83%BD%E6%BA%90&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
        "terms": ["國際", "美國", "中國", "歐洲", "中東", "日本", "經濟", "央行", "能源", "原油", "油價", "貿易", "制裁", "關稅", "外交", "地緣", "戰爭", "選舉", "晶片"],
        "exclude": ["轟炸古巴", "空襲古巴", "攻打古巴"],
        "fallbacks": [
            {"url": "https://feeds.bbci.co.uk/zhongwen/trad/rss.xml", "source": "BBC 中文"},
            {"url": "https://feeds.feedburner.com/rsscna/intworld", "source": "中央社國際"}
        ]
    },
    "taiwan": {
        "url": "https://news.google.com/rss/search?q=%E5%8F%B0%E7%81%A3+OR+%E5%8F%B0%E8%82%A1+OR+%E5%8F%B0%E7%81%A3%E7%B6%93%E6%BF%9F+OR+%E5%8F%B0%E7%81%A3%E7%94%A2%E6%A5%AD&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
        "terms": ["台灣", "台股", "台積電", "總統", "行政院", "立法院", "央行", "經濟部", "國發會", "新台幣", "台北", "台中", "高雄", "國內", "賴清德", "台美"],
        "fallbacks": [
            {"url": "https://feeds.feedburner.com/rsscna/politics", "source": "中央社政治"},
            {"url": "https://feeds.feedburner.com/rsscna/finance", "source": "中央社財經"}
        ]
    },
    "technology": {
        "url": "https://news.google.com/rss/search?q=AI+OR+%E5%8D%8A%E5%B0%8E%E9%AB%94+OR+NVIDIA+OR+%E5%8F%B0%E7%A9%8D%E9%9B%BB&hl=zh-TW&gl=TW&ceid=TW:zh-Hant",
        "terms": ["AI", "人工智慧", "半導體", "晶片", "輝達", "NVIDIA", "台積電", "AMD", "Intel", "Google", "Microsoft", "OpenAI", "機器人", "資安", "雲端", "資料中心", "光通訊", "科技"],
        "fallbacks": [
            {"url": "https://feeds.feedburner.com/rsscna/technology", "source": "中央社科技"}
        ]
    }
}
warnings = []
for category, feed in feeds.items():
    items = []
    primary_error = None
    used_sources = []
    try:
        items = parse_rss(feed["url"], required_any=feed["terms"],
                          excluded_any=feed.get("exclude"), source_label="Google News")
        if not items:
            raise ValueError("feed contained no usable items")
        used_sources.append("Google News RSS")
    except Exception as exc:
        primary_error = str(exc)

    if not items:
        fallback_items = []
        fallback_errors = []
        for fallback in feed.get("fallbacks", []):
            try:
                batch = parse_rss(fallback["url"], required_any=feed["terms"],
                                  excluded_any=feed.get("exclude"),
                                  source_label=fallback["source"])
                if batch:
                    fallback_items.extend(batch)
                    used_sources.append(fallback["source"])
            except Exception as exc:
                fallback_errors.append(f"{fallback['source']}: {exc}")

        fallback_items.sort(key=lambda item: item.get("published", ""), reverse=True)
        items = []
        for item in fallback_items:
            clean_title = re.sub(r"\s+[-–—|]\s+[^-–—|]{2,50}$", "", item["title"]).strip()
            if any(title_similarity(clean_title,
                                    re.sub(r"\s+[-–—|]\s+[^-–—|]{2,50}$", "", prior["title"]).strip()) >= 0.72
                   for prior in items):
                continue
            items.append(item)
            if len(items) >= 5:
                break

    if items:
        data["news"][category] = items
        data["news"][category + "_updated_at"] = NOW_ISO
        data["news"][category + "_status"] = {
            "checked_at": NOW_ISO,
            "updated_at": NOW_ISO,
            "source": "、".join(used_sources) or "新聞 RSS",
            "stale": False,
            "warning": ""
        }
        success.append(category + " news")
        if primary_error:
            warning = f"{category} news: Google News RSS unavailable ({primary_error}); fallback used"
            warnings.append(warning)
    else:
        failure = "Google News RSS: " + (primary_error or "no usable items")
        if fallback_errors:
            failure += "; fallback errors: " + " | ".join(fallback_errors)
        previous_time = data["news"].get(category + "_updated_at")
        previous_status = data["news"].get(category + "_status", {})
        data["news"][category + "_status"] = {
            "checked_at": NOW_ISO,
            "updated_at": previous_time,
            "source": previous_status.get("source", "上一版有效資料"),
            "stale": True,
            "warning": failure
        }
        errors.append(category + " news: " + failure + "；保留上一版有效資料")

if isinstance(previous.get("ai_summaries"), dict):
    data["ai_summaries"] = previous["ai_summaries"]

# Fetch time-sensitive quotes after slower daily/news sources; keep separate from formal close.
data["market"]["live"], data["market"]["global"] = collect(data["market"])
live = data["market"]["live"]
if live["phase"] == "intraday" and live["missing"]:
    errors.append("TWSE 盤中有效行情缺少：" + ", ".join(live["missing"]))
elif live["quotes"]:
    success.append("TWSE matched quotes")
if live["phase"] == "after_close" and data["market"].get("date") != live["session_date"]:
    errors.append("TWSE 當日正式收盤資料尚未確認")
if any(q["kind"] in ("unavailable","cached_reference") for q in data["market"]["global"]["quotes"]):
    errors.append("部分全球盤前參考來源未更新")
NOW_ISO = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
data["generated_at"] = NOW_ISO
data["status"] = ("資料更新完成" if not errors else "部分來源更新異常，已保留可用舊資料") + f"；成功 {len(success)} 項，異常 {len(errors)} 項"
data["source_health"] = {
    "checked_at": NOW_ISO,
    "successful": success,
    "warnings": errors + warnings
}

# Validate before atomic replacement. Never leave a truncated JSON file.
serialized = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
json.loads(serialized)
temp_path = DATA_PATH.with_suffix(".json.tmp")
temp_path.write_text(serialized + "\n", encoding="utf-8")
temp_path.replace(DATA_PATH)
print(json.dumps({"generated_at": NOW_ISO, "success": success, "warnings": errors}, ensure_ascii=False))
