"""LCY personal market snapshots. Never infer an execution from indicative data."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote
import math
import requests

TZ = ZoneInfo("Asia/Taipei")
TWSE = "https://mis.twse.com.tw/stock/api/getStockInfo.jsp"
CALENDAR = "https://www.twse.com.tw/zh/trading/holiday.html"
# TWSE published 116-year schedule; extraordinary closures still require notice.
HOLIDAYS_2027 = set(("01-01 02-02 02-03 02-04 02-05 02-06 02-07 02-08 02-09 02-10 "
                     "02-28 03-01 04-04 04-05 04-06 04-30 05-01 06-09 09-15 09-28 "
                     "10-10 10-11 10-25 12-24 12-25 12-31").split())
CODES = {"2330":"台積電","t00":"加權指數","2454":"聯發科","2317":"鴻海","2308":"台達電","3711":"日月光投控"}
GLOBAL = {"TSM":"台積電 ADR","^SOX":"費城半導體","^GSPC":"標普 500","^IXIC":"那斯達克","^DJI":"道瓊","TWD=X":"美元／新台幣"}

def positive(value):
    try:
        n = float(str(value).replace(",", ""))
        return n if math.isfinite(n) and n > 0 else None
    except (ValueError, TypeError):
        return None

def phase(now):
    local = now.astimezone(TZ)
    if local.weekday() >= 5 or (local.year == 2027 and local.strftime("%m-%d") in HOLIDAYS_2027):
        return "closed"
    if local.year != 2027:
        return "calendar_unverified"
    t = local.time()
    if t < time(8): return "before"
    if t < time(8,30): return "premarket"
    if t < time(9): return "indicative"
    if t < time(13,34): return "intraday"
    if t < time(14): return "await_close"
    return "after_close"

def parse_trade(row, now):
    code = row.get("c")
    if code not in CODES: return None
    price = positive(row.get("z"))
    prev = positive(row.get("y"))
    if not price: return None
    try:
        stamp = datetime.strptime(str(row["d"])+" "+str(row["t"]), "%Y%m%d %H:%M:%S").replace(tzinfo=TZ)
    except (KeyError, ValueError): return None
    local = now.astimezone(TZ)
    # No price before open or beyond cash regular-session delayed closing auction.
    if not time(9) <= stamp.time() <= time(13,34) or stamp > local + timedelta(seconds=30):
        return None
    if stamp.date() != local.date() or phase(local) not in ("intraday","await_close","after_close"):
        return None
    if phase(local) == "intraday" and (local-stamp).total_seconds() > 45*60:
        return None
    return {"code":code,"name":CODES[code],"price":price,"change":round(price-prev,4) if prev else None,
            "change_pct":round((price/prev-1)*100,4) if prev else None,
            "quote_at":stamp.isoformat(),"kind":"trade","source":"TWSE MIS 公開市況","source_url":"https://mis.twse.com.tw/"}

def parse_global(symbol, payload, now):
    result = payload["chart"]["result"][0]
    meta = result["meta"]
    price = positive(meta.get("regularMarketPrice"))
    stamp = datetime.fromtimestamp(int(meta["regularMarketTime"]), TZ)
    if not price or stamp > now.astimezone(TZ)+timedelta(minutes=1): raise ValueError("invalid quote")
    closes = result.get("indicators",{}).get("quote",[{}])[0].get("close",[])
    timestamps = result.get("timestamp",[])
    market_tz = ZoneInfo(meta.get("exchangeTimezoneName","America/New_York"))
    quote_day = stamp.astimezone(market_tz).date()
    preceding = [positive(c) for t,c in zip(timestamps,closes) if datetime.fromtimestamp(t,market_tz).date()<quote_day and positive(c)]
    prev = preceding[-1] if preceding else None
    return {"code":symbol,"name":GLOBAL[symbol],"price":price,"change":round(price-prev,4) if prev else None,
            "change_pct":round((price/prev-1)*100,4) if prev else None,"quote_at":stamp.isoformat(),
            "kind":"reference","source":"Yahoo Finance（可能延遲）","source_url":"https://finance.yahoo.com/quote/"+quote(symbol,safe="")+"/"}

def fetch_json(url, **kwargs):
    r = requests.get(url,timeout=(5,9),headers={"User-Agent":"Mozilla/5.0","Accept":"application/json"},**kwargs)
    r.raise_for_status()
    return r.json()

def retry_fetch(fn):
    try: return fn()
    except (requests.RequestException,ValueError,KeyError,IndexError,TypeError):
        return fn()

def parse_futures(rows, now):
    candidates = []
    for r in rows:
        if r.get("Contract") != "TX": continue
        month = str(r.get("ContractMonth(Week)", ""))
        if len(month)!=6 or not month.isdigit(): continue
        day = datetime.strptime(str(r["Date"]),"%Y%m%d").date().isoformat()
        value = positive(r.get("Last"))
        if not value or day > (now+timedelta(days=7)).date().isoformat(): continue
        session = str(r.get("TradingSession",""))
        candidates.append((day,session,month,value))
    if not candidates: raise ValueError("no valid TX monthly contract")
    day = max(c[0] for c in candidates)
    same = [c for c in candidates if c[0]==day]
    # nearest month; retain day/night rows separately rather than guessing session order
    month = min(c[2] for c in same)
    return [{"code":"TX-"+session,"name":"台指期 "+session+" "+month,"price":value,
             "trade_date":day,"kind":"daily_reference","source":"TAIFEX 每日交易行情",
             "source_url":"https://www.taifex.com.tw/cht/3/futDailyMarketReport"}
            for day,session,m,value in same if m==month]

def collect(market, now=None, fetch=fetch_json):
    now = (now or datetime.now(TZ)).astimezone(TZ)
    p = phase(now)
    today = now.date().isoformat()
    live = {"phase":p,"session_date":today,"checked_at":now.isoformat(),"calendar_source":CALENDAR,
            "calendar_verified":now.year==2027,"quotes":[],"missing":list(CODES),"note":"",
            "close_confirmed":p=="after_close" and market.get("date")==today and market.get("index",{}).get("date")==today}
    # Only fetch matched trades during/after cash session. No ambiguous trial price.
    if p in ("intraday","await_close","after_close"):
        try:
            payload = retry_fetch(lambda:fetch(TWSE,params={"ex_ch":"|".join("tse_"+c+".tw" for c in CODES),"json":"1","delay":"0","_":int(now.timestamp()*1000)}))
            rows = payload.get("msgArray",[])
            found = {}
            for row in rows:
                item = parse_trade(row,now)
                if item and (item["code"] not in found or item["quote_at"]>found[item["code"]]["quote_at"]):
                    found[item["code"]]=item
            live["quotes"] = [found[c] for c in CODES if c in found]
            live["missing"] = [c for c in CODES if c not in found]
            if live["missing"]: live["note"]="部分成交行情無當日有效報價；請查閱正式收盤區或官方行情。"
        except Exception:
            live["note"]="官方市況連線失敗；未以舊資料冒充當日行情。"
    elif p=="indicative":
        live["note"]="試撮非成交；免費來源未有可驗證試撮欄位，請開啟證交所試撮行情。"
    else:
        live["note"]="尚未開盤或休市；盤前參考及最近正式收盤另列。"
    old = {q["code"]:q for q in market.get("global",{}).get("quotes",[]) if isinstance(q,dict) and "code" in q}
    def one(symbol):
        try:
            return parse_global(symbol,retry_fetch(lambda:fetch("https://query1.finance.yahoo.com/v8/finance/chart/"+quote(symbol,safe=""),params={"range":"5d","interval":"1d"})),now)
        except Exception:
            if symbol in old: return dict(old[symbol],kind="cached_reference")
            return {"code":symbol,"name":GLOBAL[symbol],"kind":"unavailable"}
    with ThreadPoolExecutor(max_workers=7) as pool:
        pending=pool.submit(lambda:retry_fetch(lambda:fetch("https://openapi.taifex.com.tw/v1/DailyMarketReportFut")))
        references=list(pool.map(one,GLOBAL))
        try:
            references.extend(parse_futures(pending.result(),now))
        except Exception:
            references.extend(dict(q,kind="cached_reference") for c,q in old.items() if c.startswith("TX-"))
            if not any(q["code"].startswith("TX-") for q in references):
                references.append({"code":"TX","name":"台指期（盤後參考）","kind":"unavailable"})
    return live,{"checked_at":now.isoformat(),"quotes":references,"futures_url":"https://mis.taifex.com.tw/futures/","futures_note":"官方每日行情為盤前參考，非即時期貨報價；交易日期為量歸屬日。"}
