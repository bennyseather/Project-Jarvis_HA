"""Fictional own-code cases: no production API, shell or credentials."""
import asyncio,json,tempfile,unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from jarvis.assistant_sources import recovery_proposal
from jarvis import development_workspace as dw
from jarvis.development_contract import *
from jarvis.development_workspace import DevelopmentWorkspace,Client,load_config,URL,workspace_command
from jarvis.companion_store import CompanionStore
from jarvis.calendar_context import calendar_scope
from test_companion_memory import NOW

SOURCE='def join_items(items):\n    return "".join(items)\n\ndef untouched():\n    return 4\n'
TEST='import unittest\nfrom jarvis.workshop_fixture import join_items\nclass Regression(unittest.TestCase):\n def test_separator(self):\n  self.assertEqual(join_items(["one","two"]), "one, two")\n'
def snapshot():return make_snapshot({'src/jarvis/workshop_fixture.py':SOURCE,'validation/test_workshop_fixture.py':'import unittest\nclass Base(unittest.TestCase):\n def test_base(self):\n  self.assertTrue(True)\n'},'0.45.138','a'*40,fixture=True)
def candidate():return {'path':'src/jarvis/workshop_fixture.py','symbol':'join_items','module_sha256':sha(SOURCE),'old':'return "".join(items)','new':'return ", ".join(items)','test_source':TEST}
def config(**kw):return {'enabled':True,'url':URL,'token':'F'*48,'snapshot':snapshot()['digest'],'approval_source':'Fictional approval','recorded_on':'2026-11-01',**kw}

class ContractTests(unittest.TestCase):
 def test_workspace_command_scope_does_not_capture_family_memory_questions(self):
  for text in ('show development workspace','inspect your weekly preparation code','show patch W123456789abc','cancel W123456789abc'):self.assertTrue(workspace_command(text))
  for text in ('what does Benny remember?','show me Mia plans','inspect my music preferences','show ../../config','cancel my appointment'):self.assertFalse(workspace_command(text))
 def test_exact_source_citation_and_deterministic_patch(self):
  snap=snapshot();inspected=inspect_source(snap,'fixture','src/jarvis/workshop_fixture.py','join_items')
  self.assertEqual(inspected['source'],'def join_items(items):\n    return "".join(items)\n');self.assertEqual(inspected['start'],1)
  result=apply_candidate(snap,'fixture',candidate());self.assertIn('+    return ", ".join(items)',result['diff']);self.assertEqual(snap['files']['src/jarvis/workshop_fixture.py'],SOURCE)
 def test_snapshot_digest_size_paths_and_reserved_test(self):
  for name in ('../secret.py','src/jarvis/../../x.py','src\\jarvis\\x.py','/config/private.py','validation/a.txt','src/jarvis/x.py/evil.py'):
   if name=='src/jarvis/x.py/evil.py':continue
   with self.assertRaises(ValueError):make_snapshot({name:'pass'},'0.45.138','a'*40)
  snap=snapshot();snap['files']['src/jarvis/workshop_fixture.py']='pass'
  with self.assertRaises(ValueError):validate_snapshot(snap)
  with self.assertRaises(ValueError):make_snapshot({'validation/test_workshop_candidate.py':'pass'},'0.45.138','a'*40)
 def test_scope_cannot_expand_to_config_shell_or_other_function(self):
  for change in ({'path':'/config/private.py'},{'symbol':'untouched'},{'module_sha256':'0'*64},{'execute':'sh'},{'new':'return 1\n\ndef injected():\n    return 2'},{'old':'def join_items(items):','new':'def renamed(items):'},{'old':'not in source'},{'new':candidate()['old']}):
   with self.subTest(change=change),self.assertRaises((ValueError,SyntaxError)):apply_candidate(snapshot(),'fixture',{**candidate(),**change})
 def test_generated_test_must_be_bounded_real_test_module(self):
  for test in ('pass','def test_bad(: pass','x'*2500):
   with self.assertRaises((ValueError,SyntaxError)):apply_candidate(snapshot(),'fixture',{**candidate(),'test_source':test})
 def test_full_job_identity_and_immutable_snapshot(self):
  body={'id':'W'+'1'*12,'snapshot':snapshot()['digest'],'scope':'fixture','patch':candidate()}
  self.assertTrue(validate_job(snapshot(),body)['diff'])
  for field in ({'id':'../../evil'},{'snapshot':'0'*64},{'scope':'preparation'},{'command':'sh'}):
   with self.assertRaises(ValueError):validate_job(snapshot(),{**body,**field})
 def test_signature_and_decorators_cannot_change(self):
  for old,new in [('def join_items(items):','def join_items(items, extra=None):'),('def join_items(items):','@staticmethod\ndef join_items(items):')]:
   with self.assertRaises(ValueError):apply_candidate(snapshot(),'fixture',{**candidate(),'old':old,'new':new})
 def test_config_requires_explicit_approval_and_fixed_broker(self):
  with tempfile.TemporaryDirectory() as folder:
   path=Path(folder)/'private.json'
   for change in ({'url':'http://example.com'},{'token':''},{'enabled':'true'},{'shell':True},{'approval_source':''}):
    path.write_text(json.dumps(config(**change)))
    with self.assertRaises(ValueError):load_config(path)
   path.write_text(json.dumps(config()));self.assertTrue(load_config(path)['enabled'])
 def test_client_has_no_unrestricted_path(self):
  client=Client(config())
  for path in ('/v1/deploy','http://example.com','/v1/jobs/../../config','/v1/shell','/v1/inspect?token=x'):
   with self.assertRaises(ValueError):client.request(path)

