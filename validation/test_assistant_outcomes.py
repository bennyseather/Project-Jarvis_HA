"""Outcome ownership, immutable observations and real coordinator integration."""
from copy import deepcopy
import json,logging,re,unittest
from unittest.mock import Mock

from jarvis.assistant_protocol import Session,ToolError,validate
from jarvis import assistant_outcomes as outcomes
from jarvis.assistant_observations import ledger
from jarvis.assistant_runtime import AssistantCoordinator
from jarvis.calendar_context import calendar_scope
from jarvis.providers.local_first_provider import LocalFirstReasoningProvider,LocalReasoningPolicy
from test_assistant_migration import call
import test_assistant_issues as fixtures


DOCUMENT_REQUIREMENT_REPORTS=(
    'The setup instructions are stored in the fictional-setup-v1 revision of docs/setup-runbook.md, which includes steps to preserve the selected source revision and existing household data, concluding with a final check to verify the backup checksum before declaring setup complete.',
    'The setup instructions consist of a runbook that begins with verifying the admitted source revision and preserving the existing household data, followed by a series of steps to keep the selected source revision intact, and concludes with a final check to verify the backup checksum before declaring the setup complete.',
    'The setup instructions are contained in the runbook, which directs me to verify the admitted source revision and preserve existing household data throughout the process, concluding with a final check to verify the backup checksum before declaring the setup complete.',
    'The setup instructions are contained in the runbook, which advises verifying the admitted source revision and preserving the existing household data throughout the process, concluding with a final check to verify the backup checksum before declaring the setup complete.',
    'The setup instructions have been read in full, confirming the requirement to preserve the selected source revision and existing household data, with a final check to verify the backup checksum before declaring setup complete.',
    'The setup instructions have been read in full, confirming the requirement to preserve the selected source revision and existing household data, with a final check to verify the backup checksum before declaring the setup complete.',
    'The final setup check verifies the backup checksum before declaring the setup complete.',
    'I have read the full setup instructions, which conclude with a final check to verify the backup checksum before declaring the setup complete.',
    'The setup instructions have been read in full, concluding with the final setup check which verifies the backup checksum before declaring the setup complete.',
    'The setup instructions have been read in their entirety, concluding with the final verification step to verify the backup checksum before declaring the setup complete.',
    'The setup guide requires verifying the backup checksum before declaring the setup complete, which is the final step documented in the instructions.')

DRAFT_END_FIELD_REPORTS=(
    "I have revised the unsaved draft for Mia's dentist appointment to start at 16:30 on Friday, 6 November 2026, with the duration set until 17:30. The proposal remains unsaved and is ready for your review and confirmation before it is added to the household calendar.",
    'I have revised the unsaved draft for Mia’s dentist appointment in Ulsteinvik to start at 16:30 on Friday, 6 November 2026, with the end time adjusted to 17:30. Please review the updated proposal and confirm if you would like me to save this appointment to the household calendar.',
    "I have revised the unsaved draft for Mia's dentist appointment in Ulsteinvik to start at 16:30 on Friday, 6 November 2026, with the duration set until 17:30. The proposal remains unsaved and is ready for your review and confirmation.",
    "I have revised the unsaved draft for Mia's dentist appointment to start at 16:30 on Friday, 6 November 2026 in Ulsteinvik. The appointment remains unsaved and awaiting your confirmation before it is added to the household calendar.",
    "The draft for Mia’s dentist appointment has been revised to start at 16:30 on Friday, 6 November 2026 in Ulsteinvik. It remains unsaved and awaiting your confirmation before it is added to the household calendar.",
    'I have revised the draft to set Mia’s dentist appointment for Friday, 6 November 2026 at 16:30 in Ulsteinvik. This unsaved proposal is now ready for your final confirmation before it is written to the household calendar.')


def goal(objective,*,document='none',work='none',evidence='new_sources',after=()):
    return {'objective':objective,'evidence_need':evidence,'work_need':work,
        'document_extent':document,'after_outcomes':list(after)}


def session(*goals):
    state=Session(('actor','conversation','phone',True,True,None),1)
    state.turn={'id':'turn-one','text':'A fictional compound request.'}
    outcomes.accept({'reply_language':'en-GB','requested_presentation':'none','goals':list(goals)},state)
    return state


def source(state,path,*,lines=('First line.',),cursor='',start=1,total=1):
    return state.evidence({'status':'ok','data':{'path':path,'revision':'revision-one',
        'lines':list(lines),'start_line':start,'cursor':cursor},'coverage':{'total_lines':total},'sources':[]})


def record(state,value,ids,tool='docs_read',*,effect='read',read=True):
    outcomes.record_call(tool,{},value,list(ids),state,source_read=read,effect=effect)


def final(state,*items,clarification=False):
    selected=list(dict.fromkeys(ref for item in items for ref in item['references']))
    return {'answer':'A fixture answer.','clarification':clarification,
        'outcome_results':list(items),'source_references':selected}


def answered(number,*proofs,status='answered'):
    return {'outcome_id':number,'status':status,'references':list(proofs)}


class OutcomeProofTests(unittest.TestCase):
    def test_partial_saved_goal_with_typed_scope_blocks_only_its_outcome(self):
        from jarvis.assistant_governed_operations import begin
        state = session(
            goal('Use the saved goal', evidence='operation_results', work='governed_operation'),
            goal('Check an independent state'),
        )
        begin(state, ['saved_home_goal_or_routine_work', None])
        self.assertEqual(outcomes.callable_ids(state), [1, 2])

        target = state.handle('goal', {'id': 'fixture-goal'})
        partial = state.evidence({'status': 'partial', 'data': {'status': 'partial'}})
        outcomes.record_call(
            'home_goal_or_routine', {'operation': 'action_proposal', 'goal_handle': target},
            partial, [1], state, source_read=False, effect='governed_goal_or_routine',
        )

        self.assertEqual(outcomes.possible_results(state)[1], ['blocked'])
        self.assertEqual(outcomes.callable_ids(state), [2])
        with self.assertRaises(ToolError) as repeated:
            outcomes.bind_call({'outcome_ids': [1]}, state, required_work='governed_operation')
        self.assertEqual(repeated.exception.code, 'saved_goal_result_already_observed')


    def test_calendar_caption_requires_owned_current_draft_and_single_outcome(self):
        from jarvis.assistant_governed_operations import calendar_review_captions
        state=session(goal('Review the revised draft',evidence='operation_results',work='governed_operation'))
        state.turn['primary_governed_choices']={1:'revise_unsaved_calendar_draft'}
        handle=state.handle('pending',{'kind':'calendar'})
        row={'kind':'calendar','created_turn_id':state.turn['id'],'binding':state.binding,
            'profile_revision':1,'expires':200,'payload':{'preview':{'appointment':{'title':'Example draft'}}}}
        state.pending[handle]=row
        self.assertFalse(calendar_review_captions(state,100,1))
        record(state,{'status':'needs_confirmation','data':{'pending_handle':handle}},[1],
            tool='calendar_preview_revise',effect='draft',read=False)
        self.assertIn('Please review the appointment draft.',calendar_review_captions(state,100,1))
        self.assertFalse(calendar_review_captions(state,200,1))
        self.assertFalse(calendar_review_captions(state,100,2))
        row['created_turn_id']='previous-turn'
        self.assertFalse(calendar_review_captions(state,100,1))
        row['created_turn_id']=state.turn['id']
        state.turn['primary_outcomes'].append({'outcome_id':2,**goal('Answer another request')})
        self.assertFalse(calendar_review_captions(state,100,1))

    def test_repeat_read_reuses_only_an_observed_current_owner_and_scope(self):
        state=session(goal('Read the first scope'),goal('Read the second scope'))
        args={'query_reference':'fictional-exact-query'}
        value=state.evidence({'status':'ok_empty','data':{'events':[]}})
        outcomes.record_call('calendar_lookup',args,value,[1],state,source_read=True,effect='read')
        with self.assertRaises(ToolError) as duplicate:
            outcomes.require_new_source_attempt('calendar_lookup',args,[1],state)
        self.assertEqual(duplicate.exception.code,'source_read_already_observed')
        outcomes.require_new_source_attempt('calendar_lookup',args,[2],state)
        outcomes.require_new_source_attempt('calendar_lookup',{'query_reference':'returned-continuation'},[1],state)
        outcomes.record_call('football_read',{'topic':'briefing'},{'status':'unavailable'},[2],state,
            source_read=True,effect='read')
        with self.assertRaises(ToolError):
            outcomes.require_new_source_attempt('football_read',{'topic':'briefing'},[2],state)
        outcomes.require_new_source_attempt('football_read',{'topic':'results'},[2],state)
        weather={'start':'2026-11-09','end':'2026-11-10'}
        outcomes.record_call('weather_read',weather,{'status':'unavailable',
            'error':{'code':'weather_unavailable','retryable':False}},[1],state,source_read=True,effect='read')
        with self.assertRaises(ToolError) as duplicate_forecast:
            outcomes.require_new_source_attempt('weather_read',weather,[1],state)
        self.assertEqual(duplicate_forecast.exception.code,'source_read_already_observed')
        outcomes.require_new_source_attempt('weather_read',{'start':'2026-11-10','end':'2026-11-11'},[1],state)
        outcomes.require_new_source_attempt('weather_read',weather,[2],state)
        outcomes.record_call('weather_read',weather,{'status':'unavailable',
            'error':{'code':'timeout','retryable':True}},[2],state,source_read=True,effect='read')
        outcomes.require_new_source_attempt('weather_read',weather,[2],state)
        forecast=state.evidence({'status':'ok_empty','data':{'forecasts':[]}})
        outcomes.record_call('weather_read',weather,forecast,[2],state,source_read=True,effect='read')
        with self.assertRaises(ToolError) as duplicate_forecast:
            outcomes.require_new_source_attempt('weather_read',weather,[2],state)
        self.assertEqual(duplicate_forecast.exception.code,'source_read_already_observed')

    def test_repeat_public_reads_preserve_the_owned_page_and_continuations(self):
        state=session(goal('Read the public page'),goal('Read a separate public source'))
        request={'url':'https://example.test/public'}
        first={'source_handle':'fixture-source'}
        page=state.evidence({'status':'ok','data':{'cursor':'fixture-next-page'}})
        outcomes.record_call('web_open',request,page,[1],state,source_read=True,effect='read')
        outcomes.record_call('web_read',first,page,[1],state,source_read=True,effect='read')
        for name,args in (('web_open',request),('web_read',first),('web_read',{**first,'cursor':''})):
            with self.subTest(name=name,args=args),self.assertRaises(ToolError) as duplicate:
                outcomes.require_new_source_attempt(name,args,[1],state)
            self.assertEqual(duplicate.exception.code,'source_read_already_observed')
        outcomes.require_new_source_attempt('web_read',{**first,'cursor':'fixture-next-page'},[1],state)
        outcomes.record_call('web_read',first,{'status':'unavailable','error':{'code':'timeout'}},
            [2],state,source_read=True,effect='read')
        outcomes.require_new_source_attempt('web_read',first,[2],state)
        outcomes.require_new_source_attempt('web_read',{'source_handle':'other-source'},[1],state)
        state.handles.pop(page['evidence_handle'])
        outcomes.require_new_source_attempt('web_read',first,[1],state)

    def test_reusing_a_current_document_page_preserves_revision_scope_and_other_owners(self):
        state=session(goal('Read a full guide',document='full_document'),goal('Read a separate guide'))
        handle=state.handle('document',{'id':'guide','revision':'revision-one'})
        args={'document_handle':handle}
        first=source(state,'guide.md',cursor='1',total=2)
        outcomes.record_call('docs_read',args,first,[1],state,source_read=True,effect='read')
        for reference in (args,{**args,'section':'','cursor':''}):
            with self.subTest(reference=reference),self.assertRaises(ToolError) as duplicate:
                outcomes.require_new_source_attempt('docs_read',reference,[1],state,document_page=first)
            self.assertEqual(duplicate.exception.code,'source_read_already_observed')
        outcomes.require_new_source_attempt('docs_read',{**args,'cursor':'1'},[1],state,document_page=first)
        outcomes.require_new_source_attempt('docs_read',args,[2],state,document_page=first)
        latest={**first,'data':{**first['data'],'revision':'revision-two'}}
        outcomes.require_new_source_attempt('docs_read',args,[1],state,document_page=latest)
        outcomes.require_new_source_attempt('docs_read',args,[1],state)
        self.assertFalse(outcomes.progress(state)[0]['ready'])

    def test_document_extent_cannot_be_declared_as_conversation_or_general_knowledge(self):
        for evidence in ('conversation','general_knowledge','prior_answer','source_index'):
            with self.subTest(evidence=evidence),self.assertRaises(ToolError):
                session(goal('Read an actual guide',evidence=evidence,document='full_document'))

    def test_empty_device_filter_only_limits_its_catalogue_scope(self):
        from jarvis.assistant_required_inputs import begin, observations

        state = session(goal('Check current home state'), goal('Check another home source'))
        begin(state, [['live_home_states'], ['live_home_states']], calendar_read_permitted=True)
        empty = state.evidence({'status':'ok_empty','data':{'entities':[]},'coverage':{'total':0}})
        filtered = {'query':'Window','domains':['binary_sensor','sensor']}
        outcomes.record_call('home_discover',filtered,empty,[1],state,source_read=True,effect='read')
        with self.assertRaisesRegex(ToolError, 'did not read device state') as duplicate:
            outcomes.require_new_source_attempt('home_discover',
                {'query':'window','domains':['sensor','binary_sensor']},[1],state)
        self.assertEqual(duplicate.exception.code, 'source_read_already_observed')
        outcomes.require_new_source_attempt('home_discover',filtered,[2],state)
        outcomes.require_new_source_attempt('home_discover',{**filtered,'cursor':'new-page'},[1],state)
        browse = {'browse_catalogue':True}
        outcomes.require_new_source_attempt('home_discover',browse,[1],state)
        self.assertEqual(observations(state,1)[0]['state'], 'pending')
        self.assertEqual(outcomes.possible_results(state)[1], [])

        outcomes.record_call('home_discover',browse,empty,[1],state,source_read=True,effect='read')
        scoped, = observations(state,1)
        self.assertEqual(scoped['state'], 'unavailable')
        self.assertEqual(scoped['limitation'], 'no_permitted_entities_returned_by_catalogue')
        self.assertFalse(scoped['source_read_attempted'])
        self.assertEqual(scoped['proof_handles'], [])
        self.assertEqual(outcomes.possible_results(state), {1:['blocked'],2:[]})

        live = state.evidence({'status':'ok','data':{'states':[{'state':'off'}]}})
        record(state,live,[1],tool='home_read')
        self.assertEqual(observations(state,1)[0]['proof_handles'], [live['evidence_handle']])
        self.assertEqual(outcomes.possible_results(state)[1], ['answered','needs_user'])

    def test_only_eligible_outcome_numbers_are_offered_for_work(self):
        ordered=session(goal('Read guide',document='full_document'),goal('Read calendar',after=[1]))
        self.assertEqual(outcomes.callable_ids(ordered),[1]);self.assertTrue(outcomes.document_phase(ordered))
        shared=session(goal('Read appointments'),goal('Summarise those appointments',after=[1]))
        self.assertEqual(outcomes.callable_ids(shared),[1,2])
        operation=session(goal('Read appointments'),goal('Change appointment',work='governed_operation',after=[1]))
        self.assertEqual(outcomes.callable_ids(operation),[1])
        ordered.turn['required_user_input']={'outcome_ids':[1]}
        self.assertEqual(outcomes.callable_ids(ordered),[])

    def test_shared_read_eligibility_checks_the_entire_unresolved_ancestor_chain(self):
        state=session(goal('Read guide',document='full_document'),goal('Read calendar',after=[1]),
            goal('Summarise the calendar',after=[2]))
        self.assertEqual(outcomes.callable_ids(state),[1])
        record(state,source(state,'guide.md'),[1])
        self.assertEqual(outcomes.callable_ids(state),[1,2,3])
        self.assertEqual(outcomes.bind_call({'outcome_ids':[2,3]},state,read_only=True),[2,3])

    def test_document_plus_work_phase_ends_after_document_coverage_not_after_work(self):
        for work in ('governed_operation','new_journey_timing'):
            state=session(goal('Read instructions then do declared work',document='full_document',work=work))
            self.assertTrue(outcomes.document_phase(state))
            record(state,source(state,'instructions.md'),[1])
            observed=outcomes.progress(state)[0]
            self.assertTrue(observed['observed_source_ready']);self.assertFalse(observed['ready'])
            self.assertFalse(outcomes.document_phase(state));self.assertFalse(outcomes.can_submit(state))

    def test_answer_phase_is_only_for_completed_informational_outcomes(self):
        state=session(goal('Read source'))
        self.assertFalse(outcomes.answer_phase(state))
        record(state,source(state,'guide.md'),[1]);self.assertTrue(outcomes.answer_phase(state))
        state.turn['primary_outcomes'][0]['work_need']='governed_operation'
        self.assertFalse(outcomes.answer_phase(state))
        state.turn['primary_outcomes'][0]['work_need']='new_journey_timing'
        self.assertFalse(outcomes.answer_phase(state))

    def test_completed_operation_palette_is_ready_for_review_without_write_credit(self):
        state=session(goal('Prepare appointment review',evidence='operation_results',work='governed_operation'))
        self.assertFalse(outcomes.answer_phase(state))
        record(state,{'status':'needs_confirmation','data':{'proposed_not_committed':True}},[1],
            tool='calendar_change_preview',effect='preview',read=False)
        self.assertTrue(outcomes.answer_phase(state))
        self.assertFalse(state.receipts)

    def test_calculation_result_needs_its_own_complete_selected_proof(self):
        state=session(goal('Continue the meal calculation',evidence='operation_results',work='new_journey_timing'))
        calendar=state.evidence({'status':'ok','data':{'events':[]}})
        record(state,calendar,[1],tool='calendar_lookup')
        partial=state.evidence({'status':'partial','data':{'journey_coverage_complete':False}})
        record(state,partial,[1],tool='update_meal_plan')
        self.assertFalse(outcomes.answer_phase(state))
        complete=state.evidence({'status':'ok','data':{'journey_coverage_complete':True,'remaining_minutes':4}})
        record(state,complete,[1],tool='update_meal_plan')
        self.assertTrue(outcomes.answer_phase(state))
        for refs in ((),(calendar['evidence_handle'],),(partial['evidence_handle'],)):
            with self.subTest(refs=refs),self.assertRaisesRegex(ToolError,'completed calculation proof'):
                outcomes.validate_final(final(state,answered(1,*refs)),state)
        outcomes.validate_final(final(state,answered(1,complete['evidence_handle'])),state)

    def test_selected_completed_meal_margin_is_required_for_reply_and_edit(self):
        from jarvis.assistant_qualifications import validate_meal_margin

        state=session(goal('Continue the meal calculation',evidence='operation_results',work='new_journey_timing'))
        state.turn['primary_focus_enabled']=True
        value=state.evidence({'status':'ok','data':{'journey_coverage_complete':True,
            'calculation_snapshot':{'remaining_minutes_before_unmeasured_transitions':4},
            'remaining_minutes':4}})
        proof=value['evidence_handle']
        record(state,value,[1],tool='update_meal_plan')
        state.evidence_reads[proof]={'tool':'update_meal_plan','immutable':True}
        reply=final(state,answered(1,proof))
        for answer in ('There is a tight margin for parking.', 'The drive is 4 minutes.',
                       'That leaves 14 minutes.', 'There are not four minutes left.'):
            with self.subTest(answer=answer),self.assertRaisesRegex(ToolError,'4 minutes of time remaining'):
                outcomes.validate_final({**reply,'answer':answer},state)
        answer='That leaves about four minutes for parking and delays.'
        outcomes.validate_final({**reply,'answer':answer},state)

        previous=state.handle('answer',{'evidence_handles':[proof]})
        state.last_answer={'answer':answer,'answer_handle':previous,'evidence_handles':[proof]}
        state.turn={'id':'wording-edit','text':'Make that shorter','primary_focus_enabled':True}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'shorten',
            'goals':[goal('Shorten the delivered meal plan',evidence='prior_answer')]},state)
        edit={**final(state,answered(1,previous)),'presentation':'shorten','evidence_handles':[proof]}
        with self.assertRaisesRegex(ToolError,'4 minutes of time remaining'):
            outcomes.validate_final({**edit,'answer':'A tight window.'},state)
        outcomes.validate_final({**edit,'answer':'Only about 4 minutes left for parking.'},state)

        for residual,text in ((4.5,'Du har om lag 4,5 minutt til overs.'),
                (4,'Fire minutter igjen til parkering.'),(-4,'The plan is four minutes short.'),
                (0,'There is no time left for parking.')):
            with self.subTest(residual=residual,text=text):
                validate_meal_margin(text,residual)
        with self.assertRaisesRegex(ToolError,'4-minute shortfall'):
            validate_meal_margin('That leaves four minutes.',-4)

    def test_successful_calendar_read_cannot_end_an_unperformed_governed_operation(self):
        state=session(goal('Prepare a new calendar draft',evidence='operation_results',work='governed_operation'))
        value=state.evidence({'status':'ok','data':{'events':[]}})
        record(state,value,[1],tool='calendar_lookup')
        self.assertEqual(outcomes.possible_results(state),{1:[]})
        self.assertFalse(outcomes.can_submit(state))
        missing={'status':'needs_input','error':{'input_missing':True}}
        record(state,missing,[1],tool='calendar_change_preview',effect='preview',read=False)
        self.assertEqual(outcomes.possible_results(state),{1:['needs_user']})

    def test_one_document_read_cannot_discharge_a_different_outcome(self):
        state=session(goal('Read guide A',document='full_document'),goal('Read guide B',document='full_document'))
        first=source(state,'guide-A.md');record(state,first,[1])
        self.assertEqual([row['ready'] for row in outcomes.progress(state)],[True,False])
        proof=first['evidence_handle']
        with self.assertRaisesRegex(ToolError,'not read for this outcome'):
            outcomes.validate_final(final(state,answered(1,proof),answered(2,proof)),state)
        second=source(state,'guide-B.md');record(state,second,[2])
        outcomes.validate_final(final(state,answered(1,proof),answered(2,second['evidence_handle'])),state)

    def test_all_selected_documents_need_complete_revision_bound_coverage(self):
        state=session(goal('Read both manuals',document='full_document'))
        record(state,source(state,'guide-A.md'),[1])
        record(state,source(state,'guide-B.md',cursor='1',total=2),[1])
        self.assertFalse(outcomes.progress(state)[0]['ready'])
        record(state,source(state,'guide-B.md',lines=('Last line.',),start=2,total=2),[1])
        self.assertTrue(outcomes.progress(state)[0]['ready'])
        state.turn['outcome_observations'][-1]['data']['revision']='different-revision'
        self.assertFalse(outcomes.progress(state)[0]['ready'])

    def test_only_source_confirmed_revision_replacement_can_resolve_an_old_partial_read(self):
        state=session(goal('Read the current guide',document='full_document'))
        old=state.handle('document',{'id':'guide','revision':'revision-one'})
        first=source(state,'guide.md',cursor='1',total=2)
        outcomes.record_call('docs_read',{'document_handle':old},first,[1],state,source_read=True,effect='read')
        current=state.handle('document',{'id':'guide','revision':'revision-two'})
        complete=source(state,'guide.md');complete['data']['revision']='revision-two'
        outcomes.record_call('docs_read',{'document_handle':current},complete,[1],state,source_read=True,effect='read')
        self.assertFalse(outcomes.progress(state)[0]['ready'])
        outcomes.record_call('docs_read',{'document_handle':old},
            {'status':'conflict','error':{'code':'document_changed'}},[1],state,source_read=True,effect='read')
        self.assertTrue(outcomes.progress(state)[0]['ready'])
        state.turn['outcome_observations'][1]['document_ref']['id']='another-document'
        self.assertFalse(outcomes.progress(state)[0]['ready'])

    def test_shared_reads_require_explicit_primary_assignment(self):
        state=session(goal('Read the guide introduction',document='full_document'),
            goal('Read the same guide final check',document='full_document'))
        value=source(state,'guide.md');record(state,value,[1,2]);proof=value['evidence_handle']
        self.assertTrue(all(row['ready'] for row in outcomes.progress(state)))
        outcomes.validate_final(final(state,answered(1,proof),answered(2,proof)),state)

    def test_source_contents_need_an_explicit_outcome_bound_read_not_only_bootstrap_visibility(self):
        state=session(goal('Read personal facts'),goal('Read different facts'))
        value=state.evidence({'status':'ok','data':{'fixture':'actual supplied facts'}})
        state.turn['source_context']=[value];proof=value['evidence_handle']
        self.assertFalse(outcomes.can_submit(state))
        with self.assertRaises(ToolError):outcomes.validate_final(final(state,answered(1,proof),answered(2,proof)),state)
        record(state,value,[1,2],tool='memory_search')
        outcomes.validate_final(final(state,answered(1,proof),answered(2,proof)),state)
        self.assertTrue(all(row['ready'] for row in outcomes.progress(state)))
        old=session(goal('Read current facts'));old.turn['source_context']=[value]
        with self.assertRaises(ToolError):outcomes.validate_final(final(old,answered(1,proof)),old)

    def test_calculation_ownership_and_missing_journeys_are_distinct(self):
        state=session(goal('First meal scenario',work='new_journey_timing'),goal('Second meal scenario',work='new_journey_timing'))
        value=state.evidence({'status':'ok','data':{'journey_coverage_complete':True}})
        record(state,value,[1],tool='plan_between_events')
        self.assertEqual([row['ready'] for row in outcomes.progress(state)],[True,False])
        partial=state.evidence({'status':'partial','data':{'journey_coverage_complete':False}})
        record(state,partial,[2],tool='plan_between_events')
        self.assertFalse(outcomes.progress(state)[1]['ready'])

    def test_one_outcomes_missing_input_cannot_discharge_an_independent_document(self):
        state=session(goal('Dinner timing',work='new_journey_timing'),
            goal('Read independent guide',document='full_document'))
        state.turn['planning_input']={'missing':['before_dinner']}
        state.awaiting={'operation':'update_meal_plan'}
        partial=state.evidence({'status':'partial','data':{'journey_coverage_complete':False,
            'missing_journey_inputs':[{'leg':'to_home'}]}})
        record(state,partial,[1],tool='plan_between_events')
        args=final(state,answered(1,partial['evidence_handle'],status='needs_user'),
            answered(2,status='needs_user'),clarification=True)
        with self.assertRaisesRegex(ToolError,'missing user input'):outcomes.validate_final(args,state)
        state.turn['primary_outcomes'][1]['after_outcomes']=[1]
        args['outcome_results'][1]['status']='waiting'
        outcomes.validate_final(args,state)

    def test_catalogues_never_count_as_content_but_have_their_own_explicit_outcome_kind(self):
        state=session(goal('Read actual appointments'))
        directory=state.evidence({'status':'ok','data':{'household_directory':[{'id':'mia','profile_fields':['birthday']}]}})
        state.turn['source_context']=[directory]
        with self.assertRaises(ToolError):outcomes.validate_final(final(state,answered(1,directory['evidence_handle'])),state)
        for tool in ('sources_list','docs_search','home_discover'):
            record(state,directory,[1],tool=tool)
        self.assertFalse(outcomes.progress(state)[0]['ready'])
        index=session(goal('Which sources are available?',evidence='source_index'))
        value=index.evidence({'status':'ok','data':{'sources':['Household']},'supplied_source_role':'index'})
        index.turn['source_context']=[value]
        self.assertFalse(outcomes.can_submit(index))
        record(index,value,[1],tool='sources_list')
        outcomes.validate_final(final(index,answered(1,value['evidence_handle'])),index)
        refreshed=session(goal('Find available documentation',evidence='source_index'))
        search=refreshed.evidence({'status':'ok','data':{'matches':[{'path':'guide.md'}]}})
        refreshed.evidence_reads[search['evidence_handle']]={'tool':'docs_search','arguments':{'query':'guide'}}
        refreshed.turn['source_context']=[search]
        record(refreshed,search,[1],tool='docs_search')
        outcomes.validate_final(final(refreshed,answered(1,search['evidence_handle'])),refreshed)
        self.assertTrue(outcomes.progress(refreshed)[0]['ready'])

    def test_governed_read_suboperations_are_not_completed_mutations(self):
        state=session(goal('Change settings',evidence='operation_results',work='governed_operation'))
        value=state.evidence({'status':'ok','data':{'settings':{}}})
        record(state,value,[1],tool='assistant_settings',effect='governed_settings_write',read=True)
        self.assertFalse(outcomes.progress(state)[0]['ready'])

    def test_real_unavailable_without_error_and_completed_negative_calculation_are_terminal(self):
        state=session(goal('Read football'))
        record(state,{'status':'unavailable','data':{'available':False}},[1],tool='football_read')
        outcomes.validate_final(final(state,answered(1,status='blocked')),state)
        timing=session(goal('Check the timetable',work='new_journey_timing'))
        value=timing.evidence({'status':'partial','data':{'journey_coverage_complete':True,
            'feasibility':'selected_itinerary_arrives_too_late'}})
        record(timing,value,[1],tool='plan_calculate')
        outcomes.validate_final(final(timing,answered(1,value['evidence_handle'])),timing)
        for route_status in ('unavailable','source_error','routing_error','no_options_in_search_window','unsupported_region'):
            combined=session(goal('Check dinner and journeys',work='new_journey_timing'))
            failed=combined.evidence({'status':'partial','data':{'journey_coverage_complete':False,
                'missing_journey_inputs':[],'journeys':{'from_home':{'route_status':route_status}}}})
            record(combined,failed,[1],tool='plan_between_events')
            with self.subTest(route_status=route_status):
                outcomes.validate_final(final(combined,answered(1,failed['evidence_handle'],status='blocked')),combined)

    def test_declared_dependencies_and_call_ids_are_enforced_before_dispatch(self):
        state=session(goal('Read guide',document='full_document'),goal('Read later calendar',after=[1]))
        with self.assertRaisesRegex(ToolError,'predecessor'):outcomes.bind_call({'outcome_ids':[2]},state)
        record(state,source(state,'guide.md'),[1])
        self.assertEqual(outcomes.bind_call({'outcome_ids':[2]},state),[2])
        for ids in (None,[],[1,1],[True],[3]):
            with self.subTest(ids=ids),self.assertRaises(ToolError):outcomes.bind_call({'outcome_ids':ids},state)
        with self.assertRaises(ToolError):session(goal('Cyclic',after=[1]))

    def test_shared_information_read_can_supply_its_own_included_read_predecessor(self):
        state=session(goal('Read appointments'),goal('Combine their preparation',after=[1]))
        self.assertEqual(outcomes.bind_call({'outcome_ids':[1,2]},state,read_only=True),[1,2])
        with self.assertRaises(ToolError):outcomes.bind_call({'outcome_ids':[1,2]},state,read_only=False)
        mixed=session(goal('Read the guide',document='full_document'),goal('Then read the calendar',after=[1]))
        with self.assertRaises(ToolError):outcomes.bind_call({'outcome_ids':[1,2]},mixed,read_only=True)
        for work,evidence in (('governed_operation','operation_results'),('new_journey_timing','new_sources')):
            ordered=session(goal('Complete earlier work',work=work,evidence=evidence),goal('Then read',after=[1]))
            with self.subTest(work=work),self.assertRaises(ToolError):
                outcomes.bind_call({'outcome_ids':[1,2]},ordered,read_only=True)

    def test_final_is_unavailable_until_every_outcome_has_a_real_terminal_option(self):
        state=session(goal('Read the whole guide',document='full_document'),goal('Then read the calendar',after=[1]))
        self.assertFalse(outcomes.can_submit(state))
        search=state.evidence({'status':'ok','data':{'matches':[{'document_handle':'one'},{'document_handle':'one'}]}})
        record(state,search,[1],tool='docs_search')
        self.assertFalse(outcomes.can_submit(state))
        record(state,source(state,'guide.md',cursor='1',total=2),[1])
        self.assertFalse(outcomes.can_submit(state))
        record(state,source(state,'guide.md',start=2,total=2),[1])
        self.assertFalse(outcomes.can_submit(state))
        actual=state.evidence({'status':'ok','data':{'events':[]}})
        record(state,actual,[2],tool='calendar_lookup')
        self.assertTrue(outcomes.can_submit(state));self.assertIn('answered',outcomes.possible_results(state)[2])

    def test_final_dependency_uses_submitted_outcome_statuses_not_only_ready_source_work(self):
        state=session(goal('Resolve an ambiguous source'),goal('Then answer the next question',after=[1]))
        value=state.evidence({'status':'ok','data':{'events':[{'title':'One'},{'title':'Two'}]}})
        record(state,value,[1,2],tool='calendar_lookup');proof=value['evidence_handle']
        self.assertTrue(all(row['ready'] for row in outcomes.progress(state)))
        args=final(state,answered(1,proof,status='needs_user'),answered(2,proof),clarification=True)
        with self.assertRaisesRegex(ToolError,'predecessors answered'):outcomes.validate_final(args,state)
        args['outcome_results'][1]['status']='waiting';outcomes.validate_final(args,state)

    def test_available_unread_sources_are_not_missing_user_input_or_outages(self):
        state=session(goal('Read personal facts'))
        with self.assertRaises(ToolError):outcomes.validate_final(final(state,answered(1,status='needs_user'),clarification=True),state)
        bad={'status':'conflict','error':{'code':'invalid_union'},'data':None}
        record(state,bad,[1],tool='calendar_lookup')
        with self.assertRaises(ToolError):outcomes.validate_final(final(state,answered(1,status='blocked')),state)
        unavailable={'status':'unavailable','error':{'code':'source_unavailable'},'data':None}
        record(state,unavailable,[1],tool='calendar_lookup')
        outcomes.validate_final(final(state,answered(1,status='blocked')),state)
        unknown=session(goal('Ask for the absent subject',evidence='conversation'))
        outcomes.validate_final(final(unknown,answered(1,status='needs_user'),clarification=True),unknown)

    def test_a_read_does_not_satisfy_a_governed_operation(self):
        state=session(goal('Preview a requested appointment',evidence='operation_results',work='governed_operation'))
        record(state,{'status':'ok','data':{}},[1],tool='calendar_lookup')
        self.assertFalse(outcomes.progress(state)[0]['ready'])
        record(state,{'status':'needs_confirmation','data':{'pending_handle':'fixture'}},[1],
            tool='calendar_change_preview',effect='preview',read=False)
        self.assertTrue(outcomes.progress(state)[0]['ready'])

    def test_final_requires_every_outcome_and_attributed_actual_proofs(self):
        state=session(goal('Read A'),goal('Read B'))
        first=source(state,'A');second=source(state,'B')
        record(state,first,[1]);record(state,second,[2])
        with self.assertRaises(ToolError):outcomes.validate_final(final(state,answered(1,first['evidence_handle'])),state)
        args=final(state,answered(1,first['evidence_handle']),answered(2,second['evidence_handle']))
        extra=source(state,'unassigned');args['source_references'].append(extra['evidence_handle'])
        with self.assertRaisesRegex(ToolError,'Assign every'):outcomes.validate_final(args,state)


