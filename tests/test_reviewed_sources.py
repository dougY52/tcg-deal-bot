import json
import unittest
from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from tcg_bot import tcgcheck as tc, price_comparison as pc
from tcg_bot.__main__ import load_config
from tcg_bot.deal_board import board


def stamp(day):
    return datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()


class PublicSnapshots(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config('config/config.json')
        self.row = dict(title='Pokémon 30 Jahre Premium Kollektion Ditto DE',
                        product_type='collection',language='DE',franchise='Pokémon',
                        variant='Default Title',description='8 Booster',shop='sample',
                        price='39.99',currency='EUR',variant_id=1,url='https://example.org/product')
        self.now = stamp('2026-12-20T21:00:00')
        self.data = {tc.CORE[0]:dict(checked_at='2026-12-20T21:00:00+00:00',
                    rows=[['30 Jahre Ditto Premium Kollektion','46.99','59.99']])}

    def test_review_data_valid_and_has_no_ambiguous_names(self):
        pages=json.loads(tc.REVIEW_FILE.read_text(encoding='utf-8'))
        self.assertTrue(pages)
        self.assertEqual(len(tc.build_index(pages)),sum(len(v['rows']) for v in pages.values()))

    def test_duplicate_invalid_price_or_unexpected_url_cannot_match(self):
        data=deepcopy(self.data)
        data[tc.CORE[0]]['rows'].append(['30 Jahre Premium Kollektion Ditto','46.99','38.99'])
        self.assertEqual(tc.build_index(data),{})
        with self.assertRaises(ValueError):
            tc.build_index({'https://evil.example/':self.data[tc.CORE[0]]})
        for value in ('0.00','-2.00','1.235','NaN','inf',42):
            data[tc.CORE[0]]['rows'][0][2]=value
            with self.assertRaises(ValueError):
                tc.build_index(data)

    def test_cached_comparisons_have_independent_price_and_uvp_expiry(self):
        client=Mock()
        with patch.object(tc,'reviewed_index',return_value=tc.build_index(self.data)):
            for age,count,priced in [(-1,0,0),(0,1,1),(tc.TTL,1,1),(tc.TTL+1,1,0),(tc.UVP_TTL+1,0,0)]:
                report=tc.refresh(self.cfg,{},client,self.now+age)
                self.assertEqual((report['products'],report['priced'],report['live']),(count,priced,False))
            client.public_tcgcheck.assert_not_called()
            for change in (dict(language='EN'),dict(title=self.row['title']+' English'),
                           dict(edition='first'),dict(description='6 Booster')):
                self.assertIsNone(tc.lookup(self.row|change,None,{},self.now,reviewed=True))

    def test_card_dates_and_does_not_repeat_an_expired_listing(self):
        with patch.object(tc,'reviewed_index',return_value=tc.build_index(self.data)):
            def body(now):
                res=pc.assess(self.row,self.cfg,{},now)
                return board(self.row,res,{},now)['body']
            fresh=body(self.now)
            self.assertIn('59,99 €',fresh)
            self.assertIn('Stand 20.12. 22:00',fresh)
            later=body(self.now+tc.TTL+1)
            self.assertIn('46,99 €',later)
            self.assertNotIn('59,99 €',later)
            self.assertIn('Händlerpreis offen',later)

    def test_one_piece_outlier_does_not_become_a_display_price(self):
        page='one-piece/set/en/the-time-of-battle/index'
        rows=[['The Time of Battle Booster Box','120.00','7.99']]
        data={page:dict(checked_at='2026-12-20T21:00:00+00:00',rows=rows)}
        with patch.object(tc,'reviewed_index',return_value=tc.build_index(data)):
            item=self.row|dict(title='One Piece OP16 The Time of Battle Booster Box EN',
                               franchise='One Piece',language='EN',product_type='display',description='24 Booster')
            self.assertTrue(tc.lookup(item,None,{},self.now,reviewed=True)['suspect'])
            self.assertIsNone(tc.lookup(item,None,{},self.now,reviewed=True)['price'])
            self.assertEqual(tc.reviewed_coverage(self.now)['priced'],0)

    def test_newer_live_table_takes_precedence(self):
        with patch.object(tc,'reviewed_index',return_value=tc.build_index(self.data)):
            entry={'at':self.now+1,'rows':[['30 Jahre Ditto Premium Kollektion','46.99','49.99']]}
            state={'tcgcheck_public':{'pages':{tc.CORE[0]:entry}}}
            result=tc.lookup(self.row,None,state,self.now+2,reviewed=True)
            self.assertEqual(result['price'],'49.99')
            self.assertFalse(result.get('reviewed'))


class ReferenceHealth(unittest.TestCase):
    def test_each_registry_checked_without_renewing_or_changing_a_personal_budget(self):
        ref=dict(verified_on='2026-12-20',valid_until='2027-01-19')
        cfg=dict(references=[dict(ref,id='retail')],market=dict(price_references=[dict(ref,identity='market')]),
                 preorder_watch=dict(price_references=[dict(ref,comparison_key='box')],user_price_guides=[{}]),
                 price_comparison=dict(products=[dict(product_id=42,retail=ref)]),
                 price_guides=[dict(ref,id='booster')])
        before=deepcopy(cfg)
        self.assertEqual(pc.reference_health(cfg,stamp('2026-12-19'))['current'],0)
        self.assertEqual(pc.reference_health(cfg,stamp('2027-01-11'))['current'],5)
        self.assertEqual(len(pc.reference_health(cfg,stamp('2027-01-12'))['due_soon']),5)
        self.assertEqual(len(pc.reference_health(cfg,stamp('2027-01-20'))['expired']),5)
        self.assertEqual(cfg,before)
