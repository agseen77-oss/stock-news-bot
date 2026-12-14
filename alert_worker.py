import os
import re
import math
import json
import html
import argparse
from pathlib import Path
from datetime import datetime, date, timezone, timedelta
import requests

KST = timezone(timedelta(hours=9))
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Referer": "https://finance.naver.com/",
}

MAX_LOSS_PER_TRADE = 50000  # 1회 허용 손실 금액 (원)

DEFAULT_HOLDINGS = [
    {"code": "006660", "name": "삼성공조", "kind": "개별주", "buy_date": "2026-09-10", "qty": 77, "avg": 12950, "stop": None, "target": None},
    {"code": "317830", "name": "에스피시스템스", "kind": "개별주", "buy_date": "2026-06-01", "qty": 60, "avg": 6863, "stop": None, "target": None},
    {"code": "033100", "name": "제룡전기", "kind": "개별주", "buy_date": "2026-06-10", "qty": 64, "avg": 47917, "stop": None, "target": None},
    {"code": "469150", "name": "ACE AI반도체TOP3+", "kind": "ETF", "buy_date": "2026-03-18", "qty": 74, "avg": 62391, "stop": None, "target": None},
    {"code": "379800", "name": "KODEX 미국S&P500", "kind": "ETF", "buy_date": "2026-06-04", "qty": 94, "avg": 25158, "stop": None, "target": None},
    {"code": "034220", "name": "LG디스플레이", "kind": "개별주", "buy_date": "2026-06-02", "qty": 20, "avg": 14908, "stop": None, "target": None},
    {"code": "001440", "name": "대한전선", "kind": "개별주", "buy_date": "2026-10-12", "qty": 50, "avg": 25650, "stop": None, "target": None},
]


def load_holdings():
    """같은 폴더의 holdings.json을 우선 로드하고, 없거나 오류 시 기본 목록 사용."""
    hp = Path(__file__).with_name("holdings.json")
    if hp.exists():
        try:
            data = json.loads(hp.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return [
                    {
                        "code": str(x.get("code", "")).zfill(6),
                        "name": str(x.get("name", "")).strip(),
                        "kind": str(x.get("kind", "개별주")),
                        "buy_date": x.get("buy_date"),
                        "qty": int(x.get("qty") or 0),
                        "avg": float(x.get("avg") or 0),
                        "stop": float(x["stop"]) if x.get("stop") else None,
                        "target": float(x["target"]) if x.get("target") else None,
                    }
                    for x in data
                    if x.get("code") and x.get("name")
                ]
        except Exception as e:
            print(f"[holdings.json load err] {type(e).__name__}: {e}")
    return list(DEFAULT_HOLDINGS)


MACRO_HIGH_KEYWORDS = ["미사일", "전쟁", "공습", "계엄", "탄핵", "디폴트", "긴급 금리", "서킷브레이커", "폭락", "금융위기", "침공", "핵"]
MACRO_WARN_KEYWORDS = ["관세", "보복", "긴축", "금리인상", "환율 급등", "유가 급등", "지정학", "제재", "셧다운", "스태그플레이션"]
STOCK_CRITICAL_KEYWORDS = ["유상증자", "전환사채", "신주인수권부사채", "횡령", "배임", "상장폐지", "관리종목", "감사의견 거절", "분식회계", "영업정지", "어닝쇼크", "적자전환", "임상 실패", "임상 중단", "리콜"]
STOCK_WARN_KEYWORDS = ["감자", "블록딜", "지분 매각", "실적 부진", "하향", "목표가 하향", "수주 취소", "소송", "압수수색"]
STOCK_POSITIVE_KEYWORDS = ["대규모 수주", "공급계약", "단일판매", "흑자전환", "사상 최대", "호실적", "어닝서프라이즈", "자사주 매입", "자사주 소각", "배당 확대", "FDA", "임상 성공", "특허"]


def now_kst():
    return datetime.now(KST)


def _esc(s):
    return html.escape(str(s or ""), quote=False)


def _to_num(s, default=None):
    t = re.sub(r"[^0-9+\-.]", "", str(s or ""))
    try:
        return float(t) if t not in ("", "+", "-", ".") else default
    except Exception:
        return default


def _norm_date_iso(raw_dt):
    s = str(raw_dt or "").strip()
    if re.fullmatch(r"\d{8}", s):
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    if re.fullmatch(r"\d{4}\.\d{2}\.\d{2}", s):
        return s.replace(".", "-")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    if re.fullmatch(r"\d{9,12}", s):
        try:
            return datetime.fromtimestamp(int(s), KST).strftime("%Y-%m-%d")
        except Exception:
            pass
    return s


def fetch_us_market_brief():
    syms = [("나스닥", "^IXIC"), ("S&P", "^GSPC"), ("반도체", "^SOX"), ("환율", "KRW=X")]
    items = []
    block = False
    warn = False
    good = False
    for label, sym in syms:
        try:
            r = requests.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=5d&interval=1d",
                headers=HEADERS,
                timeout=6,
            )
            if r.status_code != 200:
                continue
            res = (r.json().get("chart", {}).get("result") or [{}])[0]
            cl = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
            vals = [float(c) for c in cl if c is not None]
            if len(vals) < 2:
                continue
            pct = (vals[-1] / vals[-2] - 1) * 100
            items.append(f"{label} {pct:+.1f}%")
            if (sym == "^IXIC" and pct <= -2.0) or (sym == "^GSPC" and pct <= -1.5) or (sym == "^SOX" and pct <= -3.0):
                block = True
            elif (sym == "^IXIC" and pct <= -1.0) or (sym == "^GSPC" and pct <= -0.8) or (sym == "^SOX" and pct <= -1.8) or (sym == "KRW=X" and pct >= 1.0):
                warn = True
            elif (sym == "^IXIC" and pct >= 1.0) or (sym == "^SOX" and pct >= 1.5):
                good = True
        except Exception:
            pass
    if not items:
        return {"ok": False, "level": "확인불가", "summary": "미국 지수 조회 실패", "block": False}
    level = "보류" if block else ("주의" if warn else ("우호" if good else "정상"))
    return {"ok": True, "level": level, "summary": " · ".join(items), "block": block}


