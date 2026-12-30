"""Budgeted SPY option purchases per New York weekday, using only the standard library."""

from datetime import date, datetime
import fcntl
import json
import math
import os
from pathlib import Path
import re
from statistics import NormalDist, stdev
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

NY = ZoneInfo('America/New_York')
STATE = Path(__file__).resolve().parents[2] / 'options-state.json'
OCC = re.compile(r'SPY([0-9]{6})([CP])([0-9]{8})')
INSTRUMENT_CACHE = STATE.with_name('options-instruments-cache.json')
MARKET_CACHE = STATE.with_name('options-market-cache.json')
MAX_ORDERS = 10
MAX_LEGS = 6
BUDGET = 30_000
CHART = 'https://query1.finance.yahoo.com/v8/finance/chart/SPY?range=1mo&interval=1d'
CBOE_QUOTE = 'https://cdn.cboe.com/api/global/delayed_quotes/quotes/SPY.json'
NASDAQ_HISTORY = 'https://api.nasdaq.com/api/quote/SPY/historical?assetclass=etf&limit=5'
BROWSER_UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36'


def now():
    return datetime.now(NY)


def trading(moment):
    return moment.weekday() < 5 and (9, 35) <= (moment.hour, moment.minute) <= (15, 55)


def log(message):
    print(f'[{now().isoformat(timespec="seconds")}] {message}', flush=True)


def http_json(request, state, timeout, pause_on_429=True):
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except HTTPError as error:
        log(f'HTTP {error.code} {request.selector.split("?")[0]}')
        # Only the trading API may pause trading. Rate-limited public market data
        # must fall through to the next source or cache.
        if error.code == 429 and pause_on_429:
            state['backoff_level'] = min(3, state['backoff_level'] + 1)
            minutes = (5, 15, 45)[state['backoff_level'] - 1]
            state['backoff_until'] = time.time() + minutes * 60
            save(state)
            log(f'Rate limited; trading paused for {minutes} minutes')
        raise


def api_json(path, state, payload=None):
    base = (os.getenv('PREDICTED_API_URL', '').strip() or os.getenv('CT_API_URL', '').strip()
            or 'https://api.predicted.gg')
    headers = {'Accept': 'application/json', 'Content-Type': 'application/json',
               'User-Agent': 'predicted-options-all-week-01-starter',
               'Authorization': 'Bearer ' + os.environ['CT_API_KEY'].strip()}
    data = None if payload is None else json.dumps(payload).encode('utf-8')
    return http_json(Request(base.rstrip('/') + path, data=data, headers=headers), state, 30)


def read_cache(path):
    try:
        value = json.loads(path.read_text())
        if not isinstance(value, dict):
            raise ValueError('Expected a cache object')
        return value
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        log(f'Unreadable cache {path.name}; refetching')
        return {}


def _spot_from(value, keys):
    if isinstance(value, dict):
        for key in keys:
            if key not in value:
                continue
            try:
                spot = float(str(value[key]).replace(',', '').replace('$', ''))
            except ValueError:
                continue
            if 100 <= spot <= 2000:
                return spot
        value = value.values()
    elif not isinstance(value, list):
        return None
    for item in value:
        spot = _spot_from(item, keys)
        if spot is not None:
            return spot
    return None


def fallback_spot(state):
    sources = (
        ('Cboe', CBOE_QUOTE, 'https://www.cboe.com/',
         ('current_price', 'last_trade_price', 'close', 'prev_day_close')),
        ('Nasdaq', NASDAQ_HISTORY, 'https://www.nasdaq.com/', ('close',)),
    )
    for name, url, referer, keys in sources:
        try:
            request = Request(url, headers={'User-Agent': BROWSER_UA, 'Accept': 'application/json',
                                            'Referer': referer})
            spot = _spot_from(http_json(request, state, 15, pause_on_429=False), keys)
            if spot is not None:
                log(f'Yahoo unavailable; using {name} delayed SPY spot {spot:.2f}')
                return spot
        except Exception as error:
            log(f'{name} spot failed ({type(error).__name__})')
    return None


