"""TCGGO sealed-product references. Only the dedicated refresh step uses a key."""
from collections import Counter
from decimal import Decimal
import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from .http import NoRedirect

HOST = 'cardmarket-api-tcg.p.rapidapi.com'
GAMES = {6: ('pokemon', 'Pokémon', 'DE'), 18: ('one-piece', 'One Piece', 'EN')}
DAY = 86400
BATCH = 20
MAX_BYTES = 512 * 1024
MAX_AGE = 36 * 3600
PROBE_ID = 719695
TIMEOUT = 35
INTERVAL = 1800
BASIC_DAILY_LIMIT = 100
MIN_REMAINING = 10


def quota_ok(attempt):
    remaining = attempt.get('remaining')
    return (attempt.get('limit') == BASIC_DAILY_LIMIT and type(remaining) is int
            and MIN_REMAINING < remaining < BASIC_DAILY_LIMIT)


class InvalidResponse(ValueError):
    """Fixed diagnostic codes only. No upstream text or request headers."""


def amount(value):
    """Only finite positive EUR amounts with at most two fractional digits."""
    if not re.fullmatch(r'[0-9]{1,4}(?:\.[0-9]{1,2})?', str(value)):
        return None
    price = Decimal(str(value))
    return f'{price:.2f}' if price > 0 else None


def product_url(value, game):
    slug = GAMES[game][0]
    if isinstance(value, str) and re.fullmatch(
            rf'https://www\.tcggo\.com/{slug}/[a-z0-9-]{{1,160}}/[a-z0-9-]{{1,220}}/?', value):
        return value
    return None


def parse(payload, game, ids, now):
    """Join by the requested Cardmarket ID, never by name, result order or TCGGO ID."""
    rows = payload.get('data') if isinstance(payload, dict) else None
    if not isinstance(rows, list) or len(rows) > BATCH:
        raise InvalidResponse('unexpected_data')
    if payload.get('results', len(rows)) != len(rows):
        raise InvalidResponse('incomplete_batch')
    raw_ids = [r.get('cardmarket_id') for r in rows if isinstance(r, dict)]
    if len(raw_ids) != len(rows) or any(type(i) is not int or i not in ids for i in raw_ids):
        raise InvalidResponse('id_mismatch')
    counts = Counter(raw_ids)
    prices = {}
    for row in rows:
        pid = row['cardmarket_id']
        if counts[pid] != 1 or row.get('lang') != 'en':
            continue
        url = product_url(row.get('tcggo_url'), game)
        if not url or type(row.get('id')) is not int or row['id'] <= 0:
            continue
        def obj(value):
            return value if isinstance(value, dict) else {}
        cm = obj(obj(row.get('prices')).get('cardmarket'))
        eu = obj(obj(row.get('msrp')).get('eu'))
        msrp = amount(eu.get('price')) if eu.get('currency') == 'EUR' else None
        # The EN catalogue also carries DE quotes. 'lowest' is NOT a DE quote.
        lang = GAMES[game][2]
        if cm.get('currency') != 'EUR' or cm.get('available_items') in (0, '0'):
            cm = {}
        low = amount(cm.get('lowest_' + lang))
        eu_low = amount(cm.get('lowest_' + lang + '_EU_only'))
        if low and eu_low and Decimal(eu_low) < Decimal(low):
            low = eu_low = None
        if msrp or low or eu_low:
            prices[str(pid)] = dict(game=game, cardmarket_id=pid, url=url, at=now,
                                    language=lang, msrp=msrp, low=low, eu_low=eu_low)
    return prices


def request_prices(game, ids, key):
    """One bounded GET. Never follow redirects, forward the key or log responses."""
    if (game not in GAMES or not 1 <= len(ids) <= BATCH or len(set(ids)) != len(ids)
            or any(type(i) is not int or not 0 < i < 10**10 for i in ids)):
        raise ValueError('Invalid TCGGO batch')
    # The RapidAPI playground uses the same route for single and batch lookups.
    # The extra /v1/tcgapi prefix from the reference docs returned HTTP 404.
    params = ({'cardmarket_id': ids[0]} if len(ids) == 1 else
              {'cardmarket_ids': ','.join(map(str, ids)), 'sort': 'relevance'})
    url = f'https://{HOST}/{GAMES[game][0]}/products/search?{urllib.parse.urlencode(params)}'
    request = urllib.request.Request(url, headers={
        'X-RapidAPI-Key': key, 'X-RapidAPI-Host': HOST, 'Accept': 'application/json'})
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=TIMEOUT) as response:
        if response.status != 200 or response.url != url:
            raise InvalidResponse('unexpected_response')
        remaining = response.headers.get('x-ratelimit-requests-remaining')
        limit = response.headers.get('x-ratelimit-requests-limit')
        data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise InvalidResponse('oversized')
        return json.loads(data, parse_float=Decimal), remaining, limit


