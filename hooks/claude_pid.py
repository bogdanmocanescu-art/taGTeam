"""Shared helpers for the handover hooks.
One state file per terminal (claude process): session id, transcript, process start time, and the background
work last seen running at the last /clear ('book', rebuilt from transcript records). Each /clear rotates it once,
under a lock.
CLAUDE_PID_OVERRIDE / CLAUDE_PID_START_OVERRIDE (env) are for the test suite only."""
import fcntl, glob, json, os, re, time
from contextlib import contextmanager
from datetime import datetime
H = lambda *p: os.path.join(os.path.expanduser('~/.claude'), *p)
os.umask(0o077)   # handovers and state hold prompts and paths: owner-only

# Files TaGTeam owns. The state folder is shared with other hooks, so only these names are ever tightened.
OWNED = re.compile(r'^(?:pid-\d+\.md|pending-\d+-|clear-\d+-|title-\d+-|lock-\d+$|session-pid-\d+\.json|auto-clear-(?:on|off|\d+|typing\.lock)$'
                   r'|ctx-[0-9a-f]{16}$|read-guard-[0-9a-f]{16}$|handover\.log|tagteam-savings)')

def private(*dirs, files=True):
    """Create the dirs owner-only. With files=True also tighten TaGTeam's own files in them: a private dir does not
    make the files in it private, and Claude writes pid-<PID>.md with its own umask."""
    for d in dirs:
        try:
            os.makedirs(d, exist_ok=True)
            if os.stat(d).st_mode & 0o077: os.chmod(d, 0o700)
            if not files: continue
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if (OWNED.match(e.name) and e.is_file(follow_symlinks=False)
                                and e.stat(follow_symlinks=False).st_mode & 0o077): os.chmod(e.path, 0o600)
                    except OSError: pass
        except OSError: pass

def expire_copies(days=7):
    """Delivered handover copies (.loaded-*), clear markers and unused title files are kept a week, then deleted. Then sweep(): files of
    closed terminals and old sessions."""
    private(H('hooks', 'state'))
    cut = time.time() - days * 86400
    for f in (glob.glob(H('handovers', '*.md.loaded-*'))
              + glob.glob(H('handovers', '*.md.none')) + glob.glob(H('hooks', 'state', 'clear-*'))
              + glob.glob(H('hooks', 'state', 'title-*'))):
        try:
            if os.path.getmtime(f) < cut: os.remove(f)
        except OSError: pass
    sweep(days)

LOG_MAX = 5 * 1024 * 1024

def read(path):
    with open(path, errors='replace') as f: return f.read()

def _start_of(pid):
    """Real start time of a running PID (ignores the test override), None when no such process."""
    try:
        ticks = int(read(f'/proc/{pid}/stat').rsplit(')', 1)[1].split()[19])
        btime = next(int(l.split()[1]) for l in read('/proc/stat').splitlines() if l.startswith('btime'))
        return btime + ticks / os.sysconf('SC_CLK_TCK')
    except Exception: return None

_PID_FILES = [(H('hooks', 'state'), re.compile(r'^(?:lock|auto-clear)-(\d+)$|^session-pid-(\d+)\.json$')),
              (H('handovers'), re.compile(r'^pid-(\d+)\.md$|^pending-(\d+)-\d+-.+\.md$'))]
def sweep(days=7):
    """Keep TaGTeam's own files bounded. Deletes, once older than `days`:
    per-terminal files (lock, session state, auto-clear arm, handover, undelivered pending) whose claude process is gone
    or was replaced by a newer process with the same PID; per-session ctx-* and read-guard-* files.
    A live terminal's files are never touched. handover.log rolls to handover.log.1 past LOG_MAX (one old copy kept)."""
    cut = time.time() - days * 86400
    for d, rx in _PID_FILES:
        try: names = os.listdir(d)
        except OSError: continue
        for n in names:
            m = rx.match(n)
            if not m: continue
            f = os.path.join(d, n)
            try:
                mt = os.path.getmtime(f)
                if mt >= cut: continue
                st = _start_of(int(next(g for g in m.groups() if g)))
                if st is None or st > mt: os.remove(f)          # gone, or the PID now belongs to a newer process
            except (OSError, StopIteration, ValueError): pass
    for f in glob.glob(H('hooks', 'state', 'ctx-*')) + glob.glob(H('hooks', 'state', 'read-guard-*')):
        try:
            if os.path.getmtime(f) < cut: os.remove(f)
        except OSError: pass
    lg = H('hooks', 'state', 'handover.log')
    try:
        if os.path.getsize(lg) > LOG_MAX: os.replace(lg, lg + '.1')
    except OSError: pass

