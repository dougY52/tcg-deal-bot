"""Read-only checks of public catalogue access and exact retailer references.

Never changes production state, uses account credentials or delivers alerts.
"""
import json
import re
import time
from urllib.parse import urlsplit

from tcg_bot import tcgcheck
from tcg_bot.http import Client, FetchError
from tcg_bot.web_sources import Document, structured_products


def diagnosis(error):
    if isinstance(error, FetchError) and re.fullmatch(r'[A-Za-z0-9 ._-]{1,65}', str(error)):
        return str(error)
    return type(error).__name__


def catalogue_checks():
    client = Client()
    client.deadline = time.monotonic() + 55
    try:
        for root in ('https://www.mycardpal.com', 'https://mycardpal.com'):
            try:
                url = root + '/api/search/?franchise=POKEMON&language=German&product_type=BOOSTER_BOX&max_price=200&limit=3&offset=0&sort_by=release_date_desc'
                result = client.get(url)
                print('PRICE_SOURCE', root, type(result).__name__, len(result),
                      sorted(result[0].keys())[:25] if isinstance(result, list) and result else [], flush=True)
            except Exception as error:
                print('PRICE_SOURCE', root, diagnosis(error), flush=True)
        try:
            page = client.public_tcgcheck(tcgcheck.ROOT + tcgcheck.CORE[0])
            rows = tcgcheck.parse(page)
            print('PRICE_SOURCE TCGCHECK', len(rows), 'rows', sum(bool(r[1]) for r in rows),
                  'UVP', sum(bool(r[2]) for r in rows), 'prices', flush=True)
        except Exception as error:
            print('PRICE_SOURCE TCGCHECK', diagnosis(error), flush=True)
    finally:
        client.close()


def reference_checks(cfg):
    urls = [(r['id'],r['evidence'][0]['url']) for r in cfg['references']]
    urls.extend((r['identity'],r['evidence_url']) for r in cfg['market']['price_references'])
    client = Client()
    end = time.monotonic() + 90
    try:
        for label,url in urls:
            client.deadline = min(end, time.monotonic()+9)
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
