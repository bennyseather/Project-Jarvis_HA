"""Source-role preservation and bounded same-Qwen composition controls."""
from copy import deepcopy
import json
import re
from types import SimpleNamespace
import unittest
from jarvis.assistant_protocol import ToolError
from jarvis.assistant_runtime import UNVERIFIED_DRAFT_PREFIX, UNVERIFIED_DRAFT_MARKER
from jarvis.assistant_source_catalogue import catalogue, selected_values
from jarvis.assistant_source_roles import project_selected
from jarvis.assistant_source_composition import SourceComposer

def packets():
    event = {'key': 'supplied-record-key', 'source_id': 'calendar.family', 'source': 'family',
        'revision': 'actual-event-r1', 'raw_revision': 'actual-raw-r1',
        'members': ['mia'], 'title': 'Practice', 'local_start_date': '2026-11-05',
        'start': '2026-11-05T17:00:00+01:00', 'end': '2026-11-05T18:00:00+01:00',
        'all_day': False, 'location': '', 'notes': '',
        'usual_activity': {'id': 'actual-profile-A', 'person': 'mia', 'source': 'family',
            'title': 'Practice', 'activity': 'music', 'equipment': ['instrument'],
            'usual_venue': 'Usual Hall A', 'recorded_on': '2026-10-01', 'provenance': 'user_report'}}
    return [{'source_reference': 'actual-evidence-handle', 'packet': {'status': 'ok', 'coverage': {}, 'data': {
        'query_scope': {'start': '2026-11-05', 'end': '2026-11-06'}, 'events': [event],
        'school_context_scope': {'profile_revision': 'actual-household-39'}}}}]

class FakeProvider:
    def __init__(self,clock):
        self.policy=SimpleNamespace(model='qwen3.5:9b-q4_K_M',context_tokens=16384,fallback_to_openai=False)
        self.clock=clock;self.requests=[];self.costs=[3.,4.,2.]
        self.endpoint='preparation';self.bad_selection=False;self.saved_venue_names='omit'
        self.answers=['Bring the instrument and sheet music.']*2
    def _post(self,path,payload,**kwargs):
        self.requests.append((deepcopy(payload),deepcopy(kwargs)))
        cost=self.costs[len(self.requests)-1]
        if cost>kwargs['timeout_seconds']:
            self.clock[0]+=kwargs['timeout_seconds']+.01
            raise TimeoutError('Authored original-budget timeout')
        self.clock[0]+=cost
        shape=payload['format']
        if 'oneOf' in shape:
            shape=next((branch for branch in shape['oneOf']
                if self.endpoint in branch['properties']['question_endpoint']['enum']),shape['oneOf'][0])
        props=shape['properties']
        if 'selected_fact_ids' in props:
            body={'selected_fact_ids':['forged'] if self.bad_selection else props['selected_fact_ids']['items']['enum'],
                'question_endpoint':self.endpoint,'saved_venue_names':self.saved_venue_names}
        else:
            assert 'source_revision' not in props,'No second source-basis inference is allowed'
            body={'answer':self.answers.pop(0)} if 'answer' in props else {}
            body.update(getattr(self, 'preparation_sections', {}))
            if 'source_qualifications' in props:
                body['source_qualifications']={key:'No usual school finish is recorded for Sunday, so I cannot define that after-school window.'
                    for key in props['source_qualifications']['properties']}
        return {'model':self.policy.model,'done':True,'done_reason':'stop',
            'prompt_eval_count':500,'eval_count':40,
            'message':{'role':'assistant','content':json.dumps(body)}}


def make(*,source=None,seconds=25,presentation='none',literal_request='What should the fictional child bring?'):
    clock=[0.];provider=FakeProvider(clock)
    composer=SourceComposer(provider,original_packets=source or packets(),
        literal_request=literal_request,reply_language='en-GB',
        trusted_now='2026-11-02T10:00:00+01:00',seconds=seconds,clock=lambda:clock[0],
        primary_contract={'presentation':presentation})
    return composer,provider,clock


