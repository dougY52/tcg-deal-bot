"""Price cards for Discord. All amounts in EUR, no external requests."""
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import re

from .deal_details import BERLIN, collection_variant, pack_counts
from .product_types import product_token

D = Decimal
CENT = D('.01')
CHECK = 'https://www.tcgcheck.de/pokemon/set/de/30-jahre/30-jahre-'
# Exact German product pages only. Links do not supply prices or authorize API use.
CHECK_PAGES = {
    895551: 'top-trainer-box', 895553: 'poster-kollektion',
    895561: 'booster-bundle', 895574: 'ditto-premium-kollektion',
    895575: 'figuren-kollektion-mewtu', 895576: 'figuren-kollektion-mew',
    895577: 'psiana-ultra-premium-kollektion', 895578: 'nachtara-ultra-premium-kollektion',
}


def safe(value, limit=120):
    return re.sub(r'[\\*_~`|<>\[\]@\r\n]', '', str(value))[:limit].strip()


def link(label, url):
    if (isinstance(url, str) and len(url) <= 450 and
            re.fullmatch(r'https://[A-Za-z0-9.-]+/[^\s<>\[\]\\]*', url)):
        return '[' + label + '](' + url.replace('(', '%28').replace(')', '%29') + ')'
    return label


def money(value):
    return f"{D(str(value)).quantize(CENT, rounding=ROUND_HALF_UP):.2f}".replace('.', ',') + ' €'


def quantity(row, mapping=None, normal=None):
    counts = pack_counts(row)
    title = row.get('title', '') + ' ' + (row.get('variant') or '')
    kind = row.get('product_type') or row.get('product_kind')
    if kind == 'blister':
        counts.update(int(n) for n in re.findall(
            r'\b(\d{1,2})\s*(?:er|[ -]?pack)[ -]*(?:booster[ -]*)?blister\b', title, re.I))
        if not counts and re.search(r'\b1\s*(?:x\s*)?booster(?:pack)?\b', title, re.I):
            counts.add(1)
    for src in (mapping, normal, row):
        if src and src.get('packs') and str(src['packs']).isdigit():
            counts.add(int(src['packs']))
    if len(counts) == 1 and 0 < min(counts) <= 100:
        return min(counts)
    return None


def fingerprint(row, mapping=None):
    """Same commercial unit only, never pool unrelated art, editions or order modes."""
    from .price_comparison import region_edition
    kind = row.get('product_type') or row.get('product_kind')
    form = collection_variant(row)
    if (not kind or not row.get('language') or form == 'ambiguous'
            or len(pack_counts(row)) > 1 or row.get('channel') == 'pickup'):
        return None
    status = row.get('availability_status') or ('preorder' if row.get('preorder') else 'in_stock')
    if status not in ('preorder', 'in_stock'):
        return None
    # Motif-specific products can carry a shared assortment code. Never rely on
    # that code alone for artwork or an unnamed selection from a multipack.
    title = row['title'] + ' ' + (row.get('variant') or '')
    if re.search(r'\b(?:zufall\w*|random|sortiert|assorted|motivauswahl|auswahl)\b', title, re.I):
        return None
    if mapping:
        sku = ('cm', mapping['game_id'], mapping['product_id'])
    elif kind in ('collection', 'box', 'deck_set'):
        sku = product_token(dict(row, gtin=None), kind)
    else:
        sku = row.get('comparison_key') or row.get('identity')
    if not sku:
        return None
    identity = (sku, row.get('franchise') or row.get('system'), row['language'], kind,
                row.get('edition'), region_edition(row), form, status, quantity(row, mapping),
                bool(re.search(r'pok[eé]mon[ -]*cent(?:er|re)|\bPC\s*(?:ETB|exclusive)',title,re.I)))
    return sha256(repr(identity).encode()).hexdigest()[:32]


def history(row, result, state, now):
    """Each prior Berlin calendar day gets one vote, regardless of scan/shop count."""
    today = datetime.fromtimestamp(now, BERLIN).date().toordinal()
    key = fingerprint(row, None if row.get('identity') else result.get('mapping'))
    lows = {}
    if key:
        def add(day, amount):
            if today - 30 <= day < today:
                value = D(str(amount))
                if value.is_finite() and value > 0:
                    lows[day] = min(lows.get(day, value), value)
        for record in state.get('preorder_products', {}).values():
            if record.get('board_key') == key:
                for day, amount in record.get('daily_lows', []):
                    add(day, amount)
        if row.get('identity'):
            for record in state.get('market_history', {}).values():
                if record.get('board_key') == key:
                    for sample in record['samples']:
                        if sample.get('available'):
                            add(datetime.fromtimestamp(sample['at'], BERLIN).date().toordinal(), sample['price'])
    return (min(lows.values()), sum(lows.values()) / len(lows), len(lows)) if lows else (None, None, 0)


