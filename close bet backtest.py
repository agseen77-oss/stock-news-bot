"""종가베팅 조건 과거 검증(백테스트) 스크립트 - GitHub Actions 1회 실행용.

alert_worker.py의 종가베팅 조건:
- 현재 시가총액 1조 ~ 4조 원 (KOSPI/KOSDAQ, ETF/우선주/스팩/리츠 제외)
- 당일 상승률 +1.0% ~ +5.0%
- 당일 양봉 (종가 > 시가)
- 거래량 비율 >= 1.0 (전일 거래량 대비)
- 3일 이동평균선 상승 (ma3_now > ma3_prev)
- 점수(거래량비 + 5일골든크로스/5일>20일 + 고점근접 + 3~5% 구간) 상위 최대 2종목/일

다음 거래일(D+1) 결과:
- 시초가 갭 / 장중 최고가 / 종가 수익률
- 장중 최고가 >= +2.0% 이면 적중(WIN)
- 비용(왕복 수수료+거래세 약 0.20%) 차감 후 단순 종가 청산 및 +2% 익절 시뮬레이션 비교
"""

import argparse
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import requests

KST = timezone(timedelta(hours=9))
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
    import re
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


def fetch_universe(max_stocks=100):
    """현재 시총 1조~4조 원 KOSPI/KOSDAQ 종목 목록 조회."""
    pool = []
    seen = set()
    for mkt, max_p in (("KOSPI", 3), ("KOSDAQ", 2)):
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


def fetch_daily_bars_naver(code, count=280):
    """네이버 fchart 일봉 조회 (최근 약 1년치)."""
    import xml.etree.ElementTree as ET
    url = f"https://fchart.stock.naver.com/sise.nhn?symbol={code}&timeframe=day&count={count}&requestType=0"
    try:
        r = requests.get(url, headers=HEADERS, timeout=8)
        if r.status_code != 200:
            return []
        root = ET.fromstring(r.content.decode("euc-kr", "ignore"))
        bars = []
        for it in root.findall(".//item"):
            raw = it.attrib.get("data", "")
            parts = raw.split("|")
            if len(parts) < 6:
                continue
            d_raw = parts[0]
            if len(d_raw) != 8:
                continue
            dt = f"{d_raw[:4]}-{d_raw[4:6]}-{d_raw[6:8]}"
            op, hi, lo, cl, vol = (_to_num(parts[i], 0) for i in range(1, 6))
            if op > 0 and hi > 0 and cl > 0:
                bars.append({"date": dt, "open": op, "high": hi, "low": lo, "close": cl, "volume": vol or 0})
        return bars
    except Exception:
        return []