def fetch_kr_index_60ma(sym):
    try:
        r = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=6mo&interval=1d",
            headers=HEADERS,
            timeout=6,
        )
        if r.status_code != 200:
            return -1, None
        res = (r.json().get("chart", {}).get("result") or [{}])[0]
        cl = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
        vals = [float(c) for c in cl if c is not None]
        if len(vals) < 60:
            return -1, None
        ma60 = sum(vals[-60:]) / 60.0
        return (1 if vals[-1] > ma60 else 0), vals[-1]
    except Exception:
        return -1, None


def parse_naver_titles(raw_html):
    titles = []
    for m in re.findall(r'<a[^>]+title="([^"]+)"', raw_html or ""):
        t = html.unescape(re.sub(r"\s+", " ", m)).strip()
        if len(t) >= 8 and t not in titles:
            titles.append(t)
    if not titles:
        for m in re.findall(r'<a[^>]+class="tit"[^>]*>(.*?)</a>', raw_html or "", flags=re.S):
            t = html.unescape(re.sub(r"<[^>]+>", "", m))
            t = re.sub(r"\s+", " ", t).strip()
            if len(t) >= 8 and t not in titles:
                titles.append(t)
    return titles[:20]


def fetch_market_news_risk():
    try:
        r = requests.get("https://finance.naver.com/news/mainnews.naver", headers=HEADERS, timeout=6)
        titles = parse_naver_titles(r.content.decode("euc-kr", "ignore"))
        high_hits, warn_hits = [], []
        for t in titles:
            hk = [k for k in MACRO_HIGH_KEYWORDS if k in t]
            wk = [k for k in MACRO_WARN_KEYWORDS if k in t]
            if hk:
                high_hits.append({"title": t, "keywords": hk})
            elif wk:
                warn_hits.append({"title": t, "keywords": wk})
        block = len(high_hits) >= 1
        level = "보류" if block else ("주의" if len(warn_hits) >= 3 else "정상")
        return {"ok": True, "level": level, "high_hits": high_hits[:3], "warn_hits": warn_hits[:3], "block": block}
    except Exception:
        return {"ok": False, "level": "확인불가", "high_hits": [], "warn_hits": [], "block": False}


def fetch_stock_news_risk(code):
    try:
        r = requests.get(
            f"https://finance.naver.com/item/news_news.naver?code={str(code).zfill(6)}",
            headers=HEADERS,
            timeout=6,
        )
        titles = parse_naver_titles(r.content.decode("euc-kr", "ignore"))
        crit, warn, pos = [], [], []
        for t in titles:
            ck = [k for k in STOCK_CRITICAL_KEYWORDS if k in t]
            wk = [k for k in STOCK_WARN_KEYWORDS if k in t]
            pk = [k for k in STOCK_POSITIVE_KEYWORDS if k in t]
            if ck:
                crit.append({"title": t, "keywords": ck})
            elif wk:
                warn.append({"title": t, "keywords": wk})
            elif pk:
                pos.append({"title": t, "keywords": pk})
        block = len(crit) >= 1
        level = "매수보류" if block else ("주의" if len(warn) >= 2 else ("우호" if len(pos) >= 1 else "정상"))
        return {"ok": True, "level": level, "critical_hits": crit[:2], "warn_hits": warn[:2], "pos_hits": pos[:2], "block": block}
    except Exception:
        return {"ok": False, "level": "확인불가", "critical_hits": [], "warn_hits": [], "pos_hits": [], "block": False}


def fetch_stock_fundamentals_naver(code):
    """네이버 종목 페이지에서 PER·ROE 흑자 여부를 확인. 접근 차단 시 ok=False로 반환(오탈락 방지)."""
    code = str(code).zfill(6)
    try:
        r = requests.get(f"https://finance.naver.com/item/main.naver?code={code}", headers=HEADERS, timeout=6)
        if r.status_code != 200:
            return {"ok": False, "profitable": None, "per": None, "roe": None}
        text = r.content.decode("euc-kr", "ignore")
        per_m = re.search(r'id="_per"[^>]*>([^<]+)<', text)
        per = _to_num(per_m.group(1)) if per_m else None

        roe = None
        roe_row = re.search(r"ROE\([^)]*\).*?<tr[^>]*>(.*?)</tr>", text, re.S | re.I)
        if not roe_row:
            roe_row = re.search(r"<th[^>]*>\s*ROE[^<]*</th>(.*?)</tr>", text, re.S | re.I)
        if roe_row:
            nums = []
            for td in re.findall(r"<td[^>]*>(.*?)</td>", roe_row.group(1), re.S | re.I):
                val = _to_num(re.sub(r"<[^>]+>", "", td))
                if val is not None:
                    nums.append(val)
            if nums:
                roe = nums[-1]

        if per is None and roe is None:
            return {"ok": False, "profitable": None, "per": None, "roe": None}
        profitable = ((per is None or per > 0) and (roe is None or roe > 0))
        return {"ok": True, "profitable": profitable, "per": per, "roe": roe}
    except Exception:
        return {"ok": False, "profitable": None, "per": None, "roe": None}


