import unittest
from unittest import mock

import market_data_common as mdc
from korea_stock_bot import format_kr_pick_lines
from stock_bot import format_us_pick_lines


class TestStockBriefingRevamp(unittest.TestCase):
    def test_select_safe_and_growth_anti_base_effect_and_diversity(self):
        candidates = [
            # 기저효과 트랩 (이익 +400%지만 base_effect_flag=True -> 성장주에서 제외되어야 함)
            {
                "code": "TRAP",
                "name": "기저트랩",
                "price": 100.0,
                "change_pct": 1.0,
                "market_cap": 5e10,
                "debt_ratio": 20.0,
                "op_margin": 12.0,
                "base_op_margin": 1.2,
                "dividend_yield": 0.0,
                "consecutive_profit": True,
                "fcf_positive": True,
                "rev_growth_3y": 50.0,
                "op_growth_3y": 400.0,
                "rev_yoy": 15.0,
                "op_yoy": 50.0,
                "base_effect_flag": True,
                "sector": "Tech",
                "sector_kr": "IT",
                "volatility_6m": 55.0,
            },
            # 안전주 후보 3개 (서로 다른 섹터)
            {
                "code": "SAFE1",
                "name": "안전1",
                "price": 100.0,
                "change_pct": 0.5,
                "market_cap": 2e11,
                "debt_ratio": 25.0,
                "op_margin": 22.0,
                "base_op_margin": 20.0,
                "dividend_yield": 3.0,
                "consecutive_profit": True,
                "fcf_positive": True,
                "rev_growth_3y": 8.0,
                "op_growth_3y": 10.0,
                "rev_yoy": 3.0,
                "op_yoy": 4.0,
                "base_effect_flag": False,
                "sector": "Consumer",
                "sector_kr": "필수소비재",
                "volatility_6m": 16.0,
            },
            {
                "code": "SAFE2",
                "name": "안전2",
                "price": 100.0,
                "change_pct": -0.2,
                "market_cap": 1.5e11,
                "debt_ratio": 30.0,
                "op_margin": 20.0,
                "base_op_margin": 18.0,
                "dividend_yield": 2.5,
                "consecutive_profit": True,
                "fcf_positive": True,
                "rev_growth_3y": 6.0,
                "op_growth_3y": 8.0,
                "rev_yoy": 2.0,
                "op_yoy": 3.0,
                "base_effect_flag": False,
                "sector": "Healthcare",
                "sector_kr": "헬스케어",
                "volatility_6m": 18.0,
            },
            {
                "code": "SAFE3",
                "name": "안전3",
                "price": 100.0,
                "change_pct": 0.1,
                "market_cap": 1.2e11,
                "debt_ratio": 35.0,
                "op_margin": 19.0,
                "base_op_margin": 17.0,
                "dividend_yield": 2.2,
                "consecutive_profit": True,
                "fcf_positive": True,
                "rev_growth_3y": 7.0,
                "op_growth_3y": 9.0,
                "rev_yoy": 2.5,
                "op_yoy": 3.0,
                "base_effect_flag": False,
                "sector": "Financials",
                "sector_kr": "금융",
                "volatility_6m": 19.0,
            },
            # 동일 섹터 고점수 안전주 (섹터 분산으로 인해 밀려야 함)
            {
                "code": "SAFE_DUP",
                "name": "안전중복",
                "price": 100.0,
                "change_pct": 0.2,
                "market_cap": 1.8e11,
                "debt_ratio": 28.0,
                "op_margin": 21.0,
                "base_op_margin": 19.0,
                "dividend_yield": 2.8,
                "consecutive_profit": True,
                "fcf_positive": True,
                "rev_growth_3y": 7.0,
                "op_growth_3y": 9.0,
                "rev_yoy": 2.0,
                "op_yoy": 3.0,
                "base_effect_flag": False,
                "sector": "Consumer",
                "sector_kr": "필수소비재",
                "volatility_6m": 17.0,
            },
            # 진성 성장주 3개
            {
                "code": "GROW1",
                "name": "성장1",
                "price": 200.0,
                "change_pct": 2.1,
                "market_cap": 1e11,
                "debt_ratio": 30.0,
                "op_margin": 25.0,
                "base_op_margin": 15.0,
                "dividend_yield": 0.1,
                "consecutive_profit": True,
                "fcf_positive": True,
                "rev_growth_3y": 80.0,
                "op_growth_3y": 140.0,
                "rev_yoy": 25.0,
                "op_yoy": 40.0,
                "base_effect_flag": False,
                "sector": "Tech",
                "sector_kr": "IT",
                "volatility_6m": 44.0,
            },
            {
                "code": "GROW2",
                "name": "성장2",
                "price": 150.0,
                "change_pct": 1.4,
                "market_cap": 8e10,
                "debt_ratio": 40.0,
                "op_margin": 18.0,
                "base_op_margin": 12.0,
                "dividend_yield": 0.3,
                "consecutive_profit": True,
                "fcf_positive": True,
                "rev_growth_3y": 55.0,
                "op_growth_3y": 90.0,
                "rev_yoy": 18.0,
                "op_yoy": 22.0,
                "base_effect_flag": False,
                "sector": "Industrials",
                "sector_kr": "산업재",
                "volatility_6m": 43.0,
            },
            {
                "code": "GROW3",
                "name": "성장3",
                "price": 120.0,
                "change_pct": 0.9,
                "market_cap": 7e10,
                "debt_ratio": 45.0,
                "op_margin": 16.0,
                "base_op_margin": 10.0,
                "dividend_yield": 0.2,
                "consecutive_profit": True,
                "fcf_positive": True,
                "rev_growth_3y": 40.0,
                "op_growth_3y": 75.0,
                "rev_yoy": 12.0,
                "op_yoy": 18.0,
                "base_effect_flag": False,
                "sector": "Healthcare",
                "sector_kr": "헬스케어",
                "volatility_6m": 43.0,
            },
        ]
        safe, growth = mdc.select_safe_and_growth_picks(candidates, safe_count=3, growth_count=3)
        self.assertEqual([s["code"] for s in safe], ["SAFE1", "SAFE2", "SAFE3"])
        self.assertEqual([g["code"] for g in growth], ["GROW1", "GROW2", "GROW3"])
        self.assertNotIn("TRAP", [g["code"] for g in growth])
        self.assertTrue(set(s["code"] for s in safe).isdisjoint(g["code"] for g in growth))

    def test_naver_preopen_ignored(self):
        mock_resp = mock.MagicMock(ok=True)
        mock_resp.json.return_value = {
            "marketStatus": "PREOPEN",
            "closePrice": "4,915.68",
            "fluctuationsRatio": "0.00",
            "localTradedAt": "2026-11-30T08:20:00+09:00",
        }
        with mock.patch("market_data_common.requests.get", return_value=mock_resp):
            self.assertIsNone(mdc._fetch_naver_index("KOSPI"))

    def test_beginner_summary_3_lines_and_no_chart_jargon(self):
        snap = {
            "trade_date": "2026-11-27",
            "sp500": {"price": 7297.49, "pct": 1.60},
            "nasdaq": {"price": 24129.50, "pct": 2.31},
            "vix": {"price": 23.8, "pct": -11.16},
            "tnx": {"price": 4.94, "pct": 1.82},
            "usdkrw": {"price": 1333.0, "pct": -0.78},
        }
        news = [{"press": "이데일리", "title": "뉴욕증시 반도체 반등", "link": "https://example.com", "pub_kst": "11/30 07:30"}]
        summary, links = mdc.build_beginner_market_summary("US", snap, news)
        self.assertIn("1️⃣", summary)
        self.assertIn("2️⃣", summary)
        self.assertIn("3️⃣", summary)
        for forbidden in ("RSI", "MACD", "볼린저"):
            self.assertNotIn(forbidden, summary)
        self.assertIn("이데일리", links)

    def test_join_blocks_within_limit_never_breaks_markdown(self):
        b = "**1. 테스트 (`000000`)**\n• 설명\n• [네이버](https://example.com)"
        out = mdc.join_blocks_within_limit([b, b, b], limit=1024)
        self.assertLessEqual(len(out), 1024)
        self.assertEqual(out.count("[네이버](https://example.com)"), 3)


if __name__ == "__main__":
    unittest.main()
