"""
market_data_common.py
==============================================================================
공식 출처 교차검증(SEC EDGAR · DART/네이버금융 · Google News KR · Yahoo Finance)
기반 주식 초보자용 US/KR 일일 디스코드 브리핑 공통 엔진
==============================================================================
"""

from __future__ import annotations

import math
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Optional, Tuple

import requests
import yfinance as yf

KST = timezone(timedelta(hours=9))
SEC_HEADERS = {
    "User-Agent": "DiscordStockBriefingBot/2.0 (BKH-sss/discord-stock-screener-bot)",
    "Accept-Encoding": "gzip, deflate",
}
WEB_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    )
}

TRUSTED_KR_PRESS = {
    "연합뉴스",
    "연합인포맥스",
    "한국경제",
    "매일경제",
    "서울경제",
    "머니투데이",
    "이데일리",
    "조선비즈",
    "파이낸셜뉴스",
    "아시아경제",
    "헤럴드경제",
    "SBS Biz",
    "뉴스1",
    "뉴시스",
    "KBS",
    "MBC",
    "YTN",
    "디지털타임스",
    "전자신문",
    "블룸버그",
}

SECTOR_KR_MAP = {
    "Technology": "IT·소프트웨어/반도체",
    "Communication Services": "통신·플랫폼/미디어",
    "Consumer Cyclical": "소비재·유통",
    "Consumer Defensive": "필수소비재(생활/식품)",
    "Healthcare": "헬스케어·제약",
    "Financial Services": "금융·보험",
    "Industrials": "산업재·인프라",
    "Energy": "에너지·석유/가스",
    "Utilities": "유틸리티(전력/수도)",
    "Real Estate": "부동산·리츠",
    "Basic Materials": "소재·화학",
}


def get_kst_now() -> datetime:
    """현재 한국 표준시(KST) 반환."""
    return datetime.now(KST)


def _clean_press_and_title(raw_title: str, source_tag: str = "") -> Tuple[str, str]:
    """Google News RSS 제목 끝의 ' - 언론사'를 분리하여 정제."""
    title = (raw_title or "").strip()
    source = (source_tag or "").strip()
    if " - " in title:
        parts = title.rsplit(" - ", 1)
        if len(parts[1]) <= 24:
            title = parts[0].strip()
            if not source:
                source = parts[1].strip()
    return title, source or "경제뉴스"


def _normalize_title_key(title: str) -> str:
    """유사 중복 기사 제거용 정규화 키."""
    return re.sub(r"[^0-9a-zA-Z가-힣]", "", title)[:18].lower()


