"""Keep reviewed retail separate from unfiltered Cardmarket resale snapshots."""
import copy
from datetime import datetime, timezone
from decimal import Decimal
import re

from .price_alerts import price_limit
from . import cardmarket
from .deal_details import compatible, pack_counts, collection_variant
from .product_types import format_words
from .deal_board import board, fingerprint, safe
from .product_types import product_kind, single_pack_variant
from .rules import franchise, language


def region_edition(o):
    text = ' '.join(str(o.get(k, '')) for k in ('title', 'variant', 'description'))
    if re.search(r'\bAsia(?:n)?[ -]+(?:Region[ -]+Legal|Region|Version|Edition|English)\b', text, re.I):
        return 'asia'
    title = str(o.get('title', '')) + ' ' + str(o.get('variant', ''))
    if re.search(r'fusion\s*world|one\s*piece|\bFB[ -]?\d+\b', title, re.I) and re.search(
            r'\b(?:6\s*(?:karten|cards)\s*(?:pro|per|je)\s*(?:booster|pack)|24\s*[x×]\s*6\s*(?:karten|cards))\b',
            text, re.I):
        return 'asia'
    return 'standard'


def match_product(o, cfg, state=None):
    if region_edition(o) == 'asia':
        return None
    reviewed = reviewed_match_product(o,cfg)
    if state is None:
        return reviewed
    if reviewed:
        catalog = state.get('cardmarket_daily',{}).get(str(reviewed['game_id']),{}).get('catalogue',{})
        if not catalog or str(reviewed['product_id']) in catalog:
            return reviewed
        # A newer catalogue may have replaced an ID. Only a unique exact
        # automatic name match can recover it; never import the old price.
    from .cardmarket_catalog import match_offer
    return match_offer(o,cfg,state)


def reviewed_pack_counts(o, cfg):
    """Packaging from exact reviewed SKU bindings/EANs, never from a set code alone."""
    from .preorders import reference_matches
    return {r['packs'] for r in cfg.get('references', [])
            if r.get('packs') and reference_matches(o, r)}


def reviewed_match_product(o, cfg):
    settings = cfg.get('price_comparison', {})
    if not settings.get('enabled') or o.get('currency') != 'EUR':
        return None
    title = format_words(o['title']+' '+o.get('variant', ''))
    from .product_types import NON_SEALED
    if re.search(NON_SEALED,title,re.I):
        return None
    if re.search(r'\b(?:\d+\s*[x×]|[2-9]\d*er[ -]+set)\s*.*\bbooster[ -]*bundle|\bbooster[ -]*bundle\s*[x×]\s*\d+',title,re.I):
        return None
    if (single_pack_variant(o.get('variant','')) or
            re.search(r'\b(?:case|repack|opened|unsealed|resealed|b-ware|non-english|asia|japanisch|japanese|korean|chinesisch|enhanced|reprint|unlimited|collector|1st|2nd|first edition|second edition)\b', title, re.I) or
            re.search(r'\b\d+\s*[x×]\s*(?:display|box|bundle|etb)',title,re.I)):
        return None
    family = o.get('franchise') or franchise(dict(o, description=''), cfg)
    lang = o.get('language') or language(o)
    kind = product_kind(title)
    if kind == 'display' and re.search(r'\b(?:special|premium|anniversary)\b', title, re.I):
        return None
    codes = {prefix.upper()+f'{int(number):02d}' for prefix,number in re.findall(r'\b(FB|BT|OP|EB|PRB)[ -]?(\d+)\b',title,re.I)}
    text = title+' '+o.get('description','')
    counts = {int(n) for n in re.findall(r'\b(?!151\s+booster[ -]+bundle\b)(\d{1,3})\s*(?:[x×]\s*)?(?:boosters?|boosterpacks?|packs?)\b', text, re.I)}
    counts.update(int(n) for n in re.findall(r'\b(\d{1,2})er[ -]*(?:booster[ -]*)?display',title,re.I))
    counts.discard(1)
    if o.get('packs'):
        counts.add(int(o['packs']))
    counts.update(pack_counts(o))
    counts.update(reviewed_pack_counts(o, cfg))
    pc = bool(re.search(r'pok[eé]mon[ -]*cent(?:er|re)|\bPC\s*(?:ETB|exclusive)', title,re.I))
    matches = []
    for m in settings.get('products', []):
        if m.get('gtins'):
            from .rules import gtin_key
            if gtin_key(o.get('gtin')) not in {gtin_key(g) for g in m['gtins']}:
                continue
        if (family != cardmarket.GAMES[m['game_id']] or lang != m['language'] or kind != m['product_type'] or
                pc != m.get('pokemon_center',False) or not re.search(m['pattern'],title,re.I)):
            continue
        if m.get('packs') and counts != {m['packs']}:
            continue
        if codes and m.get('set_code') and codes != {m['set_code']}:
            continue
        matches.append(m)
    return matches[0] if len(matches)==1 else None


def reference_health(cfg, now, warnings=None):
    """Audit the dates of documented prices, separately from personal budgets."""
    today = datetime.fromtimestamp(now, timezone.utc).date()
    entries = [(r['id'],r) for r in cfg.get('references',[]) if 'id' in r]
    entries.extend((r['identity'],r) for r in cfg.get('market',{}).get('price_references',[]))
    entries.extend((r['comparison_key'],r) for r in cfg.get('preorder_watch',{}).get('price_references',[]))
    entries.extend((str(p['product_id']),p['retail']) for p in
                   cfg.get('price_comparison',{}).get('products',[]) if p.get('retail'))
    entries.extend((r.get('id','USD'),r) for r in cfg.get('price_guides',[]))
    report = dict(total=len(entries),current=0,expired=[],due_soon=[],future=[])
    for label,ref in entries:
        days = (datetime.fromisoformat(ref['valid_until']).date() - today).days
        if days < 0:
            report['expired'].append(label)
        elif datetime.fromisoformat(ref['verified_on']).date() > today:
            report['future'].append(label)
        else:
            report['current'] += 1
            if days <= 7:
                report['due_soon'].append(label)
    if warnings is not None:
        for field, code in [('expired','EXPIRED'), ('due_soon','DUE'), ('future','FUTURE')]:
            if report[field]:
                warnings.append('PRICE_REFERENCE_' + code + ': ' + ', '.join(map(str,report[field])))
    return report


