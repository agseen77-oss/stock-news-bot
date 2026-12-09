import os
import re
import json
import html
import argparse
from datetime import datetime, timezone, timedelta
import requests

KST = timezone(timedelta(hours=9))

PORTFOLIO_HOLDINGS = [
    {"code": "006660", "name": "삼성공조", "kind": "개별주", "buy_date": "2026-09-10", "qty": 77, "avg": 12950},
    {"code": "317830", "name": "에스피시스템스", "kind": "개별주", "buy_date": "2026-06-01", "qty": 60, "avg": 6863},
    {"code": "033100", "name": "제룡전기", "kind": "개별주", "buy_date": "2026-06-10", "qty": 64, "avg": 47917},
    {"code": "469150", "name": "ACE AI반도체TOP3+", "kind": "ETF", "buy_date": "2026-03-18", "qty": 74, "avg": 62391},
    {"code": "379800", "name": "KODEX 미국S&P500", "kind": "ETF", "buy_date": "2026-06-04", "qty": 94, "avg": 25158},
    {"code": "034220", "name": "LG디스플레이", "kind": "개별주", "buy_date": "2026-06-02", "qty": 20, "avg": 14908},
    {"code": "001440", "name": "대한전선", "kind": "개별주", "buy_date": "2026-10-12", "qty": 50, "avg": 25650},
]

MACRO_HIGH_KEYWORDS = ["미사일", "전쟁", "공습", "계엄", "탄핵", "디폴트", "긴급 금리", "서킷브레이커", "폭락", "금융위기", "침공", "핵"]
MACRO_WARN_KEYWORDS = ["관세", "보복", "긴축", "금리인상", "환율 급등", "유가 급등", "지정학", "제재", "셧다운", "스태그플레이션"]
STOCK_CRITICAL_KEYWORDS = ["유상증자", "전환사채", "신주인수권부사채", "횡령", "배임", "상장폐지", "관리종목", "감사의견 거절", "분식회계", "영업정지", "어닝쇼크", "적자전환", "임상 실패", "임상 중단", "리콜"]
STOCK_WARN_KEYWORDS = ["감자", "블록딜", "지분 매각", "실적 부진", "하향", "목표가 하향", "수주 취소", "소송", "압수수색"]
STOCK_POSITIVE_KEYWORDS = ["대규모 수주", "공급계약", "단일판매", "흑자전환", "사상 최대", "호실적", "어닝서프라이즈", "자사주 매입", "자사주 소각", "배당 확대", "FDA", "임상 성공", "특허"]


def now_kst():
    return datetime.now(KST)


def fetch_us_market_brief():
    syms = [("나스닥", "^IXIC"), ("S&P500", "^GSPC"), ("SOX", "^SOX"), ("환율", "KRW=X")]
    items = []
    block = False
    warn = False
    good = False
    for label, sym in syms:
        try:
            r = requests.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=5d&interval=1d",
                headers={"User-Agent": "Mozilla/5.0"},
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
            items.append(f"{label} {pct:+.2f}%")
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
    return {"ok": True, "level": level, "summary": " / ".join(items), "block": block}


def fetch_kr_index_60ma(sym):
    try:
        r = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=6mo&interval=1d",
            headers={"User-Agent": "Mozilla/5.0"},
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
        r = requests.get(
            "https://finance.naver.com/news/mainnews.naver",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=6,
        )
        titles = parse_naver_titles(r.content.decode("euc-kr", "ignore"))
        high_hits = []
        warn_hits = []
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
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=6,
        )
        titles = parse_naver_titles(r.content.decode("euc-kr", "ignore"))
        crit = []
        warn = []
        pos = []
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