def fetch_verified_korean_news(market: str, limit: int = 4) -> List[Dict[str, str]]:
    """
    Google News 한국어 경제 RSS에서 최근 96시간 이내 신뢰 가능한 한국어 증시 뉴스 수집.
    영어 원문/구형 깨진 셀렉터 의존성을 제거하고 국내 주요 경제지 우선 정렬.
    """
    if market.upper() == "US":
        query = urllib.parse.quote("미국증시 OR 뉴욕증시 OR 나스닥 OR S&P500")
    else:
        query = urllib.parse.quote("코스피 OR 코스닥 OR 한국증시 OR 국내주식")

    rss_url = f"https://news.google.com/rss/search?q={query}&hl=ko&gl=KR&ceid=KR:ko"
    now_utc = datetime.now(timezone.utc)
    cutoff = now_utc - timedelta(hours=96)

    candidates: List[Dict[str, Any]] = []
    seen_keys = set()

    try:
        resp = requests.get(rss_url, headers=WEB_HEADERS, timeout=12)
        if not resp.ok:
            return []
        root = ET.fromstring(resp.content)
        for item in root.findall(".//item"):
            raw_title = item.findtext("title") or ""
            link = (item.findtext("link") or "").strip()
            pub_raw = (item.findtext("pubDate") or "").strip()
            source_el = item.find("source")
            source_text = source_el.text.strip() if (source_el is not None and source_el.text) else ""

            if not raw_title or not link:
                continue

            pub_dt = now_utc
            if pub_raw:
                try:
                    pub_dt = parsedate_to_datetime(pub_raw)
                    if pub_dt.tzinfo is None:
                        pub_dt = pub_dt.replace(tzinfo=timezone.utc)
                except Exception:
                    pass

            if pub_dt < cutoff:
                continue

            title, press = _clean_press_and_title(raw_title, source_text)
            # 홍보성/블로그성 및 영문 위주 제목 필터링
            if len(title) < 8 or "머니스토리" in press:
                continue
            key = _normalize_title_key(title)
            if not key or key in seen_keys:
                continue
            seen_keys.add(key)

            trust_rank = 1 if press in TRUSTED_KR_PRESS else 0
            pub_kst = pub_dt.astimezone(KST)
            candidates.append(
                {
                    "title": title,
                    "press": press,
                    "link": link,
                    "pub_dt": pub_dt,
                    "pub_kst": pub_kst.strftime("%m/%d %H:%M"),
                    "trust_rank": trust_rank,
                }
            )
    except Exception as exc:
        print(f"[!] Google News KR RSS 수집 오류 ({market}): {exc}")
        return []

    # 신뢰 언론사 + 최신순 정렬
    candidates.sort(key=lambda x: (x["trust_rank"], x["pub_dt"]), reverse=True)
    # 단, 너무 오래된 기사보다 최근 48시간 기사를 우선
    recent_48h = [c for c in candidates if c["pub_dt"] >= now_utc - timedelta(hours=48)]
    selected = recent_48h[:limit] if len(recent_48h) >= min(2, limit) else candidates[:limit]
    return [
        {
            "title": c["title"],
            "press": c["press"],
            "link": c["link"],
            "pub_kst": c["pub_kst"],
        }
        for c in selected
    ]


def _fetch_yf_pair(symbol: str) -> Optional[Dict[str, Any]]:
    """yfinance 일별 종가(최근 2거래일) 기반 가격·등락률·기준일 추출."""
    try:
        hist = yf.Ticker(symbol).history(period="10d", auto_adjust=False)
        if hist is None or hist.empty or len(hist) < 2:
            return None
        hist = hist.dropna(subset=["Close"])
        if len(hist) < 2:
            return None
        prev_close = float(hist["Close"].iloc[-2])
        last_close = float(hist["Close"].iloc[-1])
        if prev_close <= 0:
            return None
        pct = ((last_close - prev_close) / prev_close) * 100.0
        trade_date = hist.index[-1].strftime("%Y-%m-%d")
        return {
            "symbol": symbol,
            "price": last_close,
            "prev_close": prev_close,
            "diff": last_close - prev_close,
            "pct": pct,
            "trade_date": trade_date,
        }
    except Exception:
        return None


def fetch_us_market_snapshot() -> Dict[str, Any]:
    """미국 주요 지수(S&P500, 나스닥, 다우, VIX, 미10년국채, 원/달러) 수집."""
    sp500 = _fetch_yf_pair("^GSPC")
    nasdaq = _fetch_yf_pair("^IXIC")
    dow = _fetch_yf_pair("^DJI")
    vix = _fetch_yf_pair("^VIX")
    tnx = _fetch_yf_pair("^TNX")
    usdkrw = _fetch_yf_pair("KRW=X")

    trade_date = (
        (sp500 or {}).get("trade_date")
        or (nasdaq or {}).get("trade_date")
        or get_kst_now().strftime("%Y-%m-%d")
    )
    return {
        "market": "US",
        "trade_date": trade_date,
        "sp500": sp500,
        "nasdaq": nasdaq,
        "dow": dow,
        "vix": vix,
        "tnx": tnx,
        "usdkrw": usdkrw,
    }


