"""Original native review, source repair and freshness on authored fixtures."""
import asyncio
from copy import deepcopy
from datetime import datetime,timezone
import json
import logging
import unittest
from unittest.mock import Mock,patch
from test_assistant_issues import HouseholdFixture
from assistant_migration_fixtures import configure,isolate_sources
from jarvis.assistant_runtime import AssistantCoordinator
from jarvis.assistant_protocol import ToolError
from jarvis.calendar_context import calendar_scope
from jarvis.providers.local_first_provider import LocalFirstReasoningProvider,LocalReasoningPolicy
from jarvis.assistant_source_composition import ACTIVE_SOURCE_BUDGET
from jarvis.assistant_reply_wire import to_wire
from jarvis import assistant_source_bridge as source_bridge

def fixture(provider):
    f=HouseholdFixture();f.setUp();a=f.a
    a.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
    a.provider=provider;f.c.local_reasoning_provider=provider;a.policy.data['conversation_mode']='qwen_assistant'
    activity=f.p._data['activity_profiles'][0];activity['title']='Fellesøving Korps'
    event=f.client.events['calendar.familiekalender'][0]
    event.update(summary='Fellesøving Korps',start='2026-11-09T17:30:00+01:00',end='2026-11-09T19:30:00+01:00')
    today=deepcopy(event);today.update(start='2026-11-02T17:30:00+01:00',end='2026-11-02T19:30:00+01:00')
    tomorrow=deepcopy(event);tomorrow.update(summary='Kulturskolen Øving Mia',start='2026-11-03T14:15:00+01:00',end='2026-11-03T15:00:00+01:00')
    f.client.events['calendar.familiekalender']=[event,today,tomorrow]
    for member in f.p._data['members']:
        if member['id']=='mia':member['facts']=[{'key':'birthday','value':'21 August','source':'Fictional fixture','recorded_on':'2026-11-02','visibility':'household','status':'confirmed'}]
        if member['id']=='benny':member['facts']=[{'key':'job','value':'Ocean survey coordinator','source':'Fictional fixture','recorded_on':'2026-11-02','visibility':'household','status':'confirmed'}]
        if member['id']=='linda':member['facts']=[{'key':'usual_work','value':'Leaves for work around08:00, finishes around16:00; attendance unknown','source':'Fictional fixture','recorded_on':'2026-11-02','visibility':'household','status':'confirmed'}]
    return f

scope={"fixture":fixture}

current={};requests=[];callbacks=[]
native_good='Mia should bring her instrument and sheet music to band rehearsal.'
native_simple='She should bring her instrument and sheet music.'
dated_absence='I did not find swimming in the calendars I checked for 9 November.'
native_bad_venue='Mia should bring her instrument and sheet music. Her band rehearsal is scheduled at Elm School.'
native_bad_weekday='Mia has band rehearsal on Tuesday 9 November at 17:30.'
native_bad_notes='Mia should wear tights with her hair tied up and bring a water bottle to gymnastics.'
notes_good=('For gymnastics, arrive wearing a leotard or close-fitting clothes, with hair tied up, '
    'bring water, and stay off the apparatus until training starts.')
real_review=AssistantCoordinator._review_answer_sources


async def review_probe(self,args,state):
    try:return await real_review(self,args,state)
    except ToolError as error:
        if ACTIVE_SOURCE_BUDGET.get() is None:
            if current['mode']=='native_error_needs_user':error.needs_user=True
            if current['mode']=='native_error_missing':error.missing=['duration']
            if current['mode']=='native_error_effect':state.effects['synthetic_no_action']=True
        raise


