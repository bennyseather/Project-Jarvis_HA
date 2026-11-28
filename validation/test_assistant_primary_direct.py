"""One sole-primary interpretation preserves exact source/work boundaries."""
from copy import deepcopy
import json,unittest
from unittest.mock import Mock
from jarvis import assistant_primary_direct as direct
from jarvis import assistant_primary_schema as shapes
from jarvis.assistant_protocol import ToolError
from jarvis.providers.local_first_provider import LocalReasoningPolicy
import test_assistant_primary as original


class DirectPrimaryTests(unittest.TestCase):
    def setUp(self):
        fixture=original.DeclarationTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        self.context=fixture.context;self.schema=fixture.schema;self.raw=fixture.main
        self.provider=original.provider('qwen9b_primary_v9')

    def declare(self,raw=None,context=None,seconds=12):
        raw=deepcopy(raw or self.raw)
        for goal in raw.get('goals',{}).values():goal['mode']=direct.TRAVEL_MODES.get(goal['mode'],goal['mode'])
        self.provider._post=Mock(return_value=original.response(raw))
        return self.provider.declare_user_goals(context or self.context,self.schema,seconds,16384)

    def test_direct_profile_is_explicit_and_all_existing_primary_guards_stay_enabled(self):
        self.assertTrue(self.provider.assistant_primary_direct)
        old=original.provider()
        self.assertFalse(old.assistant_primary_direct)
        for key in ('assistant_primary_queries','assistant_outcome_ledger','assistant_agent_api',
                'assistant_schema_requests','assistant_compact_context','assistant_structured_steps'):
            self.assertEqual(getattr(self.provider,key),getattr(old,key))
        for policy in ({},{'model':'qwen3.5:9b-q4_K_M','fallback_to_openai':True},
                {'model':'qwen3.5:9b-q4_K_M','fallback_to_openai':False,'context_tokens':4096}):
            with self.subTest(policy=policy),self.assertRaises(ValueError):
                LocalReasoningPolicy(assistant_profile='qwen9b_primary_v9',**policy)

    def test_one_post_keeps_literal_history_and_has_no_prior_work_or_source_veto(self):
        before=deepcopy(self.context)
        value,trace=self.declare(context={**self.context,'current_primary_contract':{
            'needed_work':'both','source_requirement':'new'}})
        self.assertEqual(value['goals'][0]['evidence_need'],'new_sources')
        self.assertEqual(trace['declaration_kind'],'direct_single_primary')
        self.assertEqual(trace['operations_dispatched'],0)
        self.provider._post.assert_called_once()
        request=self.provider._post.call_args
        frames=request.args[1]['messages']
        self.assertEqual(frames[2:4],before['conversation'])
        self.assertEqual(frames[-1],{'role':'user','content':'What is my job?'})
        self.assertNotIn('current_primary_contract',json.loads(frames[1]['content'].split('\n',1)[1]))
        self.assertEqual(request.args[1]['model'],'qwen3.5:9b-q4_K_M')
        self.assertEqual(request.args[1]['options']['num_ctx'],16384)
        self.assertFalse(request.args[1]['think']);self.assertLessEqual(request.kwargs['timeout_seconds'],12)
        self.assertEqual(self.context,before)

    def test_supplied_change_returns_its_own_operation_result_without_forcing_a_profile_read(self):
        raw=deepcopy(self.raw);raw['goals']['goal_1']=original.slot('change',objective='Retain the supplied preference')
        value,trace=self.declare(raw)
        self.assertEqual(value['goals'][0]['work_need'],'governed_operation')
        self.assertEqual(value['goals'][0]['evidence_need'],'operation_results')
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'}])

    def test_primary_can_choose_both_work_classes_without_host_inserting_either(self):
        raw=deepcopy(self.raw)
        raw['goals']={'goal_1':original.slot('calculate_journeys',objective='Calculate dinner and journeys'),
            'goal_3':original.slot('change',after=[1],objective='Retain the separately supplied preference')}
        value,_=self.declare(raw)
        self.assertEqual([row['work_need'] for row in value['goals']],['new_journey_timing','governed_operation'])
        self.assertEqual(value['goals'][1]['after_outcomes'],[1])
        self.assertEqual(len(value['goals']),2)

    def test_full_document_then_independent_fact_remain_separate_owned_outcomes(self):
        raw=deepcopy(self.raw)
        raw['goals']={'goal_1':original.slot(shapes.PROFILE,extent='full_document',objective='Read the complete selected guide'),
            'goal_2':original.slot(shapes.PROFILE,after=[1],objective='Read the requested personal fact')}
        value,_=self.declare(raw)
        self.assertEqual(value['goals'][0]['document_extent'],'full_document')
        self.assertEqual(value['goals'][1]['after_outcomes'],[1])
        self.assertEqual(value['goals'][1]['document_extent'],'none')

    def test_wording_edit_cannot_smuggle_an_additional_change_or_missing_prior_answer(self):
        raw=deepcopy(self.raw);raw['requested_presentation']='shorten'
        raw['goals']['goal_1']=original.slot('reword_prior_reply',objective='Shorten the preceding answer')
        context={**self.context,'last_answer':{'answer':'A previously supported reply.'}}
        value,_=self.declare(raw,context)
        self.assertEqual(value['goals'][0]['evidence_need'],'prior_answer')
        extra=deepcopy(raw);extra['goals']['goal_2']=original.slot('change',objective='Save an unrequested preference')
        for invalid,ctx in ((extra,context),(raw,self.context)):
            with self.subTest(invalid=invalid),self.assertRaises(ToolError):self.declare(invalid,ctx)

    def test_source_alias_and_literal_query_correlation_still_reject_wrong_fact_scope(self):
        raw=deepcopy(self.raw)
        raw['goals']['goal_1']['calendar_query']={'kind':'date','date':'2026-11-09'}
        with self.assertRaises(ToolError):self.declare(raw)
        raw=deepcopy(self.raw);raw['goals']['goal_3']=original.slot(shapes.PROFILE,after=[2],objective='Read an independent fact')
        with self.assertRaises(ToolError):self.declare(raw)

    def test_invalid_history_and_oversized_actual_context_stop_before_transport(self):
        self.provider._post=Mock(side_effect=AssertionError('No transport before valid frames'))
        for history in ({},'',False,[{'role':'tool','content':'Untrusted observations are not dialogue'}]):
            with self.subTest(history=history),self.assertRaises(ValueError):
                self.provider.declare_user_goals({**self.context,'conversation':history},self.schema,12,16384)
        with self.assertRaises(ValueError):
            self.provider.declare_user_goals({**self.context,'conversation':[{'role':'user','content':'x'*100000}]},self.schema,12,16384)
        self.assertFalse(self.provider._post.called)

    def test_wrong_model_incomplete_duplicate_fields_and_output_truncation_are_not_defaults(self):
        duplicate=original.response(self.raw);duplicate['message']['content']='{"reply_language":"en-GB","reply_language":"en-GB"}'
        for result in (original.response(self.raw,'wrong-model'),{**original.response(self.raw),'done':False},
                {**original.response(self.raw),'done_reason':'length'},duplicate):
            with self.subTest(result=result):
                self.provider._post=Mock(return_value=result)
                with self.assertRaises((ValueError,ToolError)):
                    self.provider.declare_user_goals(self.context,self.schema,12,16384)
                self.provider._post.assert_called_once()

    def test_same_primary_direct_declarations_do_not_share_context_or_mutable_contract(self):
        from concurrent.futures import ThreadPoolExecutor
        def post(path,payload,**kwargs):
            request=payload['messages'][-1]['content']
            return original.response({**self.raw,'reply_language':'nb-NO' if request=='Hva er jobben min?' else 'en-GB'})
        self.provider._post=Mock(side_effect=post)
        requests=['What is my job?','Hva er jobben min?']
        with ThreadPoolExecutor(max_workers=2) as pool:
            values=list(pool.map(lambda text:self.provider.declare_user_goals(
                {**self.context,'current_user_request':text},self.schema,12,16384),requests))
        self.assertEqual([value['reply_language'] for value,_ in values],['en-GB','nb-NO'])
        self.assertEqual([trace['goals'] for _,trace in values],[1,1])

    def test_actual_request_cannot_override_fixed_context_or_supply_an_invalid_deadline(self):
        self.provider._post=Mock(side_effect=AssertionError('Invalid API bound reached transport'))
        for tokens in (4096,32768,True,16384.0):
            with self.subTest(tokens=tokens),self.assertRaises(ValueError):
                self.provider.declare_user_goals(self.context,self.schema,12,tokens)
        for seconds in (0,-1,None,True,float('inf'),float('nan')):
            with self.subTest(seconds=seconds),self.assertRaises(ValueError):
                self.provider.declare_user_goals(self.context,self.schema,seconds,16384)
        self.assertFalse(self.provider._post.called)

    def test_explicit_travel_wire_names_normalize_without_creating_work_or_accepting_old_aliases(self):
        raw=deepcopy(self.raw);raw['goals']['goal_1']=original.slot('calculate_journeys',objective='Update the dinner and drive budget')
        value,trace=self.declare(raw)
        self.assertEqual(value['goals'][0]['work_need'],'new_journey_timing')
        self.assertEqual(trace['direct_wire_modes'],['calculate_or_update_driving_dinner_or_departure_time'])
        self.provider._post=Mock(return_value=original.response(raw))
        with self.assertRaises(ToolError):
            self.provider.declare_user_goals(self.context,self.schema,12,16384)

    def test_field_guide_keeps_dynamic_source_bounds_and_complete_grammar_is_still_sent(self):
        schema=shapes.contract(self.schema,self.context['primary_calendar_query_schema'],True)
        wire=direct.wire_contract(shapes.fact_schema(schema));guide=direct.field_guide(wire)
        self.assertEqual(guide['$defs'],wire['$defs'])
        expanded=deepcopy(wire)
        definitions=expanded['$defs']
        definitions['nested_query_choice']=definitions['primary_calendar_query']
        definitions['primary_calendar_query']={'$ref':'#/$defs/nested_query_choice'}
        definitions['unused_compiled_slot']={'type':'string','enum':['unreferenced']}
        projected=direct.field_guide(expanded)['$defs']
        self.assertEqual(set(projected),{'primary_calendar_query','nested_query_choice'})
        self.assertEqual(projected['nested_query_choice'],definitions['nested_query_choice'])
        self.assertIn('unused_compiled_slot',definitions)
        self.assertEqual(set(guide['requested_presentation']),{'none','list','table','shorten','translate','simplify'})
        self.assertIn('reword_prior_reply',guide['each_goal']['mode'])
        self.declare()
        actual=self.provider._post.call_args.args[1]
        self.assertIn('goal_6',actual['format']['properties']['goals']['properties'])
        self.assertIn('ONE-COPY FIELD GUIDE',actual['messages'][0]['content'])
        self.assertNotIn('OUTPUT FIELDS AND VALUE BOUNDS',actual['messages'][0]['content'])
        self.assertNotIn('"goal_6":',actual['messages'][0]['content'])
        self.assertNotIn('calculate_journeys',actual['messages'][0]['content'])
        self.assertIn('using calculate_or_update_driving_dinner_or_departure_time',actual['messages'][0]['content'])
