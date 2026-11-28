"""Actual answer/edit lifecycle, keeping historical provenance separate from current facts."""
from copy import deepcopy
from datetime import datetime,timezone
import logging,unittest
from unittest.mock import Mock,AsyncMock
from jarvis.assistant_runtime import AssistantCoordinator
from jarvis.assistant_protocol import ToolError
from jarvis import assistant_outcomes as outcomes
from jarvis.calendar_context import calendar_scope
from jarvis.providers.local_first_provider import LocalFirstReasoningProvider,LocalReasoningPolicy
from test_assistant_outcomes import goal,answered
import test_assistant_issues as fixtures


class AnswerProvenanceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.f=fixtures.HouseholdFixture();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.f.a.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
        self.p=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
            context_tokens=16384,fallback_to_openai=False,assistant_profile='qwen9b_outcomes_v7'),logging.getLogger('answer-provenance'))
        self.f.a.provider=self.p;self.p.extract_completion_claims=Mock(return_value=[])
        self.runtime=AssistantCoordinator(self.f.a);self.addAsyncCleanup(self.runtime.close)
        self.f.client.events['calendar.familiekalender']=[{'uid':'provenance-test','summary':'Fellesøving Korps',
            'start':'2026-11-09T17:30:00+01:00','end':'2026-11-09T19:30:00+01:00','description':'','location':''}]
        self.f.client.call_service_response=AsyncMock(wraps=self.f.client.call_service_response)
        self.turn=0

    def prepare(self,*goals,presentation='none'):
        _,state=self.runtime.state('provenance-test','phone');self.turn+=1
        state.turn={'id':str(self.turn),'text':'An authored read or wording edit.','duration_mentions':[]}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':presentation,'goals':list(goals)},state)
        return state

    async def changed_answer(self):
        state=self.prepare(goal('Read Mia next Monday'))
        selector={'kind':'weekday','weekday':'Monday','occurrence':'next','member_ids':['mia']}
        value=await self.runtime.tools.execute('calendar_lookup',{'selector':selector},state)
        outcomes.record_call('calendar_lookup',{'selector':selector},value,[1],state,source_read=True,effect='read')
        args={'response_type':'answer','reply_language':'en-GB','answer':"Mia's band rehearsal starts at 17:30.",
            'outcome_results':[answered(1,value['evidence_handle'])]}
        await self.runtime.review_answer(args,state);self.runtime.finish(args,state)
        cap=state.last_answer['answer_handle'];snapshot=deepcopy(state.get(cap,'answer'))
        self.assertFalse(snapshot['event_handles'])
        event=self.f.client.events['calendar.familiekalender'][0]
        event['start']='2026-11-09T18:30:00+01:00';event['end']='2026-11-09T20:30:00+01:00'
        state=self.prepare(goal('Simplify the delivered answer',evidence='prior_answer'),presentation='simplify')
        stale={'response_type':'simplify','reply_language':'en-GB','answer':"Mia's rehearsal starts at 17:30.",
            'outcome_results':[answered(1,cap)]}
        with self.assertRaisesRegex(ToolError,'chosen source changed'):
            await self.runtime.review_answer(deepcopy(stale),state)
        fresh=state.turn['source_context'][-1]['evidence_handle']
        self.assertNotEqual(value['evidence_handle'],fresh)
        return state,cap,snapshot,value['evidence_handle'],fresh

    async def test_explicit_same_reader_refresh_allows_corrected_prose_and_retains_snapshot(self):
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            state,cap,snapshot,old,fresh=await self.changed_answer()
            args={'response_type':'simplify','reply_language':'en-GB','answer':"Mia's rehearsal starts at 18:30.",
                'outcome_results':[answered(1,cap,fresh)]}
            await self.runtime.review_answer(args,state)
            self.assertEqual(args['evidence_handles'],[fresh]);self.assertEqual(state.get(cap,'answer'),snapshot)
            self.assertIn(old,snapshot['evidence_handles']);self.runtime.finish(args,state)
            self.assertEqual(state.last_answer['evidence_handles'],[fresh])

    async def test_explicit_fresh_proof_does_not_support_old_clock(self):
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            state,cap,snapshot,old,fresh=await self.changed_answer()
            with self.assertRaises(ToolError):
                await self.runtime.review_answer({'response_type':'simplify','reply_language':'en-GB',
                    'answer':"Mia's rehearsal starts at 17:30.",'outcome_results':[answered(1,cap,fresh)]},state)
            self.assertEqual(state.get(cap,'answer'),snapshot)

    async def test_explicit_old_proof_remains_rejected(self):
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            state,cap,snapshot,old,fresh=await self.changed_answer()
            with self.assertRaises(ToolError):
                await self.runtime.review_answer({'response_type':'simplify','reply_language':'en-GB',
                    'answer':"Mia's rehearsal starts at 18:30.",'outcome_results':[answered(1,cap,old,fresh)]},state)
            self.assertEqual(state.get(cap,'answer'),snapshot)

    async def test_unrelated_reader_and_different_window_cannot_replace_proof(self):
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            state,cap,snapshot,old,fresh=await self.changed_answer()
            profile=await self.runtime.tools.execute('household_read',{'topics':['all'],'member_ids':['mia']},state)
            other=await self.runtime.tools.execute('calendar_lookup',{'selector':{'kind':'date',
                'date':'2026-11-10','member_ids':['mia']}},state)
            for replacement in (profile['evidence_handle'],other['evidence_handle']):
                with self.subTest(replacement=replacement),self.assertRaisesRegex(ToolError,'chosen source changed'):
                    await self.runtime.review_answer({'response_type':'simplify','reply_language':'en-GB',
                        'answer':"Mia's rehearsal starts at 18:30.",'outcome_results':[answered(1,cap,replacement)]},state)
            self.assertEqual(state.get(cap,'answer'),snapshot)

    async def test_multiple_fresh_versions_are_not_chosen_by_host(self):
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            state,cap,snapshot,old,fresh=await self.changed_answer()
            event=self.f.client.events['calendar.familiekalender'][0]
            event['start']='2026-11-09T19:30:00+01:00';event['end']='2026-11-09T21:30:00+01:00'
            descriptor=state.evidence_reads[old]
            newer=await self.runtime.tools.execute(descriptor['tool'],descriptor['arguments'],state,update_plan=False)
            with self.assertRaisesRegex(ToolError,'chosen source changed'):
                await self.runtime.review_answer({'response_type':'simplify','reply_language':'en-GB',
                    'answer':"Mia's rehearsal starts at 19:30.",
                    'outcome_results':[answered(1,cap,fresh,newer['evidence_handle'])]},state)
            self.assertEqual(state.get(cap,'answer'),snapshot)

    async def test_other_outcome_refresh_cannot_implicitly_change_this_edit(self):
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            state,cap,snapshot,old,fresh=await self.changed_answer()
            outcomes.accept({'reply_language':'en-GB','requested_presentation':'simplify','goals':[
                goal('Edit prior answer',evidence='prior_answer'),goal('Read current calendar')]},state)
            value={**state.get(fresh,'evidence'),'evidence_handle':fresh};descriptor=state.evidence_reads[fresh]
            outcomes.record_call(descriptor['tool'],descriptor['arguments'],value,[2],state,source_read=True,effect='read')
            with self.assertRaisesRegex(ToolError,'chosen source changed'):
                await self.runtime.review_answer({'response_type':'simplify','reply_language':'en-GB',
                    'answer':"Mia's rehearsal starts at 18:30.",
                    'outcome_results':[answered(1,cap),answered(2,fresh)]},state)
            self.assertEqual(state.get(cap,'answer'),snapshot)
