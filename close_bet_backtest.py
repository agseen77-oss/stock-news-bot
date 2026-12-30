"""종가베팅 2차 정밀 타임머신 검증(백테스트) - GitHub Actions 1회 실행용.

1차 검증에서 발견한 핵심 단서 반영:
- 고점근접 조건 제거 (1차 적중률 43.8%로 오히려 하락)
- 필수 조건:
  1) 현재 시가총액 1조 ~ 4조 원 (KOSPI/KOSDAQ, ETF/우선주/스팩/리츠 제외)
  2) 당일 상승률 +3.0% ~ +5.0% (1차 유일하게 세전 종가 +0.09% 플러스 구간)
  3) 당일 양봉 (종가 > 시가)
  4) 거래량 비율 >= 1.0 (전일 거래량 대비)
  5) 3일선 상승 (ma3_now > ma3_prev)
  6) 5일선 골든크로스 (ma5 >= ma20 돌파, 전일 ma5 < ma20)
- 추가 비교:
  - 전체 시장 vs 코스피 상승장(KOSPI >= MA20) 필터 적용 시 성과
  - D+1(다음 날)뿐 아니라 D+3, D+5 보유 시 평균 수익률(비용 0.20% 차감 후)
"""

import argparse
import os
import re
import xml.etree.ElementTree as ET
from collections import defaultdict

import requests

HEADERS = {"User-Agent": "Mozilla/5.0"}
HIT_PCT = 2.0
FEE_PCT = 0.20  # 국내 왕복 수수료+거래세 근사치

_ETF_EXCLUDE_KW = (
    "KODEX", "TIGER", "KBSTAR", "RISE", "ACE", "SOL", "ARIRANG", "PLUS",
    "HANARO", "KOSEF", "WOORI", "FOCUS", "TIMEFOLIO", "KOACT", "1Q ",
    "KIWOOM", "TREX", "SMART", "마이다스", "마이티", "에셋플러스", "인버스",
    "레버리지", "선물", "ETN", "ETF", "스팩", "리츠", "우B", "우C", "홀딩스우",
)


def _to_num(s, default=None):
    t = re.sub(r"[^0-9+\-.]", "", str(s or ""))
    try:
        return float(t) if t not in ("", "+", "-", ".") else default
    except Exception:
        return default


def send_telegram(text, parse_mode="HTML"):
    tok = os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("TELEGRAM_CHAT_ID")
    if not tok or not chat_id:
        print(text)
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": parse_mode, "disable_web_page_preview": True},
            timeout=10,
        )
    except Exception as e:
        print(f"[tg err] {e}")


def fetch_universe(max_stocks=180):
    pool = []
    seen = set()
    for mkt, max_p in (("KOSPI", 4), ("KOSDAQ", 3)):
        for page in range(1, max_p + 1):
            try:
                r = requests.get(
                    f"https://m.stock.naver.com/api/stocks/marketValue/{mkt}?page={page}&pageSize=100",
                    headers=HEADERS,
                    timeout=8,
                )
                if r.status_code != 200:
                    continue
                for s in r.json().get("stocks") or []:
                    code = str(s.get("itemCode") or "").zfill(6)
                    name = str(s.get("stockName") or "").strip()
                    if not code or code in seen:
                        continue
                    if any(x in name for x in _ETF_EXCLUDE_KW) or name.endswith("우"):
                        continue
                    cap = _to_num(s.get("marketValue"), 0)
                    if 10000 <= cap <= 40000:
                        seen.add(code)
                        pool.append({"code": code, "name": name, "cap_jo": round(cap / 10000.0, 2)})
            except Exception as e:
                print(f"[universe err {mkt}] {e}")
    return pool[:max_stocks]


def fetch_daily_bars_naver(symbol, count=280):
    url = f"https://fchart.stock.naver.com/sise.nhn?symbol={symbol}&timeframe=day&count={count}&requestType=0"
    try:
        r = requests.get(url, headers=HEADERS, timeout=8)
        if r.status_code != 200:
            return []
        root = ET.fromstring(r.content.decode("euc-kr", "ignore"))
        bars = []
        for it in root.findall(".//item"):
            parts = it.attrib.get("data", "").split("|")
            if len(parts) < 6 or len(parts[0]) != 8:
                continue
            dt = f"{parts[0][:4]}-{parts[0][4:6]}-{parts[0][6:8]}"
            op, hi, lo, cl, vol = (_to_num(parts[i], 0) for i in range(1, 6))
            if op > 0 and hi > 0 and cl > 0:
                bars.append({"date": dt, "open": op, "high": hi, "low": lo, "close": cl, "volume": vol or 0})
        return bars
    except Exception:
        return []


def fetch_kospi_bull_map(count=300):
    """날짜별 코스피 20일선 위(상승장) 여부 반환."""
    bars = fetch_daily_bars_naver("KOSPI", count=count)
    bull = {}
    for i in range(19, len(bars)):
        ma20 = sum(b["close"] for b in bars[i - 19:i + 1]) / 20.0
        bull[bars[i]["date"]] = bars[i]["close"] >= ma20
    return bull


