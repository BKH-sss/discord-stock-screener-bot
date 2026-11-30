"""
stock_bot.py
==============================================================================
🇺🇸 미국증시 브리핑 봇 (Yahoo Finance 재무/시세 · SEC EDGAR 10-K 교차검증)
- 구성:
  1) 미국 증시 핵심 3줄 한글 요약 (+ 초보자용 시장 브리핑 & 한국어 검증 뉴스)
  2) 공식 검증된 미국 안전주 3개 (+ 각 1줄 초보자 이유)
  3) 공식 검증된 미국 성장주 3개 (+ 각 1줄 초보자 이유, 기저효과 제거)
==============================================================================
"""

from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional

import FinanceDataReader as fdr
import pandas as pd
import yfinance as yf
from dotenv import load_dotenv

from market_data_common import (
    SECTOR_KR_MAP,
    build_beginner_market_summary,
    compute_annualized_volatility_pct,
    fetch_sec_edgar_map,
    fetch_us_market_snapshot,
    fetch_verified_korean_news,
    format_beginner_reason_growth,
    format_beginner_reason_safe,
    get_kst_now,
    join_blocks_within_limit,
    select_safe_and_growth_picks,
    send_discord_embed,
    verify_us_sec_xbrl,
)

load_dotenv()

DISCORD_WEBHOOK_URL = os.getenv("US_DISCORD_WEBHOOK_URL") or os.getenv("DISCORD_WEBHOOK_URL", "")
US_AVATAR_URL = (
    "https://upload.wikimedia.org/wikipedia/commons/thumb/a/a4/"
    "Flag_of_the_United_States.svg/800px-Flag_of_the_United_States.svg.png"
)

# 전 섹터를 아우르는 S&P 500 핵심 대형·우량 대표주 (알파벳 편향 방지용 우선 풀)
CORE_SP500_LEADERS = [
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "AVGO", "LLY", "BRK-B",
    "JPM", "V", "MA", "UNH", "JNJ", "PG", "KO", "PEP", "COST", "WMT", "HD",
    "XOM", "CVX", "ABBV", "MRK", "TMO", "ABT", "CRM", "ORCL", "ADBE", "ACN",
    "NOW", "INTU", "AMD", "QCOM", "TXN", "AMAT", "LIN", "CAT", "GE", "HON",
    "UNP", "NEE", "SO", "DUK", "MCD", "NKE", "LOW", "TJX", "ISRG", "SYK",
    "MDT", "DHR", "PLD", "AMT", "BLK", "GS", "AXP", "SPGI", "PGR", "CB",
    "COP", "EOG", "CSCO", "IBM", "PANW", "CRWD", "SNPS", "CDNS", "KLAC",
    "LRCX", "ANET", "ETN", "PH", "ITW", "DE", "WM", "RSG", "NFLX", "TMUS",
    "VZ", "CL", "KMB", "GIS", "HSY", "ZTS", "REGN", "VRTX", "GILD", "AMGN",
]


def get_us_universe(limit: int = 100) -> List[str]:
    """전 섹터 대표주 우선 + S&P 500 공식 목록 보충."""
    tickers = list(CORE_SP500_LEADERS)
    seen = set(tickers)
    try:
        df_sp = fdr.StockListing("S&P500")
        for sym in df_sp["Symbol"].str.replace(".", "-", regex=False).tolist():
            if sym and sym not in seen:
                tickers.append(sym)
                seen.add(sym)
            if len(tickers) >= limit:
                break
    except Exception as exc:
        print(f"[!] S&P 500 보충 목록 조회 실패 (핵심 대형주 풀 사용): {exc}")
    return tickers[:limit]


def _pick_row_value(df: pd.DataFrame, candidates: List[str], col: Any) -> Optional[float]:
    for field in candidates:
        if field in df.index:
            val = df.loc[field, col]
            if pd.notna(val):
                return float(val)
    return None


