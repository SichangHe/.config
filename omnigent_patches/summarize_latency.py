"""Summarize a bounded tail of server timing records without message content."""
import json
from pathlib import Path


def summarize(path, max_bytes=10_000_000):
    """Join completed dispatch stages by request UUID; exclude incomplete tails."""
    requests = {}
    with path.open('rb') as stream:
        stream.seek(max(0, path.stat().st_size - max_bytes))
        lines = stream.read().decode(errors='replace').splitlines()
    for line in lines:
        if '| latency {' not in line:
            continue
        try:
            row = json.loads(line.split('| latency ', 1)[1])
        except ValueError:
            continue
        if row.get('request_id'):
            requests.setdefault(row['request_id'], {})[row['stage']] = row
    completed = []
    for request_id, stages in requests.items():
        if not all(key in stages for key in ('http.arrival', 'runner.dispatch_start', 'runner.dispatch_ack')):
            continue
        arrival = stages['http.arrival']
        start = stages['runner.dispatch_start']
        ack = stages['runner.dispatch_ack']
        completed.append(dict(request_id=request_id, session_id=arrival['session_id'],
            zulip_message_id=arrival.get('zulip_message_id'), time_ns=arrival['time_ns'],
            before_dispatch_ms=(start['monotonic_ns']-arrival['monotonic_ns'])/1e6,
            dispatch_ms=(ack['monotonic_ns']-start['monotonic_ns'])/1e6))
    completed.sort(key=lambda row: row['before_dispatch_ms']+row['dispatch_ms'], reverse=True)
    return dict(source=str(path), bounded_tail_bytes=max_bytes, completed_count=len(completed),
                correlated_count=sum(bool(row['zulip_message_id']) for row in completed),
                slowest=completed[:10])


if __name__ == '__main__':
    folder = Path.home()/'.omnigent/logs/server'
    path = max(folder.glob('server-*.log'), key=lambda item: item.stat().st_mtime)
    print(json.dumps(summarize(path), indent=2))
