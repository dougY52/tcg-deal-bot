"""Price information for a confirmed checkout. Never a source of purchase ratings."""
from datetime import datetime, timezone
from decimal import Decimal
import re

MARKET_WINDOW = 24 * 60 * 60
REPEAT_WINDOW = 30 * MARKET_WINDOW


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


def benchmark(row,cfg,state,now,low=None,pending=None,observation=None):
    """Compare item to item, delivered to delivered. Exclude generic CM LOW."""
    from .price_comparison import assess
    result = assess(row,cfg,state,now)
    blocked, uvps, refs, totals, total = comparisons(row,cfg,state,now,result)
    price = Decimal(row['price'])
    # Save the lower market reference even on rejected offers. Otherwise a
    # portal price of €80 and a shop at €90 could become a false €90 → €85.
    # Peers have their own checkout observations. No total is an item price.
    portals = [ref for ref in refs if ref[1] != 'Vergleichsshop']
    if observation is not None and portals:
        amount, source, stamp = min(portals)
        if amount < price and stamp and 0 <= now-stamp <= MARKET_WINDOW:
            observation['portal_low'] = dict(price=str(amount),group=source,at=stamp,source=source)
    if observation is not None and total is not None:
        observation['total'] = str(total)
    if blocked:
        return None
    if low:
        # Never benchmark a shop against its own higher price if another
        # seller already had a better price for the exact same product.
        if price > Decimal(low['price']):
            return None
        if low.get('total') and (total or price) > Decimal(low['total']):
            return None
    if pending and 0 <= now-pending['at'] <= MARKET_WINDOW and pending.get('market_drop'):
        return pending
    if low and price < Decimal(low['price']):
        if low.get('total') and total is not None and total >= Decimal(low['total']):
            return None
        same = low.get('group') == row['retailer_group']
        label = 'Bisheriger Bestpreis · ' + low.get('source','Shopvergleich') + ' · max. 24 Std.'
        return dict(kind='drop' if same else 'floor',label=label,
                    base=low['price'],value=str(price),at=low['at'],market_drop=True)
    if uvps and price > min(uvps)[0]:
        return None
    # A single expensive shop alone is no market reference.
    beaten = [min(group) for group in (uvps,portals) if group and price < min(group)[0]]
    if beaten:
        base,label,at = min(beaten)
        return dict(kind='comparison',label=label,base=str(base),value=str(price),at=at)
    totals = [ref for ref in totals if ref[1] != 'Vergleichsshop inkl. Versand']
    if totals and total is not None:
        base,label,at = min(totals)
        if total < base:
            return dict(kind='comparison',label=label,base=str(base),value=str(total),at=at)


def previous_lows(products, now, *, include_current=False):
    """Best checked price per commercial unit across sellers in the last 24h."""
    lows = {}
    totals = {}
    for key, product in products.items():
        quote = product.get('confirmed_price')
        if not quote or not 0 <= now-quote['at'] <= MARKET_WINDOW:
            continue
        if quote['at'] == now and not include_current:
            continue
        board, comparison, _, episode = quote['identity']
        if (not board or not comparison or product.get('board_key', board) != board
                or product.get('episode', episode) != episode
                or product.get('status', 'in_stock') not in ('in_stock','preorder')):
            continue
        # A temporary price hike must not reset the benchmark. Carry the
        # original timestamp; a higher observation cannot extend its life.
        for value in (quote, quote.get('earlier_low'), quote.get('portal_low')):
            if not value or not 0 <= now - value['at'] <= MARKET_WINDOW:
                continue
            if value.get('total'):
                amount = Decimal(value['total'])
                totals[board] = min(totals.get(board, amount), amount)
            best = lows.get(board)
            if (not best or Decimal(value['price']) < Decimal(best['price']) or
                    (Decimal(value['price']) == Decimal(best['price']) and value['at'] > best['at'])):
                lows[board] = dict(value, product_key=key)
    # Cheapest item and cheapest delivered offer may be different shops.
    # Never infer a particular merchant's postage by subtracting them.
    for group, amount in totals.items():
        lows[group]['total'] = str(amount)
    return lows


