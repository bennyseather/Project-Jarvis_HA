"""Supervised diagnostics. Run only fixed, side-effect-free examples on installed code."""
import asyncio
import ast
import inspect
import json
import re
import sys
import textwrap
from pathlib import Path

from jarvis.development_contract import PUBLIC_SCOPES, SCOPES, apply_candidate, canonical, make_snapshot, sha
from jarvis.development_workspace import DevelopmentWorkspace, review_fingerprint, response
from jarvis.calendar_context import current_calendar_access
from jarvis.repair_cycle import Discovery, lessons, same_failure, review_bundle


def _examples():
    from jarvis.assistant_priorities import fallback, preparation_groups
    from jarvis.companion_read_context import duration_quotes, preparation_goals
    from jarvis.preparation_wording import usual_preparation, join_words
    gear = ['map', 'helmet', 'towel', 'badge']
    days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday']
    items = [dict(id=day, title=day, person='sam', name='Sam', gaps=[],
                  checklist=[dict(text=item, kind='equipment', ready=False)],
                  followthrough=dict(day_label=day, reported_ready=[], remaining=[item],
                                     next_actions=['Check '+item]))
             for item, day in zip(gear, days)]
    return (
        (fallback, (items,), gear), (preparation_groups, (items,), gear),
        (join_words, (gear,), gear),
        (usual_preparation, ('practice', gear, 'Bring the ticket.'), gear+['ticket']),
        (duration_quotes, ('Allow 15 minutes at Studio7hours or half an hour.',),
         ['15 minutes', '7hours', 'half an hour']),
        (preparation_goals, ('What should I wear and bring?',), ['wear', 'bring', 'clothing', 'kit']),
    )


def _capture(function, args, markers):
    """Thread-local change points, never arbitrary local values or formatted output."""
    if sys.gettrace() is not None:
        raise RuntimeError('Thread already traced')
    events = []
    code = function.__code__
    steps = 0

    def hits(value, depth=0):
        if type(value) is str:
            return {i for i, marker in enumerate(markers) if marker in value}
        if depth >= 8 or type(value) not in (list, tuple, dict):
            return set()
        parts = value.values() if type(value) is dict else value
        return set().union(*(hits(part, depth+1) for part in parts))

    def observe(frame, event, result):
        nonlocal steps
        if frame.f_code is not code:
            return None
        steps += 1
        if steps > 256 or event not in ('call','line','return'):
            raise ValueError('Incomplete example')
        values = {'return': result} if event == 'return' else frame.f_locals
        names = {name: sorted(ids) for name, value in values.items() if (ids := hits(value))}
        if event != 'line' or not events or names != events[-1]['matches']:
            events.append(dict(line=frame.f_lineno-code.co_firstlineno+1, event=event, matches=names))
        return observe

    try:
        sys.settrace(observe)
        function(*args)
    finally:
        sys.settrace(None)
    if not events or events[0]['event'] != 'call' or events[-1]['event'] != 'return':
        raise ValueError('No complete example')
    return dict(symbol=function.__name__, markers=markers, events=events)


def examples_for(source):
    # Neither a source path nor a callable is taken from a prompt or broker response.
    if not isinstance(source, str):
        return None
    for function, args, markers in _examples():
        if inspect.getsource(function).strip() == source.strip():
            return _capture(function, args, markers)
    return None


