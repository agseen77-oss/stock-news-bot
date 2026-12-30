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


REC_LOG_PATH = Path(__file__).with_name("recommendation_log.json")


def load_rec_log():
    if not REC_LOG_PATH.exists():
        return []
    try:
        data = json.loads(REC_LOG_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_rec_log(records):
    try:
        REC_LOG_PATH.write_text(json.dumps(records[-200:], ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        print(f"[rec_log save err] {type(e).__name__}")


HOLDING_STATS_MIN_RECORDS = 20
HOLDING_CHECK_DAYS = (1, 3, 5, 10, 15, 20)


def _update_daily_ret_map(rec, after_bars, entry):
    """추천일 이후 거래일별 종가 수익률(D+1 ~ D+20)을 daily_ret에 누적 저장."""
    if not after_bars or entry <= 0:
        return
    dmap = rec.get("daily_ret")
    if not isinstance(dmap, dict):
        dmap = {}
    for idx, b in enumerate(after_bars[:20], start=1):
        k = str(idx)
        close_px = float(b.get("close") or 0)
        if close_px > 0 and k not in dmap:
            dmap[k] = round((close_px / entry - 1) * 100, 2)
    rec["daily_ret"] = dmap


def _build_holding_period_stats(records):
    """추천 누적 20건 이상일 때 D+1/3/5/10/15/20 종가 기준 승률·평균수익 자동 표시."""
    total_n = len(records)
    if total_n < HOLDING_STATS_MIN_RECORDS:
        return [f"• 보유기간 분석: 자동 대기중 ({total_n}/{HOLDING_STATS_MIN_RECORDS}건 쌓이면 자동 활성)"]

    stats = []
    for d in HOLDING_CHECK_DAYS:
        k = str(d)
        vals = [
            float(r["daily_ret"][k])
            for r in records
            if isinstance(r.get("daily_ret"), dict) and k in r["daily_ret"]
        ]
        if len(vals) >= 3:
            win_pct = sum(1 for v in vals if v > 0) / len(vals) * 100.0
            avg_ret = sum(vals) / len(vals)
            stats.append((d, len(vals), win_pct, avg_ret))

    if not stats:
        return [f"• 보유기간 분석: 데이터 보정중 (누적 {total_n}건)"]

    out = ["", f"📈 <b>보유기간별 종가 승률 (자동 활성 · {total_n}건 기준)</b>"]
    row_items = [f"D+{d} {wp:.0f}%({ar:+.1f}%)" for d, _n, wp, ar in stats]
    for i in range(0, len(row_items), 3):
        out.append("• " + " | ".join(row_items[i : i + 3]))

    enough = [s for s in stats if s[1] >= 5]
    if enough:
        best_d, _bn, best_wp, best_ar = max(enough, key=lambda x: (x[2], x[3]))
        drop = next(
            (s for s in enough if s[0] > best_d and (s[2] < 50.0 or s[3] < 0)),
            None,
        )
        if drop:
            out.append(
                f"• 힌트: 평균 <b>D+{best_d}</b> 전후가 가장 강하고({best_wp:.0f}%), "
                f"<b>D+{drop[0]}</b>부터 탄력 약화({drop[2]:.0f}%)"
            )
        else:
            out.append(f"• 힌트: 현재 <b>D+{best_d}</b> 종가 승률이 가장 높음({best_wp:.0f}%)")
    return out


def update_rec_log_and_feedback(new_pick, market_blocked, kis_ctx=None):
    """이전 추천주들의 목표가/손절가 도달 여부를 추적하고 오늘의 1등 종목을 기록."""
    today_iso = now_kst().strftime("%Y-%m-%d")
    records = load_rec_log()

    for rec in records:
        st_cur = rec.get("status")
        if st_cur not in ("OPEN", "WIN"):
            continue
        code = str(rec.get("code") or "").zfill(6)
        entry = float(rec.get("entry_price") or 0)
        stop = float(rec.get("stop") or 0)
        target = float(rec.get("target") or 0)
        if not code or entry <= 0:
            continue
        bars = fetch_daily_bars(code, count=30)
        if not bars:
            continue
        after_bars = [b for b in bars if b["date"] > rec.get("date", "")]
        _update_daily_ret_map(rec, after_bars, entry)
        if after_bars:
            peak_hi = max(float(b.get("high") or b.get("close") or 0) for b in after_bars)
            if peak_hi > 0:
                prev_peak = float(rec.get("peak_ret_pct") or -999.0)
                rec["peak_ret_pct"] = round(max(prev_peak, (peak_hi / entry - 1) * 100), 2)
        if st_cur == "WIN":
            continue
        cur_px = bars[-1]["close"]
        if after_bars:
            for b in after_bars:
                if stop > 0 and b["low"] <= stop * 0.97:
                    exit_px = round(b["close"] if b["close"] <= stop * 0.97 else stop * 0.97)
                    rec["status"] = "LOSS"
                    rec["exit_reason"] = "급락이탈(-3%)"
                    rec["exit_date"] = b["date"]
                    rec["exit_price"] = exit_px
                    rec["last_price"] = exit_px
                    rec["last_ret_pct"] = round((exit_px / entry - 1) * 100, 2)
                    break
                if target > 0 and b["high"] >= target:
                    rec["status"] = "WIN"
                    rec["exit_reason"] = "목표달성"
                    rec["exit_date"] = b["date"]
                    rec["exit_price"] = target
                    rec["last_price"] = target
                    rec["last_ret_pct"] = round((target / entry - 1) * 100, 2)
                    break
                if stop > 0 and b["close"] <= stop:
                    exit_px = b["close"]
                    rec["status"] = "LOSS"
                    rec["exit_reason"] = "종가이탈"
                    rec["exit_date"] = b["date"]
                    rec["exit_price"] = exit_px
                    rec["last_price"] = exit_px
                    rec["last_ret_pct"] = round((exit_px / entry - 1) * 100, 2)
                    break
            if rec["status"] == "OPEN":
                rec["last_price"] = cur_px
                rec["last_ret_pct"] = round((cur_px / entry - 1) * 100, 2)
                if len(after_bars) >= 20:
                    rec["status"] = "EXPIRED"
                    rec["exit_date"] = bars[-1]["date"]
                    rec["exit_price"] = cur_px
        else:
            rec["last_price"] = cur_px
            rec["last_ret_pct"] = round((cur_px / entry - 1) * 100, 2)

    if new_pick and new_pick.get("price"):
        code = str(new_pick["code"]).zfill(6)
        entry_px = int(round(new_pick["price"]))
        target_px = int(round(new_pick["target2r"]))
        qty_val = int(new_pick.get("qty") or 1)
        existing = next((r for r in records if r.get("date") == today_iso and r.get("code") == code), None)
        # 최근 7일(약 5거래일) 내 동일 종목 중복 기록 방지
        dup_recent = False
        if existing is None:
            try:
                t_dt = datetime.strptime(today_iso, "%Y-%m-%d")
                for r in records:
                    if str(r.get("code") or "").zfill(6) != code:
                        continue
                    r_dt_s = str(r.get("date") or "")
                    if not r_dt_s:
                        continue
                    if (t_dt - datetime.strptime(r_dt_s, "%Y-%m-%d")).days <= 7:
                        dup_recent = True
                        break
            except Exception:
                pass
        # 목표가가 매수가 이하인 역전/추격 신호는 신규 기록 제외
        if target_px > entry_px and not dup_recent:
            fl = new_pick.get("fl") or {}
            fund = new_pick.get("fund") or {}
            payload = {
                "date": today_iso,
                "code": code,
                "name": new_pick["name"],
                "mode": "buy" if (new_pick.get("ready") and not market_blocked) else "watch",
                "market_blocked": bool(market_blocked),
                "entry_price": entry_px,
                "pref_low": int(round(new_pick["pref_low"])),
                "stop": int(round(new_pick["stop"])),
                "target": target_px,
                "qty": qty_val,
                "est_amt": entry_px * qty_val,
                "vol_ratio": round(float(new_pick.get("vol_ratio") or 0), 2),
                "vol_surge": bool(new_pick.get("vol_surge")),
                "near_high": bool(new_pick.get("near_high")),
                "foreign_3d": bool(fl.get("foreign_3d")),
                "inst_3d": bool(fl.get("inst_3d")),
                "per": fund.get("per"),
                "status": "OPEN",
                "last_price": entry_px,
                "last_ret_pct": 0.0,
            }
            if existing is not None:
                if existing.get("status") == "OPEN":
                    existing.update(payload)
            else:
                records.append(payload)

    # 20건 이상 누적 시, 과거 종료 종목 중 D+20 일별 종가가 덜 채워진 기록을 자동 보정
    if len(records) >= HOLDING_STATS_MIN_RECORDS:
        for rec in records:
            dmap = rec.get("daily_ret") if isinstance(rec.get("daily_ret"), dict) else {}
            if rec.get("status") == "OPEN" or len(dmap) >= 20:
                continue
            code = str(rec.get("code") or "").zfill(6)
            entry = float(rec.get("entry_price") or 0)
            if not code or entry <= 0:
                continue
            bars = fetch_daily_bars(code, count=60)
            if bars:
                after_bars = [b for b in bars if b["date"] > rec.get("date", "")]
                _update_daily_ret_map(rec, after_bars, entry)

    save_rec_log(records)

    return _build_rec_scoreboard_text(records, today_iso), records


def _build_rec_scoreboard_text(records, today_iso=None):
    """3/3 메시지용: 순번별 추천주 표(매수·목표·손절·결과)와 소수 둘째 자리 누적 성공률."""
    if not today_iso:
        today_iso = now_kst().strftime("%Y-%m-%d")
    total_n = len(records)
    lines = [
        f"<b>[스탁콤파스 3/3 · 추천주 누적 성적표] {today_iso[5:]}</b>",
        "",
    ]
    if total_n == 0:
        lines.append("• 아직 누적된 추천주 기록이 없습니다.")
        return "\n".join(lines)

    def _rec_size_and_pnl(rec):
        e = float(rec.get("entry_price") or 0)
        s = float(rec.get("stop") or 0)
        q = int(rec.get("qty") or 0)
        if q <= 0 and e > 0:
            risk = max(1.0, e - s) if (0 < s < e) else e * 0.05
            q = max(1, int(MAX_LOSS_PER_TRADE // risk))
        amt = int(round(e * q)) if (e > 0 and q > 0) else int(round(rec.get("est_amt") or 0))
        cur_p = float(rec.get("exit_price") or rec.get("last_price") or 0)
        if cur_p > 0 and e > 0 and q > 0:
            pnl = int(round((cur_p - e) * q))
        else:
            pnl = int(round(amt * float(rec.get("last_ret_pct") or 0.0) / 100.0))
        return q, amt, pnl

    realized_pnl_krw = sum(_rec_size_and_pnl(r)[2] for r in records if r.get("status") in ("WIN", "LOSS", "EXPIRED"))
    open_pnl_krw = sum(_rec_size_and_pnl(r)[2] for r in records if r.get("status") == "OPEN")
    total_pnl_krw = realized_pnl_krw + open_pnl_krw

    # 진행중(OPEN) 종목만 목록에 표시 (수익/손절/만료 종료 종목은 목록에서 빼고 하단 누적 통계에만 반영)
    open_recs = [r for r in records if r.get("status") == "OPEN"]
    done_recs_n = total_n - len(open_recs)
    if done_recs_n > 0:
        lines.append(f"<i>진행중 {len(open_recs)}건 표시 · 종료 {done_recs_n}건은 하단 누적 통계에 반영</i>")

    if not open_recs:
        lines.append("• 현재 진행 중인 추천주가 없습니다.")
    else:
        for no, r in enumerate(open_recs, start=1):
            d_short = str(r.get("date") or "")[5:]
            m_tag = "[매수]" if r.get("mode") == "buy" else "[관찰]"
            ret = float(r.get("last_ret_pct") or 0.0)
            entry = int(round(float(r.get("entry_price") or 0)))
            tgt = int(round(float(r.get("target") or 0)))
            stp = int(round(float(r.get("stop") or 0)))
            qty, amt, pnl = _rec_size_and_pnl(r)
            amt_txt = f"약 {amt // 10000:,}만" if amt >= 10000 else f"{amt:,}원"
            st_txt = f"⏳진행중 ({ret:+.1f}%)"

            if pnl > 0:
                p_dot, p_lbl = "🔴", "수익"
            elif pnl < 0:
                p_dot, p_lbl = "🔵", "손실"
            else:
                p_dot, p_lbl = "⚪", "보합"

            lines.append(
                f"<b>{no}.</b> {p_dot} {d_short} {m_tag} <b>{_esc(r.get('name', '-'))}</b> — {st_txt}\n"
                f"   매수 {entry:,} | 목표 {tgt:,} | 손절 {stp:,}\n"
                f"   추천 {qty:,}주({amt_txt}) | {p_lbl} <b>{pnl:+,}원</b>"
            )

    wins = sum(1 for r in records if r.get("status") == "WIN")
    losses = sum(1 for r in records if r.get("status") == "LOSS")
    opens = sum(1 for r in records if r.get("status") == "OPEN")
    done = wins + losses

    buy_w = sum(1 for r in records if r.get("mode") == "buy" and r.get("status") == "WIN")
    buy_l = sum(1 for r in records if r.get("mode") == "buy" and r.get("status") == "LOSS")
    watch_w = sum(1 for r in records if r.get("mode") != "buy" and r.get("status") == "WIN")
    watch_l = sum(1 for r in records if r.get("mode") != "buy" and r.get("status") == "LOSS")

    all_acc = f"<b>{wins / done * 100:.2f}%</b> ({wins}승 {losses}패)" if done > 0 else "집계 대기"
    buy_acc = f"<b>{buy_w / (buy_w + buy_l) * 100:.2f}%</b> ({buy_w}승 {buy_l}패)" if (buy_w + buy_l) > 0 else "대기중"
    watch_acc = f"<b>{watch_w / (watch_w + watch_l) * 100:.2f}%</b> ({watch_w}승 {watch_l}패)" if (watch_w + watch_l) > 0 else "집계중"

    lines.extend([
        "",
        f"📊 <b>누적 요약 (총 {total_n}개 종목)</b>",
        f"• 전체 성공률: {all_acc} · 진행중 {opens}건",
        f"• {'🔴' if total_pnl_krw >= 0 else '🔵'} 누적 가상손익: <b>{total_pnl_krw:+,}원</b> (확정 {realized_pnl_krw:+,}원 · 진행중 {open_pnl_krw:+,}원)",
        f"• 공식 [매수]: {buy_acc} | [관찰]: {watch_acc}",
    ])
    lines.extend(_build_holding_period_stats(records))
    return "\n".join(lines)


def _find_korean_font_path():
    """Linux/GitHub Actions(fonts-nanum 등) 한글 폰트 경로 탐색."""
    candidates = [
        "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf",
        "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/unfonts-core/UnDotum.ttf",
    ]
    for p in candidates:
        if os.path.exists(p):
            return p
    return None


def render_accuracy_chart(records, out_path="/tmp/accuracy_chart.png"):
    """종료된 추천주 종목별 손익 막대(빨강=수익/파랑=손실) + 누적 확정 손익선 PNG 생성."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib import font_manager
    except ImportError:
        return None

    settled = [r for r in (records or []) if r.get("status") in ("WIN", "LOSS", "EXPIRED")]
    if not settled:
        return None

    # 실제 종료일(exit_date) 기준 오름차순 정렬 (없으면 추천일 기준)
    settled.sort(key=lambda r: (str(r.get("exit_date") or r.get("date") or ""), str(r.get("date") or "")))

    def _calc_pnl_krw(rec):
        e = float(rec.get("entry_price") or 0)
        s = float(rec.get("stop") or 0)
        q = int(rec.get("qty") or 0)
        if q <= 0 and e > 0:
            risk = max(1.0, e - s) if (0 < s < e) else e * 0.05
            q = max(1, int(MAX_LOSS_PER_TRADE // risk))
        cur_p = float(rec.get("exit_price") or rec.get("last_price") or 0)
        if cur_p > 0 and e > 0 and q > 0:
            return int(round((cur_p - e) * q))
        amt = int(round(e * q)) if (e > 0 and q > 0) else int(round(rec.get("est_amt") or 0))
        return int(round(amt * float(rec.get("last_ret_pct") or 0.0) / 100.0))

    kr_font = _find_korean_font_path()
    fp = font_manager.FontProperties(fname=kr_font) if kr_font else None
    use_kr = fp is not None
    if use_kr:
        font_manager.fontManager.addfont(kr_font)
        plt.rcParams["font.family"] = fp.get_name()
        plt.rcParams["axes.unicode_minus"] = False

    # 최근 12건까지만 막대로 표시하되 누적 손익은 전체 종료 건 기준
    all_pnls = [_calc_pnl_krw(r) for r in settled]
    all_cum = []
    run = 0
    for v in all_pnls:
        run += v
        all_cum.append(run)

    show_start = max(0, len(settled) - 12)
    vis_recs = settled[show_start:]
    vis_pnls_k = [v / 1000.0 for v in all_pnls[show_start:]]
    vis_cum_k = [v / 1000.0 for v in all_cum[show_start:]]

    labels = []
    for i, r in enumerate(vis_recs, start=show_start + 1):
        dt_short = str(r.get("exit_date") or r.get("date") or "")[5:]
        nm = str(r.get("name") or f"#{i}")
        if use_kr:
            nm_disp = nm[:6]
            labels.append(f"{nm_disp}\n({dt_short})" if dt_short else nm_disp)
        else:
            labels.append(f"#{i}\n({dt_short})" if dt_short else f"#{i}")

    wins = sum(1 for r in settled if r.get("status") == "WIN")
    losses = sum(1 for r in settled if r.get("status") == "LOSS")
    done = wins + losses
    opens = sum(1 for r in (records or []) if r.get("status") == "OPEN")
    win_rate = (wins / done * 100.0) if done > 0 else 0.0
    total_pnl = all_cum[-1]

    bg, card_bg, grid_c, txt_c, muted_c = "#131722", "#181c27", "#2a2e39", "#e2e8f0", "#94a3b8"
    fig, ax = plt.subplots(figsize=(7.8, 4.2), dpi=140)
    fig.patch.set_facecolor(bg)
    ax.set_facecolor(card_bg)

    xs = list(range(len(labels)))
    bar_colors = ["#ef4444" if v >= 0 else "#3b82f6" for v in vis_pnls_k]

    ax.bar(
        xs, vis_pnls_k, width=0.52, color=bar_colors, alpha=0.88, zorder=3,
        label="종목별 손익" if use_kr else "Per-Trade P&L (k KRW)",
    )
    ax.axhline(0, color="#64748b", linewidth=1.0, zorder=2)
    ax.plot(
        xs, vis_cum_k, color="#fbbf24", linewidth=2.5, marker="o", markersize=7.2,
        markerfacecolor=bg, markeredgewidth=2.2, zorder=5,
        label="누적 확정 손익" if use_kr else "Cumulative P&L (k KRW)",
    )

    def _fmt_amt_k(vk):
        if use_kr:
            return f"{vk / 10.0:+.1f}만" if abs(vk) >= 10 else f"{vk:+.1f}천"
        return f"{vk:+.1f}k"

    for xi, val, cv in zip(xs, vis_pnls_k, vis_cum_k):
        txt_lbl = _fmt_amt_k(val)
        if val >= 0 and abs(cv - val) < 12:
            ax.text(xi, val * 0.55 if val > 18 else val + 4, txt_lbl, ha="center", va="center",
                    color="#ffffff" if val > 18 else "#fca5a5", fontsize=9, fontweight="bold",
                    fontproperties=fp, zorder=6)
        else:
            va = "bottom" if val >= 0 else "top"
            off = 3.5 if val >= 0 else -4.0
            ax.text(xi, val + off, txt_lbl, ha="center", va=va,
                    color="#fca5a5" if val >= 0 else "#93c5fd", fontsize=9, fontweight="bold",
                    fontproperties=fp, zorder=6)

    for xi, cv in enumerate(vis_cum_k):
        y_off = 12 if cv >= 0 else -14
        sum_prefix = "누적 " if use_kr else "Sum "
        ax.annotate(
            f"{sum_prefix}{_fmt_amt_k(cv)}", (xi, cv), xytext=(0, y_off),
            textcoords="offset points", ha="center", color="#fde68a", fontsize=8.3,
            fontweight="bold", fontproperties=fp,
            bbox=dict(boxstyle="round,pad=0.22", facecolor=bg, edgecolor="#fbbf24", alpha=0.92, lw=0.8),
            zorder=7,
        )

    ax.set_xticks(xs)
    ax.set_xticklabels(labels, color=txt_c, fontsize=9, fontproperties=fp)
    if fp:
        plt.setp(ax.get_yticklabels(), fontproperties=fp)
    ax.tick_params(axis="y", colors=muted_c, labelsize=8.5)
    if use_kr:
        ax.yaxis.set_major_formatter(lambda v, _: (f"{v / 10:+.0f}만" if abs(v) >= 10 else f"{v:+.0f}천") if v != 0 else "0")
    else:
        ax.yaxis.set_major_formatter(lambda v, _: f"{v:+.0f}k" if v != 0 else "0")

    span_min = min(min(vis_pnls_k), min(vis_cum_k), 0.0)
    span_max = max(max(vis_pnls_k), max(vis_cum_k), 0.0)
    pad = max(20.0, (span_max - span_min) * 0.22)
    ax.set_ylim(span_min - pad, span_max + pad * 1.15)
    ax.grid(axis="y", color=grid_c, linestyle="--", linewidth=0.7, zorder=0)
    for sp in ("top", "right"):
        ax.spines[sp].set_visible(False)
    for sp in ("left", "bottom"):
        ax.spines[sp].set_color("#334155")

    if use_kr:
        title = f"확정 손익 & 누적 추이  |  승률 {win_rate:.1f}% ({wins}승 {losses}패 · 진행중 {opens}건)"
        subtitle = f"누적 확정 손익: {total_pnl:+,.0f}원   (빨강=수익 · 파랑=손실 · 노랑=누적)"
    else:
        title = f"Settled P&L & Cumulative  |  Win Rate {win_rate:.1f}% (W{wins} / L{losses} / Open {opens})"
        subtitle = f"Realized Total: {total_pnl:+,.0f} KRW   (Red=Profit, Blue=Loss, Yellow=Cumulative)"

    fig.suptitle(title, color=txt_c, fontsize=11.2, fontweight="bold", y=0.96, fontproperties=fp)
    fig.text(0.5, 0.895, subtitle, ha="center", color=muted_c, fontsize=8.6, fontproperties=fp)
    leg = ax.legend(loc="upper right", facecolor=bg, edgecolor="#334155", fontsize=8.2, labelcolor=txt_c)
    if fp:
        for t in leg.get_texts():
            t.set_fontproperties(fp)

    plt.tight_layout(rect=[0, 0, 1, 0.88])
    plt.savefig(out_path, facecolor=bg)
    plt.close(fig)
    return out_path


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
        return {"ok": True, "level": level, "high_hits": high_hits[:3], "warn_hits": warn_hits[:3], "titles": titles[:3], "block": block}
    except Exception:
        return {"ok": False, "level": "확인불가", "high_hits": [], "warn_hits": [], "titles": [], "block": False}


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
        return {"ok": True, "level": level, "critical_hits": crit[:2], "warn_hits": warn[:2], "pos_hits": pos[:2], "titles": titles[:3], "block": block}
    except Exception:
        return {"ok": False, "level": "확인불가", "critical_hits": [], "warn_hits": [], "pos_hits": [], "titles": [], "block": False}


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
            try:
                mr = requests.get(f"https://m.stock.naver.com/api/stock/{code}/integration", headers=HEADERS, timeout=5)
                if mr.status_code == 200:
                    for info in (mr.json().get("totalInfos") or []):
                        k = str(info.get("code") or info.get("key") or "").upper()
                        v = _to_num(info.get("value"))
                        if k == "PER" and v is not None:
                            per = v
                        elif k == "ROE" and v is not None:
                            roe = v
            except Exception:
                pass
        if per is None and roe is None:
            return {"ok": False, "profitable": None, "per": None, "roe": None}
        profitable = ((per is None or per > 0) and (roe is None or roe > 0))
        return {"ok": True, "profitable": profitable, "per": per, "roe": roe}
    except Exception:
        return {"ok": False, "profitable": None, "per": None, "roe": None}


def _trim_company_summary(raw_sum):
    raw_sum = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", raw_sum or ""))).strip()
    if not raw_sum:
        return None
    sents = [s.strip() for s in re.split(r"(?<=[.다])\s+", raw_sum) if s.strip()]
    picked = ""
    for s in sents[:2]:
        if len(picked) + len(s) <= 135:
            picked = (picked + " " + s).strip()
        else:
            break
    return picked or (raw_sum[:130].rstrip() + "…")


def fetch_company_brief(code):
    """네이버 금융 PC/모바일 API에서 업종·기업개요·증권사 목표주가를 조회."""
    code = str(code).zfill(6)
    industry, summary, consensus_target, dividend_yield = None, None, None, None
    try:
        r = requests.get(f"https://finance.naver.com/item/main.naver?code={code}", headers=HEADERS, timeout=6)
        if r.status_code == 200:
            text = r.content.decode("euc-kr", "ignore")
            ind_m = re.search(r'sise_group_detail\.naver\?type=upjong[^>]*>([^<]+)</a>', text)
            if not ind_m:
                ind_m = re.search(r"업종명\s*:\s*<a[^>]*>([^<]+)</a>", text)
            if not ind_m:
                ind_m = re.search(r'<h4[^>]*class="h_sub[^"]*"[^>]*>.*?<a[^>]*>([^<]+)</a>', text, re.S)
            if ind_m:
                industry = html.unescape(re.sub(r"\s+", " ", ind_m.group(1))).strip()

            sum_m = re.search(r'<div[^>]+id="summary_info"[^>]*>(.*?)</div>', text, re.S | re.I)
            if sum_m:
                ps = [html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", p))).strip() for p in re.findall(r"<p[^>]*>(.*?)</p>", sum_m.group(1), re.S | re.I)]
                raw_sum = " ".join(p for p in ps if p) or sum_m.group(1)
                summary = _trim_company_summary(raw_sum)

            tgt_m = re.search(r"목표주가[^0-9]{0,40}([0-9,]{4,9})", text)
            if tgt_m:
                tv = _to_num(tgt_m.group(1))
                if tv and tv > 0:
                    consensus_target = tv

            dvr_m = re.search(r'id="_dvr"[^>]*>([^<]+)<', text)
            if dvr_m:
                dv = _to_num(dvr_m.group(1))
                if dv is not None and 0 < dv < 30:
                    dividend_yield = dv
    except Exception:
        pass

    if summary is None or industry is None or consensus_target is None or dividend_yield is None:
        try:
            mr = requests.get(f"https://m.stock.naver.com/api/stock/{code}/integration", headers=HEADERS, timeout=5)
            if mr.status_code == 200:
                js = mr.json()
                if consensus_target is None:
                    ci = js.get("consensusInfo") or {}
                    tv = _to_num(ci.get("priceTargetMean"))
                    if tv and tv > 0:
                        consensus_target = tv
                if summary is None:
                    for key in ("corporateOverview", "companySummary", "summary", "overview"):
                        if js.get(key):
                            summary = _trim_company_summary(str(js[key]))
                            if summary:
                                break
                if industry is None:
                    ind_v = js.get("industryName") or ((js.get("industryCompareInfo") or [{}])[0].get("industryName") if isinstance(js.get("industryCompareInfo"), list) and js.get("industryCompareInfo") else None)
                    if ind_v:
                        industry = str(ind_v).strip()
                if dividend_yield is None:
                    for info in (js.get("totalInfos") or []):
                        k_code = str(info.get("code") or "").upper()
                        k_name = str(info.get("key") or "")
                        if k_code in ("DIV", "DIVIDENDYIELD", "DIVIDENDYIELDRATIO") or "배당수익률" in k_name:
                            dv = _to_num(info.get("value"))
                            if dv is not None and 0 < dv < 30:
                                dividend_yield = dv
                                break
        except Exception:
            pass

    if summary is None or industry is None:
        try:
            wr = requests.get(
                f"https://navercomp.wisereport.co.kr/v2/company/c1010001.aspx?cmp_cd={code}",
                headers=HEADERS,
                timeout=6,
            )
            if wr.status_code == 200:
                wtxt = wr.text
                if summary is None:
                    cm = re.search(r'<div[^>]+class="cmp_comment"[^>]*>(.*?)</div>', wtxt, re.S | re.I)
                    if cm:
                        lis = [re.sub(r"<[^>]+>", "", li).strip() for li in re.findall(r"<li[^>]*>(.*?)</li>", cm.group(1), re.S | re.I)]
                        raw_w = " ".join(x for x in lis if x) or cm.group(1)
                        summary = _trim_company_summary(raw_w)
                if industry is None:
                    wm = re.search(r"WICS\s*:\s*([^<\n|]+)", wtxt) or re.search(r"업종\s*[:：]\s*([^<\n|]+)", wtxt)
                    if wm:
                        industry = html.unescape(re.sub(r"\s+", " ", wm.group(1))).strip()
        except Exception:
            pass

    if industry is None:
        try:
            br = requests.get(f"https://m.stock.naver.com/api/stock/{code}/basic", headers=HEADERS, timeout=4)
            if br.status_code == 200:
                bjs = br.json()
                ind_v = bjs.get("industryName") or bjs.get("sectorName")
                if ind_v:
                    industry = str(ind_v).strip()
        except Exception:
            pass

    return {"industry": industry, "summary": summary, "consensus_target": consensus_target, "dividend_yield": dividend_yield}


def _build_stock_briefing(cand, brief):
    """1등 종목에 대한 쉬운 기업 브리핑(사업·추천이유·뉴스·기대목표가) 생성."""
    if not cand:
        return ""
    parts = [f"<b>📋 {_esc(cand['name'])} 기업 브리핑</b>"]
    ind = (brief or {}).get("industry")
    summ = (brief or {}).get("summary")
    if summ:
        ind_prefix = f"[{_esc(ind)}] " if ind else ""
        parts.append(f"• <b>어떤 회사</b>: {ind_prefix}{_esc(summ)}")
    elif ind:
        parts.append(f"• <b>어떤 회사</b>: [{_esc(ind)}] 업종 상장사")

    reasons = ["160일 바닥 다진 뒤 추세선 돌파"]
    if cand.get("vol_surge"):
        reasons.append(f"거래량 평소 {cand.get('vol_ratio', 0):.1f}배 폭발")
    if cand.get("near_high"):
        reasons.append("신고가 부근 매물 돌파")
    fl = cand.get("fl") or {}
    if fl.get("foreign_3d") and fl.get("inst_3d"):
        reasons.append("외국인·기관 3일 연속 동반 매수")
    elif fl.get("foreign_3d"):
        reasons.append("외국인 3일 연속 매수")
    elif fl.get("inst_3d"):
        reasons.append("기관 3일 연속 매수")
    fund = cand.get("fund") or {}
    if fund.get("ok") and fund.get("profitable"):
        ft = "흑자기업"
        if fund.get("per"):
            ft += f"(PER {fund['per']:.1f}배)"
        reasons.append(ft)
    parts.append(f"• <b>추천 이유</b>: {', '.join(reasons)}")

    titles = ((cand.get("sn") or {}).get("titles") or [])[:2]
    if titles:
        parts.append(f"• <b>최근 뉴스</b>: {_esc(titles[0][:44])}")
        if len(titles) > 1:
            parts.append(f"  └ {_esc(titles[1][:44])}")
    else:
        parts.append("• <b>최근 뉴스</b>: 특이 악재·공시 없음")

    px = cand.get("price") or 0
    t2r = cand.get("target2r") or 0
    upside_2r = ((t2r / px - 1) * 100) if (px > 0 and t2r > 0) else 0
    outlook_txt = f"단기 매매 목표 {int(round(t2r)):,}원({upside_2r:+.1f}%)"
    fib = cand.get("fib_1618") or 0
    if fib and px > 0 and fib > max(px, t2r):
        up_f = (fib / px - 1) * 100
        outlook_txt += f" / 2차(피보나치 1.618) {int(round(fib)):,}원({up_f:+.1f}%)"
    ct = (brief or {}).get("consensus_target")
    if ct and px > 0 and ct > px:
        up_c = (ct / px - 1) * 100
        outlook_txt += f" / 증권가 평균 {int(round(ct)):,}원({up_c:+.1f}%)"
    parts.append(f"• <b>전망·기대치</b>: {outlook_txt}")
    dy = (brief or {}).get("dividend_yield")
    if dy is not None and dy >= 1.0:
        if dy >= 4.0:
            parts.append(f"• <b>배당 정보</b>: 💰고배당 연 <b>{dy:.2f}%</b> (하방 방어 유리)")
        else:
            parts.append(f"• <b>배당 정보</b>: 연 <b>{dy:.2f}%</b>")
    return "\n".join(parts)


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


def fetch_daily_bars(code, count=160):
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
    for page in range(1, min(pages, 16) + 1):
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
                f"https://query1.finance.yahoo.com/v8/finance/chart/{code}{suffix}?range=1y&interval=1d",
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
    px, open_px, day_pct, ma20, ma60, ma20_gap_pct, above_ma20, above_ma60 = None, None, None, None, None, None, None, None
    bars = fetch_daily_bars(code, count=80)
    if bars:
        px = bars[-1]["close"]
        open_px = bars[-1].get("open")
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
                kop = _to_num(out.get("stck_oprc"))
                kpct = _to_num(out.get("prdy_ctrt"))
                if kop and kop > 0:
                    open_px = kop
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

    auto_stop, auto_target = None, None
    if bars and px and px > 0:
        low20 = min(float(b["low"]) for b in bars[-20:] if b.get("low"))
        if 0 < low20 < px:
            auto_stop = low20
        hi60 = max(float(b["high"]) for b in bars[-60:] if b.get("high"))
        if ma60 and ma60 >= px * 1.03:
            auto_target = ma60
        elif hi60 and hi60 >= px * 1.03:
            auto_target = hi60
        elif auto_stop and (px - auto_stop) > 0:
            auto_target = px + 2.0 * (px - auto_stop)

    hold_td, hold_cal = count_hold_trading_days(bars, buy_date)
    return {
        "price": px,
        "open": open_px,
        "day_pct": day_pct,
        "ma20": ma20,
        "ma60": ma60,
        "ma20_gap_pct": ma20_gap_pct,
        "above_ma20": above_ma20,
        "above_ma60": above_ma60,
        "auto_stop": auto_stop,
        "auto_target": auto_target,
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
        return "🎯목표가 도달! 절반익절·20일선유지", 0
    if px and target and px >= target * 0.97:
        return "🟢목표가 근접·절반익절준비", 0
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
    valid = [x for x in holding_evals if x.get("kind") != "ETF" and x.get("price") and x.get("qty", 0) > 0 and x["weak_score"] > 0]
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
    """코스피(1~4p) + 코스닥(1~3p) 균형 탐색으로 시총 5천억~5조 / 주가 1만~5만원 풀 구성."""
    cands = []
    seen = set()
    for mkt, max_p, limit_n in (("KOSPI", 4, 65), ("KOSDAQ", 3, 55)):
        mkt_cnt = 0
        for page in range(1, max_p + 1):
            if mkt_cnt >= limit_n:
                break
            try:
                r = requests.get(
                    f"https://m.stock.naver.com/api/stocks/marketValue/{mkt}?page={page}&pageSize=100",
                    headers=HEADERS,
                    timeout=6,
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
                        if any(x in name for x in ("스팩", "ETN", "ETF", "리츠", "우B", "우C")) or name.endswith("우"):
                            continue
                        seen.add(code)
                        cands.append({"code": code, "name": name, "price": px, "cap": cap, "roe": 5.0})
                        mkt_cnt += 1
                        if mkt_cnt >= limit_n:
                            break
            except Exception as e:
                print(f"[m.stock err {mkt}] {type(e).__name__}")

    if cands:
        return cands[:120]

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
    return cands[:120]


def scan_breakout_candidates(kis_ctx=None, max_loss=MAX_LOSS_PER_TRADE):
    """app.py와 동일한 15~150일 전 A저점 -> 8% 반등 -> B저점 -> 첫 돌파일/재지지 판정."""
    pool = fetch_naver_candidates()
    chart_passed = []
    ma10_hits = []
    for c in pool:
        bars = fetch_daily_bars(c["code"], count=160)
        n = len(bars)
        if n < 80:
            continue
        cl = [b["close"] for b in bars]
        op = [b["open"] for b in bars]
        hi = [b["high"] for b in bars]
        lo = [b["low"] for b in bars]
        vol = [b["volume"] for b in bars]

        cur = cl[-1]
        prev_close = cl[-2]
        ma10 = sum(cl[-10:]) / 10.0
        ma10_prev5 = sum(cl[-15:-5]) / 10.0
        ma20 = sum(cl[-20:]) / 20.0
        ma20_prev5 = sum(cl[-25:-5]) / 20.0
        ma60 = sum(cl[-60:]) / 60.0
        ma60_prev20 = sum(cl[-80:-20]) / 60.0 if n >= 80 else sum(cl[-65:-5]) / 60.0

        if cur > op[-1] and ma10 > ma20 > ma60 and ma10 > ma10_prev5 and 0 <= (cur / ma10 - 1) * 100 <= 3.0:
            if min(lo[-3:]) <= ma10 * 1.015:
                ma10_hits.append(c["name"])

        # app.py _entry_gate 동일 A 피벗 탐색 (최근 15~150일 중 좌우 3봉 저점)
        piv = [i for i in range(max(3, n - 151), n - 15) if lo[i] == min(lo[i - 3 : i + 4])]
        if not piv:
            continue
        ai = min(piv, key=lambda i: lo[i])
        a_low = lo[ai]
        if a_low <= 0 or min(lo[ai + 1 :]) < a_low:
            continue

        peak_slice = hi[ai + 1 : n - 5]
        if not peak_slice:
            continue
        peak_rel = max(range(len(peak_slice)), key=lambda k: peak_slice[k])
        peak_i = ai + 1 + peak_rel
        peak = hi[peak_i]
        if (peak / a_low - 1) * 100 < 8.0:
            continue

        b_start = max(peak_i + 1, n - 61)
        b_end = n - 2
        if b_start >= b_end:
            continue
        b_rel = min(range(b_end - b_start + 1), key=lambda k: lo[b_start + k])
        bi = b_start + b_rel
        b_low = lo[bi]
        b_high = hi[bi]
        if b_low < a_low or b_low > a_low * 1.25:
            continue

        confirm_line = max(b_high, ma20)
        if confirm_line <= b_low:
            continue

        ma20_up = bool(ma20 > ma20_prev5)
        ma60_up = bool(ma60 > ma60_prev20)
        above20 = bool(cur >= ma20)
        above60 = bool(cur >= ma60)
        if not (above60 and ma20_up):
            continue

        risk = max(cur, confirm_line) - b_low
        if risk <= 0 or (max(cur, confirm_line) / b_low - 1) * 100 > 12.0:
            continue

        vmed = sorted(vol[-21:-1])[10] if n >= 21 else 0
        vol_ratio = (vol[-1] / vmed) if vmed > 0 else 0.0
        vol_ok = bool(vmed > 0 and vol_ratio >= 0.8)
        vol_surge = bool(vol_ratio >= 1.8)
        high_160 = max(hi) if hi else 0
        near_high = bool(high_160 > 0 and cur >= high_160 * 0.94)
        confirmed = bool(cur >= confirm_line and cur > op[-1])
        fresh_breakout = bool(prev_close < confirm_line <= cur)
        preferred_cap = confirm_line * 1.015
        chase_cap = confirm_line * 1.03
        retest_ok = bool((not fresh_breakout) and lo[-1] <= preferred_cap and confirmed)

        ready = bool(confirmed and (not fresh_breakout) and retest_ok and cur <= preferred_cap and ma20_up and ma60_up and above60 and vol_ok)
        if cur > chase_cap:
            status_txt = "추격금지(급등)"
        elif fresh_breakout and confirmed:
            status_txt = "돌파확인·재지지대기"
        elif confirmed and cur > preferred_cap:
            status_txt = "재지지대기"
        elif not confirmed:
            status_txt = f"대기 ({int(round(confirm_line)):,}원 돌파 시)"
        elif not vol_ok:
            status_txt = "거래량 부족 대기"
        else:
            status_txt = "오늘 매수검토"

        chart_score = (
            (8 if ma20_up else 0)
            + (7 if ma60_up else 0)
            + (7 if above20 else 0)
            + (5 if above60 else 0)
            + (7 if b_low <= a_low * 1.08 else (4 if b_low <= a_low * 1.15 else 1))
            + (8 if vol_surge else (4 if vol_ratio >= 1.3 else (2 if vol_ok else 0)))
            + (6 if near_high else 0)
            + (8 if (confirmed and cur <= chase_cap) else 0)
        )
        fib_1618 = b_low + (peak - a_low) * 1.618 if peak > a_low else 0.0
        chart_passed.append({
            "c": c,
            "bars": bars,
            "cur": cur,
            "b_low": b_low,
            "fib_1618": fib_1618,
            "confirm_line": confirm_line,
            "preferred_cap": preferred_cap,
            "risk": risk,
            "ready": ready,
            "status_txt": status_txt,
            "chart_score": chart_score,
            "vol_ratio": vol_ratio,
            "vol_surge": vol_surge,
            "near_high": near_high,
        })

    chart_passed.sort(key=lambda x: x["chart_score"], reverse=True)
    ready_hits = []
    watch_hits = []
    for item in chart_passed[:5]:
        c = item["c"]
        sn = fetch_stock_news_risk(c["code"])
        if sn.get("block"):
            continue
        fund = fetch_stock_fundamentals_naver(c["code"])
        if not fund.get("ok") and c.get("roe"):
            fund = {"ok": True, "profitable": bool(c["roe"] > 0), "per": None, "roe": c["roe"]}
        if fund.get("ok") and fund.get("profitable") is False:
            continue
        fl = fetch_stock_flow_streak(c["code"], kis_ctx)

        roe_val = fund.get("roe") if fund.get("roe") is not None else c["roe"]
        entry_ref = item["cur"] if item["ready"] else item["confirm_line"]
        entry_risk = max(1.0, entry_ref - item["b_low"])
        qty = max(1, int(max_loss // entry_risk))
        score = item["chart_score"] + min(20.0, max(0.0, roe_val)) + (10 if fl.get("foreign_3d") else 0) + (10 if fl.get("inst_3d") else 0) + (5 if sn.get("pos_hits") else 0)

        rec = {
            "code": c["code"],
            "name": c["name"],
            "price": item["cur"],
            "pref_low": item["confirm_line"],
            "pref_high": item["preferred_cap"],
            "stop": item["b_low"],
            "target2r": entry_ref + 2 * entry_risk,
            "qty": qty,
            "est_amt": int(round(qty * entry_ref)),
            "est_loss": int(round(qty * entry_risk)),
            "ready": item["ready"],
            "status_txt": item["status_txt"],
            "fund": fund,
            "sn": sn,
            "fl": fl,
            "score": score,
            "bars": item["bars"],
            "vol_ratio": item.get("vol_ratio", 0.0),
            "vol_surge": item.get("vol_surge", False),
            "near_high": item.get("near_high", False),
            "fib_1618": item.get("fib_1618", 0.0),
        }
        watch_hits.append(rec)
        if item["ready"]:
            ready_hits.append(rec)

    ready_hits.sort(key=lambda x: x["score"], reverse=True)
    watch_hits.sort(key=lambda x: x["score"], reverse=True)
    best_watch = watch_hits[0] if watch_hits else None
    return ready_hits[:2], best_watch, len(pool), ma10_hits[:3]


def render_candidate_chart(cand, out_path="/tmp/top_cand_chart.png"):
    """1등 종목 최근 80일 캔들 + 20/60일선 + 추천매수/손절/목표선 PNG 생성."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.patches import Rectangle
    except ImportError:
        print("[SKIP] matplotlib not installed")
        return None

    bars = cand.get("bars") or []
    if len(bars) < 25:
        return None

    cl_all = [b["close"] for b in bars]
    ma20_all = [sum(cl_all[max(0, i - 19) : i + 1]) / min(20, i + 1) if i >= 19 else None for i in range(len(bars))]
    ma60_all = [sum(cl_all[max(0, i - 59) : i + 1]) / min(60, i + 1) if i >= 59 else None for i in range(len(bars))]

    view_n = min(80, len(bars))
    vb = bars[-view_n:]
    v20 = ma20_all[-view_n:]
    v60 = ma60_all[-view_n:]

    fig, ax = plt.subplots(figsize=(8.2, 4.4), dpi=130)
    fig.patch.set_facecolor("#0e1117")
    ax.set_facecolor("#161b22")

    for i, b in enumerate(vb):
        color = "#ef5350" if b["close"] >= b["open"] else "#42a5f5"
        ax.plot([i, i], [b["low"], b["high"]], color=color, linewidth=1.0, zorder=2)
        body_lo = min(b["open"], b["close"])
        body_h = max(abs(b["close"] - b["open"]), (b["high"] - b["low"]) * 0.04, 1.0)
        ax.add_patch(Rectangle((i - 0.32, body_lo), 0.64, body_h, facecolor=color, edgecolor=color, zorder=3))

    x_idx = list(range(view_n))
    x20 = [i for i, v in zip(x_idx, v20) if v is not None]
    y20 = [v for v in v20 if v is not None]
    x60 = [i for i, v in zip(x_idx, v60) if v is not None]
    y60 = [v for v in v60 if v is not None]
    if x20:
        ax.plot(x20, y20, color="#38bdf8", linewidth=1.4, label="20MA", zorder=4)
    if x60:
        ax.plot(x60, y60, color="#c084fc", linewidth=1.4, label="60MA", zorder=4)

    ax.axhline(cand["target2r"], color="#4ade80", linestyle="--", linewidth=1.2, label=f"Target {int(round(cand['target2r'])):,}")
    ax.axhline(cand["pref_low"], color="#facc15", linestyle=":", linewidth=1.3, label=f"Entry {int(round(cand['pref_low'])):,}")
    ax.axhline(cand["stop"], color="#f87171", linestyle="--", linewidth=1.2, label=f"Stop {int(round(cand['stop'])):,}")

    step = max(1, view_n // 5)
    ticks = list(range(0, view_n, step))
    ax.set_xticks(ticks)
    ax.set_xticklabels([vb[t]["date"][5:] for t in ticks], color="#9ca3af", fontsize=8)
    ax.tick_params(axis="y", colors="#9ca3af", labelsize=8)
    ax.grid(color="#2a3140", linestyle="-", linewidth=0.5, alpha=0.6)
    for sp in ("top", "right"):
        ax.spines[sp].set_visible(False)
    for sp in ("bottom", "left"):
        ax.spines[sp].set_color("#374151")

    ax.set_title(
        f"{cand['code']} (80D) | Now {int(round(cand['price'])):,} | Entry {int(round(cand['pref_low'])):,} | Stop {int(round(cand['stop'])):,}",
        color="#f3f4f6",
        fontsize=10,
        pad=10,
    )
    ax.legend(loc="upper left", fontsize=7.5, facecolor="#0e1117", edgecolor="#374151", labelcolor="#e5e7eb", ncol=3)
    plt.tight_layout()
    plt.savefig(out_path, facecolor=fig.get_facecolor())
    plt.close(fig)
    return out_path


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


def send_telegram_photo(img_path, caption, parse_mode="HTML"):
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id or not img_path or not os.path.exists(img_path):
        return False
    with open(img_path, "rb") as f:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendPhoto",
            data={"chat_id": chat_id, "caption": caption, "parse_mode": parse_mode},
            files={"photo": f},
            timeout=15,
        )
    print(f"Telegram photo status={r.status_code}")
    return r.status_code == 200


def _format_candidate_block(x, prefix="•"):
    ftag = "외인·기관 매수" if (x["fl"].get("foreign_3d") and x["fl"].get("inst_3d")) else ("외국인 매수" if x["fl"].get("foreign_3d") else ("기관 매수" if x["fl"].get("inst_3d") else "수급 보통"))
    fund_tag = "흑자기업" if (x["fund"].get("ok") and x["fund"].get("profitable")) else ("적자 주의" if x["fund"].get("ok") else "재무 확인중")
    momentum_tags = []
    if x.get("vol_surge"):
        momentum_tags.append(f"🔥거래량 {x.get('vol_ratio', 0):.1f}배")
    if x.get("near_high"):
        momentum_tags.append("🏔신고가권")
    mom_str = (" · " + " · ".join(momentum_tags)) if momentum_tags else ""
    q_tot = max(1, int(x.get("qty") or 1))
    q1 = max(1, (q_tot + 1) // 2)
    q2 = max(0, q_tot - q1)
    if q2 > 0:
        split_buy = f"  분할매수: 1차 {q1}주(50%) → 지지·상승 시 2차 {q2}주(50%)"
    else:
        split_buy = f"  분할매수: 1주 단위라 1회({q1}주) 진입"
    return (
        f"{prefix} <b>{_esc(x['name'])}</b>({x['code']}) {int(round(x['price'])):,}원 [{_esc(x['status_txt'])}]\n"
        f"  {fund_tag} · {ftag}{mom_str} | 추천 매수가 {int(round(x['pref_low'])):,}~{int(round(x['pref_high'])):,}원\n"
        f"  손절가 {int(round(x['stop'])):,}원 (깨면 매도) / 목표가 {int(round(x['target2r'])):,}원\n"
        f"  권장 {q_tot}주 (약 {x['est_amt'] // 10000:,}만원 · 손절시 -{x['est_loss']:,}원)\n"
        f"{split_buy}\n"
        f"  분할매도: 목표가 도달 시 50% 익절 → 잔여분 본전 보호(20일선 유지)"
    )


def fetch_kr_index_quote(sym="^KS11"):
    """네이버 모바일 API(1순위)에서 코스피/코스닥 실시간 지수 및 전일 대비 등락률 반환."""
    idx_code = "KOSDAQ" if sym == "^KQ11" else "KOSPI"
    try:
        r = requests.get(
            f"https://m.stock.naver.com/api/index/{idx_code}/basic",
            headers={"User-Agent": HEADERS["User-Agent"], "Referer": "https://m.stock.naver.com/"},
            timeout=6,
        )
        if r.status_code == 200:
            d = r.json() or {}
            px = _to_num(d.get("closePrice"), None)
            pct = _to_num(d.get("fluctuationsRatio"), None)
            if px is not None and px > 0:
                if pct is None:
                    diff = _to_num(d.get("compareToPreviousClosePrice"), None)
                    if diff is not None and (px - diff) > 0:
                        pct = diff / (px - diff) * 100.0
                return px, pct
    except Exception:
        pass

    # 보조: Yahoo Finance (직전 거래일 날짜가 오늘보다 이전인 가장 최신 종가와 비교)
    try:
        r = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=10d&interval=1d",
            headers=HEADERS,
            timeout=6,
        )
        res = (r.json().get("chart", {}).get("result") or [{}])[0]
        meta = res.get("meta") or {}
        ts_list = res.get("timestamp") or []
        cl = ((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
        today_iso = now_kst().strftime("%Y-%m-%d")
        prev_close = None
        for ts, c in zip(ts_list, cl):
            if c is None:
                continue
            dt_iso = datetime.fromtimestamp(ts, tz=KST).strftime("%Y-%m-%d")
            if dt_iso < today_iso:
                prev_close = float(c)
        cur_px = _to_num(meta.get("regularMarketPrice"), None)
        if cur_px is None:
            vals = [float(c) for c in cl if c is not None]
            cur_px = vals[-1] if vals else None
        if cur_px is not None and prev_close and prev_close > 0:
            return cur_px, (cur_px / prev_close - 1) * 100.0
        if cur_px is not None:
            return cur_px, None
    except Exception:
        pass
    return None, None


_ETF_EXCLUDE_KW = (
    "스팩", "ETN", "ETF", "KODEX", "TIGER", "ACE", "SOL", "KBSTAR",
    "ARIRANG", "RISE", "PLUS", "KIWOOM", "1Q ", "HANARO", "KOSEF",
    "TIMEFOLIO", "WON ", "KoAct", "레버리지", "인버스", "선물", "단일종목",
    "액티브", "채권", "국고채", "머니마켓", "리츠",
)

_THEME_RULES = [
    ("희토류·소재", ("희토류", "페라이트", "마그네트", "자석", "유니온머티리얼", "유니온")),
    ("지주사", ("홀딩스", "지주")),
    ("반도체·장비", ("반도체", "PCB", "기판", "웨이퍼", "HBM", "디아이", "대덕전자", "코리아써키트")),
    ("철강", ("철강", "제강", "강관", "강선", "영흥", "세아제강")),
    ("전력·인프라", ("전선", "변압기", "전기장비", "전력", "송전", "배전")),
    ("제약·바이오", ("제약", "바이오", "신약", "의약", "약품", "에피스")),
    ("화학·소재", ("화학", "케미칼", "석유화학", "머트리얼", "소재")),
    ("자동차·부품", ("자동차", "부품", "공조", "모빌리티", "타이어")),
    ("조선·방산", ("조선", "방산", "항공", "해양", "엔진")),
    ("금융·보험", ("카드", "증권", "은행", "금융", "보험", "화재", "생명")),
]


_THEME_PEER_MAP = {
    "희토류·소재": [("075970", "동국알앤에스"), ("285490", "노바텍"), ("011230", "삼화전자"), ("000910", "유니온")],
    "전력·인프라": [("033100", "제룡전기"), ("001440", "대한전선"), ("298040", "효성중공업"), ("103590", "일진전기"), ("010120", "LS ELECTRIC")],
    "철강": [("005490", "POSCO홀딩스"), ("004020", "현대제철"), ("001230", "동국홀딩스"), ("306200", "세아제강지주")],
    "지주사": [("027410", "BGF"), ("072710", "농심홀딩스"), ("004990", "롯데지주"), ("005440", "현대지에프홀딩스")],
    "반도체·장비": [("005930", "삼성전자"), ("000660", "SK하이닉스"), ("042700", "한미반도체"), ("067310", "하나마이크론")],
    "건설": [("000720", "현대건설"), ("047040", "대우건설"), ("375500", "DL이앤씨"), ("028260", "삼성물산")],
    "제약·바이오": [("068270", "셀트리온"), ("207940", "삼성바이오로직스"), ("128940", "한미약품"), ("000100", "유한양행")],
    "조선·방산": [("329180", "HD현대중공업"), ("042660", "한화오션"), ("012450", "한화에어로스페이스"), ("079550", "LIG넥스원")],
    "자동차·부품": [("005380", "현대차"), ("000270", "기아"), ("012330", "현대모비스"), ("018880", "한온시스템")],
    "화학·소재": [("051910", "LG화학"), ("011170", "롯데케미칼"), ("011780", "금호석유"), ("009830", "한화솔루션")],
    "금융·보험": [("105560", "KB금융"), ("055550", "신한지주"), ("029780", "삼성카드"), ("005830", "DB손해보험")],
}


def _find_theme_laggards(theme_name, exclude_codes, limit=2):
    """강세 테마 내 최근 5·10거래일 기준으로도 진짜 덜 오른·저평가(흑자·저PER 우선) 종목 탐색."""
    peers = _THEME_PEER_MAP.get(theme_name) or []
    candidates = []
    for code, name in peers:
        if code in exclude_codes:
            continue
        try:
            bars = fetch_daily_bars(code, count=25)
            if not bars or len(bars) < 6:
                continue
            cl_now = float(bars[-1]["close"] or 0)
            cl_prev = float(bars[-2]["close"] or 0)
            cl_5 = float(bars[-6]["close"] or 0)
            if cl_now <= 0 or cl_prev <= 0 or cl_5 <= 0:
                continue
            pct = (cl_now / cl_prev - 1.0) * 100.0
            ret5d = (cl_now / cl_5 - 1.0) * 100.0
            ret10d = ((cl_now / float(bars[-11]["close"]) - 1.0) * 100.0) if (len(bars) >= 11 and float(bars[-11]["close"] or 0) > 0) else ret5d

            # 오늘 급등(+3%↑)뿐 아니라 최근 5일(+4%↑)·10일(+8%↑) 이미 오른 종목 제외
            if not (-5.0 <= pct <= 3.0):
                continue
            if ret5d > 4.0 or ret10d > 8.0:
                continue

            per = None
            try:
                fund = fetch_stock_fundamentals_naver(code) or {}
                p_val = fund.get("per")
                if p_val and 0 < float(p_val) < 100:
                    per = float(p_val)
            except Exception:
                pass

            # 저PER 흑자(PER <= 20) 우선 -> 최근 5거래일 덜 오른 순 -> 당일 등락률 순
            sort_key = (0 if (per is not None and per <= 20) else 1, ret5d, pct)
            candidates.append((sort_key, pct, ret5d, name, int(round(cl_now)), per))
        except Exception:
            continue
    candidates.sort(key=lambda x: x[0])
    return [(pct, ret5d, name, px, per) for _sk, pct, ret5d, name, px, per in candidates[:limit]]


def _classify_stock_theme(name, industry="", summary=""):
    """종목명·네이버 업종을 우선 기준으로 분류하고, 기업개요는 희토류/전력 등 핵심 키워드만 보조 사용."""
    name_s = str(name or "")
    ind_s = str(industry or "")
    head = f"{name_s} {ind_s}"
    blob = f"{head} {str(summary or '')[:120]}"

    # 1) 종목명 직접 판별 (가장 정확)
    if any(k in name_s for k in ("유니온머티리얼", "유니온", "삼화전자")):
        return "희토류·소재"
    if any(k in name_s for k in ("에코에너지", "전선", "변압기", "한전기술", "제룡전기", "효성중공업", "일진전기")):
        return "전력·인프라"
    if any(k in name_s for k in ("건설",)):
        return "건설"
    if any(k in name_s for k in ("기계",)):
        return "기계·장비"
    if any(k in name_s for k in ("홀딩스", "지주")) or name_s in ("BGF", "GS", "LS", "CJ", "두산", "웅진"):
        return "지주사"

    # 2) 종목명 + 네이버 업종 기준 매칭
    for label, kws in _THEME_RULES:
        if any(k in head for k in kws):
            return label

    # 3) 보조: 기업개요에서는 오분류가 적은 핵심 테마만 확인
    for label, kws in (
        ("희토류·소재", ("희토류", "페라이트", "마그네트")),
        ("반도체·장비", ("반도체", "HBM", "웨이퍼", "PCB")),
        ("전력·인프라", ("초고압", "변압기", "송전", "배전", "원전")),
        ("철강", ("철강", "제강", "강관", "강선")),
    ):
        if any(k in blob for k in kws):
            return label

    return ind_s or "기타"


def _fetch_naver_movers(direction="up", market="KOSPI", limit=10):
    """네이버 모바일 API에서 당일 상승(up)/하락(down) 상위 순수 보통주 수집 (ETF·레버리지 제외)."""
    out = []
    seen = set()
    try:
        r = requests.get(
            f"https://m.stock.naver.com/api/stocks/{direction}/{market}?page=1&pageSize=50",
            headers=HEADERS,
            timeout=6,
        )
        if r.status_code != 200:
            return []
        for s in (r.json().get("stocks") or []):
            code = str(s.get("itemCode") or "").zfill(6)
            name = str(s.get("stockName") or "").strip()
            if not code or not name or code in seen:
                continue
            if any(x in name for x in _ETF_EXCLUDE_KW):
                continue
            if name.endswith(("우", "우B", "우C", "1우", "2우B", "3우B")):
                continue
            px = _to_num(s.get("closePrice"))
            pct = _to_num(s.get("fluctuationsRatio"))
            if px is None or pct is None or px < 1000:
                continue
            seen.add(code)
            out.append({"code": code, "name": name, "price": px, "pct": pct})
            if len(out) >= limit:
                break
    except Exception:
        pass
    return out


def _group_theme_lines(items):
    """종목 리스트를 테마별로 묶어 가독성 높은 요약 줄 리스트 반환."""
    buckets = {}
    for it in items:
        th = it.get("theme") or "기타"
        buckets.setdefault(th, []).append(it)
    ordered = sorted(buckets.items(), key=lambda kv: (-len(kv[1]), -abs(kv[1][0]["pct"])))
    lines = []
    for th, grp in ordered:
        if th == "기타" and len(grp) == 1 and len(ordered) > 3:
            continue
        names_txt = ", ".join(f"{_esc(x['name'])}({x['pct']:+.1f}%)" for x in grp[:4])
        if len(grp) > 4:
            names_txt += f" 외 {len(grp)-4}"
        lines.append(f"• <b>{_esc(th)}</b>: {names_txt}")
    return lines or ["• 분산(특정 테마 쏠림 없음)"]


def build_close_sector_report(now_dt=None):
    """15:15 장 마감용: ETF·레버리지 제외 순수 개별주 강세/약세 10 + 테마별 묶음 요약 + 원인 뉴스."""
    now_dt = now_dt or now_kst()
    ups = _fetch_naver_movers("up", "KOSPI", limit=10)
    downs = _fetch_naver_movers("down", "KOSPI", limit=10)
    if not ups and not downs:
        return None

    def _enrich(items):
        for idx, item in enumerate(items[:10]):
            brief = fetch_company_brief(item["code"]) or {}
            item["theme"] = _classify_stock_theme(
                item["name"], brief.get("industry", ""), brief.get("summary", "")
            )
            reason = ""
            if idx < 4:
                sn = fetch_stock_news_risk(item["code"])
                titles = sn.get("titles") or []
                if titles:
                    reason = titles[0][:30]
            item["reason"] = reason

    _enrich(ups)
    _enrich(downs)

    up_theme_lines = _group_theme_lines(ups[:10])
    dn_theme_lines = _group_theme_lines(downs[:10])

    up_lines = [
        f"• {idx+1}. <b>{_esc(x['name'])}</b> ({x['pct']:+.1f}%)"
        + (f" — {_esc(x['reason'])}" if x.get("reason") else "")
        for idx, x in enumerate(ups[:10])
    ]
    down_lines = [
        f"• {idx+1}. <b>{_esc(x['name'])}</b> ({x['pct']:+.1f}%)"
        + (f" — {_esc(x['reason'])}" if x.get("reason") else "")
        for idx, x in enumerate(downs[:10])
    ]

    lines = [
        f"<b>[스탁콤파스 마감 · 강세/약세 &amp; 섹터] {now_dt.strftime('%m-%d %H:%M')}</b>",
        "",
        "🟢 <b>강세 쪽 (돈 몰린 테마)</b>",
        *up_theme_lines,
        "",
        "🔴 <b>약세 쪽 (돈 빠진 테마)</b>",
        *dn_theme_lines,
        "",
        "<b>▲ 강세(매수세 유입) 상위 10</b>",
        *up_lines,
        "",
        "<b>▼ 약세(매도세 유입) 상위 10</b>",
        *down_lines,
        "",
    ]

    # 자연스러운 마감 브리핑 문장 생성 (실제 수집된 테마·종목·뉴스 제목 기반)
    def _top_theme_phrases(items, max_themes=3):
        buckets = {}
        for it in items:
            th = it.get("theme") or "기타"
            if th == "기타":
                continue
            buckets.setdefault(th, []).append(it)
        ordered = sorted(buckets.items(), key=lambda kv: (-len(kv[1]), -abs(kv[1][0]["pct"])))
        phrases = []
        th_names = [kv[0] for kv in ordered[:max_themes]]
        for th, grp in ordered[:max_themes]:
            names = ", ".join(x["name"] for x in grp[:3])
            phrases.append(f"<b>{_esc(th)}</b>({_esc(names)})")
        return phrases, th_names

    up_phrases, top_up_themes = _top_theme_phrases(ups[:10], max_themes=3)
    dn_phrases, top_dn_themes = _top_theme_phrases(downs[:10], max_themes=2)
    top_up_th = top_up_themes[0] if top_up_themes else ""
    top_dn_th = top_dn_themes[0] if top_dn_themes else ""

    up_reason_item = next((x for x in ups[:5] if x.get("reason")), None)
    dn_reason_item = next((x for x in downs[:5] if x.get("reason")), None)

    brief_lines = ["", "💬 <b>오늘의 마감 브리핑</b>"]
    if up_phrases:
        brief_lines.append(f"오늘 강세는 {', '.join(up_phrases)} 쪽이 주도했습니다.")
    if up_reason_item:
        brief_lines.append(
            f"• 강세 이슈: <b>{_esc(up_reason_item['name'])}</b> — {_esc(up_reason_item['reason'])}"
        )
    else:
        brief_lines.append("• 강세 이슈: 뚜렷한 단일 뉴스보다 테마 수급 유입·순환매 영향으로 보입니다.")

    if dn_phrases:
        brief_lines.append(f"약세는 {', '.join(dn_phrases)} 쪽이 두드러졌습니다.")
    if dn_reason_item:
        brief_lines.append(
            f"• 약세 이슈: <b>{_esc(dn_reason_item['name'])}</b> — {_esc(dn_reason_item['reason'])}"
        )
    else:
        brief_lines.append("• 약세 이슈: 뚜렷한 단일 악재보다 차익 실현·매도세 유입 영향으로 보입니다.")

    if top_up_themes:
        used_codes = {str(x.get("code") or "").zfill(6) for x in ups[:10]}
        lag_rows = []
        for th_name in top_up_themes[:3]:
            if th_name not in _THEME_PEER_MAP:
                continue
            lags = _find_theme_laggards(th_name, used_codes, limit=2)
            if lags:
                parts = [
                    f"{_esc(n)}(오늘 {pc:+.1f}% · 5일 {r5:+.1f}%" + (f" · PER {per:.1f}" if per else "") + ")"
                    for pc, r5, n, _px, per in lags
                ]
                lag_rows.append(f"  - <b>{_esc(th_name)}</b>: " + ", ".join(parts))
        if lag_rows:
            brief_lines.append("• 내일 순환매·저평가 관심 (테마별 덜 오른 종목):")
            brief_lines.extend(lag_rows)
            if top_dn_th:
                brief_lines.append(f"• 약세 <b>{_esc(top_dn_th)}</b> 쪽은 낙폭 진정 여부를 함께 체크해 보세요.")
        else:
            brief_lines.append(
                f"• 내일 전망 체크: 강세 <b>{_esc(top_up_th)}</b> 거래량이 이어지는지와 "
                + (f"약세 <b>{_esc(top_dn_th)}</b>의 낙폭 진정 여부를 함께 살펴보세요." if top_dn_th else "단기 과열 여부를 함께 살펴보세요.")
            )
    else:
        brief_lines.append("• 내일 전망 체크: 강세 상위 종목의 거래량 유지 여부와 수급 순환매를 살펴보세요.")

    lines.extend(brief_lines)
    return "\n".join(lines)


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

    kis_ctx = get_kis_token()
    lead_hits = []
    holding_evals = []
    holding_blocks = []
    total_cost = 0
    total_eval = 0
    total_day_pnl = 0
    day_up_cnt = 0
    day_dn_cnt = 0
    day_flat_cnt = 0

    for h in holdings:
        snap = fetch_stock_snapshot(h["code"], kis_ctx, buy_date=h.get("buy_date"))
        sn = fetch_stock_news_risk(h["code"])
        fl = fetch_stock_flow_streak(h["code"], kis_ctx) if h.get("kind") != "ETF" else {"ok": False}

        px, dp, gap20 = snap["price"], snap["day_pct"], snap.get("ma20_gap_pct")
        qty = int(h.get("qty") or 0)
        avg = float(h.get("avg") or 0)
        px_txt = f"{int(round(px)):,}원" if px else "-"
        if dp is None:
            dp_txt = "-"
        elif dp > 0:
            day_up_cnt += 1
            dp_txt = f"🔺{dp:+.1f}%"
        elif dp < 0:
            day_dn_cnt += 1
            dp_txt = f"🔹{dp:+.1f}%"
        else:
            day_flat_cnt += 1
            dp_txt = f"{dp:+.1f}%"
        avg_ret_val = (px / avg - 1) * 100 if (px and avg) else None
        avg_ret = f"{avg_ret_val:+.1f}%" if avg_ret_val is not None else "-"

        cost_amt = int(round(avg * qty)) if (avg and qty) else 0
        eval_amt = int(round(px * qty)) if (px and qty) else 0
        pnl_amt = eval_amt - cost_amt if (eval_amt and cost_amt) else None
        if eval_amt and cost_amt:
            total_cost += cost_amt
            total_eval += eval_amt
            if dp is not None and (1 + dp / 100) > 0:
                prev_eval = eval_amt / (1 + dp / 100)
                total_day_pnl += int(round(eval_amt - prev_eval))

        eval_str = f"{eval_amt:,}원" if eval_amt > 0 else "-"
        avg_str = f"{int(round(avg)):,}원" if avg > 0 else "-"
        if pnl_amt is not None:
            if pnl_amt >= 0:
                pnl_dot, pnl_lbl = "🔴", "수익"
            else:
                pnl_dot, pnl_lbl = "🔵", "손실"
            pnl_str = f"{pnl_lbl} <b>{pnl_amt:+,}원 ({avg_ret})</b>"
        else:
            pnl_dot = "⚪"
            pnl_str = f"손익 {avg_ret}"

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
            "kind": h.get("kind", "개별주"),
            "qty": qty,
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
        urgent_flag = 1 if (weak_score >= 100 or weak_score == 0 and h.get("target") or cut7_tag) else 0
        tgt_parts = []
        if h.get("target") and px and px > 0:
            up_t = (float(h["target"]) / px - 1) * 100
            tgt_parts.append(f"목표 {int(round(h['target'])):,}원({up_t:+.1f}%)")
        elif snap.get("auto_target") and px and px > 0:
            at = snap["auto_target"]
            up_a = (at / px - 1) * 100
            tgt_parts.append(f"목표(차트) {int(round(at)):,}원({up_a:+.1f}%)")
        if h.get("stop"):
            tgt_parts.append(f"손절 {int(round(h['stop'])):,}원")
        elif snap.get("auto_stop"):
            tgt_parts.append(f"지지 {int(round(snap['auto_stop'])):,}원")
        tgt_line = ("\n  " + " | ".join(tgt_parts)) if tgt_parts else ""

        sort_ret = float(avg_ret_val) if avg_ret_val is not None else -9999.0
        holding_blocks.append((
            sort_ret,
            f"{pnl_dot} <b>{_esc(h['name'])}</b> {px_txt} ({dp_txt}) [{fb_txt.replace('🟠', '').replace('🟡', '').replace('🟢', '').strip()}]\n"
            f"  {qty:,}주 · 평단 {avg_str} · 평가 {eval_str}\n"
            f"  {pnl_str} | {trend_txt}{extra_str}{cut7_tag}{tgt_line}"
        ))

    msg1_lines = [
        f"<b>[스탁콤파스 1/3 · 내 보유 {len(holdings)}종목] {now.strftime('%m-%d %H:%M')}</b>",
    ]
    if total_cost > 0:
        total_pnl = total_eval - total_cost
        total_ret = (total_eval / total_cost - 1) * 100
        day_label = "전일" if now.hour < 9 else "오늘"
        tot_dot = "🔴" if total_pnl >= 0 else "🔵"
        day_dot = "🔴" if total_day_pnl >= 0 else "🔵"
        msg1_lines.extend([
            "",
            f"💰 <b>계좌 요약</b>",
            f"• 총 평가 <b>{total_eval:,}원</b> (매입 {total_cost:,}원)",
            f"• {tot_dot} 총 손익 <b>{total_pnl:+,}원 ({total_ret:+.1f}%)</b> | {day_dot} {day_label} <b>{total_day_pnl:+,}원</b>",
            f"• 오늘 종목 현황: 🔺상승 <b>{day_up_cnt}</b> · 🔹하락 <b>{day_dn_cnt}</b>" + (f" · 보합 {day_flat_cnt}" if day_flat_cnt else ""),
        ])
    msg1_lines.append("")
    holding_blocks.sort(key=lambda item: item[0], reverse=True)
    msg1_lines.append("<i>(수익률 높은 순 · 매도 검토는 1번부터 확인)</i>")
    msg1_lines.append("\n\n".join(f"<b>{idx}.</b> {blk}" for idx, (_, blk) in enumerate(holding_blocks, start=1)))

    if lead_hits:
        msg1_lines.extend(["", f"• 호재·수급 포착: {_esc(', '.join(lead_hits))}"])
    send_telegram("\n".join(msg1_lines), parse_mode="HTML")

    ready_hits, best_watch, pool_n, ma10_hits = scan_breakout_candidates(kis_ctx, max_loss=MAX_LOSS_PER_TRADE)
    blocked = bool(us.get("block") or mnews.get("block") or k_val == 0)

    msg2_lines = [
        f"<b>[스탁콤파스 2/3 · 시장 &amp; 오늘의 1등] {now.strftime('%m-%d %H:%M')}</b>",
        "",
        "<b>1. 오늘 시장 분위기</b>",
        f"• 미국 [{us_tag}]: {_esc(us.get('summary'))}",
        f"• 뉴스: {news_tag}",
        f"• 국내: 코스피 {k_txt} / 코스닥 {q_txt}",
    ]
    if mnews.get("high_hits"):
        msg2_lines.append(f"  └ 주의 뉴스: {_esc(mnews['high_hits'][0]['title'][:42])}")

    msg2_lines.extend(["", f"<b>2. 오늘의 1등 종목 요약</b> ({pool_n}개 확인)"])
    if ready_hits:
        if blocked:
            msg2_lines.append("  (오늘은 시장이 약해 참고만 하세요)")
        for idx, x in enumerate(ready_hits):
            msg2_lines.append(_format_candidate_block(x, prefix="🥇" if idx == 0 else "•"))
    elif best_watch:
        msg2_lines.append("  (오늘 바로 살 종목은 없고, 현재 가장 유망한 1등 관찰 종목입니다)")
        msg2_lines.append(_format_candidate_block(best_watch, prefix="🥇"))
    else:
        msg2_lines.append("• 오늘은 차트·재무 기준에 맞는 종목이 없습니다.")

    if ma10_hits:
        msg2_lines.append(f"• 단기 반등 후보: {_esc(', '.join(ma10_hits))}")

    top_for_brief = ready_hits[0] if ready_hits else best_watch
    if top_for_brief:
        brief_txt = _build_stock_briefing(top_for_brief, fetch_company_brief(top_for_brief["code"]))
        if brief_txt:
            msg2_lines.extend(["", brief_txt])

    msg3_text, rec_records = update_rec_log_and_feedback(top_for_brief, blocked, kis_ctx)

    msg2_lines.append("")
    switch = build_switch_plan(holding_evals, ready_hits[0]) if (not blocked and ready_hits) else None
    if switch:
        msg2_lines.append(
            f"<b>3. 갈아타기 제안</b>\n"
            f"• <b>{_esc(switch['sell_name'])}</b> [{switch['sell_reason']}] {switch['sell_pct']}%({switch['sell_qty']}주 · 약 {switch['sell_amt'] // 10000:,}만원) 팔아서\n"
            f"  → <b>{_esc(switch['buy_name'])}</b> {switch['buy_qty']}주(약 {switch['buy_amt'] // 10000:,}만원 · 손절시 -{switch['est_loss']:,}원) 교체 검토"
        )
    elif blocked:
        why = "국내 시장이 하락 흐름" if k_val == 0 else "간밤 미국장·뉴스 충격"
        msg2_lines.append(f"<b>3. 오늘 할 일</b>: ⚠️ {why}이라 새 매수와 갈아타기는 쉽니다. 기존 보유 종목만 상태대로 지켜보세요.")
    elif best_watch and not ready_hits:
        msg2_lines.append(f"<b>3. 오늘 할 일</b>: 🥇 1등 종목(<b>{_esc(best_watch['name'])}</b>)은 아직 '{_esc(best_watch['status_txt'])}' 상태입니다. 추천 매수가에 올 때까지 기다리세요.")
    else:
        msg2_lines.append("<b>3. 오늘 할 일</b>: 시장은 괜찮지만 딱 맞는 새 종목이 없습니다. 기존 종목만 지켜보며 기다리세요.")

    send_telegram("\n".join(msg2_lines), parse_mode="HTML")

    top_for_chart = ready_hits[0] if ready_hits else best_watch
    if top_for_chart:
        img_path = render_candidate_chart(top_for_chart)
        if img_path:
            cap = (
                f"📸 <b>{_esc(top_for_chart['name'])}({top_for_chart['code']}) 최근 80일 차트</b>\n"
                f"초록선: 목표가({int(round(top_for_chart['target2r'])):,}원) / "
                f"노란선: 매수선({int(round(top_for_chart['pref_low'])):,}원) / "
                f"빨간선: 손절가({int(round(top_for_chart['stop'])):,}원)"
            )
            send_telegram_photo(img_path, cap, parse_mode="HTML")

    if msg3_text:
        send_telegram(msg3_text, parse_mode="HTML")
        acc_img = render_accuracy_chart(rec_records)
        if acc_img:
            wins_n = sum(1 for r in rec_records if r.get("status") == "WIN")
            loss_n = sum(1 for r in rec_records if r.get("status") == "LOSS")
            done_n = wins_n + loss_n
            rate_str = f"{wins_n / done_n * 100:.2f}%" if done_n > 0 else "-"
            send_telegram_photo(
                acc_img,
                f"📊 <b>확정 손익 & 누적 추이</b> (승률 {rate_str} · {wins_n}승 {loss_n}패 · 빨강=수익 / 파랑=손실)",
                parse_mode="HTML",
            )

    if now.hour >= 14:
        sec_report = build_close_sector_report(now)
        if sec_report:
            send_telegram(sec_report, parse_mode="HTML")


def _fmt_open_to_now_row(name, px, open_px, day_pct=None, extra=None):
    """당일 시가 → 현재가 변화(원·%)를 한눈에 보여주는 장중 한 줄 생성."""
    if px and open_px and open_px > 0:
        diff = int(round(px - open_px))
        pct = (px / open_px - 1) * 100.0
        icon = "🔺" if diff > 0 else ("🔹" if diff < 0 else "➖")
        line = f"• {icon} <b>{_esc(name)}</b> {int(round(open_px)):,} → {int(round(px)):,} ({diff:+,}원 · {pct:+.1f}%)"
        sort_val = pct
    elif px:
        if day_pct is not None:
            icon = "🔺" if day_pct > 0 else ("🔹" if day_pct < 0 else "➖")
            line = f"• {icon} <b>{_esc(name)}</b> {int(round(px)):,}원 (전일대비 {day_pct:+.1f}%)"
            sort_val = day_pct
        else:
            line = f"• ➖ <b>{_esc(name)}</b> {int(round(px)):,}원"
            sort_val = -9999.0
    else:
        line = f"• ➖ <b>{_esc(name)}</b> 시세 조회 실패"
        sort_val = -9999.0
    if extra:
        line += f"\n   └ {extra}"
    return sort_val, line


def _check_intraday_price_alert(label, name, px, target=None, stop=None, entry_px=None):
    """장중 목표가/손절가 도달 및 근접 알림 한 줄 반환 (해당 없으면 None)."""
    if not px or px <= 0:
        return None
    t_val = float(target) if target else 0.0
    s_val = float(stop) if stop else 0.0
    e_val = float(entry_px) if entry_px else 0.0

    def _ent_str():
        if e_val > 0:
            return f" (추천대비 {(px / e_val - 1) * 100.0:+.1f}%)"
        return ""

    if t_val > 0:
        if px >= t_val:
            if e_val > 0:
                return f"🎯 [{label}] <b>{_esc(name)}</b> 목표가({int(round(t_val)):,}원) 도달! 현재 {int(round(px)):,}원{_ent_str()} — 1차 50% 익절 · 잔여분 본전({int(round(e_val)):,}원) 보호"
            return f"🎯 [{label}] <b>{_esc(name)}</b> 목표가({int(round(t_val)):,}원) 도달! 현재 {int(round(px)):,}원{_ent_str()} — 1차 50% 익절 · 잔여분 본전 보호"
        if px >= t_val * 0.97:
            gap = (t_val / px - 1) * 100.0
            return f"🟢 [{label}] <b>{_esc(name)}</b> 목표가 근접({int(round(t_val)):,}원 · +{gap:.1f}% 남음) 현재 {int(round(px)):,}원 — 익절 준비"
    if s_val > 0:
        if px <= s_val:
            return f"⛔ [{label}] <b>{_esc(name)}</b> 손절가({int(round(s_val)):,}원) 이탈! 현재 {int(round(px)):,}원{_ent_str()} — 장중 손절 검토"
        if px <= s_val * 1.02:
            gap = (px / s_val - 1) * 100.0
            return f"⚠️ [{label}] <b>{_esc(name)}</b> 손절가 근접({int(round(s_val)):,}원 · +{gap:.1f}% 위) 현재 {int(round(px)):,}원 — 대응 준비"
    return None


def run_intraday():
    """시간대별 장중 전체 브리핑(매도/손절 긴급체크·지수·계좌·보유/추천주 시가→현재·주요뉴스) + 악재·상승장 매수 초입 알림."""
    now = now_kst()
    holdings = load_holdings()
    kis_ctx = get_kis_token()
    mnews = fetch_market_news_risk()
    k_val, _ = fetch_kr_index_60ma("^KS11")
    kp_px, kp_pct = fetch_kr_index_quote("^KS11")
    kq_px, kq_pct = fetch_kr_index_quote("^KQ11")

    trade_alerts = []
    hits = []
    if mnews.get("block"):
        hits.append(f"🚨 시황 충격 뉴스: {_esc(mnews['high_hits'][0]['title'][:45])}")

    total_eval = 0
    total_day_pnl = 0
    snap_cache = {}
    hold_rows = []
    hold_up = hold_dn = hold_eq = 0

    for h in holdings:
        code = str(h.get("code") or "").zfill(6)
        sn = fetch_stock_news_risk(code)
        if sn.get("block"):
            hits.append(f"⛔ <b>{_esc(h['name'])}</b> 큰 악재({_esc(sn['critical_hits'][0]['keywords'][0])}): {_esc(sn['critical_hits'][0]['title'][:40])}")
        snap = fetch_stock_snapshot(code, kis_ctx, buy_date=h.get("buy_date"))
        snap_cache[code] = snap
        px = snap.get("price")
        op = snap.get("open")
        dp = snap.get("day_pct")
        qty = int(h.get("qty") or 0)
        if px and qty > 0:
            eval_amt = int(round(px * qty))
            total_eval += eval_amt
            if dp is not None and (1 + dp / 100) > 0:
                prev_eval = eval_amt / (1 + dp / 100)
                total_day_pnl += int(round(eval_amt - prev_eval))

        if px and op and op > 0:
            d = int(round(px - op))
            if d > 0:
                hold_up += 1
            elif d < 0:
                hold_dn += 1
            else:
                hold_eq += 1
        elif dp is not None:
            if dp > 0:
                hold_up += 1
            elif dp < 0:
                hold_dn += 1
            else:
                hold_eq += 1

        sort_val, row_txt = _fmt_open_to_now_row(h["name"], px, op, dp)
        hold_rows.append((sort_val, row_txt))

        alert_line = _check_intraday_price_alert("보유", h["name"], px, target=h.get("target"), stop=h.get("stop"))
        if alert_line:
            trade_alerts.append(alert_line)

    # 진행중인 추천주(OPEN) 시가 → 현재가 현황 및 장중 손절/목표가 알림
    rec_rows = []
    rec_up = rec_dn = rec_eq = 0
    seen_rec = set()
    try:
        rec_log = load_rec_log()
    except Exception:
        rec_log = []

    for r in rec_log:
        if r.get("status") != "OPEN":
            continue
        code = str(r.get("code") or "").zfill(6)
        if not code or code in seen_rec:
            continue
        seen_rec.add(code)
        name = r.get("name") or code
        snap = snap_cache.get(code)
        if snap is None:
            snap = fetch_stock_snapshot(code, kis_ctx)
            snap_cache[code] = snap
        px = snap.get("price")
        op = snap.get("open")
        dp = snap.get("day_pct")

        if px and op and op > 0:
            d = int(round(px - op))
            if d > 0:
                rec_up += 1
            elif d < 0:
                rec_dn += 1
            else:
                rec_eq += 1
        elif dp is not None:
            if dp > 0:
                rec_up += 1
            elif dp < 0:
                rec_dn += 1
            else:
                rec_eq += 1

        extra = None
        entry_px = float(r.get("entry_price") or 0)
        if px and entry_px > 0:
            ent_pct = (px / entry_px - 1) * 100.0
            extra = f"추천대비 {ent_pct:+.1f}%"

        sort_val, row_txt = _fmt_open_to_now_row(name, px, op, dp, extra=extra)
        rec_rows.append((sort_val, row_txt))

        alert_line = _check_intraday_price_alert("추천주", name, px, target=r.get("target"), stop=r.get("stop"), entry_px=entry_px)
        if alert_line:
            trade_alerts.append(alert_line)

    intra_pick = None
    if k_val == 1 and not mnews.get("block"):
        ready_hits, _, _, _ = scan_breakout_candidates(kis_ctx, max_loss=MAX_LOSS_PER_TRADE)
        if ready_hits:
            intra_pick = ready_hits[0]
            hits.append("")
            hits.append("🚀 <b>장중 매수 초입 포착</b> (코스피 상승 흐름 · 추격금지 구간 이내)")
            hits.append(_format_candidate_block(intra_pick, prefix="🥇"))
            brief_txt = _build_stock_briefing(intra_pick, fetch_company_brief(intra_pick["code"]))
            if brief_txt:
                hits.extend(["", brief_txt])

    if kp_px and kp_pct is not None:
        kp_icon = "🔺" if kp_pct > 0 else ("🔹" if kp_pct < 0 else "➖")
        kp_txt = f"{kp_icon}{kp_px:,.0f}({kp_pct:+.1f}%)"
    else:
        kp_txt = "-"

    if kq_px and kq_pct is not None:
        kq_icon = "🔺" if kq_pct > 0 else ("🔹" if kq_pct < 0 else "➖")
        kq_txt = f"{kq_icon}{kq_px:,.0f}({kq_pct:+.1f}%)"
    else:
        kq_txt = "-"

    day_dot = "🔴" if total_day_pnl > 0 else ("🔵" if total_day_pnl < 0 else "⚪")
    news_line = _esc(mnews["titles"][0][:45]) if mnews.get("titles") else "특이사항 없음"

    brief_lines = [
        f"<b>[스탁콤파스 {now.strftime('%H:%M')} 장중 브리핑]</b>",
        f"• 지수: 코스피 {kp_txt} / 코스닥 {kq_txt}",
        f"• 계좌: {total_eval:,}원 ({day_dot} 오늘 {total_day_pnl:+,}원)",
        f"• 주요 뉴스: {news_line}",
    ]

    if trade_alerts:
        brief_lines.extend([
            "",
            "🚨 <b>매도·손절 타이밍 체크</b>",
            *trade_alerts,
        ])

    if hold_rows:
        hold_rows.sort(key=lambda x: x[0], reverse=True)
        eq_txt = f" · ➖보합 {hold_eq}" if hold_eq else ""
        brief_lines.extend([
            "",
            f"📌 <b>보유 {len(hold_rows)}종목 (시가 → 현재)</b>",
            f"• 시가대비: 🔺상승 {hold_up} · 🔹하락 {hold_dn}{eq_txt}",
            *[line for _, line in hold_rows],
        ])

    if rec_rows:
        rec_rows.sort(key=lambda x: x[0], reverse=True)
        eq_txt = f" · ➖보합 {rec_eq}" if rec_eq else ""
        brief_lines.extend([
            "",
            f"⭐ <b>추천주 진행중 {len(rec_rows)}종목 (시가 → 현재)</b>",
            f"• 시가대비: 🔺상승 {rec_up} · 🔹하락 {rec_dn}{eq_txt}",
            *[line for _, line in rec_rows],
        ])
    else:
        brief_lines.extend(["", "⭐ <b>추천주 진행중</b>", "• 현재 진행 중인 추천주가 없습니다."])

    if hits:
        brief_lines.extend(["", *hits])
    elif not trade_alerts:
        brief_lines.extend(["", "• 상태: 특이사항 없음"])

    send_telegram("\n".join(brief_lines), parse_mode="HTML")
    if intra_pick:
        img_path = render_candidate_chart(intra_pick)
        if img_path:
            cap = (
                f"📸 <b>{_esc(intra_pick['name'])}({intra_pick['code']}) 장중 포착 80일 차트</b>\n"
                f"초록선: 목표가({int(round(intra_pick['target2r'])):,}원) / "
                f"노란선: 매수선({int(round(intra_pick['pref_low'])):,}원) / "
                f"빨간선: 손절가({int(round(intra_pick['stop'])):,}원)"
            )
            send_telegram_photo(img_path, cap, parse_mode="HTML")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["daily", "intraday"], default="daily")
    args = p.parse_args()
    if args.mode == "intraday":
        run_intraday()
    else:
        run_daily()
