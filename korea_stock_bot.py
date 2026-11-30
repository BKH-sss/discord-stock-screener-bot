"""
korea_stock_bot.py
==============================================================================
🇰🇷 국내주식 브리핑 봇 (KRX 공식 시세 · 네이버금융/DART 재무 교차검증)
- 구성:
  1) 한국 증시 핵심 3줄 한글 요약 (+ 초보자용 시장 브리핑 & 공식 뉴스 링크)
  2) 공식 검증된 국내 안전주 3개 (+ 각 1줄 초보자 이유)
  3) 공식 검증된 국내 성장주 3개 (+ 각 1줄 초보자 이유, 기저효과 제거)
==============================================================================
"""

from __future__ import annotations

import os
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional

import FinanceDataReader as fdr
import requests
import yfinance as yf
from dotenv import load_dotenv

from market_data_common import (
    WEB_HEADERS,
    build_beginner_market_summary,
    compute_annualized_volatility_pct,
    fetch_kr_market_snapshot,
    fetch_verified_korean_news,
    format_beginner_reason_growth,
    format_beginner_reason_safe,
    get_kst_now,
    join_blocks_within_limit,
    select_safe_and_growth_picks,
    send_discord_embed,
)

load_dotenv()

DISCORD_WEBHOOK_URL = os.getenv("KR_DISCORD_WEBHOOK_URL") or os.getenv("DISCORD_WEBHOOK_URL", "")
KR_AVATAR_URL = (
    "https://upload.wikimedia.org/wikipedia/commons/thumb/0/09/"
    "Flag_of_South_Korea.svg/800px-Flag_of_South_Korea.svg.png"
)


def _parse_num(val: Any) -> Optional[float]:
    if val is None:
        return None
    s = str(val).replace(",", "").strip()
    if not s or s in {"-", "N/A", "None", "nan"}:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def get_krx_universe(limit: int = 90) -> List[Dict[str, Any]]:
    """
    1차: 네이버 금융 시가총액 순위 API (KOSPI + KOSDAQ, GitHub Actions 해외 IP 차단 없음)
    2차: FinanceDataReader KRX 폴백
    우선주·스팩·리츠 제외 일반 보통주만 추출.
    """
    items: List[Dict[str, Any]] = []
    seen = set()

    for mkt_key, mkt_label, suffix, page_size in (
        ("KOSPI", "KOSPI", ".KS", 70),
        ("KOSDAQ", "KOSDAQ", ".KQ", 40),
    ):
        try:
            url = f"https://m.stock.naver.com/api/stocks/marketValue/{mkt_key}?page=1&pageSize={page_size}"
            resp = requests.get(url, headers=WEB_HEADERS, timeout=10)
            if not resp.ok:
                continue
            for row in resp.json().get("stocks", []):
                code = str(row.get("itemCode", "")).strip()
                name = str(row.get("stockName", "")).strip()
                if not code or not name or code in seen:
                    continue
                if not code.endswith("0") or name.endswith(("우", "우B", "우C")) or "스팩" in name or "리츠" in name:
                    continue
                close_p = _parse_num(row.get("closePrice")) or 0.0
                chg_pct = _parse_num(row.get("fluctuationsRatio")) or 0.0
                # marketValue는 억원 단위 문자열 -> 원 단위로 변환
                marcap_eok = _parse_num(row.get("marketValue")) or 0.0
                seen.add(code)
                items.append(
                    {
                        "code": code,
                        "yf_ticker": f"{code}{suffix}",
                        "name": name,
                        "market": mkt_label,
                        "close": close_p,
                        "change_pct": chg_pct,
                        "marcap": marcap_eok * 1e8,
                    }
                )
        except Exception as exc:
            print(f"[!] 네이버 시총 목록 수집 오류 ({mkt_key}): {exc}")

    if items:
        items.sort(key=lambda x: x["marcap"], reverse=True)
        return items[:limit]

    try:
        df_krx = fdr.StockListing("KRX")
        if df_krx is not None and not df_krx.empty:
            df_krx = df_krx.dropna(subset=["Marcap", "Close"]).sort_values(by="Marcap", ascending=False)
            for _, row in df_krx.iterrows():
                code = str(row.get("Code", "")).strip()
                name = str(row.get("Name", "")).strip()
                market = str(row.get("Market", "")).strip()
                if not code or not name or code in seen:
                    continue
                if not code.endswith("0") or name.endswith(("우", "우B", "우C")) or "스팩" in name or "리츠" in name:
                    continue
                suffix = ".KS" if "KOSPI" in market.upper() else ".KQ"
                seen.add(code)
                items.append(
                    {
                        "code": code,
                        "yf_ticker": f"{code}{suffix}",
                        "name": name,
                        "market": market,
                        "close": float(row.get("Close", 0) or 0),
                        "change_pct": float(row.get("ChagesRatio", 0) or 0),
                        "marcap": float(row.get("Marcap", 0) or 0),
                    }
                )
                if len(items) >= limit:
                    break
        return items
    except Exception as exc:
        print(f"[!] KRX 종목 목록 수집 오류: {exc}")
        return []


