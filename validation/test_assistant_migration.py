"""Behaviour/authority boundaries for the new coordinator, never physical actions."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock,AsyncMock

from jarvis.assistant_protocol import Session,ToolError,validate,result
from jarvis.assistant_runtime import AssistantCoordinator
from jarvis.assistant_tools import AssistantTools
from jarvis.calendar_context import calendar_scope
from jarvis.companion import Companion,CompanionPolicy
from jarvis.companion_store import CompanionStore
from jarvis.documentation_catalog import DocumentationCatalog
import test_assistant_issues as issues_fixture


def call(name,args):
    if name=='finish':
        args={**{'basis':'household' if args.get('evidence_handles') else 'general','presentation':'none',
            'clarification':False,'evidence_handles':[],'receipt_handles':[],'focus_event_handles':[],'focus_member_ids':[]},**args}
    return {'message':{'role':'assistant','content':'','tool_calls':[{'function':{'name':name,'arguments':args}}]},
            'model':'fixture','provider':'fixture','prompt_tokens':10,'output_tokens':10,'seconds':0}


class ScriptedProvider:
    def __init__(self,steps):self.steps=list(steps);self.calls=[]
    def tool_chat(self,**kw):
        self.calls.append(deepcopy(kw))
        step=self.steps.pop(0)
        return step(kw) if callable(step) else step
    def admit_assistant_operation(self,**kw):return {'allowed':True,'reason':'requested'}


class ProtocolTests(unittest.TestCase):
    def test_result_pages_keep_first_records_and_defer_the_provider_cursor(self):
        state=Session(('pages',),0)
        rows=[{'number':n,'text':'item '*130} for n in range(25)]
        value=result({'records':rows,'cursor':'source-page-two'})
        found=[]
        while True:
            page=AssistantTools.page(value,state)
            self.assertLess(len(json.dumps(page)),7000)
            found.extend(page['data'].get('records',[]))
            cursor=page['coverage'].get('page_handle')
            if not cursor:
                self.assertEqual(page['data']['cursor'],'source-page-two');break
            self.assertNotIn('cursor',page['data']);value=state.get(cursor,'page')
        self.assertEqual(found,rows)

    def test_large_source_text_has_exact_retrievable_continuations(self):
        state=Session(('text',),0);text='Long notes: '+('detail '*2000)
        page=AssistantTools.page(result({'notes':text}),state)
        ref=page['data']['notes'];self.assertTrue(ref['preview_is_partial'])
        handle=ref['full_text_page_handle'];parts=[]
        while handle:
            row=state.get(handle,'page');self.assertLess(len(json.dumps(row)),7000)
            parts.append(row['data']['text']);handle=row['data']['next_page_handle']
        self.assertEqual(''.join(parts),text)

    def test_unknown_nested_arguments_and_boolean_numbers_are_rejected(self):
        for value,schema in (({'unexpected':1},{'type':'object','properties':{},'additionalProperties':False}),
                             (True,{'type':'integer'}),('2026-11-02T12:00:00',{'type':'string','format':'date-time'})):
            with self.assertRaises(ToolError):validate(value,schema)

    def test_handles_cannot_cross_sessions_or_types(self):
        a,b=Session(('a',),1),Session(('b',),1)
        handle=a.handle('event',{'entity':'calendar.demo','key':'x','revision':'one'})
        with self.assertRaises(ToolError):b.get(handle,'event')
        with self.assertRaises(ToolError):a.get(handle,'receipt')

    def test_long_chat_compacts_orphaned_handles_but_preserves_task_and_pending_chains(self):
        state=Session(('long-chat',),1)
        source=state.handle('source',{'entity':'calendar.demo'})
        event=state.handle('event',{'entity':'calendar.demo','key':'one','revision':'a'})
        pending=state.handle('pending',{'target':source})
        state.tasks=[{'events':[{'handle':event}]}];state.pending[pending]={'target':source}
        old=state.handle('page',{'old':True})
        for n in range(400):state.handle('page',{'discardable':n})
        state.compact_handles()
        self.assertLessEqual(len(state.handles),300)
        for h in (source,event,pending):self.assertIn(h,state.handles)
        self.assertNotIn(old,state.handles)
        state.handle('statement',{'text':'A fresh follow-up'})

    def test_document_search_and_paging_keep_revision_and_full_sections(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'docs.json'
            row={'id':'r1','path':'docs/rehearsal.md','revision':'one','status':'current','authority':'reference_data',
                 'lines':['# Calendar rehearsal']+['Line '+str(i) for i in range(200)]}
            path.write_text(json.dumps({'schema_version':1,'documents':[row]}),encoding='utf-8')
            docs=DocumentationCatalog(path);state=Session(('a',),1)
            found=docs.search('rehearsal',state)['data']['matches'][0]
            page=docs.read(found['document_handle'],state)
            self.assertEqual(page['data']['start_line'],1)
            continuation=page['data']['cursor'];self.assertTrue(continuation)
            rest=docs.read(found['document_handle'],state,cursor=continuation)
            self.assertEqual(rest['data']['start_line'],int(continuation)+1)
            row['revision']='two';path.write_text(json.dumps({'schema_version':1,'documents':[row]}),encoding='utf-8')
            with self.assertRaises(ToolError):docs.read(found['document_handle'],state)

    def test_long_document_line_is_fully_retrievable_without_oversized_result(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'docs.json'
            content='Long reference '+('details '*1800)
            row={'id':'long','path':'docs/long.md','revision':'one','status':'current','authority':'reference_data','lines':[content,'Final line']}
            path.write_text(json.dumps({'schema_version':1,'documents':[row]}),encoding='utf-8')
            docs=DocumentationCatalog(path);state=Session(('one',),1)
            handle=docs.search('reference',state)['data']['matches'][0]['document_handle']
            cursor='';parts=[]
            while True:
                page=docs.read(handle,state,cursor=cursor)
                self.assertLess(len(json.dumps(page)),7000)
                parts.extend(page['data']['lines']);cursor=page['data']['cursor']
                if not cursor:break
            self.assertEqual(''.join(parts),content+'Final line')

    def test_larger_document_pages_preserve_exact_text_and_legacy_defaults(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'docs.json'
            lines=['Reference line '+str(n)+': '+('keep the selected source revision. '*2) for n in range(181)]
            row={'id':'guide','path':'docs/guide.md','revision':'one','status':'current',
                 'authority':'reference_data','lines':lines}
            path.write_text(json.dumps({'schema_version':1,'documents':[row]}),encoding='utf-8')
            for docs,maximum,pages in ((DocumentationCatalog(path),7000,3),
                    (DocumentationCatalog(path,page_characters=10000,page_lines=160),16000,2)):
                state=Session(('pages',),1)
                handle=docs.search('guide',state)['data']['matches'][0]['document_handle']
                cursor='';received=[];count=0
                while True:
                    page=docs.read(handle,state,cursor=cursor);count+=1
                    self.assertLess(len(json.dumps(page)),maximum)
                    self.assertEqual(page['data']['start_line'],len(received)+1)
                    received.extend(page['data']['lines']);cursor=page['data']['cursor']
                    if not cursor:break
                self.assertEqual(received,lines);self.assertEqual(count,pages)
            row['lines']=['Long source '+('quoted details '*1600),'Final line']
            path.write_text(json.dumps({'schema_version':1,'documents':[row]}),encoding='utf-8')
            docs=DocumentationCatalog(path,page_characters=10000,page_lines=160);state=Session(('long',),1)
            handle=docs.search('source',state)['data']['matches'][0]['document_handle']
            cursor='';received=[]
            while True:
                page=docs.read(handle,state,cursor=cursor)
                self.assertLess(len(json.dumps(page)),16000)
                received.extend(page['data']['lines']);cursor=page['data']['cursor']
                if not cursor:break
            self.assertEqual(''.join(received),''.join(row['lines']))

    def test_document_page_configuration_is_bounded(self):
        for values in ({'page_characters':0},{'page_characters':10001},{'page_characters':True},
                {'page_characters':9000.5},{'page_lines':0},{'page_lines':161},{'page_lines':False}):
            with self.subTest(values=values),self.assertRaises(ValueError):DocumentationCatalog('unused',**values)

    def test_escaped_document_lines_stay_plain_text_within_the_actual_packet_budget(self):
        from jarvis.assistant_request_plan import complete_document
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'docs.json';content=('\\\"\t'*6500)+'END'
            row={'id':'escaped','path':'docs/escaped.md','revision':'one','status':'current',
                'authority':'reference_data','lines':[content,'Final line']}
            path.write_text(json.dumps({'schema_version':1,'documents':[row]}),encoding='utf-8')
            for chars,lines,maximum in ((5500,80,7000),(10000,160,16000)):
                state=Session(('escaped',),1);docs=DocumentationCatalog(path,page_characters=chars,page_lines=lines)
                handle=docs.search('escaped',state)['data']['matches'][0]['document_handle']
                cursor='';received=[];observations=[]
                while True:
                    page=docs.read(handle,state,cursor=cursor)
                    self.assertLess(len(json.dumps(page,ensure_ascii=False)),maximum)
                    received.extend(page['data']['lines']);cursor=page['data']['cursor']
                    observations.append({'tool':'docs_read',**page})
                    if not cursor:break
                self.assertEqual(''.join(received),content+'Final line')
                self.assertTrue(complete_document(observations))

    def test_document_search_labels_clipped_excerpts_and_the_actual_source_extent(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'docs.json'
            row={'id':'manual','path':'docs/manual.md','revision':'one','status':'current','authority':'reference_data',
                'lines':['# Manual']+['Manual step '+str(n)+': '+('keep the source record. '*8) for n in range(100)]}
            path.write_text(json.dumps({'schema_version':1,'documents':[row]}),encoding='utf-8')
            docs=DocumentationCatalog(path);state=Session(('one',),1)
            found=docs.search('manual',state)
            first=found['data']['matches'][0]
            self.assertEqual(first['document_line_count'],101);self.assertEqual(first['section_end_line'],45)
            self.assertTrue(first['excerpt_is_partial']);self.assertEqual(len(first['excerpt']),800)
            self.assertEqual(first['read_more_tool'],'docs_read');self.assertIn('previews only',found['coverage']['scope'])
            page=docs.read(first['document_handle'],state)
            self.assertTrue(page['data']['cursor']);self.assertEqual(page['coverage']['total_lines'],101)


class CoordinatorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.fixture=issues_fixture.HouseholdFixture();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.owner=self.fixture.a
        self.state=None

    async def run_turn(self,steps,text='What does Mia have next Monday?',actor='a',read=True,write=True,key='new'):
        self.provider=ScriptedProvider(steps);self.owner.provider=self.provider
        self.runtime=AssistantCoordinator(self.owner)
        async def forbidden_legacy():raise AssertionError('New path called a legacy language router')
        with calendar_scope({'actor':actor,'read':read,'write':write}):
            out=await self.runtime.process(forbidden_legacy(),text,key,'phone')
        self.state=next(iter(self.runtime.sessions.values()),None)
        return out

    async def test_shared_knowledge_voice_relevance_changes_keep_the_same_authenticated_chat(self):
        from jarvis.household_speaker import current_speaker,SpeakerReference
        self.owner.profile._data['sharing_policy'].update(directory_enabled=True,
            knowledge_access={'mode':'shared_household','source':'Household instruction','recorded_on':'2026-11-04'})
        runtime=AssistantCoordinator(self.owner)
        self.addAsyncCleanup(runtime.close)
        with calendar_scope({'actor':'account','read':True,'write':False}):
            first=None
            for member in ('benny',None,'linda'):
                token=current_speaker.set(SpeakerReference(member,'voice_match' if member else 'unknown'))
                try:
                    binding,state=runtime.state('one-chat','satellite')
                    if first is None:
                        first=state;state.tasks=[{'subject':'Mia rehearsal'}]
                    self.assertIs(state,first)
                    self.assertEqual(state.tasks,[{'subject':'Mia rehearsal'}])
                    system=runtime.system(state)
                    expected=json.dumps({'voice_member':member,'basis':'voice_match' if member else 'unknown',
                        'introduced_member':None},separators=(',',':'))
                    self.assertIn(expected,system)
                finally:current_speaker.reset(token)
            self.assertIsNot(runtime.state('other-chat','satellite')[1],first)
            self.assertIsNot(runtime.state('one-chat','phone')[1],first)
        with calendar_scope({'actor':'another-account','read':True,'write':False}):
            self.assertIsNot(runtime.state('one-chat','satellite')[1],first)
        with calendar_scope({'actor':'account','read':False,'write':False}):
            self.assertIsNot(runtime.state('one-chat','satellite')[1],first)

    async def test_general_answer_is_single_qwen_turn_and_no_legacy_router(self):
        out=await self.run_turn([call('finish',{'answer':'High fidelity aims to reproduce the recording accurately.','evidence_handles':[],'receipt_handles':[],'clarification':False})],text='What is high fidelity audio?')
        self.assertEqual(out['provider'],'qwen_assistant');self.assertEqual(len(self.provider.calls),1)
        self.assertIn('British English',self.provider.calls[0]['messages'][0]['content'])

    async def test_plain_final_retry_preserves_the_draft_without_replaying_its_invalid_private_continuation(self):
        draft='High fidelity reproduces the recording accurately.'
        first={'message':{'role':'assistant','content':draft,'thinking':'PRIVATE_INVALID_FINAL_CONTINUATION'},
            'model':'fixture','provider':'fixture'}
        def repaired(kw):
            self.assertNotIn('PRIVATE_INVALID_FINAL_CONTINUATION',json.dumps(kw['messages']))
            synthetic=kw['messages'][-2]['tool_calls'][0]
            self.assertEqual(synthetic['function']['arguments'],{'answer':draft})
            self.assertEqual(json.loads(kw['messages'][-1]['content'])['error']['code'],'finish_contract_required')
            return call('reply_with_sources',{'answer':draft,'references':[],'response_type':'answer'})
        out=await self.run_turn([first,repaired],text='What is high fidelity audio?')
        self.assertEqual(out['status'],'success');self.assertEqual(out['message'],draft)
        self.assertFalse(self.state.effects);self.assertEqual(len(self.provider.calls),2)
        self.assertTrue(any(t.get('terminal_format_retry')==1 and t.get('discarded_private_continuation') for t in out['assistant_trace']))

    async def test_primary_writing_rules_follow_fresh_source_data_without_becoming_source_facts(self):
        out=await self.run_turn([call('finish',{'answer':'High fidelity reproduces the recording accurately.','evidence_handles':[],'receipt_handles':[],'clarification':False})],text='What is high fidelity audio?')
        self.assertEqual(out['status'],'success')
        system=self.provider.calls[0]['messages'][0]['content']
        self.assertGreater(system.rfind('FINAL WRITING RULES:'),system.index('FRESH SOURCE DATA'))
        self.assertNotIn('FINAL WRITING RULES:',self.runtime.instructions)
        self.assertNotIn('FINAL WRITING RULES:',json.dumps(self.state.turn['source_context']))

    async def test_large_context_exposes_document_reads_during_planning_without_granting_access_or_classifying_text(self):
        self.owner.provider=ScriptedProvider([]);self.owner.provider.assistant_budget_bytes=64000
        runtime=AssistantCoordinator(self.owner)
        state=Session(('account','chat','phone',False,False,None),1)
        state.last_plan={'expires':self.owner.clock()+120,'arguments':{'event_handles':[]}}
        state.awaiting={'operation':'update_meal_plan'}
        for text in ('Read the manual.','What should Mia bring?'):
            state.turn={'text':text,'key':'chat','id':text}
            names={t['function']['name'] for t in runtime.tools.initial(state)}
            self.assertTrue({'docs_search','docs_read','calendar_read'}<=names)
        with calendar_scope({'actor':'account','read':False,'write':False}),self.assertRaises(ToolError):
            await runtime.tools.execute('docs_search',{'query':'manual'},state)
        self.assertFalse(self.owner.provider.calls)
        await runtime.close()

    async def test_unauthenticated_turn_does_not_reach_model(self):
        # CalendarAccess itself correctly rejects malformed actor payloads.
        self.owner.provider=ScriptedProvider([]);runtime=AssistantCoordinator(self.owner)
        async def unused():raise AssertionError()
        out=await runtime.process(unused(),'Hi','chat','phone')
        self.assertEqual(out['status'],'forbidden');self.assertFalse(self.owner.provider.calls)

    async def test_household_read_requires_calendar_read_scope(self):
        out=await self.run_turn([call('household_read',{'member_ids':['mia'],'topics':['all']}),call('finish',{'answer':'Household access is unavailable in this session.','evidence_handles':[],'receipt_handles':[],'clarification':False})],read=False,write=False)
        self.assertEqual(self.state.last_trace[1]['status'],'forbidden')

    async def test_event_followup_uses_original_explicit_date_and_source_handle(self):
        self.owner.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
        self.fixture.client.events['calendar.familiekalender'][0].update(start='2026-11-09T17:30:00+01:00',end='2026-11-09T19:30:00+01:00')
        def answer(kw):
            data=json.loads(kw['messages'][-1]['content'])
            self.assertEqual(data['data']['events'][0]['start'],'2026-11-09T17:30:00+01:00')
            return call('finish',{'answer':'Mia has rehearsal on9November at17:30.','evidence_handles':[data['evidence_handle']],'receipt_handles':[],'clarification':False})
        out=await self.run_turn([call('calendar_search',{'member_ids':['mia'],'start':'2026-11-09T00:00:00+01:00','end':'2026-11-10T00:00:00+01:00'}),answer])
        self.assertIn('9November',out['message']);self.assertEqual(self.state.tasks[0]['start'],'2026-11-09T00:00:00+01:00')

    async def test_unknown_tool_is_recoverable_and_cannot_execute(self):
        def recover(kw):
            data=json.loads(kw['messages'][-1]['content']);self.assertEqual(data['status'],'forbidden')
            return call('finish',{'answer':'That operation is not available.','evidence_handles':[],'receipt_handles':[],'clarification':False})
        out=await self.run_turn([call('run_shell',{'command':'invalid'}),recover]);self.assertEqual(out['status'],'success')

    async def test_source_driven_device_operation_is_checked_against_original_user_words(self):
        seen=[];gateway=SimpleNamespace(request=Mock(),execute_immediate=AsyncMock())
        self.owner.container.home_assistant_action_gateway=gateway
        self.owner.container.proactive_allowed_entities=(*self.owner.container.proactive_allowed_entities,'light.demo')
        def attempt(kw):
            def check(**args):seen.append(args);return {'allowed':False,'reason':'not_requested'}
            self.provider.admit_assistant_operation=check
            state=next(iter(self.runtime.sessions.values()))
            return call('home_action',{'domain':'light','service':'turn_off','entity_handles':[state.handle('entity','light.demo')],'service_data':{}})
        out=await self.run_turn([attempt,call('finish',{'answer':'I have not changed the light.'})],text='What should Mia bring?')
        self.assertEqual(out['status'],'success');gateway.request.assert_not_called();gateway.execute_immediate.assert_not_called()
        self.assertEqual(seen[0]['request'],'What should Mia bring?')
        self.assertEqual(seen[0]['proposal']['entity_targets'],['light.demo'])
        self.assertNotIn('current_source_context',seen[0]);self.assertNotIn('messages',seen[0])

    async def test_speaker_introduction_is_not_authentication_or_memory(self):
        def answer(kw):
            value=json.loads(kw['messages'][-1]['content']);self.assertEqual(value['data']['introduced_member'],'benny')
            return call('finish',{'answer':'Hi Benny.','evidence_handles':[],'receipt_handles':[],'clarification':False})
        await self.run_turn([call('assistant_context',{'operation':'introduce','member_id':'benny','source_quote':'I am Benny'}),answer],text='I am Benny')
        self.assertEqual(self.owner.store.memories(),[]);self.assertEqual(self.state.introduced,'benny')

    async def test_finish_group_waits_for_the_actual_introduction_result(self):
        mixed=call('introduce_speaker',{'member_id':'benny','source_quote':'I am Benny'})
        mixed['message']['tool_calls']+=call('finish',{'answer':'Hi Benny.'})['message']['tool_calls']
        def after(kw):
            state=next(iter(self.runtime.sessions.values()))
            self.assertEqual(state.introduced,'benny')
            self.assertEqual(json.loads(kw['messages'][-1]['content'])['error']['code'],'finish_deferred')
            return call('finish',{'answer':'Hi Benny.'})
        out=await self.run_turn([mixed,after],text='I am Benny')
        self.assertEqual(out['status'],'success');self.assertEqual(self.state.introduced,'benny')
        self.assertFalse(self.owner.store.memories())

    async def test_memory_erase_cancels_the_rest_of_the_old_group_and_its_private_continuation(self):
        from test_companion_memory import store_record
        store_record(self.owner.store,'PRIVATE_ERASED_FIXTURE preference.',subjects=['benny'],topic='music')
        def erase(kw):
            self.owner.coordinator=self.runtime
            found=json.loads(kw['messages'][-1]['content']);target=found['data']['memories'][0]['memory_handle']
            frame=call('forget_detail',{'memory_handle':target})
            frame['message']['thinking']='PRIVATE_ERASED_FIXTURE old private continuation'
            frame['message']['tool_calls']+=call('finish',{'answer':'PRIVATE_ERASED_FIXTURE must not be delivered.'})['message']['tool_calls']
            return frame
        def after(kw):
            self.leak_fields=[(i,[k for k,v in m.items() if 'PRIVATE_ERASED_FIXTURE' in json.dumps(v)]) for i,m in enumerate(kw['messages']) if 'PRIVATE_ERASED_FIXTURE' in json.dumps(m)]
            self.assertNotIn('PRIVATE_ERASED_FIXTURE',json.dumps(kw['messages']))
            return call('finish',{'answer':'That selected detail has been forgotten.'})
        out=await self.run_turn([call('memory_search',{'query':'*','member_ids':['benny']}),erase,after],text='Forget that preference for Benny')
        self.assertEqual(out['status'],'success',{'trace':out.get('assistant_trace'),'leak_fields':getattr(self,'leak_fields',None)});self.assertNotIn('PRIVATE_ERASED_FIXTURE',out['message'])
        self.assertFalse(self.owner.store.memories())

    async def test_no_write_permission_prevents_memory_change(self):
        def answer(kw):
            data=json.loads(kw['messages'][-1]['content']);self.assertEqual(data['status'],'forbidden')
            return call('finish',{'answer':'I cannot save that from this session.','evidence_handles':[],'receipt_handles':[],'clarification':False})
        await self.run_turn([call('memory_change',{'operation':'remember','member_ids':['benny'],'source_quote':'Benny prefers high fidelity.','kind':'preference'}),answer],text='Benny prefers high fidelity.',write=False)
        self.assertEqual(self.owner.store.memories(),[])

    async def test_unknown_memory_subject_requires_qwen_clarification_not_more_write_guesses(self):
        def question(kw):
            self.assertEqual([t['function']['name'] for t in kw['tools']],['reply_with_sources'])
            return call('finish',{'answer':'Whose music preference should I remember?','basis':'clarification',
                'evidence_handles':[],'receipt_handles':[],'clarification':True})
        out=await self.run_turn([call('memory_change',{'operation':'remember','member_ids':['benny'],
            'kind':'preference','source_quote':'I prefer high fidelity.'}),question],text='I prefer high fidelity.')
        self.assertEqual(out['status'],'clarification_required');self.assertFalse(self.owner.store.memories())

    async def test_memory_receipt_is_returned_only_after_existing_store_commit(self):
        def answer(kw):
            value=json.loads(kw['messages'][-1]['content'])
            self.assertEqual(value['status'],'ok')
            receipt=value['receipt']['receipt_handle']
            return call('finish',{'answer':'I have remembered that preference for Benny.','evidence_handles':[],'receipt_handles':[receipt],'clarification':False})
        out=await self.run_turn([call('memory_change',{'operation':'remember','member_ids':['benny'],'source_quote':'Benny prefers high fidelity.','kind':'preference'}),answer],text='Benny prefers high fidelity.')
        self.assertEqual(len(self.owner.store.memories()),1);self.assertEqual(out['assistant_receipts'][0]['effect'],'memory_saved')

    async def test_forged_source_handle_cannot_supply_finish_evidence(self):
        out=await self.run_turn([call('finish',{'answer':'Invented fact','evidence_handles':['evidence_forged'],'receipt_handles':[],'clarification':False})]*8)
        self.assertEqual(out['status'],'unavailable')


if __name__=='__main__':unittest.main()
