"""A routine qualifier belongs to the actual clock claim, not unrelated kit."""
from copy import deepcopy
import unittest
from jarvis.assistant_protocol import ToolError
from jarvis.assistant_measurements import clocks,clock_occurrences
from jarvis.assistant_qualifications import validate_routine_times as check

DATA=[{'approved_personal_details':{'Mia':{'school':{'weekly_hours':{
    'monday':{'start':'08:15','end':'13:30'},'thursday':{'start':'08:15','end':'12:50'}}}}}}]

class RoutineClockScopes(unittest.TestCase):
    def test_derived_school_day_projection_cannot_supply_measurement_or_attendance_clocks(self):
        from jarvis.assistant_measurements import validate_measurements
        derived={'school_query_days':[{'member_id':'mia','date':'2026-11-09','weekday':'monday',
            'usual_finish':'13:30','boundary_status':'recorded_usual_finish'}]}
        for packet in (derived,{'data':derived}):
            with self.subTest(packet=packet),self.assertRaises(ToolError):
                validate_measurements('The school clock is 13:30.',[],[packet],[])
        validate_measurements('Her usual school finish is 13:30 on Monday.',[],DATA,[])

    def test_unrelated_kit_sentence_or_clause_never_qualifies_attendance(self):
        bad=(
            'School finishes at12:50. Bring her usual school kit.',
            'School finishes at12:50 and she needs her usual school kit.',
            'Pack her usual school kit; school finishes at12:50.',
            'Mia finishes at12:50, while Linda normally starts work at08:15.',
            'Mia usually finishes school at12:50. Tomorrow she will finish at12:50.',
            'According to her usual school-kit checklist, Mia finishes at12:50.',
            'She packs her usual school kit before she finishes school at12:50.',
            'Her usual school finish is12:50 so tomorrow she will finish school at12:50.',
            'Her usual school day starts early because she will finish school at12:50 tomorrow.',
            'School usually starts at08:15 and finishes early because tomorrow she will finish at12:50.',
            'Her usual school hours are12:50 so tomorrow school is over at12:50.',
            'She usually starts at08:15 and finishes at12:50 because tomorrow school is over at12:50.',
            'Her usual school finish is12:50 so tomorrow her dismissal is at12:50.',
            'She usually finishes at12:50 because tomorrow she will be at school until12:50.',
            'Hun slutter vanligvis kl12:50 så i morgen er skolen over kl12:50.')
        for answer in bad:
            with self.subTest(answer=answer),self.assertRaises(ToolError):check(answer,DATA)

    def test_time_predicates_and_routine_nouns_qualify_their_own_clocks(self):
        good=(
            'Mia usually finishes school at12:50 on Thursday.',
            'On Thursday, her usual school finish is12:50.',
            'Hun slutter vanligvis på skolen kl.12:50 på torsdag.',
            'Ho sluttar vanlegvis på skulen kl12.50 på torsdag.',
            'According to her usual timetable, she finishes at12:50.',
            'Usually at12:50 on Thursday.',
            "Mia's usual school finishes at12:50.",
            'School finishes at12:50 as usual.',
            'Som vanlig slutter Mia på skolen kl12.50.',
            'Hun er vanligvis ferdig på skolen kl12:50.',
            'Hun er vanligvis ferdig på skolen så tidlig som kl12:50.',
            'Mia usually finishes school so early, at12:50.',
            'Usual school hours:08:15–12:50.',
            '12:50 is her usual school finish.',
            'School normally starts at08:15 and finishes at12:50.',
            'She usually finishes school at13:30 on Monday and at12:50 on Thursday.',
            'Her usual school finish is not 13:30 on Saturday.',
            'There is no recorded usual school finish at13:30 on Saturday.',
            'Her usual school day never ends at13:30 on Saturday.',
            'Does her usual school day end at13:30 on Saturday?',
            'I cannot confirm her usual school finish at13:30 on Saturday.')
        for answer in good:
            with self.subTest(answer=answer):check(answer,DATA)

    def test_actual_selected_calendar_clock_keeps_its_existing_exemption(self):
        answer='School finishes at12:50. Bring her usual school kit.'
        with self.assertRaises(ToolError):check(answer,DATA)
        selected=deepcopy(DATA)+[{'events':[{'summary':'School appointment',
            'start':'2026-11-05T08:15:00+01:00','end':'2026-11-05T12:50:00+01:00'}]}]
        check(answer,selected)
        check('Her usual school day finishes at12:50. Bring her usual school kit.',DATA)

    def test_wrapped_whitespace_does_not_create_or_erase_a_qualification(self):
        for whitespace in (' ','\n','\n\n',' \n\t '):
            good='Mia usually'+whitespace+'finishes school at12:50 on Thursday.'
            bad='School finishes at12:50.'+whitespace+'Bring her usual school kit.'
            with self.subTest(whitespace=repr(whitespace)):
                check(good,DATA)
                with self.assertRaises(ToolError):check(bad,DATA)

    def test_contiguous_explicit_timetable_rows_are_not_a_prose_qualification(self):
        check('Usual school timetable:\nMonday:08:15–13:30\nThursday:08:15–12:50',DATA)
        with self.assertRaises(ToolError):check('Usual school timetable:\nMonday:08:15–13:30\nSchool finishes at12:50.',DATA)
        with self.assertRaises(ToolError):check('Usual school timetable:\nSaturday:08:15–13:30',DATA)
        with self.assertRaises(ToolError):check('Usual school timetable:\nSat:08:15–13:30',DATA)
        check('Usual school timetable:\nMon:08:15–13:30\nThu:08:15–12:50',DATA)

    def test_qualified_first_occurrence_does_not_bless_a_second_unqualified_clock(self):
        for separator in ('. ','; ',' but ',' while ',', and Mia '):
            answer='Mia usually finishes school at12:50'+separator+'finishes school at12:50.'
            with self.subTest(separator=separator),self.assertRaises(ToolError):check(answer,DATA)

    def test_shared_time_predicate_can_follow_an_actual_calendar_start(self):
        selected=deepcopy(DATA)+[{'events':[{'start':'2026-11-05T08:15:00+01:00','end':'2026-11-05T09:00:00+01:00'}]}]
        check('School normally starts at08:15 and finishes at12:50.',selected)

    def test_source_values_and_measurement_clock_notation_remain_unchanged(self):
        before=deepcopy(DATA)
        cases={'5:30–7:30 pm':{'17:30','19:30'},'kl12.50':{'12:50'},'12.50 NOK':set(),
            '2026-11-05T12:50:00+01:00':{'12:50'},'12:50 p.m.':{'12:50'}}
        for text,expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(clocks(text),expected)
                self.assertEqual({row['clock'] for row in clock_occurrences(text)[1]},expected)
        check('Her usual school finish is12:50.',DATA)
        self.assertEqual(DATA,before)


class RoutineClockCallerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from datetime import datetime,timezone
        import logging
        from unittest.mock import Mock
        from test_assistant_issues import HouseholdFixture
        from jarvis.assistant_runtime import AssistantCoordinator
        from jarvis.providers.local_first_provider import LocalFirstReasoningProvider,LocalReasoningPolicy
        self.f=HouseholdFixture();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.f.a.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
        mia=next(row for row in self.f.p._data['members'] if row['id']=='mia')
        mia['schedule']={'status':'confirmed','school':{'name':'Elm School',
            'time_basis':'usual routine; attendance and holidays unconfirmed',
            'weekly_hours':deepcopy(DATA[0]['approved_personal_details']['Mia']['school']['weekly_hours'])}}
        self.provider=LocalFirstReasoningProvider(LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',
            context_tokens=16384,fallback_to_openai=False,assistant_profile='qwen9b_outcomes_v7'),logging.getLogger('fixture'))
        self.provider.extract_completion_claims=Mock(return_value=[])
        self.provider._post=Mock(side_effect=AssertionError('No model call in routine-clock caller regression'))
        self.f.a.provider=self.provider;self.runtime=AssistantCoordinator(self.f.a)
        self.addAsyncCleanup(self.runtime.close)

    async def test_real_selected_routine_cannot_borrow_kit_qualifier_but_dated_calendar_still_supports_clock(self):
        from jarvis import assistant_outcomes as outcomes
        from jarvis.calendar_context import calendar_scope
        from test_assistant_outcomes import goal,answered
        with calendar_scope({'actor':'fictional-fixture','read':True,'write':False}):
            _,state=self.runtime.state('routine-caller','phone')
            state.turn={'id':'routine-caller','key':'routine-caller',
                'text':'When does Mia finish school on Thursday?'}
            outcomes.accept({'reply_language':'en-GB','requested_presentation':'none',
                'goals':[goal('Read usual school hours')]},state)
            arguments={'topics':['school'],'member_ids':['mia']}
            value=await self.runtime.tools.execute('household_read',arguments,state)
            outcomes.record_call('household_read',arguments,value,[1],state,source_read=True,effect='read')
            raw={'response_type':'answer','reply_language':'en-GB',
                'outcome_results':[answered(1,value['evidence_handle'])]}
            bad='School finishes at12:50. Bring her usual school kit.'
            for answer in (bad,'Her usual school finish is12:50 so tomorrow she will finish school at12:50.',
                    'Her usual school hours are12:50 so tomorrow school is over at12:50.',
                    'She usually starts at08:15 and finishes at12:50 because tomorrow school is over at12:50.'):
                with self.subTest(answer=answer),self.assertRaises(ToolError):
                    await self.runtime.review_answer({**deepcopy(raw),'answer':answer},state)
            for answer in ('Her usual school day finishes at12:50. Bring her usual school kit.',
                    'Usually at12:50 on Thursday.',
                    'Mia usually finishes school so early, at12:50.'):
                with self.subTest(answer=answer):
                    await self.runtime.review_answer({**deepcopy(raw),'answer':answer},state)
            self.f.client.events['calendar.familiekalender'].append({'uid':'school-end-proof',
                'summary':'Mia school appointment','start':'2026-11-05T08:15:00+01:00',
                'end':'2026-11-05T12:50:00+01:00','location':'Elm School','description':''})
            arguments={'selector':{'kind':'date','date':'2026-11-05','member_ids':['mia']}}
            calendar=await self.runtime.tools.execute('calendar_lookup',arguments,state)
            outcomes.record_call('calendar_lookup',arguments,calendar,[1],state,source_read=True,effect='read')
            await self.runtime.review_answer({**raw,'answer':bad,'outcome_results':[
                answered(1,value['evidence_handle'],calendar['evidence_handle'])]},state)
        self.provider._post.assert_not_called()
        self.assertFalse(state.receipts)
