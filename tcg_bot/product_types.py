"""Sealed product formats; never compare a tin with a display or empty storage."""
import re
import unicodedata
from .rules import gtin_key

LABELS = {'display': 'Booster-Display', 'etb': 'Top-Trainer-Box', 'tin': 'Tin',
          'mini_tin': 'Mini-Tin', 'bundle': 'Booster-Bundle', 'collection': 'Kollektion / Box',
          'blister': 'Blister', 'box': 'Sammelbox', 'tin_display': 'Tin-Display'}
NON_SEALED = r'\b(?:live[ -]?break|stream[ -]?opening|rip[ -]?(?:and|&|n)[ -]?ship|(?:energie[ -]?karten|energy cards|common\s*/\s*uncommon).*\b(?:aus|from|in)\b|poster\s+beidseitig|maxi[ -]?poster|poster[ -]?maxi)\b'
EXCLUDED = r'\b(?:display[ -]?break|case[ -]?break|psa|bgs|cgc|graded|grading|slab|gem mint|acryl\w*|acrylic\w*|sleeves?|(?:binder|ordner|portfolio|sticker)(?![ -]*(?:kollektion|collection)\b)|leere?s?|empty|opened|geöffnet|unsealed|repack|proxy|fake|break|live[ -]?stream|rip(?:pen)?|decks?|deckbox|storage|aufbewahrung\w*|storagebox|boxbreak|case|hülle\w*|schutz\w*|beschädigt|damaged|einzelkarte\w*|single cards?|gebraucht|refurbished|b-ware|mystery|schutzbox|boxschutz|(?:playmat|spielunterlage)(?![ -]*(?:collection|kollektion)\b)|kartenalbum|(?<!selection )album|figur(?:en)?[ -]?(?:set|pack)|deck[ -]box|leerbox|ohne[ -](?:inhalt|karten|booster)|überraschung)\b'


def format_words(title):
    """Unify retail spellings without removing set, size or edition qualifiers."""
    title = re.sub(r'\bbooster[ -]?(?:bundle|bündel|buendel|bundel)\b', 'Booster Bundle', title, flags=re.I)
    title = re.sub(r'\bbooster(display|box)\b', r'Booster \1', title, flags=re.I)
    title = re.sub(r'\b(ultra|super)premium', r'\1 Premium', title, flags=re.I)
    return re.sub(r'\bpremium(kollektion|collection)\b', r'Premium \1', title, flags=re.I)