def fetch_stock_flow_streak(code, kis_ctx=None):
    code = str(code).zfill(6)
    tok, app_key, app_secret = kis_ctx or (None, None, None)
    rows = []
    if tok and app_key and app_secret:
        paper = os.getenv("KIS_PAPER", "true").lower() in ("1", "true", "yes")
        base = "https://openapivts.koreainvestment.com:29443" if paper else "https://openapi.koreainvestment.com:9443"
        try:
            r = requests.get(
                f"{base}/uapi/domestic-stock/v1/quotations/inquire-investor",
                headers={"authorization": f"Bearer {tok}", "appkey": app_key, "appsecret": app_secret, "tr_id": "FHKST01010900", "custtype": "P"},
                params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code},
                timeout=6,
            )
            js = r.json() if r.status_code == 200 else {}
            for row in (js.get("output") or [])[:5]:
                rows.append({"inst": int(float(row.get("orgn_ntby_qty") or 0)), "foreign": int(float(row.get("frgn_ntby_qty") or 0))})
        except Exception:
            rows = []

    if not rows:
        try:
            resp = requests.get(f"https://finance.naver.com/item/frgn.naver?code={code}&page=1", headers=HEADERS, timeout=6)
            trs = re.findall(r"<tr[^>]*>(.*?)</tr>", resp.text, re.S | re.I)
            for tr in trs:
                cells = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", x)).strip() for x in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
                if len(cells) >= 9 and re.search(r"\d{4}\.\d{2}\.\d{2}", cells[0]):
                    rows.append({"inst": int(_to_num(cells[5], 0)), "foreign": int(_to_num(cells[6], 0))})
                    if len(rows) >= 5:
                        break
        except Exception:
            rows = []

    if not rows:
        return {"ok": False, "foreign_3d": False, "inst_3d": False}
    return {
        "ok": True,
        "foreign_3d": len(rows) >= 3 and all(r["foreign"] > 0 for r in rows[:3]),
        "inst_3d": len(rows) >= 3 and all(r["inst"] > 0 for r in rows[:3]),
    }


def get_kis_token():
    app_key = os.getenv("KIS_APP_KEY", "").strip()
    app_secret = os.getenv("KIS_APP_SECRET", "").strip()
    paper = os.getenv("KIS_PAPER", "true").lower() in ("1", "true", "yes")
    if not app_key or not app_secret:
        return None, None, None
    base = "https://openapivts.koreainvestment.com:29443" if paper else "https://openapi.koreainvestment.com:9443"
    try:
        r = requests.post(
            f"{base}/oauth2/tokenP",
            json={"grant_type": "client_credentials", "appkey": app_key, "appsecret": app_secret},
            timeout=8,
        )
        tok = r.json().get("access_token") if r.status_code == 200 else None
        return tok, app_key, app_secret
    except Exception:
        return None, app_key, app_secret


def fetch_daily_bars(code, count=80):
    """1순위: 네이버 차트 XML(fchart) -> 2순위: 네이버 sise_day -> 3순위: Yahoo Finance."""
    code = str(code).zfill(6)
    bars = []
    try:
        r = requests.get(
            f"https://fchart.stock.naver.com/sise.nhn?symbol={code}&timeframe=day&count={count}&requestType=0",
            headers=HEADERS,
            timeout=6,
        )
        if r.status_code == 200 and "<item" in r.text:
            for data in re.findall(r'data="([^"]+)"', r.text):
                parts = data.split("|")
                if len(parts) >= 6:
                    op, hi, lo, cl, vol = map(lambda v: _to_num(v), parts[1:6])
                    if cl and op and hi and lo:
                        bars.append({"date": _norm_date_iso(parts[0]), "open": op, "high": hi, "low": lo, "close": cl, "volume": vol or 0})
            if bars:
                return bars
    except Exception as e:
        print(f"[fchart err {code}] {type(e).__name__}")

    pages = max(1, (count + 9) // 10)
    seen = set()
    for page in range(1, min(pages, 10) + 1):
        try:
            r = requests.get(
                f"https://finance.naver.com/item/sise_day.naver?code={code}&page={page}",
                headers=HEADERS,
                timeout=6,
            )
            if r.status_code != 200:
                break
            text = r.content.decode("euc-kr", "ignore")
            for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S | re.I):
                tds = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", x)).strip() for x in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
                if len(tds) >= 7 and re.search(r"\d{4}\.\d{2}\.\d{2}", tds[0]):
                    dt = _norm_date_iso(tds[0])
                    if dt in seen:
                        continue
                    cl, op, hi, lo, vol = _to_num(tds[1]), _to_num(tds[3]), _to_num(tds[4]), _to_num(tds[5]), _to_num(tds[6], 0)
                    if cl and op and hi and lo:
                        seen.add(dt)
                        bars.append({"date": dt, "open": op, "high": hi, "low": lo, "close": cl, "volume": vol})
        except Exception:
            break
    if bars:
        bars.sort(key=lambda x: x["date"])
        return bars

    for suffix in (".KS", ".KQ"):
        try:
            r = requests.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{code}{suffix}?range=6mo&interval=1d",
                headers=HEADERS,
                timeout=6,
            )
            if r.status_code == 200:
                res = (r.json().get("chart", {}).get("result") or [{}])[0]
                ts = res.get("timestamp") or []
                q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
                ops, his, los, cls, vols = q.get("open") or [], q.get("high") or [], q.get("low") or [], q.get("close") or [], q.get("volume") or []
                for t, o, h, l, c, v in zip(ts, ops, his, los, cls, vols):
                    if None not in (t, o, h, l, c):
                        bars.append({"date": _norm_date_iso(t), "open": float(o), "high": float(h), "low": float(l), "close": float(c), "volume": float(v or 0)})
                if bars:
                    return bars
        except Exception:
            pass
    return []


