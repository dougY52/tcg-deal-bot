"""A second, independent reference for exact German products. Never a stock trigger."""
from datetime import datetime
from html.parser import HTMLParser
from decimal import Decimal
import re
import time

from .price_alerts import price_limit
from .http import Client, FetchError
from .deal_board import money, link, BERLIN, quantity, safe
from . import holoskop_catalog as catalog
from .tcgcheck import key, amount
from .retired_sources import SELLER as RETIRED_SELLER

ROOT = 'https://holoskop.de/produkt/deutsch/'
PRODUCTS = {
    '30 Jahre Ditto Premium Kollektion': ('pokemon-30-jahre-ditto-premium-kollektion',8),
    '30 Jahre Figuren Kollektion Mew': ('30-jahre-figuren-kollektion-mew-30th',5),
    '30 Jahre Figuren Kollektion Mewtu': ('30-jahre-figuren-kollektion-mewtu-30th',5),
    '30 Jahre Nachtara Ultra Premium Kollektion': ('30-jahre-ultra-premium-kollektion-nachtara-ex-30th',None),
    '30 Jahre Psiana Ultra Premium Kollektion': ('30-jahre-ultra-premium-kollektion-psiana-ex-30th',None),
    'Delta Herrschaft Display': ('delta-herrschaft-display-dlr',36),
    'Delta Herrschaft Booster Bundle': ('delta-herrschaft-booster-bundle-dlr',6),
    'Delta Herrschaft Top Trainer Box': ('delta-herrschaft-top-trainer-box-dlr',None),
    'Delta Herrschaft Blister Jurob': ('delta-herrschaft-3er-blister-jurob-dlr',3),
}
INDEX = {key(title,'Pokémon',count):(slug,count) for title,(slug,count) in PRODUCTS.items()}