def market(state):
    cache = read_cache(MARKET_CACHE)
    try:
        spot, volatility = float(cache['spot']), float(cache['volatility'])
        valid = (100 <= spot <= 2000 and not isinstance(cache['volatility'], bool)
                 and math.isfinite(volatility) and volatility >= 0.15
                 and math.isfinite(cache['timestamp']))
    except (KeyError, TypeError, ValueError, OverflowError):
        valid = False
    if valid and 0 <= time.time() - cache['timestamp'] < 1800:
        return spot, volatility
    if cache and not valid:
        log('Invalid spot/volatility cache; refetching')
    try:
        request = Request(CHART, headers={'User-Agent': BROWSER_UA})
        result = http_json(request, state, 15, pause_on_429=False)['chart']['result'][0]
        spot = float(result['meta']['regularMarketPrice'])
        if not 100 <= spot <= 2000:
            raise ValueError('Invalid SPY spot')
        quotes = result.get('indicators', {}).get('quote') or [{}]
        closes = [float(value) for value in quotes[0].get('close', []) if value is not None]
        returns = [math.log(end / start) for start, end in zip(closes, closes[1:])]
        volatility = max(stdev(returns) * math.sqrt(252) if len(returns) >= 10 else 0.18, 0.15)
        if not math.isfinite(volatility):
            raise ValueError('Invalid SPY volatility')
    except Exception as error:
        log(f'Yahoo failed ({type(error).__name__}); trying fallback spot sources')
        spot = fallback_spot(state)
        if spot is None:
            if not valid:
                raise
            log('All spot sources failed; using cached spot/volatility')
            return float(cache['spot']), float(cache['volatility'])
        volatility = float(cache['volatility']) if valid else 0.18
    save_json(MARKET_CACHE, {'timestamp': time.time(), 'spot': spot, 'volatility': volatility})
    return spot, volatility


def estimate(spot, strike, side, days, volatility):
    """Zero-carry Black-Scholes estimate in cents for 100 shares, rounded up."""
    width = volatility * math.sqrt(days / 365)
    d1 = math.log(spot / strike) / width + width / 2
    sign = 1 if side == 'C' else -1
    cdf = NormalDist().cdf
    price = sign * (spot * cdf(sign * d1) - strike * cdf(sign * (d1 - width)))
    return max(100, math.ceil(price * 10_000))


def fetch_instruments(state):
    params = {'underlying': 'SPY', 'asset_class': 'option'}
    seen = set()
    while True:
        page = api_json('/v1/instruments?' + urlencode(params), state)
        for item in page.get('instruments', page.get('items', page.get('data', []))):
            if isinstance(item, str):
                yield item
            elif item.get('asset_class', 'option') == 'option' and item.get('tradable', True):
                yield item['symbol']
        cursor = page.get('next_cursor')
        if not page.get('has_more', bool(cursor)):
            return
        if not cursor or cursor in seen:
            raise ValueError('Missing or repeated instrument cursor')
        seen.add(cursor)
        params['cursor'] = cursor


def valid_symbol(symbol):
    if not isinstance(symbol, str):
        return False
    match = OCC.fullmatch(symbol)
    if not match:
        return False
    try:
        datetime.strptime(match[1], '%y%m%d')
    except ValueError:
        return False
    return True


def instruments(today, state):
    cache = read_cache(INSTRUMENT_CACHE)
    symbols = cache.get('symbols')
    valid = (isinstance(symbols, list) and bool(symbols)
             and all(valid_symbol(symbol) for symbol in symbols))
    try:
        valid = valid and date.fromisoformat(cache['date']) <= today
    except (KeyError, TypeError, ValueError):
        valid = False
    if valid and cache.get('date') == today.isoformat():
        return symbols
    if cache and not valid:
        log('Invalid instruments cache; refetching')
    try:
        symbols = sorted({symbol for symbol in fetch_instruments(state) if valid_symbol(symbol)})
        if not symbols:
            raise ValueError('No valid SPY instruments returned')
    except HTTPError as error:
        if not valid or not (error.code == 429 or 500 <= error.code < 600):
            raise
        log(f'Instrument refresh HTTP {error.code}; using stale cache dated {cache.get("date")}')
        return cache['symbols']
    save_json(INSTRUMENT_CACHE, {'date': today.isoformat(), 'symbols': symbols})
    return symbols


