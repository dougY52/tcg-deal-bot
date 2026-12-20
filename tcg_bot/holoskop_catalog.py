"""Public German sealed-product category pages, excluding individual boosters."""
import re
import time
from decimal import Decimal
from functools import lru_cache
from html.parser import HTMLParser
from urllib.parse import urljoin

from .deal_board import quantity
from .deal_details import pack_counts, collection_variant
from .http import FetchError
from .retired_sources import SELLER as RETIRED_SELLER
from .tcgcheck import key, amount, fold

HOST = 'https://holoskop.de/'
CATEGORIES = ('kollektionen', 'displays', 'booster-bundles', 'top-trainer-boxen', 'tins', 'blister')
PATH = re.compile(r'https://holoskop\.de/produkt/deutsch/([a-z0-9][a-z0-9-]{1,190})/?')
MAX_AGE = 4*3600
EUR = r'(\d[\d.]*,\d{2}\s*€)'
PRICE = re.compile(EUR + r'(?:\s*\d[\d.]*,\d{2}\s*€\s*pro Booster)?\s*(inkl|zzgl)\.\s*Versand bei (.{1,120}?)\s*·\s*(\d+) von (\d+) lieferbar',re.I)


def page_url(category, page):
    if category not in CATEGORIES or not 1 <= page <= 16:
        raise ValueError('Unknown category page')
    return HOST+'deutsche-pokemon-'+category+'/' + (f'?page={page}' if page>1 else '')


class Cards(HTMLParser):
    """Stop at each heading, including unrecognized products, to isolate prices."""
    def __init__(self):
        super().__init__()
        self.cards = []
        self.anchor = None
        self.heading = self.skip = False
        self.meta = []

    def handle_starttag(self, tag, attrs):
        if tag in ('style','script','template'):
            self.skip = True
        if self.skip:
            return
        if tag == 'a':
            href = dict(attrs).get('href') or ''
            match = PATH.fullmatch(urljoin(HOST,href)) if len(href)<300 else None
            self.anchor = match[1] if match else None
            if self.heading:
                self.cards[-1][0] = self.anchor
        if tag in ('h1','h2','h3','h4','footer'):
            self.heading = tag == 'h3'
            self.cards.append([self.anchor if self.heading else None, [], []])

    def handle_endtag(self, tag):
        if tag in ('style','script','template'):
            self.skip = False
        if tag == 'a':
            self.anchor = None
        if tag == 'h3':
            self.heading = False

    def handle_data(self, data):
        if self.skip:
            return
        if self.cards:
            self.cards[-1][1 if self.heading else 2].append(data)
        self.meta.append(data)


def quote(text):
    """The cheapest shipped offer and cheapest article may use different sellers."""
    values = PRICE.findall(text)
    if len(values) != 2 or 'Vorbestellung' in text or 'Keine Angebote' in text:
        return None
    (gross, a, shop, live, count), (item, b, item_shop, other, n) = values
    if RETIRED_SELLER.search(shop) or RETIRED_SELLER.search(item_shop):
        return None
    price, total = amount(item), amount(gross)
    if (a.lower() != 'inkl' or b.lower() != 'zzgl' or (live,count) != (other,n)
            or not 0 < int(live) <= int(count) or not price or not total
            or not 0 <= Decimal(total)-Decimal(price) <= 35):
        return None
    return dict(total=total,price=price,offers=int(live),seller=shop.strip()[:65])


def parse(html, page):
    doc = Cards()
    doc.feed(html)
    doc.close()
    text = ' '.join(' '.join(doc.meta).split())
    pages = re.search(r'Seite (\d+) von (\d+)',text)
    if pages and int(pages[1]) != page:
        raise ValueError('Wrong page')
    if not pages and page != 1:
        raise ValueError('Missing page identity')
    rows = {}
    recognized = False
    for slug, title, tokens in doc.cards:
        name = ' '.join(' '.join(title).split())
        if not slug or not 3 < len(name) < 225:
            continue
        body = ' '.join(' '.join(tokens).split())[:650]
        prices = quote(body)
        recognized |= bool(prices or (RETIRED_SELLER.search(body) and len(PRICE.findall(body)) == 2))
        rows[slug] = dict(name=name, **(prices or {}))
    if not rows or len(rows)>60 or (not recognized
            and 'inkl. Versand bei' in text):
        raise ValueError('Unrecognized price layout')
    return rows, min(16,int(pages[2])) if pages else 1


