#!/usr/bin/env python3
"""TaGTeam savings page. Read-only on local files, no LLM, no network.

For every /clear the handover hooks logged (handover.log, event load_ok):
  before    = context of the last main-chain turn in the previous transcript
  after     = context of the first turn in the new session
  not sent  = sum over every turn of the new session of max(0, before - that turn's context)
Context per turn = input_tokens + cache_creation_input_tokens + cache_read_input_tokens.
This is a fixed-context ESTIMATE, not a floor: 'before' is held flat, but an un-cleared session might have grown
(more saved) or compacted (less saved). Gross saving per turn = price of a request of 'before' tokens minus price of
the actual request, each at its own tier and speed (cache-read rate). Overhead per clear = rewriting the new
session's prefix into the cache (cache-write minus cache-read rate on the first turn's cache_creation tokens) plus
writing the handover (handover chars / 4 as output tokens). Net = gross - overhead. No price = left blank.

Usage: tagteam-savings.py [--root ~/.claude] [--out FILE] [--prices FILE]
         writes the page once (default out: <root>/hooks/state/tagteam-savings.html); rerun it to refresh
       tagteam-savings.py --serve [PORT]   local monitor on http://127.0.0.1:PORT (default 8765), rebuilt on every load
Prices come from tagteam-prices.json next to this script unless --prices names another file.
"""
import argparse, datetime, glob, html, json, os, re, sys, tempfile
os.umask(0o077)   # the report lists sessions, paths and spend: owner-only

PRICES = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'tagteam-prices.json')   # ships next to this script
PREV_RE = re.compile(r'Previous transcript: (/[^\s"\\]+?\.jsonl)')


def find_transcript(root, sid):
    hits = sorted({os.path.realpath(p) for p in glob.glob(os.path.join(root, 'projects', '*', f'{sid}.jsonl'))})
    return hits[0] if hits else None


