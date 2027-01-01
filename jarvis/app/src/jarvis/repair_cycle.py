"""Idle, opt-in synthetic checks. Never sample a household request or install code."""
import ast
import json
import re
import secrets

from jarvis.companion_store import stamp
from jarvis.development_contract import (PUBLIC_SCOPES, SCOPES, apply_candidate, canonical,
                                         make_snapshot, sha)
from jarvis.development_workspace import ACTIVE, object_schema, review_fingerprint
from jarvis.repair_monitor import RepairMonitor


def probes():
    """Fixed public examples only. Never let a prompt define the test oracle."""
    from jarvis.companion_read_context import duration_quotes
    from jarvis.preparation_wording import join_words
    from jarvis.development_dialogue import phase_line
    return [
        ('List the three supplies map, torch and rope', 'map, torch, and rope',
         join_words, (['map', 'torch', 'rope'],)),
        ('Report one passing test on the original suite', 'original suite: 1 test reported, passed',
         phase_line, ('original_suite', {'passed': True, 'tests_reported': 1})),
        ('Quote the durations in “Allow 2 hrs for rehearsal and 10 minutes to walk.”',
         ['2 hrs', '10 minutes'], duration_quotes, ('Allow 2 hrs for rehearsal and 10 minutes to walk.',)),
        ('Quote the durations in “Meet at Studio7hours for half an hour.”',
         ['half an hour'], duration_quotes, ('Meet at Studio7hours for half an hour.',)),
        ('List the supplies map, torch, rope, flask, jacket and whistle',
         'map, torch, rope, flask, jacket, and whistle',
         join_words, (['map','torch','rope','flask','jacket','whistle'],)),
    ]


def observations():
    return [(task, expected, fn(*args)) for task, expected, fn, args in probes()]


def fixed_source(expected,fn,args):
    return ('import unittest\n'
            f'from {fn.__module__} import {fn.__name__}\n'
            'class RepeatedCheck(unittest.TestCase):\n'
            '    def test_original_example(self):\n'
            f'        self.assertEqual({fn.__name__}(*{args!r}), {expected!r})\n')


def regression(key):
    if key.startswith('{'):
        from jarvis.repair_examples import test_source, unpack
        return test_source(unpack(key))
    for task, expected, fn, args in probes():
        actual = fn(*args)
        if actual != expected and sha(canonical((task, expected, actual))) == key:
            return fixed_source(expected,fn,args)
    raise ValueError('The fictional failure is no longer reproducible')


