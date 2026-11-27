#!/usr/bin/env python3
"""Tests for tagteam-savings.py on a fake ~/.claude tree. Run: python3 tests/test_tagteam_savings.py"""
import importlib.util, json, os, re, subprocess, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__)); SCRIPT = os.path.join(HERE, '..', 'hooks', 'tagteam-savings.py')
sp = importlib.util.spec_from_file_location('ts', SCRIPT); ts = importlib.util.module_from_spec(sp); sp.loader.exec_module(ts)
results = []
def check(name, cond): results.append(cond); print(('PASS ' if cond else 'FAIL ') + name)

def turn(mid, ctx, model='m1', side=False):
    return {"type": "assistant", "entrypoint": "cli", "isSidechain": side, "message": {"id": mid, "model": model,
            "usage": {"input_tokens": 2, "cache_creation_input_tokens": 0, "cache_read_input_tokens": ctx - 2}}}

def tree(log, transcripts, prices=None, states=None):
    root = tempfile.mkdtemp(); os.makedirs(f'{root}/hooks/state'); os.makedirs(f'{root}/projects/p')
    open(f'{root}/hooks/state/handover.log', 'w').write(''.join(json.dumps(e) + '\n' for e in log))
    for sid, lines in transcripts.items():
        open(f'{root}/projects/p/{sid}.jsonl', 'w').write(''.join((l if isinstance(l, str) else json.dumps(l)) + '\n' for l in lines))
    if prices is not None: open(f'{root}/hooks/tagteam-prices.json', 'w').write(json.dumps(prices))
    for pid, st in (states or {}).items(): open(f'{root}/hooks/state/session-pid-{pid}.json', 'w').write(json.dumps(st))
    return root

# 1 basic: prev in log, duplicate message ids, sidechain and zero-usage turns ignored
r = tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old", "chars": 500, "ts": "t1"}, {"event": "rewake_ok", "sid": "new"}],
         {"old": [turn('a', 50000), turn('b', 100000), turn('b', 100000), turn('s', 900000, side=True)],
          "new": [turn('c', 30000), turn('c', 30000), turn('z', 0), "not json", turn('d', 40000)]})
rows = ts.collect(r)
check('1 before = last main-chain turn, sidechain ignored', rows[0]['before'] == 100000)
check('1 after = first turn, duplicates counted once', rows[0]['after'] == 30000 and rows[0]['turns'] == 2)
check('1 not re-sent = (100k-30k)+(100k-40k)', rows[0]['saved'] == 130000)
check('1 wake emitted but never confirmed is not called delivered', rows[0]['how'] == 'wake sent, delivery unconfirmed')

# 2 no price file -> honest empty, no number invented
html = ts.render(rows, *ts.load_prices(f'{r}/hooks/tagteam-prices.json'))
check('2 missing price file shown, no cost figure', 'no price file (missing)' in html and not re.search(r'class=r>\d[\d,]*\.\d\d<', html))

# 3 price present -> cost; null price for a model -> blank
r3 = tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}], {"old": [turn('a', 1_000_000)], "new": [turn('b', 0 + 2)]},
          prices={"currency": "USD", "cache_read_per_mtok": {"m1": 0.5}})
rows3 = ts.collect(r3); html3 = ts.render(rows3, *ts.load_prices(f'{r3}/hooks/tagteam-prices.json'))
check('3 cost = saved x rate', abs(rows3[0]['cost'] - 0.499999) < 1e-3 and '0.50 USD' in html3)
r3b = tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}], {"old": [turn('a', 1_000_000)], "new": [turn('b', 2)]},
           prices={"currency": "USD", "cache_read_per_mtok": {"m1": None}})
rows3b = ts.collect(r3b); ts.render(rows3b, *ts.load_prices(f'{r3b}/hooks/tagteam-prices.json'))
html3b = ts.render(rows3b, *ts.load_prices(f'{r3b}/hooks/tagteam-prices.json'))
check('3 null price -> cost blank, tile says no price, no 0.00', rows3b[0]['cost'] is None and 'no price for m1' in html3b and '0.00' not in html3b)

