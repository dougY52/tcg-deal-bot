"""Bounded live watch ahead of rotating catalog discovery; no catalog-only alerts."""
import copy
from decimal import Decimal
import re
import time
from urllib.parse import urlsplit, parse_qs
from .price_alerts import price_limit
from . import preorders
from .scanning import collect
from .rules import excluded_offer, language
from .product_types import product_kind


def pokemon_focus(offer):
    """German retail formats with a dedicated share of live checks."""
    title = offer.get('title', '') + ' ' + (offer.get('variant') or '')
    if not re.search(r'pok[eé]mon', title, re.I):
        return None
    kind = product_kind(title)
    if kind == 'collection' and re.search(r'premium|\bupc\b|\bu\.p\.c\b', title, re.I):
        kind = 'premium'
    if kind not in ('display', 'bundle', 'premium'):
        return None
    if language({'title': title, 'variant': '', 'description': offer.get('description') or ''}) == 'DE':
        return kind


def focus_rotation(bucket, quota, spread):
    # Interleave the least recently checked listings from distinct sellers.
    groups = {'display': [], 'bundle': [], 'premium': []}
    for record in spread(sorted(bucket, key=lambda r: (r.get('checked_at', 0), r['offer']['key']))):
        group = pokemon_focus(record['offer'])
        if group and len(groups[group]) < quota:
            groups[group].append(record)
            if all(len(rows) == quota for rows in groups.values()):
                break
    return [rows[i] for i in range(quota) for rows in groups.values() if i < len(rows)]


def priority(o):
    text = o.get('title', '')
    if re.search(r'\bFB[ -]?\d{1,3}\b', text, re.I):
        return 0
    if preorders.candidate(o):
        return 1
    if re.search(r'pok[eé]mon', text, re.I):
        return 2
    if re.search(r'one.?piece', text, re.I):
        return 3
    if re.search(r'naruto', text, re.I):
        return 4
    return 5


def remember(rows, cfg, state, now):
    table = state.setdefault('fast_targets', {})
    detail_sources = {'mueller','mediamarkt','saturn'} | {s['id'] for s in cfg['shops'] if s.get('live_language_discovery')}
    # A full store sweep can contain thousands of variants. Index seller aliases
    # once per batch instead of scanning the entire accumulated watch per row.
    variants = {}
    def variant_key(o):
        return o['shop'], str(o['variant_id'])
    for k, rec in table.items():
        variants.setdefault(variant_key(rec['offer']), []).append(k)
    for o in rows:
        if excluded_offer(o,cfg):
            continue
        obj, reason = preorders.identity(o, cfg)
        # Retail catalog hints may omit language. Only a supported detail validator
        # can promote these hints; unknown language never becomes an alert.
        detail_hint = o['shop'] in detail_sources and reason == 'WRONG_LANGUAGE'
        if detail_hint:
            detail_hint = (language(o) == 'UNKNOWN' and product_kind(o.get('title','')) in ('display','etb','bundle','box','collection','tin','mini_tin','blister','tin_display') and
                           not re.search(r'funko|blindbox|ichiban|history.box|logo.display|sleeves?|acryl|repack|mystery', o.get('title',''), re.I))
        if obj or detail_hint:
            if o.get('discovery_only') and o.get('product_id') and any(
                r['offer']['shop']==o['shop'] and r['offer'].get('product_id')==o['product_id'] and
                not r['offer'].get('discovery_only') and (not o.get('seller_id') or r['offer'].get('seller_id')==o['seller_id'])
                for r in table.values()):continue
            if o.get('product_id') and not o.get('discovery_only'):
                for k,r in list(table.items()):
                    old=r['offer']
                    if old['shop']==o['shop'] and old.get('discovery_only') and old.get('product_id')==o['product_id'] and (not old.get('seller_id') or old.get('seller_id')==o.get('seller_id')):del table[k]
            # Parser keys can change; a seller's concrete variant is still one target.
            keys = variants.setdefault(variant_key(o), [])
            aliases = [k for k in keys if k in table and (r := table[k]) and
                       variant_key(r['offer']) == variant_key(o) and
                       (r['offer'].get('seller') == o.get('seller') or (o.get('seller_id') and r['offer'].get('seller_id')==o.get('seller_id')))]
            alias = aliases[0] if aliases else o['key']
            for duplicate in aliases[1:]:
                del table[duplicate]
            o = dict(o, key=alias)
            if alias not in keys:
                keys.append(alias)
            old = table.get(o['key'], {})
            prev = old.get('offer', {})
            if (not o.get('live_validated') and o.get('available') is True and
                    (not prev.get('available') or Decimal(str(o['price'])) < Decimal(str(prev['price'])))):
                old['signal_at'] = now
            if old.get('offer') and any(old['offer'].get(k) != o.get(k)
                    for k in ('price','available','title','variant','handle','url')):
                old = {k:v for k,v in old.items() if k not in ('retry_after','failed_checks')}
            table[o['key']] = dict(old, offer=o, discovered_at=now)


