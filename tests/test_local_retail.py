"""Selected duo seller, local-alert formatting and source retirement checks."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from tcg_bot import local_retail as r, fast_watch as f, cloud_reader
from tcg_bot.__main__ import ADAPTERS, load_config, load_state, save_state


def duo_body(quantity=3,disabled=False,price=95.99,live_price=None,product_id='32E0448B'):
    objs=[]
    def base36(n):
        digits='0123456789abcdefghijklmnopqrstuvwxyz';out=''
        while n:out=digits[n%36]+out;n//=36
        return out or '0'
    def put(x):objs.append(x);return base36(len(objs)-1)
    def obj(**kw):return put({k:put(v) for k,v in kw.items()})
    shipping=obj(countryCode='DE',currency='EUR',selfPickup=False,default=True,fee=4.99)
    selected=obj(id='merchant-'+product_id,productId=product_id,urlId='pokemon-box-32E0448B',title='Pokemon Box Deutsch',quantity=quantity,price=price,legalName='Example GmbH',application='merchant',shipping=[shipping])
    signal=put('\x12'+selected);context=put({'selectedOffer':signal})
    state=dict(objs=objs,refs={'cart':context+'!'})
    product={'@type':'Product','sku':'32E0448B','name':'Pokemon Box Deutsch','offers':dict(price=price if live_price is None else live_price,priceCurrency='EUR',availability='https://schema.org/InStock',url='https://www.duo-shop.de/offers/pokemon-box-32E0448B/')}
    return '<script type="application/ld+json">'+json.dumps(product)+'</script><script type="qwik/json">'+json.dumps(state)+'</script><button q:id="cart" class="_add-product-to-cart-btn_1z133_278" '+('disabled' if disabled else '')+'>In den Warenkorb</button>'
DUO=dict(id='duo',name='duo',adapter='duo',currency='EUR',base_url='https://www.duo-shop.de',marketplace=True,seller_evidence={'Example GmbH':{'verified':True,'application_id':'merchant','url':'https://example.test/imprint'}})
DUOURL='https://www.duo-shop.de/offers/pokemon-box-32E0448B/'

class LocalRetailTests(unittest.TestCase):
    def test_unknown_language_not_shop_locale(self):
        o=dict(title='Pokemon Dunkelnacht Box',variant='',description='Eine tolle deutsche Webseite',product_id='x')
        self.assertEqual(r.language(r.evidence_language(o,{})),'UNKNOWN')
    def test_exact_description_language(self):
        o=dict(title='Pokemon Box',variant='',description='Pokemon Box (Deutsch) 4 Packs')
        self.assertEqual(r.language(r.evidence_language(o,{})),'DE')
    def test_duo_exact_selected_cart_binding(self):
        rows,error=r.duo_rows(DUO,duo_body(),DUOURL);self.assertIsNone(error);self.assertTrue(rows[0]['available']);self.assertTrue(rows[0]['seller_verified']);self.assertEqual(rows[0]['price'],'95.99')
    def test_duo_disabled_zero_wrong_variant_or_stale_price(self):
        for changes in [dict(disabled=True),dict(quantity=0),dict(live_price=79.99),dict(product_id='BAD')]:
            rows,_=r.duo_rows(DUO,duo_body(**changes),DUOURL);self.assertFalse(any(o['available'] for o in rows))
    def test_disabled_fieldset_never_confirms(self):
        rows,_=r.duo_rows(DUO,duo_body().replace('<button','<fieldset disabled><button').replace('</button>','</button></fieldset>'),DUOURL)
        self.assertFalse(any(o['available'] for o in rows))
    def test_duo_unknown_seller_not_trusted(self):
        rows,_=r.duo_rows(DUO|{'seller_evidence':{}},duo_body(),DUOURL);self.assertFalse(rows[0]['seller_verified'])
    def test_catalog_price_is_only_discovery_and_not_invented(self):
        class Catalog:
            def text(self,url):return '<a href="/offers/pokemon-box-32E0448B/">Pokemon Kollektion Deutsch 95,99 €</a>'
        rows,_=r.scan(DUO|{'catalog_urls':['https://www.duo-shop.de/produkte/spielzeug/sammelkarten/']},Catalog())
        self.assertEqual(rows[0]['price'],'95.99');self.assertIsNone(rows[0]['available']);self.assertTrue(rows[0]['discovery_only'])
    def test_catalog_does_not_replace_validated_variant(self):
        cfg=load_config('config/config.json');row=r.duo_rows(DUO,duo_body(),DUOURL)[0][0];state={}
        hint=dict(row,key='hint',variant_id='discovery-'+row['product_id'],seller=None,seller_id=None,discovery_only=True,available=None)
        f.remember([hint],cfg,state,1);f.remember([row],cfg,state,2);f.remember([hint],cfg,state,3)
        self.assertEqual(len(state['fast_targets']),1)
        self.assertFalse(next(iter(state['fast_targets'].values()))['offer'].get('discovery_only'))
    def test_cloud_allowlist(self):
        self.assertTrue(cloud_reader.target_allowed(DUOURL))
        for url in [DUOURL+'?token=x', 'https://www.duo-shop.de/account',
                    'https://www.vedes.com/p/test-61214461?subsidiary%5B__identity%5D=100971990',
                    'https://www.faix.de/faix-online-shop-darmstadt/c/impressum',
                    'https://www.vedes.com/robots.txt', 'https://www.faix.de/robots.txt']:
            self.assertFalse(cloud_reader.target_allowed(url),url)
    def test_budget_respected_for_fresh_phase_too(self):
        cfg=load_config('config/config.json');o=r.duo_rows(DUO,duo_body(),DUOURL)[0][0]
        state={'fast_targets':{o['key']:{'offer':o}},'retailer_live_checks':{'duo':10000}}
        self.assertEqual(f.select(cfg,state,10001),[]);self.assertEqual(len(f.select(cfg,state,15400)),1)
    def test_local_payload_not_delivery_or_preorder(self):
        row=r.duo_rows(DUO,duo_body(),DUOURL)[0][0]
        row.update(channel='pickup',store_name='Beispiel',store_address='Test 1',distance_km=5,
                   stock_quantity=3,store_stock_confirmed=True,shipping_cost=None)
        row.update(language='EN',pricing={'strong':False,'why':'Geprüfter Retailpreis'})
        msg=f.payload(row)['embeds'][0];self.assertIn('FILIALBESTAND',msg['title']);self.assertNotIn('Versand:',msg['description']);self.assertIn('Reservierungsbestätigung',msg['description'])

    def test_duo_discovery_requires_same_seller_and_product(self):
        row = r.duo_rows(DUO, duo_body(), DUOURL)[0][0]
        hint = dict(row, discovery_only=True, variant_id='discovery-'+row['product_id'])
        client = Mock()
        client.text.return_value = duo_body()
        self.assertEqual(r.live(hint, DUO, client, 0), (row, None))
        for change in (dict(seller_id='other'), dict(product_id='other')):
            self.assertIsNone(r.live(hint | change, DUO, client, 0)[0])

    def test_only_active_duo_probe(self):
        from scripts import check_local_retail
        cfg = load_config('config/config.json')
        self.assertFalse({'faix', 'vedes'} & set(ADAPTERS))
        self.assertNotRegex(json.dumps(cfg,default=str).lower(), 'faix|vedes')
        active = next(s for s in cfg['shops'] if s['id']=='duo')
        with patch.object(check_local_retail,'Client') as client, patch('builtins.print'):
            with patch.object(check_local_retail,'duo_rows',return_value=([{'seller_verified':True}],None)):
                check_local_retail.main()
            client.return_value.text.assert_called_once_with(active['health_product_url'])
            client.return_value.close.assert_called_once()
            with patch.object(check_local_retail,'duo_rows',return_value=([],'BAD_PRODUCT')):
                with self.assertRaises(RuntimeError):
                    check_local_retail.main()

    def test_legacy_state_cleanup_keeps_receipts_and_unrelated_quotes(self):
        def records():
            return {k:{'shop':k, 'product_key':k} for k in ('vedes','faix','duo','faix-example')}
        targets = {k+':1':{'offer':v} for k,v in records().items()}
        state = dict(version=1,offers={},fast_targets=targets,preorder_tracking=targets,
            preorder_quotes=records(),daily_price_overview={'offers':records()},
            preorder_products={k:dict(last_alert={'at':1},board_key='box',daily_lows=[[1,1]],
                                    retail_observation={'price':'1'}) for k in records()},
            retail_research=dict(references={'one':{'source_shop':'faix'},'two':{'url':'https://www.vedes.com/p/item'},
                'three':{'source_shop':'duo'}},checks={'one':{},'two':{},'three':{}}),
            retailer_coverage={'faix-local':{},'vedes-pokemon':{},'duo-tcg':{}},
            market_history={'vedes:2':dict(retailer='vedes:22',last_seen=1,samples=[],identity='box',available=True)},
            market_sent={'box':{'offer':'vedes:2'}},http_backoff={'www.faix.de':1,'www.duo-shop.de':2})
        with TemporaryDirectory() as folder:
            path=Path(folder)/'state.json'
            save_state(path,state)
            clean=load_state(path)
            save_state(path,clean)
            self.assertEqual(clean,load_state(path))
        self.assertEqual(set(clean['fast_targets']),{'duo:1','faix-example:1'})
        self.assertEqual(clean['preorder_tracking'],clean['fast_targets'])
        self.assertEqual(set(clean['preorder_quotes']),{'duo','faix-example'})
        self.assertEqual(clean['daily_price_overview']['offers'],clean['preorder_quotes'])
        self.assertEqual(clean['preorder_products']['faix'],{'last_alert':{'at':1}})
        self.assertEqual(clean['preorder_products']['duo'],state['preorder_products']['duo'])
        self.assertEqual(clean['market_sent'],state['market_sent'])
        self.assertEqual(clean['market_history'],{})
        self.assertEqual(set(clean['retailer_coverage']),{'duo-tcg'})
        self.assertEqual(clean['http_backoff'],{'www.duo-shop.de':2})
        for group in ('checks','references'):
            self.assertEqual(set(clean['retail_research'][group]),{'three'})