# 4 prev found from 'Previous transcript:' in the new transcript (old log lines)
r4 = tree([{"event": "load_ok", "pid": 1, "sid": "new"}], {"old": [turn('a', 9000)], "new": []})
open(f'{r4}/projects/p/new.jsonl', 'w').write(json.dumps({"type": "user", "x": f"Previous transcript: {r4}/projects/p/old.jsonl\\n\\n## Last"}) + '\n' + json.dumps(turn('b', 4000)) + '\n')
check('4 prev from transcript text', ts.collect(r4)[0]['saved'] == 5000)

# 5 prev from the terminal state file
r5 = tree([{"event": "load_ok", "pid": 7, "sid": "new"}], {"old": [turn('a', 9000)], "new": [turn('b', 1000)]},
          states={7: {"sid": "new", "prev": {"sid": "old", "tp": None}}})
st = json.load(open(f'{r5}/hooks/state/session-pid-7.json')); st['prev']['tp'] = f'{r5}/projects/p/old.jsonl'
open(f'{r5}/hooks/state/session-pid-7.json', 'w').write(json.dumps(st))
check('5 prev from state file', ts.collect(r5)[0]['saved'] == 8000)

# 6 unknown prev -> row kept, not measured, note shown; context growing past 'before' never goes negative
r6 = tree([{"event": "load_ok", "pid": 1, "sid": "new"}, {"event": "load_ok", "pid": 2, "sid": "n2", "prev": "o2"}],
          {"new": [turn('a', 1000)], "o2": [turn('x', 1000)], "n2": [turn('y', 5000)]})
rows6 = ts.collect(r6)
check('6 unknown prev: not measured, noted', rows6[0]['saved'] is None and 'previous transcript not found' in rows6[0]['note'])
check('6 no negative savings', rows6[1]['saved'] == 0)

# 7 end to end: script writes the page, read-only on inputs
before = {p: os.path.getmtime(p) for p in [f'{r}/hooks/state/handover.log', f'{r}/projects/p/old.jsonl']}
out = subprocess.run([sys.executable, SCRIPT, '--root', r], capture_output=True, text=True)
page = open(f'{r}/hooks/state/tagteam-savings.html').read()
check('7 page written with totals', out.returncode == 0 and '130k' in page and 'Page' in page)
check('7 inputs untouched', all(os.path.getmtime(p) == t for p, t in before.items()))

# 8 prompt-length tier (Haiku 5.5 style): before over the threshold uses rate_over
tier = {"currency": "USD", "cache_read_per_mtok": {"m1": {"rate": 0.01, "over_tokens": 100000, "rate_over": 0.05}}}
r8 = tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}], {"old": [turn('a', 1_000_002)], "new": [turn('b', 2)]}, prices=tier)
rows8 = ts.collect(r8); ts.render(rows8, *ts.load_prices(f'{r8}/hooks/tagteam-prices.json'))
check('8 over threshold -> rate_over', abs(rows8[0]['cost'] - 0.05) < 1e-6)
r8b = tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}], {"old": [turn('a', 50_002)], "new": [turn('b', 2)]}, prices=tier)
rows8b = ts.collect(r8b); ts.render(rows8b, *ts.load_prices(f'{r8b}/hooks/tagteam-prices.json'))
check('8 under threshold -> rate', abs(rows8b[0]['cost'] - 0.0005) < 1e-9)

# 9 full-rate message cost: 5m/1h writes, reads, output; Haiku-style over tier; fast speed unpriced
R = {"m": {"input": 4, "cache_write_5m": 5, "cache_write_1h": 8, "cache_read": 0.2, "output": 20},
     "h": {"input": .1, "cache_write_5m": .125, "cache_write_1h": .2, "cache_read": .01, "output": .5, "over_tokens": 100000,
           "over": {"input": .5, "cache_write_5m": .625, "cache_write_1h": 1, "cache_read": .05, "output": 2.5}}}
