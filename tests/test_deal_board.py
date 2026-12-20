"""Public price table, product identity, chronological history and Discord cards."""
from decimal import Decimal
from unittest import TestCase
from unittest.mock import Mock
from tcg_bot import tcgcheck as tc, deal_board as board, deal_details as details
from tcg_bot import preorders, price_comparison as pc
from tcg_bot.http import Client, FetchError
from tcg_bot.__main__ import load_config
from test_deal_details import NOW

TABLE = """<table><thead><tr><th>Produkt</th><th>UVP</th><th>Preis</th></tr></thead>
<tbody><tr><td><a href="/unused">30 Jahre Ditto Premium Kollektion</a></td>
<td>46,99&nbsp;€</td><td>59,99 €</td></tr>
<tr><td>30 Jahre Mew Mini Tin</td><td>13,99 €</td><td>Keine Angebote</td></tr>
<tr><td>30 Jahre Mewtu Mini Tin</td><td>13,99 €</td><td>18,99 €</td></tr>
<tr><td>30 Jahre Top Trainer Box Case</td><td>1.200,00 €</td><td>1,00 €</td></tr></tbody></table>"""


class Portal(TestCase):
    def setUp(self):
        self.cfg = load_config('config/config.json')
        self.assertFalse(self.cfg['price_comparison']['public_tcgcheck'])
        self.client = Mock()
        # No live requests while only dated public observations are configured.
        self.assertFalse(tc.refresh(self.cfg,{},self.client,NOW)['live'])
        self.assertEqual(tc.refresh({'price_comparison':{'enabled':False}}, {},
                                    self.client,NOW)['status'],'disabled')
        self.client.public_tcgcheck.assert_not_called()
        self.cfg['price_comparison']['public_tcgcheck'] = True
        self.client.public_tcgcheck.return_value = TABLE
        self.state = {}
        tc.refresh(self.cfg, self.state, self.client, NOW)
        self.row = dict(shop='alpha',variant_id='1',product_type='collection',language='DE',franchise='Pokémon',
                        title='Pokémon 30 Jahre Premium-Kollektion Ditto DE', price='79.99',
                        currency='EUR',variant='Default Title',description='8 Booster',gtin='196214147454')

    def test_exact_public_price_and_uvp_can_only_tighten_limit(self):
        hit = tc.lookup(self.row,None,self.state,NOW)
        self.assertEqual((hit['uvp'],hit['price']),('46.99','59.99'))
        self.cfg['price_comparison']['retail_caps'] = []
        self.assertEqual(pc.purchase_alert_block(self.row,self.cfg,self.state,NOW),'retail_cap_exceeded')
        self.assertIsNone(pc.assess(self.row,self.cfg,self.state,NOW)['retail'])
        self.assertIsNone(tc.lookup(self.row,None,self.state,NOW+tc.TTL+1))
        for change in (dict(language='EN'),dict(description='6 Booster'),dict(variant='Zufall')):
            self.assertIsNone(tc.lookup(self.row|change,None,self.state,NOW))

    def test_motif_no_offers_and_header_required(self):
        self.assertEqual(tc.parse(TABLE.replace('UVP','Summe')),[])
        self.assertEqual(tc.parse(TABLE)[-1][1],'1200.00')
        self.assertIsNone(tc.amount('ab 2.00 $'))
        row = dict(self.row,title='Pokemon 30 Jahre Mini Tin Mew Deutsch',product_type='mini_tin')
        self.assertIsNone(tc.lookup(row,None,self.state,NOW)['price'])
        self.assertEqual(tc.lookup(dict(row,title=row['title'].replace('Mew','Mewtu')),None,self.state,NOW)['price'],'18.99')
        self.assertIsNone(tc.lookup(dict(row,title='30 Jahre Mini Tin'),None,self.state,NOW))

    def test_robots_error_rate_and_path_guard(self):
        self.assertEqual(tc.refresh(self.cfg,self.state,self.client,NOW+30)['status'],'cooldown')
        self.client.public_tcgcheck.assert_called_once_with(tc.ROOT+tc.CORE[0])
        self.client.public_tcgcheck.side_effect = FetchError('robots.txt disallows this endpoint')
        tc.refresh(self.cfg,self.state,self.client,NOW+301)
        self.assertEqual(tc.refresh(self.cfg,self.state,self.client,NOW+3600)['status'],'cooldown')
        for path in ('https://evil.test/',tc.ROOT+'api/v1/products',tc.ROOT+'pokemon/set/de/../index'):
            with self.assertRaises(FetchError):
                Client().public_tcgcheck(path)

    def test_bundle_is_not_a_36_pack_display(self):
        self.state['tcgcheck_public']['pages'][tc.CORE[1]] = dict(at=NOW,rows=[
            ['Delta Herrschaft Booster Bundle','29.99','29.99']])
        row=dict(self.row,title='Pokémon ME06 Delta-Herrschaft Boosterbundle (6 Booster)',product_type='bundle',description='')
        self.assertEqual(tc.lookup(row,None,self.state,NOW)['uvp'],'29.99')
        row.update(title='Pokémon Delta-Herrschaft Booster Bundle',description='12 Booster')
        self.assertIsNone(tc.lookup(row,None,self.state,NOW))

    def test_half_and_whole_display_must_not_collide(self):
        path = tc.CORE[1]
        self.state['tcgcheck_public']['pages'][path] = dict(at=NOW,rows=[
            ['Delta Herrschaft Display','179.99','154.99'],['Delta Herrschaft 18er Display','89.82','89.82']])
        row=dict(self.row,title='Pokémon ME06 Delta-Herrschaft Display',product_type='display',description='')
        self.assertIsNone(tc.lookup(row,None,self.state,NOW))
        for n, value in [(18,'89.82'),(36,'154.99')]:
            self.assertEqual(tc.lookup(row|{'packs':n},None,self.state,NOW)['price'],value)

    def test_pack_price_outlier_not_a_display_quote(self):
        self.state['tcgcheck_public']['pages']['one-piece/set/en/the-time-of-battle/index'] = dict(
            at=NOW,rows=[['The Time of Battle Booster Box','120.00','7.99']])
        row=dict(self.row,franchise='One Piece',language='EN',title='One Piece OP16 The Time of Battle Booster Box EN',
                 description='24 Booster',product_type='display')
        hit=tc.lookup(row,None,self.state,NOW)
        self.assertTrue(hit['suspect'])
        self.assertIsNone(hit['price'])

    def test_blisters_tins_boxes_etb_and_displays(self):
        for kind,n in [('tin',4),('mini_tin',2),('collection',8),('etb',9),('display',36),
                       ('bundle',6),('box',4),('tin_display',20),('deck_set',3)]:
            self.assertEqual(board.quantity(dict(self.row,product_type=kind,description=f'{n} Booster')),n)
        row=dict(self.row,title='3-Pack-Blister Jurob',product_type='blister',description='')
        self.assertEqual(board.quantity(row),3)
        self.assertIsNone(board.quantity(row|{'description':'6 Booster'}))
        self.assertIsNone(board.quantity(row|{'title':'Blister'}))