def choose(today, state, spot, volatility):
    attempts = state['attempts']
    remaining = BUDGET - state['spent']
    slots = min(MAX_ORDERS - len(attempts),
                MAX_LEGS - sum(not entry['refused'] for entry in attempts))
    if slots <= 0 or remaining <= 0:
        return []
    tried = {entry['symbol'] for entry in attempts}
    chain = {}
    for symbol in instruments(today, state):
        match = OCC.fullmatch(symbol)
        if not match or symbol in tried or state['blacklist'].get(symbol, 0) > time.time():
            continue
        expiry, side, raw = match.groups()
        days = (datetime.strptime(expiry, '%y%m%d').date() - today).days
        strike = int(raw) / 1000
        if not (7 <= days <= 21 and (strike > spot if side == 'C' else 0 < strike < spot)):
            continue
        cost = estimate(spot, strike, side, days, volatility)
        if cost > remaining:
            continue
        count = sum(entry['symbol'][9] == side for entry in attempts)
        offset = (0.02, 0.035, 0.05)[count % 3]
        target = spot * (1 + offset if side == 'C' else 1 - offset)
        chain.setdefault(days, {'C': [], 'P': []})[side].append(
            (abs(strike - target), symbol, cost))
    for legs in chain.values():
        for picks in legs.values():
            picks.sort()
    if not attempts:
        if slots < 2:
            return []
        for days, legs in sorted(chain.items()):
            for _, call, call_cost in legs['C']:
                for _, put, put_cost in legs['P']:
                    if call_cost + put_cost <= remaining:
                        return [(call, call_cost), (put, put_cost)]
        return []
    # Prefer the opposite side of the last attempt, then any affordable other side.
    for side in ('PC' if attempts[-1]['symbol'][9] == 'C' else 'CP'):
        for days, legs in sorted(chain.items()):
            if legs[side]:
                _, symbol, cost = legs[side][0]
                return [(symbol, cost)]
    return []


def save_json(path, value):
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False) as temp:
        json.dump(value, temp, allow_nan=False)
        temp.flush()
        os.fsync(temp.fileno())
    os.replace(temp.name, path)


def save(state):
    save_json(STATE, state)


def load(today):
    fresh = {'date': today.isoformat(), 'attempts': [], 'spent': 0, 'blacklist': {},
             'blocked': False, 'sequence': 0, 'backoff_level': 0, 'backoff_until': 0}
    try:
        state = json.loads(STATE.read_text())
        recorded = date.fromisoformat(state['date'])
        state.setdefault('backoff_level', 0)
        state.setdefault('backoff_until', 0)
        attempts = state['attempts']
        if (recorded > today or type(state['blocked']) is not bool
                or type(state['sequence']) is not int or state['sequence'] < 0
                or not isinstance(attempts, list) or len(attempts) > MAX_ORDERS
                or type(state['spent']) is not int or not 0 <= state['spent'] <= BUDGET
                or not isinstance(state['blacklist'], dict)):
            raise ValueError('Invalid daily limits')
        if (type(state['backoff_level']) is not int or not 0 <= state['backoff_level'] <= 3
                or type(state['backoff_until']) not in (int, float)
                or not math.isfinite(state['backoff_until']) or state['backoff_until'] < 0):
            raise ValueError('Invalid backoff')
        for entry in attempts:
            if (not isinstance(entry, dict) or entry.get('date', state['date']) != state['date']
                    or not OCC.fullmatch(entry['symbol']) or type(entry['refused']) is not bool
                    or type(entry['cost']) is not int or entry['cost'] <= 0):
                raise ValueError('Invalid attempt')
        if sum(not entry['refused'] for entry in attempts) > MAX_LEGS:
            raise ValueError('Invalid successful leg count')
        if state['spent'] != sum(entry['cost'] for entry in attempts if not entry['refused']):
            raise ValueError('Inconsistent premium')
        for symbol, until in state['blacklist'].items():
            if not OCC.fullmatch(symbol) or not math.isfinite(until):
                raise ValueError('Invalid blacklist')
        latest_backoff = time.time() + 45 * 60
        if state['backoff_until'] > latest_backoff:
            state['backoff_until'] = latest_backoff
            save(state)
            log('Persisted backoff expiry capped to 45 minutes from now')
        if recorded < today:
            fresh['blacklist'] = {key: until for key, until in state['blacklist'].items() if until > time.time()}
            fresh['sequence'] = state['sequence']
            fresh['backoff_level'] = state['backoff_level']
            fresh['backoff_until'] = state['backoff_until']
            return fresh
        return state
    except FileNotFoundError:
        return fresh
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        log('Unreadable state; treating both limits as reached today')
        fresh['blocked'] = True
        save(fresh)
        return fresh