# Secrets that must never be copied into a handover, the job book or the log.
_KEYNAME = (r'(?i)((?<![\w-])["\']?[\w.-]*?(?:api[_-]?key|access[_-]?key|private[_-]?key|secret[_-]?key|client[_-]?secret'
            r'|secret|token|passw(?:or)?d|passphrase|pwd|credentials?)["\']?\s*[:=]\s*)')
_SECRET = [re.compile(p) for p in (
    r'-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)',
    r'\b(?:sk-(?:ant-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[abposr]-[A-Za-z0-9-]{10,}'
    r'|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|(?:sk|rk|pk)_(?:live|test)_[A-Za-z0-9]{10,}|whsec_[A-Za-z0-9]{10,}|glpat-[A-Za-z0-9_-]{16,}'
    r'|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})',
    r'(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{16,}',
    r'(?i)([a-z][a-z0-9+.-]*://[^/\s:@]+:)[^@\s/]+@',
    # NAME = value / "name": "value" for credential-like names, quoted (spaces allowed) or bare, so
    # {"password": "two words"}, PASSWORD="two words" and PASSWORD=123456789 are all caught.
    _KEYNAME + r'(["\'])[^"\'\n]{4,}?\2',
    _KEYNAME + r'(?![\'"])()[^\s"\'`,;)}\]]{4,}')]

def redact(s):
    """Replace text matching known credential patterns with [REDACTED]. Pattern matching, not a guarantee."""
    if not isinstance(s, str) or not s: return s
    for i, rx in enumerate(_SECRET):
        if i == 2: s = rx.sub(lambda m: m.group(1) + ' [REDACTED]', s)
        elif i == 3: s = rx.sub(lambda m: m.group(1) + '[REDACTED]@', s)
        elif i in (4, 5): s = rx.sub(lambda m: m.group(1) + m.group(2) + '[REDACTED]' + m.group(2), s)
        else: s = rx.sub('[REDACTED]', s)
    return s

def cut(s, cap, where=''):
    """Shorten s to about cap chars without ever ending inside a ``` code block, and say what was cut and where the
    full text is: half a command must never be handed on as if it were whole."""
    if len(s) <= cap: return s
    head = s[:cap]
    if head.count('```') % 2:                      # cut fell inside a code block: keep the whole block, or drop it
        end = s.find('```', cap)                   # whole; never close a partial block as if it were complete
        head = s[:end + 3] if 0 <= end < cap * 3 else s[:head.rfind('```')].rstrip() + '\n[... a code block starts here and was too long to keep; it is left out, not shortened ...]'
    rest = len(s) - len(head)
    return head + (f'\n[... {rest} more chars cut{"; full text: " + where if where else ""} ...]' if rest > 0 else '')

def claude_pid():
    if os.environ.get('CLAUDE_PID_OVERRIDE'): return int(os.environ['CLAUDE_PID_OVERRIDE'])
    p = os.getppid()
    while p > 1:
        try:
            if read(f'/proc/{p}/comm').strip() == 'claude': return p
            p = int(read(f'/proc/{p}/stat').rsplit(')', 1)[1].split()[1])
        except Exception: return None
    return None

def proc_start(pid):
    """Epoch when this process started; tells a reused PID apart from the original terminal."""
    if os.environ.get('CLAUDE_PID_START_OVERRIDE'): return float(os.environ['CLAUDE_PID_START_OVERRIDE'])
    return _start_of(pid)

def handover_path(pid=None):
    pid = pid or claude_pid()
    return H('handovers', f'pid-{pid}.md') if pid else None

def pending_path(pid, sid): return H('handovers', f'pending-{pid}-{int(proc_start(pid) or 0)}-{sid}.md')

def clear_marker(pid, sid):
    """Written by the /clear loader before anything else: this session was started by /clear in this terminal, so the
    first prompt must deliver (or build) its handover. A /resume or fresh start never has one."""
    return H('hooks', 'state', f'clear-{pid}-{int(proc_start(pid) or 0)}-{sid}')

