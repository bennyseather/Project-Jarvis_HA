"""The host enforces only primary-declared read and exact-page obligations."""
from copy import deepcopy
import json
import unittest
from unittest.mock import Mock

from jarvis.assistant_request_plan import plan_schema,progress,require_attempts,complete_document,reply_presentation_instruction,permitted_reply_types,resolve_plan_language
from jarvis.assistant_protocol import validate,ToolError
from jarvis.assistant_runtime import AssistantCoordinator
from jarvis.calendar_context import calendar_scope
from test_assistant_migration import ScriptedProvider,call
import test_assistant_issues as fixtures
from test_assistant_terminal_reply import TerminalTransportTests


def plan(*parts):
    return {'reply_language':'en-GB','requested_presentation':'none','parts':[{'objective':text,'read_tools':names,'document_extent':extent}
        for text,names,extent in parts]}


class PlanTests(unittest.TestCase):
    def test_unread_text_reference_cannot_complete_a_document_line(self):
        observations=[{'tool':'docs_read','status':'ok','data':{'path':'docs/escaped.md','revision':'one',
            'start_line':1,'lines':[{'preview':'Excerpt','full_text_page_handle':'page_unread'}],'cursor':''},
            'coverage':{'total_lines':1}}]
        self.assertFalse(complete_document(observations))

    def test_keep_language_is_explicit_primary_data_and_requires_a_known_previous_choice(self):
        value=plan(('Use the selected appointment',[],'none'));value['reply_language']='same_as_previous'
        with self.assertRaises(ToolError):validate(value,plan_schema([]))
        validate(value,plan_schema([],'en-GB'))
        self.assertEqual(resolve_plan_language(value,'en-GB')['reply_language'],'en-GB')
        self.assertEqual(value['reply_language'],'same_as_previous')
        with self.assertRaises(ToolError):resolve_plan_language(value,None)
    def test_requested_presentation_is_primary_declared_with_an_honest_blocked_source_reply(self):
        value=plan(('Show all league standings',['football_read'],'none'))
        value['requested_presentation']='table';validate(value,plan_schema(['football_read']))
        self.assertEqual(permitted_reply_types(value,[]),['table','ask_user'])
        self.assertIn('every source record',reply_presentation_instruction(value))
        self.assertEqual(permitted_reply_types(value,[{'tool':'football_read','status':'unavailable'}]),['table','ask_user','answer'])
        value['requested_presentation']='invented'
        with self.assertRaises(ToolError):validate(value,plan_schema(['football_read']))

    def test_non_document_table_cannot_declare_an_impossible_document_obligation(self):
        schema=plan_schema(['football_read','docs_read'])
        good=plan(('Read the full league table',['football_read'],'none'))
        validate(good,schema)
        bad=deepcopy(good);bad['parts'][0]['document_extent']='full_document'
        with self.assertRaises(ToolError):validate(bad,schema)
        validate(plan(('Read all the runbook',['docs_read'],'full_document')),schema)
        with self.assertRaises(ToolError):validate('value',{'oneOf':[{'type':'string'},{'type':'string'}]})
    def test_goal_decomposition_and_sources_are_explicit_model_choices(self):
        schema=plan_schema(['calendar_weekday','docs_read'])
        value=plan(('Read the complete manual',['docs_read'],'full_document'),
                   ('Check next Monday',['calendar_weekday'],'none'))
        validate(value,schema)
        with self.assertRaises(ToolError):require_attempts(value,[])
        self.assertEqual([r['read_status'] for r in progress(value,[])],['pending','pending'])
        invalid=deepcopy(value);invalid['parts'][0]['read_tools']=['home_action']
        with self.assertRaises(ToolError):validate(invalid,schema)

    def test_general_answer_declares_no_new_read_and_no_host_tool_is_invented(self):
        value=plan(('Explain high fidelity audio',[],'none'))
        require_attempts(value,[]);self.assertEqual(progress(value,[])[0]['read_status'],'ready')

    def test_calendar_contract_wrappers_are_equivalent_but_date_calculation_is_not_source_evidence(self):
        value=plan(('Check Monday',['calendar_read'],'none'))
        require_attempts(value,[{'tool':'calendar_weekday','status':'ok_empty'}])
        with self.assertRaises(ToolError):require_attempts(value,[{'tool':'date_weekday','status':'ok'}])
        require_attempts(value,[{'tool':'calendar_period','status':'unavailable'}])
        self.assertEqual(progress(value,[{'tool':'calendar_period','status':'unavailable'}])[0]['read_status'],'blocked')

    def test_validated_combined_outcome_can_supply_its_own_alternative_reads_and_date_steps(self):
        value=plan(('Prepare the requested unsaved appointment',['calendar_lookup','household_read'],'none'))
        value['parts'][0]['work_tools']=['date_weekday','calendar_change_preview']
        observation={'tool':'calendar_change_preview','status':'needs_confirmation','error':None,
            'data':{'operation_phase':'unsaved_calendar_proposal','calendar_write_performed':False}}
        self.assertEqual(progress(value,[observation])[0]['read_status'],'pending')
        observed=progress(value,[observation],combined_results=True)[0]
        self.assertEqual(observed['read_status'],'ready');self.assertTrue(observed['outcome_result_observed'])
        self.assertEqual(observed['read_tools'],value['parts'][0]['read_tools'])
        require_attempts(value,[observation],combined_results=True)
        for status,error in (('conflict',{'code':'tool_schema_loaded'}),('partial',{'code':'result_requires_narrowing'})):
            bad={**observation,'status':status,'error':error}
            self.assertEqual(progress(value,[bad],combined_results=True)[0]['read_status'],'pending')

    def test_confirmed_new_memory_result_supplies_only_its_own_optional_profile_lookup(self):
        value=plan(('Retain the named music preference',['memory_search'],'none'))
        value['parts'][0]['work_tools']=['remember_detail']
        saved={'tool':'remember_detail','status':'ok','error':None,'data':{
            'saved_count':1,'quote':'Benny prefers high fidelity.','members':['benny']}}
        self.assertEqual(progress(value,[saved])[0]['read_status'],'pending')
        row=progress(value,[saved],combined_results=True)[0]
        self.assertEqual(row['read_status'],'ready')
        self.assertTrue(row['outcome_result_observed'])
        self.assertEqual(row['read_tools'],['memory_search'])
        require_attempts(value,[saved],combined_results=True)
        shared=deepcopy(value);shared['parts'][0]['work_tools']=['remember_household_detail']
        shared['parts'][0]['read_tools']=['household_read']
        actual_shared={**saved,'tool':'remember_household_detail','data':{**saved['data'],'members':[]}}
        require_attempts(shared,[actual_shared],combined_results=True)

    def test_memory_result_does_not_waive_other_outcomes_dates_or_operations(self):
        value=plan(('Retain the preference',['memory_search'],'none'))
        value['parts'][0]['work_tools']=['remember_detail']
        saved={'tool':'remember_detail','status':'ok','error':None,'data':{
            'saved_count':1,'quote':'Benny prefers high fidelity.','members':['benny']}}
        other=deepcopy(value);other['parts'].append({'objective':'Read the current appointments',
            'read_tools':['calendar_lookup'],'work_tools':[],'document_extent':'none'})
        self.assertEqual([row['read_status'] for row in progress(other,[saved],combined_results=True)],['ready','pending'])
        for reads,work,extent in ((['football_read'],['remember_detail'],'none'),
                (['memory_search'],['remember_detail','date_weekday'],'none'),
                (['memory_search'],['remember_detail','calendar_change_preview'],'none'),
                (['docs_read'],['remember_detail'],'full_document')):
            candidate=deepcopy(value);candidate['parts'][0].update(read_tools=reads,work_tools=work,document_extent=extent)
            with self.subTest(reads=reads,work=work),self.assertRaises(ToolError):
                require_attempts(candidate,[saved],combined_results=True)

    def test_failed_draft_or_malformed_memory_result_does_not_complete_profile_reads(self):
        value=plan(('Retain the preference',['memory_search'],'none'))
        value['parts'][0]['work_tools']=['remember_detail']
        saved={'tool':'remember_detail','status':'ok','error':None,'data':{
            'saved_count':1,'quote':'Benny prefers high fidelity.','members':['benny']}}
        invalid=[{**saved,'status':'needs_confirmation','data':{'pending_handle':'pending_fixture'}},
            {**saved,'error':{'code':'memory_not_saved'}},
            {**saved,'status':'partial'},
            *[{**saved,'data':{**saved['data'],**change}} for change in (
                {'saved_count':0},{'saved_count':True},{'quote':''},{'members':[]},{'members':'benny'})]]
        for row in invalid:
            with self.subTest(row=row),self.assertRaises(ToolError):
                require_attempts(value,[row],combined_results=True)

    def test_dated_calendar_content_supplies_its_own_declared_date_arithmetic(self):
        value=plan(('Prepare for the selected Monday',['calendar_lookup'],'none'))
        value['parts'][0]['work_tools']=['date_days_ahead']
        observation={'tool':'calendar_lookup','status':'ok_empty','error':None,'data':{
            'query_scope':{'start':'2026-11-09T00:00:00+01:00','end_exclusive':'2026-11-10T00:00:00+01:00'},'events':[]}}
        self.assertEqual(progress(value,[observation])[0]['read_status'],'pending')
        row=progress(value,[observation],combined_results=True)[0]
        self.assertEqual(row['read_status'],'ready');self.assertTrue(row['date_steps_supplied_by_calendar_read'])
        self.assertNotIn('outcome_result_observed',row)
        require_attempts(value,[observation],combined_results=True)
        # Actual calendar content still cannot execute a separately requested operation.
        value['parts'][0]['work_tools'].append('calendar_change_preview')
        self.assertEqual(progress(value,[observation],combined_results=True)[0]['pending_work_tools'],['calendar_change_preview'])

    def test_profile_errors_and_undated_content_do_not_supply_calendar_date_steps(self):
        value=plan(('Prepare for Monday',['calendar_lookup'],'none'));value['parts'][0]['work_tools']=['date_weekday']
        scope={'start':'2026-11-09T00:00:00+01:00','end_exclusive':'2026-11-10T00:00:00+01:00'}
        for observation in (
                {'tool':'household_read','status':'ok','data':{'query_scope':scope}},
                {'tool':'calendar_lookup','status':'ok','data':{}},
                {'tool':'calendar_lookup','status':'partial','error':{'code':'result_requires_narrowing'},'data':{'query_scope':scope}},
                {'tool':'calendar_lookup','status':'ok','data':{'query_scope':{**scope,'start':'2026-11-09'}}}):
            with self.subTest(observation=observation):
                row=progress(value,[observation],combined_results=True)[0]
                self.assertEqual(row['read_status'],'pending');self.assertEqual(row['pending_work_tools'],['date_weekday'])
        # A separate date-only outcome remains mandatory, even beside another part's calendar read.
        value['parts'].append({'objective':'Resolve a date','read_tools':[],'document_extent':'none','work_tools':['date_weekday']})
        actual={'tool':'calendar_lookup','status':'ok','data':{'query_scope':scope}}
        self.assertEqual([r['read_status'] for r in progress(value,[actual],combined_results=True)],['ready','pending'])

    def test_selected_event_content_supplies_dates_without_a_search_window(self):
        value=plan(('Read the selected rehearsal finish time',['calendar_lookup'],'none'))
        value['parts'][0]['work_tools']=['date_weekday']
        event={'start':'2026-11-09T17:30:00+01:00','end':'2026-11-09T19:30:00+01:00'}
        read={'tool':'calendar_lookup','status':'ok','data':{'events':[event]}}
        require_attempts(value,[read],combined_results=True)
        self.assertTrue(progress(value,[read],combined_results=True)[0]['date_steps_supplied_by_calendar_read'])
        for bad in ({'events':[]},{'events':[{'start':event['start']}]},
                [{'start':event['start'],'end':event['end']}],
                {'events':[{**event,'start':'2026-11-09T17:30:00'}]},
                {'events':[event,{**event,'end':'2026-11-09T16:00:00+01:00'}]}):
            with self.subTest(data=bad),self.assertRaises(ToolError):
                require_attempts(value,[{**read,'data':bad}],combined_results=True)
        with self.assertRaises(ToolError):require_attempts(value,[{**read,'tool':'household_read'}],combined_results=True)

    def test_usual_routine_read_does_not_require_incidental_date_setup_but_keeps_other_work(self):
        value=plan(('Read the usual Friday school finish',['household_read'],'none'))
        value['parts'][0]['work_tools']=['date_days_ahead']
        read={'tool':'household_read','status':'ok','data':{
            'profile_read_scope':{'requested_sections':['school']},'approved_personal_details':{
                'mia':{'school':{'weekly_hours':{'friday':{'end':'12:50'}}}}}}}
        self.assertEqual(progress(value,[read])[0]['read_status'],'pending')
        row=progress(value,[read],combined_results=True)[0]
        self.assertEqual(row['read_status'],'ready');self.assertTrue(row['date_helpers_unneeded_for_usual_routine'])
        self.assertNotIn('date_steps_supplied_by_calendar_read',row)
        value['parts'][0]['work_tools'].append('action_confirm')
        row=progress(value,[read],combined_results=True)[0]
        self.assertEqual(row['pending_work_tools'],['action_confirm'])
        value['parts'][0]['work_tools'].pop()
        value['parts'].append({'objective':'Resolve an independent calendar date','read_tools':[],
            'document_extent':'none','work_tools':['date_days_ahead']})
        self.assertEqual([r['read_status'] for r in progress(value,[read],combined_results=True)],['ready','pending'])
        for bad in ({**read,'data':{}},{**read,'data':{'profile_read_scope':{'requested_sections':['personal']}}},
                {**read,'data':[{'unexpected':'shape'}]},
                {**read,'data':{'profile_read_scope':'school'}},
                {**read,'data':{'profile_read_scope':{'requested_sections':[{},'school']}}},
                {**read,'tool':'memory_search'},{**read,'status':'partial','error':{'code':'invalid_type'}}):
            with self.subTest(bad=bad):self.assertEqual(progress(value,[bad],combined_results=True)[0]['read_status'],'pending')

    def test_a_combined_result_does_not_perform_confirmation_or_complete_another_outcome_or_document(self):
        value=plan(('Prepare a draft',['calendar_lookup'],'none'),('Read all instructions',['docs_read'],'full_document'),
            ('Check tomorrow’s plans',['calendar_lookup'],'none'))
        value['parts'][0]['work_tools']=['calendar_change_preview','action_confirm']
        preview={'tool':'calendar_change_preview','status':'needs_confirmation','error':None}
        rows=progress(value,[preview],combined_results=True)
        self.assertEqual([r['read_status'] for r in rows],['pending','pending','pending'])
        self.assertEqual(rows[0]['pending_work_tools'],['action_confirm'])
        confirmed={'tool':'action_confirm','status':'ok','error':None}
        rows=progress(value,[preview,confirmed],combined_results=True)
        self.assertEqual([r['read_status'] for r in rows],['ready','pending','pending'])
        value['parts'][1]['work_tools']=['action_confirm']
        self.assertEqual(progress(value,[confirmed],combined_results=True)[1]['read_status'],'pending')

    def test_recoverable_work_errors_are_not_completed_calculations(self):
        value=plan(('Calculate the meal and journeys',[],'none'))
        value['parts'][0]['work_tools']=['plan_between_events']
        for code in ('unknown_handle','missing_argument','invalid_union'):
            row={'tool':'plan_between_events','status':'conflict','error':{'code':code}}
            with self.subTest(code=code):
                self.assertEqual(progress(value,[row])[0]['read_status'],'pending')
                self.assertEqual(progress(value,[row],combined_results=True)[0]['read_status'],'pending')
        partial={'tool':'plan_between_events','status':'partial','error':None,
            'data':{'journey_coverage_complete':False,'missing_journey_inputs':['before_dinner']}}
        self.assertEqual(progress(value,[partial],combined_results=True)[0]['read_status'],'ready')

    def test_schema_and_discovery_errors_cannot_complete_or_block_a_source_read(self):
        value=plan(('Read the selected appointment',['calendar_read'],'none'))
        for code,status in (('tool_schema_loaded','conflict'),('appointment_discovery_required','conflict'),
                            ('invalid_union','conflict'),('result_requires_narrowing','partial')):
            observation={'tool':'calendar_read','status':status,'error':{'code':code}}
            with self.subTest(code=code):
                self.assertEqual(progress(value,[observation])[0]['read_status'],'pending')
                with self.assertRaises(ToolError):require_attempts(value,[observation])
        missing={'tool':'calendar_read','status':'conflict','error':{'code':'missing_read_input','input_missing':True}}
        self.assertEqual(progress(value,[missing])[0]['read_status'],'pending')
        self.assertEqual(progress(value,[missing,{'tool':'calendar_date','status':'ok_empty'}])[0]['read_status'],'ready')
        self.assertEqual(progress(value,[{'tool':'calendar_read','status':'unavailable','error':{'code':'OSError'}}])[0]['read_status'],'blocked')

    def test_bad_document_reference_is_unfinished_work_rather_than_a_source_outage(self):
        value=plan(('Read the complete manual',['docs_read'],'full_document'))
        observed=[{'tool':'docs_read','status':'conflict','error':{'code':'unknown_handle'}}]
        self.assertEqual(progress(value,observed)[0]['read_status'],'pending')
        with self.assertRaises(ToolError):require_attempts(value,observed)
        observed.append({'tool':'docs_read','status':'unavailable','error':{'code':'catalogue_unavailable'}})
        self.assertEqual(progress(value,observed)[0]['read_status'],'blocked')
        require_attempts(value,observed)

    def page(self,start,lines,cursor='',path='docs/runbook.md',revision='v1',offset=0,total=4):
        return {'tool':'docs_read','status':'ok','data':{'path':path,'revision':revision,
            'start_line':start,'lines':lines,'line_character_offset':offset,'cursor':cursor},
            'coverage':{'total_lines':total,'continued':bool(cursor)}}

    def test_tail_page_alone_and_cross_revision_fragments_cannot_claim_full_document(self):
        first=self.page(1,['one','two'],'2');last=self.page(3,['three','four'])
        self.assertFalse(complete_document([last]));self.assertFalse(complete_document([first]))
        self.assertTrue(complete_document([last,first]))
        self.assertFalse(complete_document([first,{**last,'data':{**last['data'],'revision':'v2'}}]))

    def test_character_split_pages_need_every_segment(self):
        first=self.page(1,['x'*5000],'0:5000',total=1)
        last=self.page(1,['tail'],'',offset=5000,total=1)
        self.assertTrue(complete_document([last,first]))
        self.assertFalse(complete_document([last]))

    def test_full_manual_obligation_survives_successful_calendar_read(self):
        value=plan(('Read the manual',['docs_read'],'full_document'),('Check Mia',['calendar_weekday'],'none'))
        observed=[{'tool':'calendar_weekday','status':'ok'},self.page(1,['one','two'],'2')]
        self.assertEqual([r['read_status'] for r in progress(value,observed)],['pending','ready'])
        with self.assertRaisesRegex(ToolError,'Read the manual'):require_attempts(value,observed)
        observed.append(self.page(3,['three','four']));require_attempts(value,observed)