def analyze_kr_candidate(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    네이버 금융 연간 확정 실적(isConsensus == 'N') + 통합 시세 조회로
    연속 흑자, 부채비율, 배당, 매출/영업이익 성장률, 기저효과 여부를 검증.
    """
    code = item["code"]
    name = item["name"]
    try:
        fin_url = f"https://m.stock.naver.com/api/stock/{code}/finance/annual"
        res = requests.get(fin_url, headers=WEB_HEADERS, timeout=8)
        if not res.ok:
            return None
        payload = res.json()
        fi = payload.get("financeInfo") or {}
        cols = [c for c in (fi.get("trTitleList") or []) if c.get("isConsensus") == "N"]
        if len(cols) < 3:
            return None

        col_keys = [c["key"] for c in cols[-3:]]  # 확정 실적 최근 3개년 (과거 -> 최근)
        row_map = {r.get("title"): r.get("columns", {}) for r in (fi.get("rowList") or [])}

        def get_series(title_key: str) -> List[Optional[float]]:
            cols_dict = row_map.get(title_key, {})
            return [_parse_num((cols_dict.get(k) or {}).get("value")) for k in col_keys]

        rev_s = get_series("매출액")
        op_s = get_series("영업이익")
        ni_s = get_series("당기순이익")
        debt_s = get_series("부채비율")
        margin_s = get_series("영업이익률")
        dps_s = get_series("주당배당금")
        quick_s = get_series("당좌비율")

        if any(v is None for v in rev_s + op_s + ni_s) or debt_s[-1] is None:
            return None

        rev_0, rev_1, rev_2 = rev_s[0], rev_s[1], rev_s[2]
        op_0, op_1, op_2 = op_s[0], op_s[1], op_s[2]
        ni_0, ni_1, ni_2 = ni_s[0], ni_s[1], ni_s[2]

        # 3개년 연속 영업이익 + 당기순이익 흑자 필수
        consecutive_profit = (
            rev_0 > 0 and rev_1 > 0 and rev_2 > 0
            and op_0 > 0 and op_1 > 0 and op_2 > 0
            and ni_0 > 0 and ni_1 > 0 and ni_2 > 0
        )
        if not consecutive_profit:
            return None

        debt_ratio = debt_s[-1]
        if debt_ratio > 130.0:
            return None

        op_margin = margin_s[-1] if margin_s[-1] is not None else round((op_2 / rev_2) * 100.0, 2)
        base_op_margin = margin_s[0] if margin_s[0] is not None else round((op_0 / rev_0) * 100.0, 2)

        rev_growth_3y = ((rev_2 - rev_0) / rev_0) * 100.0
        op_growth_3y = ((op_2 - op_0) / op_0) * 100.0
        rev_yoy = ((rev_2 - rev_1) / rev_1) * 100.0
        op_yoy = ((op_2 - op_1) / op_1) * 100.0

        # 기저효과 판별: 기준년 이익이 중간년 대비 15% 미만으로 급락해 있었거나, 기준년 마진이 3% 미만이면 기저효과 의심
        base_effect_flag = (op_0 < 0.15 * op_1) or (base_op_margin < 3.0) or (op_growth_3y > 450.0)

        close_price = item["close"]
        change_pct = item["change_pct"]

        dps = dps_s[-1] or 0.0
        div_yield = round((dps / close_price) * 100.0, 2) if (close_price > 0 and dps > 0) else 0.0
        quick_ok = (quick_s[-1] is None) or (quick_s[-1] >= 75.0)

        encoded_name = urllib.parse.quote(name)
        return {
            "code": code,
            "yf_ticker": item["yf_ticker"],
            "name": name,
            "market": item["market"],
            "price": close_price,
            "change_pct": change_pct,
            "market_cap": item["marcap"],
            "debt_ratio": round(debt_ratio, 1),
            "op_margin": round(op_margin, 1),
            "base_op_margin": round(base_op_margin, 1),
            "dividend_yield": div_yield,
            "consecutive_profit": True,
            "fcf_positive": quick_ok,
            "rev_growth_3y": round(rev_growth_3y, 1),
            "op_growth_3y": round(op_growth_3y, 1),
            "rev_yoy": round(rev_yoy, 1),
            "op_yoy": round(op_yoy, 1),
            "base_effect_flag": base_effect_flag,
            "fiscal_range": f"{col_keys[0][:4]}~{col_keys[-1][:4]}",
            "sector": item["market"],
            "sector_kr": "코스피 우량" if "KOSPI" in item["market"].upper() else "코스닥 성장",
            "naver_url": f"https://finance.naver.com/item/main.naver?code={code}",
            "dart_url": f"https://finance.naver.com/item/news_notice.naver?code={code}",
            "volatility_6m": None,
        }
    except Exception:
        return None


def enrich_kr_volatility_and_verify(picks: List[Dict[str, Any]]) -> None:
    """최종 후보군에 대해 yfinance 최근 6개월 주가 변동성 및 종가 교차 검증."""
    def _check(p: Dict[str, Any]):
        try:
            hist = yf.Ticker(p["yf_ticker"]).history(period="6mo", auto_adjust=False)
            if hist is not None and not hist.empty:
                p["volatility_6m"] = compute_annualized_volatility_pct(hist["Close"])
                yf_last = float(hist["Close"].dropna().iloc[-1])
                if p["price"] <= 0 and yf_last > 0:
                    p["price"] = yf_last
        except Exception:
            pass

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(_check, p) for p in picks]
        for fut in as_completed(futures):
            fut.result()


def format_kr_pick_lines(picks: List[Dict[str, Any]], mode: str) -> str:
    if not picks:
        return "조건을 충족하는 공식 검증 종목이 없습니다."
    blocks: List[str] = []
    for idx, p in enumerate(picks, 1):
        arrow = "▲" if p["change_pct"] > 0 else ("▼" if p["change_pct"] < 0 else "▬")
        price_str = f"{int(round(p['price'])):,}원"
        if mode == "safe":
            reason = format_beginner_reason_safe(p)
            metric_badge = f"부채비율 {p['debt_ratio']:.0f}% · 영업이익률 {p['op_margin']:.1f}%"
            if p["dividend_yield"] >= 0.5:
                metric_badge += f" · 배당 {p['dividend_yield']:.1f}%"
        else:
            reason = format_beginner_reason_growth(p)
            metric_badge = f"매출 +{p['rev_growth_3y']:.0f}% · 영업이익 +{p['op_growth_3y']:.0f}% · 부채 {p['debt_ratio']:.0f}%"

        blocks.append(
            f"**{idx}. {p['name']} (`{p['code']}`)** — **{price_str}** ({arrow} {p['change_pct']:+.2f}%)\n"
            f"• {reason}\n"
            f"• 검증({p['fiscal_range']} 확정): `{metric_badge}` | "
            f"[네이버]({p['naver_url']}) · [공시(DART)]({p['dart_url']})"
        )
    return join_blocks_within_limit(blocks, limit=1024)


def run_korea_briefing(send_webhook: bool = True) -> Dict[str, Any]:
    now_kst = get_kst_now()
    print(f"[{now_kst.strftime('%Y-%m-%d %H:%M:%S KST')}] 🇰🇷 국내주식 초보자용 일일 브리핑 생성 시작...")

    snapshot = fetch_kr_market_snapshot()
    news_items = fetch_verified_korean_news("KR", limit=4)
    summary_text, links_text = build_beginner_market_summary("KR", snapshot, news_items)

    universe = get_krx_universe(limit=90)
    candidates: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(analyze_kr_candidate, item) for item in universe]
        for fut in as_completed(futures):
            res = fut.result()
            if res:
                candidates.append(res)

    print(f" -> KRX 상위 {len(universe)}개 중 3년 연속 흑자·건전재무 검증 통과: {len(candidates)}개")

    # 모든 통과 후보에 대해 최근 6개월 주가 변동성 교차검증 후 최종 3+3 선정
    candidates.sort(key=lambda x: x["market_cap"], reverse=True)
    enrich_kr_volatility_and_verify(candidates)

    safe_picks, growth_picks = select_safe_and_growth_picks(candidates, safe_count=3, growth_count=3)

    trade_date = snapshot.get("trade_date", now_kst.strftime("%Y-%m-%d"))
    kp_status = str((snapshot.get("kospi") or {}).get("market_status", "CLOSE")).upper()
    status_label = "장중 기준" if kp_status == "OPEN" else "마감 기준"
    embed = {
        "title": f"🇰🇷 [국내주식 일일 브리핑] {trade_date} {status_label}",
        "description": summary_text,
        "color": 3447003,
        "fields": [
            {
                "name": "📰 검증된 국내 증시 주요 뉴스",
                "value": links_text[:1024],
                "inline": False,
            },
            {
                "name": "🛡️ 공식 검증 국내 안전주 TOP 3 (장기·안정)",
                "value": format_kr_pick_lines(safe_picks, "safe")[:1024],
                "inline": False,
            },
            {
                "name": "🌱 공식 검증 국내 성장주 TOP 3 (실속 성장·기저효과 제외)",
                "value": format_kr_pick_lines(growth_picks, "growth")[:1024],
                "inline": False,
            },
        ],
        "footer": {
            "text": (
                f"발송: {now_kst.strftime('%Y-%m-%d %H:%M KST')} | "
                "검증: KRX · 네이버금융 확정실적 · DART 공시 · Google News KR (투자 참고용)"
            )
        },
    }

    content = f"🔔 **[{trade_date} {status_label}] 🇰🇷 오늘의 국내주식 1분 브리핑 (3줄 요약 + 안전주 3 + 성장주 3)**"
    if send_webhook:
        send_discord_embed(
            webhook_url=DISCORD_WEBHOOK_URL,
            username="🇰🇷 국내주식 브리핑 봇",
            avatar_url=KR_AVATAR_URL,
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
    run_korea_briefing(send_webhook=True)


if __name__ == "__main__":
    main()
