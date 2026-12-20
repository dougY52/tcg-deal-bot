"""Public set tables and dated comparisons. No account or API key required."""
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
from html.parser import HTMLParser
from functools import lru_cache
from pathlib import Path
import json
import re
import unicodedata

from .http import FetchError
from .deal_details import collection_variant, pack_counts
from .product_types import format_words
from .deal_board import quantity

ROOT = 'https://www.tcgcheck.de/'
PATH = re.compile(r'(?:pokemon/set/(?:de|en)|one-piece/set/en)/(?:[a-z0-9-]{2,100}|flinke-f%C3%A4uste)/index')
CORE = ('pokemon/set/de/30-jahre/index', 'pokemon/set/de/delta-herrschaft/index')
TTL = 6 * 3600
UVP_TTL = 90 * 86400
REVIEW_FILE = Path(__file__).resolve().parents[1] / 'config' / 'tcgcheck-reviewed.json'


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
    policy = cfg.get('price_comparison', {})
    if not policy.get('enabled'):
        return {'status':'disabled'}
    if not callable(fetch) or not policy.get('public_tcgcheck'):
        if policy.get('reviewed_tcgcheck_uvp'):
            return reviewed_coverage(now,cfg.get('disabled_franchises',[]))
        return {'status':'disabled'}
    cache = state.setdefault('tcgcheck_public', {})
    pages = cache.setdefault('pages', {})
    for path in list(pages):
        if now - pages[path].get('checked',0) > 3 * 86400:
            del pages[path]
    if now < cache.get('retry',0):
        return {'status':'cooldown'}
    paths = [p for p in topics(state) if active_path(p,cfg.get('disabled_franchises',[]))]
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
    if family == 'Pokémon':
        name = format_words(name)
    text = fold(name.replace('ß', 'ss').replace('ẞ', 'SS'))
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
        text = re.sub(r'\bparadox rift\b', 'paradoxrift', text)
        text = re.sub(r'\bfusions angriff\b', 'fusionsangriff', text)
        text = re.sub(r'\bschwert (?:und )?schild(?: base)?\b', 'schwert schild', text)
        text = re.sub(r'\bkarmesin und purpur\b', 'karmesin purpur', text)
        # Keep base sets, named special editions and artwork distinct.
        if re.search(r'\b(?:delta herrschaft|30 jahre|optimale ordnung|wachsendes chaos|dunkelnacht|erhabene helden|fatale flammen|flinke fauste)\b', text):
            text = re.sub(r'\bmega entwicklung(?:en)?\b',' ', text)
        if re.search(r'\b(?:ewige rivalen|prismatische entwicklungen|151|reisegefahrten|gewalten der zeit|paldeas schicksale|sturmische funken|stellarkrone|schwarze blitze|weisse flammen|nebel der sagen|paradoxrift|obsidianflammen|entwicklungen in paldea|maskerade im zwielicht)\b', text):
            text = re.sub(r'\bkarmesin purpur\b',' ', text)
        if 'erhabene helden' in text and 'premium poster' in text:
            text = re.sub(r'\b(mega (?:guardevoir|lucario)) ex\b', r'\1', text)
        text = re.sub(r'\b(?:top trainer box|ttb|elite trainer box|etb)\b','etb',text)
        text = re.sub(r'\b(?:ultra premium(?: kollektion| collection| box)?|upc)\b','upc',text)
        text = re.sub(r'\b(?:figuren|figurinen)\b','figuren',text)
        text = re.sub(r'\b(?:kollektion|collection)\b','collection', text)
        text = re.sub(r'\bbooster (?:display|box)\b','display',text)
        if packs == 6:
            text = re.sub(r'\bboosterpaket\b','booster bundle',text)
        if 'booster bundle' in text and 'display' not in text:
            if packs and packs != 6:
                return None
            text = re.sub(r'\b6(?:er| (?:booster|booster ?packs?|packs?))\b',' ',text)
        if ('display' in text and not re.search(r'\b(tin|bundle|kit|blister|kollektion|collection)\b',text)):
            size = r'\b(18|36)(?:er| booster ?packs?| booster| packs?)?\b'
            explicit = re.findall(size, text)
            if len(set(explicit)) > 1 or (explicit and packs and int(explicit[0]) != packs):
                return None
            count = int(explicit[0]) if explicit else packs
            if count not in (18,36):
                return None
            text = re.sub(size,' ', text) + ' qty' + str(count)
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