def fetch_stock_flow_streak(code, kis_ctx=None):
    """외국인·기관 최근 3~5일 연속 순매수 및 외국인 보유율 조회 (KIS 우선, 실패 시 네이버 금융 fallback)."""
    code = str(code).zfill(6)
    tok, app_key, app_secret = kis_ctx or (None, None, None)
    rows = []
    if tok and app_key and app_secret:
        paper = os.getenv("KIS_PAPER", "true").lower() in ("1", "true", "yes")
        base = "https://openapivts.koreainvestment.com:29443" if paper else "https://openapi.koreainvestment.com:9443"
        try:
            r = requests.get(
                f"{base}/uapi/domestic-stock/v1/quotations/inquire-investor",
                headers={
                    "authorization": f"Bearer {tok}",
                    "appkey": app_key,
                    "appsecret": app_secret,
                    "tr_id": "FHKST01010900",
                    "custtype": "P",
                },
                params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code},
                timeout=6,
            )
            js = r.json() if r.status_code == 200 else {}
            out = js.get("output") or []
            for row in out[:5]:
                rows.append({
                    "inst": int(float(row.get("orgn_ntby_qty") or 0)),
                    "foreign": int(float(row.get("frgn_ntby_qty") or 0)),
                    "rate": float(row["frgn_lmtn_rate"]) if row.get("frgn_lmtn_rate") not in (None, "") else None,
                })
        except Exception:
            rows = []

    if not rows:
        try:
            resp = requests.get(
                f"https://finance.naver.com/item/frgn.naver?code={code}&page=1",
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=6,
            )
            trs = re.findall(r"<tr[^>]*>(.*?)</tr>", resp.text, re.S | re.I)

            def p_int(v):
                t = re.sub(r"[^0-9+\-]", "", v or "")
                return int(t) if t not in ("", "+", "-") else 0

            def p_float(v):
                t = re.sub(r"[^0-9+\-.]", "", v or "")
                return float(t) if t not in ("", "+", "-", ".") else None

            for tr in trs:
                cells = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", x)).strip() for x in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S | re.I)]
                if len(cells) >= 9 and re.search(r"\d{4}\.\d{2}\.\d{2}", cells[0]):
                    rows.append({"inst": p_int(cells[5]), "foreign": p_int(cells[6]), "rate": p_float(cells[8])})
                    if len(rows) >= 5:
                        break
        except Exception:
            rows = []

    if not rows:
        return {"ok": False, "foreign_3d": False, "inst_3d": False, "rate": None}
    f3 = len(rows) >= 3 and all(r["foreign"] > 0 for r in rows[:3])
    i3 = len(rows) >= 3 and all(r["inst"] > 0 for r in rows[:3])
    return {"ok": True, "foreign_3d": f3, "inst_3d": i3, "rate": rows[0].get("rate")}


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


def fetch_stock_snapshot(code, kis_ctx=None):
    """현재가, 전일대비 등락률(%), 20일선 위/아래 반환."""
    code = str(code).zfill(6)
    px = None
    day_pct = None
    above_ma20 = None

    for suffix in (".KS", ".KQ"):
        try:
            r = requests.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{code}{suffix}?range=3mo&interval=1d",
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=6,
            )
            if r.status_code == 200:
                res = (r.json().get("chart", {}).get("result") or [{}])[0]
                cl = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
                vals = [float(c) for c in cl if c is not None]
                if vals:
                    px = vals[-1]
                    if len(vals) >= 2 and vals[-2] > 0:
                        day_pct = (vals[-1] / vals[-2] - 1) * 100
                    if len(vals) >= 20:
                        ma20 = sum(vals[-20:]) / 20.0
                        above_ma20 = bool(vals[-1] >= ma20)
                    break
        except Exception:
            pass

    tok, app_key, app_secret = kis_ctx or (None, None, None)
    if tok and app_key and app_secret:
        paper = os.getenv("KIS_PAPER", "true").lower() in ("1", "true", "yes")
        base = "https://openapivts.koreainvestment.com:29443" if paper else "https://openapi.koreainvestment.com:9443"
        try:
            r = requests.get(
                f"{base}/uapi/domestic-stock/v1/quotations/inquire-price",
                headers={
                    "authorization": f"Bearer {tok}",
                    "appkey": app_key,
                    "appsecret": app_secret,
                    "tr_id": "FHKST01010100",
                },
                params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code},
                timeout=6,
            )
            if r.status_code == 200:
                out = r.json().get("output", {})
                kpx = float(out.get("stck_prpr") or 0)
                kpct = out.get("prdy_ctrt")
                if kpx > 0:
                    px = kpx
                if kpct not in (None, ""):
                    day_pct = float(kpct)
        except Exception:
            pass

    return {"price": px, "day_pct": day_pct, "above_ma20": above_ma20}


def send_telegram(text):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("[SKIP] TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID missing")
        print(text)
        return False
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": text, "disable_web_page_preview": True},
        timeout=10,
    )
    print(f"Telegram status={r.status_code}")
    return r.status_code == 200