def retail_reference(o, cfg, now, mapping=None):
    """Only explicit, dated EUR retail evidence; NEVER Cardmarket/history/median."""
    if not cfg.get('price_comparison',{}).get('enabled'):
        return None
    today = datetime.fromtimestamp(now, timezone.utc).date()
    def fresh(r):
        try:
            verified = datetime.strptime(r['verified_on'],'%Y-%m-%d').date()
            until = datetime.strptime(r['valid_until'],'%Y-%m-%d').date()
            return verified <= today <= until and (today-verified).days <= 30
        except (KeyError, ValueError):
            return False
    references = []
    from .retail_research import reference_for
    automatic = reference_for(o, cfg, now)
    if automatic:
        references.append(automatic)
    mapping = mapping or match_product(o,cfg)
    if mapping:
        r = mapping.get('retail')
        if r and fresh(r):
            references.append(r)
    from .preorders import reference_matches
    for r in cfg.get('references',[]):
        if fresh(r) and r['kind'] in ('msrp','observed_retail') and reference_matches(o,r):
            references.append(dict(price_eur=r['retail_eur'],kind=r['kind'],url=r['evidence'][0]['url'],verified_on=r['verified_on']))
    for r in cfg.get('preorder_watch',{}).get('price_references',[]):
        if fresh(r) and r['kind'] in ('msrp','observed_retail') and r.get('comparison_key')==o.get('comparison_key') and o.get('comparison_key'):
            references.append(dict(price_eur=r['price_eur'],kind=r['kind'],url=r['evidence_url'],verified_on=r['verified_on'],
                                   **({'source_available':r['source_available']} if 'source_available' in r else {})))
    # Existing market evidence is keyed by exact normalized product identity.
    if o.get('identity'):
        for r in cfg.get('market',{}).get('price_references',[]):
            if fresh(r) and r['kind'] in ('msrp','observed_retail') and r['identity']==o['identity']:
                references.append(dict(price_eur=r['price_eur'],kind=r['kind'],url=r['evidence_url'],verified_on=r['verified_on']))
    references = [r for r in references if cardmarket.positive(r.get('price_eur'))]
    return min(references,key=lambda r:Decimal(r['price_eur'])) if references else None


# The public price guide is daily, not a seller/checkout feed. Never treat LOW
# as a verified DE/EN listing or the averages as individual completed sales.
INVESTMENT_GAMES = {'Pokémon', 'One Piece', 'Naruto'}
SELLING_FEE = Decimal('.05')
SELLING_COST_RESERVE = Decimal('6')
MIN_NET_EUR = Decimal('5')
MIN_NET_ROI = Decimal('.10')


def money_value(value):
    valid = cardmarket.positive(value)
    return Decimal(valid) if valid is not None else None


def cm_low_context(cm, price):
    low = money_value(cm.get('low')) if cm else None
    if low is None:
        return 'missing', None
    trend = Decimal(cm['trend'])
    # An extreme spread may be a variant/condition/language or price anomaly.
    # Do NOT discard it silently, claim it is a buyable deal or use it for ROI.
    if low < trend * Decimal('.25') or low > trend * Decimal('4'):
        return 'anomaly', low
    if low < price:
        return 'below_shop', low
    return 'not_below_shop', low


def resale_scenario(o, cfg, cm, landed, shipping_verified):
    family = o.get('franchise') or franchise(dict(o, description=''), cfg)
    if family not in INVESTMENT_GAMES or not cm:
        return None
    values = [Decimal(cm['trend'])]
    values.extend(v for k in ('avg1', 'avg7', 'avg30') if (v := money_value(cm.get(k))) is not None)
    basis = min(values)
    history = any(money_value(cm.get(k)) is not None for k in ('avg7', 'avg30'))
    if not shipping_verified:
        return dict(basis=basis, history=history, profit=None, minimum=None, roi=None)
    # Conservative illustrative scenario: assume the seller absorbs packaging/
    # dispatch, not that every Cardmarket buyer pays or every sale realizes trend.
    fee = (basis * SELLING_FEE).quantize(Decimal('.01'), rounding='ROUND_UP')
    profit = (basis - fee - SELLING_COST_RESERVE - landed).quantize(Decimal('.01'))
    minimum = max(MIN_NET_EUR, landed * MIN_NET_ROI).quantize(Decimal('.01'), rounding='ROUND_UP')
    return dict(basis=basis, history=history, profit=profit, minimum=minimum,
                roi=(profit / landed * 100).quantize(Decimal('.1')))


def scenario_text(scenario):
    if not scenario:
        return ''
    text = (f"SEALED-Szenario: Verkauf zu {scenario['basis']:.2f} € "
            '(Minimum aus CM-Trend und vorhandenen 1/7/30-Tages-Durchschnitten).')
    if not scenario['history']:
        text += ' 7/30-Tage-Historie fehlt; Preisvergleich offen.'
    if scenario['profit'] is None:
        return text + ' Einkaufversand unbekannt, Netto nicht berechenbar.'
    return (text + f" Nach 5 % Verkaufsgebühr und 6 € eigener Versand-/Verpackungsreserve: "
            f"{scenario['profit']:+.2f} € netto ({scenario['roi']:+.1f} %), "
            f"Ziel mindestens {scenario['minimum']:.2f} €. Ungefiltertes Modell; keine"
            " belegten sprachspezifischen Verkäufe, keine Gewinnzusage; vor Steuern/weiteren Kosten.")


def cm_values_text(cm):
    def value(key):
        n = money_value(cm.get(key))
        return f'{n:.2f} €' if n is not None else 'offen'
    return (f"LOW **{value('low')}** · Trend **{value('trend')}**\n"
            f"Ø 1T {value('avg1')} · Ø 7T {value('avg7')} · Ø 30T {value('avg30')}\n"
            "LOW = gemeldeter Tiefstpreis, alle Sprachen; keine verifizierte"
            " Verkäufer-/Versandangabe und kein Liveangebot. Die Ø-Werte sind"
            " Marktstatistiken, keine einzelnen sprachspezifischen Verkaufsbelege.")


