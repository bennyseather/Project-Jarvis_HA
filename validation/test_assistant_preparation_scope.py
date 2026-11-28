"""Observed weekly-answer rejection and blank-venue promotion regressions."""
from copy import deepcopy
from types import SimpleNamespace
import unittest

from jarvis.assistant_primary_writing import observed_reply_context
from jarvis.assistant_protocol import ToolError
from jarvis.assistant_qualifications import (
    dated_preparation_sections, validate_abstract_usual_venue,
    validate_preparation_restrictions, validate_calendar_coverage, validate_usual_venues,
)


def events():
    def event(title, day, clock, **extra):
        return {'title': title, 'start': f'2026-11-{day:02d}T{clock}:00+01:00',
            'local_start_date': f'2026-11-{day:02d}', 'notes': '', **extra}
    return [event('Fellesøving Korps', 2, '17:30'),
        event('Kulturskolen Øving Mia', 3, '14:15'),
        event('Trening', 3, '16:55', usual_activity={
            'preparation': 'Wear tights and put her hair in a ponytail.'}),
        event('Gruppeøving Korps', 5, '15:40'),
        event('Trening gruppe 1', 5, '17:00', usual_activity={
            'preparation': 'Wear tights and put her hair in a ponytail.'},
            notes='Kom klar med turndrakt eller tettsittende klær; oppsatt hår. '
                'Ikkje gå i apparat før treninga startar.')]


# Exact first authored E45 composer draft from the failed 1eb0324 trial.
# Its correct Tuesday tights sentence was wrongly lent to Thursday.
OBSERVED = (
    "Over the next seven days, the household should prepare for Mia's scheduled activities, "
    'ensuring she brings her instrument and sheet music for the band rehearsal on Monday 2 November '
    'from 17:30 to 19:30, and her instrument and sheet music for the music orchestra practice on '
    'Tuesday 3 November from 14:15 to 15:00. For her rhythmic gymnastics session on Tuesday 3 November '
    'from 16:55 to 18:00, Mia needs to wear tights, put her hair in a ponytail, and bring a water bottle. '
    'On Thursday 5 November, she has a brief korps group exercise from 15:40 to 16:00 at Elm School, '
    'followed by gymnastics from 17:00 to 18:30 where she must arrive in a leotard or close-fitting '
    'clothes with her hair tied up, bring a water bottle, and stay off the apparatus until training starts.')

CONTROL = ('On Tuesday 3 November, she should wear tights and have her hair in a ponytail. '
    'On Thursday 5 November, arrive in a leotard or close-fitting clothes, with hair tied up, '
    'and stay off the apparatus until training starts.')