class Cards(TestCase):
    def setUp(self):
        self.cfg = load_config('config/config.json')
        self.state = {'preorder_quotes':{},'preorder_products':{}}
        self.row = dict(shop='alpha',seller='Alpha',currency='EUR',title='Pokémon 30 Jahre Premium-Kollektion Ditto DE',
                        variant='Default Title',gtin='196214147454',description='8 Booster',variant_id='123',
                        price='39.99',availability_status='in_stock',add_to_cart_available=True,available=True,
                        validated_at=NOW, live_validated=True,url='https://alpha.test/product',shipping_cost='2.00')
        self.row = preorders.identity(self.row,self.cfg)[0]

    def record(self,day,price,shop):
        now=NOW-day*86400
        o = preorders.identity(dict(self.row,validated_at=now,price=str(price),shop=shop,seller=shop,
                                    url='https://'+shop+'.test/item'),self.cfg)[0]
        self.state['preorder_quotes'][o['product_key']] = o
        self.state['preorder_products'].setdefault(o['product_key'],{})
        details.record_prices(self.state,now,self.cfg)
        return o

    def test_one_low_per_calendar_day_no_future_or_stale_quote(self):
        self.record(31,1,'alpha')
        self.record(30,52,'alpha')
        self.record(1,63,'alpha')
        self.record(1,59,'beta')
        self.record(1,58,'beta')
        self.record(0,51,'gamma')
        self.record(0,54,'delta')
        row=self.record(0,39.99,'alpha')
        result=pc.assess(row,self.cfg,self.state,NOW)
        self.assertEqual(board.history(row,result,self.state,NOW),(Decimal('52'),Decimal('55'),2))
        self.assertEqual(result['next_shop']['shop'],'gamma')
        self.assertEqual(Decimal(result['next_shop']['price']),53)
        self.assertEqual(board.history(row|{'availability_status':'preorder'},result,self.state,NOW)[2],0)
        self.assertEqual(board.history(row|{'language':'EN'},result,self.state,NOW)[2],0)
        self.assertEqual(board.history(row|{'channel':'pickup'},result,self.state,NOW)[2],0)

    def test_card_with_and_without_confirmation(self):
        for day in range(7,0,-1):
            self.record(day,49,'beta')
        self.record(0,60,'beta')
        row=self.record(0,39.99,'alpha')
        res=pc.assess(row,self.cfg,self.state,NOW)
        res.update(code='retail_deal',retail=res['normal_price_context']['normal'],cardmarket={'trend':'73'})
        card=board.board(row,res,self.state,NOW)
        self.assertTrue(card['mega'])
        for text in ['Zuschlagen','41,99 €','5,25 €','7/30 Tage','30-Tage-Durchschnitt','62,00 €']:
            self.assertIn(text,card['body'])
        for change in [dict(next_shop=None),dict(shipping_verified=False),dict(code='cm_low_warning'),
                       dict(tcgcheck={'uvp':'46.99','price':'36','at':NOW,'url':tc.ROOT,'suspect':False})]:
            self.assertFalse(board.board(row,res|change,self.state,NOW)['mega'])
        card=board.board(row,res|{'shipping_verified':False},self.state,NOW)
        self.assertNotIn('inkl. Versand',card['body'].split('🎴')[-1])
        self.assertIsNone(card['score'])

    def test_upc_day_night_different_keys(self):
        def key(name):
            return board.fingerprint(dict(self.row,title='Pokémon 30 Jahre Ultra Premium Kollektion '+name))
        self.assertNotEqual(key('Psiana'),key('Nachtara'))
        self.assertIsNone(key('Tag oder Nacht'))