u = {"input_tokens": 2, "cache_creation_input_tokens": 13375, "cache_read_input_tokens": 29199, "output_tokens": 237,
     "cache_creation": {"ephemeral_1h_input_tokens": 13375, "ephemeral_5m_input_tokens": 0}}
check('9 message cost 1h write', abs(ts.message_cost(u, "m", R) - 0.1175878) < 1e-9)
check('9 no breakdown -> 5m write', abs(ts.message_cost({"cache_creation_input_tokens": 1_000_000}, "m", R) - 5) < 1e-9)
check('9 over tier', abs(ts.message_cost({"cache_read_input_tokens": 200_000}, "h", R) - 0.01) < 1e-9)
check('9 fast / unknown model -> None', ts.message_cost(dict(u, speed="fast"), "m", R) is None and ts.message_cost(u, "x", R) is None)

# 10 sessions per day: subagent turns join their session, duplicate message ids counted once, old sessions left out
import datetime as _dt
r10 = tempfile.mkdtemp(); p = f'{r10}/projects/p'; os.makedirs(f'{p}/s1/subagents')
msg = lambda mid, ts_, ep='cli': json.dumps({"type": "assistant", "entrypoint": ep, "timestamp": ts_, "message": {"id": mid, "model": "m", "usage": {"output_tokens": 1_000_000}}}) + "\n"
today = _dt.date.today(); iso = lambda d: f'{d.isoformat()}T12:00:00Z'
open(f'{p}/s1.jsonl', 'w').write(msg('a', iso(today)) + msg('a', iso(today)))
open(f'{p}/s1/subagents/x.jsonl', 'w').write(msg('b', iso(today)))
open(f'{p}/s2.jsonl', 'w').write(msg('c', iso(today - _dt.timedelta(days=1))))
open(f'{p}/s3.jsonl', 'w').write(msg('d', iso(today - _dt.timedelta(days=30))))
open(f'{p}/s4.jsonl', 'w').write(msg('e', iso(today), ep='sdk-cli'))                       # automated run
open(f'{p}/s5.jsonl', 'w').write(json.dumps({"type": "assistant", "timestamp": iso(today), "message": {"id": "f", "model": "m", "usage": {"output_tokens": 1}}}) + "\n")  # no entrypoint
series, unp = ts.session_costs(r10, R, days=7, today=today)
check('10 seven days, oldest first', len(series) == 7 and series[-1][0] == today)
check('10 today: main + subagent, dup id once, sdk/unmarked left out', abs(series[-1][1] - 40.0) < 1e-9 and series[-1][2] == 1 and series[-1][3] == 2)
check('10 yesterday one chain, 30-day-old one left out', abs(series[-2][1] - 20.0) < 1e-9 and sum(x[2] for x in series) == 2)

# review 11-27 #4: a symlinked project dir is read once
os.symlink(p, f'{r10}/projects/alias')
series_l, _ = ts.session_costs(r10, R, days=7, today=today)
check('11-27#4 symlinked project dir counted once', [x[1:] for x in series_l] == [x[1:] for x in series])

# review 11-27 #12: spend lands on each request's own day; clear-linked sessions are one chain
r12 = tempfile.mkdtemp(); p12 = f'{r12}/projects/p'; os.makedirs(p12); os.makedirs(f'{r12}/hooks/state')
open(f'{p12}/c1.jsonl', 'w').write(msg('g', iso(today - _dt.timedelta(days=1))) + msg('h', iso(today)))
open(f'{p12}/c2.jsonl', 'w').write(msg('i', iso(today)))
open(f'{r12}/hooks/state/handover.log', 'w').write(json.dumps({"event": "load_ok", "pid": 1, "sid": "c2", "prev": "c1"}) + '\n')
s12, _ = ts.session_costs(r12, R, days=7, today=today)
check('11-27#12 multi-day session split by request day', abs(s12[-2][1] - 20) < 1e-9 and abs(s12[-1][1] - 40) < 1e-9)
check('11-27#12 clear-linked sessions = one chain', s12[-1][2] == 1)