class PreparationDateScopeTests(unittest.TestCase):
    def test_writer_links_recognised_rules_and_venues_to_observed_occurrences(self):
        appointments=events()
        for number,event in enumerate(appointments):
            event['event_handle']=f'event_{number}'
        appointments[0]['location']='Fictional rehearsal room'
        appointments[2]['notes']='If she competes, do not use the apparatus before the coach arrives.'
        appointments[2]['location']='Turnhallen'
        appointments[2]['usual_activity']['usual_venue']='Town gym'
        appointments[4]['usual_activity']['usual_venue']='Town gym'
        data={'query_scope':{'start':'2026-11-02T00:00:00+01:00','last_included_date':'2026-11-08'},
            'events':appointments}
        row={'tool':'calendar_lookup','outcome_ids':[1],'status':'ok','source_read':True,
            'evidence_handle':'proof_1','data':data}
        state=SimpleNamespace(turn={'primary_outcomes':[{'outcome_id':1}],'outcome_observations':[row],
            'request_plan':{'reply_language':'en-GB'}},handles={'proof_1':{'kind':'evidence','value':{'data':data}}})
        before=deepcopy(data)
        calendar,=observed_reply_context(state)['calendar_reads']
        self.assertEqual(calendar['reference'],'proof_1')
        roles,=calendar['dated_organiser_rules']['items']
        self.assertEqual(roles,{'appointment':'Trening gruppe 1','event_reference':'event_4',
            'weekday_and_date':'thursday 2026-11-05',
            'rules':['leotard_or_close_fitting_clothes','arrival_condition','apparatus_use_timing']})
        instruction=calendar['dated_organiser_rules']['instruction']
        self.assertIn('leotard or close-fitting clothes',instruction)
        self.assertIn('Name the apparatus in its own prohibition',instruction)
        state.turn['request_plan']['reply_language']='nb-NO'
        local,=observed_reply_context(state)['calendar_reads']
        self.assertNotIn('leotard or close-fitting clothes',local['dated_organiser_rules']['instruction'])
        tuesday,thursday=calendar['appointment_venue_roles']['items']
        self.assertEqual(tuesday['calendar_location'],'Turnhallen')
        self.assertIsNone(thursday['calendar_location'])
        dated_locations = calendar['appointment_venue_roles']['dated_calendar_locations']
        self.assertEqual([item['event_reference'] for item in dated_locations],
            [event['event_handle'] for event in appointments])
        self.assertEqual(dated_locations[0], {
            'event_reference': 'event_0',
            'appointment': appointments[0]['title'],
            'weekday_and_date': 'monday 2026-11-02',
            'calendar_location': 'Fictional rehearsal room',
        })
        self.assertEqual(dated_locations[2]['weekday_and_date'], 'tuesday 2026-11-03')
        self.assertEqual(dated_locations[2]['calendar_location'], 'Turnhallen')
        self.assertEqual(dated_locations[4]['weekday_and_date'], 'thursday 2026-11-05')
        self.assertIsNone(dated_locations[4]['calendar_location'])
        self.assertEqual(local['appointment_venue_roles']['dated_calendar_locations'][4]['weekday_and_date'],
            'torsdag 2026-11-05')
        self.assertEqual(data,before)
        state.handles.clear()
        self.assertEqual(observed_reply_context(state),{})

    def test_same_day_venues_show_both_recorded_and_unconfirmed_locations(self):
        band, training = events()[3:]
        band.update(event_handle='event_band', location='Fictional rehearsal room')
        training.update(event_handle='event_training', location='')
        training['usual_activity']['usual_venue'] = 'Fictional gym'
        data = {
            'query_scope': {'start': '2026-11-05T00:00:00+01:00', 'last_included_date': '2026-11-05'},
            'events': [band, training],
        }
        row = {
            'tool': 'calendar_lookup', 'outcome_ids': [1], 'status': 'ok', 'source_read': True,
            'evidence_handle': 'proof_1', 'data': data,
        }
        state = SimpleNamespace(
            turn={'primary_outcomes': [{'outcome_id': 1}], 'outcome_observations': [row],
                  'request_plan': {'reply_language': 'en-GB'}},
            handles={'proof_1': {'kind': 'evidence', 'value': {'data': data}}},
        )

        original = deepcopy(data)
        calendar, = observed_reply_context(state)['calendar_reads']
        venues = calendar['appointment_venue_roles']
        self.assertEqual(venues['dated_calendar_locations'], [
            {'event_reference': 'event_band', 'appointment': band['title'],
             'weekday_and_date': 'thursday 2026-11-05', 'calendar_location': 'Fictional rehearsal room'},
            {'event_reference': 'event_training', 'appointment': training['title'],
             'weekday_and_date': 'thursday 2026-11-05', 'calendar_location': None},
        ])
        self.assertEqual(venues['items'], [
            {'event_reference': 'event_training', 'appointment': training['title'],
             'calendar_location': None, 'usual_venue': 'Fictional gym'},
        ])
        self.assertEqual(data, original)

    def test_exact_authored_drafts_keep_their_correct_clothing_dates(self):
        for body in (OBSERVED, OBSERVED.replace('should prepare for', 'should focus on')):
            with self.subTest(body=body[:75]):
                self.assertIsNotNone(dated_preparation_sections(body, events()))
                validate_preparation_restrictions(body, events())

    def test_instrument_and_water_introductions_do_not_disable_clothing_scope(self):
        for prefix in ('Bring the instrument on Monday 2 November. ',
                'Mia needs sheet music on Monday 2 November. ',
                'Pack water for the rehearsal on Monday 2 November. '):
            with self.subTest(prefix=prefix):
                validate_preparation_restrictions(prefix+CONTROL, events())

    def test_common_and_unlabelled_mandatory_tights_still_apply_to_thursday(self):
        for prefix in ('Wear tights to every session. ', 'Wear tights. '):
            with self.subTest(prefix=prefix), self.assertRaises(ToolError):
                validate_preparation_restrictions(prefix+CONTROL, events())

    def test_thursday_cannot_borrow_its_alternative_or_restriction_from_another_day(self):
        for body in (CONTROL.replace('a leotard or close-fitting clothes', 'tights'),
                CONTROL.replace('stay off the apparatus until training starts', 'bring water')):
            with self.subTest(body=body), self.assertRaises(ToolError):
                validate_preparation_restrictions(body, events())

    def test_repeated_weekdays_and_distinct_same_day_rules_remain_conservative(self):
        original=events();tuesday=original[2];thursday=original[4]
        repeated=deepcopy(thursday)
        repeated.update(start='2026-11-10T17:00:00+01:00', local_start_date='2026-11-10')
        same_day=deepcopy(tuesday)
        same_day.update(start='2026-11-05T16:00:00+01:00', local_start_date='2026-11-05')
        for body, sources in ((CONTROL, [tuesday,repeated]),
                (CONTROL.replace('Tuesday 3 November', 'Thursday 5 November'), [same_day,thursday])):
            with self.subTest(body=body), self.assertRaises(ToolError):
                validate_preparation_restrictions(body,sources)

    def test_a_date_after_clothing_still_does_not_create_an_ambiguous_partition(self):
        body=CONTROL.replace('On Tuesday 3 November, she should wear tights',
            'She should wear tights on Tuesday 3 November')
        self.assertIsNone(dated_preparation_sections(body,events()))
        with self.assertRaises(ToolError):validate_preparation_restrictions(body,events())

    def test_an_unknown_weekday_cannot_hide_a_mandatory_clothing_claim(self):
        body=CONTROL.replace('Tuesday 3 November','Friday 6 November')
        self.assertIsNone(dated_preparation_sections(body,events()))
        with self.assertRaises(ToolError):validate_preparation_restrictions(body,events())