class TestSourceComposition(unittest.TestCase):
    def test_preparation_venue_pair_is_chosen_consistently_without_host_defaults(self):
        c,p,_=make();p.endpoint='preparation';p.saved_venue_names='qualify_as_usual'
        before=deepcopy(c.original_packets)
        with self.assertRaises(ToolError):c.draft()
        self.assertEqual(len(p.requests),1)
        self.assertIsNone(c.selection_result)
        self.assertEqual(c.original_packets,before)
        c,p,_=make();p.endpoint='preparation';p.saved_venue_names='omit'
        c.draft();self.assertEqual(c.selection_result['saved_venue_names'],'omit')
        self.assertNotIn('Usual Hall A',json.dumps(json.loads(p.requests[-1][0]['messages'][-1]['content'])['selected_source_fact_bundles']))
        c,p,_=make(literal_request='Where is practice, and what should the child bring?')
        p.endpoint='venue';p.saved_venue_names='qualify_as_usual'
        c.draft();self.assertEqual(c.selection_result['question_endpoint'],'venue')
        self.assertIn('Usual Hall A',json.dumps(json.loads(p.requests[-1][0]['messages'][-1]['content'])['selected_source_fact_bundles']))
        self.assertEqual(len(p.requests),2)

    def test_only_selected_timed_occurrences_supply_local_start_clocks(self):
        source = packets()
        event = source[0]['packet']['data']['events'][0]
        event.update(start='2026-11-05T23:15:00Z', end='2026-11-06T01:00:00Z')
        all_day = deepcopy(event)
        all_day.update(title='All day', all_day=True)
        source[0]['packet']['data']['events'].append(all_day)
        selected = [row for row in catalogue(source)['facts'] if row['kind'] == 'recorded_appointment_time']
        rows = project_selected(selected, 'preparation')['selected_source_fact_bundles']
        self.assertEqual(rows[0]['local_start'], {'date': '2026-11-06', 'clock': '00:15'})
        self.assertEqual(rows[0]['values']['start'], event['start'])
        self.assertNotIn('local_start', rows[1])
        self.assertNotIn('local_start', selected[0])

    def test_selected_organiser_conditions_stay_with_their_literal_notes(self):
        source = packets()
        event = source[0]['packet']['data']['events'][0]
        notes = 'Arrive wearing a leotard or close-fitting clothes.'
        event['notes'] = notes
        other = deepcopy(event)
        other.update(title='Other appointment', notes='If needed, arrive wearing a leotard or close-fitting clothes.')
        source[0]['packet']['data']['events'].append(other)
        selected = [row for row in catalogue(source)['facts'] if row['kind'] == 'dated_preparation_bundle']
        result = project_selected(selected, 'preparation')['selected_source_fact_bundles']
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]['values']['organiser_notes'], notes)
        self.assertEqual(result[0]['recognised_organiser_conditions'],
                         ['leotard_or_close_fitting_clothes', 'arrival_condition'])
        self.assertNotIn('recognised_organiser_conditions', result[1])
        self.assertNotIn('recognised_organiser_conditions', selected[0])

    def test_weekly_writing_keeps_same_titled_occurrences_and_ordinary_prose(self):
        source = packets()
        events = source[0]['packet']['data']['events']
        events[0]['location'] = 'Studio A'
        second = dict(deepcopy(events[0]), key='second', location='Studio B', members=['other'])
        third = dict(deepcopy(events[0]), key='third', location='', local_start_date='2026-11-06',
                     start='2026-11-06T17:00:00+01:00', end='2026-11-06T18:00:00+01:00')
        events.extend([second, third])
        composer, provider, _ = make(source=source)
        provider.preparation_sections = {
            'activity_1': 'Thursday: Bring the instrument.',
            'activity_1_recorded_place': 'Practice is at Studio A.',
            'activity_2': 'Thursday: Bring the instrument.',
            'activity_2_recorded_place': 'Practice is at Studio B.',
            'activity_3': 'Friday: Bring the instrument to practice.'}
        self.assertEqual(composer.draft(), 'Thursday: Bring the instrument. Practice is at Studio A.\n\n'
                         'Thursday: Bring the instrument. Practice is at Studio B.\n\nFriday: Bring the instrument to practice.')
        payload = provider.requests[-1][0]
        rows = json.loads(payload['messages'][-1]['content'])['selected_appointments']
        self.assertEqual(rows['activity_1_recorded_place'], {'calendar_title': 'Practice', 'calendar_location': 'Studio A'})
        self.assertEqual(rows['activity_2_recorded_place'], {'calendar_title': 'Practice', 'calendar_location': 'Studio B'})
        self.assertNotIn('calendar_location', rows['activity_2'])
        self.assertEqual(rows['activity_2']['scope']['members'], ['other'])
        self.assertNotIn('location_clause_literals', rows['activity_3'])
        pattern = payload['format']['properties']['activity_1']['pattern']
        self.assertIsNotNone(re.fullmatch(pattern, 'Thursday: Bring the instrument to evening practice.'))
        for delimiter in ('"', chr(92), chr(10), chr(9)):
            self.assertIsNone(re.fullmatch(pattern, 'Thursday: Bring' + delimiter + 'the instrument.'))

    def test_weekly_venue_repair_reuses_other_model_fields_and_reviews_the_complete_shape(self):
        from jarvis.assistant_qualifications import UnsupportedUsualVenue
        source = packets()
        events = source[0]['packet']['data']['events']
        events[0]['location'] = 'Studio A'
        events.append(dict(deepcopy(events[0]), key='friday', local_start_date='2026-11-06', location='',
                           start='2026-11-06T17:00:00+01:00', end='2026-11-06T18:00:00+01:00'))
        composer, provider, _ = make(source=source)
        provider.preparation_sections = {'activity_1': 'Thursday: Bring the instrument to Studio A.',
            'activity_1_recorded_place': 'Practice is at Studio A.', 'activity_2': 'Friday: Bring the music.'}
        composer.draft()
        composer.reject(UnsupportedUsualVenue('answer_not_grounded', 'Unverified venue in the preparation paragraph.'))
        provider.preparation_sections = {'activity_1': 'Thursday: Bring the instrument.'}
        correction = composer.correction_data(prefix=UNVERIFIED_DRAFT_PREFIX, marker=UNVERIFIED_DRAFT_MARKER)
        result = composer.draft(correction=correction)
        self.assertEqual(provider.requests[-1][0]['format']['required'], ['activity_1'])
        self.assertEqual(result, 'Thursday: Bring the instrument. Practice is at Studio A.\n\nFriday: Bring the music.')
        self.assertEqual(len(provider.requests), 3)

    def test_two_selected_timed_activities_keep_independent_model_authored_prose(self):
        from jarvis.assistant_qualifications import UnsupportedUsualVenue
        source = packets()
        events = source[0]['packet']['data']['events']
        events[0]['location'] = 'Studio A'
        other = deepcopy(events[0])
        other.update(title='Dance', location='', start='2026-11-05T19:00:00+01:00',
                     end='2026-11-05T20:00:00+01:00')
        events[0]['notes'] = 'Bring sheet music.'
        other['notes'] = 'Bring water. Stay off the apparatus until training starts.'
        events.append(other)
        composer, provider, _ = make(source=source)
        composer.set_initial_native_rejection('An unverified location.', UnsupportedUsualVenue(
            'answer_not_grounded', 'unverified'), prefix=UNVERIFIED_DRAFT_PREFIX, marker=UNVERIFIED_DRAFT_MARKER)
        provider.answers = ['Practice is at Studio A.']
        provider.preparation_sections = {'preparation_1': 'At 17:00, bring the instrument for practice.',
                                         'activity_2': 'At 19:00, dance begins.',
                                         'organiser_2': 'Stay off the apparatus until training starts.'}
        self.assertEqual(composer.draft(), 'Practice is at Studio A. At 17:00, bring the instrument for practice. '
                         'At 19:00, dance begins. Stay off the apparatus until training starts.')
        wire = provider.requests[-1][0]
        sections = json.loads(wire['messages'][-1]['content'])['selected_timed_preparation_sections']
        self.assertEqual(sections['preparation_1']['selected_dated_organiser_notes'], 'Bring sheet music.')
        self.assertEqual(set(sections['activity_2']), {'appointment','start_clock'})
        self.assertEqual(sections['organiser_2']['original_notes'], other['notes'])
        self.assertNotIn('organiser_1', sections)
        fields = wire['format']['properties']
        self.assertIsNone(re.fullmatch(fields['activity_2']['pattern'], provider.preparation_sections['preparation_1']))
        self.assertIsNone(re.fullmatch(fields['activity_2']['pattern'], 'At 19:00, ' + 'bring water ' * 40 + '.'))
        self.assertIsNotNone(re.fullmatch(fields['activity_2']['pattern'], provider.preparation_sections['activity_2']))
        for delimiter in ('"', chr(92)):
            self.assertIsNone(re.fullmatch(fields['activity_2']['pattern'], f'At 19:00, water{delimiter} then dance.'))
        self.assertIsNotNone(re.fullmatch(fields['activity_2']['pattern'], "At 19:00, bring the dancer's kit."))
        self.assertEqual(len(provider.requests), 2)

    def test_rejected_preparation_uses_only_its_selected_recorded_venue_title(self):
        from jarvis.assistant_qualifications import UnsupportedUsualVenue
        for recorded, expected_start in [('Studio A', True), ('', False)]:
            with self.subTest(recorded=recorded):
                source = packets()
                source[0]['packet']['data']['events'][0]['location'] = recorded
                composer, provider, _ = make(source=source)
                composer.set_initial_native_rejection('An unverified location.', UnsupportedUsualVenue(
                    'answer_not_grounded', 'unverified'), prefix=UNVERIFIED_DRAFT_PREFIX, marker=UNVERIFIED_DRAFT_MARKER)
                provider.answers = ['Practice is at Studio A. Bring your instrument.' if recorded else 'Bring your instrument.']
                composer.draft()
                pattern = provider.requests[-1][0]['format']['properties']['answer']['pattern']
                self.assertEqual(bool(re.fullmatch(pattern, 'Bring your instrument.')), not expected_start)
                self.assertIsNotNone(re.fullmatch(pattern, 'Practice is at Studio A. Bring your instrument.'))
                if recorded:
                    self.assertIsNone(re.fullmatch(pattern, 'Practice starts at 15:40 at Studio A. Bring water.'))
                    self.assertIsNone(re.fullmatch(pattern, 'Practice is at Studio A from here to Studio A. Bring water.'))
                    self.assertIsNone(re.fullmatch(pattern, 'Practice is at Usual Hall A. Bring water.'))
                    self.assertIsNotNone(re.fullmatch(pattern, 'Practice will be held at Studio A. Bring water.'))
                self.assertNotIn('Usual Hall A', pattern)

    def test_disputed_venue_is_matched_to_one_selected_occurrence(self):
        from jarvis.assistant_qualifications import UnsupportedUsualVenue, validate_profile_usual_venues

        for other_place in ('Studio B', 'Studio A'):
            with self.subTest(other_place=other_place):
                source = packets()
                events = source[0]['packet']['data']['events']
                events[0]['location'] = 'Studio A'
                events.append(dict(deepcopy(events[0]), title='Dance', location=other_place))
                with self.assertRaises(UnsupportedUsualVenue) as caught:
                    validate_profile_usual_venues('Bring water at Studio A.',
                        [{'usual_venue': 'Studio A'}], events, broad_calendar_scope=True)
                composer, provider, _ = make(source=source)
                composer.set_initial_native_rejection('Bring water at Studio A.', caught.exception,
                    prefix=UNVERIFIED_DRAFT_PREFIX, marker=UNVERIFIED_DRAFT_MARKER)
                provider.answers = ['Practice is at Studio A. Bring water.']
                composer.draft()
                pattern = provider.requests[-1][0]['format']['properties']['answer']['pattern']
                self.assertIsNotNone(re.fullmatch(pattern, 'Practice is at Studio A. Bring water.'))
                self.assertEqual(bool(re.fullmatch(pattern, 'Dance is at Studio A. Bring water.')),
                                 other_place == 'Studio A')

    def test_selector_and_writer_share_the_original_review_clock(self):
        c,p,clock=make();self.assertEqual(c.draft(),'Bring the instrument and sheet music.')
        self.assertEqual([x[1]['timeout_seconds'] for x in p.requests],[25,22])
        self.assertEqual([m['stage'] for m in c.metrics],['fact_selection','prose_writer'])
        for branch in p.requests[0][0]['format']['oneOf']:
            self.assertEqual(list(branch['properties']),
                ['question_endpoint','saved_venue_names','selected_fact_ids'])
        self.assertFalse(c.decision_attempted)
        clock[0]+=8;c.accept()
        self.assertEqual(c.summary()['budget']['elapsed_since_before_source_selection_seconds'],15)
        self.assertTrue(c.summary()['budget']['accepted_review_within_shared_cap'])
        for remaining in (.08, 0.):
            with self.subTest(seconds_remaining=remaining):
                c,p,clock=make()
                c.draft()
                deadline=c.budget.deadline
                clock[0]=deadline-remaining
                with self.assertRaises(TimeoutError):c.budget.request_allowance()
                if remaining:
                    c.require_unchanged_sources(packets())
                    c.accept()
                    self.assertTrue(c.summary()['budget']['accepted_review_within_shared_cap'])
                else:
                    with self.assertRaises(TimeoutError):c.require_unchanged_sources(packets())
                    with self.assertRaises(TimeoutError):c.accept()
                self.assertEqual(c.budget.deadline,deadline)
                self.assertEqual(len(p.requests),2)

    def test_all_selected_facts_survive_without_later_venue_or_kit_omit(self):
        source=packets();event=deepcopy(source[0]['packet']['data']['events'][0])
        event.update(key='other-record',location='Recorded Sports Hall',notes='Hair up; bring water. Stay off equipment until training starts.')
        event['usual_activity']['usual_venue']='Different usual hall'
        source[0]['packet']['data']['events'].append(event)
        c,p,_=make(source=source,literal_request='Where are these activities, and what should the child bring?')
        p.endpoint='venue';p.saved_venue_names='qualify_as_usual';c.draft()
        result=c.projection['selected_source_fact_bundles']
        self.assertEqual(len(result),len(c.selected))
        venues=[f for f in result if f['kind']=='calendar_venue_with_separate_usual_profile_background']
        self.assertEqual([f['values']['calendar_record']['values']['calendar_location'] for f in venues],['','Recorded Sports Hall'])
        self.assertEqual([f['values']['saved_profile_background']['values']['usual_activity_venue'] for f in venues],['Usual Hall A','Different usual hall'])
        prep=[f['values'] for f in result if f['kind']=='dated_preparation_bundle']
        self.assertTrue(any(x.get('organiser_notes')==event['notes'] for x in prep))
        self.assertEqual(c.proposed,{'question_endpoint':'venue'})
        sent=json.loads(p.requests[-1][0]['messages'][-1]['content'])['selected_source_fact_bundles']
        self.assertEqual(sorted(json.dumps(row,sort_keys=True) for row in sent),
            sorted(json.dumps(row,sort_keys=True) for row in result))

    def test_qwen_selected_venue_omission_keeps_recorded_places_and_current_preparation(self):
        source=packets();event=source[0]['packet']['data']['events'][0]
        event['notes']='Arrive dressed in a leotard or close-fitting clothes. Stay off apparatus until training starts.'
        other=deepcopy(event);other.update(key='other',location='Recorded Hall')
        source[0]['packet']['data']['events'].append(other)
        source.append({'source_reference':'household-proof','read_descriptor':{'tool':'household_read'},
            'packet':{'status':'ok','coverage':{},'data':{'confirmed_activity_profiles':[
                {'usual_venue':'Unconfirmed Hall B','equipment':['water'],'preparation':['hair tied up']}],
                'other_fact':'retained literally'}}})
        before=deepcopy(source)
        c,p,_=make(source=source);p.saved_venue_names='omit';c.draft()
        data=json.loads(p.requests[-1][0]['messages'][-1]['content'])
        facts=data['selected_source_fact_bundles'];encoded=json.dumps(facts)
        self.assertNotIn('Usual Hall A',encoded);self.assertNotIn('Unconfirmed Hall B',encoded)
        self.assertIn('Recorded Hall',encoded);self.assertIn(event['notes'],encoded)
        self.assertIn('water',encoded);self.assertIn('hair tied up',encoded);self.assertIn('retained literally',encoded)
        self.assertEqual(source,before);self.assertEqual(c.original_packets,before)
        self.assertEqual(len(facts),len(c.selected));self.assertEqual(len(p.requests),2)
        self.assertIn('Usual Hall A',json.dumps(c.selected))
        self.assertEqual(c.selection_result['saved_venue_names'],'omit')

    def test_venue_choice_is_required_bound_and_cannot_be_reintroduced_by_rejected_prose(self):
        from jarvis.assistant_qualifications import UnsupportedUsualVenue
        c,p,_=make();p.saved_venue_names='omit'
        rejected='The fictional appointment is at Usual Hall A.'
        p.answers[0]=rejected  # Exercise a real omitted-name leak in the completed writer draft too.
        c.set_initial_native_rejection(rejected,UnsupportedUsualVenue('answer_not_grounded','Rejected venue'),
            prefix=UNVERIFIED_DRAFT_PREFIX,marker=UNVERIFIED_DRAFT_MARKER)
        c.draft()
        self.assertNotIn(rejected,json.dumps(p.requests))
        c.reject(ToolError('answer_not_grounded','Actual rejected first composition'))
        correction=c.correction_data(prefix=UNVERIFIED_DRAFT_PREFIX,marker=UNVERIFIED_DRAFT_MARKER)
        c.draft(correction=correction)
        data=json.loads(p.requests[-1][0]['messages'][-1]['content'])
        self.assertIsNone(data['rejected_draft_correction_data']['unverified_completed_draft_data'])
        c.selection_result['saved_venue_names']='qualify_as_usual'
        with self.assertRaises(ValueError):c.require_unchanged_sources(source:=packets())
        self.assertEqual(len(p.requests),3)
        c,p,_=make();p.saved_venue_names='invented'
        with self.assertRaises(ToolError):c.draft()
        self.assertEqual(len(p.requests),1)

    def test_profile_provenance_date_does_not_become_occurrence_scope(self):
        c,p,_=make(literal_request='Where is the fictional practice?')
        p.endpoint='venue';p.saved_venue_names='qualify_as_usual';c.draft()
        venue=next(f for f in c.projection['selected_source_fact_bundles']
            if f['kind']=='calendar_venue_with_separate_usual_profile_background')
        background=venue['values']['saved_profile_background']
        self.assertNotIn('appointment_clock',background['scope'])
        self.assertNotIn('local_start_date',background['scope'])
        self.assertEqual(background['scope']['supplied_usual_profile_reference']['recorded_on'],'2026-10-01')
        self.assertEqual(venue['values']['calendar_record']['scope']['appointment_clock']['start'],'2026-11-05T17:00:00+01:00')

    def test_unknown_venue_fields_are_not_silently_lost(self):
        source=catalogue(packets());chosen=selected_values(source,[f['fact_id'] for f in source['facts']])
        venue=next(f for f in chosen if f['kind']=='venue_with_calendar_and_usual_roles')
        venue['values']['new_source_field']='must not disappear'
        with self.assertRaises(ValueError):project_selected(chosen,'preparation')

    def test_newline_constraint_tracks_model_selected_prose_format(self):
        c,p,_=make();c.draft();pattern=p.requests[-1][0]['format']['properties']['answer']['pattern']
        self.assertIsNotNone(re.fullmatch(pattern,'A plain paragraph. Another sentence.'))
        self.assertIsNone(re.fullmatch(pattern,'Preparation:\n* Bring water.'))
        c,p,_=make(presentation='list');c.draft()
        self.assertNotIn('pattern',p.requests[-1][0]['format']['properties']['answer'])

    def test_real_rejection_has_one_writer_correction_without_reselection(self):
        c,p,_=make();c.draft();selection=deepcopy(c.selection_result)
        c.reject(ToolError('answer_not_grounded','Use only the selected source roles.'))
        data=c.correction_data(prefix=UNVERIFIED_DRAFT_PREFIX,marker=UNVERIFIED_DRAFT_MARKER)
        c.draft(correction=data)
        self.assertEqual(len(p.requests),3);self.assertEqual(c.selection_result,selection)
        self.assertEqual(c.budget.writers,2)
        c.reject(ToolError('answer_not_grounded','Still unsupported.'))
        with self.assertRaises(ValueError):c.draft(correction=data)

    def test_bad_selection_and_bad_endpoint_cannot_admit_a_writer(self):
        for bad_ids,endpoint in ((True,'preparation'),(False,'invented_endpoint')):
            c,p,_=make();p.bad_selection=bad_ids;p.endpoint=endpoint
            with self.assertRaises(ToolError):c.draft()
            with self.assertRaises(ValueError):c.draft()
            self.assertEqual(len(p.requests),1)

    def test_original_source_and_cached_role_mutations_stop_without_new_RPC(self):
        c,p,_=make();c.draft();changed=packets()
        changed[0]['packet']['data']['events'][0]['revision']='changed'
        with self.assertRaises(ValueError):c.require_unchanged_sources(changed)
        self.assertEqual(len(p.requests),2)
        c,p,_=make();c.draft();c.projection['question_endpoint']='other'
        with self.assertRaises(ValueError):c.require_unchanged_sources(packets())
        self.assertEqual(len(p.requests),2)

    def test_original_phase_expiry_and_closed_request_fence(self):
        c,p,_=make();p.costs=[3,24]
        with self.assertRaises(TimeoutError):c.draft()
        self.assertEqual(len(p.requests),2)
        with self.assertRaises(ValueError):c.draft()
        c,p,_=make();c.stop_new_requests()
        with self.assertRaises(ValueError):c.draft()
        self.assertFalse(p.requests)

    def test_prior_native_body_is_not_a_writer_fact(self):
        from jarvis.assistant_qualifications import UnsupportedUsualVenue
        c,p,_=make()
        c.set_initial_native_rejection('UNSUPPORTED NATIVE VENUE SENTENCE',
            UnsupportedUsualVenue('answer_not_grounded','Only a usual venue was supplied.'),
            prefix=UNVERIFIED_DRAFT_PREFIX,marker=UNVERIFIED_DRAFT_MARKER)
        c.draft()
        self.assertNotIn('UNSUPPORTED NATIVE VENUE SENTENCE',json.dumps(p.requests[0],ensure_ascii=False))
        writer=json.loads(p.requests[-1][0]['messages'][-1]['content'])
        self.assertIsNone(writer['actual_unverified_native_draft_reference'])
        self.assertNotIn('UNSUPPORTED NATIVE VENUE SENTENCE',json.dumps(p.requests))
        self.assertNotIn('UNSUPPORTED NATIVE VENUE SENTENCE',json.dumps(writer['selected_source_fact_bundles'],ensure_ascii=False))
        self.assertNotIn('UNSUPPORTED NATIVE VENUE SENTENCE',json.dumps(c.summary(),ensure_ascii=False))
        self.assertNotIn('UNSUPPORTED NATIVE VENUE SENTENCE',json.dumps(c.original_packets,ensure_ascii=False))
        self.assertIn('actual_source_guard_feedback',json.dumps(p.requests,ensure_ascii=False))

    def test_fact_selection_sees_actual_condition_rejection_without_private_body_or_message(self):
        from jarvis.assistant_qualifications import UnsupportedOrganiserPreparation
        c,p,_=make();before=deepcopy(c.original_packets)
        c.set_initial_native_rejection('PRIVATE REJECTED DRAFT',
            UnsupportedOrganiserPreparation('answer_not_grounded','PRIVATE GUARD MESSAGE',['apparatus_use_timing']),
            prefix=UNVERIFIED_DRAFT_PREFIX,marker=UNVERIFIED_DRAFT_MARKER)
        c.draft();payload=p.requests[0][0];data=json.loads(payload['messages'][-1]['content'])
        self.assertEqual(data['actual_source_guard_feedback']['organiser_preparation_issues'],['apparatus_use_timing'])
        self.assertNotIn('PRIVATE REJECTED DRAFT',json.dumps(payload));self.assertNotIn('PRIVATE GUARD MESSAGE',json.dumps(payload))
        self.assertEqual(c.original_packets,before)
        self.assertEqual(len(p.requests),2)
        self.assertNotIn('PRIVATE REJECTED DRAFT',json.dumps(p.requests))
        self.assertNotIn('PRIVATE GUARD MESSAGE',json.dumps(p.requests))

    def test_simultaneous_venue_and_condition_rejections_keep_both_typed_causes(self):
        from jarvis.assistant_qualifications import UnsupportedUsualVenue
        c,p,_=make();error=UnsupportedUsualVenue('answer_not_grounded','PRIVATE COMBINED MESSAGE')
        error.organiser_preparation_issues=('clothing_alternative','apparatus_use_timing','unrecognised_private_label')
        c.set_initial_native_rejection('PRIVATE COMBINED DRAFT',error,
            prefix=UNVERIFIED_DRAFT_PREFIX,marker=UNVERIFIED_DRAFT_MARKER)
        c.draft();selection=json.loads(p.requests[0][0]['messages'][-1]['content'])
        feedback=selection['actual_source_guard_feedback']
        self.assertIn('saved usual venue',feedback['repair'])
        self.assertEqual(feedback['organiser_preparation_issues'],['clothing_alternative','apparatus_use_timing'])
        self.assertNotIn('unrecognised_private_label',json.dumps(p.requests))
        self.assertNotIn('PRIVATE COMBINED',json.dumps(selection))
        self.assertEqual(feedback,json.loads(p.requests[1][0]['messages'][-1]['content'])['actual_rejected_native_draft_data']['actual_source_guard_feedback'])

    def test_rejected_native_reference_is_not_a_source_for_unreported_quantities(self):
        from jarvis.assistant_measurements import UnsupportedMeasurements,validate_measurements
        c,p,_=make();before=deepcopy(c.original_packets);p.answers=['The drive takes 99 minutes.']
        c.set_initial_native_rejection('The drive takes 99 minutes.',
            ToolError('answer_not_grounded','Unsupported original quantity'),
            prefix=UNVERIFIED_DRAFT_PREFIX,marker=UNVERIFIED_DRAFT_MARKER)
        body=c.draft()
        with self.assertRaises(UnsupportedMeasurements):
            validate_measurements(body,c.original_packets[0]['packet']['data']['events'],
                [row['packet']['data'] for row in c.original_packets],[])
        self.assertEqual(c.original_packets,before)
        self.assertNotIn('The drive takes 99 minutes.',json.dumps(c.summary()))
        self.assertFalse(c.summary()['budget']['accepted_review_within_shared_cap'])

    def test_missing_school_finish_still_requires_own_qualified_model_sentence(self):
        source=packets();source[0]['packet']['data']['school_query_days']=[{
            'date':'2026-11-08','weekday':'Sunday','boundary_status':'no_recorded_usual_finish','usual_finish':None}]
        c,p,_=make(source=source);p.endpoint='after_school_schedule'
        answer=c.draft();self.assertIn('cannot define that after-school window',answer)
        self.assertIn('source_qualifications',p.requests[-1][0]['format']['properties'])
        self.assertEqual(len(p.requests),2)
        self.assertEqual(c.decoded['question_endpoint'],'after_school_schedule')


    def test_joint_endpoint_meanings_and_exact_schema_are_visible_before_accounting(self):
        c,p,_=make();c.draft();payload=p.requests[0][0]
        rules=payload['messages'][0]['content']
        self.assertIn('after_school_schedule=plans after school',rules)
        self.assertEqual(json.loads(rules.split('EXACT OUTPUT CONTRACT ',1)[1]),payload['format'])
        actual=len(json.dumps([payload['messages'],payload['format']],ensure_ascii=False).encode())
        self.assertEqual(c.metrics[0]['request_bytes'],actual)


if __name__=='__main__':unittest.main()
