"""A selected age remains owned by its person and date, not a numeric union."""
from datetime import date
import unittest

from jarvis.assistant_age_claims import validate_household_ages
from jarvis.assistant_protocol import ToolError
from jarvis.assistant_runtime import AssistantCoordinator


class DatedAgeTests(unittest.TestCase):
    def setUp(self):
        self.today=date(2026,8,20)
        self.members=[{'id':'mia','preferred_name':'Mia'},{'id':'benny','preferred_name':'Benny'}]
        self.before={'household_profiles':[{'id':'mia','preferred_name':'Mia',
            'age_years':13,'age_as_of':'2026-08-20'}]}
        self.birthday={'household_profiles':[{'id':'mia','preferred_name':'Mia',
            'age_years':14,'age_as_of':'2026-08-21'}]}

    def check(self,answer,*packets,**kw):
        return validate_household_ages(answer,list(packets),self.members,today=self.today,
            read_dates=lambda text,dates:AssistantCoordinator.written_calendar_dates(None,text,dates),**kw)

    def test_today_and_birthday_require_their_actual_dated_age(self):
        self.check('Mia is 13 years old today.',self.before)
        self.check('Tomorrow, on Friday 21 August 2026, Mia will be 14 years old.',self.birthday)
        for packets in ((self.before,),(self.birthday,),(self.before,self.birthday),()):
            with self.subTest(packets=packets),self.assertRaises(ToolError):
                self.check('Tomorrow, on Friday 21 August 2026, Mia will still be 13 years old.',*packets)

    def test_calendar_date_does_not_supply_an_age(self):
        with self.assertRaises(ToolError):
            self.check('Mia is 14 years old on 2026-08-21.',{'events':[],
                'age_as_of':'2026-08-21','start':'2026-08-21','age_years':14})

    def test_norwegian_and_ordinal_or_abbreviated_dates_preserve_the_year(self):
        for answer in ('I morgen er Mia 14 år.', 'Mia er 14 år den 21. august 2026.',
                'Mia er 14 år den 21 aug. 2026.', 'Mia fyller 14 i morgen.'):
            with self.subTest(answer=answer):self.check(answer,self.birthday)
        with self.assertRaises(ToolError):self.check('Mia er fortsatt 13 år i morgen.',self.before)
        with self.assertRaises(ToolError):self.check('I morgen er Mia 13 år.',self.before)

    def test_one_person_cannot_borrow_another_persons_age(self):
        other={'household_profiles':[{'id':'benny','preferred_name':'Benny',
            'age_years':14,'age_as_of':'2026-08-21'}]}
        with self.assertRaises(ToolError):self.check('Mia turns 14 tomorrow.',other)

    def test_pronouns_need_a_bound_person_and_second_person_uses_actual_speaker(self):
        self.check('She is 14 years old tomorrow.',self.birthday,focus_members=['mia'])
        self.check('You are 14 years old tomorrow.',self.birthday,speaker_id='mia')
        with self.assertRaises(ToolError):
            self.check('She is 13 years old tomorrow.',self.before,focus_members=['mia'])
        with self.assertRaises(ToolError):
            self.check('You are 14 years old tomorrow.',self.birthday,speaker_id='benny')

    def test_multiple_named_claims_and_birth_date_do_not_cross_lend(self):
        self.check('Mia is 13 years old today, born 21 August 2012.',self.before)
        self.check('Mia is 13 years old today. Tomorrow she will be 14 years old.',self.before,self.birthday)
        with self.assertRaises(ToolError):
            self.check('Mia is 13 years old today. Tomorrow she will be 13 years old.',self.before,self.birthday)

    def test_separate_ages_in_one_sentence_keep_their_own_date(self):
        self.check('Mia is 13 years old today and Mia will be 14 years old tomorrow.',self.before,self.birthday)
        with self.assertRaises(ToolError):
            self.check('Mia is 13 years old today and Mia will be 13 years old tomorrow.',self.before,self.birthday)
        self.check('Mia has rehearsal today, and she will be 14 years old tomorrow.',self.birthday,focus_members=['mia'])
        self.check('Mia will be 14 years old tomorrow and has rehearsal today.',self.birthday,focus_members=['mia'])

    def test_calendar_only_pronoun_cannot_bypass_missing_age_proof(self):
        with self.assertRaises(ToolError):
            self.check('Tomorrow she will still be 13 years old.',household_context=True)
        # No household source, named person or binding: a world-knowledge
        # pronoun remains outside this household-specific finite check.
        self.check('She is 90 years old.')

    def test_primary_focus_owns_pronouns_despite_other_name_mentions(self):
        other={'household_profiles':[{'id':'benny','preferred_name':'Benny',
            'age_years':40,'age_as_of':'2026-08-20'}]}
        with self.assertRaises(ToolError):
            self.check('Mia is 13 years old today. Benny is relaxing. He is 13 years old today.',
                self.before,other,focus_members=['benny'])
        self.check('Mia is 13 years old today. Benny is relaxing. He is 40 years old today.',
            self.before,other,focus_members=['benny'])
        with self.assertRaises(ToolError):
            self.check('Mia is 13 years old today. Benny is talking to Mia. He is 13 years old today.',
                self.before,other,focus_members=['benny'])
        with self.assertRaises(ToolError):
            self.check('Mia is 13 years old today. Benny is relaxing. He is 40 years old today.',self.before,other)

    def test_nested_uncertainty_historical_reports_and_non_age_objects_are_not_current_ages(self):
        for answer in ('I cannot confirm whether Mia is 14 years old tomorrow.',
                'I cannot confirm that Mia is 14 years old tomorrow.',
                "The old note says 'Mia is 13 years old today'.",
                'Mia turns 90 degrees.', 'Mia fyller 14 glass med vann.'):
            with self.subTest(answer=answer):self.check(answer,household_context=True)

    def test_unambiguous_date_and_relative_date_must_agree(self):
        with self.assertRaises(ToolError):
            self.check('Tomorrow Mia is 13 years old on 20 August 2026.',self.before)

    def test_a_unique_primary_selected_age_date_need_not_be_repeated_in_prose(self):
        self.check('Mia will be 14 years old.',self.birthday)
        self.check('She will be 14 years old.',self.birthday,focus_members=['mia'])
        self.check('Mia is 14 years old.',self.birthday)
        self.today=date(2026,8,21)
        self.check('Mia was 13 years old.',self.before)
        for answer in ('Mia is 13 years old.', 'She is 14 years old.'):
            with self.subTest(answer=answer),self.assertRaises(ToolError):
                self.check(answer,self.before,self.birthday,focus_members=['mia'])

    def test_date_selection_never_uses_the_claimed_age_or_an_inconsistent_tense(self):
        with self.assertRaises(ToolError):self.check('Mia will be 13 years old.',self.before)
        with self.assertRaises(ToolError):self.check('Mia was 14 years old.',self.birthday)

    def test_another_persons_date_cannot_create_an_ambiguous_year(self):
        other={'household_profiles':[{'id':'benny','preferred_name':'Benny',
            'age_years':40,'age_as_of':'2025-08-21'}]}
        self.check('Mia will be 14 years old on 21 August.',self.birthday,other,focus_members=['mia'])
        with self.assertRaises(ToolError):
            self.check('Mia will be 14 years old on 21 August 2025.',self.birthday,other,focus_members=['mia'])

    def test_ordinary_dates_durations_questions_negations_and_other_people_are_unchanged(self):
        for answer in ('Mia has rehearsal tomorrow at 17:30.', 'Mia is 14 minutes away.',
                'Is Mia 14 years old?', 'Mia is not 14 years old.', 'Albert is 14 years old.'):
            with self.subTest(answer=answer):self.check(answer)


if __name__=='__main__':unittest.main()
