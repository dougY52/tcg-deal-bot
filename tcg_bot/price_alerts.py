"""Price information for a confirmed checkout. Never a source of purchase ratings."""
from datetime import datetime, timezone
from decimal import Decimal
import re


def price_limit(cfg, section='preorder_watch'):
    if not cfg.get('use_personal_limits',True):
        return Decimal('Infinity')
    return Decimal(str(cfg.get(section,{}).get('max_price_eur',200)))


def eligible(row, cfg, state, now):
    from .retail_research import trusted_live
    from .price_comparison import region_edition, money_value
    key = row['product_key']
    quote = state.get('preorder_quotes',{}).get(key)
    shop = next((s for s in cfg['shops'] if s['id']==row['shop'] and s.get('enabled',True)),None)
    if (not quote or not shop or not trusted_live(quote,shop,cfg,now)
            or not quote.get('variant_validated') or row.get('channel')=='pickup'
            or row.get('import_costs') or row.get('discovery_only')
            or region_edition(row)!='standard' or not state['preorder_products'][key].get('board_key')
            or any(row.get(k)!=quote.get(k) for k in ('shop','seller','variant_id','price','currency',
                'shipping_cost','language','title','variant','product_type','comparison_key',
                'description','availability_status','url','gtin'))):
        return False
    text = ' '.join(str(row.get(k,'')) for k in ('title','variant','description'))
    if re.search(r'\b(?:anzahlung|deposit|teilzahlung|partial payment|down payment|b2b|resealed|unsealed|folienloch|folienriss|b-ware|damaged|beschädigt\w*|zerrissen\w*)\b',text,re.I):
        return False
    price = money_value(row.get('price'))
    return bool(price and price <= price_limit(cfg) and price % Decimal('.01') == 0)


def comparisons(row,cfg,state,now,result):
    """Return fresh like-for-like references. Unknown postage is never free."""
    from .price_comparison import money_value
    from .holoskop import reference
    ctx = result['normal_price_context']
    portal = result.get('tcgcheck') or {}
    tcggo = result.get('tcggo') or {}
    price = Decimal(row['price'])
    refs = []
    def add(amount,label,at):
        value = money_value(amount)
        if value:
            refs.append((value,label,at))
    for k,label in [('msrp','UVP'),('retailer_msrp','UVP laut Händler')]:
        ref = ctx[k]
        if ref:
            at = datetime.fromisoformat(ref['verified_on']).replace(tzinfo=timezone.utc).timestamp()
            today = datetime.fromtimestamp(now,timezone.utc).date().isoformat()
            if 0 <= now-at < 31*86400 and ref.get('valid_until',today) >= today:
                add(ref['price_eur'],label,at)
    add(portal.get('uvp'),'UVP laut TCGCHECK',portal.get('at'))
    add(tcggo.get('msrp'),'EU-UVP laut TCGGO',tcggo.get('at'))
    uvps, refs = refs, []
    totals = []
    peer = result.get('next_shop')
    if peer:
        if peer['total']:
            totals.append((Decimal(peer['price']),'Vergleichsshop inkl. Versand',now))
        else:
            add(peer['price'],'Vergleichsshop',now)
    if row.get('availability_status')=='in_stock':
        add(portal.get('price'),'TCGCHECK',portal.get('at'))
        add(tcggo.get('eu_low') or tcggo.get('low'),'Cardmarket laut TCGGO',tcggo.get('at'))
        if cfg['price_comparison'].get('public_holoskop'):
            holo = reference(row,result['mapping'],state,now)
            if holo and holo.get('total'):
                # The cheapest article and cheapest delivered offer can be
                # from different sellers. Never infer postage from the gap.
                add(holo.get('price'),'Holoskop ohne Versand',holo['at'])
                totals.append((Decimal(holo['total']),'Holoskop inkl. Versand',holo['at']))
    total = None
    if result['shipping_verified'] and row.get('shipping_cost') is not None:
        total = price+Decimal(str(row['shipping_cost']))
    # Even without postage, an item alone can already exceed a delivered offer.
    blocked = None
    if result['lower_peer_price'] is not None or (refs and price > min(refs)[0]):
        blocked = 'cheaper_listing'
    elif totals and (total if total is not None else price) > min(totals)[0]:
        blocked = 'cheaper_delivered'
    return blocked, uvps, refs, totals, total


def benchmark(row,cfg,state,now,low=None,pending=None):
    """Compare item to item, delivered to delivered. Exclude generic CM LOW."""
    from .price_comparison import assess
    result = assess(row,cfg,state,now)
    blocked, uvps, refs, totals, total = comparisons(row,cfg,state,now,result)
    price = Decimal(row['price'])
    if blocked:
        return None
    if pending and (pending['kind']=='drop' or now-pending['at'] <= 86400):
        return pending
    if low and low.get('group') and low['group'] != row['retailer_group'] and price < Decimal(low['price']):
        return dict(kind='floor',label='Bisheriger Shopvergleich · max. 24 Std.',
                    base=low['price'],value=str(price),at=low['at'])
    if uvps and price > min(uvps)[0]:
        return None
    beaten = [min(group) for group in (uvps,refs) if group and price < min(group)[0]]
    if beaten:
        base,label,at = min(beaten)
        return dict(kind='comparison',label=label,base=str(base),value=str(price),at=at)
    if totals and total is not None:
        base,label,at = min(totals)
        if total < base:
            return dict(kind='comparison',label=label,base=str(base),value=str(total),at=at)


def previous_lows(products,now):
    """Freeze each exact variant's best last observation before updating any shop."""
    lows = {}
    for product in products.values():
        quote = product.get('confirmed_price')
        if not quote or not 0 < now-quote['at'] <= 86400:
            continue
        board,comparison,gtin,_ = quote['identity']
        if not board or not comparison:
            continue
        key = (board,comparison,gtin)
        if key not in lows or Decimal(quote['price']) < Decimal(lows[key]['price']):
            lows[key] = quote
    return lows