# review 11-27 #14: a later record of the same message id carries the final usage
r14 = tempfile.mkdtemp(); p14 = f'{r14}/projects/p'; os.makedirs(p14)
m14 = lambda out: json.dumps({"type": "assistant", "entrypoint": "cli", "timestamp": iso(today), "message": {"id": "q", "model": "m", "usage": {"output_tokens": out}}}) + "\n"
open(f'{p14}/s.jsonl', 'w').write(m14(10) + m14(1_000_000))
s14, _ = ts.session_costs(r14, R, days=7, today=today)
check('11-27#14 revised usage: last record wins', abs(s14[-1][1] - 20.0) < 1e-9)

# review 11-27 #11: crossing a tier prices both full requests (Codex example: 110k over vs 90k under)
t11 = {"currency": "USD", "cache_read_per_mtok": {"m1": {"rate": 0.01, "over_tokens": 100000, "rate_over": 0.05}}}
r11 = tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}], {"old": [turn('a', 110_000)], "new": [turn('b', 90_000)]}, prices=t11)
rows11 = ts.collect(r11); ts.render(rows11, *ts.load_prices(f'{r11}/hooks/tagteam-prices.json'))
check('11-27#11 tier crossing = 0.0055 - 0.0009', abs(rows11[0]['cost'] - 0.0046) < 1e-9)
fast = dict(turn('b', 90_000)); fast['message'] = dict(fast['message'], usage=dict(fast['message']['usage'], speed='fast'))
r11f = tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}], {"old": [turn('a', 110_000)], "new": [fast]}, prices=t11)
rows11f = ts.collect(r11f); ts.render(rows11f, *ts.load_prices(f'{r11f}/hooks/tagteam-prices.json'))
check('11-27#11 fast-mode turn not priced', rows11f[0]['cost'] is None)

# review 11-27 #10: overhead (cache rebuild + handover write) and net
full10 = {"m1": {"input": 1, "cache_write_5m": 1.25, "cache_write_1h": 2, "cache_read": 0.1, "output": 5}}
nt = turn('b', 40_000); nt['message']['usage'] = {"input_tokens": 0, "cache_creation_input_tokens": 40_000, "cache_read_input_tokens": 0}
r10b = tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old", "chars": 9000, "hw_chars": 4000}], {"old": [turn('a', 100_000)], "new": [nt]},
            prices={"currency": "USD", "cache_read_per_mtok": {"m1": 0.1}})
rows10b = ts.collect(r10b); h10 = ts.render(rows10b, *ts.load_prices(f'{r10b}/hooks/tagteam-prices.json'), full=full10)
exp_over = 40_000 * (1.25 - 0.1) / 1e6 + 1000 * 5 / 1e6
check('11-27#10 overhead = cache rebuild + handover write', abs(rows10b[0]['over'] - exp_over) < 1e-9)
check('11-27#10 net shown = gross - overhead', f"{rows10b[0]['cost'] - exp_over:,.2f} USD" in h10 and 'Net saved (est.)' in h10 and 'floor' not in h10)

# review 11-27 #13: failed clears listed; repeated load_ok counted once; page says when it was generated
r13 = tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}, {"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"},
            {"event": "load_error", "pid": 1, "sid": "bad", "ts": "t9"}], {"old": [turn('a', 100_000)], "new": [turn('b', 1000)]})
rows13 = ts.collect(r13)
check('11-27#13 one row per clear, failed clear listed unmeasured', [r['sid'] for r in rows13] == ['new', 'bad'] and rows13[1]['saved'] is None and 'not measured' in rows13[1]['note'])
h13 = ts.render(rows13, *ts.load_prices(f'{r13}/hooks/tagteam-prices.json'), events=ts.events_rows(r13))
check('11-27#13 generated time and last event shown', 'Generated ' in h13 and 'last log event' in h13)