class AbstractVenueCopulaTests(unittest.TestCase):
    def setUp(self):
        self.event={'location':'','usual_activity':{'usual_venue':'Elm School'}}

    def test_unnamed_location_copula_cannot_confirm_the_occurrence(self):
        for body in ('The location is the usual venue for this activity.',
                'The venue is not only the usual location.',
                'Stedet er den vanlige lokasjonen.'):
            with self.subTest(body=body),self.assertRaises(ToolError):
                validate_abstract_usual_venue(body,[self.event])

    def test_habitual_background_and_local_conditions_remain_valid(self):
        for body in ('The usual venue is Elm School.',
                'The location is not the usual venue.',
                'If the location is the usual venue, check before travelling.',
                'Assuming the location is the usual venue, allow time to get there.',
                'Check if the location is the usual venue.',
                'Is it true that the location is the usual venue?',
                'What if the location is the usual venue?'):
            with self.subTest(body=body):validate_abstract_usual_venue(body,[self.event])

    def test_actual_recorded_locations_and_ambiguous_event_sets_keep_their_scope(self):
        body='The location is the usual venue for this activity.'
        validate_abstract_usual_venue(body,[{**self.event,'location':'Elm School'}])
        validate_abstract_usual_venue(body,[self.event,deepcopy(self.event)])


class ConnectedCalendarScopeTests(unittest.TestCase):
    def setUp(self):
        self.packets=[{'data':{'events':[], 'query_scope':{
            'source_ids':['calendar.family']}},'coverage':{'failures':[]}}]

    def test_school_records_cannot_lend_scope_to_a_later_exhaustive_claim(self):
        body=('There is no recorded usual school finish time for Sunday, so the after-school window '
            'cannot be defined from the records, but this gymnastics session is the only appointment '
            'scheduled for her on that day.')
        with self.assertRaises(ToolError):validate_calendar_coverage(body,self.packets)
        with self.assertRaises(ToolError):validate_calendar_coverage(
            'No other appointments are scheduled for Mia.',self.packets)

    def test_qualified_calendar_counts_and_local_negation_keep_their_meaning(self):
        for body in ('This is the only appointment scheduled in the connected calendar.',
                'The checked records show no other appointments are scheduled.',
                'This is not the only appointment scheduled for her.',
                'I cannot confirm whether this is the only appointment scheduled for her.',
                'Is this the only appointment scheduled for her?',
                'Could this be the only appointment scheduled for her?',
                'The checked calendar lists a birthday reminder and the only appointment scheduled for her.'):
            with self.subTest(body=body):validate_calendar_coverage(body,self.packets)

    def test_non_calendar_reads_and_non_exhaustive_replies_are_unaffected(self):
        validate_calendar_coverage('Only the birthday was requested.',self.packets)
        validate_calendar_coverage('The rehearsal starts at 17:30.',self.packets)
        validate_calendar_coverage('This is the only appointment scheduled.',[{'data':{'profile':{}}}])


    def test_an_independent_subject_cannot_borrow_records_or_weather_modality(self):
        for body in (
                'There is no school finish in the records, and this is the only appointment scheduled for Mia.',
                'There is no school finish in the records;this is the only appointment scheduled for Mia.',
                'It may rain, and this is the only appointment scheduled for Mia.',
                'It may rain;this is the only appointment scheduled for Mia.',
                'The records do not give a school finish, this is the only appointment scheduled for Mia.'):
            with self.subTest(body=body),self.assertRaises(ToolError):
                validate_calendar_coverage(body,self.packets)


