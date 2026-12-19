from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import Mock
from tcg_bot import cardmarket, deal_details as details, fast_watch, preorders, price_comparison, retail_research
from tcg_bot.__main__ import load_config

NOW = datetime(2026,12,19,12,tzinfo=timezone.utc).timestamp()


class DealDetailsTests(TestCase):
    def setUp(self):
        self.cfg = load_config('config/config.json')
        self.shop = next(s for s in self.cfg['shops'] if s['id']=='feenturm')
        self.row = dict(shop='feenturm', seller=self.shop['name'], key='feenturm:1',
                        variant='Default Title', variant_id='1', currency='EUR', price='99.99',
                        title='Dragon Ball FB11 Brightness of Hope Booster Display EN',
                        description='24 Booster', available=True, availability_status='in_stock',
                        live_validated=True, add_to_cart_available=True, validated_at=NOW,
                        url=self.shop['base_url']+'/products/fb11?variant=1')
        self.row, error = preorders.identity(self.row, self.cfg)
        self.assertIsNone(error)

    def test_quick_scan_separate_hosts_one_page_and_rotation(self):
        cfg = self.cfg
        one = fast_watch.quick_catalogs(cfg,{},NOW,[cfg['shops'][0]])
        self.assertEqual(len(one),16)
        self.assertNotIn(cfg['shops'][0]['id'], [s['id'] for s in one])
        self.assertTrue(all(s['max_pages']==1 and len(s['catalog_collections']) <= 1 and
                            not s['watch_handles'] and not s.get('stock_watch_each_run') for s in one))
        two = fast_watch.quick_catalogs(cfg,{'quick_catalog_checks':{s['id']:NOW for s in one}},NOW+300,[])
        self.assertFalse(set(s['id'] for s in two) & set(s['id'] for s in one))

    def test_new_price_front_of_queue_and_closed_not_promoted(self):
        cfg=self.cfg
        cfg['fast_watch']['quotas'][0]=2
        cfg['fast_watch']['release_sets']=[]
        state={}
        rows=[dict(self.row,key=str(i),variant_id=str(i),live_validated=False) for i in range(6)]
        fast_watch.remember(rows,cfg,state,NOW-4000)
        fast_watch.remember([dict(rows[-1],price='88.00')],cfg,state,NOW)
        self.assertEqual(fast_watch.select(cfg,state,NOW)[0]['key'],'5')
        fast_watch.remember([dict(rows[-1],available=False)],cfg,state,NOW)
        self.assertNotEqual(fast_watch.select(cfg,state,NOW)[0]['key'],'5')

    def test_shipping_evidence_expiry_and_precedence(self):
        for price, expected in [('48.99','4.90'),('49','0.00')]:
            row = dict(self.row,price=price)
            details.apply_shipping(row,self.shop,NOW)
            self.assertEqual(row['shipping_cost'],expected)
        for change in (dict(available=False), dict(seller='Other'),dict(url='https://invalid.test'),
                       dict(add_to_cart_available=False),dict(channel='pickup')):
            row = self.row | change
            details.apply_shipping(row,self.shop,NOW)
            self.assertNotIn('shipping_cost',row)
        details.apply_shipping(self.row,self.shop,NOW+32*86400)
        self.assertNotIn('shipping_cost',self.row)
        self.row['shipping_cost']='8'
        details.apply_shipping(self.row,self.shop,NOW)
        self.assertEqual(self.row['shipping_cost'],'8')

    def test_shared_gtin_never_merges_half_display_or_asia(self):
        r=dict(self.row,title='Pokémon Mega-Entwicklung 18 Booster Display DE',
               description='',gtin='0196214115958',franchise='Pokémon',language='DE')
        b=dict(r,title='Pokémon Mega-Entwicklung 36er Display DE')
        self.assertFalse(retail_research.same_product(r,b,self.cfg,{}))
        self.assertFalse(details.compatible(self.row,dict(self.row,description='24 x 6 cards')))
        self.assertFalse(details.compatible(self.row,dict(self.row,description='12 packs')))

    def test_thumbnail_only_matching_variant_or_single_product(self):
        url='https://cdn.shopify.com/s/files/1/a.jpg?v=1'
        prod=dict(variants=[{},{}],featured_image=url)
        self.assertIsNone(details.thumbnail(prod,{},self.shop))
        self.assertEqual(details.thumbnail(prod,{'featured_image':{'src':url}},self.shop),url)
        self.assertIsNone(details.thumbnail(prod,{'featured_image':{'src':'https://other.invalid/img.jpg'}},self.shop))

    def test_daily_low_is_per_verified_day_no_invented_history(self):
        k=self.row['product_key']
        state={'preorder_quotes':{k:self.row},'preorder_products':{k:{'episode':0}}}
        details.record_prices(state,NOW)
        self.row.update(price='89.99',validated_at=NOW+20)
        details.record_prices(state,NOW+20)
        details.record_prices(state,NOW+86400)
        lows=state['preorder_products'][k]['daily_lows']
        self.assertEqual([x[1] for x in lows],['89.99'])
        self.row.update(validated_at=NOW+86400,price='95')
        details.record_prices(state,NOW+86400)
        result=price_comparison.assess(self.row,self.cfg,state,NOW+86400)
        summary=details.summary(self.row,result,state,NOW+86400)
        self.assertIn('89,99 €',summary)
        self.assertIn('24 Booster',summary)
        self.assertNotIn('30T',summary)
        self.row.update(availability_status='preorder')
        details.record_prices(state,NOW+86400)
        self.assertEqual(len(state['preorder_products'][k]['daily_lows']),1)

    def test_no_accidental_business_or_deposit_alert(self):
        for suffix in (' [B2B]',' 50% Anzahlung'):
            self.assertIsNone(preorders.identity(dict(self.row,title=self.row['title']+suffix),self.cfg)[0])
        self.assertTrue(price_comparison.purchase_alert_block(dict(self.row,description='Folie beschädigt'),self.cfg,{},NOW))

    def test_figures_and_packaging(self):
        for name,gtin,pid in [('Mew','0196214145467',895576),('Mewtu','0196214145528',895575)]:
            o=dict(self.row,title='Pokémon 30 Jahre Figuren-Kollektion '+name+' DE',description='5 Booster',
                   language='DE',franchise='Pokémon',gtin=gtin,price='54.00',product_type='collection')
            self.assertEqual(price_comparison.match_product(o,self.cfg)['product_id'],pid)
            self.assertIsNone(price_comparison.match_product(dict(o,gtin='123'),self.cfg))
            self.assertTrue(price_comparison.purchase_alert_block(o,self.cfg,{},NOW))

    def test_stale_midnight_export_retried_only_once(self):
        client=Mock(deadline=100000000000)
        client.cardmarket_json.side_effect=ValueError
        client.public_set_json=None
        old={'checked_day':'2026-12-19','catalogue_version':1,'checked_at':NOW-11*3600,
             'products':{'1':{'at':NOW-86400}}}
        state={'cardmarket_daily':{str(g):dict(old) for g in cardmarket.GAMES}}
        cardmarket.refresh(self.cfg,state,client,NOW)
        self.assertEqual(client.cardmarket_json.call_count,3)
        cardmarket.refresh(self.cfg,state,client,NOW+7200)
        self.assertEqual(client.cardmarket_json.call_count,3)

    def test_deferred_is_not_completed(self):
        lane={'_fast_preloaded':{'k':(None,'LIVE_CHECK_FAILED_Run_request_budget_exhausted')}}
        self.assertTrue(fast_watch.deferred(lane,'k'))
        self.assertFalse(fast_watch.deferred(lane,'other'))