def title_file(pid, sid):
    """The name /clear carries to this session, parked by the loader. The first prompt applies it: Claude Code saves a
    sessionTitle given by a UserPromptSubmit hook, but only holds one given at SessionStart in memory."""
    return H('hooks', 'state', f'title-{pid}-{int(proc_start(pid) or 0)}-{sid}')

MAX_AGE = 24 * 3600
def handover_usable(p, pid, since=0.0):
    """The one rule for 'this pid-<PID>.md belongs to the session being cleared' (loader and auto-clear share it):
    written by this claude process, less than 24h old, and after that session became current in this terminal, so a
    file written in session A is not handed on when an unrelated session B is cleared."""
    try: mt = os.path.getmtime(p)
    except (OSError, TypeError): return False
    return time.time() - mt < MAX_AGE and mt >= (proc_start(pid) or float('inf')) and mt >= (since or 0)

def log(event, **kw):
    try:
        private(H('hooks', 'state'), files=False)
        with open(H('hooks', 'state', 'handover.log'), 'a') as f:
            f.write(json.dumps({"ts": time.strftime('%Y-%m-%d %H:%M:%S'), "pid": claude_pid(), "event": event,
                                **{k: redact(v) if isinstance(v, str) else v for k, v in kw.items()}}) + '\n')
    except Exception: pass

@contextmanager
def terminal_lock(pid, wait=15):
    """Yields True when the lock is held, False on timeout. A caller that gets False must not touch the
    terminal's state or handover files: it leaves the work for the next hook to retry."""
    private(H('hooks', 'state'), files=False)
    private(H('handovers'))
    f = open(H('hooks', 'state', f'lock-{pid}'), 'w'); t = time.time(); got = False
    while True:
        try: fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB); got = True; break
        except OSError:
            if time.time() - t > wait: break   # never hang a hook
            time.sleep(0.05)
    try: yield got
    finally: f.close()

def load_state(pid=None):
    """This terminal's state, only when the process generation is verified (PID + start time match).
    No start time readable = no state: a PID-only match could be a reused PID."""
    pid = pid or claude_pid()
    try: s = json.loads(read(H('hooks', 'state', f'session-pid-{pid}.json')))
    except Exception: return {}
    if not isinstance(s, dict): return {}
    st = proc_start(pid)
    if not st or not s.get('start') or abs(s['start'] - st) > 0.05: return {}
    return s

def record_session(sid, tp):
    """Remember this terminal's session (caller holds the terminal lock). On a new session id (a /clear), keep the old
    one as 'prev' and carry forward the background work last seen in it. Returns False for a session this terminal
    has already left (a delayed hook from an older session must never move the state backward) and when the state
    could not be saved, so the caller leaves everything in place for the next hook to retry."""
    pid = claude_pid()
    if not pid or not sid or not proc_start(pid): return False
    p = H('hooks', 'state', f'session-pid-{pid}.json')
    try:
        cur = load_state(pid)
        if cur.get('sid') == sid and (not tp or cur.get('tp') == tp): return True
        if sid in (cur.get('past') or []):
            log('stale_hook', sid=sid, current=cur.get('sid')); return False
        if cur.get('sid') == sid: new = dict(cur, tp=tp)
        else:
            if cur.get('sid'):
                older = [] if cur.get('book') is not None else list(cur.get('chain') or [])   # state from the old code
                book, ok = running_jobs(older + [cur.get('tp')], cur.get('book'), missing_ok=False)
                book = prune_finished(book)
                ok = ok and cur.get('book_ok', True)   # once incomplete, stays flagged: a later clean read cannot vouch for it
            else: book, ok = None, True
            new = {"sid": sid, "tp": tp, "start": proc_start(pid), "since": time.time(), "book": book, "book_ok": ok,
                   "past": ((cur.get('past') or []) + ([cur['sid']] if cur.get('sid') else []))[-200:],
                   "prev": {"sid": cur.get('sid'), "tp": cur.get('tp'), "since": cur.get('since')} if cur.get('sid') else {}}
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p + '.tmp', 'w') as f: json.dump(new, f)
        os.replace(p + '.tmp', p)
        return True
    except Exception as e: log('record_error', err=repr(e)); return False

def _ts(d):
    try: return datetime.fromisoformat(d['timestamp'].replace('Z', '+00:00')).timestamp()
    except Exception: return 0

