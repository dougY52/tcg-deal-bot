"""A second, independent reference for exact German products. Never a stock trigger."""
from datetime import datetime
from html.parser import HTMLParser
from decimal import Decimal
import re
import time

from .http import Client, FetchError
from .deal_board import money, link, BERLIN, quantity
from .tcgcheck import key, amount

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
    if not quote or 'Bester Preis inkl. Versand' not in text:
        return None
    total,price = map(amount, quote.groups())
    if not total or not price or not 0 <= Decimal(total)-Decimal(price) <= 30:
        return None
    return dict(total=total,price=price,low=amount(history[1]) if history else None)


def refresh(cfg, state, client, now):
    if not isinstance(client,Client) or not cfg.get('price_comparison',{}).get('public_holoskop'):
        return {'status':'disabled'}
    cache = state.setdefault('holoskop_public',{})
    if cache.get('retry',0)>now:
        return {'status':'cooldown'}
    pages = cache.setdefault('pages',{})
    slug = next((slug for slug,_ in PRODUCTS.values() if pages.get(slug,{}).get('retry',0)<=now),None)
    if not slug:
        return {'status':'cached'}
    cache['retry'] = now + 240
    page = pages.setdefault(slug,{})
    page['retry'] = now + 3*3600
    original = client.deadline
    url = ROOT + slug + '/'
    try:
        client.deadline = min(original,time.monotonic()+10)
        values = parse(Client.text(client,url),url)
        if values:
            page.update(values, at=now)
            status = 'ok'
        else:
            status = 'no_quote'
    except (ValueError, FetchError, OSError) as exc:
        status = str(exc) if isinstance(exc, FetchError) else 'unavailable'
        cache['retry'] = now + (86400 if 'robots.txt' in status else 3600)
    finally:
        client.deadline = original
    return dict(status=status,product=slug)


def reference(row, mapping, state, now):
    if row.get('language')!='DE' or row.get('franchise')!='Pokémon' or row.get('edition') not in ('unspecified',None):
        return None
    title = row['title'] + ' ' + (row.get('variant') or '')
    packs = quantity(row,mapping)
    match = INDEX.get(key(title,'Pokémon',packs))
    if not match or (packs and match[1] and packs != match[1]):
        return None
    slug = match[0]
    page = state.get('holoskop_public',{}).get('pages',{}).get(slug,{})
    url = ROOT + slug + '/'
    if not page.get('at') or not 0 <= now-page['at'] <= 4*3600:
        return dict(text=link('Holoskop öffnen',url))
    stamp = datetime.fromtimestamp(page['at'],BERLIN).strftime('%d.%m. %H:%M')
    text = (link('Holoskop',url)+'  '+money(page['total'])+' inkl. Versand · '+stamp)
    if page.get('low'):
        text += ' · 30-Tage-Tief ohne Versand ' + money(page['low'])
    return dict(text=text,total=page['total'])