# review 11-27 #8: wake + duplicate first-prompt delivery is shown as such
r8d = tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}, {"event": "rewake_ok", "sid": "new"},
            {"event": "inject_wake_lost", "sid": "new"}, {"event": "inject_ok", "sid": "new"}], {"old": [turn('a', 100_000)], "new": [turn('b', 1000)]})
check('11-27#8 lost wake rescued on first prompt: one delivery, labelled so', ts.collect(r8d)[0]['how'] == 'first prompt (wake lost)')

# review fix 9: SDK session clears are not counted; no PID-only fallback
r9 = tree([{"event": "load_ok", "pid": 7, "sid": "sdk", "prev": "o9"}, {"event": "load_ok", "pid": 8, "sid": "x1"}, {"event": "load_ok", "pid": 8, "sid": "x2"}],
          {"o9": [turn('a', 90000)], "sdk": [dict(turn('b', 1000), entrypoint='sdk-cli')], "x1": [turn('c', 80000)], "x2": [turn('d', 1000)]})
rows9 = ts.collect(r9)
check('9 SDK session clear left out', all(r['sid'] != 'sdk' for r in rows9))
check('9 PID reuse not used as previous transcript', all(r['before'] is None for r in rows9 if r['sid'] == 'x2'))
# ---- review 11-27b ----
# message copied into a second session file (resume / fork) is priced once
rb = tempfile.mkdtemp(); pb = f'{rb}/projects/p'; os.makedirs(pb)
open(f'{pb}/s1.jsonl', 'w').write(msg('dup', iso(today)))
open(f'{pb}/s2.jsonl', 'w').write(msg('dup', iso(today)) + msg('own', iso(today)))
sb, _ = ts.session_costs(rb, R, days=7, today=today)
check('11-27b same API message in two session files priced once', abs(sb[-1][1] - 40.0) < 1e-9 and sb[-1][3] == 2)
# old main transcript, subagent active today
rc = tempfile.mkdtemp(); pc = f'{rc}/projects/p'; os.makedirs(f'{pc}/old/subagents')
open(f'{pc}/old.jsonl', 'w').write(msg('o1', iso(today - _dt.timedelta(days=40))))
os.utime(f'{pc}/old.jsonl', (0, 0))
open(f'{pc}/old/subagents/a.jsonl', 'w').write(msg('o2', iso(today)))
sc, _ = ts.session_costs(rc, R, days=7, today=today)
check('11-27b old parent does not hide a subagent that worked today', abs(sc[-1][1] - 20.0) < 1e-9)
# overhead: tiered rates, model-written chars only, no borrowed writer price
fullT = {"h": {"input": 1, "cache_write_5m": 1.25, "cache_write_1h": 2, "cache_read": 0.1, "output": 5, "over_tokens": 100_000,
               "over": {"input": 2, "cache_write_5m": 2.5, "cache_write_1h": 4, "cache_read": 0.5, "output": 10}}}
ntT = turn('b', 150_000, model='h'); ntT['message']['usage'] = {"input_tokens": 50_000, "cache_creation_input_tokens": 100_000, "cache_read_input_tokens": 0}
rT = tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old", "chars": 9000, "hw_chars": 4000}], {"old": [turn('a', 300_000, model='h')], "new": [ntT]},
          prices={"currency": "USD", "cache_read_per_mtok": {"h": 0.1}})
rowsT = ts.collect(rT); ts.render(rowsT, *ts.load_prices(f'{rT}/hooks/tagteam-prices.json'), full=fullT)
check('11-27b overhead over the threshold uses the over-tier rates', abs(rowsT[0]['over'] - (100_000 * (2.5 - 0.5) / 1e6 + 1000 * 10 / 1e6)) < 1e-9)
rS = tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old", "chars": 9000, "src": ["tail-only", "jobs"]}], {"old": [turn('a', 100_000)], "new": [nt]},
          prices={"currency": "USD", "cache_read_per_mtok": {"m1": 0.1}})
