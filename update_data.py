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
def parse_rss(url, limit=5):
    try:
        root=ET.fromstring(S.get(url,timeout=25).content)
        out=[]
        for item in root.findall(".//item")[:limit]:
            title=item.findtext("title","").strip()
            link=item.findtext("link","").strip()
            pub=item.findtext("pubDate","").strip()
            source=item.find("source")
            src=(source.text or "").strip() if source is not None else "Google News"
            try: pub=parsedate_to_datetime(pub).astimezone(timezone.utc).strftime("%m-%d %H:%M UTC")
            except: pass
            if title and link: out.append({"title":title,"link":link,"source":src,"published":pub})
        return out
    except Exception as e:
        print("RSS error:",url,e); return []

data={"generated_at":datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
      "status":"排程自動更新；台股休市時以最近交易日資料為準。",
      "market":{},"gold":{},"news":{}}

# TWSE official daily listed-stock data
try:
    rows=get_json("https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL")
    stock=next((x for x in rows if str(first(x,["Code","股票代號","證券代號"]))=="2330"),None)
    if stock:
        data["market"]["stock"]={
          "close":num(first(stock,["ClosingPrice","收盤價"])),
          "change":num(first(stock,["Change","漲跌價差"])),
          "name":first(stock,["Name","證券名稱"]) or "台積電"}
        data["market"]["date"]=first(stock,["Date","資料日期"]) or datetime.now().strftime("%Y-%m-%d")
except Exception as e: print("TWSE stock error:",e)

# TWSE index endpoint; keep the returned value only when a plausible index row is found.
try:
    payload=get_json("https://openapi.twse.com.tw/v1/exchangeReport/MI_INDEX")
    rows=payload if isinstance(payload,list) else []
    for row in rows:
        text=" ".join(str(v) for v in row.values())
        if "發行量加權股價指數" in text or "加權股價指數" in text:
            vals=list(row.values())
            nums=[num(v) for v in vals if num(v) is not None]
            if nums:
                data["market"]["index"]={"close":nums[-2] if len(nums)>1 else nums[-1],"change":None}
                break
except Exception as e: print("TWSE index error:",e)

# Gold spot and USD/TWD exchange rate
try:
    g=get_json("https://api.gold-api.com/price/XAU")
    fx=get_json("https://open.er-api.com/v6/latest/USD")
    price=num(g.get("price")); rate=num(fx.get("rates",{}).get("TWD"))
    if price and rate:
        data["gold"]={"usd_oz":price,"usd_twd":rate,"twd_g":price*rate/31.1034768,
                      "updated_at":g.get("updatedAt","")}
except Exception as e: print("Gold/FX error:",e)

data["news"]["world"]=parse_rss("https://news.google.com/rss/search?q=%E5%9C%8B%E9%9A%9B+OR+%E7%BE%8E%E5%9C%8B+OR+%E6%AD%90%E6%B4%B2+OR+%E4%B8%AD%E6%9D%B1+OR+%E6%97%A5%E6%9C%AC+OR+%E4%B8%AD%E5%9C%8B&hl=zh-TW&gl=TW&ceid=TW:zh-Hant")
data["news"]["taiwan"]=parse_rss("https://news.google.com/rss?hl=zh-TW&gl=TW&ceid=TW:zh-Hant")
Path("data.json").write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf-8")
print("Wrote data.json",data["generated_at"])
