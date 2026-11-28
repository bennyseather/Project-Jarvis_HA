"""Clock facts cannot lend their dates to unrelated appointment claims."""
from datetime import date
import unittest

from jarvis.assistant_date_claims import (
    calendar_date_literals, calendar_weekday_literals, calendar_weekday_options, explicit_next_weekday,
    without_verified_clock_clauses,
)
from jarvis.assistant_protocol import ToolError
from jarvis.assistant_runtime import AssistantCoordinator


class ClockDateScopeTests(unittest.TestCase):
    def test_written_weekdays_are_literal_reference_names(self):
        self.assertEqual(calendar_weekday_literals('SØNDAG or Saturday? Sunday, not Mondays or Frıday.'),[
            {'text':'SØNDAG','weekday':'Sunday'},{'text':'Saturday','weekday':'Saturday'},
        ])
        self.assertEqual(calendar_weekday_options('And Søndag or Friday?'),('Sunday','Friday'))
        for text in ('Sunday or tomorrow?', 'Søndag eller i morgen?', 'The day after Sunday',
                'Mandag 2. november'):
            with self.subTest(text=text):
                self.assertEqual(calendar_weekday_options(text),())

    def test_explicit_next_weekday_requires_one_written_anchor(self):
        self.assertEqual(explicit_next_weekday('What is scheduled next Monday?'), 'Monday')
        self.assertEqual(explicit_next_weekday('Kva skjer neste måndag?'), 'Monday')
        for text in ('on Monday', 'Monday or next Monday', 'next Monday or Tuesday',
                     'the day after next Monday', 'next Monday or tomorrow', 'next Monday 9 November'):
            with self.subTest(text=text):
                self.assertIsNone(explicit_next_weekday(text))

    def test_calendar_literals_project_both_date_orders_without_assuming_a_year(self):
        text='2. november, November 9th, 2027, or 2028-03-01 at 17:30'
        self.assertEqual(calendar_date_literals(text),[
            {'text':'2. november','month':11,'day':2},
            {'text':'November 9th, 2027','month':11,'day':9,'year':2027},
            {'text':'2028-03-01','month':3,'day':1,'year':2028},
        ])
        self.assertEqual(calendar_date_literals('Sunday at 17:30, 31 April or 2027-02-29'),[])
        self.assertEqual(calendar_date_literals('5 Aprıl'),[])
        self.assertEqual(calendar_date_literals('29. februar'),[{'text':'29. februar','month':2,'day':29}])

    def setUp(self):
        self.today=date(2026,11,2)
        self.parse=AssistantCoordinator.__new__(AssistantCoordinator).written_calendar_dates

    def check(self,text):
        return without_verified_clock_clauses(text,self.today,self.parse)

    def test_supported_standalone_clock_forms_are_checked_against_the_clock(self):
        for text in ('Today is 2 November 2026.','Today is Monday, November 2, 2026.',
                'Today is Monday 2026-11-02.','Today is 2026-11-02',
                'I dag er det mandag 2. november 2026.','Dagens dato er 2. november.',
                'Today is 2 Nov. 2026.','Today is Nov. 2, 2026.'):
            with self.subTest(text=text):self.assertEqual(self.check(text),'')

    def test_an_actual_wrong_clock_date_cannot_borrow_an_appointment_date(self):
        for text in ('Today is 14 November 2026.','Today is Tuesday 2 November 2026.',
                'Today is 2 November 2025.','Today is 2026-02-30.',
                'I dag er det 14. november 2026.','Today is 2 Nov. 2025.',
                'Today is Nov. 2, 2025.'):
            with self.subTest(text=text):
                with self.assertRaises(ToolError) as caught:self.check(text)
                self.assertEqual(caught.exception.code,'answer_date_mismatch')

    def test_a_verified_clock_span_does_not_erase_the_same_date_elsewhere(self):
        for boundary in (' ','\n','\n\n'):
            other='Mia has no appointments on 2 November.'
            result=self.check('Today is 2 November 2026.'+boundary+other)
            self.assertEqual(result,boundary+other)
            self.assertEqual(self.parse(result,{'2026-11-14'}),{'2026-11-02'})

    def test_clock_after_named_month_is_not_an_additional_date(self):
        dates = {'2026-11-02'}
        for clock in ('17:30','17.30','09:15','09.15'):
            with self.subTest(clock=clock):
                self.assertEqual(self.parse('Mandag 2. november '+clock,dates),dates)
        self.assertEqual(self.parse('Monday, November 2 at 17:30',dates),dates)

    def test_rejected_weekday_feedback_names_the_checked_date_and_weekday(self):
        dates = {'2026-11-02'}
        for text in ('Tirsdag 2. november','Tuesday 2026-11-02'):
            with self.subTest(text=text),self.assertRaises(ToolError) as caught:
                self.parse(text,dates)
            self.assertEqual(caught.exception.code,'answer_date_mismatch')
            self.assertIn('Monday 2026-11-02',caught.exception.message)

    def test_combined_quoted_and_ambiguous_roles_are_not_exempted(self):
        for text in ('Today is 2 November and Mia has no appointments.',
                'Today is 2 November; Mia has no appointments.',
                'The guide says “Today is 2 November 2026.”',
                '“Today is 2 November 2026.”','Appointments today: 2 November.'):
            with self.subTest(text=text):self.assertEqual(self.check(text),text)

    def test_only_the_verified_clock_span_changes_in_a_multi_topic_reply(self):
        text='Mia has an appointment on 14 November. Today is 2 November 2026. Benny’s birthday is 27 September.'
        self.assertEqual(self.check(text),
            'Mia has an appointment on 14 November.  Benny’s birthday is 27 September.')

    def test_leading_whitespace_is_preserved_while_the_whole_clock_date_is_scoped(self):
        for prefix in (' ','\n','\n\n  '):
            with self.subTest(prefix=repr(prefix)):
                self.assertEqual(self.check(prefix+'Today is 2 Nov. 2026.'),prefix)

    def test_an_independent_numeric_date_sentence_does_not_extend_a_complete_clock_clause(self):
        for first,second in (
                ('Today is 2 November 2026.','14 November has no appointments.'),
                ('Today is 2026-11-02.','2026-11-14 has no appointments.'),
                ('Today is 2 Nov.','14 November has no appointments.'),
                ('Today is 2 Nov.','2026-11-14 has no appointments.')):
            with self.subTest(first=first,second=second):
                self.assertEqual(self.check(first+' '+second),' '+second)