def rating(result, price, total, low, days, peer, check=None):
    """7 at retail, one point per 5% below it. Other evidence can only lower this."""
    ctx = result['normal_price_context']
    ref = ctx['normal'] or result.get('retail')
    uvp = D(check['uvp']) if check and check['uvp'] else None
    listed = D(check['price']) if check and check['price'] else None
    if total is None or (not ref and not uvp and days < 7):
        return None
    base = D(ref['price_eur']) if ref else uvp or low
    if uvp:
        base = min(base, uvp)
    # Historical shop prices exclude delivery. Compare like with like.
    ratio = max(price / base, total / (base * D('1.10')))
    if low:
        ratio = max(ratio, price / (low * D('1.10')))
    if peer:
        ratio = max(ratio, (total if peer['total'] else price) / D(peer['price']))
    score = min(D(10), max(D(0), 7 + 20 * (1 - ratio)))
    if (result['code'] != 'retail_deal' or not result.get('retail')
            or (listed and price > listed) or (check and check['suspect'])):
        score = min(score, D('5.9'))
    elif (days < 7 or not peer or not peer['total'] or price > low
          or total >= D(peer['price']) or total > base or not result.get('cardmarket')):
        score = min(score, D('7.9'))
    return score.quantize(D('.1'), rounding=ROUND_HALF_UP)