def reviewed_price_cap(o, cfg, now=None):
    """Reviewed product-specific normal-price orientation; independent of stock.

    A restricted/sold-out normal retail price is still evidence of the user's
    buying target. This is NOT a live listing, manufacturer MSRP or fresh stock.
    Do not derive such caps from CM or automatically raise/renew their prices.
    """
    settings = cfg.get('price_comparison', {})
    if not settings.get('enabled'):
        return None
    title = str(o.get('title', '')) + ' ' + str(o.get('variant', ''))
    if re.search(r'\b(?:case|konvolut|repack|mystery|[2-9]\d*\s*[x×]\s*(?:box|kollektion|collection|display|bundle))\b', title, re.I):
        return None
    family = o.get('franchise') or franchise(dict(o, description=''), cfg)
    detected = language(dict(o, variant=o.get('variant', ''), description=o.get('description', '')))
    lang = o.get('language') or detected
    if detected not in ('UNKNOWN', lang):
        return None
    if region_edition(o) != 'standard' or re.search(r'\b(?:japanisch|japanese|korean|koreanisch|chinese|chinesisch|asia|non-english|reprint|unlimited|collector edition|1st edition|2nd edition)\b', title, re.I):
        return None
    kind = product_kind(title)
    counts = {int(n) for n in re.findall(r'(?<![\w.])(?!151\s+booster[ -]+bundle\b)(\d{1,3})\s*(?:[x×]\s*)?(?:boosterpacks?|booster[ -]packs?|boosters?|packs?)\b',
              title+' '+str(o.get('description','')),re.I)} - {1}
    counts.update(int(n) for n in re.findall(r'\b(\d{1,2})er[ -]*(?:booster[ -]*)?display\b',title,re.I))
    if o.get('packs'):
        counts.add(int(o['packs']))
    counts.update(pack_counts(o))
    matches = [r for r in settings.get('retail_caps', [])
               if r['franchise'] == family and r['language'] == lang and
               r['product_type'] == kind and re.search(r['title_pattern'], title, re.I)
               and (now is None or r['verified_on'] <= datetime.fromtimestamp(now, timezone.utc).date().isoformat())
               and (not r.get('packs') or (not counts and kind!='display') or counts=={r['packs']})]
    return min(matches, key=lambda r: Decimal(r['price_eur'])) if matches else None


def normal_price_context(o, cfg, now, mapping=None, retail=None):
    """Keep actual manufacturer MSRP and documented retail history separate.

    An expired exact-SKU price remains a dated orientation, never current stock
    or a current retail anchor. A speculative CM value is never a normal price.
    """
    if not cfg.get('price_comparison', {}).get('enabled'):
        return {'normal': None, 'msrp': None, 'retailer_msrp': None}
    today = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    refs = []
    def add(ref, price_key='price_eur', url_key='url'):
        if not ref or ref.get('kind') not in ('msrp','observed_retail','retailer_msrp'):
            return
        price = money_value(ref.get(price_key))
        if not price or not ref.get('verified_on') or ref['verified_on'] > today:
            return
        url = ref.get(url_key)
        if not isinstance(url,str) or not url.startswith('https://'):
            return
        refs.append(dict(ref, price_eur=str(price), url=url))
    cap = reviewed_price_cap(o, cfg, now)
    if cap:
        add(dict(cap, kind=cap.get('kind','observed_retail')))
    mapping = mapping or match_product(o,cfg)
    if mapping and mapping.get('retail'):
        add(mapping['retail'])
    from .preorders import reference_matches
    for ref in cfg.get('references', []):
        if reference_matches(o,ref) and region_edition(o) == 'standard':
            add(dict(ref,url=ref['evidence'][0]['url']), 'retail_eur')
    for ref in cfg.get('preorder_watch', {}).get('price_references', []):
        if o.get('comparison_key') and ref['comparison_key'] == o['comparison_key']:
            add(ref, url_key='evidence_url')
    for ref in cfg.get('market', {}).get('price_references', []):
        if o.get('identity') and ref['identity'] == o['identity']:
            add(ref, url_key='evidence_url')
    add(retail if retail is not None else retail_reference(o,cfg,now,mapping))
    normal = min(refs,key=lambda r:Decimal(r['price_eur'])) if refs else None
    official = [r for r in refs if r['kind']=='msrp']
    claimed = [r for r in refs if r['kind']=='retailer_msrp']
    return {'normal': normal,
            'msrp': min(official,key=lambda r:Decimal(r['price_eur'])) if official else None,
            'retailer_msrp': min(claimed,key=lambda r:Decimal(r['price_eur'])) if claimed else None}


def reviewed_price_limit(ref, cfg):
    # Alert threshold, not a universal buying rule. May be overridden by a
    # documented product-specific orientation, never by a CM markup.
    if cfg.get('use_personal_limits',True) and ref.get('alert_ceiling_eur'):
        return Decimal(ref['alert_ceiling_eur'])
    premium = Decimal(str(ref.get('max_premium_pct',
        cfg.get('price_comparison',{}).get('normal_price_premium_pct',15))))
    return (Decimal(ref['price_eur']) * (1 + premium/100)).quantize(Decimal('.01'))


def over_reviewed_price_cap(o, cfg, now, mapping=None, retail=None):
    if not cfg.get('price_comparison',{}).get('normal_price_context_enabled',False):
        return False
    normal = normal_price_context(o,cfg,now,mapping,retail)['normal']
    price = money_value(o.get('price'))
    return bool(normal and price is not None and price > reviewed_price_limit(normal,cfg))


def normal_price_text(context, price, cfg):
    normal, msrp, claimed = context['normal'], context['msrp'], context['retailer_msrp']
    def line(ref, name):
        base = Decimal(ref['price_eur'])
        delta = (price/base-1)*100
        return (f"{name}: **{base:.2f} €** · Artikelpreis {price-base:+.2f} € ({delta:+.1f} %) "
                f"· Stand {ref['verified_on']} · [Beleg]({ref['url']})")
    parts = [line(msrp,'Hersteller-UVP') if msrp else 'Hersteller-UVP (EUR): nicht verifiziert.']
    if claimed and not msrp:
        parts.append(line(claimed,'UVP laut Händler (kein Herstellerbeleg)'))
    if normal and (not msrp or normal['kind']!='msrp'):
        parts.append(line(normal,'Dokumentierter Normal-/Händlerpreis' if normal['kind']!='retailer_msrp' else 'Händler-UVP als Preisorientierung'))
    if normal:
        parts.append(f"Prüfgrenze für den Artikelpreis: {reviewed_price_limit(normal,cfg):.2f} € (kein Kaufversprechen). Historische/limitierte Preise sind kein aktueller Bestandsbeleg.")
    else:
        parts.append('Regulärer Preis: offen; CM-Trend ersetzt keine UVP.')
    return '\n'.join(parts)


