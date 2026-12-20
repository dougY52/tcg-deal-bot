"""Public set price tables only. No account, private endpoints or API key."""
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from html.parser import HTMLParser
from functools import lru_cache
import re
import unicodedata

from .http import FetchError
from .deal_details import collection_variant
from .deal_board import quantity

ROOT = 'https://www.tcgcheck.de/'
PATH = re.compile(r'(?:pokemon/set/(?:de|en)|one-piece/set/en)/[a-z0-9-]{2,100}/index')
CORE = ('pokemon/set/de/30-jahre/index', 'pokemon/set/de/delta-herrschaft/index')
TTL = 6 * 3600
# Dated UVP only, manually checked on the public product tables. No offers,
# seller availability, or background refresh implied by these fallback values.
REVIEWED = {
    CORE[0]: {
        '30 Jahre Ditto Premium Kollektion':'46.99', '30 Jahre Figuren Kollektion Mew':'35.99',
        '30 Jahre Figuren Kollektion Mewtu':'35.99', '30 Jahre Psiana Ultra Premium Kollektion':'199.99',
        '30 Jahre Nachtara Ultra Premium Kollektion':'199.99', '30 Jahre Poster Kollektion':'23.99',
        '30 Jahre Top Trainer Box':'54.99', '30 Jahre Booster Bundle':'29.99',
        '30 Jahre Evoli 2er Blister':'12.99', '30 Jahre Ordner Kollektion':'46.99',
        '30 Jahre Pokemon Center Top Trainer Box':'61.99',
        '30 Jahre Lucario Tech Sticker Kollektion':'19.99', '30 Jahre Alola Kokowei Tech Sticker Kollektion':'19.99',
        **{'30 Jahre '+motif+' Mini Tin':'13.99' for motif in
           ('Lapras','Lavados','Mew','Mewtu','Nachtara','Pikachu','Psiana','Quajutsu','Riffex','Zapdos')},
    },
    CORE[1]: {
        'Delta Herrschaft Display':'179.99','Delta Herrschaft 18er Display':'89.82',
        'Delta Herrschaft Booster Bundle':'29.99','Delta Herrschaft Blister Jurob':'15.99',
        'Delta Herrschaft Top Trainer Box':'54.99','Delta Herrschaft Pokemon Center Top Trainer Box':'61.99',
    },
}
REVIEWED_AT = datetime(2026,12,20,tzinfo=timezone.utc).timestamp()


def fold(value):
    text = unicodedata.normalize('NFKD', value.casefold()).encode('ascii', 'ignore').decode()
    return re.sub('[^a-z0-9]+', ' ', text).strip()


def amount(value):
    value = ' '.join(value.split())
    if not re.fullmatch(r'(?:[1-9]\d{0,2}(?:\.\d{3})*|\d+),\d\d\s*€', value):
        return None
    price = Decimal(value.replace('.', '').replace(',', '.').strip(' €'))
    return str(price) if 0 < price < 10000 else None


class Table(HTMLParser):
    """Read only the three visible columns headed Produkt, UVP, Preis."""
    def __init__(self):
        super().__init__()
        self.active = False
        self.cells = []
        self.rows = []
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == 'table':
            self.active = False
        elif tag == 'tr':
            self.cells = []
        elif tag in ('td','th'):
            self.cell = []
        elif tag == 'br' and self.cell is not None:
            self.cell.append(' ')

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ('td','th') and self.cell is not None:
            self.cells.append(' '.join(''.join(self.cell).split()))
            self.cell = None
        if tag == 'table':
            self.active = False
        if tag != 'tr' or len(self.cells) != 3:
            return
        if [fold(x) for x in self.cells] == ['produkt','uvp','preis']:
            self.active = True
        elif self.active:
            name, uvp, price = self.cells
            uvp, price = amount(uvp), amount(price)
            if (uvp or price) and 3 < len(name) < 170:
                self.rows.append([name,uvp,price])


def parse(html):
    parser = Table()
    parser.feed(html)
    parser.close()
    return parser.rows