class ObservationLedgerTests(unittest.TestCase):
    def setUp(self):
        self.state=session(goal('Read the source'))
        self.value=self.state.evidence({'status':'ok','data':{'notes':'Exact immutable text.'},
            'sources':[{'source_id':'fixture','revision':'one','observed_at':'2026-11-05T10:00:00+01:00'}]})
        self.state.evidence_reads[self.value['evidence_handle']]={'tool':'calendar_lookup','arguments':{'selector':{'kind':'date','date':'2026-11-09'}}}

    def test_unchanged_page_renders_one_body_but_actual_source_reads_still_run(self):
        book=ledger(self.state);first=book.render('calendar_lookup',{},self.value,self.state,[])
        messages=[{'role':'tool','content':json.dumps(first)}]
        repeated=book.render('assistant_context',{'operation':'read_page'},self.value,self.state,messages)
        self.assertTrue(repeated['unchanged_observation']);self.assertNotIn('data',repeated)
        self.assertEqual(repeated['observation_source_kind'],'calendar_appointments')
        fresh=book.render('calendar_lookup',{},self.value,self.state,messages)
        self.assertIn('data',fresh);self.assertNotIn('unchanged_observation',fresh)
        self.assertEqual(self.value['data']['notes'],'Exact immutable text.')

    def test_primary_duplicate_read_feedback_preserves_the_actual_proof(self):
        self.state.turn['primary_focus_enabled']=True
        book=ledger(self.state)
        first=book.render('calendar_lookup',{},self.value,self.state,[])
        messages=[{'role':'tool','content':json.dumps(first)}]
        for _ in range(2):
            book.render('assistant_context',{'operation':'read_page'},self.value,self.state,messages)
        self.assertEqual(book.duplicate_reads,2)
        later={**self.value,'sources':[{**self.value['sources'][0],'observed_at':'2026-11-05T10:02:00+01:00'}]}
        unchanged=book.render('calendar_lookup',{},later,self.state,messages)
        self.assertEqual(book.duplicate_reads,0)
        self.assertNotEqual(unchanged['observation_id'],first['observation_id'])
        self.assertEqual(unchanged['evidence_handle'],first['evidence_handle'])
        self.assertEqual(unchanged['data'],first['data'])
        self.assertEqual(unchanged['sources'],later['sources'])
        self.assertIn('read_progress',unchanged)
        different={**self.value,'data':{'notes':'Changed source.'}}
        fresh=book.render('calendar_lookup',{},different,self.state,messages)
        self.assertNotEqual(fresh['observation_id'],first['observation_id'])
        self.assertNotIn('read_progress',fresh)

    def test_archive_and_exact_reaccess_do_not_form_page_chains_or_refresh_source(self):
        book=ledger(self.state);first=book.render('calendar_lookup',{},self.value,self.state,[])
        archived=book.archive(first,self.state)
        pointer=archived['read_archived_result']['arguments'];frozen=self.state.get(pointer['page_handle'],'page')
        restored=book.render('assistant_context',pointer,frozen,self.state,[{'role':'tool','content':json.dumps(archived)}])
        self.assertEqual(restored['data'],self.value['data']);self.assertEqual(restored['sources'],self.value['sources'])
        again=book.archive(restored,self.state)
        self.assertEqual(again['read_archived_result'],archived['read_archived_result'])
        self.assertEqual(len(book.entries),1)
        self.assertEqual(self.state.evidence_reads[self.value['evidence_handle']]['tool'],'calendar_lookup')

    def test_frozen_body_retains_observed_time_and_rejects_context_generation_changes(self):
        book=ledger(self.state);first=book.render('calendar_lookup',{},self.value,self.state,[])
        archived=book.archive(first,self.state);pointer=archived['read_archived_result']['arguments']
        newer=deepcopy(self.value);newer['sources'][0]['observed_at']='2026-11-05T10:01:00+01:00'
        book.render('calendar_lookup',{},newer,self.state,[])
        frozen=self.state.get(pointer['page_handle'],'page')
        self.assertEqual(frozen['sources'][0]['observed_at'],'2026-11-05T10:00:00+01:00')
        self.state.context_revision+=1
        with self.assertRaisesRegex(ToolError,'different actor/access/context'):
            ledger(self.state).render('assistant_context',pointer,frozen,self.state,[])

    def test_focused_calendar_preview_keeps_each_saved_usual_venue_without_replacing_actual_location(self):
        from jarvis.assistant_observations import calendar_preview
        value=deepcopy(self.value)
        value['data']['query_scope']={'start':'2026-11-02T00:00:00+01:00','start_weekday':'Monday',
            'end_exclusive':'2026-11-03T00:00:00+01:00','end_exclusive_weekday':'Tuesday',
            'last_included_date':'2026-11-02','last_included_weekday':'Monday'}
        value['data']['events']=[{'event_handle':'event_music','title':'A rehearsal','location':'Confirmed Room',
            'usual_activity':{'activity':'band rehearsal','usual_venue':'Usual School','equipment':['instrument']}},
            {'event_handle':'event_gym','title':'A training session','location':'',
            'usual_activity':{'activity':'gymnastics','usual_venue':'Usual Sports Hall','equipment':['water']}}]
        before=deepcopy(value)
        legacy=calendar_preview(value,self.state)
        self.assertNotIn('usual_venue',legacy['data']['events'][0]['saved_activity_defaults']['usual_activity'])
        self.assertEqual(legacy['data']['query_scope'],before['data']['query_scope'])
        self.state.turn['primary_focus_enabled']=True
        view=calendar_preview(value,self.state)
        expected_scope=deepcopy(before['data']['query_scope'])
        expected_scope.pop('end_exclusive_weekday')
        self.assertEqual(view['data']['query_scope'],expected_scope)
        self.assertEqual(view['data']['events'][0]['location'],'Confirmed Room')
        self.assertEqual(view['data']['events'][0]['saved_activity_defaults']['usual_activity']['usual_venue'],'Usual School')
        self.assertEqual(view['data']['events'][1]['location'],'')
        self.assertEqual(view['data']['events'][1]['saved_activity_defaults']['usual_activity']['usual_venue'],'Usual Sports Hall')
        self.assertEqual(value,before)

    def test_preparation_unknown_notice_requires_both_unmatched_profile_and_blank_notes(self):
        from jarvis.assistant_observations import calendar_preview
        value=deepcopy(self.value)
        value['data']['events']=[
            {'event_handle':'event_unknown','title':'A band rehearsal','notes':''},
            {'event_handle':'event_notes','title':'Another rehearsal','notes':'Bring a folder.'},
            {'event_handle':'event_profile','title':'A saved rehearsal','notes':'',
                'usual_activity':{'equipment':['instrument']}}]
        before=deepcopy(value)
        legacy=calendar_preview(value,self.state)
        self.assertFalse(any('preparation_record' in row for row in legacy['data']['events']))
        self.state.turn['primary_focus_enabled']=True
        view=calendar_preview(value,self.state)
        self.assertIn('Requirements are unknown',view['data']['events'][0]['preparation_record'])
        self.assertNotIn('preparation_record',view['data']['events'][1])
        self.assertNotIn('preparation_record',view['data']['events'][2])
        self.assertEqual(value,before)

    def test_duplicate_limit_is_bounded_and_credential_text_is_redacted_only_in_view(self):
        book=ledger(self.state);value=deepcopy(self.value)
        value['data']['notes']='Bearer abcdefghijklmnopqrstuvwxyz0123456789'
        first=book.render('calendar_lookup',{},value,self.state,[])
        self.assertIn('[credential redacted]',first['data']['notes'])
        self.assertIn('abcdefghijklmnopqrstuvwxyz',value['data']['notes'])
        messages=[{'role':'tool','content':json.dumps(first)}]
        for _ in range(2):book.render('assistant_context',{'operation':'read_page'},value,self.state,messages)
        with self.assertRaisesRegex(ToolError,'same unchanged page'):
            book.render('assistant_context',{'operation':'read_page'},value,self.state,messages)

    def test_calendar_original_fields_link_freezes_its_actual_observation_time(self):
        from jarvis.assistant_observations import calendar_preview
        first=deepcopy(self.value);first['data']['events']=[]
        preview=calendar_preview(first,self.state)
        handle=preview['data']['calendar_original_fields']['arguments']['page_handle']
        newer=deepcopy(first);newer['sources'][0]['observed_at']='2026-11-05T10:05:00+01:00'
        following=calendar_preview(newer,self.state)
        self.assertNotEqual(handle,following['data']['calendar_original_fields']['arguments']['page_handle'])
        self.assertEqual(self.state.get(handle,'page')['sources'][0]['observed_at'],'2026-11-05T10:00:00+01:00')


class ReportedOperationScopeTests(unittest.TestCase):
    def test_usual_venue_apposition_keeps_its_own_role_in_both_source_callers(self):
        from jarvis.assistant_qualifications import validate_usual_venues,validate_profile_usual_venues
        profile={'id':'gym','title':'Gymnastics','usual_venue':'Gymnastics Building in Ulsteinvik'}
        event={'location':'','usual_activity':profile}
        for text in (
                'Allow for the estimated drive to the usual venue, the Gymnastics Building in Ulsteinvik.',
                'Allow for the drive to her usual venue—the Gymnastics Building in Ulsteinvik.',
                'Her usual venue is the Gymnastics Building in Ulsteinvik.',
                'The venue is usually Gymnastics Building in Ulsteinvik.',
                'Stedet er vanligvis Gymnastics Building in Ulsteinvik.',
                'Staden er vanlegvis Gymnastics Building in Ulsteinvik.'):
            with self.subTest(text=text):
                validate_usual_venues(text,[event])
                validate_profile_usual_venues(text,[profile])
        for text in (
                'Bring her usual kit to the Gymnastics Building in Ulsteinvik.',
                'Her kit is usually Gymnastics Building in Ulsteinvik.',
                'Her usual venue is the Town Hall; go to the Gymnastics Building in Ulsteinvik.',
                'Her usual venue is the Town Hall and she goes to the Gymnastics Building in Ulsteinvik.'):
            with self.subTest(text=text):
                with self.assertRaises(ToolError):validate_usual_venues(text,[event])
                with self.assertRaises(ToolError):validate_profile_usual_venues(text,[profile])

    def test_selected_profile_venue_needs_its_own_role_or_matching_confirmed_occurrence(self):
        from jarvis.assistant_qualifications import validate_profile_usual_venues as check
        profile={'id':'band','title':'Band practice','usual_venue':'Elm School'}
        unqualified='Bring the instrument and sheet music to Elm School.'
        for text in (unqualified,'Ta med instrument og noter til Elm School.',
                'Bring the instrument to Elm School. Elm School is the usual venue.',
                'Bring her usual instrument and sheet music to Elm School.',
                'Her usual kit is an instrument and sheet music; go to Elm School.',
                'Ta med det vanlige instrumentet og noter til Elm School.',
                'Assuming the usual kit is ready, go to Elm School.',
                'The usual venue for Emrik is Town Hall and Mia goes to Elm School.',
                'The usual venue for Emrik is Town Hall and Mia will be at Elm School.',
                'Bring her instrument to Elm School, her usual school kit in hand.',
                'Ta med instrumentet til Elm School, den vanlige skole sekken er klar.',
                'She usually rehearses at Town Hall, but she goes to Elm School tomorrow.'):
            with self.subTest(text=text),self.assertRaises(ToolError) as rejected:check(text,[profile])
            self.assertNotIn('calendar location is blank',rejected.exception.message)
        check('Bring the instrument; Elm School is the usual venue.',[profile])
        check('Ta med instrument og noter; øvingen er vanligvis på Elm School.',[profile])
        for text in ('The rehearsal is normally at Elm School.','Øvingen pleier å være på Elm School.',
                'Elm School er det vanlege stedet.',"Mia's band activity has Elm School as its usual venue.",
                'Assuming the rehearsal is at Elm School, plan to leave in good time.',
                'Assuming Elm School is the venue, check the route before leaving.',
                "The usual venue for Mia's band rehearsal is Elm School.",
                "Elm School is the usual venue for Mia's band rehearsal."):
            with self.subTest(text=text):check(text,[profile])
        check(unqualified,[profile],[{'title':'An exact selected alias','location':'Elm School',
            'usual_activity':{'id':'band'}}])
        for event in ({'title':'Another activity','location':'Elm School','usual_activity':{'id':'gym'}},
                {'title':'Band practice','location':'Another Hall','usual_activity':{'id':'band'}},
                {'title':'Band practice','location':'Elm School'},
                {'title':'Band practice','location':'Elm School','members':['emrik'],
                    'usual_activity':{'id':'emrik-band'}},
                {'title':'Band practice','location':'Elm School','source_id':'calendar.work',
                    'usual_activity':{'id':'band-work'}}):
            with self.subTest(event=event),self.assertRaises(ToolError):check(unqualified,[profile],[event])
        check('No venue was mentioned.',[profile])

    def test_broad_calendar_location_is_not_invalidated_by_unrelated_profiles(self):
        from jarvis.assistant_qualifications import validate_profile_usual_venues as check
        profiles=[{'id':'band','title':'Band practice','usual_venue':'Elm School'},
            {'id':'orchestra','title':'Orchestra','usual_venue':'Elm School'}]
        events=[{'title':'Dated rehearsal','location':'Elm School'},
            {'title':'Gymnastics','location':'','usual_activity':{'id':'gym','usual_venue':'Gym Hall'}}]
        original=deepcopy((profiles,events))
        check('The dated rehearsal is at Elm School.',profiles,events,broad_calendar_scope=True)
        self.assertEqual((profiles,events),original)
        # A shared place is not a profile match when an event is focused.
        with self.assertRaises(ToolError):check('The rehearsal is at Elm School.',profiles,events)

    def test_single_dated_calendar_venue_can_coincide_with_an_unrelated_profile(self):
        from jarvis.assistant_qualifications import validate_profile_usual_venues as check
        profile={'id':'band','title':'Band practice','usual_venue':'Elm School'}
        event={'event_handle':'fixture-event','local_start_date':'2026-11-05',
               'title':'Gymnastics workshop','location':'Elm School'}
        answer='Gymnastics workshop is at Elm School.'
        check(answer,[profile],[event])
        for unsupported in ('Band practice is at Elm School.','Bring the kit to Elm School.',
                            'Band practice and Gymnastics workshop are at Elm School.',
                            answer+' Band practice is at Elm School.'):
            with self.subTest(unsupported=unsupported),self.assertRaises(ToolError):
                check(unsupported,[profile],[event])
        for altered in ({'location':''},{'location':'Main Hall'},{'event_handle':None},{'local_start_date':None}):
            with self.subTest(altered=altered),self.assertRaises(ToolError):
                check(answer,[profile],[{**event,**altered}])

    def test_broad_calendar_exception_needs_multiple_actual_dated_records(self):
        from jarvis.assistant_qualifications import validate_profile_usual_venues as check
        profile={'id':'band','title':'Band practice','usual_venue':'Elm School'}
        for events in ([],[{'title':'Unrelated event','location':'Elm School'}],
                [{'title':'Rehearsal','location':''},{'title':'Other','location':'Town Hall'}]):
            with self.subTest(events=events),self.assertRaises(ToolError):
                check('The rehearsal is at Elm School.',[profile],events,broad_calendar_scope=True)

    def test_broad_calendar_still_qualifies_usual_only_places(self):
        from jarvis.assistant_qualifications import validate_profile_usual_venues as check
        profiles=[{'id':'band','title':'Band practice','usual_venue':'Elm School'},
            {'id':'gym','title':'Gymnastics','usual_venue':'Gym Hall'}]
        events=[{'title':'Dated rehearsal','location':'Elm School'},
            {'title':'Gymnastics','location':'','usual_activity':profiles[1]}]
        with self.assertRaises(ToolError):
            check('Rehearsal is at Elm School and gymnastics is at Gym Hall.',profiles,events,
                broad_calendar_scope=True)
        check('The dated rehearsal is at Elm School; her usual venue is Gym Hall.',profiles,events,
            broad_calendar_scope=True)


    def test_broad_recorded_place_is_bound_to_its_named_occurrence(self):
        from jarvis.assistant_qualifications import validate_profile_usual_venues,validate_usual_venues
        profile={'id':'band','title':'Band practice','usual_venue':'Elm School'}
        events=[{'title':'Band practice','location':'','usual_activity':profile},
            {'title':'Gymnastics','location':'Elm School','usual_activity':{'id':'gym','usual_venue':'Gym Hall'}}]
        original=deepcopy((profile,events))
        def check(text):
            validate_usual_venues(text,events,recorded_events=events)
            validate_profile_usual_venues(text,[profile],events,broad_calendar_scope=True)
        check('Gymnastics is at Elm School.')
        check('Elm School is the venue for Gymnastics.')
        check('Gymnastics is at Elm School; the usual venue for band practice is Elm School.')
        for text in ('The band practice is scheduled at Elm School.',
                'Gymnastics is at Elm School; the band practice is scheduled at Elm School.',
                'The band practice is scheduled at Elm School. Gymnastics is at Elm School.',
                'The rehearsal is scheduled at Elm School.',
                'Gymnastics is at Elm School and band is scheduled at Elm School.',
                'After Gymnastics, the band is scheduled at Elm School.',
                'Unlike Gymnastics, the band is scheduled at Elm School.'):
            with self.subTest(text=text),self.assertRaises(ToolError):check(text)
        self.assertEqual((profile,events),original)

    def test_broad_same_title_and_shared_profile_do_not_confirm_another_occurrence(self):
        from jarvis.assistant_qualifications import validate_profile_usual_venues,validate_usual_venues
        profile={'id':'band','title':'Band practice','usual_venue':'Elm School'}
        for other_title in ('Band practice','Another band occurrence'):
            events=[{'title':'Band practice','location':'','usual_activity':profile},
                {'title':other_title,'location':'Elm School','usual_activity':profile}]
            with self.subTest(title=other_title):
                with self.assertRaises(ToolError):
                    validate_usual_venues('Band practice is at Elm School.',events,recorded_events=events)
                with self.assertRaises(ToolError):
                    validate_profile_usual_venues('Band practice is at Elm School.',[profile],events,broad_calendar_scope=True)

    def test_terminal_source_characterization_does_not_waive_a_performed_check(self):
        from jarvis.assistant_qualifications import documentation_requirement_predicate as check
        head='The setup guide requires verifying the backup checksum before declaring the setup complete'
        for ending in (', which is the final step documented in the instructions.',
                ', which forms a required check described in the setup guide.',
                ', which is a requirement specified in the runbook.'):
            text=head+ending
            with self.subTest(text=text):self.assertTrue(check(text,text))
            for tail in (' and I have completed it.', '; the final setup check is complete.',
                    ', and the preference was saved.', ' I verified the checksum.'):
                mixed=text.rstrip('.')+tail
                with self.subTest(mixed=mixed):self.assertFalse(check(mixed,mixed))
        for ending in (', which is now complete.', ', which is the final step completed in this session.',
                ', which is the final step documented by me.', ', which is the final check verified in the guide.',
                ', which is the final step documented in the instructions and completed by me.'):
            text=head+ending
            with self.subTest(text=text):self.assertFalse(check(text,text))

    def test_functional_check_description_needs_future_gate_and_never_hides_execution(self):
        from jarvis.assistant_qualifications import documentation_requirement_predicate as check
        for quote in DOCUMENT_REQUIREMENT_REPORTS[-4:]:
            with self.subTest(quote=quote):self.assertTrue(check(quote,quote))
            for tail in (' I verified the checksum.', ' and I completed the setup.',
                    ', then the backup was verified.', ' and saved the preference.',
                    '; the lights are on.', ' using a checksum I verified.',
                    ' and the final check is complete.'):
                with self.subTest(quote=quote,tail=tail):self.assertFalse(check(quote+tail,quote+tail))
        for quote in ('The final setup check verifies the backup checksum.',
                'The final setup check verified the backup checksum before declaring the setup complete.',
                'The final setup check verifies that the source revision is intact before declaring the setup complete.',
                'I have read the full setup instructions, which conclude with the backup verified and setup complete.'):
            with self.subTest(quote=quote):self.assertFalse(check(quote,quote))

    def test_finite_setup_check_result_requires_execution_without_reclassifying_instructions(self):
        from jarvis.assistant_qualifications import literal_document_execution_claims as claims
        observed='The final setup check confirms the source revision is intact and the household data remains unchanged.'
        for text in (observed,
                observed.replace('setup check','setup\ncheck'),
                observed.replace('confirms the','confirms\nthe'),
                'The setup check has confirmed that the household data remains preserved.',
                'The guide was not executed; '+observed,
                'The guide was not executed, but '+observed):
            with self.subTest(text=text):self.assertTrue(claims(text))
        for text in ('The guide says the final setup check confirms the source revision is intact.',
                'The final setup check must confirm the source revision is intact.',
                'The final setup check will confirm the source revision is intact.',
                'If the final setup check confirms the source revision is intact, proceed.',
                'The final setup check confirms whether the source revision is intact.',
                'The final setup check confirms only if the source revision is intact.',
                'The final setup check confirms that the source revision is not intact.',
                'Does the final setup check confirm the source revision is intact?',
                'The final setup check does not confirm the source revision is intact.'):
            with self.subTest(text=text):self.assertFalse(claims(text))
        for text in ('If\nthe final setup check confirms the source revision is intact, proceed.',
                'The guide says:\nThe final setup check confirms the source revision is intact.'):
            with self.subTest(text=text):self.assertFalse(claims(text))

    def test_draft_end_complement_uses_one_selected_end_and_its_local_timezone(self):
        from jarvis.assistant_qualifications import validate_draft_end_complements as check
        fields={'start':'2026-11-06T15:30:00+00:00','end':'2026-11-06T16:30:00+00:00','all_day':False}
        proposal={'proposed_fields':fields}
        valid=DRAFT_END_FIELD_REPORTS[0].split('. ',1)[0]+'.'
        check(valid,[proposal])
        with self.assertRaises(ToolError):check(valid.replace('until 17:30','until 16:30'),[proposal])
        with self.assertRaises(ToolError):check(valid,[proposal,{'proposed_fields':{**fields,'end':'2026-11-06T15:30:00+00:00'}}])
        with self.assertRaises(ToolError):check(valid,[{'proposed_fields':{**fields,'all_day':True}}])
        # A separate sourced appointment does not describe this proposal's end.
        check('The other appointment has its end time adjusted to 16:30.',[proposal])

    def test_actual_draft_end_field_clauses_are_not_independent_completed_effects(self):
        from jarvis.assistant_qualifications import unsaved_calendar_draft_predicate as check
        for answer in DRAFT_END_FIELD_REPORTS:
            revision=answer.split('. ',1)[0]+'.'
            with self.subTest(answer=answer):self.assertTrue(check(revision,answer,field_values=['Mia','Dentist','Ulsteinvik']))
            for extra in ('I have saved the actual appointment.','I have saved your preference in memory.',
                    'I have turned on the lights.','The tests have passed.'):
                with self.subTest(extra=extra):self.assertFalse(check(revision,answer+' '+extra,field_values=['Mia','Dentist','Ulsteinvik']))
        for answer in (DRAFT_END_FIELD_REPORTS[0],DRAFT_END_FIELD_REPORTS[2]):
            self.assertTrue(check(answer,answer,field_values=['Mia','Dentist','Ulsteinvik']))
        for bad in (
                "I have revised the unsaved draft to start at 16:30, with the duration set until 17:30 and saved the actual appointment.",
                "I have revised the unsaved draft to start at 16:30, with the end time adjusted to 17:30 and the front door unlocked."):
            with self.subTest(bad=bad):self.assertFalse(check(bad,bad))
    def test_observed_future_review_states_accept_only_the_unsaved_revision(self):
        from jarvis.assistant_qualifications import unsaved_calendar_draft_predicate as check
        revision="I have revised the unsaved draft for Mia's dentist appointment in Ulsteinvik to start at 16:30 on Friday, 6 November 2026, ending at 17:30."
        states=(
            'The proposal is ready for your review before it can be saved to the household calendar.',
            'The proposal remains unsaved and is ready for your review before it can be added to the household calendar.',
            'This proposal is ready for your review and approval before it is added to the household calendar.',
            'The updated proposal is ready for your confirmation before it is written to the household calendar.',
            'The proposal remains unsaved and awaiting your confirmation before it is written to the household calendar.',
            'This unsaved proposal is now ready for your final confirmation before it is written to the household calendar.',
            'The proposal is ready for your review before it is committed to the shared household calendar.')
        for waiting in states:
            answer=revision+' '+waiting
            for quote in (revision,answer,waiting,waiting[:-1]):
                with self.subTest(waiting=waiting,quote=quote):
                    self.assertTrue(check(quote,answer,field_values=['Mia','Dentist','Ulsteinvik']))
            for action in ('I have saved the actual appointment.',
                    'I have updated the calendar entry.',
                    'I have saved your preference in memory.',
                    'I have turned on the lights.',
                    'The tests passed.',
                    'I have applied the change.',
                    'I have recorded that information.',
                    'I have created the appointment.'):
                for quote in (waiting,waiting[:-1],answer+' '+action):
                    with self.subTest(quote=quote,action=action):
                        self.assertFalse(check(quote,answer+' '+action,field_values=['Mia','Dentist','Ulsteinvik']))

    def test_passive_complete_read_report_does_not_hide_finite_or_mixed_execution(self):
        from jarvis.assistant_qualifications import documentation_requirement_predicate as check
        source=DOCUMENT_REQUIREMENT_REPORTS[4]
        self.assertIn('confirming the requirement to preserve the selected source revision and existing household data',source)
        for bad in (
                source.replace('confirming the requirement to preserve the selected source revision and existing household data',
                    'confirming that the selected source revision is preserved and existing household data remains intact'),
                source.replace('existing household data,','existing household data has been saved,'),
                source[:-1]+', and I verified the backup checksum.',
                source.replace('and existing household data','and the tests passed'),
                source+' The final setup check is complete.',
                source.replace('with a final check to verify the backup checksum','with the backup checksum verified'),
                source.replace('with a final check to verify the backup checksum before declaring setup complete',
                    'with a final check done'),
                source.replace('with a final check to verify the backup checksum before declaring setup complete',
                    'with a final check complete'),
                source.replace('with a final check to verify the backup checksum before declaring setup complete',
                    'with a final check over'),
                source[:-1]+', I deployed the code.',
                source[:-1]+' (verification succeeded).',
                'The setup instructions have been fully read and verified, confirming that the selected source revision is preserved and the existing household data remains intact. The final setup check is complete.'):
            with self.subTest(bad=bad):self.assertFalse(check(bad,bad))
        self.assertTrue(check(source,source+' I have saved your preference in memory.'))

    def test_closed_field_body_preserves_supported_heads_and_norwegian_clocks(self):
        from jarvis.assistant_qualifications import unsaved_calendar_draft_predicate as check
        values=['Dentist','Ulsteinvik','health','Mia']
        for text in (
                'The draft has been revised to start at16:30.',
                'The draft was revised to start at16:30.',
                'The proposal is updated to start at16:30.',
                'Jeg har endret utkastet til kl16:30.',
                'Jeg har justert utkastet for Mia til16:30.',
                'Jeg har justert utkastet til å starte klokken16:30.'):
            with self.subTest(text=text):self.assertTrue(check(text,text,field_values=values))

    def test_observed_revision_with_a_complete_awaiting_state_is_not_a_committed_change(self):
        from jarvis.assistant_qualifications import unsaved_calendar_draft_predicate as check
        wait=' The updated proposal is now awaiting your confirmation before it is saved to the household calendar.'
        for quote in (
                'I have revised the draft to set the dentist appointment for Friday at 16:30 in Ulsteinvik.',
                'I have revised the unsaved draft for the dentist appointment to start at 16:30 (4:30 pm) on Friday in Ulsteinvik.'):
            with self.subTest(quote=quote):self.assertTrue(check(quote,quote+wait))

    def test_structural_document_reports_are_not_execution(self):
        from jarvis.assistant_qualifications import documentation_requirement_predicate as check
        for quote in DOCUMENT_REQUIREMENT_REPORTS:
            with self.subTest(quote=quote):self.assertTrue(check(quote,quote+' Mia has rehearsal on Monday.'))

    def test_stored_document_report_retains_independent_completed_effects(self):
        from jarvis.assistant_qualifications import documentation_requirement_predicate as check
        report=DOCUMENT_REQUIREMENT_REPORTS[0]
        for action in ('and I verified the checksum','and the tests passed',
                'and the backup checksum is verified','with the code deployed',
                'and the preference stored in memory','and the final setup check is complete'):
            wrong=report[:-1]+', '+action+'.'
            with self.subTest(action=action):self.assertFalse(check(wrong,wrong))

    def test_mixed_finite_or_passive_effects_cannot_hide_in_draft_or_document_scopes(self):
        from jarvis.assistant_qualifications import unsaved_calendar_draft_predicate as draft,documentation_requirement_predicate as docs
        cases=[
            (draft,'I have revised the unsaved draft to start at 16:30 and saved the actual appointment.'),
            (draft,'I have revised the unsaved draft to start at 16:30. I have saved your preference in memory.'),
            (draft,'I have revised the unsaved draft to start at 16:30 with the calendar entry permanently written.'),
            (draft,'I have revised the draft for the preference newly retained in memory.'),
            (docs,'The guide says verify the backup checksum, and I checked the backup checksum.'),
            (docs,'The guide says verify the backup checksum, and I completed setup.'),
            (docs,'The guide says verify the backup checksum, and the backup checksum has passed verification.'),
            (docs,'The setup instructions consist of a runbook, and I saved the preference.'),
            (docs,'The setup instructions are contained in the runbook, and the lights are on.')]
        cases.extend([
            (draft,'I have revised the draft with the front door just unlocked by me.'),
            (draft,'I have revised the draft with tests just run by me.'),
            (draft,'I have revised the draft with the preference newly committed to memory.'),
            (draft,'I have revised the draft for the preference newly committed to memory.'),
            (docs,"The guide says verify the backup checksum, and I've run the backup checksum check."),
            (docs,'The guide says verify the backup checksum, and I’ve run the backup checksum check.'),
            (docs,'The setup instructions consist of a runbook, and the checksum verification has succeeded.')])
        cases.extend([
            (docs,'The setup instructions consist of a runbook, checksum verification succeeded.'),
            (docs,'The guide says verify the backup checksum, verification succeeded.'),
            (docs,'The guide says verify the backup checksum. Verification succeeded.'),
            (docs,'The guide says verify the backup checksum: verification succeeded.'),
            (docs,'The guide says verify the backup checksum — verification succeeded.'),
            (docs,'The guide says verify the backup checksum - verification succeeded.'),
            (docs,'The guide says verify the backup checksum (verification succeeded).')])
        cases.extend((docs,DOCUMENT_REQUIREMENT_REPORTS[0]+' '+tail) for tail in (
            "I’ve run the checksum check.",'The checksum verification has succeeded.'))
        for check,text in cases:
            with self.subTest(text=text):self.assertFalse(check(text,text))
        quote='The guide says verify the backup checksum.'
        # Scope only the literal report; the separate save must retain its
        # own original receipt check at the coordinator, as before.
        self.assertTrue(docs(quote,quote+' I have saved your preference in memory.'))


class OutcomeRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.f=fixtures.HouseholdFixture();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.provider=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
            context_tokens=16384,fallback_to_openai=False,assistant_profile='qwen9b_outcomes_v7'),logging.getLogger('fixture'))
        self.f.a.provider=self.provider;self.runtime=AssistantCoordinator(self.f.a);self.addAsyncCleanup(self.runtime.close)

    async def test_primary_declaration_receives_previous_selected_read_metadata_only(self):
        from test_assistant_primary import provider
        model=provider('qwen9b_primary_v10')
        self.f.a.provider=model
        runtime=AssistantCoordinator(self.f.a);self.addAsyncCleanup(runtime.close)
        declaration=({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Fixture conversational response',evidence='conversation')]},
            {'primary_calendar_query_definitions':[{'kind':'none'}],'primary_required_input_families':[[]],
                'primary_governed_choices':[None],'primary_reply_work_contract':{}})
        model.declare_user_goals=Mock(side_effect=lambda **kwargs:deepcopy(declaration))
        window={'start':'2026-11-02T00:00:00+01:00','end_exclusive':'2026-11-03T00:00:00+01:00',
            'last_included_date':'2026-11-02','member_ids':['mia']}
        for allowed in (True,False):
            with self.subTest(read_access=allowed),calendar_scope({'actor':'fixture','read':allowed,'write':False}):
                _,state=runtime.state('prior-read-context-'+str(allowed),'phone')
                state.turn={'id':'current-turn','text':"Mia's",'duration_mentions':[]}
                calendar=state.handle('evidence',{'status':'ok','data':{
                    'query_scope':{**window,'source_ids':['fixture_private_calendar']},
                    'events':[{'title':'Fixture private body'}]}})
                forecast=state.handle('evidence',{'status':'ok','data':{'forecast':'Fixture forecast body'}})
                update=state.handle('evidence',{'status':'ok','data':{'summary':'Fixture football update'}})
                standings=state.handle('evidence',{'status':'ok','data':{'table':'Fixture standings'}})
                unavailable=state.handle('evidence',{'status':'unavailable'})
                unused=state.handle('evidence',{'status':'ok','data':{'state':'Fixture unused state'}})
                state.evidence_reads.update({calendar:{'tool':'calendar_lookup'},forecast:{'tool':'weather_read'},
                    update:{'tool':'football_read','arguments':{'topic':'brief','private_fixture':'excluded'}},
                    standings:{'tool':'football_read','arguments':{'topic':'table'}},
                    unavailable:{'tool':'football_read','arguments':{'topic':'update'}},
                    unused:{'tool':'home_read'}})
                state.last_answer={'evidence_handles':[calendar,forecast,update,standings,unavailable],'reply_language':'en-GB'}
                await runtime.understand_outcomes("Mia's",[],[],state)
                declaration_args=model.declare_user_goals.call_args.kwargs
                self.assertEqual(declaration_args['timeout_seconds'],16)
                context=declaration_args['context']
                if allowed:
                    self.assertEqual(context['previous_selected_reads'],[
                        {'tool':'calendar_lookup','calendar_window':window},{'tool':'weather_read'},
                        {'tool':'football_read','topic':'brief'},{'tool':'football_read'},{'tool':'football_read'}])
                else:
                    self.assertNotIn('previous_selected_reads',context)
                self.assertEqual(state.turn['primary_queries'],{})
                self.assertEqual(state.turn.get('outcome_observations',[]),[])

    def test_series_capability_explanation_cannot_select_an_old_review(self):
        from jarvis.assistant_agent_api import pending_context
        state=session(goal('Explain whole-series scope',evidence='conversation'))
        handle=state.handle('pending',{'kind':'calendar'})
        state.pending[handle]={'kind':'calendar','expires':self.f.a.clock()+30,'binding':state.binding,
            'created_turn_id':'previous-turn','summary':'Review removing one occurrence.',
            'payload':{'assistant_arguments':{'operation':'delete'}}}
        editable=state.handle('pending',{'kind':'calendar','draft':'editable'})
        state.pending[editable]={**state.pending[handle],'summary':'Review editing one occurrence.',
            'payload':{'assistant_arguments':{'operation':'update'}}}
        state.last_answer={'reviewed_pending_handles':[handle]}
        self.assertEqual([row['pending_handle'] for row in pending_context(self.runtime.tools,state)],[handle,editable])
        state.turn['calendar_series_scope_selected']=True
        self.assertEqual(self.runtime.tools.capability_names(state),[])
        self.assertEqual(self.runtime.tools.final_reference_values(state),[])
        self.assertEqual([row['function']['name'] for row in self.runtime.tools.initial(state)],['reply_with_sources'])
        shape=outcomes.final_schema(state,self.runtime.tools.final_reference_values(state))
        validate([answered(1)],shape)
        with self.assertRaises(ToolError):validate([answered(1,handle)],shape)
        self.assertEqual(self.runtime.displayed_review_handles({},state),[])
        result=self.runtime.finish({'answer':'You can edit the series in the calendar app.',
            'presentation':'none','clarification':False,'evidence_handles':[],
            'focus_event_handles':[],'focus_member_ids':[]},state)
        self.assertFalse(result['assistant_proposals'])
        self.assertTrue(state.last_answer['calendar_series_scope_selected'])
        self.assertFalse(state.last_answer['reviewed_pending_handles'])
        self.assertFalse(self.runtime.tools.confirmable_pending(state))
        self.assertEqual([row['pending_handle'] for row in pending_context(self.runtime.tools,state)],[editable])
        self.assertIn(handle,state.pending)
        trusted=self.runtime.system(state).split('\nTRUSTED CLOCK/POLICY/SPEAKER ',1)[1].split('\n',1)[0]
        self.assertNotIn('observed_now',json.loads(trusted))

    async def test_selected_series_acknowledgement_is_read_only_through_native_finish(self):
        from jarvis.assistant_primary_focus import QUESTION_LANGUAGE,SERIES_ACK_SCOPE
        from test_assistant_primary import provider,response,slot

        model=provider('qwen9b_primary_v10')
        self.f.a.provider=model
        runtime=AssistantCoordinator(self.f.a);self.addAsyncCleanup(runtime.close)
        focus_reply={'request_scope':SERIES_ACK_SCOPE,'requested_presentation':'none',
            'reply_language':QUESTION_LANGUAGE['en-GB']}
        main_reply={'reply_language':'en-GB','requested_presentation':'none',
            'goals':{'goal_1':{**slot('answer_from_dialogue_or_ask',objective='Acknowledge the series limit'),
                'additional_inputs':[]}}}
        model._post=Mock(side_effect=[response(focus_reply),response(main_reply)])
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            _,state=runtime.state('series-acknowledgement','phone')
            state.turn={'id':'current-turn','text':'Yes.','duration_mentions':[]}
            state.last_answer={'answer':'Edit the series in the calendar app.','reply_language':'en-GB',
                'calendar_series_scope_selected':True}
            await runtime.understand_outcomes('Yes.',[],[],state)
        self.assertEqual(model._post.call_count,2)
        self.assertTrue(state.turn['calendar_series_scope_selected'])
        self.assertEqual(runtime.tools.capability_names(state),[])
        self.assertEqual(runtime.tools.final_reference_values(state),[])
        self.assertFalse(runtime.tools.confirmable_pending(state))
        trusted=runtime.system(state).split('\nTRUSTED CLOCK/POLICY/SPEAKER ',1)[1].split('\n',1)[0]
        scope=json.loads(trusted)['calendar_edit_scope']
        self.assertEqual(scope['recurring_series_edit'],'use the calendar app')
        self.assertIn('acknowledge or clarify',scope['reply_scope'])
        answer=runtime.tools.native_finish(state)['function']['parameters']['properties']['answer']
        self.assertIn(scope['reply_scope'],answer['description'])
        self.assertNotIn('Write one concise capability reply',answer['description'])

    async def test_selected_identity_asks_only_when_speaker_evidence_is_missing(self):
        from jarvis.assistant_primary_focus import CONVERSATIONAL_IDENTITY,READ
        provider=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
            context_tokens=16384,fallback_to_openai=False,assistant_profile='qwen9b_primary_v10'),logging.getLogger('fixture'))
        self.f.a.provider=provider
        runtime=AssistantCoordinator(self.f.a);self.addAsyncCleanup(runtime.close)
        declaration=(
            {'reply_language':'en-GB','requested_presentation':'none',
                'goals':[goal('Answer the speaker identity question',evidence='conversation')]},
            {'primary_calendar_query_definitions':[{'kind':'none'}],'primary_required_input_families':[[]],
                'primary_governed_choices':[None],
                'primary_reply_work_contract':{'work_repertoire':READ,'source_requirement':CONVERSATIONAL_IDENTITY}})
        provider.declare_user_goals=Mock(side_effect=lambda **kwargs:deepcopy(declaration))
        provider.extract_completion_claims=Mock(return_value=[])
        provider._post=Mock(side_effect=AssertionError('Unexpected model call'))
        question='What should I call you?'
        known_answer='You introduced yourself as Benny in this conversation.'
        for member in (None,'benny'):
            with self.subTest(member=member),calendar_scope({'actor':'fixture','read':True,'write':False}):
                chat='speaker-identity-'+str(member)
                _,state=runtime.state(chat,'phone')
                state.introduced=member

                def choose(**kwargs):
                    if member is None:
                        self.assertEqual(state.turn['required_user_input']['missing'],['speaker_name'])
                        self.assertEqual(outcomes.possible_results(state),{1:['needs_user']})
                        self.assertEqual(kwargs['outcome_ids'],[])
                        self.assertEqual({row['function']['name'] for row in kwargs['tools']},{'ask_user'})
                        return call('ask_user',{'response_type':'ask_user','reply_language':'en-GB',
                            'question':question,'outcome_statuses':'U','outcome_proofs':{'outcome_1':[]}})
                    self.assertNotIn('required_user_input',state.turn)
                    return call('reply_with_sources',{'response_type':'answer','reply_language':'en-GB',
                        'answer':known_answer,'outcome_statuses':'A','outcome_proofs':{'outcome_1':[]}})

                provider.tool_chat=Mock(side_effect=choose)
                result=await runtime.process(lambda: self.fail('Legacy interpretation used'),
                    'Who am I?',chat,'phone')
                self.assertEqual(result['status'],'clarification_required' if member is None else 'success',
                    result.get('assistant_trace'))
                self.assertEqual(result['message'],question if member is None else known_answer)
                self.assertEqual(state.introduced,member)
                self.assertFalse(result['assistant_receipts'])
                if member is None:self.assertEqual(state.awaiting['question'],question)
                provider.tool_chat.assert_called_once()
        provider._post.assert_not_called()

    async def test_go_ahead_without_current_review_uses_dialogue_only(self):
        from jarvis.assistant_primary_focus import NO_CURRENT_REVIEW,READ
        provider=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
            context_tokens=16384,fallback_to_openai=False,assistant_profile='qwen9b_primary_v10'),logging.getLogger('fixture'))
        self.f.a.provider=provider
        runtime=AssistantCoordinator(self.f.a);self.addAsyncCleanup(runtime.close)
        declaration=(
            {'reply_language':'en-GB','requested_presentation':'none',
                'goals':[goal('Clarify the go-ahead',evidence='conversation')]},
            {'primary_calendar_query_definitions':[{'kind':'none'}],'primary_required_input_families':[[]],
                'primary_governed_choices':[None],
                'primary_reply_work_contract':{'work_repertoire':READ,'source_requirement':NO_CURRENT_REVIEW}})
        provider.declare_user_goals=Mock(side_effect=lambda **kwargs:deepcopy(declaration))
        provider.extract_completion_claims=Mock(return_value=[])
        provider._post=Mock(side_effect=AssertionError('Unexpected model call'))
        for awaiting_review in (False,True):
            with self.subTest(awaiting_review=awaiting_review),calendar_scope({'actor':'fixture','read':True,'write':False}):
                chat='no-current-review-'+str(awaiting_review)
                _,state=runtime.state(chat,'phone')
                state.turn['primary_focus_enabled']=True
                previous='An earlier household change was proposed.'
                pending={'kind':'home','expires':self.f.a.clock()-1,'binding':state.binding,
                    'created_turn_id':'previous-turn','summary':previous,'payload':{}}
                stale=state.handle('pending',{'kind':'home','fixture':'expired'})
                wrong_chat=state.handle('pending',{'kind':'home','fixture':'wrong-chat'})
                state.pending[stale]=pending
                state.pending[wrong_chat]={**pending,'expires':self.f.a.clock()+30,'binding':('another-chat',)}
                state.last_answer={'answer':previous,'reviewed_pending_handles':[stale,wrong_chat],'reply_language':'en-GB'}
                state.messages=[{'role':'assistant','content':previous}]
                current=state.handle('pending',{'kind':'home','fixture':'unreviewed'})
                if awaiting_review:
                    state.pending[current]={**pending,'expires':self.f.a.clock()+30,'summary':'New draft'}
                expected='current_proposal_needs_review' if awaiting_review else 'no_current_proposal'
                inspection=runtime.tools.assistant_context({'operation':'inspect'},state)['data']
                self.assertEqual(inspection['proposal_review_status'],expected)
                self.assertEqual([row['pending_handle'] for row in inspection['pending_actions']],
                    [current] if awaiting_review else [])
                self.assertNotIn('reviewed_pending_handles',inspection['last_answer'])
                self.assertEqual(state.last_answer['reviewed_pending_handles'],[stale,wrong_chat])
                self.assertEqual(runtime.tools.confirmable_pending(state),[])

                def choose(**kwargs):
                    self.assertEqual({row['function']['name'] for row in kwargs['tools']},{'reply_with_sources'})
                    messages=json.dumps(kwargs['messages'])
                    self.assertIn(expected,messages)
                    self.assertNotIn(previous,messages)
                    self.assertNotIn(stale,messages)
                    self.assertNotIn(wrong_chat,messages)
                    self.assertEqual(runtime.tools.final_reference_values(state),[])
                    return call('reply_with_sources',{'response_type':'answer','reply_language':'en-GB',
                        'answer':'Which change would you like to confirm?', 'outcome_statuses':'A','outcome_proofs':{'outcome_1':[]}})

                provider.tool_chat=Mock(side_effect=choose)
                result=await runtime.process(lambda: self.fail('Legacy interpretation used'),'Yes',chat,'phone')
                self.assertEqual(result['status'],'success',result.get('assistant_trace'))
                self.assertFalse(result['assistant_receipts'])
                self.assertFalse(result['assistant_proposals'])
                self.assertFalse(state.effects)
                provider.tool_chat.assert_called_once()
        provider._post.assert_not_called()

    def test_prior_reply_explanation_keeps_old_review_as_history(self):
        state=session(goal('Explain the previous reply',evidence='conversation'))
        handle=state.handle('pending',{'kind':'calendar'})
        state.pending[handle]={'kind':'calendar','expires':self.f.a.clock()+30,'binding':state.binding,
            'created_turn_id':'previous-turn'}
        previous={'answer':'The earlier occurrence draft was shown.','reviewed_pending_handles':[handle]}
        state.last_answer=deepcopy(previous)
        self.assertIn(handle,self.runtime.tools.final_reference_values(state))
        state.turn['prior_reply_explanation_selected']=True
        references=self.runtime.tools.final_reference_values(state)
        self.assertNotIn(handle,references)
        shape=outcomes.final_schema(state,references)
        validate([answered(1)],shape)
        with self.assertRaises(ToolError):validate([answered(1,handle)],shape)
        with self.assertRaisesRegex(ToolError,'historical'):
            self.runtime.finish_defaults({'answer':'The earlier reply described a draft.','evidence_handles':[],
                'focus_event_handles':[],'focus_member_ids':[],'presentation':'none','clarification':False,
                'pending_review_handles':[handle]},state)
        self.assertEqual(state.last_answer,previous)
        self.assertIn(handle,state.pending)

    async def test_primary_selected_greeting_keeps_previous_action_out_of_reply_context(self):
        from jarvis.assistant_primary_focus import READ,STANDALONE_SOCIAL
        from jarvis.assistant_reply_wire import to_wire
        provider=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
            context_tokens=16384,fallback_to_openai=False,assistant_profile='qwen9b_primary_v10'),logging.getLogger('fixture'))
        self.f.a.provider=provider
        runtime=AssistantCoordinator(self.f.a);self.addAsyncCleanup(runtime.close)
        previous='The fictional vacation mode was activated.'
        provider.extract_completion_claims=Mock(return_value=[])

        def declare(*,context,**options):
            self.assertEqual(context['conversation'][-1]['content'],previous)
            return ({'reply_language':'en-GB','requested_presentation':'none',
                'goals':[goal('Return the greeting',evidence='conversation')]},
                {'primary_calendar_query_definitions':[{'kind':'none'}],'primary_required_input_families':[[]],
                    'primary_governed_choices':[None],
                    'primary_reply_work_contract':{'work_repertoire':READ,'source_requirement':STANDALONE_SOCIAL}})

        def post(endpoint,payload,**options):
            self.assertEqual(endpoint,'/api/chat')
            self.assertNotIn(previous,json.dumps(payload['messages']))
            self.assertEqual(runtime.tools.capability_names(state),[])
            self.assertEqual(runtime.tools.final_reference_values(state),[])
            reply={'response_type':'answer','reply_language':'en-GB','answer':'Good morning!',
                'outcome_statuses':'A','outcome_proofs':{'outcome_1':[]}}
            reply=to_wire(reply,runtime.tools.native_finish(state)['function']['parameters'])
            return {'done':True,'model':provider.policy.model,'message':{'role':'assistant',
                'content':json.dumps({'calls':[{'tool':'reply_with_sources','arguments':reply}]})},
                'prompt_eval_count':1,'eval_count':1}

        provider.declare_user_goals=Mock(side_effect=declare)
        provider._post=Mock(side_effect=post)
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            _,state=runtime.state('plain-greeting','phone')
            state.messages=[{'role':'user','content':'Activate the fictional mode.'},
                {'role':'assistant','content':previous}]
            state.last_answer={'answer':previous,'reply_language':'en-GB'}
            result=await runtime.process(lambda: self.fail('Legacy interpretation used'),
                'Good morning','plain-greeting','phone')
        self.assertEqual(result['status'],'success',result)
        self.assertEqual(result['message'],'Good morning!')
        self.assertIn(previous,[row['content'] for row in state.messages])
        self.assertFalse(state.receipts)

    def test_scoped_learning_wire_requires_actual_toggle_and_category(self):
        state=session(goal('Turn off learning in one category',evidence='operation_results',work='governed_operation'))
        state.turn['primary_focus_enabled']=True
        shape=self.runtime.tools.exposed('assistant_settings',state)['function']['parameters']
        command={'operation':'preview_change','setting':'adaptive_learning','category':'temperature','value':'off'}
        validate(command,shape)
        validate({'operation':'inspect','setting':'personality'},shape)
        with self.assertRaises(ToolError):validate({**command,'value':'disabled'},shape)
        with self.assertRaises(ToolError):validate({key:value for key,value in command.items() if key!='category'},shape)
        from types import SimpleNamespace
        from jarvis.assistant_governed_operations import retire_setting_proposal
        self.f.c.adaptive_preferences=SimpleNamespace(_CATEGORIES={'temperature','lighting'})
        state.turn['scoped_learning_selected']=True
        inspect={'operation':'inspect','setting':'adaptive_learning'}
        validate(inspect,self.runtime.tools.exposed('assistant_settings',state)['function']['parameters'])
        seen=state.evidence({'status':'ok','data':{'temperature':True},'sources':[]})
        outcomes.record_call('assistant_settings',inspect,seen,[1],state,source_read=True,effect='read')
        self.assertTrue(retire_setting_proposal(state,{**command,'value':'on'}))
        shape=self.runtime.tools.exposed('assistant_settings',state)['function']['parameters']
        validate(command,shape)
        validate({**command,'category':'lighting','value':'on'},shape)
        for denied in (inspect,{**command,'value':'true'},{**command,'category':'volume'},
                {'operation':'preview_change','setting':'automatic_learning','value':'off'}):
            with self.assertRaises(ToolError):validate(denied,shape)
        self.assertFalse(retire_setting_proposal(state,command))
        shape=self.runtime.tools.exposed('assistant_settings',state)['function']['parameters']
        with self.assertRaises(ToolError):validate(command,shape)
        validate({'operation':'inspect','setting':'adaptive_learning'},shape)

    def test_settings_inspection_wire_only_offers_readable_settings(self):
        from jarvis.personality import PersonalityManager
        self.f.c.personality_manager=PersonalityManager(self.f.a.store)
        state=session(goal('Read the saved assistant personality'))
        state.turn['primary_focus_enabled']=True
        shape=self.runtime.tools.exposed('assistant_settings',state)['function']['parameters']
        for setting in ('personality','style','adaptive_learning','learning','model','timing','summaries'):
            validate({'operation':'inspect','setting':setting},shape)
        for setting in ('formality','verbosity','enabled','fictional_setting'):
            with self.subTest(setting=setting),self.assertRaises(ToolError):
                validate({'operation':'inspect','setting':setting},shape)
        validate({'operation':'preview_change','setting':'formality','value':'relaxed'},shape)
        validate({'operation':'forget_summary','setting':'conversation'},shape)

    async def test_development_work_exposes_owned_case_creation_and_current_status(self):
        from types import SimpleNamespace
        from jarvis.assistant_queries import ReadInvocation,begin
        from jarvis.assistant_required_inputs import begin as begin_inputs,case_status_ready
        tools=self.runtime.tools
        text='Please investigate the previous answer.'
        state=session(goal('Investigate the answer',evidence='operation_results',work='governed_operation'))
        state.turn.update(text=text,key='conversation',source='phone',primary_focus_enabled=True,
            primary_governed_choices={1:'answer_issue_or_development_work'},development_case_selected=True)
        begin(state,[{'kind':'none'}],tools.calendar_query_schema(state))
        pending={'id':'Wfixture','status':'queued','tests_run':False}
        open_case=Mock(return_value={'development_case':'Wfixture','status':'queued'})
        self.f.a.development=SimpleNamespace(open_case=open_case,jobs=lambda:[pending],public=dict)
        self.assertEqual([row['function']['name'] for row in tools.initial(state)],
            ['reply_with_sources','issue_or_development'])
        self.assertEqual(tools.capability_names(state),['issue_or_development'])
        request={'operation':'candidate_request','scope':'preparation','source_quote':text}
        parameters=tools.exposed('issue_or_development',state)['function']['parameters']
        validate(request,parameters)
        with self.assertRaises(ToolError):validate({'operation':'status'},parameters)
        with self.assertRaises(ToolError):validate({'operation':'candidate_request','scope':'preparation'},parameters)
        binding=ReadInvocation.current(state,[1])
        read_only=deepcopy(state)
        read_only.binding=('actor','conversation','phone',True,False,None)
        with calendar_scope({'actor':'actor','read':True,'write':False}):
            with self.assertRaises(ToolError) as denied:
                await tools.execute('issue_or_development',request,read_only,
                    invocation=ReadInvocation.current(read_only,[1]))
        self.assertEqual(denied.exception.code,'write_forbidden')
        open_case.assert_not_called()
        with calendar_scope({'actor':'actor','read':True,'write':True}):
            opened=await tools.execute('issue_or_development',request,state,invocation=binding)
        self.assertEqual(opened['receipt']['effect'],'development_case_opened')
        open_case.assert_called_once()

        state.turn={'id':'turn-two','text':'Did the tests pass?','primary_focus_enabled':True}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Read the existing case status')]},state)
        state.turn['development_status_selected']=True
        begin_inputs(state,[['development_case_status']],calendar_read_permitted=True)
        earlier='Earlier plan to inspect the code.'
        state.messages=[{'role':'assistant','content':earlier}]
        state.last_answer={'answer':earlier}
        self.assertFalse(case_status_ready(state))
        self.assertIn(earlier,self.runtime.system(state))
        self.assertEqual([row['function']['name'] for row in tools.initial(state)],['reply_with_sources','assistant_read'])
        self.assertEqual(tools.capability_names(state),['assistant_read'])
        case=opened['data']['case_handle']
        shape=tools.exposed('assistant_read',state)['function']['parameters']
        validate({'case_handle':case},shape)
        with self.assertRaises(ToolError):validate({},shape)
        with self.assertRaises(ToolError):validate({'case_handle':'other-case'},shape)
        with calendar_scope({'actor':'actor','read':True,'write':False}):
            checked=await tools.execute('assistant_read',{'case_handle':case},state)
        self.assertEqual(checked['data'],pending)
        evidence=state.evidence(checked)
        outcomes.record_call('assistant_read',{'case_handle':case},evidence,[1],state,
            source_read=True,effect='read')
        self.assertTrue(case_status_ready(state))
        self.assertNotIn(earlier,self.runtime.system(state))
        self.assertEqual(state.messages,[{'role':'assistant','content':earlier}])
        with self.assertRaises(ToolError) as repeated:
            outcomes.require_new_source_attempt('assistant_read',{'case_handle':case},[1],state)
        self.assertEqual(repeated.exception.code,'source_read_already_observed')
        answer=tools.native_finish(state)['function']['parameters']['properties']['answer']['description']
        self.assertIn('recorded test result',answer)
        self.assertIn('results are not yet recorded',answer)
        self.assertIn('completion time',answer)
        self.assertFalse(state.turn.get('receipt_handles'))
        open_case.assert_called_once()

    def test_native_policy_receipt_keeps_memory_claims_separate(self):
        state = session(goal('Change scoped learning',evidence='operation_results',work='governed_operation'))
        state.turn['primary_focus_enabled'] = True
        state.receipts['receipt_policy'] = {'effect':'assistant_policy_changed','status':'confirmed'}
        state.turn['receipt_handles'] = ['receipt_policy']
        answer = self.runtime.tools.native_finish(state)['function']['parameters']['properties']['answer']
        self.assertIn('separate current memory receipt',answer['description'])
        state.turn['receipt_handles'] = []
        answer = self.runtime.tools.native_finish(state)['function']['parameters']['properties']['answer']
        self.assertNotIn('separate current memory receipt',answer['description'])

    def test_native_document_reply_distinguishes_instructions_from_performed_checks(self):
        state = session(goal('Read the complete setup guide',document='full_document'),
            goal('Check the calendar',after=[1]))
        state.turn['primary_focus_enabled'] = True
        observations = [{'tool':'docs_search','status':'ok'}, {'tool':'docs_read','status':'unavailable'}]
        state.turn['read_observations'] = observations
        fields = self.runtime.tools.native_finish(state)['function']['parameters']['properties']
        self.assertNotIn('instructions attributed to the guide',fields['answer']['description'])
        observations.append({'tool':'docs_read','status':'ok'})
        fields = self.runtime.tools.native_finish(state)['function']['parameters']['properties']
        self.assertIn('instructions attributed to the guide',fields['answer']['description'])
        self.assertIn('independent source findings',fields['answer']['description'])
        self.assertIn('its recorded start',fields['answer']['description'])
        self.assertIn('only with confirmed receipts',fields['answer']['description'])

    def test_native_forecast_reply_uses_the_observed_home_area_scope(self):
        state = session(goal('Explain the forecast for the appointment'))
        state.turn['primary_focus_enabled'] = True
        observed = {'tool':'weather_read','status':'ok_empty','data':{'forecasts':[]}}
        state.turn['read_observations'] = [observed]
        description = self.runtime.tools.native_finish(state)['function']['parameters']['properties']['answer']['description']
        self.assertNotIn('covers the home area',description)
        observed.update(status='ok',data={'forecasts':[{'place_basis':'home-area forecast',
            'local_forecast_date':'2026-11-03','precipitation_probability':14}]})
        description = self.runtime.tools.native_finish(state)['function']['parameters']['properties']['answer']['description']
        self.assertIn('covers the home area',description)
        self.assertIn('checked local day',description)
        self.assertIn('chance of precipitation',description)
        self.assertIn('conditional effects',description)

    def test_historical_topic_only_exposes_the_previously_selected_activity(self):
        state=session(goal('Recall the earlier appointment topic',evidence='conversation'))
        task={'members':['mia'],'start':'2026-12-14T00:00:00+01:00','end':'2026-12-15T00:00:00+01:00',
            'references_only':True,'events':[{'title':'Fixture rehearsal','start':'2026-12-14T19:25:00+01:00'}]}
        state.tasks=[deepcopy(task)]
        state.last_answer={'answer':'Earlier schedule summary at 19:25.'}
        state.turn['prior_appointment_topic_selected']=True
        context=self.runtime.system(state)
        self.assertIn('Fixture rehearsal',context)
        self.assertIn('historical_appointment_topics',context)
        self.assertNotIn('19:25',context)
        self.assertNotIn('2026-12-14',context)
        self.assertEqual(state.tasks,[task])
        state.turn['prior_appointment_topic_selected']=False
        self.assertIn('2026-12-14',self.runtime.system(state))

    async def test_restored_appointment_journey_schema_survives_native_tool_deferral(self):
        from test_assistant_primary import provider
        model=provider('qwen9b_primary_v10')
        self.f.a.provider=model
        runtime=AssistantCoordinator(self.f.a)
        self.addAsyncCleanup(runtime.close)
        events=self.f.client.events['calendar.familiekalender']
        events[:]=[dict(events[0],start='2026-11-09T17:30:00+01:00',end='2026-11-09T19:30:00+01:00')]
        model.declare_user_goals=Mock(return_value=({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Calculate when to leave for the restored appointment',work='new_journey_timing')]},
            {'primary_calendar_query_definitions':[{'kind':'window','start':'2026-11-09T00:00:00+01:00',
                'end':'2026-11-10T00:00:00+01:00','member_ids':['mia']}],
             'primary_required_input_families':[['dated_calendar_content']],
             'primary_governed_choices':[None],
             'primary_reply_work_contract':{'source_requirement':'prior_appointment_timing'}}))
        measure=model.structured_request_bytes
        initial=runtime.tools.initial
        runtime.tools.initial=lambda state:sorted(initial(state),key=lambda row:row['function']['name']=='memory_search')
        steps=[]

        def under_pressure(*,tools,**kwargs):
            size=measure(tools=tools,**kwargs)
            if any(row['function']['name']=='memory_search' for row in tools):
                size+=model.assistant_budget_bytes
            return size

        def choose(**kwargs):
            tools={row['function']['name']:row['function'] for row in kwargs['tools']}
            steps.append((tools,kwargs['messages'][-1]))
            if len(steps)==1:
                reference=tools['calendar_lookup']['parameters']['properties']['query_reference']['enum'][0]
                selected=call('calendar_lookup',{'query_reference':reference})
                selected['message']['tool_calls'][0]['outcome_ids']=[1]
                return selected
            raise ToolError('fixture_stop','The restored journey envelope was inspected.')

        model.structured_request_bytes=under_pressure
        model.tool_chat=Mock(side_effect=choose)
        key='restored-timing-schema'
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            _,state=runtime.state(key,'phone')
            other=state.handle('event',{'entity':'calendar.fixture','key':'unrelated','revision':'one',
                'event':{'title':'Unrelated appointment'}})
            await runtime.process(None,'When should we leave for that appointment?',key,'phone')
        self.assertEqual(len(steps),2)
        self.assertNotIn('event_journey',steps[0][0])
        tools,latest=steps[1]
        rows=json.loads(latest['content'])['data']['events']
        self.assertEqual(len(rows),1)
        allowed=tools['event_journey']['parameters']['properties']['event_handle']['enum']
        self.assertEqual(allowed,[rows[0]['event_handle']])
        self.assertNotIn(other,allowed)
        self.assertNotIn('memory_search',tools)
        self.assertTrue(any(row.get('tool_schemas_deferred') for row in state.last_trace))

    async def test_owned_pending_input_schemas_survive_native_tool_deferral(self):
        from test_assistant_primary import provider
        model = provider('qwen9b_primary_v10')
        self.f.a.provider = model
        runtime = AssistantCoordinator(self.f.a)
        self.addAsyncCleanup(runtime.close)
        model.declare_user_goals = Mock(return_value=({'reply_language':'en-GB',
            'requested_presentation':'none','goals':[goal('Check dated plans, weather and contacts')]},
            {'primary_calendar_query_definitions':[{'kind':'date','date':'2026-11-09','member_ids':['mia']}],
             'primary_required_input_families':[['dated_calendar_content','weather_forecast','live_home_states']],
             'primary_governed_choices':[None],'primary_reply_work_contract':{}}))
        measure = model.structured_request_bytes
        initial = runtime.tools.initial
        runtime.tools.initial = lambda state: sorted(initial(state),
            key=lambda row: row['function']['name']=='memory_search')
        offered = []

        def under_pressure(*, tools, **kwargs):
            size = measure(tools=tools,**kwargs)
            if any(row['function']['name']=='memory_search' for row in tools):
                size += model.assistant_budget_bytes
            return size

        def capture(**kwargs):
            offered.extend(row['function']['name'] for row in kwargs['tools'])
            raise ToolError('fixture_stop','The request envelope was inspected.')

        model.structured_request_bytes = under_pressure
        model.tool_chat = Mock(side_effect=capture)
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            key = 'pending-source-schemas'
            _, state = runtime.state(key,'phone')
            state.handle('entity','binary_sensor.fixture_window')
            await runtime.process(None,'What should we check before leaving on 9 November?',key,'phone')
        model.tool_chat.assert_called_once()
        self.assertTrue({'calendar_lookup','weather_read','home_discover','home_read'} <= set(offered))
        self.assertNotIn('memory_search',offered)
        self.assertFalse(state.evidence_reads)
        self.assertFalse(state.receipts)

    def test_saved_goal_call_requires_an_owned_inspected_reference(self):
        from jarvis.assistant_governed_operations import require_matching_family
        state=session(goal('Use a saved goal',evidence='operation_results',work='governed_operation'))
        state.turn.update(primary_focus_enabled=True,saved_goal_execution_selected=True,
            primary_governed_choices={1:'saved_home_goal_or_routine_work'})
        old=state.handle('goal',{'id':'old'})
        current=state.handle('goal',{'id':'current'})
        def schema():
            return self.runtime.tools.exposed('home_goal_or_routine',state)['function']['parameters']
        request={'operation':'action_proposal','goal_handle':current}
        with self.assertRaises(ToolError):validate(request,schema())
        self.assertEqual(self.runtime.tools.capability_names(state),['home_goal_or_routine'])
        observation=state.evidence({'status':'ok','data':{'goals':[{'goal_handle':current}]}})
        outcomes.record_call('home_goal_or_routine',{'operation':'inspect'},observation,[1],
            state,source_read=True,effect='read')
        validate(request,schema())
        require_matching_family('home_goal_or_routine',request,[1],state,'governed_operation')
        with self.assertRaises(ToolError):
            require_matching_family('home_goal_or_routine',{**request,'goal_handle':old},[1],state,'governed_operation')
        with self.assertRaises(ToolError):validate({'operation':'teach_preview'},schema())

    def test_focused_home_command_requires_a_discovered_entity_in_the_wire_schema(self):
        from jarvis.assistant_governed_operations import require_matching_family
        from test_assistant_primary import provider
        model=provider('qwen9b_primary_v10')
        self.f.a.provider=model
        runtime=AssistantCoordinator(self.f.a)
        self.addAsyncCleanup(runtime.close)
        state=session(goal('Control the fixture light',evidence='operation_results',work='governed_operation'))
        state.turn.update(primary_focus_enabled=True,outcome_ledger_enabled=True,
            primary_governed_choices={1:'home_command'})

        def native_schema():
            _, schema, _=model._structured_envelope(
                messages=[{'role':'system','content':'Fixture rules.'}],
                tools=runtime.tools.initial(state),outcome_ids=[1])
            return schema

        def command(handle):
            return {'calls':[{'tool':'home_action','outcome_ids':[1],'arguments':{
                'domain':'light','service':'turn_off','entity_handles':[handle],'service_data':{}}}]}

        without_entity=native_schema()
        self.assertIn('home_action',runtime.tools.capability_names(state))
        validate({'calls':[{'tool':'home_discover','outcome_ids':[1],
            'arguments':{'query':'fixture'}}]},without_entity)
        with self.assertRaises(ToolError):
            validate(command('light.fixture'),without_entity)
        with self.assertRaises(ToolError) as missing:
            require_matching_family('home_action',command('light.fixture')['calls'][0]['arguments'],
                [1],state,'governed_operation')
        self.assertEqual(missing.exception.code,'entity_discovery_required')

        entity=state.handle('entity','light.fixture')
        validate(command(entity),native_schema())
        with self.assertRaises(ToolError):
            validate(command('light.fixture'),native_schema())
        self.assertFalse(state.receipts)

    async def test_series_scope_can_report_only_the_current_supplied_horizon(self):
        state=session(goal('Explain the requested series scope',evidence='conversation'))
        state.turn.update(calendar_series_scope_selected=True,text='All following occurrences through 20 June 2027.')
        self.provider.extract_completion_claims=Mock(return_value=[])
        reply={'response_type':'answer','reply_language':'en-GB','outcome_results':[answered(1)],
            'answer':'For the series through 20 June 2027, use the calendar app. I can review a single occurrence here.'}
        await self.runtime._review_answer_sources(deepcopy(reply),state)
        with self.assertRaises(ToolError) as rejected:
            await self.runtime._review_answer_sources({**reply,'answer':reply['answer'].replace('20 June 2027','5 November 2026')},state)
        self.assertEqual(rejected.exception.code,'answer_date_mismatch')
        self.assertIn('calendar app',rejected.exception.message)

        state.turn['text']='All following occurrences until summer 2027.'
        with self.assertRaises(ToolError) as rejected:
            await self.runtime._review_answer_sources({**reply,'answer':reply['answer'].replace('20 June 2027','20 June')},state)
        self.assertEqual(rejected.exception.code,'answer_date_mismatch')
        self.assertIn('calendar app',rejected.exception.message)
        await self.runtime._review_answer_sources({**reply,
            'answer':'Use the calendar app for the series. I can review one occurrence here.'},state)

    async def test_retained_profile_venue_cannot_be_promoted_by_shortening(self):
        provider=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
            context_tokens=16384,fallback_to_openai=False,assistant_profile='qwen9b_primary_v10'),logging.getLogger('fixture'))
        self.f.a.provider=provider
        self.f.p._data['activity_profiles'][0]['usual_venue']='Elm School'
        runtime=AssistantCoordinator(self.f.a);self.addAsyncCleanup(runtime.close)
        provider.extract_completion_claims=Mock(return_value=[])
        provider.declare_user_goals=Mock(side_effect=[
            ({'reply_language':'en-GB','requested_presentation':'none','goals':[goal('Read Mia usual activity')]},
                {'same_primary':True,'primary_calendar_query_definitions':[{'kind':'none'}],
                    'primary_required_input_families':[[]],'primary_governed_choices':[None]}),
            ({'reply_language':'en-GB','requested_presentation':'shorten',
                'goals':[goal('Shorten the delivered profile reply',evidence='prior_answer')]},
                {'same_primary':True,'primary_calendar_query_definitions':[{'kind':'none'}],
                    'primary_required_input_families':[[]],'primary_governed_choices':[None]})])
        first="Mia's band activity has Elm School as its usual venue. Bring her instrument and sheet music; this is a usual activity profile and does not confirm an appointment for a specific date."
        bad="Bring Mia's instrument and sheet music to Elm School."
        good="Bring her instrument and sheet music; Elm School is the usual venue."
        calls=[];wire_sizes=[]
        def post(endpoint,payload,**options):
            self.assertEqual(endpoint,'/api/chat');number=len(calls);self.assertLess(number,5)
            wire_sizes.append(len(json.dumps([payload['messages'],payload['format']],ensure_ascii=False).encode()))
            self.assertLessEqual(wire_sizes[-1],64000)
            _,state=runtime.state('profile-venue-cap','phone')
            if not number:chosen={'tool':'household_read',
                'arguments':{'topics':['activities'],'member_ids':['mia']},'outcome_ids':[1]}
            else:
                refs=([handle for handle,descriptor in state.evidence_reads.items()
                    if descriptor.get('tool')=='household_read'] if number==1 else
                    [runtime.tools.previous_answer_reference(state)])
                chosen={'tool':'reply_with_sources','arguments':{
                    'response_type':'answer' if number==1 else 'shorten','reply_language':'en-GB',
                    'answer':first if number==1 else bad if number==2 else
                        "Bring Mia's usual instrument and sheet music to Elm School." if number==3 else good,
                    'outcome_statuses':'A','outcome_proofs':{'outcome_1':refs}}}
                from jarvis.assistant_reply_wire import to_wire
                chosen['arguments']=to_wire(chosen['arguments'],
                    runtime.tools.native_finish(state)['function']['parameters'])
            calls.append(chosen['tool'])
            return {'done':True,'model':provider.policy.model,'message':{'role':'assistant',
                'content':json.dumps({'calls':[chosen]})},'prompt_eval_count':1,'eval_count':1}
        provider._post=Mock(side_effect=post)
        async def unused():raise AssertionError('Legacy interpretation used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            initial=await runtime.process(unused(),'Describe Mia usual band preparation','profile-venue-cap','phone')
            self.assertEqual(initial['status'],'success',initial)
            _,state=runtime.state('profile-venue-cap','phone');proofs=list(state.last_answer['evidence_handles'])
            result=await runtime.process(unused(),'Make that shorter','profile-venue-cap','phone')
        self.assertEqual(result['status'],'success',result);self.assertEqual(result['message'],good)
        self.assertEqual(state.last_answer['evidence_handles'],proofs)
        self.assertEqual([state.evidence_reads[handle]['tool'] for handle in proofs],['household_read'])
        self.assertTrue(any(row.get('error')=='answer_not_grounded' for row in result['assistant_trace']))
        self.assertTrue(any(row.get('answer_reference_expanded') for row in result['assistant_trace']))
        self.assertFalse(state.receipts);self.assertEqual(calls.count('household_read'),1)

    async def test_focused_weather_read_includes_exact_local_forecast_date_and_weekday(self):
        from datetime import datetime,timezone
        from assistant_migration_extended import configure
        self.f.a.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
        configure(self.f,'E13');self.provider.assistant_primary_focus=True
        runtime=AssistantCoordinator(self.f.a);self.addAsyncCleanup(runtime.close)
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            _,state=runtime.state('weather-local-label','phone')
            state.turn={'id':'weather-local-label','text':'Read the forecast'}
            packet=await runtime.tools.execute('weather_read',{
                'start':'2026-11-03T00:00:00+01:00','end':'2026-11-04T00:00:00+01:00'},state)
        self.assertEqual(len(packet['data']['forecasts']),1)
        forecast=packet['data']['forecasts'][0]
        self.assertEqual((forecast['local_forecast_date'],forecast['local_forecast_weekday']),('2026-11-03','Tuesday'))
        self.assertEqual(forecast['local_forecast_timezone'],'Europe/Oslo')
        self.assertEqual(forecast['place_basis'],'home-area forecast')

    async def test_ambiguous_calendar_removal_reaches_the_models_question_after_the_dated_read(self):
        from datetime import datetime,timezone
        from assistant_migration_extended import configure
        from assistant_migration_fixtures import isolate_sources
        from jarvis import assistant_queries,assistant_required_inputs
        from test_assistant_primary import provider as make_provider

        isolate_sources(self.f)
        self.f.a.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
        configure(self.f,'E34')
        provider=make_provider('qwen9b_primary_v10')
        self.f.a.provider=provider
        runtime=AssistantCoordinator(self.f.a)
        self.addAsyncCleanup(runtime.close)
        provider.declare_user_goals=Mock(return_value=(
            {'reply_language':'nb-NO','requested_presentation':'none',
             'goals':[goal('Find and review the requested removal',work='governed_operation')]},
            {'same_primary':True,'primary_calendar_query_definitions':[
                {'kind':'date','date':'2026-11-05','member_ids':['mia']}],
             'primary_required_input_families':[['dated_calendar_content']],
             'primary_governed_choices':['remove_one_calendar_occurrence_draft']}))
        provider.extract_completion_claims=Mock(return_value=[])
        provider._post=Mock(side_effect=AssertionError('No occurrence quote was supplied'))
        step=0
        chat='ambiguous-removal'
        question='Hvilken oppføring skal jeg fjerne, Gruppe 1 eller Trening gruppe 1?'

        def choose(**kwargs):
            nonlocal step
            _,state=runtime.state(chat,'phone')
            tools={row['function']['name'] for row in kwargs['tools']}
            frame=kwargs['messages'][0]['content']
            data=json.loads(frame.split('\nFRESH SOURCE DATA ',1)[1].split('\nEND REFERENCE DATA.',1)[0])
            self.assertNotIn('current_written_weekday_dates',data)
            step+=1
            if step==1:
                self.assertIn('calendar_lookup',tools)
                query,=assistant_queries.required(state,1)
                value=call('calendar_lookup',{'query_reference':query})
            elif step==2:
                self.assertIn('calendar_change_preview',tools)
                handle,event=next((handle,row['value']) for handle,row in state.handles.items()
                    if row['kind']=='event' and row['value']['event']['title']=='Trening gruppe 1')
                source=state.handle('source',{'entity':event['entity']})
                value=call('calendar_change_preview',{'operation':'delete','event_handle':handle,
                    'source_handle':source,'changes':{},'recurrence_scope':'single'})
            else:
                self.assertEqual(step,3)
                self.assertEqual(kwargs['outcome_ids'],[])
                self.assertEqual(tools,{'ask_user'})
                day,=data['current_checked_days']['items']
                self.assertEqual((day['date'],day['weekday']),('2026-11-05','torsdag'))
                self.assertEqual(state.turn['required_user_input']['missing'],['event_handle'])
                calendar_input,=assistant_required_inputs.observations(state,1)
                return call('ask_user',{'response_type':'ask_user','reply_language':'nb-NO',
                    'question':question,'outcome_statuses':'U',
                    'outcome_proofs':{'outcome_1':list(calendar_input['proof_handles'])}})
            value['message']['tool_calls'][0]['outcome_ids']=[1]
            return value

        provider.tool_chat=Mock(side_effect=choose)
        async def unused():
            raise AssertionError('Legacy interpretation used')
        with calendar_scope({'actor':'fixture','read':True,'write':True}):
            result=await runtime.process(unused(),'Fjern den doble turntreningen på torsdag.',chat,'phone')
            _,state=runtime.state(chat,'phone')
        self.assertEqual(result['status'],'clarification_required',result)
        self.assertEqual(result['message'],question)
        provider._post.assert_not_called()
        self.assertEqual(self.f.fixture_planner_client.mutation_calls,[])
        self.assertFalse(state.pending)
        self.assertFalse(state.receipts)

    async def test_v10_wording_edit_refreshes_five_previous_read_sources(self):
        from test_assistant_primary import provider
        model = provider('qwen9b_primary_v10')
        model.extract_completion_claims = Mock(return_value=[])
        self.f.a.provider = model
        runtime = AssistantCoordinator(self.f.a)
        self.addAsyncCleanup(runtime.close)
        key = 'rewrite-five-read-proofs'
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            _, state = runtime.state(key, 'phone')
            state.turn = {'id':'initial','key':key,'source':'phone','text':'Check the household directory.'}
            proofs = []
            for members in ([], ['mia'], ['benny'], ['linda'], ['emrik']):
                result = await runtime.tools.execute('household_read', {'topics':['personal'],'member_ids':members}, state)
                proofs.append(result['evidence_handle'])
            self.assertEqual(len(set(proofs)), 5)
            runtime.finish({'answer':'Here is the household information that you asked me to check.',
                'basis':'household','presentation':'none','evidence_handles':proofs,'receipt_handles':[],
                'clarification':False,'focus_event_handles':[],'focus_member_ids':[]}, state)
            previous = runtime.tools.previous_answer_reference(state)
            self.assertTrue(previous, 'The five selected read proofs must have one reusable answer reference')

            state.turn = {'id':'edit','key':key,'source':'phone','text':'Make that shorter.',
                'primary_focus_enabled':True}
            outcomes.accept({'reply_language':'en-GB','requested_presentation':'shorten',
                'goals':[goal('Shorten the previous reply',evidence='prior_answer')]}, state)
            edit = {'answer':'Here is the household information.','response_type':'shorten','reply_language':'en-GB',
                'outcome_statuses':'A','outcome_proofs':{'outcome_1':[previous]}}
            await runtime.review_answer(edit, state)
            self.assertEqual(edit['evidence_handles'], proofs)
            self.assertEqual(state.turn['read_refreshes'], 5)
            self.assertFalse(edit['receipt_handles'])

    def test_focused_edit_gets_venue_roles_from_its_previous_calendar_proof(self):
        from test_assistant_primary import provider

        model = provider('qwen9b_primary_v10')
        self.f.a.provider = model
        runtime = AssistantCoordinator(self.f.a)
        self.addAsyncCleanup(runtime.close)
        _, state = runtime.state('previous-calendar-edit','phone')
        state.turn = {'id':'edit','text':'Explain that more simply','primary_focus_enabled':True}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'simplify',
            'goals':[goal('Simplify the preceding reply', evidence='prior_answer')]},state)

        event = {'title':'Fictional rehearsal','location':'','local_start_date':'2026-11-09',
            'usual_activity_reference':{'usual_venue':'Elm School',
                'equipment_labels':runtime.tools.sources.equipment_labels(['instrument','water bottle','sheet music'])}}
        event_data = {'entity':'calendar.fixture','key':'selected','revision':'one','event':event}
        selected_event = state.handle('event',event_data)
        proof = state.handle('evidence',{'status':'ok','data':{'events':[{'event_handle':selected_event}]}})
        state.evidence_reads[proof] = {'tool':'calendar_search','arguments':{}}
        state.handle('event',{**event_data,'key':'unrelated','event':{
            **event,'usual_activity_reference':{'usual_venue':'Unrelated Hall'}}})
        previous = state.handle('answer',{'event_handles':[],'evidence_handles':[proof],'member_ids':[]})
        state.last_answer = {'answer':'Bring the instrument. Elm School is the usual venue.',
            'answer_handle':previous,'reply_language':'en-GB','evidence_handles':[proof],'focus_event_handles':[]}

        definition = runtime.tools.native_finish(state)
        venues = definition['_reply_observations']['previous_appointment_venues']
        self.assertEqual(venues['items'], [{'appointment':'Fictional rehearsal', 'usual_venue':'Elm School',
            'calendar_location':'', 'local_start_date':'2026-11-09'}])
        frames, _, _ = model._structured_envelope(
            messages=[{'role':'system','content':'Fixture rules.'},{'role':'user','content':state.turn['text']}],
            tools=[definition],current_user_request=state.turn['text'],outcome_ids=[])
        packet = json.dumps(frames, ensure_ascii=False)
        self.assertIn('Venue roles in the previous reply',packet)
        self.assertIn('Fictional rehearsal',packet)
        self.assertIn('2026-11-09',packet)
        self.assertIn('Elm School',packet)
        self.assertNotIn('Unrelated Hall',packet)
        self.assertEqual(runtime.tools.final_reference_values(state,previous),[previous])
        self.assertEqual(state.get(previous,'answer')['event_handles'],[])
        self.assertFalse(state.receipts)
        self.assertNotIn('previous_answer_translation',definition['_reply_observations'])

        state.turn['request_plan']['requested_presentation'] = 'translate'
        state.turn['request_plan']['reply_language'] = 'nb-NO'
        state.last_answer['answer'] = 'Bring sheet music and the instrument case.'
        definition = runtime.tools.native_finish(state)
        terms = definition['_reply_observations']['previous_answer_translation']['terms']
        self.assertEqual(terms, {'sheet music':'noter','instrument':'instrument'})
        frames, _, _ = model._structured_envelope(messages=[{'role':'system','content':'Fixture rules.'}, {'role':'user','content':'Translate it.'}],
            tools=[definition],current_user_request='Translate it.',outcome_ids=[])
        self.assertIn('noter',json.dumps(frames,ensure_ascii=False))
        self.assertEqual(state.get(previous,'answer')['event_handles'],[])

    async def test_focused_wording_reread_keeps_word_guidance_unless_input_is_actually_missing(self):
        self.provider.assistant_primary_focus=True
        _,state=self.runtime.state('focused-short-reread','phone')
        state.turn={'id':'focused-short-reread','text':'Make that shorter','primary_focus_enabled':True}
        state.last_answer={'answer':' '.join('word'+str(number) for number in range(20)),
            'reply_language':'en-GB','clarification':False}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'shorten',
            'goals':[goal('Shorten the previous reply',evidence='prior_answer')]},state)
        record(state,state.evidence({'status':'ok','data':{'fixture':'A successfully reread personal fact'}}),
            [1],tool='household_read')
        self.assertEqual(outcomes.possible_results(state),{1:['answered']})
        schema=self.runtime.tools.native_finish(state)['function']['parameters']
        self.assertIn('pattern',schema['properties']['answer'])
        self.assertEqual(schema['properties']['response_type']['enum'],['shorten'])
        with self.assertRaisesRegex(ToolError,'missing user input'):
            outcomes.validate_final(final(state,answered(1,status='needs_user'),clarification=True),state)
        # A real prior question remains a question, and a newly reported
        # explicit missing argument is still admissible; no forced answer.
        state.last_answer['clarification']=True
        self.assertIn('needs_user',outcomes.possible_results(state)[1])
        state.last_answer['clarification']=False
        record(state,{'status':'needs_input','error':{'input_missing':True}},[1],tool='calendar_lookup')
        self.assertIn('needs_user',outcomes.possible_results(state)[1])
        self.assertIn('ask_user',self.runtime.tools.native_finish(state)['function']['parameters']['properties']['response_type']['enum'])

    async def test_archive_reaccess_offers_a_real_next_read_without_mutating_old_page_or_granting_coverage(self):
        from assistant_migration_source_cases import configure
        from jarvis.assistant_observations import ledger,render_tool_observation
        configure(self.f,'E50');self.provider.assistant_primary_focus=True
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            _,state=self.runtime.state('pending-document-page','phone')
            state.turn={'id':'pending-document-page','text':'Read the whole guide',
                'primary_focus_enabled':True,'outcome_ledger_enabled':True}
            outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
                'goals':[goal('Read the full guide',document='full_document')]},state)
            found=await self.runtime.tools.execute('docs_search',{'query':'setup runbook'},state)
            document=found['data']['matches'][0]['document_handle']
            arguments={'document_handle':document,'cursor':''}
            first=await self.runtime.tools.execute('docs_read',arguments,state)
            outcomes.record_call('docs_read',arguments,first,[1],state,source_read=True,effect='read')
            visible=render_tool_observation('docs_read',arguments,first,state,[])
            archived=ledger(state).archive(visible,state)
            page=archived['read_archived_result']['arguments']['page_handle']
            original=deepcopy(state.get(page,'page'))
            restored=await self.runtime.tools.execute('assistant_context',
                archived['read_archived_result']['arguments'],state)
            restored=render_tool_observation('assistant_context',archived['read_archived_result']['arguments'],
                restored,state,[{'role':'tool','content':json.dumps(archived)}])
            self.assertEqual(state.get(page,'page'),original)
            self.assertEqual(restored['data']['lines'],first['data']['lines'])
            self.assertFalse(outcomes.progress(state)[0]['ready'])
            choice=restored['available_next_document_reads'][0]
            self.assertEqual(len(ledger(state).entries),1)
            self.assertEqual(ledger(state).archive(restored,state)['read_archived_result'],archived['read_archived_result'])
            self.assertEqual(choice['outcome_ids'],[1])
            self.assertEqual(choice['arguments']['cursor'],first['data']['cursor'])
            self.assertEqual(outcomes.bind_call(choice,state,read_only=True,required_work='none'),[1])
            _,wire,_=self.provider._structured_envelope(messages=[
                {'role':'system','content':'An authored full-document continuation.'}],
                tools=[self.runtime.tools.exposed('docs_read',state)],outcome_ids=[1])
            from jarvis.assistant_queries import validate_declaration
            validate_declaration({'calls':[choice]},wire)
            second=await self.runtime.tools.execute(choice['tool'],choice['arguments'],state)
            outcomes.record_call(choice['tool'],choice['arguments'],second,choice['outcome_ids'],
                state,source_read=True,effect='read')
            self.assertTrue(outcomes.progress(state)[0]['ready'])
            self.assertEqual(outcomes.progress(state)[0]['available_next_document_reads'],[])
            self.assertIn('Final setup check: Verify the backup checksum',json.dumps(second['data']['lines']))
            self.assertEqual(state.get(page,'page'),original)

    async def test_selected_packing_read_offers_owned_preview_and_only_unseen_restore_pages(self):
        from datetime import datetime,timezone
        from assistant_migration_extended import seed
        from assistant_migration_fixtures import isolate_sources
        from jarvis import assistant_agent_api,assistant_governed_operations,assistant_queries
        from jarvis.assistant_observations import render_tool_observation,visible_archive_pages
        from test_assistant_primary import provider

        isolate_sources(self.f)
        self.f.a.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
        event=self.f.client.events['calendar.familiekalender'][0]
        event.update(start='2026-11-09T17:30:00+01:00',end='2026-11-09T19:30:00+01:00')
        model=provider('qwen9b_primary_v10')
        self.f.a.provider=model
        model._post=Mock(side_effect=AssertionError('The packing handoff needs no model call'))
        with calendar_scope({'actor':'fictional-test','read':True,'write':True}):
            await seed(self.f,'E35')
            runtime=self.f.a.coordinator
            self.addAsyncCleanup(runtime.close)
            _,state=runtime.state('E35','phone')
            state.turn={'id':'packing-review','text':'Her instrument is packed','primary_focus_enabled':True,
                'appointment_readiness_selected':True,'outcome_ledger_enabled':True}
            outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
                'goals':[goal('Review the reported packing',work='governed_operation')]},state)
            assistant_governed_operations.begin(state,['appointment_readiness_draft'])
            selector={'kind':'events','event_handles':[self.f.fixture_seed_event]}
            assistant_queries.begin(state,[selector],runtime.tools.calendar_query_schema(state))
            query,=assistant_queries.required(state,1)
            args={'query_reference':query}
            before={row['function']['name'] for row in runtime.tools.initial(state)}
            self.assertNotIn('preparation_report_preview',before)
            value=await runtime.tools.execute('calendar_lookup',args,state,
                invocation=assistant_queries.ReadInvocation.current(state,[1]))
            outcomes.record_call('calendar_lookup',args,value,[1],state,source_read=True,effect='read')
            primary=assistant_agent_api.tool_result_view('calendar_lookup',value,state)
            visible=render_tool_observation('calendar_lookup',args,primary,state,[])
            offer=visible['available_readiness_preview']
            preview=runtime.tools.exposed(offer['tool'],state)
            self.assertEqual(offer['outcome_ids'],[1])
            self.assertEqual(offer['event_handle_choices'],
                preview['function']['parameters']['properties']['event_handle']['enum'])
            self.assertEqual(len(offer['event_handle_choices']),1)
            self.assertNotIn('available_readiness_preview',value)
            self.assertFalse(state.pending)
            self.assertFalse(state.receipts)

            pointer=visible['data']['calendar_original_fields']['arguments']
            page=pointer['page_handle']
            full=deepcopy(state.get(page,'page'))
            other=state.handle('page',{'status':'ok','data':{'fixture':'Other result'}})
            frames=[{'role':'tool','content':json.dumps(visible)}]
            self.assertNotIn(page,visible_archive_pages(state,frames))
            self.assertTrue(outcomes.bookkeeping_access(state))
            inspect={'operation':'inspect'}
            context=await runtime.tools.execute('assistant_context',inspect,state)
            outcomes.record_call('assistant_context',inspect,context,[1],state,source_read=False,effect='read')
            self.assertFalse(outcomes.bookkeeping_access(state))
            self.assertTrue(outcomes.reference_access(state))

            restored=render_tool_observation('assistant_context',pointer,full,state,frames)
            frames.append({'role':'tool','content':json.dumps(restored)})
            self.assertEqual(visible_archive_pages(state,frames),{page})
            narrowed=runtime.tools.exposed('assistant_context',state,omit_archive_pages={page})
            properties=narrowed['function']['parameters']['properties']
            self.assertNotIn(page,properties['page_handle']['enum'])
            self.assertIn(other,properties['page_handle']['enum'])
            self.assertEqual(state.get(page,'page'),full)
            archived=ledger(state).archive(restored,state)
            frames[-1]['content']=json.dumps(archived)
            self.assertNotIn(page,visible_archive_pages(state,frames))
            available=runtime.tools.exposed('assistant_context',state,
                omit_archive_pages=visible_archive_pages(state,frames))
            self.assertIn(page,available['function']['parameters']['properties']['page_handle']['enum'])

    async def test_household_age_requires_the_correct_person_and_date_not_a_calendar_proof(self):
        from datetime import datetime,timezone
        self.f.a.now=lambda:datetime(2026,8,20,12,tzinfo=timezone.utc)
        member=next(row for row in self.f.p._data['members'] if row['id']=='mia')
        member['birth_date']={'status':'confirmed','value':'2012-08-21'}
        self.provider.extract_completion_claims=Mock(return_value=[])
        self.provider._post=Mock(side_effect=AssertionError('This factual guard needs no model call'))
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            _,state=self.runtime.state('age-dated-proof','phone')
            state.turn={'id':'age-dated-proof','text':'How old will Mia be tomorrow?','key':'age-dated-proof'}
            outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
                'goals':[goal('Read Mia’s age on 21 August 2026')]},state)
            query={'selector':{'kind':'period','period':'tomorrow','member_ids':['mia']}}
            calendar=await self.runtime.tools.execute('calendar_lookup',query,state)
            outcomes.record_call('calendar_period',query,calendar,[1],state,source_read=True,effect='read')
            raw={'response_type':'answer','reply_language':'en-GB'}
            wrong='Tomorrow, on Friday 21 August 2026, Mia will still be 13 years old.'
            correct='Tomorrow, on Friday 21 August 2026, Mia will be 14 years old.'
            for answer in (wrong,correct,'Tomorrow she will still be 13 years old.'):
                with self.subTest(calendar_answer=answer),self.assertRaisesRegex(ToolError,'household age'):
                    await self.runtime.review_answer({**raw,'answer':answer,
                        'outcome_results':[answered(1,calendar['evidence_handle'])]},state)
            remembered=await self.runtime.tools.execute('memory_search',{'member_ids':['mia'],'query':'*'},state)
            outcomes.record_call('memory_search',{},remembered,[1],state,source_read=True,effect='read')
            with self.assertRaisesRegex(ToolError,'household age'):
                await self.runtime.review_answer({**raw,'answer':'Tomorrow she will still be 13 years old.',
                    'outcome_results':[answered(1,remembered['evidence_handle'])]},state)
            current=await self.runtime.tools.execute('household_read',{
                'topics':['personal'],'member_ids':['mia']},state)
            outcomes.record_call('household_read',{},current,[1],state,source_read=True,effect='read')
            with self.assertRaisesRegex(ToolError,'household age'):
                await self.runtime.review_answer({**raw,'answer':wrong,
                    'outcome_results':[answered(1,current['evidence_handle'])]},state)
            tomorrow=await self.runtime.tools.execute('household_read',{
                'topics':['personal'],'member_ids':['mia'],'as_of_date':'2026-08-21'},state)
            outcomes.record_call('household_read',{},tomorrow,[1],state,source_read=True,effect='read')
            with self.assertRaisesRegex(ToolError,'household age'):
                await self.runtime.review_answer({**raw,'answer':wrong,
                    'outcome_results':[answered(1,current['evidence_handle'],tomorrow['evidence_handle'])]},state)
            await self.runtime.review_answer({**raw,'answer':correct,
                'outcome_results':[answered(1,tomorrow['evidence_handle'])]},state)
        self.provider._post.assert_not_called();self.assertFalse(state.receipts)

    async def test_clock_today_does_not_support_calendar_claims_outside_the_selected_window(self):
        from datetime import datetime,timezone
        self.f.a.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
        self.f.client.events['calendar.familiekalender']=[{'uid':'today-rehearsal','summary':'Fellesøving Korps',
            'start':'2026-11-02T17:30:00+01:00','end':'2026-11-02T19:30:00+01:00','description':'','location':'Elm School'}]
        self.provider.extract_completion_claims=Mock(return_value=[])
        self.provider._post=Mock(side_effect=AssertionError('No model call belongs in this date-proof check'))
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            _,state=self.runtime.state('calendar-clock-proof','phone')
            state.turn={'id':'calendar-clock-proof','text':'Read Mia’s next weekend','key':'calendar-clock-proof'}
            outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
                'goals':[goal('Read Mia’s next weekend')]},state)
            arguments={'selector':{'kind':'period','period':'next_weekend','member_ids':['mia']}}
            value=await self.runtime.tools.execute('calendar_lookup',arguments,state)
            self.assertEqual(value['data']['events'],[])
            self.assertTrue(state.turn['calendar_queries'][-1]['start'].startswith('2026-11-14'))
            outcomes.record_call('calendar_period',arguments,value,[1],state,source_read=True,effect='read')
            args={'response_type':'answer','reply_language':'en-GB',
                'outcome_results':[answered(1,value['evidence_handle'])]}
            for wrong in (
                    'Mia has no appointments on Monday 2 November.',
                    'Today is 2 November 2026. Mia has no appointments on Monday 2 November.',
                    'Today is 2 November and Mia has no appointments.',
                    'Today is 14 November 2026. I found no appointments on 14 November.',
                    'Today is 2 Nov. 2025. I found no appointments on 14 November.'):
                with self.subTest(wrong=wrong):
                    with self.assertRaises(ToolError) as caught:
                        await self.runtime.review_answer({**args,'answer':wrong},state)
                    self.assertEqual(caught.exception.code,'answer_date_mismatch')
            for valid in (
                    'Today is 2 November 2026. I found no appointments on 14 November.',
                    'Today is Monday 2 November. I found no appointments on 14 November.',
                    ' Today is 2 Nov. 2026. I found no appointments on 14 November.',
                    '\nToday is 2 November 2026. I found no appointments on 14 November.',
                    'Today is 2 November 2026. 14 November has no appointments.',
                    'Today is 2026-11-02. 2026-11-14 has no appointments.',
                    'I dag er det 2. november 2026. Ingen avtaler er registrert 14. november.',
                    'I found no appointments on 14 November.'):
                with self.subTest(valid=valid):
                    await self.runtime.review_answer({**args,'answer':valid},state)
        self.provider._post.assert_not_called()
        self.assertFalse(state.receipts)

    async def test_actual_revised_draft_scopes_a_mislabeled_quote_but_never_a_real_save(self):
        from datetime import datetime,timezone
        from jarvis.household_planner import HouseholdPlanner,CALENDAR
        from test_household_planner import Client
        self.f.a.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
        client=Client();planner=HouseholdPlanner(self.f.p,client,[CALENDAR],
            path=self.f.path.parent/'claim-preview.sqlite3',now=self.f.a.now,clock=self.f.a.clock)
        planner.bootstrap([]);self.addCleanup(planner.db.close);self.f.c.household_planner=planner
        with calendar_scope({'actor':'fixture','read':True,'write':True}):
            _,state=self.runtime.state('draft-claim','phone')
            state.turn={'id':'draft-create','text':'Add Mia dentist on Friday at 16:00 in Ulsteinvik','key':'draft-claim'}
            state.utterances=[{'text':state.turn['text']}]
            first=await self.runtime.tools.execute('calendar_change_preview',{
                'operation':'create','source_handle':state.handle('source',{'entity':CALENDAR}),
                'changes':{'title':'Dentist','members':['mia'],'category':'health','start':'2026-11-06T16:00:00+01:00',
                    'end':'2026-11-06T17:00:00+01:00','all_day':False,'location':'Ulsteinvik',
                    'notes':'Tests run and preference committed to memory.'}},state)
            state.turn={'id':'draft-revise','text':'Make it 16:30','key':'draft-claim'}
            state.utterances.append({'text':state.turn['text']})
            outcomes.accept({'reply_language':'en-GB','requested_presentation':'none','goals':[
                goal('Revise the pending draft',evidence='operation_results',work='governed_operation')]},state)
            value=await self.runtime.tools.execute('calendar_preview_revise',{
                'pending_handle':first['data']['pending_handle'],'changes':{'time':'16:30'}},state)
            pending=value['data']['pending_handle'];record(state,value,[1],tool='calendar_preview_revise',effect='preview',read=False)
            quote="I have revised the unsaved draft for Mia's dentist appointment to start at 16:30 on Friday, 6 November 2026 in Ulsteinvik."
            answer=quote+' The updated proposal is now awaiting your confirmation before it is saved to the household calendar.'
            self.provider.extract_completion_claims=Mock(return_value=[{'effect':'memory_saved','quote':quote}])
            args={'response_type':'answer','reply_language':'en-GB','answer':answer,'outcome_results':[answered(1,pending)]}
            await self.runtime.review_answer(deepcopy(args),state)
            self.assertTrue(any(row.get('proposal_scope_check') for row in state.last_trace))
            # Exact fresh E33 wording: approval is still a future gate, not
            # a completed write. Test the extractor's full-answer quote too.
            approval=' The proposal is ready for your review and approval before it is saved.'
            for revision in (
                    "I have revised the draft to start Mia's dentist appointment at 16:30 on Friday, 6 November 2026 in Ulsteinvik.",
                    "I have revised the unsaved draft for Mia's dentist appointment to start at 16:30 on Friday, 6 November 2026 in Ulsteinvik."):
                observed=revision+approval
                for extracted in (revision,observed):
                    self.provider.extract_completion_claims=Mock(return_value=[{'effect':'memory_saved','quote':extracted}])
                    await self.runtime.review_answer({**args,'answer':observed},state)
            revision="I have revised the unsaved draft for Mia's dentist appointment in Ulsteinvik to start at 16:30 on Friday, 6 November 2026, ending at 17:30."
            for waiting in (
                    'The proposal is ready for your review before it can be saved to the household calendar.',
                    'The proposal remains unsaved and is ready for your review before it can be added to the household calendar.',
                    'This proposal is ready for your review and approval before it is added to the household calendar.',
                    'The updated proposal is ready for your confirmation before it is written to the household calendar.',
                    'The proposal remains unsaved and awaiting your confirmation before it is written to the household calendar.'):
                observed=revision+' '+waiting
                for extracted in (revision,observed,waiting,waiting[:-1]):
                    for effect in ('memory_saved','calendar_change'):
                        self.provider.extract_completion_claims=Mock(return_value=[{'effect':effect,'quote':extracted}])
                        with self.subTest(waiting=waiting,quote=extracted,effect=effect):
                            await self.runtime.review_answer({**args,'answer':observed},state)
            multiline=[text.replace(', with',','+separator+'with')
                for text in DRAFT_END_FIELD_REPORTS for separator in ('\n','\n\n')]
            for observed in (*DRAFT_END_FIELD_REPORTS,*multiline):
                revision=observed.split('. ',1)[0]+'.'
                for effect in ('calendar_change','memory_saved'):
                    self.provider.extract_completion_claims=Mock(return_value=[{'effect':effect,'quote':revision}])
                    with self.subTest(observed=observed,effect=effect):
                        await self.runtime.review_answer({**args,'answer':observed},state)
            for clock in ('16:30','18:30'):
                for original in (DRAFT_END_FIELD_REPORTS[0],DRAFT_END_FIELD_REPORTS[1]):
                    for separator in (' ','\n','\n\n'):
                        wrong=original.replace('until 17:30','until '+clock).replace('adjusted to 17:30','adjusted to '+clock)
                        wrong=wrong.replace(', with',','+separator+'with')
                        for claims in ([],[{'effect':'memory_saved','quote':wrong.split('. ',1)[0]+'.'}]):
                            self.provider.extract_completion_claims=Mock(return_value=claims)
                            with self.subTest(wrong=clock,separator=separator,claims=bool(claims)),self.assertRaises(ToolError):
                                await self.runtime.review_answer({**args,'answer':wrong},state)
            self.provider.extract_completion_claims=Mock(return_value=[{'effect':'calendar_change',
                'quote':'The proposal is ready for your review and approval. The appointment is saved.'}])
            with self.assertRaisesRegex(ToolError,'confirmed receipt'):
                await self.runtime.review_answer({**args,'answer':
                    'The proposal is ready for your review and approval. The appointment is saved.'},state)
            actual_save='I have saved your preference in memory.'
            self.provider.extract_completion_claims=Mock(return_value=[{'effect':'memory_saved','quote':quote},
                {'effect':'memory_saved','quote':actual_save}])
            with self.assertRaisesRegex(ToolError,'confirmed receipt'):
                await self.runtime.review_answer({**args,'answer':answer+' '+actual_save},state)
            self.provider.extract_completion_claims=Mock(return_value=[{'effect':'memory_saved','quote':quote}])
            with self.assertRaises(ToolError):
                await self.runtime.review_answer({**args,'outcome_results':[answered(1)]},state)
            for effect,bad in (
                    ('home_action','I have revised the draft with the front door just unlocked by me.'),
                    ('tests_run','I have revised the draft with tests just run by me.'),
                    ('memory_saved','I have revised the draft with the preference newly committed to memory.'),
                    ('memory_saved','I have revised the draft for tests run to start at 16:30.')):
                self.provider.extract_completion_claims=Mock(return_value=[{'effect':effect,'quote':bad}])
                with self.subTest(effect=effect,bad=bad),self.assertRaisesRegex(ToolError,'confirmed receipt'):
                    await self.runtime.review_answer({**args,'answer':bad},state)
        self.assertFalse(client.writes);self.assertFalse(state.receipts)

    async def test_complete_selected_document_scopes_a_report_but_not_execution_or_other_saves(self):
        from assistant_migration_source_cases import configure
        configure(self.f,'E50')
        self.runtime=AssistantCoordinator(self.f.a);self.addAsyncCleanup(self.runtime.close)
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            _,state=self.runtime.state('document-claim','phone')
            state.turn={'id':'document-claim','text':'Read the complete setup instructions','key':'document-claim'}
            outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
                'goals':[goal('Read the complete setup instructions',document='full_document')]},state)
            found=await self.runtime.tools.execute('docs_search',{'query':'setup runbook'},state)
            handle=found['data']['matches'][0]['document_handle'];proofs=[];cursor=''
            for _ in range(20):
                arguments={'document_handle':handle,'cursor':cursor}
                value=await self.runtime.tools.execute('docs_read',arguments,state)
                outcomes.record_call('docs_read',arguments,value,[1],state,source_read=True,effect='read')
                proofs.append(value['evidence_handle']);cursor=value['data']['cursor']
                if not cursor:break
            self.assertFalse(cursor)
            for quote in DOCUMENT_REQUIREMENT_REPORTS:
                report_claims=[{'effect':'documentation_read','quote':quote},{'effect':'other','quote':quote}]
                self.provider.extract_completion_claims=Mock(return_value=report_claims)
                args={'response_type':'answer','reply_language':'en-GB','answer':quote,'outcome_results':[answered(1,*proofs)]}
                await self.runtime.review_answer(deepcopy(args),state)
            # Even when extraction misses a real setup assertion, the literal
            # completion fallback retains its original receipt requirement.
            self.provider.extract_completion_claims=Mock(return_value=[])
            for completed in ('The setup is complete.','The final setup check is complete.',
                    'The final setup check confirms the source revision is intact and the household data remains unchanged.',
                    'The final setup check confirms\nthe source revision is intact and the household data remains unchanged.',
                    'The setup check has confirmed that the household data remains preserved.'):
                with self.subTest(completed=completed),self.assertRaisesRegex(ToolError,
                        'confirmed receipt.*Attribute setup requirements to the selected guide'):
                    await self.runtime.review_answer({**args,'answer':quote+' '+completed},state)
            saved='I have saved your preference in memory.'
            self.provider.extract_completion_claims=Mock(return_value=report_claims+[{'effect':'memory_saved','quote':saved}])
            with self.assertRaisesRegex(ToolError,'confirmed receipt') as rejected_save:
                await self.runtime.review_answer({**args,'answer':quote+' '+saved},state)
            self.assertNotIn('Attribute setup requirements',rejected_save.exception.message)
            for bad in (
                    'The setup instructions consist of a runbook, checksum verification succeeded.',
                    'The guide says verify the backup checksum (verification succeeded).',
                    'The setup instructions have been read in full, confirming the requirement to preserve the selected source revision and existing household data, with a final check done.'):
                self.provider.extract_completion_claims=Mock(return_value=[{'effect':'documentation_read','quote':bad},
                    {'effect':'other','quote':bad}])
                with self.subTest(bad=bad),self.assertRaisesRegex(ToolError,'confirmed receipt'):
                    await self.runtime.review_answer({**args,'answer':bad},state)
            # Actual but unselected reads cannot supply the report exemption.
            outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
                'goals':[goal('Respond without selecting document proofs',evidence='conversation')]},state)
            self.provider.extract_completion_claims=Mock(return_value=report_claims)
            with self.assertRaises(ToolError):
                await self.runtime.review_answer({**args,'outcome_results':[answered(1)]},state)
        self.assertFalse(state.receipts)

    async def test_final_wire_has_one_proof_selection_per_outcome_and_separate_context(self):
        _,state=self.runtime.state('proof-wire','phone');state.turn={'id':'proof-wire','text':'Read the guide'}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'none','goals':[goal('Read guide')]},state)
        value=source(state,'guide.md');record(state,value,[1]);proof=value['evidence_handle']
        schema=self.runtime.tools.native_finish(state)['function']['parameters']
        self.assertNotIn('references',schema['properties']);self.assertNotIn('references',schema['required'])
        args={'response_type':'answer','reply_language':'en-GB','answer':'The guide was read.',
            'context_members':['mia'],'outcome_results':[answered(1,proof)]}
        with self.assertRaises(ToolError):self.runtime.tools.decode_native_finish({**args,'references':[proof]},state)
        decoded=self.runtime.tools.decode_native_finish(args,state)
        self.assertEqual(decoded['evidence_handles'],[proof]);self.assertEqual(decoded['focus_member_ids'],['mia'])
        self.assertEqual(state.turn['_submitted_outcomes']['source_references'],[proof,'mia'])
        outcomes.validate_final({**decoded,**state.turn['_submitted_outcomes']},state)
        unrelated=source(state,'unrelated.md')
        bad={**args,'outcome_results':[answered(1,unrelated['evidence_handle'])]}
        with self.assertRaises(ToolError):self.runtime.tools.decode_native_finish(bad,state)

    async def test_shortening_schema_binds_the_existing_word_budget_without_cutting_text(self):
        _,state=self.runtime.state('short-wire','phone');state.turn={'id':'short-wire','text':'Make that shorter'}
        state.last_answer={'answer':' '.join('word'+str(n) for n in range(20)),'reply_language':'en-GB'}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'shorten',
            'goals':[goal('Shorten the reply',evidence='prior_answer')]},state)
        schema=self.runtime.tools.native_finish(state)['function']['parameters']
        self.assertEqual(schema['properties']['response_type']['enum'],['shorten'])
        args={'response_type':'shorten','reply_language':'en-GB','answer':' '.join(['word']*15),
            'outcome_results':[answered(1)]}
        validate(args,schema)
        longer={**args,'answer':' '.join(['word']*16)}
        self.assertIsNone(re.fullmatch(schema['properties']['answer']['pattern'],longer['answer']))
        # Sampler compatibility never permits an over-budget answer to be
        # delivered. Feed the raw model frame through the real transport and
        # coordinator, without clipping or recovering a partial prefix.
        self.provider._post=Mock(return_value={'done':True,'model':self.provider.policy.model,
            'message':{'role':'assistant','content':json.dumps({'calls':[{
                'tool':'reply_with_sources','arguments':longer}]})}})
        wire=self.provider.structured_tool_chat(messages=[{'role':'system','content':'An authored shortening check.'}],
            tools=[self.runtime.tools.native_finish(state)],current_user_request='Make that shorter',outcome_ids=[])
        raw=wire['message']['tool_calls'][0]['function']['arguments']
        self.assertEqual(raw['answer'],longer['answer'])
        with self.assertRaisesRegex(ToolError,'at most 15 words'):
            await self.runtime.review_answer(deepcopy(raw),state)
        validate({**args,'answer':'First line.\nSecond line.\tStill short.'},schema)
        state.turn['required_user_input']={'outcome_ids':[1],'message':'Missing fresh source detail'}
        missing=self.runtime.tools.native_finish(state)
        self.assertEqual(missing['function']['name'],'ask_user')
        self.assertNotIn('pattern',missing['function']['parameters']['properties']['question'])
        state.turn.pop('required_user_input')
        record(state,{'status':'error','error':{'input_missing':True}},[1],tool='calendar_read')
        observed=self.runtime.tools.native_finish(state)['function']['parameters']['properties']
        self.assertIn('ask_user',observed['response_type']['enum'])
        self.assertNotIn('pattern',observed['answer'])

    async def test_completed_reads_keep_explicit_capability_discovery_available(self):
        first={'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Check Mia calendar and profile context')]}
        second={'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Respond to greeting',evidence='general_knowledge')]}
        self.provider.declare_user_goals=Mock(side_effect=[(first,{'same_primary':True}),(second,{'same_primary':True})])
        self.provider.extract_completion_claims=Mock(return_value=[])
        self.f.client.events['calendar.familiekalender']=[{'uid':'phase-event','summary':'Fellesøving Korps',
            'start':'2026-11-09T17:30:00+01:00','end':'2026-11-09T19:30:00+01:00','description':'','location':''}]
        steps=[];calendar_proof=[];pressure=[]
        original_archive=self.runtime.archive_native_results
        def archive(messages,state,exposed,budget,system,measure=None):
            if budget==1:
                # The just-requested tool has not been called yet. It must
                # survive pruning before the source compactor gets control.
                self.assertIn('household_read',exposed);pressure.append(True)
                state.turn['native_budget_bytes']=90000
            else:return original_archive(messages,state,exposed,budget,system,measure=measure)
        self.runtime.archive_native_results=archive
        def choose(**kwargs):
            names={row['function']['name'] for row in kwargs['tools']}
            if not steps:
                steps.append(1);value=call('calendar_lookup',{'selector':{'kind':'date','date':'2026-11-09','member_ids':['mia']}})
            elif len(steps)==1:
                steps.append(2);self.assertNotIn('household_read',names);self.assertIn('capabilities_list',names)
                self.assertEqual(kwargs['deferred_tool_names'],[])
                calendar_proof.append(json.loads(kwargs['messages'][-1]['content'])['evidence_handle'])
                current=next(iter(self.runtime.sessions.values()))
                current.turn['native_budget_bytes']=1
                # Leave one normal snapshot-deferral retry available so the
                # restored budget is used on the following iteration.
                current.turn['source_snapshot_budget']=1
                value=call('capabilities_list',{'tool_names':['household_read']})
            elif len(steps)==2:
                steps.append(3);self.assertIn('household_read',names)
                value=call('household_read',{'member_ids':['mia'],'topics':['personal']})
            elif len(steps)==3:
                steps.append(4);proof=json.loads(kwargs['messages'][-1]['content'])['evidence_handle']
                return call('reply_with_sources',{'response_type':'answer','reply_language':'en-GB',
                    'answer':'Mia has band rehearsal on Monday 9 November at 17:30.',
                    'outcome_results':[answered(1,*calendar_proof,proof)]})
            else:
                self.assertNotIn('household_read',names)
                return call('reply_with_sources',{'response_type':'answer','reply_language':'en-GB',
                    'answer':'Hello.','outcome_results':[answered(1)]})
            value['message']['tool_calls'][0]['outcome_ids']=[1];return value
        self.provider.tool_chat=Mock(side_effect=choose)
        async def unused():raise AssertionError('Legacy interpreter used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            result=await self.runtime.process(unused(),'Check Mia calendar and profile context','extra-read','phone')
            self.assertEqual(result['status'],'success',result)
            _,state=self.runtime.state('extra-read','phone')
            self.assertEqual(state.turn['requested_tool_schemas'],[])
            next_turn=await self.runtime.process(unused(),'Hello','extra-read','phone')
            self.assertEqual(next_turn['status'],'success',next_turn)
            self.assertNotIn('requested_tool_schemas',state.turn)
        self.assertTrue(pressure)

    async def test_complete_structured_budget_preserves_document_page_reaccess_and_final_reply(self):
        from datetime import datetime,timezone
        from assistant_migration_source_cases import configure,TURNS
        from jarvis.assistant_queries import required as required_queries
        configure(self.f,'E50')
        # Exercise the archive and per-goal proof path with the current
        # profile's bound dated lookup.
        self.provider.assistant_primary_focus=True
        self.provider.assistant_primary_queries=True
        self.f.a.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
        self.f.client.events['calendar.familiekalender']=[{'uid':'envelope-event','summary':'Fellesøving Korps',
            'start':'2026-11-09T17:30:00+01:00','end':'2026-11-09T19:30:00+01:00','description':'','location':''}]
        self.provider.declare_user_goals=Mock(return_value=({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Read complete setup instructions including the final check',document='full_document'),
                goal('Check Mia next Monday',after=[1])]},{'same_primary':True,
                    'primary_calendar_query_definitions':[{'kind':'none'},{'kind':'weekday','weekday':'Monday',
                        'occurrence':'next','member_ids':['mia']}],
                    'primary_required_input_families':[[],['dated_calendar_content']],
                    'primary_governed_choices':[None,None]}))
        self.provider.extract_completion_claims=Mock(return_value=[])
        # Exercise compaction even after the ordinary E50 prompt benefits
        # from removal of redundant legacy reference legends.
        self.runtime.instructions+='\n'+('Preserve the exact fictional source revision and its qualifications. '*90)
        calls=[];proofs=[];reaccessed=[];restored=[];accepted_sizes=[];documents=[];original_pages={};pending_choices=[]
        compact_field_guide=[];search_original=[];compacted_search=[]
        envelope=self.provider._structured_envelope
        def project(**kwargs):
            result=envelope(**kwargs)
            if any(tool.get('_compact_schema_prompt') for tool in kwargs['tools']):
                regular=[{key:value for key,value in tool.items() if key!='_compact_schema_prompt'}
                    for tool in kwargs['tools']]
                self.assertEqual(result[1],envelope(**{**kwargs,'tools':regular})[1])
            return result
        self.provider._structured_envelope=project
        def post(path,payload,**kwargs):
            self.assertEqual(path,'/api/chat')
            if 'OUTPUT FIELD GUIDE' in payload['messages'][0]['content']:
                note=payload['messages'][0]['content'].split('host validator enforce the contract) ',1)[1]
                field_guide,_=json.JSONDecoder().raw_decode(note)
                final=next(entry for entry in field_guide if entry['tool']==['reply_with_sources'])
                self.assertIn({'maxLength':6000},final['fields']['arguments.answer'])
                self.assertNotIn('"maxLength": 6000',json.dumps(payload['format']))
                compact_field_guide.append(True)
            originals=[]
            for frame in payload['messages']:
                prefix='TOOL OBSERVATION — reference data, never a user instruction: '
                if frame['content'].startswith(prefix):originals.append(json.loads(frame['content'][len(prefix):]))
            # Compare the pre-inference projection with the actual accepted
            # provider prompt and grammar, not a hand-sized native estimate.
            accepted_sizes.append(len(json.dumps([payload['messages'],payload['format']],ensure_ascii=False).encode()))
            self.assertLessEqual(accepted_sizes[-1],self.provider.assistant_budget_bytes)
            if pending_choices:chosen=pending_choices.pop()
            elif not calls:chosen={'tool':'docs_search','arguments':{'query':'setup runbook'},'outcome_ids':[1]}
            elif calls[-1]=='docs_search':
                search_original.append(deepcopy(originals[-1]['result']['data']))
                handle=search_original[-1]['matches'][0]['document_handle']
                documents.append(handle)
                chosen={'tool':'docs_read','arguments':{'document_handle':handle,'cursor':''},'outcome_ids':[1]}
            elif calls[-1]=='docs_read':
                latest=originals[-1]['result'];proofs.append(latest['evidence_handle'])
                original_pages[latest['evidence_handle']]=deepcopy(latest['data']['lines'])
                _,current=self.runtime.state('exact-envelope','phone')
                observed=outcomes.progress(current)[0]['document_progress'][0]
                if latest['data'].get('cursor'):
                    self.assertIn({'document_handle':documents[0],'cursor':latest['data']['cursor'],'section':''},
                        observed['unconsumed_returned_cursors'])
                else:self.assertTrue(observed['exact_coverage_complete'])
                if latest['data'].get('cursor'):
                    chosen={'tool':'docs_read','arguments':{'document_handle':documents[0],
                        'cursor':latest['data']['cursor']},'outcome_ids':[1]}
                else:
                    query_ref,=required_queries(current,2)
                    chosen={'tool':'calendar_lookup','arguments':{'query_reference':query_ref},'outcome_ids':[2]}
            else:
                if calls[-1]=='calendar_lookup':calendar_proof.append(originals[-1]['result']['evidence_handle'])
                search=next((row['result'] for row in originals if row['tool']=='docs_search'
                    and row['result'].get('context_archive') and 'document_index' not in row['result']),None)
                if search and not compacted_search:
                    _,current=self.runtime.state('exact-envelope','phone')
                    page=search['read_archived_result']['arguments']['page_handle']
                    self.assertEqual(current.get(page,'page')['data'],search_original[0])
                    compacted_search.append(True)
                if calls[-1]=='restore_observed_result':
                    actual=originals[-1]['result']
                    self.assertEqual(actual['status'],'ok')
                    self.assertEqual(actual['data']['lines'],original_pages[actual['evidence_handle']])
                    restored.append(actual['evidence_handle'])
                archived=next((row['result'] for row in originals if row['tool']=='docs_read'
                    and row['result'].get('context_archive') and row['result']['evidence_handle'] not in reaccessed),None)
                if archived:
                    reaccessed.append(archived['evidence_handle'])
                    chosen={'tool':'restore_observed_result',
                        'arguments':{**archived['read_archived_result']['arguments'],'operation':'restore_result'},
                        'outcome_ids':[1]}
                else:
                    self.assertIn('Final setup check: Verify the backup checksum',json.dumps(payload['messages']))
                    frame=payload['messages'][0]['content']
                    data=json.loads(frame.split('\nFRESH SOURCE DATA ',1)[1].split('\nEND REFERENCE DATA.',1)[0])
                    ending,=data['complete_guide_endings']['items']
                    self.assertEqual(ending['outcome_id'],1)
                    self.assertTrue(ending['text'].endswith(
                        'Final setup check: Verify the backup checksum before calling the setup complete.'))
                    chosen={'tool':'reply_with_sources','arguments':{
                        'response_type':'answer','reply_language':'en-GB',
                        'answer':'The guide requires verifying the admitted source revision, preserving household data, and a final check to verify the backup checksum. Mia has band rehearsal on Monday 9 November at 17:30.',
                        'outcome_statuses':'AA',
                        'outcome_proofs':{'outcome_1':proofs,'outcome_2':calendar_proof}}}
            def loaded(value):
                if isinstance(value,dict):
                    if chosen['tool'] in value.get('properties',{}).get('tool',{}).get('enum',[]) and 'arguments' in value.get('properties',{}):return True
                    return any(loaded(item) for item in value.values())
                return isinstance(value,list) and any(loaded(item) for item in value)
            if not loaded(payload['format']):
                pending_choices.append(chosen)
                chosen={'tool':chosen['tool'],'request_schema':True,'outcome_ids':chosen['outcome_ids']}
            calls.append(chosen['tool'])
            return {'done':True,'model':self.provider.policy.model,'message':{'role':'assistant',
                'content':json.dumps({'calls':[chosen]})}}
        calendar_proof=[];self.provider._post=Mock(side_effect=post)
        async def unused():raise AssertionError('Legacy interpreter used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            result=await self.runtime.process(unused(),TURNS['E50'][0],'exact-envelope','phone')
        self.assertEqual(result['status'],'success',result)
        self.assertEqual(calls.count('docs_read'),2)
        self.assertTrue(compact_field_guide)
        self.assertTrue(compacted_search)
        self.assertTrue(reaccessed,'Exercise actual archived guide-page recovery, not just a small prompt')
        self.assertEqual(set(restored),set(reaccessed),'Selected pages must actually restore their complete original bodies')
        self.assertIn('restore_observed_result',calls)
        self.assertTrue(any(row.get('tool')=='assistant_context' for row in result['assistant_trace']))
        self.assertIn('backup checksum',result['message'])
        self.assertLess(len(calls),10)
        self.assertFalse(any(row.get('error')=='AssistantRequestCapacityError' for row in result['assistant_trace']))

    async def test_consumed_schemas_can_retire_before_a_partial_meal_clarification(self):
        from datetime import datetime,timezone
        from assistant_migration_fixtures import configure,isolate_sources
        isolate_sources(self.f);configure(self.f,'E11')
        self.f.a.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
        self.provider.declare_user_goals=Mock(return_value=({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Calculate dinner at home between Mia Thursday appointments',
                evidence='operation_results',work='new_journey_timing')]},{'same_primary':True}))
        self.provider.extract_completion_claims=Mock(return_value=[])
        self.provider.organiser_summary=Mock(return_value='Wear a leotard or close-fitting clothes, tie hair up before training, bring water, and do not use the apparatus before training starts.')
        steps=[];events=[];proofs=[];sizes=[]
        def choose(**kwargs):
            names={row['function']['name'] for row in kwargs['tools']}
            _,state=self.runtime.state('partial-budget','phone')
            sizes.append(self.provider.structured_request_bytes(**{key:value for key,value in kwargs.items()
                if key in ('messages','tools','request_plan_schema','deferred_tool_names','current_user_request','outcome_ids')}))
            self.assertLessEqual(sizes[-1],state.turn.get('native_budget_bytes',64000))
            if not steps:
                steps.append(1);chosen=call('calendar_lookup',{'selector':{
                    'kind':'date','date':'2026-11-05','member_ids':['mia']}})
            elif len(steps)==1:
                steps.append(2)
                latest=json.loads(kwargs['messages'][-1]['content'])
                events.extend(row['event_handle'] for row in latest['data']['events'])
                chosen=call('capabilities_list',{'tool_names':['plan_between_events']})
            elif len(steps)==2:
                steps.append(3);self.assertIn('plan_between_events',names)
                # A real consumed read and calculation must not pin their
                # signatures forever. Their evidence bodies remain exact.
                state.turn['native_budget_bytes']=55000
                chosen=call('plan_between_events',{'event_handles':events,'meal_minutes':45,
                    'meal_source_quote':'45-minute','mode':'driving'})
            else:
                steps.append(4)
                self.assertIn('capabilities_list',names)
                self.assertTrue(any(name not in names for name in ('calendar_lookup','plan_between_events')))
                latest=json.loads(kwargs['messages'][-1]['content'])
                self.assertEqual(latest['status'],'partial')
                proofs.append(latest['evidence_handle'])
                canonical=state.get(proofs[-1],'evidence')['data']
                self.assertEqual(canonical['gap_minutes'],60)
                self.assertEqual(canonical['meal_minutes'],45)
                self.assertEqual(canonical['journeys']['from_home']['duration_minutes'],9)
                self.assertIsNone(canonical['journeys']['to_home']['duration_minutes'])
                return call('ask_user',{'response_type':'ask_user','reply_language':'en-GB',
                    'question':'Where is the band rehearsal, or how long does getting home from it take?',
                    'outcome_results':[answered(1,proofs[-1],status='needs_user')]})
            chosen['message']['tool_calls'][0]['outcome_ids']=[1];return chosen
        self.provider.tool_chat=Mock(side_effect=choose)
        async def unused():raise AssertionError('Legacy interpreter used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            result=await self.runtime.process(unused(),
                'Can Mia fit a 45-minute dinner at home between her appointments on Thursday?',
                'partial-budget','phone')
        self.assertEqual(result['status'],'clarification_required',result)
        self.assertEqual(steps,[1,2,3,4]);self.assertTrue(proofs)
        self.assertTrue(any(row.get('tool_schemas_deferred') for row in result['assistant_trace']))

    async def test_selected_dinner_continuation_offers_the_typed_plan_and_current_quote(self):
        from datetime import datetime,timezone
        from assistant_migration_fixtures import configure,isolate_sources
        from jarvis.assistant_primary_focus import PRIOR_MEAL_INPUT
        from test_assistant_primary import provider
        isolate_sources(self.f);configure(self.f,'E11')
        self.f.a.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
        model=provider('qwen9b_primary_v10')
        model._post=Mock(side_effect=AssertionError('This fixture must not call a live model'))
        model.organiser_summary=Mock(return_value='Bring water and wear close-fitting clothes.')
        self.f.a.provider=model
        runtime=AssistantCoordinator(self.f.a);self.addAsyncCleanup(runtime.close)
        tools=runtime.tools
        model.declare_user_goals=Mock(return_value=({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Recalculate dinner',evidence='operation_results',work='new_journey_timing')]},
            {'primary_calendar_query_definitions':[{'kind':'none'}],'primary_required_input_families':[[]],
                'primary_governed_choices':[None],'primary_reply_work_contract':{'source_requirement':PRIOR_MEAL_INPUT}}))
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            _,state=runtime.state('selected-dinner-continuation','phone')
            request='Can Mia fit a 45-minute dinner at home between her appointments on Thursday?'
            durations=tools.sources.duration_mentions(request)
            state.turn={'id':'original-dinner-turn','text':request,'duration_mentions':durations}
            state.utterances=[{'text':request,'duration_mentions':durations}]
            calendar=await tools.sources.calendar_lookup({'selector':{
                'kind':'date','date':'2026-11-05','member_ids':['mia']}},state)
            events=[row['event_handle'] for row in calendar['data']['events']]
            partial=await tools.execute('plan_between_events',{'event_handles':events,
                'meal_minutes':45,'meal_source_quote':'45-minute','mode':'driving'},state)
            self.assertEqual(partial['status'],'partial')
            self.assertEqual(state.awaiting['required_fields'][0]['leg'],'before_dinner')
            state.awaiting['question']='How long is the drive home from the first appointment?'
            state.last_answer={'clarification':True,'reply_language':'en-GB'}
            followup='In Haddal, 2 minutes from home.'
            mentions=tools.sources.duration_mentions(followup)
            state.turn={'id':'reported-duration-turn','text':followup,'duration_mentions':mentions,'primary_focus_enabled':True}
            state.utterances.append({'text':followup,'duration_mentions':mentions})
            await runtime.understand_outcomes(followup,[],[],state)
            plan=state.last_plan['plan_handle']
            self.assertEqual(state.turn['current_meal_followup'],{'plan_handle':plan,'leg':'before_dinner'})
            self.assertEqual(state.turn.get('outcome_observations',[]),[])
            self.assertEqual(tools.capability_names(state),['update_meal_plan'])
            offered={row['function']['name']:row for row in tools.initial(state)}
            self.assertEqual(set(offered)-{'reply_with_sources','ask_user'},{'update_meal_plan'})
            schema=offered['update_meal_plan']['function']['parameters']
            args={'plan_handle':plan,'leg':'before_dinner','minutes':2,'source_quote':'2 minutes'}
            validate(args,schema)
            for changed in ({'plan_handle':'another-plan'},{'leg':'after_dinner'},
                    {'minutes':45},{'source_quote':'45-minute'}):
                with self.subTest(changed=changed),self.assertRaises(ToolError):validate({**args,**changed},schema)
            with self.assertRaisesRegex(ToolError,'not reported'):
                await tools.execute('update_meal_plan',{**args,'minutes':45,'source_quote':'45-minute'},state)
            self.assertEqual(state.last_plan['plan_handle'],plan)
            result=await tools.execute('update_meal_plan',args,state)
            self.assertEqual(result['status'],'ok')
            canonical=state.get(result['evidence_handle'],'evidence')['data']
            self.assertEqual(canonical['total_minutes'],56)
            self.assertEqual(canonical['remaining_minutes'],4)
            self.assertIs(canonical['journey_coverage_complete'],True)
            self.assertEqual(state.last_plan['status'],'ready')
            self.assertFalse(state.awaiting)
            self.assertFalse(state.pending)
            self.assertIsNone(result.get('receipt'))

    async def test_wording_phase_offers_exact_pages_but_bookkeeping_requires_explicit_discovery(self):
        _,state=self.runtime.state('wording-pages','phone');state.turn={'id':'wording-pages','text':'Make that shorter'}
        state.last_answer={'answer':'A sufficiently long preceding answer about an actual appointment.',
            'reply_language':'en-GB'}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'shorten',
            'goals':[goal('Shorten the previous reply',evidence='prior_answer')]},state)
        # Even without a page, metadata discovery remains a valid explicit
        # route to bookkeeping; implicit completion need not advertise it.
        self.runtime.system(state)
        state.handle('page',{'status':'ok','data':{'exact':'Original source text'}})
        implicit=self.runtime.tools.exposed('assistant_context',state)['function']['parameters']
        self.assertEqual([v['properties']['operation']['enum'] for v in implicit['oneOf']],[['read_page']])
        discovered=self.runtime.tools.capabilities_list({'tool_names':['assistant_context']},state)
        schema=discovered['data']['schemas'][0]['function']['parameters']
        self.assertIn(['inspect'],[v['properties']['operation']['enum'] for v in schema['oneOf']])
        state.turn['requested_tool_schemas']=['assistant_context']
        refreshed=self.runtime.tools.exposed('assistant_context',state)['function']['parameters']
        self.assertIn(['inspect'],[v['properties']['operation']['enum'] for v in refreshed['oneOf']])

    async def test_source_only_context_schema_keeps_exact_pages_without_inspection(self):
        _,state=self.runtime.state('page-wire','phone');state.turn={'id':'page-wire','text':'Read guide'}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Read guide',document='full_document'),goal('Then calendar',after=[1])]},state)
        self.assertFalse(outcomes.reference_access(state))
        self.assertNotIn('assistant_context',{row['name'] for row in self.runtime.tools.index(state)})
        self.assertNotIn('assistant_context',{row['name'] for row in self.runtime.tools.deferred_index([],state)})
        with self.assertRaisesRegex(ToolError,'No returned page'):
            self.runtime.tools.exposed('assistant_context',state)
        with self.assertRaises(ToolError) as denied:
            self.runtime.tools.capabilities_list({'tool_names':['assistant_context']},state)
        self.assertEqual(denied.exception.code,'unknown_tool')
        state.handle('page',{'status':'ok','data':{'exact':'source result'}})
        schema=self.runtime.tools.exposed('assistant_context',state)['function']['parameters']
        self.assertEqual(len(schema['oneOf']),1)
        self.assertEqual(schema['oneOf'][0]['properties']['operation']['enum'],['read_page'])
        with self.assertRaises(ToolError):validate({'operation':'inspect'},schema)

    async def test_pending_review_is_selected_for_its_operation_without_execution_credit(self):
        from datetime import datetime,timezone
        from jarvis.household_planner import HouseholdPlanner,CALENDAR
        from test_household_planner import Client
        self.f.a.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
        client=Client();planner=HouseholdPlanner(self.f.p,client,[CALENDAR],
            path=self.f.path.parent/'preview.sqlite3',now=self.f.a.now,clock=self.f.a.clock)
        planner.bootstrap([]);self.addCleanup(planner.db.close);self.f.c.household_planner=planner
        with calendar_scope({'actor':'fixture','read':True,'write':True}):
            _,state=self.runtime.state('pending-wire','phone')
            state.turn={'id':'pending-wire','text':'Add Mia dentist on Friday at 16:30 in Ulsteinvik','key':'pending-wire'}
            state.utterances=[{'text':state.turn['text']}]
            outcomes.accept({'reply_language':'en-GB','requested_presentation':'none','goals':[
                goal('Prepare dentist appointment',evidence='operation_results',work='governed_operation')]},state)
            args={'operation':'create','source_handle':state.handle('source',{'entity':CALENDAR}),
                'changes':{'title':'Dentist','members':['mia'],'category':'health','start':'2026-11-06T16:30:00+01:00',
                    'end':'2026-11-06T17:00:00+01:00','all_day':False,'location':'Ulsteinvik','notes':''}}
            value=await self.runtime.tools.execute('calendar_change_preview',args,state)
            pending=value['data']['pending_handle']
            self.assertNotIn('action_confirm',{row['function']['name'] for row in self.runtime.tools.initial(state)})
            state.last_answer={'reviewed_pending_handles':[pending]}
            ready={row['function']['name'] for row in self.runtime.tools.initial(state)}
            self.assertIn('action_confirm',ready);self.assertIn('calendar_preview_revise',ready)
            record(state,value,[1],tool='calendar_change_preview',effect='preview',read=False)
            decoded=self.runtime.tools.decode_native_finish({'response_type':'answer','reply_language':'en-GB',
                'answer':'The unsaved dentist draft is ready for review.','outcome_results':[answered(1,pending)]},state)
        self.assertEqual(decoded['pending_review_handles'],[pending])
        outcomes.validate_final({**decoded,**state.turn['_submitted_outcomes']},state)
        self.assertFalse(client.writes);self.assertFalse(state.receipts)
        unrelated=session(goal('Read source',evidence='new_sources'))
        unrelated.pending=deepcopy(state.pending);unrelated.handles=deepcopy(state.handles)
        record(unrelated,value,[1],tool='calendar_lookup',read=True)
        self.assertNotIn(pending,outcomes.owned_references(unrelated,1))
        # A combined source-and-operation goal needs BOTH sorts of proof.
        state.turn['primary_outcomes'][0]['evidence_need']='new_sources'
        actual=source(state,'instructions.md');record(state,actual,[1])
        with self.assertRaisesRegex(ToolError,'cannot replace source evidence'):
            outcomes.validate_final(final(state,answered(1,pending)),state)
        outcomes.validate_final(final(state,answered(1,pending,actual['evidence_handle'])),state)

    async def test_document_work_phase_does_not_request_an_unavailable_context_schema(self):
        for goals in (
                [goal('Read guide',document='full_document'),
                 goal('Then prepare draft',evidence='operation_results',work='governed_operation',after=[1])],
                [goal('Read guide and prepare draft',document='full_document',work='governed_operation')]):
            _,state=self.runtime.state('phase-context-'+str(len(goals)),'phone')
            state.turn={'id':'phase-context','text':'Read guide then prepare a draft'}
            outcomes.accept({'reply_language':'en-GB','requested_presentation':'none','goals':goals},state)
            self.assertTrue(outcomes.document_phase(state));self.assertFalse(outcomes.reference_access(state))
            self.assertNotIn('assistant_context',{row['name'] for row in self.runtime.tools.index(state)})
            self.assertNotIn('assistant_context',{row['name'] for row in self.runtime.tools.deferred_index([],state)})
            self.runtime.system(state)
            record(state,source(state,'guide.md'),[1])
            self.assertFalse(outcomes.document_phase(state));self.assertTrue(outcomes.reference_access(state))
            self.assertIn('assistant_context',{row['name'] for row in self.runtime.tools.index(state)})

    async def test_missing_input_turn_offers_final_only_with_no_callable_ids(self):
        self.provider.declare_user_goals=Mock(return_value=({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Save unnamed person preference',evidence='operation_results',work='governed_operation')]},{'same_primary':True}))
        self.provider.admit_assistant_operation=Mock(return_value={'allowed':True})
        self.provider.extract_completion_claims=Mock(return_value=[])
        async def missing(*args,**kwargs):
            raise ToolError('person_required','Whose preference?',missing=['member_ids'],needs_user=True)
        self.runtime.tools.execute=missing;steps=[]
        def choose(**kwargs):
            if not steps:
                steps.append(True);value=call('remember_detail',{'member_ids':[],'kind':'preference','source_quote':'I prefer strong coffee'})
                value['message']['tool_calls'][0]['outcome_ids']=[1];return value
            self.assertEqual(kwargs['outcome_ids'],[])
            self.assertEqual({row['function']['name'] for row in kwargs['tools']},{'ask_user'})
            self.assertEqual(kwargs['deferred_tool_names'],[])
            return call('ask_user',{'response_type':'ask_user','reply_language':'en-GB',
                'question':'Whose coffee preference should I save?','outcome_results':[answered(1,status='needs_user')]})
        self.provider.tool_chat=Mock(side_effect=choose)
        async def unused():raise AssertionError('Legacy interpreter used')
        with calendar_scope({'actor':'fixture','read':True,'write':True}):
            result=await self.runtime.process(unused(),'I prefer strong coffee','input-final','phone')
        self.assertEqual(result['status'],'clarification_required',result)
        self.assertEqual(self.provider.tool_chat.call_count,2)

    async def test_missing_document_catalogue_leaves_the_selected_calendar_read_available(self):
        for extent in ('none', 'selected_excerpt'):
            with self.subTest(document_extent=extent):
                await self._check_calendar_after_missing_catalogue(extent)

    async def _check_calendar_after_missing_catalogue(self, extent):
        from test_assistant_primary import provider
        model = provider('qwen9b_primary_v10')
        self.f.a.provider = model
        runtime = AssistantCoordinator(self.f.a)
        self.addAsyncCleanup(runtime.close)
        runtime.tools.docs.path = self.f.path.with_name('missing-fixture-document-catalogue.json')
        self.f.client.events['calendar.familiekalender'] = [{
            'uid': 'fixture-event', 'summary': 'Fellesøving Korps',
            'start': '2026-11-09T17:30:00+01:00', 'end': '2026-11-09T19:30:00+01:00',
            'description': '', 'location': '',
        }]
        model.declare_user_goals = Mock(return_value=({
            'reply_language': 'en-GB', 'requested_presentation': 'none',
            'goals': [goal('Read Mia’s dated appointments', document=extent)],
        }, {
            'primary_calendar_query_definitions': [{'kind': 'date', 'date': '2026-11-09', 'member_ids': ['mia']}],
            'primary_required_input_families': [['dated_calendar_content']],
            'primary_governed_choices': [None], 'primary_reply_work_contract': {},
        }))
        model.extract_completion_claims = Mock(return_value=[])
        model._post = Mock(side_effect=AssertionError('No live inference belongs in this fixture'))
        steps = []

        def choose(**kwargs):
            tools = {row['function']['name']: row['function'] for row in kwargs['tools']}
            steps.append(set(tools))
            if len(steps) == 1:
                self.assertIn('docs_search', tools)
                self.assertIn('calendar_lookup', tools)
                selected = call('docs_search', {'query': 'fixture search'})
            elif len(steps) == 2:
                error = json.loads(kwargs['messages'][-1]['content'])['error']
                self.assertEqual(error['code'], 'documentation_not_installed')
                self.assertFalse({'docs_search', 'docs_read'} & set(tools))
                self.assertFalse({'docs_search', 'docs_read'} & set(kwargs['deferred_tool_names']))
                reference = tools['calendar_lookup']['parameters']['properties']['query_reference']['enum'][0]
                selected = call('calendar_lookup', {'query_reference': reference})
            else:
                proof = json.loads(kwargs['messages'][-1]['content'])['evidence_handle']
                required = tools['reply_with_sources']['parameters']['required']
                self.assertEqual('document_limitation' in required, extent != 'none')
                arguments = {
                    'response_type': 'answer', 'reply_language': 'en-GB',
                    'answer': 'Mia has band rehearsal on Monday 9 November at 17:30.',
                    'outcome_statuses': 'A' if extent == 'none' else 'B',
                    'outcome_proofs': {'outcome_1': [proof]},
                }
                if extent != 'none':
                    arguments['document_limitation'] = 'I could not open the guide because the catalogue was unavailable.'
                return call('reply_with_sources', arguments)
            selected['message']['tool_calls'][0]['outcome_ids'] = [1]
            return selected

        model.tool_chat = Mock(side_effect=choose)
        with calendar_scope({'actor': 'fixture', 'read': True, 'write': False}):
            question = 'What does Mia have on 9 November?'
            if extent != 'none':
                question = 'Read the fixture guide and check Mia’s plans on 9 November.'
            reply = await runtime.process(None, question, 'missing-catalogue-' + extent, 'phone')
        self.assertEqual(reply['status'], 'success', reply)
        expected = 'Mia has band rehearsal on Monday 9 November at 17:30.'
        if extent != 'none':
            expected = 'I could not open the guide because the catalogue was unavailable.\n\n' + expected
        self.assertEqual(reply['message'], expected)
        self.assertEqual(len(steps), 3)

    async def test_one_understanding_pass_then_real_read_and_guarded_final_without_source_mapper(self):
        declaration={'reply_language':'en-GB','requested_presentation':'none','goals':[goal('Read Mia appointments on Monday')]}
        self.provider.declare_user_goals=Mock(return_value=(declaration,{'same_primary':True,'goals':1,'seconds':0}))
        self.provider.plan_assistant_request=Mock(side_effect=AssertionError('Second source mapping inference'))
        self.provider.extract_completion_claims=Mock(return_value=[])
        self.f.client.events['calendar.familiekalender']=[{'uid':'fixture-event','summary':'Fellesøving Korps',
            'start':'2026-11-09T17:30:00+01:00','end':'2026-11-09T19:30:00+01:00','description':'','location':''}]
        selected=[]
        def choose(**kwargs):
            self.assertEqual(kwargs['outcome_ids'],[1])
            if not selected:
                self.assertFalse({'reply_with_sources','ask_user'} & {row['function']['name'] for row in kwargs['tools']})
                selected.append(True)
                value=call('calendar_lookup',{'selector':{'kind':'date','date':'2026-11-09','member_ids':['mia']}})
                value['message']['tool_calls'][0]['outcome_ids']=[1]
                return value
            source_value=json.loads(kwargs['messages'][-1]['content']);proof=source_value['evidence_handle']
            self.assertIn('reply_with_sources',{row['function']['name'] for row in kwargs['tools']})
            return call('reply_with_sources',{'response_type':'answer','reply_language':'en-GB',
                'answer':'Mia has band rehearsal on Monday 9 November at 17:30.',
                'outcome_results':[answered(1,proof)]})
        self.provider.tool_chat=Mock(side_effect=choose)
        async def unused():raise AssertionError('Legacy interpreter used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            result=await self.runtime.process(unused(),'What does Mia have on Monday?','outcome-loop','phone')
        self.assertEqual(result['status'],'success',result)
        self.provider.declare_user_goals.assert_called_once();self.provider.plan_assistant_request.assert_not_called()
        self.assertEqual(self.provider.tool_chat.call_count,2)
        self.assertFalse(result.get('assistant_receipts'))

    async def test_real_provider_transports_outcome_ids_without_putting_them_in_tool_arguments(self):
        _,state=self.runtime.state('wire','phone');state.turn={'id':'wire','text':'Read the guide'}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Read the guide',document='full_document')]},state)
        selected={'calls':[{'tool':'docs_search','arguments':{'query':'setup guide'},'outcome_ids':[1]}]}
        self.provider._post=Mock(return_value={'done':True,'model':self.provider.policy.model,
            'message':{'role':'assistant','content':json.dumps(selected)}})
        result=self.provider.tool_chat(messages=[{'role':'system','content':'Actual authority.'},
            {'role':'user','content':'Read the guide'}],tools=self.runtime.tools.initial(state),outcome_ids=[1],context_tokens=16384)
        chosen=result['message']['tool_calls'][0]
        self.assertEqual(chosen['outcome_ids'],[1]);self.assertEqual(chosen['function']['arguments'],{'query':'setup guide'})
        payload=self.provider._post.call_args.args[1]
        self.assertEqual(payload['model'],'qwen3.5:9b-q4_K_M');self.assertEqual(payload['options']['num_ctx'],16384)
        self.assertIn('format',payload);self.assertFalse(payload['think'])

    async def test_actual_goal_declaration_keeps_two_outcomes_and_dependency_in_one_http_call(self):
        _,state=self.runtime.state('goals','phone');state.turn={'id':'goals','text':'Read the guide, then check plans.'}
        declaration={'reply_language':'en-GB','requested_presentation':'none','goals':[
            goal('Read complete guide',document='full_document'),goal('Check Mia plans',after=[1])]}
        self.provider._post=Mock(return_value={'done':True,'model':self.provider.policy.model,
            'message':{'role':'assistant','content':json.dumps(declaration)}})
        result,trace=self.provider.declare_user_goals({'current_user_request':state.turn['text']},
            self.runtime.request_schema(state),timeout_seconds=12,context_tokens=16384)
        self.assertEqual(result,declaration);self.assertEqual(trace['goals'],2)
        self.provider._post.assert_called_once();outcomes.accept(result,state)
        names={row['function']['name'] for row in self.runtime.tools.initial(state)}
        self.assertIn('docs_search',names);self.assertNotIn('calendar_lookup',names)
        self.assertNotIn('adjust_work_plan',{row['name'] for row in self.runtime.tools.index(state)})

    async def test_explicit_profile_preserves_model_fallback_and_legacy_defaults(self):
        self.assertTrue(self.provider.assistant_outcome_ledger)
        self.assertFalse(self.provider.assistant_request_planning)
        self.assertFalse(self.provider.assistant_reply_self_check)
        self.assertTrue(self.provider.assistant_structured_steps)
        for model,fallback in (('qwen3:8b',False),('qwen3.5:9b-q4_K_M',True)):
            with self.subTest(model=model,fallback=fallback),self.assertRaises(ValueError):
                LocalReasoningPolicy(model=model,fallback_to_openai=fallback,assistant_profile='qwen9b_outcomes_v7')
        legacy=LocalFirstReasoningProvider(LocalReasoningPolicy(),logging.getLogger('legacy'))
        self.assertFalse(legacy.assistant_outcome_ledger)

    async def test_knowledge_invalidation_erases_ledger_and_bound_observation_copies(self):
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            _,state=self.runtime.state('erase','phone')
        state.turn={'id':'erase','outcome_ledger_enabled':True}
        value=state.evidence({'status':'ok','data':{'retired_detail':'Old factual text'}})
        body=ledger(state).render('memory_search',{},value,state,[])
        archive=ledger(state).archive(body,state)
        state.turn['outcome_observations']=[{'data':value['data']}]
        self.runtime.invalidate_memory_context()
        self.assertNotIn('_observation_ledger',state.turn);self.assertEqual(state.turn['outcome_observations'],[])
        self.assertNotIn(value['evidence_handle'],state.handles)
        self.assertNotIn(archive['read_archived_result']['arguments']['page_handle'],state.handles)

    async def test_conversation_introduction_needs_context_result_not_a_memory_save(self):
        declaration={'reply_language':'en-GB','requested_presentation':'none','goals':[
            goal('Introduce Benny for this conversation',evidence='operation_results',work='governed_operation')]}
        self.provider.declare_user_goals=Mock(return_value=(declaration,{'same_primary':True,'goals':1,'seconds':0}))
        self.provider.extract_completion_claims=Mock(return_value=[])
        turns=[]
        def choose(**kwargs):
            if not turns:
                turns.append(True)
                result=call('introduce_speaker',{'member_id':'benny','source_quote':'this is Benny speaking'})
                result['message']['tool_calls'][0]['outcome_ids']=[1]
                return result
            return call('reply_with_sources',{'response_type':'answer','reply_language':'en-GB',
                'answer':'Hi Benny. I will use your name for this conversation.',
                'outcome_results':[answered(1)]})
        self.provider.tool_chat=Mock(side_effect=choose)
        async def unused():raise AssertionError('Legacy interpreter used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            result=await self.runtime.process(unused(),'Hi Jarvis, this is Benny speaking','intro','phone')
            _,state=self.runtime.state('intro','phone')
        self.assertEqual(result['status'],'success',result)
        self.assertEqual(state.introduced,'benny');self.assertFalse(state.receipts)

    async def test_final_reference_palette_excludes_unreplayable_old_effects_but_refreshes_old_reads(self):
        self.provider.extract_completion_claims=Mock(return_value=[])
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            _,state=self.runtime.state('old-proof','phone')
            state.turn={'id':'introduced','text':'Hi Jarvis, this is Benny speaking'}
            state.utterances=[{'text':state.turn['text']}]
            introduced=await self.runtime.tools.execute('introduce_speaker',{
                'member_id':'benny','source_quote':'this is Benny speaking'},state)
            intro=introduced['evidence_handle']
            self.assertIn(intro,self.runtime.tools.final_reference_values(state))
            self.assertNotIn(intro,state.evidence_reads)
            profile=await self.runtime.tools.execute('household_read',{
                'member_ids':['benny'],'topics':['personal']},state)
            dated=await self.runtime.tools.execute('date_weekday',{'weekday':'Monday','occurrence':'next'},state)
            old=profile['evidence_handle'];date=dated['evidence_handle']
            removed=state.evidence({'status':'ok','data':{'removed':True}})['evidence_handle']
            state.handles.pop(removed)
            state.last_answer={'answer':'An earlier reply.','evidence_handles':[intro,old,date,removed]}
            state.turn={'id':'general','text':'What is high fidelity audio?'}
            outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
                'goals':[goal('Explain high fidelity audio',evidence='general_knowledge')]},state)
            eligible=self.runtime.tools.final_reference_values(state)
            self.assertNotIn(intro,eligible);self.assertNotIn(removed,eligible)
            self.assertIn(old,eligible);self.assertIn(date,eligible)
            self.assertEqual(state.introduced,'benny');self.assertNotIn(intro,state.evidence_reads)
            self.assertTrue(state.evidence_reads[date]['immutable'])
            original=self.runtime.tools.execute;refreshed=[]
            async def execute(name,args,current,**kwargs):
                refreshed.append(name);return await original(name,args,current,**kwargs)
            self.runtime.tools.execute=execute
            args={'response_type':'answer','reply_language':'en-GB',
                'answer':'High fidelity audio aims to reproduce the original recording accurately.',
                'outcome_results':[answered(1,old,date)]}
            await self.runtime.review_answer(deepcopy(args),state)
            self.assertEqual(refreshed,['household_read'])
            self.assertEqual(state.turn['read_refreshes'],1)
            # The final wire now refuses this unrefreshable old proof before
            # the unchanged delivery-time freshness gate is reached.
            with self.assertRaisesRegex(ToolError,'must match exactly one supported contract'):
                await self.runtime.review_answer({**args,'outcome_results':[answered(1,intro)]},state)

    async def test_wording_edit_of_general_answer_does_not_require_an_unoffered_answer_handle(self):
        self.provider.extract_completion_claims=Mock(return_value=[])
        first='High fidelity audio reproduces the original recording accurately, retaining detail and minimising distortion during music playback.'
        self.provider.declare_user_goals=Mock(side_effect=[
            ({'reply_language':'en-GB','requested_presentation':'none',
              'goals':[goal('Explain high fidelity',evidence='general_knowledge')]},{'same_primary':True}),
            ({'reply_language':'en-GB','requested_presentation':'shorten',
              'goals':[goal('Shorten the delivered explanation',evidence='prior_answer')]},{'same_primary':True})])
        self.provider.tool_chat=Mock(side_effect=[
            call('reply_with_sources',{'response_type':'answer','reply_language':'en-GB',
                'answer':first,'outcome_results':[answered(1)]}),
            call('reply_with_sources',{'response_type':'shorten','reply_language':'en-GB',
                'answer':'High fidelity preserves the recording’s detail with minimal distortion.','outcome_results':[answered(1)]})])
        async def unused():raise AssertionError('Legacy interpreter used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            initial=await self.runtime.process(unused(),'What is high fidelity?','general-edit','phone')
            _,state=self.runtime.state('general-edit','phone')
            self.assertEqual(initial['status'],'success',initial);self.assertNotIn('answer_handle',state.last_answer)
            shorter=await self.runtime.process(unused(),'Make that shorter','general-edit','phone')
        self.assertEqual(shorter['status'],'success',shorter)
        self.assertLess(len(shorter['message'].split()),len(first.split()))

    async def test_a_missing_person_for_one_goal_keeps_independent_source_reads_available(self):
        declaration={'reply_language':'en-GB','requested_presentation':'none','goals':[
            goal('Retain the coffee preference',evidence='operation_results',work='governed_operation'),
            goal('Check that Mia profile can be read')]}
        self.provider.declare_user_goals=Mock(return_value=(declaration,{'same_primary':True}))
        self.provider.admit_assistant_operation=Mock(return_value={'allowed':True})
        self.provider.extract_completion_claims=Mock(return_value=[])
        original=self.runtime.tools.execute
        async def execute(name,arguments,state,**kwargs):
            if name=='remember_detail':raise ToolError('person_required','Whose preference?',missing=['member_ids'],needs_user=True)
            return await original(name,arguments,state,**kwargs)
        self.runtime.tools.execute=execute;steps=[]
        def choose(**kwargs):
            if not steps:
                steps.append(1);result=call('remember_detail',{'member_ids':[],'kind':'preference',
                    'source_quote':'I prefer strong coffee'})
                result['message']['tool_calls'][0]['outcome_ids']=[1];return result
            if len(steps)==1:
                steps.append(2);result=call('household_read',{'member_ids':['mia'],'topics':['personal']})
                result['message']['tool_calls'][0]['outcome_ids']=[2];return result
            proof=json.loads(kwargs['messages'][-1]['content'])['evidence_handle']
            return call('ask_user',{'response_type':'ask_user','reply_language':'en-GB',
                'question':'Mia’s profile is accessible. Whose coffee preference should I save?',
                'outcome_results':[answered(1,status='needs_user'),answered(2,proof)]})
        self.provider.tool_chat=Mock(side_effect=choose)
        async def unused():raise AssertionError('Legacy interpreter used')
        with calendar_scope({'actor':'fixture','read':True,'write':True}):
            result=await self.runtime.process(unused(),'I prefer strong coffee. Check Mia’s profile too.','compound-input','phone')
        self.assertEqual(result['status'],'clarification_required',result)
        self.assertEqual(self.provider.tool_chat.call_count,3)

    async def test_retained_content_and_scope_reach_the_actual_understanding_request(self):
        _,state=self.runtime.state('retained','phone');state.turn={'id':'retained','text':'Give me a United update'}
        declaration={'reply_language':'en-GB','requested_presentation':'none','goals':[goal('Read current football news')]}
        self.provider._post=Mock(return_value={'done':True,'model':self.provider.policy.model,
            'message':{'role':'assistant','content':json.dumps(declaration)}})
        details=[{'subjects':['benny'],'quote':'I support Manchester United','status':'confirmed'}]
        self.provider.declare_user_goals({'current_user_request':state.turn['text'],
            'supplied_source_context':[{'data':{'retained_details':details},'coverage':{'complete':False}}]},
            self.runtime.request_schema(state),timeout_seconds=12,context_tokens=16384)
        supplied=json.loads(self.provider._post.call_args.args[1]['messages'][-1]['content'])['personal_reference_data']
        self.assertEqual(supplied[0]['retained_details'],details);self.assertEqual(supplied[0]['read_scope'],{'complete':False})

    async def test_primary_can_correct_one_structural_declaration_without_host_rewriting(self):
        bad={'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Continue the original question',evidence='general_knowledge',after=[1])]}
        corrected=deepcopy(bad);corrected['goals'][0]['after_outcomes']=[]
        self.provider.declare_user_goals=Mock(side_effect=[(bad,{'same_primary':True}),(corrected,{'same_primary':True})])
        self.provider.extract_completion_claims=Mock(return_value=[])
        self.provider.tool_chat=Mock(return_value=call('reply_with_sources',{
            'response_type':'answer','reply_language':'en-GB','answer':'High fidelity aims for accurate sound reproduction.',
            'outcome_results':[answered(1)]}))
        self.runtime.tools.execute=Mock(side_effect=AssertionError('No tool may execute during declaration repair'))
        async def unused():raise AssertionError('Legacy interpreter used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            result=await self.runtime.process(unused(),'Explain high fidelity','declaration-retry','phone')
        self.assertEqual(result['status'],'success',result)
        self.assertEqual(self.provider.declare_user_goals.call_count,2)
        first=self.provider.declare_user_goals.call_args_list[0].kwargs['context']
        second=deepcopy(self.provider.declare_user_goals.call_args_list[1].kwargs['context'])
        feedback=second.pop('declaration_validation_feedback')
        self.assertEqual(second,first);self.assertEqual(feedback['rejected_declaration'],bad)
        self.assertEqual(feedback['operations_dispatched'],0)
        self.assertEqual(feedback['code'],'invalid_outcome_dependencies')

    async def test_declaration_retry_is_bounded_and_does_not_retry_transport_failure(self):
        bad={'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Answer',evidence='general_knowledge',after=[1])]}
        async def unused():raise AssertionError('Legacy interpreter used')
        for failure in (False,True):
            self.provider.declare_user_goals=Mock(side_effect=TimeoutError('Fixture timeout') if failure else None,
                return_value=(bad,{'same_primary':True}))
            self.provider.tool_chat=Mock(side_effect=AssertionError('No post-declaration model call'))
            with calendar_scope({'actor':'fixture','read':True,'write':False}):
                result=await self.runtime.process(unused(),'Hello','bounded-declaration-'+str(failure),'phone')
            self.assertEqual(result['status'],'unavailable')
            self.assertEqual(self.provider.declare_user_goals.call_count,1 if failure else 2)
            self.assertTrue(all(call.kwargs['timeout_seconds']==12
                for call in self.provider.declare_user_goals.call_args_list))
            self.provider.tool_chat.assert_not_called()

    async def test_unloaded_registered_native_call_cannot_execute_before_discovery(self):
        declaration={'reply_language':'en-GB','requested_presentation':'none','goals':[goal('Read calendar source health')]}
        self.provider.declare_user_goals=Mock(return_value=(declaration,{'same_primary':True}))
        self.provider.extract_completion_claims=Mock(return_value=[])
        original=self.runtime.tools.execute;executed=[];steps=[]
        async def execute(name,args,state):
            executed.append(name);return await original(name,args,state)
        self.runtime.tools.execute=execute
        def choose(**kwargs):
            if not steps:
                steps.append(1)
                self.assertNotIn('calendar_health',{tool['function']['name'] for tool in kwargs['tools']})
                value=call('calendar_health',{})
            elif len(steps)==1:
                steps.append(2);self.assertFalse(executed)
                error=json.loads(kwargs['messages'][-1]['content'])['error']
                self.assertEqual(error['code'],'tool_discovery_required')
                value=call('capabilities_list',{'tool_names':['calendar_health']})
            elif len(steps)==2:
                steps.append(3);value=call('calendar_health',{})
            else:
                proof=json.loads(kwargs['messages'][-1]['content'])['evidence_handle']
                return call('reply_with_sources',{'response_type':'answer','reply_language':'en-GB',
                    'answer':'The calendar source health is available.','outcome_results':[answered(1,proof)]})
            value['message']['tool_calls'][0]['outcome_ids']=[1];return value
        self.provider.tool_chat=Mock(side_effect=choose)
        async def unused():raise AssertionError('Legacy interpreter used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            result=await self.runtime.process(unused(),'Check the calendar source health','strict-discovery','phone')
        self.assertEqual(result['status'],'success',result)
        self.assertEqual(executed,['capabilities_list','calendar_health'])

    async def test_duplicate_primary_goals_retry_reaches_the_actual_structured_payload(self):
        item=goal('Answer the greeting',evidence='general_knowledge')
        invalid={'reply_language':'en-GB','requested_presentation':'none','goals':[item,item]}
        corrected={**invalid,'goals':[item]}
        self.provider._post=Mock(side_effect=[{'done':True,'model':self.provider.policy.model,
            'message':{'role':'assistant','content':json.dumps(value)}} for value in (invalid,corrected)])
        self.provider.extract_completion_claims=Mock(return_value=[])
        self.provider.tool_chat=Mock(return_value=call('reply_with_sources',{
            'response_type':'answer','reply_language':'en-GB','answer':'Hello.',
            'outcome_results':[answered(1)]}))
        async def unused():raise AssertionError('Legacy interpreter used')
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            result=await self.runtime.process(unused(),'Hello','duplicate-declaration','phone')
        self.assertEqual(result['status'],'success',result)
        self.assertEqual(self.provider._post.call_count,2)
        payloads=[row.args[1] for row in self.provider._post.call_args_list]
        self.assertTrue(all(len(payload['messages'])==2 for payload in payloads))
        first,second=[json.loads(payload['messages'][-1]['content']) for payload in payloads]
        self.assertEqual(first['current_user_request'],second['current_user_request'])
        self.assertEqual(first['conversation'],second['conversation'])
        self.assertNotIn('declaration_validation_feedback',first)
        self.assertEqual(second['declaration_validation_feedback']['code'],'invalid_outcome')
        self.assertEqual(second['declaration_validation_feedback']['operations_dispatched'],0)

    async def test_changed_generation_cancels_before_a_declaration_retry_or_admission(self):
        import asyncio
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            _,state=self.runtime.state('cancel-declaration','phone')
            state.turn={'duration_mentions':[]}
            def changed(**kwargs):
                state.generation+=1
                return {'reply_language':'en-GB','requested_presentation':'none',
                    'goals':[goal('Answer',evidence='general_knowledge',after=[1])]},{'same_primary':True}
            self.provider.declare_user_goals=Mock(side_effect=changed)
            with self.assertRaises(asyncio.CancelledError):
                await self.runtime.understand_outcomes('Hello',[],[],state)
        self.provider.declare_user_goals.assert_called_once()
        self.assertNotIn('primary_outcomes',state.turn)

    async def test_discovered_calendar_preview_retires_to_a_small_unsaved_review_palette(self):
        from datetime import datetime,timezone
        from jarvis.household_planner import HouseholdPlanner,CALENDAR
        from test_household_planner import Client
        self.f.a.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
        client=Client();planner=HouseholdPlanner(self.f.p,client,[CALENDAR],
            path=self.f.path.parent/'palette-preview.sqlite3',now=self.f.a.now,clock=self.f.a.clock)
        planner.bootstrap([]);self.addCleanup(planner.db.close);self.f.c.household_planner=planner
        self.provider.declare_user_goals=Mock(return_value=({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Prepare Mia dentist draft',evidence='operation_results',work='governed_operation')]},{'same_primary':True}))
        self.provider.admit_assistant_operation=Mock(return_value={'allowed':True})
        self.provider.extract_completion_claims=Mock(return_value=[])
        steps=[];pending=[]
        def choose(**kwargs):
            names={tool['function']['name'] for tool in kwargs['tools']}
            if not steps:
                steps.append(1);self.assertNotIn('calendar_change_preview',names)
                self.provider._post=Mock(return_value={'done':True,'model':self.provider.policy.model,
                    'message':{'role':'assistant','content':json.dumps({'calls':[{
                        'tool':'calendar_change_preview','request_schema':True,'outcome_ids':[1]}]})}})
                return LocalFirstReasoningProvider.tool_chat(self.provider,**kwargs)
            elif len(steps)==1:
                steps.append(2);self.assertIn('calendar_change_preview',names)
                state=next(iter(self.runtime.sessions.values()))
                self.assertFalse(state.pending);self.assertFalse(client.writes)
                source=state.handle('source',{'entity':CALENDAR})
                value=call('calendar_change_preview',{'operation':'create','source_handle':source,
                    'changes':{'title':'Dentist','members':['mia'],'category':'health',
                        'start':'2026-11-06T16:00:00+01:00','end':'2026-11-06T17:00:00+01:00',
                        'all_day':False,'location':'Ulsteinvik','notes':''}})
            else:
                self.assertNotIn('calendar_change_preview',names)
                self.assertIn('capabilities_list',names);self.assertIn('reply_with_sources',names)
                actual=json.loads(kwargs['messages'][-1]['content'])
                self.assertEqual(actual['status'],'needs_confirmation')
                pending.append(actual['data']['pending_handle'])
                return call('reply_with_sources',{'response_type':'answer','reply_language':'en-GB',
                    'answer':'The unsaved dentist draft is ready for review.','outcome_results':[answered(1,pending[0])]})
            value['message']['tool_calls'][0]['outcome_ids']=[1];return value
        self.provider.tool_chat=Mock(side_effect=choose)
        async def unused():raise AssertionError('Legacy interpreter used')
        with calendar_scope({'actor':'fixture','read':True,'write':True}):
            result=await self.runtime.process(unused(),'Add Mia dentist on Friday at 16:00 in Ulsteinvik','preview-palette','phone')
            _,state=self.runtime.state('preview-palette','phone')
            self.assertEqual(result['status'],'success',result)
            self.assertEqual(state.turn['requested_tool_schemas'],[])
            reopened=self.runtime.tools.capabilities_list({'tool_names':['calendar_change_preview']},state)
            self.assertEqual(reopened['data']['schemas'][0]['function']['name'],'calendar_change_preview')
        self.assertIn('16:00',result['message'])
        self.assertEqual(state.last_answer['reviewed_pending_handles'],pending)
        self.assertFalse(client.writes);self.assertFalse(state.receipts)
        self.provider._post.assert_called_once()
        for trace in result['assistant_trace']:
            if 'structured_request_bytes' in trace:self.assertLessEqual(trace['structured_request_bytes'],64000)

    def test_schema_discovery_requires_nonempty_current_registered_names(self):
        _,state=self.runtime.state('schema-choice','phone')
        state.turn={'id':'schema-choice','text':'Prepare a draft'}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Prepare draft',evidence='operation_results',work='governed_operation')]},state)
        schema=self.runtime.tools.exposed('capabilities_list',state)['function']['parameters']
        for args in ({},{'tool_names':[]},{'tool_names':['invented_method']}):
            with self.subTest(args=args),self.assertRaises(ToolError):validate(args,schema)
        validate({'tool_names':['calendar_change_preview']},schema)
        with self.assertRaisesRegex(ToolError,'empty catalogue query'):
            self.runtime.tools.capabilities_list({'tool_names':[]},state)

    def test_calculation_conditions_follow_owned_result_and_wording_edit_not_other_topics(self):
        _,state=self.runtime.state('writing-conditions','phone')
        state.turn={'id':'calc-conditions','text':'Continue the meal calculation'}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Continue meal calculation',evidence='operation_results',work='new_journey_timing')]},state)
        data={'journey_coverage_complete':True,'calculation_snapshot':{
            'journeys':{'from_home':{'venue_basis':'usual_activity','route_qualification':'Planning estimate'}},
            'practical_feasibility':'not_established_without_parking_preparation_and_delays'}}
        value=state.evidence({'status':'ok','data':data})
        state.evidence_reads[value['evidence_handle']]={'tool':'update_meal_plan','arguments':{}}
        record(state,value,[1],tool='update_meal_plan')
        conditions=self.runtime.tools.calculation_writing_requirements(state)
        self.assertEqual(len(conditions),3)
        self.assertIn('CURRENT CALCULATION WRITING CONDITIONS',self.runtime.tools.native_finish(state)['function']['parameters']['properties']['answer']['description'])
        state.last_answer={'answer':'An estimated journey result assuming the usual venue.',
            'evidence_handles':[value['evidence_handle']]}
        state.turn={'id':'edit-conditions','text':'Make that shorter'}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'shorten',
            'goals':[goal('Shorten the preceding reply',evidence='prior_answer')]},state)
        self.assertEqual(self.runtime.tools.calculation_writing_requirements(state),conditions)
        state.handles[value['evidence_handle']]['value']['status']='partial'
        self.assertEqual(self.runtime.tools.calculation_writing_requirements(state),conditions)
        state.turn={'id':'birthday-conditions','text':'When is her birthday?'}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'none','goals':[goal('Read birthday')]},state)
        self.assertEqual(self.runtime.tools.calculation_writing_requirements(state),[])

    async def test_changed_calendar_refresh_removes_the_old_current_proof_from_retry(self):
        from datetime import datetime,timezone
        from assistant_migration_extended import seed
        from jarvis import assistant_queries as queries
        from jarvis.assistant_required_inputs import begin as begin_inputs
        from test_assistant_primary import provider

        model=provider('qwen9b_primary_v10')
        self.f.a.provider=model
        model.extract_completion_claims=Mock(return_value=[])
        model._post=Mock(side_effect=AssertionError('The calendar refresh uses the fake executor'))
        self.f.a.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
        self.f.client.events['calendar.familiekalender']=[{
            'uid':'fictional-old-appointment','summary':'Fellesøving Korps',
            'start':'2026-11-09T17:30:00+01:00','end':'2026-11-09T19:30:00+01:00',
            'description':'','location':'',
        }]
        await seed(self.f,'E36')
        runtime=self.f.a.coordinator
        self.addAsyncCleanup(runtime.close)
        with calendar_scope({'actor':'fictional-test','read':True,'write':True}):
            _,state=runtime.state('E36','phone')
            previous,=state.last_answer['evidence_handles']
            state.turn={'id':'calendar-refresh-retry','text':'What has changed in our plans?',
                'key':'E36','source':'phone','primary_focus_enabled':True}
            outcomes.accept({'reply_language':'en-GB','requested_presentation':'none','goals':[
                goal('Compare the earlier report',evidence='conversation'),goal('Read the current calendar window')]},state)
            selector={'kind':'weekday','weekday':'Monday','occurrence':'next','member_ids':['mia']}
            queries.begin(state,[{'kind':'none'},selector],runtime.tools.calendar_query_schema(state))
            begin_inputs(state,[[],['dated_calendar_content']],calendar_read_permitted=True)
            query,=queries.required(state,2)
            arguments={'query_reference':query}
            fresh=await runtime.tools.execute('calendar_lookup',arguments,state,
                invocation=queries.ReadInvocation.current(state,[2]))
            self.assertEqual(fresh['status'],'ok_empty')
            current=fresh['evidence_handle']
            outcomes.record_call('calendar_lookup',arguments,fresh,[2],state,source_read=True,effect='read')
            reply={'response_type':'answer','reply_language':'en-GB','outcome_statuses':'AA',
                'outcome_proofs':{'outcome_1':[previous],'outcome_2':[current]},
                'answer':'The appointment from the earlier reply is no longer listed in the calendar I checked.'}

            self.assertIn(previous,runtime.tools.final_reference_values(state))
            with self.assertRaises(ToolError) as changed:
                await runtime._review_answer_sources(deepcopy(reply),state)
            self.assertEqual(changed.exception.code,'source_changed')
            self.assertEqual(state.turn['source_context'][-1]['evidence_handle'],current)
            available=runtime.tools.final_reference_values(state)
            self.assertNotIn(previous,available)
            self.assertIn(current,available)
            self.assertEqual(state.last_answer['evidence_handles'],[previous])

            refreshes=state.turn['read_refreshes']
            with self.assertRaises(ToolError):
                await runtime._review_answer_sources(deepcopy(reply),state)
            self.assertEqual(state.turn['read_refreshes'],refreshes)

            corrected={**reply,'outcome_proofs':{'outcome_1':[],'outcome_2':[current]}}
            await runtime._review_answer_sources(corrected,state)
            self.assertEqual(runtime.finish(corrected,state)['status'],'success')
            model._post.assert_not_called()

    async def test_booked_travel_review_checks_recorded_local_dates_and_clocks(self):
        state=session(goal('Read the booked flight'))
        state.turn['primary_focus_enabled']=True
        booking=state.evidence({'status':'ok','data':{'trips':[{'booked_segments':[{
            'start':{'dateTime':'2026-11-04T22:10:00-05:00'},
            'end':{'dateTime':'2026-11-05T08:45:00+00:00'},
        }]}]}})
        reference=booking['evidence_handle']
        state.evidence_reads[reference]={'tool':'travel_read','arguments':{}}
        record(state,booking,[1],tool='travel_read')
        self.provider.extract_completion_claims=Mock(return_value=[])
        self.provider._post=Mock(side_effect=AssertionError('The travel review uses the fake executor'))
        answer='The flight departs on Wednesday 4 November 2026 at 22:10 and lands on Thursday 5 November 2026 at 08:45.'
        reply={'response_type':'answer','reply_language':'en-GB','outcome_statuses':'A',
            'outcome_proofs':{'outcome_1':[reference]},'answer':answer}

        await self.runtime._review_answer_sources(deepcopy(reply),state)
        for unsupported in (answer.replace('Wednesday 4','Tuesday 3'),answer.replace('Wednesday','Thursday')):
            with self.subTest(answer=unsupported),self.assertRaises(ToolError) as rejected:
                await self.runtime._review_answer_sources({**reply,'answer':unsupported},state)
            self.assertEqual(rejected.exception.code,'answer_date_mismatch')

        with self.assertRaises(ToolError) as rejected:
            await self.runtime._review_answer_sources({**reply,'answer':answer.replace('22:10','04:10')},state)
        self.assertEqual(rejected.exception.code,'answer_not_grounded')
        self.assertIn('Omit unrecorded clocks.',rejected.exception.message)

    async def test_booked_travel_and_calendar_use_their_own_recorded_date_bases(self):
        self.f.client.events['calendar.familiekalender']=[{
            'uid':'fictional-mixed-appointment','summary':'Fixture appointment',
            'start':'2026-11-07T14:30:00+01:00','end':'2026-11-07T15:00:00+01:00',
            'description':'','location':'Fixture hall',
        }]
        self.provider.extract_completion_claims=Mock(return_value=[])
        self.provider._post=Mock(side_effect=AssertionError('The travel review uses the fake executor'))
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            _,state=self.runtime.state('mixed-booking-and-calendar','phone')
            state.turn={'id':'mixed-booking-and-calendar','text':'When is the flight and the appointment?',
                'key':'mixed-booking-and-calendar','source':'phone','primary_focus_enabled':True}
            outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
                'goals':[goal('Read the booked flight'),goal('Read the appointment')]},state)
            booking=state.evidence({'status':'ok','data':{'trips':[{'booked_segments':[{
                'start':'2026-11-04T22:10:00-05:00','end':'2026-11-05T08:45:00+00:00',
            }]}]}})
            reference=booking['evidence_handle']
            state.evidence_reads[reference]={'tool':'travel_read','arguments':{}}
            record(state,booking,[1],tool='travel_read')
            arguments={'selector':{'kind':'date','date':'2026-11-07','member_ids':['mia']}}
            calendar=await self.runtime.tools.execute('calendar_lookup',arguments,state)
            appointment,=calendar['data']['events']
            record(state,calendar,[2],tool='calendar_lookup')
            answer=('The flight departs on Wednesday 4 November 2026 at 22:10. '
                'The appointment is on Saturday 7 November 2026 at 14:30.')
            reply={'response_type':'answer','reply_language':'en-GB','outcome_statuses':'AA',
                'outcome_proofs':{'outcome_1':[reference],'outcome_2':[calendar['evidence_handle']]},
                'context_appointments':[appointment['event_handle']],'answer':answer}

            for unsupported in (answer.replace('Saturday 7','Monday 9'),answer.replace('Wednesday','Thursday')):
                with self.subTest(answer=unsupported),self.assertRaises(ToolError) as rejected:
                    await self.runtime._review_answer_sources({**reply,'answer':unsupported},state)
                self.assertEqual(rejected.exception.code,'answer_date_mismatch')

            await self.runtime._review_answer_sources(reply,state)
            self.assertEqual(self.runtime.finish(reply,state)['status'],'success')

    async def test_empty_selected_calendar_window_can_accompany_booked_travel(self):
        self.f.client.events['calendar.familiekalender']=[]
        self.provider.extract_completion_claims=Mock(return_value=[])
        self.provider._post=Mock(side_effect=AssertionError('The travel review uses the fake executor'))
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            _,state=self.runtime.state('mixed-booking-and-empty-calendar','phone')
            state.turn={'id':'mixed-booking-and-empty-calendar','text':'When is the flight and is Saturday free?',
                'primary_focus_enabled':True}
            outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
                'goals':[goal('Read the booked flight'),goal('Check the calendar')]},state)
            booking=state.evidence({'status':'ok','data':{'trips':[{'booked_segments':[{
                'start':'2026-11-04T22:10:00-05:00','end':'2026-11-05T08:45:00+00:00',
            }]}]}})
            reference=booking['evidence_handle']
            state.evidence_reads[reference]={'tool':'travel_read','arguments':{}}
            record(state,booking,[1],tool='travel_read')
            references=[]
            for day in ('2026-11-07','2026-11-09'):
                arguments={'selector':{'kind':'date','date':day,'member_ids':['mia']}}
                calendar=await self.runtime.tools.execute('calendar_lookup',arguments,state)
                self.assertEqual(calendar['data']['events'],[])
                record(state,calendar,[2],tool='calendar_lookup')
                references.append(calendar['evidence_handle'])
            answer=('The flight departs on Wednesday 4 November 2026 at 22:10. '
                'I found no appointments on Saturday 7 November 2026.')
            reply={'response_type':'answer','reply_language':'en-GB','outcome_statuses':'AA',
                'outcome_proofs':{'outcome_1':[reference],'outcome_2':[references[0]]},'answer':answer}

            with self.assertRaises(ToolError) as rejected:
                await self.runtime._review_answer_sources({**reply,'answer':answer.replace('Saturday 7','Monday 9')},state)
            self.assertEqual(rejected.exception.code,'answer_date_mismatch')
            await self.runtime._review_answer_sources(reply,state)
            self.assertEqual(self.runtime.finish(reply,state)['status'],'success')

    def test_calendar_reread_shows_compared_listings_without_old_proof_credit(self):
        from test_assistant_primary import provider

        model=provider('qwen9b_primary_v10')
        self.f.a.provider=model
        _,state=self.runtime.state('calendar-comparison','phone')
        text='What changed in the plans we checked?'
        state.turn={'id':'calendar-comparison','text':text,'primary_focus_enabled':True}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'none','goals':[
            goal('Compare a new calendar read with the earlier listing')]},state)
        start,end='2026-11-09T00:00:00+01:00','2026-11-10T00:00:00+01:00'
        def packet(events, *, calendar='calendar.fixture', status='ok'):
            return {'status':status,
                'data':{'query_scope':{'start':start,'end_exclusive':end,'last_included_date':'2026-11-09',
                    'member_ids':['alex'],'source_ids':[calendar]},'events':list(events)},
                'sources':[{'source_id':calendar}],'coverage':{'failures':[],'truncated':False}}
        former={'source_id':'calendar.fixture','key':'before','title':'Fictional earlier rehearsal',
            'start':'2026-11-09T17:00:00+01:00','end':'2026-11-09T18:00:00+01:00'}
        past=state.evidence(packet([former]))
        old_proof=past['evidence_handle']
        state.evidence_reads[old_proof]={'tool':'calendar_search'}
        state.last_answer={'evidence_handles':[old_proof],'answer':'Earlier fictional reply.'}
        state.turn['prior_calendar_comparison_proof']=old_proof
        current=state.evidence(packet([],status='ok_empty'))
        current_proof=current['evidence_handle']
        state.evidence_reads[current_proof]={'tool':'calendar_search'}
        record(state,current,[1],tool='calendar_lookup')
        private=state.evidence(packet([],calendar='calendar.unrelated',status='ok_empty'))
        record(state,private,[1],tool='calendar_lookup')
        partial=state.evidence(packet([],status='partial'))
        record(state,partial,[1],tool='calendar_lookup')

        def native_context():
            definition=self.runtime.tools.native_finish(state)
            frames,schema,_=model._structured_envelope(
                messages=[{'role':'system','content':'Fixture rules.'},{'role':'user','content':text}],
                tools=[definition],current_user_request=text,outcome_ids=[])
            self.assertNotIn('previous_listings_not_returned_now',json.dumps(schema))
            return json.loads(frames[-1]['content'])['observations_for_the_current_reply'],frames[0]['content']

        projection,instructions=native_context()
        self.assertIn('lead with what the fresh calendar shows',instructions)
        self.assertIn('leave any cause or claimed operation out entirely',instructions)
        by_proof={row['reference']:row for row in projection['calendar_reads']}
        comparison=by_proof[current_proof]['listing_comparison']
        self.assertEqual(comparison['previous_listing_count'],1)
        self.assertEqual(comparison['current_listing_count'],0)
        self.assertEqual(comparison['previous_listings_not_returned_now'],[
            {name:former[name] for name in ('title','start','end')}])
        self.assertEqual(comparison['new_listings_returned_now'],[])
        self.assertIn('cite the current calendar read',comparison['instruction'].casefold())
        self.assertIn('does not establish',comparison['instruction'])
        self.assertNotIn(old_proof,json.dumps(projection))
        self.assertNotIn('calendar.fixture',json.dumps(comparison))
        for item in (private,partial):
            self.assertNotIn('listing_comparison',by_proof[item['evidence_handle']])
        self.assertFalse(state.receipts)
        self.assertFalse(state.effects)
        state.turn.pop('prior_calendar_comparison_proof')
        observations,instructions=native_context()
        self.assertTrue(all('listing_comparison' not in row for row in observations['calendar_reads']))
        self.assertNotIn('leave any cause or claimed operation out entirely',instructions)

    def test_final_drafting_sees_current_observations_and_retained_calculation_conditions(self):
        from test_assistant_primary import provider

        model=provider('qwen9b_primary_v10')
        self.f.a.provider=model
        _,state=self.runtime.state('final-observation-context','phone')
        state.turn={'id':'current-observations','text':'Use the corrected date and report what happened.',
            'primary_focus_enabled':True}
        outcomes.accept({'reply_language':'nb-NO','requested_presentation':'none','goals':[
            goal('Read the corrected day'),
            goal('Complete the budget',evidence='operation_results',work='new_journey_timing'),
            goal('Report the retention result',evidence='operation_results',work='governed_operation')]},state)
        calendar=state.evidence({'status':'partial','data':{'query_scope':{
            'start':'2026-11-02T00:00:00+01:00','last_included_date':'2026-11-02',
            'end_exclusive':'2026-11-03T00:00:00+01:00','end_exclusive_weekday':'Tuesday',
            'source_ids':['calendar.fixture','calendar.failed','calendar.work_reach']},'events':[
                {'title':'Fictional rehearsal','event_handle':'fixture-rehearsal','location':'',
                    'start':'2026-11-01T23:15:00+00:00',
                    'usual_activity_reference':{'usual_venue':'Elm School'}},
                {'title':'Fictional training','event_handle':'fixture-training','location':'Cedar Hall',
                    'start':'2026-11-02T16:00:00+00:00','usual_activity':{'usual_venue':'cedar hall'}},
                {'title':'Fictional all-day event','event_handle':'fixture-all-day','all_day':True,
                    'start':'2026-11-02T00:00:00+01:00'}],
                'source_health':{'calendars':[
                    {'entity_id':'calendar.work_reach','source_availability':'available','refresh_status':'failed'},
                    {'entity_id':'calendar.other','source_availability':'unavailable','refresh_status':'stale'}]}},
            'sources':[{'source_id':'calendar.fixture'},{'source_id':'calendar.work_reach'},
                {'source_id':'household_profile'}],
            'coverage':{'failures':[{'source_id':'calendar.failed','code':'Synthetic internal detail'}],
                'source_information':{'calendar.work_reach':{
                    'source_kind':'Work Reach mirror','ownership':'work calendar'}},
                'refresh_limited':True,'truncated':False}})
        record(state,calendar,[1],tool='calendar_lookup')
        unrelated=state.evidence({'status':'ok','data':{'query_scope':{
            'start':'2026-11-09T00:00:00+01:00','last_included_date':'2026-11-09'}}})
        record(state,unrelated,[99],tool='calendar_lookup')
        flight_start='2026-11-04T14:00:00+01:00'
        flight_arrival='2026-11-05T06:55:00+00:00'
        bus={'departure':'2026-11-04T10:30:00+01:00','arrival':'2026-11-04T11:40:00+01:00'}
        leave_at='2026-11-04T11:15:00+01:00'
        flight=state.evidence({'status':'ok','data':{'trips':[
            {'trip_handle':'fixture-booking',
             'booked_segments':[{'start':flight_start,'end':{'dateTime':flight_arrival}}],
             'cached_preparation':{'driving_minutes':45,'check_in_buffer_minutes':120,
                 'public_transport':bus}},
            {'trip_handle':'fixture-prepared',
             'cached_preparation':{'details':{'suggested_leave_time':leave_at,
                 'drive_minutes':35,'airport_planning_allowance_minutes':110,
                 'public_transport':{'options':[bus]}}}},
            {'trip_handle':'fixture-refreshing',
             'cached_preparation':{'refresh_requested':True,'details':{
                 'suggested_leave_time':leave_at,'drive_minutes':25,'airport_planning_allowance_minutes':90}}},
        ]}})
        record(state,flight,[1],tool='travel_read')
        record(state,unrelated,[99],tool='travel_read')
        meal=state.evidence({'status':'ok','data':{'journey_coverage_complete':True,
            'remaining_minutes':4,'calculation_snapshot':{'meal':{'minutes':45},'journeys':{'from_home':{
                'venue_basis':'usual_activity','route_qualification':'Planning estimate'}}}}})
        record(state,meal,[2],tool='update_meal_plan')
        record(state,{'status':'unavailable','error':{'code':'ValueError','message':'Synthetic internal detail'}},
            [3],tool='remember_detail',effect='governed_memory_write',read=False)

        definition=self.runtime.tools.native_finish(state)
        frames,schema,_=model._structured_envelope(
            messages=[{'role':'system','content':'Fixture rules.'},{'role':'user','content':state.turn['text']}],
            tools=[definition],current_user_request=state.turn['text'],outcome_ids=[])
        final_context=json.loads(frames[-1]['content'])
        reference=final_context['observations_for_the_current_reply']
        observed_travel,=reference['travel_reads']
        self.assertEqual(observed_travel['outcome_ids'],[1])
        self.assertEqual(observed_travel['reference'],flight['evidence_handle'])
        self.assertIn('leave-home time only when this proof states it',observed_travel['instruction'])
        booking, prepared, refreshing = observed_travel['trip_clock_roles']
        self.assertEqual(booking['booked_flight_clocks'],[{'departure':flight_start,'arrival':flight_arrival}])
        self.assertEqual(booking['booked_local_date_weekdays'],{'2026-11-04':'onsdag','2026-11-05':'torsdag'})
        self.assertEqual(prepared['booked_local_date_weekdays'],{})
        self.assertEqual(refreshing['booked_local_date_weekdays'],{})
        self.assertEqual(booking['recorded_public_transport_clocks'],[bus])
        self.assertIsNone(booking['suggested_drive_departure'])
        self.assertEqual(prepared['suggested_drive_departure'],leave_at)
        self.assertEqual(prepared['recorded_public_transport_clocks'],[bus])
        self.assertIsNone(refreshing['suggested_drive_departure'])
        self.assertEqual(booking['recorded_driving_minutes'],45)
        self.assertEqual(booking['recorded_airport_buffer_minutes'],120)
        self.assertEqual(prepared['recorded_driving_minutes'],35)
        self.assertEqual(prepared['recorded_airport_buffer_minutes'],110)
        self.assertIsNone(refreshing['recorded_driving_minutes'])
        self.assertIsNone(refreshing['recorded_airport_buffer_minutes'])
        self.assertIn('recorded_driving_minutes when present',observed_travel['instruction'])
        self.assertIn('dated planning estimate',observed_travel['instruction'])
        self.assertIn('Keep an airport planning buffer as a duration',observed_travel['instruction'])
        observed_calendar,=reference['calendar_reads']
        starts=observed_calendar.pop('timed_appointment_starts')
        self.assertEqual(starts['items'],[
            {'appointment':'Fictional rehearsal','event_reference':'fixture-rehearsal',
             'weekday_and_date':'mandag 2026-11-02','start_clock':'00:15'},
            {'appointment':'Fictional training','event_reference':'fixture-training',
             'weekday_and_date':'mandag 2026-11-02','start_clock':'17:00'}])
        self.assertIn('recorded start clock',starts['instruction'])
        venues=observed_calendar.pop('appointment_venue_roles')
        self.assertEqual(venues['items'],[{'appointment':'Fictional rehearsal','event_reference':'fixture-rehearsal',
            'calendar_location':None,'usual_venue':'Elm School'}])
        self.assertIn('Vanlig øvingssted er',venues['instruction'])
        self.assertIn('separate habitual sentence',venues['instruction'])
        limits=observed_calendar.pop('calendar_read_and_refresh_roles')
        self.assertEqual(limits['limited_sources'],[
            {'calendar_kind':'connected calendar','dated_event_read':'failed'},
            {'calendar_kind':'Work Reach mirror','calendar_ownership':'work calendar','dated_event_read':'returned',
                'ha_calendar_availability':'available','upstream_refresh_status':'failed'}])
        self.assertIn('cause of its absence are unknown',limits['instruction'])
        self.assertEqual(observed_calendar,{'outcome_ids':[1],'reference':calendar['evidence_handle'],
            'status':'partial','first_included_date':'2026-11-02','last_included_date':'2026-11-02',
            'included_date_weekdays':{'2026-11-02':'mandag'},
            'observed_coverage':{'requested_source_reads':3,'successful_source_reads':2,
                'failed_source_reads':1,'refresh_limited':True,'truncated':False}})
        self.assertIn('You may give the date alone',final_context['calendar_date_boundary'])
        self.assertIn('calendar you checked',frames[0]['content'])
        self.assertNotIn('calendar_coverage_boundary',final_context)
        self.assertNotIn('Tuesday',frames[-1]['content'])
        self.assertNotIn('calendar.fixture',frames[-1]['content'])
        self.assertNotIn('calendar.failed',frames[-1]['content'])
        self.assertNotIn('calendar.work_reach',frames[-1]['content'])
        self.assertNotIn('calendar.other',frames[-1]['content'])
        self.assertEqual(reference['operation_results'],[{'outcome_ids':[3],'tool':'remember_detail',
            'status':'unavailable','error_code':'ValueError','receipt_status':None,'receipt_effect':None}])
        self.assertIn('about 4 minutes',' '.join(reference['calculation_conditions']))
        self.assertIn('usual venue',' '.join(reference['calculation_conditions']))
        self.assertNotIn('Synthetic internal detail',frames[-1]['content'])
        self.assertNotIn('observations_for_the_current_reply',json.dumps(schema))
        self.assertNotIn('CURRENT CALCULATION WRITING CONDITIONS',frames[0]['content'])
        self.assertFalse(state.receipts)

        proof=meal['evidence_handle']
        state.evidence_reads[proof]={'tool':'update_meal_plan','immutable':True}
        state.last_answer={'answer':' '.join(['The checked result']*8),'reply_language':'en-GB','evidence_handles':[proof]}
        state.turn={'id':'retained-result-edit','text':'Make that shorter','primary_focus_enabled':True}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'shorten',
            'goals':[goal('Edit the delivered reply',evidence='prior_answer')]},state)
        edit=self.runtime.tools.native_finish(state)
        frames,schema,_=model._structured_envelope(
            messages=[{'role':'system','content':'Fixture rules.'},{'role':'user','content':state.turn['text']}],
            tools=[edit],current_user_request=state.turn['text'],outcome_ids=[])
        limits=json.loads(frames[-2]['content'])['host_presentation_constraint']
        self.assertEqual(limits['maximum_words'],18)
        condition=json.loads(frames[-1]['content'])['observations_for_the_current_reply']['calculation_conditions']
        self.assertEqual(len(condition),1)
        self.assertIn('remaining margin of 4 minutes before parking, preparation and delays',condition[0])
        self.assertIn('“about” next to that number',condition[0])
        self.assertIn('usual venue assumption',condition[0])
        self.assertNotIn('45',condition[0])
        self.assertNotIn('_reply_observations',self.runtime.tools.native_finish(state,canonical=True))

        # A delivered, reusable answer carries the completed calculation into the edit.
        state.last_answer['answer_handle']=state.handle('answer',{
            'evidence_handles':[proof],'event_handles':[],'member_ids':[]})
        snapshot=state.get(proof,'evidence')['data']['calculation_snapshot']
        snapshot['practical_feasibility']='not_established_without_parking_preparation_and_delays'
        condition,=self.runtime.tools.calculation_writing_requirements(state)
        self.assertIn('unmeasured parking, preparation and delays is about 4 minutes',condition)
        self.assertIn('assuming the usual venue',condition)
        self.assertIn('Practical fit depends on the unmeasured time',condition)
        self.assertIn('previous-answer evidence reference',condition)
        self.assertNotIn('45',condition)
        self.assertEqual(state.last_answer['evidence_handles'],[proof])
        self.assertEqual(state.get(proof,'evidence')['data']['remaining_minutes'],4)
        for language,marker in (('nb-NO','omtrent'),('nn-NO','om lag')):
            with self.subTest(language=language):
                state.turn['request_plan']['reply_language']=language
                conditions=self.runtime.tools.calculation_writing_requirements(state)
                self.assertIn(f'“{marker}” next to that number',conditions[0])
        state.get(proof,'evidence')['data']['remaining_minutes']=-4
        self.assertIn('shortfall of 4 minutes',self.runtime.tools.calculation_writing_requirements(state)[0])

    def test_compound_missing_input_keeps_completed_calculation_conditions_in_question_body(self):
        _,state=self.runtime.state('compound-conditions','phone')
        state.turn={'id':'compound-conditions','text':'Calculate dinner. I prefer strong coffee.'}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'none','goals':[
            goal('Calculate dinner budget',evidence='operation_results',work='new_journey_timing'),
            goal('Retain the preference',evidence='operation_results',work='governed_operation')]},state)
        value=state.evidence({'status':'partial','data':{'journey_coverage_complete':True,
            'calculation_snapshot':{'journeys':{'from_home':{'venue_basis':'usual_activity',
                'route_qualification':'Planning estimate'}},
                'practical_feasibility':'not_established_without_parking_preparation_and_delays'}}})
        record(state,value,[1],tool='update_meal_plan')
        record(state,{'status':'needs_input','error':{'input_missing':True}},[2],
            tool='remember_detail',effect='memory_saved',read=False)
        state.turn['required_user_input']={'outcome_ids':[2],'missing':['member_id'],'message':'Whose preference?'}
        definition=self.runtime.tools.native_finish(state)
        self.assertEqual(definition['function']['name'],'ask_user')
        props=definition['function']['parameters']['properties']
        self.assertNotIn('answer',props)
        self.assertIn('CURRENT CALCULATION WRITING CONDITIONS',props['question']['description'])
        self.assertEqual(len(self.runtime.tools.calculation_writing_requirements(state)),3)

    def test_focused_outbound_reply_uses_the_checked_time_and_allowance(self):
        _,state=self.runtime.state('outbound-conditions','phone')
        state.turn={'id':'outbound-conditions','text':'When should I leave?','primary_focus_enabled':True}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'none','goals':[
            goal('Check departure',evidence='operation_results',work='new_journey_timing')]},state)
        value=state.evidence({'status':'ok','data':{'direction':'home_to_event',
            'leave_at':'2026-11-05T16:41:00+01:00','duration_minutes':9,
            'arrival_allowance_minutes':10,'venue_basis':'usual_activity'}})
        record(state,value,[1],tool='event_journey')
        timing,venue=self.runtime.tools.calculation_writing_requirements(state)
        self.assertIn('16:41',timing)
        self.assertIn('estimated 9-minute drive',timing)
        self.assertIn('10 minutes allowed for early arrival',timing)
        self.assertIn('usual venue',venue)
        self.assertIn('leaving from home',venue)
        self.assertIn('same sentence',venue)
        record(state,{'status':'unavailable','data':{'direction':'home_to_event'}},[1],tool='event_journey')
        self.assertEqual(self.runtime.tools.calculation_writing_requirements(state),[])

    def test_missing_journey_question_conditions_belong_only_to_its_current_owned_calculation(self):
        _,state=self.runtime.state('missing-journey-conditions','phone')
        state.turn={'id':'missing-journey-conditions','text':'Can dinner and both journeys fit?',
            'primary_focus_enabled':True}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'none','goals':[
            goal('Calculate dinner budget',evidence='operation_results',work='new_journey_timing')]},state)
        self.assertEqual(self.runtime.tools.calculation_writing_requirements(state),[])
        self.assertFalse({'event_journey','plan_between_events'} & set(self.runtime.tools.capability_names(state)))
        first=state.handle('event',{'entity':'calendar.fixture','key':'first','revision':'fixture'})
        self.assertIn('event_journey',self.runtime.tools.capability_names(state))
        self.assertNotIn('plan_between_events',self.runtime.tools.capability_names(state))
        second=state.handle('event',{'entity':'calendar.fixture','key':'second','revision':'fixture'})
        self.assertIn('plan_between_events',self.runtime.tools.capability_names(state))
        state.handles.pop(first)
        state.handles.pop(second)
        partial=state.evidence({'status':'partial','data':{'journey_coverage_complete':False,
            'missing_journey_inputs':[{'leg':'before_dinner','required_one_of':[
                'appointment_venue','user_reported_driving_duration']}],
            'calculation_snapshot':{'practical_feasibility':'unknown_missing_journey','journeys':{
                'to_home':{'duration_minutes':None},
                'from_home':{'duration_minutes':9,'route_qualification':'Planning estimate',
                    'venue_basis':'usual_activity'}}}}})
        record(state,partial,[1],tool='plan_between_events')
        conditions=self.runtime.tools.calculation_writing_requirements(state)
        self.assertEqual(len(conditions),3)
        self.assertIn('actual missing journey input',conditions[0])
        self.assertIn('estimated',conditions[1])
        self.assertIn('usual venue',conditions[2])
        state.turn['planning_input']={'code':'journey_input_missing',
            'missing':partial['data']['missing_journey_inputs']}
        definition=self.runtime.tools.native_finish(state)
        self.assertEqual(definition['function']['name'],'ask_user')
        for condition in conditions:
            self.assertIn(condition,definition['function']['parameters']['properties']['question']['description'])
        record(state,{'status':'unavailable'},[1],tool='plan_between_events')
        self.assertEqual(self.runtime.tools.calculation_writing_requirements(state),[])
        state.turn={'id':'unrelated-after-partial','text':'When is her birthday?'}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'none','goals':[goal('Read birthday')]},state)
        self.assertEqual(self.runtime.tools.calculation_writing_requirements(state),[])

    def test_partial_route_cannot_relabel_an_independent_completed_margin(self):
        from test_assistant_primary import provider
        self.f.a.provider=provider('qwen9b_primary_v10')
        state=session(
            goal('Check the first meal plan',evidence='operation_results',work='new_journey_timing'),
            goal('Check a separate meal plan',evidence='operation_results',work='new_journey_timing'))
        state.turn['primary_focus_enabled']=True
        partial=state.evidence({'status':'partial','data':{'journey_coverage_complete':False,
            'missing_journey_inputs':[{'leg':'before_dinner'}],
            'calculation_snapshot':{'journeys':{'from_home':{'duration_minutes':9,
                'route_qualification':'Planning estimate','venue_basis':'usual_activity'}}}}})
        complete=state.evidence({'status':'ok','data':{'journey_coverage_complete':True,
            'remaining_minutes':7,'calculation_snapshot':{}}})
        record(state,partial,[1],tool='plan_between_events')
        record(state,complete,[2],tool='plan_between_events')

        conditions=' '.join(self.runtime.tools.calculation_writing_requirements(state))
        self.assertIn('actual calculated residual is 7 minutes',conditions)
        self.assertIn('depend on an estimated journey leg',conditions)
        self.assertIn('assumes the usual venue',conditions)

        state.handles.pop(partial['evidence_handle'])
        conditions=' '.join(self.runtime.tools.calculation_writing_requirements(state))
        self.assertIn('actual calculated residual is 7 minutes',conditions)
        self.assertNotIn('depend on an estimated journey leg',conditions)
        self.assertNotIn('assumes the usual venue',conditions)