def market_only_candidate(o, cfg, state, now, mapping=None, cm=None, diagnostics=None):
    """Independent, conservative market route when no valid retail anchor exists.

    A public unfiltered price guide cannot establish a live best price, UVP or
    investment profit. Never turn this fallback into a historical retail anchor.
    Only a same-run, trusted exact-variant quote can qualify.
    """
    def reject(reason):
        if diagnostics is not None:
            diagnostics['market_reason'] = reason
        return None

    settings = cfg.get('price_comparison', {})
    if not settings.get('enabled') or not settings.get('market_candidate_enabled', False):
        return reject('DISABLED')
    family = o.get('franchise')
    if family not in ('Pokémon', 'Dragon Ball', 'One Piece'):
        return reject('NO_SUPPORTED_MARKET')
    if o.get('language') != ('DE' if family == 'Pokémon' else 'EN'):
        return reject('LANGUAGE')
    quote = state.get('preorder_quotes', {}).get(o.get('product_key'))
    if (not quote or quote.get('validated_at') != now or
            any(quote.get(k) != o.get(k) for k in ('shop', 'seller', 'variant_id', 'price', 'comparison_key',
                'title', 'variant', 'description', 'currency', 'language', 'edition', 'product_type', 'shipping_cost')) or
            quote.get('live_validated') is not True or quote.get('available') is not True or
            quote.get('add_to_cart_available') is not True or
            quote.get('availability_status') not in ('in_stock', 'preorder')):
        return reject('NO_CURRENT_QUOTE')
    from .retail_research import trusted_live, historical_ceiling
    shop = next((s for s in cfg['shops'] if s['id'] == quote['shop'] and s.get('enabled', True)), None)
    if not shop or not trusted_live(quote, shop, cfg, now):
        return reject('SELLER_OR_DELIVERY')
    text = ' '.join(str(o.get(k, '')) for k in ('title', 'variant', 'description'))
    if (region_edition(o) != 'standard' or o.get('import_costs') or
            re.search(r'\b(?:anzahlung|deposit|teilzahlung|partial payment|down payment|resealed|b-ware|unsealed|folienloch|folienriss)\b|(?:folie|versiegelung|verpackung).{0,30}(?:beschädigt|beschädigung|löcher|risse)', text, re.I)):
        return reject('REGION_CONDITION_OR_DEPOSIT')
    mapping = mapping or match_product(o, cfg, state)
    if not mapping:
        return reject('NO_EXACT_CM_ID')
    cm = cm or cardmarket.lookup(mapping, state, now)
    if not cm:
        return reject('NO_FRESH_CM_PRICE')
    price = money_value(o.get('price'))
    if not price or price > price_limit(cfg):
        return reject('INVALID_PRICE')
    low_status, low = cm_low_context(cm, price)
    if low_status != 'not_below_shop':
        return reject('LOW_' + low_status.upper())
    averages = [v for k in ('avg1', 'avg7', 'avg30') if (v := money_value(cm.get(k))) is not None]
    if not any(money_value(cm.get(k)) is not None for k in ('avg7', 'avg30')):
        return reject('NO_SALES_HISTORY')
    basis = min([Decimal(cm['trend'])] + averages)
    if family in INVESTMENT_GAMES:
        fee = (basis * SELLING_FEE).quantize(Decimal('.01'), rounding='ROUND_UP')
        proceeds = basis - fee - SELLING_COST_RESERVE
        maximum = min(low, basis - max(Decimal('8'), basis * Decimal('.10')),
                      proceeds - MIN_NET_EUR, proceeds / (1 + MIN_NET_ROI))
    else:
        maximum = min(low, basis - max(Decimal('3'), basis * Decimal('.03')))
    # Old exact retail observations remain a safety ceiling, never refreshed or
    # advertised as a valid MSRP. An expired cheap price cannot cause a positive
    # market verdict for a much more expensive listing.
    historic = historical_ceiling(o, cfg)
    normal = normal_price_context(o,cfg,now,mapping)['normal']
    if cfg.get('price_comparison',{}).get('normal_price_context_enabled',False):
        if normal and price > reviewed_price_limit(normal,cfg):
            return reject('ABOVE_REVIEWED_RETAIL_CAP')
        if family in INVESTMENT_GAMES and normal is None:
            return reject('NO_INDEPENDENT_RETAIL_BENCHMARK')
    elif historic is not None and price > historic * Decimal('1.10'):
        return reject('ABOVE_HISTORICAL_RETAIL')
    for guide in (cfg.get('preorder_watch', {}).get('user_price_guides', []) if cfg.get('use_personal_limits',True) else []):
        if (guide['verified_on'] <= datetime.fromtimestamp(now, timezone.utc).date().isoformat() <= guide['valid_until']
                and guide.get('franchise') == family and guide.get('set_code') == o.get('set_code') and
                guide.get('language') == o.get('language') and o.get('product_type') == 'display' and
                price > Decimal(guide['ceiling_eur'])):
            return reject('ABOVE_USER_ORIENTATION')
    maximum = maximum.quantize(Decimal('.01'), rounding='ROUND_DOWN')
    headroom = maximum - price
    shipping = o.get('shipping_cost')
    if shipping is None:
        # A modeled reserve is not known shipping. Unknown delivery can only
        # qualify as a yellow conditional WATCH with a useful safety buffer.
        required_reserve = Decimal('8')
        if headroom < required_reserve:
            return reject('SHIPPING_HEADROOM_TOO_SMALL')
        shipping_note = f'Versand offen; höchstens {headroom:.2f} € zusätzlich (Modell).'
    else:
        try:
            actual = Decimal(str(shipping))
            if isinstance(shipping, bool) or not actual.is_finite() or actual < 0:
                return reject('INVALID_SHIPPING')
        except (ValueError, ArithmeticError):
            return reject('INVALID_SHIPPING')
        if actual > headroom:
            return reject('ABOVE_MARKET_CEILING')
        shipping_note = f'Gesamtpreis {price + actual:.2f} €; Modellgrenze {maximum:.2f} €.'
    if diagnostics is not None:
        diagnostics['market_reason'] = 'QUALIFIED'
    basis_note = 'mit datierter Normalpreis-Orientierung' if normal else 'keine Retail-/UVP-Referenz'
    return {'baseline': str(basis), 'why': f'CM-Preiskandidat ({basis_note}): '
            f'konservative Marktgrenze {maximum:.2f} € inkl. Einkaufversand. {shipping_note} '
            'Sprachübergreifende Tagesdaten; kein bestätigtes Liveangebot und kein BUY.',
            'strong': False, 'basis_kind': 'cardmarket_candidate', 'max_total_eur': str(maximum),
            'max_shipping_eur': str(headroom), 'shipping_known': shipping is not None}