def count_hold_trading_days(bars, buy_date_str, ref_date=None):
    """매수일 이후 경과 거래일 수(매수일 당일=1일째) 또는 장기 보유 시 달력일 반환."""
    if not buy_date_str:
        return None, None
    b_iso = _norm_date_iso(buy_date_str)
    if bars and bars[0]["date"] <= b_iso:
        td = sum(1 for b in bars if b["date"] >= b_iso)
        return max(1, td), None
    try:
        today_d = ref_date or now_kst().date()
        cal_days = (today_d - date.fromisoformat(b_iso)).days
        return None, max(0, cal_days)
    except Exception:
        return None, None


def fetch_stock_snapshot(code, kis_ctx=None, buy_date=None):
    code = str(code).zfill(6)
    px, day_pct, ma20, ma60, ma20_gap_pct, above_ma20, above_ma60 = None, None, None, None, None, None, None
    bars = fetch_daily_bars(code, count=80)
    if bars:
        px = bars[-1]["close"]
        if len(bars) >= 2 and bars[-2]["close"] > 0:
            day_pct = (px / bars[-2]["close"] - 1) * 100
        if len(bars) >= 20:
            ma20 = sum(b["close"] for b in bars[-20:]) / 20.0
            if ma20 > 0:
                ma20_gap_pct = (px / ma20 - 1) * 100
                above_ma20 = bool(px >= ma20)
        if len(bars) >= 60:
            ma60 = sum(b["close"] for b in bars[-60:]) / 60.0
            if ma60 > 0:
                above_ma60 = bool(px >= ma60)

    tok, app_key, app_secret = kis_ctx or (None, None, None)
    if tok and app_key and app_secret:
        paper = os.getenv("KIS_PAPER", "true").lower() in ("1", "true", "yes")
        base = "https://openapivts.koreainvestment.com:29443" if paper else "https://openapi.koreainvestment.com:9443"
        try:
            r = requests.get(
                f"{base}/uapi/domestic-stock/v1/quotations/inquire-price",
                headers={"authorization": f"Bearer {tok}", "appkey": app_key, "appsecret": app_secret, "tr_id": "FHKST01010100"},
                params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code},
                timeout=6,
            )
            if r.status_code == 200:
                out = r.json().get("output", {})
                kpx = _to_num(out.get("stck_prpr"))
                kpct = _to_num(out.get("prdy_ctrt"))
                if kpx and kpx > 0:
                    px = kpx
                    if ma20 and ma20 > 0:
                        ma20_gap_pct = (px / ma20 - 1) * 100
                        above_ma20 = bool(px >= ma20)
                    if ma60 and ma60 > 0:
                        above_ma60 = bool(px >= ma60)
                if kpct is not None:
                    day_pct = kpct
        except Exception:
            pass

    hold_td, hold_cal = count_hold_trading_days(bars, buy_date)
    return {
        "price": px,
        "day_pct": day_pct,
        "ma20": ma20,
        "ma60": ma60,
        "ma20_gap_pct": ma20_gap_pct,
        "above_ma20": above_ma20,
        "above_ma60": above_ma60,
        "hold_td": hold_td,
        "hold_cal": hold_cal,
    }


def eval_holding_feedback(h, snap, sn, fl):
    """목표가/손절가 + 추세·수급·공시 기반 쉬운 피드백 및 교체 우선순위 점수 반환."""
    px = snap.get("price")
    stop = h.get("stop")
    target = h.get("target")
    above20 = snap.get("above_ma20")
    above60 = snap.get("above_ma60")
    has_flow = bool(fl.get("foreign_3d") or fl.get("inst_3d"))

    if px and target and px >= target:
        return "🎯목표가 도달! 수익매도", 0
    if px and target and px >= target * 0.97:
        return "🟢목표가 근접·매도준비", 0
    if px and stop and px <= stop:
        return "⛔손절가 이탈! 매도검토", 100
    if sn.get("block"):
        return "⛔악재·정리검토", 100
    if above20 is False and above60 is False:
        return "🟠약세·추매금지", 80
    if above20 is False:
        return "🟠주춤·지켜보기", 60
    if above20 is True and above60 is False:
        return "🟡반등중·보유", 35 if has_flow else 45
    if above20 is True and (above60 is True or above60 is None):
        return ("🟢흐름좋음·유지" if has_flow else "🟢회복중·유지"), (5 if has_flow else 15)
    return "지켜보기", 50