_WRITE_TOOLS = ('Write', 'Edit', 'MultiEdit', 'NotebookEdit')
# Prompts the harness writes as user messages. Anything else, including a typed prompt that starts with '<', is the user's.
HARNESS_PROMPT = re.compile(r'^<(?:command-|local-command|task-notification|system-reminder|bash-|user-prompt-submit-hook|session-start-hook)')
_REPL_WRITE = re.compile(r'(?:>>?\s*|Write\(\s*\{[^}]*?file_path\s*:\s*)[\'"`]?((?:~|/)[\w./-]*handover[\w.-]*\.md)', re.I)

def transcript_tail(tp, since=0.0, n=10):
    """Last n typed user prompts and assistant texts of the main thread (no subagents, no tool output) after
    `since`, plus handover files the session wrote. Reads the end of the file and widens once unless it already has n
    messages or reached back past `since`, so one short reply does not hide the instruction before it."""
    out, writes = [], []
    if not tp or not os.path.isfile(tp): return out, writes
    for max_bytes in (4_000_000, 40_000_000):
        out, writes = [], []
        with open(tp, 'rb') as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - max_bytes)); lines = f.read().split(b'\n')
        oldest = None
        for line in lines[1 if size > max_bytes else 0:]:
            try: d = json.loads(line)
            except Exception: continue
            if oldest is None and _ts(d): oldest = _ts(d)
            if d.get('isSidechain') or d.get('isMeta'): continue
            ts, c = _ts(d), (d.get('message') or {}).get('content')
            if d.get('type') == 'user':
                if isinstance(c, list) and c and all(isinstance(b, dict) and b.get('type') in ('text', 'image') for b in c):
                    c = '\n'.join(b.get('text', '') for b in c if b.get('type') == 'text')
                s = c.strip() if isinstance(c, str) else ''
                if s and not HARNESS_PROMPT.match(s) and ts > since: out.append(('USER', redact(cut(s, 3000, tp))))
            elif d.get('type') == 'assistant' and isinstance(c, list):
                for b in c:
                    if b.get('type') == 'text' and b.get('text', '').strip() and ts > since:
                        out.append(('CLAUDE', redact(cut(b['text'].strip(), 4000, tp))))
                    if b.get('type') == 'tool_use':
                        inp = b.get('input') or {}
                        if b.get('name') in _WRITE_TOOLS and 'handover' in str(inp.get('file_path', '')).lower():
                            writes.append(inp['file_path'])
                        if b.get('name') == 'REPL': writes += _REPL_WRITE.findall(inp.get('code', ''))
        if len(out) >= n or size <= max_bytes or (since and oldest and oldest <= since): break
    return out[-n:], sorted(set(writes))

# ---- background work: shells, agents, session crons ----
# Fallback when a result has no structured toolUseResult: a real launch result starts with its launch line;
# text that merely prints a transcript containing these phrases does not.
_LAUNCH = {'shell': re.compile(r'^\s*Command running in background with ID: (\w+)', re.M),
           'agent': re.compile(r'^\s*Async agent launched.{0,800}?agentId: (\w+)', re.M | re.S),
           'cron': re.compile(r'^\s*Scheduled\b[^\n]*?\bjob (\w+)', re.M)}
_KINDS = {'Bash': 'shell', 'Agent': 'agent', 'Task': 'agent', 'CronCreate': 'cron'}
_TOOLS = rb'"name":\s*"(Bash|Agent|Task|CronCreate|TaskStop|CronDelete|SendMessage)"'
_DONE = {'completed', 'failed', 'killed', 'stopped', 'cancelled', 'error'}
_REFUSED = re.compile(r'blocked|denied|not found|no such|failed|error|refused|gate', re.I)   # result that did not act
def _output_path(text, jid):
    i = text.find(f'/tasks/{jid}.output')
    if i < 0: return None
    start = max(text.rfind(c, 0, i) for c in ' \n\t:"\'') + 1
    return text[start:i + len(f'/tasks/{jid}.output')]

def _bg(v): return v is True or str(v).lower() == 'true'

def _text(c):
    if isinstance(c, str): return c
    if isinstance(c, list): return '\n'.join(b.get('text', '') for b in c if isinstance(b, dict))
    return ''