def board(row, result, state, now):
    """Return one compact card. No Discord tables or HTML required on mobile."""
    price = D(str(row['price']))
    pickup = row.get('channel') == 'pickup'
    shipping = D(str(row['shipping_cost'])) if result['shipping_verified'] and not pickup else None
    total = price if pickup else price + shipping if shipping is not None else None
    ctx = result['normal_price_context']
    normal = ctx['normal']
    cm, mapping = result['cardmarket'], result['mapping'] or {}
    count = quantity(row, mapping, normal)
    low, avg, days = history(row, result, state, now)
    peer = result.get('next_shop')
    check = result.get('tcgcheck')
    from .holoskop import reference
    alternative = reference(row, mapping, state, now)
    score = rating(result, price, total, low, days, peer, check)
    extra = result.get('tcggo')
    if extra and score is not None:
        # Only cap the verdict. Neither a market low nor a third-party MSRP
        # can establish verified retail, stock or a green alert.
        floor = extra['eu_low'] or extra['low']
        if (floor and price > D(floor)) or (extra['msrp'] and price > D(extra['msrp'])):
            score = min(score, D('5.9'))
    if (alternative and alternative.get('total') and score is not None
            and not pickup and total > D(alternative['total'])):
        score = min(score, D('5.9'))
    if row.get('information_only') and score is not None:
        score = min(score,D('5.9'))
    mega = score is not None and score >= 9
    green = score is not None and score >= 7 and result['code'] == 'retail_deal'
    price_warning = result['code'] in ('cm_above', 'peer_cheaper', 'above_retail', 'retail_cap_exceeded')
    if mega:
        verdict = '🟢', 'Zuschlagen'
    elif green:
        verdict = '🟢', 'Guter Preis'
    elif price_warning or (score is not None and score < 4):
        verdict = '🔴', 'Zu teuer'
    elif total is None:
        verdict = '⚪', 'Versand offen'
    elif score is None:
        verdict = '⚪', 'Vergleich offen'
    else:
        verdict = '🟡', 'Beobachten'
    points = str(score).replace('.', ',') + '/10' if score is not None else 'offen'
    family = row.get('franchise') or row.get('system') or 'TCG'
    lang = row.get('language', '')
    flag = {'DE': '🇩🇪', 'EN': '🇬🇧'}.get(lang, '🌐')
    shop = row.get('store_name') or row.get('seller') or row.get('shop_name') or row.get('shop') or 'Shop'
    status = ('Abholung' if pickup else 'Vorbestellung' if row.get('preorder_status') or row.get('preorder')
              else 'Restock' if row.get('episode') else 'Angebot')
    lines = [f'{flag} {safe(family)} · {safe(lang)} · {safe(shop,55)} · {status}',
             '', '**Preisvergleich**', '🛒 Angebot  **' + money(price) + '**']
    if not pickup:
        lines.append('📦 Versand  ' + (link(money(shipping), row.get('shipping_source')) if shipping is not None else 'offen'))
    if total is not None:
        lines.append('💶 Gesamt  **' + money(total) + '**')
    uvp = ctx['msrp'] or ctx['retailer_msrp']
    if uvp:
        label = 'UVP' if ctx['msrp'] else 'UVP laut Händler'
        lines.append('🏷️ ' + label + '  ' + link(money(uvp['price_eur']), uvp['url']))
    elif not (check and check['uvp']) and not (extra and extra['msrp']):
        lines.append('🏷️ UVP  nicht bestätigt')
    if extra and extra['msrp']:
        lines.append('🏷️ EU-UVP laut TCGGO  ' + money(extra['msrp']))
    if check:
        stamp = datetime.fromtimestamp(check['at'], BERLIN).strftime('%d.%m. %H:%M')
        if check['uvp']:
            lines.append('🏷️ UVP laut TCGCHECK  ' + money(check['uvp']))
        listed = 'ab ' + money(check['price']) if check['price'] else ('auffälliger Preis ausgeblendet' if check['suspect'] else 'kein Angebot')
        if check.get('reviewed'):
            if check.get('price_expired'):
                stamp = datetime.fromtimestamp(check['at'],BERLIN).strftime('%d.%m.%Y')
                lines.append('🔎 ' + link('TCGCHECK',check['url']) + ' · UVP vom ' + stamp + ' · Händlerpreis offen')
            else:
                lines.append('🔎 ' + link('TCGCHECK',check['url']) + ' · Stand ' + stamp + ' · ' + listed
                             + (' · ohne Versand' if check['price'] else ''))
        else:
            lines.append('🔎 ' + link('TCGCHECK', check['url']) + '  ' + listed + ' · ' + stamp + ' · ohne Versand')
    elif family in ('Pokémon','One Piece'):
        lines.append('🔎 TCGCHECK  kein aktueller Vergleich')
    if extra:
        stamp = datetime.fromtimestamp(extra['at'],BERLIN).strftime('%d.%m. %H:%M')
        items = []
        if extra['low']:
            items.append('ab ' + money(extra['low']))
        if extra['eu_low']:
            items.append('EU-Filter ab ' + money(extra['eu_low']))
        source = link('TCGGO', extra['url'])
        if items:
            source += ' · CM ' + extra['language'] + '  ' + ' · '.join(items) + ' · ohne Versand'
        lines.append('🔎 ' + source + ' · ' + stamp)
    if alternative:
        lines.append('🔍 ' + alternative['text'])
    if normal and normal != uvp:
        lines.append('🏬 Händlerpreis  ' + link(money(normal['price_eur']), normal['url']) + ' · ' + normal['verified_on'])
    if any(r and r.get('source_available') is False for r in (normal, result['retail'], uvp)):
        lines.append('-# Referenz dort nicht lieferbar')
    lines.append('📊 Cardmarket  ' + (money(cm['trend']) + ' · Trend aller Sprachen' if cm else 'offen'))
    other = 'kein weiterer Shop bestätigt'
    if peer:
        other = (link(money(peer['price']), peer.get('url')) +
                 (' inkl. Versand' if peer['total'] else ' ohne Versand') + ' · ' + safe(peer['shop'], 42))
    lines += ['🏪 Nächstgünstigster Shop  ' + other,
              '📉 30-Tage-Tief  ' + (money(low) if days else 'offen'),
              '📈 30-Tage-Durchschnitt  ' + (money(avg) if days else 'offen')]
    if days:
        lines.append(f'-# Beste Artikelpreise je Tag · {days}/30 Tage · ohne Versand')
    if count:
        label = ' inkl. Versand' if shipping is not None else '' if pickup else ' ohne Versand'
        lines.append(f'🎴 Preis pro Booster{label}  **{money((total or price) / count)}** · {count} Booster')
    else:
        lines.append('🎴 Preis pro Booster  Anzahl offen')
    if row.get('market_info'):
        # A confirmed market drop can still be high relative to retail.
        # Show the actual reference amounts above, without a purchase score.
        lines += ['', '🔵 **Neuer beobachteter Bestpreis der letzten 24 Std.** · ' + row['market_info']]
    else:
        lines += ['', f'{verdict[0]} **Bewertung: {points} – {verdict[1]}**']
    if row.get('pricing',{}).get('basis_kind') == 'holoskop_watch' and not row.get('information_only'):
        lines[-1] = '🟡 **Preisvorteil im Shopvergleich** · ' + row['pricing']['why']
    if score is not None and not normal and not result['retail'] and not (check and check['uvp']):
        lines.append('-# Eigener Preisverlauf als Orientierung, kein UVP-Beleg')
    if pickup:
        lines.append(f"📍 {safe(row.get('store_address',''))} · {row.get('distance_km','?')} km Luftlinie · {row.get('stock_quantity','?')} Stück")
        lines.append('Filiale im Shop auswählen, Reservierungsbestätigung abwarten.')
    elif row.get('release_date'):
        lines.append('📅 Release  ' + safe(row['release_date'],40))
    if row.get('seller_confidence', {}).get('note'):
        lines.append('🛡️ ' + safe(row['seller_confidence']['note'], 155))
    links = [link('Zum Angebot', row.get('url'))]
    if lang == 'DE' and mapping.get('game_id') == 6 and mapping.get('product_id') in CHECK_PAGES:
        links.append(link('Produkt bei TCGCHECK', CHECK + CHECK_PAGES[mapping['product_id']]))
    lines.append(' · '.join(links))
    warning = verdict[0] == '🔴' and not row.get('market_info')
    historical_warning = False
    if warning and not price_warning and low and price > low and (row.get('price_alert') or {}).get('market_drop'):
        # A historical bargain can depress the purchase score even when
        # today's verified market price fell. Keep all current checks intact.
        current_score = rating(result, price, total, None, 0, peer, check)
        historical_warning = current_score is None or current_score >= 4
    return dict(body='\n'.join(lines), mega=mega, green=green, score=score,
                warning=warning, historical_warning=historical_warning)