class Visible(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = False
        self.text = []
        self.canonical = None

    def handle_starttag(self, tag, attrs):
        if tag in ('script','style'):
            self.skip = True
        if tag == 'link' and dict(attrs).get('rel') == 'canonical':
            self.canonical = dict(attrs).get('href')

    def handle_endtag(self, tag):
        if tag in ('script','style'):
            self.skip = False

    def handle_data(self, data):
        if not self.skip:
            self.text.append(data)


def parse(html, url):
    doc = Visible()
    doc.feed(html)
    if not doc.canonical or doc.canonical.rstrip('/') != url.rstrip('/'):
        return None
    text = ' '.join(' '.join(doc.text).split())
    header = text.partition('Bester Preis ohne Versand')[2].split('Zum Shop')[0][:400]
    eur = r'(\d[\d.]*,\d{2}\s*€)'
    quote = re.search(eur+r'.{0,135}?Auf Lager\s*'+eur+r'\s*zzgl\. Versand',header)
    history = re.search(r'30-Tage-Tief\s*'+eur+r'\s*Hoch\s*'+eur+r'\s*ohne Versand',text)
    if not quote or 'Bester Preis inkl. Versand' not in text or RETIRED_SELLER.search(header):
        return None
    total,price = map(amount, quote.groups())
    if not total or not price or not 0 <= Decimal(total)-Decimal(price) <= 30:
        return None
    return dict(total=total,price=price,low=amount(history[1]) if history else None)


def collect(cache, now, done, delay, cooldown):
    """Use one independent, rate-limited reader while direct stock checks run."""
    client = Client(delay=max(3,delay))
    client.deadline = time.monotonic()+54
    client.cooldowns['holoskop.de'] = cooldown
    try:
        # Page rotation is bounded even when the site adds new categories.
        report = catalog.update(cache, client, now, 15, done)
        pages = cache.setdefault('pages',{})
        if report['status'] in ('blocked','unavailable') or done.is_set():
            return report
        # The nine original deep links are retained for 30-day lows. Expand
        # detail coverage to newly matched products, prioritizing live quotes.
        priority = [slug for slug,_ in PRODUCTS.values()]
        priority.extend(cache.get('wanted',[]))
        selected = sorted(dict.fromkeys(priority), key=lambda x: (
            x not in {s for s,_ in PRODUCTS.values()}, pages.get(x,{}).get('retry',0)))
        for slug in [s for s in selected if pages.get(s,{}).get('retry',0)<=now][:3]:
            if done.is_set() or time.monotonic()+4 >= client.deadline:
                break
            url = ROOT + slug + '/'
            if not catalog.PATH.fullmatch(url):
                continue
            try:
                values = parse(client.text(url),url)
            except (ValueError, FetchError, OSError) as exc:
                cache['retry'] = now + (86400 if 'robots' in str(exc) or '403' in str(exc) else 3600)
                report['detail_error'] = True
                break
            pages[slug] = dict(retry=now+3*3600)
            if values:
                pages[slug].update(values,at=now)
                report['details'] = report.get('details',0)+1
        return report
    finally:
        cache['retry'] = max(cache.get('retry',0),client.cooldowns.get('holoskop.de',0))
        client.close()


def alongside(cfg, state, client, now, fetch):
    """Only the main thread touches bot state. Portal failures cannot mask a stock alert."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from copy import deepcopy
    settings = cfg.get('price_comparison',{})
    if not (isinstance(client, Client) and settings.get('enabled') and settings.get('public_holoskop')):
        return fetch(), {'status':'disabled'}
    existing = state.get('holoskop_public',{})
    if now < existing.get('retry',0):
        return fetch(), {'status':'cooldown'}
    cache = deepcopy(existing)
    cache['retry'] = now+240
    done = Event()
    with ThreadPoolExecutor(max_workers=1) as worker:
        task = worker.submit(collect,cache,now,done,client.delay,client.cooldowns.get('holoskop.de',0))
        try:
            live = fetch()
        finally:
            done.set()
        try:
            report = task.result()
        except Exception as exc:
            return live, {'status':'error','exception':type(exc).__name__}
    state['holoskop_public'] = cache
    return live, report


def coverage(state, report, now):
    cache = state.get('holoskop_public',{})
    if not cache.get('index'):
        return
    report.update(catalog.stats(cache,now))
    wanted = set()
    matched = eligible = 0
    for row in state.get('preorder_quotes',{}).values():
        if (row.get('validated_at') != now or row.get('language')!='DE' or row.get('franchise')!='Pokémon'
                or row.get('availability_status')!='in_stock' or row.get('channel')=='pickup'):
            continue
        eligible += 1
        hit = catalog.find(row,None,cache,now)
        if hit:
            matched += 1
            wanted.add(hit[0])
    cache['wanted'] = sorted(wanted)
    report.update(matched=matched, eligible=eligible, distinct=len(wanted))


def reference(row, mapping, state, now):
    if (row.get('language')!='DE' or row.get('franchise')!='Pokémon'
            or row.get('edition') not in ('unspecified',None) or row.get('channel')=='pickup'
            or row.get('preorder') or row.get('preorder_status') or row.get('availability_status')=='preorder'):
        return None
    cache = state.get('holoskop_public',{})
    hit = catalog.find(row, mapping, cache, now)
    if hit:
        slug, listing = hit
    else:
        title = row['title'] + ' ' + (row.get('variant') or '')
        packs = quantity(row,mapping)
        match = INDEX.get(key(title,'Pokémon',packs))
        if not match or (packs and match[1] and packs != match[1]):
            return None
        slug, listing = match[0], {}
    url = ROOT + slug + '/'
    detail = cache.get('pages',{}).get(slug,{})
    if not detail.get('at') or not 0 <= now-detail['at'] <= catalog.MAX_AGE:
        detail = {}
    if not listing and slug in cache.get('listings',{}):
        return dict(text=link('Holoskop öffnen',url))
    page = max((listing,detail),key=lambda p:p.get('at',0))
    if not page:
        return dict(text=link('Holoskop öffnen',url))
    stamp = datetime.fromtimestamp(page['at'],BERLIN).strftime('%d.%m. %H:%M')
    text = link('Holoskop',url)+'  '+money(page['total'])+' inkl. Versand'
    if page.get('seller'):
        text += ' bei ' + safe(page['seller'],45)
    text += ' · ' + stamp
    if detail.get('low'):
        text += ' · 30-Tage-Tief ohne Versand ' + money(detail['low'])
    return dict(text=text,total=page['total'],price=listing.get('price') if page is listing else None,
                at=page['at'])


def watch_candidate(row,cfg,state,now):
    """A verified shop may undercut a fresh, multi-offer German market floor.
    A portal quote alone never establishes stock, normal retail or an MSRP.
    """
    if (not cfg.get('price_comparison',{}).get('public_holoskop')
            or not cfg['price_comparison'].get('enabled') or row.get('shipping_cost') is None
            or row.get('availability_status') != 'in_stock' or row.get('import_costs')):
        return None
    hit = catalog.find(row,None,state.get('holoskop_public',{}),now)
    if not hit:
        return None
    slug, ref = hit
    if ref['offers'] < 3 or now-ref['at']>2*3600:
        return None
    from .retail_research import trusted_live, historical_ceiling
    from .price_comparison import region_edition
    from .tcgcheck import lookup
    quote = state.get('preorder_quotes',{}).get(row.get('product_key'))
    shop = next((s for s in cfg['shops'] if s['id']==row.get('shop') and s.get('enabled',True)),None)
    if (not quote or not shop or not trusted_live(quote,shop,cfg,now) or region_edition(row)!='standard'
            or any(row.get(k)!=quote.get(k) for k in ('shop','seller','variant_id','price','shipping_cost',
                'language','title','variant','product_type','comparison_key','description','availability_status'))):
        return None
    price = Decimal(str(row['price']))
    try:
        shipping = Decimal(str(row['shipping_cost']))
        if not shipping.is_finite() or shipping<0:
            return None
    except ArithmeticError:
        return None
    gross = Decimal(ref['total'])
    total = price+shipping
    if (total>gross*Decimal('.85') or gross-total<5 or price>Decimal(ref['price'])*Decimal('.85')
            or total>price_limit(cfg)):
        return None
    historic = historical_ceiling(row,cfg)
    portal = lookup(row,None,state,now,reviewed=cfg['price_comparison'].get('reviewed_tcgcheck_uvp',False))
    if (historic and price>historic) or (portal and portal['uvp'] and price>Decimal(portal['uvp'])):
        return None
    return dict(baseline=ref['price'],strong=False,basis_kind='holoskop_watch',
                why=f"Gesamtpreis {money(gross-total)} unter Holoskop · Marktvergleich, keine UVP.")