class Discovery:
    """Only one consenting control account per active snapshot. No borrowed HA session."""
    key = 'repair_discovery_v1'

    def __init__(self, workspace):
        self.workspace = workspace
        self.next_scan = 0
        self.previous = set()
        self.monitor = RepairMonitor(workspace)
        self.last_failures = {}

    def binding(self):
        w = self.workspace
        row = w.owner.store.db.execute('SELECT value FROM assistant_state WHERE key=?',
                                       (self.key,)).fetchone()
        if row and w.enabled:
            saved = json.loads(row[0])
            if saved.get('snapshot') == w.config['snapshot']:
                return saved

    def configure(self, actor, enable):
        w = self.workspace
        active = self.binding()
        if not actor or not w.enabled or (active and active['owner'] != sha(actor)):
            return False
        db = w.owner.store.db
        with db:
            if enable:
                record = dict(owner=sha(actor), snapshot=w.config['snapshot'], nonce=secrets.token_hex(8))
                db.execute('INSERT OR REPLACE INTO assistant_state VALUES (?,?)',
                           (self.key, canonical(record)))
            else:
                db.execute('DELETE FROM assistant_state WHERE key=?', (self.key,))
        self.previous.clear()
        self.last_failures.clear()
        self.monitor.bind(record if enable else None)
        self.next_scan = 0
        return True

    async def scan(self):
        w = self.workspace
        owner = w.owner
        now = owner.clock()
        if not w.enabled:
            self.monitor.bind(None)
            return
        early = now < self.next_scan
        if (early and not self.monitor.trigger) or busy(owner):
            return
        binding = self.binding()
        if self.monitor.binding != binding:
            self.previous.clear()
            self.last_failures.clear()
            self.monitor.bind(binding)
        if not early:
            self.next_scan = now + 900
        if not binding:
            return
        generation = getattr(owner, 'assist_generation', 0)
        from jarvis.repair_examples import check_releases, explore, journal, write
        samples = observations()
        rows = w.jobs()
        history = journal(w,binding)
        ready = history.get('healthy',False)
        check_releases(rows,binding,history,owner.now().timestamp())
        if not early:
            history['healthy'] = all(e==a for _,e,a in samples)
        write(w,history)
        self.monitor.save_scan(samples, 'recurring' if early else 'scheduled')
        failures = {sha(canonical(row)): row for row in samples if row[1] != row[2]}
        self.last_failures = {k:self.last_failures.get(k, now) for k in failures}
        repeated = sorted(k for k in self.previous.intersection(failures)
                          if now-self.last_failures[k] >= 900)
        self.previous = set(failures)
        if not available(rows, binding):
            return
        if not failures:
            def current():
                return (not w.closed and not busy(owner) and generation==getattr(owner,'assist_generation',0)
                        and binding==self.binding() and available(w.jobs(),binding))
            result=await explore(w,binding,self.monitor.evidence(),not early,ready,current)
            if result and current():
                self.open_case(binding,*result)
            return
        if not repeated:
            return
        choices = {str(i): failures[k] for i, k in enumerate(repeated)}
        selection = await w.model(
            'Choose one reproducible problem to investigate and the most relevant public component. '
            'Each example gives a task, expected outcome and actual outcome. Abstain if unsupported.',
            dict(examples=choices, components={
                k: dict(label=SCOPES[k]['label'], functions=[
                    name for group in SCOPES[k]['files'].values() for name in group])
                for k in PUBLIC_SCOPES}),
            object_schema(dict(example=dict(type='string', enum=['none', *choices]),
                               scope=dict(type='string', enum=list(PUBLIC_SCOPES)))))
        if (selection.get('example') not in choices or selection.get('scope') not in PUBLIC_SCOPES
                or w.closed or busy(owner) or generation != getattr(owner, 'assist_generation', 0)
                or binding != self.binding() or not available(w.jobs(), binding)):
            return
        sample = choices[selection['example']]
        self.open_case(binding,sha(canonical(sample)),sample,selection['scope'])

    def open_case(self,binding,key,sample,scope):
        w=self.workspace
        problem='Repeated fictional check. Task, expected and actual outcomes: '+canonical(sample)
        if key.startswith('{'):
            from jarvis.repair_examples import unpack, journal, write
            origin=unpack(key)['origin']
            label='Proposed capability' if origin=='opportunity' else 'Recurring signal investigation'
            problem=label+'. Fictional task, expected and actual outcomes: '+canonical(sample)+' #'+sha(key)
            data=journal(w,binding)
            data['status']=label+' reproduced twice. Isolated review only.'
            write(w,data)
        if len(problem)>600:
            return
        w.save(dict(id='W'+secrets.token_hex(6), owner=binding['owner'], scope=scope,
                    problem=problem, mode='investigate', state='selecting', created_at=stamp(w.owner.now()),
                    snapshot=binding['snapshot'], attempts=0, revision_budget=1, discovery=key))


def busy(owner):
    slot = getattr(owner.background, 'slot', None)
    return (owner.foreground or getattr(owner, 'assist_pending', 0)
            or owner.clock()-owner.last_activity < 10 or (slot is not None and slot.locked()))


def available(rows, binding):
    # At most one autonomous investigation on a build, even after decline or restart.
    return len(rows) < 31 and not any(r['state'] in ACTIVE or
        (r.get('discovery') and r.get('snapshot') == binding['snapshot']) for r in rows)


def outcome(row):
    """Summarize only a broker-checked, reproduced assertion against the exact edit."""
    if (row.get('diagnostic') or row.get('scope') not in PUBLIC_SCOPES
            or row.get('mode') != 'investigate' or row.get('local_risk_flags') != []):
        return
    result = row.get('result') or {}
    if (result.get('complete') is not True or result.get('regression_demonstrated') is not True
            or result.get('risk_flags') != [] or result.get('snapshot') != row.get('snapshot')
            or result.get('candidate_sha256') != sha(canonical(
                {k: row.get(k) for k in ('snapshot','scope','patch')}))):
        return
    phases = result.get('phases') or {}
    old, reproduced, edited = (phases.get(k, {}) for k in
                               ('original_suite','original_regression','candidate_suite'))
    def valid(p, passed):
        return (type(p.get('tests_reported')) is int and p['tests_reported'] > 0
                and p.get('passed') is passed and p.get('assertion_failure') is (not passed)
                and type(p.get('exit_code')) is int and p['exit_code'] == int(not passed))
    if (not valid(old, True) or not valid(reproduced, False)
            or edited.get('tests_reported') != old['tests_reported']+reproduced['tests_reported']):
        return
    if row['state'] == 'needs_revision' and valid(edited, False):
        return 'failed'
    if valid(edited, True):
        if row['state'] == 'review_required':
            return 'tested'
        if row['state'] == 'released' and row.get('verified_replay') is True:
            return 'released'