def product_kind(title):
    title = format_words(title)
    if re.search(EXCLUDED, title, re.I) or re.search(NON_SEALED, title, re.I):
        return None
    if re.search(r'\b(?:tin(?:s)?[ -]?(?:stapel|stack|tower|turm)|mini[ -]?tins[ -]+box|[2-9]\d*\s*[x×]\s*(?:mini[ -]?)?tins?)\b',title,re.I):
        return None
    if re.search(r'\b(?:mini[ -]?)?tin(?:s|[ -]box)?[ -]display\b',title,re.I):
        # Only the named full unit, never an unspecified tin from a display.
        if (re.search(r'\b(?:[4-9]|1\d|2[04])\s*(?:mini[ -]?)?tins\b',title,re.I)
                and not re.search(r'\b(?:aus|from|einzeln|zufall|random|sortiert)\b',title,re.I)):
            return 'tin_display'
        return None
    if re.search(r'\b(?:etb|ttb|top[ -]?trainer|elite[ -]?trainer)\b',title,re.I) and re.search(r'\btins?\b',title,re.I):
        return None
    if re.search(r"\b(?:collector['’]?s?[ -]selection|premium[ -]pack(?:[ -]set)?|poster[ -]collektion)\b", title, re.I) and not re.search(r'\bdisplay\b',title,re.I):
        return 'collection'
    # Bulk assortments must not masquerade as a single tin/ETB.
    if re.search(r'\b(?:[2-9]|[1-9]\d+)\s*[x×]\s*(?:.{0,80}?\bbooster bundle|booster[ -]?(?:box|display)|'
                 r'display|upc|(?:ultra[ -]?|super[ -]?)?premium[ -]?(?:kollektion|collection))\b'
                 r'|\bbooster bundle\s*[x×]\s*\d+', title, re.I):
        return None
    container = r'tins?|top[ -]?trainer|elite[ -]?trainer|\betb\b|\bttb\b|blister|bundle|kollektion|collection'
    if re.search(r'display', title, re.I) and re.search(container, title, re.I):
        return None
    if re.search(r'\b(?:upc|u[.]p[.]c|ultra[ -]?premium[ -]?(?:box|set|kollektion|collection)|super[ -]?premium[ -]?(?:box|set|kollektion|collection)|premium[ -]?tournament[ -]?(?:collection|kollektion)|premium[ -]?pack[ -]?set|premium[ -]?trainer[ -]?box)\b',title,re.I):
        return 'collection'
    for kind, pattern in [('etb', r'top[ -]?trainer|elite[ -]?trainer|\betb\b|\bttb\b'),
                          ('mini_tin', r'mini[ -]?tin'), ('tin', r'\btin(?:s|[ -]?box)?\b'),
                          ('bundle', r'booster[ -]?(?:bundle|bündel)|boosterpaket'),
                          ('blister', r'blister|check[ -]?lane'), ('collection', r'kollektion|collection|premium[ -]?box'),
                          ('display', r'display|booster[ -]?box'), ('box', r'\bbox\b|sammelbox|geschenkbox|spezialbox|kollektionsbox|collector.s?[ -]?chest|sammler(?:koffer|truhe)|sammelkoffer|adventskalender|feiertagskalender|holiday[ -]?calendar|build[ &-]+(?:and[ -]+)?battle[ -]stadium')]:
        if re.search(pattern, title, re.I):
            return kind
    return None


def product_token(offer, kind):
    code = gtin_key(offer.get('gtin'))
    # Include selected variant even for duplicated supplier barcodes.
    title = format_words(offer['title'] + ' ' + offer.get('variant', ''))
    title = ''.join(c for c in unicodedata.normalize('NFKD', title.casefold()) if not unicodedata.combining(c))
    title = re.sub(r'\b(?:default title|vorbestellung|pre[ -]?order|deutsch|german|englisch|english|eng|ger|de|en|sealed|ovp)\b', ' ', title)
    title = re.sub(r'\d{1,2}\.\d{1,2}\.\d{4}|\d{4}-\d{2}-\d{2}', ' ', title)
    title = re.sub(r'[^a-z0-9]+', ' ', title).strip()
    # Assorted tins/ETBs may reuse an EAN for different artwork. Preserve the
    # named motif, normalizing format words/order, rather than pooling variants.
    motif = re.sub(r'\b(?:pokemon|tin|tins|mini|box|top|trainer|elite|etb|ttb|tcg)\b', ' ', title)
    motif = ' '.join(sorted(motif.split())) if kind in ('tin', 'mini_tin', 'etb','blister','tin_display') else ''
    # Full named product stays conservative when a barcode is absent.
    variant = offer.get('variant', '')
    variant = '' if variant in ('', 'Default Title') else re.sub(r'[^a-z0-9]+', ' ', variant.casefold()).strip()
    return kind + ':' + ('gtin:' + code + (':' + motif if motif else '') + (':' + variant if variant else '') if code else 'name:' + title)


def single_pack_variant(variant):
    """A shared display/booster product title does not describe the selected SKU."""
    value = variant.strip().casefold()
    return bool(re.fullmatch(r'(?:single |einzel)?(?:booster(?: ?pack)?|pack)(?:\s*\([^)]*\))?', value)
                or re.search(r'\b1\s*(?:[x×]\s*)?(?:booster|pack)\b|einzelbooster|single booster', value))