def catalogue_key(name, family):
    # Only an unqualified Pokémon booster display means 36 boosters.
    default = (36 if family=='Pokémon' and name.casefold().endswith(' display')
               and not re.search(r'\b18(?:er)?\b',name,re.I) else None)
    return key(name, family, default)


def suspect_price(uvp, price):
    return bool(uvp and price and Decimal(price) < Decimal(uvp)*Decimal('.25'))


def build_index(pages):
    """Validate dated public observations and exclude ambiguous assignments."""
    index = {}
    for path, entry in pages.items():
        if not PATH.fullmatch(path):
            raise ValueError('Unexpected TCGCHECK source')
        date = datetime.fromisoformat(entry['checked_at'])
        if date.tzinfo is None:
            raise ValueError('TCGCHECK observation needs a timezone')
        family = 'Pokémon' if path.startswith('pokemon/') else 'One Piece'
        prefix = path.rsplit('/',2)[0] + '/'
        for name, uvp, price in entry['rows']:
            for value in ((uvp,) if price is None else (uvp,price)):
                if (not isinstance(value,str) or not re.fullmatch(r'[0-9]{1,4}\.\d{2}',value)
                        or Decimal(value) <= 0):
                    raise ValueError('Invalid TCGCHECK EUR amount')
            identity = catalogue_key(name,family)
            if identity:
                token = (prefix,identity)
                index[token] = (path,date.timestamp(),uvp,price) if token not in index else None
    return {k:v for k,v in index.items() if v}


@lru_cache(maxsize=1)
def reviewed_index():
    try:
        return build_index(json.loads(REVIEW_FILE.read_text(encoding='utf-8')))
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        # A bad optional file must not disable checkout checks for other shops.
        return {}


def active_path(path, disabled):
    return ('One Piece' if path.startswith('one-piece/') else 'Pokémon') not in disabled


def reviewed_coverage(now,disabled=()):
    rows = [item for item in reviewed_index().values()
            if active_path(item[0],disabled) and 0 <= now-item[1] <= UVP_TTL]
    return dict(status='reviewed' if rows else 'no_current_review', live=False,
                sets=len({item[0] for item in rows}), products=len(rows),
                priced=sum(1 for _,at,uvp,price in rows if now-at <= TTL and price
                           and not suspect_price(uvp,price)))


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
    if (re.search(r'\b[2-9]\d*\s*[x×]\s*(?:display|box|bundle|etb|booster\s*bundle|kollektion)\b',title,re.I)
            or re.search(r'\b(?:englisch|english|en|eng)\b' if lang=='DE' else
                         r'\b(?:deutsch|german|de|ger)\b',title,re.I)):
        return None
    packs = quantity(row, mapping)
    if family == 'Pokémon' and row.get('product_type') in ('display', 'bundle'):
        if len(pack_counts(row)) > 1 or (mapping and mapping.get('packs') and not packs):
            return None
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
            if catalogue_key(name, family) != target:
                continue
            # A stray single pack price on a display row must not become a reference.
            suspect = suspect_price(uvp,price)
            hits.append(dict(uvp=uvp, price=None if suspect else price, suspect=suspect,
                             url=ROOT+path, at=entry['at']))
    if not hits and reviewed:
        entry = reviewed_index().get((prefix, target))
        if entry:
            path, checked, uvp, price = entry
            age = now-checked
            if 0 <= age <= UVP_TTL:
                suspect = suspect_price(uvp,price)
                return dict(uvp=uvp, price=price if age <= TTL and not suspect else None,
                            suspect=suspect and age <= TTL, url=ROOT+path, at=checked,
                            reviewed=True, price_expired=age > TTL)
    return hits[0] if len(hits)==1 else None
