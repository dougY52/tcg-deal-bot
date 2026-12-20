"""Optional pre-scan step. Never print HTTP bodies, headers, keys or exceptions."""
import json
import os
from pathlib import Path
import subprocess
import time

from tcg_bot import tcggo
from tcg_bot.__main__ import load_config, load_state, save_state

WINDOW = tcggo.DAY
INTERVAL = tcggo.INTERVAL
MAX_REQUESTS = 48


def reserve(now, db, directory=Path('../tcg-state')):
    """Persist each attempt before making the request, even if a scan is cancelled.

    A conflicting push fails closed. The existing bot-state worktree is reused.
    Only timestamps are written to the public budget file.
    """
    budget = directory / 'tcggo-usage.json'
    attempts = json.loads(budget.read_text()) if budget.exists() else []
    if (not isinstance(attempts, list)
            or any(type(t) is not int or not 0 < t <= now for t in attempts)
            or attempts != sorted(set(attempts))):
        return False
    active = [t for t in attempts if now - t < WINDOW]
    if len(active) >= MAX_REQUESTS or any(now-t < INTERVAL for t in active):
        return False
    # Reservation and scan result are persisted by different commits. A crash
    # after the push leaves the last result unknown, even if an older result
    # still shows a healthy quota. Wait until that reservation has aged out.
    previous = db.get('attempt', {})
    stamp = previous.get('at', 0)
    if type(stamp) is not int or not 0 <= stamp <= now:
        return False
    if active or (stamp and now - stamp < WINDOW):
        if (not active or stamp != active[-1] or previous.get('status') != 'ok'
                or not tcggo.quota_ok(previous)):
            return False
    budget.write_text(json.dumps(active + [int(now)]) + '\n')
    def git(*args):
        return subprocess.run(
            ['git', *args], cwd=directory, check=True, timeout=15,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={k:v for k,v in os.environ.items() if k != 'TCGGO_RAPIDAPI_KEY'}).stdout
    git('add', '--', budget.name)
    git('-c', 'user.name=tcg-retail-watch[bot]',
        '-c', 'user.email=tcg-retail-watch[bot]@users.noreply.github.com',
        'commit', '-m', 'Reserve one TCGGO batch', '--', budget.name)
    result = git('push', '--porcelain', 'origin', 'HEAD:refs/heads/bot-state')
    # Two workers can create the same commit within a second. Git also exits
    # successfully for "up to date" (=). Only a new fast-forward earns a call.
    return any(line.startswith(b' \tHEAD:refs/heads/bot-state\t') for line in result.splitlines())


def main():
    key = os.environ.pop('TCGGO_RAPIDAPI_KEY', '').strip()
    if not key:
        print('TCGGO missing_key · 0 requests')
        return
    path = Path('state.json')
    if not path.is_file() or not Path('../tcg-state/.git').exists():
        print('TCGGO missing durable state · 0 requests')
        return
    try:
        cfg = load_config('config/config.json')
        now = int(time.time())
        state = load_state(path)
        result = tcggo.refresh(cfg, state, key, now,
                               lambda stamp: reserve(stamp, state['tcggo']))
        print('TCGGO ' + result)
        if result in ('disabled', 'budget', 'cached', 'cooldown', 'invalid_key'):
            return
        save_state(path, state)
        if state['tcggo'].get('attempt'):
            print('TCGGO attempt ' + json.dumps(state['tcggo']['attempt']))
        if result in ('ok', 'quota_pause'):
            print('TCGGO batch ' + json.dumps(state['tcggo']['last']))
    except Exception as exc:
        # Keep the retailer scan operational. Never log upstream error messages.
        print('::warning::TCGGO refresh failed (' + type(exc).__name__ + ')')


if __name__ == '__main__':
    main()
