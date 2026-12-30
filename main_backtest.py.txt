"""메인 스탁콤파스(alert_worker.py) 전략 타임머신 백테스트 - GitHub Actions 1회 실행용.

실제 alert_worker.py의 핵심 차트 조건을 그대로 재현:
- 대상: 현재가 1만~5만 원, 시총 5천억~5조 원 (KOSPI/KOSDAQ, ETF/우선주/스팩/리츠 제외)
- A 피벗 저점(최근 15~150일 좌우 3봉 저점) → 파동 고점(+8% 이상) → B 눌림 저점
- 확인선 confirm_line = max(b_high, ma20)
- 상승 추세: cur >= ma60, ma20 상승(ma20 > ma20_prev5), 위험폭(risk) <= 12%
- 거래량 비율 >= 0.8 (20일 중앙값 대비), 양봉 확인(cur >= confirm_line & cur > open)
- 진입가 = 종가, 손절가 = b_low, 목표가 = entry + 2 * (entry - stop) (2R)
- 2단계 손절: 종가 <= stop (종가이탈) 또는 장중 저가 <= stop * 0.97 (급락이탈)
- 최대 보유 20거래일(D+20) 만료 정산, 동일 종목 7거래일 중복 진입 차단
- 비교: 전체 장세 vs 코스피 상승장(KOSPI >= MA60) / 보유기간별(D+1·3·5·10·15·20) 평균 수익률
"""

import argparse
import os
import re
import xml.etree.ElementTree as ET

import requests

HEADERS = {"User-Agent": "Mozilla/5.0"}
FEE_PCT = 0.20  # 국내 왕복 수수료+거래세 근사치
MAX_HOLD_DAYS = 20

_EXCLUDE_KW = ("스팩", "ETN", "ETF", "리츠", "우B", "우C", "KODEX", "TIGER", "ACE", "RISE", "SOL", "KBSTAR", "HANARO", "PLUS", "KOSEF")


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


def fetch_universe(max_stocks=120):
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
                    px = _to_num(s.get("closePrice"), 0)
                    cap = _to_num(s.get("marketValue"), 0)
                    if 10000 <= px <= 50000 and 5000 <= cap <= 50000:
                        if any(x in name for x in _EXCLUDE_KW) or name.endswith("우"):
                            continue
                        seen.add(code)
                        pool.append({"code": code, "name": name})
                        if len(pool) >= max_stocks:
                            return pool
            except Exception as e:
                print(f"[universe err {mkt}] {e}")
    return pool[:max_stocks]


def fetch_daily_bars_naver(symbol, count=450):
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
            if op > 0 and hi > 0 and lo > 0 and cl > 0:
                bars.append({"date": dt, "open": op, "high": hi, "low": lo, "close": cl, "volume": vol or 0})
        return bars
    except Exception:
        return []


def fetch_kospi_bull60_map(count=500):
    bars = fetch_daily_bars_naver("KOSPI", count=count)
    bull = {}
    for i in range(59, len(bars)):
        ma60 = sum(b["close"] for b in bars[i - 59:i + 1]) / 60.0
        bull[bars[i]["date"]] = bars[i]["close"] >= ma60
    return bull


