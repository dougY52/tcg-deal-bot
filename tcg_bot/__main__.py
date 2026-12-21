import argparse
from collections import Counter
from datetime import date
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit

from .http import Client, send_discord, webhook_url
from .price_comparison import decorate
from .discovery import discovery, discovery_payload
from .rules import assess, prefer_german, observe, alert_reason, payload, franchise, excluded_franchise
from .sources import ADAPTERS
from .web_sources import html_catalog, mms, otto
from .local_retail import scan as local_retail_scan
from .yonkai import scan as yonkai_scan
ADAPTERS.update(html_catalog=html_catalog, woocommerce=html_catalog,jtl=html_catalog,shopware=html_catalog, mms=mms, otto=otto, duo=local_retail_scan)
ADAPTERS['yonkai'] = yonkai_scan


def load_config(path):
    cfg = json.loads(Path(path).read_text(encoding='utf-8'))
    if cfg.get('price_comparison_file'):
        profile = Path(cfg['price_comparison_file'])
        assert profile.name == str(profile), 'Price comparison profile must be in config directory'
        cfg['price_comparison'] = json.loads((Path(path).parent/profile).read_text(encoding='utf-8'))
        from .price_comparison import validate_config
        validate_config(cfg['price_comparison'])
    for flag in ('use_personal_limits','price_change_alerts'):
        assert isinstance(cfg.get(flag,False),bool), 'Invalid pricing flag'
    ids = set()
    for shop in cfg['shops']:
        assert shop['id'] not in ids, 'Duplicate shop ID'
        ids.add(shop['id'])
        u = urlsplit(shop['base_url'])
        assert u.scheme == 'https' and u.hostname and not u.username and not u.password and not u.query and u.path in ('', '/'), 'Invalid shop URL'
        assert shop['adapter'] in ADAPTERS and shop['currency'] in ('EUR', 'GBP', 'CHF'), 'Unsupported source'
        if rule := shop.get('de_shipping'):
            assert rule['url'] == shop['base_url'] + '/policies/shipping-policy'
            assert 0 <= (date.fromisoformat(rule['valid_until']) - date.fromisoformat(rule['verified_on'])).days <= 30
            assert 0 <= Decimal(rule['fee']) <= 30
            assert rule.get('free_from') is None or 0 < Decimal(rule['free_from']) <= 1000
        if shop.get('international'):
            assert shop.get('ships_to_de') is True and shop.get('shipping_evidence', '').startswith('https://') and shop.get('shipping_note'), 'Missing Germany delivery evidence'
        if shop['currency'] != 'EUR':
            assert shop.get('international') and shop.get('import_costs'), 'Foreign currency must be an explicit import source'
        assert 1 <= shop['max_pages'] <= 40, 'Invalid page limit'
        assert len(shop.get('catalog_collections', [])) <= 8 and all(re.fullmatch('[a-z0-9-]+', n) for n in shop.get('catalog_collections', [])), 'Invalid collection targets'
        if shop.get('priority_collection'):
            assert shop['priority_collection'] in shop.get('catalog_collections', [])
        assert isinstance(shop.get('stock_watch_each_run', False), bool), 'Invalid stock watch flag'
        assert len(shop.get('stock_collections', [])) <= 8 and all(re.fullmatch('[a-z0-9-]+', n) for n in shop.get('stock_collections', [])), 'Invalid stock collections'
        assert not shop.get('stock_watch_each_run') or shop['adapter'] in ('shopify', 'yonkai'), 'Unsupported every-run inventory source'
        shop['base_url'] = shop['base_url'].rstrip('/')
        shop['watch_handles'] = list(shop.get('watch_handles', []))
        shop['watch_urls'] = list(shop.get('product_urls', []))
        for url in shop.get('catalog_urls', []) + shop['watch_urls']:
            assert urlsplit(url).scheme == 'https' and urlsplit(url).netloc == u.netloc, 'Offsite source URL'
    bindings = set()
    ref_ids = set()
    for ref in cfg['references']:
        assert ref['id'] not in ref_ids, 'Duplicate reference ID'
        ref_ids.add(ref['id'])
        price = Decimal(ref['retail_eur'])
        assert price.is_finite() and price > 0, 'Invalid reference price'
        assert 0 <= ref.get('tolerance_pct', 0) <= 5, 'Tolerance must be between 0 and 5 percent'
        assert ref['kind'] in ('msrp', 'observed_retail') and ref['evidence'], 'Missing price evidence'
        assert ref['language'] in ('DE', 'EN') and ref['sealed'] is True and ref['packs'] > 0, 'Invalid identity'
        assert ref['group'] and ref['bindings'] and ref['title_pattern'], 'Missing identity'
        re.compile(ref['title_pattern'])
        assert date.fromisoformat(ref['valid_until']) >= date.fromisoformat(ref['verified_on']), 'Invalid dates'
        for evidence in ref['evidence']:
            assert evidence['url'].startswith('https://') and evidence['note'], 'Missing evidence'
        for binding in ref['bindings']:
            key = (binding['shop'], binding['handle'], binding['variant_id'])
            assert key not in bindings and binding['shop'] in ids, 'Duplicate or unknown binding'
            assert isinstance(binding['variant_id'], str) and re.fullmatch(r'[A-Za-z0-9_-]+', binding['variant_id']), 'Variant ID must be an alphanumeric string'
            assert re.fullmatch('[a-z0-9-]+', binding['handle']), 'Invalid product handle'
            re.compile(binding['variant_pattern'])
            bindings.add(key)
            shop = next(s for s in cfg['shops'] if s['id'] == binding['shop'])
            if shop['adapter'] == 'shopify':
                if binding['handle'] not in shop['watch_handles']:
                    shop['watch_handles'].append(binding['handle'])
            elif binding.get('url'):
                assert urlsplit(binding['url']).netloc == urlsplit(shop['base_url']).netloc
                if binding['url'] not in shop['watch_urls']:
                    shop['watch_urls'].append(binding['url'])
    for guide in cfg.get('price_guides', []):
        amount = Decimal(guide['usd_per_pack'])
        assert amount.is_finite() and amount > 0 and guide['url'].startswith('https://'), 'Invalid USD guide'
        assert guide.get('packs') is None or (isinstance(guide['packs'], int) and 0 < guide['packs'] <= 100), 'Invalid guide pack count'
        assert date.fromisoformat(guide['valid_until']) >= date.fromisoformat(guide['verified_on']), 'Invalid guide dates'
        re.compile(guide['title_pattern'])
    for pattern in cfg['franchises'].values():
        re.compile(pattern)
    assert cfg['max_alerts_per_run'] is None or 1 <= cfg['max_alerts_per_run'] <= 1000
    assert cfg['restock_cooldown_hours'] >= 0
    assert cfg['price_drop_eur'] > 0 and 0 < cfg['price_drop_pct'] < 100
    if cfg.get('discoveries', {}).get('enabled'):
        assert 1 <= cfg['discoveries']['max_per_run'] <= 50
    market = cfg.get('market', {})
    if market.get('enabled'):
        assert 2 <= market['min_comparisons'] <= 10
        assert 0.90 <= market['min_confidence'] <= 1
        assert 10 <= market['discount_pct'] < 60
        assert market['min_saving_eur'] >= 5
        assert 0 < market['comparison_max_hours'] <= 24
        assert 1 <= market['history_days'] <= 180
        assert market['alert_cooldown_hours'] >= 6
        assert 1 <= market.get('price_context_days', 14) <= 30
        if 'max_offer_price_eur' in market:
            maximum = Decimal(str(market['max_offer_price_eur']))
            assert maximum.is_finite() and maximum > 0
        if 'allowed_product_types' in market:
            from .product_types import LABELS
            assert isinstance(market['allowed_product_types'], list) and market['allowed_product_types']
            assert set(market['allowed_product_types']) <= set(LABELS)
        for flag in ('expanded_products', 'price_context_mode'):
            assert isinstance(market.get(flag, False), bool)
        assert 0 <= market['near_retail_tolerance_pct'] <= 15
        if 'max_premium_eur' in market:
            assert 0 <= market['max_premium_eur'] <= 30
        assert isinstance(market.get('notify_within_price_range', False), bool)
        assert 1 <= market['anchor_max_days'] <= 30
        for alias in market.get('set_aliases', []):
            assert alias['franchise'] in cfg['franchises'] and alias['set']
            re.compile(alias['pattern'])
        for ref in market.get('price_references', []):
            price = Decimal(ref['price_eur'])
            assert price.is_finite() and price > 0 and ref['identity']
            assert ref['evidence_url'].startswith('https://')
            assert ref['kind'] in ('msrp', 'observed_retail', 'market_reference')
            assert date.fromisoformat(ref['valid_until']) >= date.fromisoformat(ref['verified_on'])
    assert 1 <= cfg.get('scanner', {}).get('workers', 1) <= 4
    assert 20 <= cfg.get('scanner', {}).get('source_seconds', 60) <= 120
    pw = cfg.get('preorder_watch', {})
    if pw.get('enabled'):
        assert 1 <= pw['max_live_checks'] <= 100
        assert 10 <= pw['validation_seconds'] <= 120
        assert 5 <= pw['price_drop_pct'] <= 10
        assert 0 < Decimal(str(pw['max_price_eur'])) <= 200
        assert set(pw['trusted_shop_ids']) <= ids
        for ref in pw.get('price_references', []) + pw.get('user_price_guides', []):
            assert date.fromisoformat(ref['verified_on']) <= date.fromisoformat(ref['valid_until'])
            amount = Decimal(str(ref.get('price_eur', ref.get('ceiling_eur'))))
            assert amount.is_finite() and amount > 0
        for ref in pw.get('price_references', []):
            assert ref['kind'] in ('msrp', 'observed_retail') and ref['evidence_url'].startswith('https://')
    fast = cfg.get('fast_watch', {})
    if fast.get('enabled'):
        assert 30 <= fast['live_seconds'] <= 150
        assert len(fast['quotas']) == 6 and all(isinstance(n, int) and 1 <= n <= 256 for n in fast['quotas'])
        assert sum(fast['quotas']) <= 512
        assert 1 <= fast.get('live_workers', 4) <= 8
        assert 180 <= fast['min_run_gap_seconds'] <= 300
        assert 900 <= fast['catalog_interval_seconds'] <= 10800
        from .product_types import LABELS
        assert set(fast.get('allowed_product_types', [])) <= set(LABELS)
        assert 0 <= fast.get('quick_catalog_shops', 0) <= 16
        assert all(re.fullmatch(r'FB[0-9]{2,3}', code) for code in fast.get('release_sets', []))
        assert 1 <= fast['catalog_shops_per_run'] <= 16
        assert 20 <= fast['catalog_seconds'] <= 90
        assert 10 <= fast.get('fresh_seconds', 25) <= 30
        assert len(fast.get('fresh_quotas', [6,3,3,3,2,1])) == 6
        assert all(isinstance(n, int) and 1 <= n <= 8 for n in fast.get('fresh_quotas', [6,3,3,3,2,1]))
    daily = cfg.get('daily_prices', {})
    cardpal = cfg.get('cardpal_discovery', {})
    if cardpal.get('enabled'):
        assert 240 <= cardpal.get('interval_seconds', 240) <= 3600
        assert 5 <= cardpal.get('budget_seconds', 25) <= 30
        assert 1 <= cardpal.get('max_requests', 20) <= 24
        assert 1 <= cardpal.get('max_articles', 6) <= 8
        from .cardpal_discovery import FRANCHISES
        assert set(cardpal.get('franchises', ['POKEMON'])) <= set(FRANCHISES)
        assert cardpal.get('franchises', ['POKEMON'])
    if daily.get('enabled'):
        assert 0 < Decimal(str(daily.get('max_price_eur', 200))) <= 200
        assert 1 <= daily.get('offers_per_message', 4) <= 6
        assert 1 <= daily.get('max_messages_per_run', 2) <= 3
        assert isinstance(daily.get('repeat_daily', False), bool)
        assert isinstance(daily.get('require_good_retail', False), bool)
    research = cfg.get('retail_research', {})
    if research.get('enabled'):
        assert 1 <= research.get('budget_seconds', 18) <= 30
        assert 1 <= research.get('max_requests', 12) <= 20
        assert 1 <= research.get('max_products', 2) <= 4
        assert 300 <= research.get('retry_seconds', 21600) <= 86400
        assert 86400 <= research.get('reference_ttl_seconds',86400) <= 604800
        assert isinstance(research.get('allow_unavailable_anchor_prices',False),bool)
        assert set(research.get('anchor_shop_ids', [])) <= set(cfg['preorder_watch']['trusted_shop_ids'])
    coverage = cfg.get('retailer_coverage', {})
    if coverage.get('enabled'):
        assert 1 <= coverage['max_checks'] <= 6
        assert 5 <= coverage['budget_seconds'] <= 20
        assert coverage['recheck_seconds'] >= 3600
        source_ids = set()
        for source in cfg.get('retailer_sources', []):
            u = urlsplit(source['url'])
            assert u.scheme == 'https' and u.hostname and not u.username and not u.password
            assert source['id'] not in source_ids
            source_ids.add(source['id'])
    drops = cfg.get('drop_watch', {})
    if drops.get('enabled'):
        assert 1 <= drops['max_sources_per_run'] <= 16
        assert 5 <= drops['budget_seconds'] <= 30
        assert 1 <= drops.get('workers', 4) <= 4
        assert 1 <= drops.get('source_seconds', 10) <= 15
        seen = set()
        for source in drops.get('sources', []):
            u = urlsplit(source['url'])
            assert u.scheme == 'https' and u.hostname and not u.username and not u.password
            assert source['id'] not in seen and source['name']
            assert source.get('interval_seconds', 1800) >= 300
            seen.add(source['id'])
    community = cfg.get('community_watch', {})
    if community.get('enabled'):
        from .telegram_sources import valid_channel
        channels = community.get('telegram_channels', [])
        assert isinstance(channels, list) and len(channels) <= 5
        assert all(valid_channel(c) for c in channels)
        assert len({c.lower() for c in channels}) == len(channels)
        assert 240 <= community.get('interval_seconds', 240) <= 3600
        assert 60 <= community.get('max_age_seconds', 1800) <= 1800
        assert 60 <= community.get('queue_max_age_seconds', 900) <= 900
        assert 5 <= community.get('budget_seconds', 20) <= 30
        assert 1 <= community.get('max_article_checks', 5) <= 10
        assert 1 <= community.get('max_alerts_per_run', 3) <= 3
        assert 0 < community.get('max_price_eur', 200) <= 200
    public_queries = []
    if cfg.get('public_catalog_queries_file'):
        query_path = Path(cfg['public_catalog_queries_file'])
        assert query_path.name == str(query_path), 'Public catalog profile must be in config directory'
        public_queries = json.loads((Path(path).parent / query_path).read_text(encoding='utf-8'))
    for shop in cfg['shops']:
        shop['_franchise_patterns'] = [p for f,p in cfg['franchises'].items() if f not in cfg.get('disabled_franchises', [])]
        if shop.get('public_catalog_enabled'):
            matches = [q for q in public_queries if q['host'] == urlsplit(shop['base_url']).hostname]
            assert len(matches) == 1 and shop['adapter'] == 'mms'
            shop['_public_catalog_query'] = matches[0]
    assert set(cfg.get('disabled_franchises', [])) <= set(cfg['franchises'])
    for shop in cfg['shops']:
        for key in ('watch_handles', 'watch_urls', 'catalog_collections', 'catalog_urls', 'product_urls', 'stock_collections'):
            if key in shop:
                shop[key] = [v for v in shop[key] if not excluded_franchise(v, cfg)]
        if excluded_franchise(shop.get('priority_collection',''),cfg):
            shop.pop('priority_collection',None)
    if 'retailer_sources' in cfg:
        cfg['retailer_sources'] = [s for s in cfg['retailer_sources']
            if not excluded_franchise(s['url']+' '+s.get('name',''),cfg)]
    return cfg


