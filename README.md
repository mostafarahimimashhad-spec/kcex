# KCEX Futures Signal Scanner — v7 Trend-Aligned Strategy

This is a **read-only signal scanner and tracker**. Version 7 changes strategy, signal selection, staged target tracking, and reporting. The market-data and Telegram connection components are intentionally kept unchanged in this update.

> **Execution limitation:** The code in this ZIP has no exchange order-placement, cancellation, or close-position API. A two-hour timeout records the observed market price and closes the signal in the local journal; it does not close a real KCEX position or send an order to a separate execution service. LIMIT entries are monitored advisory levels only and are not submitted to the exchange. No external execution integration is modified by this release.

## Strategy

- Direction: completed 4-hour and 1-hour candle trends must agree. Price net change and linear-regression slope must confirm the same direction. LONG only when both are bullish; SHORT only when both are bearish. Mixed/neutral conditions are rejected.
- Entry: a completed 15-minute candle must break the previous three-candle high/low in the trend direction, close near the directional end of its range, and have at least 1.15x the average volume of the previous 20 15-minute candles.
- Liquidity: 24-hour USDT turnover must be at least 20,000,000.
- BTC: soft ranking penalty only; opposing BTC conditions do not automatically veto a separately confirmed altcoin.
- Indicators, EMA/RSI/MACD/Donchian/TSMOM ballots, BOS/CHoCH and SMC voting do not determine the live direction.
- ATR is retained only for risk sizing, stop distance and volatility/extension checks.

## Signal selection and management

- Rank all eligible entry options; send at most 3 signals per batch, at most 1 of which may be a pending LIMIT, and at most one option per symbol.
- TP1 = 1R (40% exit), TP2 = 1.8R (30%), TP3 = 2.6R (30%). After TP1, the remaining stop moves to breakeven.
- A pending LIMIT expires after 2 hours if not touched; if TP1 is reached before entry or in the same ambiguous candle, it is cancelled conservatively.
- After a LIMIT activates, its 2-hour trade timer starts. An active signal that reaches neither TP nor SL within two hours is journaled as a market-price time exit.
- No new batch is emitted while any signal in the current batch remains pending/open. A full batch report is sent once all items are closed or cancelled.
- If stop and target are both touched in one OHLC candle, stop wins. At most one TP stage is credited per candle when intrabar order is ambiguous.

## Install

1. Back up the current repository.
2. Replace the repository root with the contents of the `kcex-main` folder in the ZIP, including `.github/workflows`.
3. Preserve the existing `state.json`, GitHub Secrets and Variables. Existing state is migrated to schema v4.
4. Ensure GitHub Actions Secrets `TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID` remain configured.
5. Run the `KCEX Market Intelligence` workflow and inspect the test step.

Local checks:

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python bot.py --test-api
python bot.py --force-scan
python backtest.py --days 180 --symbols 40 --step-min 15
```

Key modules: `bot.py`, `pipeline.py`, `trend_filters.py`, `entry_planner.py`, `analysis_engine.py`, `signal_selection.py`, `tracker.py`, `signal_log.py`, `state_manager.py`, and `backtest.py`.

Unit tests validate implementation behavior, not live API availability or profitability. The historical backtest is approximate because full historical order-book and derivatives data are not available. Quality scores are not win probabilities, and past results do not guarantee future performance.