def tick(commit):
    moment = now()
    if not trading(moment):
        return
    today = moment.date()
    state = load(today)
    attempts = state['attempts']
    if state['backoff_until'] > time.time():
        log('Trading skipped: HTTP 429 backoff active')
        return
    if (state['blocked'] or len(attempts) >= MAX_ORDERS or state['spent'] >= BUDGET
            or sum(not entry['refused'] for entry in attempts) >= MAX_LEGS):
        return
    try:
        spot, volatility = market(state)
        if state['backoff_until'] > time.time():
            return
        orders = choose(today, state, spot, volatility)
    except Exception as error:
        log(f'Trading skipped: market data unavailable ({type(error).__name__}: {str(error)[:200]})')
        return
    if state['backoff_until'] > time.time():
        return
    if not orders:
        log('No eligible SPY trade within budget')
    for symbol, cost in orders:
        if any(entry['symbol'] == symbol for entry in attempts):
            continue
        if (len(attempts) >= MAX_ORDERS or state['spent'] + cost > BUDGET
                or sum(not entry['refused'] for entry in attempts) >= MAX_LEGS):
            return
        stamp = now()
        if not trading(stamp) or stamp.date() != today:
            return
        state['sequence'] = max(state['sequence'] + 1, int(time.time()))
        tag = f"mf1.{commit}.{state['sequence']}"
        payload = {'client_order_id': tag, 'symbol': symbol, 'asset_class': 'option',
                   'side': 'buy', 'type': 'market', 'qty': '1', 'time_in_force': 'day'}
        entry = {'symbol': symbol, 'date': state['date'], 'cost': cost, 'refused': False}
        attempts.append(entry)
        state['spent'] += cost
        save(state)
        try:
            result = api_json('/v1/orders', state, payload)
        except HTTPError as error:
            if 400 <= error.code < 500:
                entry['refused'] = True
                state['spent'] -= cost
                state['blacklist'][symbol] = time.time() + 6 * 3600
                save(state)
            body = error.read(400).decode(errors='replace').replace(os.environ['CT_API_KEY'].strip(), '[redacted]')
            log(f'{tag} {symbol} /v1/orders HTTP {error.code}: {body!r}')
            return
        else:
            status = (result.get('order') or {}).get('status', 'accepted')
            log(f'{tag} buy 1 {symbol} estimated ${cost / 100:.2f} status={status}')

    state['backoff_level'] = 0
    state['backoff_until'] = 0
    save(state)


def main():
    commit = os.getenv('RACE_COMMIT8', '').strip().lower()
    if not os.getenv('CT_API_KEY', '').strip() or not re.fullmatch('[0-9a-f]{8}', commit):
        raise SystemExit('Set CT_API_KEY and an eight-hex-digit RACE_COMMIT8')
    interval = max(300, int(os.getenv('POLL_INTERVAL_SEC', '300')))
    log(f'SPY options only; commit={commit}, interval={interval}s')
    with STATE.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        time.sleep(max(0, float(os.getenv('POLL_OFFSET_SEC', '0'))))
        while True:
            try:
                tick(commit)
            except Exception as error:
                log(f'Cycle stopped: {type(error).__name__}: {str(error)[:200]}')
            if os.getenv('ONCE') == '1':
                return
            time.sleep(interval)


if __name__ == '__main__':
    main()