def bootstrap(cfg, state, now):
    """Old URLs are discovery hints only. Every field is rebuilt by live()."""
    if state.get('fast_bootstrapped'):
        return
    remember([r['offer'] for r in state.get('preorder_tracking', {}).values()], cfg, state, now)
    shops = {urlsplit(s['base_url']).netloc: s for s in cfg['shops'] if s.get('enabled', True)}
    for h in state.get('market_history', {}).values():
        u = urlsplit(h.get('url', ''))
        shop = shops.get(u.netloc)
        vid = parse_qs(u.query).get('variant', [''])[0]
        if not shop or shop['adapter'] != 'shopify' or not vid.isdigit() or '/products/' not in u.path:
            continue
        handle = u.path.split('/products/')[-1]
        o = dict(shop=shop['id'], shop_name=shop['name'], seller=shop['name'], seller_verified=True,
                 key=shop['id']+':'+vid, handle=handle, variant_id=vid, title=handle.replace('-', ' '),
                 variant='', description='', price=h['price'], currency=shop['currency'], available=h['available'], url=h['url'])
        remember([o], cfg, state, now)
    for ref in cfg.get('references', []):
        for binding in ref.get('bindings', []):
            shop = next((s for s in shops.values() if s['id'] == binding['shop']), None)
            if not shop:
                continue
            handle, vid = binding['handle'], str(binding['variant_id'])
            label = urlsplit(binding['url']).path.rstrip('/').split('/')[-1] if binding.get('url') else handle
            o = dict(shop=shop['id'], shop_name=shop['name'], seller=shop['name'], seller_verified=True,
                     key=shop['id']+':'+vid, handle=handle, variant_id=vid, title=label.replace('-', ' ')+' '+ref['language'],
                     variant='', description='', price=ref['retail_eur'], currency=shop['currency'], available=False,
                     url=binding.get('url') or shop['base_url']+'/products/'+handle+'?variant='+vid)
            if o['key'] not in state.get('fast_targets', {}):
                remember([o], cfg, state, now)
    state['fast_bootstrapped'] = True