def _summarize(label, trades):
    if not trades:
        return f"• <b>{label}</b>: 조건 일치 0건"
    n = len(trades)
    w2 = sum(1 for t in trades if t["d1_high"] >= HIT_PCT)
    avg_o = sum(t["d1_open"] for t in trades) / n
    avg_h = sum(t["d1_high"] for t in trades) / n
    avg_c = sum(t["d1_close"] for t in trades) / n
    tp_net = sum(((HIT_PCT - FEE_PCT) if t["d1_high"] >= HIT_PCT else (t["d1_close"] - FEE_PCT)) for t in trades) / n

    d3_vals = [t["d3_close"] for t in trades if t["d3_close"] is not None]
    d5_vals = [t["d5_close"] for t in trades if t["d5_close"] is not None]
    d3_txt = f"{sum(d3_vals) / len(d3_vals) - FEE_PCT:+.2f}%" if d3_vals else "-"
    d5_txt = f"{sum(d5_vals) / len(d5_vals) - FEE_PCT:+.2f}%" if d5_vals else "-"

    return (
        f"• <b>{label} ({n}건)</b>\n"
        f"  ├ D+1 최고 +2% 적중: <b>{w2 / n * 100:.1f}%</b> ({w2}/{n})\n"
        f"  ├ D+1 평균: 시초 {avg_o:+.2f}% / 최고 {avg_h:+.2f}% / 종가 {avg_c:+.2f}%\n"
        f"  ├ 비용({FEE_PCT:.2f}%) 후 D+1: +2%익절 <b>{tp_net:+.2f}%</b> · 종가 <b>{avg_c - FEE_PCT:+.2f}%</b>\n"
        f"  └ 비용 후 보유비교: D+3 <b>{d3_txt}</b> · D+5 <b>{d5_txt}</b>"
    )


def run_backtest(days=200, max_stocks=180, max_picks_per_day=2):
    universe = fetch_universe(max_stocks=max_stocks)
    kospi_bull = fetch_kospi_bull_map(count=days + 60)
    print(f"Loaded universe: {len(universe)} stocks, kospi dates: {len(kospi_bull)}")

    by_date_all = defaultdict(list)
    by_date_bull = defaultdict(list)
    used_stocks = 0

    for item in universe:
        bars = fetch_daily_bars_naver(item["code"], count=days + 40)
        if len(bars) < 30:
            continue
        used_stocks += 1
        start_i = max(21, len(bars) - days - 2)
        for i in range(start_i, len(bars) - 1):
            b = bars[i]
            pb = bars[i - 1]
            nb = bars[i + 1]
            if pb["close"] <= 0 or pb["volume"] <= 0 or b["open"] <= 0 or b["high"] <= 0:
                continue

            day_pct = (b["close"] / pb["close"] - 1.0) * 100.0
            # 필수 2: +3.0% ~ +5.0%
            if not (3.0 <= day_pct <= 5.0):
                continue
            # 필수 3: 양봉 (종가 > 시가)
            if b["close"] <= b["open"]:
                continue
            # 필수 4: 거래량 비율 >= 1.0
            vol_ratio = b["volume"] / pb["volume"]
            if vol_ratio < 1.0:
                continue

            closes = [bars[j]["close"] for j in range(i - 20, i + 1)]
            ma3_now = sum(closes[-3:]) / 3.0
            ma3_prev = sum(closes[-4:-1]) / 3.0
            # 필수 5: 3일선 상승
            if ma3_now <= ma3_prev:
                continue

            ma5_now = sum(closes[-5:]) / 5.0
            ma5_prev = sum(closes[-6:-1]) / 5.0
            ma20_now = sum(closes[-20:]) / 20.0
            ma20_prev = sum(closes[-21:-1]) / 20.0
            # 필수 6: 5일선 골든크로스 (전일 ma5 < ma20 → 당일 ma5 >= ma20)
            if not (ma5_now >= ma20_now and ma5_prev < ma20_prev):
                continue

            rec = {
                "date": b["date"],
                "name": item["name"],
                "code": item["code"],
                "score": vol_ratio,
                "d1_open": (nb["open"] / b["close"] - 1.0) * 100.0,
                "d1_high": (nb["high"] / b["close"] - 1.0) * 100.0,
                "d1_close": (nb["close"] / b["close"] - 1.0) * 100.0,
                "d3_close": (bars[i + 3]["close"] / b["close"] - 1.0) * 100.0 if i + 3 < len(bars) else None,
                "d5_close": (bars[i + 5]["close"] / b["close"] - 1.0) * 100.0 if i + 5 < len(bars) else None,
            }
            by_date_all[b["date"]].append(rec)
            if kospi_bull.get(b["date"], False):
                by_date_bull[b["date"]].append(rec)

    def _pick(bucket):
        out = []
        for dt in sorted(bucket.keys()):
            out.extend(sorted(bucket[dt], key=lambda x: x["score"], reverse=True)[:max_picks_per_day])
        return out

    trades_all = _pick(by_date_all)
    trades_bull = _pick(by_date_bull)

    all_dates = sorted(by_date_all.keys())
    period = f"{all_dates[0]} ~ {all_dates[-1]}" if all_dates else "-"

    lines = [
        "<b>[스탁콤파스 · 종가베팅 2차 정밀 검증]</b>",
        f"• 기간: {period} (최근 {days}거래일 탐색)",
        f"• 대상: 시총 1~4조 {used_stocks}종목 · <b>고점근접 제외</b>",
        "• 필수: <b>5일 골든크로스</b> + <b>+3~5%</b> + 양봉 + 거래량비≥1 + 3일선↑",
        "",
        _summarize("전체 장세", trades_all),
        "",
        _summarize("코스피 상승장(20일선↑)만", trades_bull),
        "",
        "<i>※ 비용 0.20% 차감 후에도 평균 수익이 0% 이상이면 실전 후보, 마이너스면 폐기 권장.</i>",
    ]
    send_telegram("\n".join(lines), parse_mode="HTML")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--days", type=int, default=200)
    p.add_argument("--max-stocks", type=int, default=180)
    p.add_argument("--max-picks", type=int, default=2)
    args = p.parse_args()
    run_backtest(days=args.days, max_stocks=args.max_stocks, max_picks_per_day=args.max_picks)