class WorkspaceTests(unittest.IsolatedAsyncioTestCase):
 def setUp(self):
  self.store=CompanionStore(now=lambda:NOW);self.addCleanup(self.store.close);self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
  root=Path(self.temp.name);(root/'jarvis').mkdir();(root/'jarvis/workshop_fixture.py').write_text(SOURCE)
  self.owner=SimpleNamespace(profile=SimpleNamespace(_source_path=None),policy=SimpleNamespace(data={'enabled':True,'improvement_proposals':True}),store=self.store,now=lambda:NOW,clock=lambda:100,foreground=0,last_activity=0,provider=None,background=None)
  self.w=DevelopmentWorkspace(self.owner,config=config(),client=SimpleNamespace(request=self.request),source_root=root);self.addAsyncCleanup(self.w.close)
  self.answers=[];self.calls=[]
 def request(self,path,body=None):
  self.calls.append((path,body))
  if '/catalog/' in path:return {'functions':scope_catalog(snapshot(),'fixture')}
  if path=='/v1/inspect':return inspect_source(snapshot(),'fixture',body['path'],body['symbol'])
  return {'id':body['id'] if body else 'W'+'1'*12,'state':'queued'}
 async def model(self,*a,**kw):return self.answers.pop(0)
 def row(self,mode='inspect'):
  row={'id':'W'+'1'*12,'owner':sha('owner'),'scope':'fixture','problem':'Fix missing separators','mode':mode,'state':'selecting','created_at':NOW.isoformat(),'snapshot':snapshot()['digest'],'attempts':0};self.w.save(row);return row
 async def test_inspection_cites_exact_source_without_testing_or_mutation(self):
  self.answers=[{'index':0,'reason':'It joins the supplied list.'},{'summary':'It joins items without a separator.','line':2}];row=self.row()
  with patch.object(self.w,'model',side_effect=self.model):
   for _ in range(3):await self.w.step(row)
  self.assertEqual(row['state'],'inspection_complete');self.assertEqual(row['citations'][0]['module_sha256'],sha(SOURCE));self.assertFalse(any(p=='/v1/jobs' for p,_ in self.calls));self.assertEqual(self.store.revision,0)
 async def test_candidate_goes_through_structural_check_then_typed_job(self):
  self.answers=[{'index':0,'reason':'Join formatting.'},{'summary':'Add commas.','old':candidate()['old'],'new':candidate()['new']},{'test_source':TEST}];row=self.row('investigate')
  with patch.object(self.w,'model',side_effect=self.model):
   for _ in range(5):await self.w.step(row)
  self.assertEqual(row['state'],'testing');payload=next(body for path,body in self.calls if path=='/v1/jobs');validate_job(snapshot(),payload)
  self.assertNotIn('owner',self.w.public(row));self.assertNotIn('token',canonical(self.w.public(row)))
 def job_evidence(self):
  row=self.row('investigate')
  change=apply_candidate(snapshot(),'fixture',candidate())
  row.update(state='testing',patch=candidate(),diff=change['diff'],local_risk_flags=list(change['risk_flags']))
  def phase(count,ok):
   return dict(tests_reported=count,passed=ok,assertion_failure=not ok,exit_code=int(not ok),stop_reason=None,output='FICTIONAL RUNNER TEXT')
  result=dict(snapshot=row['snapshot'],state='review_required',review_required=True,regression_demonstrated=True,
              candidate_sha256=change['candidate_sha256'],diff=change['diff'],risk_flags=change['risk_flags'],
              isolation=dict(network='none',non_root=True,read_only_root=True,production_mounts=False,docker_socket=False,gpu=False),
              phases=dict(original_suite=phase(1,True),original_regression=phase(1,False),candidate_suite=phase(2,True)))
  return row,dict(id=row['id'],state=result['state'],result=result)
 async def test_runner_cannot_suppress_or_invent_local_flags(self):
  for local,remote in [(['review_exec'],[]),([],['review_eval']), (None,[])]:
   row,out=self.job_evidence()
   row['local_risk_flags']=local
   out['result']['risk_flags']=remote
   with patch.object(self.w,'request',return_value=out):
    await self.w.step(row)
   self.assertEqual(row['state'],'needs_review')
   self.assertFalse(row['result'])
   self.assertEqual(self.w.jobs()[0]['local_risk_flags'],local)

 async def test_review_card_and_assist_only_record_same_owner_decision(self):
  from jarvis.companion import Companion
  self.owner.profile._data={'sharing_policy':dict(directory_enabled=True,knowledge_access=dict(mode='shared_household',source='fixture',recorded_on='2026-01-01'))}
  self.owner.development=self.w
  for choice in ('Approve','Decline'):
   row,out=self.job_evidence()
   row.update(inspection=inspect_source(snapshot(),'fixture',candidate()['path'],candidate()['symbol']),summary='Keep the separator.')
   with patch.object(self.w,'request',return_value=out):await self.w.step(row)
   report=' '.join(self.w.public(row)['test_summary'])
   command=choice+' review '+row['id']+' '+row['review_fingerprint'][:16]
   self.assertIn(command,report)
   for term in ('failed as expected','backup','Risk','restore','independent review'):self.assertIn(term,report)
   self.assertIsNone(self.w.review_decision('yes'))
   self.assertIsNone(self.w.review_decision('Please '+command))
   for actor,write in [('other',True),('owner',False)]:
    with calendar_scope(dict(actor=actor,read=True,write=write)):
     self.assertEqual(self.w.review_decision(command)['status'],'forbidden')
   with calendar_scope(dict(actor='owner',read=True,write=True)):
    self.w.save(dict(row,summary='changed'))
    self.assertEqual(self.w.review_decision(command)['status'],'unavailable')
    self.w.save(row)
    self.assertEqual(self.w.review_decision(command[:-1]+('0' if command[-1]!='0' else '1'))['status'],'unavailable')
    self.owner.policy.data['improvement_proposals']=False
    self.assertEqual(self.w.review_decision(command)['status'],'forbidden')
    self.owner.policy.data['improvement_proposals']=True
    source=self.w.source_root/'jarvis/workshop_fixture.py'
    source.write_text(SOURCE+'\n\n\n\n\ndef unrelated():\n return 42\n')
    self.assertEqual(self.w.review_decision(command)['status'],'unavailable')
    self.assertNotIn('review_decision',self.w.jobs()[0])
    source.write_text(SOURCE)
    output=await Companion.process_request(self.owner,None,command,'check','phone')
    self.assertEqual(output['status'],'success')
    self.assertEqual(self.w.review_decision(command)['status'],'unavailable')
   saved=self.w.jobs()[0]
   self.assertEqual(saved['review_decision']['decision'],choice.lower()+'d')
   self.assertTrue(self.w.public(saved)['review_required'])
   self.assertEqual(saved['state'],'review_required')
   self.assertFalse(self.calls)

 async def test_one_automatic_revision_retains_original_evidence_and_test(self):
  row,out=self.job_evidence()
  row.update(inspection=inspect_source(snapshot(),'fixture',candidate()['path'],candidate()['symbol']),
             citations=[],revision_budget=1)
  out['state']=out['result']['state']='needs_revision'
  out['result']['phases']['candidate_suite'].update(exit_code=1,passed=False,assertion_failure=True)
  with patch.object(self.w,'request',return_value=out):await self.w.step(row)
  self.assertEqual(len(self.w.jobs()),2)
  self.assertEqual(row['state'],'needs_revision')
  self.assertFalse(self.w.reviewable(row))
  child=next(r for r in self.w.jobs() if r['id']==row['revision_case'])
  self.assertEqual(child['parent_case'],row['id'])
  self.answers=[dict(old=candidate()['old'],new="return ', '.join(items)",summary='Use separators.')]
  with patch.object(self.w,'model',side_effect=self.model):
   await self.w.step(child)
   await self.w.step(child)
  self.assertEqual(child['state'],'submitting')
  self.assertEqual(child['patch']['test_source'],candidate()['test_source'])
  self.assertNotIn('FICTIONAL RUNNER TEXT',canonical(self.w.jobs()))
  child.update(state='testing',result=row['result'])
  self.w.queue_revision(child)
  self.assertEqual(len(self.w.jobs()),2)
  self.assertFalse(self.calls)

 async def test_yielding_to_assist_does_not_spend_repair_attempts(self):
  from jarvis.providers.local_first_provider import BackgroundDeferred
  row=self.row('investigate')
  self.owner.assist_pending=1
  await self.w.step(row)
  self.assertEqual(self.calls,[])
  self.owner.assist_pending=0
  self.owner.assist_generation=0
  async def raced(*args):
   self.owner.assist_generation+=1
   raise ValueError('busy')
  for error in (BackgroundDeferred(),raced):
   with patch.object(self.w,'model',side_effect=error):await self.w.step(row)
  self.assertEqual((row['state'],row['attempts']),('selecting',0))
  with patch.object(self.w,'model',side_effect=ValueError('invalid result')):await self.w.step(row)
  self.assertEqual(row['attempts'],1)

 async def test_busy_slot_after_check_is_deferred_by_local_json(self):
  from jarvis.companion import BackgroundReasoning
  from unittest.mock import Mock
  provider=Mock()
  provider.policy.assistant_profile='qwen9b_primary_v10'
  background=self.owner.background=BackgroundReasoning(self.owner,provider)
  row=self.row('investigate')
  row.update(state='drafting',inspection={'source':SOURCE})
  with patch.object(background.slot,'acquire',return_value=False) as attempt:
   for _ in range(2):await self.w.step(row)
  self.assertEqual(attempt.call_count,2)
  provider.reason_local.assert_not_called()
  self.assertEqual((row['state'],row['attempts']),('drafting',0))
  provider.reason_local.return_value=dict(status='unavailable')
  await self.w.step(row)
  self.assertEqual(row['attempts'],1)

 async def test_cancelled_parent_cannot_queue_an_automatic_revision(self):
  row,out=self.job_evidence()
  row.update(revision_budget=1)
  out['state']=out['result']['state']='needs_revision'
  out['result']['phases']['candidate_suite'].update(exit_code=1,passed=False,assertion_failure=True)
  self.w.save(dict(row,state='cancelled'))
  with patch.object(self.w,'request',return_value=out):await self.w.step(row)
  self.assertEqual([r['state'] for r in self.w.jobs()],['cancelled'])

 async def test_only_bound_evidence_reaches_review(self):
  row,out=self.job_evidence()
  with patch.object(self.w,'request',return_value=out):
   await self.w.step(row)
  self.assertEqual(row['state'],'review_required')
  self.assertNotIn('FICTIONAL RUNNER TEXT',canonical(self.w.jobs()))
  report=' '.join(self.w.public(row)['test_summary'])
  for term in ('failed as expected','1 added test','backup','independent review'):
   self.assertIn(term,report)
   self.assertIn(term,str(self.w.explain(row)))
 async def test_stale_evidence_or_unexpected_terminal_state_cannot_approve(self):
  for field,value in [('snapshot','a'*64),('candidate_sha256','b'*64),('diff','unrelated'),('isolation',{}),('review_required',False),('state','released')]:
   row,out=self.job_evidence()
   out['result'][field]=value
   if field=='state':out['state']=value
   with patch.object(self.w,'request',return_value=out):
    await self.w.step(row)
   self.assertEqual(row['state'],'needs_review',field)
   self.assertFalse(row['result'])
 async def test_new_test_must_reproduce_original_and_all_tests_must_pass(self):
  for name,change in [('original_regression',dict(assertion_failure=False)),('original_suite',dict(passed=False)),('candidate_suite',dict(tests_reported=1)),('candidate_suite',dict(exit_code=1,passed=False,assertion_failure=True)),('candidate_suite',dict(stop_reason='timeout'))]:
   row,out=self.job_evidence()
   out['result']['phases'][name].update(change)
   with patch.object(self.w,'request',return_value=out):
    await self.w.step(row)
   self.assertIn(row['state'],('needs_revision','needs_review'))
   self.assertNotIn('candidate passed',str(self.w.explain(row)))
   self.assertNotIn('FICTIONAL RUNNER TEXT',canonical(self.w.jobs()))
 async def test_changed_installed_source_stops_before_model_draft(self):
  row=self.row();row.update(state='inspecting',selected=scope_catalog(snapshot(),'fixture')[0]);(self.w.source_root/'jarvis/workshop_fixture.py').write_text('pass')
  await self.w.step(row);self.assertEqual(row['state'],'source_changed')
 async def test_malformed_model_or_off_function_patch_never_runs(self):
  row=self.row();self.answers=[{'index':999,'reason':'bad'},{'index':999,'reason':'bad'}]
  with patch.object(self.w,'model',side_effect=self.model):await self.w.step(row);await self.w.step(row)
  self.assertEqual(row['state'],'needs_review');self.assertFalse(any(p=='/v1/jobs' for p,_ in self.calls))
 async def test_identity_and_ha_permissions_are_separate(self):
  with calendar_scope({'actor':'read-only-owner','read':True,'write':False}),patch('jarvis.development_workspace.local_json',return_value={'action':'inspect','scope':'memory','case':'','problem_quote':'inspect your memory code'}):
   self.assertEqual((await self.w.handle('inspect your memory code'))['status'],'forbidden')
  self.assertFalse(self.w.jobs())
  with calendar_scope({'actor':'unauthorised','read':False,'write':False}):self.assertEqual((await self.w.handle('show development workspace'))['status'],'forbidden')
 async def test_cancel_only_creator_and_cannot_enable_deployment(self):
  row=self.row();row['state']='drafting';self.w.save(row)
  with calendar_scope({'actor':'other','read':True,'write':True}):self.assertEqual((await self.w.handle('cancel '+row['id']))['status'],'forbidden')
  with calendar_scope({'actor':'owner','read':True,'write':True}):
   await self.w.handle('cancel '+row['id']);self.assertEqual(self.w.jobs()[0]['state'],'cancelled')
   out=await self.w.handle('deploy '+row['id']);self.assertIn('independently reviewed',out['message'])
 async def test_conversation_cancels_background_work_without_erasing_stage(self):
  row=self.row()
  async def wait():await asyncio.sleep(20)
  self.w.work=asyncio.create_task(wait());await asyncio.sleep(0);self.w.interrupt();await asyncio.gather(self.w.work,return_exceptions=True)
  self.assertTrue(self.w.work.cancelled());self.assertEqual(self.w.jobs()[0]['state'],'selecting')
 async def test_cases_survive_reopen_and_summary_omits_raw_runner_output(self):
  row=self.row();row.update(result={'review_required':True,'phases':{'candidate_suite':{'passed':True,'output':'UNTRUSTED LOG','tests_reported':1}}});self.w.save(row)
  other=DevelopmentWorkspace(self.owner,config=config(),client=self.w.client);self.assertEqual(other.jobs()[0]['id'],row['id']);self.assertNotIn('UNTRUSTED LOG',canonical(other.project()));self.assertFalse(self.store.memories())