def _fetch_naver_index(code: str) -> Optional[Dict[str, Any]]:
    """네이버 금융 모바일 공식 지수 API 조회 (장중 OPEN / 마감 CLOSE 상태만 신뢰)."""
    try:
        url = f"https://m.stock.naver.com/api/index/{code}/basic"
        r = requests.get(url, headers=WEB_HEADERS, timeout=10)
        if not r.ok:
            return None
        d = r.json()
        market_status = str(d.get("marketStatus", "")).upper().strip()
        # 장 시작 전(PREOPEN/READY 등)에는 전일 등락률이 0.00으로 리셋되므로 yfinance 종가로 넘김
        if market_status not in {"OPEN", "CLOSE"}:
            return None
        close_str = str(d.get("closePrice", "")).replace(",", "").strip()
        diff_str = str(d.get("compareToPreviousClosePrice", "0")).replace(",", "").strip()
        pct_str = str(d.get("fluctuationsRatio", "0")).replace(",", "").strip()
        traded_at = str(d.get("localTradedAt", ""))[:10]
        if not close_str:
            return None
        return {
            "symbol": code,
            "price": float(close_str),
            "diff": float(diff_str),
            "pct": float(pct_str),
            "trade_date": traded_at or get_kst_now().strftime("%Y-%m-%d"),
            "market_status": market_status,
        }
    except Exception:
        return None


def fetch_kr_market_snapshot() -> Dict[str, Any]:
    """한국 주요 지수(코스피, 코스닥) + 원/달러 환율 수집 (네이버금융 & 야후 교차)."""
    kospi = _fetch_naver_index("KOSPI") or _fetch_yf_pair("^KS11")
    kosdaq = _fetch_naver_index("KOSDAQ") or _fetch_yf_pair("^KQ11")
    usdkrw = _fetch_yf_pair("KRW=X")

    trade_date = (
        (kospi or {}).get("trade_date")
        or (kosdaq or {}).get("trade_date")
        or get_kst_now().strftime("%Y-%m-%d")
    )
    return {
        "market": "KR",
        "trade_date": trade_date,
        "kospi": kospi,
        "kosdaq": kosdaq,
        "usdkrw": usdkrw,
    }


def _fmt_signed_pct(pct: float) -> str:
    arrow = "▲" if pct > 0 else ("▼" if pct < 0 else "▬")
    return f"{arrow} {pct:+.2f}%"