def recent_lows(products, now):
    """Pool only exact variants, including today's earlier observations."""
    from .deal_details import BERLIN
    today = datetime.fromtimestamp(now, BERLIN).date().toordinal()
    lows = {}
    for product in products.values():
        group = product.get('board_key')
        if not group:
            continue
        for day, amount in product.get('daily_lows', ()):
            if today - 30 <= day <= today:
                price = Decimal(amount)
                lows[group] = min(price, lows.get(group, price))
    return lows


def observe(row,cfg,state,now,prior,history=None):
    """A pending drop survives queue limits and failed delivery until revalidated."""
    if not (cfg.get('price_change_alerts') and cfg.get('_fast_lane') and
            cfg.get('price_comparison',{}).get('enabled') and eligible(row,cfg,state,now)):
        return None
    key = row['product_key']
    record = state['preorder_products'][key]
    identity = [record['board_key'], row['comparison_key'], row.get('gtin'),record['episode']]
    last = record.get('confirmed_price',{})
    horizon = 30*86400
    if last.get('identity') != identity or not 0 <= now-last.get('at',0) <= horizon:
        last = {}
    price = Decimal(row['price'])
    current = record['confirmed_price'] = dict(identity=identity,at=now,price=str(price),group=row['retailer_group'])
    for sent in (record.get('last_alert') or {},state.get('near_retail_discord_sent',{}).get(key,{})):
        if (sent.get('episode')==record['episode'] and sent.get('board_key',record['board_key'])==record['board_key']
                and price >= Decimal(sent['price']) and 0 <= now-sent['at'] <= horizon):
            return None
    if last and price < Decimal(last['price']):
        current['pending'] = dict(kind='drop',label='Zuletzt im selben Shop',base=last['price'],
                                  value=str(price),at=last['at'])
    elif last and price == Decimal(last['price']) and last.get('pending') and now-last['pending']['at'] <= horizon:
        current['pending'] = last['pending']
    pending = current.pop('pending',None)
    low = prior.get(tuple(identity[:3])) if not last else None
    signal = benchmark(row,cfg,state,now,low,pending)
    if signal and signal['kind'] in ('drop','floor'):
        # Freeze the earlier low before this scan writes its own prices.
        # Retries keep the original evidence, but must pass all live checks.
        if signal is not last.get('pending'):
            signal['new_low'] = price < (history or {}).get(record['board_key'], Decimal(signal['base']))
        current['pending'] = signal
    return signal


def sent_prices(state, now):
    """Deduplicate instant and daily messages across shops and stock episodes."""
    products = state.get('preorder_products', {})
    daily = state.get('near_retail_discord_sent', {})
    sent = {}
    for key, record in products.items():
        for receipt in (record.get('last_alert'), daily.get(key)):
            if not receipt or not 0 <= now - receipt['at'] <= 30*86400:
                continue
            group = receipt.get('board_key', record.get('board_key'))
            if not group:
                continue
            price = Decimal(str(receipt['price']))
            shipping = receipt.get('shipping_cost')
            total = price + Decimal(str(shipping)) if shipping is not None else Decimal('Infinity')
            old_price, old_total = sent.get(group, (price, total))
            sent[group] = min(price, old_price), min(total, old_total)
    return sent


def notifications(rows, cfg, state, now, skipped, *, daily=False):
    """Last check before queuing Discord messages, including informational drops."""
    from .deal_board import board, fingerprint
    from .price_comparison import assess, purchase_alert_block
    if not rows:
        return []
    strict = cfg.get('price_change_alerts') and cfg.get('price_comparison', {}).get('enabled')
    products = state.get('preorder_products', {})
    history = recent_lows(products, now) if strict else {}
    sent = sent_prices(state, now) if strict else {}
    selected = {}

    def reject(reason):
        name = 'PRICE_GUARD_' + reason.upper()
        skipped[name] = skipped.get(name, 0) + 1

    for index, row in enumerate(rows):
        if not strict or row.get('channel') == 'pickup':
            reason = None if daily else purchase_alert_block(row, cfg, state, now)
            if reason:
                reject(reason)
            else:
                selected[index] = (None, row)
            continue
        result = assess(row, cfg, state, now)
        reason = purchase_alert_block(row, cfg, state, now, result)
        if reason:
            reject(reason)
            continue
        group = fingerprint(row, result['mapping'])
        if not group:
            reject('unclear_variant')
            continue
        reason, uvps, _, _, total = comparisons(row, cfg, state, now, result)
        if reason:
            reject(reason)
            continue
        price = Decimal(row['price'])
        if group in sent:
            last, delivered = sent[group]
            if price >= last or (total if total is not None else price) >= delivered:
                reject('already_sent_lower_or_equal')
                continue
        if group in history and price > history[group]:
            reject('recent_lower_price')
            continue
        signal = row.get('price_alert') or {}
        if uvps and price > min(uvps)[0]:
            if signal.get('kind') not in ('drop', 'floor') or not signal.get('new_low'):
                reject('above_msrp_without_new_low')
                continue
            row['information_only'] = True
        if signal and row.get('pricing', {}).get('basis_kind') == 'price_update':
            row['information_only'] = True
        if board(row, result, state, now)['warning']:
            reject('red_rating')
            continue
        # The lowest article wins. Break ties with verified delivered prices.
        rank = (price, total if total is not None else Decimal('Infinity'))
        if group in selected:
            reject('same_variant_in_batch')
            if selected[group][0] <= rank:
                continue
        selected[group] = (rank, row)
    return [row for _, row in selected.values()]
