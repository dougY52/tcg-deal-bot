"""Read-only, branch-specific Pokémon pickup checks. No change to online price history."""
import math
import re
import time
from datetime import datetime
from decimal import Decimal
from urllib.parse import urlsplit, urlencode
from zoneinfo import ZoneInfo

from .rules import gtin_key
from .web_sources import Document, structured_products, source_error

HOSTS = {'breakthecase': 'www.breakthecase.de', 'elbenwald': 'elbenwald.de',
         'smyths': 'www.smythstoys.com'}
BLOCKS = {'breakthecase': 'pickup-availability__location', 'elbenwald': 'pickup-location__wrapper'}


def distance(origin, position):
    a, b = map(math.radians, origin)
    c, d = map(math.radians, position)
    h = math.sin((c-a)/2)**2 + math.cos(a)*math.cos(c)*math.sin((d-b)/2)**2
    return 12742.0 * math.asin(math.sqrt(h))


def price_and_document(body, product, source):
    """Match the reviewed DE SKU and exactly one offer on the actual product page."""
    doc = Document(body)
    row, = structured_products(doc)
    url = product['sources'][source]
    name = row['name'].lower().replace('-', ' ')
    if (product['language'] != 'DE' or not re.search('pok[eé]mon', name)
            or product['set'].lower().replace('-', ' ') not in name
            or re.search(r'englisch|english|japan|korean|vorbestell|pre.?order|repack|\b(en|jp)\b', name)):
        raise ValueError('Wrong product')
    offer = row['offers']
    if isinstance(offer, list):
        offer, = offer
    if offer['priceCurrency'] != 'EUR' or offer.get('@type') != 'Offer':
        raise ValueError('Ambiguous offer')
    if source == 'smyths':
        # The German product URL includes the reviewed article number.
        if (str(row.get('sku')) != url.rsplit('/', 1)[-1] or 'booster' not in name
                or re.search('bundle|display|blister', name)):
            raise ValueError('Wrong article')
    else:
        ids = {gtin_key(obj[k]) for obj in (row, offer) for k in ('gtin', 'gtin12', 'gtin13') if obj.get(k)}
        expected = gtin_key(product['gtin'])
        if (not expected or ids != {expected} or row['url'].split('?')[0] != url
                or offer['url'].split('?')[0] != url):
            raise ValueError('Wrong variant')
    cents = Decimal(str(offer['price'])) * 100
    if not cents.is_finite() or cents <= 0 or int(cents) != cents:
        raise ValueError('Invalid price')
    return int(cents), doc, offer.get('availability', '').split('/')[-1]


def pickup(doc, shop, status):
    """Only the block with this store's name AND full address may assert stock."""
    name, street, city = (shop[k] for k in ('name', 'street', 'city'))
    blocks = []
    for node in doc.root.walk():
        if BLOCKS[shop['source']] not in (node.attrs.get('class') or '').split():
            continue
        block = ' '.join(node.text().split())
        if all(token in block for token in (name, street, city)):
            blocks.append(block)
    if len(blocks) != 1:
        return None
    block = blocks[0]
    no = re.search(r'Abholung (?:(?:derzeit|momentan) )?nicht (?:verfügbar|möglich)', block)
    yes = re.search(r'Abholung (?:verfügbar|möglich)\b', block)
    if no and not yes:
        return False
    if yes and not no and status in ('InStoreOnly', 'InStock') and not re.search(
            'ausverkauft|nicht verfügbar|vorbestell|lieferung in die filiale', block, re.I):
        return True
    return None


def smyths_stock(stores, shop):
    hits = [s for s in stores if str(s.get('postalCode')) == shop['city'][:5]
            and re.search(shop['match'], str(s.get('line1', '')), re.I)]
    if len(hits) != 1:
        return None
    value = ' '.join(str(hits[0].get('stockStatusMessage', '')).lower().split())
    if value in ('nicht vorrätig', '0 auf lager'):
        return False
    return True if re.fullmatch(r'[1-9]\d*\+? auf lager', value) else None


def check(client, product, source, shops):
    url = product['sources'][source]
    if urlsplit(url).netloc != HOSTS[source] or not url.startswith('https://'):
        raise ValueError('Unexpected host')
    cents, doc, status = price_and_document(client.text(url), product, source)
    if source == 'smyths':
        params = dict(productId=url.split('/')[-1], selectedStore='Frankfurt am Main',
                      latitude=0, longitude=0, searchThroughGeoPointFirst='false', cartPage='false')
        endpoint = 'https://www.smythstoys.com/api/de/de-de/store-pickup/pointOfServices?'
        stores = client.get(endpoint + urlencode(params))['stores']
        return cents, [smyths_stock(stores, shop) for shop in shops]
    return cents, [pickup(doc, shop, status) for shop in shops]