def build_switch_plan(holding_evals, top_cand):
    """가장 약한 보유주를 일부/전량 매도해 신규 후보로 갈아타는 자금 계산."""
    if not holding_evals or not top_cand:
        return None
    valid = [x for x in holding_evals if x.get("price") and x.get("qty", 0) > 0 and x["weak_score"] > 0]
    if not valid:
        return None
    weakest = max(valid, key=lambda x: (x["weak_score"], x["eval_amt"]))
    need_amt = top_cand["est_amt"]
    px = weakest["price"]
    total_qty = weakest["qty"]

    half_qty = max(1, total_qty // 2)
    half_amt = int(round(half_qty * px))
    if half_amt >= need_amt:
        sell_qty, sell_amt, sell_pct = half_qty, half_amt, int(round(half_qty / total_qty * 100))
    else:
        sell_qty = min(total_qty, max(1, math.ceil(need_amt / px)))
        sell_amt = int(round(sell_qty * px))
        sell_pct = int(round(sell_qty / total_qty * 100))

    return {
        "sell_name": weakest["name"],
        "sell_reason": weakest["feedback"],
        "sell_qty": sell_qty,
        "sell_pct": sell_pct,
        "sell_amt": sell_amt,
        "buy_name": top_cand["name"],
        "buy_code": top_cand["code"],
        "buy_qty": top_cand["qty"],
        "buy_amt": need_amt,
        "est_loss": top_cand["est_loss"],
    }


def fetch_naver_candidates():
    """1순위: 네이버 모바일 시가총액 JSON API(코스피 1~4p, 코스닥 1~3p) -> 2순위: sise_market_sum HTML."""
    cands = []
    seen = set()
    for mkt, max_p in (("KOSPI", 4), ("KOSDAQ", 3)):
        for page in range(1, max_p + 1):
            try:
                r = requests.get(
                    f"https://m.stock.naver.com/api/stocks/marketValue/{mkt}?page={page}&pageSize=100",
                    headers=HEADERS,
                    timeout=6,
                )
                if r.status_code != 200:
                    print(f"[m.stock {mkt} p{page}] status={r.status_code}")
                    continue
                for s in r.json().get("stocks") or []:
                    code = str(s.get("itemCode") or "").zfill(6)
                    name = str(s.get("stockName") or "").strip()
                    if not code or code in seen:
                        continue
                    px = _to_num(s.get("closePrice"), 0)
                    cap = _to_num(s.get("marketValue"), 0)
                    if 10000 <= px <= 50000 and 5000 <= cap <= 50000:
                        if any(x in name for x in ("스팩", "ETN", "ETF", "리츠", "우B", "우C")) or name.endswith("우"):
                            continue
                        seen.add(code)
                        cands.append({"code": code, "name": name, "price": px, "cap": cap, "roe": 5.0})
            except Exception as e:
                print(f"[m.stock err {mkt}] {type(e).__name__}")

    if cands:
        return cands[:90]

    for sosok, pages in ((0, 4), (1, 3)):
        for page in range(1, pages + 1):
            try:
                r = requests.get(
                    f"https://finance.naver.com/sise/sise_market_sum.naver?sosok={sosok}&page={page}",
                    headers=HEADERS,
                    timeout=6,
                )
                text = r.content.decode("euc-kr", "ignore")
                for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S | re.I):
                    m = re.search(r'href="/item/main\.naver\?code=(\d{6})"[^>]*>([^<]+)</a>', tr)
                    if not m:
                        continue
                    code, name = m.group(1), html.unescape(m.group(2)).strip()
                    if code in seen:
                        continue
                    tds = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", x)).strip() for x in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
                    if len(tds) < 12:
                        continue
                    px, cap, per, roe = _to_num(tds[2], 0), _to_num(tds[6], 0), _to_num(tds[10], -1), _to_num(tds[11], -1)
                    if 10000 <= px <= 50000 and 5000 <= cap <= 50000 and per > 0 and roe > 0:
                        if any(x in name for x in ("스팩", "ETN", "ETF", "리츠", "우B", "우C")) or name.endswith("우"):
                            continue
                        seen.add(code)
                        cands.append({"code": code, "name": name, "price": px, "cap": cap, "roe": roe})
            except Exception:
                continue
    return cands[:90]


