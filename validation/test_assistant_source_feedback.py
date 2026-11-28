"""Actual correction boundaries: native prose is not an extra selected source."""
from copy import deepcopy
import json
import unittest

from jarvis.assistant_protocol import ToolError
from jarvis.assistant_qualifications import validate_usual_venues
from jarvis.assistant_runtime import UNVERIFIED_DRAFT_PREFIX, UNVERIFIED_DRAFT_MARKER
from jarvis.assistant_source_composition import SourceComposer
from test_assistant_source_composition import FakeProvider, make, packets


class TestSourceFeedback(unittest.TestCase):
    def test_initial_error_cannot_smuggle_rejected_native_prose_or_unselected_venue(self):
        composer, provider, _ = make()
        native = 'The rehearsal is scheduled at Unselected Hall Z.'
        error = ToolError('answer_not_grounded', 'The unqualified sentence is: ' + native)
        original_error = deepcopy(vars(error))
        composer.set_initial_native_rejection(native, error,
            prefix=UNVERIFIED_DRAFT_PREFIX, marker=UNVERIFIED_DRAFT_MARKER)
        composer.draft()
        requests = json.dumps(provider.requests, ensure_ascii=False)
        self.assertNotIn(native, requests)
        self.assertNotIn('Unselected Hall Z', requests)
        self.assertNotIn(error.message, requests)
        first_writer = json.loads(provider.requests[-1][0]['messages'][1]['content'])
        feedback = first_writer['actual_rejected_native_draft_data']['actual_source_guard_feedback']
        self.assertEqual(feedback, {'code': 'answer_not_grounded'})
        self.assertEqual(vars(error), original_error)

    def test_real_composed_draft_feedback_survives_single_correction_without_reselection(self):
        composer, provider, _ = make()
        composer.set_initial_native_rejection('A rejected native sentence.',
            ToolError('answer_not_grounded', 'Do not supply this native error quotation.'),
            prefix=UNVERIFIED_DRAFT_PREFIX, marker=UNVERIFIED_DRAFT_MARKER)
        first = composer.draft()
        selection = deepcopy(composer.selection_result)
        error = ToolError('answer_not_grounded', 'Actual writer correction about its own draft.')
        composer.reject(error)
        correction = composer.correction_data(prefix=UNVERIFIED_DRAFT_PREFIX, marker=UNVERIFIED_DRAFT_MARKER)
        composer.draft(correction=correction)
        data = json.loads(provider.requests[-1][0]['messages'][1]['content'])
        actual = json.dumps(data['rejected_draft_correction_data'])
        self.assertIn(first, actual)
        self.assertIn(error.message, actual)
        self.assertNotIn('Do not supply this native error quotation.', json.dumps(provider.requests))
        self.assertEqual(composer.selection_result, selection)
        self.assertEqual(len(provider.requests), 3)
        self.assertEqual(composer.budget.writers, 2)
        self.assertEqual(provider.requests[-1][1]['timeout_seconds'], 18)

    def test_omitted_venue_choice_keeps_its_own_safe_writer_draft_for_a_real_clothing_repair(self):
        from jarvis.assistant_qualifications import validate_preparation_restrictions
        source=packets();event=source[0]['packet']['data']['events'][0]
        event['title']='Gymnastics'
        event['notes']='Arrive in a leotard or close-fitting clothes. Stay off the apparatus until training starts.'
        event['usual_activity'].update(activity='gymnastics',title='Gymnastics',
            equipment=['water bottle'],preparation='Wear tights and put her hair in a ponytail.')
        before=deepcopy(source)
        good=('Arrive in a leotard or close-fitting clothes with hair tied up, bring water, '
              'and stay off the apparatus until training starts.')
        bad=good+' You must also wear tights.'
        composer,provider,_=make(source=source);provider.answers=[bad,good]
        first=composer.draft();selection=deepcopy(composer.selection_result)
        self.assertEqual(selection['saved_venue_names'],'omit')
        with self.assertRaises(ToolError) as caught:validate_preparation_restrictions(first,[event])
        self.assertIn('saved_clothing_default',caught.exception.issue_kinds)
        composer.reject(caught.exception)
        correction=composer.correction_data(prefix=UNVERIFIED_DRAFT_PREFIX,marker=UNVERIFIED_DRAFT_MARKER)
        final=composer.draft(correction=correction)
        sent=json.loads(provider.requests[-1][0]['messages'][1]['content'])
        retained=sent['rejected_draft_correction_data']['unverified_completed_draft_data']
        self.assertEqual(retained,UNVERIFIED_DRAFT_PREFIX+bad)
        self.assertIn('extra mandatory tights',json.dumps(sent['rejected_draft_correction_data']))
        validate_preparation_restrictions(final,[event])
        self.assertEqual(final,good);self.assertEqual(composer.selection_result,selection)
        self.assertEqual(source,before);self.assertEqual(composer.original_packets,before)
        self.assertEqual(len(provider.requests),3);self.assertEqual(composer.budget.writers,2)

    def test_non_grounding_or_user_input_rejections_do_not_admit_initial_data(self):
        for error in (ToolError('source_changed', 'Changed.'),
                ToolError('answer_date_mismatch', 'Wrong source date.'),
                ToolError('answer_not_grounded', 'Needs input.', needs_user=True),
                ToolError('answer_not_grounded', 'Missing.', missing=['venue'])):
            with self.subTest(code=error.code, missing=error.missing):
                composer, provider, _ = make()
                with self.assertRaises(ValueError):
                    composer.set_initial_native_rejection('Rejected prose.', error,
                        prefix=UNVERIFIED_DRAFT_PREFIX, marker=UNVERIFIED_DRAFT_MARKER)
                self.assertFalse(provider.requests)

    def test_writer_vocabulary_follows_only_primary_selected_language(self):
        for language, included, excluded in (
                ('en-GB', 'Musical scores are sheet music', ('musikalske', 'må ta med', 'notar')),
                ('nb-NO', 'musikalske noter er noter', ('Musical scores are sheet music', 'musikalske notar')),
                ('nn-NO', 'musikalske notar er notar', ('Musical scores are sheet music', 'musikalske noter'))):
            with self.subTest(language=language):
                clock = [0.]
                provider = FakeProvider(clock)
                composer = SourceComposer(provider, original_packets=packets(),
                    literal_request='Identical literal request for every chosen reply language.',
                    reply_language=language, trusted_now='2026-11-02T10:00:00+01:00',
                    seconds=25, clock=lambda: clock[0])
                composer.draft()
                rules = provider.requests[-1][0]['messages'][0]['content']
                self.assertIn(included, rules)
                for text in excluded:
                    self.assertNotIn(text, rules)
                self.assertEqual(len(provider.requests), 2)
                self.assertEqual(composer.reference['reply_language'], language)

    def test_multi_occurrence_feedback_does_not_borrow_another_calendar_venue(self):
        usual = {'usual_venue': 'Gymnastics Building in Ulsteinvik'}
        events = [{'location': 'Turnhallen', 'usual_activity': usual},
            {'location': '', 'usual_activity': usual}]
        with self.assertRaises(ToolError) as caught:
            validate_usual_venues('On Thursday, she must arrive at the Gymnastics Building in Ulsteinvik.', events)
        self.assertEqual(caught.exception.code, 'answer_not_grounded')
        self.assertNotIn('Turnhallen', caught.exception.message)
        self.assertIn('matching occurrence calendar location', caught.exception.message)
        validate_usual_venues('Assuming the usual venue, Gymnastics Building in Ulsteinvik, check it for Thursday.', events)


if __name__ == '__main__':
    unittest.main()