class DirectedUsualVenueTests(unittest.TestCase):
    def setUp(self):
        self.event={'location':'','usual_activity':{'usual_venue':'Elm School'}}

    def test_appended_usual_label_does_not_authorise_sending_the_kit_to_that_place(self):
        for body in (
                "For Mia's band rehearsal next Monday, she should bring her instrument and sheet music "
                '(notar) to Elm School, which is the usual venue for this session.',
                'Mia must take her instrument to Elm School, the usual venue.',
                'Assuming the instrument is packed, she should bring it to Elm School, the usual venue.'):
            with self.subTest(body=body),self.assertRaises(ToolError):
                validate_usual_venues(body,[self.event])

    def test_local_assumptions_habitual_background_negation_and_questions_are_kept(self):
        for body in (
                'Assuming the usual venue, she should bring her instrument to Elm School.',
                'If the rehearsal uses the usual venue, Mia should bring her instrument to Elm School.',
                'If she should bring the instrument to Elm School, check the venue first.',
                'The rehearsal usually takes place at Elm School.',
                "Mia doesn't need to bring the instrument to Elm School.",
                'Does Mia need to bring her instrument to Elm School?',
                'Is the rehearsal scheduled at Elm School?'):
            with self.subTest(body=body):validate_usual_venues(body,[self.event])

    def test_the_actual_confirmed_calendar_destination_does_not_need_a_usual_assumption(self):
        validate_usual_venues('Mia should bring her instrument to Elm School.',
            [{**self.event,'location':'Elm School'}])

    def test_named_venue_article_preserves_habit_and_dated_destination_roles(self):
        event={'location':'','usual_activity':{'usual_venue':'Example Gym'}}
        for body in ('The rehearsal is usually held at the Example Gym.',
                'Gymnastics is usually held at Example Gym.',
                'Gymnastics usually takes place at the Example Gym.',
                'Is gymnastics scheduled at the Example Gym?'):
            with self.subTest(body=body):validate_usual_venues(body,[event])
        for body in ('The rehearsal is scheduled at the Example Gym, the usual venue.',
                'She should bring her kit to the Example Gym, the usual venue.',
                'She usually wears her team colours, but she should bring her kit to the Example Gym, the usual venue.'):
            with self.subTest(body=body),self.assertRaises(ToolError):validate_usual_venues(body,[event])

    def test_venue_check_and_habitual_schedule_are_scoped_to_their_own_clause(self):
        event={'location':'','usual_activity':{'usual_venue':'Example Gym'}}
        for body in ('Check whether practice is scheduled at the Example Gym.',
                'Please check whether practice is planned at the usual venue, Example Gym.',
                'Check whether practice is scheduled between 17:30 and 19:30 at Example Gym.',
                'The rehearsal is normally scheduled at the Example Gym, its usual venue.',
                'Sjekk om øvinga er på Example Gym.',
                'Øvinga er vanlegvis planlagt på Example Gym.'):
            with self.subTest(body=body):validate_usual_venues(body,[event])
        for body in ('Check if it is open, but practice is scheduled at the Example Gym.',
                'Check if it is open but practice is scheduled at the Example Gym.',
                'Check if it is open: practice is scheduled at the Example Gym.',
                'Check if it is open — practice is scheduled at the Example Gym.',
                'She normally brings water, but practice is scheduled at the Example Gym, its usual venue.',
                'Sjekk om døra er open, men øvinga er planlagt på Example Gym, den vanlege staden.'):
            with self.subTest(body=body),self.assertRaises(ToolError):validate_usual_venues(body,[event])


if __name__=='__main__':unittest.main()
