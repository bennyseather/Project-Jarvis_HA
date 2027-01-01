"""Private monitoring for supervised repairs. No transcripts, tool values or authority."""
from collections import deque
from datetime import datetime
import json
import math

from jarvis.companion_store import stamp
from jarvis.development_contract import canonical, sha

SIGNALS = ('slow', 'unsuccessful', 'model_error', 'source_error', 'home_failed')
CHECK_NAMES = ('Three supplies', 'Test result wording', 'Hours and minutes',
               'Numbers in names', 'Long supply list')
LAST_SCAN = 'repair_scan_v1'


class RepairMonitor:
    def __init__(self, workspace):
        self.workspace = workspace
        self.binding = None
        self.recent = deque(maxlen=100)
        self.trigger = False

    def bind(self, binding):
        if self.binding != binding:
            self.binding = binding
            self.recent.clear()
            self.trigger = False

    def _counts(self, now):
        while self.recent and now-self.recent[0][0] >= 86400:
            self.recent.popleft()
        return {key: sum(key in flags for _,flags in self.recent) for key in SIGNALS}

    def record(self, actor, seconds, status, stages, trace=()):
        # Invoked after a scoped foreground request. Do no I/O on the answer path.
        if (not self.binding or not actor or not self.workspace.enabled
                or self.binding['owner'] != sha(actor)
                or self.workspace.config['snapshot'] != self.binding['snapshot']
                or stages.get('probe') or stages.get('review')
                or status in ('cancelled','forbidden') or not math.isfinite(seconds) or seconds < 0):
            return
        flags = {k for k in SIGNALS[2:] if stages.get(k) is True}
        if seconds >= 5:
            flags.add('slow')
        if status in ('error','unavailable','failed','timeout'):
            flags.add('unsuccessful')
        now = self.workspace.owner.clock()
        before = self._counts(now)
        if flags:
            from jarvis.repair_examples import TOOLS
            flags.update(event['tool'] for event in (trace or ()) if isinstance(event,dict)
                         and event.get('tool') in TOOLS)
        self.recent.append((now, flags))
        after = self._counts(now)
        if any(before[k] < 2 <= after[k] for k in SIGNALS):
            self.trigger = True

    def evidence(self):
        from jarvis.repair_examples import TOOLS
        counts=self._counts(self.workspace.owner.clock())
        counts.update({name:sum(name in flags for _,flags in self.recent) for name in TOOLS})
        return {k:v for k,v in counts.items() if v>=2}

    def save_scan(self, samples, reason):
        if not self.binding:
            return
        # Only one receipt, tied to opt-in and build. Never serialize probe strings.
        record = dict(binding=sha(canonical(self.binding)), at=stamp(self.workspace.owner.now()),
                      reason=reason, results=[expected == actual for _,expected,actual in samples])
        db = self.workspace.owner.store.db
        with db:
            db.execute('INSERT OR REPLACE INTO assistant_state VALUES (?,?)',(LAST_SCAN,canonical(record)))
        self.trigger = False

    def last(self, binding):
        row = self.workspace.owner.store.db.execute('SELECT value FROM assistant_state WHERE key=?',
                                                   (LAST_SCAN,)).fetchone()
        if not row:
            return
        try:
            data = json.loads(row[0])
            flags = data['results']
            if (data['binding'] != sha(canonical(binding)) or len(flags)!=len(CHECK_NAMES)
                    or not isinstance(flags,list) or not all(type(v) is bool for v in flags)
                    or data['reason'] not in ('scheduled','recurring')):
                return
            at = datetime.fromisoformat(data['at'])
            if at.tzinfo is None:
                return
            return dict(at=at.isoformat(), reason=data['reason'], passed=sum(flags), total=len(flags),
                        successful=[name for name, ok in zip(CHECK_NAMES,flags) if ok],
                        failed=[name for name, ok in zip(CHECK_NAMES,flags) if not ok])
        except (ValueError,TypeError,KeyError):
            return

    def view(self, actor, binding):
        if not binding or not actor or sha(actor) != binding['owner']:
            return
        counts = self._counts(self.workspace.owner.clock()) if binding == self.binding else {}
        return dict(last=self.last(binding), recurring={k:n for k,n in counts.items() if n>=2},
                    queued=bool(binding==self.binding and self.trigger))