def watch_only_config(cfg):
    """Check every explicit approved binding; defer catalog discovery to hourly runs."""
    import copy
    cfg = copy.deepcopy(cfg)
    shops = []
    for shop in cfg['shops']:
        if not (shop.get('watch_handles') or shop.get('watch_urls')):
            continue
        shop['max_pages'] = 0
        shop['catalog_urls'] = []
        shop['discovery_scope'] = 'Schnellprüfung: ausschließlich explizit beobachtete Produkte.'
        shops.append(shop)
    if not shops:
        raise ValueError('No explicit watch targets configured')
    cfg['shops'] = shops
    return cfg


def load_state(path):
    if not path.exists():
        return {'version': 1, 'offers': {}}
    data = json.loads(path.read_text())
    if data.get('version') != 1 or not isinstance(data.get('offers'), dict):
        raise ValueError('Invalid state: restore bot-state instead of silently starting over')
    for item in data['offers'].values():
        if not isinstance(item.get('episode'), int) or item['episode'] < 0:
            raise ValueError('Invalid state episode')
        if not isinstance(item.get('available'), bool):
            raise ValueError('Invalid state availability')
        if 'sent' in item:
            sent = item['sent']
            assert isinstance(sent['at'], (int, float)) and isinstance(sent['episode'], int)
            assert Decimal(sent['price']).is_finite() and Decimal(sent['price']) > 0
    if 'discovery_seen' in data and not isinstance(data['discovery_seen'], dict):
        raise ValueError('Invalid discovery state')
    for h in data.get('market_history', {}).values():
        assert isinstance(h['samples'], list) and isinstance(h['last_seen'], (int, float))
        assert isinstance(h['available'], bool) and h['identity'] and h['retailer']
        for sample in h['samples']:
            price = Decimal(sample['price'])
            assert price.is_finite() and price > 0
    from .retired_sources import prune
    prune(data)
    return data


