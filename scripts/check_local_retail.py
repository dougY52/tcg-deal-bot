"""Read-only deployment check of the selected duo seller. Never posts to Discord."""
import json

from tcg_bot.__main__ import load_config
from tcg_bot.http import Client
from tcg_bot.local_retail import duo_rows


def main():
    cfg = load_config('config/config.json')
    shop = next(s for s in cfg['shops'] if s['id'] == 'duo')
    if not shop.get('enabled', True):
        return
    client = Client(delay=3)
    try:
        url = shop['health_product_url']
        rows, error = duo_rows(shop, client.text(url), url)
        if error or not rows:
            raise RuntimeError(error or 'No exact offer parsed')
        if not any(row.get('seller_verified') for row in rows):
            raise RuntimeError('Seller validation failed')
        fields = ('title', 'variant_id', 'seller', 'price', 'available', 'channel',
                  'stock_quantity', 'seller_verified', 'add_to_cart_available')
        for row in rows:
            result = dict(shop=shop['id'], discord_sent=False, **{k: row.get(k) for k in fields})
            print('LOCAL_RETAIL_PROBE ' + json.dumps(result, ensure_ascii=False), flush=True)
    except Exception as exc:
        result = dict(shop=shop['id'], error=str(exc), discord_sent=False)
        print('LOCAL_RETAIL_PROBE_ERROR ' + json.dumps(result), flush=True)
        raise
    finally:
        client.close()


if __name__ == '__main__':
    main()
