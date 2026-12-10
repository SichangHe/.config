"""Per-step timeline of recent human Zulip messages, from logged timestamps only (no message text).

Steps: Zulip post -> amh pickup -> delivery started -> dispatch to server done (server ack)
-> turn start (session.status running) -> first assistant output -> turn end (status idle)
-> reply to human (an `amh tell human` call or the end-of-turn forwarder) .
Usage: python3 -I message_timeline.py [DAYS=2]
Sources: amh SQLite `events` (zulip pickup, delivery started, dispatch started/finished),
~/.omnigent/logs/server/SESSION-sse.jsonl, ~/.local/state/amh/amh-actions.log, amhd.log.
Times: amh local-time ISO with offset, SSE UTC, action/amhd log local seconds (1 s resolution).
"""
import json, re, sqlite3, statistics, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

state = Path.home() / '.local/state/amh'
sse_dir = Path.home() / '.omnigent/logs/server'
days = int(sys.argv[1]) if len(sys.argv) > 1 else 2
since = datetime.fromisoformat(sys.argv[2]) if len(sys.argv) > 2 else datetime.now().astimezone() - timedelta(days=days)
epoch = lambda iso: datetime.fromisoformat(iso).timestamp()
local = lambda text: datetime.strptime(text[:19], '%Y-%m-%d %H:%M:%S').timestamp()


def tail_lines(path, max_bytes=200_000_000):
    with path.open('rb') as f:
        f.seek(max(0, path.stat().st_size - max_bytes))
        yield from f.read().decode(errors='replace').splitlines()


msgs = {}
db = sqlite3.connect(f'file:{state}/amh.sqlite3?mode=ro', uri=True)
for time, kind, data in db.execute(
        "select time,kind,data from events where time>? and kind in "
        "('zulip pickup','delivery started','dispatch finished') order by id", (since.isoformat(),)):
    d = json.loads(data)
    z = d.get('zulip_message_id')
    if not z:
        continue
    m = msgs.setdefault(z, {})
    m[kind] = epoch(time)
    if kind == 'zulip pickup':
        m['post'] = d['source_timestamp_s']
    if kind == 'delivery started':
        m['sid'] = d['to'].rsplit('/', 1)[-1]
    if kind == 'dispatch finished':
        m['server_ms'] = d['elapsed_ms']

replies = {}  # session id -> sorted reply times
for line in tail_lines(state / 'amh-actions.log'):
    if line[:2] == '20' and line[:10] >= since.strftime('%Y-%m-%d') and '"action":"human"' in line and 'exit=0' in line:
        match = re.search(r'omnigent://([0-9a-f]{32})', line)
        if match:
            replies.setdefault(match[1], []).append(local(line))
for line in tail_lines(state / 'amhd.log', 50_000_000):
    match = re.match(r'(\S+ \S+) turn reply of omnigent://([0-9a-f]{32}) sent to', line)
    if match and match[1][:10] >= since.strftime('%Y-%m-%d'):
        replies.setdefault(match[2], []).append(local(match[1]))
for times in replies.values():
    times.sort()  # two logs are merged: without sorting, the first match could be a later reply from the first log
sse_cache = {}


def sse(sid):
    if sid not in sse_cache:
        rows = []
        path = sse_dir / f'{sid}-sse.jsonl'
        if path.exists():
            for line in tail_lines(path, 30_000_000):
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get('event') in ('session.status', 'response.output_item.done', 'response.output_text.delta'):
                    rows.append((datetime.fromisoformat(r['ts']).timestamp(), r['event'], r['attrs'].get('status')))
        sse_cache[sid] = rows
    return sse_cache[sid]


steps = {}
rows = []
for z, m in msgs.items():
    if 'dispatch finished' not in m or 'post' not in m:
        continue
    t0 = m['delivery started']
    r = dict(post_to_pickup=m['zulip pickup'] - m['post'], pickup_to_delivery=t0 - m['zulip pickup'],
             server_http=m['server_ms'] / 1000)
    before = [e for e in sse(m['sid']) if e[0] < t0 - 0.2 and e[1] == 'session.status']
    r['idle'] = bool(before) and before[-1][2] == 'idle'
    events = [e for e in sse(m['sid']) if e[0] >= t0 - 0.2]
    run = next((e[0] for e in events if e[1] == 'session.status' and e[2] == 'running'), None)
    out = next((e[0] for e in events if e[1].startswith('response.output') and (run is None or e[0] >= run)), None)
    end = next((e[0] for e in events if e[1] == 'session.status' and e[2] == 'idle' and run and e[0] > run), None)
    rep = next((t for t in replies.get(m['sid'], []) if t >= t0 - 1), None)
    if run: r['delivery_to_turn_start'] = run - t0
    if run and out: r['turn_start_to_first_output'] = out - run
    if run and end: r['turn_duration'] = end - run
    if end and rep: r['turn_end_to_reply'] = rep - end
    if out: r['delivery_to_first_output'] = out - t0
    if rep: r['delivery_to_reply'] = rep - t0
    r['post_to_reply'] = (rep - m['post']) if rep else None
    rows.append(r)
def show(rows):
  for key in ('post_to_pickup', 'pickup_to_delivery', 'server_http', 'delivery_to_turn_start',
            'turn_start_to_first_output', 'delivery_to_first_output', 'turn_duration', 'turn_end_to_reply', 'delivery_to_reply', 'post_to_reply'):
    v = sorted(r[key] for r in rows if r.get(key) is not None)
    if v:
      print(f'{key:28} n={len(v):4} median {statistics.median(v):7.2f}  p90 {v[int(len(v)*.9)]:8.2f}  worst {v[-1]:9.2f}')


print(f'all messages in last {days} d: {len(rows)}')
show(rows)
idle = [r for r in rows if r['idle']]
print(f'only sessions idle at delivery (turn starts at once): {len(idle)}')
show(idle)
