import json, re, time, xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
import requests

S = requests.Session()
S.headers.update({"User-Agent":"personal-dashboard/1.0 (GitHub Actions)"})
def get_json(url):
    r=S.get(url,timeout=25); r.raise_for_status(); return r.json()
def num(v):
    if v is None: return None
    try: return float(str(v).replace(",","").replace("+","").strip())
    except: return None
def first(d, keys):
    for k in keys:
        if k in d and d[k] not in ("",None,"--"): return d[k]
    return None
def normalize_twse_date(value):
    s=str(value or "").strip()
    if len(s)==7 and s.isdigit():
        return f"{int(s[:3])+1911:04d}-{s[3:5]}-{s[5:7]}"
    return s or datetime.now(timezone.utc).strftime("%Y-%m-%d")
def parse_rss(url, limit=5, preferred_sources=None):
    try:
        response=S.get(url,timeout=25)
        response.raise_for_status()
        fetched_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        root=ET.fromstring(response.content)
        candidates=[]
        seen_titles=set()
        for item in root.findall(".//item"):
            title=item.findtext("title","").strip()
            link=item.findtext("link","").strip()
            pub=item.findtext("pubDate","").strip()
            source=item.find("source")
            src=(source.text or "").strip() if source is not None else "Google News"
            # Google News titles often append the publisher after a dash.
            clean=re.sub(r"\s+[-–—|]\s+[^-–—|]{2,50}$","",title).strip()
            key=re.sub(r"[^a-z0-9\u4e00-\u9fff]","",clean.lower())
            if not title or not link or not key or key in seen_titles:
                continue
            seen_titles.add(key)
            try: pub=parsedate_to_datetime(pub).astimezone(timezone.utc).strftime("%m-%d %H:%M UTC")
            except: pass
            candidates.append({"title":title,"link":link,"source":src,"published":pub})
        if preferred_sources:
            def source_rank(item):
                s=item["source"].lower()
                for rank,name in enumerate(preferred_sources):
                    if name.lower() in s: return rank
                return len(preferred_sources)
            candidates.sort(key=source_rank)
        return candidates[:limit], fetched_at
    except Exception as e:
        print("RSS error:",url,e); return [], None

# Preserve AI summaries published by the separate LCY AI summary task.
# The market/news refresh runs more frequently and must not erase those summaries.
existing_ai_summaries = {}
try:
    previous_data = json.loads(Path("data.json").read_text(encoding="utf-8"))
    candidate = previous_data.get("ai_summaries", {})
    if isinstance(candidate, dict):
        existing_ai_summaries = candidate
except (OSError, json.JSONDecodeError):
    pass

data={"generated_at":datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
      "status":"排程自動更新；台股休市時以最近交易日資料為準。",
      "market":{"watchlist":[]},"gold":{},"news":{}}

# TWSE official daily listed-stock data
rows=[]
try:
    rows=get_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL")
    stock=next((x for x in rows if str(first(x,["Code","股票代號","證券代號"]))=="2330"),None)
    if stock:
        data["market"]["stock"]={
          "close":num(first(stock,["ClosingPrice","收盤價"])),
          "change":num(first(stock,["Change","漲跌價差"])),
          "name":first(stock,["Name","證券名稱"]) or "台積電"}
        data["market"]["date"]=normalize_twse_date(first(stock,["Date","資料日期"]))
except Exception as e: print("TWSE stock error:",e)

# Additional Taiwan semiconductor / AI watchlist from the same official daily dataset
watch_codes=["2454","2317","2308","3711"]
watch_names={"2454":"聯發科","2317":"鴻海","2308":"台達電","3711":"日月光投控"}
for code in watch_codes:
    item=next((x for x in rows if str(first(x,["Code","股票代號","證券代號"]))==code),None)
    if item:
        data["market"]["watchlist"].append({"code":code,"name":watch_names[code],
          "close":num(first(item,["ClosingPrice","收盤價"])),
          "change":num(first(item,["Change","漲跌價差"]))})

# One-month daily OHLC history for the six tracked stocks.
# Fetch the current and previous calendar month to retain about 22 trading sessions.
from zoneinfo import ZoneInfo
taipei_now=datetime.now(timezone.utc).astimezone(ZoneInfo("Asia/Taipei"))
months=[]
for offset in (1,0):
    y=taipei_now.year; m=taipei_now.month-offset
    if m==0: y-=1; m=12
    months.append(f"{y}{m:02d}01")
history_codes=["2330","2454","2317","2308","3711"]
history_names={"2330":"台積電","2454":"聯發科","2317":"鴻海","2308":"台達電","3711":"日月光投控"}
old_history={}
try:
    old_history=(previous_data.get("market",{}).get("history") or {})
except Exception:
    pass