def fake_post(self,path,payload,**kwargs):
    assert path=='/api/chat'
    runtime=current['runtime'];_,state=runtime.state(current['key'],'phone')
    shape=payload['format']
    if 'oneOf' in shape:shape=shape['oneOf'][0]
    props=shape['properties'];budget=ACTIVE_SOURCE_BUDGET.get()
    if budget is not None:assert kwargs['timeout_seconds']<=budget.budget.remaining()+.1
    if 'calls' in props:
        if current.get('edit'):
            proof=runtime.tools.previous_answer_reference(state)
            args={'response_type':'simplify','reply_language':'en-GB','answer':native_simple,
                'outcome_statuses':'A','outcome_proofs':{'outcome_1':[proof]}}
            call={'tool':'reply_with_sources','arguments':args}
        else:
            proofs=[handle for handle in state.turn.get('evidence_handles',[])
                if isinstance(state.get(handle,'evidence').get('data'),dict)
                and isinstance(state.get(handle,'evidence')['data'].get('events'),list)]
            household_proofs = []
            if current['mode'] == 'repair_mixed_venue':
                household_proofs = [handle for handle in state.turn.get('evidence_handles', [])
                                    if state.evidence_reads.get(handle, {}).get('tool') == 'household_read']
            if current['mode'] == 'repair_mixed_venue' and not household_proofs:
                call = {'tool': 'household_read', 'arguments': {'topics': ['activities'], 'member_ids': ['mia']},
                        'outcome_ids': [1]}
            elif not proofs:
                call={'tool':'calendar_lookup','arguments':{'query_reference':next(iter(state.turn['primary_queries']))},'outcome_ids':[1]}
            else:
                proofs.extend(household_proofs)
                body=native_good if current['mode'] in ('accepted','accepted_then_simplify','retained_source_change','change_during_native_review',
                    'dated_authoring','dated_authoring_timeout','dated_authoring_wrapper','dated_authoring_calendar_comparison') else (
                    native_bad_notes if current['fixture']=='E12' else native_bad_venue)
                if current['mode']=='dated_authoring_calendar_comparison':
                    body='The calendar I checked for 9 November lists band rehearsal at 17:30.'
                if current['mode']=='repair_weekday':
                    body=native_bad_weekday
                current['selected_native_body'] = body
                args={'response_type':'answer','reply_language':'en-GB','answer':body,
                    'outcome_statuses':'A','outcome_proofs':{'outcome_1':proofs}}
                call={'tool':'reply_with_sources','arguments':args}
                if current['mode']=='source_changed_before_native_review':
                    for event in current['fixture_object'].client.events['calendar.familiekalender']:
                        event['location']='Changed fixture venue'
        if call['tool']=='reply_with_sources':
            definition=runtime.tools.native_finish(state)['function']['parameters']
            call['arguments']=to_wire(call['arguments'],definition)
        body={'calls':[call]};stage='native_transport'
    elif ('answer' in props or 'earlier_listing' in props) and budget is None:
        data = json.loads(payload['messages'][1]['content'])
        comparison_mode = current['mode'] == 'dated_authoring_calendar_comparison'
        assert set(props) == ({'earlier_listing','current_listing'} if comparison_mode else {'answer'})
        assert 'selected_calendar_read' in data
        selected, = data['selected_result']['references']
        assert data['selected_result']['status'] == 'answered'
        assert data['selected_reply_language'] == 'en-GB'
        assert 'primary_unverified_native_draft_reference' not in data['selected_calendar_read']
        assert data['selected_calendar_read'] == state.get(selected, 'evidence')
        assert data['calendar_scope_and_conditions']['reference'] == selected
        assert payload['messages'][-1]['content'] == current['literal_request']
        assert 0 < kwargs['timeout_seconds'] <= 10
        stage = 'dated_author'
        if current['mode'] == 'dated_authoring_calendar_comparison':
            comparison = data['calendar_scope_and_conditions']['listing_comparison']
            assert comparison['previous_listings_not_returned_now'] == [{'title': 'Earlier fixture rehearsal'}]
            assert comparison['new_listings_returned_now'] == [{
                key: current['replacement'][key] for key in ('title', 'start', 'end')
            }]
            assert 'recent_conversation_reference' not in data
            assert 'primary_unverified_native_draft_reference' not in data
            assert 'trusted_now' not in data
            assert 'first_included_date' in comparison
            assert 'Query interval boundaries describe coverage.' in payload['messages'][0]['content']
            assert state.get(current['prior_proof'], 'evidence')['data']['events'] == [current['previous']]
        else:
            assert 'Query interval boundaries describe coverage.' not in payload['messages'][0]['content']
            assert data['primary_unverified_native_draft_reference'] == (
                source_bridge.UNVERIFIED_DRAFT_PREFIX + current['selected_native_body'])
        if current['mode'] == 'dated_authoring_timeout':
            requests.append({'stage': stage, 'scoped': False, 'request_bytes': 0})
            raise TimeoutError('Fictional calendar authoring deadline')
        answer = dated_absence if current['mode'] == 'dated_authoring' else current['selected_native_body']
        if current['mode'] == 'dated_authoring_wrapper':
            answer = data['primary_unverified_native_draft_reference']
        if current['mode'] == 'dated_authoring_calendar_comparison':
            body = {
                'earlier_listing': 'The calendar for 9 November previously listed Earlier fixture rehearsal.',
                'current_listing': 'It no longer lists that rehearsal and now lists band rehearsal at 17:30.',
            }
            current['comparison_answer'] = ' '.join(body.values())
        else:
            body = {'answer': answer}
    elif 'selected_fact_ids' in props:
        choices=props['selected_fact_ids']['items']['enum']
        assert all(value.startswith('f') and len(value)<=3 for value in choices)
        if current['mode'] == 'repair_mixed_venue':
            data = json.loads(payload['messages'][-1]['content'])
            support, = [fact for fact in data['closed_source_fact_catalogue']['facts']
                        if fact['kind'] == 'supporting_read_record']
            assert support['scope']['actual_read_tool'] == 'household_read'
            assert support['values']['data']['confirmed_activity_profiles']
            assert any(fact['kind'] == 'calendar_read_scope' for fact in data['closed_source_fact_catalogue']['facts'])
        if current['mode']=='repair_notes':
            selection=json.loads(payload['messages'][-1]['content'])
            assert selection['actual_source_guard_feedback']['organiser_preparation_issues']==['clothing_alternative','apparatus_use_timing']
            assert native_bad_notes not in json.dumps(selection)
        body={'selected_fact_ids':choices,
            'question_endpoint':'venue' if current['mode']=='repair_weekday' else 'preparation',
            'saved_venue_names':'qualify_as_usual' if current['mode']=='repair_weekday' else 'omit'};stage='dense_selector'
        if current['mode']=='change_during_selector':state.context_revision+=1
        if current['mode']=='source_changed_during_selector':
            proof=state.turn['evidence_handles'][-1]
            state.get(proof,'evidence')['data']['events'][0]['title']+=' changed snapshot'
    elif 'source_revision' in props:
        raise AssertionError('No redundant source-basis request is allowed')
    elif 'claims' in props:
        if current['mode']=='change_during_native_review' and budget is None:state.context_revision+=1
        body={'claims':[]};stage='original_classifier'
    elif 'answer' in props:
        data=json.loads(payload['messages'][-1]['content'])
        feedback=data['actual_rejected_native_draft_data']['actual_source_guard_feedback']
        if current['mode']=='repair_weekday':
            assert feedback['code']=='answer_date_mismatch'
            assert 'weekday and date' in feedback['repair']
            assert native_bad_weekday not in json.dumps(data['selected_source_fact_bundles'])
            assert data['actual_unverified_native_draft_reference'] == source_bridge.UNVERIFIED_DRAFT_PREFIX + native_bad_weekday
        else:
            assert feedback['code']=='answer_not_grounded'
        if current['mode'] == 'repair_notes':
            assert feedback.get('organiser_preparation_issues') == ['clothing_alternative', 'apparatus_use_timing']
            assert native_bad_notes not in json.dumps(data['selected_source_fact_bundles'])
            assert data['actual_unverified_native_draft_reference'] is None
            assert native_bad_notes not in json.dumps(data)
        if current['mode'] in ('repair_venue', 'repair_mixed_venue'):
            assert 'saved usual venue' in feedback['repair']
            assert native_bad_venue not in json.dumps(data['selected_source_fact_bundles'])
            assert data['actual_unverified_native_draft_reference'] is None
            assert native_bad_venue not in json.dumps(data)
        if current['mode'] == 'repair_mixed_venue':
            support, = [fact for fact in data['selected_source_fact_bundles']
                        if fact['kind'] == 'supporting_read_record']
            assert support['scope']['actual_read_tool'] == 'household_read'
        count=sum(row['stage']=='source_writer' for row in requests[current['request_start']:])
        answer=notes_good if current['fixture']=='E12' else native_good
        if current['mode']=='repair_weekday':
            answer=('On 9 November at 17:30, Mia should bring her instrument and sheet music to band rehearsal. '
                'Her usual venue is Elm School; this occurrence location is not confirmed in the calendar.')
        if current['mode'] in ('composer_retry','composer_second_reject') and (count==0 or current['mode']=='composer_second_reject'):
            answer=native_bad_notes
        body={'answer':answer};stage='source_writer'
    else:raise AssertionError('Unexpected fake-model stage')
    requests.append({'stage':stage,'scoped':budget is not None,
        'request_bytes':len(json.dumps([payload['messages'],payload['format']],ensure_ascii=False).encode())})
    return {'model':self.policy.model,'done':True,'done_reason':'stop','prompt_eval_count':1000,'eval_count':100,
        'message':{'role':'assistant','content':json.dumps(body)}}