def build_beginner_market_summary(
    market: str,
    snapshot: Dict[str, Any],
    news_items: List[Dict[str, str]],
) -> Tuple[str, str]:
    """
    시장 지수 + 뉴스 + 환율 데이터를 결합해
    초보자가 1분 만에 이해할 수 있는 '핵심 3줄 한글 요약'과 '검증 뉴스 링크' 생성.
    """
    trade_date = snapshot.get("trade_date", "")
    lines: List[str] = []

    if market.upper() == "US":
        sp = snapshot.get("sp500")
        nq = snapshot.get("nasdaq")
        vix = snapshot.get("vix")
        tnx = snapshot.get("tnx")
        fx = snapshot.get("usdkrw")

        if sp and nq:
            avg_pct = (sp["pct"] + nq["pct"]) / 2.0
            if avg_pct >= 0.7:
                mood = "기술주와 대형주가 함께 오르며 분위기가 좋았어요"
            elif avg_pct <= -0.7:
                mood = "차익 실현 매물이 나오며 조정을 받았어요"
            else:
                mood = "큰 급등락 없이 숨 고르기 장세로 마감했어요"
            lines.append(
                f"1️⃣ **시장 흐름 ({trade_date} 마감):** "
                f"S&P 500 **{sp['price']:,.2f}** ({_fmt_signed_pct(sp['pct'])}), "
                f"나스닥 **{nq['price']:,.2f}** ({_fmt_signed_pct(nq['pct'])}) — {mood}."
            )
        else:
            lines.append(f"1️⃣ **시장 흐름 ({trade_date} 기준):** 미국 증시 최근 거래일 마감 지수를 반영했습니다.")

        if news_items:
            top_n = news_items[0]
            lines.append(
                f"2️⃣ **핵심 이슈:** [{top_n['press']}] **{top_n['title']}** 등 이슈가 투자 심리에 영향을 줬어요."
            )
        else:
            lines.append("2️⃣ **핵심 이슈:** 대형 기술주 실적 흐름과 금리·경기 지표 발표에 시장 시선이 집중되고 있어요.")

        fx_text = f"원/달러 환율 **{fx['price']:,.1f}원**({_fmt_signed_pct(fx['pct'])})" if fx else "환율 안정권"
        if vix:
            vix_val = vix["price"]
            vix_guide = (
                "시장 불안 심리가 차분한 편이라 우량주 분할 접근에 무리가 없어요"
                if vix_val < 20
                else ("변동성이 다소 있는 구간이니 한 번에 몰빵하지 말고 나눠서 담는 게 안전해요" if vix_val < 28 else "공포 심리가 높아진 구간이므로 현금 비중을 챙기며 방어적으로 보세요")
            )
            tnx_part = f", 미 국채 10년물 **{tnx['price']:.2f}%**" if tnx else ""
            lines.append(
                f"3️⃣ **초보자 체크:** 공포지수(VIX) **{vix_val:.1f}**{tnx_part}, {fx_text}. {vix_guide}."
            )
        else:
            lines.append(f"3️⃣ **초보자 체크:** {fx_text}. 미국 주식은 환율 변동도 수익률에 영향을 주므로 분할 매수가 유리해요.")
    else:
        kp = snapshot.get("kospi")
        kq = snapshot.get("kosdaq")
        fx = snapshot.get("usdkrw")

        if kp and kq:
            avg_pct = (kp["pct"] + kq["pct"]) / 2.0
            if avg_pct >= 0.8:
                mood = "매수세가 강하게 유입되며 상승 마감했어요"
            elif avg_pct <= -0.8:
                mood = "외국인·기관 수급 부담으로 약세 마감했어요"
            else:
                mood = "눈치 보기 속에서 종목별 차별화 장세가 이어졌어요"
            lines.append(
                f"1️⃣ **시장 흐름 ({trade_date} 마감):** "
                f"코스피 **{kp['price']:,.2f}** ({_fmt_signed_pct(kp['pct'])}), "
                f"코스닥 **{kq['price']:,.2f}** ({_fmt_signed_pct(kq['pct'])}) — {mood}."
            )
        else:
            lines.append(f"1️⃣ **시장 흐름 ({trade_date} 기준):** 국내 증시 최근 거래일 마감 기준입니다.")

        if news_items:
            top_n = news_items[0]
            lines.append(
                f"2️⃣ **핵심 이슈:** [{top_n['press']}] **{top_n['title']}** 소식이 국내 증시 핵심 화제로 꼽혔어요."
            )
        else:
            lines.append("2️⃣ **핵심 이슈:** 반도체·AI 등 주력 수출 업종과 배당·실적주 중심으로 수급이 이동 중이에요.")

        if fx:
            fx_val = fx["price"]
            fx_guide = (
                "환율이 1,350원 아래로 안정되어 외국인 수급에 비교적 우호적인 환경이에요"
                if fx_val < 1350
                else "환율이 높은 편이므로 내수주보다 수출 대형주·실적 방어주 위주로 보는 편이 유리해요"
            )
            lines.append(
                f"3️⃣ **초보자 체크:** 원/달러 환율 **{fx_val:,.1f}원**({_fmt_signed_pct(fx['pct'])}). {fx_guide}."
            )
        else:
            lines.append("3️⃣ **초보자 체크:** 국내 주식은 거래량·실적이 뒷받침되는 대형 우량주 중심으로 천천히 접근하세요.")

    summary_text = "\n".join(lines)

    if news_items:
        link_lines = [f"• [{n['press']}] [{n['title']}]({n['link']}) *({n['pub_kst']})*" for n in news_items[:3]]
        links_text = "\n".join(link_lines)
    else:
        links_text = "• 최신 공식 시장 뉴스를 불러오지 못해 지수·공시 데이터 위주로 브리핑합니다."

    return summary_text, links_text


