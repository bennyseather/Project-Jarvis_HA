"""Synthetic checks and proposals stay separate from household data and installation."""
import asyncio
import unittest
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from jarvis.calendar_context import calendar_scope
from jarvis.companion_store import CompanionStore
from jarvis.development_contract import canonical, make_snapshot, sha, inspect_source
from jarvis.development_workspace import review_fingerprint
from jarvis.repair_cycle import lessons, same_failure
from jarvis.supervised_repairs import SupervisedWorkspace
from test_companion_memory import NOW


class CycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = CompanionStore(now=lambda:NOW)
        self.addCleanup(self.store.close)
        self.clock = 100
        self.owner = NS(profile=None, store=self.store, now=lambda:NOW, clock=lambda:self.clock,
                        foreground=0, last_activity=0, background=None,
                        policy=NS(data=dict(enabled=True, improvement_proposals=True)))
        self.w = SupervisedWorkspace(self.owner, config=dict(enabled=True, snapshot='a'*64), client=NS())
        self.w.start = lambda: None
        self.addAsyncCleanup(self.w.close)
        self.w.model = AsyncMock(return_value=dict(example='0', scope='conversation'))
        self.scanner = self.w.discovery
        self.survey = patch('jarvis.repair_cycle.observations', return_value=[('fictional', 1, 2)])
        self.samples = self.survey.start()
        self.addCleanup(self.survey.stop)

    def command(self, actor='owner', write=True, enable=True):
        with calendar_scope(dict(actor=actor, read=True, write=write)):
            return self.w.review_decision(('enable' if enable else 'disable')+' isolated repair checks')['status']

    async def scan(self):
        self.clock += 901
        await self.w.idle_check()

    async def test_consent_and_snapshot(self):
        self.assertEqual(self.command(write=False),'forbidden')
        await self.scan()
        self.assertFalse(self.samples.called)
        self.assertEqual(self.command(),'success')
        self.assertEqual(self.command('other',enable=False),'forbidden')
        self.w.config['snapshot']='b'*64
        await self.scan()
        self.assertFalse(self.samples.called)

    async def test_recurring_only_one_even_after_restart(self):
        self.command()
        await self.scan()
        await self.w.idle_check()
        self.assertFalse(self.w.jobs())
        self.assertFalse(self.w.model.called)
        await self.scan()
        row,=self.w.jobs()
        self.assertEqual((row['state'],row['owner']),('selecting',sha('owner')))
        row['state']='cancelled'
        self.w.save(row)
        from jarvis.repair_cycle import Discovery
        self.w.discovery=Discovery(self.w)
        await self.scan()
        await self.scan()
        self.assertEqual(len(self.w.jobs()),1)
        self.w.model.assert_awaited_once()

    async def test_transient_and_different_failures(self):
        self.command()
        for actual in (2,1,2,3):
            self.samples.return_value=[('fictional',1,actual)]
            await self.scan()
        self.assertFalse(self.w.model.called)

    async def test_defer_foreground_and_ignore_stale_answer(self):
        self.command()
        self.owner.assist_pending=1
        await self.scan()
        self.assertFalse(self.samples.called)
        self.owner.assist_pending=0
        await self.scan()
        async def interrupted(*args):
            self.command(enable=False)
            return dict(example='0',scope='conversation')
        self.w.model.side_effect=interrupted
        await self.scan()
        self.assertFalse(self.w.jobs())

    async def test_deferral_and_invalid_selection(self):
        from jarvis.providers.local_first_provider import BackgroundDeferred
        self.command()
        await self.scan()
        self.w.model.side_effect=BackgroundDeferred()
        await self.scan()
        self.assertEqual(self.w.status,'check_deferred')
        self.w.model.side_effect=None
        for answer in [dict(example='none',scope='memory'),dict(example='0',scope='fixture')]:
            self.w.model.return_value=answer
            await self.scan()
        self.assertFalse(self.w.jobs())

    def proposal(self):
        path='src/jarvis/preparation_wording.py'
        code=(self.w.source_root/'jarvis/preparation_wording.py').read_text(encoding='utf8')
        base=make_snapshot({path:code},'0.45.231','a'*40)
        self.w.config['snapshot']=base['digest']
        inspected=inspect_source(base,'preparation',path,'join_words')
        edit=dict(path=path,symbol='join_words',module_sha256=sha(code),old='values=list(values)',
                  new='values=[str(v) for v in values]',
                  test_source='import unittest\nclass Test(unittest.TestCase):\n def test_case(self):self.assertTrue(True)\n')
        row=dict(owner=sha('owner'),id='W'+'b'*12,mode='investigate',created_at='now',
                 scope='preparation',snapshot=base['digest'],inspection=inspected,patch=edit,
                 problem='private example',summary='private note',state='regression')
        self.w.prepare_submission(row)
        def phase(n,ok):
            return dict(passed=ok,assertion_failure=not ok,exit_code=int(not ok),tests_reported=n)
        row.update(state='review_required',result=dict(complete=True,regression_demonstrated=True,
                   risk_flags=[],snapshot=base['digest'],candidate_sha256=sha(canonical(
                       {k:row[k] for k in ('snapshot','scope','patch')})),
                   phases=dict(original_suite=phase(5,True),original_regression=phase(1,False),
                               candidate_suite=phase(6,True))))
        row['review_fingerprint']=review_fingerprint(row)
        return row

    def test_journal_remembers_failed_and_verified_only(self):
        row=self.proposal()
        other=dict(row,id='W'+'c'*12)
        self.assertFalse(lessons(other,[row]))
        row.update(state='released',verified_replay=True)
        self.w.save(row)
        note,=self.w.draft_context(other)['previous_test_outcomes']
        self.assertEqual(note['outcome'],'released')
        self.assertIn('ListComp',note['structure']['added'])
        self.assertNotIn('private',canonical(note))
        self.assertFalse(lessons(dict(other,owner='different'),[row]))
        row.update(state='needs_revision')
        row['result']['phases']['candidate_suite'].update(passed=False,exit_code=1,assertion_failure=True)
        self.w.save(row)
        self.assertEqual(lessons(other,[row])[0]['outcome'],'failed')
        self.assertTrue(same_failure(other,[row]))
        self.w.prepare_submission(other)
        self.assertEqual(other['state'],'needs_review')
        self.assertFalse(lessons(other,[dict(row,diagnostic=True)]))
        self.assertFalse(same_failure(dict(other,snapshot='d'*64),[row]))

    def test_review_bundle_only_and_no_household_context(self):
        row=self.proposal()
        bundle=self.w.bundle(row)
        self.assertEqual(sha(canonical({k:v for k,v in bundle.items() if k!='digest'})),bundle['digest'])
        self.assertNotIn('private',canonical(bundle))
        self.assertFalse(bundle['release_authorized'])
        self.assertIn(bundle['digest'][:16],str(self.w.public(row)['test_summary']))
        self.assertIn('0.45.231',bundle['rollback'])
        self.assertEqual(bundle['tests']['candidate_suite']['tests_reported'],6)

    async def test_scan_receipt_bound_to_owner_build_and_consent(self):
        self.assertEqual(self.command(),'success')
        self.samples.return_value=[('private marker',1,1)]*4+[('other',1,2)]
        await self.scan()
        last=self.w.project_for('owner')['monitor']['last']
        self.assertEqual((last['passed'],last['total'],last['failed']),(4,5,['Long supply list']))
        self.assertEqual(len(last['successful']),4)
        self.assertNotIn('private marker',str(list(self.store.db.iterdump())))
        from jarvis.repair_cycle import Discovery
        self.w.discovery=Discovery(self.w)
        self.assertEqual(self.w.project_for('owner')['monitor']['last'],last)
        for user in ('other',None):
            self.assertNotIn('monitor',self.w.project_for(user))
        self.w.config['snapshot']='c'*64
        self.assertNotIn('monitor',self.w.project_for('owner'))
        self.w.config['snapshot']='a'*64
        self.assertEqual(self.command(enable=False),'success')
        self.assertNotIn('monitor',self.w.project_for('owner'))
        self.assertEqual(self.command(),'success')
        self.assertIsNone(self.w.project_for('owner')['monitor']['last'])

    async def test_recurring_flags_recheck_when_idle_without_shortening_confirmation(self):
        self.command()
        self.samples.return_value=[('fixed',1,1)]*4+[('fictional',1,2)]
        await self.scan()
        monitor=self.scanner.monitor
        for user,stage in [('other',{}),('owner',dict(review=True)),('owner',dict(probe=True))]:
            monitor.record(user,9,'error',stage)
        monitor.record('owner',9,'forbidden',{})
        monitor.record('owner',5,'error',dict(source_error=True,question='never-store'))
        self.assertFalse(monitor.trigger)
        monitor.record('owner',6,'timeout',dict(source_error=True))
        self.assertNotIn('never-store',str(monitor.recent))
        view=self.w.project_for('owner')['monitor']
        self.assertEqual(view['recurring'],dict(slow=2,unsuccessful=2,source_error=2))
        self.assertTrue(view['queued'])
        self.clock+=20
        self.owner.foreground=1
        await self.w.idle_check()
        self.assertTrue(monitor.trigger)
        self.owner.foreground=0
        await self.w.idle_check()
        self.assertEqual(self.w.project_for('owner')['monitor']['last']['reason'],'recurring')
        self.assertFalse(monitor.trigger)
        self.w.model.assert_not_called()
        self.clock+=880
        await self.w.idle_check()
        self.w.model.assert_awaited_once()

    async def test_recurring_signals_expire_and_do_not_open_cases_on_their_own(self):
        self.command()
        self.samples.return_value=[('fixed',1,1)]*5
        await self.scan()
        monitor=self.scanner.monitor
        for _ in range(2):
            monitor.record('owner',4.9,'success',dict(home_failed=True,model_error=True))
        await self.w.idle_check()
        self.assertEqual(self.w.project_for('owner')['monitor']['recurring'],dict(home_failed=2,model_error=2))
        self.assertFalse(self.w.jobs())
        self.w.model.assert_not_called()
        self.clock+=86400
        self.assertEqual(self.w.project_for('owner')['monitor']['recurring'],{})
        for _ in range(102):
            monitor.record('owner',1,'success',{})
        self.assertEqual(len(monitor.recent),100)

    def test_unverified_or_foreign_proposal_never_promoted(self):
        row=self.proposal()
        row['discovery']='c'*64
        self.w.save(row)
        self.assertEqual(self.w.project_for('other')['cases'],[])
        view=self.w.project_for('owner')
        self.assertNotIn('pending_review',view)
        self.assertNotIn('Approve review',str(view['cases']))
        self.assertEqual(view['cases'][0]['state_label'],'Verification needed')

    def test_stale_rejected_or_incomplete_bundle(self):
        row=self.proposal()
        for bad in [dict(row, review_decision=dict(decision='declined')),dict(row, diagnostic=True),
                    dict(row, snapshot='b'*64),dict(row,diff='edited'),dict(row, discovery='d'*64),
                    dict(row, inspection=dict(row['inspection'],snapshot='e'*64))]:
            with self.assertRaises(ValueError):self.w.bundle(bad)
        for name in ('original_suite','original_regression','candidate_suite'):
            bad=deepcopy(row)
            bad['result']['phases'][name]['tests_reported']=0
            bad['review_fingerprint']=review_fingerprint(bad)
            with self.assertRaises(ValueError):self.w.bundle(bad)



    def advance(self,seconds=901):
        from datetime import timedelta
        self.clock+=seconds
        self.owner.now=lambda:NOW+timedelta(seconds=self.clock)

    async def test_recurring_example_uses_only_safe_counts_and_rate_limit(self):
        self.command()
        self.samples.return_value=[('fixed',1,1)]*5
        await self.scan()
        for i in range(2):
            self.scanner.monitor.record('owner',6,'error',{},[dict(tool='calendar_lookup',question='private-example'),
                                                               dict(tool='private-example')])
        self.w.model.side_effect=[dict(symbol='phase_line'),dict(phase='original_regression',count=0,result='assertion')]
        await self.w.idle_check()
        self.assertEqual(self.w.model.await_count,2)
        self.assertEqual(self.w.model.await_args_list[0].args[1]['recent_aggregate'],
                         dict(slow=2,unsuccessful=2,calendar_lookup=2))
        self.assertNotIn('private-example',repr(self.w.model.await_args_list)+str(list(self.store.db.iterdump())))
        self.assertFalse(self.w.jobs())
        self.assertIn('passed',self.w.project_for('owner')['mode'])
        self.assertNotIn('passed',self.w.project_for('other')['mode'])

    async def test_generated_case_and_confirmation(self):
        from jarvis.repair_examples import unpack, test_source, journal
        self.command()
        self.samples.return_value=[('fixed',1,1)]*5
        self.w.model.side_effect=[dict(symbol='join_words'),dict(parts=['  bag','map',''])]
        await self.scan()
        self.w.model.assert_not_called()
        self.advance()
        await self.w.idle_check()
        self.assertFalse(self.w.jobs())
        self.assertIn('pending',journal(self.w,self.scanner.binding()))
        self.advance(899)
        self.scanner.monitor.trigger=True
        await self.w.idle_check()
        self.assertFalse(self.w.jobs())
        self.advance(2)
        await self.w.idle_check()
        row,=self.w.jobs()
        self.assertEqual(row['scope'],'preparation')
        self.assertEqual(row['state'],'selecting')
        self.assertEqual(self.w.fixed_regression(row),test_source(unpack(row['discovery'])))
        self.assertNotIn('pending_review',self.w.project_for('owner'))
        self.assertNotIn('Proposed capability',self.w.project_for('other')['mode'])
        with self.assertRaises(ValueError):
            unpack(row['discovery'].replace('map','hat'))
        await self.scan()
        self.assertEqual(self.w.model.await_count,2)

    async def test_abstain_revoke_and_interrupt(self):
        self.samples.return_value=[('fixed',1,1)]*5
        self.command()
        self.w.model.return_value=dict(symbol='none')
        for _ in range(4):await self.scan()
        self.w.model.assert_awaited_once()
        async def interrupt(*_):
            self.command(enable=False)
            return dict(symbol='join_words')
        self.w.model.side_effect=interrupt
        self.advance(86401)
        await self.w.idle_check()
        self.assertEqual(self.w.model.await_count,2)
        self.assertIsNone(self.scanner.binding())
        self.assertFalse(self.w.jobs())

    def test_released_recheck_uses_only_trusted_examples(self):
        from jarvis.repair_examples import key_for,evaluate,test_source,check_releases
        row=self.proposal()
        recipe=dict(origin='opportunity',symbol='join_words',parts=[' map ','','hat'])
        row['discovery']=key_for(recipe,evaluate(recipe))
        row['problem']+=' #'+sha(row['discovery'])
        row['patch']['test_source']=test_source(recipe)
        row['result']['candidate_sha256']=sha(canonical({k:row[k] for k in ('snapshot','scope','patch')}))
        fp=review_fingerprint(row)
        row.update(review_fingerprint=fp,review_decision=dict(decision='approved',fingerprint=fp),
                   state='released',release=dict(reviewed_by='Codex'),verified_replay=True)
        data={}
        binding=dict(owner=row['owner'])
        def check(n):
            check_releases([row],binding,data,n)
            return data['replays'][fp]['status']
        self.assertEqual(check(100),'recheck')
        self.assertEqual(check(999),'recheck')
        self.assertEqual(check(1000),'rollback_review')
        from jarvis.preparation_wording import join_words
        def repaired(items):
            return join_words([s.strip() for s in items if s.strip()])
        with patch('jarvis.preparation_wording.join_words',repaired):
            repaired.__module__=join_words.__module__
            repaired.__name__=join_words.__name__
            self.assertEqual(check(1050),'passed')
        self.assertEqual(check(1100),'recheck')
        check_releases([row],dict(owner=sha('other')),data,1200)
        self.assertFalse(data['replays'])
        row['patch']['test_source']='raise AssertionError()'
        check_releases([row],binding,data,1300)
        self.assertFalse(data['replays'])

    def test_fictional_inputs_fail_closed(self):
        from jarvis.repair_examples import inputs
        for symbol,parts in [('join_words',['unknown']),('duration_quotes',['secret']),('phase_line',['bad']),
                             ('join_words',['hat']*13),('other',['map']),('join_words',[''])]:
            with self.assertRaises(ValueError):
                inputs(dict(origin='opportunity',symbol=symbol,parts=parts))

if __name__=='__main__':
    unittest.main()