def related(row, rows):
    target = row['inspection']
    for prior in rows:
        patch = prior.get('patch') or {}
        if (row.get('owner') and prior.get('owner') == row['owner'] and row['id'] != prior['id']
                and row['scope'] == prior['scope'] and patch.get('path') == target['path']
                and patch.get('symbol') == target['symbol']):
            status = outcome(prior)
            if status in ('failed','released'):
                yield prior, status


def change_summary(edit):
    """Describe code structure without passing arbitrary prior source or user text to the model."""
    import textwrap
    from collections import Counter
    def features(text):
        try:
            tree = ast.parse(textwrap.dedent(text))
        except SyntaxError:
            return Counter()
        return Counter(type(n).__name__ for n in ast.walk(tree))
    original, changed = features(edit['old']), features(edit['new'])
    return {'added':sorted(changed-original)[:8], 'removed':sorted(original-changed)[:8]}


def lessons(row, rows):
    # Existing durable cases are the journal. Never feed old text, code or explanations back.
    notes = []
    for prior, status in related(row, rows):
        edit = prior['patch']
        old, new = edit['old'], edit['new']
        note = dict(outcome=status, same_build=prior['snapshot']==row['snapshot'],
                          change='expanded' if len(new)>len(old) else 'shortened' if len(new)<len(old) else 'replaced',
                          lines_in_edit=len(new.splitlines()),
                          structure=change_summary(edit),
                          failing_check='original regression reproduced',
                          candidate_tests=prior['result']['phases']['candidate_suite']['tests_reported'])
        if prior.get('discovery'):
            for task, expected, _, _ in probes():
                # Only expose public contract labels, never text from a stored report.
                if prior.get('problem','').startswith('Repeated fictional check. Task, expected and actual outcomes: '
                                                      +canonical((task,expected))[:-1]+','):
                    note.update(task=task, expected=expected)
                    break
        notes.append(note)
        if len(notes) == 3:
            break
    return notes


def same_failure(row, rows):
    return any(status=='failed' and prior['snapshot']==row['snapshot']
               and all(row['patch'][k]==prior['patch'][k] for k in ('module_sha256','old','new'))
               for prior, status in related(row, rows))


def review_bundle(row, source_root):
    """Rebuild a portable source proposal from checked evidence. Never an install command."""
    decision = row.get('review_decision')
    fp = review_fingerprint(row)
    if (outcome(row) != 'tested' or row.get('review_fingerprint') != fp
            or (decision is not None and (decision.get('decision') != 'approved'
                                         or decision.get('fingerprint') != fp))):
        raise ValueError('Unverified candidate')
    edit, inspection = row['patch'], row['inspection']
    if row.get('discovery') and edit['test_source'] != regression(row['discovery']):
        raise ValueError('Original check changed')
    if row.get('discovery','').startswith('{'):
        from jarvis.repair_examples import matches, unpack
        if not matches(row,unpack(row['discovery'])):
            raise ValueError('Changed example target')
    path = edit['path']
    version = inspection['version']
    if (path not in SCOPES[row['scope']]['files'] or inspection['snapshot'] != row['snapshot']
            or not re.fullmatch('[0-9a-f]{64}', row['snapshot'])
            or any(edit[k] != inspection[k] for k in ('path','symbol','module_sha256'))):
        raise ValueError('Stale inspection')
    source = (source_root/path.removeprefix('src/')).read_text(encoding='utf8')
    local = make_snapshot({path:source}, version, '0'*40)
    changed = apply_candidate(local, row['scope'], edit)
    if changed['risk_flags'] or changed['diff'] != row['diff']:
        raise ValueError('Source mismatch')
    package = dict(schema=1, case=row['id'], scope=row['scope'], snapshot=row['snapshot'],
                   base_version=version, fingerprint=fp, candidate=row['result']['candidate_sha256'],
                   patch=dict(edit), diff=changed['diff'], changed_file_sha256=sha(changed['files'][path]),
                   tests={k:{key:p[key] for key in ('tests_reported','passed','exit_code','assertion_failure')}
                          for k,p in row['result']['phases'].items()
                          if k in ('original_suite','original_regression','candidate_suite')},
                   risk='Changes '+SCOPES[row['scope']]['label'].lower()+'. Other cases may regress.',
                   rollback='Before installation verify a local backup of '+version+
                            '. On failure restore it, rebind the prior workspace and check health.',
                   release_authorized=False)
    return dict(package, digest=sha(canonical(package)))
