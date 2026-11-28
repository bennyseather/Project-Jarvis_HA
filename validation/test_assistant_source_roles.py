"""Regressions for abstract usual-place assertions and the E07 lexical miss."""
from copy import deepcopy
import unittest
from jarvis.assistant_protocol import ToolError
from jarvis.assistant_qualifications import validate_usual_venues
from assistant_migration_extended import sunday_school_boundary_reply


class TestUsualVenueRoles(unittest.TestCase):
    def setUp(self):
        self.event={'location':'','usual_activity':{'id':'fixture-profile','usual_venue':'Elm School'}}

    def test_observed_unnamed_usual_location_still_asserts_occurrence(self):
        for reply in (
            'Øvinga er planlagt på den vanlige lokasjonen, men den eksakte adressen er ikke bekreftet for denne dagen.',
            'The rehearsal is scheduled at the usual location, but its exact address is unconfirmed.',
            'It is planned at her usual venue; confirm the exact address.',
        ):
            with self.subTest(reply=reply),self.assertRaises(ToolError) as caught:
                validate_usual_venues(reply,[self.event])
            self.assertEqual(caught.exception.code,'answer_not_grounded')

    def test_habitual_background_remains_distinct_from_dated_confirmation(self):
        validate_usual_venues('The usual venue is Elm School; check the location for this appointment.',[self.event])
        validate_usual_venues('Vanligvis er den på Elm School, men stedet er ikke bekreftet for denne dagen.',[self.event])

    def test_abstract_guard_abstains_on_local_negation_or_verification_question(self):
        # Abstention from this affirmative-claim check adds no source proof.
        for reply in (
            'The rehearsal is not scheduled at the usual location.',
            'Is the rehearsal scheduled at the usual location?',
            'Check whether the rehearsal is scheduled at the usual location.',
        ):
            with self.subTest(reply=reply):validate_usual_venues(reply,[self.event])

    def test_an_actual_recorded_venue_is_not_overruled_by_background_check(self):
        event=deepcopy(self.event);event['location']='Elm School'
        validate_usual_venues('The rehearsal is scheduled at the usual location, Elm School.',[event])

    def test_full_recorded_address_can_contain_another_events_usual_place(self):
        rehearsal={**deepcopy(self.event),'title':'Rehearsal'}
        chess={'title':'Chess','location':'Elm School, Room 2'}
        events=[rehearsal,chess]
        validate_usual_venues('Chess is at Elm School, Room 2.',events,recorded_events=events)
        for text in ('Rehearsal is at Elm School, Room 2.',
                     'Chess is at Elm School.', 'Chess is at Elm School, Room 21.',
                     'Chess is at Elm School, Room 2 and so is rehearsal.'):
            with self.subTest(text=text),self.assertRaises(ToolError):
                validate_usual_venues(text,events,recorded_events=events)

    def test_narrow_abstract_check_abstains_on_ambiguous_multi_event_proof(self):
        # This is only the guard's defined scope, not a semantic acceptance test.
        other=deepcopy(self.event);other['usual_activity']['id']='different-profile'
        validate_usual_venues('The rehearsal is scheduled at the usual location.',[self.event,other])


class TestSundayBoundaryFixtureAssertion(unittest.TestCase):
    def test_observed_missing_school_token_does_not_erase_clear_boundary_disclosure(self):
        reply=('Since Sunday is not a usual school day, there is no recorded usual finish time '
            'to define an after-school window, but the connected calendar lists gymnastics at18:00.')
        self.assertTrue(sunday_school_boundary_reply(reply))

    def test_disclosure_cannot_excuse_an_affirmative_unsupported_window(self):
        self.assertFalse(sunday_school_boundary_reply(
            'There is no recorded usual finish time to define an after-school window. '
            'The event is within the after-school window.'))

    def test_unrelated_unknown_finish_is_not_an_after_school_disclosure(self):
        self.assertFalse(sunday_school_boundary_reply('There is no recorded usual finish time for the restaurant shift.'))


if __name__=='__main__':unittest.main()