class TestActiveProposal(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.line = "STARTUP_POLL_SECONDS=10"
        self.expected = dw.test_recovery_patch(self.line)
        self.monitor = SimpleNamespace(patch_ref=self.expected["reference"],interval=10,trial="armed")
        self.coordinator = SimpleNamespace(provider=object(),inference=AsyncMock(return_value=self.line))

    async def test_fresh_validation_for_every_active_read(self):
        with patch.object(dw,'test_recovery_patch',wraps=dw.test_recovery_patch) as verify:
            for trial in ("armed","verified"):
                self.monitor.trial=trial
                before=vars(self.monitor).copy()
                self.assertEqual(await recovery_proposal(self.coordinator,self.monitor),self.expected)
                self.assertEqual(vars(self.monitor),before)
            self.assertEqual(verify.call_count,2)
            self.coordinator.inference.assert_not_called()

    async def test_no_unverified_reuse(self):
        for changed in (dict(trial="inactive"),dict(trial="pending"),dict(trial="rolled_back"),
                        dict(patch_ref=None),dict(patch_ref="outdated"),dict(interval=5),
                        dict(interval=30),dict(interval="10"),dict(interval=True),None):
            with self.subTest(changed=changed):
                monitor=SimpleNamespace(**{**vars(self.monitor),**changed}) if changed else None
                self.coordinator.inference.reset_mock()
                self.assertEqual(await recovery_proposal(self.coordinator,monitor),self.expected)
                self.coordinator.inference.assert_awaited_once_with(dw.propose_recovery_line,provider=self.coordinator.provider)

    async def test_bad_proposal_cannot_pass(self):
        self.monitor.patch_ref="stale"
        self.coordinator.inference.return_value='STARTUP_POLL_SECONDS=5'
        with self.assertRaises(ValueError):
            await recovery_proposal(self.coordinator,self.monitor)

    async def test_rejected_when_validation_fails(self):
        with patch.object(dw,'test_recovery_patch',side_effect=ValueError('changed source')):
            with self.assertRaises(ValueError):
                await recovery_proposal(self.coordinator,self.monitor)
        self.coordinator.inference.assert_awaited_once()

    async def test_no_automatic_activity_on_pending_or_rolled_back(self):
        self.coordinator.inference.side_effect=TimeoutError()
        for trial in ("pending","rolled_back"):
            self.monitor.trial=trial
            original=vars(self.monitor).copy()
            with self.assertRaises(TimeoutError):
                await recovery_proposal(self.coordinator,self.monitor)
            self.assertEqual(vars(self.monitor),original)


class StartupClaimsTest(unittest.TestCase):
    def test_only_startup_replay_adds_activation_context_and_keeps_source_clause(self):
        from jarvis.providers.local_first_provider import LocalFirstReasoningProvider
        from jarvis.assistant_runtime import wording_step
        from threading import Lock
        from unittest.mock import Mock
        provider=SimpleNamespace(assistant_primary_focus=True,assistant_context_tokens=16384,
                                 policy=SimpleNamespace(model='local'),_post=Mock())
        provider.extract_completion_claims=LocalFirstReasoningProvider.extract_completion_claims.__get__(provider)
        owner=SimpleNamespace(background=SimpleNamespace(slot=Lock()),
                              policy=SimpleNamespace(data={'improvement_proposals':True}))
        answer='Shorter polling is now in use. No outage observed.'
        claim=dict(effect='other',actor='assistant',actor_span=[0,0],clause_id='0')
        provider._post.return_value=dict(done=True,message=dict(content=json.dumps(dict(claims=[claim]))))
        provider.extract_completion_claims(answer)
        ordinary=provider._post.call_args.args[1]
        with patch('jarvis.assistant_runtime.investigation_idle',return_value=True):
            result=wording_step(owner,provider,'claims',answer)
        startup=provider._post.call_args.args[1]
        self.assertEqual(result,[dict(effect='other',quote='Shorter polling is now in use.')])
        self.assertEqual(ordinary['format'],startup['format'])
        self.assertEqual(ordinary['messages'][1],startup['messages'][1])
        self.assertNotIn('activation from permission',ordinary['messages'][0]['content'])
        self.assertIn('activation from permission',startup['messages'][0]['content'])
        self.assertFalse(owner.background.slot.locked())

class SupervisedRepairTests(unittest.TestCase):
    def test_fixed_traces_never_return_local_values(self):
        import inspect,sys
        from jarvis.supervised_repairs import _examples,examples_for
        for f,_,markers in _examples():
            trace=examples_for(inspect.getsource(f))
            self.assertEqual(trace['events'][-1]['event'],'return')
            for event in trace['events']:
                for ids in event['matches'].values():
                    self.assertTrue(all(type(i) is int and 0<=i<len(markers) for i in ids))
        self.assertIsNone(examples_for('def untrusted(): raise RuntimeError()'))
        self.assertIsNone(sys.gettrace())

    def test_trace_cleanup_on_error(self):
        import sys
        from jarvis.supervised_repairs import _capture
        def broken():
            raise ValueError('fixture')
        with self.assertRaises(ValueError):_capture(broken,(),['item'])
        self.assertIsNone(sys.gettrace())

    def test_repeat_and_flagged_proposals_held(self):
        from jarvis.supervised_repairs import SupervisedWorkspace
        with tempfile.TemporaryDirectory() as root:
            w=object.__new__(SupervisedWorkspace)
            w.source_root=Path(root)
            path=w.source_root/'jarvis/workshop_fixture.py'
            path.parent.mkdir()
            path.write_text(SOURCE,encoding='utf8')
            for new,failed in [('return  "".join(items)',None),('return eval("0")',None),
                               ('return (", ".join(items))',dict(old=candidate()['old'],new='return ", ".join(items)'))]:
                row=dict(scope='fixture',inspection=dict(version='0.45.230'),patch=dict(candidate(),new=new),failed_attempt=failed)
                w.prepare_submission(row)
                self.assertEqual(row['state'],'needs_review')

    def test_release_requires_fresh_owner_exact_code_and_replay(self):
        from jarvis.supervised_repairs import verified_release,review_fingerprint
        before='def join_words(values):\n    return "".join(values)\n'
        before+=''.join('def '+s+'(): pass\n' for s in ('kit_item','usual_preparation','activity_name'))
        rel='src/jarvis/preparation_wording.py'
        change=dict(path=rel,symbol='join_words',module_sha256=sha(before),
                    old='return "".join(values)',new='return ", ".join(values)',test_source=TEST)
        base=make_snapshot({rel:before},'0.45.229','a'*40)
        applied=apply_candidate(base,'preparation',change)
        digest=applied['candidate_sha256']
        def phase(n,ok):return dict(tests_reported=n,passed=ok,exit_code=int(not ok),assertion_failure=not ok)
        phases=dict(original_suite=phase(3,True),original_regression=phase(1,False),candidate_suite=phase(4,True))
        row=dict(id='W'+'a'*12,scope='preparation',snapshot=base['digest'],mode='investigate',owner=sha('sam'),
                 patch=change,state='review_required',inspection=dict(version=base['version']),diff=applied['diff'],
                 local_risk_flags=[],result=dict(candidate_sha256=digest,complete=True,regression_demonstrated=True,
                 risk_flags=[],phases=phases,snapshot=base['digest']))
        fp=review_fingerprint(row)
        row.update(review_fingerprint=fp,review_decision=dict(fingerprint=fp,decision='approved'))
        release=dict(version='0.45.230',commit='b'*40,reviewed_by='Codex')
        proof=dict(original_source=before,release=release,candidate=digest,fingerprint=fp,verified_install=True,
                   rollback_verified=True,replay=dict(commit='b'*40,candidate=digest,test=sha(TEST),passed=True,count=1))
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/rel[4:]
            path.parent.mkdir()
            path.write_text(applied['files'][rel],encoding='utf8')
            self.assertEqual(verified_release(row,proof,Path(root)),release)
            import sqlite3
            from jarvis import supervised_repairs as sr
            from contextlib import closing
            with closing(sqlite3.connect(':memory:')) as db:
                db.execute('CREATE TABLE assistant_state(key TEXT PRIMARY KEY,value TEXT)')
                db.execute('INSERT INTO assistant_state VALUES (?,?)',('development_job:'+row['id'],canonical(row)))
                with patch.object(sr,'__file__',str(path)):
                    with self.assertRaises(ValueError):sr.confirm_release(db,row['id'],dict(proof,replay={}))
                    self.assertEqual(json.loads(db.execute('SELECT value FROM assistant_state').fetchone()[0]),row)
                    sr.confirm_release(db,row['id'],proof)
                    with self.assertRaises(ValueError):sr.confirm_release(db,row['id'],proof)
                done=json.loads(db.execute('SELECT value FROM assistant_state').fetchone()[0])
                view=object.__new__(sr.SupervisedWorkspace)
                view.config=None
                card=view.public(done)
                self.assertFalse(card['review_required'])
                self.assertIn('0.45.230',card['summary'])
                self.assertEqual(done['review_decision'],row['review_decision'])
            for bad in [dict(row,review_decision={}),dict(row,owner='another'),dict(row,state='released'),
                        dict(row,review_decision=dict(fingerprint=fp,decision='declined'))]:
                with self.assertRaises(ValueError):verified_release(bad,proof,Path(root))
            for bad in [dict(proof,verified_install=False),dict(proof,rollback_verified=False),
                        dict(proof,replay={}),dict(proof,release=dict(release,commit='e'*40))]:
                with self.assertRaises(ValueError):verified_release(row,bad,Path(root))
            path.write_text(before,encoding='utf8')
            with self.assertRaises(ValueError):verified_release(row,proof,Path(root))


class LocalTraceIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_original_line_and_synthetic_trace_reach_model(self):
        import inspect
        from jarvis.supervised_repairs import SupervisedWorkspace
        from jarvis.companion_read_context import duration_quotes
        source=inspect.getsource(duration_quotes)
        workspace=object.__new__(SupervisedWorkspace)
        old=source.splitlines()[1]
        config=dict(properties=dict(old={},new={},summary={}))
        with patch.object(DevelopmentWorkspace,'model',new_callable=AsyncMock) as model:
            model.return_value=dict(old=old,new='return []',summary='Fictional')
            result=await workspace.model('Draft',dict(function=source),config)
            _,data,schema=model.await_args.args
            self.assertIn(old,schema['properties']['old']['enum'])
            self.assertIn('synthetic_example',data)
            self.assertEqual(result['new'],old[:len(old)-len(old.lstrip())]+'return []')
            await workspace.model('Draft',dict(function='untrusted'),config)
            self.assertNotIn('synthetic_example',model.await_args.args[1])