def save_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(state, indent=2, sort_keys=True) + '\n')
    temp.replace(path)


def run(cfg, state, client, send=None, checkpoint=None, now=None):
    now = time.time() if now is None else now
    from .cardmarket import refresh
    cm_report = refresh(cfg, state, client, now)
    cfg = dict(cfg, _scan_indexes={})
    from . import tcgcheck
    portal = tcgcheck.refresh(cfg, state, client, now)
    discoveries_enabled = cfg.get('discoveries', {}).get('enabled', False)
    if discoveries_enabled and 'discovery_seen' not in state:
        # Preserve the existing catalog baseline on upgrade, without a backlog flood.
        state['discovery_seen'] = {key: {'baseline': True} for key, item in state['offers'].items() if item.get('available') is True}
    offers, errors, warnings, shops = [], [], [], []
    from .scanning import collect
    scanner = cfg.get('scanner', {})
    for shop, rows, notes, error, seconds in collect(cfg['shops'], client, ADAPTERS,
            scanner.get('workers', 1), scanner.get('source_seconds', 60)):
        if error:
            errors.append(shop['id'] + ': ' + error)
            continue
        offers.extend(rows)
        shops.append({'shop': shop['id'], 'variants': len(rows), 'seconds': seconds,
                      'scope': shop.get('discovery_scope', '')})
        warnings.extend(shop['id'] + ': ' + note for note in notes)
    if cfg.get('market', {}).get('enabled', False):
        from .market import evaluate, market_payload, delivery_key
        from .comparison import enrich
        from . import preorders
        offers, preorder_deals, preorder_report = preorders.scan(offers, cfg, state, client, now)
        research = enrich(offers, cfg, state, client, now)
        if cfg.get('preorder_watch', {}).get('enabled'):
            # Newly researched preorders must pass the live lane on a subsequent scan.
            for offer in offers:
                if preorders.candidate(offer):
                    state.setdefault('preorder_tracking', {}).setdefault(offer['key'], {'offer': offer, 'last_discovered': now})
            offers = [o for o in offers if not preorders.candidate(o)]
        deals, skipped, candidates = evaluate(offers, cfg, state, now)
        report = {'shops': shops, 'errors': errors, 'warnings': warnings, 'skipped': skipped, 'price_research': research,
                  'candidates': candidates, 'alerts': [], 'sent': 0, 'dry_run': send is None,
                  'unavailable_sources': cfg.get('unavailable_sources', []), 'discovery_sent': 0,
                  'pending_alerts': max(0, len(deals) - cfg['max_alerts_per_run']) if cfg['max_alerts_per_run'] else 0}
        report['cardmarket'] = cm_report
        report['tcgcheck'] = portal
        report['preorder_watch'] = preorder_report
        report['pending_alerts'] = max(0, len(deals) + len(preorder_deals) - (cfg['max_alerts_per_run'] or (len(deals) + len(preorder_deals))))
        from .price_comparison import purchase_alert_block
        from .price_alerts import notifications
        queue = [('preorder', d) for d in notifications(preorder_deals, cfg, state, now, report['skipped'])]
        for deal in deals:
            blocked = purchase_alert_block(deal, cfg, state, now)
            if blocked:
                reason = 'PRICE_GUARD_' + blocked.upper()
                report['skipped'][reason] = report['skipped'].get(reason, 0) + 1
            else:
                queue.append(('deal', deal))
        report['pending_alerts'] = max(0, len(queue) - (cfg['max_alerts_per_run'] or len(queue)))
        for lane, deal in queue[:cfg['max_alerts_per_run']]:
            if lane == 'preorder':
                message = decorate(preorders.payload(deal), deal, cfg, state, now)
                report['alerts'].append({'key': deal['key'], 'reason': 'preorder_live', 'rating': 'near_retail', 'payload': message})
                if send:
                    try:
                        message_id = send(message)
                    except Exception as exc:
                        errors.append('Discord: ' + type(exc).__name__)
                        break
                    preorders.delivered(state, deal, now, message_id)
                    report['sent'] += 1
                    preorder_report['sent'] += 1
                    if checkpoint:
                        checkpoint(state)
                continue
            message = decorate(market_payload(deal), deal, cfg, state, now)
            report['alerts'].append({'key': deal['key'], 'reason': deal['reason'], 'rating': deal['rating'], 'payload': message})
            if send:
                try:
                    message_id = send(message)
                except Exception as exc:
                    errors.append('Discord: ' + type(exc).__name__)
                    break
                delivery_table = 'market_offer_sent' if cfg['market'].get('notify_all_shops', False) else 'market_sent'
                key = delivery_key(deal) if cfg['market'].get('notify_all_shops', False) else deal['identity']
                state.setdefault(delivery_table, {})[key] = {
                    'at': now, 'price': deal['price'], 'offer': deal['key'],
                    'episode': deal['episode'], 'message_id': message_id}
                report['sent'] += 1
                if checkpoint:
                    checkpoint(state)
        if not any(s['variants'] for s in shops):
            errors.append('No source data; previous availability preserved')
        if checkpoint:
            checkpoint(state)
        return report
    deals, candidates, skipped = [], [], Counter()
    relevant = [o for o in offers if franchise(o, cfg)]
    observe(state, relevant)
    for offer in relevant:
        deal, reason = assess(offer, cfg)
        skipped[reason] += 1
        if deal:
            deals.append(deal)
        elif (reason == 'not_sealed_display' and re.search(r'top.trainer|elite.trainer|booster.?bundle|premium.kollektion', offer['title'], re.I)) or reason in ('missing_reference', 'reference_expired', 'identity_changed', 'language_conflict', 'seller_unverified', 'availability_unknown', 'discovery_only'):
            candidates.append({k: offer[k] for k in ('shop', 'handle', 'variant_id', 'title', 'price', 'available', 'url')} | {'reason': reason, 'seller': offer.get('seller'), 'store_status': offer.get('store_status', 'not_supported')})
    report = {'shops': shops, 'errors': errors, 'warnings': warnings, 'skipped': dict(skipped),
              'candidates': candidates, 'alerts': [], 'sent': 0, 'dry_run': send is None, 'unavailable_sources': cfg.get('unavailable_sources', []), 'local_stores': cfg.get('local_stores', {})}
    report['cardmarket'] = cm_report
    for deal in prefer_german(deals, include_english='EN' in cfg.get('market', {}).get('franchise_languages', {}).get('Pokémon', [])):
        reason = alert_reason(deal, state, now, cfg)
        if not reason:
            continue
        if cfg['max_alerts_per_run'] is not None and len(report['alerts']) >= cfg['max_alerts_per_run']:
            warnings.append('Alert limit reached; remaining unsent offers retry next run')
            break
        from .price_comparison import purchase_alert_block
        blocked = purchase_alert_block(deal, cfg, state, now)
        if blocked:
            label = 'PRICE_GUARD_' + blocked.upper()
            report['skipped'][label] = report['skipped'].get(label, 0) + 1
            continue
        report['alerts'].append({'key': deal['key'], 'reason': reason, 'payload': decorate(payload(deal, reason), deal, cfg, state, now)})
        if send:
            try:
                message_id = send(report['alerts'][-1]['payload'])
            except Exception as exc:
                errors.append('Discord: ' + type(exc).__name__)
                break
            item = state['offers'][deal['key']]
            item['sent'] = {'at': now, 'price': deal['price'], 'episode': item['episode'], 'message_id': message_id}
            report['sent'] += 1
            if checkpoint:
                checkpoint(state)
    report['discovery_sent'] = 0
    report['discovery_pending'] = 0
    if discoveries_enabled:
        new = {}
        for offer in relevant:
            if offer['key'] in state['discovery_seen']:
                continue
            found = discovery(offer, cfg)
            if found:
                new[offer['key']] = found
        ordered = sorted(new.values(), key=lambda o: (o['language'] != 'DE', o['key']))
        limit = cfg['discoveries']['max_per_run']
        report['discovery_pending'] = max(0, len(ordered) - limit)
        for offer in ordered[:limit]:
            message = discovery_payload(offer)
            report['alerts'].append({'key': offer['key'], 'reason': 'Neu entdeckt – Preis noch ungeprüft', 'payload': message})
            if send:
                try:
                    message_id = send(message)
                except Exception as exc:
                    errors.append('Discord discovery: ' + type(exc).__name__)
                    break
                state['discovery_seen'][offer['key']] = {'at': now, 'message_id': message_id}
                report['sent'] += 1
                report['discovery_sent'] += 1
                if checkpoint:
                    checkpoint(state)
    from .price_comparison import reference_health
    report['reference_health'] = reference_health(cfg,now,report['warnings'])
    if not shops:
        errors.append('All sources failed; previous availability preserved')
    if checkpoint:
        checkpoint(state)
    return report


