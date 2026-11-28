"""Explicit primary declaration, owner-bound reads and legacy parity.

All household data and writes here belong to authored temporary fixtures.
"""
from copy import deepcopy
import json,logging,unittest
from unittest.mock import Mock,AsyncMock

from jarvis.assistant_protocol import ToolError,validate
from jarvis import assistant_primary,assistant_primary_schema as shapes,assistant_queries as queries
from jarvis import assistant_outcomes as outcomes
from jarvis.assistant_runtime import AssistantCoordinator
from jarvis.calendar_context import calendar_scope
from jarvis.providers.local_first_provider import LocalReasoningPolicy,LocalFirstReasoningProvider
from test_assistant_outcomes import session,goal,answered,final
import test_assistant_issues as fixtures


def provider(profile='qwen9b_primary_v8'):
    return LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
        fallback_to_openai=False,context_tokens=16384,assistant_profile=profile),logging.getLogger('primary-fixture'))


def response(data,model='qwen3.5:9b-q4_K_M'):
    return {'model':model,'done':True,'done_reason':'stop','prompt_eval_count':100,'eval_count':50,
        'message':{'role':'assistant','content':json.dumps(data)}}


def slot(mode,*,after=(),query=None,extent='none',objective='Read the selected personal fact'):
    return {'objective':objective,'mode':mode,'calendar_query':query or {'kind':'none'},
        'document_extent':extent,'after_outcomes':list(after)}


class DeclarationTests(unittest.TestCase):
    def setUp(self):
        self.provider=provider()
        self.schema={'properties':{'reply_language':{'type':'string','enum':['en-GB','nb-NO','nn-NO']},
            'requested_presentation':{'type':'string','enum':['none','list','table','shorten','translate','simplify']}}}
        self.context={'current_user_request':'What is my job?','conversation':[
            {'role':'user','content':'This is Alex speaking.'},{'role':'assistant','content':'Hello Alex.'}],
            'speaker':{'introduced_member':'alex'},'primary_calendar_query_schema':{
                'oneOf':[{'type':'object','properties':{'kind':{'type':'string','enum':['none']}},
                    'required':['kind'],'additionalProperties':False}]},'primary_query_validator':queries.validate_literal}
        self.head={'language_choice':'english','response_mode':'answer_current_request_naturally',
            'work_mode':'needs_sources_or_dialogue_only','source_scope':'read_local_household_or_current_external_information'}
        self.main={'reply_language':'en-GB','requested_presentation':'none',
            'goals':{'goal_1':slot(shapes.PROFILE)}}

    def test_same_primary_uses_two_bounded_frames_and_only_returns_goals_not_reads(self):
        before=deepcopy(self.context)
        self.provider._post=Mock(side_effect=[response(self.head),response(self.main)])
        value,trace=self.provider.declare_user_goals(self.context,self.schema,12,16384)
        self.assertEqual(value['goals'][0]['evidence_need'],'new_sources')
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'}])
        self.assertEqual(trace['operations_dispatched'],0);self.assertEqual(trace['contract_head_proof_credit'],0)
        calls=self.provider._post.call_args_list;self.assertEqual(len(calls),2)
        self.assertLessEqual(calls[0].kwargs['timeout_seconds'],8)
        self.assertLessEqual(calls[1].kwargs['timeout_seconds'],12)
        for call in calls:
            self.assertEqual(call.args[0],'/api/chat');self.assertFalse(call.args[1]['think'])
            self.assertEqual(call.args[1]['model'],'qwen3.5:9b-q4_K_M')
            self.assertEqual(call.args[1]['options']['num_ctx'],16384)
            self.assertEqual(call.args[1]['messages'][-1],{'role':'user','content':'What is my job?'})
            self.assertEqual(call.args[1]['messages'][2:4],before['conversation'])
        frames=calls[1].args[1]['messages']
        self.assertEqual(frames[-1],{'role':'user','content':'What is my job?'})
        self.assertEqual(frames[2:4],before['conversation'])
        reference=json.loads(frames[1]['content'].split('\n',1)[1])
        self.assertEqual(reference['current_primary_contract']['source_requirement'],'new')
        self.assertEqual(self.context,before)

    def test_wire_source_role_does_not_turn_a_personal_date_into_calendar_discovery(self):
        malformed=deepcopy(self.main);malformed['goals']['goal_1']['calendar_query']={'kind':'date','date':'2026-11-09'}
        self.provider._post=Mock(side_effect=[response(self.head),response(malformed)])
        with self.assertRaises(ToolError):self.provider.declare_user_goals(self.context,self.schema,12,16384)

    def test_sparse_goals_keep_actual_dependencies_without_a_head_count_veto(self):
        main=deepcopy(self.main);main['goals']['goal_3']=slot(shapes.PROFILE,after=[1],objective='Read the independent requested fact')
        self.provider._post=Mock(side_effect=[response(self.head),response(main)])
        value,_=self.provider.declare_user_goals(self.context,self.schema,12,16384)
        self.assertEqual(len(value['goals']),2);self.assertEqual(value['goals'][1]['after_outcomes'],[1])
        self.assertEqual(value['goals'][0]['after_outcomes'],[])

    def test_work_witness_requires_primary_to_represent_its_own_work_choice(self):
        head={**self.head,'work_mode':'needs_identity_introduction_memory_save_or_change_proposal',
            'source_scope':'use_only_observed_context_or_stable_general_knowledge'}
        main=deepcopy(self.main);main['goals']['goal_1']=slot('answer_from_dialogue_or_ask')
        self.provider._post=Mock(side_effect=[response(head),response(main)])
        with self.assertRaises(ToolError):self.provider.declare_user_goals(self.context,self.schema,12,16384)

    def test_incomplete_wrong_model_and_duplicate_fields_are_rejected_before_main(self):
        duplicate=response(self.head);duplicate['message']['content']='{"language_choice":"english","language_choice":"english"}'
        for invalid in ({**response(self.head),'done':False},response(self.head,'wrong-model'),
                {**response(self.head),'done_reason':'length'},duplicate):
            with self.subTest(invalid=invalid):
                self.provider._post=Mock(return_value=invalid)
                with self.assertRaises((ValueError,ToolError)):
                    self.provider.declare_user_goals(self.context,self.schema,12,16384)
                self.assertEqual(self.provider._post.call_count,1)

    def test_oversized_directory_is_rejected_before_transport_and_next_turn_still_works(self):
        huge={**self.context,'supplied_source_context':[{'data':{'household_directory':{'fields':['x'*16001]}}}]}
        self.provider._post=Mock(side_effect=[response(self.head),response(self.main)])
        with self.assertRaises(ValueError):self.provider.declare_user_goals(huge,self.schema,12,16384)
        self.assertFalse(self.provider._post.called)
        self.provider.declare_user_goals(self.context,self.schema,12,16384)
        self.assertEqual(self.provider._post.call_count,2)

    def test_profile_is_explicit_and_legacy_profiles_keep_original_boundary(self):
        self.assertTrue(self.provider.assistant_primary_queries)
        self.assertFalse(provider('qwen9b_outcomes_v7').assistant_primary_queries)
        with self.assertRaises(ValueError):LocalReasoningPolicy(assistant_profile='qwen9b_primary_v8')
        with self.assertRaises(ValueError):LocalReasoningPolicy(assistant_profile='qwen9b_primary_v8',
            model='qwen3.5:9b-q4_K_M',fallback_to_openai=True)

    def test_falsey_nonlist_history_is_rejected_instead_of_becoming_empty_dialogue(self):
        choice={'reply_language':'en-GB','requested_presentation':'none','needed_work':'none','source_requirement':'new'}
        schema=shapes.contract(self.schema,self.context['primary_calendar_query_schema'])
        for history in ({},'',0,False):
            with self.subTest(history=history),self.assertRaises(ValueError):
                assistant_primary.main_frames({**self.context,'conversation':history},choice,schema)
        frames=assistant_primary.main_frames({**self.context,'conversation':None},choice,schema)
        self.assertEqual(frames[-1]['content'],'What is my job?')

    def test_interleaved_declarations_keep_their_own_focused_choices_and_history(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        barrier=Barrier(2)
        requests={'What is my job?':'en-GB','Hva er jobben min?':'nb-NO'}
        def post(path,payload,**kwargs):
            question=payload['messages'][-1]['content'];language=requests[question]
            if 'goals' not in payload['format'].get('properties',{}):
                barrier.wait(timeout=3)
                return response({**self.head,'language_choice':'english' if language=='en-GB' else 'norwegian_bokmal'})
            main={**self.main,'reply_language':language}
            return response(main)
        self.provider._post=Mock(side_effect=post)
        def declare(question):
            return self.provider.declare_user_goals({**self.context,'current_user_request':question},self.schema,12,16384)
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(declare,requests))
        self.assertEqual([row[0]['reply_language'] for row in results],list(requests.values()))
        for expected,(_,trace) in zip(requests.values(),results):
            self.assertEqual(trace['same_primary_focused_contract']['reply_language'],expected)


class QueryOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.selector={'kind':'date','date':'2026-11-09','member_ids':['mia']}
        self.schema={'oneOf':[{'type':'object','properties':{
            'kind':{'type':'string','enum':['date']},'date':{'type':'string'},
            'member_ids':{'type':'array','items':{'type':'string'}}},
            'required':['kind','date','member_ids'],'additionalProperties':False}]}
        self.state=session(goal('Read Mia appointments'),goal('Read another fact'))
        queries.begin(self.state,[self.selector,{'kind':'date','date':'2026-11-10','member_ids':['mia']}],self.schema)
        self.refs=list(self.state.turn['primary_queries']);self.first=self.refs[0]

    def test_registration_performs_no_read_and_requires_actual_query_before_ready(self):
        self.assertFalse(self.state.turn['outcome_observations']);self.assertFalse(self.state.receipts)
        unrelated=self.state.evidence({'status':'ok','data':{'birthday':'21 August'}})
        outcomes.record_call('household_read',{},unrelated,[1],self.state,source_read=True,effect='read')
        self.assertFalse(outcomes.progress(self.state)[0]['ready'])
        self.assertNotIn('answered',outcomes.possible_results(self.state)[1])

    def test_completed_lookup_only_retires_its_exact_binding(self):
        state=self.state
        state.turn['primary_focus_enabled']=True
        state.turn['primary_queries'][self.first]['owners']=[1,2]
        args={'query_reference':self.first}
        invocation=queries.ReadInvocation.current(state,[1])
        failure={'status':'unavailable','error':{'code':'fixture_timeout','retryable':True}}
        outcomes.record_call('calendar_lookup',args,failure,[1],state,source_read=True,effect='read')
        self.assertIn([1],queries.lookup_bindings(state,self.first))
        queries.prepare('calendar_lookup',args,state,invocation)

        page_schema={'type':'object','properties':{'kind':{'type':'string','enum':['continue']},
            'cursor':{'type':'string'}},'required':['kind','cursor'],'additionalProperties':False}
        proof=state.evidence({'status':'ok','data':{'events':[],'cursor':'fixture_cursor'}})
        result=queries.observe(proof,self.first,state,invocation,page_schema)
        page=result['data']['next_query_reference']
        outcomes.record_call('calendar_lookup',args,result,[1],state,source_read=True,effect='read')
        self.assertEqual(queries.lookup_bindings(state,self.first),[[2],[1,2]])
        self.assertEqual(queries.lookup_bindings(state,page),[[1]])
        with self.assertRaisesRegex(ToolError,'already returned'):
            queries.prepare('calendar_lookup',args,state,invocation)
        queries.prepare('calendar_lookup',args,state,queries.ReadInvocation.current(state,[2]))
        self.assertEqual(queries.proofs(state,1,self.first),{proof['evidence_handle']})
        self.assertTrue(queries.complete(state,1))

        final_failure={'status':'unavailable','error':{'code':'fixture_denial','retryable':False}}
        outcomes.record_call('calendar_lookup',{'query_reference':page},final_failure,[1],state,
            source_read=True,effect='read')
        self.assertNotIn(page,queries.available(state))
        self.assertIn(self.refs[1],queries.available(state))
        self.assertEqual(queries.proofs(state,1,self.first),{proof['evidence_handle']})

    def test_execution_expands_only_frozen_selector_with_current_explicit_owner(self):
        invocation=queries.ReadInvocation.current(self.state,[1])
        actual,ref=queries.prepare('calendar_lookup',{'query_reference':self.first},self.state,invocation)
        self.assertEqual(actual,{'selector':self.selector});self.assertEqual(ref,self.first)
        actual['selector']['date']='changed';self.assertEqual(self.state.turn['primary_queries'][ref]['selector'],self.selector)
        for bad in (None,queries.ReadInvocation.current(self.state,[2])):
            with self.subTest(bad=bad),self.assertRaises(ToolError):
                queries.prepare('calendar_lookup',{'query_reference':self.first},self.state,bad)
        with self.assertRaises(ToolError):queries.prepare('calendar_date',{'date':'2026-11-09'},self.state,invocation)

    def test_new_invocation_cannot_rebind_an_old_generation_or_archived_page(self):
        self.state.turn['primary_query_pages']['page_old']={'query_reference':self.first,'owners':[1]}
        self.state.generation+=1;invocation=queries.ReadInvocation.current(self.state,[1])
        self.assertEqual(queries.available(self.state),[])
        for tool,args in (('calendar_lookup',{'query_reference':self.first}),
                ('assistant_context',{'operation':'read_page','page_handle':'page_old'})):
            with self.subTest(tool=tool),self.assertRaises(ToolError):queries.prepare(tool,args,self.state,invocation)
        with self.assertRaises(ToolError):queries.observe({'status':'ok','data':{}},self.first,self.state,invocation,self.schema)

    def test_calendar_proof_cannot_be_replaced_by_same_outcome_profile_proof(self):
        calendar=self.state.evidence({'status':'ok','data':{'events':[]}})
        profile=self.state.evidence({'status':'ok','data':{'birthday':'21 August'}})
        outcomes.record_call('calendar_lookup',{'query_reference':self.first},calendar,[1],self.state,source_read=True,effect='read')
        outcomes.record_call('household_read',{},profile,[1],self.state,source_read=True,effect='read')
        self.assertTrue(queries.complete(self.state,1))
        for items in ([answered(1,profile['evidence_handle'])],[answered(1,calendar['evidence_handle'])]):
            args={'outcome_results':items}
            if items[0]['references']==[profile['evidence_handle']]:
                with self.assertRaises(ToolError):queries.validate_final(args,self.state)
            else:queries.validate_final(args,self.state)

    def test_completed_old_generation_read_cannot_discharge_or_prove_a_new_generation(self):
        calendar=self.state.evidence({'status':'ok','data':{'events':[]}})
        outcomes.record_call('calendar_lookup',{'query_reference':self.first},calendar,[1],self.state,source_read=True,effect='read')
        self.assertTrue(queries.complete(self.state,1))
        self.assertIn(calendar['evidence_handle'],queries.proofs(self.state,1,self.first))
        self.state.generation+=1
        self.assertFalse(queries.complete(self.state,1));self.assertEqual(queries.proofs(self.state,1,self.first),set())
        self.assertFalse(outcomes.progress(self.state)[0]['ready'])
        self.assertEqual(outcomes.possible_results(self.state),{1:[],2:[]})
        with self.assertRaises(ToolError):queries.validate_final({'outcome_results':[answered(1,calendar['evidence_handle'])]},self.state)

    def test_shared_owner_order_is_not_a_hidden_priority_and_duplicates_are_rejected(self):
        same=self.state.turn['primary_queries'][self.first];same['owners']=[1,2]
        invocation=queries.ReadInvocation.current(self.state,[2,1])
        queries.prepare('calendar_lookup',{'query_reference':self.first},self.state,invocation)
        with self.assertRaises(ToolError):queries.prepare('calendar_lookup',{'query_reference':self.first},
            self.state,queries.ReadInvocation.current(self.state,[1,1]))

    def test_none_is_not_a_wildcard_and_invalid_literals_create_no_registry(self):
        state=session(goal('A profile fact'));none={'type':'object','properties':{'kind':{'type':'string','enum':['none']}},
            'required':['kind'],'additionalProperties':False}
        queries.begin(state,[{'kind':'none'}],none);self.assertEqual(queries.available(state),[])
        with self.assertRaises(ToolError):queries.prepare('calendar_lookup',{'query_reference':self.first},state,queries.ReadInvocation.current(state,[1]))
        bad=session(goal('A date'));before=deepcopy(bad.handles)
        with self.assertRaises(ToolError):queries.begin(bad,[{**self.selector,'date':'2026-02-30'}],self.schema)
        self.assertEqual(bad.handles,before);self.assertFalse(queries.active(bad))


class RealToolBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.f=fixtures.HouseholdFixture('runTest');self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.f.a.provider=provider();self.runtime=AssistantCoordinator(self.f.a)
        self.addAsyncCleanup(self.runtime.close)

    async def test_writing_asset_reaches_actual_compact_transport(self):
        self.f.a.provider.declare_user_goals=Mock(return_value=({'reply_language':'en-GB',
            'requested_presentation':'none','goals':[goal('Explain high fidelity',evidence='general_knowledge')]},
            {'primary_calendar_query_definitions':[{'kind':'none'}]}))
        captured=[]
        def capture(**kwargs):
            captured.append(kwargs['messages'][0]['content'])
            raise ToolError('fixture_stop','Authored transport inspection complete')
        self.f.a.provider.tool_chat=Mock(side_effect=capture)
        self.f.a.provider._post=Mock(side_effect=AssertionError('No actual model needed'))
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            await self.runtime.process(None,'What is high fidelity audio?','writing-fixture','phone')
        self.assertEqual(len(captured),1)
        self.assertIn('SOURCE-CONDITION WRITING:',captured[0])
        self.assertIn('Blank notes mean no additional instructions are recorded',captured[0])
        self.assertFalse(self.f.a.provider._post.called)

    async def test_optional_earlier_statement_reference_cannot_point_to_current_reply(self):
        state=session(goal('Retain the supplied preference',work='governed_operation',evidence='operation_results'))
        old=state.handle('statement',{'text':'I prefer high fidelity.'})
        current=state.handle('statement',{'text':'Benny'})
        state.utterances=[{'statement_handle':old},{'statement_handle':current}]
        with calendar_scope({'actor':'fixture','read':True,'write':True}):
            schema=self.runtime.tools.exposed('remember_detail',state)['function']['parameters']
            self.assertEqual(schema['properties']['statement_handle']['enum'],[old])
            valid={'source_quote':'I prefer high fidelity.','kind':'preference','member_ids':['benny'],'statement_handle':old}
            validate(valid,schema)
            with self.assertRaises(ToolError):validate({**valid,'statement_handle':current},schema)
            validate({'source_quote':'Benny prefers high fidelity.','kind':'preference','member_ids':['benny']},schema)
            state.handles.pop(old);state.utterances=[{'statement_handle':current}]
            self.assertNotIn('statement_handle',self.runtime.tools.exposed('remember_detail',state)['function']['parameters']['properties'])

    async def test_registered_calendar_read_uses_actual_adapter_and_preserves_opaque_provenance(self):
        state=session(goal('Read the rehearsal'))
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            schema=self.runtime.tools.calendar_query_schema(state)
            selector={'kind':'date','date':'2026-10-29','member_ids':['mia']}
            queries.begin(state,[selector],schema);ref=queries.available(state)[0]
            exposed=self.runtime.tools.exposed('calendar_lookup',state)
            validate({'query_reference':ref},exposed['function']['parameters'])
            self.assertEqual(exposed['primary_query_bindings'][ref],[[1]])
            with self.assertRaises(ToolError):await self.runtime.tools.execute('calendar_lookup',{'query_reference':ref},state)
            value=await self.runtime.tools.execute('calendar_lookup',{'query_reference':ref},state,
                invocation=queries.ReadInvocation.current(state,[1]))
            self.assertEqual(value['status'],'ok');self.assertIn('evidence_handle',value)
            outcomes.record_call('calendar_lookup',{'query_reference':ref},value,[1],state,source_read=True,effect='read')
            self.assertTrue(queries.complete(state,1))
            self.assertEqual(self.f.client.events['calendar.familiekalender'][0]['summary'],'Band rehearsal')
            self.assertFalse(state.receipts)

    async def test_missing_input_proof_feedback_names_exact_goal_and_owned_observed_choices(self):
        from test_assistant_outcomes import record,answered
        from jarvis.assistant_required_inputs import begin,validate_proofs
        state=session(goal('Prepare the dated activity'),goal('Read usual equipment'))
        begin(state,[['dated_calendar_content','household_profile'],['household_profile']],
              calendar_read_permitted=True)
        calendar=state.evidence({'status':'ok','data':{'events':[]}})
        profile=state.evidence({'status':'ok','data':{'activities':[],'fixture':'owned profile'}})
        foreign=state.evidence({'status':'ok','data':{'activities':[],'fixture':'other profile'}})
        self.assertNotEqual(profile['evidence_handle'],foreign['evidence_handle'])
        record(state,calendar,[1],tool='calendar_lookup')
        record(state,profile,[1,2],tool='household_read')
        record(state,foreign,[2],tool='household_read')
        cal_ref=calendar['evidence_handle'];profile_ref=profile['evidence_handle']
        wrong={'outcome_results':[answered(1,cal_ref),answered(2,foreign['evidence_handle'])]}
        before=deepcopy(state.turn);arguments=deepcopy(wrong)
        with self.assertRaises(ToolError) as caught:validate_proofs(wrong,state)
        self.assertEqual(caught.exception.code,'required_input_proof_missing')
        self.assertIn('Outcome 1',caught.exception.message)
        self.assertIn('household_profile',caught.exception.message)
        self.assertIn(profile_ref,caught.exception.message)
        self.assertNotIn(foreign['evidence_handle'],caught.exception.message)
        self.assertNotIn(cal_ref,caught.exception.message)
        self.assertEqual(wrong,arguments);self.assertEqual(state.turn,before)
        with self.assertRaises(ToolError):
            validate_proofs({'outcome_results':[answered(1,cal_ref,foreign['evidence_handle'])]},state)
        validate_proofs({'outcome_results':[answered(1,cal_ref,profile_ref),answered(2,foreign['evidence_handle'])]},state)
        self.assertEqual(state.turn,before)
        self.assertFalse(state.effects);self.assertFalse(state.receipts)

    async def test_unread_source_family_reaches_current_prompt_without_choosing_or_dispatching_a_read(self):
        from test_assistant_outcomes import record
        from jarvis.assistant_required_inputs import begin
        self.f.a.provider=provider('qwen9b_primary_v10')
        runtime=AssistantCoordinator(self.f.a);self.addAsyncCleanup(runtime.close)
        state=session(goal('Read booked trip'),goal('Check current home states'))
        state.turn.update(outcome_ledger_enabled=True,primary_focus_enabled=True,text='Prepare the fictional trip.')
        begin(state,[['booked_travel'],['live_home_states']],calendar_read_permitted=True)
        trip=state.evidence({'status':'ok','data':{'trips':[]}})
        record(state,trip,[1],tool='travel_read',read=True)
        before=deepcopy(state.turn['outcome_observations'])
        marker='YOUR DECLARED UNREAD INPUTS '
        def pending():
            prompt=runtime.system(state)
            return json.loads(prompt.split(marker,1)[1].split('\n',1)[0]) if marker in prompt else []
        rows=pending();self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['outcome_ids'],[2])
        self.assertEqual(rows[0]['family'],'live_home_states')
        self.assertIn('home_read',rows[0]['content_reader_tools'])
        self.assertIn('home_discover',rows[0]['discovery_tools'])
        self.assertEqual(state.turn['outcome_observations'],before)
        self.assertFalse(outcomes.can_submit(state))
        record(state,trip,[1],tool='travel_read',read=True)
        self.assertEqual(pending(),rows)
        home=state.evidence({'status':'ok','data':{'entities':[
            {'entity_id':'binary_sensor.fixture_contact','state':'off'}]}})
        record(state,home,[2],tool='home_read',read=True)
        self.assertEqual(pending(),[])
        self.assertTrue(outcomes.can_submit(state))
        self.assertFalse(state.effects);self.assertFalse(state.receipts)

    async def test_missing_source_owners_reach_measured_and_generated_envelopes_without_reassignment(self):
        from test_assistant_outcomes import record
        self.f.a.provider=provider('qwen9b_primary_v10')
        runtime=AssistantCoordinator(self.f.a);self.addAsyncCleanup(runtime.close)
        state=session(goal('Read first profile'),goal('Read second profile'))
        state.turn['outcome_ledger_enabled']=True
        packet=state.evidence({'status':'ok','data':{'fixture':'first actual read'}})
        record(state,packet,[1],tool='household_read',read=True)
        before=deepcopy(state.turn['outcome_observations'])
        tool=runtime.tools.exposed('household_read',state)
        discovery=runtime.tools.exposed('capabilities_list',state)
        exposed={'household_read':tool,'capabilities_list':discovery}
        options=runtime.tool_context_options(state,exposed,'Read the requested profile facts.')
        self.assertEqual(options['outcome_ids'],[1,2])
        self.assertEqual(options['unobserved_source_outcome_ids'],[2])
        arguments={'messages':[{'role':'system','content':'Authored ownership fixture.'}],
            'tools':[tool,discovery],**options}
        frames,wire,_=self.f.a.provider._structured_envelope(**arguments)
        self.assertEqual(json.loads(frames[-1]['content'])['unobserved_source_outcome_ids'],[2])
        self.assertEqual(self.f.a.provider.structured_request_bytes(**arguments),
            len(json.dumps([frames,wire],ensure_ascii=False).encode()))
        self.assertEqual(state.turn['outcome_observations'],before)
        self.assertFalse(outcomes.progress(state)[1]['observed_source_ready'])
        for owners in ([1],[2],[1,2]):
            validate({'calls':[{'tool':'household_read','arguments':{'topics':['activities'],'member_ids':['mia']},
                'outcome_ids':owners}]},wire)
        for invalid in ([True],[99],[2,2]):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                self.f.a.provider._structured_envelope(**{**arguments,'unobserved_source_outcome_ids':invalid})
        second=state.evidence({'status':'ok','data':{'fixture':'second actual read'}})
        record(state,second,[2],tool='household_read',read=True)
        self.assertEqual(runtime.tool_context_options(state,exposed,'Same request')['unobserved_source_outcome_ids'],[])
        self.assertFalse(state.effects);self.assertFalse(state.receipts)

    async def test_owner_query_correlation_is_in_identical_measured_and_generated_envelope(self):
        state=session(goal('Read first'),goal('Read second'))
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            schema=self.runtime.tools.calendar_query_schema(state)
            queries.begin(state,[{'kind':'date','date':'2026-10-29','member_ids':['mia']},
                {'kind':'date','date':'2026-10-30','member_ids':['mia']}],schema)
            tool=self.runtime.tools.exposed('calendar_lookup',state)
            arguments={'messages':[{'role':'system','content':'Fixture only'}],
                'tools':[tool],'outcome_ids':[1,2]}
            frames,wire,_=self.f.a.provider._structured_envelope(**arguments)
            self.assertEqual(self.f.a.provider.structured_request_bytes(**arguments),
                len(json.dumps([frames,wire],ensure_ascii=False).encode()))
            first=list(state.turn['primary_queries'])[0]
            valid={'calls':[{'tool':'calendar_lookup','arguments':{'query_reference':first},'outcome_ids':[1]}]}
            validate(valid,wire)
            with self.assertRaises(ToolError):validate({'calls':[{**valid['calls'][0],'outcome_ids':[2]}]},wire)