def _check_signal_at(bars, end_idx):
    """bars[:end_idx+1] 기준 실제 alert_worker.py 돌파 시그널 판정."""
    sub = bars[:end_idx + 1]
    n = len(sub)
    if n < 160:
        return None
    cl = [b["close"] for b in sub]
    hi = [b["high"] for b in sub]
    lo = [b["low"] for b in sub]
    op = [b["open"] for b in sub]
    vol = [b["volume"] for b in sub]

    cur = cl[-1]
    ma20 = sum(cl[-20:]) / 20.0
    ma20_prev5 = sum(cl[-25:-5]) / 20.0
    ma60 = sum(cl[-60:]) / 60.0
    ma60_prev20 = sum(cl[-80:-20]) / 60.0

    # A 피벗 저점 탐색
    piv = [i for i in range(max(3, n - 151), n - 15) if lo[i] == min(lo[i - 3:i + 4])]
    if not piv:
        return None
    ai = min(piv, key=lambda i: lo[i])
    a_low = lo[ai]
    if a_low <= 0 or min(lo[ai + 1:]) < a_low:
        return None

    peak_slice = hi[ai + 1:n - 5]
    if not peak_slice:
        return None
    peak_i = ai + 1 + max(range(len(peak_slice)), key=lambda k: peak_slice[k])
    peak = hi[peak_i]
    if (peak / a_low - 1.0) * 100.0 < 8.0:
        return None

    b_start = max(peak_i + 1, n - 61)
    b_end = n - 2
    if b_start >= b_end:
        return None
    bi = b_start + min(range(b_end - b_start + 1), key=lambda k: lo[b_start + k])
    b_low = lo[bi]
    b_high = hi[bi]
    if b_low < a_low or b_low > a_low * 1.25:
        return None

    confirm_line = max(b_high, ma20)
    if confirm_line <= b_low:
        return None

    ma20_up = ma20 > ma20_prev5
    above60 = cur >= ma60
    if not (above60 and ma20_up):
        return None

    risk = max(cur, confirm_line) - b_low
    if risk <= 0 or (max(cur, confirm_line) / b_low - 1.0) * 100.0 > 12.0:
        return None

    vmed = sorted(vol[-21:-1])[10] if n >= 21 else 0
    vol_ratio = (vol[-1] / vmed) if vmed > 0 else 0.0
    if vmed <= 0 or vol_ratio < 0.8:
        return None

    confirmed = cur >= confirm_line and cur > op[-1]
    chase_cap = confirm_line * 1.03
    if not (confirmed and cur <= chase_cap):
        return None

    entry = cur
    stop = b_low
    entry_risk = entry - stop
    if entry_risk <= 0:
        return None
    target = entry + 2.0 * entry_risk
    return {
        "entry": entry,
        "stop": stop,
        "target": target,
        "ma60_up": ma60 > ma60_prev20,
        "vol_ratio": vol_ratio,
    }


def _simulate_trade(bars, sig_idx, sig):
    entry = sig["entry"]
    stop = sig["stop"]
    target = sig["target"]

    status = "EXPIRED"
    exit_ret = None
    exit_day = MAX_HOLD_DAYS
    peak_ret = 0.0
    d_rets = {}

    end_lim = min(len(bars) - 1, sig_idx + MAX_HOLD_DAYS)
    for step, j in enumerate(range(sig_idx + 1, end_lim + 1), start=1):
        b = bars[j]
        h_ret = (b["high"] / entry - 1.0) * 100.0
        c_ret = (b["close"] / entry - 1.0) * 100.0
        if h_ret > peak_ret:
            peak_ret = h_ret
        if step in (1, 3, 5, 10, 15, 20):
            d_rets[step] = c_ret

        if status == "EXPIRED":
            if b["high"] >= target:
                status = "WIN"
                exit_ret = (target / entry - 1.0) * 100.0
                exit_day = step
            elif b["low"] <= stop * 0.97:
                status = "LOSS"
                exit_ret = (stop * 0.97 / entry - 1.0) * 100.0
                exit_day = step
            elif b["close"] <= stop:
                status = "LOSS"
                exit_ret = c_ret
                exit_day = step

    if exit_ret is None:
        exit_ret = (bars[end_lim]["close"] / entry - 1.0) * 100.0
        exit_day = end_lim - sig_idx

    return {
        "date": bars[sig_idx]["date"],
        "status": status,
        "net_ret": exit_ret - FEE_PCT,
        "gross_ret": exit_ret,
        "exit_day": exit_day,
        "peak_ret": peak_ret,
        "d_rets": d_rets,
    }


