"""
stock_news_bot.py
==============================================================================
수동 테스트/보조 뉴스 브리핑 모듈 (구형 네이버 크롤러 및 영문 원문 7개 나열 폐기)
- Google News 한국어 경제 RSS + 지수 스냅샷 기반 3줄 한글 요약만 발송
==============================================================================
"""

from __future__ import annotations

import os
from dotenv import load_dotenv

from market_data_common import (
    build_beginner_market_summary,
    fetch_kr_market_snapshot,
    fetch_us_market_snapshot,
    fetch_verified_korean_news,
    get_kst_now,
    send_discord_embed,
)

load_dotenv()

KR_DISCORD_WEBHOOK_URL = os.getenv("KR_DISCORD_WEBHOOK_URL") or os.getenv("DISCORD_WEBHOOK_URL", "")
US_DISCORD_WEBHOOK_URL = os.getenv("US_DISCORD_WEBHOOK_URL") or os.getenv("DISCORD_WEBHOOK_URL", "")

KR_AVATAR = (
    "https://upload.wikimedia.org/wikipedia/commons/thumb/0/09/"
    "Flag_of_South_Korea.svg/800px-Flag_of_South_Korea.svg.png"
)
US_AVATAR = (
    "https://upload.wikimedia.org/wikipedia/commons/thumb/a/a4/"
    "Flag_of_the_United_States.svg/800px-Flag_of_the_United_States.svg.png"
)


def main():
    now_str = get_kst_now().strftime("%Y-%m-%d %H:%M KST")
    print(f"[{now_str}] 국내/미국 증시 한국어 뉴스 3줄 요약 수동 발송 시작...")

    kr_snap = fetch_kr_market_snapshot()
    kr_news = fetch_verified_korean_news("KR", limit=3)
    kr_summary, kr_links = build_beginner_market_summary("KR", kr_snap, kr_news)
    send_discord_embed(
        webhook_url=KR_DISCORD_WEBHOOK_URL,
        username="🇰🇷 국내증시 브리핑 봇",
        avatar_url=KR_AVATAR,
        content=f"📰 **[{kr_snap.get('trade_date')} 기준] 국내 증시 핵심 3줄 뉴스 브리핑**",
        embeds=[
            {
                "title": "🇰🇷 국내 증시 핵심 3줄 요약",
                "description": kr_summary,
                "color": 3447003,
                "fields": [{"name": "검증 뉴스 원문", "value": kr_links[:1024], "inline": False}],
                "footer": {"text": f"발송: {now_str} | Google News KR · KRX"},
            }
        ],
    )

    us_snap = fetch_us_market_snapshot()
    us_news = fetch_verified_korean_news("US", limit=3)
    us_summary, us_links = build_beginner_market_summary("US", us_snap, us_news)
    send_discord_embed(
        webhook_url=US_DISCORD_WEBHOOK_URL,
        username="🇺🇸 미국증시 브리핑 봇",
        avatar_url=US_AVATAR,
        content=f"📰 **[{us_snap.get('trade_date')} 기준] 미국 증시 핵심 3줄 뉴스 브리핑**",
        embeds=[
            {
                "title": "🇺🇸 미국 증시 핵심 3줄 요약",
                "description": us_summary,
                "color": 15105570,
                "fields": [{"name": "검증 뉴스 원문 (한국어)", "value": us_links[:1024], "inline": False}],
                "footer": {"text": f"발송: {now_str} | Google News KR · Yahoo Finance"},
            }
        ],
    )


if __name__ == "__main__":
    main()