def run_backtest(days=120, max_stocks=100, max_picks_per_day=2):
    universe = fetch_universe(max_stocks=max_stocks)
    print(f"Loaded universe: {len(universe)} stocks (cap 1~4T KRW)")

    # 날짜별 후보 수집
    by_date = defaultdict(list)
    used_stocks = 0
    for item in universe:
        bars = fetch_daily_bars_naver(item["code"], count=days + 35)
        if len(bars) < 30:
            continue
        used_stocks += 1
        start_i = max(21, len(bars) - days - 1)
        for i in range(start_i, len(bars) - 1):
            b = bars[i]
            pb = bars[i - 1]
            nb = bars[i + 1]
            if pb["close"] <= 0 or pb["volume"] <= 0 or b["open"] <= 0 or b["high"] <= 0:
                continue
            day_pct = (b["close"] / pb["close"] - 1.0) * 100.0
            if not (1.0 <= day_pct <= 5.0):
                continue
            if b["close"] <= b["open"]:
                continue
            vol_ratio = b["volume"] / pb["volume"]
            if vol_ratio < 1.0:
                continue

            closes = [bars[j]["close"] for j in range(i - 20, i + 1)]
            ma3_now = sum(closes[-3:]) / 3.0
            ma3_prev = sum(closes[-4:-1]) / 3.0
            if ma3_now <= ma3_prev:
                continue
            ma5_now = sum(closes[-5:]) / 5.0
            ma5_prev = sum(closes[-6:-1]) / 5.0
            ma20_now = sum(closes[-20:]) / 20.0
            ma20_prev = sum(closes[-21:-1]) / 20.0

            golden_cross = (ma5_now >= ma20_now and ma5_prev < ma20_prev)
            above_ma20 = ma5_now >= ma20_now
            near_high = (b["close"] / b["high"]) >= 0.98

            score = min(vol_ratio, 4.0)
            if golden_cross:
                score += 3.0
            elif above_ma20:
                score += 1.2
            if near_high:
                score += 1.5
            if 3.0 <= day_pct <= 5.0:
                score += 1.0

            o_ret = (nb["open"] / b["close"] - 1.0) * 100.0
            h_ret = (nb["high"] / b["close"] - 1.0) * 100.0
            c_ret = (nb["close"] / b["close"] - 1.0) * 100.0
            by_date[b["date"]].append({
                "date": b["date"],
                "name": item["name"],
                "code": item["code"],
                "score": score,
                "golden_cross": golden_cross,
                "near_high": near_high,
                "d_pct": day_pct,
                "d1_open": o_ret,
                "d1_high": h_ret,
                "d1_close": c_ret,
            })

    if not by_date:
        send_telegram("<b>[종가베팅 백테스트]</b>\n조건에 맞는 과거 데이터가 없습니다.", parse_mode="HTML")
        return

    sorted_dates = sorted(by_date.keys())
    trades = []
    for dt in sorted_dates:
        day_cands = sorted(by_date[dt], key=lambda x: x["score"], reverse=True)
        trades.extend(day_cands[:max_picks_per_day])

    n = len(trades)
    wins_2 = sum(1 for t in trades if t["d1_high"] >= HIT_PCT)
    wins_open = sum(1 for t in trades if t["d1_open"] > 0)
    wins_close = sum(1 for t in trades if t["d1_close"] > 0)

    avg_o = sum(t["d1_open"] for t in trades) / n
    avg_h = sum(t["d1_high"] for t in trades) / n
    avg_c = sum(t["d1_close"] for t in trades) / n

    # 단순 시뮬: +2% 도달 시 +2% 익절(수수료 차감), 미도달 시 다음 날 종가 청산(수수료 차감)
    tp_rets = [(HIT_PCT - FEE_PCT) if t["d1_high"] >= HIT_PCT else (t["d1_close"] - FEE_PCT) for t in trades]
    avg_tp = sum(tp_rets) / n
    avg_open_net = avg_o - FEE_PCT
    avg_close_net = avg_c - FEE_PCT

    gc_trades = [t for t in trades if t["golden_cross"]]
    gc_line = ""
    if gc_trades:
        gc_w = sum(1 for t in gc_trades if t["d1_high"] >= HIT_PCT)
        gc_c = sum(t["d1_close"] for t in gc_trades) / len(gc_trades)
        gc_line = f"• 5일 골든크로스만({len(gc_trades)}건): +2% 적중 <b>{gc_w / len(gc_trades) * 100:.1f}%</b> / 종가 {gc_c:+.2f}%"

    nh_trades = [t for t in trades if t["near_high"]]
    nh_line = ""
    if nh_trades:
        nh_w = sum(1 for t in nh_trades if t["d1_high"] >= HIT_PCT)
        nh_c = sum(t["d1_close"] for t in nh_trades) / len(nh_trades)
        nh_line = f"• 고점근접만({len(nh_trades)}건): +2% 적중 <b>{nh_w / len(nh_trades) * 100:.1f}%</b> / 종가 {nh_c:+.2f}%"

    # 상승률 구간 비교 (1~3% vs 3~5%)
    r13 = [t for t in trades if 1.0 <= t["d_pct"] < 3.0]
    r35 = [t for t in trades if 3.0 <= t["d_pct"] <= 5.0]
    band_lines = []
    if r13:
        w13 = sum(1 for t in r13 if t["d1_high"] >= HIT_PCT)
        c13 = sum(t["d1_close"] for t in r13) / len(r13)
        band_lines.append(f"• +1~3% 구간({len(r13)}건): +2% 적중 <b>{w13 / len(r13) * 100:.1f}%</b> / 종가 {c13:+.2f}%")
    if r35:
        w35 = sum(1 for t in r35 if t["d1_high"] >= HIT_PCT)
        c35 = sum(t["d1_close"] for t in r35) / len(r35)
        band_lines.append(f"• +3~5% 구간({len(r35)}건): +2% 적중 <b>{w35 / len(r35) * 100:.1f}%</b> / 종가 {c35:+.2f}%")

    lines = [
        f"<b>[스탁콤파스 · 종가베팅 타임머신 검증]</b>",
        f"• 기간: {sorted_dates[0]} ~ {sorted_dates[-1]} (거래일 {len(sorted_dates)}일)",
        f"• 대상: 현재 시총 1~4조 {used_stocks}종목 · 일 최대 {max_picks_per_day}종목 (총 <b>{n}건</b>)",
        "",
        "📊 <b>다음 거래일(D+1) 핵심 결과</b>",
        f"• 최고가 <b>+2% 적중률: {wins_2 / n * 100:.1f}%</b> ({wins_2}/{n}건)",
        f"• 시초가 상승 확률: {wins_open / n * 100:.1f}% (평균 <b>{avg_o:+.2f}%</b>)",
        f"• 종가 상승 확률: {wins_close / n * 100:.1f}% (평균 <b>{avg_c:+.2f}%</b>)",
        f"• 평균 장중 최고가: <b>{avg_h:+.2f}%</b>",
        "",
        f"💸 <b>비용 약 {FEE_PCT:.2f}% 차감 후 1건당 평균 기대수익</b>",
        f"• 다음 날 시초가 매도: <b>{avg_open_net:+.2f}%</b>",
        f"• +2% 익절(미도달시 종가): <b>{avg_tp:+.2f}%</b>",
        f"• 다음 날 종가 매도: <b>{avg_close_net:+.2f}%</b>",
    ]

    if gc_line or nh_line or band_lines:
        lines.extend(["", "🔎 <b>세부 조건별 비교</b>"])
        if gc_line:
            lines.append(gc_line)
        if nh_line:
            lines.append(nh_line)
        lines.extend(band_lines)

    lines.extend([
        "",
        "<i>※ 현재 시총 기준 과거 조회(생존편향) 및 단순 +2% 익절 가정치로, 참고용입니다.</i>",
    ])
    send_telegram("\n".join(lines), parse_mode="HTML")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--days", type=int, default=120)
    p.add_argument("--max-stocks", type=int, default=100)
    p.add_argument("--max-picks", type=int, default=2)
    args = p.parse_args()
    run_backtest(days=args.days, max_stocks=args.max_stocks, max_picks_per_day=args.max_picks)