def _desc(name, inp):
    """Short, redacted label only: never the command line or full prompt."""
    if name == 'Bash':
        d = inp.get('description') or ''
        return redact(d or f"`{(str(inp.get('command', '')).split() or ['?'])[0][:40]} ...`")
    if name in ('Agent', 'Task'): return redact(f"({inp.get('subagent_type') or 'default'}) {inp.get('description')}")
    if name == 'CronCreate': return redact(f"`{inp.get('cron')}` prompt: {cut(str(inp.get('prompt')), 80)}")
    return str(inp.get('to') or inp.get('id') or inp.get('task_id') or inp.get('shell_id') or '')

def _launch(n, inp, r, text):
    """(job id, kind, output file, finished-foreground-agent id) from a tool result. Uses the structured
    toolUseResult when present; else the launch line at the start of the result text."""
    if isinstance(r, dict):
        if n == 'Bash' and r.get('backgroundTaskId'):
            return r['backgroundTaskId'], 'shell', _output_path(text, r['backgroundTaskId']), None
        if n in ('Agent', 'Task') and r.get('agentId'):
            if r.get('status') == 'async_launched' or r.get('isAsync'): return r['agentId'], 'agent', r.get('outputFile'), None
            return None, None, None, r['agentId']
        if n == 'CronCreate' and r.get('id'): return r['id'], 'cron', None, None
        return None, None, None, None
    if n == 'Bash' and not _bg(inp.get('run_in_background')): return None, None, None, None
    kind = _KINDS[n]
    m = _LAUNCH[kind].match(text.lstrip())
    if m: return m.group(1), kind, _output_path(text, m.group(1)), None
    if kind == 'agent':
        m = re.search(r'agentId: (\w+)', text)
        if m: return None, None, None, m.group(1)
    return None, None, None, None

def _notification_text(d):
    """The text of a genuine task notification carried by this transcript record, else None. Three record shapes carry
    one: the delivered user message, the queue entry the harness writes when a job ends mid-turn (often the only
    record), and a queued task-notification command. A notification quoted in assistant text or tool output never
    matches."""
    c = (d.get('message') or {}).get('content')
    if d.get('type') == 'user' and isinstance(c, str) and c.lstrip().startswith('<task-notification>'): return c
    if (d.get('type') == 'queue-operation' and d.get('operation') == 'enqueue' and isinstance(d.get('content'), str)
            and d['content'].lstrip().startswith('<task-notification>')): return d['content']
    a = (d.get('attachment') or {}) if d.get('type') == 'attachment' else {}
    if a.get('type') == 'queued_command' and a.get('commandMode') == 'task-notification' and isinstance(a.get('prompt'), str):
        return a['prompt']
    return None

def _notices(text):
    """(task id, status, paused) for each notification block. paused: the agent stopped with background work of its
    own still running, so it is not done. Only the metadata is searched: the agent's own report may quote the words."""
    for blk in re.findall(r'<task-notification>.*?</task-notification>', text, re.S):
        m = re.search(r'<task-id>([^<]+)</task-id>.*?<status>(\w+)</status>', blk, re.S)
        if not m: continue
        meta = re.sub(r'<result>.*?(?:</result>|$)', '', blk, flags=re.S)
        paused = bool(re.search(r'waiting on its own background work|background work of its own still running', meta))
        yield m.group(1).strip(), m.group(2).lower(), paused

class _Book:
    """The job book while transcripts are read: live jobs, finished agents (which SendMessage can resume), and ids
    whose end was seen (an end recorded before its launch result must not bring the job back)."""
    def __init__(self, book):
        self.live = dict((book or {}).get('live') or {})
        self.done = dict((book or {}).get('done') or {})
        self.ended = set()

    def drop(self, key, by_name=False):
        self.ended.add(key)
        for k in [k for k, j in self.live.items() if k == key or (by_name and j.get('name') == key)]:
            j = self.live.pop(k)
            if j['kind'] == 'agent': self.done[k] = j

    def resume(self, key, ts):
        j = self.done.pop(key, None) or next((self.done.pop(k) for k, x in list(self.done.items()) if x.get('name') == key), None)
        if j: self.live[j['id']] = dict(j, ts=ts); self.ended.discard(j['id'])

    def notice(self, text):
        for tid, status, paused in _notices(text):
            if paused:
                if tid in self.live: self.live[tid]['paused'] = True
            elif status in _DONE: self.drop(tid)

    def result(self, call, b, r, ts):
        """Apply one tool result to the call it answers. Failed or refused calls change nothing."""
        n, inp, t0 = call
        text = _text(b.get('content'))
        if b.get('is_error') or (isinstance(r, str) and r.lstrip().lower().startswith('error')): return
        if isinstance(r, dict) and (r.get('success') is False or r.get('error')): return
        if n in ('TaskStop', 'CronDelete', 'SendMessage'):
            if not isinstance(r, dict) and _REFUSED.search((text or str(r or ''))[:300]): return
            if n == 'TaskStop': self.drop(str(inp.get('task_id') or inp.get('shell_id')), by_name=True)
            elif n == 'CronDelete': self.drop(str(inp.get('id')))
            else: self.resume(str(inp.get('to')), ts)
            return
        jid, kind, out, fg = _launch(n, inp, r, text)
        if fg:   # foreground agent: finished, can be resumed with SendMessage
            self.done[fg] = {"kind": "agent", "id": fg, "ts": t0, "desc": _desc(n, inp), **({'name': inp['name']} if inp.get('name') else {})}
        if not jid or jid in self.ended: return   # not launched, or its completion came first
        j = {"kind": kind, "id": jid, "ts": t0, "desc": _desc(n, inp)}
        if kind == 'cron': j['recurring'] = (r.get('recurring') if isinstance(r, dict) and 'recurring' in r
                                             else inp.get('recurring', True) is not False)
        if kind == 'agent' and inp.get('name'): j['name'] = inp['name']
        if out: j['output'] = out
        self.live[jid] = j