history={}
for code in history_codes:
    points_by_date={}
    try:
        for month_date in months:
            url=f"https://www.twse.com.tw/exchangeReport/STOCK_DAY?response=json&date={month_date}&stockNo={code}"
            response=S.get(url,timeout=25)
            response.raise_for_status()
            payload=response.json()
            if payload.get("stat")!="OK":
                continue
            for row in payload.get("data",[]):
                if len(row)<7: continue
                raw_date=str(row[0]).strip()
                match=re.match(r"^(\d{2,3})/(\d{1,2})/(\d{1,2})$",raw_date)
                if not match: continue
                year=int(match.group(1))+1911
                day=f"{year:04d}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"
                values=[num(row[i]) for i in (3,4,5,6)]
                if all(v is not None for v in values):
                    points_by_date[day]={"date":day,"open":values[0],"high":values[1],"low":values[2],"close":values[3]}
            time.sleep(0.25)
        points=sorted(points_by_date.values(),key=lambda x:x["date"])[-22:]
        if len(points)>=5:
            history[code]={"name":history_names[code],"data":points}
        elif code in old_history and len(old_history[code].get("data",[]))>=5:
            history[code]=old_history[code]
            print("Keeping previous valid history for",code)
        else:
            print("Insufficient historical rows for",code,len(points))
    except Exception as e:
        print("Historical OHLC error:",code,e)
        if code in old_history and len(old_history[code].get("data",[]))>=5:
            history[code]=old_history[code]
if history:
    data["market"]["history"]=history
elif old_history:
    data["market"]["history"]=old_history

# TWSE weighted index: use the documented field names, never positional numeric guessing.
try:
    payload=get_json("https://openapi.twse.com.tw/v1/exchangeReport/MI_INDEX")
    rows=payload if isinstance(payload,list) else []
    row=next((x for x in rows if str(x.get("指數","")).strip() in ("發行量加權股價指數","發行量加權股價指數(臺灣證券交易所)")),None)
    if row:
        close=num(row.get("收盤指數"))
        points=num(row.get("漲跌點數"))
        sign=str(row.get("漲跌","")).strip()
        change=(-points if sign=="-" else points if sign=="+" else None) if points is not None else None
        # Guard against malformed or mismatched index rows.
        if close is not None and close >= 5000:
            data["market"]["index"]={"close":close,"change":change}
        else:
            print("TWSE index row rejected as implausible:",row)
except Exception as e: print("TWSE index error:",e)

# Gold spot and USD/TWD exchange rate
try:
    g=get_json("https://api.gold-api.com/price/XAU")
    fx=get_json("https://open.er-api.com/v6/latest/USD")
    price=num(g.get("price")); rate=num(fx.get("rates",{}).get("TWD"))
    if price and rate:
        data["gold"]={"usd_oz":price,"usd_twd":rate,"twd_g":price*rate/31.1034768,
                      "updated_at":g.get("updatedAt",""),
                      "fx_updated_at":fx.get("time_last_update_utc",""),
                      "fx_next_update_at":fx.get("time_next_update_utc",""),
                      "fx_provider":fx.get("provider","ExchangeRate-API")}
except Exception as e: print("Gold/FX error:",e)

# 3-month historical COMEX gold futures series (Yahoo chart endpoint).
# This is explicitly labeled futures, not spot, to avoid conflating the two.
try:
    hist=get_json("https://query1.finance.yahoo.com/v8/finance/chart/GC=F?range=3mo&interval=1d")
    result=hist.get("chart",{}).get("result") or []
    if result:
        q=result[0]; closes=(q.get("indicators",{}).get("quote") or [{}])[0].get("close") or []
        stamps=q.get("timestamp") or []
        data["gold"]["history"]=[{"date":datetime.fromtimestamp(t,timezone.utc).strftime("%m-%d"),"price":round(float(v),2)} for t,v in zip(stamps,closes) if v is not None]
        data["gold"]["history_label"]="COMEX 黃金期貨近 3 個月（非現貨）"
except Exception as e: print("Gold history error:",e)
data["news"]["world"],data["news"]["world_updated_at"]=parse_rss("https://news.google.com/rss/search?q=%E5%9C%8B%E9%9A%9B+OR+%E7%BE%8E%E5%9C%8B+OR+%E6%AD%90%E6%B4%B2+OR+%E4%B8%AD%E6%9D%B1+OR+%E6%97%A5%E6%9C%AC+OR+%E4%B8%AD%E5%9C%8B&hl=zh-TW&gl=TW&ceid=TW:zh-Hant", preferred_sources=["Reuters","BBC","Associated Press","AFP","Al Jazeera","The Guardian","DW","NHK"])
data["news"]["taiwan"],data["news"]["taiwan_updated_at"]=parse_rss("https://news.google.com/rss?hl=zh-TW&gl=TW&ceid=TW:zh-Hant")
data["news"]["technology"],data["news"]["technology_updated_at"]=parse_rss("https://news.google.com/rss/search?q=AI+OR+%E5%8D%8A%E5%B0%8E%E9%AB%94+OR+NVIDIA+OR+%E5%8F%B0%E7%A9%8D%E9%9B%BB&hl=zh-TW&gl=TW&ceid=TW:zh-Hant")
if existing_ai_summaries:
    data["ai_summaries"] = existing_ai_summaries
Path("data.json").write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8")
print("Wrote data.json",data["generated_at"])
