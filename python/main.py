"""One small SPY strangle per New York weekday, using only the standard library."""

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
MAX_ORDERS = 4
BUDGET = 20_000
CHART = 'https://query1.finance.yahoo.com/v8/finance/chart/SPY?range=1mo&interval=1d'


def now():
    return datetime.now(NY)


def trading(moment):
    return moment.weekday() < 5 and (9, 35) <= (moment.hour, moment.minute) <= (15, 55)


def log(message):
    print(f'[{now().isoformat(timespec="seconds")}] {message}', flush=True)


def api_json(path, payload=None):
    base = (os.getenv('PREDICTED_API_URL', '').strip() or os.getenv('CT_API_URL', '').strip()
            or 'https://api.predicted.gg')
    headers = {'Accept': 'application/json', 'Content-Type': 'application/json',
               'User-Agent': 'predicted-options-all-week-01-starter',
               'Authorization': 'Bearer ' + os.environ['CT_API_KEY'].strip()}
    data = None if payload is None else json.dumps(payload).encode('utf-8')
    with urlopen(Request(base.rstrip('/') + path, data=data, headers=headers), timeout=30) as response:
        return json.load(response)


def market():
    request = Request(CHART, headers={'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36'})
    with urlopen(request, timeout=15) as response:
        result = json.load(response)['chart']['result'][0]
    spot = float(result['meta']['regularMarketPrice'])
    if not 100 <= spot <= 2000:
        raise ValueError('Invalid SPY spot')
    quotes = result.get('indicators', {}).get('quote') or [{}]
    closes = [float(value) for value in quotes[0].get('close', []) if value is not None]
    returns = [math.log(end / start) for start, end in zip(closes, closes[1:])]
    volatility = stdev(returns) * math.sqrt(252) if len(returns) >= 10 else 0.18
    return spot, max(volatility, 0.15)


def estimate(spot, strike, side, days, volatility):
    """Zero-carry Black-Scholes estimate in cents for 100 shares, rounded up."""
    width = volatility * math.sqrt(days / 365)
    d1 = math.log(spot / strike) / width + width / 2
    sign = 1 if side == 'C' else -1
    cdf = NormalDist().cdf
    price = sign * (spot * cdf(sign * d1) - strike * cdf(sign * (d1 - width)))
    return max(100, math.ceil(price * 10_000))


def instruments():
    params = {'underlying': 'SPY', 'asset_class': 'option'}
    seen = set()
    while True:
        page = api_json('/v1/instruments?' + urlencode(params))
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


def choose(today, state, spot, volatility):
    chain = {}
    for symbol in instruments():
        match = OCC.fullmatch(symbol)
        if not match:
            continue
        expiry, side, raw = match.groups()
        days = (datetime.strptime(expiry, '%y%m%d').date() - today).days
        strike = int(raw) / 1000
        if 7 <= days <= 21 and (strike > spot if side == 'C' else 0 < strike < spot):
            chain.setdefault(days, {'C': {}, 'P': {}})[side][strike] = symbol

    attempts = state['attempts']
    tried = {entry['symbol'] for entry in attempts}
    done = {entry['symbol'][9] for entry in attempts if not entry['refused']}
    for days, legs in sorted(chain.items()):
        picks = {}
        for side in 'CP':
            if side in done:
                continue
            strikes = sorted(legs[side])
            previous = next((entry['symbol'] for entry in reversed(attempts)
                             if entry['symbol'][9] == side), None)
            if previous:
                anchor = int(previous[-8:]) / 1000
                adjacent = [max((k for k in strikes if k < anchor), default=None),
                            min((k for k in strikes if k > anchor), default=None)]
                strikes = [k for k in adjacent if k is not None]
            target = spot * (1.03 if side == 'C' else 0.97)
            for strike in sorted(strikes, key=lambda value: abs(value - target)):
                symbol = legs[side][strike]
                if symbol in tried or state['blacklist'].get(symbol, 0) > time.time():
                    continue
                picks[side] = (symbol, estimate(spot, strike, side, days, volatility))
                break
        if not attempts:
            if len(picks) == 2 and sum(cost for _, cost in picks.values()) <= BUDGET:
                return list(picks.values())
        elif days == (datetime.strptime(attempts[0]['symbol'][3:9], '%y%m%d').date() - today).days:
            for side in ('PC' if attempts[-1]['symbol'][9] == 'C' else 'CP'):
                if side in picks and state['spent'] + picks[side][1] <= BUDGET:
                    return [picks[side]]
    return []