rowsS = ts.collect(rS); ts.render(rowsS, *ts.load_prices(f'{rS}/hooks/tagteam-prices.json'), full=full10)
check('11-27b auto-extracted handover: no writing cost charged', abs(rowsS[0]['over'] - 40_000 * (1.25 - 0.1) / 1e6) < 1e-9)
rW = tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old", "hw_chars": 4000}], {"old": [turn('a', 100_000, model='unpriced')], "new": [nt]},
          prices={"currency": "USD", "cache_read_per_mtok": {"m1": 0.1}})
rowsW = ts.collect(rW); ts.render(rowsW, *ts.load_prices(f'{rW}/hooks/tagteam-prices.json'), full=full10)
check('11-27b writer model without a price: overhead unknown, not borrowed', rowsW[0]['over'] is None)
# zero-saving clear still counts in the totals
big = dict(nt); big['message'] = dict(nt['message'], id='bb')
rZ = tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old", "hw_chars": 0}, {"event": "load_ok", "pid": 1, "sid": "n2", "prev": "o2", "hw_chars": 0}],
          {"old": [turn('a', 100_000)], "new": [nt], "o2": [turn('c', 10_000)], "n2": [big]}, prices={"currency": "USD", "cache_read_per_mtok": {"m1": 0.1}})
rowsZ = ts.collect(rZ); hZ = ts.render(rowsZ, *ts.load_prices(f'{rZ}/hooks/tagteam-prices.json'), full=full10)
net = sum(r['cost'] for r in rowsZ) - sum(r['over'] for r in rowsZ)
check('11-27b clear that saved nothing still adds its overhead to the totals', rowsZ[1]['saved'] == 0 and f'{net:,.2f} USD' in hZ)
# loader error without a session id is still a failed row
rE = tree([{"event": "load_error", "pid": 1, "err": "UnicodeDecodeError", "ts": "t1"}], {})
check('11-27b loader error without sid listed as a failed clear', len(ts.collect(rE)) == 1 and 'not measured' in ts.collect(rE)[0]['note'])
# report file: private, unique temp, no leftovers
outd = tempfile.mkdtemp(); out = f'{outd}/r.html'
subprocess.run([sys.executable, SCRIPT, '--root', rZ, '--out', out], check=True, capture_output=True)
check('11-27b report written 0600 via a unique temp file', os.stat(out).st_mode & 0o777 == 0o600 and os.listdir(outd) == ['r.html'])
# 11-27d token view: tokens per day counted (priced or not), plan share tile, automatic typing outcomes
check('11-27d tokens per day in series', series[-1][4] > 0 and len(series[-1]) == 5)
h7 = page
check('11-27d page shows token KPIs and charts', 'Plan usage avoided' in h7 and 'Tokens per day' in h7 and '<svg' in h7)
ro = tempfile.mkdtemp(); os.makedirs(f'{ro}/hooks/state'); now_s = _dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
open(f'{ro}/hooks/state/handover.log', 'w').write(''.join(json.dumps({'ts': now_s, **e}) + '\n' for e in [
    {"event": "auto_clear_typed"}, {"event": "auto_continue_typed"}, {"event": "auto_clear_gave_up", "why": "keyboard or mouse used since the last prompt"},
    {"event": "auto_clear_gave_up", "why": "a new turn started after Claude stopped"}, {"event": "auto_clear_typed", "ts": "2020-01-01 00:00:00"}]))
oc = ts.auto_outcomes(ro)
check('11-27d automatic typing outcomes grouped, old ones left out', ('/clear typed', 1, 'ok') in oc and ('continue typed', 1, 'ok') in oc
      and ('/clear stood down: you were typing / mouse used', 1, 'stood') in oc and len(oc) == 4)
print(f'{sum(results)} / {len(results)} passed'); sys.exit(0 if all(results) else 1)
