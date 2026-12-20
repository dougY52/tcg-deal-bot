from threading import Event
from unittest import TestCase
from unittest.mock import Mock
from tcg_bot import holoskop as h, holoskop_catalog as cat, preorders, price_comparison
from tcg_bot.__main__ import load_config
from tcg_bot.http import FetchError

NOW = 1797768141
NAME = 'Beispiel Premium-Kollektion (XYZ)'
PRICE = '''<b>67,90&nbsp;€</b> <span>8,49 € pro Booster</span>
 inkl. Versand bei Versandshop · 5 von 6 lieferbar
 <b>59,99 €</b> 7,50 € pro Booster zzgl. Versand bei Anderer Shop · 5 von 6 lieferbar'''


def card(title=NAME,price=PRICE,slug='beispiel-premium'):
    return '<h3><a href="/produkt/deutsch/'+slug+'/">'+title+'</a></h3>'+price


def inventory():
    cache = {'listings':{'beispiel-premium':dict(cat.quote(PRICE.replace('&nbsp;',' ').replace('<b>','').replace('</b>','').replace('<span>','').replace('</span>','').replace('\n',' ')),
                name=NAME,cat='kollektionen',page=1,at=NOW)}}
    cat.rebuild(cache,NOW)
    return cache


class Catalogue(TestCase):
    def setUp(self):
        self.row = dict(franchise='Pokémon',language='DE',product_type='collection',
                        title='Pokémon Premium Kollektion Beispiel DE',variant='Default Title',
                        description='8 Booster', availability_status='in_stock')

    def test_isolate_each_card_and_no_cross_seller_postage(self):
        html = (card(price='Keine Angebote',slug='leer')+card()+
            card(price=PRICE.replace('Versandshop','A (Vorbestellung)'),slug='soon')+
            '<h3><a href="https://invalid.test/produkt/deutsch/bad/">Bad</a></h3>'+PRICE+'Seite 1 von 9')
        rows,total=cat.parse(html,1)
        self.assertEqual(total,9)
        self.assertEqual(len(rows),3)
        self.assertNotIn('price',rows['leer'])
        self.assertNotIn('price',rows['soon'])
        self.assertEqual(rows['beispiel-premium'],dict(name=NAME,total='67.90',price='59.99',seller='Versandshop',offers=5))
        with self.assertRaises(ValueError):cat.parse(html,2)
        with self.assertRaises(ValueError):cat.parse('<html>Challenge</html>',1)

    def test_blocks_expired_unknown_ambiguous_motifs_and_modes(self):
        cache=inventory()
        self.assertTrue(cat.find(self.row,None,cache,NOW))
        self.assertIsNone(cat.find(self.row,None,cache,NOW+14401))
        for change in (dict(language='EN'),dict(variant='Zufall'),dict(channel='pickup'),
                       dict(preorder_status=True),dict(title='Pokémon Beispiel Super Premium Kollektion DE'),
                       dict(availability_status='preorder'),dict(description='6 Booster oder 8 Booster')):
            self.assertIsNone(cat.find(self.row|change,None,cache,NOW))
        cache['listings']['second'] = dict(cache['listings']['beispiel-premium'])
        cat.rebuild(cache,NOW)
        self.assertIsNone(cat.find(self.row,None,cache,NOW))

    def test_variants(self):
        def match(name,catname='displays',packs=None):
            return cat.signature(name,catname,packs,True)
        self.assertNotEqual(match('Ewige Rivalen Display (DRI)'),match('Ewige Rivalen 18er Display (DRI)',packs=18))
        self.assertNotEqual(match('30 Jahre Mini Tin Pikachu & Vivillon','tins'),match('30 Jahre Mini Tin Pikachu & Riffex','tins'))
        self.assertNotEqual(match('30 Jahre Top Trainer Box','top-trainer-boxen'),match('30 Jahre Pokémon Center Top Trainer Box','top-trainer-boxen'))
        self.assertNotEqual(match('30 Jahre Nachtara Ultra Premium Kollektion','kollektionen'),match('30 Jahre Psiana Ultra Premium Kollektion','kollektionen'))
        self.assertIsNone(match('Pokemon Test Booster Bundle','booster-bundles',12))
        self.assertEqual(match('Erhabene Helden Booster-Bundle (ASC)','booster-bundles'),
                         cat.signature('Pokémon Mega-Entwicklung Erhabene Helden Boosterbundle DE','booster-bundles',6))

    def test_page_rotation_and_backoff(self):
        client=Mock(deadline=10**12)
        client.text.side_effect=lambda url: card(slug='p-'+url.split('/')[3]+str(int(url.endswith('=2'))))+('Seite 2 von 2' if url.endswith('=2') else 'Seite 1 von 2')
        cache={}
        result=cat.update(cache,client,NOW,8,Event())
        self.assertEqual((result['expected'],result['pages'],result['fetched']),(12,8,8))
        result=cat.update(cache,client,NOW+300,8,Event())
        self.assertEqual((result['pages'],result['products']),(12,12))
        client.text.side_effect=FetchError('HTTP 403')
        result=cat.update(cache,client,NOW+86400,8,Event())
        self.assertEqual(result['status'],'blocked')
        self.assertEqual(result['priced'],0)
        self.assertGreater(cache['retry'],NOW+86400)

    def test_one_missing_page_does_not_hide_other_categories(self):
        client=Mock(deadline=10**12)
        client.text.side_effect=['unknown',card()]
        cache={}
        result=cat.update(cache,client,NOW,2,Event())
        self.assertEqual((result['status'],result['pages'],result['products']),('partial',1,1))
        self.assertEqual(cat.stats(cache,NOW+14401)['pages'],0)

    def test_delivered_offer_watch_preserves_guards(self):
        cfg=load_config('config/config.json')
        shop=next(s for s in cfg['shops'] if s['id']=='feenturm')
        row=preorders.identity(dict(self.row,currency='EUR',price='49.99',shipping_cost='4.90',
            shop=shop['id'],variant_id=31,key='feenturm:31',url=shop['base_url']+'/products/example',
            seller=shop['name'],seller_verified=True,available=True,live_validated=True,
            variant_validated=True,cart_validated=True,retailer_group='feenturm',validated_at=NOW,
            add_to_cart_available=True),cfg)[0]
        state={'holoskop_public':inventory(),'preorder_quotes':{row['product_key']:row}}
        result=preorders.price_check(row,[row],cfg,NOW,state=state)
        self.assertEqual(result['basis_kind'],'holoskop_watch')
        self.assertIsNone(price_comparison.purchase_alert_block(row|dict(pricing=result),cfg,state,NOW))
        payload=price_comparison.decorate({'embeds':[{}]},row|dict(pricing=result),cfg,state,NOW)
        self.assertIn('PREISALARM',str(payload))
        self.assertIn('Versandshop',str(payload))
        self.assertNotIn('Zuschlagen',str(payload))
        for changes in (dict(shipping_cost=None),dict(shipping_cost='12'),dict(live_validated=False),
                        dict(validated_at=NOW-1),dict(price='54.99'),dict(available=False)):
            changed=row|changes
            state['preorder_quotes'][row['product_key']]=changed
            self.assertIsNone(h.watch_candidate(changed,cfg,state,NOW))
        state['preorder_quotes'][row['product_key']]=row
        state['holoskop_public']['listings']['beispiel-premium']['offers']=2
        self.assertIsNone(h.watch_candidate(row,cfg,state,NOW))

    def test_retired_store_cannot_supply_either_comparison_price(self):
        for old,new in (('Versandshop','Spielwaren Faix'),('Anderer Shop','VEDES.com')):
            html=card(price=PRICE.replace(old,new))+card(slug='unrelated')
            rows,_=cat.parse(html,1)
            self.assertNotIn('price',rows['beispiel-premium'])
            self.assertIn('total',rows['unrelated'])
        retired,_=cat.parse(card(price=PRICE.replace('Versandshop','Faix')),1)
        self.assertNotIn('price',retired['beispiel-premium'])
        cache=inventory()
        cache['listings']['beispiel-premium']['seller']='VEDES'
        self.assertIsNone(cat.find(self.row,None,cache,NOW))