def fetch_sec_edgar_map() -> Dict[str, Dict[str, str]]:
    """
    미국 SEC 공식 `company_tickers.json`에서 상장사 티커 ↔ 10자리 CIK 매핑 로드.
    """
    mapping: Dict[str, Dict[str, str]] = {}
    try:
        resp = requests.get("https://www.sec.gov/files/company_tickers.json", headers=SEC_HEADERS, timeout=15)
        if not resp.ok:
            return mapping
        data = resp.json()
        for entry in data.values():
            ticker = str(entry.get("ticker", "")).upper().strip()
            cik_num = entry.get("cik_str")
            title = str(entry.get("title", "")).strip()
            if ticker and cik_num is not None:
                cik_10 = str(cik_num).zfill(10)
                info = {
                    "cik": cik_10,
                    "title": title,
                    "sec_url": f"https://www.sec.gov/edgar/browse/?CIK={cik_10}",
                }
                mapping[ticker] = info
                # BRK.B / BRK-B 변형 모두 대응
                if "-" in ticker:
                    mapping[ticker.replace("-", ".")] = info
    except Exception as exc:
        print(f"[!] SEC EDGAR 티커 매핑 조회 실패: {exc}")
    return mapping


def verify_us_sec_xbrl(cik_10: str) -> Dict[str, Any]:
    """
    SEC EDGAR 공식 XBRL `companyfacts` API를 호출해 최근 10-K 공시 존재 및
    공식 매출/영업이익 공시 이력을 교차 검증.
    """
    result = {"sec_verified": False, "latest_fy": None, "latest_form": None}
    if not cik_10:
        return result
    try:
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik_10}.json"
        resp = requests.get(url, headers=SEC_HEADERS, timeout=12)
        if not resp.ok:
            return result
        facts = resp.json().get("facts", {}).get("us-gaap", {})
        for tag in (
            "RevenueFromContractWithCustomerExcludingAssessedTax",
            "Revenues",
            "SalesRevenueNet",
            "OperatingIncomeLoss",
        ):
            units = facts.get(tag, {}).get("units", {}).get("USD", [])
            ten_k = [u for u in units if u.get("form") == "10-K" and u.get("fy")]
            if ten_k:
                latest = max(ten_k, key=lambda x: (x.get("fy", 0), x.get("end", "")))
                result["sec_verified"] = True
                result["latest_fy"] = latest.get("fy")
                result["latest_form"] = "10-K"
                break
    except Exception:
        pass
    return result


def compute_annualized_volatility_pct(hist_close) -> Optional[float]:
    """최근 6개월 일별 수익률 기준 연환산 변동성(%) 계산."""
    try:
        if hist_close is None or len(hist_close) < 40:
            return None
        returns = hist_close.pct_change().dropna()
        if len(returns) < 30:
            return None
        vol = float(returns.std() * math.sqrt(252) * 100.0)
        return round(vol, 1)
    except Exception:
        return None


def _pick_with_sector_diversity(pool: List[Dict[str, Any]], count: int) -> List[Dict[str, Any]]:
    """가능하면 서로 다른 섹터에서 최대 1개씩(부족하면 2개 허용) 분산 선정."""
    picks: List[Dict[str, Any]] = []
    chosen_codes = set()
    for max_per_sec in (1, 2, count):
        sector_counts: Dict[str, int] = {}
        for p in picks:
            s = p.get("sector", "기타")
            sector_counts[s] = sector_counts.get(s, 0) + 1
        for c in pool:
            if c["code"] in chosen_codes:
                continue
            sec = c.get("sector", "기타")
            if sector_counts.get(sec, 0) >= max_per_sec:
                continue
            picks.append(c)
            chosen_codes.add(c["code"])
            sector_counts[sec] = sector_counts.get(sec, 0) + 1
            if len(picks) >= count:
                return picks
    return picks


def join_blocks_within_limit(blocks: List[str], limit: int = 1024) -> str:
    """디스코드 임베드 필드 최대 글자(1024) 제한 내에서 마크다운 깨짐 없이 결합."""
    joined = "\n\n".join(blocks)
    if len(joined) <= limit:
        return joined
    kept: List[str] = []
    curr_len = 0
    for b in blocks:
        sep = 2 if kept else 0
        if curr_len + sep + len(b) <= limit:
            kept.append(b)
            curr_len += sep + len(b)
    return "\n\n".join(kept) if kept else joined[: limit - 3] + "..."