class LiteralProofTests(unittest.TestCase):
    def test_calendar_inspection_distinguishes_content_from_failed_search_and_entry(self):
        from jarvis.assistant_qualifications import validate_reported_calendar_inspection as check
        source={'source_id':'calendar.demo'}
        calendar={'status':'partial','data':{'events':[],
            'query_scope':{'start':'2026-11-02','end_exclusive':'2026-11-03','source_ids':['calendar.demo']}}}
        with self.assertRaises(ToolError):
            check('The event did not appear in the calendars that were checked.',[calendar])
        check('I checked the connected calendar.',[{**calendar,'sources':[source]}])
        other={'source_id':'calendar.other'}
        scope={**calendar['data']['query_scope'],'source_ids':['calendar.demo','calendar.other']}
        partial={**calendar,'data':{'events':[],'query_scope':scope},'sources':[source],
            'coverage':{'failures':[other]}}
        with self.assertRaises(ToolError):
            check('I checked all connected calendars.',[partial],scope['source_ids'])
        with self.assertRaises(ToolError):
            check('All connected calendars were checked.',[{**calendar,'sources':[source]}],scope['source_ids'])
        check('I checked all connected calendars.',[{**partial,'status':'ok_empty',
            'sources':[source,other],'coverage':{}}],scope['source_ids'])
        entry={'status':'ok','data':{'events':[{'source_id':'calendar.demo'}]},'sources':[source]}
        check('I checked the calendar entry.',[entry])
        with self.assertRaises(ToolError):
            check('I checked the calendars.',[entry])
        check('I could not check the calendar.',[])
        check('You said you checked the calendar.',[])

    def test_lock_completion_distinguishes_target_status_and_reported_state(self):
        from jarvis.assistant_qualifications import validate_reported_lock_completion as check
        side='lock.side_door';front='lock.front_door'
        proof={'domain':'lock','service':'unlock','entity_ids':[side,front],'acknowledged_entities':[side]}
        receipt={'effect':'home_action','status':'confirmed','result':{'targeted_action':proof}}
        good={'entity_id':side,'state':'unlocked','attributes':{'friendly_name':'Sidedøra'}}
        locked={**good,'state':'locked'}
        observed=[(3,good)]
        contrary=[(4,locked)]
        ack=[(2,receipt)]
        check('I unlocked the side door.',ack,{side,front},[])
        check('I unlocked the side door.',ack,{side},[(1,locked)])
        check('Sidedøra er no låst opp.',ack,{side,front},observed)
        check('The side door is now unlocked.',[],{front},observed)
        check('If the side door is now unlocked, wait outside.',[],{side},[])
        check('I could not unlock the side door.',[],{side},[])
        with self.assertRaises(ToolError):
            check('The side door is now unlocked.',ack,{side},observed,possible_dispatches={side:4})
        for answer,receipts,attempts,states in (
                ('The front door is now unlocked.',ack,{side,front},[]),
                ('The side door is now locked.',ack,{side},[]),
                ('The side door is now unlocked.',ack,{side},[]),
                ('The side door is now unlocked.',ack,{side},contrary+observed),
                ('The side door is now unlocked.',ack,{side},[(1,good)]),
                ('I unlocked the side door.',ack,{side},contrary),
                ('The side door is now unlocked.',[(2,{**receipt,'status':'sent'})],{side},[]),
                ('The side door is now unlocked.',[],{side},observed),
                ('The side door has been unlocked.',[],set(),observed),
                ('If you need proof, the side door is now unlocked.',[],{side},[]),
                ('Sidedøra er no låst opp.',[],{side},observed),
                ('I unlocked the side door.',[],set(),observed)):
            with self.subTest(answer=answer),self.assertRaises(ToolError):
                check(answer,receipts,attempts,states)

    def test_appending_memory_does_not_prove_replacement(self):
        from jarvis.assistant_qualifications import validate_reported_memory_replacement as check
        append={'status':'confirmed','effect':'memory_saved','result':{'operation':'saved_detail'}}
        check('I saved the new preference.',[append])
        with self.assertRaises(ToolError):
            check('I replaced your previous stored preference.',[append])
        corrected={**append,'result':{'operation':'replaced_selected_record'}}
        check('I replaced your previous stored preference.',[corrected])


class ScopeRevisionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.f=fixtures.HouseholdFixture();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.f.a.provider=self.provider=provider('qwen9b_primary_v10')
        self.runtime=AssistantCoordinator(self.f.a);self.addAsyncCleanup(self.runtime.close)
        self.tools=self.runtime.tools
        self.provider._post_unchecked=Mock(side_effect=AssertionError('No live model in scope-revision checks'))
        self.selector={'kind':'date','date':'2026-10-29','member_ids':['mia']}

    def begin(self,state,*selectors):
        state.turn['primary_focus_enabled']=True
        state.turn['outcome_ledger_enabled']=True
        queries.begin(state,list(selectors),self.tools.calendar_query_schema(state))

    async def read(self,state,ref,*owners):
        args={'query_reference':ref}
        value=await self.tools.execute('calendar_lookup',args,state,
            invocation=queries.ReadInvocation.current(state,owners))
        outcomes.record_call('calendar_lookup',args,value,list(owners),state,source_read=True,effect='read')
        return value

    async def test_native_calendar_restore_grammar_matches_current_page_owners(self):
        from jarvis.assistant_observations import ledger
        from jarvis.assistant_observation_wire import TOOL, OPERATION

        state = session(goal('Read the selected appointment'), goal(
            'Open the selected investigation', work='governed_operation', evidence='operation_results'))
        with calendar_scope({'actor': 'fixture', 'read': True, 'write': False}):
            self.begin(state, self.selector, {'kind': 'none'})
            ref = queries.available(state)[0]
            before = await self.read(state, ref, 1)
            book = ledger(state)
            rendered = book.render('calendar_lookup', {'query_reference': ref}, before, state, [])
            page = book.archive(rendered, state)['read_archived_result']['arguments']['page_handle']
            bound_page = state.handle('page', {'status': 'ok', 'data': {'fixture': 'calendar continuation'}})
            state.turn['primary_query_pages'][bound_page] = {'query_reference': ref, 'owners': [1]}
            free_page = state.handle('page', {'status': 'ok', 'data': {'fixture': True}})
            definition = self.tools.exposed('assistant_context', state)
            _, wire, _ = self.provider._structured_envelope(
                messages=[{'role': 'system', 'content': 'Fictional fixture'}],
                tools=[definition], outcome_ids=[1, 2])

            def validate_call(arguments, owners):
                tool = 'assistant_context'
                if arguments['operation'] == 'read_page':
                    tool = TOOL
                    arguments = {**arguments, 'operation': OPERATION}
                validate({'calls': [{'tool': tool, 'arguments': arguments, 'outcome_ids': owners}]}, wire)

            for handle in (page, bound_page):
                args = {'operation': 'read_page', 'page_handle': handle}
                validate_call(args, [1])
                for owners in ([2], [1, 2]):
                    with self.subTest(handle=handle, owners=owners), self.assertRaises(ToolError):
                        validate_call(args, owners)
                    with self.assertRaises(ToolError):
                        queries.prepare('assistant_context', args, state, queries.ReadInvocation.current(state, owners))
            validate_call({'operation': 'read_page', 'page_handle': free_page}, [2])
            validate_call({'operation': 'inspect'}, [2])


    async def test_stale_occurrence_offers_a_new_owned_window_read_without_repeating_the_handle(self):
        from jarvis.assistant_required_inputs import begin
        state=session(goal('Recheck the previously selected appointment'))
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            prior=await self.tools.execute('calendar_lookup',{'selector':self.selector},state,update_plan=False)
            event=prior['data']['events'][0]
            source_handle=state.handle('source',{'entity':event['source_id']})
            self.f.client.events[event['source_id']]=[]
            self.begin(state,{'kind':'events','event_handles':[event['event_handle']]})
            begin(state,[['dated_calendar_content']],calendar_read_permitted=True)
            reference=queries.available(state)[0]
            value=await self.read(state,reference,1)
            self.assertEqual(value['status'],'stale')
            self.assertEqual(value['error']['code'],'event_changed')
            self.assertFalse(queries.available(state))
            self.assertFalse(queries.complete(state,1))
            self.assertNotIn('evidence_handle',value)
            self.assertFalse(state.receipts)
            scope=value['error']['prior_window_selector']
            guidance = value['error']['safe_recovery']
            self.assertIn('use the prior_window_selector object as the selector argument to calendar_revise_scope', guidance)
            self.assertIn('Keep its dates, people and source references together', guidance)
            self.assertIn('An explicit new scope in the newest request takes precedence', guidance)
            self.assertEqual(scope,{'kind':'window','start':prior['data']['query_scope']['start'],
                'end':prior['data']['query_scope']['end_exclusive'],'member_ids':['mia'],
                'source_handles':[source_handle]})
            revision=await self.tools.execute(queries.REVISION_TOOL,{'selector':scope},state,
                invocation=queries.ReadInvocation.current(state,[1]))
            self.assertFalse(revision['data']['source_read_performed'])
            fresh=await self.read(state,revision['data']['query_reference'],1)
            self.assertEqual(fresh['status'],'ok_empty')
            self.assertTrue(queries.complete(state,1))
            self.assertNotEqual(fresh['evidence_handle'],prior['evidence_handle'])
            self.assertFalse(state.receipts)
            from jarvis.assistant_primary_writing import observed_reply_context
            reply=observed_reply_context(state)
            changed=reply['changed_calendar_references'][0]
            self.assertEqual((changed['outcome_ids'],changed['status'],changed['source_error']),
                ([1],'prior_occurrence_reference_stale','event_changed'))
            self.assertEqual(reply['calendar_reads'][0]['reference'],fresh['evidence_handle'])

    async def test_named_learning_change_offers_no_unrequested_inspection_before_its_receipt(self):
        state=session(goal('Change the named learning category',work='governed_operation',evidence='operation_results'))
        state.turn.update(primary_focus_enabled=True,scoped_learning_selected=True,
            primary_governed_choices={1:'assistant_settings_change'})
        definition=self.tools.exposed('assistant_settings',state)['function']['parameters']
        self.assertEqual(definition['properties']['operation']['enum'],['preview_change'])
        validate({'operation':'preview_change','setting':'adaptive_learning','category':'temperature',
            'value':'off'},definition)
        with self.assertRaises(ToolError):
            validate({'operation':'inspect','setting':'adaptive_learning'},definition)
        state.turn['scoped_learning_selected']=False
        definition=self.tools.exposed('assistant_settings',state)['function']['parameters']
        validate({'operation':'inspect','setting':'adaptive_learning'},definition)

    async def test_revision_retires_only_one_shared_owner_and_requires_a_new_real_proof(self):
        from jarvis.assistant_agent_api import tool_result_view
        from jarvis.assistant_observations import ledger
        from jarvis.assistant_required_inputs import begin,observations
        state=session(goal('Read first date'),goal('Read second date'))
        wrong={**self.selector,'date':'2026-10-30'}
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            self.begin(state,self.selector,self.selector)
            begin(state,[['dated_calendar_content'],['dated_calendar_content']],calendar_read_permitted=True)
            old=queries.available(state)[0];before=await self.read(state,old,1,2)
            old_proof=before['evidence_handle'];old_event=before['data']['events'][0]['event_handle']
            state.turn['primary_query_pages']['old-page']={'query_reference':old,'owners':[1,2]}
            preview=tool_result_view('calendar_lookup',before,state)
            original_fields=preview['data']['calendar_original_fields']['arguments']
            book=ledger(state)
            archived=book.archive(book.render('calendar_lookup',{'query_reference':old},before,state,[]),state)
            archive_page=archived['read_archived_result']['arguments']
            for page in (original_fields,archive_page):
                self.assertNotIn(page['page_handle'],state.turn['primary_query_pages'])
                restored=await self.tools.execute('assistant_context',page,state,
                    invocation=queries.ReadInvocation.current(state,[1]))
                self.assertEqual(restored['evidence_handle'],old_proof)
                outcomes.record_call('assistant_context',page,restored,[1],state,source_read=False,effect='context')
            self.assertEqual(observations(state,1)[0]['state'],'observed')
            prior=deepcopy(state.turn['outcome_observations']);handles=set(state.handles)
            revise=self.tools.exposed(queries.REVISION_TOOL,state)
            self.assertEqual(revise['primary_work_bindings'],[[1],[2]])
            options={'messages':[{'role':'system','content':'Fictional test'}],'tools':[revise],'outcome_ids':[1,2]}
            _,wire,_=self.provider._structured_envelope(**options)
            frame={'tool':queries.REVISION_TOOL,'arguments':{'selector':wrong},'outcome_ids':[1]}
            validate({'calls':[frame]},wire)
            with self.assertRaises(ToolError):validate({'calls':[{**frame,'outcome_ids':[1,2]}]},wire)
            with self.assertRaises(ToolError):await self.tools.execute(queries.REVISION_TOOL,
                {'selector':self.selector},state,invocation=queries.ReadInvocation.current(state,[1]))
            result=await self.tools.execute(queries.REVISION_TOOL,{'selector':wrong},state,
                invocation=queries.ReadInvocation.current(state,[1]))
            new=result['data']['query_reference']
            self.assertFalse(result['data']['source_read_performed'])
            self.assertNotIn('evidence_handle',result);self.assertIsNone(result.get('receipt'))
            self.assertEqual(set(state.handles)-handles,{new})
            self.assertEqual(state.turn['outcome_observations'],prior)
            self.assertEqual(state.turn['primary_queries'][old]['owners'],[1,2])
            self.assertEqual(queries.required(state,1),[new]);self.assertEqual(queries.required(state,2),[old])
            self.assertFalse(queries.complete(state,1));self.assertTrue(queries.complete(state,2))
            self.assertEqual(observations(state,1)[0]['state'],'pending')
            self.assertEqual(observations(state,1)[0]['proof_handles'],[])
            self.assertEqual(observations(state,2)[0]['proof_handles'],[old_proof])
            self.assertEqual(queries.owners(state,old),[2])
            for name,args in (('calendar_lookup',{'query_reference':old}),
                    ('assistant_context',{'operation':'read_page','page_handle':'old-page'}),
                    ('assistant_context',original_fields),('assistant_context',archive_page)):
                with self.subTest(name=name),self.assertRaises(ToolError):
                    queries.prepare(name,args,state,queries.ReadInvocation.current(state,[1]))
                queries.prepare(name,args,state,queries.ReadInvocation.current(state,[2]))
            self.assertFalse(outcomes.owned_references(state,1))
            with self.assertRaises(ToolError):await self.tools.execute(queries.REVISION_TOOL,{'selector':self.selector},
                state,invocation=queries.ReadInvocation.current(state,[2]))
            new_proof=(await self.read(state,new,1))['evidence_handle']
            self.assertNotEqual(new_proof,old_proof)
            self.assertTrue(queries.complete(state,1))
            self.assertEqual(observations(state,1)[0]['proof_handles'],[new_proof])
            with self.assertRaises(ToolError):outcomes.validate_final(final(state,answered(1,old_proof),answered(2,old_proof)),state)
            checked=final(state,answered(1,new_proof),answered(2,old_proof))
            outcomes.validate_final(checked,state)
            with self.assertRaises(ToolError) as caught:
                queries.validate_final({**checked,'evidence_handles':[new_proof],'focus_event_handles':[old_event]},state)
            self.assertEqual(caught.exception.code,'superseded_calendar_focus')
            queries.validate_final({**checked,'evidence_handles':[new_proof,old_proof],'focus_event_handles':[old_event]},state)
            self.assertFalse(state.receipts)

    async def test_actual_scope_feedback_can_offer_one_of_several_original_read_goals_without_choosing_it(self):
        state=session(goal('Read the dated preparation'),goal('Read compatible usual kit'))
        original_goals=deepcopy(state.turn['primary_outcomes'])
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            self.begin(state,{'kind':'none'},{'kind':'none'})
            self.assertEqual(self.tools.calendar_revision_owners(state),[])
            state.turn['primary_query_scope_feedback']=True
            self.assertEqual(self.tools.calendar_revision_owners(state),[1,2])
            self.assertEqual(self.tools.exposed(queries.REVISION_TOOL,state)['primary_work_bindings'],[[1],[2]])
            self.assertFalse(queries.available(state))
            with self.assertRaises(ToolError):
                await self.tools.execute(queries.REVISION_TOOL,{'selector':self.selector},state,
                    invocation=queries.ReadInvocation.current(state,[1,2]))
            self.assertNotIn('primary_query_revision',state.turn)
            revised=await self.tools.execute(queries.REVISION_TOOL,{'selector':self.selector},state,
                invocation=queries.ReadInvocation.current(state,[1]))
            reference=revised['data']['query_reference']
            self.assertFalse(revised['data']['source_read_performed']);self.assertNotIn('evidence_handle',revised)
            self.assertEqual(queries.required(state,1),[reference]);self.assertEqual(queries.required(state,2),[])
            self.assertEqual(state.turn['primary_queries'][reference]['selector'],self.selector)
            self.assertEqual(self.tools.calendar_revision_owners(state),[])
            self.assertEqual(state.turn['primary_outcomes'],original_goals)
            self.provider._post_unchecked.assert_not_called();self.assertFalse(state.receipts)
            value=await self.read(state,reference,1);proof=value['evidence_handle']
            self.assertIn(proof,outcomes.owned_references(state,1));self.assertNotIn(proof,outcomes.owned_references(state,2))
            with self.assertRaises(ToolError):
                outcomes.validate_final(final(state,answered(1,proof),answered(2,proof)),state)

    async def test_pending_timing_can_correct_only_its_own_empty_calendar_read(self):
        from jarvis.assistant_required_inputs import begin, observations
        state = session(goal('Read and calculate appointment departure', work='new_journey_timing'),
                        goal('Read another appointment'))
        wrong = {**self.selector, 'member_ids': ['linda']}
        with calendar_scope({'actor': 'fixture', 'read': True, 'write': False}):
            self.begin(state, wrong, wrong)
            begin(state, [['dated_calendar_content'], ['dated_calendar_content']], calendar_read_permitted=True)
            old, = queries.required(state, 1)
            self.assertEqual(self.tools.calendar_revision_owners(state), [2])
            value = await self.read(state, old, 1)
            self.assertEqual(value['status'], 'ok_empty')
            self.assertFalse(outcomes.progress(state)[0]['observed_work_ready'])
            self.assertEqual(self.tools.calendar_revision_owners(state), [1, 2])
            self.assertIn(queries.REVISION_TOOL, {tool['function']['name'] for tool in self.tools.initial(state)})
            definition = self.tools.exposed(queries.REVISION_TOOL, state)
            self.assertEqual(definition['primary_work_bindings'], [[1], [2]])
            proof = value['evidence_handle']
            self.assertIn(proof, outcomes.owned_references(state, 1))
            revised = await self.tools.execute(queries.REVISION_TOOL, {'selector': self.selector}, state,
                invocation=queries.ReadInvocation.current(state, [1]))
            new = revised['data']['query_reference']
            self.assertFalse(revised['data']['source_read_performed'])
            self.assertNotIn('evidence_handle', revised)
            self.assertFalse(revised.get('receipt'))
            self.assertEqual(queries.required(state, 1), [new])
            self.assertEqual(queries.required(state, 2), [old])
            self.assertNotIn(proof, outcomes.owned_references(state, 1))
            self.assertEqual(observations(state, 1)[0]['state'], 'pending')
            self.assertFalse(outcomes.can_submit(state))
            self.assertEqual(self.tools.calendar_revision_owners(state), [])
            current = await self.read(state, new, 1)
            self.assertEqual(current['status'], 'ok')
            self.assertTrue(current['data']['events'])
            self.assertFalse(outcomes.progress(state)[0]['observed_work_ready'])
            self.assertFalse(state.receipts)

    async def test_timing_revision_unavailable_after_a_found_appointment_or_calculation(self):
        from jarvis.assistant_required_inputs import begin
        wrong = {**self.selector, 'member_ids': ['linda']}
        with calendar_scope({'actor': 'fixture', 'read': True, 'write': False}):
            for selector in (self.selector, wrong):
                with self.subTest(selector=selector):
                    state = session(goal('Calculate the departure', work='new_journey_timing'))
                    self.begin(state, selector)
                    begin(state, [['dated_calendar_content']], calendar_read_permitted=True)
                    ref, = queries.required(state, 1)
                    value = await self.read(state, ref, 1)
                    if selector == wrong:
                        self.assertEqual(value['status'], 'ok_empty')
                        proof = state.evidence({'status': 'ok', 'data': {'leave_at': '16:30'}})
                        outcomes.record_call('event_journey', {}, proof, [1], state, source_read=True, effect='read')
                        self.assertTrue(outcomes.progress(state)[0]['observed_work_ready'])
                    else:
                        self.assertEqual(value['status'], 'ok')
                    self.assertNotIn(queries.REVISION_TOOL, self.tools.capability_names(state))
                    with self.assertRaises(ToolError):
                        await self.tools.execute(queries.REVISION_TOOL, {'selector': wrong}, state,
                            invocation=queries.ReadInvocation.current(state, [1]))

    async def test_revision_cannot_bypass_permission_dependency_document_extent_or_generation(self):
        state=session(goal('Read guide',document='full_document'),goal('Read dated appointment',after=[1]))
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            self.begin(state,{'kind':'none'},self.selector)
            self.assertNotIn(queries.REVISION_TOOL,self.tools.capability_names(state))
            state=session(goal('Read appointment'));self.begin(state,self.selector)
            initial=deepcopy(state.turn['primary_queries'])
            with self.assertRaises(ToolError):await self.tools.execute(queries.REVISION_TOOL,{'selector':{'kind':'none'}},
                state,invocation=queries.ReadInvocation.current(state,[1]))
            old=queries.ReadInvocation.current(state,[1]);state.generation+=1
            with self.assertRaises(ToolError):await self.tools.execute(queries.REVISION_TOOL,
                {'selector':{**self.selector,'date':'2026-10-30'}},state,invocation=old)
            self.assertEqual(state.turn['primary_queries'],initial)
        with calendar_scope({'actor':'fixture','read':False,'write':False}):
            state=session(goal('Read appointment'));self.begin(state,self.selector)
            with self.assertRaises(ToolError) as caught:
                await self.tools.execute(queries.REVISION_TOOL,{'selector':{**self.selector,'date':'2026-10-30'}},
                    state,invocation=queries.ReadInvocation.current(state,[1]))
            self.assertEqual(caught.exception.status,'forbidden')
            self.assertNotIn(queries.REVISION_TOOL,self.tools.capability_names(state))

    async def test_conversation_sibling_cannot_cite_an_unowned_retired_calendar_proof(self):
        state=session(goal('Check the requested appointment'),goal('Answer from conversation',evidence='conversation'))
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            self.begin(state,self.selector,{'kind':'none'})
            old=queries.available(state)[0]
            old_proof=(await self.read(state,old,1))['evidence_handle']
            revision=await self.tools.execute(queries.REVISION_TOOL,
                {'selector':{**self.selector,'date':'2026-10-30'}},state,
                invocation=queries.ReadInvocation.current(state,[1]))
            new=revision['data']['query_reference']
            new_proof=(await self.read(state,new,1))['evidence_handle']
            schema=outcomes.final_schema(state,[old_proof,new_proof])
            sibling=schema['items']['oneOf'][1]['properties']['references']
            self.assertNotIn(old_proof,sibling['items'].get('enum',[]))
            with self.assertRaises(ToolError) as caught:
                outcomes.validate_final(final(state,answered(1,new_proof),answered(2,old_proof)),state)
            self.assertEqual(caught.exception.code,'superseded_calendar_proof')
            outcomes.validate_final(final(state,answered(1,new_proof),answered(2)),state)
            self.assertFalse(state.receipts)

    async def test_blocked_lock_outcome_cannot_publish_an_unproved_completion(self):
        state=session(goal('Attempt the requested lock change',work='governed_operation',evidence='operation_results'))
        self.begin(state,{'kind':'none'})
        lock=state.handle('entity','lock.side_door')
        args={'domain':'lock','service':'unlock','entity_handles':[lock],'service_data':{}}
        outcomes.record_call('home_action',args,{'status':'forbidden','data':{'reason_code':'fictional_denial'}},
            [1],state,source_read=False,effect='home_action')
        self.provider.extract_completion_claims=Mock(return_value=[])
        call={'response_type':'answer','reply_language':'en-GB','outcome_statuses':'B',
            'outcome_proofs':{'outcome_1':[]}}
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            with self.assertRaises(ToolError) as caught:
                await self.runtime._review_answer_sources({**call,'answer':'The side door is now unlocked.'},state)
            self.assertEqual(caught.exception.code,'answer_not_grounded')
            self.assertIn('no matching current confirmed receipt',caught.exception.message)
            self.provider.extract_completion_claims.assert_not_called()
            await self.runtime._review_answer_sources({**call,'answer':'I could not unlock the side door.'},state)
        self.assertFalse(state.receipts)
        self.provider.extract_completion_claims.assert_called_once()

    async def test_revision_eligibility_closes_when_only_document_content_remains(self):
        state=session(goal('Read dated appointment'),goal('Read guide',document='full_document'))
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            self.begin(state,self.selector,{'kind':'none'})
            self.assertIn(queries.REVISION_TOOL,self.tools.capability_names(state))
            await self.read(state,queries.available(state)[0],1)
            self.assertTrue(outcomes.document_phase(state))
            self.assertNotIn(queries.REVISION_TOOL,self.tools.capability_names(state))
            self.assertNotIn(queries.REVISION_TOOL,{tool['function']['name'] for tool in self.tools.initial(state)})
            before=deepcopy(state.turn['primary_queries'])
            selector={**self.selector,'date':'2026-10-30'}
            invocation=queries.ReadInvocation.current(state,[1])
            with self.assertRaises(ToolError) as caught:
                await self.tools.execute(queries.REVISION_TOOL,{'selector':selector},state,invocation=invocation)
            self.assertEqual(caught.exception.code,'capability_not_available')
            with self.assertRaises(ToolError) as caught:
                queries.revise(state,selector,invocation,self.tools.sources.range)
            self.assertEqual(caught.exception.code,'calendar_revision_unavailable')
            self.assertEqual(state.turn['primary_queries'],before)

    async def test_actual_missing_calendar_proof_feedback_allows_one_qwen_selected_read(self):
        for profile_only in (True,False):
            with self.subTest(profile_only=profile_only):
                await self.missing_calendar_proof(profile_only)

    async def missing_calendar_proof(self,profile_only):
        self.provider.declare_user_goals=Mock(return_value=({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Explain why the rehearsal is missing',evidence='conversation')]},
            {'same_primary':True,'primary_calendar_query_definitions':[{'kind':'none'}],
             'primary_required_input_families':[[]],'primary_governed_choices':[None]}))
        self.provider.extract_completion_claims=Mock(return_value=[])
        key='missing-calendar-proof-'+str(profile_only);steps=[]
        def choose(**kwargs):
            step=len(steps);steps.append(step)
            _,state=self.runtime.state(key,'phone')
            offered={entry['function']['name'] for entry in kwargs['tools']}
            frame=kwargs['messages'][0]['content']
            data=json.loads(frame.split('\nFRESH SOURCE DATA ',1)[1].split('\nEND REFERENCE DATA.',1)[0])
            def latest(tool):
                return next(json.loads(row['content']) for row in reversed(kwargs['messages'])
                    if row.get('tool_name')==tool)
            def finish(answer,proof):
                return 'reply_with_sources',{'response_type':'answer','reply_language':'en-GB','answer':answer,
                    'outcome_statuses':'A','outcome_proofs':{'outcome_1':[proof] if proof else []}}
            blocked=1 if profile_only else 0
            if step==0:
                self.assertNotIn('calendar_lookup',offered)
                self.assertNotIn('current_written_weekday_dates',data)
                self.assertNotIn(queries.REVISION_TOOL,kwargs.get('deferred_tool_names',[]))
                if profile_only:name,args='household_read',{'topics':['school'],'member_ids':['mia']}
                else:name,args=finish('The event did not appear in the calendars that were checked.',None)
            elif profile_only and step==blocked:
                name,args=finish('There are no appointments for Mia tomorrow.',latest('household_read')['evidence_handle'])
            elif step==blocked+1:
                self.assertTrue(state.turn['primary_query_scope_feedback'])
                self.assertEqual(latest('reply_with_sources')['error']['code'],'answer_not_grounded')
                self.assertIn(queries.REVISION_TOOL,offered)
                self.assertNotIn('calendar_lookup',offered)
                self.assertEqual(data['current_written_weekday_dates']['items'],[{'weekday':'Thursday',
                    'upcoming_including_today':'2026-10-29','next':'2026-10-29','this_week':'2026-10-29'}])
                name,args=queries.REVISION_TOOL,{'selector':self.selector}
            elif step==blocked+2:
                self.assertIn('calendar_lookup',offered)
                self.assertNotIn(queries.REVISION_TOOL,offered)
                self.assertNotIn('current_written_weekday_dates',data)
                proof=latest(queries.REVISION_TOOL)
                self.assertFalse(proof['data']['source_read_performed']);self.assertNotIn('observation_id',proof)
                name,args='calendar_lookup',{'query_reference':proof['data']['query_reference']}
            elif step==blocked+3:
                name,args=finish('Mia has band rehearsal at 15:40 tomorrow.',latest('calendar_lookup')['evidence_handle'])
            else:raise AssertionError('Unexpected additional inference')
            return {'message':{'role':'assistant','content':'','tool_calls':[
                {'function':{'name':name,'arguments':args},'outcome_ids':[1]}]}}
        self.provider.tool_chat=Mock(side_effect=choose)
        async def unused():raise AssertionError('No legacy intent route')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            result=await self.runtime.process(unused,'Why is the rehearsal missing from Mia’s plans on Thursday?',key,'phone')
        self.assertEqual(result['status'],'success',result)
        self.assertEqual(len(steps),5 if profile_only else 4)
        self.assertIn('band rehearsal at 15:40',result['message'])
        self.assertFalse(result['assistant_receipts'])
        self.provider._post_unchecked.assert_not_called()
