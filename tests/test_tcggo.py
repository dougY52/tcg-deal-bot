"""Contract checks based on the public TCGGO Product Search demonstration."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import os
import subprocess
from unittest import TestCase
from unittest.mock import patch, Mock
from urllib.error import HTTPError

from scripts import refresh_tcggo as job
from tcg_bot import tcggo as go, price_comparison as pc
from tcg_bot.__main__ import load_config

NOW = 1797774000
URL = 'https://www.tcggo.com/pokemon/151/151-booster-bundle'
KEY = 'fake-api-test-key-123'
PUSH_OK = b'To origin\n \tHEAD:refs/heads/bot-state\t123abcd..456efac\nDone\n'
EXAMPLE = dict(id=20632, name='151 Booster Bundle', lang='en', cardmarket_id=719695, tcggo_url=URL,
               prices={'cardmarket':dict(currency='EUR',lowest=119.99,lowest_DE=114.99,
                                         lowest_DE_EU_only=128.99,lowest_IT=80,available_items=1013)},
               msrp=dict(us=dict(price=26.94,currency='USD'),eu=dict(price=29.99,currency='EUR')))
ROW = dict(title='Pokémon 151 Booster Bundle DE',currency='EUR',variant='',description='6 Booster',
           franchise='Pokémon',language='DE',product_type='bundle',price='28.99',shop='test',
           shipping_cost='3.90',seller='Test',key='test:151',variant_id=1,available=True,
           availability_status='in_stock',live_validated=True,validated_at=NOW)


class Prices(TestCase):
    def setUp(self):
        self.cfg = load_config('config/config.json')
        self.mapping = pc.match_product(ROW, self.cfg, {})
        self.values = go.parse({'data':[EXAMPLE], 'results':1}, 6, [719695], NOW)
        self.state = {'tcggo':{'products':{'6':self.values}}}

    def test_real_contract_and_discord(self):
        self.assertEqual(self.mapping['product_id'],719695)
        val = go.lookup(ROW,self.mapping,self.state,NOW)
        self.assertEqual((val['msrp'],val['low'],val['eu_low']),('29.99','114.99','128.99'))
        msg = pc.decorate({'embeds':[{}]},ROW,self.cfg,self.state,NOW)['embeds'][0]
        self.assertIn('EU-UVP laut TCGGO  29,99 €',msg['description'])
        self.assertIn('CM DE  ab 114,99 € · EU-Filter ab 128,99 €',msg['description'])
        self.assertIn(URL,msg['description'])
        self.assertNotIn('119,99',msg['description'])
        self.assertNotIn('MEGA DEAL',msg['title'])
        self.assertEqual(go.coverage(self.state,NOW),dict(products=1,de=1,msrp=1))

    def test_product_guard(self):
        for other in (dict(title='Pokémon 2x 151 Booster Bundle DE'),dict(description='12 Booster'),
                      dict(language='EN',title='Pokémon 151 Booster Bundle EN'),
                      dict(title='Pokémon 151 Booster Bundle Case DE')):
            self.assertIsNone(pc.match_product(ROW|other,self.cfg,self.state))
        for other in (dict(channel='pickup'),dict(language='EN'),dict(currency='USD'),dict(edition='first')):
            self.assertIsNone(go.lookup(ROW|other,self.mapping,self.state,NOW))
        self.assertIsNone(go.lookup(ROW,self.mapping,self.state,NOW+go.MAX_AGE+1))
        self.assertIsNone(go.lookup(ROW,self.mapping,self.state,NOW-1))
        self.assertIsNone(go.lookup(ROW|dict(preorder=True),self.mapping,self.state,NOW)['low'])

    def test_api_alone_cannot_promote_deals(self):
        result = pc.assess(ROW,self.cfg,self.state,NOW)
        self.assertNotEqual(result['code'],'retail_deal')
        high=ROW|dict(price='50.00')
        self.assertEqual(pc.purchase_alert_block(high,self.cfg,self.state,NOW),'retail_cap_exceeded')
        self.cfg['price_comparison']['tcggo']=False
        self.assertIsNone(pc.assess(ROW,self.cfg,self.state,NOW)['tcggo'])

    def test_no_cross_language_or_us_fallback(self):
        for changes in (dict(currency='USD',lowest_DE=2),dict(currency='EUR',lowest=22,lowest_FR=17),
                        dict(currency='EUR',lowest_DE='NaN',lowest_DE_EU_only=-1),
                        dict(currency='EUR',lowest_DE=10,lowest_DE_EU_only=5),
                        dict(currency='EUR',lowest_DE=88,available_items=0)):
            item=EXAMPLE|dict(prices={'cardmarket':changes},msrp={'us':EXAMPLE['msrp']['us']})
            self.assertEqual(go.parse({'data':[item]},6,[719695],NOW),{})
        item=EXAMPLE|dict(tcggo_url='https://www.tcggo.com/one-piece/test/box',msrp=None)
        self.assertEqual(go.parse({'data':[item]},18,[719695],NOW),{})

    def test_untrusted_or_ambiguous_responses(self):
        for update in (dict(tcggo_url=URL+'?x=1'),dict(tcggo_url=URL.replace('.com/','.com.bad/')),
                       dict(lang='jp'),dict(tcggo_url=URL.replace('/pokemon/','/one-piece/'))):
            self.assertFalse(go.parse({'data':[EXAMPLE|update]},6,[719695],NOW))
        self.assertFalse(go.parse({'data':[EXAMPLE,EXAMPLE]},6,[719695],NOW))
        for data in ({'data':[EXAMPLE|dict(cardmarket_id=7)]},{'data':[EXAMPLE],'results':2},
                     {'data':[None]}, {'error':'quota'}):
            with self.assertRaises(ValueError):
                go.parse(data,6,[719695],NOW)

    def test_batch_one_game_and_rotation(self):
        state={'preorder_quotes':{'id':ROW}}
        game,ids=go.batch(self.cfg,state,NOW)
        self.assertEqual((game,len(ids),ids[0]),(6,20,719695))
        self.assertEqual(len(set(ids)),20)
        state['tcggo']={'checks':{'6':{str(i):NOW for i in ids}}}
        more=go.batch(self.cfg,state,NOW+1800)[1]
        self.assertTrue(set(ids).isdisjoint(more))
        self.assertNotIn(13,go.GAMES)

    @patch('tcg_bot.tcggo.request_prices')
    def test_no_key_disabled_and_unconfirmed_budget(self,request):
        reserve=Mock(return_value=False)
        for key in ('','bad\nheader','short'):
            go.refresh(self.cfg,{},key,NOW,reserve)
        reserve.assert_not_called()
        self.assertEqual(go.refresh(self.cfg,{},KEY,NOW,reserve),'budget')
        self.cfg['price_comparison']['tcggo']=False
        self.assertEqual(go.refresh(self.cfg,{},KEY,NOW,reserve),'disabled')
        request.assert_not_called()

    @patch('tcg_bot.tcggo.request_prices')
    def test_success_and_headers(self,request):
        cases = [('99','100',1800),('11','100',1800),('10','100',86400),('0','100',86400),
                 (None,None,86400),('999','3000',86400),('100','100',86400),
                 ('-1','100',86400),('99',None,86400),('99','50',86400)]
        for remaining,limit,wait in cases:
            state={}
            request.return_value=({'data':[EXAMPLE]},remaining,limit)
            go.refresh(self.cfg,state,KEY,NOW,lambda t:True)
            self.assertEqual(state['tcggo']['retry_at'],NOW+wait)
            self.assertIsNotNone(go.lookup(ROW,self.mapping,state,NOW))
            self.assertEqual(go.refresh(self.cfg,state,KEY,NOW+wait-1,lambda t:True),'cooldown')
            self.assertNotIn(KEY,json.dumps(state))
        self.assertEqual(request.call_count,len(cases))

    @patch('tcg_bot.tcggo.request_prices')
    def test_failures_do_not_leak_key_or_renew_old_price(self,request):
        for error in (HTTPError(URL,429,KEY,{},None),TimeoutError(KEY),ValueError(KEY)):
            state=deepcopy(self.state)
            request.side_effect=error
            result=go.refresh(self.cfg,state,KEY,NOW+1,lambda t:True)
            self.assertNotIn(KEY,result+json.dumps(state))
            self.assertEqual(state['tcggo']['retry_at'],NOW+1+86400)
            self.assertEqual(state['tcggo']['products']['6'],self.values)

    @patch('tcg_bot.tcggo.urllib.request.build_opener')
    def test_bounded_request(self,build):
        response=build.return_value.open.return_value.__enter__.return_value
        response.read.return_value=b'{"data":[]}'
        response.status=200
        response.url=('https://cardmarket-api-tcg.p.rapidapi.com/pokemon/products/search'
                      '?cardmarket_ids=719695%2C719696&sort=relevance')
        go.request_prices(6,[719695,719696],KEY)
        req=build.return_value.open.call_args.args[0]
        self.assertEqual(req.full_url,response.url)
        self.assertEqual(req.get_header('X-rapidapi-key'),KEY)
        self.assertNotIn(KEY,req.full_url)
        self.assertIsInstance(build.call_args.args[0],go.NoRedirect)
        for ids in ([],[1,1],list(range(1,22)),[True],['2']):
            with self.assertRaises(ValueError):go.request_prices(6,ids,KEY)
        build.return_value.open.assert_called_once()

    @patch('tcg_bot.tcggo.urllib.request.build_opener')
    def test_one_piece_batch_matches_playground_and_preserves_language(self,build):
        ids = [802153,867331,750599,765986]
        response = build.return_value.open.return_value.__enter__.return_value
        response.status = 200
        response.url = ('https://cardmarket-api-tcg.p.rapidapi.com/one-piece/products/search'
                        '?cardmarket_ids=802153%2C867331%2C750599%2C765986&sort=relevance')
        response.headers = {'x-ratelimit-requests-limit':'100','x-ratelimit-requests-remaining':'98'}
        # A TCGGO catalogue entry can have a generic price but no EN quote or EU MSRP.
        item = dict(id=31436,cardmarket_id=802153,lang='en',msrp=None,
                    tcggo_url='https://www.tcggo.com/one-piece/royal-blood/royal-blood-booster-box',
                    prices={'cardmarket':dict(currency='EUR',lowest=155,lowest_DE=20,available_items=248)})
        response.read.return_value = json.dumps({'data':[item],'results':1}).encode()
        payload, remaining, limit = go.request_prices(18,ids,KEY)
        build.return_value.open.assert_called_once()
        self.assertEqual(build.return_value.open.call_args.args[0].full_url,response.url)
        self.assertEqual((remaining,limit),('98','100'))
        self.assertFalse(go.parse(payload,18,ids,NOW))

    @patch('tcg_bot.tcggo.urllib.request.build_opener')
    def test_failed_batch_never_retries_another_route_or_bypasses_hold(self,build):
        state = {'tcggo':{'checks':{'6':{'719695':NOW}}}}
        build.return_value.open.side_effect = HTTPError(URL,404,'Not Found',{},None)
        reserve = Mock(return_value=True)
        self.assertEqual(go.refresh(self.cfg,state,KEY,NOW,reserve),'http_404')
        self.assertEqual(state['tcggo']['attempt']['requested'],20)
        self.assertEqual(go.refresh(self.cfg,state,KEY,NOW+86399,reserve),'cooldown')
        self.assertEqual(state['tcggo']['retry_at'],NOW+86400)
        reserve.assert_called_once_with(NOW)
        build.return_value.open.assert_called_once()

    @patch.object(subprocess,'run')
    def test_rolling_limit_survives_restarts(self,run):
        run.return_value.stdout = PUSH_OK
        with TemporaryDirectory() as folder, patch.dict(os.environ,TCGGO_RAPIDAPI_KEY=KEY):
            path=Path(folder)
            db={}
            for i in range(48):
                self.assertTrue(job.reserve(NOW+1800*i,db,path))
                db={'attempt':dict(at=NOW+1800*i,status='ok',remaining=99-i,limit=100)}
                self.assertFalse(job.reserve(NOW+1800*i+1799,db,path))
            self.assertEqual(run.call_count,144)
            self.assertTrue(job.reserve(NOW+86400,db,path))
            self.assertNotIn('TCGGO_RAPIDAPI_KEY',run.call_args.kwargs['env'])
            self.assertNotIn(KEY,(path/'tcggo-usage.json').read_text())
            self.assertFalse(job.reserve(NOW,db,path))

    @patch.object(subprocess,'run',side_effect=subprocess.CalledProcessError(1,'push'))
    @patch('tcg_bot.tcggo.request_prices')
    def test_reservation_failure_blocks_request(self,request,run):
        with TemporaryDirectory() as folder,self.assertRaises(subprocess.CalledProcessError):
            go.refresh(self.cfg,{},KEY,NOW,lambda stamp:job.reserve(stamp,{},Path(folder)))
        request.assert_not_called()

    @patch.object(subprocess,'run')
    @patch('tcg_bot.tcggo.request_prices')
    def test_only_new_push_earns_a_request(self,request,run):
        for reply in (b'=\tHEAD:refs/heads/bot-state\t[up to date]\n',
                      b' \tHEAD:refs/heads/another-branch\t123..456\n', b''):
            run.return_value.stdout = reply
            with TemporaryDirectory() as folder:
                status = go.refresh(self.cfg,{},KEY,NOW,
                                    lambda t:job.reserve(t,{},Path(folder)))
                self.assertEqual(status,'budget')
                self.assertIn('--porcelain',run.call_args.args[0])
        request.assert_not_called()

    @patch.object(subprocess,'run')
    @patch('tcg_bot.tcggo.request_prices')
    def test_interrupted_scan_does_not_reuse_old_remaining(self,request,run):
        run.return_value.stdout = PUSH_OK
        with TemporaryDirectory() as folder:
            path = Path(folder)
            def scan(state, at):
                return go.refresh(self.cfg,state,KEY,at,
                                  lambda t:job.reserve(t,state['tcggo'],path))
            state = {}
            request.side_effect = [({'data':[EXAMPLE]},'99','100'),({'data':[]},'8','100'),
                                   ({'data':[]},'99','100')]
            self.assertEqual(scan(state,NOW),'ok')
            # The second reservation is durable but the runner dies before
            # saving the response. A fresh runner can see only the first result.
            second = NOW + 1800
            self.assertEqual(scan(deepcopy(state),second),'quota_pause')
            for elapsed in (1800,3600,86399):
                self.assertEqual(scan(state,second+elapsed),'budget')
                self.assertEqual(scan({},second+elapsed),'budget')
            self.assertEqual(request.call_count,2)
            self.assertEqual(run.call_count,6)
            self.assertEqual(scan(state,second+86400),'ok')
            self.assertEqual(request.call_count,3)

    @patch.object(subprocess,'run')
    def test_lost_ledger_or_unconfirmed_result_cannot_reset_budget(self,run):
        with TemporaryDirectory() as folder:
            path = Path(folder)
            budget = path/'tcggo-usage.json'
            previous = dict(at=NOW,status='ok',remaining=90,limit=100)
            self.assertFalse(job.reserve(NOW+1800,{'attempt':previous},path))
            for history in ([],[NOW-1800],[NOW,NOW],[NOW+1],[NOW,NOW-1],[True]):
                budget.write_text(json.dumps(history))
                self.assertFalse(job.reserve(NOW+1800,{'attempt':previous},path))
            budget.write_text(json.dumps([NOW]))
            for change in (dict(status='timeout'),dict(remaining=10),dict(remaining=None),
                           dict(limit=50),dict(at=NOW+20)):
                self.assertFalse(job.reserve(NOW+1800,{'attempt':previous|change},path))
            budget.write_text(json.dumps([NOW-60*i for i in reversed(range(48))]))
            self.assertFalse(job.reserve(NOW+1800,{'attempt':previous},path))
            run.assert_not_called()

    @patch('tcg_bot.tcggo.request_prices')
    def test_initial_call_and_quota_guard(self, request):
        state = {}
        request.return_value=({'data':[EXAMPLE]},'98','100')
        reserve=Mock(return_value=True)
        self.assertEqual(go.refresh(self.cfg,state,KEY,NOW,lambda _: False),'budget')
        request.assert_not_called()
        self.assertEqual(go.refresh(self.cfg,state,KEY,NOW,reserve),'ok')
        request.assert_called_once_with(6,[719695],KEY)
        db=state['tcggo']
        self.assertEqual(db['attempt']['remaining'],98)
        self.assertEqual(db['attempt']['limit'],100)
        self.assertEqual(db['last']['with_language'],1)
        self.assertEqual(db['last']['with_msrp'],1)
        self.assertNotIn(KEY,json.dumps(state))
        self.assertEqual(go.refresh(self.cfg,state,KEY,NOW+1799,reserve),'cooldown')
        self.assertNotIn(719695,go.batch(self.cfg,state,NOW+1800)[1])

    @patch('tcg_bot.tcggo.request_prices')
    def test_holds_and_new_errors_are_never_shortened(self, request):
        for db in ({'retry_at':1797862581},{'retry_at':1797862581,'attempt':{'status':'http_403'}}):
            self.assertEqual(go.refresh(self.cfg,{'tcggo':db},KEY,1797779999,Mock()),'cooldown')
        request.assert_not_called()
        for error, code in [(TimeoutError(KEY),'timeout'),(OSError(KEY),'transport_error'),
                            (HTTPError(URL,403,KEY,{},None),'http_403'),(ValueError(KEY),'invalid_json')]:
            request.side_effect=error
            state={}
            self.assertEqual(go.refresh(self.cfg,state,KEY,NOW,lambda t:True),code)
            self.assertNotIn(KEY,json.dumps(state))
            self.assertEqual(go.refresh(self.cfg,state,KEY,NOW+3600,lambda t:True),'cooldown')

    @patch('tcg_bot.tcggo.urllib.request.build_opener')
    def test_probe_uses_single_cardmarket_id_and_bounded_timeout(self,build):
        response=build.return_value.open.return_value.__enter__.return_value
        response.read.return_value=json.dumps({'data':[EXAMPLE]}).encode()
        response.status=200
        response.url='https://cardmarket-api-tcg.p.rapidapi.com/pokemon/products/search?cardmarket_id=719695'
        response.headers={'x-ratelimit-requests-limit':'100','x-ratelimit-requests-remaining':'97'}
        state={}
        self.assertEqual(go.refresh(self.cfg,state,KEY,NOW,lambda t:True),'ok')
        self.assertEqual(build.return_value.open.call_args.args[0].full_url,response.url)
        self.assertEqual(build.return_value.open.call_args.kwargs['timeout'],35)
        self.assertEqual(state['tcggo']['attempt']['remaining'],97)
        self.assertEqual(state['tcggo']['products']['6']['719695']['msrp'],'29.99')
        build.return_value.open.assert_called_once()