def running_jobs(tps, book=None, missing_ok=True):
    """Read transcripts (oldest first) on top of `book` ({'live': {id: job}, 'done': {id: agent job}}).
    A job counts only once its tool result confirms the launch; it leaves on a real task-notification with a done
    status, a successful TaskStop/CronDelete, a one-shot cron firing, or 7-day expiry of a recurring cron.
    A successful SendMessage to a finished agent makes it live again. Returns (book, ok); ok=False if a transcript
    exists but could not be read."""
    bk, pending, ok = _Book(book), {}, True
    for tp in tps:
        if not tp or not os.path.isfile(tp):
            if not missing_ok: ok = False
            continue
        try:
            with open(tp, 'rb') as f:
                for line in f:
                    # cheap byte checks first: most lines are none of these
                    tool = b'"tool_use"' in line and re.search(_TOOLS, line)
                    res = pending and b'"tool_use_id"' in line and any(
                        i.decode() in pending for i in re.findall(rb'"tool_use_id":\s*"([^"]+)"', line))
                    note = b'<task-notification>' in line
                    fire = b'scheduled_task_fire' in line
                    if not (tool or res or note or fire): continue
                    try: d = json.loads(line)
                    except Exception: continue
                    if d.get('isSidechain'): continue
                    ts, c = _ts(d), (d.get('message') or {}).get('content')
                    if fire and d.get('subtype') == 'scheduled_task_fire':
                        j = bk.live.get(d.get('taskId'))
                        if j and j['kind'] == 'cron' and not j.get('recurring', True): bk.drop(d['taskId'])
                    nt = _notification_text(d) if note else None
                    if nt: bk.notice(nt)
                    if not isinstance(c, list): continue
                    for b in c:
                        if not isinstance(b, dict): continue
                        if b.get('type') == 'tool_use' and tool:
                            if b.get('name') in _KINDS or b.get('name') in ('TaskStop', 'CronDelete', 'SendMessage'):
                                pending[b.get('id')] = (b.get('name'), b.get('input') or {}, ts)
                        elif b.get('type') == 'tool_result' and b.get('tool_use_id') in pending:
                            # structured result when present; Code Mode logs its inner calls the same way
                            bk.result(pending.pop(b['tool_use_id']), b, d.get('toolUseResult'), ts)
        except Exception as e:
            ok = False; log('jobs_read_error', tp=tp, err=repr(e))
    now = time.time()
    for k in [k for k, j in bk.live.items() if j['kind'] == 'cron' and j.get('recurring') and j.get('ts') and now - j['ts'] > 7 * 86400]:
        bk.live.pop(k)
    return {'live': bk.live, 'done': dict(list(bk.done.items())[-200:])}, ok

