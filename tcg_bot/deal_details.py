"""Price context for confirmed variants. No network calls or checkout mutations."""
from datetime import datetime
from decimal import Decimal
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from .product_types import format_words

BERLIN = ZoneInfo('Europe/Berlin')


def pack_counts(o):
    text = format_words(' '.join(str(o.get(k) or '') for k in ('title', 'variant', 'description')))
    counts = {int(n) for n in re.findall(
        r'(?<![\w.])(?!151\s+booster[ -]+bundle\b)(\d{1,3})\s*(?:[x×]\s*)?(?:booster[ -]?packs?|boosters?|packs?)\b'
        r'(?![ -]*(?:box|display)\b)', text, re.I)}
    counts.update(int(n) for n in re.findall(r'\b(\d{1,2})er[ -]*(?:booster[ -]*)?display\b', text, re.I))
    counts.update(int(n) for n in re.findall(r'\b(\d{1,2})\s*[x×]\s*\d+\s*(?:karten|cards)\b', text, re.I))
    if str(o.get('packs','')).isdigit():
        counts.add(int(o['packs']))
    return counts - {0, 1}


def collection_variant(o):
    text = format_words(o.get('title','') + ' ' + o.get('variant',''))
    if not re.search(r'\b(?:30[ -]?jahre|30th celebration)\b',text,re.I):
        return None
    if not re.search(r'ultra[ -]?premium|\bupc\b',text,re.I):
        return None
    day = bool(re.search(r'\b(?:psiana|espeon|tag|day)\b',text,re.I))
    night = bool(re.search(r'\b(?:nachtara|umbreon|nacht|night)\b',text,re.I))
    return 'ambiguous' if day == night else 'day' if day else 'night'


def compatible(a, b):
    from .price_comparison import region_edition
    if collection_variant(a) != collection_variant(b):
        return False
    if region_edition(a) != region_edition(b):
        return False
    x, y = pack_counts(a), pack_counts(b)
    if len(x | y) > 1:
        return False
    # Some shops reuse a display barcode for a half display.
    if a.get('product_type') == 'display' and a.get('franchise') == 'Pokémon' and bool(x) != bool(y):
        return False
    return True


def thumbnail(product, variant, shop):
    image = variant.get('featured_image') or {}
    url = image.get('src') if isinstance(image, dict) else None
    if not url and len(product.get('variants', [])) == 1:
        url = product.get('featured_image')
    if not isinstance(url, str) or not url or len(url)>1024:
        return None
    if url.startswith('//'):
        url = 'https:' + url
    if re.search(r'[\s\\<>\[\]()]', url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if (parts.scheme == 'https' and parts.netloc in ('cdn.shopify.com', urlsplit(shop['base_url']).netloc)
            and parts.path.startswith(('/s/files/', '/cdn/shop/')) and not parts.fragment
            and re.fullmatch(r'(?:v=\d+)?', parts.query)):
        return url
    return None


def apply_shipping(row, shop, now):
    rule = shop.get('de_shipping')
    day = datetime.fromtimestamp(now, BERLIN).date().isoformat()
    if (not rule or not rule['verified_on'] <= day <= rule['valid_until']
            or row.get('shipping_cost') is not None or row.get('currency') != 'EUR'
            or shop.get('international') or shop.get('marketplace') or row.get('channel') == 'pickup'
            or row.get('seller') != shop['name'] or row.get('available') is not True
            or row.get('live_validated') is not True or row.get('add_to_cart_available') is not True
            or urlsplit(row['url']).netloc != urlsplit(shop['base_url']).netloc):
        return
    row['shipping_cost'] = '0.00' if rule.get('free_from') and Decimal(row['price']) >= Decimal(rule['free_from']) else rule['fee']
    row['shipping_source'] = rule['url']
    row['shipping_note'] = 'DE-Standardversand laut Shop, Einzelbestellung, Stand ' + rule['verified_on']


def record_prices(state, now, cfg=None):
    """One minimum per Berlin date, for the exact merchant/variant and sale mode."""
    day = datetime.fromtimestamp(now, BERLIN).date().toordinal()
    for key, row in state.get('preorder_quotes', {}).items():
        if row.get('validated_at') != now or not row.get('live_validated') or not row.get('add_to_cart_available'):
            continue
        if row.get('currency') != 'EUR' or row.get('availability_status') not in ('in_stock','preorder'):
            continue
        record = state.get('preorder_products', {}).get(key)
        if record is None or not row.get('comparison_key'):
            continue
        identity = [row['comparison_key'], row['availability_status'], sorted(pack_counts(row))]
        from .deal_board import fingerprint
        from .price_comparison import match_product
        mapping = match_product(row, cfg, state) if cfg else None
        group = fingerprint(row, mapping)
        if (record.get('price_identity') != identity or
                ('board_key' in record and record['board_key'] != group)):
            record.update(price_identity=identity, daily_lows=[])
        record['board_key'] = group
        lows = [v for v in record['daily_lows'] if day-90 <= v[0] <= day]
        price = Decimal(row['price'])
        if lows and lows[-1][0] == day:
            price = min(price, Decimal(lows.pop()[1]))
        record['daily_lows'] = lows + [[day, str(price)]]


def money(n):
    return f'{n:.2f}'.replace('.', ',') + ' €'


def summary(o, result, state, now):
    price = Decimal(o['price'])
    pickup = o.get('channel') == 'pickup'
    known = result['shipping_verified'] or pickup
    total = price + (Decimal(str(o['shipping_cost'])) if known and not pickup else 0)
    label = 'Abholung' if pickup else 'inkl. Versand' if known else 'zzgl. Versand'
    line = f'**{money(total)} {label}**'
    packs = pack_counts(o)
    mapping = result.get('mapping') or {}
    if mapping.get('packs'):
        packs.add(mapping['packs'])
    if len(packs) == 1 and o.get('product_type') in ('display','bundle'):
        count = next(iter(packs))
        line += f' · {count} Booster · {money(total / count)}/Booster'
    lines = [line]
    cm = result['cardmarket']
    if cm:
        trend = Decimal(cm['trend'])
        lines.append(f"CM-Trend {money(trend)} · {'Gesamt' if known else 'Artikel'} "
                     f"{(total/trend-1)*100:+.1f} % · alle Sprachen")
    elif not result['retail']:
        lines.append('Preisvergleich offen')
    if o.get('shipping_source') and known:
        lines.append(f"[DE-Versand laut Shop]({o['shipping_source']})")
    if o.get('pricing', {}).get('max_shipping_eur') and not known:
        lines.append('Versand höchstens ' + money(Decimal(o['pricing']['max_shipping_eur'])))
    day = datetime.fromtimestamp(now, BERLIN).date().toordinal()
    record = state.get('preorder_products', {}).get(o.get('product_key'), {})
    lows = record.get('daily_lows', [])
    history = []
    previous_n = 0
    for span in (7, 30, 90):
        prior = [Decimal(p) for d,p in lows if day-span <= d < day]
        if len(prior) > previous_n:
            previous_n = len(prior)
            history.append(f'{span}T {money(min(prior))} ({len(prior)} Beobachtungstage)')
    if history:
        lines.append('Bisherige Artikelpreis-Tiefs im Shop · ' + ' · '.join(history))
    return '\n'.join(lines)