class SupervisedWorkspace(DevelopmentWorkspace):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.discovery = Discovery(self)

    def review_decision(self, text):
        command = text.strip().casefold()
        if command not in ('enable isolated repair checks', 'disable isolated repair checks'):
            return super().review_decision(text)
        access = current_calendar_access.get()
        enable = command.startswith('enable')
        if not (access.read and access.write and self.discovery.configure(access.actor, enable)):
            return response('The workspace or control account is unavailable.', 'forbidden')
        if enable:
            self.start()
            return response('Fictional checks enabled for this build. One isolated investigation is allowed. No installation.')
        return response('Automatic checks disabled. Existing cases remain available for review.')

    async def idle_check(self):
        from jarvis.providers.local_first_provider import BackgroundDeferred
        try:
            await self.discovery.scan()
        except (BackgroundDeferred, ValueError, KeyError, TypeError, OSError, RuntimeError):
            self.status = 'check_deferred'

    def draft_context(self, row):
        history = lessons(row, self.jobs())
        context = {'previous_test_outcomes': history} if history else {}
        if row.get('discovery'):
            context['fictional_check'] = row['discovery']
        return context

    def bundle(self, row):
        if not super().reviewable(row):
            raise ValueError('Review is not current')
        return review_bundle(row, self.source_root)

    def project_for(self, actor):
        """The authenticated HA projection is the handover. Never copy a case into another DB."""
        from jarvis.development_workspace import ACTIVE
        owner = sha(actor) if actor else None
        rows = [r for r in self.jobs() if owner and r.get('owner') == owner]
        result = dict(enabled=self.enabled, status=self.status,
                      mode='Supervised local tests. Installation requires a separate release review.',
                      diagnostic_count=sum(bool(r.get('diagnostic')) for r in rows), cases=[])
        if not self.enabled or not owner:
            return result
        result['monitor_available'] = True
        monitor = self.discovery.monitor.view(actor, self.discovery.binding())
        if monitor is not None:
            result['monitor'] = monitor
            from jarvis.repair_examples import journal
            history=journal(self,self.discovery.binding())
            result['mode']+=' '+history.get('status','')
            watch=history.get('replays',{})
        else:
            watch={}
        for row in rows[:32]:
            card = self.public(row)
            if watch and row['state']=='released':
                status=watch.get(review_fingerprint(row),{}).get('status')
                if status:
                    message={'passed':'Installed example passed again.',
                             'unverified':'Installed example could not be verified.',
                             'recheck':'Installed example failed. Awaiting a second check.',
                             'rollback_review':'Repeated regression. Review rollback before further changes.'}[status]
                    card['test_summary'].append(message)
                    if status!='passed':
                        card['summary']=message
                        result['mode']+=' '+message
            result['cases'].append(card)
            if (not row.get('discovery') or row.get('diagnostic')
                    or row.get('snapshot') != self.config['snapshot']):
                continue
            if row['state'] in ACTIVE and monitor is not None:
                monitor.setdefault('investigating', card['title'])
            if (row['state']=='review_required' and not row.get('review_decision')
                    and self.reviewable(row)):
                # Publish the original case and reference only after the bound bundle validates.
                result.setdefault('pending_review',row['id'])
        return result

    def reviewable(self, row):
        if not super().reviewable(row):
            return False
        if row.get('discovery'):
            try:
                self.bundle(row)
            except (ValueError, KeyError, SyntaxError, TypeError, OSError):
                return False
        return True

    def public(self, row):
        card = super().public(row)
        if row.get('discovery'):
            card['test_summary'].append('Reproduced on fictional data. No household messages were sampled.')
            if row['state']=='review_required' and not row.get('review_decision') and not self.reviewable(row):
                card['state_label'] = 'Verification needed'
                card['test_summary'].append('This evidence no longer matches the active build. Review is unavailable.')
        if self.reviewable(row) and (row.get('review_decision') or {}).get('decision') != 'declined':
            try:
                package = self.bundle(row)
                card['test_summary'].extend([package['risk'], package['rollback'],
                    'Review package '+package['digest'][:16]+'. Full release checks and independent review still required.'])
            except (ValueError, KeyError, SyntaxError, TypeError, OSError):
                card['test_summary'].append('Review package unavailable. Recheck source and evidence.')
        if card.get('release_note') and row.get('verified_replay') is True:
            card['summary'] = card['release_note']+' The original test passed on the installed version.'
            card['test_summary'].append('The installed code matches the approved repair. Isolated replay passed.')
        return card

    def fixed_regression(self, row):
        from jarvis.repair_cycle import regression
        if row.get('discovery'):
            test = regression(row['discovery'])
            if 'parent_case' in row and test != row['failed_attempt']['test_source']:
                raise ValueError('Regression changed')
            return test

    async def draft_line(self, context, choices):
        from jarvis.development_workspace import object_schema
        lines = context['function'].splitlines()
        numbers = [i for i,s in enumerate(lines,1) if s in choices]
        from jarvis.repair_cycle import observations
        key=context['fictional_check']
        if key.startswith('{'):
            from jarvis.repair_examples import unpack, evaluate
            task,expected,actual=evaluate(unpack(key))
        else:
            task, expected, actual = next(row for row in observations()
                                         if sha(canonical(row)) == key and row[1]!=row[2])
        data = dict(task=task, expected=expected, actual=actual, selected_function=dict(enumerate(lines,1)),
                    previous=context.get('previous_test_outcomes', []))
        if key.startswith('{') and unpack(key)['origin']=='opportunity':
            from jarvis.repair_examples import test_source, SPOKEN
            data['goal']=('Support all spoken forms '+canonical(SPOKEN)+' verbatim regardless of case. Preserve all existing matches and exclusions.'
                          if unpack(key)['symbol']=='duration_quotes' else
                          'Accept imported supplies. Trim surrounding spaces and ignore blank entries, preserving order and duplicates.')
            data['contract']=test_source(unpack(key))
        if 'failed_attempt' in context:
            data['rejected_edit'] = {k:context['failed_attempt'][k] for k in ('old','new')}
        role = ('You are the sole developer. Independently repair the reproduced defect in this '
                'Python function. Preserve unrelated behaviour. No imports, I/O, shell, network, '
                'permission changes or hard-coded examples. Use a minimal general fix. ')
        if len(numbers)>1:
            decision = await super().model(role+'Select one source line to change.', data,
                object_schema(dict(line=dict(type='integer',enum=numbers))))
            number = decision['line']
            if type(number) is not int or number not in numbers:
                raise ValueError('Invalid selection')
        else:
            number = numbers[0]
        old = lines[number-1]
        data['your_selection'] = dict(line=number, original=old)
        if key.startswith('{') and len(old)>100:
            # Edit a string literal as data. Keep Python quoting and surrounding code intact.
            literals=[n for n in ast.walk(ast.parse(old.strip())) if isinstance(n,ast.Constant)
                      and isinstance(n.value,str) and len(n.value)>80]
            if len(literals)==1:
                token=literals[0]
                original=ast.get_source_segment(old.strip(),token)
                data['literal']=token.value
                edit=await super().model(role+'Edit only the content of literal. Choose an exact small unique '
                    'fragment of that content and replace it. Do not include Python quotes, prefixes or surrounding code. '
                    'Preserve unrelated alternatives. Include the change and remaining risk in summary.',data,
                    object_schema(dict(summary=dict(type='string'),fragment=dict(type='string'),replacement=dict(type='string'))))
                fragment=edit['fragment']
                replacement=edit['replacement']
                if (not fragment.strip() or token.value.count(fragment)!=1 or not replacement.strip()
                        or len(replacement.splitlines())!=1 or old.count(original)!=1):
                    raise ValueError('Invalid fragment')
                changed=token.value.replace(fragment,replacement,1)
                return dict(old=old,new=old.replace(original,repr(changed),1),summary=edit['summary'])
        edit = await super().model(role+'Identify what is missing or incorrect by comparing actual with '
            'expected. Return exactly one nonempty Python source line replacing your_selection.original. '
            'Every other line stays unchanged. No markdown, comments or line numbers. '
            'Describe the defect and remaining risk briefly in summary only.', data,
            object_schema(dict(summary=dict(type='string'),
                               replacement_text=dict(type='string',pattern=r'^[^\r\n]+$'))))
        replacement = edit['replacement_text'].strip()
        if len(replacement.splitlines()) != 1:
            raise ValueError('One line required')
        new = old[:len(old)-len(old.lstrip())]+replacement
        return dict(old=old,new=new,summary=edit['summary'])

    async def model(self, prompt, data, schema):
        if 'old' in schema.get('properties', {}) and 'function' in data:
            sample = await asyncio.to_thread(examples_for, data['function'])
            if sample or data.get('fictional_check','').startswith('{'):
                source = data['function']
                first = ast.parse(textwrap.dedent(source)).body[0].body[0].lineno
                choices = [s for s in source.splitlines()[first-1:] if s.strip() and source.count(s)==1]
                context = dict(data, synthetic_example=sample)
                guide = (' The fictional example shows marker indices in local variables before '
                         'a numbered line when matches change, and in the return value. '
                         'It is not proof of the report. Use the independent regression test.')
                if choices and (data.get('fictional_check') or 'failed_attempt' not in data) and len(canonical(context))+len(prompt)<9000:
                    if data.get('fictional_check'):
                        return await self.draft_line(context, choices)
                    fields = dict(schema['properties'], old=dict(type='string', enum=['', *choices]))
                    answer = await super().model(
                        prompt+guide+' Select an exact original line and supply its complete replacement. '
                        'Use empty old and new if no single-line fix is justified.',
                        context, dict(schema, properties=fields))
                    if answer.get('old'):
                        old = answer['old']
                        if old not in choices:
                            raise ValueError('Unrecognised source line')
                        answer['new'] = old[:len(old)-len(old.lstrip())]+answer['new'].lstrip()
                    return answer
                if len(canonical(context))+len(prompt)<9900:
                    data, prompt = context, prompt+guide
        return await super().model(prompt, data, schema)

    def prepare_submission(self, row):
        """Never schedule a no-op or flagged edit, even on the first attempt."""
        super().prepare_submission(row)
        if row['local_risk_flags']:
            row['state'] = 'needs_review'
            return
        if row.get('discovery','').startswith('{'):
            from jarvis.repair_examples import matches, unpack
            if not matches(row,unpack(row['discovery'])):
                raise ValueError('Mismatched test and change')
        change = row['patch']
        source = (self.source_root/change['path'].removeprefix('src/')).read_text(encoding='utf8')
        def syntax(before, after):
            return ast.dump(ast.parse(source.replace(before, after, 1)), include_attributes=False)
        candidate = syntax(change['old'], change['new'])
        if row.get('owner') and same_failure(row, self.jobs()):
            row.update(state='needs_review', summary='This repair already failed a verified test on this build.')
            return
        prior = row.get('failed_attempt')
        if candidate == ast.dump(ast.parse(source), include_attributes=False) or (
                prior and candidate == syntax(prior['old'], prior['new'])):
            row.update(state='needs_review', summary='No distinct repair to test. No installation performed.')


