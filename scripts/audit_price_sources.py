"""Read-only checks of public catalogue access and exact retailer references.

Never changes production state, uses account credentials or delivers alerts.
"""
import json
import re
import time
from urllib.parse import urlsplit

from tcg_bot import cardpal_discovery, yonkai
from tcg_bot.http import Client, FetchError
from tcg_bot.web_sources import Document, structured_products


def diagnosis(error):
    if isinstance(error, FetchError) and re.fullmatch(r'[A-Za-z0-9 ._-]{1,65}', str(error)):
        return str(error)
    return type(error).__name__


def catalogue_checks(cfg):
    """Use only the public catalogue and report counters, never response bodies."""
    client = Client(delay=0.5)
    try:
        _, report = cardpal_discovery.discover(cfg, {}, client, time.time())
        fields = ('requests','articles','offers','targets','errors','deferred_articles','deferred_shops')
        print('PRICE_SOURCE CardPal', json.dumps({k:report.get(k,0) for k in fields}), flush=True)
        shop = next((s for s in cfg['shops'] if s.get('adapter')=='yonkai' and s.get('enabled',True)),None)
        if shop:
            probe = dict(shop,max_pages=min(4,shop['max_pages']))
            client.deadline = time.monotonic()+20
            rows, _ = yonkai.scan(probe,client)
            endpoint = probe['_catalog_coverage']['endpoints'][0]
            print('PRICE_SOURCE Yonkai',json.dumps(dict(accepted=len(rows),pages=endpoint['pages'],
                  products=endpoint['products'],end=endpoint['complete'],skipped=endpoint.get('skipped',{}))),flush=True)
    finally:
        client.close()


def reference_checks(cfg):
    urls = [(r['id'],r['evidence'][0]['url']) for r in cfg['references']]
    urls.extend((r['identity'],r['evidence_url']) for r in cfg['market']['price_references'])
    urls.extend((r['comparison_key'],r['evidence_url']) for r in cfg['preorder_watch']['price_references'])
    client = Client()
    end = time.monotonic() + 90
    try:
        for label,url in urls:
            client.deadline = min(end, time.monotonic()+18)
            parts = urlsplit(url)
            try:
                if re.fullmatch('/products/[a-z0-9-]+', parts.path):
                    product = client.get(url.split('?')[0] + '.js')
                    assert parts.path == '/products/'+product['handle']
                    data = [product['title'][:140],[(v['id'],v['price'],v['available']) for v in product['variants'][:5]]]
                else:
                    products = structured_products(Document(client.text(url)))
                    data = []
                    for product in products:
                        offers = product.get('offers', [])
                        if isinstance(offers,dict):
                            offers = [offers]
                        data.append([str(product.get('name'))[:120],
                                     [(p.get('price'),p.get('priceCurrency'),str(p.get('availability')).split('/')[-1]) for p in offers[:3]]])
                        if len(data) >= 2:
                            break
                print('PRICE_REFERENCE', label, json.dumps(data,ensure_ascii=False)[:390], flush=True)
            except Exception as error:
                print('PRICE_REFERENCE', label, diagnosis(error), flush=True)
    finally:
        client.close()