def topics(state):
    """Choose named sets that occur in the watch. No arbitrary shop-supplied URLs."""
    names = state.get('cardmarket_names', {})
    de = names.get('pokemon', {}).get('aliases', {})
    op = names.get('op', {}).get('aliases', {})
    choices = {('Pokémon','DE'):set(de), ('Pokémon','EN'):set(de.values()),
               ('One Piece','EN'):set(op.values())}
    counts = Counter()
    seen = set()
    for data in (state.get('preorder_quotes', {}), state.get('daily_price_overview', {}).get('offers', {})):
        for key, row in data.items():
            pair = row.get('franchise'), row.get('language')
            if pair not in choices or key in seen:
                continue
            seen.add(key)
            text = ' ' + fold(row.get('title','')) + ' '
            name = max((x for x in choices[pair] if len(x) >= 3 and ' '+x+' ' in text),
                       key=len, default=None)
            if pair[0] == 'One Piece':
                name = op.get(row.get('set_code'), name)
            if name:
                prefix = 'pokemon' if pair[0] == 'Pokémon' else 'one-piece'
                slug = fold(name).replace(' ', '-')
                path = f'{prefix}/set/{pair[1].lower()}/{slug}/index'
                if PATH.fullmatch(path):
                    counts[path] += 1
    return list(dict.fromkeys([*CORE, *(k for k,_ in counts.most_common(45))]))


def refresh(cfg, state, client, now):
    """At most one anonymous set page per run. Back off on errors or site limits."""
    fetch = getattr(client, 'public_tcgcheck', None)
    if not callable(fetch) or not cfg.get('price_comparison',{}).get('public_tcgcheck') or not cfg['price_comparison'].get('enabled'):
        return {'status':'disabled'}
    cache = state.setdefault('tcgcheck_public', {})
    pages = cache.setdefault('pages', {})
    for path in list(pages):
        if now - pages[path].get('checked',0) > 3 * 86400:
            del pages[path]
    if now < cache.get('retry',0):
        return {'status':'cooldown'}
    paths = topics(state)
    due = [p for p in paths if now >= pages.get(p,{}).get('retry',0)]
    if not due:
        return {'status':'cached', 'sets':len(pages)}
    path = due[0]
    cache['retry'] = now + 240
    entry = pages.setdefault(path,{})
    entry.update(checked=now, retry=now+TTL)
    try:
        html = fetch(ROOT + path)
        rows = parse(html)
        if not rows:
            entry['status'] = 'no_table'
            cache['retry'] = now + 3600
        else:
            entry.update(rows=rows, at=now, status='ok', retry=now+(3600 if path in CORE else 4*3600))
    except (FetchError, ValueError, TimeoutError, OSError) as exc:
        error = str(exc)
        entry['status'] = error if isinstance(exc, FetchError) else 'unavailable'
        if error == 'HTTP 404':
            entry['retry'] = now + 86400
        else:
            cache['retry'] = now + (86400 if 'robots.txt' in error else 3600)
    return dict(status=entry['status'], path=path, products=len(entry.get('rows', [])), sets=len(pages))