@lru_cache(maxsize=8192)
def signature(title, category, packs, portal=False):
    # Remove printed set abbreviations only from portal headings. Keep artwork,
    # named editions, PC/standard and product class in the comparison.
    if portal:
        title = re.sub(r'\s*\([A-Z0-9]{2,6}\)\s*$', '', title)
    text = fold(title)
    if re.search(r'\b(?:englisch|english|japanisch|franzosisch|mixed|lot|setpreis|defekt|beschadigt|b ware|auswahl|zufall\w*|random|sortiert|assorted|case|repack|bespielt|geoffnet|import|ohne|leer|[2-9]\d* x)\b', text):
        return None
    text = re.sub(r'\b(?:deu|original|default title|versiegelt|kp ?\d{1,2})\b', ' ', text)
    text = re.sub(r'\bkarmesin und purpur\b','karmesin purpur',text)
    if re.search(r'\b(?:dunkelnacht|erhabene helden|optimale ordnung|fatale flammen|wachsendes chaos|flinke fauste)\b', text):
        text = re.sub(r'\bmega entwicklung(?:en)?\b',' ',text)
    if re.search(r'\b(?:151|schwarze blitze|weisse flammen|reisegefahrten|stellarkrone|nebel der sagen|paldeas schicksale|paradoxrift|obsidianflammen|entwicklungen in paldea|gewalten der zeit|maskerade im zwielicht)\b', text):
        text = re.sub(r'\bkarmesin purpur\b',' ',text)
    text = re.sub(r'\b(?:tin box|tinbox)\b','tin',text)
    text = re.sub(r'\b(?:boosterbox|boosterdisplay)\b','display',text)
    text = re.sub(r'\b(?:boosterbundel|boosterbundles)\b','booster bundle',text)
    text = re.sub(r'\b(?:toptrainerbox|top trainerbox)\b','etb',text)
    text = re.sub(r'\b(\d+) (?:pack|er) blister\b',r'\1er blister',text)
    text = re.sub(r'\s+', ' ', text).strip()
    if category == 'displays':
        if portal and not packs:
            packs = 36
        if packs not in (18,36):
            return None
    if category == 'booster-bundles' and packs and packs != 6:
        return None
    if category == 'blister':
        count = re.search(r'\b(\d+)er blister\b',text)
        if count and packs and int(count[1]) != packs:
            return None
    tokens = key(text,'Pokémon',packs)
    if not tokens or not set(tokens)-{'etb','tin','mini','collection','booster','bundle','display','qty18','qty36','upc','blister','box'}:
        return None
    return category+'|'+' '.join(tokens)


KIND = {'display':'displays','etb':'top-trainer-boxen','bundle':'booster-bundles',
        'tin':'tins','mini_tin':'tins','collection':'kollektionen','box':'kollektionen','blister':'blister'}


def identify(row, mapping=None):
    if (row.get('franchise')!='Pokémon' or row.get('language')!='DE'
            or row.get('edition') not in ('unspecified',None) or row.get('channel')=='pickup'
            or row.get('preorder') or row.get('preorder_status') or row.get('availability_status')=='preorder'
            or collection_variant(row)=='ambiguous' or len(pack_counts(row))>1):
        return None
    category = KIND.get(row.get('product_type') or row.get('product_kind'))
    if category:
        title = row['title']+' '+(row.get('variant') or '')
        return signature(title,category,quantity(row,mapping))


def find(row, mapping, cache, now):
    index = cache.get('index')
    if not index:
        return None
    slug = index.get(identify(row,mapping))
    entry = cache.get('listings',{}).get(slug)
    if (entry and entry.get('total') and not RETIRED_SELLER.search(entry.get('seller',''))
            and 0 <= now-entry['at'] <= MAX_AGE
            and PATH.fullmatch(HOST+'produkt/deutsch/'+slug+'/')):
        packs = quantity(row,mapping)
        if not (entry.get('packs') and packs and entry['packs'] != packs):
            return slug, entry
    return None


def rebuild(cache, now):
    listings = cache.setdefault('listings',{})
    index = {}
    for slug, row in list(listings.items()):
        if not 0 <= now-row['at'] <= MAX_AGE:
            del listings[slug]
            continue
        name = row['name']
        packs = quantity(dict(title=name, product_type='blister' if row['cat']=='blister' else ''))
        row['packs'] = packs
        code = signature(name,row['cat'],packs,True)
        if code:
            index[code] = slug if code not in index else None
    cache['index'] = index


def update(cache, client, now, budget, done):
    pages = cache.setdefault('categories',{})
    listings = cache.setdefault('listings',{})
    checked = 0
    failures = 0
    status = 'cached'
    for _ in range(budget):
        if done.is_set() or time.monotonic()+3 >= client.deadline:
            break
        due = []
        for cat in CATEGORIES:
            route = pages.setdefault(cat,{'count':1,'seen':{}})
            for page in range(1,route['count']+1):
                if route.get('retry',{}).get(str(page),0)>now:
                    continue
                last = route['seen'].get(str(page))
                if last is None or now-last >= 2*3600:
                    due.append((last or 0,page,CATEGORIES.index(cat),cat))
        if not due:
            break
        _,page,_,cat = min(due)
        route = pages[cat]
        url = page_url(cat,page)
        try:
            html = client.text(url)
            rows,count = parse(html,page)
        except ValueError:
            failures += 1
            status = 'layout_changed'
            route.setdefault('retry',{})[str(page)] = now+3600
            if failures >= 3:
                break
            continue
        except (FetchError,OSError) as exc:
            status = 'blocked' if '403' in str(exc) or 'robots' in str(exc) else 'unavailable'
            cache['retry'] = now + (86400 if status=='blocked' else 3600)
            break
        route['seen'][str(page)] = now
        route.get('retry',{}).pop(str(page),None)
        route['count'] = count
        for slug,old in list(listings.items()):
            if old['cat']==cat and (old['page']==page or old['page']>count):
                del listings[slug]
        for slug,values in rows.items():
            listings[slug] = dict(values,cat=cat,page=page,at=now)
        checked += 1
        status = 'partial' if failures else 'ok'
    rebuild(cache,now)
    return dict(stats(cache,now),status=status,fetched=checked)


def stats(cache, now):
    pages = cache.get('categories',{})
    listings = {s:r for s,r in cache.get('listings',{}).items() if 0 <= now-r['at'] <= MAX_AGE}
    return {'products':len(listings),
            'priced':sum(bool(row.get('total')) for row in listings.values()),
            'pages':sum(1 for v in pages.values() for p,t in v['seen'].items()
                        if int(p)<=v['count'] and 0 <= now-t <= MAX_AGE),
            'expected':sum(v['count'] for v in pages.values())}