class PlanTransportTests(unittest.TestCase):
    setUp=TerminalTransportTests.setUp
    def test_primary_plan_is_schema_bound_same_model_no_action_and_no_trimming(self):
        schema=plan_schema(['docs_read']);value=plan(('Read all setup instructions',['docs_read'],'full_document'))
        self.data['message']['content']=json.dumps(value)
        out=self.p.plan_assistant_request(messages=self.frames,schema=schema,timeout_seconds=2)
        payload=self.p._post.call_args.args[1]
        self.assertEqual(out['plan'],value);self.assertEqual(payload['model'],self.p.policy.model)
        self.assertFalse(payload['think']);self.assertNotIn('tools',payload)
        self.assertEqual(payload['format'],schema);self.assertEqual(self.frames[-1]['thinking'],'PRIVATE_FIXTURE')


class PlanCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    async def test_saved_preference_can_be_acknowledged_without_repeating_a_speculative_lookup(self):
        import logging
        from unittest.mock import AsyncMock
        from jarvis.providers.local_first_provider import LocalFirstReasoningProvider,LocalReasoningPolicy
        f=fixtures.HouseholdFixture();f.setUp();self.addCleanup(f.doCleanups)
        f.a.policy.data.update(conversation_mode='qwen_assistant',enabled=True,automatic_learning=True)
        provider=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
            fallback_to_openai=False,assistant_profile='qwen9b_agent_v6'),logging.getLogger('fixture'))
        requested=plan(('Remember Benny’s stated music preference',['memory_search'],'none'))
        requested['parts'][0]['work_tools']=['remember_detail']
        text='Benny prefers high fidelity when listening to music'
        answer='I have saved Benny’s music preference.'
        steps=[requested,{'calls':[{'tool':'remember_detail','arguments':{
            'source_quote':text,'kind':'preference','member_ids':['benny']}}]},
            {'calls':[{'tool':'reply_with_sources','arguments':{
                'answer':answer,'references':[],'response_type':'answer'}}]}]
        provider._post=Mock(side_effect=[{'done':True,'model':provider.policy.model,
            'message':{'role':'assistant','content':json.dumps(value)}} for value in steps])
        provider.admit_assistant_operation=Mock(return_value={'allowed':True})
        provider.extract_completion_claims=Mock(return_value=[{'effect':'memory_saved','quote':answer}])
        f.a.provider=provider;runtime=AssistantCoordinator(f.a);self.addAsyncCleanup(runtime.close)
        runtime.tools.execute=AsyncMock(wraps=runtime.tools.execute)
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':True}):
            out=await runtime.process(unused(),text,'saved-preference-progress','phone')
        self.assertEqual(out['status'],'success',out)
        self.assertEqual(out['message'],answer)
        self.assertEqual(provider._post.call_count,3)
        self.assertEqual([entry.args[0] for entry in runtime.tools.execute.await_args_list],['remember_detail'])
        self.assertEqual(len(f.store.memories()),1)
        self.assertEqual(f.store.memories()[0]['quote'],text)
        self.assertTrue(any(row['effect']=='memory_saved' and row['status']=='confirmed' for row in out['assistant_receipts']))

    async def test_transport_envelope_compaction_retries_are_bounded_without_running_an_operation(self):
        import logging
        from jarvis.providers.local_first_provider import LocalFirstReasoningProvider,LocalReasoningPolicy,AssistantRequestCapacityError
        for failures in (1,3):
            with self.subTest(failures=failures):
                f=fixtures.HouseholdFixture();f.setUp();self.addCleanup(f.doCleanups)
                provider=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
                    fallback_to_openai=False,assistant_profile='qwen9b_structured_v1'),logging.getLogger('fixture'))
                selection={'plan':plan(('Explain high fidelity audio',[],'none')),'calls':[
                    {'tool':'reply_with_sources','arguments':{'answer':'High fidelity aims to reproduce the original sound accurately.',
                        'references':[],'response_type':'answer'}}]}
                provider._post=Mock(return_value={'done':True,'model':provider.policy.model,
                    'message':{'role':'assistant','content':json.dumps(selection)}})
                provider.extract_completion_claims=Mock(return_value=[])
                real=provider.tool_chat;counter={'calls':0}
                def bounded(**kw):
                    counter['calls']+=1
                    if counter['calls']<=failures:raise AssistantRequestCapacityError(90001,90000)
                    return real(**kw)
                provider.tool_chat=bounded;f.a.provider=provider
                runtime=AssistantCoordinator(f.a);self.addAsyncCleanup(runtime.close)
                async def unused():raise AssertionError('Legacy router used')
                with calendar_scope({'actor':'fixture','read':True,'write':False}):
                    out=await runtime.process(unused(),'What is high fidelity audio?','envelope','phone')
                self.assertEqual(out['status'],'success' if failures==1 else 'unavailable',out)
                self.assertEqual(provider._post.call_count,1 if failures==1 else 0)
                self.assertEqual(counter['calls'],2 if failures==1 else 3)
                self.assertEqual(len([t for t in out['assistant_trace'] if 'request_envelope_retry' in t]),min(failures,2))
                self.assertFalse(f.store.memories());self.assertFalse(out.get('assistant_receipts'))

    async def test_primary_can_choose_the_current_speaker_tool_before_greeting_without_saving_memory(self):
        import logging
        from jarvis.providers.local_first_provider import LocalFirstReasoningProvider,LocalReasoningPolicy
        f=fixtures.HouseholdFixture();f.setUp();self.addCleanup(f.doCleanups)
        before=deepcopy(f.p._data)
        provider=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
            fallback_to_openai=False,assistant_profile='qwen9b_structured_v1'),logging.getLogger('fixture'))
        selection={'plan':plan(('Use Benny as the conversational speaker',[],'none')),'calls':[
            {'tool':'introduce_speaker','arguments':{'member_id':'benny','source_quote':'this is Benny speaking'}}]}
        final={'calls':[{'tool':'reply_with_sources','arguments':{'answer':'Hi Benny.','references':['benny'],'response_type':'answer'}}]}
        provider._post=Mock(side_effect=[{'done':True,'model':provider.policy.model,
            'message':{'role':'assistant','content':json.dumps(value)}} for value in (selection,final)])
        provider.admit_assistant_operation=Mock(return_value={'allowed':True})
        provider.extract_completion_claims=Mock(return_value=[])
        f.a.provider=provider;runtime=AssistantCoordinator(f.a);self.addAsyncCleanup(runtime.close)
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            out=await runtime.process(unused(),'Hi Jarvis, this is Benny speaking','inline-speaker','phone')
        self.assertEqual(out['status'],'success',out)
        self.assertEqual(next(iter(runtime.sessions.values())).introduced,'benny')
        self.assertFalse(f.store.memories());self.assertEqual(f.p._data,before)
        self.assertEqual(provider._post.call_count,2)

    async def test_primary_speaker_tool_needs_an_actor_and_an_actual_affirmative_current_quote(self):
        import logging
        from jarvis.providers.local_first_provider import LocalFirstReasoningProvider,LocalReasoningPolicy
        from jarvis.assistant_protocol import Session
        f=fixtures.HouseholdFixture();f.setUp();self.addCleanup(f.doCleanups)
        f.a.provider=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
            fallback_to_openai=False,assistant_profile='qwen9b_structured_v1'),logging.getLogger('fixture'))
        runtime=AssistantCoordinator(f.a);self.addAsyncCleanup(runtime.close)
        state=Session(('fixture',),0);state.turn={'text':'This is Benny speaking'}
        args={'member_id':'benny','source_quote':'This is Benny speaking'}
        with self.assertRaises(ToolError):await runtime.tools.execute('introduce_speaker',args,state)
        self.assertIsNone(state.introduced)
        state.turn={'text':'Benny'};args['source_quote']='Benny'
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            with self.assertRaises(ToolError):await runtime.tools.execute('introduce_speaker',args,state)
        self.assertIsNone(state.introduced);self.assertFalse(f.store.memories())

    async def test_primary_speaker_tool_cannot_override_a_different_voice_reference(self):
        import logging
        from jarvis.providers.local_first_provider import LocalFirstReasoningProvider,LocalReasoningPolicy
        from jarvis.assistant_protocol import Session
        from jarvis.household_speaker import speaker_scope
        f=fixtures.HouseholdFixture();f.setUp();self.addCleanup(f.doCleanups)
        f.a.provider=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
            fallback_to_openai=False,assistant_profile='qwen9b_structured_v1'),logging.getLogger('fixture'))
        runtime=AssistantCoordinator(f.a);self.addAsyncCleanup(runtime.close)
        state=Session(('fixture',),0);state.turn={'text':'This is Benny speaking'}
        args={'member_id':'benny','source_quote':'This is Benny speaking'}
        with calendar_scope({'actor':'fixture','read':True,'write':False}),speaker_scope(
                {'member_id':'linda','basis':'voice_match','conversation_id':'fixture'},f.p,'fixture'):
            with self.assertRaisesRegex(ToolError,'differs'):await runtime.tools.execute('introduce_speaker',args,state)
        self.assertIsNone(state.introduced);self.assertFalse(f.store.memories())

    async def test_deferred_guarded_selection_still_needs_original_request_admission_before_dispatch(self):
        import logging
        from unittest.mock import AsyncMock
        from jarvis.providers.local_first_provider import LocalFirstReasoningProvider,LocalReasoningPolicy
        from test_companion_memory import store_record
        f=fixtures.HouseholdFixture();f.setUp();self.addCleanup(f.doCleanups)
        store_record(f.store,'Benny prefers high fidelity.',subjects=['benny'],topic='music')
        before=deepcopy(f.store.memories())
        provider=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
            fallback_to_openai=False,assistant_profile='qwen9b_structured_v1'),logging.getLogger('fixture'))
        first={'plan':plan(('Explain high fidelity',[],'none')),'calls':[
            {'tool':'forget_all_learned_memories','arguments_json':'{}'}]}
        final={'calls':[{'tool':'reply_with_sources','arguments':{'response_type':'answer','references':[],
            'answer':'High fidelity aims to reproduce a recording accurately.'}}]}
        provider._post=Mock(side_effect=[{'done':True,'model':provider.policy.model,
            'message':{'role':'assistant','content':json.dumps(value)}} for value in (first,final)])
        provider.admit_assistant_operation=Mock(return_value={'allowed':False})
        provider.extract_completion_claims=Mock(return_value=[])
        f.a.provider=provider;runtime=AssistantCoordinator(f.a);self.addAsyncCleanup(runtime.close)
        runtime.tools.execute=AsyncMock(wraps=runtime.tools.execute)
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':True}):
            out=await runtime.process(unused(),'What is high fidelity audio?','deferred-guard','phone')
        self.assertEqual(out['status'],'success',out)
        self.assertEqual(provider.admit_assistant_operation.call_args.kwargs['operation'],'forget_all_learned_memories')
        runtime.tools.execute.assert_not_awaited()
        self.assertEqual(f.store.memories(),before)
        self.assertFalse(out.get('assistant_receipts'))

    async def test_inline_primary_chooses_sources_and_first_call_without_another_planning_turn(self):
        f=fixtures.HouseholdFixture();f.setUp();self.addCleanup(f.doCleanups)
        declared=plan(('Read the household directory',['household_read'],'none'))
        first=call('household_read',{'member_ids':['mia'],'topics':['directory']});first['primary_plan']=declared
        def finish(kw):
            self.assertTrue({'calendar_read','plan_between_events','event_journey','update_meal_plan'}<=
                {tool['function']['name'] for tool in kw['tools']})
            self.assertNotIn('calendar_weekday',{tool['function']['name'] for tool in kw['tools']})
            meal=next(tool for tool in kw['tools'] if tool['function']['name']=='plan_between_events')
            meal_fields=meal['function']['parameters']['properties']
            self.assertIn('reported_journey_legs',meal_fields)
            self.assertNotIn('reported_journey_minutes',meal_fields)
            self.assertNotIn('reported_leg',meal_fields)
            proof=json.loads(kw['messages'][-1]['content'])['evidence_handle']
            return call('reply_with_sources',{'answer':'Mia is in the household directory.',
                'references':[proof,'mia'],'response_type':'answer'})
        provider=ScriptedProvider([first,finish]);provider.assistant_inline_planning=True;provider.assistant_structured_steps=True
        provider.assistant_budget_bytes=64000
        provider.plan_assistant_request=Mock(side_effect=AssertionError('A separate planner was invoked'))
        f.a.provider=provider;runtime=AssistantCoordinator(f.a);self.addAsyncCleanup(runtime.close)
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            out=await runtime.process(unused(),'Check Mia in the directory','inline','phone')
        self.assertEqual(out['status'],'success',out)
        self.assertEqual(len(provider.calls),2);provider.plan_assistant_request.assert_not_called()
        self.assertIn('request_plan_schema',provider.calls[0]);self.assertNotIn('request_plan_schema',provider.calls[1])
        state=next(iter(runtime.sessions.values()))
        self.assertEqual(state.last_answer['reply_language'],'en-GB')
        self.assertEqual(progress(state.turn['request_plan'],state.turn['read_observations'])[0]['read_status'],'ready')
        self.assertTrue(any(row.get('inline_with_first_call') for row in state.last_trace))

    async def test_new_turn_requires_explicit_primary_language_after_a_completed_answer(self):
        from types import SimpleNamespace
        f=fixtures.HouseholdFixture();f.setUp();self.addCleanup(f.doCleanups)
        runtime=AssistantCoordinator(f.a);self.addAsyncCleanup(runtime.close)
        state=SimpleNamespace(last_answer={'reply_language':'nb-NO','clarification':False})
        schema=runtime.request_schema(state)
        self.assertNotIn('same_as_previous',schema['properties']['reply_language']['enum'])
        self.assertIn('nb-NO',schema['properties']['reply_language']['enum'])
        state.last_answer['clarification']=True
        self.assertIn('same_as_previous',runtime.request_schema(state)['properties']['reply_language']['enum'])

    async def test_a_primary_question_for_missing_input_does_not_pretend_the_pending_read_completed(self):
        f=fixtures.HouseholdFixture();f.setUp();self.addCleanup(f.doCleanups)
        provider=ScriptedProvider([call('reply_with_sources',{'response_type':'ask_user',
            'references':[],'answer':'Which day should I check?'})])
        provider.plan_assistant_request=Mock(return_value={'plan':plan(('Check the requested plans',['calendar_search'],'none'))})
        f.a.provider=provider;runtime=AssistantCoordinator(f.a);self.addAsyncCleanup(runtime.close)
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            out=await runtime.process(unused(),'What are the plans?','missing-day','phone')
        self.assertEqual(out['status'],'clarification_required')
        state=next(iter(runtime.sessions.values()))
        self.assertEqual(progress(state.turn['request_plan'],state.turn.get('read_observations',[]))[0]['read_status'],'pending')
        self.assertEqual(len(provider.calls),1);self.assertFalse(state.effects)

    async def test_inspection_of_a_governed_service_is_available_as_a_read_without_granting_its_writes(self):
        f=fixtures.HouseholdFixture();f.setUp();self.addCleanup(f.doCleanups)
        def finish(kw):
            value=json.loads(kw['messages'][-1]['content'])
            return {'message':{'role':'assistant','content':'','tool_calls':[{'function':{
                'name':'reply_with_sources','arguments':{'answer':'The local model is qwen3.5:9b-q4_K_M.',
                    'references':[value['evidence_handle']],'response_type':'answer'}}}]}}
        provider=ScriptedProvider([call('assistant_settings',{'operation':'inspect','setting':'model'}),finish])
        provider.policy=__import__('types').SimpleNamespace(model='qwen3.5:9b-q4_K_M')
        provider.plan_assistant_request=Mock(return_value={'plan':plan(('Inspect the current model',['assistant_settings'],'none'))})
        provider.admit_assistant_operation=Mock(side_effect=AssertionError('A read inspection requested write admission'))
        f.a.provider=provider;runtime=AssistantCoordinator(f.a);self.addAsyncCleanup(runtime.close)
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            out=await runtime.process(unused(),'Which model are you using?','model','phone')
        self.assertEqual(out['status'],'success')
        state=next(iter(runtime.sessions.values()))
        self.assertFalse(state.effects);self.assertFalse(out.get('assistant_receipts'))
        self.assertTrue(runtime.tools.is_source_read('assistant_settings',{'operation':'inspect'}))
        self.assertFalse(runtime.tools.is_source_read('assistant_settings',{'operation':'preview_change'}))
        self.assertTrue(any(r['tool']=='assistant_settings' for r in state.turn['read_observations']))

    async def test_pending_primary_part_rejects_finish_and_is_not_executed_by_host(self):
        f=fixtures.HouseholdFixture();f.setUp();self.addCleanup(f.doCleanups)
        seen=[]
        def premature(kw):
            seen.append(json.loads(kw['messages'][0]['content'].split('FRESH SOURCE DATA ',1)[1].split('\nEND REFERENCE DATA',1)[0])['primary_request_plan'])
            return {'message':{'role':'assistant','content':'','tool_calls':[{'function':{'name':'reply_with_sources',
                'arguments':{'answer':'Hello.','references':[],'response_type':'answer'}}}]}}
        provider=ScriptedProvider([premature,premature,premature,premature,premature,premature,premature,premature])
        provider.plan_assistant_request=Mock(return_value={'plan':plan(('Read the requested manual',['docs_read'],'full_document'))})
        f.a.provider=provider;runtime=AssistantCoordinator(f.a);self.addAsyncCleanup(runtime.close)
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):out=await runtime.process(unused(),'Hello.','plan','phone')
        self.assertEqual(out['status'],'unavailable');provider.plan_assistant_request.assert_called_once()
        self.assertTrue(seen);self.assertTrue(all(r['parts'][0]['read_status']=='pending' for r in seen))
        self.assertFalse(any(r.get('tool')=='docs_read' for r in out['assistant_trace']))
