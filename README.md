# SPY Tiny Strangle

[![make.fun · predicted-options-all-week-01](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01)
[![rank](https://make.fun/badge/predicted-options-all-week-01/FH-6/predicted-options-all-week-01/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01/leaderboard)
[![reward](https://make.fun/badge/predicted-options-all-week-01/FH-6/predicted-options-all-week-01/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01)

This predicted.gg paper bot starts with a SPY call/put strangle and can buy additional distinct contracts on later ticks each New York trading day. It submits separate market orders, so one leg may fill without the other. It never sells, shorts, or submits orders outside `asset_class: option`.

## Selection and limits

- From 09:35 through 15:55 New York time, Monday–Friday, select SPY options expiring 7–21 calendar days away. Start with an affordable call/put pair at a common expiration; later ticks buy one additional distinct contract, preferring the opposite side of the last attempt. Calls stay above spot and puts below. Targets progress through 2%, 3.5% and 5% from spot on each side, choosing the nearest affordable available strike and preferring earlier expirations. Later purchases may use different strikes or expirations.
- Skip the poll if the SPY spot price is not between $100 and $2,000 inclusive.
- Limit submissions to **10 attempts and 6 successful legs per New York date**, including refusals in the attempt count. Uncertain submissions conservatively count as successful legs and spent premium. Each order buys one contract with day validity and a `mf1.<commit8>.<clock sequence>` tag.
- Reserve up to **$300 in estimated premium per day** (`BUDGET = 30_000` cents). The estimate uses zero-carry Black–Scholes, 100 shares per contract and annualized volatility from one month of daily SPY closes (15% floor, 18% fallback for short histories). This is not an option quote. Market fills and fees can exceed the estimate, and the entire premium can be lost.
- A 4xx refusal (including 422 and 429) releases the estimated premium but consumes an attempt. Block the symbol for six hours and never reuse any attempted symbol that day. Select a different contract on a later eligible tick. Treat uncertain submissions as spent rather than resending.

## Caches and rate limits

The complete SPY option symbol list is fetched once per New York date and atomically stored in `../options-instruments-cache.json`, beside state. Later ticks and restarts reuse it. Pagination keeps the existing underlying, asset class and cursor parameters; no unsupported page-size parameter is added. An HTTP 429 or 5xx during refresh falls back to a stale cache, when present, and logs that fallback; partial downloads never replace a complete cache.

Unreadable or invalid caches are refetched. Instrument caches must have a valid date and a nonempty list of symbols with valid expiries. If usable market data cannot be obtained, the tick is skipped with a log message.

Yahoo spot and volatility are stored in `../options-market-cache.json` for 30 minutes. A failed Yahoo refresh falls back to cached values when available, still enforcing the $100–$2,000 spot sanity range.

HTTP errors log the endpoint path and status. Any HTTP 429, including Yahoo, persists a trading backoff of **5, then 15, then 45 minutes** (capped at 45). Ticks skip trading until it expires, even when stale data is available. There are no retry loops within a tick. A successful completed tick resets the backoff; restart and date rollover preserve an outstanding backoff. On load, an expiry more than 45 minutes in the future is capped and saved so repeated reloads do not extend the pause.

## Run the paper bot

Use Python 3.13 on Linux with New York timezone data. No packages are required. Supply `CT_API_KEY` through the environment only; never put it in the repository. From the submitted checkout:

```sh
export RACE_COMMIT8="$(git rev-parse HEAD | cut -c1-8)"
python3 -u python/main.py
```

`POLL_INTERVAL_SEC` defaults to 300 and cannot reduce the interval below 300 seconds. `POLL_OFFSET_SEC` defaults to 0 and adds a one-time startup sleep before the first tick to stagger instances. `ONCE=1` runs one cycle **with order submission enabled**. `PREDICTED_API_URL` or `CT_API_URL` overrides the default `https://api.predicted.gg` endpoint.

Keep the parent directory writable and persistent. The bot locks `../options-state.lock` and atomically saves attempts, premium in cents, blacklist deadlines and backoff to `../options-state.json` before submitting. Missing state means first use; unreadable state blocks trading for the day. Old state files without backoff fields remain valid. Do not delete state between restarts.

## Offline grading

The sandbox runs `python3 main.py` to copy `PREDICTED.json` unchanged to `/output/PREDICTED.json`. It needs neither credentials nor a network connection.