def confirm_release(db, case_id, proof):
    """Only the managed installer calls this after independent review and isolated replay.

    No Assist route accepts a release receipt. The installer supplies the pinned
    snapshot and test receipts, never model output or an owner command.
    """
    if not re.fullmatch(r'W[0-9a-f]{12}', case_id):
        raise ValueError('Invalid case')
    key = 'development_job:'+case_id
    found = db.execute('SELECT value FROM assistant_state WHERE key=?', (key,)).fetchone()
    if not found:
        raise ValueError('Unknown case')
    row = json.loads(found[0])
    if row.get('id') != case_id:
        raise ValueError('Mismatched development case')
    release = verified_release(row, proof, Path(__file__).resolve().parents[1])
    row.update(state='released', release=release, verified_replay=True)
    with db:
        changed = db.execute('UPDATE assistant_state SET value=? WHERE key=? AND value=?',
                             (canonical(row), key, found[0])).rowcount
        if changed != 1:
            raise ValueError('The case changed during verification')


def verified_release(row, proof, source_root):
    """Fail closed on stale approval, changed production code or missing replay."""
    decision = row.get('review_decision') or {}
    fp = review_fingerprint(row)
    if (row.get('state') != 'review_required' or row.get('diagnostic')
            or row.get('mode') != 'investigate' or row.get('scope') not in PUBLIC_SCOPES
            or decision.get('decision') != 'approved' or decision.get('fingerprint') != fp
            or row.get('review_fingerprint') != fp or proof.get('fingerprint') != fp):
        raise ValueError('Missing matching owner review')
    result = row['result']
    patch = row['patch']
    expected = sha(canonical({k: row[k] for k in ('snapshot','scope','patch')}))
    if (not result.get('complete') or not result.get('regression_demonstrated')
            or result.get('risk_flags') != [] or row.get('local_risk_flags') != []
            or result.get('candidate_sha256') != expected or proof.get('candidate') != expected
            or result.get('snapshot') != row['snapshot']
            or patch['path'] not in SCOPES[row['scope']]['files']):
        raise ValueError('Candidate mismatch')
    phases = result['phases']
    original = phases['original_suite']
    additional = phases['original_regression']
    tested = phases['candidate_suite']
    if (any(type(p['tests_reported']) is not int for p in (original,additional,tested))
            or original['passed'] is not True or tested['passed'] is not True
            or original['exit_code'] != 0 or tested['exit_code'] != 0 or additional['exit_code'] != 1
            or original['assertion_failure'] or tested['assertion_failure']
            or additional['passed'] is not False or additional['assertion_failure'] is not True
            or additional['tests_reported'] < 1 or original['tests_reported'] < 1
            or tested['tests_reported'] != original['tests_reported']+additional['tests_reported']):
        raise ValueError('Unverified tests')
    path = patch['path']
    actual = (source_root/path.removeprefix('src/')).read_text(encoding='utf8')
    before = proof['original_source']
    snapshot = make_snapshot({path:before},row['inspection']['version'],'0'*40)
    change = apply_candidate(snapshot,row['scope'],patch)
    if change['risk_flags'] or change['diff'] != row['diff'] or change['files'][path] != actual:
        raise ValueError('Installed code differs from approval')
    release = proof['release']
    if (set(release) != {'commit','version','reviewed_by'} or release['reviewed_by'] != 'Codex'
            or not re.fullmatch(r'[0-9a-f]{40}',release['commit'])
            or not re.fullmatch(r'0\.45\.\d+',release['version'])
            or int(release['version'].split('.')[-1]) <= int(row['inspection']['version'].split('.')[-1])
            or proof.get('verified_install') is not True or proof.get('rollback_verified') is not True
            or canonical(proof.get('replay')) != canonical(dict(
                commit=release['commit'], candidate=expected, test=sha(patch['test_source']),
                passed=True, count=additional['tests_reported']))):
        raise ValueError('Incomplete managed release evidence')
    return release
