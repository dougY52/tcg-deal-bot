import json
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

from tcg_bot import branch_stock as b
from tcg_bot.http import FetchError


class BranchStockTests(unittest.TestCase):
    def setUp(self):
        self.cfg = json.loads(Path('config/config.json').read_text())
        self.loc = self.cfg['local_stores']
        # Keep pickup parser fixtures independent of the production watchlist.
        self.stores = [
            dict(id='btc', source='breakthecase', name='BreakTheCase', street='Peter-Bied-Straße 47',
                 city='65929 Frankfurt am Main', position=[50.10422, 8.53665]),
            dict(id='myzeil', source='elbenwald', name='Elbenwald Store Frankfurt', street='Zeil 106',
                 city='60313 Frankfurt am Main', position=[50.11487, 8.68135]),
            *self.loc['stores'],
        ]
        self.item = next(p for p in self.loc['products'] if p['set'] == 'Dunkelnacht' and p['format'] == 'Booster')
        self.item['sources'].update(breakthecase='https://www.breakthecase.de/products/test',
                                    elbenwald='https://elbenwald.de/products/test')
        self.loc['products'] = [self.item]
        self.loc['stores'] = self.stores[:1]
        self.state = {}
        self.now = 1800000000
        self.client = Mock(deadline=time.monotonic() + 600)
        self.send = Mock(return_value='confirmed')

    def page(self, price='4.99', stock=True, source='breakthecase', **changes):
        shop = next(s for s in self.stores if s['source'] == source)
        url = self.item['sources'][source]
        offer = dict(price=price, priceCurrency='EUR', url=url+'?variant=42',
                     availability='https://schema.org/'+('InStock' if stock else 'OutOfStock'))
        offer['@type'] = 'Offer'
        p = dict(name='Pokémon Dunkelnacht Booster Deutsch', gtin=self.item['gtin'],
                 sku=url.split('/')[-1], url=url, offers=offer)
        p['@type'] = 'Product'
        p.update(changes)
        result = '<script type="application/ld+json">'+json.dumps(p)+'</script>'
        if source == 'smyths':
            return result
        status = 'Abholung möglich' if stock else 'Abholung momentan nicht möglich'
        return result + (f'<div class="{b.BLOCKS[source]}">{shop["name"]} {status}'
                         f' {shop["street"]}<br>{shop["city"]}</div>')

    def scan(self, body, dry=False):
        self.client.text.return_value = body
        self.now += 1000
        report = dict(alerts=[], errors=[], sent=0)
        b.run(self.cfg, self.state, self.client, self.now, report, None if dry else self.send)
        json.dumps(self.state)
        return report

    def test_production_excludes_specialty_pickup_even_with_saved_history(self):
        self.cfg = json.loads(Path('config/config.json').read_text())
        local = self.cfg['local_stores']
        self.assertEqual({s['source'] for s in local['stores']}, {'smyths'})
        self.assertTrue(local['products'])
        for item in local['products']:
            self.assertEqual(set(item['sources']), {'smyths'})
        self.state['branch_stock'] = {'pause': {k: self.now + 21600 for k in
                                               ('smyths', 'breakthecase', 'elbenwald')}}
        report = self.scan('')
        self.assertEqual(report['local_stores']['paused'], ['smyths'])
        self.assertEqual(report['local_stores']['planned'], len(local['products']))
        self.client.text.assert_not_called()
        self.send.assert_not_called()

    def test_radius_uses_unrounded_km_and_excludes_before_fetch(self):
        self.assertEqual(self.loc['radius_km'], 20)
        self.assertEqual(self.loc['postal_code'], '65934')
        self.assertAlmostEqual(b.distance([0, 0], [0, 1]), 111.195, places=2)
        self.loc['origin'] = [0, 0]
        self.stores[0]['position'] = [0, .18]
        self.assertFalse(self.scan(self.page())['alerts'])
        self.client.text.assert_not_called()
        self.stores[0]['position'] = [0, .179]
        self.assertEqual(self.scan(self.page())['sent'], 1)

    def test_uvp_and_fresh_stock(self):
        self.assertFalse(self.scan(self.page('5.00'))['alerts'])
        self.assertEqual(self.scan(self.page())['sent'], 1)
        self.assertFalse(self.scan(self.page())['alerts'])
        self.assertFalse(self.scan(self.page('5.99'))['alerts'])
        self.assertFalse(self.scan(self.page())['alerts'])
        self.assertEqual(self.scan(self.page('4.49'))['sent'], 1)
        self.assertFalse(self.scan(self.page(stock=False))['alerts'])
        self.assertEqual(self.scan(self.page())['sent'], 1)
        self.assertEqual(self.send.call_count, 3)

    def test_missing_data_does_not_rearm(self):
        self.scan(self.page())
        self.client.text.side_effect = FetchError('HTTP 503')
        deadline = self.client.deadline
        self.assertTrue(self.scan('')['local_stores']['errors'])
        self.assertEqual(self.client.deadline, deadline)
        self.client.text.side_effect = None
        self.scan(self.page().replace('65929', '99999'))
        self.scan(self.page())
        self.assertEqual(self.send.call_count, 1)

    def test_wrong_store_or_product_or_ambiguous_never_sends(self):
        for body in (self.page().replace('65929', '65934'), self.page(gtin='196214137158'),
                     self.page(name='Pokémon Dunkelnacht Booster Englisch'), self.page(offers=[]),
                     self.page().replace('InStock', 'OutOfStock'), self.page('0'),
                     self.page().replace('Abholung möglich', 'Versand in die Filiale'),
                     self.page().replace('EUR', 'GBP'), self.page().replace('Peter-Bied', 'Test')):
            self.assertFalse(self.scan(body)['alerts'])
        self.send.assert_not_called()

    def test_previews_and_receipts(self):
        preview = self.scan(self.page(), dry=True)
        self.assertEqual(preview['alerts'][0]['reason'], 'local_stock')
        self.send.assert_not_called()
        self.send.return_value = None
        self.assertTrue(self.scan(self.page())['errors'])
        self.send.return_value = 'message'
        self.assertEqual(self.scan(self.page())['sent'], 1)
        self.assertEqual(next(iter(self.state['branch_stock']['records'].values()))['message_id'], 'message')

    def test_elbenwald_only_the_right_branch(self):
        self.loc['stores'] = self.stores[1:2]
        body = self.page(source='elbenwald').replace('Abholung möglich', 'Nach Bestellung Abholung verfügbar.')
        other = '<div class="pickup-location__wrapper">Aachen Abholung derzeit nicht verfügbar</div>'
        self.assertEqual(self.scan(other+body)['sent'], 1)
        self.assertFalse(self.scan(body.replace('Frankfurt', 'Hamburg'))['alerts'])

    def test_smyths_branch_only(self):
        self.loc['stores'] = self.stores[2:]
        row = dict(postalCode='60439', line1='Nidacorso Nordwestzentrum', stockStatusMessage='15+ Auf Lager')
        self.client.get.return_value = {'stores': [row]}
        report = self.scan(self.page(source='smyths'))
        self.assertEqual([x['available'] for x in report['local_stores']['results']], [True, None, None])
        self.assertEqual(report['sent'], 1)
        self.assertIn('Nordwestzentrum', self.send.call_args.args[0]['embeds'][0]['description'])
        self.assertIsNone(b.smyths_stock([row, row], self.stores[2]))
        self.assertIsNone(b.smyths_stock([dict(row, stockStatusMessage='Online verfügbar')], self.stores[2]))

    def test_limit_and_franchise_pause(self):
        self.cfg['disabled_franchises'].append('Pokémon')
        self.scan(self.page())
        self.client.text.assert_not_called()
        self.cfg['disabled_franchises'].pop()
        self.loc['max_checks'] = 1
        self.loc['stores'] = self.stores[:2]
        self.scan(self.page())
        self.scan(self.page(source='elbenwald'))
        self.assertEqual(self.send.call_count, 2)
