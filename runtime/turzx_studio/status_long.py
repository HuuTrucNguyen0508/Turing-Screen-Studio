"""Running status-long jobs, read from the reports their agents write.

The status-long skill keeps one report per job in
`$XDG_CACHE_HOME/status-long/<name>/report.json`, and a watcher may add
`probe.json` with a live count for the active step. This reads both files and
nothing else: no HTTP and no process checks. A job shows while it is unfinished,
not stopped, and touched within the last two hours, the same rule the skill uses
to keep its panel server up.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import threading
import time
from typing import Callable

CACHE_SECONDS = 5
IDLE_SECONDS = 2 * 3600
MAX_JOBS = 2
MAX_DIRS = 64
MAX_BYTES = 64 * 1024
MAX_STEPS = 64


def default_root() -> Path:
    return Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'status-long'


def _read(path: Path):
    try:
        with path.open('rb') as handle:
            data = handle.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            return None
        return json.loads(data)
    except (OSError, ValueError, RecursionError):
        return None


def _number(value, low, high, default):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        return default
    return float(value)


def _text(value, maximum):
    return ' '.join(value.split())[:maximum] if isinstance(value, str) else ''


def percent(steps, probe=None) -> float:
    """The chat card's percent: step weights, with the active step's progress
    taken from a matching watcher count when there is one."""
    probe = probe if isinstance(probe, dict) else {}
    total = done = 0.0
    for step in steps:
        weight = _number(step.get('weight'), .01, 1000, 1.0)
        state = step.get('state')
        if state == 'done':
            fraction = 1.0
        elif state == 'active':
            fraction = _number(step.get('progress'), 0, 1, 0.0)
            count, whole = probe.get('count'), probe.get('total')
            if probe.get('step') == step.get('label') and _number(whole, 1e-9, math.inf, None):
                fraction = min(max(_number(count, 0, math.inf, 0.0) / whole, 0.0), 1.0)
        else:
            fraction = 0.0
        total += weight
        done += weight * fraction
    return 100 * done / total if total else 0.0


def job(directory: Path, now: float) -> dict | None:
    state = _read(directory / 'report.json')
    if not isinstance(state, dict) or state.get('finishedAt') or state.get('closed'):
        return None
    report = state.get('report')
    steps = report.get('steps') if isinstance(report, dict) else None
    if not isinstance(steps, list) or not steps or len(steps) > MAX_STEPS or not all(isinstance(s, dict) for s in steps):
        return None
    probe = _read(directory / 'probe.json')
    probe = probe if isinstance(probe, dict) else {}
    touched = max(_number(state.get('updatedAt'), 0, math.inf, 0.0), _number(probe.get('at'), 0, math.inf, 0.0))
    if now - touched > IDLE_SECONDS:
        return None
    # A blocked step outranks an earlier active one, as in the status summary.
    current = (next((s for s in steps if s.get('state') == 'blocked'), None)
               or next((s for s in steps if s.get('state') == 'active'), None))
    label = _text(current.get('label'), 100) if current else ''
    return {
        'label': label or _text(report.get('goal'), 100) or directory.name,
        'owner': _text(current.get('owner'), 24) if current else '',
        'blocked': bool(current) and current.get('state') == 'blocked',
        # Rounded like the chat card, so 0.57 progress reads 57% on both.
        'percent': min(100, math.floor(percent(steps, probe) + .5)),
        'touched': touched,
    }


class StatusLongJobs:
    def __init__(self, root: Path | None = None, clock: Callable[[], float] = time.time):
        self.root = root
        self.clock = clock
        self.lock = threading.Lock()
        self.cached: tuple[float, list[dict]] | None = None

    def snapshot(self) -> list[dict]:
        with self.lock:
            now = self.clock()
            if self.cached and now - self.cached[0] < CACHE_SECONDS:
                return [dict(row) for row in self.cached[1]]
            root = self.root or default_root()
            jobs = []
            # Finished jobs keep their folders, so read the most recently touched ones first.
            touched = []
            try:
                entries = list(root.iterdir())
            except OSError:
                entries = []
            for path in entries:
                try:
                    if path.is_dir():
                        touched.append((path.stat().st_mtime, path))
                except OSError:
                    continue
            directories = [path for _, path in sorted(touched, key=lambda item: item[0], reverse=True)[:MAX_DIRS]]
            for directory in directories:
                row = job(directory, now)
                if row:
                    jobs.append(row)
            jobs.sort(key=lambda row: row['touched'], reverse=True)
            rows = [{key: row[key] for key in ('label', 'owner', 'blocked', 'percent')} for row in jobs[:MAX_JOBS]]
            self.cached = (now, rows)
            return [dict(row) for row in rows]