def _fmt_summary(title, trades):
    if not trades:
        return f"• <b>{title}</b>: 조건 일치 0건"
    n = len(trades)
    wins = [t for t in trades if t["status"] == "WIN"]
    losses = [t for t in trades if t["status"] == "LOSS"]
    done = len(wins) + len(losses)
    wr = (len(wins) / done * 100.0) if done > 0 else 0.0
    avg_net = sum(t["net_ret"] for t in trades) / n
    avg_w = (sum(t["net_ret"] for t in wins) / len(wins)) if wins else 0.0
    avg_l = (sum(t["net_ret"] for t in losses) / len(losses)) if losses else 0.0
    avg_days = sum(t["exit_day"] for t in trades) / n
    avg_peak = sum(t["peak_ret"] for t in trades) / n

    return (
        f"• <b>{title} ({n}건)</b>\n"
        f"  ├ 승률(2R 기준): <b>{wr:.1f}%</b> ({len(wins)}승 {len(losses)}패 · 만료 {n - done}건)\n"
        f"  ├ 비용({FEE_PCT:.2f}%) 후 평균: <b>{avg_net:+.2f}%</b> (승 {avg_w:+.1f}% / 패 {avg_l:+.1f}%)\n"
        f"  └ 평균 보유: {avg_days:.1f}일 · 평균 고점: {avg_peak:+.1f}%"
    )


def run_backtest(days=240, max_stocks=120):
    universe = fetch_universe(max_stocks=max_stocks)
    kospi_bull = fetch_kospi_bull60_map(count=days + 120)
    print(f"Loaded universe: {len(universe)} stocks, kospi dates: {len(kospi_bull)}")

    all_trades = []
    bull_trades = []
    used = 0
    min_dt, max_dt = None, None

    for item in universe:
        bars = fetch_daily_bars_naver(item["code"], count=days + 185)
        if len(bars) < 185:
            continue
        used += 1
        start_i = max(160, len(bars) - days - MAX_HOLD_DAYS)
        end_i = len(bars) - MAX_HOLD_DAYS - 1
        last_sig_i = -99

        for i in range(start_i, end_i + 1):
            if i - last_sig_i < 7:  # 동일 종목 7거래일 중복 방지
                continue
            sig = _check_signal_at(bars, i)
            if not sig:
                continue
            last_sig_i = i
            tr = _simulate_trade(bars, i, sig)
            dt = tr["date"]
            if min_dt is None or dt < min_dt:
                min_dt = dt
            if max_dt is None or dt > max_dt:
                max_dt = dt
            all_trades.append(tr)
            if kospi_bull.get(dt, False):
                bull_trades.append(tr)

    if not all_trades:
        send_telegram("<b>[스탁콤파스 · 메인 전략 1년 백테스트]</b>\n조건에 맞는 과거 신호가 없습니다.", parse_mode="HTML")
        return

    # 보유기간별 평균 수익률 (비용 차감 후)
    dp_parts = []
    for d in (1, 3, 5, 10, 15, 20):
        vals = [t["d_rets"][d] - FEE_PCT for t in all_trades if d in t["d_rets"]]
        if vals:
            dp_parts.append(f"D+{d}: <b>{sum(vals) / len(vals):+.2f}%</b>")

    lines = [
        "<b>[스탁콤파스 · 메인 전략 타임머신 검증]</b>",
        f"• 기간: {min_dt} ~ {max_dt} (최근 {days}거래일 탐색)",
        f"• 대상: 시총 5천억~5조 {used}종목 (2R 목표 · 2단계 손절 · 최대 20일)",
        "",
        _fmt_summary("전체 장세", all_trades),
        "",
        _fmt_summary("코스피 상승장(60일선↑)만", bull_trades),
        "",
        "📅 <b>보유기간별 평균 순수익 (비용 차감 후)</b>",
        "• " + " | ".join(dp_parts[:3]),
        "• " + " | ".join(dp_parts[3:]),
        "",
        "<i>※ 차트 조건 기준 과거 검증(뉴스·수급·실적 필터 제외, 생존편향 포함 참고치).</i>",
    ]
    send_telegram("\n".join(lines), parse_mode="HTML")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--days", type=int, default=240)
    p.add_argument("--max-stocks", type=int, default=120)
    args = p.parse_args()
    run_backtest(days=args.days, max_stocks=args.max_stocks)