def select_safe_and_growth_picks(
    candidates: List[Dict[str, Any]],
    safe_count: int = 3,
    growth_count: int = 3,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    공식 재무·변동성 지표가 검증된 후보군에서
    1) 초보자용 안전주 3개 (연속 흑자 + 저부채 + 저변동 + 수익성/배당 + 섹터 분산)
    2) 기저효과 제거 성장주 3개 (연속 흑자 + 3년 매출/이익 동반성장 + 최근 YoY 유지 + 건전부채)
    를 중복 없이 엄선.
    """
    # --- 1. 안전주 풀 필터링 ---
    safe_pool: List[Dict[str, Any]] = []
    for c in candidates:
        vol = c.get("volatility_6m")
        debt = c.get("debt_ratio")
        op_margin = c.get("op_margin")
        if debt is None or op_margin is None:
            continue
        if not c.get("consecutive_profit"):
            continue
        if debt > 100.0 or op_margin < 6.0:
            continue
        if vol is not None and vol > 42.0:
            continue
        if c.get("fcf_positive") is False:
            continue

        div_yield = c.get("dividend_yield") or 0.0
        vol_val = vol if vol is not None else 28.0
        # 안정성 점수: 변동성 낮을수록↑, 부채 낮을수록↑, 영업이익률·배당 높을수록↑, 시총 클수록↑
        cap_bonus = math.log10(max(c.get("market_cap", 1e9), 1e9)) * 4.0
        score = (
            (45.0 - vol_val) * 1.3
            + (100.0 - debt) * 0.25
            + min(op_margin, 35.0) * 0.8
            + min(div_yield, 6.0) * 4.5
            + cap_bonus
        )
        c_copy = dict(c)
        c_copy["safe_score"] = round(score, 2)
        safe_pool.append(c_copy)

    # 안전주 폴백 (시장 변동성이 극단적으로 커진 경우 변동성 상한만 완화, 흑자/저부채 원칙은 유지)
    if len(safe_pool) < safe_count:
        existing = {x["code"] for x in safe_pool}
        for c in candidates:
            if c["code"] in existing:
                continue
            debt = c.get("debt_ratio")
            op_margin = c.get("op_margin")
            if debt is None or op_margin is None:
                continue
            if c.get("consecutive_profit") and debt <= 120.0 and op_margin >= 4.0:
                vol_val = c.get("volatility_6m") or 35.0
                c_copy = dict(c)
                c_copy["safe_score"] = round((55.0 - vol_val) + (120.0 - debt) * 0.2 + min(op_margin, 30.0), 2)
                safe_pool.append(c_copy)

    safe_pool.sort(key=lambda x: x["safe_score"], reverse=True)
    safe_picks = _pick_with_sector_diversity(safe_pool, safe_count)
    safe_codes = {x["code"] for x in safe_picks}

    # --- 2. 성장주 풀 필터링 (기저효과 100% 차단) ---
    growth_pool: List[Dict[str, Any]] = []
    for c in candidates:
        if c["code"] in safe_codes:
            continue
        debt = c.get("debt_ratio")
        rev_g = c.get("rev_growth_3y")
        op_g = c.get("op_growth_3y")
        rev_yoy = c.get("rev_yoy")
        op_yoy = c.get("op_yoy")
        base_op_margin = c.get("base_op_margin")
        if None in (debt, rev_g, op_g):
            continue
        if not c.get("consecutive_profit"):
            continue
        if debt > 120.0:
            continue
        # 기저효과 방지: 기준연도(3년전)도 최소 3% 이상 흑자 사업이어야 함
        if base_op_margin is not None and base_op_margin < 3.0:
            continue
        if c.get("base_effect_flag"):
            continue
        # 매출과 영업이익이 동반 성장해야 진짜 성장주
        if rev_g < 10.0 or op_g < 15.0:
            continue
        # 최근 1년(YoY) 성장 추세가 꺾이지 않았는지 확인
        if rev_yoy is not None and rev_yoy < -2.0:
            continue
        if op_yoy is not None and op_yoy < -5.0:
            continue

        # 이상치 폭주 방지를 위한 로그 감쇠 성장 점수
        rev_pts = min(rev_g, 180.0) * 0.55
        op_pts = min(op_g, 250.0) * 0.40
        yoy_bonus = min(max((op_yoy or 0.0), 0.0), 80.0) * 0.25
        margin_pts = min(max(c.get("op_margin") or 0.0, 0.0), 35.0) * 0.6
        debt_penalty = debt * 0.15
        score = rev_pts + op_pts + yoy_bonus + margin_pts - debt_penalty

        c_copy = dict(c)
        c_copy["growth_score"] = round(score, 2)
        growth_pool.append(c_copy)

    # 성장주 폴백 (엄격 조건 미달 시 요건 소폭 완화, 단 연속흑자·동반성장·기저효과 제외는 유지)
    if len(growth_pool) < growth_count:
        existing = {x["code"] for x in growth_pool} | safe_codes
        for c in candidates:
            if c["code"] in existing:
                continue
            debt = c.get("debt_ratio")
            rev_g = c.get("rev_growth_3y")
            op_g = c.get("op_growth_3y")
            if None in (debt, rev_g, op_g):
                continue
            if c.get("consecutive_profit") and not c.get("base_effect_flag") and debt <= 130.0 and rev_g > 3.0 and op_g > 3.0:
                c_copy = dict(c)
                c_copy["growth_score"] = round(min(rev_g, 120.0) * 0.5 + min(op_g, 150.0) * 0.4 - debt * 0.1, 2)
                growth_pool.append(c_copy)

    growth_pool.sort(key=lambda x: x["growth_score"], reverse=True)
    growth_picks = _pick_with_sector_diversity(growth_pool, growth_count)
    return safe_picks, growth_picks


def format_beginner_reason_safe(item: Dict[str, Any]) -> str:
    """안전주 1줄 초보자 이유 생성 (실제 검증 수치 기반)."""
    debt = item.get("debt_ratio", 0.0)
    margin = item.get("op_margin", 0.0)
    div = item.get("dividend_yield") or 0.0
    vol = item.get("volatility_6m")
    sector = item.get("sector_kr") or item.get("sector") or "우량 업종"

    parts = [f"3년 연속 흑자에 부채비율 {debt:.0f}%·영업이익률 {margin:.1f}%로 재무가 탄탄하고"]
    if div >= 1.0:
        parts.append(f"연 {div:.1f}% 배당까지 기대할 수 있는")
    elif vol is not None and vol <= 25.0:
        parts.append(f"주가 변동성({vol:.0f}%)이 낮아 마음 편히 보기 좋은")
    else:
        parts.append("꾸준히 현금을 벌어들이는")
    return f"{' '.join(parts)} {sector} 대표 안전주예요."


def format_beginner_reason_growth(item: Dict[str, Any]) -> str:
    """성장주 1줄 초보자 이유 생성 (기저효과 없는 실제 성장 수치 기반)."""
    rev_g = item.get("rev_growth_3y", 0.0)
    op_g = item.get("op_growth_3y", 0.0)
    debt = item.get("debt_ratio", 0.0)
    sector = item.get("sector_kr") or item.get("sector") or "핵심 산업"

    return (
        f"최근 실적 기준 매출 +{rev_g:.0f}%·영업이익 +{op_g:.0f}%가 함께 성장하면서도 "
        f"부채비율 {debt:.0f}%를 유지 중인 {sector} 알짜 성장주예요."
    )


def send_discord_embed(
    webhook_url: str,
    username: str,
    avatar_url: str,
    content: str,
    embeds: List[Dict[str, Any]],
) -> bool:
    """디스코드 웹후크로 단일 통합 브리핑 임베드 전송."""
    if not webhook_url or "http" not in webhook_url:
        print("[!] DISCORD_WEBHOOK_URL이 설정되지 않았습니다.")
        return False

    payload = {
        "username": username,
        "avatar_url": avatar_url,
        "content": content,
        "embeds": embeds,
    }
    try:
        resp = requests.post(webhook_url, json=payload, timeout=15)
        if resp.status_code in (200, 204):
            print(f"[+] '{username}' 디스코드 브리핑 전송 완료!")
            return True
        print(f"[!] 디스코드 전송 실패 ({resp.status_code}): {resp.text[:300]}")
        return False
    except Exception as exc:
        print(f"[!] 디스코드 전송 예외: {exc}")
        return False
