"""Exercise the multi-game parsers independently of active subscriptions."""
from tcg_bot.__main__ import load_config


def multigame_config():
    cfg = load_config('config/config.json')
    cfg['disabled_franchises'] = ['Naruto']
    return cfg
