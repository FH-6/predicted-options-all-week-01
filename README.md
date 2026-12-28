# SPY Tiny Strangle

[![make.fun · predicted-options-all-week-01](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01)
[![rank](https://make.fun/badge/predicted-options-all-week-01/FH-6/predicted-options-all-week-01/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01/leaderboard)
[![reward](https://make.fun/badge/predicted-options-all-week-01/FH-6/predicted-options-all-week-01/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01)

This predicted.gg paper bot buys one SPY call and one SPY put per New York trading day. It submits separate market orders, so one leg may fill without the other. It never sells, shorts, or submits orders outside `asset_class: option`.

## Selection and limits

- From 09:35 through 15:55 New York time, Monday–Friday, scan every page of the SPY option catalog. Target strikes 3% above and below Yahoo Chart's `regularMarketPrice` at the earliest affordable common expiration 7–21 calendar days away.
- Skip the poll if the SPY spot price is not between $100 and $2,000 inclusive.
- Limit submissions to four per New York date, including refusals. Each order buys one contract with day validity and a `mf1.<commit8>.<clock sequence>` tag.
- Reserve up to **$200 in estimated premium per day**. The estimate uses zero-carry Black–Scholes, 100 shares per contract and annualized volatility from one month of daily SPY closes (15% floor, 18% fallback for short histories). This is not an option quote. Market fills and fees can exceed the estimate, and the entire premium can be lost.
- A 4xx refusal releases the estimated premium but consumes an attempt. Block the symbol for six hours and never reuse it that day. Retry one adjacent strike per later poll, alternating sides when both need a retry. Treat uncertain submissions as spent rather than resending.

## Run the paper bot

Use Python 3.13 on Linux with New York timezone data. No packages are required. Supply `CT_API_KEY` through the environment only; never put it in the repository. From the submitted checkout:

```sh
export RACE_COMMIT8="$(git rev-parse HEAD | cut -c1-8)"
python3 -u python/main.py
```

`POLL_INTERVAL_SEC` defaults to 300 and cannot reduce the interval below 300 seconds. `ONCE=1` runs one cycle **with order submission enabled**. `PREDICTED_API_URL` or `CT_API_URL` overrides the default `https://api.predicted.gg` endpoint.

Keep the parent directory writable and persistent. The bot locks `../options-state.lock` and atomically saves attempts, premium in cents and blacklist deadlines to `../options-state.json` before submitting. Missing state means first use; unreadable state blocks trading for the day. Do not delete state between restarts.

## Offline grading

The sandbox runs `python3 main.py` to copy `PREDICTED.json` unchanged to `/output/PREDICTED.json`. It needs neither credentials nor a network connection.
