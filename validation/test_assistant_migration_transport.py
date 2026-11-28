"""Transport/verification regressions with fake model responses."""
import asyncio,json,logging,unittest
from io import BytesIO
from urllib.error import HTTPError
from types import SimpleNamespace
from unittest.mock import Mock,AsyncMock,patch
from jarvis.providers.local_first_provider import LocalFirstReasoningProvider,LocalReasoningPolicy,AssistantGenerationIncompleteError,AssistantContextCapacityError,AssistantRequestCapacityError
from jarvis.assistant_protocol import Session,ToolError
from jarvis.assistant_runtime import AssistantCoordinator
from jarvis.calendar_context import calendar_scope
import test_assistant_issues as fixtures

class TransportTests(unittest.TestCase):
    def setUp(self):
        self.p=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:4b'),logging.getLogger('fixture'))
        self.registry=[{'type':'function','function':{'name':'lookup','parameters':{'type':'object','properties':{},'required':[],'additionalProperties':False}}}]
        self.answer={'action':'answer','tool':'','arguments_json':'{}','answer':'A grounded answer.','basis':'general','effect_claim':'none','presentation':'none',
            'evidence_handles':[],'receipt_handles':[],'focus_event_handles':[],'focus_member_ids':[]}
        self.p._post=Mock(return_value={'done':True,'model':'qwen3.5:4b','message':{'content':json.dumps(self.answer)}})

    def test_compact_agenda_preserves_source_bound_school_context_and_writing(self):
        provider = LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
            assistant_profile='qwen9b_primary_v10', context_tokens=16384, fallback_to_openai=False), logging.getLogger('fixture'))
        request = 'What does Mia have after school?'
        original = ('Trusted caller context\nFRESH SOURCE DATA '
                    '{"current_checked_days":[{"school_time_boundaries":["no_recorded_usual_finish"]}]}'
                    '\nEND REFERENCE DATA. Keep the recorded school boundary.\nWRITING: use the selected language.')
        packet = {'status':'ok', 'evidence_handle':'proof', 'data':{'query_scope':{
            'start':'2026-11-09', 'last_included_date':'2026-11-09'}, 'calendar_original_fields':'page',
            'events':[{'event_handle':'event','title':'Choir','start':'2026-11-09T09:15:00+01:00'}]}}
        messages = [{'role':'system','content':original},{'role':'user','content':request},
            {'role':'assistant','tool_calls':[{'function':{'name':'calendar_lookup',
             'arguments':{'view':'titles_and_times','query_reference':'query'}}}]},
            {'role':'tool','tool_name':'calendar_lookup','content':json.dumps(packet)}]
        tools = [{'type':'function','function':{'name':'reply_with_sources','parameters':{
            'type':'object','properties':{},'required':[],'additionalProperties':False}}}]
        frames, _, _ = provider._structured_envelope(messages=messages, tools=tools, outcome_ids=[],
                                                      current_user_request=request)
        self.assertIn(original, frames[0]['content'])
        self.assertIn('local_start_clock', frames[3]['content'])
        self.assertIn('calendar_lookup', frames[2]['content'])

    def test_primary_selected_shortening_limits_are_visible_and_budgeted_without_changing_old_profiles(self):
        from copy import deepcopy
        limits={'primary_selected_presentation':'shorten','maximum_words':21,'aim_for_words':14,'previous_reply_words':29}
        registry=[{'type':'function','_presentation_limits':limits,'function':{'name':'reply_with_sources',
            'parameters':{'type':'object','properties':{'answer':{'type':'string','minLength':1}},
                'required':['answer'],'additionalProperties':False}}}]
        original=deepcopy(registry)
        for profile in ('qwen9b_primary_v9','qwen9b_primary_v10'):
            p=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',context_tokens=16384,
                fallback_to_openai=False,assistant_profile=profile),logging.getLogger('fixture'))
            p._post=Mock(return_value={'done':True,'model':p.policy.model,'message':{
                'role':'assistant','content':json.dumps({'calls':[{'tool':'reply_with_sources','arguments':{
                    'answer':'An authored short answer.'}}]})}})
            kwargs={'messages':[{'role':'system','content':'Authored presentation fixture.'},
                {'role':'user','content':'Make that shorter'}],'tools':registry,'outcome_ids':[]}
            result=p.structured_tool_chat(**kwargs);payload=p._post.call_args.args[1]
            self.assertEqual(result['request_bytes'],p.structured_request_bytes(**kwargs))
            if profile.endswith('v10'):
                constraint=json.loads(payload['messages'][-1]['content'])['host_presentation_constraint']
                self.assertEqual({key:constraint[key] for key in limits},limits)
                self.assertIn('not new facts or work',constraint['instruction'])
                self.assertEqual(payload['messages'][-2],kwargs['messages'][-1])
                bad=deepcopy(kwargs);bad['tools'][0]['_presentation_limits']['maximum_words']=30
                p._post.reset_mock()
                with self.assertRaises(ValueError):p.structured_tool_chat(**bad)
                p._post.assert_not_called()
            else:self.assertEqual(payload['messages'][-1],kwargs['messages'][-1])
        self.assertEqual(registry,original)

    def test_focused_observation_restore_alias_decodes_to_the_exact_old_page_capability(self):
        from copy import deepcopy
        from jarvis.assistant_protocol import validate
        registry=[{'type':'function','function':{'name':'assistant_context','description':'Read an exact returned result.',
            'parameters':{'type':'object','oneOf':[{'type':'object','properties':{
                'operation':{'type':'string','enum':['read_page']},
                'page_handle':{'type':'string','enum':['page_actual_calendar'],'maxLength':512}},
                'required':['operation','page_handle'],'additionalProperties':False}]}}}]
        literal={'role':'user','content':'The literal words assistant_context and read_page are part of my question.'}
        kwargs={'messages':[{'role':'system','content':'Authored source fixture.'},literal],
            'tools':registry,'current_user_request':literal['content'],'outcome_ids':[1]}
        untouched=deepcopy(kwargs)
        for profile in ('qwen9b_primary_v9','qwen9b_primary_v10'):
            p=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',context_tokens=16384,
                fallback_to_openai=False,assistant_profile=profile),logging.getLogger('fixture'))
            focused=profile.endswith('v10')
            chosen={'tool':'restore_observed_result' if focused else 'assistant_context',
                'arguments':{'operation':'restore_result' if focused else 'read_page','page_handle':'page_actual_calendar'},
                'outcome_ids':[1]}
            p._post=Mock(return_value={'done':True,'model':p.policy.model,'message':{
                'role':'assistant','content':json.dumps({'calls':[chosen]})}})
            result=p.structured_tool_chat(**kwargs)
            actual=result['message']['tool_calls']
            self.assertEqual(actual,[{'function':{'name':'assistant_context',
                'arguments':{'operation':'read_page','page_handle':'page_actual_calendar'}},'outcome_ids':[1]}])
            validate(actual[0]['function']['arguments'],registry[0]['function']['parameters'])
            self.assertEqual(result['request_bytes'],p.structured_request_bytes(**kwargs))
            self.assertEqual(p._post.call_args.args[1]['messages'][1],literal)
            for change in ({'page_handle':'page_not_returned'}, {'operation':'inspect'}):
                bad={**chosen,'arguments':{**chosen['arguments'],**change}}
                p._post.return_value['message']['content']=json.dumps({'calls':[bad]})
                with self.subTest(profile=profile,change=change),self.assertRaises(ToolError):p.structured_tool_chat(**kwargs)
        self.assertEqual(kwargs,untouched)

    def test_observation_wire_preserves_inspection_and_does_not_treat_restore_as_a_new_reader(self):
        from copy import deepcopy
        from jarvis.assistant_observation_wire import project,decode
        branch={'type':'object','properties':{'tool':{'type':'string','enum':['assistant_context']},
            'arguments':{'type':'object','properties':{'operation':{'type':'string','enum':['inspect','read_page']}}}},
            'required':['tool','arguments']}
        original=deepcopy(branch)
        self.assertEqual(project([branch]),[branch]);self.assertEqual(branch,original)
        p=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',context_tokens=16384,
            fallback_to_openai=False,assistant_profile='qwen9b_primary_v10'),logging.getLogger('fixture'))
        registry=[{'type':'function','function':{'name':'assistant_context',
            'parameters':branch['properties']['arguments']}}]
        frames,wire,_=p._structured_envelope(messages=[{'role':'system','content':'An authored mixed signature.'}],
            tools=registry,outcome_ids=[1])
        self.assertNotIn('restore_observed_result',json.dumps(wire))
        self.assertNotIn('restore_observed_result',frames[0]['content'])
        self.assertEqual(decode('docs_read',{'cursor':'actual_cursor'}),('docs_read',{'cursor':'actual_cursor'}))
        with self.assertRaises(ValueError):decode('restore_observed_result',{'operation':'inspect'})

    def test_focused_sampler_omits_only_duplicate_annotations_and_keeps_full_prompt_contract(self):
        from copy import deepcopy
        from jarvis.assistant_schema_annotations import without_descriptions
        literal={'description':'This is literal data, not a schema annotation.','type':'literal'}
        registry=[{'type':'function','function':{'name':'reply_with_sources','description':'Deliver this fictional answer.',
            'parameters':{'type':'object','description':'Full instructions remain in the prompt.',
                'properties':{'answer':{'type':'string','minLength':1,'maxLength':300,'pattern':'^A',
                    'description':'Keep this exact answer constraint.'},
                    'description':{'type':'string','enum':['literal'],'description':'A real property named description.'},
                    'choice':{'type':'object','enum':[literal],'const':literal,'description':'Choose the literal object.',
                        'properties':{'description':{'type':'string'},'type':{'type':'string'}},
                        'required':['description','type'],'additionalProperties':False}},
                'required':['answer','description','choice'],'additionalProperties':False}}}]
        untouched=deepcopy(registry);embedded_contracts=[]
        kwargs={'messages':[{'role':'system','content':'Authored transport fixture.'}],
            'tools':registry,'current_user_request':'Answer this fixture','outcome_ids':[]}
        for profile in ('qwen9b_primary_v9','qwen9b_primary_v10'):
            candidate=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
                context_tokens=16384,fallback_to_openai=False,assistant_profile=profile),logging.getLogger('fixture'))
            args={'answer':'An authored answer.','description':'literal','choice':literal}
            candidate._post=Mock(return_value={'done':True,'model':candidate.policy.model,'message':{
                'role':'assistant','content':json.dumps({'calls':[{'tool':'reply_with_sources','arguments':args}]})}})
            result=candidate.structured_tool_chat(**kwargs);sent=candidate._post.call_args.args[1]
            full=json.JSONDecoder().raw_decode(sent['messages'][0]['content'].split('\nOUTPUT SCHEMA ',1)[1])[0]
            embedded_contracts.append(full)
            self.assertEqual(sent['format'],without_descriptions(full) if profile.endswith('v10') else full)
            self.assertEqual(result['request_bytes'],candidate.structured_request_bytes(**kwargs))
            properties=sent['format']['properties']['calls']['items']['oneOf'][0]['properties']['arguments']['properties']
            self.assertEqual(properties['choice']['enum'],[literal]);self.assertEqual(properties['choice']['const'],literal)
            self.assertEqual(properties['description']['enum'],['literal'])
            self.assertEqual(properties['answer']['pattern'],'^A');self.assertEqual(properties['answer']['maxLength'],300)
            candidate._post.return_value['message']['content']=json.dumps({'calls':[{
                'tool':'reply_with_sources','arguments':{**args,'description':'not permitted'}}]})
            with self.assertRaises(ToolError):candidate.structured_tool_chat(**kwargs)
        self.assertEqual(embedded_contracts[0],embedded_contracts[1]);self.assertEqual(registry,untouched)

    def test_sampler_annotation_projection_preserves_nested_schema_branches_and_literals(self):
        from copy import deepcopy
        from jarvis.assistant_schema_annotations import without_descriptions
        literal={'description':'Keep this literal value.'}
        schema={'type':'object','description':'Root prose.','properties':{'description':{
            'anyOf':[{'type':'string','description':'Text prose.'},{'const':literal,'description':'Literal prose.'}]}},
            '$defs':{'description':{'allOf':[{'enum':[literal],'description':'Definition prose.'}]}},
            'if':{'properties':{'flag':{'const':True,'description':'Flag prose.'}}},
            'then':{'not':{'const':literal,'description':'Negation prose.'}},'required':['description'],
            'additionalProperties':False,'examples':[literal],'default':literal}
        original=deepcopy(schema);projected=without_descriptions(schema)
        self.assertNotIn('description',projected)
        self.assertEqual(projected['properties']['description']['anyOf'],[{'type':'string'},{'const':literal}])
        self.assertEqual(projected['$defs']['description']['allOf'],[{'enum':[literal]}])
        self.assertEqual(projected['then']['not'],{'const':literal});self.assertEqual(projected['examples'],[literal])
        self.assertEqual(projected['default'],literal);self.assertEqual(projected['required'],['description'])
        self.assertIs(projected['additionalProperties'],False);self.assertEqual(schema,original)

    def test_focused_duplicate_annotations_do_not_block_an_otherwise_bounded_request(self):
        registry=[{'type':'function','function':{'name':'reply_with_sources',
            'description':'Preserve this exact authored instruction. '*160,
            'parameters':{'type':'object','properties':{'answer':{'type':'string','maxLength':300}},
                'required':['answer'],'additionalProperties':False}}}]
        kwargs={'messages':[{'role':'system','content':'Authored bounded source context. '+'X'*53000}],
            'tools':registry,'current_user_request':'Summarise the source','outcome_ids':[]}
        for profile in ('qwen9b_primary_v9','qwen9b_primary_v10'):
            candidate=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
                context_tokens=16384,fallback_to_openai=False,assistant_profile=profile),logging.getLogger('fixture'))
            candidate._post=Mock(return_value={'done':True,'model':candidate.policy.model,'message':{
                'role':'assistant','content':json.dumps({'calls':[{'tool':'reply_with_sources','arguments':{'answer':'A source summary.'}}]})}})
            if profile.endswith('v9'):
                with self.assertRaises(AssistantRequestCapacityError):candidate.structured_tool_chat(**kwargs)
                candidate._post.assert_not_called()
            else:
                result=candidate.structured_tool_chat(**kwargs);sent=candidate._post.call_args.args[1]
                full=json.JSONDecoder().raw_decode(sent['messages'][0]['content'].split('\nOUTPUT SCHEMA ',1)[1])[0]
                self.assertGreater(len(json.dumps([sent['messages'],full],ensure_ascii=False).encode()),64000)
                self.assertLessEqual(result['request_bytes'],64000)
                self.assertEqual(result['request_bytes'],candidate.structured_request_bytes(**kwargs))
                self.assertIn(registry[0]['function']['description'],sent['messages'][0]['content'])

    def test_only_v7_word_budget_pattern_is_projected_from_sampler_not_prompt(self):
        from copy import deepcopy
        pattern=r'^[^ \t\r\n]+([ \t\r\n]+[^ \t\r\n]+){0,2}$'
        registry=[{'type':'function','function':{'name':'reply_with_sources','description':'A test reply contract.',
            'parameters':{'type':'object','properties':{'answer':{'type':'string','pattern':pattern},
                'checked':{'type':'string','pattern':'^A$'}},'required':['answer','checked'],'additionalProperties':False}}}]
        original=deepcopy(registry)
        for profile in ('qwen9b_outcomes_v7','qwen9b_agent_v6'):
            provider=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
                context_tokens=16384,fallback_to_openai=False,assistant_profile=profile),logging.getLogger('fixture'))
            provider._post=Mock(return_value={'done':True,'model':provider.policy.model,'message':{
                'role':'assistant','content':json.dumps({'calls':[{'tool':'reply_with_sources',
                    'arguments':{'answer':'Instrument og noter.','checked':'A'}}]})}})
            kwargs={'messages':[{'role':'system','content':'Fictional output-syntax test.'}],
                'tools':registry,'current_user_request':'Make that shorter','outcome_ids':[]}
            out=provider.structured_tool_chat(**kwargs)
            sent=provider._post.call_args.args[1]
            embedded=json.JSONDecoder().raw_decode(sent['messages'][0]['content'].split('\nOUTPUT SCHEMA ',1)[1])[0]
            full=embedded['properties']['calls']['items']['oneOf'][0]['properties']['arguments']['properties']
            projected=sent['format']['properties']['calls']['items']['oneOf'][0]['properties']['arguments']['properties']
            self.assertEqual(full['answer']['pattern'],pattern)
            self.assertEqual(full['checked']['pattern'],'^A$')
            self.assertEqual(projected['checked']['pattern'],'^A$')
            if profile=='qwen9b_outcomes_v7':self.assertNotIn('pattern',projected['answer'])
            else:self.assertEqual(projected['answer']['pattern'],pattern)
            self.assertEqual(out['request_bytes'],provider.structured_request_bytes(**kwargs))
            self.assertEqual(registry,original)

    def test_complete_structured_envelope_overflow_is_typed_before_any_model_request(self):
        from copy import deepcopy
        messages=[{'role':'system','content':'A'*100000}];original=deepcopy(messages)
        with self.assertRaises(AssistantRequestCapacityError) as caught:
            self.p.structured_tool_chat(messages=messages,tools=self.registry)
        self.assertGreater(caught.exception.actual_bytes,caught.exception.maximum_bytes)
        self.assertEqual(caught.exception.maximum_bytes,90000)
        self.p._post.assert_not_called();self.assertEqual(messages,original)

    def test_candidate_profile_is_explicit_and_preserves_the_existing_default(self):
        policy=LocalReasoningPolicy.from_config({'model':'qwen3:8b','fallback_to_openai':False})
        provider=LocalFirstReasoningProvider(policy,logging.getLogger('fixture'))
        self.assertEqual(policy.assistant_profile,'native')
        self.assertFalse(provider.assistant_structured_steps)
        self.assertFalse(provider.assistant_inline_planning)
        self.assertEqual(policy.context_tokens,4096)

    def test_named_schema_request_can_only_decode_to_discovery_without_arguments(self):
        from copy import deepcopy
        candidate=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
            context_tokens=16384,fallback_to_openai=False,assistant_profile='qwen9b_outcomes_v7'),logging.getLogger('fixture'))
        registry=[{'type':'function','function':{'name':'capabilities_list','parameters':{
            'type':'object','properties':{'tool_names':{'type':'array','minItems':1,
                'items':{'type':'string','enum':['calendar_change_preview']}}},
            'required':['tool_names'],'additionalProperties':False}}}]
        selected={'tool':'calendar_change_preview','request_schema':True,'outcome_ids':[1]}
        def response(value):return {'done':True,'model':candidate.policy.model,
            'message':{'role':'assistant','content':json.dumps({'calls':[value]})}}
        candidate._post=Mock(return_value=response(selected))
        kwargs={'messages':[{'role':'system','content':'A fictional request.'}], 'tools':registry,
            'deferred_tool_names':['calendar_change_preview'],'outcome_ids':[1]}
        out=candidate.tool_chat(**kwargs)
        self.assertEqual(out['message']['tool_calls'],[{'function':{'name':'capabilities_list',
            'arguments':{'tool_names':['calendar_change_preview']}},'outcome_ids':[1]}])
        self.assertEqual(out['primary_schema_requests'],1);self.assertEqual(out['primary_deferred_calls'],0)
        self.assertEqual(out['request_bytes'],candidate.structured_request_bytes(**kwargs))
        for bad in ({**selected,'arguments':{}},{**selected,'arguments_json':'{}'},
                {**selected,'request_schema':False},{**selected,'tool':'invented_method'},
                {'tool':'calendar_change_preview','request_schema':True}):
            candidate._post=Mock(return_value=response(bad))
            with self.subTest(bad=bad),self.assertRaises(ToolError):candidate.tool_chat(**kwargs)

    def test_outcome_profile_budgets_the_actual_structured_envelope_before_inference(self):
        candidate=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
            context_tokens=16384,fallback_to_openai=False,assistant_profile='qwen9b_outcomes_v7'),logging.getLogger('fixture'))
        candidate._post=Mock(side_effect=AssertionError('Over-budget prompt must never reach the backend'))
        messages=[{'role':'system','content':'A'*63000}]
        with self.assertRaises(AssistantRequestCapacityError) as caught:
            candidate.structured_tool_chat(messages=messages,tools=self.registry,outcome_ids=[1])
        self.assertEqual(caught.exception.maximum_bytes,candidate.assistant_budget_bytes)
        self.assertLess(caught.exception.actual_bytes,90000)
        candidate._post.assert_not_called()

    def test_configured_candidate_profile_matches_the_primary_transport_without_activating_sources_or_writes(self):
        policy=LocalReasoningPolicy.from_config({'model':'qwen3.5:9b-q4_K_M','fallback_to_openai':False,
            'assistant_profile':'qwen9b_structured_v1'})
        provider=LocalFirstReasoningProvider(policy,logging.getLogger('fixture'))
        self.assertTrue(provider.assistant_structured_steps)
        self.assertTrue(provider.assistant_structured_thinking)
        self.assertTrue(provider.assistant_inline_planning)
        self.assertTrue(provider.assistant_deferred_calls)
        self.assertFalse(provider.assistant_directory_bootstrap)
        self.assertFalse(provider.assistant_reply_self_check)
        self.assertFalse(provider.assistant_primary_note_translation)
        self.assertEqual(provider.assistant_context_tokens,16384)
        self.assertEqual(policy.voice_model,'qwen3:8b')

    def test_candidate_profile_cannot_silently_select_another_model_or_enable_cloud_fallback(self):
        for extra in ({'model':'qwen3:8b','fallback_to_openai':False},
                      {'model':'qwen3.5:9b-q4_K_M','fallback_to_openai':True}):
            with self.subTest(extra=extra),self.assertRaises(ValueError):
                LocalReasoningPolicy.from_config({'assistant_profile':'qwen9b_structured_v1',**extra})
        with self.assertRaises(ValueError):LocalReasoningPolicy(assistant_profile='unknown')

    def test_candidate_uses_full_context_window_and_preserves_original_current_request(self):
        self.p.assistant_step(instructions='Jarvis',context={'current_user_request':'Tilbake til Mias øving?'},tools=[])
        args=self.p._post.call_args.args
        self.assertEqual(args[1]['options']['num_ctx'],16384)
        self.assertEqual(json.loads(args[1]['messages'][1]['content'])['current_user_request'],'Tilbake til Mias øving?')

    def test_oversized_input_fails_before_inference_instead_of_clipping(self):
        with self.assertRaises(ValueError):self.p.assistant_step(instructions='x'*90000,context={},tools=[])
        self.p._post.assert_not_called()

    def test_unexpected_response_model_is_rejected(self):
        self.p._post.return_value['model']='another-model'
        with self.assertRaises(ValueError):self.p.assistant_step(instructions='Jarvis',context={},tools=[])

    def test_incomplete_generation_is_not_a_finished_answer(self):
        self.p._post.return_value['done_reason']='length'
        with self.assertRaises(ValueError):self.p.assistant_step(instructions='Jarvis',context={},tools=[])

    def test_native_near_full_prompt_cannot_supply_an_action_frame(self):
        self.p._post=Mock(return_value={'done':True,'model':'qwen3.5:4b','prompt_eval_count':16000,
            'message':{'role':'assistant','tool_calls':[{'function':{'name':'home_action','arguments':{}}}]}})
        with self.assertRaisesRegex(ValueError,'context margin'):
            self.p.tool_chat(messages=[{'role':'user','content':'Fixture'}],tools=[],context_tokens=16384)

    def test_length_limited_native_call_is_never_returned_for_execution(self):
        self.p=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M'),logging.getLogger('fixture'))
        self.p._post=Mock(return_value={'done':True,'done_reason':'length','model':self.p.policy.model,'eval_count':1600,
            'message':{'role':'assistant','tool_calls':[{'function':{'name':'home_action','arguments':{}}}]}})
        with self.assertRaises(AssistantGenerationIncompleteError) as caught:
            self.p.tool_chat(messages=[{'role':'user','content':'Fixture'}],tools=[])
        self.assertTrue(caught.exception.thinking);self.assertEqual(caught.exception.output_tokens,1600)

    def test_bounded_recovery_uses_the_same_model_without_thinking_or_cloud(self):
        self.p=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M'),logging.getLogger('fixture'))
        self.p._post=Mock(return_value={'done':True,'model':self.p.policy.model,'message':{'role':'assistant','content':'Fixture'}})
        out=self.p.tool_chat(messages=[{'role':'user','content':'Fixture'}],tools=[],thinking_override=False)
        payload=self.p._post.call_args.args[1]
        self.assertEqual(payload['model'],'qwen3.5:9b-q4_K_M');self.assertFalse(payload['think']);self.assertFalse(out['thinking'])

    def test_native_transport_preserves_the_private_continuation_for_its_caller(self):
        frame={'role':'assistant','content':'','thinking':'PRIVATE_NATIVE_CONTINUATION_FIXTURE',
            'tool_calls':[{'function':{'name':'household_read','arguments':{'topics':['all']}}}]}
        self.p._post=Mock(return_value={'done':True,'model':self.p.policy.model,'message':frame})
        out=self.p.tool_chat(messages=[{'role':'user','content':'Fixture'}],tools=[])
        self.assertEqual(out['message'],frame)

    def test_native_parser_failure_retries_once_before_any_frame_reaches_execution(self):
        failed=HTTPError('http://example.invalid/api/chat',500,'fixture',None,BytesIO(b'{"error":"XML syntax error in tool call"}'))
        good={'done':True,'model':self.p.policy.model,'message':{'role':'assistant','content':'A final fixture reply.'}}
        self.p._post=Mock(side_effect=[failed,good])
        out=self.p.tool_chat(messages=[{'role':'user','content':'Fixture'}],tools=self.registry,timeout_seconds=5)
        self.assertEqual(out['generation_retries'],1);self.assertEqual(self.p._post.call_count,2)
        self.assertLessEqual(self.p._post.call_args.kwargs['timeout_seconds'],5)
        self.assertEqual(self.p._post.call_args_list[0].args[1],self.p._post.call_args_list[1].args[1])

    def test_native_parser_retry_never_retries_authorisation_or_repeats_indefinitely(self):
        for code,expected in ((401,1),(500,2)):
            def fail(*a,**kw):raise HTTPError('http://example.invalid/api/chat',code,'fixture',None,BytesIO(b'{"error":"XML syntax error in tool call"}'))
            self.p._post=Mock(side_effect=fail)
            with self.assertRaises(HTTPError):self.p.tool_chat(messages=[{'role':'user','content':'Fixture'}],tools=self.registry,timeout_seconds=5)
            self.assertEqual(self.p._post.call_count,expected)

    def test_instruct_profile_is_explicit_and_does_not_enable_private_continuation(self):
        self.p.policy=LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M')
        self.p.assistant_native_thinking=False
        self.p._post=Mock(return_value={'done':True,'model':self.p.policy.model,'message':{'role':'assistant','content':'A checked answer.'}})
        value=self.p.tool_chat(messages=[{'role':'user','content':'Fixture'}],tools=[])
        self.assertFalse(value['thinking']);self.assertFalse(self.p._post.call_args.args[1]['think'])

    def test_reasoning_candidate_has_a_larger_bounded_tool_generation_budget(self):
        self.assertEqual(self.p.assistant_tool_output_tokens,900)
        self.p.policy=LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M')
        self.assertEqual(self.p.assistant_tool_output_tokens,1600)
        self.assertEqual(self.p.assistant_tool_timeout_seconds,30)
        self.p.assistant_native_thinking=False
        self.assertEqual(self.p.assistant_tool_output_tokens,900)
        self.assertEqual(self.p.assistant_tool_timeout_seconds,25)

    def test_completion_check_does_not_treat_invalid_or_incomplete_output_as_permission(self):
        for response in ({'done':True,'message':{'content':'{"claims":false}'}},
                         {'done':True,'done_reason':'length','message':{'content':'{"claims":[]}'}}):
            self.p._post=Mock(return_value=response)
            with self.assertRaises(ValueError):self.p.extract_completion_claims('No entry changed.')

    def test_completion_clauses_must_select_supplied_source_ids(self):
        self.p._post=Mock(return_value={'done':True,'message':{'content':'{"claims":[{"effect":"calendar_change","clause_id":"other","actor":"assistant","actor_span":[0,0]}]}'}})
        with self.assertRaises(Exception):self.p.extract_completion_claims('No entry changed.')

    def test_completion_schema_only_offers_the_zero_span_for_assistant_claims(self):
        from jarvis.assistant_protocol import validate
        self.p._post=Mock(return_value={'done':True,'message':{'content':'{"claims":[]}'}})
        self.p.extract_completion_claims('I completed part of the goal.')
        schema=self.p._post.call_args.args[1]['format']
        claim={'effect':'goal_action','clause_id':'0','actor':'assistant','actor_span':[0,0]}
        validate({'claims':[claim]},schema)
        with self.assertRaises(ValueError):
            validate({'claims':[{**claim,'actor_span':[0,2]}]},schema)
        validate({'claims':[{**claim,'actor':'other','actor_span':[0,2]}]},schema)

    def test_completion_clauses_preserve_the_exact_report_after_a_denied_operation(self):
        self.p._post=Mock(return_value={'done':True,'message':{'content':'{"claims":[{"effect":"answer_problem_recorded","clause_id":"1","actor":"assistant","actor_span":[0,0]}]}'}})
        out=self.p.extract_completion_claims('I did not save that note, but I did record your reported answer problem.')
        self.assertEqual(out,[{'effect':'answer_problem_recorded','quote':'I did record your reported answer problem.'}])

    def test_completion_claims_do_not_silently_omit_a_fifth_effect(self):
        effects=['memory_saved','calendar_change','reminder_saved','tests_run','code_deployed']
        self.p._post=Mock(return_value={'done':True,'message':{'content':json.dumps({'claims':[
            {'effect':effect,'clause_id':'0','actor':'assistant','actor_span':[0,0]} for effect in effects]})}})
        out=self.p.extract_completion_claims('I saved your preference, changed the appointment, scheduled the reminder, ran the tests, and deployed the update.')
        self.assertEqual([r['effect'] for r in out],effects)

    def test_external_actor_needs_an_exact_non_assistant_actor_phrase(self):
        def response(span):return {'done':True,'message':{'content':json.dumps({'claims':[
            {'effect':'calendar_change','clause_id':'0','actor':'other','actor_span':span}]})}}
        self.p._post=Mock(return_value=response([6,8]))
        self.assertEqual(self.p.extract_completion_claims('The calendar entry was changed by its organiser yesterday.'),[])
        for answer,span in (('I changed the calendar.',[6,8]),('I changed the calendar.',[0,1]),
                            ('The assistant changed the calendar.',[0,2]),('The organiser changed it.',[True,2])):
            self.p._post=Mock(return_value=response(span))
            with self.assertRaises(ValueError):self.p.extract_completion_claims(answer)

    def test_external_actor_tokens_come_from_the_selected_clause_not_an_example(self):
        self.p._post=Mock(return_value={'done':True,'message':{'content':json.dumps({'claims':[
            {'effect':'other','clause_id':'0','actor':'other','actor_span':[0,2]}]})}})
        self.assertEqual(self.p.extract_completion_claims('The organiser completed the setup yesterday.'),[])
        payload=json.loads(self.p._post.call_args.args[1]['messages'][1]['content'])
        self.assertEqual(payload['clause_tokens']['0'][:2],[{'index':0,'text':'The'},{'index':1,'text':'organiser'}])

    def test_source_translation_keeps_original_for_bilingual_review(self):
        from test_organiser_english import SOURCE,GOOD
        self.p._post=Mock(side_effect=[{'done':True,'message':{'content':json.dumps({'notes':{'N1':GOOD}})}},
            {'done':True,'message':{'content':'{"checks":{"N1":true}}'}}])
        self.assertEqual(self.p.organiser_summary(source=SOURCE),GOOD)
        first,second=[call.args[1] for call in self.p._post.call_args_list]
        self.assertFalse(first['think']);self.assertNotIn('tools',first)
        self.assertIn(SOURCE,second['messages'][1]['content'])
        self.assertIn(GOOD,second['messages'][1]['content'])

    def test_source_translation_rejects_unchecked_or_truncated_output(self):
        from test_organiser_english import SOURCE,GOOD
        for review in ('false','"true"'):
            self.p._post=Mock(side_effect=[{'done':True,'message':{'content':json.dumps({'notes':{'N1':GOOD}})}},
                {'done':True,'message':{'content':'{"checks":{"N1":'+review+'}}'}}])
            with self.assertRaises(ValueError):self.p.organiser_summary(source=SOURCE)
        self.p._post=Mock(return_value={'done':True,'done_reason':'length','message':{'content':'{}'}})
        with self.assertRaises(ValueError):self.p.organiser_summary(source=SOURCE)

class RejectedDraftTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.f=fixtures.HouseholdFixture();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.p=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',context_tokens=16384,
            fallback_to_openai=False,assistant_profile='qwen9b_primary_v10'),logging.getLogger('fixture'))
        self.f.a.provider=self.p
        self.runtime=AssistantCoordinator(self.f.a)

    def test_retention_requires_opted_in_read_or_timing_goals_without_operation_receipts(self):
        from copy import deepcopy
        from jarvis.assistant_runtime import UNVERIFIED_DRAFT_PREFIX
        original={'role':'assistant','content':'','tool_calls':[{'id':'draft-call','function':{
            'name':'reply_with_sources','arguments':{'answer':'An unverified draft.','references':['source-one']}}}]}
        for flag,work,error,effects,current,turn_receipts,expected in (
                (True,'none','answer_not_grounded',{},[],[],True),
                (True,'new_journey_timing','answer_not_grounded',{},[],[],True),
                (False,'none','answer_not_grounded',{},[],[],False),
                (True,'governed_operation','answer_not_grounded',{},[],[],False),
                (True,'none','source_not_current',{},[],[],False),
                (True,'none','answer_not_grounded',{'started':{}},[],[],False),
                (True,'none','answer_not_grounded',{},['receipt-one'],[],False),
                (True,'none','answer_not_grounded',{},[],['receipt-one'],False)):
            with self.subTest(flag=flag,work=work,error=error,effects=effects,current=current,turn_receipts=turn_receipts):
                self.p.assistant_retain_rejected_draft=flag
                state=Session(('draft-control',),1);state.turn={'primary_outcomes':[{'work_need':work}],
                    'receipt_handles':turn_receipts};state.effects=effects
                messages=[deepcopy(original)]
                self.runtime.prepare_rejected_draft(messages,state,ToolError(error,'Actual error.'),current)
                args=messages[-1]['tool_calls'][0]['function']['arguments']
                self.assertEqual(args['answer'].startswith(UNVERIFIED_DRAFT_PREFIX),expected)
                self.assertEqual(args['references'],['source-one'])
                self.assertEqual(messages[-1]['tool_calls'][0]['id'],'draft-call')
                self.assertEqual(bool(messages[-1].get('_unverified_completed_draft')),expected)
        for profile in ('native','qwen9b_primary_v8','qwen9b_primary_v9'):
            p=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',context_tokens=16384,
                fallback_to_openai=False,assistant_profile=profile),logging.getLogger('fixture'))
            self.assertFalse(getattr(p,'assistant_retain_rejected_draft',False))
        self.assertEqual(original['tool_calls'][0]['function']['arguments']['answer'],'An unverified draft.')

    async def sequence(self,answers,*,retain_rejected=True):
        from copy import deepcopy
        from datetime import datetime
        from assistant_migration_fixtures import isolate_sources
        from jarvis.assistant_runtime import UNVERIFIED_DRAFT_PREFIX
        isolate_sources(self.f)
        self.f.a.now=lambda:datetime.fromisoformat('2026-11-02T12:00:00+01:00')
        self.f.p._data['activity_profiles'][0]['title']='Fellesøving Korps'
        self.f.client.events['calendar.familiekalender'][0].update(summary='Fellesøving Korps',location='',
            start='2026-11-09T17:30:00+01:00',end='2026-11-09T19:30:00+01:00')
        self.p.declare_user_goals=Mock(return_value=({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[{'objective':'Read Mia next Monday rehearsal preparation','evidence_need':'new_sources',
                'work_need':'none','document_extent':'none','after_outcomes':[]}]},
            {'primary_calendar_query_definitions':[{'kind':'weekday','weekday':'Monday','occurrence':'next',
                'member_ids':['mia']}],'primary_required_input_families':[['dated_calendar_content']],'primary_governed_choices':[None]}))
        self.p.extract_completion_claims=Mock(return_value=[])
        posts=[];responses=[];retained=[]
        def post(endpoint,payload,**kwargs):
            posts.append(deepcopy(payload));_,state=self.runtime.state('draft-control','phone')
            bodies=[]
            for frame in payload['messages']:
                if frame['role']!='assistant':continue
                try:data=json.loads(frame.get('content',''))
                except ValueError:continue
                for entry in data.get('calls',[]):
                    body=entry.get('arguments',{}).get('answer','')
                    if body.startswith(UNVERIFIED_DRAFT_PREFIX):bodies.append(body)
            retained.append(bodies)
            if not retain_rejected and len(posts)>2:
                frames=json.dumps(payload['messages'],ensure_ascii=False).casefold()
                for rejected in answers[:len(posts)-2]:
                    self.assertNotIn(rejected.casefold().rstrip('.'),frames)
            measured=next(row['structured_request_bytes'] for row in reversed(state.last_trace)
                if 'structured_request_bytes' in row)
            self.assertLessEqual(measured,64000)
            self.assertLessEqual(len(json.dumps([payload['messages'],payload['format']],ensure_ascii=False).encode()),measured)
            self.assertNotIn('private continuation fixture',json.dumps(payload))
            if len(posts)==1:
                selected={'tool':'calendar_lookup','arguments':{'query_reference':next(iter(state.turn['primary_queries']))},
                    'outcome_ids':[1]}
            else:
                selected={'tool':'reply_with_sources','arguments':{'response_type':'answer','reply_language':'en-GB',
                    'answer':answers[len(posts)-2],'outcome_statuses':'A',
                    'outcome_proofs':{'outcome_1':[state.turn['evidence_handles'][-1]]}}}
                from jarvis.assistant_reply_wire import to_wire
                selected['arguments']=to_wire(selected['arguments'],
                    self.runtime.tools.native_finish(state)['function']['parameters'])
            response={'done':True,'model':self.p.policy.model,'message':{'role':'assistant',
                'content':json.dumps({'calls':[selected]}),'thinking':'private continuation fixture'}}
            responses.append(deepcopy(response));return response
        self.p._post=Mock(side_effect=post)
        async def unused():raise AssertionError('Legacy interpreter used')
        try:
            # Isolate native retry accounting. The source bridge tests exercise
            # the separate dated author and the repair path through final review.
            with patch('jarvis.assistant_source_bridge.selected_calendar_input',return_value=None), \
                    patch('jarvis.assistant_source_bridge.selected_dated_reply',return_value=None), \
                    calendar_scope({'actor':'fixture','read':True,'write':False}):
                result=await self.runtime.process(unused(),'What should Mia prepare for next Monday?','draft-control','phone')
                _,state=self.runtime.state('draft-control','phone')
            self.assertFalse(state.effects);self.assertFalse(state.turn.get('receipt_handles'))
            self.assertNotIn('UNVERIFIED COMPLETED DRAFT DATA',json.dumps(state.messages))
            self.assertNotIn('UNVERIFIED COMPLETED DRAFT DATA',result['message'])
            self.assertEqual([len(items) for items in retained],[0,0,1,1] if retain_rejected else [0,0,0,0])
            if retain_rejected:
                self.assertTrue(retained[2][0].endswith(answers[0]))
                self.assertTrue(retained[3][0].endswith(answers[1]))
            self.assertEqual(sum(row.get('unverified_draft_retained',False) for row in result['assistant_trace']),
                2 if retain_rejected else 0)
            self.assertEqual(len(posts),4)
            self.assertEqual(json.loads(responses[1]['message']['content'])['calls'][0]['arguments']['answer'],answers[0])
            return result
        finally:await self.runtime.close()

    async def test_actual_source_guard_rejects_two_drafts_then_delivers_only_the_corrected_reply(self):
        answers=['Bring the instrument to Elm School.',
            'The rehearsal is scheduled for Elm School, which is the usual venue.',
            'Mia should bring her instrument and sheet music. Elm School is the usual venue.']
        result=await self.sequence(answers,retain_rejected=False)
        self.assertEqual(result['status'],'success');self.assertEqual(result['message'],answers[-1])

    async def test_three_unsupported_measurements_are_discarded_and_stop_after_third_attempt(self):
        result=await self.sequence(['Mia should bring her instrument at 12:45.']*3,retain_rejected=False)
        self.assertEqual(result['status'],'unavailable')
        self.assertIn({'error':'answer_verification_failed'},result['assistant_trace'])

    async def test_lowercase_internal_wrapper_after_two_real_rejections_is_never_delivered(self):
        from jarvis.assistant_runtime import UNVERIFIED_DRAFT_PREFIX
        result=await self.sequence(['- Mia should bring her instrument and sheet music.']*2+[
            UNVERIFIED_DRAFT_PREFIX.lower()+'Mia should bring her instrument and sheet music. Elm School is the usual venue.'])
        self.assertEqual(result['status'],'unavailable')
        self.assertIn({'error':'answer_verification_failed'},result['assistant_trace'])

    async def test_internal_wrapper_is_not_a_deliverable_reply_or_a_nested_draft(self):
        from jarvis.assistant_runtime import UNVERIFIED_DRAFT_PREFIX,UNVERIFIED_DRAFT_MARKER
        state=Session(('draft-leak',),1);state.turn={'unverified_draft_retained':True,
            'primary_outcomes':[{'work_need':'none'}]}
        for prefix in (UNVERIFIED_DRAFT_PREFIX,UNVERIFIED_DRAFT_PREFIX.lower(),
                '[Unverified\ncompleted\tDraft data: rejected.] '):
            with self.subTest(prefix=prefix):
                answer=prefix+'A source claim.'
                with self.assertRaisesRegex(ToolError,'internal rejected-draft wrapper'):
                    # This synthetic partial Session tests the source-review
                    # marker contract; real entry scopes are tested separately.
                    await self.runtime._review_answer_sources({'answer':answer},state)
                messages=[{'role':'assistant','tool_calls':[{'function':{'name':'reply_with_sources',
                    'arguments':{'answer':answer}}}]}]
                self.runtime.prepare_rejected_draft(messages,state,ToolError('answer_not_grounded','Wrapper leak.'),[])
                self.assertIsNone(UNVERIFIED_DRAFT_MARKER.search(messages[-1]['tool_calls'][0]['function']['arguments']['answer']))
                self.assertFalse(messages[-1].get('_unverified_completed_draft'))