def run_daily():
    now = now_kst()
    us = fetch_us_market_brief()
    mnews = fetch_market_news_risk()
    k_val, _ = fetch_kr_index_60ma("^KS11")
    q_val, _ = fetch_kr_index_60ma("^KQ11")
    k_txt = {1: "60일선 위", 0: "60일선 아래 [⚠️매수보류]"}.get(k_val, "확인불가")
    q_txt = {1: "60일선 위", 0: "60일선 아래"}.get(q_val, "확인불가")

    us_tag = "⚠️보류" if us.get("block") else ("🟡주의" if us.get("level") == "주의" else ("🟢우호" if us.get("level") == "우호" else "정상"))
    news_tag = "⚠️충격이슈" if mnews.get("block") else ("🟡주의" if mnews.get("level") == "주의" else "특이사항없음")

    lines = [
        f"[스탁콤파스 일일 보고] {now.strftime('%Y-%m-%d %H:%M')}",
        f"0. 미국·뉴스: {us.get('summary')} [{us_tag}] / 시황 [{news_tag}]",
        f"1. 국내시장: KOSPI {k_txt} / KOSDAQ {q_txt}",
    ]
    if mnews.get("high_hits"):
        lines.append(f"   - 충격이슈: {mnews['high_hits'][0]['title'][:45]}")

    kis_ctx = get_kis_token()
    lead_hits = []
    lines.append("2. 보유 7종목(추세·수급·공시):")
    for h in PORTFOLIO_HOLDINGS:
        snap = fetch_stock_snapshot(h["code"], kis_ctx)
        sn = fetch_stock_news_risk(h["code"])
        fl = fetch_stock_flow_streak(h["code"], kis_ctx) if h.get("kind") != "ETF" else {"ok": False}

        px = snap["price"]
        dp = snap["day_pct"]
        ma20_txt = "20일위" if snap["above_ma20"] is True else ("20일아래" if snap["above_ma20"] is False else "-")
        px_txt = f"{int(round(px)):,}원" if px else "-"
        dp_txt = f"{dp:+.1f}%" if dp is not None else "-"
        avg_ret = f"{(px / h['avg'] - 1) * 100:+.1f}%" if px else "-"

        tags = []
        if sn.get("block"):
            tags.append(f"⛔악재({sn['critical_hits'][0]['keywords'][0]})")
        if sn.get("pos_hits"):
            kw = sn["pos_hits"][0]["keywords"][0]
            tags.append(f"🟢공시/호재({kw})")
            lead_hits.append(f"{h['name']}({kw})")
        if fl.get("foreign_3d") and fl.get("inst_3d"):
            tags.append("🟢외인·기관3일연속매수")
            lead_hits.append(f"{h['name']}(쌍끌이3일)")
        elif fl.get("foreign_3d"):
            tags.append("🟢외인3일연속매수")
            lead_hits.append(f"{h['name']}(외인3일)")
        elif fl.get("inst_3d"):
            tags.append("🟢기관3일연속매수")
            lead_hits.append(f"{h['name']}(기관3일)")

        tag_str = " " + " ".join(tags) if tags else ""
        lines.append(f" - {h['name']}: {px_txt}(전일 {dp_txt} / 평단 {avg_ret} · {ma20_txt}){tag_str}")

    if lead_hits:
        lines.append("3. 준선행 포착(참고): " + ", ".join(lead_hits))
    if us.get("block") or mnews.get("block") or k_val == 0:
        why = "코스피 60일선 아래" if k_val == 0 else "간밤 미국장·시황 충격"
        lines.append(f"4. 결론: ⚠️ {why} 감지! 신규 매수는 보류하고, 보유주는 20일선 이탈·반등 여부 기준으로 관리하세요.")
    else:
        lines.append("4. 결론: 시장·뉴스 통과. 신규 진입은 B손절·2R익절·조건부 7일컷(7일째 +1R미달 정리)으로 대응하세요.")

    send_telegram("\n".join(lines))


def run_intraday():
    now = now_kst()
    kis_ctx = get_kis_token()
    mnews = fetch_market_news_risk()
    hits = []
    if mnews.get("block"):
        hits.append(f"🚨 시황 충격 뉴스: {mnews['high_hits'][0]['title'][:45]}")
    for h in PORTFOLIO_HOLDINGS:
        snap = fetch_stock_snapshot(h["code"], kis_ctx)
        sn = fetch_stock_news_risk(h["code"])
        px, dp = snap["price"], snap["day_pct"]
        if sn.get("block"):
            hits.append(f"⛔ {h['name']} 치명 악재({sn['critical_hits'][0]['keywords'][0]}): {sn['critical_hits'][0]['title'][:40]}")
        if sn.get("pos_hits"):
            hits.append(f"🟢 {h['name']} 호재/공시({sn['pos_hits'][0]['keywords'][0]}): {sn['pos_hits'][0]['title'][:40]}")
        if dp is not None:
            if dp <= -3.0:
                hits.append(f"⚠️ {h['name']} 장중 급락 전일대비 {dp:+.1f}% ({int(round(px)):,}원)")
            elif dp >= 5.0:
                hits.append(f"📈 {h['name']} 반등 급등 전일대비 {dp:+.1f}% ({int(round(px)):,}원)")
    if hits:
        msg = f"[스탁콤파스 장중 알림] {now.strftime('%H:%M')}\n" + "\n".join(hits)
        send_telegram(msg)
    else:
        print(f"[{now.strftime('%H:%M')}] 특이사항 없음 (무음)")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["daily", "intraday"], default="daily")
    args = p.parse_args()
    if args.mode == "intraday":
        run_intraday()
    else:
        run_daily()