def message(settings, shop, item, km, price, now):
    def eur(value):
        return f'{value // 100},{value % 100:02d} €'
    mode = 'Marktbestand' if shop['source'] == 'smyths' else 'Abholung laut Shop möglich'
    stamp = datetime.fromtimestamp(now, ZoneInfo('Europe/Berlin')).strftime('%d.%m. %H:%M')
    title = f"📍 {item['set']} · {item['format']} DE · {eur(price)}"
    body = (f"**{shop['name']}** · {km:.1f} km Luftlinie ab {settings['postal_code']}\n"
            f"{shop['street']}, {shop['city']}\n"
            f"{mode} · geprüft {stamp} Uhr\n"
            f"Shoppreis · [UVP laut TCGCHECK {eur(item['limit_cents'])}]({item['reference']})\n"
            "Vor der Fahrt Filiale und Preis prüfen, gegebenenfalls Abholbestätigung abwarten.")
    return {'allowed_mentions': {'parse': []}, 'embeds': [
        {'title': title, 'description': body, 'url': item['sources'][shop['source']], 'color': 0x2ECC71}]}


def run(cfg, state, client, now, report, send=None, checkpoint=None):
    settings = cfg.get('local_stores', {})
    if not settings.get('enabled') or 'Pokémon' in cfg.get('disabled_franchises', []):
        return
    nearby = {}
    for shop in settings['stores']:
        km = distance(settings['origin'], shop['position'])
        if km <= settings['radius_km']:
            nearby.setdefault(shop['source'], []).append((shop, km))
    local = state.setdefault('branch_stock', {})
    checked = local.setdefault('checked', {})
    records = local.setdefault('records', {})
    # Interleave hosts. Keep the oldest checks first even after a timeout.
    tasks = []
    for src, branches in nearby.items():
        items = [p for p in settings['products'] if src in p['sources'] and p['language'] == 'DE']
        items.sort(key=lambda p: checked.get(p['sources'][src], 0))
        for index, item in enumerate(items):
            tasks.append((index, checked.get(item['sources'][src], 0), src, item, branches))
    tasks.sort(key=lambda job: job[:3])
    audit = report['local_stores'] = dict(planned=len(tasks), attempted=0, results=[], errors=[])
    deadline = getattr(client, "deadline", None)
    failed = set()
    limit = cfg.get('max_alerts_per_run') or 1000
    try:
        end = time.monotonic() + settings['budget_seconds']
        if deadline is not None:
            end = min(deadline, end)
            client.deadline = end
        for _, _, src, item, branches in tasks:
            if time.monotonic() >= end or audit['attempted'] >= settings['max_checks']:
                break
            if src in failed or now < local.get('pause', {}).get(src, 0):
                continue
            url = item['sources'][src]
            checked[url] = now
            audit['attempted'] += 1
            try:
                price, stocks = check(client, item, src, [s for s, _ in branches])
            except Exception as exc:
                failed.add(src)
                local.setdefault('pause', {})[src] = now + (21600 if source_error(exc) == 'HTTP 403' else 900)
                audit['errors'].append({'source': src, 'url': url, 'error': source_error(exc)})
                continue
            for (shop, km), stock in zip(branches, stocks):
                key = shop['id'] + ':' + (item.get('gtin') or url.rsplit('/', 1)[-1])
                result = dict(key=key, available=stock, cents=price, url=url, distance_km=round(km, 2))
                audit['results'].append(result)
                if stock is None:
                    result['decision'] = 'unknown'
                    continue
                rec = records.setdefault(key, {})
                rec.update(available=stock, checked_at=now, cents=price)
                if not stock:
                    rec.pop('notified', None)
                    result['decision'] = 'unavailable'
                elif price > item['limit_cents']:
                    result['decision'] = 'above_limit'
                elif price >= rec.get('notified', price + 1):
                    result['decision'] = 'repeat'
                elif now < rec.get('retry_after', 0) or len(report['alerts']) >= limit:
                    result['decision'] = 'deferred'
                else:
                    payload = message(settings, shop, item, km, price, now)
                    report['alerts'].append(dict(key='branch:'+key, reason='local_stock', payload=payload))
                    result['decision'] = 'preview'
                    if send:
                        rec['retry_after'] = now + 900
                        if checkpoint:
                            checkpoint(state)
                        try:
                            receipt = send(payload)
                            if not receipt:
                                raise ValueError('Missing receipt')
                        except Exception as exc:
                            result['decision'] = 'delivery_uncertain'
                            report['errors'].append('Discord local: ' + type(exc).__name__)
                            return
                        rec.update(notified=price, message_id=str(receipt), sent_at=now)
                        rec.pop('retry_after', None)
                        result['decision'] = 'sent'
                        report['sent'] += 1
                        if checkpoint:
                            checkpoint(state)
    finally:
        if deadline is not None:
            client.deadline = deadline
        audit['paused'] = [src for src, until in local.get('pause', {}).items() if src in nearby and now < until]
        confirmed = sum(row['available'] is not None for row in audit['results'])
        audit['status'] = (f"{settings['postal_code']} · {settings['radius_km']} km Luftlinie · "
                           f"{audit['attempted']}/{len(tasks)} Artikelabfragen · {confirmed} eindeutige "
                           f"Filialantworten · {len(audit['errors'])} Fehler (Details in report.json)"
                           + (" · pausiert: " + ', '.join(audit['paused']) if audit['paused'] else ''))
