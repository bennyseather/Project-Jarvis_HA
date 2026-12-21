"""Guard the single-day optimisation at its provider and permission boundaries."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import assistant_single_day as agenda
from jarvis.providers.local_first_provider import BackgroundDeferred, LocalReasoningPolicy


class SingleDayTests(unittest.TestCase):
    def test_assist_interrupts_background_between_model_calls(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from jarvis.companion import BackgroundSlot, _background_source
        owner=SimpleNamespace(clock=lambda:100, last_activity=0, foreground=0)
        slot=BackgroundSlot(owner)
        provider=object.__new__(agenda.AgendaProvider)
        first, resume=Event(), Event()
        def background():
            token=_background_source.set('agenda')
            try:
                with slot:
                    provider._post_unchecked('/api/chat',{'private':'never_record'})
                    first.set()
                    self.assertTrue(resume.wait(3))
                    provider._post_unchecked('/api/chat',{})
            finally:
                _background_source.reset(token)
        with patch.object(agenda.LocalFirstReasoningProvider,'_post_unchecked',return_value={}) as send, \
                ThreadPoolExecutor(max_workers=1) as pool, self.assertLogs(agenda.__name__,level='INFO') as logs:
            work=pool.submit(background)
            try:
                self.assertTrue(first.wait(3))
                owner.foreground=1
                ticket=agenda._job.set({'performance':{}})
                try:provider._post_unchecked('/api/chat',{})
                finally:agenda._job.reset(ticket)
            finally:resume.set()
            with self.assertRaises(BackgroundDeferred):work.result(timeout=3)
            self.assertFalse(slot.locked())
            self.assertEqual(send.call_count,2)
        self.assertIn('caller=agenda',logs.output[0])
        self.assertIn('caller=assist',logs.output[1])
        self.assertNotIn('never_record',str(logs.output))

    def test_old_worker_cannot_resume_after_foreground_finished(self):
        from jarvis.companion import BackgroundSlot, model_caller
        owner=SimpleNamespace(clock=lambda:100, last_activity=0, foreground=0)
        slot=BackgroundSlot(owner)
        with slot:
            owner.last_activity=40
            with self.assertRaises(BackgroundDeferred):model_caller(False)
        self.assertEqual(model_caller(True),'assist')
        with slot:self.assertEqual(model_caller(False),'maintenance')
        owner.last_activity=99
        with slot:
            with self.assertRaises(BackgroundDeferred):model_caller(False)

    def test_yield_does_not_mark_healthy_provider_unavailable(self):
        from jarvis.companion import BackgroundSlot
        from unittest.mock import Mock
        policy=LocalReasoningPolicy(model='qwen3.5:9b-q4_K_M',assistant_profile='qwen9b_primary_v10',
                                    context_tokens=16384,fallback_to_openai=False)
        provider=agenda.AgendaProvider(policy,Mock())
        owner=SimpleNamespace(clock=lambda:100,last_activity=0,foreground=0)
        request=dict(instructions='short',input_messages=[dict(role='user',content='test')],timeout_seconds=2)
        with patch.object(provider,'_schedule_recovery') as recovery, patch.object(
                agenda.LocalFirstReasoningProvider,'_post_unchecked',return_value={'message':{'content':'ok'}}) as send:
            with BackgroundSlot(owner):
                owner.foreground=1
                self.assertEqual(provider.reason_local(**request)['status'],'unavailable')
                send.assert_not_called()
            recovery.assert_not_called()
            self.assertEqual(provider._local_unavailable_until,0)
            self.assertEqual(provider._failure_generation,0)
            self.assertEqual(provider.reason_local(**request)['status'],'success')
            send.assert_called_once()
            send.side_effect=ConnectionError('actual transport error')
            self.assertEqual(provider.reason_local(**request)['status'],'unavailable')
            recovery.assert_called_once()
            self.assertGreater(provider._local_unavailable_until,0)

    def test_pending_assist_has_priority_before_coordinator_entry(self):
        import asyncio
        from jarvis.companion import BackgroundSlot, Companion
        from unittest.mock import Mock
        owner=SimpleNamespace(assist_pending=0,assist_generation=0,foreground=0,last_activity=0,request_timing=Mock())
        slot=BackgroundSlot(owner)
        async def dispatch(*args):
            self.assertFalse(slot.acquire(blocking=False))
            raise asyncio.CancelledError
        owner.process_request=dispatch
        with self.assertRaises(asyncio.CancelledError):
            asyncio.run(Companion.process(owner,None,'synthetic','test','phone'))
        self.assertEqual(owner.assist_pending,0)
        self.assertTrue(slot.acquire(blocking=False))
        slot.release()

    def test_short_assist_interrupts_already_admitted_worker(self):
        import asyncio
        from jarvis.companion import BackgroundSlot, Companion, model_caller
        from unittest.mock import AsyncMock, Mock
        owner=SimpleNamespace(assist_pending=0,assist_generation=0,foreground=0,last_activity=0,
                              clock=lambda:50,request_timing=Mock(),process_request=AsyncMock(return_value={}))
        slot=BackgroundSlot(owner)
        with slot:
            self.assertEqual(model_caller(False),'maintenance')
            asyncio.run(Companion.process(owner,None,'synthetic','test','phone'))
            self.assertEqual(owner.assist_pending,0)
            with self.assertRaises(BackgroundDeferred):model_caller(False)
        with slot:self.assertEqual(model_caller(False),'maintenance')

    def test_dated_packing_keeps_choices_and_limits(self):
        from datetime import date
        from jarvis.calendar_context import calendar_scope
        day=date(2026,10,30)
        seen=[]
        def capture(provider,frames,shape,**kw):
            seen.append((frames,shape))
            raise TimeoutError
        with patch.object(agenda,'invoke',side_effect=capture),calendar_scope({'actor':'fixture','read':True,'write':True}):
            for value in (None,day):
                agenda.AgendaProvider._new_calendar_scope(None,{'current_user_request':'Test'},agenda.monotonic()+5,16384,'mia',explicit_day=value)
        (_,standard),(frames,short)=seen
        self.assertIn('Test',frames[1]['content'])
        self.assertIn(day.isoformat(),frames[0]['content'])
        for key,name in [('ap','appointment'),('pk','packed'),('os','outstanding'),('qs','question')]:
            self.assertEqual(short['properties'][key],standard['properties'][name])
        for tool,action in [('rt','report_readiness'),('or','ordinary')]:
            for when,selected in [('rd',day.isoformat()),('ot','other')]:
                for language,locale in [('no','nb-NO'),('nn','nn-NO'),('en','en-GB')]:
                    packet=dict(rt=tool,rd=when,lg=language,ap='Club',pk=['boots','bag'],os=['gloves'],qs='Add {item}?')
                    agenda.validate(packet,short)
                    self.assertEqual(agenda.dated_packing_result(packet,day.isoformat()),
                        dict(tool=action,relative_day=selected,language=locale,appointment='Club',
                             packed=['boots','bag'],outstanding=['gloves'],question='Add {item}?'))
        for bad in (dict(rd='tomorrow'),dict(rt='save'),dict(pk=['test']*13),dict(os=['']),dict(qs='x'*181)):
            with self.assertRaises(agenda.ToolError):
                agenda.validate(dict(packet,**bad),short)

    def test_rank_and_recheck_routines_when_requesting_more(self):
        from datetime import datetime, timedelta
        from unittest.mock import Mock
        from jarvis.learning.contextual_routines import ContextualRoutineController, RoutineLearningPolicy
        now=datetime(2026,12,11,18).astimezone()
        store=Mock()
        controller=ContextualRoutineController(store,RoutineLearningPolicy(),clock=lambda:now)
        def row(i,days,age=0):
            return SimpleNamespace(routine_id=str(i),description=f'pattern {i}',status='suggested',
                evidence_days=tuple(range(days)),last_seen=(now-timedelta(days=age)).isoformat(),
                day_type='weekday',time_period='evening',area='Hall',trigger_entity='light.main',
                trigger_state='on',action_entity=f'light.lamp_{i}',action_state='off')
        store.list.return_value=[row(1,3),row(2,6,2),row(3,6,1),row(4,7),row(4,3),row(5,9,46),row(6,2)]
        first=controller.routine_summary()
        self.assertEqual([r['sequence'] for r in first['routines']],['pattern 4','pattern 3','pattern 2'])
        self.assertTrue(first['more'])
        store.list.return_value=[row(2,10),row(3,7),row(1,4),row(7,5)]
        second=controller.routine_summary(first['page_keys'])
        self.assertEqual([r['sequence'] for r in second['routines']],['pattern 7','pattern 1'])
        self.assertFalse(second['more'])
        self.assertEqual(controller.routine_summary(first['page_keys']+second['page_keys'])['routines'],[])

    def test_routine_sentence_rejects_reversed_order_and_preserves_literal_values(self):
        reply=dict(intro='Suggestions only.',link='then',sentence='On PERIODs in AREA, I saw SEQUENCE (COUNT days).')
        rows=[dict(first='COUNT switch',second='Lamp',area='Hall',period='weekday evening',distinct_days=6)]
        self.assertIn('COUNT switch, then Lamp (6 days)',agenda.routine_page_reply(reply,rows))
        with self.assertRaises(ValueError):
            agenda.routine_page_reply(dict(reply,link='after'),rows)
        for text in ('SECOND before FIRST in AREA PERIOD COUNT','FIRST then SECOND in AREA',
                     'In AREA, FIRST followed SECOND on PERIODs across COUNT days.'):
            with self.assertRaises(ValueError):
                agenda.routine_page_reply(dict(reply,sentence=text),rows)

    def test_learned_routine_review_cannot_remove_changed_evidence(self):
        from datetime import datetime, timedelta
        from jarvis.learning.contextual_routines import (
            ContextualRoutineController, RoutineLearningPolicy, SQLiteRoutineLearningStore)
        policy = RoutineLearningPolicy()
        store = SQLiteRoutineLearningStore(':memory:', policy)
        self.addCleanup(store.close)
        now = datetime(2026, 12, 7, 19).astimezone()
        service = ContextualRoutineController(store, policy, clock=lambda: now)
        def observe():
            service.observe_event('state_changed','media_player.tv',now,'on','off')
            service.observe_event('state_changed','light.lamp',now+timedelta(minutes=1),'on','off')
        observe()
        now += timedelta(minutes=30)
        observe()
        now += timedelta(days=1)
        observe()
        self.assertEqual(service.routine_summary()['total'],0)
        now += timedelta(days=1)
        observe()
        self.assertEqual(service.routine_summary()['routines'][0]['distinct_days'],3)
        reviewed, = store.list()
        now += timedelta(days=1)
        observe()
        current, = store.list()
        self.assertFalse(service.forget_selected(reviewed))
        self.assertEqual(store.list(),(current,))
        from dataclasses import replace
        duplicate = store.save(replace(current,routine_id='second',signature='other',
            action_entity='light.other',description='  '+current.description.upper()+'  '))
        self.assertFalse(service.unique_description(current))
        self.assertFalse(service.forget_selected(current))
        self.assertEqual(set(store.list()),{current,duplicate})
        store.delete(duplicate.routine_id)
        preview = service.propose_automation('test')
        self.assertTrue(service.forget_selected(current))
        self.assertFalse(service.forget_selected(current))
        self.assertEqual(service.confirm(preview['token'],preview['action_payload'])['status'],'forbidden')
        self.assertEqual(store.list(),())
        now += timedelta(days=1)
        observe()
        learned, = store.list()
        self.assertNotEqual(learned.routine_id,current.routine_id)
        self.assertEqual(len(learned.evidence_days),1)
        self.assertEqual(service.routine_summary()['total'],0)

    def test_shared_lighting_requires_matching_period_and_relearns_after_correction(self):
        from jarvis.learning.adaptive_preferences import (
            AdaptiveLearningPolicy, AdaptivePreferenceController, SQLiteAdaptivePreferenceStore)
        store = SQLiteAdaptivePreferenceStore(':memory:')
        self.addCleanup(store.close)
        service = AdaptivePreferenceController(store, AdaptiveLearningPolicy())
        service.set_area_references(['Living Room','Kitchen'])
        room = 'living room'
        text = 'We like the living room lights at 25 percent in the evening.'
        question = 'What lighting would suit the living room tonight?'
        for count in range(1,4):
            row = service.household_lighting(room,text,25,str(count))
            self.assertEqual(row['observations'],count)
            self.assertEqual(row['status'],'approved' if count==3 else 'observed')
            if count<3:
                self.assertIsNone(service.household_lighting(room,question))
        service.set_area_references(['Living Room','Kitchen'])
        self.assertEqual(service.household_lighting(room,question)['percent'],25)
        self.assertIsNone(service.household_lighting(room,question.replace('tonight','this morning')))
        self.assertIsNone(service.lighting_proposal(room,'Living room and kitchen at 20%.'))
        self.assertIsNone(service.lighting_proposal(room,'Living room at 20%?'))
        for period in ('on Saturdays','on Monday','on weekends','in the morning and evening'):
            limited = 'We like the living room lights at 25 percent ' + period
            self.assertIsNone(service.lighting_proposal(room,limited))
            self.assertIsNone(service.household_lighting(room,limited,25,'other'))
            self.assertIsNone(service.household_lighting(room,limited))
        self.assertIsNone(service.household_lighting(room,'How should we light the living room on Monday?'))
        correction = 'We now prefer 40% instead of 25% in the living room in the evening.'
        self.assertIsNone(service.household_lighting(room,correction,40,'4'))
        self.assertEqual(service.household_lighting(room,correction,40,'4',correction=True)['observations'],1)
        self.assertIsNone(service.household_lighting(room,question))
        self.assertIsNone(service.lighting_proposal(room,correction.replace('40%','45%')))
        self.assertEqual(len(store.list()),1)

    def test_preparation_receipt_proves_only_its_own_acknowledgement(self):
        from jarvis.assistant_qualifications import confirmed_preparation_acknowledgement as proven
        receipt={'effect':'dated_report_saved','status':'confirmed','result':{'state':'confirmed'}}
        self.assertTrue(proven('I saved the preparation report.',[receipt]))
        self.assertFalse(proven('I saved the preparation report.',[]))
        self.assertFalse(proven('I saved the preparation report.',[{**receipt,'status':'uncertain'}]))
        self.assertFalse(proven('I saved the preparation report and changed the appointment.',[receipt]))
        self.assertFalse(proven('I saved the appointment.',[receipt]))

    def test_preparation_requires_complete_matching_scope_and_individual_occurrences(self):
        start='2026-10-29T18:40:00+01:00'
        end='2026-10-30T00:00:00+01:00'
        sources=['calendar.family']
        members=['benny','mia']
        scope={'start':start,'end_exclusive':end,'member_ids':members,'source_ids':sources}
        row={'title':'Rehearsal','start':'2026-10-29T18:30:00+01:00','members':['mia']}
        packet={'status':'ok','data':{'query_scope':scope,'events':[row]},'sources':[{'source_id':sources[0]}]}
        prep={'mode':'suggest','query':{'start':start},'scope':(start,end,tuple(members),tuple(sources))}
        provider=object.__new__(agenda.AgendaProvider)
        def attempt():
            return provider._preparation_answer(('ref',packet,'en-GB',None),prep,{}, {},0)
        with patch.object(agenda,'invoke') as infer:
            self.assertIsNone(attempt())  # Already in progress.
            row['start']='2026-10-29T20:00:00+01:00'
            for field,narrower in [('start',row['start']),('member_ids',['mia']),('source_ids',[])]:
                with self.subTest(field=field),patch.dict(scope,{field:narrower}):
                    self.assertIsNone(attempt())
            with patch.dict(row,{'equivalent_event_handles':['other']}):
                self.assertIsNone(attempt())
            infer.assert_not_called()

    def test_only_planning_report_accepts_explicit_update_phrase(self):
        from jarvis.assistant_actions import ActionTools
        from jarvis.assistant_protocol import ToolError
        owner=SimpleNamespace(container=None,clock=lambda:1,profile=SimpleNamespace(_data={'revision':4}))
        actions=ActionTools(owner,SimpleNamespace())
        row={'kind':'planning_report','expires':30,'binding':'one','profile_revision':4}
        state=SimpleNamespace(turn={'text':'Yes, confirm that update.'},binding='one',pending={'r':row})
        args={'pending_handle':'r','user_confirmation_quote':state.turn['text']}
        with patch.object(actions,'write_access'):
            self.assertIs(actions.confirmation_preflight(args,state),row)
            for kind in ('calendar','home','memory_forget'):
                with self.subTest(kind=kind),patch.dict(row,{'kind':kind}),self.assertRaises(ToolError):
                    actions.confirmation_preflight(args,state)

    def test_remaining_work_is_scoped_to_the_member_and_occurrence(self):
        selected = dict(member='mia', source='family', key='abc', start='2026-10-29T19:00:00',
                        title='Rehearsal', checklist=True, detail_request='What does Mia need for rehearsal?')
        row = dict(source_id='family', key='abc', start=selected['start'], title='Rehearsal',
                   members=['mia', 'benny'])
        packet = {'status':'ok', 'data':{'events':[row], 'query_scope':{'member_ids':['mia']}}}
        def writer():
            return agenda.AgendaProvider._detail_writer_request(('proof',packet,'en-GB',None),selected)
        self.assertIsNone(writer()[2]['remaining'])
        self.assertEqual(writer()[2]['checklist_owner'],'mia')
        self.assertEqual(writer()[2]['question'],selected['detail_request'])
        done = {'text':'Instrument', 'kind':'equipment', 'ready':True}
        todo = {'text':'Music', 'kind':'equipment', 'ready':False,'basis':'reported for this appointment'}
        usual = {'text':'Warm up', 'kind':'preparation','ready':False,'basis':'usual preparation; check organiser notes'}
        mia = {'person':'mia', 'checklist':[done, todo, usual]}
        row['reported_preparation'] = {'records':[mia, {'person':'benny', 'checklist':[
            {'text':'Camera', 'kind':'equipment', 'ready':False}]}]}
        self.assertEqual(writer()[2]['remaining'], {
            'reported_for_this_appointment':[{'task':'Music','kind':'equipment'}],
            'usual_only_unconfirmed_for_this_appointment':[{'task':'Warm up','kind':'preparation'}]})
        mia['checklist'] = [done]
        self.assertEqual(writer()[2]['remaining'], {})
        row['start'] = '2026-10-30T19:00:00'
        self.assertIsNone(writer())

    def test_unidentified_preference_never_offers_a_personal_read(self):
        provider = object.__new__(agenda.AgendaProvider)
        context = {'current_user_request':'How do I usually commute?', 'supplied_source_context':['private fixture']}
        for failure in (TimeoutError(), ValueError()):
            draft = {}
            with self.subTest(failure=failure), patch.object(agenda,'invoke',side_effect=failure) as call:
                _,trace = provider._speaker_preference(context,None,draft,agenda.monotonic()+5,16384)
                self.assertTrue(trace['preference_subject_missing'])
                self.assertEqual(trace['primary_required_input_families'],[[]])
                self.assertNotIn('memory_search',str(call.call_args.args[2]))
                self.assertNotIn('private fixture',str(call.call_args.args[1]))
                self.assertNotIn('memory_search',draft)

    def test_preference_writer_requires_one_current_record_for_selected_person(self):
        lookup={'query':'commuting','member_ids':['mia']}
        record={'subjects':['mia'],'kind':'preference','currently_applicable':True,
                'temporal_state':'current','quote':'I usually walk.'}
        read={'tool':'memory_search','arguments':lookup,'outcome_ids':[1],'status':'ok',
              'evidence_handle':'current_read','coverage':{'total_matches':1},'data':{'memories':[record]}}
        state=SimpleNamespace(turn={'outcome_observations':[read],'evidence_handles':['current_read'],
                                    'request_plan':{'reply_language':'en-GB'}})
        def request():
            return agenda.preference_writer_request(state,lookup,'How does Mia usually commute?')
        self.assertEqual(request()[2:],('current_read','en-GB'))
        for fields in ({'subjects':['another']},{'temporal_state':'upcoming'},
                       {'currently_applicable':False},{'valid_until':'tomorrow'}):
            with self.subTest(fields=fields), patch.dict(record,fields):
                self.assertIsNone(request())
        with patch.dict(read['data'],{'memories':[record,record]}):
            self.assertIsNone(request())
        with patch.dict(state.turn,{'evidence_handles':[]}):
            self.assertIsNone(request())

    def test_named_memory_declaration_can_only_select_one_scoped_read(self):
        provider = object.__new__(agenda.AgendaProvider)
        context = {'current_user_request':"How does Mia usually travel?"}
        selected = {'tool':'memory_search','member':'mia','query':'travel','language':'en-GB'}
        for decision in ({'tool':'full_assistant'}, {**selected,'member':'someone_else'},
                         {**selected,'tool':'correct_detail'}, selected):
            draft = {}
            with self.subTest(decision=decision), patch.object(agenda,'invoke',return_value=(decision,None,0)):
                result = provider._named_memory_lookup(context,'mia',draft,agenda.monotonic()+8,16384)
                if decision != selected:
                    self.assertIsNone(result)
                    self.assertEqual(draft,{})
                    continue
                goal, trace = result
                self.assertEqual(goal['goals'][0]['work_need'],'none')
                self.assertEqual(trace['primary_required_input_families'],[['retained_conversation_details']])
                self.assertEqual(trace['primary_governed_choices'],[None])
                self.assertEqual(draft['memory_search'],{'query':'travel','member_ids':['mia']})

    def test_profile_is_exact(self):
        settings = dict(assistant_profile='qwen9b_primary_v10', model='qwen3.5:9b-q4_K_M',
                        context_tokens=16384, fallback_to_openai=False)
        self.assertIs(agenda.provider_class(SimpleNamespace(**settings)), agenda.AgendaProvider)
        for key, value in [('context_tokens', 4096), ('model', 'qwen3:8b'),
                           ('fallback_to_openai', True), ('assistant_profile', 'native')]:
            with self.subTest(key=key):
                self.assertIs(agenda.provider_class(SimpleNamespace(**{**settings, key:value})),
                              agenda.LocalFirstReasoningProvider)

    def test_denied_classifier_sees_only_literal_request_and_shares_timeout(self):
        provider = object.__new__(agenda.AgendaProvider)
        token = agenda.fresh_read.set('denied')
        self.addCleanup(agenda.fresh_read.reset, token)
        context = {'current_user_request':'What is two plus two?', 'supplied_source_context':['secret']}
        with patch.object(agenda, 'monotonic', side_effect=[50, 54]), \
                patch.object(agenda, 'invoke', return_value=({'needed_source':'other','language':'en-GB'},None,0)) as ask, \
                patch.object(agenda.LocalFirstReasoningProvider, 'declare_user_goals') as ordinary:
            provider.declare_user_goals(context, {}, 16, 16384)
        self.assertEqual(ask.call_args.args[1][-1]['content'],context['current_user_request'])
        self.assertNotIn('secret', str(ask.call_args))
        self.assertEqual(ordinary.call_args.args[2], 12)

    def test_writer_cannot_restart_expired_timeout(self):
        provider = object.__new__(agenda.AgendaProvider)
        with patch.object(agenda, 'monotonic', side_effect=[50, 58]), \
                patch.object(agenda, 'invoke', side_effect=ValueError()), \
                patch.object(agenda.LocalFirstReasoningProvider, 'tool_chat') as ordinary:
            with self.assertRaises(TimeoutError):
                provider.tool_chat(messages=[{}, {}], tools=[{'function':{'name':'reply_with_sources','parameters':{}}}],
                                   agenda_limitation=('read_forbidden','en-GB'), timeout_seconds=6, context_tokens=16384)
        ordinary.assert_not_called()