async def one(mode,fixture='E01'):
    current.clear();current.update(mode=mode,fixture=fixture,key='v5-'+mode,request_start=len(requests))
    if mode == 'dated_authoring_calendar_comparison':
        current['literal_request'] = 'What changed in those plans?'
    elif mode == 'repair_weekday':
        current['literal_request'] = 'When and where is Mia’s rehearsal on 9 November, and what should she bring?'
    else:
        current['literal_request'] = ('Is swimming on 9 November?' if mode.startswith('dated_authoring')
                                      else 'What should Mia bring?')
    provider=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',context_tokens=16384,
        fallback_to_openai=False,assistant_profile='qwen9b_primary_v10'),logging.getLogger('v5-native-bridge'))
    f=scope['fixture'](provider);isolate_sources(f);configure(f,fixture)
    provider.organiser_summary=Mock(return_value=notes_good)
    selector={'kind':'weekday','weekday':'Thursday' if fixture=='E12' else 'Monday',
        'occurrence':'this_week' if fixture=='E12' else 'next','member_ids':['mia']}
    provider.declare_user_goals=Mock(return_value=({'reply_language':'en-GB','requested_presentation':'none',
        'goals':[{'objective':'Check the fictional event preparation.','evidence_need':'new_sources',
            'work_need':'none','document_extent':'none','after_outcomes':[]}]},
        {'primary_calendar_query_definitions':[selector],'primary_required_input_families':[['dated_calendar_content']],'primary_governed_choices':[None]}))
    runtime=AssistantCoordinator(f.a);current.update(runtime=runtime,fixture_object=f)
    callback_start=len(callbacks)
    async def unused():raise AssertionError('Legacy router used')
    try:
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            if mode == 'dated_authoring_calendar_comparison':
                from jarvis.assistant_primary_focus import PRIOR_CALENDAR_WINDOW
                _, state = runtime.state(current['key'], 'phone')
                state.turn = {'id': 'previous-read', 'text': 'What was listed for Monday?'}
                observed = await runtime.tools.execute('calendar_lookup', {'selector': selector}, state)
                replacement, = observed['data']['events']
                former = {**replacement, 'key': 'earlier-listing', 'title': 'Earlier fixture rehearsal',
                          'start': '2026-11-09T15:00:00+01:00', 'end': '2026-11-09T16:00:00+01:00'}
                previous = {**observed, 'data': {**observed['data'], 'events': [former]}}
                previous.pop('evidence_handle', None)
                old = state.evidence(previous)['evidence_handle']
                state.evidence_reads[old] = {'tool': 'calendar_search'}
                state.last_answer = {'evidence_handles': [old], 'answer': 'Earlier fixture rehearsal at 15:00.'}
                state.messages = [{'role': 'user', 'content': 'What was listed for Monday?'},
                                  {'role': 'assistant', 'content': state.last_answer['answer']}]
                current.update(previous=former, prior_proof=old, replacement=replacement)
                metadata = provider.declare_user_goals.return_value[1]
                metadata['primary_reply_work_contract'] = {'source_requirement': PRIOR_CALENDAR_WINDOW}
            out=await runtime.process(unused(),current['literal_request'],current['key'],'phone')
            if out.get('assistant_work_id'):out=await next(iter(runtime.active.values()))[0]
            _,state=runtime.state(current['key'],'phone')
        rows=requests[current['request_start']:];written=sum(row['stage']=='source_writer' for row in rows)
        if mode in ('accepted','accepted_then_simplify','retained_source_change'):
            assert out['status']=='success' and out['message']==native_good,out
            assert not state.turn.get('scoped_source_composition_attempted')
            assert written==0 and callbacks[-1]['native_draft_accepted'] is True
        elif mode.startswith('dated_authoring'):
            assert out['status'] == 'success', out
            expected_answer = (dated_absence if mode == 'dated_authoring' else
                current['comparison_answer'] if mode == 'dated_authoring_calendar_comparison' else native_good)
            assert out['message'] == expected_answer
            assert state.turn.get('scoped_dated_authoring_attempted')
            assert state.last_answer['evidence_handles'] == [state.turn['evidence_handles'][-1]]
            assert not state.effects and not state.turn.get('receipt_handles')
            assert [row['stage'] for row in rows] == [
                'native_transport', 'native_transport', 'dated_author', 'original_classifier']
            trace = next(row for row in state.last_trace if 'scoped_dated_authoring' in row)
            expected = ('native_draft_retained' if mode in ('dated_authoring_timeout','dated_authoring_wrapper')
                        else 'original_review_pending')
            assert trace['scoped_dated_authoring'] == expected
        elif mode in ('repair_venue','repair_weekday','repair_notes','composer_retry','repair_mixed_venue'):
            assert out['status']=='success',out
            if mode == 'repair_mixed_venue':
                final_reads = [state.evidence_reads[handle]['tool'] for handle in state.last_answer['evidence_handles']]
                assert sorted(final_reads) == ['calendar_search', 'household_read']
            assert written==(2 if mode=='composer_retry' else 1)
            assert callbacks[-1]['native_draft_reviewed'] and not callbacks[-1]['native_draft_accepted']
            expected='answer_date_mismatch' if mode=='repair_weekday' else 'answer_not_grounded'
            assert callbacks[-1]['native_review_error']==expected
        else:
            assert out['status']=='unavailable',(mode,out)
            if mode in ('source_changed_before_native_review','change_during_native_review',
                    'native_error_needs_user','native_error_missing','native_error_effect'):
                assert not any(row['stage']=='dense_selector' for row in rows)
        if mode in ('accepted_then_simplify','retained_source_change'):
            if mode=='retained_source_change':
                f.client.events['calendar.familiekalender'][0]['summary']+=' changed upstream'
            current['edit']=True
            provider.declare_user_goals=Mock(return_value=({'reply_language':'en-GB','requested_presentation':'simplify',
                'goals':[{'objective':'Explain the previous reply more simply.','evidence_need':'prior_answer',
                    'work_need':'none','document_extent':'none','after_outcomes':[]}]},
                {'primary_calendar_query_definitions':[{'kind':'none'}],'primary_required_input_families':[[]],'primary_governed_choices':[None]}))
            old_count=len(requests)
            with calendar_scope({'actor':'fixture','read':True,'write':False}):
                out=await runtime.process(unused(),'Explain that more simply',current['key'],'phone')
                if out.get('assistant_work_id'):out=await next(iter(runtime.active.values()))[0]
            if mode=='retained_source_change':
                assert out['status']=='unavailable',(mode,out)
                assert any('source_changed' in str(row) for row in out.get('assistant_trace',[])),out
            else:
                assert out['status']=='success' and out['message']==native_simple,out
            assert not any(row['stage'] in ('source_writer','dense_selector','source_decisions') for row in requests[old_count:])
        return {'mode':mode,'fixture':fixture,'status':out['status'],'source_writers':written,
            'callbacks':len(callbacks)-callback_start,'actual_model_calls':0,'production_writes':0,
            'max_request_bytes':max(row['request_bytes'] for row in requests[current['request_start']:])}
    finally:
        await runtime.close();f.doCleanups()


