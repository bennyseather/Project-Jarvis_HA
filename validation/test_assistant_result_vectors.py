"""The final wire excludes contradictory dependency statuses, retaining proofs."""
from copy import deepcopy
import logging,unittest
from jarvis.assistant_protocol import ToolError,validate
from jarvis import assistant_outcomes as outcomes,assistant_result_vectors as vectors
from jarvis.assistant_runtime import AssistantCoordinator
from jarvis.providers.local_first_provider import LocalFirstReasoningProvider,LocalReasoningPolicy
from test_assistant_outcomes import session,goal,source,record,final,answered
from test_assistant_issues import HouseholdFixture


class ResultVectorTests(unittest.TestCase):
    def test_answered_source_cannot_simultaneously_be_an_unresolved_predecessor(self):
        state=session(goal('Read selected appointments'),goal('Calculate departure',
            evidence='operation_results',work='new_journey_timing',after=[1]))
        proof=source(state,'guide.md');record(state,proof,[1],tool='calendar_lookup')
        self.assertEqual(outcomes.possible_results(state),{1:['answered','needs_user'],2:['waiting']})
        self.assertEqual(vectors.valid_vectors(state),[['needs_user','waiting']])
        with self.assertRaisesRegex(ToolError,'unresolved input'):
            outcomes.validate_final(final(state,answered(1,proof['evidence_handle']),
                answered(2,status='waiting')),state)
        self.assertFalse(outcomes.progress(state)[1]['observed_work_ready'])

    def test_completed_timing_adds_a_real_answer_combination_without_removing_missing_input_choices(self):
        state=session(goal('Read selected appointments'),goal('Calculate departure',
            evidence='operation_results',work='new_journey_timing',after=[1]))
        first=source(state,'guide.md');record(state,first,[1],tool='calendar_lookup')
        calculation=state.evidence({'status':'ok','data':{'journey_coverage_complete':True}})
        record(state,calculation,[2],tool='event_journey')
        self.assertIn(['answered','answered'],vectors.valid_vectors(state))
        self.assertNotIn(['answered','waiting'],vectors.valid_vectors(state))
        self.assertIn(['needs_user','waiting'],vectors.valid_vectors(state))
        outcomes.validate_final(final(state,answered(1,first['evidence_handle']),
            answered(2,calculation['evidence_handle'])),state)
        # The projected status cannot let the calendar proof replace the
        # calculation; unchanged final validation still owns that decision.
        with self.assertRaises(ToolError):
            outcomes.validate_final(final(state,answered(1,first['evidence_handle']),
                answered(2,first['evidence_handle'])),state)

    def test_blocker_chain_and_independent_goal_retain_their_distinct_statuses(self):
        state=session(goal('Read inaccessible source'),goal('Use that source',after=[1]),
            goal('An independent conversation question',evidence='conversation'))
        record(state,{'status':'unavailable','error':{'code':'network_unavailable'}},[1])
        choices=vectors.valid_vectors(state)
        self.assertIn(['blocked','waiting','answered'],choices)
        self.assertIn(['blocked','waiting','needs_user'],choices)
        self.assertTrue(all(row[0]=='blocked' and row[1]=='waiting' for row in choices))

    def test_projection_and_expansion_preserve_exact_owned_proofs_and_all_outcomes(self):
        state=session(goal('Read the first source'),goal('Read another source'))
        first=source(state,'first.md');record(state,first,[1])
        second=source(state,'second.md');record(state,second,[2])
        schema={'type':'object','properties':{'outcome_results':outcomes.final_schema(state,
            [first['evidence_handle'],second['evidence_handle']])},'required':['outcome_results'],
            'additionalProperties':False}
        self.assertIs(vectors.project(schema,state),schema)
        state.turn['primary_focus_enabled']=True
        before=deepcopy(schema);wire=vectors.project(schema,state)
        arguments={'outcome_statuses':'AA','outcome_proofs':{
            'outcome_1':[first['evidence_handle']],'outcome_2':[second['evidence_handle']]}}
        validate(arguments,wire)
        self.assertEqual(vectors.expand(arguments,state),{'outcome_results':[
            answered(1,first['evidence_handle']),answered(2,second['evidence_handle'])]})
        self.assertEqual(schema,before)
        wrong=deepcopy(arguments);wrong['outcome_proofs']['outcome_2']=[first['evidence_handle']]
        with self.assertRaises(ToolError):validate(wrong,wire)

    def test_no_complete_vector_does_not_fabricate_a_result(self):
        state=session(goal('Unread source'))
        self.assertEqual(vectors.valid_vectors(state),[])
        self.assertFalse(outcomes.can_submit(state))


class ResultVectorTransportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.f=HouseholdFixture();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.f.a.provider=LocalFirstReasoningProvider(LocalReasoningPolicy(
            model='qwen3.5:9b-q4_K_M',context_tokens=16384,fallback_to_openai=False,
            assistant_profile='qwen9b_primary_v10'),logging.getLogger('fixture'))
        self.runtime=AssistantCoordinator(self.f.a);self.addAsyncCleanup(self.runtime.close)

    async def test_actual_native_finish_decode_preserves_primary_selections_and_rejects_stale_vector(self):
        _,state=self.runtime.state('vector-wire','phone')
        state.turn={'id':'vector-wire','text':'A fictional conversation question.',
            'primary_focus_enabled':True,'outcome_ledger_enabled':True}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Answer a conversation question',evidence='conversation')]},state)
        schema=self.runtime.tools.native_finish(state)['function']['parameters']
        self.assertNotIn('outcome_results',schema['properties'])
        arguments={'response_type':'answer','reply_language':'en-GB','answer':'Hello.',
            'outcome_statuses':'A','outcome_proofs':{'outcome_1':[]}}
        result=self.runtime.tools.decode_native_finish(arguments,state)
        self.assertEqual(result['answer'],'Hello.')
        self.assertEqual(state.turn['_submitted_outcomes']['outcome_results'],[answered(1)])
        # An old supported status combination cannot be submitted after the
        # actual source/work state changes; current schema is always rebuilt.
        state.turn['primary_outcomes'][0].update(evidence_need='operation_results',work_need='governed_operation')
        with self.assertRaises(ToolError):self.runtime.tools.decode_native_finish(arguments,state)

    async def test_six_supported_three_choice_outcomes_fit_the_actual_protected_final_envelope(self):
        _,state=self.runtime.state('vector-stress','phone')
        state.turn={'id':'vector-stress','text':'Six independent fictional source questions.',
            'primary_focus_enabled':True,'outcome_ledger_enabled':True}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Read independent source '+str(number)) for number in range(6)]},state)
        for number in range(1,7):
            record(state,source(state,'source-'+str(number)+'.md'),[number])
            record(state,{'status':'unavailable','error':{'code':'network_unavailable'}},
                [number],tool='household_read')
        definition=self.runtime.tools.native_finish(state)
        canonical=self.runtime.tools.native_finish(state,canonical=True)
        field=canonical['function']['parameters']['properties']['outcome_statuses']
        self.assertEqual(len(field['enum']),729)
        self.assertTrue(all(len(code)==6 for code in field['enum']))
        pairs=definition['function']['parameters']['properties']['response_type']['enum']
        self.assertNotIn('outcome_statuses',definition['function']['parameters']['properties'])
        self.assertEqual(len(pairs),793)
        self.assertEqual({pair.split(':')[1] for pair in pairs},set(field['enum']))
        self.assertTrue(all('U' not in pair.split(':')[1] or pair.split(':')[0]=='ask_user' for pair in pairs))
        size=self.f.a.provider.structured_request_bytes(messages=[
            {'role':'system','content':'A fictional source-bound assistant.'},
            {'role':'user','content':'Answer the six source questions.'}],tools=[definition],outcome_ids=list(range(1,7)))
        self.assertLess(size,self.f.a.provider.assistant_budget_bytes)
        self.assertLess(size,64000)