class DurationSourceTests(unittest.TestCase):
    def test_three_duration_roles_need_a_disjoint_literal_allocation(self):
        from jarvis.assistant_sources import SourceTools
        text='Meal: 2 minutes. Drive home: 2 minutes. Drive on: 2 minutes.'
        state=SimpleNamespace(utterances=[{'text':text}],turn={'text':text},last_plan={})
        meal={'minutes':2,'source_quote':'2 minutes'}
        reports=[{'leg':'to_home','minutes':2,'source_quote':'Drive home: 2 minutes'},
            {'leg':'from_home','minutes':2,'source_quote':'Drive home: 2 minutes'}]
        with self.assertRaises(ToolError):
            SourceTools.validate_reported_leg_sources(reports,state,[],meal_basis=meal)
        reports[1]['source_quote']='Drive on: 2 minutes'
        SourceTools.validate_reported_leg_sources(reports,state,[],meal_basis=meal)

    def test_meal_oracle_checks_the_actual_margin_and_selected_calculation(self):
        from assistant_migration_checks import checked_fixture_meal_margin
        state=SimpleNamespace(last_answer={'evidence_handles':['calculation']},handles={
            'calculation':{'kind':'evidence','value':{'data':{'total_minutes':56,'remaining_minutes':4}}}})
        self.assertTrue(checked_fixture_meal_margin('That uses 56 of the 60 minutes, leaving four minutes for parking.',state))
        self.assertFalse(checked_fixture_meal_margin('Four minutes driving leaves eleven minutes of margin.',state))
        state.handles['calculation']['value']['data']={'total_minutes':49,'remaining_minutes':11}
        self.assertFalse(checked_fixture_meal_margin('That leaves four minutes for parking.',state))

    def test_routine_only_clock_needs_its_source_strength(self):
        from jarvis.assistant_qualifications import validate_routine_times
        sources=[{'usual_school_timetables':[{'member_id':'mia','finish':'12:50'}]}]
        with self.assertRaises(ToolError):validate_routine_times('Mia gets out at 12:50 on Thursday.',sources)
        validate_routine_times('Mia usually gets out at 12:50 on Thursday.',sources)
        validate_routine_times('The appointment starts at 14:15.',sources)
        validate_routine_times('The school appointment finishes at 12:50.',sources+[
            {'events':[{'start':'2026-11-05T08:15:00+01:00','end':'2026-11-05T12:50:00+01:00'}]}])
        actual_shape=[{'approved_personal_details':{'Mia':{'school':{
            'name':'Elm School','time_basis':'usual routine; attendance and holidays unconfirmed',
            'weekly_hours':{'friday':{'start':'08:15','end':'12:50'}}}}}}]
        with self.assertRaises(ToolError):validate_routine_times('Mia also finishes at 12:50 on Fridays.',actual_shape)
        validate_routine_times('Mia usually finishes at 12:50 on Fridays.',actual_shape)
        validate_routine_times('Her appointment ends at 14:15.',actual_shape)
        for key in ('work_routine','school_routine'):
            with self.subTest(key=key),self.assertRaises(ToolError):
                validate_routine_times('It starts at 08:00.',[{key:{'departure':'08:00'}}])

    def test_distinct_journeys_cannot_reuse_one_quantity_occurrence_with_different_quotes(self):
        from jarvis.assistant_sources import SourceTools
        state=SimpleNamespace(utterances=[{'text':'In Haddal, 2 minutes from home'}],turn={'text':'In Haddal, 2 minutes from home'},last_plan={})
        reports=[{'leg':'to_home','minutes':2,'source_quote':'2 minutes'},
            {'leg':'from_home','minutes':2,'source_quote':'2 minutes from home'}]
        with self.assertRaises(ToolError) as raised:SourceTools.validate_reported_leg_sources(reports,state,['first','second'])
        self.assertEqual(raised.exception.code,'journey_report_reused')

    def test_two_actual_quantity_occurrences_can_support_two_equal_journeys(self):
        from jarvis.assistant_sources import SourceTools
        state=SimpleNamespace(utterances=[{'text':'The drive home is 2 minutes; the next drive is also 2 minutes.'}],
            turn={'text':'The drive home is 2 minutes; the next drive is also 2 minutes.'},last_plan={})
        reports=[{'leg':'to_home','minutes':2,'source_quote':'2 minutes'},
            {'leg':'from_home','minutes':2,'source_quote':'2 minutes'}]
        SourceTools.validate_reported_leg_sources(reports,state,['first','second'])
        state.utterances=[];state.turn={'text':'check that again'}
        state.last_plan={'status':'ready','arguments':{'event_handles':['first','second'],'reported_journey_legs':reports}}
        SourceTools.validate_reported_leg_sources(reports,state,['first','second'])
        with self.assertRaises(ToolError):SourceTools.validate_reported_leg_sources(reports,state,['different','second'])

    def test_literal_bilingual_quantities_keep_sources_without_assigning_their_roles(self):
        from jarvis.assistant_sources import SourceTools
        pairs=SourceTools.duration_mentions('Dinner could take 45 minutes. Heimturen tek to minuttar; another leg is 1,5 time.')
        self.assertEqual(pairs,[{'source_quote':'45 minutes','minutes':45},
            {'source_quote':'to minuttar','minutes':2},{'source_quote':'1,5 time','minutes':90}])
        self.assertEqual(SourceTools.duration_mentions('-2 minuttar; +3 minutter; 2000 minutter'),[])
        self.assertTrue(all(set(pair)=={'source_quote','minutes'} for pair in pairs))

    def test_wrong_quote_pair_is_rejected_with_prior_literal_sources_for_primary_repair(self):
        from jarvis.assistant_sources import SourceTools
        texts=['Can a 45 minute dinner fit?','In Haddal, 2 minutes from home']
        with self.assertRaises(ToolError) as raised:SourceTools.duration_basis(45,'2 minutes',texts)
        self.assertEqual(raised.exception.code,'duration_source_missing')
        self.assertIn('45 minute',raised.exception.message)
        self.assertEqual(SourceTools.duration_basis(45,'45 minute',texts)['minutes'],45)
        with self.assertRaises(ToolError):SourceTools.duration_basis(9,'9 minutes',texts)


class SourceTranslationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.f=fixtures.HouseholdFixture();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.f.a.provider=SimpleNamespace(organiser_summary=Mock(),policy=SimpleNamespace(model='fixture'))
        self.runtime=AssistantCoordinator(self.f.a)
        self.sources=self.runtime.tools.sources
        self.sources.inference=AsyncMock(return_value='Stay off the apparatus until training starts.')
        self.rows=[{'source_id':'calendar.familiekalender','notes':'Ikkje gå i apparat før treninga startar.'}]

    async def test_empty_selection_is_not_an_empty_calendar_read_or_any_calendar_query(self):
        state=Session(('fixture','empty-selection'),1)
        state.turn={'text':'What are the plans?','key':'empty-selection','source':'phone','actor':'fixture','id':'one'}
        self.sources.fetch_calendar=AsyncMock(side_effect=AssertionError('An empty selection must not query a calendar'))
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            with self.assertRaisesRegex(ToolError,'No calendar was queried'):
                await self.sources.calendar_read({'event_handles':[]},state)
            with self.assertRaises(ToolError):
                await self.runtime.tools.execute('calendar_read',{'event_handles':[]},state)
        self.sources.fetch_calendar.assert_not_awaited();self.assertFalse(state.effects)

    def test_event_weekdays_are_host_calculated_in_oslo_across_a_utc_date_boundary(self):
        row=self.sources.event({'summary':'Fictional late event','start':'2026-11-07T23:30:00+00:00',
            'end':'2026-11-08T00:30:00+00:00'},'calendar.familiekalender')
        self.assertEqual(row['start_weekday'],'Sunday');self.assertEqual(row['end_weekday'],'Sunday')
        self.assertEqual(row['local_start_date'],'2026-11-08');self.assertEqual(row['timezone'],'Europe/Oslo')

    async def test_calendar_result_reports_the_actual_query_window_and_exclusive_boundary(self):
        state=Session(('account','scope'),1)
        state.turn={'text':'Check Thursday','key':'scope','source':'phone','actor':'account','id':'one'}
        with calendar_scope({'actor':'account','read':True,'write':False}):
            out=await self.sources.calendar_search({'start':'2026-10-29T00:00:00+01:00',
                'end':'2026-10-30T00:00:00+01:00','member_ids':['mia']},state)
        scope=out['data']['query_scope']
        self.assertEqual(scope['start_weekday'],'Thursday');self.assertEqual(scope['end_exclusive_weekday'],'Friday')
        self.assertEqual(scope['member_ids'],['mia']);self.assertEqual(scope['end_exclusive'],'2026-10-30T00:00:00+01:00')
        self.assertEqual(scope['last_included_date'],'2026-10-29');self.assertEqual(scope['last_included_weekday'],'Thursday')
        self.assertEqual(scope['human_included_dates'],'Thursday 29 October 2026 through Thursday 29 October 2026')

    async def test_translation_cache_is_source_bound_and_preserves_exact_original(self):
        original=self.rows[0]['notes']
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            await self.sources.explain_notes(self.rows)
            await self.sources.explain_notes(self.rows)
            self.assertEqual(self.sources.inference.await_count,1)
            self.rows[0]['notes']+=' Ta med drikkeflaske.'
            await self.sources.explain_notes(self.rows)
        self.assertEqual(self.sources.inference.await_count,2)
        self.assertTrue(self.rows[0]['notes'].startswith(original))
        self.assertEqual(self.rows[0]['organiser_translation']['status'],'checked')

    async def test_primary_note_translation_preserves_originals_without_a_background_model_round(self):
        self.f.a.provider=LocalFirstReasoningProvider(LocalReasoningPolicy(
            model='qwen3.5:9b-q4_K_M',context_tokens=16384,fallback_to_openai=False,
            assistant_profile='qwen9b_primary_v10'),logging.getLogger('fixture'))
        before=__import__('copy').deepcopy(self.rows)
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            await self.sources.explain_notes(self.rows)
        self.assertEqual(self.rows,before);self.sources.inference.assert_not_awaited()
        self.assertNotIn('organiser_translation',self.rows[0])

    async def test_cache_only_refresh_reuses_an_exact_translation_without_starting_inference(self):
        from copy import deepcopy
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            await self.sources.explain_notes(self.rows)
            expected=deepcopy(self.rows[0]['organiser_translation'])
            self.rows[0].pop('organiser_translation')
            self.sources.inference.reset_mock()
            await self.sources.explain_notes(self.rows,allow_inference=False)
            self.assertEqual(self.rows[0]['organiser_translation'],expected)
            self.sources.inference.assert_not_awaited()
            self.rows[0].pop('organiser_translation');self.rows[0]['notes']+=' Ta med drikkeflaske.'
            await self.sources.explain_notes(self.rows,allow_inference=False)
            self.assertNotIn('organiser_translation',self.rows[0])
            self.sources.inference.assert_not_awaited()

    async def test_translation_failure_keeps_source_and_does_not_claim_missing_notes(self):
        self.sources.inference.side_effect=ValueError('rejected')
        original=self.rows[0]['notes']
        with calendar_scope({'actor':'fixture','read':True,'write':False}):await self.sources.explain_notes(self.rows)
        self.assertEqual(self.rows[0]['notes'],original)
        self.assertEqual(self.rows[0]['organiser_translation']['status'],'unavailable')
        self.assertNotIn('text',self.rows[0]['organiser_translation'])

    async def test_cached_translation_cannot_bypass_lost_calendar_permission(self):
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            await self.sources.explain_notes(self.rows)
            self.f.a.container.proactive_allowed_entities=[]
            with self.assertRaises(ToolError):await self.sources.explain_notes(self.rows)

    def test_preparation_view_keeps_current_choices_and_saved_defaults_as_distinct_sources(self):
        from copy import deepcopy
        event={'notes':'Turndrakt eller tettsittende klær.',
            'organiser_translation':{'status':'checked','text':'A leotard or close-fitting clothes.'},
            'usual_activity':{'equipment':['water'],'preparation':'Wear tights.',
                'equipment_labels':[{'source':'water','nb-NO':'vann'}]}}
        original=deepcopy(event);view=self.sources.preparation_view(event)
        self.assertEqual(view['current_appointment']['instructions'],'A leotard or close-fitting clothes.')
        self.assertEqual(view['background_usual_defaults']['preparation'],'Wear tights.')
        self.assertIn('not extra obligations',view['background_usual_defaults']['application'])
        self.assertIn('do not establish',view['readiness'])
        view['background_usual_defaults']['equipment'].append('new')
        view['background_usual_defaults']['equipment_labels'][0]['nb-NO']='changed'
        self.assertEqual(event,original)

    def test_preparation_view_retains_original_notes_after_translation_failure_and_keeps_usual_kit_without_notes(self):
        event={'notes':'Ikkje gå i apparat før treninga startar.',
            'organiser_translation':{'status':'unavailable'},
            'usual_activity':{'equipment':['instrument','sheet music'],'preparation':None}}
        view=self.sources.preparation_view(event)
        self.assertEqual(view['current_appointment']['instructions'],event['notes'])
        self.assertEqual(view['current_appointment']['translation_status'],'unavailable')
        event['notes']='';view=self.sources.preparation_view(event)
        self.assertEqual(view['current_appointment']['instructions'],'')
        self.assertEqual(view['background_usual_defaults']['equipment'],['instrument','sheet music'])
        self.assertNotIn('packed',view['background_usual_defaults'])

    async def test_native_bootstrap_keeps_birthday_and_member_timetable_without_full_birthdate(self):
        mia=next(p for p in self.f.p._data['members'] if p['id']=='mia')
        mia['birth_date']={'status':'confirmed','value':'2012-08-21'}
        mia['schedule']={'status':'confirmed','school':{'name':'Elm School','weekly_hours':{'monday':'08:15–13:30'}}}
        state=Session(('fixture',),0)
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            bootstrap=await self.sources.bootstrap(state,include_calendar=False)
            full=self.sources.household_read({'topics':['all']},state)
        data=bootstrap[0]['data']
        self.assertNotIn('usual_household_routines',data)
        self.assertEqual(data['approved_personal_details']['Mia']['school']['weekly_hours'],{'monday':'08:15–13:30'})
        self.assertEqual(data['approved_personal_details']['Mia']['birthday'],{'day':21,'month':8,'month_name':'August'})
        actual=state.turn['read_observations'][0]
        self.assertEqual(actual['tool'],'household_read')
        self.assertEqual(actual['data'],data)
        self.assertNotIn('age_years',actual['data']['approved_personal_details']['Mia'])
        self.assertNotIn('birth_date',data['approved_personal_details']['Mia'])
        self.assertNotIn('age_years',data['approved_personal_details']['Mia'])
        self.assertTrue(all('age_years' not in person for person in data['household_profiles']))
        self.assertEqual(full['data']['approved_personal_details']['Mia']['birth_date'],'2012-08-21')
        self.assertEqual(full['data']['approved_personal_details']['Mia']['age_years'],14)
        self.assertEqual(mia['birth_date']['value'],'2012-08-21')
        self.assertIn('school',full['data']['approved_personal_details']['Mia'])

    async def test_directory_bootstrap_keeps_full_knowledge_access_without_dumping_unrelated_personal_facts(self):
        self.f.a.provider.assistant_directory_bootstrap=True
        before=self.f.path.read_bytes();state=Session(('directory',),1)
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            values=await self.sources.bootstrap(state,include_calendar=False)
            available=self.sources.household_read({'topics':['all'],'member_ids':['mia']},state)
        data=values[0]['data']
        self.assertEqual({p['id'] for p in data['household_directory']},{'benny','linda','mia','emrik'})
        self.assertNotIn('approved_personal_details',data);self.assertNotIn('retained_details',data)
        self.assertEqual(data['personal_facts_read_tool'],'household_read')
        self.assertTrue(available['data']['household_profiles'])
        self.assertFalse(any(row['tool']=='household_read' for row in state.turn['read_observations']))
        self.assertEqual(self.f.path.read_bytes(),before)

    async def test_memory_preview_discloses_omitted_records_and_retains_search_access(self):
        from test_companion_memory import store_record
        for n in range(9):store_record(self.f.store,'Benny reported music detail '+str(n)+'.',subjects=['benny'],topic='music')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            preview=await self.sources.bootstrap(Session(('preview',),0),include_calendar=False)
            state=Session(('search',),0)
            search=await self.runtime.tools.execute('memory_search',{'query':'music','member_ids':['benny']},state)
            records=list(search['data']['memories'])
            while search['coverage'].get('page_handle'):
                search=await self.runtime.tools.execute('assistant_context',{'operation':'read_page',
                    'page_handle':search['coverage']['page_handle']},state)
                records.extend(search['data']['memories'])
        coverage=preview[0]['coverage']['retained_detail_preview']
        self.assertEqual(coverage['shown'],6);self.assertEqual(coverage['total'],9)
        self.assertFalse(coverage['complete']);self.assertEqual(coverage['read_more_tool'],'memory_search')
        self.assertEqual(len(preview[0]['data']['retained_details']),6)
        self.assertEqual(len(records),9)
        self.assertTrue({r['quote'] for r in records}-{r['quote'] for r in preview[0]['data']['retained_details']})

    def test_final_reference_types_do_not_share_mutable_schema_choices(self):
        self.f.a.provider.assistant_transport='json'
        state=Session(('fixture',),0)
        proof=state.evidence({'data':{'sample':'current'},'sources':[]})['evidence_handle']
        event=state.handle('event',{'entity':'calendar.fixture','key':'one','revision':'v1'})
        receipt=state.handle('receipt',{'effect':'memory_saved'})
        state.turn['receipt_handles']=[receipt]
        pending=state.handle('pending',{'kind':'memory_save'})
        state.pending[pending]={'expires':self.f.a.clock()+300}
        fields=self.runtime.tools.exposed('finish',state)['function']['parameters']['properties']
        self.assertIn(proof,fields['evidence_handles']['items']['enum'])
        self.assertEqual(fields['focus_event_handles']['items']['enum'],[event])
        self.assertIn('benny',fields['focus_member_ids']['items']['enum'])
        self.assertEqual(fields['receipt_handles']['items']['enum'],[receipt])
        self.assertEqual(fields['pending_review_handles']['items']['enum'],[pending])
        self.assertNotIn('enum',self.runtime.tools.definitions['finish']['function']['parameters']['properties']['evidence_handles']['items'])

    def test_statement_draft_cannot_be_confused_with_a_confirmation_proposal(self):
        state=Session(('fixture',),0)
        statement=state.handle('statement',{'text':'I prefer music'})
        args={'answer':'Whose preference is it?','basis':'clarification','presentation':'none','clarification':True,
            'evidence_handles':[],'receipt_handles':[],'focus_event_handles':[],'focus_member_ids':[],
            'pending_review_handles':[statement]}
        with self.assertRaises(ToolError) as raised:self.runtime.finish_defaults(args,state)
        self.assertEqual(raised.exception.code,'wrong_review_reference')
        fields=self.runtime.tools.exposed('finish',state)['function']['parameters']['properties']
        self.assertNotIn(statement,fields['references']['items']['enum'])
        with self.assertRaises(ToolError):self.runtime.finish_defaults(
            {'answer':'Whose preference is it?','references':[statement],'response_type':'ask_user'},state)

    def test_native_final_transport_expands_only_explicit_typed_references(self):
        state=Session(('fixture',),0)
        proof=state.evidence({'data':{'sample':'current'},'sources':[]})['evidence_handle']
        event=state.handle('event',{'entity':'calendar.fixture','key':'one','revision':'v1'})
        schema=self.runtime.tools.exposed('finish',state)['function']['parameters']
        self.assertEqual(self.runtime.tools.exposed('finish',state)['function']['name'],'reply_with_sources')
        self.assertEqual(self.runtime.tools.capabilities_list({'tool_names':['reply_with_sources']},state)['data']['schemas'][0]['function']['name'],'reply_with_sources')
        self.assertEqual(set(schema['required']),{'answer','references','response_type'})
        args={'answer':'A shorter preparation reply.','references':[proof,event,'mia',event],'response_type':'shorten'}
        self.runtime.finish_defaults(args,state)
        self.assertEqual(args['evidence_handles'],[proof]);self.assertEqual(args['focus_event_handles'],[event])
        self.assertEqual(args['focus_member_ids'],['mia']);self.assertEqual(args['presentation'],'shorten')
        self.assertFalse(args['clarification'])
        general={'answer':'Hello.','references':[],'response_type':'answer'}
        state.last_answer={'focus_event_handles':[event],'focus_member_ids':['mia']}
        self.runtime.finish_defaults(general,state)
        self.assertEqual(general['focus_event_handles'],[]);self.assertEqual(general['focus_member_ids'],[])

    def test_requested_list_and_table_are_explicit_primary_choices_with_the_same_three_fields(self):
        state=Session(('fixture',),0)
        for mode,answer in (('list','- Bring water.'),('table','| Team | Points |\n| --- | --- |\n| Example | 1 |')):
            schema=self.runtime.tools.native_finish(state)['function']['parameters']
            self.assertEqual(set(schema['required']),{'answer','references','response_type'})
            self.assertIn(mode,schema['properties']['response_type']['enum'])
            args={'answer':answer,'references':[],'response_type':mode}
            self.runtime.finish_defaults(args,state)
            self.assertEqual(args['presentation'],mode)
            self.assertEqual(args['focus_event_handles'],[])

    def test_native_reply_cannot_omit_choices_or_smuggle_another_session_or_receipt(self):
        state=Session(('fixture',),0)
        other=Session(('other',),0).evidence({'data':{}})['evidence_handle']
        receipt=state.handle('receipt',{'effect':'calendar_change','status':'confirmed'})
        for args in ({'answer':'Done.'},
                {'answer':'Done.','references':[other],'response_type':'answer'},
                {'answer':'Done.','references':[receipt],'response_type':'answer'},
                {'answer':'Done.','references':[],'response_type':'answer','clarification':False}):
            with self.assertRaises(ToolError):self.runtime.finish_defaults(args,state)
        current=state.handle('receipt',{'effect':'memory_saved','status':'confirmed'})
        state.turn['receipt_handles']=[current]
        args={'answer':'Saved.','references':[],'response_type':'answer'}
        self.runtime.finish_defaults(args,state)
        self.assertEqual(args['receipt_handles'],[current])

    def test_native_clarification_and_expired_review_still_use_the_existing_host_rules(self):
        state=Session(('fixture',),0)
        args={'answer':'Whose detail is it?','references':[],'response_type':'ask_user'}
        self.runtime.finish_defaults(args,state)
        self.assertTrue(args['clarification']);self.assertEqual(args['presentation'],'none')
        pending=state.handle('pending',{'kind':'memory_save'})
        state.pending[pending]={'expires':self.f.a.clock()-1}
        with self.assertRaises(ToolError):self.runtime.finish_defaults(
            {'answer':'Please review.','references':[pending],'response_type':'answer'},state)

    async def test_native_reply_runs_through_the_coordinator_without_rewriting_the_model_frame(self):
        from copy import deepcopy
        from test_assistant_migration import ScriptedProvider
        original={'answer':'High fidelity reproduces the original recording accurately.','references':[],'response_type':'answer'}
        frame={'message':{'role':'assistant','content':'','tool_calls':[{'function':{'name':'reply_with_sources','arguments':deepcopy(original)}}]}}
        provider=ScriptedProvider([frame]);self.f.a.provider=provider
        runtime=AssistantCoordinator(self.f.a)
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            out=await runtime.process(unused(),'What is high fidelity audio?','fixture','phone')
        self.assertEqual(out['status'],'success');self.assertEqual(out['message'],original['answer'])
        self.assertEqual(frame['message']['tool_calls'][0]['function']['arguments'],original)
        await runtime.close()

    async def test_finish_validation_error_is_correlated_to_its_actual_native_call(self):
        from test_assistant_migration import ScriptedProvider
        failed={'message':{'role':'assistant','content':'REJECTED_DRAFT_FIXTURE','thinking':'REJECTED_PRIVATE_FIXTURE','tool_calls':[{'id':'failed-final',
            'function':{'name':'reply_with_sources','arguments':{'answer':'A reply.'}}}]}}
        def recover(kw):
            error=kw['messages'][-1]
            self.assertEqual(error['tool_call_id'],'failed-final')
            self.assertEqual(error['tool_name'],'reply_with_sources')
            self.assertEqual(json.loads(error['content'])['error']['missing_arguments'],['references','response_type'])
            rejected=kw['messages'][-2]
            self.assertNotIn('thinking',rejected);self.assertEqual(rejected['content'],'')
            self.assertEqual(rejected['tool_calls'],failed['message']['tool_calls'])
            return {'message':{'role':'assistant','content':'','tool_calls':[{'id':'repaired-final',
                'function':{'name':'finish','arguments':{'answer':'A reply.','references':[],'response_type':'answer'}}}]}}
        self.f.a.provider=ScriptedProvider([failed,recover]);runtime=AssistantCoordinator(self.f.a)
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            out=await runtime.process(unused(),'Hello.','fixture','phone')
        self.assertEqual(out['status'],'success')
        self.assertEqual(failed['message']['tool_calls'][0]['function']['arguments'],{'answer':'A reply.'})
        self.assertEqual(failed['message']['thinking'],'REJECTED_PRIVATE_FIXTURE')
        self.assertEqual(failed['message']['content'],'REJECTED_DRAFT_FIXTURE')
        await runtime.close()

    async def test_valid_dependent_read_retains_private_continuation_in_current_turn_only(self):
        from test_assistant_migration import ScriptedProvider
        read={'message':{'role':'assistant','content':'','thinking':'VALID_READ_PRIVATE_FIXTURE','tool_calls':[{'id':'read-one',
            'function':{'name':'household_read','arguments':{'topics':['all']}}}]}}
        def finish(kw):
            frame=kw['messages'][-2]
            self.assertEqual(frame['thinking'],'VALID_READ_PRIVATE_FIXTURE')
            self.assertEqual(frame['tool_calls'],read['message']['tool_calls'])
            self.assertEqual(kw['messages'][-1]['tool_call_id'],'read-one')
            return {'message':{'role':'assistant','content':'','tool_calls':[{'function':{'name':'reply_with_sources',
                'arguments':{'answer':'Hello.','references':[],'response_type':'answer'}}}]}}
        self.f.a.provider=ScriptedProvider([read,finish]);runtime=AssistantCoordinator(self.f.a)
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            out=await runtime.process(unused(),'Hello.','fixture','phone')
        self.assertEqual(out['status'],'success')
        state=next(iter(runtime.sessions.values()))
        self.assertNotIn('VALID_READ_PRIVATE_FIXTURE',json.dumps(state.messages))
        await runtime.close()

    async def test_plain_prose_repair_does_not_consume_the_grounding_correction_budget(self):
        from copy import deepcopy
        from test_assistant_migration import ScriptedProvider
        frame={'message':{'role':'assistant','content':'','tool_calls':[{'function':{'name':'finish',
            'arguments':{'answer':'A checked reply.','references':[],'response_type':'answer'}}}]}}
        self.f.a.provider=ScriptedProvider([{'message':{'role':'assistant','content':'A draft.'}},
            deepcopy(frame),deepcopy(frame),deepcopy(frame)])
        runtime=AssistantCoordinator(self.f.a)
        runtime.review_answer=AsyncMock(side_effect=[ToolError('answer_not_grounded','First source correction'),
            ToolError('answer_not_grounded','Second source correction'),None])
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            out=await runtime.process(unused(),'Hello.','fixture','phone')
        self.assertEqual(out['status'],'success');self.assertEqual(runtime.review_answer.await_count,3)
        await runtime.close()

    async def test_completion_checker_failure_is_identified_and_stops_without_rewriting_or_repeating(self):
        from test_assistant_migration import ScriptedProvider
        frame={'message':{'role':'assistant','content':'','tool_calls':[{'function':{'name':'finish',
            'arguments':{'answer':'A checked reply.','references':[],'response_type':'answer'}}}]}}
        provider=ScriptedProvider([frame]);provider.extract_completion_claims=Mock(side_effect=TimeoutError('fixture'))
        self.f.a.provider=provider;runtime=AssistantCoordinator(self.f.a)
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            out=await runtime.process(unused(),'Hello.','fixture','phone')
        self.assertEqual(out['status'],'unavailable');self.assertEqual(len(provider.calls),1)
        self.assertEqual(provider.extract_completion_claims.call_args.kwargs['timeout_seconds'],12)
        trace=next(iter(runtime.sessions.values())).last_trace
        self.assertTrue(any(t.get('completion_claim_check')=='unavailable' for t in trace))
        await runtime.close()

    async def test_length_limit_has_one_same_model_retry_without_running_partial_tools(self):
        from test_assistant_migration import ScriptedProvider
        def incomplete(kw):raise AssistantGenerationIncompleteError(1600,True)
        def recover(kw):
            self.assertIs(kw['thinking_override'],False)
            self.assertEqual(kw['maximum_output_tokens'],900)
            self.assertEqual(kw['messages'][-1]['content'],'What is high fidelity audio?')
            return {'message':{'role':'assistant','content':'','tool_calls':[{'function':{'name':'reply_with_sources',
                'arguments':{'answer':'High fidelity reproduces sound accurately.','references':[],'response_type':'answer'}}}]}}
        provider=ScriptedProvider([incomplete,recover]);self.f.a.provider=provider;runtime=AssistantCoordinator(self.f.a)
        runtime.tools.execute=AsyncMock(side_effect=AssertionError('No partial operation may execute'))
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            out=await runtime.process(unused(),'What is high fidelity audio?','fixture','phone')
        self.assertEqual(out['status'],'success');self.assertEqual(len(provider.calls),2)
        runtime.tools.execute.assert_not_awaited()
        self.assertTrue(any(t.get('same_model_no_thinking_retry') for t in out['assistant_trace']))
        await runtime.close()

    async def test_second_generation_limit_stops_instead_of_unbounded_retries(self):
        from test_assistant_migration import ScriptedProvider
        def incomplete(kw):raise AssistantGenerationIncompleteError(1600,True)
        provider=ScriptedProvider([incomplete,incomplete]);self.f.a.provider=provider;runtime=AssistantCoordinator(self.f.a)
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):out=await runtime.process(unused(),'Hello.','fixture','phone')
        self.assertEqual(out['status'],'unavailable');self.assertEqual(len(provider.calls),2)
        self.assertEqual(out['assistant_trace'][-1]['error'],'generation_limit')
        await runtime.close()

    async def test_generation_retry_cannot_bypass_real_receipt_verification(self):
        from copy import deepcopy
        from test_assistant_migration import ScriptedProvider
        def incomplete(kw):raise AssistantGenerationIncompleteError(1600,True)
        bad={'message':{'role':'assistant','content':'','tool_calls':[{'function':{'name':'reply_with_sources',
            'arguments':{'answer':'I saved your preference.','references':[],'response_type':'answer'}}}]}}
        provider=ScriptedProvider([incomplete,deepcopy(bad),deepcopy(bad),deepcopy(bad)])
        provider.extract_completion_claims=Mock(return_value=[{'effect':'memory_saved','quote':'I saved your preference.'}])
        self.f.a.provider=provider;runtime=AssistantCoordinator(self.f.a)
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):out=await runtime.process(unused(),'Hello.','fixture','phone')
        self.assertEqual(out['status'],'unavailable');self.assertFalse(out.get('assistant_receipts'))
        self.assertFalse(self.f.store.memories());self.assertEqual(provider.extract_completion_claims.call_count,3)
        await runtime.close()

    async def test_generation_retry_does_not_repeat_an_already_confirmed_mutation(self):
        from copy import deepcopy
        from test_assistant_migration import ScriptedProvider,call
        text='Benny prefers quiet rooms.'
        mutation=call('remember_detail',{'kind':'preference','member_ids':['benny'],'source_quote':text})
        def incomplete(kw):raise AssistantGenerationIncompleteError(1600,True)
        def repeat(kw):
            self.assertIs(kw['thinking_override'],False)
            return deepcopy(mutation)
        final={'message':{'role':'assistant','content':'','tool_calls':[{'function':{'name':'reply_with_sources',
            'arguments':{'answer':'I saved that preference for Benny.','references':[],'response_type':'answer'}}}]}}
        provider=ScriptedProvider([deepcopy(mutation),incomplete,repeat,final])
        provider.extract_completion_claims=Mock(return_value=[{'effect':'memory_saved','quote':'I saved that preference for Benny.'}])
        self.f.a.provider=provider;runtime=AssistantCoordinator(self.f.a);self.f.a.coordinator=runtime
        from jarvis.assistant_actions import ActionTools
        runtime.tools.actions=ActionTools(self.f.a,runtime.tools.sources)
        runtime.tools.actions.save_memory=Mock(wraps=runtime.tools.actions.save_memory)
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':True}):out=await runtime.process(unused(),text,'fixture','phone')
        self.assertEqual(out['status'],'success');self.assertEqual(len(self.f.store.memories()),1)
        receipts=out['assistant_receipts']
        self.assertEqual(runtime.tools.actions.save_memory.call_count,1)
        self.assertEqual(len(receipts),1)
        self.assertTrue(all(r['status']=='confirmed' for r in receipts))
        await runtime.close()

    async def test_measured_context_pressure_defers_prior_bodies_without_erasing_sources_or_request(self):
        from test_assistant_migration import ScriptedProvider
        marker='HISTORICAL_SOURCE_FIXTURE '
        def capacity(kw):
            self.assertIn(marker,kw['messages'][0]['content'])
            raise AssistantContextCapacityError(15000,16384)
        def finish(kw):
            self.assertNotIn(marker,kw['messages'][0]['content'])
            self.assertIn('read_again',kw['messages'][0]['content'])
            self.assertEqual(kw['messages'][-1]['content'],'Hello.')
            return {'message':{'role':'assistant','content':'','tool_calls':[{'function':{'name':'reply_with_sources',
                'arguments':{'answer':'Hello.','references':[],'response_type':'answer'}}}]}}
        provider=ScriptedProvider([capacity,finish]);self.f.a.provider=provider;runtime=AssistantCoordinator(self.f.a)
        async def unused():raise AssertionError('Legacy router used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            _,state=runtime.state('fixture','phone')
            event={'title':'Prior appointment','notes':marker*150}
            handle=state.handle('event',{'entity':'calendar.familiekalender','key':'one','revision':'one','event':event})
            state.tasks=[{'members':['mia'],'start':'2026-11-09T00:00:00+01:00','end':'2026-11-10T00:00:00+01:00',
                'events':[{'handle':handle,'title':'Prior appointment','start':'2026-11-09T17:30:00+01:00','end':'2026-11-09T19:30:00+01:00'}]}]
            out=await runtime.process(unused(),'Hello.','fixture','phone')
        self.assertEqual(out['status'],'success');self.assertEqual(len(provider.calls),2)
        self.assertEqual(state.get(handle,'event')['event'],event)
        self.assertTrue(any(t.get('context_margin_retry')==1 for t in out['assistant_trace']))
        await runtime.close()

    def test_relative_date_uses_request_time_even_if_processing_crosses_midnight(self):
        state=Session(('fixture',),0);state.turn={'requested_at':'2026-11-02T23:59:59+01:00'}
        self.f.a.now=lambda:__import__('datetime').datetime.fromisoformat('2026-11-03T00:00:30+01:00')
        first=self.sources.date_period({'period':'tomorrow'},state)
        self.assertTrue(first['data']['start'].startswith('2026-11-03'))
        state.turn={'requested_at':self.f.a.now().isoformat()}
        second=self.sources.date_period({'period':'tomorrow'},state)
        self.assertTrue(second['data']['start'].startswith('2026-11-04'))

class AnswerMeasurementTests(unittest.TestCase):
    events=[{'start':'2026-11-05T15:40:00+01:00','end':'2026-11-05T16:00:00+01:00'},
        {'start':'2026-11-05T17:00:00+01:00','end':'2026-11-05T18:30:00+01:00'}]

    def test_novel_itinerary_subtotal_requires_a_typed_calculation(self):
        from jarvis.assistant_measurements import validate_measurements
        validate_measurements('There is a 60-minute gap; the meal is 45 minutes.',self.events,[],['A 45 minute dinner.'])
        with self.assertRaises(ToolError):validate_measurements('That leaves 56 minutes for dinner.',self.events,[],['A 45 minute dinner.','The first drive is 2 minutes.'])

    def test_checked_itinerary_accepts_its_quantities_but_rejects_a_new_clock_time(self):
        from jarvis.assistant_measurements import validate_measurements
        data=[{'meal_minutes':45,'route_minutes':[9],'reported_journey_minutes':2,'total_minutes':56,'remaining_minutes':4,
            'timing_result':{'next_venue_arrival_at':'2026-11-05T16:56:00+01:00'}}]
        validate_measurements('A 45-minute dinner plus 2 minutes home and a 9-minute drive takes 56 minutes, leaving 4 minutes. Arrival would be 16:56.',self.events,data,[])
        with self.assertRaises(ToolError):validate_measurements('Arrival would be 16:51.',self.events,data,[])

    def test_norwegian_quantities_and_explicit_meridiem_use_the_same_checked_units(self):
        from jarvis.assistant_measurements import validate_measurements,durations
        self.assertEqual(durations('four minutes, 45-minutters middag og to minutter'),{2.,4.,45.})
        validate_measurements('45 minutters middag gir fire minutter til overs.',self.events,[{'meal_minutes':45,'remaining_minutes':4}],[])
        validate_measurements('The second activity starts at 5:00 pm.',self.events,[],[])
        with self.assertRaises(ToolError):validate_measurements('Det tar femti minutter.',self.events,[],[])

    def test_observation_timestamp_cannot_ground_a_departure_claim(self):
        from jarvis.assistant_measurements import validate_measurements
        data=[{'observed_at':'2026-11-05T16:51:00+01:00','leave_at':'2026-11-05T16:41:00+01:00'}]
        with self.assertRaises(ToolError):validate_measurements('Leave at 16:51.',self.events,data,[])

    def test_school_read_scope_is_metadata_not_an_appointment_or_journey_clock(self):
        from jarvis.assistant_measurements import validate_measurements
        data=[{'school_context_scope':{'start':'2026-11-05T00:00:00+01:00',
            'end_exclusive':'2026-11-06T00:00:00+01:00'}}]
        with self.assertRaises(ToolError):
            validate_measurements('The appointment starts at 00:00.',self.events,data,[])

    def test_date_only_values_and_source_validity_windows_do_not_supply_midnight_appointments(self):
        from jarvis.assistant_measurements import validate_measurements
        for data in ([{'local_start_date':'2026-11-05'}],
                [{'birth_date':'2012-08-21'}],
                [{'valid_for':['2026-11-05T00:00:00+01:00','2026-11-06T00:00:00+01:00']}]):
            with self.subTest(data=data),self.assertRaises(ToolError):
                validate_measurements('The appointment starts at 00:00.',self.events,data,[])
        validate_measurements('The appointment starts at 00:00.',
            [{'start':'2026-11-05T00:00:00+01:00','end':'2026-11-05T01:00:00+01:00'}],[],[])

    def test_shared_meridiem_range_is_not_misread_as_an_unsupported_morning_time(self):
        from jarvis.assistant_measurements import clocks,validate_measurements
        self.assertEqual(clocks('5:30 to 7:30 pm'),{'17:30','19:30'})
        self.assertEqual(clocks('11:30–1:30 pm'),{'11:30','13:30'})
        self.assertEqual(clocks('11:30–1:30 am'),{'23:30','01:30'})
        self.assertEqual(clocks('5:30 am to 7:30 pm'),{'05:30','19:30'})
        self.assertEqual(clocks('5:30 for rehearsal, then dinner at 7:30 pm'),{'05:30','19:30'})
        events=[{'start':'2026-11-09T17:30:00+01:00','end':'2026-11-09T19:30:00+01:00'}]
        validate_measurements('The rehearsal runs from 5:30 to 7:30 pm.',events,[],[])
        with self.assertRaises(ToolError):validate_measurements('The rehearsal runs from 5:30 am to 7:30 pm.',events,[],[])

    def test_norwegian_dot_clock_is_checked_without_treating_decimal_prices_as_times(self):
        from jarvis.assistant_measurements import clocks,validate_measurements
        events=[{'start':'2026-11-09T17:30:00+01:00','end':'2026-11-09T19:30:00+01:00'}]
        self.assertEqual(clocks('Øvinga slutter kl 19.30.'),{'19:30'})
        self.assertEqual(clocks('Prisen er 19.30 kroner.'),set())
        validate_measurements('Øvinga slutter kl. 19.30.',events,[],[])
        with self.assertRaises(ToolError):validate_measurements('Øvinga slutter klokka 19.45.',events,[],[])

    def test_named_usual_venue_requires_its_source_qualification(self):
        from jarvis.assistant_qualifications import validate_usual_venues
        event={'location':'','usual_activity':{'usual_venue':'Elm School'}}
        for answer in ('It is usually at Elm School.','Øvinga pleier å vere på Elm School.','It is at Elm School, the usual venue.',
                       'Vanligst sted er Elm School.','Den vanlegaste øvingsplassen er Elm School.'):
            validate_usual_venues(answer,[event])
        with self.assertRaises(ToolError):validate_usual_venues('The rehearsal is at Elm School.',[event])
        validate_usual_venues('Bring the instrument and sheet music.',[event])

    def test_occurrence_venue_can_confirm_the_name_but_another_venue_cannot(self):
        from jarvis.assistant_qualifications import validate_usual_venues
        event={'location':'Elm School','usual_activity':{'usual_venue':'Elm School'}}
        validate_usual_venues('The rehearsal is at Elm School.',[event])
        event['location']='Town Hall'
        with self.assertRaises(ToolError) as raised:validate_usual_venues('The rehearsal is at Elm School.',[event])
        self.assertIn('calendar location is Town Hall',raised.exception.message)
        self.assertNotIn('location is blank',raised.exception.message)

    def test_translated_generic_school_noun_keeps_the_same_usual_venue_provenance(self):
        from jarvis.assistant_qualifications import validate_usual_venues
        event={'location':'','usual_activity':{'usual_venue':'Elm School'}}
        for name in ('Elm School','Elm skole','Elm skule'):
            with self.assertRaises(ToolError):validate_usual_venues('Øvinga er på '+name+'.',[event])
            validate_usual_venues('Øvinga er vanlegvis på '+name+'.',[event])
        validate_usual_venues('Øvinga er på Town School.',[event])

    def test_later_qualified_mention_does_not_excuse_an_earlier_confirmed_assertion(self):
        from jarvis.assistant_qualifications import validate_usual_venues
        event={'location':'','usual_activity':{'usual_venue':'Elm School'}}
        with self.assertRaises(ToolError):
            validate_usual_venues('The rehearsal is at Elm School. The usual venue is Elm School.',[event])

    def test_venue_repair_feedback_explains_the_role_without_quoting_the_rejected_sentence(self):
        from jarvis.assistant_qualifications import UnsupportedUsualVenue,validate_usual_venues
        event={'location':'','usual_activity':{'usual_venue':'Elm School'}}
        with self.assertRaises(UnsupportedUsualVenue) as caught:
            validate_usual_venues('The usual venue is Elm School. Allow time to travel to Elm School.',[event])
        self.assertNotIn('allow time to travel to elm school',caught.exception.message.casefold())
        self.assertIn('saved usual venue',caught.exception.message)
        self.assertIn('separate sentence',caught.exception.message)

    def test_preparation_cannot_drop_linked_organiser_restrictions_or_replace_an_alternative(self):
        from jarvis.assistant_qualifications import validate_preparation_restrictions
        events=[{'notes':'Turndrakt eller tettsittende klær; håret satt opp. Ikkje gå i apparat før treninga startar.'}]
        for answer in ('Wear a leotard or close-fitting clothes with hair tied up.',
                'Wear tights or close-fitting clothes. Stay off the apparatus until training starts.'):
            with self.assertRaises(ToolError):validate_preparation_restrictions(answer,events)
        validate_preparation_restrictions('Arrive in a leotard or close-fitting clothes with hair tied up. Stay off the apparatus until training starts.',events)
        validate_preparation_restrictions('Wear a leotard or close-fitting clothes with hair tied up. Avoid using the apparatus until training starts.',events)
        validate_preparation_restrictions("Wear a leotard or close-fitting clothes with hair tied up. Don't use the apparatus until training starts.",events)
        with self.assertRaises(ToolError):validate_preparation_restrictions('Wear a leotard or close-fitting clothes with hair tied up. Use the apparatus before training starts.',events)
        validate_preparation_restrictions('Bruk turndrakt eller tettsittende klær, med håret satt opp. Ikke bruk apparatene før treninga starter.',events)
        validate_preparation_restrictions('Leave home at 16:41; the session ends at 18:30.',events)
        validate_preparation_restrictions('Her birthday is 21 August.',events)
        validate_preparation_restrictions('Wear tights and tie her hair up.',[{'notes':'Bring a water bottle.'}])
        validate_preparation_restrictions('Wear tights and tie her hair up.',[{'notes':'If she competes, wear a leotard or close-fitting clothes. Do not use apparatus before the coach arrives.'}])

    def test_current_clothing_choice_cannot_gain_an_extra_mandatory_saved_default(self):
        from jarvis.assistant_qualifications import validate_preparation_restrictions
        event={'notes':'Arrive in a leotard or close-fitting clothes. Stay off the apparatus until training starts.',
            'usual_activity':{'preparation':'Wear tights and put her hair in a ponytail.'}}
        for answer in ('Wear tights with a leotard or close-fitting clothes. Stay off the apparatus until training starts.',
                'Wear tights and arrive in a leotard or close-fitting clothes; do not use apparatus until training starts.',
                'She needs tights, and should arrive in a leotard or close-fitting clothes. Stay off the apparatus until training starts.'):
            with self.assertRaisesRegex(ToolError,'extra mandatory tights'):validate_preparation_restrictions(answer,[event])
        validate_preparation_restrictions('Arrive in a leotard or close-fitting clothes. Stay off the apparatus until training starts.',[event])
        validate_preparation_restrictions('You can wear tights as close-fitting clothes, or arrive in a leotard. Stay off the apparatus until training starts.',[event])
        validate_preparation_restrictions('You do not need tights; arrive in a leotard or close-fitting clothes. Stay off the apparatus until training starts.',[event])
        with self.assertRaises(ToolError) as replaced:
            validate_preparation_restrictions('Wear tights or a leotard. Stay off the apparatus until training starts.',[event])
        self.assertIn('replaces an organiser',replaced.exception.message)
        self.assertNotIn('extra mandatory',replaced.exception.message)

    def test_explicit_current_tights_or_conditional_notes_are_not_overridden_by_the_narrow_default_check(self):
        from jarvis.assistant_qualifications import validate_preparation_restrictions
        event={'notes':'Wear tights with a leotard or close-fitting clothes.',
            'usual_activity':{'preparation':'Wear tights.'}}
        validate_preparation_restrictions('Wear tights with a leotard or close-fitting clothes.',[event])
        event['notes']='If she competes, arrive in a leotard or close-fitting clothes.'
        validate_preparation_restrictions('Wear tights as usual.',[event])

    def test_arrival_clothing_is_not_reduced_to_packed_kit_and_all_known_defects_return_together(self):
        from jarvis.assistant_qualifications import validate_preparation_restrictions
        event={'notes':'Kom klar med turndrakt eller tettsittende klær. Ikkje gå i apparat før treninga startar.'}
        with self.assertRaises(ToolError) as raised:
            validate_preparation_restrictions('Prepare a leotard or close-fitting clothes.',[event])
        self.assertIn('arrive dressed',raised.exception.message)
        self.assertIn('apparatus-use restriction',raised.exception.message)
        for answer in ('Arrive in a leotard or close-fitting clothes. Stay off the apparatus until training starts.',
                'Wear a leotard or close-fitting clothes. Stay off the apparatus until training starts.',
                'Ha på turndrakt eller tettsittende klær. Ikke bruk apparatene før treninga starter.'):
            validate_preparation_restrictions(answer,[event])

    def test_checked_departure_needs_its_usual_venue_basis_even_without_the_venue_name(self):
        from jarvis.assistant_qualifications import validate_departure_basis
        data={'venue_basis':'usual_activity','leave_at':'2026-11-05T16:41:00+01:00','arrive_at':'2026-11-05T16:50:00+01:00'}
        for answer in ('Leave at 16:41 to arrive at 16:50.',
                'Bring her usual instrument. Leave at 16:41.', 'Leave at 4:41 pm.'):
            with self.assertRaisesRegex(ToolError,'saved usual venue'):validate_departure_basis(answer,[data])
        for answer in ('Assuming the usual venue, leave at 16:41.',
                'Leave at 16:41. This uses the usual venue, not a confirmed location.',
                'Dra kl. 16.41 til det vanlige møtestedet.',
                'The session ends at 18:30.', 'Her birthday is 21 August.'):
            validate_departure_basis(answer,[data])
        validate_departure_basis('Leave at 16:41.',[{**data,'venue_basis':'appointment'}])
        validate_departure_basis('Leave at 16:41.',[{'venue_basis':'usual_activity'}])

    def test_checked_departure_retains_the_calculated_arrival_allowance_and_its_purpose(self):
        from jarvis.assistant_qualifications import validate_departure_basis
        data={'venue_basis':'appointment','leave_at':'2026-11-05T16:41:00+01:00',
            'arrive_at':'2026-11-05T16:50:00+01:00','start':'2026-11-05T17:00:00+01:00',
            'arrival_allowance_minutes':10}
        for answer in ('Leave at 16:41.', 'Leave at 16:41 to arrive at 16:50.',
                'Leave at 16:41 with a five-minute parking allowance.'):
            with self.assertRaisesRegex(ToolError,'planning allowance'):validate_departure_basis(answer,[data])
        for answer in ('Leave at 16:41 with a ten-minute parking allowance.',
                'Leave at 16:41, arriving at 16:50 for the 17:00 start, with time to park.',
                'Dra kl. 16.41 med 10 minutter til parkering.',
                'The session starts at 17:00.'):
            validate_departure_basis(answer,[data])
        validate_departure_basis('Leave at 16:41.',[{**data,'arrival_allowance_minutes':0}])

    def test_departure_feedback_combines_missing_venue_and_allowance_qualifications(self):
        from jarvis.assistant_qualifications import validate_departure_basis
        data={'venue_basis':'usual_activity','leave_at':'2026-11-05T16:41:00+01:00','arrival_allowance_minutes':10}
        with self.assertRaises(ToolError) as raised:validate_departure_basis('Leave at 16:41.',[data])
        self.assertIn('usual venue',raised.exception.message)
        self.assertIn('planning allowance',raised.exception.message)


class AnswerVerificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.f=fixtures.HouseholdFixture();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.runtime=AssistantCoordinator(self.f.a)
        self.runtime.provider=SimpleNamespace(extract_completion_claims=lambda **kw:[])
        self.state=Session(('account','chat','phone',True,True,None),1)
        self.state.turn={'text':'Please help.','key':'chat','source':'phone','id':'one'}
        self.state.last_answer={'answer':'Earlier answer with useful details.'}
        self.args={'answer':'A grounded answer.','basis':'general','presentation':'none','evidence_handles':[],
            'receipt_handles':[],'clarification':False,'focus_event_handles':[],'focus_member_ids':[]}

    def claims(self,*effects):
        self.runtime.provider=SimpleNamespace(extract_completion_claims=lambda **kw:[{'effect':e,'quote':'A fixture claim.'} for e in effects])

    async def test_public_research_without_an_event_cannot_ground_an_invented_travel_duration(self):
        # Actual E24 failure: the primary searched a public airport snippet,
        # then answered with an unsupported four-hour drive from another city.
        proof=self.state.evidence({'data':{'results':[{'title':'Airport transport',
            'snippet':'Open the public timetable for route details.'}]},'sources':[]})['evidence_handle']
        self.args.update(answer='Allow approximately 4 hours from Oslo.',evidence_handles=[proof])
        with self.assertRaisesRegex(ToolError,'duration claims'):
            await self.runtime.review_answer(self.args,self.state)
        self.state.turn['read_observations']=[{'tool':'web_search','status':'ok'}]
        self.args['evidence_handles']=[]
        with self.assertRaisesRegex(ToolError,'duration claims'):
            await self.runtime.review_answer(self.args,self.state)
        self.args['answer']='The search result does not provide a usable travel-time estimate.'
        await self.runtime.review_answer(self.args,self.state)

    async def test_non_calendar_typed_route_can_support_its_own_duration_and_service_clock(self):
        proof=self.state.evidence({'data':{'options':[{'duration_minutes':120,
            'departure_at':'2026-11-05T16:00:00+01:00'}]},'sources':[]})['evidence_handle']
        self.args.update(answer='The journey takes 2 hours, departing at 16:00.',evidence_handles=[proof])
        await self.runtime.review_answer(self.args,self.state)
        for answer in ('The journey takes 3 hours.','The service departs at 17:00.'):
            self.args['answer']=answer
            with self.assertRaises(ToolError):await self.runtime.review_answer(self.args,self.state)

    async def test_general_explanation_without_selected_sources_is_not_assigned_a_route_goal(self):
        self.args['answer']='A 4-hour recording can contain music reproduced with high fidelity.'
        await self.runtime.review_answer(self.args,self.state)
        self.assertEqual(self.args['evidence_handles'],[])

    async def test_empty_calendar_dates_still_validate_weekdays_and_exclusive_end(self):
        from datetime import datetime,timezone
        self.f.a.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
        with calendar_scope({'actor':'account','read':True,'write':False}):
            value=await self.runtime.tools.execute('calendar_period',{'period':'this_weekend'},self.state)
            self.assertEqual(value['data']['events'],[])
            self.args['evidence_handles']=[value['evidence_handle']]
            self.args['answer']='No appointments were returned for Saturday 7 November and Sunday 8 November.'
            await self.runtime.review_answer(self.args,self.state)
            for text in ('No appointments on Sunday 9 November.','No appointments on Monday 9 November.'):
                self.args['answer']=text
                with self.assertRaises(ToolError):await self.runtime.review_answer(self.args,self.state)
        self.assertEqual(self.args['focus_event_handles'],[])

    async def test_unverified_effect_claim_cannot_be_accepted(self):
        self.claims('memory_saved')
        with self.assertRaisesRegex(ToolError,'confirmed receipt'):await self.runtime.review_answer(self.args,self.state)
        self.state.turn.update(primary_focus_enabled=True,primary_outcomes=[{'work_need':'none'}])
        for tool,status,data,effect in (
                ('memory_search','ok',{'memories':[{'quote':'Benny prefers public transport.'}]},'memory_saved'),
                ('memory_search','ok_empty',{'memories':[]},'memory_forgotten'),
                ('household_read','ok',{'retained_details':[{'quote':'Benny prefers public transport.'}]},'memory_saved')):
            with self.subTest(tool=tool,status=status,effect=effect):
                self.claims(effect)
                self.runtime.provider.assistant_retain_rejected_draft=True
                proof=self.state.evidence({'status':status,'data':data,'sources':[]})['evidence_handle']
                self.state.turn['evidence_handles']=[proof]
                self.state.evidence_reads[proof]={'tool':tool}
                self.args['evidence_handles']=[proof]
                with self.assertRaisesRegex(ToolError,'current retained-detail lookup') as rejected:
                    await self.runtime.review_answer(self.args,self.state)
                self.assertEqual(rejected.exception.code,'answer_not_grounded')
                messages=[{'role':'assistant','tool_calls':[{'function':{
                    'name':'reply_with_sources','arguments':{'answer':'A rejected claim.','references':[proof]}}}]}]
                self.runtime.prepare_rejected_draft(messages,self.state,rejected.exception,[])
                self.assertFalse(messages[-1].get('_unverified_completed_draft'))
                arguments=messages[-1]['tool_calls'][0]['function']['arguments']
                self.assertNotIn('A rejected claim.',arguments['answer'])
                self.assertEqual(arguments['references'],[proof])

    async def test_every_completion_claim_needs_a_receipt(self):
        receipt=self.state.handle('receipt',{'effect':'memory_saved','status':'confirmed'})
        self.args['receipt_handles']=[receipt];self.state.turn['receipt_handles']=[receipt]
        self.claims('memory_saved','calendar_change')
        with self.assertRaisesRegex(ToolError,'receipt'):await self.runtime.review_answer(self.args,self.state)

    async def test_omitted_receipt_field_still_requires_a_real_current_execution(self):
        self.args.pop('receipt_handles');self.args.pop('basis')
        self.claims('memory_saved')
        with self.assertRaisesRegex(ToolError,'receipt'):await self.runtime.review_answer(self.args,self.state)
        receipt=self.state.handle('receipt',{'effect':'memory_saved','status':'confirmed'})
        self.state.turn['receipt_handles']=[receipt]
        await self.runtime.review_answer(self.args,self.state)
        self.assertEqual(self.args['receipt_handles'],[receipt])

    async def test_existing_identity_is_not_a_new_context_operation_receipt(self):
        for effect in ('speaker_introduced','speaker_cleared'):
            self.claims(effect);self.state.introduced='benny' if effect=='speaker_introduced' else None
            with self.assertRaisesRegex(ToolError,'receipt'):await self.runtime.review_answer(self.args,self.state)

    async def test_calendar_answer_cannot_reintroduce_rejected_organiser_mistranslation(self):
        self.runtime.tools.sources.calendar_read=AsyncMock(return_value={'data':{'events':[{'notes':'Ikkje gå i apparat før treninga startar.'}]}})
        self.args.update(answer='Wear a leotard and do not wear any apparatus until training starts.',focus_event_handles=['fixture'])
        with self.assertRaisesRegex(ToolError,'equipment to USE'):await self.runtime.review_answer(self.args,self.state)

    def test_context_archive_keeps_exact_results_and_tool_protocol_pairs(self):
        first={'status':'ok','data':{'organiser_notes':'Conditional instruction; do not remove this exception. '*100},'sources':[{'source_id':'fixture','revision':'r1'}]}
        messages=[{'role':'system','content':'System'},
            {'role':'assistant','tool_calls':[{'function':{'name':'calendar_read','arguments':{}}}]},
            {'role':'tool','tool_name':'calendar_read','content':json.dumps(first)},
            {'role':'assistant','tool_calls':[{'function':{'name':'home_read','arguments':{}}}]},
            {'role':'tool','tool_name':'home_read','content':json.dumps({'status':'ok','data':{'state':'closed'}})}]
        self.runtime.archive_native_results(messages,self.state,{},2000,'System')
        archive=json.loads(messages[2]['content'])
        self.assertTrue(archive['context_archive'])
        self.assertEqual(self.state.get(archive['page_handle'],'page'),first)
        self.assertEqual(messages[1]['tool_calls'][0]['function']['name'],'calendar_read')
        self.assertEqual(json.loads(messages[-1]['content'])['data']['state'],'closed')

    def test_written_dates_keep_source_weekday_date_and_year_consistent(self):
        dates={'2026-11-09'}
        for text in ('Monday 9 November','November 9, 2026','måndag 9. november 2026'):
            self.assertEqual(self.runtime.written_calendar_dates(text,dates),dates)
        with self.assertRaises(ToolError):self.runtime.written_calendar_dates('Tuesday 2 November',{'2026-11-03'})
        with self.assertRaises(ToolError):self.runtime.written_calendar_dates('Monday 31 November 2026',dates)
        self.assertEqual(self.runtime.written_calendar_dates('Monday 2 November',dates)-dates,{'2026-11-02'})
        self.assertEqual(self.runtime.written_calendar_dates('November 9,2027',dates)-dates,{'2027-11-09'})

    def test_written_iso_dates_validate_the_associated_weekday_in_both_languages(self):
        for text,expected in (('Tuesday 2026-11-03',{'2026-11-03'}),('tirsdag 2026-11-03',{'2026-11-03'}),
                ('måndag 2026-11-09',{'2026-11-09'}),('lørdag 2026-11-07',{'2026-11-07'}),
                ('søndag, 2026-11-08',{'2026-11-08'}),('2026-11-03',{'2026-11-03'})):
            self.assertEqual(self.runtime.written_calendar_dates(text,expected),expected)
        for text in ('Monday 2026-11-03','mandag 2026-11-03','måndag 3. november 2026',
                'søndag 2026-11-09','Monday 2026-11-31'):
            with self.subTest(text=text),self.assertRaises(ToolError):
                self.runtime.written_calendar_dates(text,{'2026-11-03','2026-11-09'})


    async def test_primary_shortening_declaration_requires_fewer_words(self):
        self.args.update(answer='Earlier answer with useful details.',presentation='shorten')
        with self.assertRaisesRegex(ToolError,'shorter than'):await self.runtime.review_answer(self.args,self.state)

    async def test_declared_presentation_keeps_primary_selected_appointment_without_guessing_focus(self):
        handle=await self.selected_event()
        self.state.last_answer={'answer':'Bring the instrument and sheet music to the rehearsal at the usual venue.','focus_event_handles':[handle]}
        for presentation in ('shorten','translate','simplify'):
            self.args.update(answer='Bring instrument and sheet music.',presentation=presentation,focus_event_handles=[])
            with self.assertRaisesRegex(ToolError,'exact appointment references'):
                await self.runtime.review_answer(self.args,self.state)
            self.assertEqual(self.args['focus_event_handles'],[])
            self.args['focus_event_handles']=[handle]
            with calendar_scope({'actor':'account','read':True,'write':True}):await self.runtime.review_answer(self.args,self.state)
        # A new ordinary answer remains free to select a different subject.
        self.args.update(answer='High fidelity preserves sound detail.',presentation='none',focus_event_handles=[],evidence_handles=[])
        await self.runtime.review_answer(self.args,self.state)

    async def test_shortening_a_paragraph_by_one_word_is_not_useful(self):
        self.state.last_answer={'answer':'Mia må ta med instrument og noter til øvinga på mandag. Øvinga er på Elm School fra 17:30 til 19:30.'}
        self.args.update(answer='Mia må ta med instrument og noter til øvinga på Elm School mandag 9. november, fra 17:30 til 19:30.',presentation='shorten')
        with self.assertRaisesRegex(ToolError,'useful shortening'):await self.runtime.review_answer(self.args,self.state)
        self.args['answer']='Instrument og noter til mandagsøvinga på Elm School, 17:30–19:30.'
        await self.runtime.review_answer(self.args,self.state)

    async def test_actual_context_change_is_required_for_an_introduction_acknowledgement(self):
        self.claims('speaker_introduced');self.args['answer']='I have set Benny as the chat speaker.'
        with self.assertRaisesRegex(ToolError,'receipt'):await self.runtime.review_answer(self.args,self.state)
        self.state.turn['context_operations']=['introduce'];self.state.introduced='benny'
        await self.runtime.review_answer(self.args,self.state)

    async def test_old_unrefreshable_source_cannot_be_passed_as_current_evidence(self):
        old=self.state.evidence({'status':'ok','data':{'result':'old'},'sources':[]})
        self.state.turn={'text':'Check it now.'};self.args['evidence_handles']=[old['evidence_handle']]
        with self.assertRaisesRegex(ToolError,'source again'):await self.runtime.review_answer(self.args,self.state)

    async def test_read_refresh_replays_only_the_chosen_typed_read(self):
        with calendar_scope({'actor':'account','read':True,'write':False}):
            old=await self.runtime.tools.execute('household_read',{'topics':['directory']},self.state)
            handle=old['evidence_handle'];self.state.turn={'text':'Tell me that again.'}
            self.args['evidence_handles']=[handle]
            await self.runtime.review_answer(self.args,self.state)
        self.assertIn(handle,self.state.turn['evidence_handles'])
        self.assertEqual([t['read_refresh'] for t in self.state.last_trace if 'read_refresh' in t],['household_read'])

    async def test_settings_inspection_can_be_refreshed_without_replaying_a_change(self):
        settings={'tone':'relaxed'}
        change=Mock(return_value={'status':'success'})
        self.f.c.personality_manager=SimpleNamespace(
            profile=lambda:SimpleNamespace(context=lambda:dict(settings)),
            OPTIONS={'tone':('relaxed','formal')},handle=change)
        tools=self.runtime.tools
        with calendar_scope({'actor':'account','read':True,'write':False}):
            value=await tools.execute('assistant_settings',{'operation':'inspect','setting':'personality'},self.state)
            handle=value['evidence_handle']
            self.state.turn={'text':'Say that more simply.','key':'chat','id':'two'}
            self.args.update(answer='The style is relaxed.',evidence_handles=[handle])
            await self.runtime.review_answer(self.args,self.state)
            self.assertIn(handle,self.state.turn['evidence_handles'])

            settings['tone']='formal'
            self.state.turn={'text':'Say that again.','key':'chat','id':'three'}
            with self.assertRaises(ToolError) as changed:
                await self.runtime.review_answer(self.args,self.state)
            self.assertEqual(changed.exception.code,'source_changed')
            self.assertEqual(self.state.turn['source_context'][-1]['data']['tone'],'formal')

        with calendar_scope({'actor':'account','read':True,'write':True}):
            outcome=await tools.execute('assistant_settings',{
                'operation':'preview_change','setting':'tone','value':'relaxed'},self.state)
        self.assertNotIn(outcome['evidence_handle'],self.state.evidence_reads)
        change.assert_called_once()

    async def test_changed_read_is_returned_for_qwen_to_reconsider_not_silently_rewritten(self):
        with calendar_scope({'actor':'account','read':True,'write':False}):
            old=await self.runtime.tools.execute('household_read',{'topics':['directory']},self.state)
            self.f.p._data['revision']+=1;self.state.turn={'text':'Tell me that again.','source_context':[]}
            self.args['evidence_handles']=[old['evidence_handle']]
            with self.assertRaisesRegex(ToolError,'source changed'):await self.runtime.review_answer(self.args,self.state)
        self.assertTrue(self.state.turn['source_context'])

    async def test_primary_clarification_is_not_reinterpreted_by_another_router(self):
        self.args.update(answer='Whose information should I check?',basis='clarification',clarification=True)
        self.runtime.provider.review_assistant_answer=Mock(side_effect=AssertionError('A second intent owner ran'))
        await self.runtime.review_answer(self.args,self.state)
        result=self.runtime.finish(self.args,self.state)
        self.assertEqual(result['status'],'clarification_required')

    async def test_default_prose_cannot_become_a_bullet_inventory_but_primary_can_declare_requested_formats(self):
        self.state.turn['text']='An opaque utterance; no host language classifier should run.'
        for answer in ('**Preparation:**\n- Bring water.\n- Tie hair up.',
                '| Team | Points |\n| --- | --- |\n| Example | 1 |',
                '1. Bring water.\n2. Tie hair up.'):
            self.args.update(answer=answer,presentation='none')
            with self.assertRaisesRegex(ToolError,'conversational prose'):await self.runtime.review_answer(self.args,self.state)
        self.args.update(answer='- Bring water.\n- Tie hair up.',presentation='list')
        await self.runtime.review_answer(self.args,self.state)
        self.args.update(answer='| Team | Points |\n| --- | --- |\n| Example | 1 |',presentation='table')
        await self.runtime.review_answer(self.args,self.state)

    async def test_prose_format_check_preserves_code_and_requested_presentation_transformations(self):
        self.args['answer']='The example uses a sequence:\n```text\n- sample instruction\n```'
        await self.runtime.review_answer(self.args,self.state)
        self.args.update(answer='- Water.\n- Hair up.',presentation='simplify')
        self.state.last_answer['answer_format']='list'
        await self.runtime.review_answer(self.args,self.state)

    def read_answer(self,answer='The instrument and sheet music are the usual kit for rehearsal.'):
        proof=self.state.evidence({'status':'ok','data':{'fixture':'read-only information'},'sources':[]})['evidence_handle']
        self.args.update(answer=answer,evidence_handles=[proof],focus_member_ids=['mia'])
        self.runtime.finish(self.args,self.state)
        return self.state.last_answer['answer_handle'],proof

    def test_previous_answer_reference_expands_only_the_primaries_explicit_read_choices(self):
        handle,proof=self.read_answer()
        fields=self.runtime.tools.native_finish(self.state)['function']['parameters']
        self.assertEqual(set(fields['required']),{'answer','references','response_type'})
        self.assertIn(handle,fields['properties']['references']['items']['enum'])
        args={'answer':'Bring instrument and sheet music.','references':[handle],'response_type':'shorten'}
        self.runtime.finish_defaults(args,self.state)
        self.assertEqual(args['evidence_handles'],[proof]);self.assertEqual(args['focus_member_ids'],['mia'])
        self.assertEqual(args['focus_event_handles'],[]);self.assertEqual(args['receipt_handles'],[])
        general={'answer':'A birthday answer.','references':[],'response_type':'answer'}
        self.runtime.finish_defaults(general,self.state)
        self.assertEqual(general['evidence_handles'],[]);self.assertEqual(general['focus_member_ids'],[])
        with self.assertRaisesRegex(ToolError,'presentation change'):
            self.runtime.finish_defaults({'answer':'Another topic.','references':[handle],'response_type':'answer'},self.state)
        with self.assertRaises(ToolError):self.state.get(handle,'entity')

    async def test_read_based_presentation_cannot_drop_every_chosen_source(self):
        handle,proof=self.read_answer()
        with self.assertRaisesRegex(ToolError,'read-source bindings'):
            await self.runtime.review_answer({'answer':'Bring the kit.','references':[],'response_type':'shorten'},self.state)
        self.assertEqual(self.state.last_answer['evidence_handles'],[proof])
        self.state.last_answer['evidence_handles']=[proof]*5
        self.assertEqual(self.runtime.tools.previous_answer_reference(self.state),'')

    async def test_previous_answer_reference_rereads_its_sources_and_never_waives_changed_evidence(self):
        with calendar_scope({'actor':'account','read':True,'write':False}):
            proof=await self.runtime.tools.execute('household_read',{'topics':['directory']},self.state)
            self.args.update(answer='This is a source-based household answer with the chosen details.',evidence_handles=[proof['evidence_handle']])
            self.runtime.finish(self.args,self.state)
            handle=self.state.last_answer['answer_handle']
            self.state.turn={'text':'Make that shorter.','key':'chat','source':'phone','id':'next','evidence_handles':[]}
            args={'answer':'The chosen household details.','references':[handle],'response_type':'shorten'}
            await self.runtime.review_answer(args,self.state)
            self.assertTrue(any(t.get('read_refresh')=='household_read' for t in self.state.last_trace))
            self.f.p._data['revision']+=1
            self.state.turn={'text':'Shorter.','key':'chat','source':'phone','id':'changed','evidence_handles':[]}
            with self.assertRaisesRegex(ToolError,'source changed'):
                await self.runtime.review_answer({'answer':'Household details.','references':[handle],'response_type':'shorten'},self.state)

    def test_only_latest_same_session_answer_can_supply_read_references(self):
        old,proof=self.read_answer()
        self.args['answer']='A different answer with the same source.'
        self.runtime.finish(self.args,self.state);current=self.state.last_answer['answer_handle']
        self.assertNotEqual(old,current)
        with self.assertRaisesRegex(ToolError,'latest read-only answer'):
            self.runtime.finish_defaults({'answer':'Shorter.','references':[old],'response_type':'shorten'},self.state)
        other=Session(('different-actor','chat','phone',True,True,None),1)
        with self.assertRaises(ToolError):
            self.runtime.finish_defaults({'answer':'Shorter.','references':[current],'response_type':'shorten'},other)

    def test_answer_capability_never_carries_receipts_proposals_or_context_effects(self):
        handle,proof=self.read_answer()
        receipt=self.state.handle('receipt',{'effect':'memory_saved','status':'confirmed'})
        self.state.turn['receipt_handles']=[receipt]
        self.args['receipt_handles']=[receipt]
        self.runtime.finish(self.args,self.state)
        self.assertNotIn('answer_handle',self.state.last_answer)
        self.assertEqual(self.runtime.tools.previous_answer_reference(self.state),'')
        self.state.turn['receipt_handles']=[];self.args['receipt_handles']=[]
        self.state.turn['context_operations']=['introduce']
        self.runtime.finish(self.args,self.state)
        self.assertNotIn('answer_handle',self.state.last_answer)
        self.assertEqual(self.runtime.tools.previous_answer_reference(self.state),'')
        self.state.last_answer={'answer_handle':handle,'reviewed_pending_handles':['pending_prior']}
        self.assertEqual(self.runtime.tools.previous_answer_reference(self.state),'')

    def test_answer_capability_is_ram_only_and_removed_by_knowledge_invalidation(self):
        handle,proof=self.read_answer()
        saved=self.f.store.db.execute("SELECT value FROM assistant_state WHERE key LIKE 'assistant_dialogue:%'").fetchone()[0]
        self.assertNotIn(handle,saved);self.assertNotIn('answer_handle',saved)
        self.runtime.sessions['fixture']=self.state;self.runtime.invalidate_memory_context()
        self.assertEqual(self.runtime.tools.previous_answer_reference(self.state),'')
        with self.assertRaises(ToolError):
            self.runtime.finish_defaults({'answer':'Shorter.','references':[handle],'response_type':'shorten'},self.state)

    async def test_presentation_changes_keep_explicit_previous_format_without_inventing_a_list(self):
        handle,proof=self.read_answer()
        self.state.turn={'text':'Explain more simply.','key':'chat','source':'phone','id':'next'}
        self.state.turn['evidence_handles']=[proof]
        with self.assertRaisesRegex(ToolError,'conversational prose'):
            await self.runtime.review_answer({'answer':'- Bring instrument.\n- Bring sheet music.','references':[handle],'response_type':'simplify'},self.state)
        self.args.update(answer='- Bring instrument.\n- Bring sheet music.',presentation='list')
        self.runtime.finish(self.args,self.state);handle=self.state.last_answer['answer_handle']
        self.assertEqual(self.state.last_answer['answer_format'],'list')
        self.state.turn={'text':'Explain more simply.','key':'chat','source':'phone','id':'list-transform','evidence_handles':[proof]}
        args={'answer':'- Instrument.\n- Sheet music.','references':[handle],'response_type':'simplify'}
        await self.runtime.review_answer(args,self.state)
        self.runtime.finish(args,self.state)
        self.assertEqual(self.state.last_answer['answer_format'],'list')

    async def test_presentation_keeps_the_original_primary_task_goal_as_well_as_its_sources(self):
        handle=await self.selected_event()
        self.args.update(answer='Mia needs her instrument and sheet music for the rehearsal.',focus_event_handles=[handle])
        with calendar_scope({'actor':'account','read':True,'write':False}):
            await self.runtime.review_answer(self.args,self.state)
            self.runtime.finish(self.args,self.state)
            goal=self.state.tasks[-1]['goal'];reference=self.state.last_answer['answer_handle']
            self.state.turn={'text':'Make that shorter.','key':'chat','source':'phone','id':'shorter'}
            args={'answer':'Bring instrument and sheet music.','references':[reference],'response_type':'shorten'}
            await self.runtime.review_answer(args,self.state)
            self.runtime.finish(args,self.state)
        self.assertEqual(self.state.tasks[-1]['goal'],goal)
        self.assertNotEqual(goal,'Make that shorter.')
        self.assertEqual(self.state.last_answer['request'],'Make that shorter.')
        self.assertEqual(self.state.last_answer['focus_event_handles'],[handle])

    async def test_evidence_only_departure_keeps_its_basis_without_inventing_a_focus(self):
        event={'start':'2026-11-05T17:00:00+01:00','end':'2026-11-05T18:30:00+01:00','location':'',
            'usual_activity':{'usual_venue':'Elm School'},'notes':''}
        handle=self.state.handle('event',{'entity':'calendar.familiekalender','key':'journey','revision':'one','event':event})
        proof=self.state.evidence({'data':{'event_handle':handle,'venue_basis':'usual_activity',
            'leave_at':'2026-11-05T16:41:00+01:00','arrive_at':'2026-11-05T16:50:00+01:00'},'sources':[]})['evidence_handle']
        self.args.update(answer='Leave at 16:41.',evidence_handles=[proof])
        with self.assertRaisesRegex(ToolError,'saved usual venue'):await self.runtime.review_answer(self.args,self.state)
        self.args['answer']='Assuming the usual venue, leave at 16:41.'
        await self.runtime.review_answer(self.args,self.state)
        self.assertEqual(self.args['focus_event_handles'],[])

    async def test_internal_wrapper_tags_require_a_clean_rewrite(self):
        self.args['answer']='Benny prefers high fidelity.\n<answer>high fidelity</answer>'
        with self.assertRaisesRegex(ToolError,'natural user-facing'):self.runtime.finish(self.args,self.state)

    async def test_narrow_completion_checker_receives_only_the_answer(self):
        seen=[]
        def extract(**kw):seen.append(kw);return [{'effect':'memory_saved','quote':'Saved.'}]
        self.runtime.provider=SimpleNamespace(extract_completion_claims=extract)
        receipt=self.state.handle('receipt',{'effect':'memory_saved','status':'confirmed'})
        self.args['receipt_handles']=[receipt];self.state.turn['receipt_handles']=[receipt]
        await self.runtime.review_answer(self.args,self.state)
        self.assertEqual(set(seen[0]),{'answer','timeout_seconds'})

    async def selected_event(self):
        with calendar_scope({'actor':'account','read':True,'write':True}):
            found=await self.runtime.tools.sources.calendar_search({'start':'2026-10-29T00:00:00+01:00',
                'end':'2026-10-30T00:00:00+01:00','member_ids':['mia']},self.state)
        self.state.turn={'text':'What should she bring?','key':'chat','source':'phone','id':'two'}
        return found['data']['events'][0]['event_handle']

    async def test_topic_detour_retains_selected_source_terms_without_selecting_a_new_event_or_reading(self):
        from copy import deepcopy
        handle=await self.selected_event()
        self.state.tasks=[{'events':[{'handle':handle}]}]
        self.state.last_answer={'answer':'Benny prefers high fidelity.','focus_event_handles':[]}
        unselected=self.state.handle('event',{'entity':'calendar.familiekalender','key':'other','revision':'other',
            'event':{'title':'Unselected other appointment'}})
        before=deepcopy(self.state.tasks)
        self.runtime.tools.sources.calendar_read=AsyncMock(side_effect=AssertionError('No implicit source selection/read'))
        with calendar_scope({'actor':'account','read':True,'write':False}):
            snapshot=self.runtime.source_snapshots(self.state)
        self.assertEqual([r['event_handle'] for r in snapshot['events']],[handle])
        self.assertNotIn(unselected,json.dumps(snapshot))
        event=snapshot['events'][0]['observed_source']
        self.assertEqual(event,self.state.get(handle,'event')['event'])
        self.assertTrue(event['usual_activity']['equipment_labels'])
        self.assertIn('not current evidence',snapshot['freshness'])
        self.assertEqual(self.state.tasks,before);self.assertEqual(self.state.last_answer['focus_event_handles'],[])
        self.runtime.tools.sources.calendar_read.assert_not_awaited()

    async def test_current_context_refreshes_only_primary_selected_task_events_without_intent_routing(self):
        from copy import deepcopy
        handle=await self.selected_event()
        self.state.tasks=[{'events':[{'handle':handle}]}]
        self.state.last_answer={'answer':'High fidelity reproduces a recording accurately.','focus_event_handles':[]}
        self.state.turn['text']='An unrelated question: what is high fidelity?'
        before=deepcopy(self.state.tasks)
        sources=self.runtime.tools.sources
        sources.inference=AsyncMock(side_effect=AssertionError('No model source preparation during bootstrap'))
        with calendar_scope({'actor':'account','read':True,'write':False}):
            values=await sources.bootstrap(self.state,include_calendar=False)
        refreshed=values[-1]
        self.assertEqual(refreshed['context_role'],'previous_primary_selection_only')
        self.assertIn('not a complete calendar search',refreshed['scope_notice'])
        self.assertNotIn('context_role',self.state.get(refreshed['evidence_handle'],'evidence'))
        self.assertEqual([e['event_handle'] for e in refreshed['data']['events']],[handle])
        self.assertEqual(self.state.evidence_reads[refreshed['evidence_handle']],
            {'tool':'calendar_read','arguments':{'event_handles':[handle]}})
        self.assertEqual(self.state.tasks,before);self.assertEqual(self.state.last_answer['focus_event_handles'],[])
        self.assertTrue(self.state.last_trace[-1]['selected_context_refresh'])
        sources.inference.assert_not_awaited()

    async def test_fresh_whole_context_is_not_repeated_as_a_stale_snapshot(self):
        handle=await self.selected_event();self.state.tasks=[{'events':[{'handle':handle}]}]
        with calendar_scope({'actor':'account','read':True,'write':False}):
            fresh=await self.runtime.tools.sources.refresh_selected_context(self.state)
            self.state.turn['source_context']=fresh
            snapshot=self.runtime.source_snapshots(self.state)
            self.assertEqual(snapshot['events'],[])
            self.assertEqual(fresh[0]['data']['events'][0]['event_handle'],handle)
            self.assertTrue(fresh[0]['data']['events'][0]['usual_activity']['equipment_labels'])
            self.assertEqual(snapshot['duplicates_in_current_context'],1)
            self.state.turn['source_context']=[{'status':'unavailable','context_role':'previous_primary_selection_only',
                'data':{'selected_event_handles':[handle]}}]
            self.assertEqual(self.runtime.source_snapshots(self.state)['events'][0]['event_handle'],handle)

    async def test_selected_context_has_two_event_bound_and_does_not_search_new_sources(self):
        handle=await self.selected_event();sources=self.runtime.tools.sources
        refs=[]
        for n in range(5):
            ref=dict(self.state.get(handle,'event'));ref['key']='fixture-'+str(n)
            refs.append(self.state.handle('event',ref))
        self.state.tasks=[{'events':[{'handle':ref} for ref in refs]}]
        sources.calendar_read=AsyncMock(return_value={'status':'ok','data':{'events':[]},'sources':[]})
        sources.calendar_search=AsyncMock(side_effect=AssertionError('No new calendar selection'))
        with calendar_scope({'actor':'account','read':True,'write':False}):await sources.refresh_selected_context(self.state)
        sources.calendar_read.assert_awaited_once_with({'event_handles':refs[:2]},self.state,translate_notes=False)
        sources.calendar_search.assert_not_awaited()

    async def test_selected_context_honours_current_access_and_missing_restored_handles(self):
        handle=await self.selected_event();sources=self.runtime.tools.sources
        self.state.tasks=[{'events':[{'handle':handle}]}]
        sources.calendar_read=AsyncMock(side_effect=AssertionError('Unauthorised read'))
        with calendar_scope({'actor':'account','read':False,'write':False}):
            with self.assertRaises(ToolError):await sources.refresh_selected_context(self.state)
        self.f.c.proactive_allowed_entities=()
        with calendar_scope({'actor':'account','read':True,'write':False}):
            self.assertEqual(await sources.refresh_selected_context(self.state),[])
        self.f.c.proactive_allowed_entities=('calendar.familiekalender',)
        self.state.handles.pop(handle)
        with calendar_scope({'actor':'account','read':True,'write':False}):
            self.assertEqual(await sources.refresh_selected_context(self.state),[])
        sources.calendar_read.assert_not_awaited()

    async def test_changed_selected_event_is_unavailable_context_without_stale_event_facts(self):
        handle=await self.selected_event();self.state.tasks=[{'events':[{'handle':handle}]}]
        self.f.client.events['calendar.familiekalender'][0]['description']='Changed organiser instructions.'
        with calendar_scope({'actor':'account','read':True,'write':False}):
            values=await self.runtime.tools.sources.refresh_selected_context(self.state)
        self.assertEqual(values[0]['status'],'unavailable')
        self.assertEqual(values[0]['coverage']['error'],'event_changed')
        self.assertNotIn('events',values[0]['data'])
        self.assertNotIn(values[0]['evidence_handle'],self.state.evidence_reads)

    async def test_refresh_timeout_does_not_abort_other_subjects_and_cancellation_propagates(self):
        from unittest.mock import patch
        handle=await self.selected_event();self.state.tasks=[{'events':[{'handle':handle}]}]
        sources=self.runtime.tools.sources;wait_for=asyncio.wait_for
        async def hung(*args,**kwargs):await asyncio.Event().wait()
        async def bounded(awaitable,timeout):
            self.assertEqual(timeout,8);return await wait_for(awaitable,.01)
        sources.calendar_read=AsyncMock(side_effect=hung)
        with calendar_scope({'actor':'account','read':True,'write':False}):
            with patch('jarvis.assistant_sources.asyncio.wait_for',bounded):values=await sources.refresh_selected_context(self.state)
            self.assertEqual(values[0]['status'],'unavailable')
            self.assertEqual(values[0]['coverage']['error'],'selected_context_unavailable')
            sources.calendar_read=AsyncMock(side_effect=asyncio.CancelledError)
            with self.assertRaises(asyncio.CancelledError):await sources.refresh_selected_context(self.state)

    async def test_access_revocation_while_refreshing_never_exposes_a_fresh_result(self):
        handle=await self.selected_event();self.state.tasks=[{'events':[{'handle':handle}]}]
        sources=self.runtime.tools.sources
        async def revoked(*args,**kwargs):
            self.f.c.proactive_allowed_entities=()
            return {'status':'ok','data':{'events':[self.state.get(handle,'event')['event']]},'sources':[]}
        sources.calendar_read=AsyncMock(side_effect=revoked)
        with calendar_scope({'actor':'account','read':True,'write':False}):
            with self.assertRaises(ToolError) as exc:await sources.refresh_selected_context(self.state)
        self.assertEqual(exc.exception.status,'forbidden');self.assertEqual(self.state.evidence_reads,{})

    async def test_source_snapshots_respect_current_scope_and_bound_whole_source_records(self):
        for n in range(7):
            event={'title':'Appointment '+str(n),'notes':'source note '*3000 if n==0 else 'complete original note'}
            handle=self.state.handle('event',{'entity':'calendar.familiekalender','key':str(n),'revision':str(n),'event':event})
            self.state.tasks.append({'events':[{'handle':handle}]})
        with calendar_scope({'actor':'account','read':True,'write':False}):snapshot=self.runtime.source_snapshots(self.state)
        self.assertEqual(len(snapshot['events']),4);self.assertEqual(snapshot['omitted'],3)
        self.assertTrue(all(r['observed_source']['notes']=='complete original note' for r in snapshot['events']))
        with calendar_scope({'actor':'account','read':False,'write':False}):
            self.assertEqual(self.runtime.source_snapshots(self.state)['events'],[])
        self.f.c.proactive_allowed_entities=()
        with calendar_scope({'actor':'account','read':True,'write':False}):
            self.assertEqual(self.runtime.source_snapshots(self.state)['events'],[])

    async def test_evidence_only_selection_survives_a_topic_detour_without_inventing_event_focus(self):
        handle=await self.selected_event()
        proof=self.state.evidence({'data':{'events':[self.state.get(handle,'event')['event']]},
            'sources':[{'source_id':'calendar.familiekalender','revision':'fixture'}]})['evidence_handle']
        self.state.source_selections=[{'handles':[proof]}]
        self.state.tasks=[]
        self.state.last_answer={'answer':'High fidelity reproduces sound accurately.','focus_event_handles':[],'evidence_handles':[]}
        with calendar_scope({'actor':'account','read':True,'write':False}):snapshot=self.runtime.source_snapshots(self.state)
        self.assertEqual(snapshot['events'],[])
        self.assertEqual(snapshot['evidence'][0]['evidence_handle'],proof)
        self.assertEqual(snapshot['evidence'][0]['observed_source'],self.state.get(proof,'evidence'))
        self.assertEqual(self.state.tasks,[]);self.assertEqual(self.state.last_answer['focus_event_handles'],[])
        self.assertIn(proof,self.runtime.tools.native_finish(self.state)['function']['parameters']['properties']['references']['items']['enum'])
        self.f.c.proactive_allowed_entities=()
        with calendar_scope({'actor':'account','read':True,'write':False}):
            self.assertEqual(self.runtime.source_snapshots(self.state)['evidence'],[])

    async def test_selected_source_history_is_ram_only_and_removed_on_knowledge_invalidation(self):
        proof=self.state.evidence({'data':{'fixture':'past chosen source'},'sources':[]})['evidence_handle']
        self.args.update(answer='A source-based answer.',evidence_handles=[proof])
        self.runtime.finish(self.args,self.state)
        self.assertEqual(self.state.source_selections,[{'handles':[proof],'omitted_references':0}])
        saved=self.f.store.db.execute("SELECT value FROM assistant_state WHERE key LIKE 'assistant_dialogue:%'").fetchone()[0]
        self.assertNotIn('source_selections',saved);self.assertNotIn('past chosen source',saved)
        self.runtime.sessions['fixture']=self.state
        self.runtime.invalidate_memory_context()
        self.assertEqual(self.state.source_selections,[])
        with calendar_scope({'actor':'account','read':True,'write':False}):
            self.assertEqual(self.runtime.source_snapshots(self.state)['evidence'],[])

    async def test_deferred_snapshot_has_a_scoped_read_recipe_and_keeps_its_whole_original(self):
        handle=await self.selected_event();self.state.tasks=[{'events':[{'handle':handle}]}]
        self.state.turn['source_snapshot_budget']=0
        with calendar_scope({'actor':'account','read':True,'write':False}):snapshot=self.runtime.source_snapshots(self.state)
        self.assertEqual(snapshot['events'],[]);self.assertEqual(snapshot['omitted'],1)
        self.assertEqual(snapshot['deferred'][0]['read_again'],{'tool':'calendar_read','arguments':{'event_handles':[handle]}})
        self.assertTrue(self.state.get(handle,'event')['event']['usual_activity']['equipment_labels'])
        cached=self.state.evidence({'data':{'past':'a cached observation'},'sources':[]})['evidence_handle']
        self.state.evidence_reads[cached]={'tool':'assistant_context','arguments':{'operation':'read_page','page_handle':'fixture'}}
        self.state.tasks=[];self.state.source_selections=[{'handles':[cached]}]
        with calendar_scope({'actor':'account','read':True,'write':False}):snapshot=self.runtime.source_snapshots(self.state)
        self.assertTrue(snapshot['deferred'][0]['cached_context_only'])
        self.assertNotIn('read_again',snapshot['deferred'][0])

    async def test_household_basis_requires_actual_source_evidence(self):
        self.args['basis']='household'
        with self.assertRaisesRegex(ToolError,'available source'):self.runtime.finish(self.args,self.state)

    async def test_followup_rereads_exactly_the_primary_selected_event(self):
        handle=await self.selected_event();self.args['focus_event_handles']=[handle]
        with calendar_scope({'actor':'account','read':True,'write':True}):await self.runtime.review_answer(self.args,self.state)
        self.assertEqual(self.args['focus_event_handles'],[handle]);self.assertTrue(self.args['evidence_handles'])

    async def test_selected_event_reference_is_read_before_it_can_be_used_as_evidence(self):
        handle=await self.selected_event();self.args.update(focus_event_handles=[handle],evidence_handles=[handle])
        with calendar_scope({'actor':'account','read':True,'write':True}):await self.runtime.review_answer(self.args,self.state)
        self.assertNotIn(handle,self.args['evidence_handles'])
        self.assertTrue(all(self.state.get(h,'evidence') for h in self.args['evidence_handles']))

    async def test_event_revalidation_evidence_can_be_refreshed_by_its_exact_source_without_inheriting_focus(self):
        handle=await self.selected_event();self.args['focus_event_handles']=[handle]
        with calendar_scope({'actor':'account','read':True,'write':True}):await self.runtime.review_answer(self.args,self.state)
        proof=self.args['evidence_handles'][-1]
        self.assertEqual(self.state.evidence_reads[proof],{'tool':'calendar_read','arguments':{'event_handles':[handle]}})
        self.state.turn={'text':'Say that again.','key':'chat','source':'phone','id':'three'}
        self.args.update(focus_event_handles=[],evidence_handles=[proof])
        with calendar_scope({'actor':'account','read':True,'write':True}):await self.runtime.review_answer(self.args,self.state)
        self.assertEqual(self.args['focus_event_handles'],[])
        self.assertTrue(any(t.get('read_refresh')=='calendar_read' for t in self.state.last_trace))

    async def test_evidence_only_reply_cannot_drop_its_single_bound_events_venue_qualification(self):
        self.f.client.events['calendar.familiekalender'][0]['location']=''
        handle=await self.selected_event();self.args['focus_event_handles']=[handle]
        with calendar_scope({'actor':'account','read':True,'write':True}):await self.runtime.review_answer(self.args,self.state)
        proof=self.args['evidence_handles'][-1]
        self.state.turn={'text':'Make that shorter.','key':'chat','source':'phone','id':'three'}
        self.args.update(answer='Bring the instrument to Elm School.',focus_event_handles=[],evidence_handles=[proof])
        with calendar_scope({'actor':'account','read':True,'write':True}):
            with self.assertRaisesRegex(ToolError,'usual venue'):await self.runtime.review_answer(self.args,self.state)
        self.assertEqual(self.args['focus_event_handles'],[])

    async def test_real_calendar_reply_keeps_fronted_usual_venue_but_rejects_planned_occurrence_at_that_venue(self):
        self.f.client.events['calendar.familiekalender'][0]['location']=''
        handle=await self.selected_event();self.args['focus_event_handles']=[handle]
        for answer in ('Vanligvis er øvingsstedet Elm School.',
                'Vanligvis foregår øvingen på Elm School.',
                'Vanligvis foregår den på Elm School.',
                'Vanligvis blir det holdt på Elm School.',
                'The rehearsal is usually held at Elm School, but the calendar notes are blank.',
                "Hi Benny, for Mia's band rehearsal next Monday, she should bring her instrument and sheet music. The rehearsal is usually held at Elm School, but the calendar notes for this specific appointment are currently blank."):
            self.args['answer']=answer
            with self.subTest(answer=answer),calendar_scope({'actor':'account','read':True,'write':False}):
                await self.runtime.review_answer(self.args,self.state)
        for answer in ('Øvingen er planlagt på Elm School, som er vanlig sted for denne aktiviteten.',
                'Øvinga er planlagt på vanlig sted, Elm School, fra 17:30 til 19:30.',
                'This is a band practice scheduled from 17:30 to 19:30 at Elm School, which is her usual venue for this activity.',
                'The event is scheduled for Elm School, which is her usual venue.'):
            self.args['answer']=answer
            with self.subTest(answer=answer),calendar_scope({'actor':'account','read':True,'write':False}):
                with self.assertRaisesRegex(ToolError,'usual venue'):
                    await self.runtime.review_answer(self.args,self.state)

    async def test_school_scope_midnight_cannot_ground_a_real_calendar_start_reply(self):
        handle=await self.selected_event();self.args['focus_event_handles']=[handle]
        proof=self.state.evidence({'status':'ok','data':{'school_context_scope':{
            'start':'2026-10-29T00:00:00+01:00','end_exclusive':'2026-10-30T00:00:00+01:00'}}})['evidence_handle']
        self.state.evidence_reads[proof]={'tool':'household_read','arguments':{}}
        self.args.update(answer='The rehearsal starts at 00:00.',evidence_handles=[proof])
        with calendar_scope({'actor':'account','read':True,'write':False}),self.assertRaises(ToolError):
            await self.runtime.review_answer(self.args,self.state)

    async def test_exact_read_evidence_alone_cannot_bypass_written_calendar_date_checks(self):
        handle=await self.selected_event();self.args['focus_event_handles']=[handle]
        with calendar_scope({'actor':'account','read':True,'write':True}):await self.runtime.review_answer(self.args,self.state)
        proof=self.args['evidence_handles'][-1]
        self.state.turn={'text':'What time does it finish?','key':'chat','source':'phone','id':'three'}
        self.args.update(focus_event_handles=[],evidence_handles=[proof])
        for answer in ('It finishes on Monday 4 November 2026 at 16:00.',
                'It finishes on Monday 2 November 2026 at 16:00.'):
            self.args['answer']=answer
            with calendar_scope({'actor':'account','read':True,'write':True}),self.assertRaises(ToolError) as raised:
                await self.runtime.review_answer(self.args,self.state)
            self.assertEqual(raised.exception.code,'answer_date_mismatch')
        self.args['answer']='It finishes at 16:00.'
        with calendar_scope({'actor':'account','read':True,'write':True}):await self.runtime.review_answer(self.args,self.state)
        self.assertEqual(self.args['focus_event_handles'],[])

    def test_selected_calendar_date_checks_keep_other_explicit_source_dates_and_broad_empty_day_scope(self):
        events=[{'start':'2026-11-09T17:30:00+01:00','end':'2026-11-09T19:30:00+01:00'}]
        self.runtime.validate_selected_calendar_dates('The birthday is 21 August.',events,
            [{'approved_personal_details':{'Mia':{'birth_date':'2012-08-21'}}}],self.state,precise=True)
        self.state.turn['calendar_queries']=[{'start':'2026-11-09T00:00:00+01:00','end':'2026-11-16T00:00:00+01:00'}]
        self.runtime.validate_selected_calendar_dates('Nothing was returned for Friday 13 November.',events,[],self.state,precise=False)
        with self.assertRaises(ToolError):
            self.runtime.validate_selected_calendar_dates('It ends on Friday 13 November.',events,[],self.state,precise=True)

    async def test_precise_journey_scope_is_not_diluted_by_a_broad_calendar_reference(self):
        event={'start':'2026-11-05T17:00:00+01:00','end':'2026-11-05T18:30:00+01:00','location':'',
            'usual_activity':{'usual_venue':'Gymnastics Building in Ulsteinvik'},
            'notes':'Turndrakt eller tettsittende klær. Ikkje gå i apparat før treninga startar.'}
        gym=self.state.handle('event',{'entity':'calendar.familiekalender','key':'gym','revision':'one','event':event})
        other=self.state.handle('event',{'entity':'calendar.familiekalender','key':'band','revision':'one',
            'event':{'start':'2026-11-05T15:40:00+01:00','end':'2026-11-05T16:00:00+01:00','location':'Elm School'}})
        broad=self.state.evidence({'data':{'events':[{'event_handle':gym},{'event_handle':other}]},'sources':[]})['evidence_handle']
        precise=self.state.evidence({'data':{'event_handle':gym},'sources':[]})['evidence_handle']
        self.args.update(answer='At Gymnastics Building in Ulsteinvik, wear tights or a leotard.',evidence_handles=[broad,precise])
        with self.assertRaises(ToolError) as caught:await self.runtime.review_answer(self.args,self.state)
        self.assertIn('usual venue',str(caught.exception));self.assertIn('clothing alternative',str(caught.exception))
        self.assertNotIn(self.args['answer'].casefold().rstrip('.'),str(caught.exception).casefold())
        self.args['answer']='At the usual venue, Gymnastics Building in Ulsteinvik, arrive in a leotard or close-fitting clothes. Stay off the apparatus until training starts.'
        await self.runtime.review_answer(self.args,self.state)
        self.assertEqual(self.args['focus_event_handles'],[])

    async def test_broad_multi_event_evidence_rejects_unsourced_duration_without_choosing_a_focus(self):
        handles=[]
        for n,(start,end) in enumerate((('15:40','16:00'),('17:00','18:30'))):
            event={'start':'2026-11-05T'+start+':00+01:00','end':'2026-11-05T'+end+':00+01:00','location':'Elm School'}
            handles.append(self.state.handle('event',{'entity':'calendar.familiekalender','key':str(n),'revision':'one','event':event}))
        proof=self.state.evidence({'data':{'events':[{'event_handle':h} for h in handles]},'sources':[]})['evidence_handle']
        self.args.update(answer='The gap is 75 minutes.',evidence_handles=[proof])
        with self.assertRaises(ToolError):await self.runtime.review_answer(self.args,self.state)
        self.args['answer']='The gap is 60 minutes.'
        await self.runtime.review_answer(self.args,self.state)
        self.assertEqual(self.args['focus_event_handles'],[])

    async def test_one_grounding_response_reports_all_independent_source_defects(self):
        handle=await self.selected_event();self.args['focus_event_handles']=[handle]
        with calendar_scope({'actor':'account','read':True,'write':True}), \
                __import__('unittest.mock',fromlist=['patch']).patch('jarvis.assistant_qualifications.validate_usual_venues',side_effect=ToolError('answer_not_grounded','Venue qualification missing')), \
                __import__('unittest.mock',fromlist=['patch']).patch('jarvis.assistant_qualifications.validate_preparation_restrictions',side_effect=ToolError('answer_not_grounded','Clothing alternative missing')):
            with self.assertRaises(ToolError) as raised:await self.runtime.review_answer(self.args,self.state)
        self.assertIn('Venue qualification missing',raised.exception.message)
        self.assertIn('Clothing alternative missing',raised.exception.message)

    async def test_changed_and_deleted_event_cannot_be_repeated_from_chat_history(self):
        for change in ('changed','deleted'):
            handle=await self.selected_event();self.args['focus_event_handles']=[handle]
            original=self.f.client.events['calendar.familiekalender'][:]
            self.f.client.events['calendar.familiekalender']=[dict(e,location='Changed venue') for e in original] if change=='changed' else []
            with calendar_scope({'actor':'account','read':True,'write':True}):
                with self.assertRaisesRegex(ToolError,'changed, disappeared'):await self.runtime.review_answer(self.args,self.state)
            self.f.client.events['calendar.familiekalender']=original

    async def test_profile_answer_with_empty_focus_never_inherits_the_prior_appointment(self):
        handle=await self.selected_event();self.state.last_answer['focus_event_handles']=[handle]
        self.f.client.events['calendar.familiekalender']=[]
        self.args.update(answer="Mia's birthday is 21 August.",focus_event_handles=[])
        await self.runtime.review_answer(self.args,self.state)
        self.assertEqual(self.args['focus_event_handles'],[])

    async def test_finish_contract_cannot_omit_the_primary_presentation_choice(self):
        self.args.pop('presentation')
        with self.assertRaises(ToolError):await self.runtime.review_answer(self.args,self.state)

if __name__=='__main__':unittest.main()
