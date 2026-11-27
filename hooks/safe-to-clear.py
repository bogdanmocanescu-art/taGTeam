#!/usr/bin/env python3
"""Is it safe to /clear this terminal's Claude session? For scripts and manual checks.
  safe-to-clear.py [--pid CLAUDE_PID] [--json]
Default PID: the claude process this runs under (works from Claude's Bash tool). From another shell, pass the PID of
that terminal's claude process.
Exit 0 = safe (background shells, agents and crons survive /clear; they are listed for the record),
3 = cannot tell (no state for that PID, or a transcript could not be read).
Jobs are rebuilt from launch and completion records in the transcripts, so a listed job may have ended unseen."""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from claude_pid import claude_pid, terminal_jobs, clear_verdict, format_job
a = sys.argv[1:]
pid = int(a[a.index('--pid') + 1]) if '--pid' in a else claude_pid()
jobs, ok = terminal_jobs(pid) if pid else ([], None)
safe = clear_verdict(ok)
code = 3 if safe is None else 0
if '--json' in a:
    print(json.dumps({"pid": pid, "safe": safe, "jobs": jobs}))
else:
    print({0: 'SAFE to /clear (jobs below survive it)',
           3: 'CANNOT TELL: no session state for this PID, or a transcript could not be read'}[code]
          + f' (claude PID {pid}, {len(jobs)} job(s) last seen running)')
    for j in jobs: print('  ' + format_job(j))
sys.exit(code)