def analyze_us_candidate(
    ticker: str,
    sec_map: Dict[str, Dict[str, str]],
) -> Optional[Dict[str, Any]]:
    """
    단일 미국 상장사의 회계연도 정렬 재무제표 + FCF + 변동성 + SEC 등록 여부 검증.
    """
    try:
        stock = yf.Ticker(ticker)
        bs = stock.balance_sheet
        fin = stock.financials
        cf = stock.cashflow

        if bs is None or fin is None or bs.empty or fin.empty:
            return None

        # 회계연도 기준 정렬 및 교집합 컬럼 매칭 (날짜 불일치 원천 차단)
        bs_by_year = {c.year: c for c in bs.columns if hasattr(c, "year")}
        fin_by_year = {c.year: c for c in fin.columns if hasattr(c, "year")}
        common_years = sorted(set(bs_by_year.keys()) & set(fin_by_year.keys()))
        if len(common_years) < 3:
            return None

        years_3 = common_years[-3:]  # 과거 -> 최근 3개년
        rev_s: List[float] = []
        op_s: List[float] = []
        ni_s: List[float] = []

        for yr in years_3:
            fcol = fin_by_year[yr]
            rev = _pick_row_value(fin, ["Total Revenue", "Operating Revenue"], fcol)
            # 영업이익은 엄격히 Operating Income / EBIT만 허용 (매출 대체 금지)
            op = _pick_row_value(fin, ["Operating Income", "EBIT"], fcol)
            ni = _pick_row_value(fin, ["Net Income", "Net Income Common Stockholders"], fcol)
            if rev is None or op is None or ni is None:
                return None
            rev_s.append(rev)
            op_s.append(op)
            ni_s.append(ni)

        rev_0, rev_1, rev_2 = rev_s
        op_0, op_1, op_2 = op_s
        ni_0, ni_1, ni_2 = ni_s

        # 3개년 연속 매출·영업이익·순이익 모두 플러스 필수
        if not (
            rev_0 > 0 and rev_1 > 0 and rev_2 > 0
            and op_0 > 0 and op_1 > 0 and op_2 > 0
            and ni_0 > 0 and ni_1 > 0 and ni_2 > 0
        ):
            return None

        bcol_curr = bs_by_year[years_3[-1]]
        debt = _pick_row_value(
            bs,
            ["Total Debt", "Long Term Debt And Capital Lease Obligation", "Total Liabilities Net Minority Interest"],
            bcol_curr,
        )
        equity = _pick_row_value(
            bs,
            ["Stockholders Equity", "Common Stock Equity", "Total Equity Gross Minority Interest"],
            bcol_curr,
        )
        if debt is None or equity is None or equity <= 0:
            return None

        debt_ratio = (debt / equity) * 100.0
        if debt_ratio > 130.0:
            return None

        # 잉여현금흐름(FCF) 확인
        fcf_positive = True
        if cf is not None and not cf.empty:
            cf_by_year = {c.year: c for c in cf.columns if hasattr(c, "year")}
            if years_3[-1] in cf_by_year:
                fcf_val = _pick_row_value(cf, ["Free Cash Flow"], cf_by_year[years_3[-1]])
                if fcf_val is not None:
                    fcf_positive = fcf_val > 0

        # 최근 6개월 주가 + 변동성
        hist = stock.history(period="6mo", auto_adjust=False)
        if hist is None or hist.empty or len(hist) < 2:
            return None
        closes = hist["Close"].dropna()
        if len(closes) < 2:
            return None
        last_price = float(closes.iloc[-1])
        prev_price = float(closes.iloc[-2])
        change_pct = ((last_price - prev_price) / prev_price) * 100.0 if prev_price > 0 else 0.0
        vol_6m = compute_annualized_volatility_pct(closes)

        info = stock.info or {}
        name = info.get("shortName") or info.get("longName") or ticker
        sector = info.get("sector") or "Technology"
        sector_kr = SECTOR_KR_MAP.get(sector, sector)
        market_cap = float(info.get("marketCap") or 0)

        # 배당률 단위 정규화 (trailingAnnualDividendYield는 소수 0.025 -> 2.5%)
        trailing_div = info.get("trailingAnnualDividendYield")
        raw_div = info.get("dividendYield")
        if isinstance(trailing_div, (int, float)) and trailing_div >= 0:
            div_yield = round(float(trailing_div) * 100.0, 2)
        elif isinstance(raw_div, (int, float)) and raw_div >= 0:
            div_yield = round(float(raw_div) * 100.0 if raw_div < 0.2 else float(raw_div), 2)
        else:
            div_yield = 0.0

        op_margin = (op_2 / rev_2) * 100.0
        base_op_margin = (op_0 / rev_0) * 100.0
        rev_growth_3y = ((rev_2 - rev_0) / rev_0) * 100.0
        op_growth_3y = ((op_2 - op_0) / op_0) * 100.0
        rev_yoy = ((rev_2 - rev_1) / rev_1) * 100.0
        op_yoy = ((op_2 - op_1) / op_1) * 100.0

        # 기저효과 방지: 기준년 영업이익이 중간년 대비 15% 미만 또는 기준년 마진 3% 미만이면 제외
        base_effect_flag = (op_0 < 0.15 * op_1) or (base_op_margin < 3.0) or (op_growth_3y > 450.0)

        sec_info = sec_map.get(ticker.upper()) or sec_map.get(ticker.upper().replace("-", ".")) or {}
        cik_10 = sec_info.get("cik", "")
        sec_url = sec_info.get("sec_url") or f"https://www.sec.gov/edgar/searchedgar/companysearch"

        return {
            "code": ticker,
            "name": name,
            "price": round(last_price, 2),
            "change_pct": round(change_pct, 2),
            "market_cap": market_cap,
            "debt_ratio": round(debt_ratio, 1),
            "op_margin": round(op_margin, 1),
            "base_op_margin": round(base_op_margin, 1),
            "dividend_yield": div_yield,
            "consecutive_profit": True,
            "fcf_positive": fcf_positive,
            "rev_growth_3y": round(rev_growth_3y, 1),
            "op_growth_3y": round(op_growth_3y, 1),
            "rev_yoy": round(rev_yoy, 1),
            "op_yoy": round(op_yoy, 1),
            "base_effect_flag": base_effect_flag,
            "fiscal_range": f"FY{years_3[0]}~{years_3[-1]}",
            "sector": sector,
            "sector_kr": sector_kr,
            "volatility_6m": vol_6m,
            "cik": cik_10,
            "sec_url": sec_url,
            "yf_url": f"https://finance.yahoo.com/quote/{ticker}",
            "sec_verified": False,
        }
    except Exception:
        return None