@lru_cache(maxsize=8192)
def key(name, family, packs=None):
    text = fold(name)
    if re.search(r'\b(?:zufall\w*|random|sortiert|assorted|case|auswahl|teilzahlung|gebraucht|repack|beschaedigt|beschadigt)\b',text):
        return None
    if family == 'Pokémon':
        text = re.sub(r'\bpokemon center\b', 'pokecenter', text)
        text = re.sub(r'\b(?:pokemon|pok|pkm|pkmn|sammelkartenspiel|karten|me0?[0-9]+(?: 5)?|sv0?[0-9]+|swsh[0-9]+)\b',' ',text)
        if '30 jahre' in text:
            text = re.sub(r'\b(?:30c|anniversary|2026)\b', ' ', text)
            text = re.sub(r'\btin box\b','tin',text)
            text = re.sub(r'\btin 2 nacht\b','tin nacht',text)
            if 'quajutsu' in text and 'tin' in text:
                text = re.sub(r'\bnacht\b',' ',text)
            if 'feelinara' in text and 'tin' in text:
                text = re.sub(r'\btag\b',' ',text)
            if 'upc' in text or 'ultra premium' in text:
                if 'psiana' in text:
                    text = re.sub(r'\b(?:tag|ex)\b',' ',text)
                if 'nachtara' in text:
                    text = re.sub(r'\b(?:nacht|ex)\b',' ',text)
        if re.search(r'\b(?:delta herrschaft|30 jahre|ewige rivalen|prismatische entwicklungen)\b',text):
            text = re.sub(r'\b(?:mega entwicklung(?:en)?|karmesin (?:und )?purpur)\b',' ', text)
        text = re.sub(r'\b(?:top trainer box|ttb|elite trainer box|etb)\b','etb',text)
        text = re.sub(r'\b(?:ultra premium(?: kollektion| collection| box)?|upc)\b','upc',text)
        text = re.sub(r'\b(?:figuren|figurinen)\b','figuren',text)
        text = re.sub(r'\b(?:kollektion|collection)\b','collection', text)
        text = re.sub(r'\bbooster (?:display|box)\b','display',text)
        text = re.sub(r'\bboosterbundle\b','booster bundle',text)
        if 'booster bundle' in text:
            if packs and packs != 6:
                return None
            text = re.sub(r'\b6 booster(?:packs?)?\b',' ',text)
        if 'display' in text and 'tin' not in text:
            explicit = re.findall(r'\b(18|36)(?:er| booster)?\b', text)
            if explicit and packs and any(int(x)!=packs for x in explicit):
                return None
            count = int(explicit[0]) if explicit else packs
            if count not in (18,36):
                return None
            text = re.sub(r'\b(?:18|36)(?:er| booster)?\b',' ', text) + ' qty' + str(count)
        if 'blister' in text:
            text = re.sub(r'\b(?:3er|3 pack) blister jurob\b','blister jurob',text)
            text = re.sub(r'\b(\d+) pack blister\b',r'\1er blister',text)
    elif family == 'One Piece':
        text = re.sub(r'\b(?:one piece|card game|op ?\d+|eb ?\d+|prb ?\d+)\b',' ',text)
        text = re.sub(r'\b(?:booster display|display|booster box)\b','boosterbox',text)
    else:
        return None
    text = re.sub(r'\b(?:default title|de|en|deutsch|englisch|german|english|ger|eng|sealed|ovp|tcg|vorbestellung|preorder|pre order|neu)\b',' ',text)
    return tuple(sorted(set(text.split()))) or None


def lookup(row, mapping, state, now, reviewed=False):
    from .price_comparison import region_edition
    family = row.get('franchise')
    lang = row.get('language')
    if (family not in ('Pokémon','One Piece') or lang not in ('DE','EN')
            or region_edition(row) != 'standard' or collection_variant(row) == 'ambiguous'
            or row.get('edition') not in ('unspecified',None)):
        return None
    prefix = ('pokemon' if family=='Pokémon' else 'one-piece') + '/set/' + lang.lower() + '/'
    title = row['title'] + ' ' + (row.get('variant') or '')
    packs = quantity(row, mapping)
    target = key(title, family, packs)
    if not target:
        return None
    if row.get('product_type') == 'display' and family == 'One Piece' and packs != 24:
        return None
    if family == 'Pokémon' and '30' in target and 'jahre' in target:
        expected = 8 if 'ditto' in target else 5 if 'figuren' in target else 2 if 'evoli' in target and 'blister' in target else None
        if expected and packs and packs != expected:
            return None
    hits = []
    for path, entry in state.get('tcgcheck_public', {}).get('pages', {}).items():
        if not PATH.fullmatch(path) or not path.startswith(prefix) or not 0 <= now-entry.get('at',0) <= TTL:
            continue
        for name, uvp, price in entry.get('rows', []):
            default = (36 if family=='Pokémon' and 'display' in name.casefold()
                       and not re.search(r'\b18(?:er)?\b',name,re.I) else None)
            if key(name, family, default) != target:
                continue
            # A stray single pack price on a display row must not become a reference.
            suspect = bool(uvp and price and Decimal(price) < Decimal(uvp)*Decimal('.25'))
            hits.append(dict(uvp=uvp, price=None if suspect else price, suspect=suspect,
                             url=ROOT+path, at=entry['at']))
    if not hits and reviewed and family == 'Pokémon' and lang == 'DE' and 0 <= now-REVIEWED_AT <= 90*86400:
        for path,products in REVIEWED.items():
            for name,uvp in products.items():
                packs = 36 if name.endswith(' Display') and '18er' not in name else None
                if key(name, family, packs) == target:
                    hits.append(dict(uvp=uvp,price=None,suspect=False,url=ROOT+path,at=REVIEWED_AT,reviewed=True))
    return hits[0] if len(hits)==1 else None
