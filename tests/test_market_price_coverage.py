"""Regressions for market candidates without treating CM as a live retail offer."""
import copy
from decimal import Decimal
import unittest

from tcg_bot import cardmarket_catalog as catalogue, daily_prices, preorders, price_comparison as pc
from test_fast_lane import FastLane, NOW


class MarketPriceCoverage(unittest.TestCase):
    def setUp(self):
        self.lane = FastLane()
        self.lane.setUp()
        self.cfg, self.state = self.lane.cfg, self.lane.state
        self.cfg['references'] = []
        self.cfg['market']['price_references'] = []
        self.cfg['preorder_watch'].update(price_references=[], user_price_guides=[])
        self.cfg['price_comparison']['products'] = []
        self.cfg['price_comparison']['market_candidate_enabled'] = True
        self.cfg['price_comparison']['retail_caps'] = []
        self.cfg['community_watch']['enabled'] = False
        self.cfg['drop_watch']['enabled'] = False
        self.configure('Dragon Ball Fusion World FB99 Future Dawn Display EN',
                       '24 Booster; 12 Karten pro Booster', 8000, 13,
                       'Future Dawn Booster Box [Fusion World]', 1052, '120', '110', '115', '118')
        self.state['cardmarket_names'] = {'fw': {'aliases': {'FB99': 'future dawn'}}}

    def configure(self, title, description, cents, game, cm_name, category, trend, low, avg7, avg30):
        self.lane.client.product.update(title=title, description=description)
        self.lane.client.product['variants'][0]['price'] = cents
        self.lane.client.button = '<button>Add to cart</button>'
        self.lane.offer.update(title=title, description=description, price=str(Decimal(cents)/100))
        rows = catalogue.catalogue([dict(idProduct=990001, name=cm_name, idCategory=category)], game)
        self.state['cardmarket_daily'] = {str(game): {'catalogue': rows, 'products': {
            '990001': dict(product_id=990001, name=cm_name, category_id=category,
                           at=NOW, trend=trend, low=low, avg1=avg7, avg7=avg7, avg30=avg30,
                           currency='EUR')}}}

    def live_quote(self, now=NOW, **overrides):
        row, error = preorders.live(self.lane.offer, self.lane.shop, self.lane.client, now)
        self.assertIsNone(error)
        row, error = preorders.identity(row, self.cfg)
        self.assertIsNone(error)
        row.update(validated_at=now, retailer_group='example.test', **overrides)
        self.state['preorder_quotes'] = {row['product_key']: row}
        return row

    def snapshot(self):
        return next(iter(self.state['cardmarket_daily'].values()))['products']['990001']

    def test_real_route_recovers_missing_anchor_and_does_not_invent_retail(self):
        report, sent = self.lane.run_fast(NOW)
        self.assertEqual(len(sent), 1)
        self.assertEqual(report['preorder_watch']['market_coverage']['QUALIFIED'], 1)
        embed = sent[0]['embeds'][0]
        self.assertIn('CM-Preiskandidat', embed['title'])
        self.assertIn('WATCH', embed['title'])
        self.assertEqual(embed['color'], 0xE5A50A)
        self.assertIn('30.00 € zusätzlich', str(embed))
        self.assertIn('keine Retail-/UVP-Referenz', str(embed))
        self.assertTrue(all('retail_observation' not in x for x in self.state['preorder_products'].values()))
        self.assertEqual(self.lane.run_fast(NOW+300)[1], [])

    def test_unknown_shipping_is_conditional_not_a_confirmed_total(self):
        row = self.live_quote()
        result = pc.market_only_candidate(row, self.cfg, self.state, NOW)
        self.assertEqual(result['max_total_eur'], '110.00')
        self.assertEqual(result['max_shipping_eur'], '30.00')
        self.assertFalse(result['shipping_known'])
        self.assertFalse(result['strong'])
        self.assertIn('Versand offen', result['why'])
        self.assertIsNone(pc.retail_reference(row, self.cfg, NOW))

    def test_price_near_low_missing_history_or_stale_snapshot_remain_silent(self):
        row = self.live_quote()
        snap = self.snapshot()
        for changes in ({'low':'79'}, {'low':'82'}, {'avg7':None,'avg30':None},
                        {'at':NOW-49*3600}, {'low':'0.99'}):
            old = dict(snap)
            snap.update(changes)
            self.assertIsNone(pc.market_only_candidate(row,self.cfg,self.state,NOW), changes)
            snap.clear(); snap.update(old)
        self.assertIsNone(pc.market_only_candidate(row,self.cfg,self.state,NOW+1))

    def test_exact_quote_and_seller_checks_cannot_be_bypassed(self):
        row = self.live_quote()
        self.assertIsNone(pc.market_only_candidate(dict(row,price='5'),self.cfg,self.state,NOW))
        self.assertIsNone(pc.market_only_candidate(dict(row,shipping_cost='0'),self.cfg,self.state,NOW))
        row['add_to_cart_available'] = False
        self.assertIsNone(pc.market_only_candidate(row,self.cfg,self.state,NOW))
        row['add_to_cart_available'] = True
        self.cfg['preorder_watch']['trusted_shop_ids'] = []
        self.assertIsNone(pc.market_only_candidate(row,self.cfg,self.state,NOW))

    def test_existing_retail_cap_is_not_bypassed_by_market_fallback(self):
        row = self.live_quote()
        self.cfg['preorder_watch']['price_references'] = [dict(comparison_key=row['comparison_key'],
            price_eur='60',kind='observed_retail',verified_on='2026-10-01',valid_until='2026-10-31',
            note='Fixture: verified lower retail',evidence_url='https://example.test/retail')]
        diagnostic = {}
        self.assertIsNone(preorders.price_check(row,[row],self.cfg,NOW,diagnostics=diagnostic,state=self.state))
        self.assertEqual(diagnostic['reason'],'ABOVE_REVIEWED_RETAIL_CAP')

    def test_sealed_margin_calculates_maximum_total_instead_of_fake_shipping(self):
        self.configure('Pokémon Future Dawn Display DE','36 Booster',6000,6,
                       'Future Dawn Booster Box',53,'100','95','100','105')
        row = self.live_quote()
        self.assertIsNone(pc.market_only_candidate(row,self.cfg,self.state,NOW))
        self.cfg['price_comparison']['retail_caps']=[dict(id='fixture-normal',franchise='Pokémon',
            language='DE',product_type='display',title_pattern='Future Dawn',packs=36,
            price_eur='75',kind='observed_retail',verified_on='2026-10-01',url='https://example.test/normal',note='fixture')]
        result = pc.market_only_candidate(row,self.cfg,self.state,NOW)
        self.assertEqual(result['max_total_eur'],'80.90')
        self.assertEqual(result['max_shipping_eur'],'20.90')
        self.assertEqual(pc.assess(row,self.cfg,self.state,NOW)['code'],'cm_candidate')
        row.update(price='80')
        self.assertIsNone(pc.market_only_candidate(row,self.cfg,self.state,NOW))
        row.update(price='60',shipping_cost='21')
        self.assertIsNone(pc.market_only_candidate(row,self.cfg,self.state,NOW))
        row['shipping_cost']='8'
        self.assertTrue(pc.market_only_candidate(row,self.cfg,self.state,NOW)['shipping_known'])
        self.assertEqual(pc.assess(row,self.cfg,self.state,NOW)['code'],'cm_candidate')

    def test_daily_route_shows_yellow_candidate_not_green_retail(self):
        row = self.live_quote()
        self.cfg['daily_prices'].update(enabled=True,discord_enabled=True,
                                        discord_near_retail_only=True,require_good_retail=True)
        sent = []
        report = daily_prices.run(self.cfg,self.state,NOW,lambda msg:sent.append(msg) or 'id')
        self.assertEqual(report['offers_sent'],1)
        self.assertIn('CM-Preiskandidat',str(sent[0]))
        self.assertIn('WATCH',str(sent[0]))
        self.assertNotIn('Guter Retailpreis',str(sent[0]))

    def test_explicit_deposit_damage_and_regional_box_excluded(self):
        row = self.live_quote()
        original = row['description']
        for description in (original+' 50% Anzahlung',original+' Folie beschädigt',
                            '24 Booster; 6 cards per pack'):
            row['description'] = description
            self.assertIsNone(pc.market_only_candidate(row,self.cfg,self.state,NOW))
        row['description']=original
        self.assertIsNotNone(pc.market_only_candidate(row,self.cfg,self.state,NOW))

    def test_qualified_market_alert_rechecked_before_send(self):
        row = self.live_quote()
        row['pricing'] = pc.market_only_candidate(row,self.cfg,self.state,NOW)
        self.assertIsNone(pc.purchase_alert_block(row,self.cfg,self.state,NOW))
        self.snapshot()['avg7']=None
        self.snapshot()['avg30']=None
        self.assertEqual(pc.purchase_alert_block(row,self.cfg,self.state,NOW),'market_candidate_not_confirmed')

    def test_inflated_figure_collection_not_a_candidate_even_with_high_cm(self):
        self.configure('Pokémon 30 Jahre Figuren-Kollektion Mewtu – Deutsch','5 Booster',5499,6,
                       '30th Celebration Mewtwo Figure Collection',1015,'100','90','95','95')
        self.cfg['price_comparison']['retail_caps']=[dict(id='figure',franchise='Pokémon',
            language='DE',product_type='collection',title_pattern='30 Jahre.*Figuren-Kollektion.*Mewtu',
            packs=5,price_eur='36.99',kind='observed_retail',verified_on='2026-10-01',
            url='https://example.test/normal',note='fixture')]
        row = self.live_quote()
        self.assertEqual(pc.assess(row,self.cfg,self.state,NOW)['code'],'retail_cap_exceeded')
        self.assertEqual(pc.purchase_alert_block(row,self.cfg,self.state,NOW),'retail_cap_exceeded')
        self.assertIsNone(pc.market_only_candidate(row,self.cfg,self.state,NOW))
        diagnostic={}
        self.assertIsNone(preorders.price_check(row,[row],self.cfg,NOW,diagnostics=diagnostic,state=self.state))
        self.assertEqual(diagnostic['reason'],'ABOVE_REVIEWED_RETAIL_CAP')
        self.assertIn('+48.7 %', pc.normal_price_text(pc.normal_price_context(row,self.cfg,NOW),Decimal('54.99'),self.cfg))
        report,sent=self.lane.run_fast(NOW)
        self.assertEqual(sent,[])

    def test_moderate_premium_still_possible_with_independent_market_evidence(self):
        row=self.live_quote()
        self.cfg['price_comparison']['retail_caps']=[dict(id='fixture',franchise='Dragon Ball',
            language='EN',product_type='display',title_pattern='Future Dawn',packs=24,
            price_eur='75',kind='observed_retail',verified_on='2026-10-01',
            url='https://example.test/retail',note='fixture')]
        candidate=pc.market_only_candidate(row,self.cfg,self.state,NOW)
        self.assertIsNotNone(candidate)
        self.assertEqual(pc.assess(row,self.cfg,self.state,NOW)['code'],'retail_premium')
        self.assertIsNone(pc.purchase_alert_block(dict(row,pricing=candidate),self.cfg,self.state,NOW))
        self.snapshot()['low']='70'
        self.assertIsNone(pc.market_only_candidate(row,self.cfg,self.state,NOW))

    def test_official_msrp_and_lower_retail_remain_separate(self):
        row=self.live_quote()
        self.cfg['preorder_watch']['price_references']=[dict(comparison_key=row['comparison_key'],
            price_eur='100',kind='msrp',verified_on='2026-09-01',valid_until='2026-09-30',
            note='fixture manufacturer source',evidence_url='https://example.test/msrp')]
        self.cfg['price_comparison']['retail_caps']=[dict(id='retail',franchise='Dragon Ball',
            language='EN',product_type='display',title_pattern='Future Dawn',packs=24,
            price_eur='75',kind='observed_retail',verified_on='2026-10-01',
            url='https://example.test/retail',note='fixture')]
        ctx=pc.normal_price_context(row,self.cfg,NOW)
        self.assertEqual(ctx['msrp']['price_eur'],'100')
        self.assertEqual(ctx['normal']['price_eur'],'75')
        self.assertIsNone(pc.retail_reference(row,self.cfg,NOW))
        text=pc.normal_price_text(ctx,Decimal('80'),self.cfg)
        self.assertIn('Hersteller-UVP: **100.00 €**',text)
        self.assertIn('75.00 €',text)

    def test_normal_price_policy_applies_to_one_piece_and_naruto_not_just_pokemon(self):
        self.cfg['disabled_franchises']=[]  # Exercise the shared policy even for an inactive lane.
        for family,title in [('One Piece','One Piece OP99 Future Dawn Display EN'),
                             ('Naruto','Naruto Mythos Future Dawn First Edition Display EN')]:
            row,error=preorders.identity(dict(self.lane.offer,title=title,description='24 Booster',price='90'),self.cfg)
            self.assertIsNone(error)
            self.cfg['preorder_watch']['price_references']=[dict(comparison_key=row['comparison_key'],
                price_eur='60',kind='observed_retail',verified_on='2026-09-01',valid_until='2026-09-30',
                note='fixture historical retailer',evidence_url='https://example.test/normal')]
            self.assertTrue(pc.over_reviewed_price_cap(row,self.cfg,NOW))
            self.assertEqual(pc.purchase_alert_block(row,self.cfg,self.state,NOW),'retail_cap_exceeded')

    def test_exact_date_suffix_is_logistics_not_another_sku(self):
        row = self.live_quote()
        title = row['title'] + ' Preorder - ETA: 12.03.2027'
        self.assertEqual(pc.match_product(dict(row,title=title),self.cfg,self.state)['product_id'],990001)
        self.assertIsNone(pc.match_product(dict(row,title=title+' Collector Edition'),self.cfg,self.state))


if __name__ == '__main__':
    unittest.main()
