"""Long-work completion, cancellation and retained-context boundaries."""
import asyncio
import json
import time
import threading
import unittest

import test_assistant_issues as fixtures
from test_assistant_migration import ScriptedProvider,call
from jarvis.assistant_runtime import AssistantCoordinator
from jarvis.assistant_protocol import Session,ToolError
from jarvis.calendar_context import calendar_scope


class JobTests(unittest.IsolatedAsyncioTestCase):
    def test_source_scope_change_blocks_outstanding_result(self):
        runtime=AssistantCoordinator(self.owner)
        with calendar_scope(dict(actor='a',read=True,write=True)):
            owner=runtime.work_scope(runtime.binding('','a'))
            runtime.work['job']=dict(id='job',owner=owner,deliver_until=time.monotonic()+60,
                                     message='synthetic',question='')
            self.owner.container.proactive_allowed_entities=()
            self.assertNotIn('message',runtime.next_result())

    def test_in_flight_delivery_cannot_be_acknowledged_by_switched_account(self):
        runtime=AssistantCoordinator(self.owner)
        with calendar_scope(dict(actor='a',read=True,write=True)):
            owner=runtime.work_scope(runtime.binding('','a'))
            runtime.work['job']=dict(id='job',owner=owner,deliver_until=time.monotonic()+60,
                                     message='synthetic',question='')
            card=runtime.next_result()
        with calendar_scope(dict(actor='b',read=True,write=True)):
            self.assertEqual(runtime.next_result(card['receipt']),{'pending':False})
            self.assertEqual(runtime.work['job']['ticket'],card['receipt'])
        with calendar_scope(dict(actor='a',read=True,write=True)):
            runtime.next_result(card['receipt'])
            self.assertNotIn('ticket',runtime.work['job'])

    def test_acknowledge_before_collecting_an_earlier_result(self):
        runtime=AssistantCoordinator(self.owner)
        with calendar_scope(dict(actor='a',read=True,write=True)):
            owner=runtime.work_scope(runtime.binding('','a'))
            for key in ('first','second'):
                runtime.work[key]=dict(id=key,owner=owner,deliver_until=time.monotonic()+60,
                                       ticket=key,message=key,question='private')
            self.assertEqual(runtime.next_result('second')['message'],'first')
            self.assertNotIn('ticket',runtime.work['second'])
            self.assertFalse(runtime.work['second']['question'])
            runtime.work['first']['deliver_until']=time.monotonic()-1
            self.assertFalse(runtime.next_result()['pending'])
            self.assertNotIn('ticket',runtime.work['first'])
            self.assertNotIn('first',runtime.work['first']['message'])

    async def test_private_result_delivered_once_only_with_original_authority(self):
        from jarvis.assistant_runtime import _job,private_results
        from jarvis.homeassistant.bridge_server import ConversationBridgeServer
        from types import SimpleNamespace
        runtime=AssistantCoordinator(self.owner)
        runtime.background_after=.01
        runtime.restartable={'home_overview'}
        bridge=SimpleNamespace(_application=SimpleNamespace(container=SimpleNamespace(companion=SimpleNamespace(coordinator=runtime))))
        server=ConversationBridgeServer(bridge,'synthetic',asyncio.get_running_loop())
        release=asyncio.Event()
        async def turn(text,key,source,state):
            state.turn={'home_check':'home_overview','primary_outcomes':[dict(work_need='none',evidence_need='new_sources')]}
            _job.get()['planned']=True
            await release.wait()
            return runtime.reply('synthetic-private-answer')
        runtime.turn=turn
        user=dict(actor='a',read=True,write=True)
        async def get(ack=None,**changes):
            return await server._results(dict(calendar_context=dict(user,**changes),ack=ack))
        with calendar_scope(user):
            token=private_results.set(True)
            try:
                result=await asyncio.wait_for(runtime.process(None,'details','chat','a'),1)
                self.assertTrue(result['assistant_detached'])
                self.assertEqual(await get(),{'pending':True})
                release.set()
                await next(iter(runtime.active.values()))[0]
            finally:
                private_results.reset(token)
                await runtime.close()
        self.assertNotIn('message',await get(actor='b'))
        self.assertNotIn('message',await get(write=False))
        self.assertNotIn('message',await get(read=False,write=False))
        card=await get()
        self.assertEqual(card['message'],'synthetic-private-answer')
        self.assertNotIn('message',await get())
        self.assertTrue((await get(card['receipt'],actor='b')).get('pending') is False)
        self.assertEqual(await get(card['receipt']),{'pending':False})
        self.assertNotIn('message',await get())
        saved,=self.owner.store.db.execute("SELECT value FROM assistant_state WHERE key LIKE 'assistant_work:%'").fetchone()
        self.assertFalse(any(x in saved for x in ('synthetic-private-answer','details',card['receipt'])))

    async def test_retry_only_transient_household_reads_once(self):
        from unittest.mock import AsyncMock
        runtime=AssistantCoordinator(self.owner)
        sources=runtime.tools.sources
        original=getattr(sources.container.home_assistant,'get_states',None)
        state=Session((),0)
        with calendar_scope(dict(actor='a',read=True,write=True)):
            try:
                good=[dict(entity_id=next(iter(sources.allowed)),state='on')]
                for failure,retry,code,count in [(TimeoutError(),good,None,2),
                                                 (TimeoutError(),[],'home_read_exhausted',2),
                                                 (ConnectionError(),ConnectionError(),'home_read_exhausted',2),
                                                 (PermissionError(),good,'home_access_changed',1)]:
                    read=AsyncMock(side_effect=[failure,retry])
                    sources.container.home_assistant.get_states=read
                    if code:
                        with self.assertRaises(ToolError) as error:await sources.checked_states(state)
                        self.assertEqual(error.exception.code,code)
                    else:
                        self.assertEqual(await sources.checked_states(state),good)
                    self.assertEqual(read.await_count,count)
            finally:
                sources.container.home_assistant.get_states=original

    async def test_cancel_before_grant_does_not_duplicate_capacity(self):
        from jarvis.assistant_runtime import ModelSlots
        gate=ModelSlots(1)
        await gate.acquire()
        b,c=[asyncio.create_task(gate.acquire()) for _ in range(2)]
        await asyncio.sleep(0)
        b.cancel()
        gate.release()
        await asyncio.gather(b,c,return_exceptions=True)
        self.assertTrue(c.result())
        self.assertTrue(gate.locked())
        gate.release()
        self.assertEqual(gate._value,1)

    async def test_stop_original_during_parallel_question_and_hide_both_cards(self):
        runtime=AssistantCoordinator(self.owner)
        runtime.background_after=.005
        runtime.soft_deadline=.04
        async def turn(text,key,source,state):
            from jarvis.assistant_runtime import _job
            state.turn={'primary_outcomes':[dict(work_need='none',evidence_need='new_sources')]}
            _job.get()['planned']=True
            await asyncio.Event().wait()
        runtime.turn=turn
        try:
            first=await self.request(runtime,'first')
            second=await self.request(runtime,'second')
            self.assertNotEqual(first['assistant_work_id'],second['assistant_work_id'])
            self.assertFalse(runtime.project(actor='account'))
            self.assertEqual((await self.request(runtime,'stop'))['status'],'cancelled')
            await next(iter(runtime.active.values()))[0]
            self.assertEqual(runtime.work[first['assistant_work_id']]['state'],'cancelled')
            self.assertEqual(runtime.work[second['assistant_work_id']]['state'],'running')
        finally:
            await runtime.close()

    def test_resume_requires_fresh_successful_cited_evidence(self):
        from jarvis.assistant_single_day import AgendaCoordinator
        state=Session((),0)
        read=dict(tool='home_read',status='ok',data=dict(scope='home_overview'),evidence_handle='new')
        state.turn=dict(home_check='home_overview',outcome_observations=[read],evidence_handles=['new'])
        state.last_answer=dict(evidence_handles=['new'])
        self.assertTrue(AgendaCoordinator.confirmed_recheck(state,'home_overview'))
        for change in [dict(error='failed'),dict(status='partial'),dict(data=dict(scope='energy_use')),dict(evidence_handle='old')]:
            state.turn['outcome_observations']=[dict(read,**change)]
            self.assertFalse(AgendaCoordinator.confirmed_recheck(state,'home_overview'))

    async def test_parallel_read_isolates_handles_limits_writes_and_delivers_original(self):
        runtime=AssistantCoordinator(self.owner)
        runtime.background_after=.01
        unblock=asyncio.Event()
        async def turn(text,key,source,state):
            from jarvis.assistant_runtime import _job
            if text=='first':
                state.turn={'primary_outcomes':[dict(work_need='none',evidence_need='new_sources')]}
                _job.get()['planned']=True
                state.introduced='test-first'
                await unblock.wait()
                return runtime.reply('private-answer')
            self.assertFalse(state.introduced)
            with self.assertRaises(ToolError):
                await runtime.admit_tool('home_action',{},state)
            return runtime.reply('second')
        runtime.turn=turn
        first=asyncio.create_task(self.request(runtime,'first'))
        try:
            for _ in range(100):
                if runtime.project():break
                await asyncio.sleep(.005)
            self.assertEqual(runtime.project()[0]['state'],'running')
            self.assertEqual(runtime.slots._value,2)
            self.assertEqual((await self.request(runtime,'new'))['message'],'second')
            self.assertFalse(first.done())
        finally:
            unblock.set()
            result=await first
        self.assertEqual(result['message'],'private-answer')
        saved,=self.owner.store.db.execute("SELECT value FROM assistant_state WHERE key LIKE 'assistant_work:%'").fetchone()
        self.assertNotIn('private-answer',saved)
        self.assertNotIn('first',saved)
        self.assertFalse(runtime.active)
        self.assertEqual(runtime.slots._value,2)

    async def test_model_queue_fairness_and_cancelled_grant(self):
        from jarvis.assistant_runtime import _job,ModelSlots
        gate=ModelSlots(1)
        await gate.acquire()
        order=[]
        async def request(i):
            _job.set(dict(slow=i==0))
            await gate.acquire()
            order.append(i)
            gate.release()
        tasks=[asyncio.create_task(request(i)) for i in range(6)]
        await asyncio.sleep(0)
        gate.release()
        tasks[1].cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        self.assertEqual(order,[2,3,0,4,5])
        self.assertEqual(gate._value,1)

    async def test_interrupted_read_recovery_never_widens_access(self):
        from jarvis.assistant_single_day import AgendaCoordinator
        runtime=AgendaCoordinator(self.owner)
        with calendar_scope({'actor':'a','read':True,'write':True}):
            scope=runtime.work_scope(runtime.binding('old','phone'))
        row=dict(id='job',state='running',owner=scope,check='home_overview',started_at='now')
        runtime.save_work(row)
        runtime=AgendaCoordinator(self.owner)
        for actor,read,write,source,expected in [('a',True,True,'phone',1),('a',False,False,'phone',0),
                ('a',True,False,'phone',0),('b',True,True,'phone',0),('a',True,True,'other',0)]:
            with calendar_scope(dict(actor=actor,read=read,write=write)):
                checks=runtime.unfinished_reads(runtime.binding('new',source))
                self.assertEqual(len(checks),expected)
                if checks:self.assertEqual(checks[0]['state'],'interrupted')
        runtime.work['job']['check']='home_action'
        with calendar_scope({'actor':'a','read':True,'write':True}):
            self.assertFalse(runtime.unfinished_reads(runtime.binding('new','phone')))

    def setUp(self):
        self.f=fixtures.HouseholdFixture();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.owner=self.f.a

    async def request(self,runtime,text='Check this'):
        async def never():raise AssertionError('Legacy router reached')
        with calendar_scope({'actor':'account','read':True,'write':True}):
            return await runtime.process(never(),text,'job-chat','phone')

    async def test_long_request_returns_visible_work_then_stores_actual_final_result(self):
        def delayed(kw):
            time.sleep(.06)
            return call('finish',{'answer':'The checked result is ready.','evidence_handles':[],'receipt_handles':[],'clarification':False})
        self.owner.provider=ScriptedProvider([delayed]);runtime=AssistantCoordinator(self.owner)
        runtime.soft_deadline=.01;runtime.hard_deadline=1
        result=await self.request(runtime)
        self.assertTrue(result['assistant_work']);self.assertIn('Household',result['message'])
        task=next(iter(runtime.active.values()))[0];await task
        self.assertEqual(runtime.project()[0]['state'],'ready')
        self.assertEqual(runtime.project()[0]['message'],'The checked result is ready.')
        self.assertEqual(self.owner.foreground,0)
        self.assertTrue(self.owner.store.db.execute("SELECT 1 FROM assistant_state WHERE key LIKE 'assistant_work:%'").fetchone())

    async def test_native_prompt_uses_provider_capacity_before_legacy_limits(self):
        provider=ScriptedProvider([call('finish',{'answer':'The checked result is ready.'})])
        provider.assistant_budget_bytes=64000
        self.owner.provider=provider;runtime=AssistantCoordinator(self.owner)
        runtime.system=lambda state:'Bounded fixture context. '+('x'*33000)
        out=await self.request(runtime)
        self.assertEqual(out['status'],'success');self.assertEqual(len(provider.calls),1)
        await runtime.close()

    async def test_prior_conversation_survives_when_within_the_selected_model_budget(self):
        def check(kw):
            self.assertIn('The earlier request selected next Monday.',json.dumps(kw['messages']))
            return call('finish',{'answer':'The checked result is ready.'})
        self.owner.provider=ScriptedProvider([check]);self.owner.provider.assistant_budget_bytes=64000
        runtime=AssistantCoordinator(self.owner);runtime.system=lambda state:'Reference context '+('x'*28000)
        with calendar_scope({'actor':'account','read':True,'write':True}):
            _,state=runtime.state('job-chat','phone')
            state.messages=[{'role':'user','content':'The earlier request selected next Monday.'},
                {'role':'assistant','content':'I will keep that date for this rehearsal.'}]
        out=await self.request(runtime,'Back to that rehearsal?')
        self.assertEqual(out['status'],'success');await runtime.close()

    async def test_missing_read_input_can_recover_without_forcing_another_user_question(self):
        def retry(kw):
            error=json.loads(kw['messages'][-1]['content'])['error']
            self.assertFalse(error['requires_user_answer'])
            self.assertTrue(error['input_missing'])
            self.assertIn('household_read',[r['function']['name'] for r in kw['tools']])
            return call('household_read',{'topics':['directory']})
        self.owner.provider=ScriptedProvider([call('household_read',{'topics':['all']}),retry,
            call('finish',{'answer':'The checked directory is available.'})])
        runtime=AssistantCoordinator(self.owner);execute=runtime.tools.execute;attempts=0
        async def missing_once(name,args,state,**kwargs):
            nonlocal attempts
            if name=='household_read':
                attempts+=1
                if attempts==1:raise ToolError('missing_read_input','Select an already available topic.',missing=['topic'],needs_user=True)
            return await execute(name,args,state,**kwargs)
        runtime.tools.execute=missing_once
        out=await self.request(runtime,'Use the household directory.')
        self.assertEqual(out['status'],'success',out)
        self.assertEqual(attempts,2)
        self.assertFalse(next(iter(runtime.sessions.values())).awaiting)
        await runtime.close()

    async def test_missing_memory_subject_still_blocks_writes_until_named(self):
        def ask(kw):
            error=json.loads(kw['messages'][-1]['content'])['error']
            self.assertTrue(error['requires_user_answer'])
            self.assertEqual([r['function']['name'] for r in kw['tools']],['reply_with_sources'])
            return call('finish',{'answer':'Whose preference should I remember?','clarification':True})
        text='I prefer high fidelity music.'
        self.owner.provider=ScriptedProvider([call('remember_detail',{'source_quote':text,'kind':'preference'}),ask])
        runtime=AssistantCoordinator(self.owner)
        out=await self.request(runtime,text)
        self.assertEqual(out['status'],'clarification_required',out)
        self.assertEqual(self.owner.store.memories(),[])
        self.assertEqual(next(iter(runtime.sessions.values())).awaiting['operation'],'remember_detail')
        await runtime.close()

    async def test_private_tool_continuation_is_used_only_within_the_current_turn(self):
        first=call('household_read',{'member_ids':['mia'],'topics':['all']})
        first['message']['thinking']='PRIVATE_NATIVE_CONTINUATION_FIXTURE'
        def continuation(kw):
            self.assertTrue(any(m.get('thinking')=='PRIVATE_NATIVE_CONTINUATION_FIXTURE' for m in kw['messages']))
            return call('finish',{'answer':'Her checked facts are available.'})
        self.owner.provider=ScriptedProvider([first,continuation]);runtime=AssistantCoordinator(self.owner)
        out=await self.request(runtime)
        self.assertEqual(out['status'],'success')
        self.assertNotIn('PRIVATE_NATIVE_CONTINUATION_FIXTURE',json.dumps(out))
        self.assertNotIn('PRIVATE_NATIVE_CONTINUATION_FIXTURE',json.dumps(next(iter(runtime.sessions.values())).messages))
        self.assertNotIn('PRIVATE_NATIVE_CONTINUATION_FIXTURE',str(self.owner.store.db.execute('SELECT * FROM assistant_state').fetchall()))
        await runtime.close()

    async def test_measured_token_pressure_defers_schemas_and_preserves_the_current_request(self):
        from jarvis.providers.local_first_provider import AssistantContextCapacityError
        seen=[]
        def full(kw):
            seen.extend(t['function']['name'] for t in kw['tools'])
            raise AssistantContextCapacityError(15000,16384)
        def recovered(kw):
            self.assertLess(len(kw['tools']),len(seen))
            self.assertIn('Original request about sound',json.dumps(kw['messages']))
            self.assertIn('capabilities_list',[t['function']['name'] for t in kw['tools']])
            return call('finish',{'answer':'High fidelity aims to reproduce the recording accurately.'})
        self.owner.provider=ScriptedProvider([full,recovered]);self.owner.provider.assistant_budget_bytes=64000
        runtime=AssistantCoordinator(self.owner);runtime.system=lambda state:'Reference context '+('x'*18000)
        out=await self.request(runtime,'Original request about sound')
        self.assertEqual(out['status'],'success',out)
        self.assertTrue(any(r.get('context_margin_retry')==1 and r['frame_accepted'] is False for r in out['assistant_trace']))
        await runtime.close()

    async def test_invalid_undiscovered_signature_loads_the_real_schema_for_recovery(self):
        selected=[]
        def invalid(kw):
            value=json.loads(kw['messages'][-1]['content'])
            selected.append(value['data']['events'][0]['event_handle'])
            return call('preparation_read',{'event_handles':json.dumps(selected)})
        def recover(kw):
            schema=next(t for t in kw['tools'] if t['function']['name']=='preparation_read')
            self.assertEqual(schema['function']['parameters']['properties']['event_handles']['type'],'array')
            self.assertIn('No operation ran',kw['messages'][-1]['content'])
            return call('preparation_read',{'event_handles':selected})
        self.owner.provider=ScriptedProvider([call('calendar_weekday',{'weekday':'Thursday','occurrence':'this_week','member_ids':['mia']}),
            invalid,recover,call('finish',{'answer':'Bring the instrument and sheet music.'})])
        runtime=AssistantCoordinator(self.owner)
        out=await self.request(runtime,'What should Mia bring on Thursday?')
        self.assertEqual(out['status'],'success',out)
        calls=[t for t in out['assistant_trace'] if t.get('tool')=='preparation_read']
        self.assertEqual([t['status'] for t in calls],['conflict','ok'])
        await runtime.close()

    async def test_waiting_for_native_work_cannot_borrow_another_account_result(self):
        def delayed(kw):
            time.sleep(.04)
            return call('finish',{'answer':'The actual private test result.'})
        self.owner.provider=ScriptedProvider([delayed]);runtime=AssistantCoordinator(self.owner)
        runtime.soft_deadline=.001;runtime.hard_deadline=1
        first=await self.request(runtime)
        with calendar_scope({'actor':'other','read':True,'write':True}):
            self.assertIsNone(await runtime.wait_work(first['assistant_work_id'],'job-chat','phone',timeout_seconds=.01))
        with calendar_scope({'actor':'account','read':True,'write':True}):
            actual=await runtime.wait_work(first['assistant_work_id'],'job-chat','phone',timeout_seconds=1)
        self.assertEqual(actual['message'],'The actual private test result.')
        with calendar_scope({'actor':'account','read':False,'write':False}):
            self.assertIsNone(await runtime.wait_work(first['assistant_work_id'],'job-chat','phone',timeout_seconds=.01))
        with calendar_scope({'actor':'other','read':True,'write':True}):
            self.assertIsNone(await runtime.wait_work(first['assistant_work_id'],'job-chat','phone',timeout_seconds=.01))
        await runtime.close()

    async def test_memory_invalidation_clears_persisted_derived_work_answers(self):
        def delayed(kw):
            time.sleep(.04)
            return call('finish',{'answer':'A retained preference appeared in this derived answer.'})
        self.owner.provider=ScriptedProvider([delayed]);runtime=AssistantCoordinator(self.owner)
        runtime.soft_deadline=.001;runtime.hard_deadline=1
        await self.request(runtime)
        await next(iter(runtime.active.values()))[0]
        self.assertTrue(runtime.work)
        state=next(iter(runtime.sessions.values()))
        state.last_plan={'arguments':{'source_quote':'PRIVATE_PLAN_CANARY'}}
        plan_handle=state.handle('plan',{'arguments':{'source_quote':'PRIVATE_PLAN_HANDLE_CANARY'}})
        runtime.persist(state)
        self.assertNotIn('PRIVATE_PLAN_CANARY',str(self.owner.store.db.execute('SELECT value FROM assistant_state').fetchall()))
        runtime.invalidate_memory_context()
        self.assertFalse(runtime.work)
        self.assertFalse(state.last_plan)
        self.assertNotIn(plan_handle,state.handles)
        self.assertFalse(self.owner.store.db.execute("SELECT 1 FROM assistant_state WHERE key LIKE 'assistant_work:%'").fetchone())
        await runtime.close()

    async def test_completed_answer_racing_with_memory_invalidation_is_not_delivered(self):
        runtime=AssistantCoordinator(self.owner)
        async def raced(*args):
            out=runtime.reply('The erased preference.',assistant_knowledge_generation=runtime.knowledge_generation)
            runtime.invalidate_memory_context()
            return out
        runtime.turn=raced
        out=await self.request(runtime)
        self.assertEqual(out['status'],'unavailable');self.assertNotIn('erased preference',out['message'])
        await runtime.close()

    async def test_stop_cancels_pending_model_result_without_claiming_undo(self):
        def delayed(kw):
            time.sleep(.08)
            return call('finish',{'answer':'A late reply that must not be delivered.','evidence_handles':[],'receipt_handles':[],'clarification':False})
        self.owner.provider=ScriptedProvider([delayed]);runtime=AssistantCoordinator(self.owner)
        runtime.soft_deadline=.005;runtime.hard_deadline=1
        await self.request(runtime)
        task=next(iter(runtime.active.values()))[0]
        result=await self.request(runtime,'Stop')
        self.assertEqual(result['status'],'cancelled');await task
        self.assertNotIn('A late reply',runtime.project()[0]['message'])
        self.assertEqual(runtime.project()[0]['state'],'cancelled')
        self.assertEqual(self.owner.foreground,0)

    async def test_cancelled_inference_keeps_its_worker_slot_until_http_call_returns(self):
        runtime=AssistantCoordinator(self.owner);release=threading.Event();lock=threading.Lock()
        active=0;maximum=0;started=0
        def blocked():
            nonlocal active,maximum,started
            with lock:active+=1;started+=1;maximum=max(maximum,active)
            release.wait(2)
            with lock:active-=1
            return 'ready'
        first=[asyncio.create_task(runtime.inference(blocked)) for _ in range(6)]
        try:
            for _ in range(100):
                if started==2:break
                await asyncio.sleep(.005)
            self.assertEqual(started,2)
            for task in first:task.cancel()
            await asyncio.gather(*first,return_exceptions=True)
            next_call=asyncio.create_task(runtime.inference(blocked))
            await asyncio.sleep(.03)
            self.assertEqual(started,2);self.assertEqual(len(runtime.inferences),2)
            release.set();self.assertEqual(await asyncio.wait_for(next_call,1),'ready')
            self.assertEqual(maximum,2)
        finally:
            release.set();await runtime.close()

    async def test_interrupted_restart_work_is_not_reported_complete(self):
        row={'id':'interrupted','scope':'a','state':'running','announced':True,'started_at':'2026-11-02T12:00:00+00:00','question':'A check','message':'Checking'}
        with self.owner.store.db:self.owner.store.db.execute('INSERT INTO assistant_state VALUES (?,?)',('assistant_work:interrupted',json.dumps(row)))
        runtime=AssistantCoordinator(self.owner)
        self.assertEqual(runtime.project()[0]['state'],'interrupted')
        self.assertIn('no completion',runtime.project()[0]['message'])

    async def test_dashboard_projects_only_requesting_account_and_current_entity_scope(self):
        from jarvis.assistant_protocol import digest
        runtime=AssistantCoordinator(self.owner)
        runtime.work['one']={'id':'one','scope':'chat','actor_scope':digest('account'),
            'read_scope':digest(sorted(self.owner.container.proactive_allowed_entities)),
            'state':'ready','question':'My query','message':'My result','started_at':'now'}
        self.assertEqual(len(runtime.project(actor='account')),1)
        self.assertEqual(runtime.project(actor='other'),[])
        self.owner.container.proactive_allowed_entities=()
        self.assertEqual(runtime.project(actor='account'),[])

    async def test_plain_completed_chat_does_not_persist_raw_transcript(self):
        answer='A fictional general answer about sound.'
        self.owner.provider=ScriptedProvider([call('finish',{'answer':answer,'evidence_handles':[],'receipt_handles':[],'clarification':False})])
        runtime=AssistantCoordinator(self.owner)
        await self.request(runtime,'A fictional ordinary question')
        rows=[r[0] for r in self.owner.store.db.execute("SELECT value FROM assistant_state WHERE key LIKE 'assistant_dialogue:%' OR key LIKE 'assistant_work:%'")]
        self.assertNotIn(answer,' '.join(rows));self.assertNotIn('A fictional ordinary question',' '.join(rows))

    async def test_credentials_never_reach_model_or_retained_conversation(self):
        provider=ScriptedProvider([]);self.owner.provider=provider;runtime=AssistantCoordinator(self.owner)
        key='sk-'+'FictionalCredentialCanary123456789'
        result=await self.request(runtime,'Use '+key)
        self.assertEqual(result['status'],'forbidden');self.assertFalse(provider.calls)
        self.assertNotIn(key,str(runtime.sessions));self.assertNotIn(key,str(runtime.work))

    async def test_jwt_and_bearer_credentials_never_reach_model(self):
        provider=ScriptedProvider([]);self.owner.provider=provider;runtime=AssistantCoordinator(self.owner)
        key='eyJfictionalheader1234.'+'fictionalPayload1234.'+'fictionalSignature1234'
        out=await self.request(runtime,'Use Bearer '+key)
        self.assertEqual(out['status'],'forbidden');self.assertFalse(provider.calls)

    async def test_changing_read_scope_starts_a_new_bound_context(self):
        runtime=AssistantCoordinator(self.owner)
        with calendar_scope({'actor':'account','read':True,'write':True}):
            _,first=runtime.state('chat','phone');first.introduced='benny'
            self.owner.container.proactive_allowed_entities=()
            _,second=runtime.state('chat','phone')
        self.assertIsNot(first,second);self.assertIsNone(second.introduced)

    async def test_stable_event_handle_is_reused_across_fresh_observation_timestamps(self):
        state=Session(('one',),0)
        a=state.handle('event',{'entity':'calendar.demo','key':'e','revision':'a','event':{'observed_at':'one'}})
        b=state.handle('event',{'entity':'calendar.demo','key':'e','revision':'a','event':{'observed_at':'two'}})
        self.assertEqual(a,b);self.assertEqual(state.get(a,'event')['event']['observed_at'],'two')


if __name__=='__main__':unittest.main()