def purchase_alert_block(o, cfg, state, now, result=None):
    """Stop clearly uncompetitive purchase notifications, retain uncertain stock info.

    A low-only warning is conservative: it blocks ordinary price alerts, but
    genuine restocks and opened preorders can still be useful as neutral events.
    No unfiltered LOW value ever proves a cheaper German/English seller.
    """
    if not cfg.get('price_comparison', {}).get('enabled'):
        return None
    if re.search(r'\b(?:anzahlung|deposit|teilzahlung|partial payment|down payment|b2b|resealed|unsealed|folienloch|folienriss)\b|(?:folie|versiegelung|verpackung).{0,30}(?:beschädigt|zerrissen|löcher|risse)', ' '.join(str(o.get(k,'')) for k in ('title','variant','description')), re.I):
        return 'condition_or_deposit'
    if collection_variant(o) == 'ambiguous':
        return 'ambiguous_upc'
    if over_reviewed_price_cap(o, cfg, now):
        return 'retail_cap_exceeded'
    if result is None:
        result = assess(o, cfg, state, now)
    code = result['code']
    if o.get('pricing', {}).get('basis_kind') == 'holoskop_watch':
        from .holoskop import watch_candidate
        if not watch_candidate(o,cfg,state,now) or code not in ('unknown','resale_unverified','retail_deal','cm_unverified','investment_history_open'):
            return 'holoskop_watch_unconfirmed'
    if o.get('pricing', {}).get('basis_kind') == 'cardmarket_candidate' and code not in ('cm_candidate', 'retail_deal', 'retail_premium'):
        return 'market_candidate_not_confirmed'
    if code in ('cm_above', 'peer_cheaper', 'investment_thin', 'retail_cap_exceeded') or (
            code == 'above_retail' and result['cardmarket']):
        return code
    if cfg.get('price_comparison',{}).get('normal_price_context_enabled',False) and code in ('resale_only','retail_premium_open'):
        return 'retail_premium_not_confirmed'
    scenario = result['investment_scenario']
    if scenario and scenario['profit'] is not None and scenario['profit'] < scenario['minimum']:
        return 'investment_thin'
    if result['low_status'] == 'below_shop' and not (o.get('episode', 0) > 0 or
            o.get('preorder_status') or o.get('preorder')):
        return 'cm_low_warning'
    return None