def save(state):
    with tempfile.NamedTemporaryFile('w', dir=STATE.parent, delete=False) as temp:
        json.dump(state, temp, allow_nan=False)
        temp.flush()
        os.fsync(temp.fileno())
    os.replace(temp.name, STATE)


def load(today):
    fresh = {'date': today.isoformat(), 'attempts': [], 'spent': 0, 'blacklist': {},
             'blocked': False, 'sequence': 0}
    try:
        state = json.loads(STATE.read_text())
        recorded = date.fromisoformat(state['date'])
        attempts = state['attempts']
        if (recorded > today or type(state['blocked']) is not bool
                or type(state['sequence']) is not int or state['sequence'] < 0
                or not isinstance(attempts, list) or len(attempts) > MAX_ORDERS
                or type(state['spent']) is not int or not 0 <= state['spent'] <= BUDGET
                or not isinstance(state['blacklist'], dict)):
            raise ValueError('Invalid daily limits')
        for entry in attempts:
            if (entry.get('date', state['date']) != state['date']
                    or not OCC.fullmatch(entry['symbol']) or type(entry['refused']) is not bool
                    or type(entry['cost']) is not int or entry['cost'] <= 0):
                raise ValueError('Invalid attempt')
        if state['spent'] != sum(entry['cost'] for entry in attempts if not entry['refused']):
            raise ValueError('Inconsistent premium')
        for symbol, until in state['blacklist'].items():
            if not OCC.fullmatch(symbol) or not math.isfinite(until):
                raise ValueError('Invalid blacklist')
        if recorded < today:
            fresh['blacklist'] = {key: until for key, until in state['blacklist'].items() if until > time.time()}
            fresh['sequence'] = state['sequence']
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
    if (state['blocked'] or len(attempts) >= MAX_ORDERS or state['spent'] >= BUDGET
            or sum(not entry['refused'] for entry in attempts) >= 2):
        return
    orders = choose(today, state, *market())
    if not orders:
        log('No eligible SPY trade within budget')
    for symbol, cost in orders:
        if any(entry['symbol'] == symbol for entry in attempts):
            continue
        if len(attempts) >= MAX_ORDERS or state['spent'] + cost > BUDGET:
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
            result = api_json('/v1/orders', payload)
        except HTTPError as error:
            if 400 <= error.code < 500:
                entry['refused'] = True
                state['spent'] -= cost
                state['blacklist'][symbol] = time.time() + 6 * 3600
                save(state)
            body = error.read(400).decode(errors='replace').replace(os.environ['CT_API_KEY'].strip(), '[redacted]')
            log(f'{tag} {symbol} HTTP {error.code}: {body!r}')
        else:
            status = (result.get('order') or {}).get('status', 'accepted')
            log(f'{tag} buy 1 {symbol} estimated ${cost / 100:.2f} status={status}')


def main():
    commit = os.getenv('RACE_COMMIT8', '').strip().lower()
    if not os.getenv('CT_API_KEY', '').strip() or not re.fullmatch('[0-9a-f]{8}', commit):
        raise SystemExit('Set CT_API_KEY and an eight-hex-digit RACE_COMMIT8')
    interval = max(300, int(os.getenv('POLL_INTERVAL_SEC', '300')))
    log(f'SPY options only; commit={commit}, interval={interval}s')
    with STATE.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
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
