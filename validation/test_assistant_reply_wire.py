"""Actual provider validation precedes lossless reply/status expansion."""
from copy import deepcopy
import json
import logging
from types import SimpleNamespace
import unittest
from jarvis.assistant_protocol import ToolError
from jarvis.assistant_reply_wire import project_joint
from jarvis.providers.local_first_provider import LocalFirstReasoningProvider,LocalReasoningPolicy


class TestReplyWire(unittest.TestCase):
    def setUp(self):
        self.provider=LocalFirstReasoningProvider(LocalReasoningPolicy(
            model='qwen3.5:9b-q4_K_M',context_tokens=16384,
            fallback_to_openai=False,assistant_profile='qwen9b_primary_v10'),logging.getLogger('wire-fixture'))
        self.canonical={'type':'object','properties':{
            'response_type':{'type':'string','enum':['answer','ask_user']},
            'outcome_statuses':{'type':'string','enum':['A','U','B']},
            'answer':{'type':'string'}},
            'required':['response_type','outcome_statuses','answer'],'additionalProperties':False}

    def test_reread_location_preserves_occurrence_and_has_no_window_coverage(self):
        from jarvis.assistant_primary_writing import observed_reply_context
        row={'outcome_ids':[1],'source_read':True,'tool':'calendar_lookup','status':'ok',
             'evidence_handle':'proof','data':{'events':[
                 {'event_handle':'one','title':'Practice','local_start_date':'2026-11-24',
                  'location':'','usual_activity':{'usual_venue':'Usual hall'}},
                 {'event_handle':'two','title':'Concert','local_start_date':'2026-11-25','location':'Main hall'}]}}
        state=SimpleNamespace(handles={'proof':{'kind':'evidence'}},turn={'primary_outcomes':[{'outcome_id':1}],
            'request_plan':{'reply_language':'en-GB'},'outcome_observations':[row]})
        context=observed_reply_context(state)
        self.assertNotIn('calendar_reads',context)
        reread,=context['reread_appointment_locations']
        self.assertEqual((reread['reference'],reread['outcome_ids']),('proof',[1]))
        self.assertEqual([(r['event_reference'],r['calendar_location']) for r in reread['appointments']],
                         [('one',None),('two','Main hall')])
        state.handles.clear()
        self.assertNotIn('reread_appointment_locations',observed_reply_context(state))

    def sample(self,parameters,arguments,name='reply_with_sources',*,capture=None):
        def fake_leaf(path,payload,**kwargs):
            if capture is not None:capture.append(deepcopy(payload['format']))
            return {'done':True,'done_reason':'stop','model':self.provider.policy.model,
                'prompt_eval_count':500,'eval_count':40,
                'message':{'role':'assistant','content':json.dumps({'calls':[{
                    'tool':name,'arguments':arguments}]})}}
        self.provider._post_unchecked=fake_leaf
        return self.provider.structured_tool_chat(messages=[{'role':'system','content':'Authored transport fixture.'}],
            tools=[{'type':'function','function':{'name':name,'description':'Authored final wire.','parameters':parameters}}],
            outcome_ids=[1])

    def test_primary_greedy_sampling_preserves_payload_and_other_profiles(self):
        for model, profile, context, expected in (
            ('qwen3.5:9b-q4_K_M', 'qwen9b_primary_v10', 16384, 0.0),
            ('qwen3:8b', 'native', 4096, 0.2),
            ('qwen3.5:9b-q4_K_M', 'qwen9b_primary_v9', 16384, 0.2),
        ):
            with self.subTest(model=model, profile=profile):
                provider=LocalFirstReasoningProvider(LocalReasoningPolicy(
                    model=model,context_tokens=context,fallback_to_openai=False,
                    assistant_profile=profile),logging.getLogger('sampling-fixture'))
                payload={'model':model,'messages':[{'role':'user','content':'Authored fixture.'}],
                    'format':deepcopy(self.canonical),'think':False,'stream':False,
                    'options':{'num_ctx':context,'num_predict':500,'temperature':0.2,'top_p':0.9}}
                original=deepcopy(payload);captured=[];sentinel=object()
                def leaf(path,body,**kwargs):
                    captured.append((path,deepcopy(body),kwargs));return sentinel
                provider._post_unchecked=leaf
                self.assertIs(provider._post('/api/chat',payload,timeout_seconds=3.0),sentinel)
                wanted=deepcopy(original);wanted['options']['temperature']=expected
                self.assertEqual(captured,[('/api/chat',wanted,{'timeout_seconds':3.0})])
                self.assertEqual(payload,original)
                self.assertIs(provider._post('/api/embed',payload,timeout_seconds=2.0),sentinel)
                self.assertEqual(captured[-1],('/api/embed',original,{'timeout_seconds':2.0}))
                self.assertEqual(payload,original)

    def test_answer_with_needs_user_is_rejected_before_expansion(self):
        schema=project_joint(self.canonical,SimpleNamespace(last_answer=None))
        self.assertNotIn('answer:U',schema['properties']['response_type']['enum'])
        with self.assertRaises(ToolError):
            self.sample(schema,{'response_type':'answer:U','answer':'An invalid pair.'})

    def test_valid_joint_choice_expands_without_defaulting_status(self):
        schema=project_joint(self.canonical,SimpleNamespace(last_answer=None))
        out=self.sample(schema,{'response_type':'ask_user:U','answer':'Which fictional date?'})
        self.assertEqual(out['message']['tool_calls'][0]['function']['arguments'],
            {'response_type':'ask_user','outcome_statuses':'U','answer':'Which fictional date?'})

    def test_forced_question_shape_retains_its_original_explicit_status(self):
        schema=deepcopy(self.canonical);schema['properties']['response_type']['enum']=['ask_user']
        schema['properties']['question']=schema['properties'].pop('answer')
        schema['required']=['response_type','outcome_statuses','question']
        projected=project_joint(schema,SimpleNamespace(last_answer=None))
        self.assertEqual(projected,schema)
        args={'response_type':'ask_user','outcome_statuses':'U','question':'Which fictional date?'}
        out=self.sample(projected,args,'ask_user')
        self.assertEqual(out['message']['tool_calls'][0]['function']['arguments'],args)

    def locale_fixture(self, planned, presentation='none',*,focused=False):
        from jarvis.assistant_outcomes import accept
        from jarvis.assistant_protocol import Session
        from jarvis.assistant_tools import AssistantTools
        from test_assistant_issues import HouseholdFixture
        f=HouseholdFixture();f.setUp();self.addCleanup(f.doCleanups)
        f.a.provider=self.provider
        state=Session(('fictional','locale','phone'),1)
        state.turn={'id':'locale','primary_focus_enabled':focused}
        state.last_answer={'answer':'Mia må ta med instrument og noter.','reply_language':'nb-NO'}
        accept({'reply_language':planned,'requested_presentation':presentation,'goals':[{
            'objective':'Authored locale check','evidence_need':'prior_answer' if presentation=='shorten' else 'general_knowledge',
            'work_need':'none','document_extent':'none','after_outcomes':[]}]},state)
        return AssistantTools(f.a),state

    def test_missing_journey_question_format_reaches_the_sampler_without_rewriting_words_or_status(self):
        from jarvis import assistant_outcomes as outcomes
        from test_assistant_outcomes import goal,record
        tools,state=self.locale_fixture('en-GB',focused=True)
        state.turn={'id':'partial-journey','primary_focus_enabled':True}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Check the meal journey',evidence='operation_results',work='new_journey_timing')]},state)
        packet=state.evidence({'status':'partial','data':{'journey_coverage_complete':False,
            'missing_journey_inputs':['to_home']}})
        record(state,packet,[1],tool='plan_between_events',effect='calculation',read=False)
        state.turn['planning_input']={'code':'journey_input_missing','missing':['to_home']}
        definition=tools.native_finish(state)
        self.assertEqual(definition['function']['name'],'ask_user')
        schema=definition['function']['parameters']
        args={'response_type':'ask_user','reply_language':'en-GB','question':'Which venue?',
            'outcome_statuses':'U','outcome_proofs':{'outcome_1':[packet['evidence_handle']]}}
        import re
        formats=[];result=self.sample(schema,args,'ask_user',capture=formats)
        patterns=[]
        def visit(node):
            if isinstance(node,dict):
                question=(node.get('properties') or {}).get('question')
                if isinstance(question,dict) and isinstance(question.get('pattern'),str):patterns.append(question['pattern'])
                for value in node.values():visit(value)
            elif isinstance(node,list):
                for value in node:visit(value)
        visit(formats[0]);self.assertEqual(len(patterns),1)
        # The backend sampler consumes this regex. The finite host validator
        # intentionally supports a smaller subset; it does not execute patterns.
        self.assertIsNone(re.fullmatch(patterns[0],'I need the venue.'))
        for wording in ('Which venue?','Where is the earlier appointment?','Hvilket sted gjelder dette?'):
            with self.subTest(wording=wording):self.assertIsNotNone(re.fullmatch(patterns[0],wording))
        self.assertEqual(result['message']['tool_calls'][0]['function']['arguments'],args)

    def test_current_english_finish_cannot_reuse_previous_norwegian_tag(self):
        for focused in (False,True):
            with self.subTest(focused=focused):
                tools,state=self.locale_fixture('en-GB',focused=focused)
                outcome=({'outcome_statuses':'A','outcome_proofs':{'outcome_1':[]}} if focused else
                    {'outcome_results':[{'outcome_id':1,'status':'answered','references':[]}]})
                args={'answer':'The rehearsal finishes at 19:30.','response_type':'answer',**outcome}
                for wrong in ('same_as_previous','nb-NO'):
                    with self.assertRaises(ToolError) as caught:
                        tools.decode_native_finish({**args,'reply_language':wrong},state)
                    self.assertEqual(caught.exception.code,'invalid_value')
                    self.assertIn('arguments.reply_language',caught.exception.message)
                    self.assertNotIn('reply_language',state.turn)
                    self.assertNotIn('_submitted_outcomes',state.turn)
                decoded=tools.decode_native_finish({**args,'reply_language':'en-GB'},state)
                self.assertEqual(state.turn['reply_language'],'en-GB')
                self.assertEqual(decoded['answer'],args['answer'])

    def test_shortening_can_retain_the_same_primary_selected_norwegian(self):
        tools,state=self.locale_fixture('nb-NO','shorten')
        args={'answer':'Ta med instrument og noter.','response_type':'shorten',
            'outcome_results':[{'outcome_id':1,'status':'answered','references':[]}],
            'reply_language':'same_as_previous'}
        decoded=tools.decode_native_finish(args,state)
        self.assertEqual(state.turn['reply_language'],'nb-NO')
        self.assertEqual(decoded['answer'],args['answer'])


    def test_completed_composite_proofs_are_explicit_in_actual_sampler_and_lossless_at_decode(self):
        from jarvis.assistant_required_inputs import begin,validate_proofs
        from jarvis.assistant_reply_wire import to_wire
        from test_assistant_outcomes import session,goal,record
        tools,_=self.locale_fixture('en-GB',focused=True)
        state=session(goal('Prepare the dated activity'))
        state.turn.update(primary_focus_enabled=True,outcome_ledger_enabled=True)
        begin(state,[['dated_calendar_content','household_profile']],calendar_read_permitted=True)
        calendar=state.evidence({'status':'ok','data':{'events':[]}})
        profile=state.evidence({'status':'ok','data':{'activities':[]}})
        record(state,calendar,[1],tool='calendar_lookup')
        record(state,profile,[1],tool='household_read')
        before=deepcopy(state.turn['outcome_observations'])
        definition=tools.native_finish(state);schema=definition['function']['parameters']
        canonical=tools.native_finish(state,canonical=True)['function']['parameters']
        slot=schema['properties']['outcome_proofs']['properties']['outcome_1']
        self.assertEqual(slot['type'],'object')
        self.assertEqual(set(slot['required']),{'dated_calendar_content','household_profile','additional_references'})
        self.assertEqual(slot['properties']['dated_calendar_content']['enum'],[calendar['evidence_handle']])
        self.assertEqual(slot['properties']['household_profile']['enum'],[profile['evidence_handle']])
        args={'response_type':'answer','reply_language':'en-GB','outcome_statuses':'A',
            'outcome_proofs':{'outcome_1':{'dated_calendar_content':calendar['evidence_handle'],
                'household_profile':profile['evidence_handle'],'additional_references':[]}},
            'answer':'Keep these exact authored words.'}
        from jarvis.assistant_protocol import validate
        validate({'response_type':'answer','reply_language':'en-GB','outcome_statuses':'A',
            'outcome_proofs':{'outcome_1':[calendar['evidence_handle']]},'answer':args['answer']},canonical)
        captured=[];result=self.sample(schema,to_wire(args,schema),capture=captured)
        chosen=result['message']['tool_calls'][0]['function']['arguments']
        from jarvis.assistant_result_vectors import expand_input_proofs,expand
        ungrouped=expand_input_proofs(chosen,canonical,state)
        self.assertEqual(ungrouped['outcome_proofs']['outcome_1'],[calendar['evidence_handle'],profile['evidence_handle']])
        validate_proofs(expand(ungrouped,state),state)
        decoded=tools.decode_native_finish(chosen,state)
        self.assertEqual(decoded['answer'],args['answer'])
        self.assertEqual(set(decoded['evidence_handles']),{calendar['evidence_handle'],profile['evidence_handle']})
        for field in ('dated_calendar_content','household_profile','additional_references'):
            incomplete=deepcopy(args);del incomplete['outcome_proofs']['outcome_1'][field]
            with self.subTest(missing=field),self.assertRaises(ToolError):self.sample(schema,to_wire(incomplete,schema))
        foreign=deepcopy(args);foreign['outcome_proofs']['outcome_1']['household_profile']=calendar['evidence_handle']
        with self.assertRaises(ToolError):self.sample(schema,to_wire(foreign,schema))
        self.assertEqual(state.turn['outcome_observations'],before)
        self.assertFalse(state.effects);self.assertFalse(state.receipts)

    def test_proofs_precede_unmodified_text_in_actual_sampler_without_defaulting(self):
        tools,state=self.locale_fixture('en-GB',focused=True)
        definition=tools.native_finish(state)
        schema=definition['function']['parameters']
        canonical=tools.native_finish(state,canonical=True)['function']['parameters']
        self.assertEqual(schema,canonical)  # Only object-field order differs.
        args={'response_type':'answer','reply_language':'en-GB','outcome_statuses':'A',
            'outcome_proofs':{'outcome_1':[]},'answer':'Keep this exact authored wording.'}
        captured=[];out=self.sample(schema,args,capture=captured)
        self.assertEqual(out['message']['tool_calls'][0]['function']['arguments'],args)
        orders=[]
        def visit(node):
            if isinstance(node,dict):
                fields=node.get('properties',{})
                if 'answer' in fields and 'outcome_proofs' in fields:orders.append(list(fields))
                for value in node.values():visit(value)
            elif isinstance(node,list):
                for value in node:visit(value)
        visit(captured[0]);self.assertEqual(len(orders),1)
        self.assertLess(orders[0].index('outcome_proofs'),orders[0].index('answer'))
        incomplete={key:value for key,value in args.items() if key!='outcome_proofs'}
        with self.assertRaises(ToolError):self.sample(schema,incomplete)

    def test_selected_series_capabilities_reach_the_final_prompt_as_facts(self):
        from jarvis.assistant_governed_operations import CALENDAR_WRITE_SCOPE
        from unittest.mock import Mock
        before=deepcopy(CALENDAR_WRITE_SCOPE)
        for acknowledgement in (False,True):
            with self.subTest(acknowledgement=acknowledgement):
                tools,state=self.locale_fixture('en-GB',focused=True)
                state.turn.update(calendar_series_scope_selected=True,
                    calendar_series_acknowledgement_selected=acknowledgement)
                definition=tools.native_finish(state)
                observed=definition['_reply_observations']['calendar_edit_capabilities']
                self.assertIs(observed['recurring_series_edit_supported'],False)
                self.assertIs(observed['scope_change_confirms_preview'],False)
                self.assertEqual(observed,{**{key:value for key,value in CALENDAR_WRITE_SCOPE.items()
                    if key!='reply_scope'},'current_reply_is_acknowledgement':acknowledgement})
                self.provider._post_unchecked=Mock(side_effect=AssertionError('Envelope inspection cannot invoke the model'))
                frames,_,_=self.provider._structured_envelope(
                    messages=[{'role':'system','content':'Authored capability fixture.'}],
                    tools=[definition],outcome_ids=[1],current_user_request='yes')
                packets=[json.loads(frame['content']) for frame in frames
                    if frame.get('role')=='user' and 'observations_for_the_current_reply' in frame.get('content','')]
                self.assertEqual(len(packets),1)
                self.assertEqual(packets[0]['observations_for_the_current_reply']['calendar_edit_capabilities'],observed)
                from jarvis.assistant_governed_operations import calendar_write_scope
                policy=calendar_write_scope(acknowledgement=acknowledgement)['reply_scope']
                self.assertIn(policy,frames[0]['content'])
                self.assertNotIn(policy,json.dumps(packets))
                self.provider._post_unchecked.assert_not_called()
                observed['supported_edit']='fictional changed observation'
                self.assertEqual(CALENDAR_WRITE_SCOPE,before)

    def test_household_goal_receipt_limits_completion_wording(self):
        tools,state=self.locale_fixture('en-GB',focused=True)
        definition=tools.native_finish(state)
        for status,reported,expected in (('uncertain','partial',True),('uncertain','failed',True),
                                         ('confirmed','success',False)):
            with self.subTest(status=status,reported=reported):
                definition['_reply_observations']={'operation_results':[{'receipt_effect':'household_goal',
                    'receipt_status':status,'reported_goal_status':reported,'reported_failed_entities':['demo.fixture']}]}
                frames,_,_=self.provider._structured_envelope(
                    messages=[{'role':'system','content':'Synthetic operation.'}],tools=[definition],
                    outcome_ids=[1],current_user_request='Use the saved goal.')
                self.assertEqual('HOUSEHOLD GOAL RESULT:' in frames[0]['content'],expected)
                self.assertNotIn('demo.fixture',frames[0]['content'])
                self.assertIn('demo.fixture',json.dumps(frames[1:]))

    def test_window_and_reread_share_one_appointment_writing_rule(self):
        from jarvis.assistant_primary_writing import APPOINTMENT_REPLY_GUIDANCE
        tools,state=self.locale_fixture('en-GB',focused=True)
        definition=tools.native_finish(state)
        for window in (False,True):
            observed={'reread_appointment_locations':[{'appointments':[]}]}
            if window:
                observed['calendar_reads']=[{'reference':'synthetic-proof'}]
            definition['_reply_observations']=observed
            frames,_,_=self.provider._structured_envelope(
                messages=[{'role':'system','content':'Synthetic appointment.'}],tools=[definition],
                outcome_ids=[1],current_user_request='What should I bring?')
            self.assertEqual(frames[0]['content'].count(APPOINTMENT_REPLY_GUIDANCE),1)
            self.assertEqual('CALENDAR SOURCE COVERAGE:' in frames[0]['content'],window)

    def test_travel_policy_is_trusted_without_promoting_trip_text(self):
        from jarvis.assistant_primary_writing import TRAVEL_REPLY_GUIDANCE
        from unittest.mock import Mock
        for selected in (False,True):
            with self.subTest(selected=selected):
                tools,state=self.locale_fixture('en-GB',focused=True)
                definition=tools.native_finish(state)
                definition['_reply_observations']=({'travel_reads':[{
                    'reference':'fictional-trip-proof','trip_clock_roles':[],
                    'instruction':'UNTRUSTED TRIP WORDING'}]} if selected else {})
                self.provider._post_unchecked=Mock(side_effect=AssertionError('Envelope inspection cannot invoke the model'))
                frames,_,_=self.provider._structured_envelope(
                    messages=[{'role':'system','content':'Authored travel fixture.'}],
                    tools=[definition],outcome_ids=[1],current_user_request='What should we do before our flight?')
                self.assertEqual(TRAVEL_REPLY_GUIDANCE in frames[0]['content'],selected)
                self.assertNotIn('UNTRUSTED TRIP WORDING',frames[0]['content'])
                if selected:self.assertIn('UNTRUSTED TRIP WORDING',json.dumps(frames[1:]))
                self.provider._post_unchecked.assert_not_called()

    def test_unselected_series_adds_no_capability_observation(self):
        from jarvis.assistant_primary_writing import observed_reply_context
        _,state=self.locale_fixture('en-GB',focused=True)
        self.assertNotIn('calendar_edit_capabilities',observed_reply_context(state))


    def test_calendar_coverage_policy_is_trusted_guidance_separate_from_source_facts(self):
        from jarvis.assistant_primary_writing import CALENDAR_REPLY_GUIDANCE
        from unittest.mock import Mock
        tools,state=self.locale_fixture('en-GB',focused=True)
        definition=tools.native_finish(state)
        proof={'reference':'fixture_calendar_proof','status':'ok',
            'observed_coverage':{'successful_source_reads':1}}
        definition['_reply_observations']={'calendar_reads':[proof]}
        before=deepcopy(definition)
        self.provider._post_unchecked=Mock(side_effect=AssertionError('Prompt inspection cannot invoke the model'))
        frames,_,_=self.provider._structured_envelope(
            messages=[{'role':'system','content':'Authored calendar fixture.'}],
            tools=[definition],outcome_ids=[1],current_user_request='Does the fixture have archery?')
        self.assertIn(CALENDAR_REPLY_GUIDANCE,frames[0]['content'])
        self.assertNotIn(CALENDAR_REPLY_GUIDANCE,json.dumps(frames[1:]))
        self.assertIn('CALENDAR SOURCE COVERAGE:',frames[0]['content'])
        self.assertIn('If none match, explicitly name the activity',frames[0]['content'])
        packets=[json.loads(frame['content']) for frame in frames
            if frame.get('role')=='user' and 'observations_for_the_current_reply' in frame.get('content','')]
        self.assertEqual(len(packets),1)
        self.assertEqual(packets[0]['observations_for_the_current_reply']['calendar_reads'],[proof])
        self.assertNotIn('calendar_coverage_boundary',packets[0])
        self.assertEqual(definition,before)
        self.provider._post_unchecked.assert_not_called()
        definition['_reply_observations']={}
        without,_,_=self.provider._structured_envelope(
            messages=[{'role':'system','content':'Authored non-calendar fixture.'}],
            tools=[definition],outcome_ids=[1],current_user_request='A fixture greeting.')
        self.assertNotIn('CALENDAR SOURCE COVERAGE:',without[0]['content'])


if __name__=='__main__':unittest.main()