def scan_breakout_candidates(kis_ctx=None, max_loss=MAX_LOSS_PER_TRADE):
    """당일 바로 살 수 있는 종목(ready_hits) + 오늘 가장 점수 높은 1등 관심종목(best_watch)을 함께 반환."""
    pool = fetch_naver_candidates()
    chart_passed = []
    ma10_hits = []
    for c in pool:
        bars = fetch_daily_bars(c["code"], count=80)
        if len(bars) < 65:
            continue
        cl = [b["close"] for b in bars]
        op = [b["open"] for b in bars]
        lo = [b["low"] for b in bars]
        vol = [b["volume"] for b in bars]

        cur = cl[-1]
        ma10 = sum(cl[-10:]) / 10.0
        ma10_prev5 = sum(cl[-15:-5]) / 10.0
        ma20 = sum(cl[-20:]) / 20.0
        ma20_prev5 = sum(cl[-25:-5]) / 20.0
        ma60 = sum(cl[-60:]) / 60.0
        ma60_prev5 = sum(cl[-65:-5]) / 60.0

        if cur > op[-1] and ma10 > ma20 > ma60 and ma10 > ma10_prev5 and 0 <= (cur / ma10 - 1) * 100 <= 3.0:
            if min(lo[-3:]) <= ma10 * 1.015:
                ma10_hits.append(c["name"])

        # 기본 추세: 20일선·60일선 상승 중 & 60일선 위
        if not (cur >= ma60 and ma20 > ma20_prev5 and ma60 > ma60_prev5):
            continue

        win = bars[-60:-1]
        a_idx = min(range(len(win) - 10), key=lambda k: win[k]["low"], default=None)
        if a_idx is None:
            continue
        a_low = win[a_idx]["low"]
        after_a = win[a_idx + 1:]
        if len(after_a) < 5:
            continue
        peak_after_a = max(b["high"] for b in after_a[:-2]) if len(after_a) > 2 else max(b["high"] for b in after_a)
        if peak_after_a < a_low * 1.08:
            continue
        b_slice = after_a[-10:]
        b_low = min(b["low"] for b in b_slice)
        b_high = max(b["high"] for b in b_slice)
        if b_low < a_low or b_low > a_low * 1.25:
            continue

        confirm_line = max(b_high, ma20)
        risk = max(cur, confirm_line) - b_low
        if risk <= 0 or (max(cur, confirm_line) / b_low - 1) * 100 > 12.0:
            continue

        vmed = sorted(vol[-21:-1])[10] if len(vol) >= 21 else 0
        vol_ok = not (vmed > 0 and vol[-1] < vmed * 1.0)
        is_bull = cur > op[-1]
        ready = bool(is_bull and cur >= confirm_line and cur <= confirm_line * 1.03 and vol_ok and (cur / b_low - 1) * 100 <= 10.0)

        if cur < confirm_line:
            status_txt = f"대기 ({int(round(confirm_line)):,}원 돌파 시)"
        elif cur > confirm_line * 1.03:
            status_txt = "눌림 대기 (급등 추격금지)"
        elif not is_bull:
            status_txt = "양봉 전환 대기"
        elif not vol_ok:
            status_txt = "거래량 부족 대기"
        else:
            status_txt = "오늘 매수검토"

        chart_score = (
            (10 if cur >= ma20 else 0)
            + (10 if B_tight(b_low, a_low) else 5)
            + (10 if ready else 0)
            + (5 if vol_ok else 0)
        )
        chart_passed.append({
            "c": c,
            "cur": cur,
            "b_low": b_low,
            "confirm_line": confirm_line,
            "risk": risk,
            "ready": ready,
            "status_txt": status_txt,
            "chart_score": chart_score,
        })

    # 차트 상위 5개만 뉴스·재무·수급 정밀 조회 (속도 보호)
    chart_passed.sort(key=lambda x: x["chart_score"], reverse=True)
    ready_hits = []
    watch_hits = []
    for item in chart_passed[:5]:
        c = item["c"]
        sn = fetch_stock_news_risk(c["code"])
        if sn.get("block"):
            continue
        fund = fetch_stock_fundamentals_naver(c["code"])
        if fund.get("ok") and fund.get("profitable") is False:
            continue
        fl = fetch_stock_flow_streak(c["code"], kis_ctx)

        roe_val = fund.get("roe") if fund.get("roe") is not None else c["roe"]
        qty = max(1, int(max_loss // item["risk"]))
        pref_low = item["confirm_line"]
        pref_high = item["confirm_line"] * 1.013
        entry_ref = item["cur"] if item["ready"] else pref_low
        score = item["chart_score"] + min(20.0, max(0.0, roe_val)) + (10 if fl.get("foreign_3d") else 0) + (10 if fl.get("inst_3d") else 0) + (5 if sn.get("pos_hits") else 0)

        rec = {
            "code": c["code"],
            "name": c["name"],
            "price": item["cur"],
            "pref_low": pref_low,
            "pref_high": pref_high,
            "stop": item["b_low"],
            "target2r": entry_ref + 2 * (entry_ref - item["b_low"]),
            "qty": qty,
            "est_amt": int(round(qty * entry_ref)),
            "est_loss": int(round(qty * (entry_ref - item["b_low"]))),
            "ready": item["ready"],
            "status_txt": item["status_txt"],
            "fund": fund,
            "sn": sn,
            "fl": fl,
            "score": score,
        }
        watch_hits.append(rec)
        if item["ready"]:
            ready_hits.append(rec)

    ready_hits.sort(key=lambda x: x["score"], reverse=True)
    watch_hits.sort(key=lambda x: x["score"], reverse=True)
    best_watch = watch_hits[0] if watch_hits else None
    return ready_hits[:2], best_watch, len(pool), ma10_hits[:3]


def B_tight(b_low, a_low):
    return a_low > 0 and b_low <= a_low * 1.12


def send_telegram(text, parse_mode="HTML"):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("[SKIP] TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID missing")
        print(text)
        return False
    payload = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if parse_mode:
        payload["parse_mode"] = parse_mode
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json=payload,
        timeout=10,
    )
    print(f"Telegram status={r.status_code}")
    return r.status_code == 200


def _format_candidate_block(x, prefix="•"):
    ftag = "외인·기관 매수" if (x["fl"].get("foreign_3d") and x["fl"].get("inst_3d")) else ("외국인 매수" if x["fl"].get("foreign_3d") else ("기관 매수" if x["fl"].get("inst_3d") else "수급 보통"))
    fund_tag = "흑자기업" if (x["fund"].get("ok") and x["fund"].get("profitable")) else "재무확인 필요"
    return (
        f"{prefix} <b>{_esc(x['name'])}</b>({x['code']}) {int(round(x['price'])):,}원 [{_esc(x['status_txt'])}]\n"
        f"  {fund_tag} · {ftag} | 추천 매수가 {int(round(x['pref_low'])):,}~{int(round(x['pref_high'])):,}원\n"
        f"  손절가 {int(round(x['stop'])):,}원 (깨면 매도) / 목표가 {int(round(x['target2r'])):,}원\n"
        f"  권장 {x['qty']}주 (약 {x['est_amt'] // 10000:,}만원 · 손절시 -{x['est_loss']:,}원)"
    )


def run_daily():
    now = now_kst()
    holdings = load_holdings()
    us = fetch_us_market_brief()
    mnews = fetch_market_news_risk()
    k_val, _ = fetch_kr_index_60ma("^KS11")
    q_val, _ = fetch_kr_index_60ma("^KQ11")

    k_txt = {1: "상승 흐름(매수 가능)", 0: "하락 흐름(⚠️매수 쉬기)"}.get(k_val, "확인불가")
    q_txt = {1: "상승 흐름", 0: "하락 흐름"}.get(q_val, "확인불가")
    us_tag = "⚠️하락주의" if us.get("block") else ("🟡조심" if us.get("level") == "주의" else ("🟢좋음" if us.get("level") == "우호" else "무난"))
    news_tag = "⚠️큰 뉴스" if mnews.get("block") else ("🟡조심" if mnews.get("level") == "주의" else "특이사항 없음")

    lines = [
        f"<b>[스탁콤파스] {now.strftime('%m-%d %H:%M')}</b>",
        "",
        "<b>0. 오늘 시장 분위기</b>",
        f"• 미국: {_esc(us.get('summary'))} [{us_tag}]",
        f"• 뉴스: {news_tag}",
        f"• 국내: 코스피 {k_txt} / 코스닥 {q_txt}",
    ]
    if mnews.get("high_hits"):
        lines.append(f"  └ 주의 뉴스: {_esc(mnews['high_hits'][0]['title'][:42])}")

    kis_ctx = get_kis_token()
    lead_hits = []
    holding_evals = []
    lines.extend(["", f"<b>1. 내 보유 {len(holdings)}종목</b>"])

    for h in holdings:
        snap = fetch_stock_snapshot(h["code"], kis_ctx, buy_date=h.get("buy_date"))
        sn = fetch_stock_news_risk(h["code"])
        fl = fetch_stock_flow_streak(h["code"], kis_ctx) if h.get("kind") != "ETF" else {"ok": False}

        px, dp, gap20 = snap["price"], snap["day_pct"], snap.get("ma20_gap_pct")
        px_txt = f"{int(round(px)):,}원" if px else "-"
        dp_txt = f"{dp:+.1f}%" if dp is not None else "-"
        avg_ret_val = (px / h["avg"] - 1) * 100 if (px and h.get("avg")) else None
        avg_ret = f"{avg_ret_val:+.1f}%" if avg_ret_val is not None else "-"
        eval_amt = int(round(px * h["qty"])) if px else 0
        eval_txt = f" · 약{eval_amt // 10000:,}만" if eval_amt > 0 else ""

        if gap20 is None:
            trend_txt = "흐름 확인중"
        elif gap20 >= 0:
            trend_txt = f"한달평균 +{gap20:.1f}% 위"
        else:
            trend_txt = f"한달평균 {abs(gap20):.1f}% 아래"

        hold_td, _ = snap.get("hold_td"), snap.get("hold_cal")
        cut7_tag = ""
        if hold_td is not None and 7 <= hold_td <= 15 and avg_ret_val is not None and avg_ret_val < 5.0:
            cut7_tag = f" ⏰{hold_td}일째(정리검토)"

        fb_txt, weak_score = eval_holding_feedback(h, snap, sn, fl)
        holding_evals.append({
            "name": h["name"],
            "qty": h["qty"],
            "price": px,
            "eval_amt": eval_amt,
            "weak_score": weak_score,
            "feedback": fb_txt,
        })

        extra_tags = []
        if sn.get("pos_hits"):
            kw = sn["pos_hits"][0]["keywords"][0]
            extra_tags.append(f"🟢호재({kw})")
            lead_hits.append(f"{h['name']}({kw})")
        if fl.get("foreign_3d") and fl.get("inst_3d"):
            extra_tags.append("🟢외인·기관 연속매수")
            lead_hits.append(f"{h['name']}(외인·기관)")
        elif fl.get("foreign_3d"):
            extra_tags.append("🟢외국인 연속매수")
            lead_hits.append(f"{h['name']}(외국인)")
        elif fl.get("inst_3d"):
            extra_tags.append("🟢기관 연속매수")
            lead_hits.append(f"{h['name']}(기관)")

        extra_str = (" · " + ", ".join(_esc(t) for t in extra_tags)) if extra_tags else ""
        lines.append(
            f"• <b>{_esc(h['name'])}</b> {px_txt} ({dp_txt}{eval_txt}) [{fb_txt}]\n"
            f"  내 수익률 {avg_ret} | {trend_txt}{extra_str}{cut7_tag}"
        )

    ready_hits, best_watch, pool_n, ma10_hits = scan_breakout_candidates(kis_ctx, max_loss=MAX_LOSS_PER_TRADE)
    blocked = bool(us.get("block") or mnews.get("block") or k_val == 0)

    lines.extend(["", f"<b>2. 오늘의 1등 종목 요약</b> ({pool_n}개 확인)"])
    if ready_hits:
        if blocked:
            lines.append("  (오늘은 시장이 약해 참고만 하세요)")
        for idx, x in enumerate(ready_hits):
            lines.append(_format_candidate_block(x, prefix="🥇" if idx == 0 else "•"))
    elif best_watch:
        lines.append("  (오늘 바로 살 종목은 없고, 현재 가장 유망한 1등 관찰 종목입니다)")
        lines.append(_format_candidate_block(best_watch, prefix="🥇"))
    else:
        lines.append("• 오늘은 차트·재무 기준에 맞는 종목이 없습니다.")

    if ma10_hits:
        lines.append(f"• 단기 반등 후보: {_esc(', '.join(ma10_hits))}")
    if lead_hits:
        lines.append(f"• 호재·수급 포착: {_esc(', '.join(lead_hits))}")

    lines.append("")
    switch = build_switch_plan(holding_evals, ready_hits[0]) if (not blocked and ready_hits) else None
    if switch:
        lines.append(
            f"<b>3. 갈아타기 제안</b>\n"
            f"• <b>{_esc(switch['sell_name'])}</b> [{switch['sell_reason']}] {switch['sell_pct']}%({switch['sell_qty']}주 · 약 {switch['sell_amt'] // 10000:,}만원) 팔아서\n"
            f"  → <b>{_esc(switch['buy_name'])}</b> {switch['buy_qty']}주(약 {switch['buy_amt'] // 10000:,}만원 · 손절시 -{switch['est_loss']:,}원) 교체 검토"
        )
    elif blocked:
        why = "국내 시장이 하락 흐름" if k_val == 0 else "간밤 미국장·뉴스 충격"
        lines.append(f"<b>3. 오늘 할 일</b>: ⚠️ {why}이라 새 매수와 갈아타기는 쉽니다. 보유 종목만 위 상태대로 지켜보세요.")
    elif best_watch and not ready_hits:
        lines.append(f"<b>3. 오늘 할 일</b>: 🥇 1등 종목(<b>{_esc(best_watch['name'])}</b>)은 아직 '{_esc(best_watch['status_txt'])}' 상태입니다. 추천 매수가에 올 때까지 기다리세요.")
    else:
        lines.append("<b>3. 오늘 할 일</b>: 시장은 괜찮지만 딱 맞는 새 종목이 없습니다. 기존 종목만 지켜보며 기다리세요.")

    send_telegram("\n".join(lines), parse_mode="HTML")


def run_intraday():
    """잔파도는 무시하고 큰 악재 공시·시황 충격 + 목표가/손절가 설정 종목 도달만 장중에 알림."""
    now = now_kst()
    holdings = load_holdings()
    kis_ctx = get_kis_token()
    mnews = fetch_market_news_risk()
    hits = []
    if mnews.get("block"):
        hits.append(f"🚨 시황 충격 뉴스: {_esc(mnews['high_hits'][0]['title'][:45])}")
    for h in holdings:
        sn = fetch_stock_news_risk(h["code"])
        if sn.get("block"):
            hits.append(f"⛔ <b>{_esc(h['name'])}</b> 큰 악재({_esc(sn['critical_hits'][0]['keywords'][0])}): {_esc(sn['critical_hits'][0]['title'][:40])}")
        if h.get("stop") or h.get("target"):
            snap = fetch_stock_snapshot(h["code"], kis_ctx, buy_date=h.get("buy_date"))
            px = snap.get("price")
            if px:
                if h.get("target") and px >= h["target"]:
                    hits.append(f"🎯 <b>{_esc(h['name'])}</b> 목표가({int(round(h['target'])):,}원) 도달! 현재 {int(round(px)):,}원 — 수익 매도 검토")
                elif h.get("stop") and px <= h["stop"]:
                    hits.append(f"⛔ <b>{_esc(h['name'])}</b> 손절가({int(round(h['stop'])):,}원) 이탈! 현재 {int(round(px)):,}원 — 매도 검토")
    if hits:
        send_telegram(f"<b>[스탁콤파스 장중 알림] {now.strftime('%H:%M')}</b>\n\n" + "\n".join(hits), parse_mode="HTML")
    else:
        print(f"[{now.strftime('%H:%M')}] 특이사항 없음 (잔파도 무음)")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["daily", "intraday"], default="daily")
    args = p.parse_args()
    if args.mode == "intraday":
        run_intraday()
    else:
        run_daily()