def observe(row,cfg,state,now,prior):
    """Freeze the market before updating any shops; retry only revalidated drops."""
    if not (cfg.get('price_change_alerts') and cfg.get('_fast_lane') and
            cfg.get('price_comparison',{}).get('enabled') and eligible(row,cfg,state,now)):
        return None
    key = row['product_key']
    record = state['preorder_products'][key]
    identity = [record['board_key'], row['comparison_key'], row.get('gtin'),record['episode']]
    last = record.get('confirmed_price',{})
    low = prior.get(record['board_key'])
    if last.get('identity') != identity or not 0 <= now-last.get('at',0) <= MARKET_WINDOW:
        if low and low.get('product_key') == key:
            low = None
        last = {}
    price = Decimal(row['price'])
    current = record['confirmed_price'] = dict(identity=identity,at=now,price=str(price),group=row['retailer_group'])
    if last:
        for old in (last.get('earlier_low'), last):
            if old and 0 <= now-old['at'] <= MARKET_WINDOW and price > Decimal(old['price']):
                current['earlier_low'] = {k:old[k] for k in ('price','at','group','total') if k in old}
                break
    pending = last.get('pending') if last and price == Decimal(last['price']) else None
    signal = benchmark(row,cfg,state,now,low,pending,current)
    if signal and signal.get('market_drop'):
        current['pending'] = signal
    return signal


def sent_prices(state, now, max_age=REPEAT_WINDOW):
    """Deduplicate instant and daily messages across shops and stock episodes."""
    products = state.get('preorder_products', {})
    daily = state.get('near_retail_discord_sent', {})
    sent = {}
    for key, record in products.items():
        for receipt in (record.get('last_alert'), daily.get(key)):
            if not receipt or not 0 <= now - receipt['at'] <= max_age:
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
    market = previous_lows(products, now, include_current=True) if strict else {}
    receipts = {}
    selected = {}

    def reject(reason, duplicate=None):
        name = 'PRICE_GUARD_' + reason.upper()
        skipped[name] = skipped.get(name, 0) + 1
        # A duplicate is not a failed delivery. Otherwise an unchanged
        # price can be retried as soon as the older receipt expires.
        if duplicate and duplicate.get('price_alert'):
            quote = products.get(duplicate.get('product_key'), {}).get('confirmed_price', {})
            if quote.get('pending') == duplicate['price_alert']:
                quote.pop('pending')

    for index, row in enumerate(rows):
        if not strict or row.get('channel') == 'pickup':
            reason = None if daily else purchase_alert_block(row, cfg, state, now)
            if reason:
                reject(reason)
            else:
                selected[index] = (None, row)
            continue
        result = assess(row, cfg, state, now)
        signal = row.get('price_alert') or {}
        drop = bool(signal.get('market_drop') and signal.get('kind') in ('drop','floor')
                    and 0 <= now-signal['at'] <= MARKET_WINDOW
                    and Decimal(row['price']) == Decimal(signal['value']) < Decimal(signal['base']))
        purchase_reason = purchase_alert_block(row, cfg, state, now, result)
        # Retail and resale limits affect the purchase verdict, not whether
        # a true cross-shop price movement is useful as neutral information.
        if purchase_reason and not (drop and purchase_reason in (
                'retail_cap_exceeded', 'retail_premium_not_confirmed', 'investment_thin')):
            reject(purchase_reason)
            continue
        group = fingerprint(row, result['mapping'])
        if not group:
            reject('unclear_variant')
            continue
        reason, uvps, refs, totals, total = comparisons(row, cfg, state, now, result)
        if reason:
            reject(reason)
            continue
        price = Decimal(row['price'])
        # A previous promotion weeks ago is not today's market. Retain the
        # longer duplicate check for ordinary restocks and comparisons.
        window = MARKET_WINDOW if drop else REPEAT_WINDOW
        if window not in receipts:
            receipts[window] = sent_prices(state, now, window)
        sent = receipts[window]
        if group in sent:
            last, delivered = sent[group]
            if price >= last or (total if total is not None else price) >= delivered:
                reject('already_sent_lower_or_equal', row)
                continue
        if group in market and (price > Decimal(market[group]['price']) or
                (total or price) > Decimal(market[group].get('total', 'Infinity'))):
            reject('recent_lower_price', row)
            continue
        cm = result.get('cardmarket')
        if cm and (total or price) >= Decimal(cm['trend']):
            reject('cm_above')
            continue
        above = uvps and price > min(uvps)[0]
        if above and not drop:
            reject('above_msrp_without_market_drop')
            continue
        if above and signal.get('kind') == 'drop' and not (refs or totals or cm):
            reject('no_independent_market_reference')
            continue
        if drop and (above or purchase_reason or result['code'] == 'above_retail'):
            row['market_info'] = 'über UVP' if above else 'Preisinfo'
        if row.get('market_info') or (signal and row.get('pricing', {}).get('basis_kind') == 'price_update'):
            row['information_only'] = True
        card = board(row, result, state, now)
        if drop and card.get('historical_warning'):
            row['market_info'] = 'über dem 30-Tage-Tief'
            row['information_only'] = True
        elif card['warning']:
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