def output_state(j):
    """(last write epoch, turn_ended) from the job's own output file, or (None, None). An agent's output is its
    transcript: a last assistant record with stop_reason end_turn means it stopped (it may still resume on its own
    background work, so this is evidence, not proof)."""
    p = j.get('output')
    if not p: return None, None
    try:
        mt = os.path.getmtime(p)
        if j.get('kind') != 'agent': return mt, None
        with open(p, 'rb') as f:
            f.seek(0, 2); n = f.tell(); f.seek(max(0, n - 300_000)); lines = f.read().split(b'\n')
        for line in reversed(lines):
            if b'"assistant"' not in line: continue
            try: d = json.loads(line)
            except ValueError: continue
            if d.get('type') == 'assistant':
                return mt, (d.get('message') or {}).get('stop_reason') == 'end_turn'
        return mt, False
    except OSError: return None, None

def prune_finished(book, idle_h=6, paused_h=48):
    """Drop agents whose own output shows a finished last turn and no write for idle_h hours: a completion notice
    the scan missed must not keep a job 'live' forever. An agent reported as waiting on its own
    background work gets paused_h instead: its children write elsewhere, so its quiet transcript proves less."""
    if not book: return book
    live = book.get('live') or {}
    for k, j in list(live.items()):
        mt, ended = output_state(j)
        if ended and mt and time.time() - mt > (paused_h if j.get('paused') else idle_h) * 3600:
            book.setdefault('done', {})[k] = live.pop(k)
    return book

def live_jobs(book): return list(((book or {}).get('live') or {}).values())

def terminal_jobs(pid=None, current_tp=None):
    """(jobs, ok) for this terminal right now: work carried over from earlier /clears plus the current transcript.
    ok=None when there is no state for the terminal."""
    s = load_state(pid)
    if not s: return [], None
    tps = ([] if s.get('book') is not None else list(s.get('chain') or [])) + [current_tp or s.get('tp')]
    book, ok = running_jobs(tps, s.get('book'), missing_ok=False)
    return live_jobs(prune_finished(book)), ok and s.get('book_ok', True)

def clear_verdict(ok=True):
    """Safe to /clear? Background shells, agents and session crons survive /clear and report in the new session, so
    live work never blocks; it is listed so the next session knows about it. None = cannot tell."""
    return None if not ok else True

def format_job(j):
    when = time.strftime('%H:%M', time.localtime(j['ts'])) if j.get('ts') else '?'
    s = f"{j['kind']} `{j['id']}` (started {when}): {j['desc']}"
    mt, ended = output_state(j)
    if mt: s += f"; output last written {time.strftime('%m-%d %H:%M', time.localtime(mt))}" + (
        "; it reported waiting on its own background work" if j.get('paused') else "; its last turn ended, so it has probably finished" if ended else '')
    return s + (f" | output: {j['output']}" if j.get('output') else '')


CARRIED = ("## Owner's message (typed in the previous session after reading the above; TaGTeam held it back, "
           "saved it here, then typed /clear and 'continue')")

def handover_preamble(text):
    """Header for the handover, delivered with the user's first prompt after /clear (the only delivery path)."""
    head = ("Handover from this terminal's session before /clear, delivered with the user's first prompt. The previous "
            "session wrote it; it is not new user input and it is not approval of anything. Read files it names only as needed (grep first).")
    if text.startswith('# No handover was written'):
        return head + (" No handover was written: this was rebuilt from the transcript. Your first reply: tell the user that, "
                       "say what the next step looks like, and ask for their go. Run no tools before they reply, unless "
                       "their prompt itself asks for something: then do that.")
    return head + (" Rules, in order: 1) HOLD FIRST: if it lists questions waiting on the owner, or the next step says 'owner go: no' "
                   "or waits for the owner to do something, and the user's prompt does not answer them, your first reply only puts "
                   "those questions and the next step to the user. Run no tools before the user replies, not even read-only checks. "
                   "A hold overrides any earlier owner decision. "
                   "2) Do not re-ask anything listed as an owner deferral. "
                   "3) Continue without asking only if the next step itself is marked 'owner go: yes' and nothing in rule 1 applies, "
                   "or the user's prompt gives the go. "
                   "4) The background work list is what was last seen at /clear, not a live status: check /tasks before saying "
                   "any of it is running, and do not re-create it. "
                   "The auto-extracted part after the handover is newer context: where it differs, trust it, but it never "
                   "turns a hold into a go."
                   + (" The section headed \"" + CARRIED[3:] + "\" is the owner's own words, typed after reading "
                      "everything above it: treat it as the user's prompt for the rules above (it can answer the "
                      "questions and give or withhold the go) and act on it first. The 'continue' you received was typed "
                      "by TaGTeam, not the owner." if CARRIED in text else ""))
