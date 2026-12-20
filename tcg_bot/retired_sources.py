"""Remove retired retail sources from active data when restoring existing bot state."""
import re
from urllib.parse import urlsplit


SHOPS = frozenset({'faix', 'vedes'})
HOSTS = frozenset({'www.faix.de', 'faix.de', 'www.vedes.com', 'vedes.com'})
SELLER = re.compile(r'\b(?:faix|vedes)\b', re.I)


def prune(state):
    """Only retire records with a known source. Keep all notification receipts."""
    products = set()
    for name in ('fast_targets', 'preorder_tracking', 'market_history', 'preorder_quotes'):
        table = state.get(name, {})
        for key, record in list(table.items()):
            row = record.get('offer') if name in ('fast_targets','preorder_tracking') else record
            if (key.partition(':')[0] not in SHOPS and row.get('shop') not in SHOPS
                    and not (name == 'market_history' and row.get('retailer','').startswith('vedes:'))):
                continue
            if name == 'preorder_quotes':
                products.add(key)
            products.update(v for v in (record.get('product_key'), row.get('product_key')) if v)
            del table[key]

    offers = state.get('daily_price_overview', {}).get('offers', {})
    for key, row in list(offers.items()):
        if row.get('shop') in SHOPS or key in products:
            products.add(key)
            del offers[key]
    for key in products:
        # Receipt and stock history stay intact. Exclude old comparison inputs.
        record = state.get('preorder_products', {}).get(key, {})
        for field in ('retail_observation', 'daily_lows', 'board_key', 'price_identity'):
            record.pop(field, None)

    research = state.get('retail_research', {})
    refs = research.get('references', {})
    for key, ref in list(refs.items()):
        if ref.get('source_shop') in SHOPS or urlsplit(ref.get('url') or '').hostname in HOSTS:
            del refs[key]
            research.get('checks', {}).pop(key, None)
    for name in ('fast_catalog_checks', 'fast_catalog_cursors', 'quick_catalog_checks', 'retailer_live_checks'):
        for shop in SHOPS:
            state.get(name, {}).pop(shop, None)
    for source in ('faix-local', 'vedes-pokemon'):
        state.get('retailer_coverage', {}).pop(source, None)
    portal = state.get('holoskop_public', {})
    for slug, listing in portal.get('listings', {}).items():
        if SELLER.search(listing.get('seller') or ''):
            for field in ('total', 'price', 'offers', 'seller'):
                listing.pop(field, None)
            portal.get('pages', {}).pop(slug, None)
    for host in HOSTS:
        state.get('http_backoff', {}).pop(host, None)