async def main():
    rows=[]
    for mode in ('accepted','accepted_then_simplify','retained_source_change','repair_venue','repair_weekday',
            'change_during_native_review','change_during_selector','source_changed_during_selector',
            'native_error_needs_user','native_error_missing','native_error_effect'):
        rows.append(await one(mode))
    for mode in ('repair_notes','composer_retry','composer_second_reject'):
        rows.append(await one(mode,'E12'))
    return rows


_real_compose=source_bridge.compose_review
async def authored_compose(coordinator,original,args,state):
    return await _real_compose(coordinator,original,args,state,callback=lambda row:callbacks.append(deepcopy(row)))

class TestNativeSourceBridge(unittest.IsolatedAsyncioTestCase):
    async def test_native_accept_repair_rejection_and_retained_source_freshness(self):
        with patch.object(LocalFirstReasoningProvider,'_post_unchecked',new=fake_post), \
                patch.object(AssistantCoordinator,'_review_answer_sources',new=review_probe), \
                patch.object(source_bridge,'compose_review',new=authored_compose):
            rows=await main()
        self.assertEqual(len(rows),14)
        self.assertTrue(all(row['actual_model_calls']==0 and row['production_writes']==0 for row in rows))
        self.assertFalse(any(row['stage']=='source_decisions' for row in requests))

    async def test_single_calendar_authoring_preserves_proof_and_original_verifier(self):
        with patch.object(LocalFirstReasoningProvider, '_post_unchecked', new=fake_post):
            for mode in ('dated_authoring', 'dated_authoring_timeout', 'dated_authoring_wrapper', 'dated_authoring_calendar_comparison'):
                with self.subTest(mode=mode):
                    result = await one(mode)
                    self.assertEqual(result['production_writes'], 0)

    async def test_multiple_dated_listings_use_the_same_writer_and_keep_its_proof_and_timeout_guards(self):
        def two_listings(provider):
            f=fixture(provider)
            extra=deepcopy(f.client.events['calendar.familiekalender'][0])
            extra.update(uid='second-checked-fixture',summary='Mia second checked listing',
                start='2026-11-09T20:00:00+01:00',end='2026-11-09T21:00:00+01:00',location='')
            f.client.events['calendar.familiekalender'].append(extra)
            return f
        seen=[]
        def observe_writer(self,path,payload,**kwargs):
            if 'answer' in payload['format'].get('properties',{}) and ACTIVE_SOURCE_BUDGET.get() is None:
                packet=json.loads(payload['messages'][1]['content'])['selected_calendar_read']
                seen.append(len(packet['data']['events']))
                self_test.assertEqual(len(packet['data']['events']),2)
            return fake_post(self,path,payload,**kwargs)
        self_test=self
        with patch.dict(scope,{'fixture':two_listings}),patch.object(
                LocalFirstReasoningProvider,'_post_unchecked',new=observe_writer):
            for mode in ('dated_authoring','dated_authoring_timeout'):
                with self.subTest(mode=mode):
                    result=await one(mode)
                    self.assertEqual(result['production_writes'],0)
        self.assertEqual(seen,[2,2])

    async def test_rejected_calendar_reply_keeps_the_selected_current_household_read(self):
        with (
            patch.object(LocalFirstReasoningProvider, '_post_unchecked', new=fake_post),
            patch.object(AssistantCoordinator, '_review_answer_sources', new=review_probe),
            patch.object(source_bridge, 'compose_review', new=authored_compose),
        ):
            result = await one('repair_mixed_venue')
        self.assertEqual(result['source_writers'], 1)
        self.assertEqual(result['production_writes'], 0)