def cross_verify_finalists_with_sec(picks: List[Dict[str, Any]]) -> None:
    """선정된 미국 최종 6개 종목을 SEC EDGAR XBRL 공시 API로 실제 교차 검증."""
    for p in picks:
        if p.get("cik"):
            sec_res = verify_us_sec_xbrl(p["cik"])
            p["sec_verified"] = sec_res.get("sec_verified", False)
            p["sec_latest_fy"] = sec_res.get("latest_fy")


def format_us_pick_lines(picks: List[Dict[str, Any]], mode: str) -> str:
    if not picks:
        return "조건을 충족하는 공식 검증 종목이 없습니다."
    blocks: List[str] = []
    for idx, p in enumerate(picks, 1):
        arrow = "▲" if p["change_pct"] > 0 else ("▼" if p["change_pct"] < 0 else "▬")
        price_str = f"${p['price']:,.2f}"
        if mode == "safe":
            reason = format_beginner_reason_safe(p)
            metric_badge = f"부채비율 {p['debt_ratio']:.0f}% · 영업이익률 {p['op_margin']:.1f}%"
            if p["dividend_yield"] >= 0.5:
                metric_badge += f" · 배당 {p['dividend_yield']:.1f}%"
        else:
            reason = format_beginner_reason_growth(p)
            metric_badge = f"매출 +{p['rev_growth_3y']:.0f}% · 영업이익 +{p['op_growth_3y']:.0f}% · 부채 {p['debt_ratio']:.0f}%"

        sec_tag = " · SEC 10-K✓" if p.get("sec_verified") else ""
        clean_name = re.sub(r"\s*\(The\)?$", "", str(p["name"])).replace("*", "").strip()[:28]
        blocks.append(
            f"**{idx}. {clean_name} (`{p['code']}`)** — **{price_str}** ({arrow} {p['change_pct']:+.2f}%)\n"
            f"• {reason}\n"
            f"• 검증({p['fiscal_range']}{sec_tag}): `{metric_badge}` | "
            f"[SEC공시]({p['sec_url']}) · [Yahoo]({p['yf_url']})"
        )
    return join_blocks_within_limit(blocks, limit=1024)