def assess(o, cfg, state, now):
    mapping = match_product(o,cfg,state)
    retail = retail_reference(o,cfg,now,mapping)
    cm = cardmarket.lookup(mapping,state,now) if mapping else None
    price = Decimal(str(o['price']))
    under_cm = bool(cm and price < Decimal(cm['trend']))
    if retail:
        base = Decimal(retail['price_eur'])
        delta = (price/base-1)*100
        if price <= base:
            code, label = 'retail_deal', '🟢 Guter Retailpreis'
            explanation = f'Artikelpreis {delta:+.1f} % zum belegten Retailwert. Versand separat prüfen; kein garantierter Bestpreis.'
        elif price <= (base*Decimal('1.05')).quantize(Decimal('0.01')):
            code, label = 'near_retail', '🟡 Nahe Retail – kein Schnäppchen'
            explanation = f'Artikelpreis {delta:+.1f} % über dem belegten Retailwert.'
        else:
            code = 'resale_only' if under_cm else 'above_retail'
            label = '🟠 Nur unter CM-Trend – kein Retail-Deal' if under_cm else '🔴 Über Retail – kein guter Retail-Deal'
            explanation = f'Artikelpreis {delta:+.1f} % über dem belegten Retailwert. Ein höherer Wiederverkaufsmarkt rechtfertigt diesen Aufschlag nicht.'
    else:
        code = 'resale_unverified' if under_cm else 'unknown'
        label = '🟠 Unter CM-Trend – Retail ungeprüft' if under_cm else '⚪ Retail ungeprüft – kein bestätigter Deal'
        explanation = 'Kein gültiger produktspezifischer Retail-/UVP-Beleg vorhanden. Händlervergleich oder Cardmarket-Trend allein bestätigen keinen guten Retail-Deal.'
    # A reviewed retail reference is NOT proof that this is today's best deal.
    # Cardmarket's public daily guide is an unfiltered trend, not a live,
    # language-specific or shipping-inclusive listing. Use it as a conservative
    # warning/green-light veto, never as proof of a buyable cheaper offer.
    landed = price
    shipping = o.get('shipping_cost')
    shipping_verified = False
    if shipping is not None:
        try:
            shipping_value = Decimal(str(shipping))
            if shipping_value.is_finite() and shipping_value >= 0:
                landed += shipping_value
                shipping_verified = True
        except (ValueError, ArithmeticError):
            pass
    if cm:
        trend = Decimal(cm['trend'])
        advantage = trend - landed
        # A few euros under an unfiltered trend is not a real resale margin.
        family = o.get('franchise') or franchise(dict(o, description=''), cfg)
        minimum = (max(Decimal('8'), trend * Decimal('0.10'))
                   if family in INVESTMENT_GAMES else max(Decimal('3'), trend * Decimal('.03')))
        compared = 'Gesamtpreis inkl. bekanntem Versand' if shipping_verified else 'Artikelpreis ohne ungeklärten Versand'
        if landed >= trend:
            if code != 'above_retail':
                code, label = 'cm_above', '🟠 Kein Preisvorteil zum CM-Trend'
            explanation += f' {compared} {landed:.2f} € liegt nicht unter dem CM-Trend von {trend:.2f} €. Keine Bestpreis-Behauptung.'
        elif not shipping_verified and code == 'retail_deal':
            code, label = 'shipping_unverified', '⚪ Versand offen – kein bestätigter Bestpreis'
            explanation += (' Der Cardmarket-Abstand wurde nur anhand des Artikelpreises geprüft. '
                            'Ohne belegte Versandkosten gibt es keine grüne Deal-Bewertung.')
        elif advantage < minimum:
            if code in ('retail_deal', 'near_retail', 'unknown', 'resale_unverified'):
                code, label = 'cm_thin', '🟡 CM-Abstand zu klein – kein Schnäppchen'
            explanation += f' {compared} {landed:.2f} € ist nur {advantage:.2f} € unter CM-Trend {trend:.2f} €; Sicherheitsabstand mindestens {minimum:.2f} €.'
        elif code == 'retail_deal':
            label = '🟢 Retailpreis mit ausreichendem CM-Trendabstand'
            explanation += f' {compared} {landed:.2f} € liegt {advantage:.2f} € unter dem CM-Trend; keine bestätigte Live-Bestpreisgarantie.'
    elif code in ('retail_deal', 'near_retail'):
        code, label = 'cm_unverified', '⚪ CM-Vergleich offen – kein bestätigter Bestpreis'
        explanation += ' Ein aktueller, exakt zugeordneter Cardmarket-Datensatz fehlt. Daher keine grüne Deal-Bewertung.'
    # Compare article price to LOW, never falsely equate LOW with a shipped price.
    low_status, low = cm_low_context(cm, price)
    positive_codes = ('retail_deal', 'near_retail', 'shipping_unverified', 'cm_thin')
    if cm and low_status == 'below_shop':
        if code in positive_codes or code in ('unknown', 'resale_unverified'):
            code, label = 'cm_low_warning', '🟠 CM-LOW niedriger – Sprache/Versand offen'
        explanation += (f' CM-LOW {low:.2f} € liegt {price-low:.2f} € unter dem Artikelpreis.'
                        ' Ungefilterter Tageswert, kein bestätigtes gleichsprachiges Liveangebot.')
    elif cm and low_status in ('anomaly', 'missing'):
        if code in positive_codes:
            code, label = 'cm_low_unverified', '⚪ CM-Tiefstpreis ungeklärt – kein bestätigter Deal'
        explanation += (' CM-LOW fehlt; Preisvergleich offen.' if low is None else
                        f' CM-LOW {low:.2f} € ist auffällig gegenüber dem Trend;'
                        ' nicht als echter Vergleichs-/Kaufpreis verwenden.')
    scenario = resale_scenario(o, cfg, cm, landed, shipping_verified)
    if scenario and scenario['profit'] is not None and scenario['profit'] < scenario['minimum']:
        if code in ('retail_deal', 'near_retail', 'cm_thin', 'unknown',
                    'resale_unverified', 'cm_low_unverified'):
            code, label = 'investment_thin', '🟠 SEALED: Netto-Puffer zu gering'
    elif scenario and not scenario['history'] and code in ('retail_deal', 'near_retail'):
        code, label = 'investment_history_open', '⚪ SEALED: Verkaufshistorie offen'
    elif scenario and code == 'retail_deal':
        label = '🟢 SEALED-Preiskandidat – kein bestätigter Gewinn'
    # Only recent, validated exact-SKU peers. Do not mix preorders with
    # immediately available stock, or conflicting regions/versions.
    competitor = None
    competitor_url = None
    competitor_total = False
    next_shop = None
    alternatives = []
    own_key = o.get('comparison_key')
    group = fingerprint(o, None if o.get('identity') else mapping)
    if own_key:
        for peer in state.get('preorder_quotes', {}).values():
            if (peer.get('currency') != 'EUR' or
                    peer.get('validated_at') != now or peer.get('live_validated') is not True or
                    peer.get('add_to_cart_available') is not True or
                    peer.get('availability_status') not in ('in_stock', 'preorder') or
                    (peer.get('shop'), peer.get('seller')) == (o.get('shop'), o.get('seller'))):
                continue
            if (o.get('availability_status') and peer.get('availability_status') != o['availability_status']
                    or (o.get('channel') == 'pickup') != (peer.get('channel') == 'pickup')
                    or (o.get('retailer_group') and peer.get('retailer_group') == o['retailer_group'])):
                continue
            if any(o.get(k) is not None and peer.get(k) is not None and o[k] != peer[k]
                   for k in ('franchise', 'language', 'edition', 'product_type', 'packs', 'set_code')):
                continue
            cached_key = state.get('preorder_products', {}).get(peer.get('product_key'), {}).get('board_key')
            if cached_key and group and cached_key != group:
                continue
            if not compatible(o, peer):
                continue
            if peer.get('comparison_key') != own_key and not (group and group == cached_key):
                if not mapping or not peer.get('title') or not all(o.get(k) and o.get(k) == peer.get(k)
                        for k in ('franchise', 'language', 'edition', 'product_type')):
                    continue
                other = match_product(peer, cfg, state)
                if not other or (mapping['game_id'], mapping['product_id']) != (other['game_id'], other['product_id']):
                    continue
            try:
                peer_price = Decimal(str(peer['price']))
                if not peer_price.is_finite() or peer_price <= 0:
                    continue
            except (ArithmeticError, ValueError, KeyError):
                continue
            # A lower item price is a warning, not proof of a lower delivered price.
            # When both shipping amounts are known, compare the actual totals.
            peer_shipping = peer.get('shipping_cost')
            compared_totals = False
            if peer_shipping is not None and shipping_verified:
                try:
                    postage = Decimal(str(peer_shipping))
                    if postage.is_finite() and postage >= 0:
                        peer_price += postage
                        comparable = landed
                        compared_totals = True
                    else:
                        comparable = price
                except (ArithmeticError, ValueError):
                    comparable = price
            else:
                comparable = price
            # Include equal and more expensive alternatives in the card. Only
            # compare totals if shipping is known on both sides for all peers.
            if group and peer.get('title'):
                other_key = cached_key
                if other_key is None:
                    other_key = fingerprint(peer, match_product(peer, cfg, state))
                if group == other_key:
                    alternatives.append((peer, peer_price, compared_totals))
            if peer_price < comparable and (competitor is None or peer_price < competitor):
                competitor = peer_price
                competitor_total = compared_totals
                competitor_url = peer.get('url')
    if alternatives:
        totals = all(item[2] for item in alternatives)
        amount, peer = min(((value if totals else Decimal(str(row['price'])), row)
                            for row, value, _ in alternatives), key=lambda x: x[0])
        next_shop = dict(price=str(amount), total=totals, url=peer.get('url'),
                         shop=peer.get('seller') or peer.get('shop') or 'Shop')
    elif o.get('identity') and group:
        others = [r for r in state.get('market_history', {}).values()
                  if r.get('board_key') == group and r.get('available') and r.get('last_seen') == now
                  and r.get('retailer') != o.get('retailer')]
        if others:
            peer = min(others, key=lambda x: Decimal(str(x['price'])))
            next_shop = dict(price=str(peer['price']), total=False, url=peer['url'], shop=peer['shop'])
    if competitor is not None:
        if code not in ('cm_above', 'above_retail'):
            code, label = 'peer_cheaper', '🟠 Vergleichshändler günstiger – kein Bestpreis'
        explanation += (f" Frisch bestätigte gleichartige Händler-Variante: {competitor:.2f} €"
                        + (' Gesamtpreis.' if competitor_total else ' Preisvergleich; Versand separat prüfen.')
                        + (f' [Angebot]({competitor_url})' if isinstance(competitor_url, str) and
                           competitor_url.startswith('https://') and not re.search(r'[()\s]', competitor_url) else ''))
    market_candidate = None
    policy = cfg.get('price_comparison',{}).get('normal_price_context_enabled',False)
    context = normal_price_context(o,cfg,now,mapping,retail)
    normal = context['normal']
    if (not retail and code == 'resale_unverified') or (
            policy and normal and code in ('near_retail','resale_only')):
        market_candidate = market_only_candidate(o, cfg, state, now, mapping, cm)
        if market_candidate:
            code, label = 'cm_candidate', '🟡 CM-Preiskandidat – WATCH, kein bestätigter Deal'
            explanation = market_candidate['why']
    if policy and normal:
        base = Decimal(normal['price_eur'])
        if price > reviewed_price_limit(normal,cfg):
            code, label = 'retail_cap_exceeded', '🔴 Hoher Retail-Aufschlag – kein Deal'
            market_candidate = None
        elif price > base and code in ('retail_deal','near_retail','cm_candidate'):
            if market_candidate or code=='retail_deal':
                code, label = 'retail_premium', '🟡 Marktgeprüfter Retail-Aufschlag – WATCH'
            else:
                code, label = 'retail_premium_open', '⚪ Retail-Aufschlag – Marktvergleich offen'
        explanation += f" Zum dokumentierten Normalpreis: {price-base:+.2f} € ({(price/base-1)*100:+.1f} %)."
    from .tcgcheck import lookup
    portal = lookup(o, mapping, state, now, reviewed=cfg['price_comparison'].get('reviewed_tcgcheck_uvp',False))
    if portal and portal['uvp'] and price > reviewed_price_limit({'price_eur':portal['uvp']},cfg):
        code, label = 'retail_cap_exceeded', '🔴 Hoher Retail-Aufschlag – kein Deal'
        market_candidate = None
        explanation += ' Der Artikelpreis übersteigt die Prüfgrenze zur UVP laut TCGCHECK.'
    from . import tcggo
    extra = tcggo.lookup(o,mapping,state,now) if cfg['price_comparison'].get('tcggo') else None
    if extra and extra['msrp'] and price > reviewed_price_limit({'price_eur':extra['msrp']},cfg):
        code, label = 'retail_cap_exceeded', '🔴 Hoher Aufschlag gegenüber der EU-UVP laut TCGGO'
        market_candidate = None
        explanation += ' Der Artikelpreis übersteigt die Prüfgrenze zur EU-UVP laut TCGGO.'
    return {'code':code,'label':label,'explanation':explanation,'retail':retail,'cardmarket':cm,'tcgcheck':portal,
            'tcggo':extra,
            'normal_price_context':context, 'market_candidate':market_candidate,
            'mapping':mapping,'under_cardmarket_trend':under_cm,'next_shop':next_shop,
            'shipping_verified':shipping_verified, 'lower_peer_price':str(competitor) if competitor is not None else None,
            'low_status':low_status, 'investment_scenario':scenario}