def summary(report):
    text = '# TCG Retail Watch\n\n'
    text += f"Modus: {'Vorschau – nichts gesendet' if report['dry_run'] else 'Discord aktiv'}\n\n"
    if report.get('fast_watch', {}).get('skipped_recent_run'):
        fast = report['fast_watch']
        text += ('**Doppelstart übersprungen:** Der letzte Scan begann vor weniger als dem konfigurierten Mindestabstand. '
                 f"Kein neuer Händlerabruf in diesem Lauf. Nächster Scan frühestens in {fast.get('retry_after_seconds', 0)} Sekunden; "
                 f"{fast.get('targets', 0)} gespeicherte Ziele bleiben erhalten.\n\n")
    text += f"Quellen erfolgreich: {len(report['shops'])} · Meldungen: {report['sent']} · Vorschläge: {len(report['alerts'])}\n\n"
    text += f"Neue Produktmeldungen: {report.get('discovery_sent', 0)} · weitere Kandidaten: {report.get('discovery_pending', 0)}\n\n"
    text += '## Quellen\n\n' + '\n'.join(f"- {s['shop']}: {s['variants']} Varianten — {s.get('scope', '')}" for s in report['shops']) + '\n\n'
    if report.get('stock_watch'):
        text += '## Bestandsprüfung bei jedem regulären Lauf\n\n'
        for stock in report['stock_watch']:
            status = 'vollständig' if stock['complete'] else 'UNVOLLSTÄNDIG'
            text += (f"- {stock['shop']}: {stock['products']} Produkte / {stock['variants']} Varianten, "
                     f"{stock['relevant_variants']} relevante Varianten, Katalog {status}; "
                     f"Geltungsbereich: {', '.join(stock['scope'])}. "
                     f"Zusätzliche Einzelprüfungen: {stock.get('live_attempted', 0)}/{stock.get('live_required', 0)} versucht, "
                     f"{stock.get('live_confirmed', 0)} mit aktuellen Variantendaten.\n")
        text += '\nKatalogbestand ist kein Checkout-Nachweis. Nur live bestätigte Angebote können Discord auslösen.\n\n'
    if report.get('unavailable_sources'):
        text += '## Nicht automatisch überwachte Quellen\n\n' + '\n'.join('- ' + s['name'] + ': ' + s['reason'] for s in report['unavailable_sources']) + '\n\n'
    if report.get('local_stores'):
        text += '## Filialbestände\n\n' + report['local_stores']['status'] + '\n\n'
    text += '## Filter\n\n' + '\n'.join(f'- {k}: {v}' for k, v in report['skipped'].items()) + '\n\n'
    if report.get('retailer_coverage'):
        coverage = report['retailer_coverage']
        text += '\n## Händlerzugänge (kein Bestandsnachweis)\n\n'
        for source in coverage.get('sources', []):
            text += '- ' + source['id'] + ': ' + source['status'] + (' — ' + source['reason'] if source.get('reason') else '') + '\n'
    if report.get('preorder_watch'):
        pw = report['preorder_watch']
        text += f"## Preorder-Watch\n\nLive geprüft: {pw['checked']} · verschoben: {pw['deferred']} · gesendet: {pw['sent']}\n\n"
        text += '\n'.join(f'- REJECTED - {k}: {v}' for k, v in pw['rejected'].items()) + '\n\n'
    market_coverage = Counter()
    for lane in ('preorder_watch', 'fresh_watch'):
        market_coverage.update(report.get(lane, {}).get('market_coverage', {}))
    if market_coverage:
        text += '## CM-Preisabdeckung ohne gültigen Retail-Beleg\n\n'
        text += '\n'.join(f'- {reason}: {count}' for reason, count in sorted(market_coverage.items())) + '\n\n'
        text += 'QUALIFIED = bedingter Preiskandidat; kein bestätigtes Live-CM-Angebot, keine UVP.\n\n'
    normal_coverage = Counter()
    for lane in ('preorder_watch','fresh_watch'):
        normal_coverage.update(report.get(lane,{}).get('normal_price_coverage',{}))
    if normal_coverage:
        text += '## UVP / Normalpreis-Abdeckung (verifizierte Angebotsvarianten)\n\n'
        text += '\n'.join(f'- {reason}: {count}' for reason,count in sorted(normal_coverage.items())) + '\n\n'
        text += 'Hersteller-UVP, Händlerpreis und unbekannte Referenz werden getrennt gezählt.\n\n'
    if report.get('fast_watch'):
        fast = report['fast_watch']
        text += f"## Fast Watch\n\nBekannte Ziele: {fast.get('targets', 0)} · ausgewählt: {fast.get('selected', 0)} · live geprüft: {fast.get('checked', 0)}\n\n"
        text += f"Kaputte Produktlinks mit Wiederholpause: {fast.get('broken_url_backoff', 0)} (Stock-/Waitlist-Wechsel ohne zusätzliche Pause).\n\n"
        coverage = fast.get('coverage', {})
        if coverage:
            text += f"Aktive Ziele: {coverage['eligible']} · nicht versucht: {coverage['not_attempted']} · fehlgeschlagen: {coverage['failed']} · ohne bestätigte Live-Daten: {coverage['unconfirmed']}\n\n"
    if report.get('fresh_watch'):
        fresh = report['fresh_watch']
        text += f"Neu/ geänderte Produkte im selben Lauf live geprüft: {fresh['checked']} · Meldungen: {fresh['sent']}\n\n"
    if report.get('cardpal_discovery', {}).get('enabled'):
        cardpal = report['cardpal_discovery']
        text += (f"CardPal {' · '.join(cardpal.get('scope',[]))}: {cardpal['articles']} Artikel geprüft · "
                 f"{cardpal['targets']} Shop-Varianten zur Liveprüfung · "
                 f"{len(cardpal['shops'])} bekannte Händler · "
                 f"{len(cardpal['errors'])} Quellenfehler. Keine Alerts allein aus CardPal-Daten.\n\n")
        if any(cardpal.get(k) for k in ('deferred_shops','deferred_articles','deferred_searches')):
            text += (f"CardPal verschoben · {cardpal.get('deferred_searches',0)} Suchen · "
                     f"{cardpal.get('deferred_articles',0)} Artikel · {cardpal.get('deferred_shops',0)} Shopabrufe\n")
        if cardpal.get('retry_at'):
            text += (f"CardPal pausiert bis {time.strftime('%Y-%m-%d %H:%M UTC',time.gmtime(cardpal['retry_at']))}"
                     f" · {cardpal.get('last_error') or ', '.join(cardpal['errors'][:2])}\n\n")
    if report.get('retail_research'):
        research = report['retail_research']
        text += f"## Automatische Retail-Recherche\n\nProdukte recherchiert: {research['attempted']} · neue Belege: {research['resolved']} · weiterhin offen: {research['pending']} · Requests: {research['requests']}\n\n"
        text += f"Ohne zusätzliche Abrufe zugeordnet: {research.get('reused',0)} · für weitere Recherche fällig: {research.get('due',0)}\n\n"
        text += '\n'.join('- ' + r['product'] + ': ' + r['status'] for r in research['results']) + '\n\n'
    if report.get('daily_prices'):
        daily = report['daily_prices']
        text += f"Tägliche Preisinfo: {daily['eligible']} passende Live-Angebote · {daily['offers_sent']} Angebote in {daily['sent']} Nachrichten gesendet\n\n"
    if report.get('drop_watch'):
        drops = report['drop_watch']
        text += f"## Drop- und Warteschlangen-Hinweise\n\nGesendet: {drops['sent']} (keine Kaufbestätigung)\n\n"
        text += '\n'.join('- '+s['id']+': '+s['status'] for s in drops['sources'])+'\n\n'
    if report.get('tcggo'):
        check = report['tcggo']
        text += (f"\nTCGGO · {check['products']} aktuelle Produkte · {check['de']} deutsche CM-Preise · "
                 f"{check['msrp']} EU-UVP\n")
    if report.get('holoskop'):
        check = report['holoskop']
        text += (f"\nHoloskop · {check['status']} · {check.get('fetched',0)} Seiten abgerufen · "
                 f"{check.get('pages',0)}/{check.get('expected',0)} Seiten · "
                 f"{check.get('products',0)} Produkte · {check.get('priced',0)} mit Preis · "
                 f"{check.get('matched',0)}/{check.get('eligible',0)} deutsche Shopangebote zugeordnet · "
                 f"{check.get('distinct',0)} verschiedene Produkte · {check.get('details',0)} Detailpreise aktualisiert\n")
    if report.get('reference_health'):
        health = report['reference_health']
        text += (f"\nPreisbelege · {health['current']}/{health['total']} gültig · "
                 f"{len(health['expired'])} abgelaufen · {len(health['due_soon'])} in 7 Tagen fällig\n")
    if report.get('tcgcheck'):
        check = report['tcgcheck']
        if check.get('live') is False:
            text += (f"\nTCGCHECK · datierte Prüfung, kein Liveabruf · {check['products']} UVP · "
                     f"{check['priced']} Händlerpreise innerhalb von 6 Stunden · {check['sets']} Sets\n")
        else:
            text += (f"\nTCGCHECK · {check['status']} · {check.get('path', '')} · "
                     f"{check.get('products', 0)} Tabellenzeilen · {check.get('sets', 0)} Sets im Cache\n")
    if report.get('cardmarket'):
        text += '## Cardmarket Tagesvergleich (keine Liveangebote)\n\n'
        text += '\n'.join(f"- Spiel {g['game']}: {g['status']} · {g.get('products', 0)} Preiswerte · {g.get('catalogue_products', 0)} Katalogprodukte" for g in report['cardmarket']['games'])+'\n\n'
        for source, result in report['cardmarket'].get('names',{}).items():
            if isinstance(result,dict):
                text += f"- Set-Namen {source}: {result['status']} · {result.get('aliases',0)} Zuordnungen\n"
    if report.get('community_watch'):
        community = report['community_watch']
        text += f"## Pokémon Center DE – Community-Hinweise\n\nGesendet: {community['sent']} (keine Live-Bestätigung)\n\n"
        text += '\n'.join('- '+s['id']+': '+s['status']+(' — '+s['error'] if s.get('error') else '') for s in community['sources'])+'\n\n'
        text += '\n'.join(f'- COMMUNITY_REJECTED_{k}: {v}' for k,v in community['rejected'].items())+'\n\n'
    if report['errors'] or report['warnings']:
        text += '## Hinweise / Fehler\n\n' + '\n'.join('- ' + x for x in report['errors'] + report['warnings']) + '\n\n'
    text += '## Produkte ohne freigegebenen Vergleichspreis (max. 30)\n\n'
    for c in report['candidates'][:30]:
        safe = re.sub(r'[\[\]<>|\r\n`]', '', c['title'])[:150]
        text += f"- {c['shop']}: {safe} — {c['price']} € — {c['reason']}\n"
    return text


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', default='config/config.json')
    parser.add_argument('--state', default='state.json')
    parser.add_argument('--report', default='report.json')
    parser.add_argument('--send', action='store_true', help='Actually post eligible deals; default is dry run')
    parser.add_argument('--check-config', action='store_true')
    parser.add_argument('--watch-only', action='store_true', help='Only approved product URLs; skip catalog discovery')
    args = parser.parse_args()
    try:
        cfg = load_config(args.config)
        if args.check_config:
            print('Configuration valid')
            return 0
        if args.watch_only:
            cfg = watch_only_config(cfg)
        state_path = Path(args.state)
        state = load_state(state_path)
        send, checkpoint = None, None
        if args.send:
            secret = os.environ.get('DISCORD_WEBHOOK_URL', '')
            webhook_url(secret)
            send = lambda p: send_discord(secret, p)
            checkpoint = lambda s: save_state(state_path, s)
        if os.environ.get('TCG_BROWSER') == '1':
            from .browser import BrowserClient
            client = BrowserClient()
        else:
            client = Client()
        client.cooldowns = state.setdefault('http_backoff', {})
        try:
            if cfg.get('fast_watch', {}).get('enabled') and not args.watch_only:
                from .fast_watch import run as fast_run
                report = fast_run(cfg, state, client, ADAPTERS, send, checkpoint)
            else:
                report = run(cfg, state, client, send, checkpoint)
        finally:
            client.close()
        Path(args.report).write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        text = summary(report)
        print(text)
        if os.environ.get('GITHUB_STEP_SUMMARY'):
            with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as fh:
                fh.write(text)
        return 1 if report['errors'] else 0
    except Exception as exc:
        # Deliberately no exception text: secrets must never be echoed.
        print('Abbruch (' + type(exc).__name__ + '): Konfiguration, Status oder Discord-Secret prüfen.', file=sys.stderr)
        return 2

if __name__ == '__main__':
    sys.exit(main())
