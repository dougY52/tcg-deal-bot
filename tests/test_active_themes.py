import unittest
from tcg_bot.__main__ import load_config
from tcg_bot.market import normalize
from test_market import offers

class ActiveThemeTests(unittest.TestCase):
    def test_only_pokemon_active(self):
        c=load_config('config/config.json')
        self.assertEqual(set(c['franchises'])-set(c.get('disabled_franchises', [])),{'Pokémon'})
        for name in ('One Piece','Dragon Ball','Naruto','Fairy Tail','JoJo','Bleach','My Hero Academia','Hunter x Hunter','Demon Slayer','Jujutsu Kaisen','Attack on Titan','Black Clover','Sword Art Online','Digimon','Yu-Gi-Oh'):
            row=offers()[0]|{'title':name+' Booster Display EN'}
            self.assertEqual(normalize(row,c)[1],'irrelevant',name)
    def test_selected_themes_still_pass_normalization(self):
        c=load_config('config/config.json')
        for title in ('Pokémon Dunkelnacht Display DE','Pokémon Delta Herrschaft Display EN'):
            row=offers()[0]|{'title':title}
            self.assertIsNotNone(normalize(row,c)[0],title)

    def test_naruto_pause_covers_saved_targets_preorders_and_daily_quotes(self):
        from tcg_bot import preorders, fast_watch, daily_prices
        c=load_config('config/config.json')
        row=offers()[0]|{'title':'Naruto Mythos Shinobi Shiren Display EN', 'variant':'Default Title',
                         'validated_at':1000, 'live_validated':True, 'add_to_cart_available':True,
                         'availability_status':'preorder'}
        self.assertIsNone(preorders.identity(row,c)[0])
        state={'fast_targets':{'old':{'offer':row}}, 'preorder_quotes':{'old':row}}
        self.assertEqual(fast_watch.select(c,state),[])
        self.assertEqual(daily_prices.eligible(c,state,1000),[])
        self.assertIn('old',state['fast_targets'])  # Pausing must preserve history.
        fast_watch.remember([row],c,{},1000)
        c['disabled_franchises']=[]
        self.assertIsNotNone(preorders.identity(row,c)[0])

    def test_pause_removes_saved_daily_overview_but_preserves_history(self):
        from tcg_bot import daily_prices
        from unittest.mock import Mock
        c=load_config('config/config.json')
        row={'title':'Naruto Mythos Display EN','franchise':'Naruto',
             'price':'99.99','validated_at':900}
        history={'status':'preorder','price':'99.99','last_seen':900,
                 'history':[{'status':'preorder','timestamp':900}]}
        state={'daily_price_overview':{'day':daily_prices.day(1000),'offers':{'old':row}},
               'preorder_products':{'old':history.copy()}}
        send=Mock()
        report=daily_prices.run(c,state,1000,send)
        self.assertEqual(report['overview_offers'],0)
        self.assertEqual(state['daily_price_overview']['offers'],{})
        self.assertEqual(state['preorder_products']['old'],history)
        send.assert_not_called()

    def test_no_naruto_drop_alert_or_explicit_crawl(self):
        from tcg_bot import drop_watch
        from unittest.mock import Mock
        from test_drop_watch import NOW, EVENT
        c=load_config('config/config.json')
        for shop in c['shops']:
            for key in ('watch_handles','watch_urls','catalog_urls','catalog_collections'):
                self.assertFalse(any('naruto' in v.lower() for v in shop.get(key,[])))
        c['shops']=[]
        c['drop_watch']['sources']=[{'id':'shop','name':'Shop','url':'https://example.test'}]
        client=Mock(spec=['text']);client.text.return_value=EVENT.replace('Pokémon','Naruto Mythos')
        send=Mock(return_value='id')
        self.assertEqual(drop_watch.run(c,{},client,NOW,send)['sent'],0)
        send.assert_not_called()

    def test_paused_games_cannot_reenter_from_saved_targets_or_quotes(self):
        from tcg_bot import preorders, fast_watch, daily_prices
        from unittest.mock import Mock
        c=load_config('config/config.json')
        for title in ('Dragon Ball FB11 Display EN','One Piece OP-08 Display EN',
                      'DBS Fusion World Display EN','OP17 Display EN','FB-12 Booster Box EN'):
            row=dict(offers()[0],title=title,shop='kofuku',variant='Default Title',
                     validated_at=1000,live_validated=True,add_to_cart_available=True,
                     availability_status='in_stock',handle='test',url='https://kofuku.de/product')
            state={'fast_targets':{'old':{'offer':row}}, 'preorder_quotes':{'old':row},
                   'preorder_tracking':{'old':dict(offer=row,last_discovered=1000)},
                   'daily_price_overview':{'day':daily_prices.day(1000),'offers':{'old':row}}}
            self.assertEqual(fast_watch.select(c,state,1000),[],title)
            self.assertEqual(preorders.scan([row],c,state,Mock(deadline=None),1000)[2]['checked'],0,title)
            self.assertFalse(daily_prices.eligible(c,state,1000))
            send=Mock()
            self.assertEqual(daily_prices.run(c,state,1000,send)['overview_offers'],0)
            send.assert_not_called()
            self.assertIn('old',state['fast_targets'])

    def test_no_disabled_price_requests_or_cardpal_backlog(self):
        from tcg_bot import cardmarket, cardpal_discovery, tcggo
        from unittest.mock import Mock, patch
        import time
        c=load_config('config/config.json')
        for shop in c['shops']:
            for key in ('stock_collections','catalog_collections','watch_handles','watch_urls','catalog_urls','product_urls'):
                self.assertNotRegex(str(shop.get(key,[])).lower(),r'dragon[ -]?ball|one[ -]?piece')
        mapping=dict(game_id=18,language='EN',product_id=321)
        state={'cardmarket_daily':{'18':{'catalogue':{'321':mapping}}}}
        c['price_comparison']['products']=[mapping]
        self.assertEqual(tcggo.batch(c,state,10000),(None,[]))
        client=Mock(deadline=time.monotonic()+10)
        client.cardmarket_json.side_effect=TimeoutError
        client.public_set_json.side_effect=TimeoutError
        self.assertEqual([x['game'] for x in cardmarket.refresh(c,state,client,10000)['games']],[6])
        client.text.assert_not_called()
        aid='11111111-2222-3333-4444-555555555555'
        state['cardpal_discovery']=dict(pending={aid:9900},article_scopes={aid:'ONEPIECE'})
        client=Mock(spec=['get'])
        client.get.return_value=[]
        with patch.object(cardpal_discovery,'relay_articles',return_value=[aid]):
            rows,report=cardpal_discovery.discover(c,state,client,10000)
        self.assertEqual(report['articles'],0)
        self.assertEqual(report['scope'],['Pokémon DE/EN'])
        self.assertEqual(client.get.call_count,1)
        self.assertIn('franchise=POKEMON',client.get.call_args.args[0])

    def test_only_pokemon_drop_passes(self):
        from tcg_bot import drop_watch
        from unittest.mock import Mock
        from test_drop_watch import NOW, EVENT
        c=load_config('config/config.json')
        c['shops']=[]
        c['drop_watch']['sources']=[dict(id='shop',name='Shop',url='https://example.test')]
        for title,count in [('Dragon Ball',0),('One Piece',0),('Pokémon',1)]:
            client=Mock(spec=['text'])
            client.text.return_value=EVENT.replace('Pokémon',title).replace('Deutsch','Deutsch EN')
            self.assertEqual(drop_watch.run(c,{},client,NOW,lambda _: 'sent')['sent'],count)