def select(cfg, state, now=None):
    now=time.time() if now is None else now
    shops = {s['id']: s for s in cfg['shops'] if s.get('enabled', True)}
    buckets = [[] for _ in range(6)]
    for record in state.get('fast_targets', {}).values():
        o = record['offer']
        from .product_types import NON_SEALED
        if re.search(NON_SEALED,o['title']+' '+o.get('variant',''),re.I):continue
        if now < record.get('retry_after',0):continue
        shop=shops.get(o['shop'],{})
        if cfg.get('_fresh_lane') and shop.get('adapter') == 'duo':continue
        interval=shop.get('min_live_interval_seconds',0)
        if interval and now-state.get('retailer_live_checks',{}).get(o['shop'],0)<interval:continue
        if o['shop'] in shops and not excluded_offer(o,cfg):
            buckets[priority(o)].append(record)
    # Reserve checks for each franchise; oldest observation rotates all known sets.
    quotas = cfg['fast_watch'].get('quotas', [12, 8, 8, 8, 6, 4])
    selected = []
    for group, (bucket, quota) in enumerate(zip(buckets, quotas)):
        bucket.sort(key=lambda r: (r.get('checked_at', 0), r['offer']['key']))
        # Reserve background checks for closed windows, but do not spend the
        # entire quota rechecking thousands of unchanged unavailable products.
        def spread(rows):
            hosts = {}
            for record in rows:
                host = urlsplit(shops[record['offer']['shop']]['base_url']).netloc
                hosts.setdefault(host, []).append(record)
            return [row for index in range(max((len(v) for v in hosts.values()), default=0))
                    for values in hosts.values() for row in values[index:index+1]]
        active = spread([r for r in bucket if r['offer'].get('available') is True
                         and Decimal(str(r['offer']['price'])) <= price_limit(cfg)])
        background = spread([r for r in bucket if r not in active])
        head = active[:max(1, quota * 2 // 3)] + background[:max(1, quota // 3)]
        bucket = head + [r for r in spread(bucket) if r not in head]
        if group != 0:
            local=spread([r for r in bucket if shops[r['offer']['shop']].get('fast_priority')])[:3]
            bucket=local+[r for r in bucket if r not in local]
        if group in (1, 2, 3, 5) and cfg['fast_watch'].get('prioritize_changes') and quota >= 4:
            # Keep some of the oldest box/collection listings in every rotation,
            # including closed preorders and possible restocks.
            boxes = [r for r in bucket if re.search(
                r'premium|\bupc\b|kollektion|collection|anniversary|sammlerkoffer|collector.s? chest',
                r['offer']['title'],re.I)]
            boxes = spread(sorted(boxes,key=lambda r:r.get('checked_at',0)))[:max(1,quota//5)]
            bucket = boxes + [r for r in bucket if r not in boxes]
        if group in (1, 2) and quota >= 12 and cfg['fast_watch'].get('prioritize_changes'):
            focus = focus_rotation(bucket, quota // 12, spread)
            keys = {r['offer']['key'] for r in focus}
            bucket = focus + [r for r in bucket if r['offer']['key'] not in keys]
        if group == 0:
            hot = []
            for code in cfg['fast_watch'].get('release_sets', ['FB11']):
                pattern = r'\bFB[ -]?' + re.escape(code[2:]) + r'\b'
                hot.extend(r for r in spread([r for r in bucket if re.search(
                    pattern, r['offer']['title'], re.I)])[:4] if r not in hot)
            bucket = hot + [r for r in bucket if r not in hot]
        if cfg['fast_watch'].get('prioritize_changes') and quota >= 2:
            signals = [r for r in bucket if r.get('signal_at', 0) > r.get('checked_at', 0)
                       and 0 <= now-r['signal_at'] <= 3600 and r['offer'].get('available')
                       and 0 < Decimal(str(r['offer']['price'])) <= price_limit(cfg)]
            # Reserve room for ordinary rotation even on a large initial import.
            front = spread(sorted(signals, key=lambda r: -r['signal_at']))[:quota//2]
            bucket = front + [r for r in bucket if r not in front]
        selected.extend(r['offer'] for r in bucket[:quota])
    counts={};bounded=[]
    for o in selected:
        sid=o['shop'];limit=shops[sid].get('max_live_checks_per_run',len(selected))
        if counts.get(sid,0)<limit:bounded.append(o);counts[sid]=counts.get(sid,0)+1
    return bounded


def record_fetch(state, results, now):
    """Back off broken URLs only. Sold-out, waitlist and resource limits stay in rotation."""
    for key, (row, error) in results.items():
        record = state.get('fast_targets',{}).get(key)
        if record is None:
            continue
        if row is not None:
            record.pop('retry_after',None)
            record.pop('failed_checks',None)
        elif error in ('LIVE_CHECK_FAILED_HTTP_404','LIVE_CHECK_FAILED_HTTP_410',
                       'LIVE_CHECK_FAILED_Unsafe_or_repeated_redirect'):
            failures = min(record.get('failed_checks',0)+1,4)
            record.update(failed_checks=failures, retry_after=now+min(7200,900*2**(failures-1)))


class ProductCache:
    """Share fresh product JSON within one shop batch; never cache cart HTML."""
    def __init__(self, client):
        self.client = client
        self.products = {}

    def __getattr__(self, name):
        return getattr(self.client, name)

    def get(self, url):
        if '/products/' not in url or '.js?' not in url:
            return self.client.get(url)
        if url not in self.products:
            self.products[url] = self.client.get(url)
        return copy.deepcopy(self.products[url])

    def text(self, url):
        p = urlsplit(url)
        # A fresh, shared public inventory script per shop batch; product pages
        # themselves are always fetched again. No sessions or cart HTML cached.
        if (p.netloc == 'yonkaiberlin.de' and p.path == '/' and
                re.fullmatch(r'yk_ykp=[a-f0-9]{6,64}&_preorder_check=\d+', p.query)):
            key = ('yonkai_inventory', url)
            if key not in self.products:
                self.products[key] = self.client.text(url)
            return self.products[key]
        return self.client.text(url)


def fetch_live(selected, cfg, client, now):
    """FB phase first; parallel hosts, serial variants per host, isolated budgets."""
    shops = {s['id']: s for s in cfg['shops'] if s.get('enabled', True)}
    result = {}
    original = getattr(client, 'deadline', None)
    end = time.monotonic() + cfg['fast_watch']['live_seconds']
    try:
        for group in range(6):
            phase_seconds = (45, 25, 25, 20, 15, 10)[group] * min(1, cfg['fast_watch']['live_seconds'] / 140)
            # Borrow the unused Naruto slot for larger Pokemon inventories.
            # The overall deadline stays unchanged, and FB is still checked first.
            if group == 2 and not any(priority(o) == 4 for o in selected):
                phase_seconds += 15 * min(1, cfg['fast_watch']['live_seconds'] / 140)
            phase_end = min(end, time.monotonic() + phase_seconds)
            if original is not None:
                phase_end = min(phase_end, original)
                client.deadline = phase_end
            batches = {}
            for o in selected:
                if priority(o) == group:
                    batches.setdefault(o['shop'], []).append(o)
            work = [dict(shops[sid], adapter='mms' if shops[sid]['adapter'] == 'mms' else 'fast_live', _targets=rows) for sid, rows in batches.items()]
            def fetch(shop, transport):
                rows = []
                if transport is not client and hasattr(transport, 'deadline'):
                    transport.deadline = min(transport.deadline, time.monotonic() + (35 if shop.get('stock_watch_each_run') else 20))
                transport = ProductCache(transport)
                for o in shop['_targets']:
                    deadline = getattr(transport, 'deadline', phase_end)
                    # A two-request Shopify check needs at least one host delay.
                    reserve = getattr(transport, 'delay', 0) if shops[o['shop']]['adapter']=='shopify' else 0
                    if time.monotonic() + reserve >= deadline:
                        break
                    try:
                        row, error = preorders.live(o, shops[o['shop']], transport, now)
                    except Exception as exc:
                        from .http import FetchError
                        detail = str(exc).replace(' ', '_') if isinstance(exc, FetchError) else type(exc).__name__
                        row, error = None, 'LIVE_CHECK_FAILED_'+detail
                    rows.append({'key': o['key'], 'row': row, 'error': error})
                return rows, []
            # Start long queues early. A browser shop uses the parent client
            # and must not shorten the other hosts' deadlines.
            work.sort(key=lambda s: -len(s['_targets']))
            source_seconds = 35 if any(s.get('stock_watch_each_run') for s in work) else 20
            for shop, rows, _, error, _ in collect(work, client, {'fast_live': fetch, 'mms': fetch}, cfg['fast_watch'].get('live_workers', 4), source_seconds):
                for record in rows:
                    result[record['key']] = (record['row'], record['error'])
    finally:
        if original is not None:
            client.deadline = original
    return result


def payload(o):
    msg = preorders.payload(o)
    if o.get('channel')=='pickup':return msg
    embed = msg['embeds'][0]
    if not o.get('preorder_status'):
        if o.get('episode', 0) > 0:
            embed['title'] = '🔥 DRAGON BALL RESTOCK' if o['franchise'] == 'Dragon Ball' else '🔥 RETAIL / RESTOCK'
        else:
            embed['title'] = '💶 DRAGON BALL ANGEBOT' if o['franchise'] == 'Dragon Ball' else '💶 RETAIL-ANGEBOT'
        embed['description'] = embed['description'].replace('Direkt vorbestellbar', 'Laut Live-Prüfung direkt bestellbar')
    if o['pricing']['strong']:
        embed['title'] = '🔥🔥 BESTPREIS ALERT · ' + ('PREORDER' if o.get('preorder_status') else 'RESTOCK' if o.get('episode', 0) else 'ANGEBOT')
    if o.get('shipping_cost') is not None:
        from decimal import Decimal
        embed['description'] += '\n💰 Gesamt: ' + str(Decimal(o['price']) + Decimal(o['shipping_cost'])) + ' €'
    return msg


def coverage(cfg, state, selected, results):
    """Account for each eligible target; a selected/failed request is not validation."""
    shops = {s['id'] for s in cfg['shops'] if s.get('enabled', True)}
    targets = {k:r for k,r in state.get('fast_targets', {}).items()
               if r['offer']['shop'] in shops and not excluded_offer(r['offer'],cfg)}
    attempted = set(targets) & set(results)
    confirmed = {k for k in attempted if results[k][0] and results[k][0].get('live_validated') is True}
    failed = {k for k in attempted if results[k][0] is None}
    by_shop = {}
    by_format = {}
    for key, record in targets.items():
        offer = record['offer']
        for table, label in ((by_shop, offer['shop']), (by_format, pokemon_focus(offer))):
            if label:
                counts = table.setdefault(label, {'eligible':0, 'attempted':0, 'confirmed':0})
                counts['eligible'] += 1
                counts['attempted'] += key in attempted
                counts['confirmed'] += key in confirmed
    return {'eligible':len(targets), 'selected':len(selected), 'attempted':len(attempted),
            'not_attempted':len(targets)-len(attempted), 'failed':len(failed),
            'confirmed':len(confirmed), 'unconfirmed':len(targets)-len(confirmed),
            'all_attempted':len(attempted)==len(targets),
            'all_confirmed':len(confirmed)==len(targets), 'by_shop':by_shop,
            'pokemon_de':by_format}


def deferred(lane, key):
    error = lane.get('_fast_preloaded', {}).get(key, (None, None))[1]
    return bool(error and error.endswith('_budget_exhausted'))


def quick_catalogs(cfg, state, now, full):
    """One public first page from additional shops. Never move deep-scan cursors."""
    limit = min(16, max(0, cfg['fast_watch'].get('quick_catalog_shops', 0)))
    busy = {urlsplit(s['base_url']).netloc for s in full}
    seen = state.get('quick_catalog_checks', {})
    last = state.get('fast_catalog_checks', {})
    def checked(s):
        return max(seen.get(s['id'], 0), last.get(s['id'], 0))
    jobs = []
    for shop in sorted(cfg['shops'], key=lambda s: (not s.get('priority_collection'), checked(s))):
        if len(jobs) >= limit:
            break
        host = urlsplit(shop['base_url']).netloc
        if (not shop.get('enabled', True) or shop.get('adapter') != 'shopify'
                or shop.get('stock_watch_each_run') or shop.get('international')
                or shop.get('marketplace') or host in busy or shop.get('catalog_interval_seconds')
                or shop.get('min_live_interval_seconds') or now-checked(shop) < 600):
            continue
        busy.add(host)
        focus = shop.get('priority_collection')
        jobs.append(dict(shop, _quick_catalog=True, max_pages=1, watch_handles=[],
                         rotate_collections=bool(focus), catalog_collections=[focus] if focus else [],
                         _catalog_pages={}))
    return jobs


def run(cfg, state, client, adapters, send=None, checkpoint=None, now=None):
    now = time.time() if now is None else now
    settings = cfg['fast_watch']
    # Preserve the manual box-only scanner. Live identity, price research and
    # daily comparisons all run with the expanded sealed-product policy.
    if settings.get('allowed_product_types'):
        cfg = dict(cfg, market=dict(cfg.get('market',{}), allowed_product_types=settings['allowed_product_types']))
    cfg['_researched_retail'] = state.get('retail_research', {}).get('references', {})
    report = dict(shops=[], errors=[], warnings=[], skipped={}, candidates=[], alerts=[], sent=0,
                  dry_run=send is None, unavailable_sources=cfg.get('unavailable_sources', []), pending_alerts=0)
    if now - state.get('fast_last_run', 0) < settings.get('min_run_gap_seconds', 240):
        report['fast_watch'] = {'skipped_recent_run': True,
                                'targets': len(state.get('fast_targets', {})),
                                'last_run': state['fast_last_run'],
                                'retry_after_seconds': max(0, int(settings.get('min_run_gap_seconds', 240) - (now-state['fast_last_run'])))}
        return report
    previous_run = state.get('fast_last_run')
    if previous_run and now - previous_run > 900:
        report['warnings'].append(f'SCHEDULER_GAP: {(now-previous_run)/60:.0f} Minuten seit letztem Scan; externen Zeitgeber prüfen.')
    from .price_comparison import reference_health
    report['reference_health'] = reference_health(cfg,now,report['warnings'])
    from . import drop_watch
    drops = drop_watch.run(cfg, state, client, now, send, checkpoint)
    report['drop_watch'] = drops
    report['alerts'].extend(drops['alerts'])
    report['sent'] += drops['sent']
    report['errors'].extend(drops['errors'])
    from . import community_watch
    community = community_watch.run(cfg, state, client, now, send, checkpoint)
    report['community_watch'] = community
    report['alerts'].extend(community['alerts'])
    report['sent'] += community['sent']
    report['errors'].extend(community['errors'])
    bootstrap(cfg, state, now)
    from . import stock_watch
    stock_rows, stock_report = stock_watch.scan(cfg, state, client, adapters, now)
    report['stock_watch'] = stock_report
    for item in stock_report:
        if not item['complete']:
            report['warnings'].append('STOCK_SCAN_INCOMPLETE: ' + item['shop'])
        if item['error']:
            report['errors'].append(item['shop'] + ': ' + item['error'])
    required = stock_watch.live_targets(stock_rows, cfg, state)
    remember(stock_rows, cfg, state, now)
    # Reserve these checks outside the rotating franchise quotas. FB remains
    # first; positive inventory and observed closures precede older background URLs.
    selected_by_key = {o['key']: o for o in required + select(cfg, state, now)}
    selected = sorted(selected_by_key.values(), key=priority)
    for o in selected:state.setdefault('retailer_live_checks',{})[o['shop']]=now
    live_cfg = copy.deepcopy(cfg)
    live_cfg['_fast_lane'] = True
    live_cfg['_fast_keys'] = [o['key'] for o in selected]
    live_cfg['_fast_groups'] = {o['key']: priority(o) for o in selected}
    live_cfg['preorder_watch'].update(max_live_checks=len(selected), validation_seconds=settings['live_seconds'])
    from . import holoskop, tcggo
    if cfg.get('price_comparison',{}).get('tcggo'):
        report['tcggo'] = tcggo.coverage(state, now, cfg.get('disabled_franchises',[]))
    live_cfg['_fast_preloaded'], report['holoskop'] = holoskop.alongside(
        cfg, state, client, now, lambda: fetch_live(selected, cfg, client, now))
    for item in stock_report:
        keys = {o['key'] for o in required if o['shop'] == item['shop']}
        item['live_required'] = len(keys)
        item['live_attempted'] = len(keys & live_cfg['_fast_preloaded'].keys())
        item['live_confirmed'] = sum(bool(live_cfg['_fast_preloaded'][key][0] and
                                         live_cfg['_fast_preloaded'][key][0].get('live_validated'))
                                     for key in keys & live_cfg['_fast_preloaded'].keys())
        item['live_deferred'] = len(keys - live_cfg['_fast_preloaded'].keys())
        if item['live_deferred']:
            report['warnings'].append('STOCK_LIVE_DEFERRED: ' + item['shop'])
    record_fetch(state,live_cfg['_fast_preloaded'],now)
    # Price qualification itself now needs the current official CM snapshot.
    # The daily downloader still caches and backs off; stock checks stay first.
    from .cardmarket import refresh
    report['cardmarket'] = refresh(cfg, state, client, now)
    cfg = dict(cfg, _scan_indexes={})
    live_cfg['_scan_indexes'] = cfg['_scan_indexes']
    from . import tcgcheck
    report['tcgcheck'] = tcgcheck.refresh(cfg, state, client, now)
    _, deals, audit = preorders.scan(selected, live_cfg, state, client, now)
    report['preorder_watch'] = audit
    remember(live_cfg.get('_fast_observed', []), cfg, state, now)
    report['candidates'].extend(audit['candidates'])
    for item in audit['candidates']:
        report['skipped'][item['reason'].replace('REJECTED - ', 'REJECTED_')] = report['skipped'].get(item['reason'].replace('REJECTED - ', 'REJECTED_'), 0) + 1
    # Only actually attempted targets move to the back of the rotation.
    for key in live_cfg.get('_fast_attempted', []):
        if key in state['fast_targets'] and not deferred(live_cfg, key):
            state['fast_targets'][key]['checked_at'] = now
    report['fast_watch'] = {'targets': len(state.get('fast_targets', {})), 'selected': len(selected), 'checked': audit['checked']}
    delivery_failed = bool(drops['errors'])
    def deliver(found, lane_audit):
        nonlocal delivery_failed
        # Guard actual Discord delivery, not only the wording of its embed.
        # A blocked deal is never recorded as sent; a later better price can alert.
        from .price_comparison import purchase_alert_block
        actionable = []
        for deal in found:
            blocked = purchase_alert_block(deal, cfg, state, now)
            if deal.get('price_alert') and blocked not in ('condition_or_deposit','ambiguous_upc'):
                if blocked or deal['pricing']['basis_kind']=='price_update':
                    deal['information_only'] = True
                actionable.append(deal)
            elif blocked:
                reason = 'PRICE_GUARD_' + blocked.upper()
                report['skipped'][reason] = report['skipped'].get(reason, 0) + 1
            else:
                actionable.append(deal)
        limit = cfg.get('max_alerts_per_run') or 1000
        remaining = max(0, limit - len(report['alerts']))
        report['pending_alerts'] += max(0, len(actionable) - remaining)
        for deal in sorted(actionable, key=lambda o: (priority(o), -o['priority_score']))[:remaining]:
            if delivery_failed:
                break
            from .price_comparison import decorate
            message = decorate(payload(deal), deal, cfg, state, now)
            reason = 'preorder_live' if deal['preorder_status'] else 'retail_restock'
            if deal.get('price_alert'):
                reason = 'price_' + deal['price_alert']['kind']
            report['alerts'].append({'key': deal['key'], 'reason': reason, 'payload': message})
            if send:
                try:
                    message_id = send(message)
                except Exception as exc:
                    report['errors'].append('Discord: '+type(exc).__name__)
                    delivery_failed = True
                    break
                preorders.delivered(state, deal, now, message_id)
                report['sent'] += 1
                lane_audit['sent'] += 1
                if checkpoint:
                    checkpoint(state)
    deliver(deals, audit)
    state['fast_last_run'] = now
    if checkpoint:
        checkpoint(state)
    # Slow work follows delivery, has its own bounded budget, and never posts snippets.
    before_catalog = {k: (r['offer'].get('price'), r['offer'].get('available'), r['offer'].get('title')) for k, r in state.get('fast_targets', {}).items()}
    from .cardpal_discovery import discover as cardpal_discover
    cardpal_rows, report['cardpal_discovery'] = cardpal_discover(cfg, state, client, now)
    remember(cardpal_rows, cfg, state, now)
    catalog_state = state.setdefault('fast_catalog_checks', {})
    for item in stock_report:
        if item['complete'] and item['scope'] == ['full_product_catalog']:
            catalog_state[item['shop']] = now
    due = [s for s in cfg['shops'] if s.get('enabled', True) and
           now-catalog_state.get(s['id'], 0) >= s.get('catalog_interval_seconds',settings['catalog_interval_seconds'])]
    due.sort(key=lambda s: catalog_state.get(s['id'], 0))
    quick = quick_catalogs(cfg, state, now, due[:settings['catalog_shops_per_run']])
    cursors = state.setdefault('fast_catalog_cursors', {})
    due = [dict(s, _catalog_pages=dict(cursors.get(s['id'], {}))) for s in due[:settings['catalog_shops_per_run']]]
    original = getattr(client, 'deadline', None)
    if original is not None:
        client.deadline = time.monotonic() + settings['catalog_seconds']
    try:
        for shop, rows, notes, error, seconds in collect(due + quick, client, adapters, 8, 20):
            if shop.get('_quick_catalog'):
                info = shop.get('_catalog_coverage', {})
                pages = sum(x['pages'] for x in info.get('endpoints', []))
                if pages:
                    state.setdefault('quick_catalog_checks', {})[shop['id']] = now
                report.setdefault('quick_catalogs', []).append(dict(
                    shop=shop['id'], pages=pages, variants=len(rows), seconds=seconds,
                    error=error or (None if pages else 'unavailable')))
                remember(rows, cfg, state, now)
                continue
            catalog_state[shop['id']] = now
            if shop.get('_catalog_next_pages'):
                cursors[shop['id']] = shop['_catalog_next_pages']
            report['shops'].append({'shop': shop['id'], 'variants': len(rows), 'seconds': seconds})
            if error:
                report['errors'].append(shop['id']+': '+error)
            report['warnings'].extend(shop['id']+': '+n for n in notes)
            remember(rows, cfg, state, now)
    finally:
        if original is not None:
            client.deadline = original
    # Newly discovered/changed catalog entries must not wait for next rotation.
    # The catalog is only a hint: the same exact-variant live validator is required.
    attempted = set(live_cfg.get('_fast_attempted', []))
    changed = {k: r for k, r in state.get('fast_targets', {}).items()
               if k not in attempted and before_catalog.get(k) !=
               (r['offer'].get('price'), r['offer'].get('available'), r['offer'].get('title'))}
    fresh_cfg = copy.deepcopy(cfg)
    fresh_cfg['_fresh_lane']=True  # Multi-request local validators use the next full phase budget.
    fresh_cfg['fast_watch']['quotas'] = settings.get('fresh_quotas', [6, 3, 3, 3, 2, 1])
    fresh_cfg['fast_watch']['live_seconds'] = settings.get('fresh_seconds', 25)
    fresh = select(fresh_cfg, {'fast_targets': changed,'retailer_live_checks':state.get('retailer_live_checks',{})},now)
    for o in fresh:state.setdefault('retailer_live_checks',{})[o['shop']]=now
    if fresh:
        fresh_cfg['_fast_lane'] = True
        fresh_cfg['_fast_keys'] = [o['key'] for o in fresh]
        fresh_cfg['_fast_groups'] = {o['key']: priority(o) for o in fresh}
        fresh_cfg['preorder_watch'].update(max_live_checks=len(fresh), validation_seconds=25)
        fresh_cfg['_fast_preloaded'] = fetch_live(fresh, fresh_cfg, client, now)
        record_fetch(state,fresh_cfg['_fast_preloaded'],now)
        _, new_deals, fresh_audit = preorders.scan(fresh, fresh_cfg, state, client, now)
        remember(fresh_cfg.get('_fast_observed', []), cfg, state, now)
        for key in fresh_cfg.get('_fast_attempted', []):
            if key in state['fast_targets'] and not deferred(fresh_cfg, key):
                state['fast_targets'][key]['checked_at'] = now
        report['candidates'].extend(fresh_audit['candidates'])
        for item in fresh_audit['candidates']:
            reason = item['reason'].replace('REJECTED - ', 'REJECTED_')
            report['skipped'][reason] = report['skipped'].get(reason, 0) + 1
        deliver(new_deals, fresh_audit)
        report['fresh_watch'] = fresh_audit
    live_results = dict(live_cfg['_fast_preloaded'])
    live_results.update(fresh_cfg.get('_fast_preloaded', {}))
    report['fast_watch']['coverage'] = coverage(cfg, state, selected+fresh, live_results)
    report['fast_watch']['broken_url_backoff'] = sum(
        now < r.get('retry_after',0) for r in state.get('fast_targets',{}).values())
    report['fast_watch']['new_or_changed'] = len(changed)
    # Resolve missing retail evidence before daily qualification in the same run.
    from .retail_research import run as research_retail
    report['retail_research'] = research_retail(cfg, state, client, now, observations=live_results.values())
    # Price information is daily per seller/variant with a fresh stock check.
    # Instant-deal deduplication remains separate and can still alert on a drop.
    if not delivery_failed:
        from . import daily_prices
        daily = daily_prices.run(cfg, state, now, send, checkpoint,
                                 max(0, (cfg.get('max_alerts_per_run') or 1000) - len(report['alerts'])))
        report['daily_prices'] = daily
        report['alerts'].extend(daily['alerts'])
        report['sent'] += daily['sent']
        report['errors'].extend(daily['errors'])
    from .retailer_coverage import check_sources
    holoskop.coverage(state, report['holoskop'], now)
    report['retailer_coverage'] = check_sources(cfg, state, client, now)
    from .retailer_discovery import discover
    report['retailer_discovery'] = discover(cfg, state, client, now)
    report['fast_watch']['targets_after_discovery'] = len(state.get('fast_targets', {}))
    if checkpoint:
        checkpoint(state)
    return report
