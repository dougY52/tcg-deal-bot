import unittest
from unittest.mock import patch
import test_preorders as fixtures
import test_fast_lane as fast
from tcg_bot import fast_watch, price_alerts, tcgcheck
from tcg_bot.__main__ import load_config
from tcg_bot.market import normalize
from tcg_bot.price_comparison import reviewed_price_limit
from tcg_bot.stock_watch import live_targets

NOW = fixtures.NOW


class PriceChanges(unittest.TestCase):
    run_fast = fast.FastLane.run_fast

    def setUp(self):
        fixtures.Preorders.setUp(self)
        prod = load_config('config/config.json')
        for k in ('price_change_alerts','use_personal_limits'):
            self.cfg[k] = prod[k]
        self.variant = self.client.product['variants'][0]

    def tick(self, cents, offset=0):
        self.variant['price'] = cents
        return self.run_fast(NOW+offset)[1]

    def test_no_personal_qualification_or_limit(self):
        self.assertFalse(self.cfg['use_personal_limits'])
        self.assertTrue(self.cfg['price_change_alerts'])
        self.assertEqual(self.tick(10499),[])  # A personal FB11 guide cannot qualify the first offer.
        self.assertEqual(reviewed_price_limit(dict(price_eur='100',alert_ceiling_eur='120'),self.cfg),115)
        row = dict(self.offer,price='209.99',description='24 Booster')
        self.assertEqual(live_targets([row],self.cfg,{}),[row])
        self.assertNotEqual(normalize(row,self.cfg)[1],'over_user_budget')

    def test_one_cent_above_200_is_neutral_once_then_a_new_low(self):
        self.assertEqual(self.tick(21000),[])
        msg = self.tick(20999,300)[0]['embeds'][0]
        self.assertIn('PREIS GESUNKEN',msg['title'])
        self.assertIn('210,00 € → 209,99 €',msg['description'])
        self.assertIn('0,01 €',msg['description'])
        self.assertIn('keine Kaufempfehlung',msg['description'])
        self.assertNotIn('Zuschlagen',msg['description'])
        self.assertEqual(self.tick(20999,600),[])
        self.assertEqual(self.tick(21100,900),[])
        self.assertEqual(self.tick(20999,1200),[])
        self.assertEqual(len(self.tick(20998,1500)),1)

    def test_catalogue_stale_or_closed_cannot_create_price_change(self):
        self.offer['price']='300.00'
        self.assertEqual(self.tick(10500),[])
        self.variant['available']=False
        self.assertEqual(self.tick(9000,300),[])
        self.variant['available']=True
        self.assertEqual(self.tick(10300,600),[])

    def test_mismatch_and_failed_request(self):
        self.assertEqual(self.tick(21000),[])
        self.client.fail=True
        self.assertEqual(self.tick(20900,300),[])
        self.client.fail=False
        self.variant['barcode']='1234567890128'
        self.assertEqual(self.tick(20900,600),[])

    def test_waitlist_and_deposits(self):
        self.tick(10500)
        self.client.button='<button>Notify me</button>'
        self.assertEqual(self.tick(9000,300),[])
        self.client.button='<button>Vorbestellen</button>'
        self.client.product['description']='Anzahlung 50%'
        self.assertEqual(self.tick(4500,600),[])

    def test_failed_delivery_keeps_original_price_and_revalidates(self):
        self.tick(21500)
        self.variant['price']=21000
        with patch.object(fast_watch,'collect',side_effect=lambda shops,client,adapters,*a:
                fast.f_collect(shops,client,adapters,*a) if 'fast_live' in adapters else []):
            def fail(_):
                raise TimeoutError()
            rep=fast_watch.run(self.cfg,self.state,self.client,{},fail,now=NOW+300)
        self.assertEqual(rep['sent'],0)
        self.assertTrue(any('Discord' in e for e in rep['errors']))
        msg=self.tick(21000,600)[0]['embeds'][0]
        self.assertIn('215,00 € → 210,00 €',msg['description'])
        self.assertEqual(self.tick(21000,900),[])

    def ditto(self,at):
        self.client.product.update(title='Pokémon 30 Jahre Premium Kollektion Ditto DE',description='8 Booster')
        self.offer.update(title=self.client.product['title'],description='8 Booster')
        self.client.button='<button>Add to cart</button>'
        self.state['tcgcheck_public']={'pages':{tcgcheck.CORE[0]:dict(
            at=at,rows=[['30 Jahre Ditto Premium Kollektion','46.99','59.99']])}}

    def test_under_uvp_is_a_comparison_not_a_claim_of_a_price_change(self):
        self.ditto(NOW)
        msg=self.tick(4698)[0]['embeds'][0]
        self.assertIn('UNTER VERGLEICHSPREIS',msg['title'])
        self.assertIn('UVP laut TCGCHECK',msg['description'])
        self.assertNotIn('PREIS GESUNKEN',msg['title'])
        self.assertEqual(self.tick(4698,300),[])

    def test_expired_price_cannot_trigger(self):
        self.ditto(NOW-tcgcheck.TTL-1)
        self.assertEqual(self.tick(5000),[])

    def test_above_uvp_needs_a_genuine_new_low(self):
        self.ditto(NOW)
        self.assertEqual(self.tick(5000),[])
        self.assertEqual(self.tick(5200,300),[])
        self.assertEqual(self.tick(5100,600),[])
        self.assertEqual(self.tick(5000,900),[])
        msg=self.tick(4999,1200)[0]['embeds'][0]
        self.assertIn('PREIS GESUNKEN',msg['title'])
        self.assertIn('50,00 € → 49,99 €',msg['description'])
        self.assertIn('keine Kaufempfehlung',msg['description'])
        self.assertEqual(self.tick(4999,1500),[])

    def test_daily_delivery_does_not_repeat_but_allows_a_drop(self):
        self.ditto(NOW+300)
        self.assertEqual(self.tick(5000),[])
        key = next(iter(self.state['preorder_products']))
        self.state['near_retail_discord_sent']={key:dict(episode=0,at=NOW,price='50.00')}
        self.assertEqual(self.tick(5000,300),[])
        self.assertEqual(len(self.tick(4999,600)),1)

    def test_no_shipping_mismatch(self):
        row={'price':'100.00','availability_status':'in_stock','shipping_cost':'6'}
        assessment=dict(normal_price_context=dict(msrp=None,retailer_msrp=None),tcgcheck=None,
                        mapping=None,lower_peer_price=None,next_shop=None,shipping_verified=True)
        with patch('tcg_bot.price_comparison.assess',return_value=assessment),patch(
                'tcg_bot.holoskop.reference',return_value=dict(total='105.00',at=NOW)):
            self.assertIsNone(price_alerts.benchmark(row,self.cfg,{},NOW))
            row['shipping_cost']='4'
            signal=price_alerts.benchmark(row,self.cfg,{},NOW)
            self.assertEqual(signal['value'],'104.00')
            row['shipping_cost']=None
            self.assertIsNone(price_alerts.benchmark(row,self.cfg,{},NOW))

    def test_a_second_shop_beats_same_variant_floor(self):
        self.tick(21500)
        self.state['fast_targets']={}
        self.shop.update(id='another',name='Another Shop',base_url='https://another.test')
        self.cfg['preorder_watch']['trusted_shop_ids']=['another']
        self.offer.update(key='another:123',shop='another',seller='Another Shop',shop_name='Another Shop',
                          url='https://another.test/products/fb11?variant=123')
        msg=self.tick(21000,300)[0]['embeds'][0]
        self.assertIn('TIEF UNTERBOTEN',msg['title'])
        self.assertIn('215,00 € → 210,00 €',msg['description'])
        self.assertEqual(self.tick(21000,600),[])

    def test_floor_expires_and_cannot_cross_variants(self):
        prior={'a':dict(confirmed_price=dict(identity=['board','sku','DE-18',1],at=NOW,price='209'))}
        self.assertNotIn(('board','sku','DE-36'),price_alerts.previous_lows(prior,NOW+10))
        self.assertEqual(price_alerts.previous_lows(prior,NOW+86401),{})

    def test_only_the_lower_of_two_new_offers_beats_the_previous_shop_floor(self):
        low=dict(price='399.99',group='old',at=NOW-300)
        row=dict(price='269.99',retailer_group='new',availability_status='in_stock')
        assessment=dict(normal_price_context=dict(msrp=None,retailer_msrp=None),mapping=None,
                        lower_peer_price='219.99',next_shop=dict(price='219.99',total=False),shipping_verified=False)
        with patch('tcg_bot.price_comparison.assess',return_value=assessment),patch(
                'tcg_bot.holoskop.reference',return_value=None):
            self.assertIsNone(price_alerts.benchmark(row,self.cfg,{},NOW,low))
            self.assertIsNone(price_alerts.benchmark(row,self.cfg,{},NOW,low,dict(kind='floor',at=NOW-300)))
            row['price']='219.99'
            assessment.update(lower_peer_price=None,next_shop=dict(price='269.99',total=False))
            self.assertEqual(price_alerts.benchmark(row,self.cfg,{},NOW,low)['kind'],'floor')

    def test_cheaper_live_listing_also_blocks_same_shop_price_drop(self):
        self.ditto(NOW)
        self.state['tcgcheck_public']['pages'][tcgcheck.CORE[0]]['rows'][0][2]='44.99'
        self.assertEqual(self.tick(4650),[])
        self.assertEqual(self.tick(4600,300),[])
        msg=self.tick(4498,600)[0]['embeds'][0]
        self.assertIn('TIEF UNTERBOTEN',msg['title'])
        self.assertIn('44,99 € → 44,98 €',msg['description'])

    def test_more_expensive_than_holoskop_even_before_postage(self):
        for name, price, peer, shipped in [('Ditto','79.99','80.00','75.19'), ('Mew','59.90','69.99','54.89')]:
            with self.subTest(name=name):
                row = dict(price=price,availability_status='in_stock',shipping_cost=None)
                result = dict(normal_price_context=dict(msrp=None,retailer_msrp=None),
                              lower_peer_price=None,next_shop=dict(price=peer,total=False),
                              mapping=None,shipping_verified=False)
                with patch('tcg_bot.price_comparison.assess',return_value=result), patch(
                        'tcg_bot.holoskop.reference',return_value=dict(total=shipped,at=NOW)):
                    self.assertIsNone(price_alerts.benchmark(row,self.cfg,{},NOW))
                    self.assertIsNone(price_alerts.benchmark(row,self.cfg,{},NOW,
                        pending=dict(kind='drop',at=NOW-300)))
                    self.assertEqual(price_alerts.comparisons(row,self.cfg,{},NOW,result)[0],'cheaper_delivered')

    def test_red_cardmarket_comparison_cannot_be_sent_as_information(self):
        from tcg_bot import price_comparison
        self.ditto(NOW)
        self.tick(5000)
        row = dict(next(iter(self.state['preorder_quotes'].values())),
                   title='Pokémon TCG – First Partner Illustration Collection Series 3 – EN',
                   language='EN',price='34.99',price_alert=dict(kind='comparison',base='54.99'),
                   pricing=dict(basis_kind='price_update'))
        result = price_comparison.assess(row,self.cfg,self.state,NOW)
        result.update(code='cm_above',cardmarket=dict(trend='25.81'),next_shop=dict(price='54.99',total=False))
        skipped = {}
        with patch.object(price_comparison,'assess',return_value=result):
            self.assertEqual(price_alerts.notifications([row],self.cfg,self.state,NOW,skipped),[])
        self.assertEqual(skipped,{'PRICE_GUARD_CM_ABOVE':1})

    def test_uvp_does_not_veto_a_verified_market_drop(self):
        self.ditto(NOW)
        self.assertEqual(self.tick(5800),[])
        msg = self.tick(5500,300)[0]['embeds'][0]
        self.assertIn('58,00 € → 55,00 €',msg['description'])
        self.assertIn('über UVP',msg['description'])
        self.assertIn('keine Kaufempfehlung',msg['description'])
        self.assertNotIn('Zuschlagen',msg['description'])
        with patch('tcg_bot.deal_board.rating',return_value=2):
            self.assertEqual(self.tick(4500,600),[])

    def test_receipt_blocks_another_seller_even_after_stock_reset(self):
        self.ditto(NOW)
        self.assertEqual(len(self.tick(4400)),1)
        record = next(iter(self.state['preorder_products'].values()))
        record.pop('daily_lows')
        self.state['fast_targets']={}
        self.shop.update(id='another',name='Another Shop',base_url='https://another.test')
        self.cfg['preorder_watch']['trusted_shop_ids']=['another']
        self.offer.update(key='another:123',shop='another',seller='Another Shop',shop_name='Another Shop',
                          url='https://another.test/products/fb11?variant=123')
        self.assertEqual(self.tick(4500,300),[])
        self.assertEqual(self.tick(4400,600),[])
        self.variant['available']=False
        self.assertEqual(self.tick(4400,900),[])
        self.variant['available']=True
        self.assertEqual(self.tick(4450,1200),[])
        self.assertEqual(len(self.tick(4399,1500)),1)

    def test_batch_keeps_one_per_variant_and_checks_previous_shipping(self):
        self.ditto(NOW)
        self.tick(5000)
        row = dict(next(iter(self.state['preorder_quotes'].values())),price='43.00',shipping_cost='1.00')
        cheaper = dict(row,price='42.99')
        other = dict(row,language='EN')
        rows = [row,cheaper,dict(cheaper),other]
        self.assertEqual(price_alerts.notifications(rows,self.cfg,self.state,NOW,{}),[cheaper,other])
        record = next(iter(self.state['preorder_products'].values()))
        record['last_alert'] = dict(price='44.00',shipping_cost='0',at=NOW-1,board_key=record['board_key'])
        self.assertEqual(price_alerts.notifications([row,other],self.cfg,self.state,NOW,{}),[other])
        self.assertEqual(price_alerts.notifications([cheaper],self.cfg,self.state,NOW,{}),[cheaper])
        self.assertEqual(price_alerts.sent_prices(self.state,NOW+30*86400),{})

    def test_price_follows_the_market_instead_of_one_retailer(self):
        from copy import deepcopy
        self.ditto(NOW)
        self.state['tcgcheck_public']['pages'][tcgcheck.CORE[0]]['rows'][0][2]='95.00'
        self.assertEqual(self.tick(9000),[])
        record = next(iter(self.state['preorder_products'].values()))
        other = deepcopy(record)
        other['confirmed_price'].update(price='80.00',group='other.test')
        other['confirmed_price']['identity'][1] = 'different retailer key'
        other['confirmed_price']['identity'][2] = None
        self.state['preorder_products']['other'] = other
        self.assertEqual(self.tick(8500,300),[])
        self.assertEqual(self.tick(8000,600),[])
        msg = self.tick(7900,900)[0]['embeds'][0]
        self.assertIn('80,00 € → 79,00 €',msg['description'])
        self.assertEqual(self.tick(7900,1200),[])
        self.assertEqual(self.tick(8100,1500),[])

    def test_market_drop_above_older_unreported_low_is_relevant(self):
        self.ditto(NOW)
        self.state['tcgcheck_public']['pages'][tcgcheck.CORE[0]]['rows'][0][2]='85.00'
        self.assertEqual(self.tick(8000),[])
        record = next(iter(self.state['preorder_products'].values()))
        day = record['daily_lows'][0][0]
        record['daily_lows'].insert(0,[day-15,'60.00'])
        msg = self.tick(7500,300)[0]['embeds'][0]
        self.assertIn('80,00 € → 75,00 €',msg['description'])
        self.assertIn('über UVP',msg['description'])

    def test_confirmed_market_drop_survives_old_instant_and_daily_receipts(self):
        self.ditto(NOW)
        self.state['tcgcheck_public']['pages'][tcgcheck.CORE[0]]['rows'][0][2]='85.00'
        self.assertEqual(self.tick(8000),[])
        record = next(iter(self.state['preorder_products'].values()))
        receipt = dict(at=NOW-14*86400,price='70.00',shipping_cost='0',
                       board_key=record['board_key'],episode=0)
        record['last_alert'] = receipt
        self.state['preorder_products']['other'] = dict(board_key=record['board_key'])
        self.state['near_retail_discord_sent'] = {'other':dict(receipt,price='69.00')}
        self.assertEqual(self.tick(8000,300),[])
        msg = self.tick(7500,600)[0]['embeds'][0]
        self.assertIn('80,00 € → 75,00 €',msg['description'])
        self.assertEqual(self.tick(7500,900),[])
        self.assertEqual(self.tick(7900,1200),[])

    def test_recent_receipt_still_blocks_even_when_an_older_receipt_is_cheaper(self):
        self.ditto(NOW)
        self.state['tcgcheck_public']['pages'][tcgcheck.CORE[0]]['rows'][0][2]='85.00'
        self.assertEqual(self.tick(8000),[])
        record = next(iter(self.state['preorder_products'].values()))
        record['last_alert'] = dict(price='69',episode=0,at=NOW-14*86400)
        self.state['preorder_products']['other'] = dict(board_key=record['board_key'])
        self.state['near_retail_discord_sent'] = {'other':dict(price='74',at=NOW-3600)}
        self.assertEqual(self.tick(7500,300),[])
        self.assertEqual(len(self.tick(7399,600)),1)

    def test_comparison_alone_keeps_longer_deduplication(self):
        self.ditto(NOW)
        self.assertEqual(len(self.tick(4400)),1)
        record = next(iter(self.state['preorder_products'].values()))
        record['last_alert']['at'] = NOW-14*86400
        record.pop('confirmed_price')
        self.assertEqual(self.tick(4500,300),[])

    def test_expiring_a_receipt_cannot_turn_an_unchanged_price_into_a_drop(self):
        self.ditto(NOW)
        self.state['tcgcheck_public']['pages'][tcgcheck.CORE[0]]['rows'][0][2]='85.00'
        self.assertEqual(self.tick(8000),[])
        record = next(iter(self.state['preorder_products'].values()))
        record['last_alert'] = dict(price='74',episode=0,at=NOW-86400+300)
        self.assertEqual(self.tick(7500,300),[])
        self.assertEqual(self.tick(7500,600),[])
        self.assertEqual(len(self.tick(7400,900)),1)

    def test_old_low_alone_cannot_mark_a_market_drop_too_expensive(self):
        self.ditto(NOW)
        self.assertEqual(self.tick(5000),[])
        record = next(iter(self.state['preorder_products'].values()))
        day = record['daily_lows'][0][0]
        record['daily_lows'].insert(0,[day-15,'30.00'])
        row = dict(next(iter(self.state['preorder_quotes'].values())), price='45.00',
                   shipping_cost='0', pricing=dict(basis_kind='price_update'),
                   price_alert=dict(kind='floor',market_drop=True,at=NOW-60,base='50.00',value='45.00'))
        self.assertEqual(price_alerts.notifications([row],self.cfg,self.state,NOW,{}),[row])
        self.assertTrue(row['information_only'])
        self.assertIn('30-Tage-Tief',row['market_info'])

    def test_expensive_peer_alone_never_creates_a_price_comparison(self):
        row = dict(price='79.99',availability_status='in_stock',shipping_cost=None)
        result = dict(normal_price_context=dict(msrp=None,retailer_msrp=None),
                      lower_peer_price=None,next_shop=dict(price='80.00',total=False),
                      mapping=None,shipping_verified=False)
        with patch('tcg_bot.price_comparison.assess',return_value=result), patch(
                'tcg_bot.holoskop.reference',return_value=None):
            self.assertIsNone(price_alerts.benchmark(row,self.cfg,{},NOW))

    def test_expired_sold_out_and_other_formats_cannot_set_the_live_market(self):
        def product(board, price, age, status='in_stock'):
            return dict(board_key=board,status=status,episode=0,confirmed_price=dict(
                identity=[board,'sku',None,0],at=NOW-age,price=price,group='other'))
        products={'A':product('18DE','75',100),'B':product('36DE','80',120),
                  'C':product('36DE','64',86401),'D':product('36DE','63',30,'out_of_stock'),
                  'E':product('36EN','62',120),'F':product('36DE-preorder','61',120)}
        lows = price_alerts.previous_lows(products,NOW)
        self.assertEqual(lows['36DE']['price'],'80')
        self.assertEqual(lows['18DE']['price'],'75')
        self.assertEqual(len(lows),4)

    def test_postage_cannot_turn_a_drop_into_a_more_expensive_total(self):
        row = dict(price='79.00',availability_status='in_stock',shipping_cost='5',retailer_group='new')
        low = dict(price='80',total='82',group='old',at=NOW-300)
        result = dict(normal_price_context=dict(msrp=None,retailer_msrp=None),
                      lower_peer_price=None,next_shop=None,mapping=None,shipping_verified=True)
        with patch('tcg_bot.price_comparison.assess',return_value=result), patch(
                'tcg_bot.holoskop.reference',return_value=None):
            self.assertIsNone(price_alerts.benchmark(row,self.cfg,{},NOW,low))
            row['shipping_cost']='2'
            self.assertTrue(price_alerts.benchmark(row,self.cfg,{},NOW,low)['market_drop'])

    def test_receipt_of_a_cheaper_total_is_independent_of_cheapest_item(self):
        def product(price, total):
            return dict(confirmed_price=dict(identity=['board','sku',None,0],at=NOW-1,
                        price=price,total=total,group='other'))
        lows = price_alerts.previous_lows({'A':product('80','90'),'B':product('82','85')},NOW)
        self.assertEqual((lows['board']['price'],lows['board']['total']),('80','85'))

    def test_no_over_uvp_alert_from_one_shop_without_market_evidence(self):
        self.ditto(NOW)
        self.state['tcgcheck_public']['pages'][tcgcheck.CORE[0]]['rows'][0][2]=None
        self.assertEqual(self.tick(8000),[])
        self.assertEqual(self.tick(7500,300),[])