def decorate(message, o, cfg, state, now):
    if not cfg.get('price_comparison',{}).get('enabled'):
        return message
    result = assess(o,cfg,state,now)
    msg = copy.deepcopy(message)
    e = msg['embeds'][0]
    event = ('FILIALBESTAND' if o.get('channel')=='pickup' else 'PREORDER' if o.get('preorder_status') or o.get('preorder') else 'RESTOCK' if o.get('episode',0)>0 else 'ANGEBOT')
    e['color'] = {'retail_deal':0x26A269,'near_retail':0xE5A50A,'resale_only':0xE66100,'above_retail':0xC01C28,'resale_unverified':0xE66100,'unknown':0x777777,
                 'cm_above':0xE66100,'cm_thin':0xE5A50A,'cm_unverified':0x777777,
                 'shipping_unverified':0x777777,'peer_cheaper':0xE66100,
                 'cm_low_warning':0xE66100,'cm_low_unverified':0x777777,
                 'investment_thin':0xE66100,'investment_history_open':0x777777,'cm_candidate':0xE5A50A,'retail_cap_exceeded':0xC01C28,'retail_premium':0xE5A50A,'retail_premium_open':0x777777}[result['code']]
    card = board(o, result, state, now)
    if o.get('pricing',{}).get('basis_kind') == 'holoskop_watch':
        e['title'] = '🟡 PREISALARM – ' + safe(o['title'],210)
        e['color'] = 0xE5A50A
    elif card['mega']:
        e['title'] = ('🔥 MEGA DEAL – ' + safe(o['title'], 213) +
                      (' · ' + event if event != 'ANGEBOT' else ''))[:250]
    elif result['code'] == 'retail_deal':
        label = '🟢 GUTER PREIS' if card['green'] else '🔴 ZU TEUER' if card['warning'] else '🟡 PREISCHECK'
        e['title'] = (label + ' – ' + safe(o['title'], 210) + ' · ' + event)[:250]
        if not card['green']:
            e['color'] = 0xC01C28 if card['warning'] else 0xE5A50A
    else:
        e['title'] = (result['label'] + ' · ' + event + ' – ' + safe(o['title'], 186))[:250]
    e['description'] = card['body'][:3900]
    signal = o.get('price_alert')
    if signal:
        from .deal_board import BERLIN, money
        base, value = Decimal(signal['base']), Decimal(signal['value'])
        label = {'drop':'PREIS GESUNKEN','floor':'BISHERIGES TIEF UNTERBOTEN',
                 'comparison':'UNTER VERGLEICHSPREIS'}[signal['kind']]
        stamp = datetime.fromtimestamp(signal['at'],BERLIN).strftime('%d.%m. %H:%M')
        delta = (base-value)/base*100
        percent = ('<0,1' if delta < Decimal('.1') else f'{delta:.1f}'.replace('.',','))
        subject = signal['label']
        unit = '' if 'inkl. Versand' in subject else ' · ohne Versand'
        previous = money(base) + ' → ' + money(value) if signal['kind']!='comparison' else money(value) + ' gegenüber ' + money(base)
        e['title'] = ('📉 ' + label + ' – ' + safe(o['title'],210))[:250]
        detail = f"{subject} · {stamp}{unit}\n**{previous} · {money(base-value)} ({percent} %) günstiger**"
        if o.get('information_only'):
            e['color'] = 0x4788C7
            detail += '\nℹ️ Preisinfo · keine Kaufempfehlung'
        e['description'] = (detail + '\n\n' + card['body'])[:3900]
    if o.get('product_image') and o.get('live_validated') and o.get('variant_validated'):
        e['thumbnail'] = {'url':o['product_image']}
    # Keep supporting evidence below the card, without a second conflicting score.
    fields = [f for f in e.get('fields', []) if f['name'] in ('Händler', 'Meldungsgrund')]
    notes = []
    cm = result['cardmarket']
    if cm:
        stamp = datetime.fromtimestamp(cm['at'], timezone.utc).strftime('%d.%m.%Y')
        notes.append(f"[CM {stamp}]({cm['source_url']}) · LOW **{Decimal(cm['low']):.2f} €**"
                     if money_value(cm.get('low')) else f"CM {stamp} · LOW offen")
        notes.append(f"Trend **{Decimal(cm['trend']):.2f} €** · Keine Sprach-/DE-Verkäuferfilter, kein Versand, kein Liveangebot.")
    if result['normal_price_context']['retailer_msrp']:
        notes.append('UVP laut Händler, kein eigener Herstellerbeleg.')
    if not result['shipping_verified'] and o.get('channel') != 'pickup':
        notes.append('Versand separat prüfen.')
    if result['code'] != 'retail_deal':
        notes.append(result['explanation'])
    if notes:
        fields.append({'name':'Preisbelege', 'value':'\n'.join(notes)[:1024]})
    scenario = result['investment_scenario']
    if scenario:
        fields.append({'name':'Sealed · Modellrechnung','value':scenario_text(scenario)[:1024]})
    remaining = 5900 - len(e['description']) - len(e['title']) - len(e.get('footer',{}).get('text',''))
    e['fields'] = []
    for field in fields:
        remaining -= len(field['name']) + len(field['value'])
        if remaining >= 0:
            e['fields'].append(field)
    return msg


