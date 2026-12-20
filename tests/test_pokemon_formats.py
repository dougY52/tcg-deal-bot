import unittest
from datetime import datetime
from unittest.mock import patch

import test_preorders as fixtures
import test_fast_lane as fast
from tcg_bot import cardmarket_catalog, fast_watch, holoskop_catalog, preorders, tcgcheck
from tcg_bot.__main__ import load_config
from tcg_bot.deal_board import quantity
from tcg_bot.market import normalize
from tcg_bot.product_types import product_kind


NOW = datetime.fromisoformat('2026-12-20T23:00:00+00:00').timestamp()


class PokemonFormats(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config('config/config.json')
        self.cfg['market']['allowed_product_types'] = self.cfg['fast_watch']['allowed_product_types']

    def offer(self, title, packs=None, key='one'):
        return dict(title='Pokémon '+title+' DE', variant='Default Title',
                    description=f'{packs} Booster' if packs else '', shop='feenturm', key=key,
                    variant_id=key, seller='Feenturm', seller_verified=True, available=True,
                    price='249.99', currency='EUR', url='https://feenturm.de/products/product')

    def test_exact_formats_and_reviewed_references(self):
        for name, count, group, uvp in [
                ('Mega-Entwicklung Fatale Flammen 18er Boosterdisplay', 18, 'display', '89.82'),
                ('Dunkelnacht Boosterbox (36 Packs)', 36, 'display', '179.99'),
                ('Flinke Fäuste Display', 36, 'display', '179.99'),
                ('Fusionsangriff Display', 36, 'display', '179.64'),
                ('Schwert & Schild Display', 36, 'display', '179.64'),
                ('Karmesin & Purpur Paradoxrift Boosterbündel', 6, 'bundle', '29.99'),
                ('151 Booster-Bündel', 6, 'bundle', '29.99'),
                ('Erhabene Helden Boosterbundle', 6, 'bundle', '29.99'),
                ('Mega-Glurak-X-ex Ultrapremiumkollektion', None, 'premium', '169.99'),
                ('Erhabene Helden Premium-Poster-Kollektion Mega-Lucario-ex', None, 'premium', '59.99'),
                ('Celebrations UPC', None, 'premium', '169.99')]:
            with self.subTest(name=name):
                offer = self.offer(name, count)
                row, error = preorders.identity(offer, self.cfg)
                self.assertIsNone(error)
                self.assertEqual(fast_watch.pokemon_focus(offer), group)
                self.assertEqual(quantity(row), count)
                self.assertEqual(normalize(offer, self.cfg)[0]['packs'], count)
                match = tcgcheck.lookup(row, None, {}, NOW, reviewed=True)
                self.assertEqual(match['uvp'], uvp)
                self.assertIsNone(tcgcheck.lookup(row, None, {}, NOW+tcgcheck.UVP_TTL, reviewed=True))
                self.assertIsNone(tcgcheck.lookup(row | dict(language='EN'), None, {}, NOW, reviewed=True))

    def test_no_mixed_or_ambiguous_prices(self):
        for name in ('2x 151 Boosterbundle', '2x Boosterbündel', '151 Booster-Bündel Display',
                     'Glurak Premium-Kollektion Case', '2x UPC', 'Leere Boosterbox'):
            with self.subTest(name=name):
                self.assertIsNone(product_kind(name))
        for name, count in [('Dunkelnacht 18er Display', 36), ('Dunkelnacht Display', None),
                            ('Dunkelnacht 18er / 36er Display', 36), ('151 Boosterbundle', 12),
                            ('Erhabene Helden Premium Poster Kollektion Zufall', None),
                            ('Mega-Glurak-X-ex Super-Premium-Kollektion', None)]:
            row, _ = preorders.identity(self.offer(name, count), self.cfg)
            self.assertIsNone(tcgcheck.lookup(row, None, {}, NOW, reviewed=True), name)
        self.assertNotEqual(cardmarket_catalog.canonical('Glurak ex Premium Kollektion', 6, {}),
                            cardmarket_catalog.canonical('Glurak ex Superpremiumkollektion', 6, {}))
        self.assertEqual(cardmarket_catalog.form('151 Boosterbundle DE', 6), 'bundle')

    def test_holoskop_tracks_fresh_unique_variants_only(self):
        cache = {'listings': {}}
        for slug, title, cat in [
                ('a', 'Paradoxrift 18er Display (PAR)', 'displays'),
                ('b', 'Paradoxrift Display (PAR)', 'displays'),
                ('wht', 'Weiße Flammen Booster-Bundle (WHT)', 'booster-bundles'),
                ('d', 'Mega-Glurak-X-ex Ultra-Premium-Kollektion', 'kollektionen'),
                ('e', 'Premium-Kollektion (zufälliges Motiv)', 'kollektionen')]:
            cache['listings'][slug] = dict(name=title, cat=cat, at=NOW, page=1)
        cache['listings']['wht'].update(price='25.00', total='30.00')
        holoskop_catalog.rebuild(cache, NOW)
        counts = holoskop_catalog.stats(cache, NOW)['pokemon_de']
        self.assertEqual([counts[g]['products'] for g in ('display','bundle','premium')], [2,1,1])
        self.assertEqual(counts['bundle']['priced'], 1)
        row, _ = preorders.identity(self.offer('Weisse Flammen Boosterbündel', 6), self.cfg)
        self.assertEqual(holoskop_catalog.find(row, None, cache, NOW)[0], 'wht')
        self.assertIsNone(holoskop_catalog.find(row, None, cache, NOW+holoskop_catalog.MAX_AGE+1))

    def test_busy_queue_keeps_changes_and_rotates_each_category(self):
        cfg = self.cfg
        cfg['fast_watch']['quotas'][2] = 12
        state = {}
        stock = [self.offer('Beispiel Tin', key=str(i)) for i in range(25)]
        names = ['Fatale Flammen Display', '151 Boosterbundle', 'Lilly Premium-Turnierkollektion']
        targets = [self.offer(name, key='z'+str(i)) for i,name in enumerate(names)]
        fast_watch.remember(stock+targets, cfg, state, NOW-7200)
        state['fast_targets']['1']['signal_at'] = NOW
        selected = fast_watch.select(cfg, state, NOW)
        self.assertEqual(len(selected), 12)
        self.assertEqual(selected[0]['key'], '1')
        self.assertTrue(all(o in selected for o in targets))
        report = fast_watch.coverage(cfg, state, selected, {'z1': (None, 'timeout')})
        self.assertEqual(report['pokemon_de']['bundle'], dict(eligible=1, attempted=1, confirmed=0))
        state['fast_targets']['z2']['retry_after'] = NOW+60
        self.assertNotIn(targets[2], fast_watch.select(cfg, state, NOW))


class SimulatedCheckout(unittest.TestCase):
    run_fast = fast.FastLane.run_fast

    def setup_product(self, name, packs):
        fixtures.Preorders.setUp(self)
        self.cfg.update(price_change_alerts=True, use_personal_limits=False)
        self.cfg['price_comparison']['reviewed_tcgcheck_uvp'] = False
        self.client.product.update(title='Pokémon '+name+' DE', description=f'{packs} Booster')
        self.offer.update(title=self.client.product['title'], description=f'{packs} Booster')
        self.client.button = '<button>Add to cart</button>'

    def tick(self, cents, offset):
        self.client.product['variants'][0]['price'] = cents
        return self.run_fast(fixtures.NOW+offset)[1]

    def test_one_cent_once_per_variant_and_no_sold_out(self):
        for title, count in [('Dunkelnacht 18er Display', 18), ('151 Boosterbündel', 6),
                             ('Glurak-ex Super-Premium-Kollektion', 10)]:
            with self.subTest(title=title):
                self.setup_product(title, count)
                self.assertEqual(self.tick(25000, 0), [])
                sent = self.tick(24999, 300)
                self.assertEqual(len(sent), 1)
                self.assertIn('PREIS GESUNKEN', sent[0]['embeds'][0]['title'])
                self.assertEqual(self.tick(24999, 600), [])
                self.client.product['variants'][0]['available'] = False
                self.assertEqual(self.tick(20000, 900), [])

    def test_item_reference_when_shipping_unknown_and_no_portal_only_alert(self):
        self.setup_product('Paradoxrift Boosterbundle', 6)
        with patch('tcg_bot.holoskop.reference', return_value=dict(
                price='35.00', total='39.90', at=fixtures.NOW, text='Holoskop')):
            self.assertEqual(self.tick(3600, 0), [])
            self.setup_product('Paradoxrift Boosterbundle', 6)
            sent = self.tick(3499, 0)
            self.assertIn('Holoskop ohne Versand', sent[0]['embeds'][0]['description'])
            self.setup_product('Paradoxrift Boosterbundle', 6)
            self.client.button = '<button>Waitlist</button>'
            self.assertEqual(self.tick(3100, 0), [])