class SecondarySources(TestCase):
    def test_only_dated_uvp_survives_without_live_prices(self):
        row=dict(franchise='Pokémon',language='DE',title='Pokémon 30 Jahre Premium Kollektion Ditto DE',
                 product_type='collection',description='8 Booster')
        now=tc.reviewed_index()[('pokemon/set/de/',tc.key(row['title'],'Pokémon'))][1]
        hit=tc.lookup(row,None,{},now,reviewed=True)
        self.assertTrue(hit['reviewed'])
        self.assertEqual(hit['uvp'],'46.99')
        self.assertEqual(hit['price'],'59.99')
        expired=tc.lookup(row,None,{},now+tc.TTL+1,reviewed=True)
        self.assertIsNone(expired['price'])
        self.assertTrue(expired['price_expired'])
        self.assertEqual(expired['uvp'],'46.99')
        self.assertIsNone(tc.lookup(row,None,{},now-1,reviewed=True))
        self.assertIsNone(tc.lookup(row,None,{},now+91*86400,reviewed=True))

    def test_holoskop_requires_exact_page_in_stock_and_labeled_shipping(self):
        from tcg_bot import holoskop as h
        url=h.ROOT+'pokemon-30-jahre-ditto-premium-kollektion/'
        body=f'''<link rel="canonical" href="{url}">
        <div>Bester Preis inkl. Versand</div><div>Bester Preis ohne Versand</div>
        <b>79,94&nbsp;€</b> bei Shop · Auf Lager <span>72,99 € zzgl. Versand</span> Zum Shop
        30-Tage-Tief 59,99 € Hoch 75,00 € ohne Versand'''
        self.assertEqual(h.parse(body,url),dict(total='79.94',price='72.99',low='59.99'))
        self.assertIsNone(h.parse(body,url+'else'))
        self.assertIsNone(h.parse(body.replace('Auf Lager','Ausverkauft'),url))
        self.assertIsNone(h.parse(body.replace('79,94','39,99'),url))
        self.assertIsNone(h.parse(body.replace('zzgl. Versand','inkl. Versand'),url))