def batch(cfg, state, now):
    """Serve recently seen exact products before rotating the remaining catalogue."""
    from .price_comparison import match_product
    db = state.get('tcggo', {})
    cfg = dict(cfg, _scan_indexes={})
    due = {}
    def add(mapping, rank):
        if not mapping or mapping.get('game_id') not in GAMES:
            return
        game, pid = mapping['game_id'], mapping['product_id']
        if GAMES[game][1] in cfg.get('disabled_franchises',[]):
            return
        if mapping.get('language') != GAMES[game][2] or type(pid) is not int or pid <= 0:
            return
        checked = db.get('checks', {}).get(str(game), {}).get(str(pid), 0)
        if checked and now - checked < DAY:
            return
        # Fill the current offer catalogue first, even if an older archived
        # product has never been sampled. Use the same ID only once per batch.
        due[(game, pid)] = min((rank, checked, -pid), due.get((game, pid), (99, 0, 0)))

    for game in GAMES:
        store = state.get('cardmarket_daily', {}).get(str(game), {})
        for mapping in store.get('catalogue', {}).values():
            add(mapping, 3)
    for mapping in cfg['price_comparison'].get('products', []):
        add(mapping, 1)
    for table in (state.get('daily_price_overview', {}).get('offers', {}),
                  state.get('preorder_quotes', {})):
        for row in table.values():
            if (row.get('live_validated') is True and row.get('available') is True
                    and row.get('availability_status') == 'in_stock'
                    and 0 <= now-row.get('validated_at', 0) <= DAY
                    and row.get('franchise') in ('Pokémon','One Piece')):
                add(match_product(row, cfg, state), 0)
    if not due:
        return None, []
    # Include the verified six-pack reference in the initial Pokémon batch.
    if not db.get('checks') and (6, PROBE_ID) in due:
        due[(6, PROBE_ID)] = (-1, 0, 0)
    ordered = sorted(due, key=due.get)
    game = ordered[0][0]
    return game, [pid for g, pid in ordered if g == game][:BATCH]


def refresh(cfg, state, key, now, reserve):
    """Run only after a durable quota reservation. Cache only normalized EUR fields."""
    if not key:
        return 'missing_key'
    if not re.fullmatch(r'[a-zA-Z0-9._-]{16,180}', key):
        return 'invalid_key'
    if not cfg.get('price_comparison', {}).get('enabled') or not cfg['price_comparison'].get('tcggo'):
        return 'disabled'
    db = state.setdefault('tcggo', {})
    if now < db.get('retry_at', 0):
        return 'cooldown'
    game, ids = batch(cfg, state, now)
    if not db.get('checks'):
        ids = ids[:1]
    if not ids:
        return 'cached'
    if not reserve(now):
        return 'budget'
    # Never loop or retry in this process. Default to a full-day hold unless
    # RapidAPI explicitly reports sufficient remaining daily requests.
    db['retry_at'] = now + DAY
    attempt = db['attempt'] = {'at':now, 'game':game, 'requested':len(ids)}
    def finish(status):
        attempt['status'] = status
        return status
    try:
        payload, remaining, limit = request_prices(game, ids, key)
        if re.fullmatch(r'[0-9]{1,6}', str(remaining)) and re.fullmatch(r'[0-9]{1,6}', str(limit)):
            attempt.update(remaining=int(remaining), limit=int(limit))
        values = parse(payload, game, ids, now)
        attempt['returned'] = len(payload['data'])
        if not values and not db.get('checks'):
            return finish('no_price_fields' if payload['data'] else 'product_not_found')
    except urllib.error.HTTPError as error:
        return finish('http_' + str(error.code))
    except TimeoutError:
        return finish('timeout')
    except (OSError, http.client.HTTPException):
        return finish('transport_error')
    except InvalidResponse as error:
        return finish(str(error))
    except (ValueError, ArithmeticError):
        return finish('invalid_json')
    if quota_ok(attempt):
        db['retry_at'] = now + INTERVAL
    checks = db.setdefault('checks', {}).setdefault(str(game), {})
    table = db.setdefault('products', {}).setdefault(str(game), {})
    for pid in ids:
        checks[str(pid)] = now
        table.pop(str(pid), None)
    table.update(values)
    db['last'] = dict(game=game, at=now, requested=len(ids), matched=len(values),
                      with_language=sum(bool(r['low'] or r['eu_low']) for r in values.values()),
                      with_msrp=sum(bool(r['msrp']) for r in values.values()))
    return finish('ok' if db['retry_at'] < now+DAY else 'quota_pause')


def lookup(row, mapping, state, now):
    if not mapping or mapping.get('game_id') not in GAMES:
        return None
    game, pid = mapping['game_id'], mapping['product_id']
    _, family, lang = GAMES[game]
    if (mapping.get('language') != lang or row.get('language') != lang or row.get('currency') != 'EUR'
            or row.get('franchise', family) != family or row.get('channel') == 'pickup'
            or row.get('edition') not in (None, 'unspecified')):
        return None
    value = state.get('tcggo', {}).get('products', {}).get(str(game), {}).get(str(pid))
    if (not value or value.get('game') != game or value.get('cardmarket_id') != pid
            or value.get('language') != lang or not product_url(value.get('url'), game)
            or not 0 <= now - value.get('at', 0) <= MAX_AGE):
        return None
    values = {k:amount(value.get(k)) for k in ('low', 'eu_low', 'msrp')}
    if row.get('preorder') or row.get('preorder_status') or row.get('availability_status') == 'preorder':
        values['low'] = values['eu_low'] = None
    if any(values.values()):
        return dict(values, url=value['url'], at=value['at'], language=lang)


def coverage(state, now, disabled=()):
    excluded = {str(game) for game,(_,family,_) in GAMES.items() if family in disabled}
    rows = [r for game,table in state.get('tcggo', {}).get('products', {}).items()
            if str(game) not in excluded
            for r in table.values() if 0 <= now-r['at'] <= MAX_AGE]
    return dict(products=len(rows), de=sum(r['language']=='DE' and bool(r['low'] or r['eu_low']) for r in rows),
                msrp=sum(bool(r['msrp']) for r in rows))