def run_us_briefing(send_webhook: bool = True) -> Dict[str, Any]:
    now_kst = get_kst_now()
    print(f"[{now_kst.strftime('%Y-%m-%d %H:%M:%S KST')}] 🇺🇸 미국증시 초보자용 일일 브리핑 생성 시작...")

    snapshot = fetch_us_market_snapshot()
    news_items = fetch_verified_korean_news("US", limit=4)
    summary_text, links_text = build_beginner_market_summary("US", snapshot, news_items)

    sec_map = fetch_sec_edgar_map()
    universe = get_us_universe(limit=95)
    candidates: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(analyze_us_candidate, t, sec_map) for t in universe]
        for fut in as_completed(futures):
            res = fut.result()
            if res:
                candidates.append(res)

    print(f" -> S&P500 핵심 {len(universe)}개 중 3년 연속 흑자·건전재무 검증 통과: {len(candidates)}개")

    safe_picks, growth_picks = select_safe_and_growth_picks(candidates, safe_count=3, growth_count=3)
    cross_verify_finalists_with_sec(safe_picks + growth_picks)

    trade_date = snapshot.get("trade_date", now_kst.strftime("%Y-%m-%d"))
    embed = {
        "title": f"🇺🇸 [미국증시 일일 브리핑] {trade_date} 마감 기준",
        "description": summary_text,
        "color": 15105570,
        "fields": [
            {
                "name": "📰 검증된 미국 증시 주요 뉴스 (한글 요약 출처)",
                "value": links_text[:1024],
                "inline": False,
            },
            {
                "name": "🛡️ 공식 검증 미국 안전주 TOP 3 (장기·안정)",
                "value": format_us_pick_lines(safe_picks, "safe")[:1024],
                "inline": False,
            },
            {
                "name": "🌱 공식 검증 미국 성장주 TOP 3 (실속 성장·기저효과 제외)",
                "value": format_us_pick_lines(growth_picks, "growth")[:1024],
                "inline": False,
            },
        ],
        "footer": {
            "text": (
                f"발송: {now_kst.strftime('%Y-%m-%d %H:%M KST')} | "
                "검증: SEC EDGAR 10-K · Yahoo Finance 재무제표 · Google News KR (투자 참고용)"
            )
        },
    }

    content = f"🔔 **[{trade_date} 마감] 🇺🇸 오늘의 미국증시 1분 브리핑 (3줄 요약 + 안전주 3 + 성장주 3)**"
    if send_webhook:
        send_discord_embed(
            webhook_url=DISCORD_WEBHOOK_URL,
            username="🇺🇸 미국증시 브리핑 봇",
            avatar_url=US_AVATAR_URL,
            content=content,
            embeds=[embed],
        )

    return {
        "snapshot": snapshot,
        "news": news_items,
        "safe_picks": safe_picks,
        "growth_picks": growth_picks,
        "embed": embed,
    }


def main():
    run_us_briefing(send_webhook=True)


if __name__ == "__main__":
    main()
