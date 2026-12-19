import unittest
from tcg_bot import preorders, price_comparison, fast_watch, local_retail, web_sources, sources
from tcg_bot.__main__ import load_config
from tcg_bot.deal_details import compatible
from tcg_bot.market import normalize

NOW = 1797712569
FORMATS = {
    'collection': ['Glurak-ex Premium-Kollektion', 'Glurak-ex Super-Premium-Kollektion',
                   '30 Jahre Ultra-Premium-Kollektion Tag', '30 Jahre UPC Nacht',
                   '30 Jahre Figuren-Kollektion Mewtu','30 Jahre Ordner-Kollektion',
                   '151 Binder Collection', 'Lucario Tech-Sticker-Kollektion',
                   'Premium Tournament Collection', 'Pin-Kollektion', 'Poster-Kollektion',
                   'Morpeko V-UNION Premium Playmat Collection', 'Erste Partner Illustrations-Kollektion Serie 3'],
    'tin':['Glurak Tin-Box'], 'mini_tin':['30 Jahre Mini-Tin'],
    'tin_display':['30 Jahre Mini-Tin-Display (10 Mini-Tins)'],
    'bundle':['151 Booster-Bundle'], 'blister':['151 3-Pack Blister','Checklane Blister'],
    'box':['Sammelkoffer','Build & Battle Box','Geschenkbox','Adventskalender','Collector’s Chest'],
    'etb':['30 Jahre Top-Trainer-Box', '151 Elite Trainer Box'],
    'display':['Mega-Entwicklung 18er Display','Mega-Entwicklung 36er Display']}


class SealedDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config('config/config.json')
        self.cfg['market']['allowed_product_types'] = self.cfg['fast_watch']['allowed_product_types']

    def row(self,name,variant='Default Title'):
        return dict(title='Pokémon '+name+' Deutsch',variant=variant,description='Original versiegelt, enthält Booster',
                    shop='feenturm',key='feenturm:1',variant_id='1',seller='Feenturm',seller_verified=True,
                    price='44.99',currency='EUR',available=True,url='https://feenturm.de/products/product')

    def test_formats_enter_scanner_and_normalization(self):
        for kind,names in FORMATS.items():
            for name in names:
                with self.subTest(name=name):
                    row=self.row(name)
                    found,reason=preorders.identity(row,self.cfg)
                    self.assertIsNone(reason)
                    self.assertEqual(found['product_type'],kind)
                    self.assertTrue(local_retail.relevant(row['title']))
                    state={}
                    fast_watch.remember([row],self.cfg,state,NOW)
                    self.assertTrue(fast_watch.select(self.cfg,state,NOW))
                    self.assertEqual(normalize(row,self.cfg)[0]['product_kind'],kind)

    def test_accessories_and_mixed_lots_are_still_blocked(self):
        for name in ['30 Jahre Premium Ordner','Sticker Set','Sammelkoffer ohne Inhalt',
                     '151 Premium Binder','Acryl Box','Leere Mini Tin','Mini Tin Display',
                     'ETB + 3 Tins','Premium Collection Schutzhülle','3x Tins','Mystery Box',
                     'Premium Box B-Ware','Premium Playmat','Premium Collection Einzelkarte']:
            with self.subTest(name=name):
                self.assertIsNone(preorders.identity(self.row(name),self.cfg)[0])

    def test_db_and_op(self):
        for name in ['Dragon Ball Super Masters Premium Pack EN','One Piece Anniversary Box EN',
                     'One Piece Premium Card Collection EN', 'Dragon Ball Special Anniversary Box EN']:
            self.assertIsNotNone(preorders.identity(dict(self.row(''),title=name),self.cfg)[0])

    def test_upc_tag_nacht_disambiguation(self):
        base='30 Jahre Ultra-Premium-Kollektion'
        tag=self.row(base,'Psiana-ex (Tag)')
        nacht=self.row(base,'Nachtara-ex (Nacht)')
        self.assertFalse(compatible(tag,nacht))
        for row,pid in [(tag,895577),(nacht,895578)]:
            self.assertEqual(price_comparison.match_product(row,self.cfg)['product_id'],pid)
        for ambiguous in ('Tag & Nacht','Zufall',''):
            row=self.row(base,ambiguous)
            self.assertIsNone(price_comparison.match_product(row,self.cfg))
            self.assertEqual(price_comparison.purchase_alert_block(row,self.cfg,{},NOW),'ambiguous_upc')

    def test_quick_search_uses_actual_collection_page(self):
        jobs=fast_watch.quick_catalogs(self.cfg,{},NOW,[])
        pages=[s for s in jobs if s.get('priority_collection')]
        self.assertEqual(len(pages),6)
        calls=[]
        class Fake:
            def get(self,url):
                calls.append(url)
                return {'products':[]}
        for shop in pages:
            sources.shopify(shop,Fake())
            self.assertIn('/collections/'+shop['priority_collection']+'/products.json?',calls[-1])
        self.assertEqual(len(calls),6)

    def test_retail_link_discovery(self):
        self.assertTrue(web_sources.mueller_candidate('Pokémon 151 Binder Collection DE'))
        self.assertTrue(web_sources.mueller_candidate('Pokémon Pikachu 3-Pack Blister DE'))
        self.assertFalse(web_sources.mueller_candidate('Pokémon Premium Ordner DE'))