def compact(o, cfg, state, now):
    """Same judgment for batched near-retail/daily messages."""
    result = assess(o,cfg,state,now)
    r, cm = result['retail'], result['cardmarket']
    check = result['tcgcheck']
    text = result['label']+'\n'
    if check:
        stamp = datetime.fromtimestamp(check['at'],timezone.utc).strftime('%d.%m.%Y %H:%M UTC')
        text += (f"[TCGCHECK]({check['url']}) · UVP laut Portal {check['uvp'] or 'offen'}"
                 f" · Händlerpreis {check['price'] or 'offen'} (EUR, ohne Versand, Stand {stamp})\n")
    text += (f"Retail **{Decimal(r['price_eur']):.2f} €** ({r['verified_on']}, {'UVP laut Händler' if r['kind']=='retailer_msrp' else 'Hersteller-UVP' if r['kind']=='msrp' else 'Händlerpreis'}) · [Beleg]({r['url']})" if r else 'Retail / UVP: unbekannt oder abgelaufen.')
    if r and r.get('source_available') is False:
        text += ' · Referenz dort nicht lieferbar'
    text += ("\n" + cm_values_text(cm) +
             f"\n{datetime.fromtimestamp(cm['at'],timezone.utc):%d.%m.%Y} · ID {cm['product_id']} · [Quelle]({cm['source_url']})"
             if cm else '\nCardmarket: keine eindeutige Zuordnung oder kein frischer Datensatz.')
    if cfg.get('price_comparison',{}).get('normal_price_context_enabled',False):
        text += '\n'+normal_price_text(result['normal_price_context'],Decimal(str(o['price'])),cfg)
    text += '\n'+result['explanation']
    if result['investment_scenario']:
        text += '\n' + scenario_text(result['investment_scenario'])
    return text


def validate_config(settings):
    assert isinstance(settings.get('enabled'),bool)
    assert isinstance(settings.get('tcggo',False),bool)
    assert isinstance(settings.get('automatic_catalog',False),bool)
    assert isinstance(settings.get('market_candidate_enabled',False),bool)
    assert isinstance(settings.get('normal_price_context_enabled',False),bool)
    assert 0 <= Decimal(str(settings.get('normal_price_premium_pct',15))) <= 25
    cap_ids = set()
    for cap in settings.get('retail_caps', []):
        assert cap['id'] not in cap_ids
        cap_ids.add(cap['id'])
        assert cap.get('kind','observed_retail') in ('msrp','observed_retail','retailer_msrp')
        assert cap['franchise'] in ('Pokémon', 'Dragon Ball', 'One Piece', 'Naruto')
        assert cap['language'] in ('DE', 'EN')
        assert cap['product_type'] in ('display','bundle','etb','collection','box','tin','mini_tin','blister','tin_display')
        re.compile(cap['title_pattern'])
        assert cardmarket.positive(cap['price_eur']) and Decimal(cap['price_eur']) <= 200
        assert cap['url'].startswith('https://') and cap['note']
        datetime.strptime(cap['verified_on'], '%Y-%m-%d')
        assert 0 <= Decimal(str(cap.get('max_premium_pct', 15))) <= 25
        if cap.get('alert_ceiling_eur'):
            assert Decimal(cap['price_eur']) <= Decimal(cap['alert_ceiling_eur']) <= 200
        assert cap.get('packs') is None or type(cap['packs']) is int and 1 <= cap['packs'] <= 60
    for source, aliases in settings.get('name_aliases',{}).items():
        assert source in ('pokemon','fw','masters','op') and isinstance(aliases,dict)
        assert all(isinstance(k,str) and isinstance(v,str) and k and v for k,v in aliases.items())
    products = settings.get('products',[])
    assert isinstance(products,list) and len(products)<=500
    ids=set()
    for m in products:
        assert m['game_id'] in cardmarket.GAMES
        key=(m['game_id'],m['product_id'])
        assert key not in ids and type(m['product_id']) is int and m['product_id']>0
        ids.add(key)
        assert type(m['category_id']) is int and m['category_id']>0
        assert isinstance(m['catalog_name'],str) and m['catalog_name']
        assert not re.search(r'\b(?:Case|Non-English|Asia Region|Single)\b',m['catalog_name'])
        re.compile(m['pattern'])
        if m.get('set_code'):
            assert re.fullmatch(r'(FB|BT|OP|EB|PRB)\d{2,3}', m['set_code'])
        assert m['product_type'] in ('display','bundle','etb','collection','box','tin','mini_tin','blister','tin_display')
        assert m['language']==('DE' if m['game_id']==6 else 'EN')
        assert m.get('packs') is None or type(m['packs']) is int and 1<=m['packs']<=36
        if m.get('gtins'):
            from .rules import gtin_key
            assert all(gtin_key(g) for g in m['gtins'])
        assert m['product_type'] not in ('display','bundle') or m.get('packs')
        r=m.get('retail')
        if r:
            assert r['kind'] in ('msrp','observed_retail','retailer_msrp')
            assert cardmarket.positive(r['price_eur']) and r['url'].startswith('https://') and r['note']
            start=datetime.strptime(r['verified_on'],'%Y-%m-%d')
            end=datetime.strptime(r['valid_until'],'%Y-%m-%d')
            assert 0 <= (end-start).days <=30