class CalculationSourceWriterTests(unittest.IsolatedAsyncioTestCase):
    def prepared(self):
        from types import SimpleNamespace
        from test_assistant_outcomes import session,goal,record,answered
        state=session(goal('Continue the checked meal calculation',evidence='operation_results',work='new_journey_timing'))
        state.turn.update(key='owned-calculation',source='phone',primary_focus_enabled=True)
        packet=state.evidence({'status':'ok','data':{'journey_coverage_complete':True,'remaining_minutes':4,
            'calculation_snapshot':{'meal':{'duration_minutes':45},'journeys':{'from_home':{
                'venue_basis':'usual_activity','route_qualification':'Planning estimate'}},
                'practical_feasibility':'not_established_without_parking_preparation_and_delays'}}})
        proof=packet['evidence_handle'];record(state,packet,[1],tool='update_meal_plan',effect='calculation',read=False)
        state.evidence_reads[proof]={'tool':'update_meal_plan','arguments':{},'immutable':True}
        state.turn.setdefault('evidence_handles',[])
        if proof not in state.turn['evidence_handles']:state.turn['evidence_handles'].append(proof)
        policy=LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',context_tokens=16384,
            fallback_to_openai=False,assistant_profile='qwen9b_primary_v10')
        tools=SimpleNamespace(sources=SimpleNamespace(require_household=Mock()),
            calculation_writing_requirements=Mock(return_value=['The result leaves about 4 minutes before parking and delays, assuming the usual venue.']))
        async def inference(method,**kwargs):return method(**kwargs)
        coordinator=SimpleNamespace(provider=SimpleNamespace(policy=policy),tools=tools,
            binding=lambda key,source:state.binding,knowledge_generation=0,inference=inference)
        decoded={'clarification':False,'pending_review_handles':[],'evidence_handles':[proof]}
        outcomes={'outcome_results':[answered(1,proof)]}
        arguments={'response_type':'answer','answer':'Native draft missing a condition.'}
        return state,coordinator,decoded,outcomes,arguments,proof

    async def test_late_calculation_repair_leaves_time_for_the_original_review(self):
        import time
        state, coordinator, decoded, outcomes, arguments, _ = self.prepared()
        native = arguments['answer']
        reviewed = []

        async def review(proposed, session):
            reviewed.append(proposed['answer'])
            if proposed['answer'] == native:
                raise ToolError('answer_not_grounded', 'Missing calculation qualification.')

        def infer(provider, frames, shape, **options):
            self.assertGreater(options['seconds'], 1)
            self.assertLessEqual(options['seconds'], 6)
            return {'answer': 'Allow four minutes for parking.'}, {}, 100

        token = source_bridge.ACTIVE_TURN_DEADLINE.set(time.monotonic() + 11)
        try:
            with patch.object(source_bridge, 'decode_source_reply', return_value=(decoded, outcomes, 'en-GB')), \
                    patch('jarvis.assistant_primary.invoke', side_effect=infer) as call:
                await source_bridge.review_native_calculation(coordinator, review, arguments, state)
        finally:
            source_bridge.ACTIVE_TURN_DEADLINE.reset(token)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(reviewed, [native, arguments['answer']])
        self.assertNotEqual(native, arguments['answer'])

    async def test_selected_calculation_uses_exact_proof_and_still_runs_original_rejection(self):
        from unittest.mock import AsyncMock
        import time
        state,coordinator,decoded,outcomes,arguments,proof=self.prepared()
        before=deepcopy(state.get(proof,'evidence'));goals=deepcopy(state.turn['primary_outcomes'])
        body='That leaves about 4 minutes for parking and delays, assuming the usual venue.'
        def infer(provider,frames,shape,**kwargs):
            facts=json.loads(frames[1]['content'])
            self.assertEqual(len(facts['selected_source_fact_bundles']),1)
            self.assertEqual(facts['selected_source_fact_bundles'][0]['values']['actual_calculation'],before['data'])
            self.assertNotIn('recent_conversation_reference',facts)
            self.assertNotIn('selected_proofs',facts)
            self.assertIn('4 minutes',facts['material_calculation_conditions'][0])
            self.assertEqual(kwargs['context_tokens'],16384)
            self.assertLessEqual(kwargs['seconds'],10)
            return {'answer':body},{},100
        native=arguments['answer'];reviewed=[]
        async def reject(proposed,session):
            reviewed.append(proposed['answer'])
            raise ToolError('answer_not_grounded','Original fixture verifier rejection')
        original=AsyncMock(side_effect=reject)
        token=source_bridge.ACTIVE_TURN_DEADLINE.set(time.monotonic()+55)
        try:
            with patch.object(source_bridge,'decode_source_reply',return_value=(decoded,outcomes,'en-GB')),                     patch('jarvis.assistant_primary.invoke',side_effect=infer):
                with self.assertRaisesRegex(ToolError,'Original fixture verifier rejection'):
                    await source_bridge.compose_review(coordinator,original,arguments,state)
        finally:source_bridge.ACTIVE_TURN_DEADLINE.reset(token)
        self.assertEqual(original.await_count,2)
        self.assertEqual(reviewed,[native,body])
        self.assertEqual(arguments['answer'],native)
        self.assertEqual(state.get(proof,'evidence'),before)
        self.assertEqual(state.turn['primary_outcomes'],goals)
        self.assertFalse(state.effects);self.assertFalse(state.receipts)

    async def test_sectioned_writer_assembles_only_complete_model_authored_sentences(self):
        import time
        state, coordinator, _, _, arguments, _ = self.prepared()
        sections = ('preparation', 'apparatus_restriction', 'conditional_departure', 'arrival_allowance')
        reply = dict(zip(sections, ('Bring water.', 'Stay off the apparatus until class starts.',
                                    'Assuming the usual venue, leave at 12:10.', 'Allow five minutes for parking.')))
        async def run():
            await source_bridge._author_selected_reply(coordinator, arguments, state, [], lambda: None,
                time.monotonic() + 55, flag='test_attempt', trace_name='test_writer', sections=sections)
        with patch('jarvis.assistant_primary.invoke', return_value=(reply, {}, 0)) as invoke:
            await run()
            self.assertEqual(invoke.call_count, 1)
            self.assertEqual(invoke.call_args.args[2]['required'], list(sections))
            self.assertTrue(all('maxLength' not in field for field in invoke.call_args.args[2]['properties'].values()))
        self.assertEqual(arguments['answer'], ' '.join(reply.values()))
        original = arguments['answer']
        with patch('jarvis.assistant_primary.invoke', return_value=({**reply, 'arrival_allowance': '  '}, {}, 0)):
            await run()
        self.assertEqual(arguments['answer'], original)
        self.assertFalse(state.effects)
        self.assertFalse(state.receipts)

    async def test_four_owned_selected_proofs_reach_one_calculation_repair_without_new_reads(self):
        import time
        from test_assistant_outcomes import record
        from test_assistant_source_composition import packets
        state,coordinator,decoded,outcomes,arguments,proof=self.prepared()
        calendar=packets()[0]['packet']
        for event in calendar['data']['events']:
            event['notes']='Arrive wearing a leotard or close-fitting clothes. Do not use the apparatus until training starts.'
        sources=[('calendar_lookup',calendar),('household_read',{'status':'ok','coverage':{},'data':{'kit':['water']}}),
            ('household_read',{'status':'ok','coverage':{},'data':{'routine':'saved usual routine'}})]
        for tool,value in sources:
            packet=state.evidence(value);handle=packet['evidence_handle']
            record(state,packet,[1],tool=tool,read=True)
            state.evidence_reads[handle]={'tool':tool,'arguments':{}}
            state.turn['evidence_handles'].append(handle);decoded['evidence_handles'].append(handle)
        selected_calendar=next(h for h in decoded['evidence_handles'] if state.evidence_reads[h]['tool']=='calendar_lookup')
        foreign=state.evidence({'status':'ok','data':{'events':[{'title':'Unselected occurrence',
            'start':'2026-11-09T19:00:00+01:00','notes':'Unselected reference data.'}]}})
        record(state,foreign,[1],tool='calendar_lookup',read=True)
        state.evidence_reads[foreign['evidence_handle']]={'tool':'calendar_lookup','arguments':{}}
        original=deepcopy([state.get(h,'evidence') for h in decoded['evidence_handles']])
        def infer(provider,frames,shape,**kwargs):
            facts=json.loads(frames[1]['content'])['selected_source_fact_bundles']
            self.assertEqual(sum(f['kind']=='completed_calculation_with_conditions' for f in facts),1)
            self.assertEqual(sum(f['kind']=='supporting_read_record' for f in facts),2)
            context=json.loads(frames[1]['content'])
            selected=set(decoded['evidence_handles'])
            roles=context['selected_calendar_organiser_conditions']
            self.assertTrue(all(row['source_reference'] in selected for row in roles))
            self.assertEqual([row['source_reference'] for row in roles],[selected_calendar])
            self.assertTrue(roles[0]['occurrences'])
            for occurrence in roles[0]['occurrences']:
                self.assertEqual(set(occurrence['rules']),
                    {'leotard_or_close_fitting_clothes','arrival_condition','apparatus_use_timing'})
            self.assertEqual(context['material_calculation_conditions'],
                coordinator.tools.calculation_writing_requirements(state))
            return {'answer':'That leaves about4 minutes for parking and delays, assuming the usual venue.'},{},100
        token=source_bridge.ACTIVE_TURN_DEADLINE.set(time.monotonic()+55)
        try:
            with patch.object(source_bridge,'decode_source_reply',return_value=(decoded,outcomes,'en-GB')), \
                    patch('jarvis.assistant_primary.invoke',side_effect=infer) as invoke:
                await source_bridge.author_calculation_reply(coordinator,arguments,state)
                self.assertEqual(invoke.call_count,1)
        finally:source_bridge.ACTIVE_TURN_DEADLINE.reset(token)
        self.assertEqual([state.get(h,'evidence') for h in decoded['evidence_handles']],original)
        self.assertFalse(state.effects);self.assertFalse(state.receipts)

    async def test_four_proof_capacity_does_not_admit_foreign_or_excess_proofs(self):
        import time
        from test_assistant_outcomes import record
        for count,foreign in ((4,True),(5,False)):
            with self.subTest(count=count,foreign=foreign):
                state,coordinator,decoded,outcomes,arguments,proof=self.prepared()
                for index in range(count-1):
                    packet=state.evidence({'status':'ok','coverage':{},'data':{'fixture_number':index}})
                    handle=packet['evidence_handle']
                    if not(foreign and index==0):record(state,packet,[1],tool='household_read',read=True)
                    state.evidence_reads[handle]={'tool':'household_read','arguments':{}}
                    state.turn['evidence_handles'].append(handle);decoded['evidence_handles'].append(handle)
                token=source_bridge.ACTIVE_TURN_DEADLINE.set(time.monotonic()+55)
                try:
                    with patch.object(source_bridge,'decode_source_reply',return_value=(decoded,outcomes,'en-GB')), \
                            patch('jarvis.assistant_primary.invoke',side_effect=AssertionError('No foreign/excess proof credit')) as invoke:
                        await source_bridge.author_calculation_reply(coordinator,arguments,state)
                        invoke.assert_not_called()
                finally:source_bridge.ACTIVE_TURN_DEADLINE.reset(token)
                self.assertFalse(state.turn.get('scoped_calculation_authoring_attempted'))

    async def test_unowned_current_calculation_is_not_sent_to_the_model(self):
        import time
        state,coordinator,decoded,outcomes,arguments,proof=self.prepared()
        foreign=state.evidence({'status':'ok','data':{'journey_coverage_complete':True,'remaining_minutes':4}})['evidence_handle']
        state.evidence_reads[foreign]={'tool':'update_meal_plan','arguments':{},'immutable':True}
        state.turn['evidence_handles'].append(foreign);decoded['evidence_handles']=[foreign]
        native=arguments['answer'];token=source_bridge.ACTIVE_TURN_DEADLINE.set(time.monotonic()+55)
        try:
            with patch.object(source_bridge,'decode_source_reply',return_value=(decoded,outcomes,'en-GB')),                     patch('jarvis.assistant_primary.invoke',side_effect=AssertionError('Unowned proof must not reach inference')) as invoke:
                await source_bridge.author_calculation_reply(coordinator,arguments,state)
                invoke.assert_not_called()
        finally:source_bridge.ACTIVE_TURN_DEADLINE.reset(token)
        self.assertEqual(arguments['answer'],native)
        self.assertFalse(state.turn.get('scoped_calculation_authoring_attempted'))

    async def test_source_change_during_calculation_authoring_cannot_replace_the_native_reply(self):
        import time
        state,coordinator,decoded,outcomes,arguments,proof=self.prepared();native=arguments['answer']
        def drift(*args,**kwargs):
            state.handles[proof]['value']['data']['remaining_minutes']=99
            return {'answer':'A rejected stale reply.'},{},100
        token=source_bridge.ACTIVE_TURN_DEADLINE.set(time.monotonic()+55)
        try:
            with patch.object(source_bridge,'decode_source_reply',return_value=(decoded,outcomes,'en-GB')),                     patch('jarvis.assistant_primary.invoke',side_effect=drift):
                with self.assertRaisesRegex(ToolError,'changed during authoring'):
                    await source_bridge.author_calculation_reply(coordinator,arguments,state)
        finally:source_bridge.ACTIVE_TURN_DEADLINE.reset(token)
        self.assertEqual(arguments['answer'],native)
        self.assertFalse(state.effects);self.assertFalse(state.receipts)

    def partial(self):
        state,coordinator,decoded,outcomes,arguments,proof=self.prepared()
        packet=state.handles[proof]['value'];packet['status']='partial'
        packet['data']['missing_journey_inputs']=[{'journey':'to_home','required':'venue_or_duration'}]
        packet['data']['calculation_snapshot']['events']=[{'title':'First fixture appointment'},{'title':'Next fixture appointment'}]
        for row in state.turn['outcome_observations']:
            if row.get('evidence_handle')==proof:
                row['status']='partial';row['data']=deepcopy(packet['data'])
        decoded['clarification']=True;state.turn['planning_input']='journey_input_missing'
        return state,coordinator,decoded,outcomes,arguments,proof

    async def test_partial_calculation_question_uses_only_its_actual_missing_input_and_appointment_context(self):
        import time
        state,coordinator,decoded,outcomes,arguments,proof=self.partial()
        before=deepcopy(state.get(proof,'evidence'));goals=deepcopy(state.turn['primary_outcomes'])
        def infer(provider,frames,shape,**kwargs):
            facts=json.loads(frames[1]['content'])
            self.assertEqual(facts['actual_missing_journey_inputs'],before['data']['missing_journey_inputs'])
            self.assertEqual(facts['appointments'],[{'position':1,'title':'First fixture appointment'},{'position':2,'title':'Next fixture appointment'}])
            self.assertNotIn('remaining_minutes',json.dumps(facts));self.assertNotIn('selected_proofs',facts)
            self.assertEqual(kwargs['context_tokens'],16384);self.assertLessEqual(kwargs['seconds'],10)
            return {'answer':'Where is the first appointment, or how long is the drive home?'},{},100
        token=source_bridge.ACTIVE_TURN_DEADLINE.set(time.monotonic()+55)
        try:
            with patch.object(source_bridge,'decode_source_reply',return_value=(decoded,outcomes,'en-GB')),patch('jarvis.assistant_primary.invoke',side_effect=infer):
                await source_bridge.author_missing_calculation_question(coordinator,arguments,state)
        finally:source_bridge.ACTIVE_TURN_DEADLINE.reset(token)
        self.assertTrue(arguments['answer'].endswith('?'))
        self.assertEqual(state.get(proof,'evidence'),before);self.assertEqual(state.turn['primary_outcomes'],goals)
        self.assertFalse(state.effects);self.assertFalse(state.receipts)

    async def test_partial_question_source_change_cannot_replace_the_original_question(self):
        import time
        state,coordinator,decoded,outcomes,arguments,proof=self.partial();native=arguments['answer']
        def drift(*args,**kwargs):
            state.handles[proof]['value']['data']['missing_journey_inputs']=[]
            return {'answer':'A stale question?'},{},100
        token=source_bridge.ACTIVE_TURN_DEADLINE.set(time.monotonic()+55)
        try:
            with patch.object(source_bridge,'decode_source_reply',return_value=(decoded,outcomes,'en-GB')),patch('jarvis.assistant_primary.invoke',side_effect=drift):
                with self.assertRaisesRegex(ToolError,'changed during question authoring'):
                    await source_bridge.author_missing_calculation_question(coordinator,arguments,state)
        finally:source_bridge.ACTIVE_TURN_DEADLINE.reset(token)
        self.assertEqual(arguments['answer'],native)

    async def test_partial_question_is_not_authored_for_another_model_or_an_effect(self):
        import time
        from dataclasses import replace
        for variation in ('model','context','fallback','effect'):
            with self.subTest(variation=variation):
                state,coordinator,decoded,outcomes,arguments,proof=self.partial();native=arguments['answer']
                if variation=='model':coordinator.provider.policy=replace(coordinator.provider.policy,assistant_profile='native',model='qwen3:8b')
                if variation=='context':coordinator.provider.policy=replace(coordinator.provider.policy,assistant_profile='native',context_tokens=4096)
                if variation=='fallback':coordinator.provider.policy=replace(coordinator.provider.policy,assistant_profile='native',fallback_to_openai=True)
                if variation=='effect':state.effects['fixture_effect']=True
                token=source_bridge.ACTIVE_TURN_DEADLINE.set(time.monotonic()+55)
                try:
                    with patch('jarvis.assistant_primary.invoke',side_effect=AssertionError('No authoring is allowed')) as invoke:
                        await source_bridge.author_missing_calculation_question(coordinator,arguments,state)
                        invoke.assert_not_called()
                finally:source_bridge.ACTIVE_TURN_DEADLINE.reset(token)
                self.assertEqual(arguments['answer'],native)


    async def test_valid_native_calculation_is_not_rewritten(self):
        import time
        from unittest.mock import AsyncMock
        state,coordinator,decoded,outcomes,arguments,proof=self.prepared();native=arguments['answer']
        original=AsyncMock(return_value=None)
        token=source_bridge.ACTIVE_TURN_DEADLINE.set(time.monotonic()+55)
        try:
            with patch.object(source_bridge,'decode_source_reply',return_value=(decoded,outcomes,'en-GB')),patch('jarvis.assistant_primary.invoke',side_effect=AssertionError('A valid native answer needs no replacement')) as invoke:
                await source_bridge.compose_review(coordinator,original,arguments,state)
                invoke.assert_not_called()
        finally:source_bridge.ACTIVE_TURN_DEADLINE.reset(token)
        original.assert_awaited_once_with(arguments,state)
        self.assertEqual(arguments['answer'],native);self.assertFalse(state.turn.get('scoped_calculation_authoring_attempted'))

    async def test_actual_rejection_gets_one_fact_bound_correction_and_the_original_review_again(self):
        import time
        from unittest.mock import AsyncMock
        state,coordinator,decoded,outcomes,arguments,proof=self.prepared();native=arguments['answer'];reviewed=[]
        body='That leaves about 4 minutes before parking and delays, assuming the usual venue.'
        async def review(proposed,session):
            reviewed.append(proposed['answer'])
            if len(reviewed)==1:raise ToolError('answer_not_grounded','Keep the actual fixture margin and estimate.')
        def infer(provider,frames,shape,**kwargs):
            reference_packets=[json.loads(frame['content']) for frame in frames[1:-1]]
            feedback=next(packet['actual_original_source_guard_feedback'] for packet in reference_packets if 'actual_original_source_guard_feedback' in packet)
            rejected=next(packet['actual_unverified_native_draft_reference'] for packet in reference_packets if 'actual_unverified_native_draft_reference' in packet)
            self.assertEqual(rejected,source_bridge.UNVERIFIED_DRAFT_PREFIX+native)
            self.assertEqual(feedback,{'code':'answer_not_grounded','message':'Keep the actual fixture margin and estimate.'})
            self.assertEqual(json.loads(frames[1]['content'])['selected_source_fact_bundles'][0]['values']['actual_calculation'],state.get(proof,'evidence')['data'])
            return {'answer':body},{},100
        original=AsyncMock(side_effect=review);token=source_bridge.ACTIVE_TURN_DEADLINE.set(time.monotonic()+55)
        try:
            with patch.object(source_bridge,'decode_source_reply',return_value=(decoded,outcomes,'en-GB')),patch('jarvis.assistant_primary.invoke',side_effect=infer) as invoke:
                await source_bridge.compose_review(coordinator,original,arguments,state)
                self.assertEqual(invoke.call_count,1)
        finally:source_bridge.ACTIVE_TURN_DEADLINE.reset(token)
        self.assertEqual(reviewed,[native,body]);self.assertEqual(arguments['answer'],body)
        self.assertEqual(original.await_count,2);self.assertFalse(state.effects);self.assertFalse(state.receipts)

    async def test_context_change_or_effect_during_native_review_prevents_correction(self):
        import time
        from unittest.mock import AsyncMock
        for variation in ('context','effect'):
            with self.subTest(variation=variation):
                state,coordinator,decoded,outcomes,arguments,proof=self.prepared();native=arguments['answer']
                async def reject(proposed,session):
                    if variation=='context':session.context_revision+=1
                    else:session.effects['fixture_effect']=True
                    raise ToolError('answer_not_grounded','The fixture context changed.')
                original=AsyncMock(side_effect=reject);token=source_bridge.ACTIVE_TURN_DEADLINE.set(time.monotonic()+55)
                try:
                    with patch.object(source_bridge,'decode_source_reply',return_value=(decoded,outcomes,'en-GB')),patch('jarvis.assistant_primary.invoke',side_effect=AssertionError('No correction across a changed context or effect')) as invoke:
                        with self.assertRaisesRegex(ToolError,'fixture context changed'):
                            await source_bridge.compose_review(coordinator,original,arguments,state)
                        invoke.assert_not_called()
                finally:source_bridge.ACTIVE_TURN_DEADLINE.reset(token)
                self.assertEqual(arguments['answer'],native);self.assertEqual(original.await_count,1)


    async def test_rejected_draft_never_becomes_quantity_evidence_for_its_own_correction(self):
        import time
        from unittest.mock import AsyncMock
        from jarvis.assistant_measurements import UnsupportedMeasurements,validate_measurements
        state,coordinator,decoded,outcomes,arguments,proof=self.prepared()
        arguments['answer']='That leaves 99 minutes.';reviewed=[]
        async def original_review(proposed,session):
            reviewed.append(proposed['answer'])
            validate_measurements(proposed['answer'],[],[session.get(proof,'evidence')['data']],[])
        def infer(provider,frames,shape,**kwargs):
            references=[json.loads(frame['content']) for frame in frames[1:-1]]
            self.assertFalse(any('actual_unverified_native_draft_reference' in packet for packet in references))
            self.assertNotIn('99 minutes', json.dumps(frames))
            self.assertIn('failed the quantity check', frames[0]['content'])
            self.assertEqual(json.loads(frames[1]['content'])['selected_source_fact_bundles'][0]['values']['actual_calculation']['remaining_minutes'],4)
            return {'answer':'That leaves 99 minutes.'},{},100
        review=AsyncMock(side_effect=original_review);token=source_bridge.ACTIVE_TURN_DEADLINE.set(time.monotonic()+55)
        try:
            with patch.object(source_bridge,'decode_source_reply',return_value=(decoded,outcomes,'en-GB')),patch('jarvis.assistant_primary.invoke',side_effect=infer) as invoke:
                with self.assertRaises(UnsupportedMeasurements):
                    await source_bridge.compose_review(coordinator,review,arguments,state)
                self.assertEqual(invoke.call_count,1)
        finally:source_bridge.ACTIVE_TURN_DEADLINE.reset(token)
        self.assertEqual(reviewed,['That leaves 99 minutes.','That leaves 99 minutes.'])
        self.assertEqual(state.get(proof,'evidence')['data']['remaining_minutes'],4)
        self.assertFalse(state.effects);self.assertFalse(state.receipts)

    async def test_rejected_draft_wrapper_cannot_be_delivered_by_the_correction(self):
        import time
        from unittest.mock import AsyncMock
        state,coordinator,decoded,outcomes,arguments,proof=self.prepared();native=arguments['answer']
        review=AsyncMock(side_effect=ToolError('answer_not_grounded','Actual original fixture rejection'))
        def infer(*args,**kwargs):return {'answer':source_bridge.UNVERIFIED_DRAFT_PREFIX+'A wrapped reply.'},{},100
        token=source_bridge.ACTIVE_TURN_DEADLINE.set(time.monotonic()+55)
        try:
            with patch.object(source_bridge,'decode_source_reply',return_value=(decoded,outcomes,'en-GB')),patch('jarvis.assistant_primary.invoke',side_effect=infer) as invoke:
                with self.assertRaisesRegex(ToolError,'Actual original fixture rejection'):
                    await source_bridge.compose_review(coordinator,review,arguments,state)
                self.assertEqual(invoke.call_count,1)
        finally:source_bridge.ACTIVE_TURN_DEADLINE.reset(token)
        self.assertEqual(review.await_count,1);self.assertEqual(arguments['answer'],native)
        self.assertFalse(state.effects);self.assertFalse(state.receipts)



if __name__=='__main__':unittest.main()