def turns(path):
    """Main-chain assistant turns in order: [(ctx, model, usage)], one per API message id. The same id is logged once
    per content block and a later record can carry the final usage: the LAST record wins."""
    seen = {}
    try: f = open(path, errors='replace')
    except OSError: return []
    with f:
        for line in f:
            try: d = json.loads(line)
            except ValueError: continue
            m = d.get('message')
            if d.get('type') != 'assistant' or d.get('isSidechain') or not isinstance(m, dict): continue
            u = m.get('usage') or {}
            ctx = sum(int(u.get(k) or 0) for k in ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens'))
            if not ctx: continue                       # synthetic entries carry zero usage
            mid = m.get('id') or d.get('uuid')
            seen[mid] = (ctx, m.get('model') or '', u)   # dicts keep first-seen order; value = last record
    return list(seen.values())


def prev_from_transcript(path):
    try:
        with open(path, errors='replace') as f:
            for line in f:
                if 'Previous transcript: ' in line:
                    m = PREV_RE.search(line.replace('\\n', '\n'))
                    if m: return m.group(1)
    except OSError: pass
    return None


def prev_from_state(root, e):
    """Older log lines lack prev: the terminal's state file still holds it while that session is its latest."""
    try: st = read_json(os.path.join(root, 'hooks', 'state', f"session-pid-{e.get('pid')}.json"))
    except (OSError, ValueError): return None
    pv = st.get('prev') if isinstance(st, dict) and st.get('sid') == e['sid'] else None
    return pv.get('tp') if isinstance(pv, dict) else None


def read_json(path):
    with open(path) as f: return json.load(f)


def load_prices(path):
    try: p = read_json(path)
    except (OSError, ValueError): return {}, 'missing'
    rates = p.get('cache_read_per_mtok') if isinstance(p, dict) else None
    if not isinstance(rates, dict): return {}, 'no cache_read_per_mtok'
    ok = lambda v: isinstance(v, (int, float)) or (isinstance(v, dict) and all(isinstance(v.get(k), (int, float)) for k in ('rate', 'over_tokens', 'rate_over')))
    return {k: v for k, v in rates.items() if ok(v)}, p.get('currency') or ''


FAILED = {'load_error': 'loader failed', 'load_nothing': 'nothing to load', 'load_lock_timeout': 'loader lock timeout',
          'load_no_identity': 'terminal not verified', 'inject_error': 'delivery failed'}


def log_lines(root):
    """Every handover.log line, the rolled copy (handover.log.1) first."""
    for n in ('handover.log.1', 'handover.log'):
        try:
            with open(os.path.join(root, 'hooks', 'state', n), errors='replace') as fh: yield from fh
        except OSError: pass


def prerelease(e):
    """Compatibility for logs written before the first release, which had a second delivery path (a 'wake') and a
    typer that stood down on keyboard use. Translates such a line into current events: [] drops it. Current lines
    pass through unchanged."""
    ev, why = e.get('event'), str(e.get('why') or '')
    if ev == 'wake_confirmed': return [dict(e, event='inject_ok'), dict(e, event='auto_continue_typed')]
    if ev in ('rewake_ok', 'rewake_emitted', 'inject_wake_lost'): return []   # unconfirmed or superseded: no delivery
    if ev in ('auto_clear_gave_up', 'auto_continue_gave_up') and re.search(r'keyboard|keys typed|owner', why):
        return [dict(e, why='you were typing or using the mouse')]
    return [e]


def read_events(root):
    """Every handover.log event as a dict, oldest first, with older event names translated (prerelease)."""
    out = []
    for line in log_lines(root):
        try: e = json.loads(line)
        except ValueError: continue
        if isinstance(e, dict): out += prerelease(e)
    return out


def collect(root):
    """One row per /clear (terminal pid + new session). Clears whose loader failed are rows too, marked unmeasured."""
    rows = []
    events = read_events(root)
    ev_by_sid = {}
    for e in events:
        if e.get('sid'): ev_by_sid.setdefault(e['sid'], set()).add(e.get('event'))
    def how(sid):
        """How the handover reached the new session. Only a confirmed delivery (inject_ok) counts."""
        k = ev_by_sid.get(sid, set())
        if 'inject_ok' in k and 'auto_continue_typed' in k: return 'auto (continue typed)'
        if 'inject_ok' in k: return 'first prompt' + (' (rebuilt there)' if 'inject_rebuilt' in k else '')
        return 'not delivered'
    done = set()
    for i, e in enumerate(events):
        if e.get('event') in FAILED and (not e.get('sid') or (e['sid'] not in done and 'load_ok' not in ev_by_sid.get(e['sid'], ()))):
            key = e.get('sid') or f"?{i}"               # older loader errors carry no sid: still a failed clear
            done.add(key)
            rows.append(dict(ts=e.get('ts', ''), pid=e.get('pid'), sid=key, chars=None, how=how(key), before=None,
                             after=None, turns=0, saved=None, by_model={}, per_turn=[], note=FAILED[e['event']] + ', not measured'))
            continue
        if e.get('event') != 'load_ok' or not e.get('sid') or e['sid'] in done: continue
        done.add(e['sid'])                         # repeated load_ok for one session is counted once
        new_tp = find_transcript(root, e['sid'])
        if new_tp and not is_terminal_session(new_tp): continue      # automated SDK sessions are not counted
        prev_tp = e.get('prev_tp') or (find_transcript(root, e['prev']) if e.get('prev') else None) \
            or (prev_from_transcript(new_tp) if new_tp else None) or prev_from_state(root, e)
        # no PID-only fallback: a reused PID would measure against another terminal's transcript
        if prev_tp and not os.path.isfile(prev_tp): prev_tp = None
        old, new = (turns(prev_tp) if prev_tp else []), (turns(new_tp) if new_tp else [])
        before = old[-1][0] if old else None
        # model-written handover chars only: the loader's tail, warnings and job list are assembled by Python, free
        hw = e['hw_chars'] if isinstance(e.get('hw_chars'), int) else (e.get('chars') if 'pid-file' in (e.get('src') or []) else 0)
        r = dict(ts=e.get('ts', ''), pid=e.get('pid'), sid=e['sid'], chars=e.get('chars'), hw_chars=hw, how=how(e['sid']),
                 before=before, after=new[0][0] if new else None, turns=len(new), saved=None, by_model={}, per_turn=new,
                 last_model=old[-1][1] if old else '', note='' if new_tp else 'new transcript not found')
        if before is not None and new:
            for ctx, model, _ in new:
                s = max(0, before - ctx)
                r['by_model'][model] = r['by_model'].get(model, 0) + s
            r['prompt'] = before                 # size of the request that was not sent, for prompt-length tiers
            r['saved'] = sum(r['by_model'].values())
        elif new_tp:
            r['note'] = 'previous transcript not found'
        rows.append(r)
    return rows


def cr_cost(n, v):
    """Cache-read cost of a request of n tokens: the whole request is priced at the tier its own size falls in."""
    if not isinstance(v, dict): return n * v / 1e6
    return n * (v['rate_over'] if n > v['over_tokens'] else v['rate']) / 1e6


def price(r, rates):
    """Gross USD not spent: per turn after the clear, a request of `before` tokens minus the actual request, both
    priced in full at their own tier. None when any contributing turn has no price or is not
    standard speed (fast mode has other rates)."""
    if r['saved'] is None: return None
    total = 0.0
    for t in r.get('per_turn') or []:
        ctx, model, u = t if len(t) == 3 else (t[0], t[1], {})
        if r['before'] - ctx <= 0: continue
        if model not in rates or (u.get('speed') or 'standard') != 'standard': return None
        total += cr_cost(r['before'], rates[model]) - cr_cost(ctx, rates[model])
    return total


def tier(rt, n):
    """The rate block that applies to a request of n prompt tokens (whole request at the over-threshold rates)."""
    if isinstance(rt, dict) and isinstance(rt.get('over'), dict) and n > rt.get('over_tokens', 1e18): return rt['over']
    return rt

OVER_KEYS = ('cache_write_5m', 'cache_write_1h', 'cache_read', 'output')

def overhead(r, full):
    """USD the clear itself cost: re-writing the new prefix into the cache instead of reading it (first turn, at the
    tier of that request), plus the previous session's model writing the handover (handwritten chars / 4 output tokens,
    at the tier of a request of 'before' tokens). None when any needed rate is missing: no borrowing another model's."""
    if r['saved'] is None or not r.get('per_turn'): return None
    ctx, model, u = r['per_turn'][0]
    rt = tier(full.get(model), ctx)
    if not isinstance(rt, dict) or not all(isinstance(rt.get(k), (int, float)) for k in OVER_KEYS): return None
    cc = u.get('cache_creation') if isinstance(u.get('cache_creation'), dict) else None
    w1 = int(cc.get('ephemeral_1h_input_tokens') or 0) if cc else 0
    w5 = int(cc.get('ephemeral_5m_input_tokens') or 0) if cc else int(u.get('cache_creation_input_tokens') or 0)
    cache = (w5 * (rt['cache_write_5m'] - rt['cache_read']) + w1 * (rt['cache_write_1h'] - rt['cache_read'])) / 1e6
    hw = r.get('hw_chars') or 0
    if not hw: return cache
    ho = tier(full.get(r.get('last_model')), r.get('before') or 0)
    if not isinstance(ho, dict) or not isinstance(ho.get('output'), (int, float)): return None
    return cache + hw / 4 * ho['output'] / 1e6


def load_rates(path):
    try: p = read_json(path)
    except (OSError, ValueError): return {}
    r = p.get('rates_per_mtok') if isinstance(p, dict) else None
    return r if isinstance(r, dict) else {}


KEYS = ('input', 'cache_write_5m', 'cache_write_1h', 'cache_read', 'output')


def message_cost(u, model, rates):
    """USD for one API message from its usage block, or None when the model or speed has no price."""
    r = rates.get(model)
    if not isinstance(r, dict) or (u.get('speed') or 'standard') != 'standard': return None
    g = lambda k: int(u.get(k) or 0)
    cc = u.get('cache_creation') if isinstance(u.get('cache_creation'), dict) else None
    w1 = int(cc.get('ephemeral_1h_input_tokens') or 0) if cc else 0
    w5 = int(cc.get('ephemeral_5m_input_tokens') or 0) if cc else g('cache_creation_input_tokens')
    if isinstance(r.get('over'), dict) and g('input_tokens') + g('cache_read_input_tokens') + w5 + w1 > r.get('over_tokens', 1e18):
        r = r['over']
    if not all(isinstance(r.get(k), (int, float)) for k in KEYS): return None
    return (g('input_tokens') * r['input'] + w5 * r['cache_write_5m'] + w1 * r['cache_write_1h']
            + g('cache_read_input_tokens') * r['cache_read'] + g('output_tokens') * r['output']) / 1e6


def is_terminal_session(path):
    """True when the transcript was started by a person in the terminal (entrypoint "cli").
    Automated runs (Agent SDK) record "sdk-cli"; unknown counts as not terminal."""
    try:
        with open(path, errors='replace') as f:
            for line in f:
                if '"entrypoint"' not in line: continue
                try: return json.loads(line).get('entrypoint') == 'cli'
                except ValueError: continue
    except OSError: pass
    return False


def file_messages(path, seen):
    """[(ts, usage, model)] per API message id not already in seen. Includes sidechain turns. The last record of an
    id wins (a later record can carry the final usage)."""
    out = {}
    try: f = open(path, errors='replace')
    except OSError: return out
    with f:
        for line in f:
            if '"usage"' not in line: continue
            try: d = json.loads(line)
            except ValueError: continue
            m = d.get('message')
            if d.get('type') != 'assistant' or not isinstance(m, dict) or not isinstance(m.get('usage'), dict): continue
            mid = m.get('id') or d.get('uuid')
            if mid in seen and mid not in out: continue
            seen.add(mid); out[mid] = (out[mid][0] if mid in out else d.get('timestamp') or '', m['usage'], m.get('model') or '')
    return list(out.values())


def local_day(ts):
    try: return datetime.datetime.fromisoformat(ts.replace('Z', '+00:00')).astimezone().date()
    except ValueError: return None


def chains_from_log(root):
    """session id -> chain id: sessions linked by /clear (load_ok prev -> sid) are one piece of work."""
    parent = {}
    def find(x):
        while parent.get(x, x) != x: x = parent[x]
        return x
    for e in read_events(root):
        if e.get('event') == 'load_ok' and e.get('sid') and e.get('prev'):
            a, b = find(e['sid']), find(e['prev'])
            if a != b: parent[a] = b
    return find


TOKEN_FIELDS = ('input_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens', 'output_tokens')


def session_costs(root, rates, days=7, today=None):
    """Per local day (last `days`, oldest first): (day, spend, chains active, API calls, tokens processed); plus models
    with no price. Tokens = input + cache write + cache read + output of every API message, priced or not.
    Every API message (main chain and subagents, input, 5m/1h cache writes, cache reads, output) is priced and put on
    the local day of its OWN timestamp. A chain = a terminal session plus the sessions /clear continued it into, so
    clearing more often does not by itself lower the per-chain figure. Each real transcript is read
    once: project dirs can be symlinks to each other. Sessions not started in the terminal are left out."""
    today = today or datetime.date.today()
    first = today - datetime.timedelta(days=days - 1)
    spend, active, calls, unpriced, toks = {}, {}, {}, set(), {}
    cutoff = datetime.datetime.combine(first, datetime.time()).timestamp() - 86400
    chain, done = chains_from_log(root), set()
    seen = set()   # API message ids across ALL files: a resumed or forked session copies earlier messages
    for tp in sorted(glob.glob(os.path.join(root, 'projects', '*', '*.jsonl'))):
        real = os.path.realpath(tp)
        if real in done: continue
        done.add(real)
        subs = sorted({os.path.realpath(x) for x in glob.glob(os.path.join(real[:-6], 'subagents', '**', '*.jsonl'), recursive=True)})
        try:   # an old main transcript can still have a subagent that wrote today
            if max([os.path.getmtime(real)] + [os.path.getmtime(x) for x in subs if os.path.exists(x)]) < cutoff: continue
        except OSError: continue
        if not is_terminal_session(real): continue
        msgs = file_messages(real, seen)
        for sub in subs: msgs += file_messages(sub, seen)
        if not msgs: continue
        cid = chain(os.path.basename(real)[:-6])
        for t, u, model in msgs:
            day = local_day(t) if t else None
            if not day or day < first or day > today: continue
            if model != '<synthetic>':
                toks[day] = toks.get(day, 0) + sum(int(u.get(k) or 0) for k in TOKEN_FIELDS)
            c = message_cost(u, model, rates)
            if c is None:
                if model and model != '<synthetic>': unpriced.add(model + ('' if (u.get('speed') or 'standard') == 'standard' else ' (' + u['speed'] + ')'))
                continue
            spend[day] = spend.get(day, 0.0) + c; active.setdefault(day, set()).add(cid); calls[day] = calls.get(day, 0) + 1
    out = []
    for i in range(days):
        d = first + datetime.timedelta(days=i)
        out.append((d, spend.get(d, 0.0), len(active.get(d, ())), calls.get(d, 0), toks.get(d, 0)))
    return out, sorted(unpriced)


def chart(series, cur):
    """Inline SVG line: spend per active work chain per day."""
    W, H, L, R, T, B = 720, 240, 56, 40, 16, 44
    pts = [(x[0], (x[1] / x[2]) if x[2] else None, x[2]) for x in series]
    top = max([a for _, a, _ in pts if a is not None] or [1]) * 1.15 or 1
    x = lambda i: L + (W - L - R) * i / max(1, len(pts) - 1)
    y = lambda v: T + (H - T - B) * (1 - v / top)
    g = ''.join(f'<line x1={L} x2={W-R} y1={y(top*k/4):.1f} y2={y(top*k/4):.1f} class=gl /><text x={L-6} y={y(top*k/4)+4:.1f} class=ax text-anchor=end>{top*k/4:,.2f}</text>' for k in range(5))
    line = ' '.join(f'{x(i):.1f},{y(a):.1f}' for i, (_, a, _) in enumerate(pts) if a is not None)
    dots = ''.join(f'<circle cx={x(i):.1f} cy={y(a):.1f} r=4 class=dot><title>{d:%a %d %b}: {a:,.2f} {cur} per chain, {k} chains</title></circle>'
                   f'<text x={x(i):.1f} y={y(a)-9:.1f} class=val text-anchor=middle>{a:,.2f}</text>' for i, (d, a, k) in enumerate(pts) if a is not None)
    xl = ''.join(f'<text x={x(i):.1f} y={H-B+18} class=ax text-anchor=middle>{d:%a %d}</text><text x={x(i):.1f} y={H-B+32} class=ax text-anchor=middle>{k} chains</text>' for i, (d, _, k) in enumerate(pts))
    return (f'<svg viewBox="0 0 {W} {H}" role=img aria-label="Spend per work chain, last {len(pts)} days">{g}'
            f'<polyline points="{line}" class=ln />{dots}{xl}</svg>')


def events_rows(root):
    """(table rows, count, time of the last event) for the raw event list, as logged."""
    out, last = [], ''
    for line in log_lines(root):
        try: e = json.loads(line)
        except ValueError: continue
        if not isinstance(e, dict): continue
        last = e.get('ts', '') or last
        rest = '; '.join(f'{k}={v if not isinstance(v, (list, dict)) else json.dumps(v)}' for k, v in e.items() if k not in ('ts', 'event', 'pid', 'sid', 'prev_tp'))
        out.append('<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td class=w>{}</td></tr>'.format(
            html.escape(str(e.get('ts', ''))), html.escape(str(e.get('event', ''))), html.escape(str(e.get('pid') or e.get('target') or '')),
            html.escape(str(e.get('sid') or '')[:8]), html.escape(rest)))
    return ''.join(reversed(out)), len(out), last


def n(v): return '' if v is None else f'{v:,}'


def tk(v):
    """Short token count: 1.2B, 34.5M, 812k."""
    if v is None: return ''
    a = abs(v)
    if a >= 1e9: return f'{v / 1e9:.2f}B'
    if a >= 1e6: return f'{v / 1e6:.1f}M'
    if a >= 1e3: return f'{v / 1e3:.0f}k'
    return f'{v:,}'


def auto_outcomes(root, days=7):
    """Automatic /clear and continue over the last `days`: [(label, count, kind)], kind ok|stood."""
    cut = (datetime.datetime.now() - datetime.timedelta(days=days)).strftime('%Y-%m-%d %H:%M:%S')
    c = {}
    for e in read_events(root):
        if str(e.get('ts', '')) < cut: continue
        ev, why = e.get('event'), str(e.get('why') or '')
        what = {'auto_clear_typed': '/clear typed', 'auto_continue_typed': 'continue typed'}.get(ev)
        if what: c[(what, 'ok')] = c.get((what, 'ok'), 0) + 1; continue
        if ev not in ('auto_clear_gave_up', 'auto_continue_gave_up'): continue
        short = ('new turn started' if 'turn' in why else 'timed out' if 'timed out' in why
                 else why.split(' (')[0][:40] or 'other')
        k = (('/clear' if ev == 'auto_clear_gave_up' else 'continue') + ' stood down: ' + short, 'stood')
        c[k] = c.get(k, 0) + 1
    return sorted(((l, v, kd) for (l, kd), v in c.items()), key=lambda x: (x[2] != 'ok', -x[1]))


def delivery_group(r):
    h = r.get('how') or ''
    if 'not measured' in (r.get('note') or '') and r.get('saved') is None and h == 'not delivered': return 'Loader failed'
    if h.startswith('auto'): return 'Automatic'
    if h.startswith('first prompt'): return 'You typed'
    return 'Not delivered'


SVG_W = 720


def bars_daily(series, saved_by_day):
    """Stacked daily bars: tokens processed (solid) + tokens TaGTeam kept off the meter (accent) on top."""
    W, H, L, R, T, B = SVG_W, 260, 56, 12, 20, 40
    days = [(x[0], x[4] if len(x) > 4 else 0, saved_by_day.get(x[0], 0)) for x in series]
    top = max([u + s for _, u, s in days] or [1]) * 1.1 or 1
    bw = (W - L - R) / max(1, len(days))
    y = lambda v: T + (H - T - B) * (1 - v / top)
    g = ''.join(f'<line x1={L} x2={W-R} y1={y(top*k/4):.1f} y2={y(top*k/4):.1f} class=gl />'
                f'<text x={L-6} y={y(top*k/4)+4:.1f} class=ax text-anchor=end>{tk(int(top*k/4))}</text>' for k in range(5))
    out = []
    for i, (d, u, sv) in enumerate(days):
        x = L + i * bw + bw * 0.18; w = bw * 0.64
        tip = f'{d:%a %d %b}: {tk(u)} used, {tk(sv)} not re-sent'
        out.append(f'<g><title>{tip}</title><rect x={x:.1f} y={y(u):.1f} width={w:.1f} height={max(0, y(0)-y(u)):.1f} class=bu rx=2 />'
                   + (f'<rect x={x:.1f} y={y(u+sv):.1f} width={w:.1f} height={max(0, y(u)-y(u+sv)):.1f} class=bs rx=2 />' if sv else '')
                   + f'<text x={x+w/2:.1f} y={H-B+16} class=ax text-anchor=middle>{d:%d}</text>'
                   + f'<text x={x+w/2:.1f} y={H-B+29} class=ax text-anchor=middle>{d:%a}</text></g>')
    return f'<svg viewBox="0 0 {W} {H}" role=img aria-label="Tokens used and not re-sent per day">{g}{"".join(out)}</svg>'


def bars_clears(rows, k=30):
    """Per clear: context before (muted) and after (accent), last k measured clears, oldest left."""
    rs = [r for r in rows if r.get('before') is not None and r.get('after') is not None][-k:]
    if not rs: return '<p>No measured clears yet.</p>'
    W, H, L, R, T, B = SVG_W, 240, 56, 12, 16, 34
    top = max(max(r['before'], r['after']) for r in rs) * 1.1 or 1
    bw = (W - L - R) / len(rs)
    y = lambda v: T + (H - T - B) * (1 - v / top)
    g = ''.join(f'<line x1={L} x2={W-R} y1={y(top*q/4):.1f} y2={y(top*q/4):.1f} class=gl />'
                f'<text x={L-6} y={y(top*q/4)+4:.1f} class=ax text-anchor=end>{tk(int(top*q/4))}</text>' for q in range(5))
    out, step = [], max(1, len(rs) // 8)
    for i, r in enumerate(rs):
        x = L + i * bw; w = bw * 0.36
        tip = f'{r["ts"]}: {tk(r["before"])} before, {tk(r["after"])} after, {tk(r.get("saved"))} not re-sent over {r["turns"]} turns'
        out.append(f'<g><title>{html.escape(tip)}</title><rect x={x+bw*0.12:.1f} y={y(r["before"]):.1f} width={w:.1f} height={y(0)-y(r["before"]):.1f} class=bu rx=1.5 />'
                   f'<rect x={x+bw*0.12+w:.1f} y={y(r["after"]):.1f} width={w:.1f} height={y(0)-y(r["after"]):.1f} class=bs rx=1.5 />'
                   + (f'<text x={x+bw/2:.1f} y={H-B+16} class=ax text-anchor=middle>{html.escape(r["ts"][5:10])}</text>' if i % step == 0 else '') + '</g>')
    return f'<svg viewBox="0 0 {W} {H}" role=img aria-label="Context before and after each clear">{g}{"".join(out)}</svg>'


def hbars(items, cls_of=lambda x: 'bs'):
    """Horizontal bars: [(label, value, kind)]."""
    if not items: return '<p>Nothing in this window yet.</p>'
    W, row, L = SVG_W, 26, 300
    top = max(v for _, v, _ in items) or 1
    H = row * len(items) + 8
    out = []
    for i, (lab, v, kind) in enumerate(items):
        y = 4 + i * row; w = (W - L - 50) * v / top
        out.append(f'<text x={L-8} y={y+16} class=lb text-anchor=end>{html.escape(lab)}</text>'
                   f'<rect x={L} y={y+4} width={max(2, w):.1f} height={row-10} class={cls_of(kind)} rx=2 />'
                   f'<text x={L+w+6:.1f} y={y+16} class=val>{v:,}</text>')
    return f'<svg viewBox="0 0 {W} {H}" role=img>{"".join(out)}</svg>'


def summarize(rows, rates, cur_or_err, series=(), full=None):
    """Prices and totals for the page, no HTML. The input rows are not changed: the returned 'rows' are copies with
    'cost' (gross USD not spent) and 'over' (USD the clear itself cost) added; None where a price is missing."""
    priced = cur_or_err not in ('missing', 'no cache_read_per_mtok')
    cur, full, series = (cur_or_err if priced else ''), full or {}, list(series or [])
    rows = [dict(r, cost=price(r, rates) if priced else None, over=overhead(r, full) if priced else None) for r in rows]
    measured = [r for r in rows if r['saved'] is not None]
    costs, overs = [r['cost'] for r in measured], [r['over'] for r in measured]
    unpriced = sorted({m for r in measured for m, v in r['by_model'].items() if v and m not in rates})
    gross_ok, over_ok = bool(costs) and None not in costs, bool(overs) and None not in overs
    if not priced: cost_txt = f'no price file ({cur_or_err})'
    elif not [c for c in costs if c is not None]: cost_txt = ''
    elif not gross_ok: cost_txt = f'{sum(c for c in costs if c is not None):,.2f} {cur} (partial: no price for {", ".join(unpriced)})'
    else: cost_txt = f'{sum(costs):,.2f} {cur}'
    net = sum(costs) - sum(overs) if gross_ok and over_ok else None
    net_txt = (f'{net:,.2f} {cur}' if net is not None else
               'not computed: ' + ('no gross price' if not gross_ok else 'no cache-write/output rates for a model'))

    # token view, last 7 days (the subscription lens)
    day_of = lambda r: datetime.date.fromisoformat(r['ts'][:10]) if r.get('ts', '')[:10].count('-') == 2 else None
    saved_by_day = {}
    for r in measured:
        d = day_of(r)
        if d: saved_by_day[d] = saved_by_day.get(d, 0) + r['saved']
    last7 = series[-7:]
    d7 = {x[0] for x in last7}
    used7 = sum(x[4] for x in last7 if len(x) > 4)
    saved7 = sum(v for d, v in saved_by_day.items() if d in d7)
    active_days = sum(1 for x in last7 if len(x) > 4 and x[4]) or 1
    spend7 = sum(x[1] for x in last7)
    saved_usd7 = sum(r['cost'] for r in measured if day_of(r) in d7 and r['cost'] is not None)
    m7 = [r for r in measured if day_of(r) in d7]
    return dict(rows=rows, priced=priced, cur=cur, unpriced=unpriced, total=sum(r['saved'] for r in measured),
                cost_txt=cost_txt, over_txt=f'{sum(overs):,.2f} {cur}' if over_ok else 'unknown', net=net, net_txt=net_txt,
                saved_by_day=saved_by_day, saved7=saved7, used7=used7, active_days=active_days,
                share=saved7 / (used7 + saved7) if used7 + saved7 else None,
                headroom=saved7 / (used7 / active_days) if used7 else None,
                wshare=saved_usd7 / (spend7 + saved_usd7) if priced and spend7 + saved_usd7 else None,
                clears7=sum(1 for r in rows if day_of(r) in d7),
                auto7=sum(1 for r in rows if day_of(r) in d7 and delivery_group(r) == 'Automatic'),
                avg_before=sum(r['before'] for r in m7) / len(m7) if m7 else None,
                avg_after=sum(r['after'] for r in m7) / len(m7) if m7 else None, series=series)


def render(s, unpriced_s=(), events=('', 0, ''), now=None, outcomes=None, refresh='Rerun the command to refresh.'):
    """The HTML page for a summarize() result."""
    now, rows, series, cur = now or datetime.datetime.now(), s['rows'], s['series'], s['cur']
    share, wshare, headroom = s['share'], s['wshare'], s['headroom']
    kpis = [('Tokens not re-sent, 7 days', tk(s['saved7']), f"{tk(s['total'])} since the first clear"),
            ('Plan usage avoided, 7 days', f'{share:.0%}' if share is not None else '–',
             f'cost-weighted {wshare:.0%}' if wshare is not None else 'token share of your usage'),
            ('Extra headroom', f'{headroom:.1f} days' if headroom is not None else '–', 'of your average working day, this week'),
            ('Tokens you used, 7 days', tk(s['used7']), f"over {s['active_days']} active day" + ('s' if s['active_days'] != 1 else '')),
            ('Clears, 7 days', n(s['clears7']), f"{s['auto7']} delivered automatically"),
            ('Context per clear', f"{tk(int(s['avg_before']))} → {tk(int(s['avg_after']))}" if s['avg_before'] is not None else '–',
             'average before → after')]
    tiles = ''.join(f'<div class=t><span>{k}</span><b>{v}</b><i>{html.escape(sub)}</i></div>' for k, v, sub in kpis)

    groups = {}
    for r in rows[-30:]: groups[delivery_group(r)] = groups.get(delivery_group(r), 0) + 1
    order = ['Automatic', 'You typed', 'Not delivered', 'Loader failed']
    mix = [(g, groups[g], g) for g in order if groups.get(g)]
    mix_svg = hbars(mix, lambda g: {'Automatic': 'bs', 'You typed': 'bu', 'Not delivered': 'bw', 'Loader failed': 'bw'}[g])
    out_svg = hbars(outcomes or [], lambda k: 'bs' if k == 'ok' else 'bu')

    body = ''.join(
        '<tr><td>{}</td><td>{}</td><td>{}</td><td class=r>{}</td><td class=r>{}</td><td class=r>{}</td><td class=r>{}</td>'
        '<td class=r>{}</td><td>{}</td></tr>'.format(
            html.escape(r['ts']), r['pid'] or '', html.escape(r['sid'][:8]), tk(r['before']), tk(r['after']), n(r['chars']),
            r['turns'], tk(r['saved']), html.escape(r['how'] + ('; ' + r['note'] if r['note'] else '')))
        for r in reversed(rows))
    money = [('Gross saved (est.)', html.escape(s['cost_txt']) or 'no price for ' + html.escape(', '.join(s['unpriced']) or 'any model')),
             ('Clear overhead', html.escape(s['over_txt'])), ('Net saved (est.)', html.escape(s['net_txt']))]
    mtiles = ''.join(f'<div class=t><span>{k}</span><b>{v}</b></div>' for k, v in money)
    tot, ncalls = sum(x[1] for x in series), sum(x[3] for x in series)
    cnote = (f'{tot:,.2f} {cur or "USD"} at API list prices in this window over {ncalls:,} priced API calls.' if ncalls else 'No priced API calls in this window.') \
        + (f' Not priced: {", ".join(unpriced_s)}.' if unpriced_s else '')
    last_ev = events[2] if len(events) > 2 else ''
    gen = f'Generated {now:%Y-%m-%d %H:%M}; last log event {last_ev or "none"}. {refresh}'
    return (TEMPLATE.replace('%GEN%', html.escape(gen)).replace('%TILES%', tiles)
            .replace('%DAILY%', bars_daily(series, s['saved_by_day']) if series else '')
            .replace('%CLEARS%', bars_clears(rows)).replace('%MIX%', mix_svg).replace('%OUT%', out_svg)
            .replace('%ROWS%', body).replace('%MTILES%', mtiles)
            .replace('%CHART%', chart(series[-7:], cur or 'USD') if series else '').replace('%CNOTE%', html.escape(cnote))
            .replace('%EVROWS%', events[0]).replace('%EVN%', n(events[1])))


TEMPLATE = """<!doctype html><html><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>TaGTeam savings</title><style>
:root{--bg:#f6f6f3;--fg:#1d1d1b;--mute:#6b6b66;--line:#e4e3de;--card:#fff;--acc:#1f8a70;--used:#9aa3ab;--warn:#c8693a}
@media (prefers-color-scheme:dark){:root{--bg:#121211;--fg:#ecebe6;--mute:#9b9a94;--line:#2b2a28;--card:#1b1b19;--acc:#4cc9a0;--used:#5d666e;--warn:#e08a5c}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,sans-serif;padding:20px 16px}
.page{max-width:1180px;margin:0 auto}h1{font-size:20px;margin:0}header{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;margin-bottom:16px}
header p{margin:0}.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:10px;margin-bottom:16px}
.t{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px}
.t span{display:block;color:var(--mute);font-size:12px}.t b{display:block;font-size:24px;font-weight:600;font-variant-numeric:tabular-nums;margin:2px 0}
.t i{font-style:normal;color:var(--mute);font-size:12px}.kpis .t:nth-child(-n+3) b{color:var(--acc)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(460px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:14px;min-width:0}
.card h2{font-size:14px;margin:0 0 2px}.card .sub{margin:0 0 8px}.card svg{width:100%;height:auto;display:block}
.leg{display:flex;gap:14px;font-size:12px;color:var(--mute);margin-bottom:6px}.leg i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px;vertical-align:-1px}
.bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:8px;color:var(--mute)}
input,button{font:inherit;color:inherit;background:var(--card);border:1px solid var(--line);border-radius:4px;padding:4px 8px}
.wrap{overflow-x:auto;border:1px solid var(--line);border-radius:8px;background:var(--card)}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:6px 10px;border-bottom:1px solid var(--line);text-align:left;white-space:nowrap}
th{color:var(--mute);font-weight:500;font-size:12px}.r{text-align:right}tr:last-child td{border-bottom:0}
p{color:var(--mute);font-size:12px;max-width:820px}h3{font-size:15px;margin:22px 0 8px}
td.w{white-space:normal;min-width:320px;font-size:12px}details{margin-top:22px}summary{cursor:pointer;font-weight:600}
.tiles{display:flex;flex-wrap:wrap;gap:8px;margin:10px 0}.tiles .t b{font-size:16px}.ch{padding:8px;max-width:760px}.ch svg{width:100%;height:auto}
.gl{stroke:var(--line)}.ax{fill:var(--mute);font-size:11px}.lb{fill:var(--fg);font-size:12px}.val{fill:var(--fg);font-size:11px;font-variant-numeric:tabular-nums}
.bu{fill:var(--used)}.bs{fill:var(--acc)}.bw{fill:var(--warn)}.ln{fill:none;stroke:var(--acc);stroke-width:2}.dot{fill:var(--acc)}
@media (max-width:540px){.grid{grid-template-columns:1fr}}</style></head><body><div class=page>
<header><h1>TaGTeam savings</h1><p>%GEN%</p></header>
<div class=kpis>%TILES%</div>
<div class=grid>
<div class=card><h2>Tokens per day, last 14 days</h2><p class=sub>What your sessions processed, and what /clear kept from being re-sent.</p>
<div class=leg><span><i style="background:var(--used)"></i>Used</span><span><i style="background:var(--acc)"></i>Not re-sent thanks to /clear</span></div>%DAILY%</div>
<div class=card><h2>Context before and after each clear</h2><p class=sub>Last 30 clears. Hover a bar for details.</p>
<div class=leg><span><i style="background:var(--used)"></i>Before /clear</span><span><i style="background:var(--acc)"></i>After (handover loaded)</span></div>%CLEARS%</div>
<div class=card><h2>How handovers reached the new session</h2><p class=sub>Last 30 clears.</p>%MIX%</div>
<div class=card><h2>Automatic typing, last 7 days</h2><p class=sub>/clear and continue typed for you, and why it stood down when it did.</p>%OUT%</div>
</div>
<p><b>How to read the plan figures.</b> Plan usage avoided = tokens not re-sent ÷ (tokens used + tokens not re-sent), last 7 days.
Extra headroom = tokens not re-sent ÷ your average tokens per active day. Anthropic does not publish how plan limits weigh token
types (a cached read likely counts for less than fresh input), so the token share can overstate; the cost-weighted share weighs
each token by its API list price and is likely closer to how limits are counted. Both are estimates: they hold the context
flat, while an un-cleared session could have grown (more saved) or been compacted (less saved). Automated SDK runs are left out.</p>
<h3>Clears</h3>
<div class=bar data-t=b><input placeholder="Filter (date, session, pid)"><button>Prev</button><span></span><button>Next</button></div>
<div class=wrap><table><thead><tr><th>Cleared at</th><th>Terminal</th><th>Session</th><th class=r>Before</th><th class=r>After</th>
<th class=r>Handover chars</th><th class=r>Turns after</th><th class=r>Not re-sent</th><th>Delivery</th></tr></thead>
<tbody id=b>%ROWS%</tbody></table></div>
<p>Before: context on the last turn before /clear. After: context on the first turn after. Not re-sent: per turn after the clear,
before minus that turn's context, summed. Clears whose loader failed are listed as not measured.</p>
<details><summary>API list-price equivalent (not what a subscription bills)</summary>
<div class=tiles>%MTILES%</div><div class="wrap ch">%CHART%</div><p>%CNOTE% Spend per work chain per day. Gross saved prices each
avoided request at the cache-read rate of its size tier; overhead = cache rewrite after the clear plus writing the handover.</p></details>
<details><summary>All events (%EVN%)</summary>
<div class=bar data-t=ev style="margin-top:8px"><input placeholder="Filter (event, date, session, pid)"><button>Prev</button><span></span><button>Next</button></div>
<div class=wrap><table><thead><tr><th>Time</th><th>Event</th><th>Terminal</th><th>Session</th><th>Detail</th></tr></thead>
<tbody id=ev>%EVROWS%</tbody></table></div></details>
<script>
document.querySelectorAll('.bar[data-t]').forEach(bar=>{
const rows=[...document.getElementById(bar.dataset.t).rows],size=20,[q,pv,pg,nx]=bar.children;let page=0,vis=rows;
function draw(){const pages=Math.max(1,Math.ceil(vis.length/size));page=Math.min(page,pages-1);
rows.forEach(r=>r.style.display='none');vis.slice(page*size,page*size+size).forEach(r=>r.style.display='');
pg.textContent=`Page ${page+1} of ${pages} (${vis.length} rows)`;}
q.oninput=()=>{const v=q.value.toLowerCase();vis=rows.filter(r=>r.textContent.toLowerCase().includes(v));page=0;draw();};
pv.onclick=()=>{if(page>0){page--;draw();}};nx.onclick=()=>{page++;draw();};draw();});
</script></div></body></html>"""


def build(root, prices=PRICES, refresh='Rerun the command to refresh.'):
    rates, cur = load_prices(prices)
    full = load_rates(prices)
    series, unpriced = session_costs(root, full, days=14)
    s = summarize(collect(root), rates, cur, series, full)
    return render(s, unpriced, events_rows(root), outcomes=auto_outcomes(root), refresh=refresh)


def serve(root, port, prices=PRICES):
    """Local monitor: 127.0.0.1 only (the page lists sessions and paths), page rebuilt from the logs on every load."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.split('?')[0] not in ('/', '/index.html'): self.send_error(404); return
            try: body = build(root, prices, refresh='Reload the page to refresh.').encode()
            except Exception as e: self.send_error(500, repr(e)); return
            self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-store'); self.send_header('Content-Length', str(len(body))); self.end_headers()
            self.wfile.write(body)
        def log_message(self, *a): pass
    print(f'TaGTeam monitor on http://127.0.0.1:{port}/  (Ctrl+C to stop)', flush=True)
    try: ThreadingHTTPServer(('127.0.0.1', port), Handler).serve_forever()
    except KeyboardInterrupt: pass
    return 0


def main():
    a = argparse.ArgumentParser()
    a.add_argument('--root', default=os.path.expanduser('~/.claude'))
    a.add_argument('--out')
    a.add_argument('--prices', default=PRICES, help='price table (default: tagteam-prices.json next to this script)')
    a.add_argument('--serve', nargs='?', const=8765, type=int, metavar='PORT')
    o = a.parse_args()
    if o.serve: return serve(o.root, o.serve, o.prices)
    out = o.out or os.path.join(o.root, 'hooks', 'state', 'tagteam-savings.html')
    page = build(o.root, o.prices)
    fd, tmp = tempfile.mkstemp(prefix='.tagteam-savings-', dir=os.path.dirname(os.path.abspath(out)))   # unique per run, 0600
    with os.fdopen(fd, 'w') as f: f.write(page)
    os.replace(tmp, out)
    print(out)


if __name__ == '__main__':
    sys.exit(main())
