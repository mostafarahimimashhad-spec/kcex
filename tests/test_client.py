import unittest
from unittest import mock

import kcex_client as k


class ClientParsingTests(unittest.TestCase):
    def test_ticker_normalization_kcex_format(self):
        t = k.normalize_ticker({"symbol": "BTCUSDT", "lastPrice": "110", "openPrice": "100",
                                "priceChangePercent": "0.1", "quoteVolume": "5000000",
                                "bidPrice": "109", "bidQty": "2", "askPrice": "111", "askQty": "3"})
        self.assertAlmostEqual(t["change_pct"], 10.0)
        self.assertEqual(t["turnover_usdt"], 5_000_000.0)
        self.assertIsNone(t["open_interest"])

    def test_change_fraction_fallback(self):
        self.assertAlmostEqual(k.normalize_change_pct({"priceChangePercent": "0.0779"}), 7.79)

    def test_kline_parse_and_open_candle_dropped(self):
        import time
        now = int(time.time())
        base = (now // 3600) * 3600
        rows = [[(base - 3600 * i) * 1000, "1", "2", "0.5", "1.5", "10", 0, "0"] for i in range(120, -1, -1)]
        client = k.KcexClient()
        with mock.patch.object(client, "_get", return_value=rows):
            candles = client.get_klines("BTC_USDT", "Min60", 100)
        self.assertEqual(len(candles), 100)
        self.assertLessEqual(candles[-1]["time"] + 3600, now)

    def test_contracts_from_exchange_info(self):
        client = k.KcexClient()
        payload = {"symbols": [{"symbol": "ETHUSDT", "status": "ENABLED", "baseAsset": "ETH", "quoteAsset": "USDT"}]}
        with mock.patch.object(client, "_get", return_value=payload):
            c = client.get_contracts()
        self.assertEqual(c[0]["state"], 0)
        self.assertEqual(c[0]["quoteCoin"], "USDT")

    def test_error_payload_detected(self):
        self.assertIsNotNone(k.KcexClient._is_error_payload({"code": 700004, "msg": "bad"}))
        self.assertIsNone(k.KcexClient._is_error_payload({"serverTime": 1}))


if __name__ == "__main__":
    unittest.main()


class FallbackTests(unittest.TestCase):
    def test_switches_to_fallback_when_kcex_blocked(self):
        client = k.KcexClient()
        fb = {"success": True, "data": [{"symbol": "BTC_USDT", "lastPrice": 65000, "amount24": 9e7, "riseFallRate": 0.02}]}

        def fake_get(path, params=None, bases=None):
            if bases:
                return fb
            raise k.KcexAPIError("HTTP 403")
        with mock.patch.object(k.config, "FALLBACK_API_BASES", ["https://fb.example/api/v1"]), \
             mock.patch.object(client, "_get", side_effect=fake_get):
            rows = client.get_tickers()
        self.assertEqual(rows[0]["symbol"], "BTC_USDT")
        self.assertTrue(client.using_fallback)
        t = k.normalize_ticker(rows[0])
        self.assertEqual(t["symbol"], "BTCUSDT")
        self.assertAlmostEqual(t["change_pct"], 2.0)

    def test_fallback_symbol_conversion(self):
        self.assertEqual(k.KcexClient._fb_symbol("BTCUSDT"), "BTC_USDT")
        self.assertEqual(k.KcexClient._fb_symbol("BTC_USDT"), "BTC_USDT")

    def test_no_fallback_raises(self):
        client = k.KcexClient()
        with mock.patch.object(k.config, "FALLBACK_API_BASES", []), \
             mock.patch.object(client, "_get", side_effect=k.KcexAPIError("HTTP 403")):
            with self.assertRaises(k.KcexAPIError):
                client.get_tickers()
