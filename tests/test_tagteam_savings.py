#!/usr/bin/env python3
"""Tests for tagteam-savings.py on a fake ~/.claude tree. Run: python3 tests/test_tagteam_savings.py"""
import datetime, importlib.util, json, os, subprocess, sys, tempfile, unittest

_HOME = tempfile.TemporaryDirectory()                     # never touch the real ~/.claude
os.environ['HOME'] = _HOME.name
HOOKS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'hooks')
SCRIPT = os.path.join(HOOKS, 'tagteam-savings.py')
sp = importlib.util.spec_from_file_location('ts', SCRIPT); ts = importlib.util.module_from_spec(sp); sp.loader.exec_module(ts)

TODAY = datetime.date.today()
iso = lambda d: f'{d.isoformat()}T12:00:00Z'
DAY = datetime.timedelta(days=1)
# full price table: 'm' flat, 'h' with an over-threshold tier
R = {"m": {"input": 4, "cache_write_5m": 5, "cache_write_1h": 8, "cache_read": 0.2, "output": 20},
     "h": {"input": .1, "cache_write_5m": .125, "cache_write_1h": .2, "cache_read": .01, "output": .5, "over_tokens": 100000,
           "over": {"input": .5, "cache_write_5m": .625, "cache_write_1h": 1, "cache_read": .05, "output": 2.5}}}
FULL_M1 = {"m1": {"input": 1, "cache_write_5m": 1.25, "cache_write_1h": 2, "cache_read": 0.1, "output": 5}}
CR_M1 = {"currency": "USD", "cache_read_per_mtok": {"m1": 0.1}}


def turn(mid, ctx, model='m1', side=False):
    return {"type": "assistant", "entrypoint": "cli", "isSidechain": side, "message": {"id": mid, "model": model,
            "usage": {"input_tokens": 2, "cache_creation_input_tokens": 0, "cache_read_input_tokens": ctx - 2}}}


def rebuilt(mid, tokens, model='m1', **usage):
    """A first turn after a clear that wrote its whole prefix into the cache."""
    t = turn(mid, tokens, model)
    t['message']['usage'] = {"input_tokens": 0, "cache_creation_input_tokens": tokens, "cache_read_input_tokens": 0, **usage}
    return t


def msg(mid, ts_, ep='cli', out=1_000_000):
    return json.dumps({"type": "assistant", "entrypoint": ep, "timestamp": ts_,
                       "message": {"id": mid, "model": "m", "usage": {"output_tokens": out}}}) + "\n"


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f: f.write(text)


class SavingsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup); self.tmp = tmp.name

    def tree(self, log, transcripts=None, prices=None, states=None):
        """A fake ~/.claude: handover.log, transcripts in projects/p, optional price table at <root>/prices.json."""
        root = tempfile.mkdtemp(dir=self.tmp)
        os.makedirs(f'{root}/projects/p')
        write(f'{root}/hooks/state/handover.log', ''.join(json.dumps(e) + '\n' for e in log))
        for sid, lines in (transcripts or {}).items():
            write(f'{root}/projects/p/{sid}.jsonl', ''.join((l if isinstance(l, str) else json.dumps(l)) + '\n' for l in lines))
        if prices is not None: write(f'{root}/prices.json', json.dumps(prices))
        for pid, st in (states or {}).items(): write(f'{root}/hooks/state/session-pid-{pid}.json', json.dumps(st))
        return root

    def summary(self, root, full=None):
        return ts.summarize(ts.collect(root), *ts.load_prices(f'{root}/prices.json'), full=full)

    # ---- measuring clears ----
    def test_basic_measurement(self):
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old", "chars": 500, "ts": "t1"},
                       {"event": "auto_continue_typed", "sid": "new"}, {"event": "inject_ok", "sid": "new"}],
                      {"old": [turn('a', 50000), turn('b', 100000), turn('b', 100000), turn('s', 900000, side=True)],
                       "new": [turn('c', 30000), turn('c', 30000), turn('z', 0), "not json", turn('d', 40000)]})
        row = ts.collect(r)[0]
        self.assertEqual(row['before'], 100000, 'last main-chain turn, sidechain ignored')
        self.assertEqual((row['after'], row['turns']), (30000, 2), 'first turn, duplicates counted once')
        self.assertEqual(row['saved'], 130000, '(100k-30k) + (100k-40k)')
        self.assertEqual(row['how'], 'auto (continue typed)')

    def test_delivery_labels(self):
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "a"}, {"event": "inject_ok", "sid": "a"},
                       {"event": "load_ok", "pid": 1, "sid": "b"}, {"event": "inject_rebuilt", "sid": "b"}, {"event": "inject_ok", "sid": "b"},
                       {"event": "load_ok", "pid": 1, "sid": "c"}, {"event": "auto_continue_typed", "sid": "c"}])
        self.assertEqual([x['how'] for x in ts.collect(r)], ['first prompt', 'first prompt (rebuilt there)', 'not delivered'],
                         'typed without a confirmed delivery is not delivered')

    def test_prev_from_transcript_text(self):
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "new"}], {"old": [turn('a', 9000)]})
        write(f'{r}/projects/p/new.jsonl', json.dumps({"type": "user", "x": f"Previous transcript: {r}/projects/p/old.jsonl\\n\\n## Last"})
              + '\n' + json.dumps(turn('b', 4000)) + '\n')
        self.assertEqual(ts.collect(r)[0]['saved'], 5000)

    def test_prev_from_state_file(self):
        r = self.tree([{"event": "load_ok", "pid": 7, "sid": "new"}], {"old": [turn('a', 9000)], "new": [turn('b', 1000)]})
        write(f'{r}/hooks/state/session-pid-7.json', json.dumps({"sid": "new", "prev": {"sid": "old", "tp": f'{r}/projects/p/old.jsonl'}}))
        self.assertEqual(ts.collect(r)[0]['saved'], 8000)

    def test_unknown_prev_and_no_negative_savings(self):
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "new"}, {"event": "load_ok", "pid": 2, "sid": "n2", "prev": "o2"}],
                      {"new": [turn('a', 1000)], "o2": [turn('x', 1000)], "n2": [turn('y', 5000)]})
        rows = ts.collect(r)
        self.assertIsNone(rows[0]['saved'])
        self.assertIn('previous transcript not found', rows[0]['note'])
        self.assertEqual(rows[1]['saved'], 0, 'context growing past before never goes negative')

    def test_sdk_sessions_left_out_and_no_pid_only_fallback(self):
        r = self.tree([{"event": "load_ok", "pid": 7, "sid": "sdk", "prev": "o9"}, {"event": "load_ok", "pid": 8, "sid": "x1"},
                       {"event": "load_ok", "pid": 8, "sid": "x2"}],
                      {"o9": [turn('a', 90000)], "sdk": [dict(turn('b', 1000), entrypoint='sdk-cli')], "x1": [turn('c', 80000)], "x2": [turn('d', 1000)]})
        rows = ts.collect(r)
        self.assertTrue(all(x['sid'] != 'sdk' for x in rows))
        self.assertTrue(all(x['before'] is None for x in rows if x['sid'] == 'x2'), 'a reused PID is not the previous transcript')

    def test_failed_clears_listed_and_repeated_load_ok_counted_once(self):
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}, {"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"},
                       {"event": "load_error", "pid": 1, "sid": "bad", "ts": "t9"}], {"old": [turn('a', 100_000)], "new": [turn('b', 1000)]})
        rows = ts.collect(r)
        self.assertEqual([x['sid'] for x in rows], ['new', 'bad'])
        self.assertIsNone(rows[1]['saved'])
        self.assertIn('not measured', rows[1]['note'])
        page = ts.render(ts.summarize(rows, {}, 'missing'), events=ts.events_rows(r))
        self.assertIn('Generated ', page)
        self.assertIn('last log event t9', page)

    def test_loader_error_without_a_session_id_is_a_failed_clear(self):
        rows = ts.collect(self.tree([{"event": "load_error", "pid": 1, "err": "UnicodeDecodeError", "ts": "t1"}]))
        self.assertEqual(len(rows), 1)
        self.assertIn('not measured', rows[0]['note'])

    # ---- prices ----
    def test_bundled_price_table_is_next_to_the_script(self):
        self.assertEqual(os.path.realpath(ts.PRICES), os.path.realpath(os.path.join(HOOKS, 'tagteam-prices.json')))
        rates, cur = ts.load_prices(ts.PRICES)
        self.assertEqual(cur, 'USD')
        self.assertTrue(rates and ts.load_rates(ts.PRICES))

    def test_missing_price_file_gives_no_figure(self):
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}], {"old": [turn('a', 100000)], "new": [turn('b', 30000)]})
        s = self.summary(r)
        self.assertEqual(s['cost_txt'], 'no price file (missing)')
        self.assertIsNone(s['rows'][0]['cost'])
        self.assertIsNone(s['net'])

    def test_cost_is_saved_times_rate(self):
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}], {"old": [turn('a', 1_000_000)], "new": [turn('b', 2)]},
                      prices={"currency": "USD", "cache_read_per_mtok": {"m1": 0.5}})
        s = self.summary(r)
        self.assertAlmostEqual(s['rows'][0]['cost'], 0.499999, places=5)
        self.assertEqual(s['cost_txt'], '0.50 USD')

    def test_null_price_leaves_cost_blank(self):
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}], {"old": [turn('a', 1_000_000)], "new": [turn('b', 2)]},
                      prices={"currency": "USD", "cache_read_per_mtok": {"m1": None}})
        rows = ts.collect(r)
        s = ts.summarize(rows, *ts.load_prices(f'{r}/prices.json'))
        self.assertIsNone(s['rows'][0]['cost'])
        self.assertEqual((s['cost_txt'], s['unpriced']), ('', ['m1']))
        self.assertNotIn('cost', rows[0], 'input rows are not changed')
        page = ts.render(s)
        self.assertIn('no price for m1', page)
        self.assertNotIn('0.00', page)

    def test_prompt_length_tier(self):
        tier = {"currency": "USD", "cache_read_per_mtok": {"m1": {"rate": 0.01, "over_tokens": 100000, "rate_over": 0.05}}}
        over = self.tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}], {"old": [turn('a', 1_000_002)], "new": [turn('b', 2)]}, prices=tier)
        self.assertAlmostEqual(self.summary(over)['rows'][0]['cost'], 0.05, delta=1e-6)
        under = self.tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}], {"old": [turn('a', 50_002)], "new": [turn('b', 2)]}, prices=tier)
        self.assertAlmostEqual(self.summary(under)['rows'][0]['cost'], 0.0005, delta=1e-9)
        cross = self.tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}], {"old": [turn('a', 110_000)], "new": [turn('b', 90_000)]}, prices=tier)
        self.assertAlmostEqual(self.summary(cross)['rows'][0]['cost'], 0.0055 - 0.0009, delta=1e-9, msg='both full requests priced at their own tier')

    def test_fast_mode_turn_not_priced(self):
        fast = turn('b', 90_000); fast['message']['usage']['speed'] = 'fast'
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}], {"old": [turn('a', 110_000)], "new": [fast]}, prices=CR_M1)
        self.assertIsNone(self.summary(r)['rows'][0]['cost'])

    def test_overhead_and_net(self):
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old", "chars": 9000, "hw_chars": 4000}],
                      {"old": [turn('a', 100_000)], "new": [rebuilt('b', 40_000)]}, prices=CR_M1)
        s = self.summary(r, FULL_M1)
        over = 40_000 * (1.25 - 0.1) / 1e6 + 1000 * 5 / 1e6         # cache rebuild + handover write (4000 chars / 4)
        self.assertAlmostEqual(s['rows'][0]['over'], over, places=12)
        self.assertAlmostEqual(s['net'], s['rows'][0]['cost'] - over, places=12)
        self.assertEqual(s['net_txt'], f"{s['net']:,.2f} USD")

    def test_overhead_over_threshold_uses_over_tier(self):
        full = {"h": {"input": 1, "cache_write_5m": 1.25, "cache_write_1h": 2, "cache_read": 0.1, "output": 5, "over_tokens": 100_000,
                      "over": {"input": 2, "cache_write_5m": 2.5, "cache_write_1h": 4, "cache_read": 0.5, "output": 10}}}
        first = rebuilt('b', 100_000, model='h'); first['message']['usage']['input_tokens'] = 50_000
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old", "chars": 9000, "hw_chars": 4000}],
                      {"old": [turn('a', 300_000, model='h')], "new": [first]}, prices={"currency": "USD", "cache_read_per_mtok": {"h": 0.1}})
        self.assertAlmostEqual(self.summary(r, full)['rows'][0]['over'], 100_000 * (2.5 - 0.5) / 1e6 + 1000 * 10 / 1e6, places=12)

    def test_auto_extracted_handover_has_no_writing_cost(self):
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old", "chars": 9000, "src": ["tail-only", "jobs"]}],
                      {"old": [turn('a', 100_000)], "new": [rebuilt('b', 40_000)]}, prices=CR_M1)
        self.assertAlmostEqual(self.summary(r, FULL_M1)['rows'][0]['over'], 40_000 * (1.25 - 0.1) / 1e6, places=12)

    def test_writer_model_without_price_leaves_overhead_unknown(self):
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old", "hw_chars": 4000}],
                      {"old": [turn('a', 100_000, model='unpriced')], "new": [rebuilt('b', 40_000)]}, prices=CR_M1)
        s = self.summary(r, FULL_M1)
        self.assertIsNone(s['rows'][0]['over'], 'no borrowed price')
        self.assertIsNone(s['net'])

    def test_zero_saving_clear_still_adds_its_overhead(self):
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old", "hw_chars": 0},
                       {"event": "load_ok", "pid": 1, "sid": "n2", "prev": "o2", "hw_chars": 0}],
                      {"old": [turn('a', 100_000)], "new": [rebuilt('b', 40_000)], "o2": [turn('c', 10_000)], "n2": [rebuilt('bb', 40_000)]},
                      prices=CR_M1)
        s = self.summary(r, FULL_M1)
        self.assertEqual(s['rows'][1]['saved'], 0)
        self.assertAlmostEqual(s['net'], sum(x['cost'] for x in s['rows']) - sum(x['over'] for x in s['rows']), places=12)

    def test_message_cost(self):
        u = {"input_tokens": 2, "cache_creation_input_tokens": 13375, "cache_read_input_tokens": 29199, "output_tokens": 237,
             "cache_creation": {"ephemeral_1h_input_tokens": 13375, "ephemeral_5m_input_tokens": 0}}
        self.assertAlmostEqual(ts.message_cost(u, "m", R), 0.1175878, places=9, msg='1h cache write')
        self.assertAlmostEqual(ts.message_cost({"cache_creation_input_tokens": 1_000_000}, "m", R), 5, places=9, msg='no breakdown: 5m write')
        self.assertAlmostEqual(ts.message_cost({"cache_read_input_tokens": 200_000}, "h", R), 0.01, places=9, msg='over tier')
        self.assertIsNone(ts.message_cost(dict(u, speed="fast"), "m", R))
        self.assertIsNone(ts.message_cost(u, "x", R))

    # ---- spend and tokens per day ----
    def test_sessions_per_day(self):
        p = f'{self.tmp}/r/projects/p'
        write(f'{p}/s1.jsonl', msg('a', iso(TODAY)) + msg('a', iso(TODAY)))
        write(f'{p}/s1/subagents/x.jsonl', msg('b', iso(TODAY)))
        write(f'{p}/s2.jsonl', msg('c', iso(TODAY - DAY)))
        write(f'{p}/s3.jsonl', msg('d', iso(TODAY - 30 * DAY)))
        write(f'{p}/s4.jsonl', msg('e', iso(TODAY), ep='sdk-cli'))                                    # automated run
        write(f'{p}/s5.jsonl', json.dumps({"type": "assistant", "timestamp": iso(TODAY),
                                           "message": {"id": "f", "model": "m", "usage": {"output_tokens": 1}}}) + "\n")   # no entrypoint
        series, _ = ts.session_costs(f'{self.tmp}/r', R, days=7, today=TODAY)
        self.assertEqual(len(series), 7)
        self.assertEqual(series[-1][0], TODAY, 'oldest first')
        self.assertAlmostEqual(series[-1][1], 40.0, places=9, msg='main + subagent, duplicate id once, sdk/unmarked left out')
        self.assertEqual(series[-1][2:4], (1, 2))
        self.assertEqual(series[-1][4], 2_000_000, 'tokens per day counted')
        self.assertAlmostEqual(series[-2][1], 20.0, places=9)
        self.assertEqual(sum(x[2] for x in series), 2, '30-day-old session left out')
        os.symlink(p, f'{self.tmp}/r/projects/alias')
        again, _ = ts.session_costs(f'{self.tmp}/r', R, days=7, today=TODAY)
        self.assertEqual([x[1:] for x in again], [x[1:] for x in series], 'symlinked project dir counted once')

    def test_spend_on_request_day_and_clear_linked_sessions_are_one_chain(self):
        root = f'{self.tmp}/r'
        write(f'{root}/projects/p/c1.jsonl', msg('g', iso(TODAY - DAY)) + msg('h', iso(TODAY)))
        write(f'{root}/projects/p/c2.jsonl', msg('i', iso(TODAY)))
        write(f'{root}/hooks/state/handover.log', json.dumps({"event": "load_ok", "pid": 1, "sid": "c2", "prev": "c1"}) + '\n')
        s, _ = ts.session_costs(root, R, days=7, today=TODAY)
        self.assertAlmostEqual(s[-2][1], 20, places=9)
        self.assertAlmostEqual(s[-1][1], 40, places=9)
        self.assertEqual(s[-1][2], 1)

    def test_revised_usage_last_record_wins(self):
        write(f'{self.tmp}/r/projects/p/s.jsonl', msg('q', iso(TODAY), out=10) + msg('q', iso(TODAY)))
        s, _ = ts.session_costs(f'{self.tmp}/r', R, days=7, today=TODAY)
        self.assertAlmostEqual(s[-1][1], 20.0, places=9)

    def test_message_copied_into_a_second_session_priced_once(self):
        write(f'{self.tmp}/r/projects/p/s1.jsonl', msg('dup', iso(TODAY)))
        write(f'{self.tmp}/r/projects/p/s2.jsonl', msg('dup', iso(TODAY)) + msg('own', iso(TODAY)))
        s, _ = ts.session_costs(f'{self.tmp}/r', R, days=7, today=TODAY)
        self.assertAlmostEqual(s[-1][1], 40.0, places=9)
        self.assertEqual(s[-1][3], 2)

    def test_old_parent_does_not_hide_a_subagent_that_worked_today(self):
        p = f'{self.tmp}/r/projects/p'
        write(f'{p}/old.jsonl', msg('o1', iso(TODAY - 40 * DAY))); os.utime(f'{p}/old.jsonl', (0, 0))
        write(f'{p}/old/subagents/a.jsonl', msg('o2', iso(TODAY)))
        s, _ = ts.session_costs(f'{self.tmp}/r', R, days=7, today=TODAY)
        self.assertAlmostEqual(s[-1][1], 20.0, places=9)

    # ---- automatic typing outcomes ----
    def test_auto_outcomes_grouped_old_ones_left_out(self):
        now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        r = self.tree([{'ts': now, **e} for e in [
            {"event": "auto_clear_typed"}, {"event": "auto_continue_typed"},
            {"event": "auto_clear_gave_up", "why": "a new turn started after Claude stopped"},
            {"event": "auto_continue_gave_up", "why": "claude exited"}]] + [{"event": "auto_clear_typed", "ts": "2020-01-01 00:00:00"}])
        self.assertEqual(sorted(ts.auto_outcomes(r)), sorted([
            ('/clear typed', 1, 'ok'), ('continue typed', 1, 'ok'),
            ('/clear stood down: new turn started', 1, 'stood'), ('continue stood down: claude exited', 1, 'stood')]))

    # ---- logs from before the first release (compatibility only) ----
    def test_prerelease_log_events(self):
        now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "w1"}, {"event": "rewake_ok", "sid": "w1"},
                       {"event": "load_ok", "pid": 1, "sid": "w2"}, {"event": "rewake_ok", "sid": "w2"}, {"event": "wake_confirmed", "sid": "w2"},
                       {"event": "load_ok", "pid": 1, "sid": "w3"}, {"event": "rewake_emitted", "sid": "w3"},
                       {"event": "inject_wake_lost", "sid": "w3"}, {"event": "inject_ok", "sid": "w3"},
                       {"event": "auto_clear_gave_up", "ts": now, "why": "keyboard or mouse used since the last prompt"}])
        self.assertEqual([x['how'] for x in ts.collect(r)], ['not delivered', 'auto (continue typed)', 'first prompt'],
                         'an unconfirmed wake is not a delivery; a confirmed one is automatic; a lost wake rescued once')
        self.assertIn(('/clear stood down: you were typing or using the mouse', 1, 'stood'), ts.auto_outcomes(r))
        self.assertEqual(ts.prerelease({"event": "load_ok", "sid": "x"}), [{"event": "load_ok", "sid": "x"}])

    # ---- the page ----
    def test_page_end_to_end(self):
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old", "chars": 500, "ts": "t1"}, {"event": "inject_ok", "sid": "new"}],
                      {"old": [turn('a', 100000)], "new": [turn('c', 30000), turn('d', 40000)]})
        before = {p: os.path.getmtime(p) for p in [f'{r}/hooks/state/handover.log', f'{r}/projects/p/old.jsonl']}
        out = subprocess.run([sys.executable, SCRIPT, '--root', r], capture_output=True, text=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        with open(f'{r}/hooks/state/tagteam-savings.html') as f: page = f.read()
        for text in ('130k', 'Page', 'Plan usage avoided', 'Tokens per day', '<svg', 'Rerun the command to refresh.'):
            self.assertIn(text, page)
        self.assertNotIn('taskbar', page)
        self.assertTrue(all(os.path.getmtime(p) == t for p, t in before.items()), 'inputs untouched')
        self.assertIn('Reload the page to refresh.', ts.build(r, refresh='Reload the page to refresh.'))

    def test_report_file_private_via_unique_temp(self):
        r = self.tree([{"event": "load_ok", "pid": 1, "sid": "new", "prev": "old"}], {"old": [turn('a', 100_000)], "new": [turn('b', 1000)]})
        outd = tempfile.mkdtemp(dir=self.tmp); out = f'{outd}/r.html'
        subprocess.run([sys.executable, SCRIPT, '--root', r, '--out', out], check=True, capture_output=True)
        self.assertEqual(os.stat(out).st_mode & 0o777, 0o600)
        self.assertEqual(os.listdir(outd), ['r.html'])


if __name__ == '__main__':
    r = unittest.main(exit=False, verbosity=2).result
    print(f'{r.testsRun - len(r.failures) - len(r.errors)} / {r.testsRun} passed')
    sys.exit(0 if r.wasSuccessful() else 1)
