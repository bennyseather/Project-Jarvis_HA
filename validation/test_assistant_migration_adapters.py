"""Adapter parity at native review boundaries; all executors are fictional."""
import unittest
import json
from copy import deepcopy
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock,Mock
import asyncio
from jarvis.assistant_protocol import Session,digest,ToolError
from jarvis.assistant_tools import AssistantTools
from jarvis.calendar_context import calendar_scope
from jarvis.learning.contextual_routines import ContextualRoutineController, RoutineLearningPolicy, RoutinePattern
import test_assistant_issues as fixtures


class BridgeOwnershipTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from jarvis.homeassistant.conversation_bridge import JarvisConversationBridge
        self.seen=[];self.cancelled=[]
        async def unused(*args,**kwargs):raise AssertionError('Legacy application route used')
        async def process(work,text,key,source):
            work.close();self.seen.append(text)
            from jarvis.calendar_context import current_calendar_access
            return {'provider':'qwen_assistant','status':'success','message':current_calendar_access.get().actor+': '+text}
        self.companion=SimpleNamespace(policy=SimpleNamespace(data={'enabled':True,'conversation_mode':'qwen_assistant'}),process=process)
        self.app=SimpleNamespace(container=SimpleNamespace(companion=self.companion,
            natural_memory_controller=SimpleNamespace(cancel_confirmation=self.cancelled.append)),
            handle_request=unused,_pending_action_payloads={},_user_message=lambda result:result['message'])
        self.bridge=JarvisConversationBridge(self.app)

    async def say(self,text,*,actor='account',activation=None):
        return await self.bridge.process(text,conversation_id='chat',source_id='phone',activation_id=activation,
            calendar_context={'actor':actor,'read':True,'write':True})

    async def test_confirmation_words_and_old_reviews_do_not_bypass_qwen(self):
        self.bridge._pending_by_conversation['local-default']=('memory','old-token')
        out=await self.say('yes')
        self.assertEqual(self.seen,['yes']);self.assertEqual(self.cancelled,['old-token'])
        out=await self.say('confirm what Mia has next Monday')
        self.assertEqual(self.seen[-1],'confirm what Mia has next Monday')
        self.assertIn('confirm what Mia has',out['message'])

    async def test_activation_cache_is_partitioned_by_authenticated_actor(self):
        first=await self.say('Fixture question',activation='same')
        duplicate=await self.say('Fixture question',activation='same')
        other=await self.say('Fixture question',actor='other',activation='same')
        self.assertEqual(first,duplicate);self.assertEqual(len(self.seen),2)
        self.assertTrue(other['message'].startswith('other:'))

    async def test_native_text_waits_for_the_actual_long_work_answer(self):
        waited=[]
        async def process(work,text,key,source):
            work.close()
            return {'provider':'qwen_assistant','status':'success','message':'Checking','assistant_work_id':'work-fixture'}
        async def wait(work_id,key,source,**kwargs):
            waited.append((work_id,key,source));await asyncio.sleep(.01)
            return {'provider':'qwen_assistant','status':'success','message':'The final source-checked answer.'}
        self.companion.process=process;self.companion.coordinator=SimpleNamespace(wait_work=wait)
        out=await self.say('Read the schedule')
        self.assertEqual(out['message'],'The final source-checked answer.');self.assertEqual(len(waited),1)

    async def test_native_text_covers_a_completion_after_the_old_final_wait_window(self):
        async def process(work,text,key,source):
            work.close()
            return {'provider':'qwen_assistant','status':'success','message':'Checking','assistant_work_id':'long-fixture'}
        async def wait(work_id,key,source,*,timeout_seconds):
            # A controlled completion26seconds after the foreground window.
            # Do not spend51seconds of wall time to test the transport budget.
            if timeout_seconds<26:return None
            self.assertLess(25+timeout_seconds,60)
            return {'provider':'qwen_assistant','status':'success','message':'The source-checked final result.'}
        self.companion.process=process;self.companion.coordinator=SimpleNamespace(wait_work=wait)
        out=await self.say('Read the complete schedule')
        self.assertEqual(out['message'],'The source-checked final result.')

class AdapterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.f=fixtures.HouseholdFixture();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.tools=AssistantTools(self.f.a);self.state=Session(('account','chat','phone',True,True,None),1)
        self.turn('Teach movie night to dim the demo light.')

    def turn(self,text):
        self.state.turn={'text':text,'key':'chat','source':'phone','actor':'account','id':text}
        self.state.effects={}

    async def call(self,name,args):
        with calendar_scope({'actor':'account','read':True,'write':True}):return await self.tools.execute(name,args,self.state)

    async def test_teaching_goal_is_reviewed_and_does_not_execute_it(self):
        goals=SimpleNamespace(goals=lambda:[],manage=Mock(return_value={'status':'success'}),handle=AsyncMock())
        self.f.c.contextual_goals=goals
        preview=await self.call('home_goal_or_routine',{'operation':'teach_preview','name':'movie night','command':'dim demo light',
            'source_quote':self.state.turn['text']})
        goals.manage.assert_not_called();goals.handle.assert_not_called()
        self.turn('yes')
        out=await self.call('action_confirm',{'pending_handle':preview['data']['pending_handle'],'user_confirmation_quote':'yes'})
        goals.manage.assert_called_once_with('teach goal movie night | dim demo light','chat')
        self.assertEqual(out['receipt']['effect'],'goal_saved');goals.handle.assert_not_called()

    async def test_existing_goal_retains_native_confirmation_and_payload(self):
        goal=SimpleNamespace(goal_id='g',name='movie night',command='dim demo light')
        confirm=AsyncMock(return_value={'status':'success'})
        self.f.c.contextual_goals=SimpleNamespace(goals=lambda:[goal],
            handle=AsyncMock(return_value={'status':'requires_confirmation','token':'native-token','summary':'Dim demo light',
                'action_payload':{'kind':'compound_plan','conversation_id':'chat'}}),_compound=SimpleNamespace(confirm=confirm))
        found=await self.call('home_goal_or_routine',{'operation':'inspect'})
        preview=await self.call('home_goal_or_routine',{'operation':'action_proposal','goal_handle':found['data']['goals'][0]['goal_handle']})
        self.assertEqual(preview['status'],'needs_confirmation');confirm.assert_not_called()
        self.turn('yes')
        await self.call('action_confirm',{'pending_handle':preview['data']['pending_handle'],'user_confirmation_quote':'yes'})
        confirm.assert_awaited_once_with('native-token',{'kind':'compound_plan','conversation_id':'chat'})

    def test_disabled_routine_windows_match_observed_local_days_and_hours(self):
        for day,days in [('weekday',['mon','tue','wed','thu','fri']),('weekend',['sat','sun'])]:
            for period,after,before in [('morning',None,12),('afternoon',12,18),
                                        ('evening',18,22),('night',22,None)]:
                with self.subTest(day=day,period=period):
                    item=SimpleNamespace(area='Room: A',description='Test\ninitial_state: true',
                        day_type=day,time_period=period,trigger_entity='switch.test',trigger_state='on',
                        action_entity='light.test',action_state='off')
                    lines=ContextualRoutineController._automation_yaml(item).splitlines()
                    self.assertEqual([s for s in lines if s.startswith('initial_state:')],['initial_state: false'])
                    conditions=lines[lines.index('condition:')+1:lines.index('action:')]
                    self.assertEqual(conditions[0],'  - condition: time')
                    actual={k:json.loads(v) for k,v in (line.strip().split(': ',1) for line in conditions[1:])}
                    expected={'weekday':days}
                    if after is not None:expected['after']=f'{after:02}:00:00'
                    if before is not None:expected['before']=f'{before:02}:00:00'
                    self.assertEqual(actual,expected)

    async def test_routine_draft_requires_selected_current_routine_and_confirmation(self):
        await self.check_routine_confirmation('yes')

    async def test_routine_draft_accepts_explicit_confirmation(self):
        await self.check_routine_confirmation('Yes, confirm.')

    async def check_routine_confirmation(self,approval):
        days=('2026-11-02','2026-11-03','2026-11-04')
        routine=RoutinePattern('r','sig','demo routine','suggested',.9,days,3,
            days[0]+'T18:00:00+00:00',days[-1]+'T18:00:00+00:00','demo','weekday','evening',
            'binary_sensor.demo','on','light.demo','on')
        store=SimpleNamespace(list=lambda:[routine],get=lambda key:routine if key=='r' else None)
        service=ContextualRoutineController(store,RoutineLearningPolicy(),clock=lambda:datetime.fromisoformat(routine.last_seen))
        service.propose_automation=Mock(return_value={'status':'requires_confirmation','token':'draft',
            'summary':'Create disabled draft','action_payload':{'kind':'routine_automation','routine_id':'r'}})
        service.confirm=Mock(return_value={'status':'success','message':'Disabled draft created'})
        self.f.c.contextual_routines=service
        found=await self.call('home_goal_or_routine',{'operation':'inspect'})
        preview=await self.call('home_goal_or_routine',{'operation':'disabled_blueprint_preview',
            'routine_handle':found['data']['routines'][0]['routine_handle']})
        self.assertEqual(preview['status'],'needs_confirmation');service.confirm.assert_not_called()
        self.assertIs(service.propose_automation.call_args.kwargs['selected'],routine)
        self.turn('Yes, confirm only if nothing else changes.')
        with self.assertRaises(ToolError) as denied:
            await self.call('action_confirm',{'pending_handle':preview['data']['pending_handle'],'user_confirmation_quote':'Yes, confirm'})
        self.assertEqual(denied.exception.code,'confirmation_required')
        service.confirm.assert_not_called()
        self.turn(approval)
        out=await self.call('action_confirm',{'pending_handle':preview['data']['pending_handle'],'user_confirmation_quote':approval})
        self.assertEqual(out['receipt']['effect'],'disabled_routine_draft')
        service.confirm.assert_called_once_with('draft',{'kind':'routine_automation','routine_id':'r'})

    async def test_dated_report_matches_native_event_key_and_source(self):
        found=await self.call('calendar_search',{'start':'2026-10-29T00:00:00+01:00','end':'2026-10-30T00:00:00+01:00','member_ids':['mia']})
        handle=found['data']['events'][0]['event_handle'];ref=self.state.get(handle,'event')
        target={'id':'one','version':'v','_event':{'key':ref['key']},'source':ref['entity'],'person':'mia',
            'name':'Mia','title':ref['event']['title'],'date':'2026-10-29'}
        service=SimpleNamespace(enabled=lambda:False,report_targets=Mock(return_value=[target]),
            refresh=AsyncMock(),open=AsyncMock(return_value={'session':'native-session'}),
            answer=AsyncMock(return_value={'token':'native-review','state':'review','kind':'report','scope':'one_off',
                'lines':['Reported ready: instrument.']}))
        self.f.a.followups=service;self.turn('Her instrument is packed.')
        out=await self.call('preparation_report_preview',{'event_handle':handle,'source_quote':self.state.turn['text']})
        service.report_targets.assert_called_once_with(ref['entity'],ref['key'],ref['event']['members'])
        self.assertTrue(service.open.call_args.kwargs['for_report'])
        self.assertEqual(out['status'],'needs_confirmation');self.assertEqual(service.open.call_args.args[:2],('one','v'))
        payload=self.state.pending[out['data']['pending_handle']]['payload']
        self.assertEqual((payload['session'],payload['token']),('native-session','native-review'))
        self.assertIn('Reported ready: instrument.',out['data']['summary'])
        self.assertNotIn('native-review',out['data']['summary'])

    async def test_booked_travel_withholds_stale_cached_brief_and_rejects_changed_trip(self):
        from jarvis.companion_travel import journeys
        from jarvis.assistant_protocol import ToolError
        entity='calendar.jarvis_travels'
        self.f.c.proactive_allowed_entities=(*self.f.c.proactive_allowed_entities,entity)
        now=self.f.a.now()
        event={'uid':'fictional-booking','summary':'Flight AES -> OSL','start':(now+timedelta(days=1)).isoformat(),
               'end':(now+timedelta(days=1,hours=1)).isoformat(),'description':''}
        self.f.client.events[entity]=[event]
        group=journeys([event],now,now+timedelta(days=30))[0]
        self.f.store.save_brief(group['id'],group['input_hash'],'ready',{'summary':'Dated cached preparation'})
        first=await self.call('travel_read',{'member_ids':['benny']})
        trip=first['data']['trips'][0]
        self.assertEqual(trip['cached_preparation']['summary'],'Dated cached preparation')
        event['end']=(now+timedelta(days=1,hours=2)).isoformat()
        with self.assertRaises(ToolError):await self.call('travel_read',{'trip_handle':trip['trip_handle']})
        second=await self.call('travel_read',{})
        self.assertIsNone(second['data']['trips'][0]['cached_preparation'])

    async def test_benny_only_travel_source_does_not_claim_another_member_has_no_travel(self):
        out=await self.call('travel_read',{'member_ids':['mia']})
        self.assertEqual(out['status'],'ok_empty')
        self.assertIn('unknown',out['coverage']['scope'])

    async def test_home_weather_keeps_partial_day_probability_and_source_units(self):
        entity='weather.fixture';self.f.c.proactive_allowed_entities=(*self.f.c.proactive_allowed_entities,entity)
        self.f.client.get_states=AsyncMock(return_value=[{'entity_id':entity,'attributes':{'temperature_unit':'°C','precipitation_unit':'mm'}}])
        self.f.client.call_service_response=AsyncMock(return_value={entity:{'forecast':[{'datetime':'2026-10-29T12:00:00+01:00',
            'condition':'cloudy','temperature':9,'precipitation':.4,'precipitation_probability':14}]}})
        out=await self.call('weather_read',{'start':'2026-10-29T09:00:00+01:00','end':'2026-10-29T21:00:00+01:00'})
        forecast=out['data']['forecasts'][0]
        self.assertEqual(forecast['precipitation_probability'],14);self.assertEqual(forecast['precipitation'],.4)
        self.assertEqual(forecast['units']['precipitation_unit'],'mm')
        self.assertIn('not chance of cloud',out['data']['quantity_meaning']['precipitation_probability'])
        destination=self.state.handle('place',{'basis':'geocoder','label':'Elsewhere'})
        with self.assertRaises(ToolError):await self.call('weather_read',{'place_handle':destination,'start':'2026-10-29T00:00:00+01:00','end':'2026-10-30T00:00:00+01:00'})

    async def test_unavailable_forecast_is_not_an_empty_success(self):
        entity='weather.fixture';self.f.c.proactive_allowed_entities=(*self.f.c.proactive_allowed_entities,entity)
        self.f.client.get_states=AsyncMock(return_value=[{'entity_id':entity,'attributes':{}}])
        self.f.client.call_service_response=AsyncMock(side_effect=OSError('fictional offline'))
        out=await self.call('weather_read',{'start':'2026-10-29T00:00:00+01:00','end':'2026-10-30T00:00:00+01:00'})
        self.assertEqual(out['status'],'partial');self.assertTrue(out['coverage']['failures'])

    async def test_calendar_health_reads_existing_mirror_receipts_without_refreshing_or_claiming_completeness(self):
        entity='calendar.work_reach';helper='input_text.jarvis_calendar_sync_work'
        self.f.c.proactive_allowed_entities=(*self.f.c.proactive_allowed_entities,entity)
        stamp=int(self.f.a.now().timestamp())
        self.f.client.get_calendar_health=AsyncMock(return_value={helper:{'source_state':'off','monitoring_enabled':True,
            'receipt':json.dumps({'v':1,'attempt':stamp,'success':stamp,'failure':None,'status':'ok'})}})
        before=deepcopy(self.f.client.events)
        out=await self.call('calendar_health',{'source_handles':[entity]})
        row=out['data']['calendars'][0]
        self.assertEqual(row['refresh_status'],'fresh');self.assertEqual(row['source_kind'],'Work Reach mirror')
        self.assertEqual(row['source_availability'],'available');self.assertEqual(row['refresh_monitoring'],'configured')
        self.assertEqual(row['ownership'],'Benny owner calendar')
        self.assertIn('does not prove',out['coverage']['limitations']);self.assertEqual(self.f.client.events,before)
        self.f.client.get_calendar_health.assert_awaited_once_with([helper])
        source=next(row for row in (await self.call('sources_list',{}))['data']['sources'] if row['source_id']==entity)
        self.assertEqual(source['source_kind'],'Work Reach mirror')
        self.assertIn('not provide corporate-mailbox',source['upstream_completeness'])
        appointments=await self.call('calendar_period',{'period':'tomorrow','source_handles':[entity]})
        self.assertEqual(appointments['coverage']['source_information'][entity]['ownership'],'Benny owner calendar')
        self.assertIn('not proof',appointments['coverage']['missing_event_meaning'])

    async def test_calendar_health_distinguishes_stale_failed_unavailable_and_unconfigured(self):
        entity='calendar.work_reach';helper='input_text.jarvis_calendar_sync_work'
        self.f.c.proactive_allowed_entities=(*self.f.c.proactive_allowed_entities,entity)
        stamp=int(self.f.a.now().timestamp())
        cases=[({'v':1,'attempt':stamp-2200,'success':stamp-2200,'failure':None,'status':'ok'},'off',True,'stale','available'),
            ({'v':1,'attempt':stamp,'success':stamp-100,'failure':stamp,'status':'failed'},'off',True,'failed','available'),
            ({'v':1,'attempt':stamp,'success':stamp-100,'failure':stamp,'status':'failed'},'unavailable',True,'failed','unavailable'),
            ({},'unavailable',True,'unknown','unavailable'),({},'off',False,'unknown','available')]
        for receipt,source_state,monitored,expected,availability in cases:
            self.f.client.get_calendar_health=AsyncMock(return_value={helper:{'receipt':json.dumps(receipt),
                'source_state':source_state,'monitoring_enabled':monitored}})
            out=await self.call('calendar_health',{'source_handles':[entity]})
            row=out['data']['calendars'][0]
            self.assertEqual(row['refresh_status'],expected);self.assertEqual(row['source_availability'],availability)
            self.assertEqual(row['refresh_monitoring'],'configured' if monitored else 'not_configured')

    async def test_missing_calendar_health_is_unknown_not_a_calendar_outage(self):
        out=await self.call('calendar_health',{})
        self.assertTrue(out['data']['calendars'])
        self.assertTrue(all(row['refresh_status']=='unknown' and row['source_availability']=='unknown' for row in out['data']['calendars']))
        self.assertIn('not a calendar outage',out['coverage']['limitations'])
        self.f.client.get_calendar_health=AsyncMock(side_effect=TimeoutError('fictional telemetry unavailable'))
        out=await self.call('calendar_health',{})
        self.assertTrue(all(row['refresh_status']=='unknown' for row in out['data']['calendars']))

    async def test_calendar_health_respects_read_scope_and_revocation_during_the_read(self):
        self.f.client.get_calendar_health=AsyncMock()
        with calendar_scope({'actor':'account','read':False,'write':False}):
            with self.assertRaises(ToolError):await self.tools.execute('calendar_health',{},self.state)
        self.f.client.get_calendar_health.assert_not_called()
        self.f.c.proactive_allowed_entities=tuple(e for e in self.f.c.proactive_allowed_entities if e!='calendar.work_reach')
        with self.assertRaises(ToolError):await self.call('calendar_health',{'source_handles':['calendar.work_reach']})
        async def revoke(helpers):
            self.f.c.proactive_allowed_entities=()
            return {}
        self.f.client.get_calendar_health=AsyncMock(side_effect=revoke)
        with self.assertRaises(ToolError) as raised:await self.call('calendar_health',{})
        self.assertEqual(raised.exception.code,'calendar_forbidden')

    async def planning_pair(self):
        from copy import deepcopy
        gym=self.f.client.events['calendar.familiekalender'][0]
        band=deepcopy(gym);band.update(summary='Fellesøving Korps',start='2026-10-29T15:40:00+01:00',end='2026-10-29T16:00:00+01:00')
        gym.update(start='2026-10-29T17:00:00+01:00',end='2026-10-29T18:30:00+01:00')
        self.f.client.events['calendar.familiekalender']=[band,gym]
        found=await self.call('calendar_weekday',{'weekday':'Thursday','occurrence':'this_week','member_ids':['mia']})
        return [e['event_handle'] for e in found['data']['events']]

    async def test_meal_gap_combines_reported_and_provider_legs_without_invented_minutes(self):
        events=await self.planning_pair()
        self.turn('Can Mia fit a 45-minute dinner? In Haddal, 2 minutes from home.')
        route=self.state.handle('route',{'state':'available','options':[{'duration_minutes':9}],'observed_at':self.f.a.now().isoformat()})
        out=await self.call('plan_calculate',{'event_handles':events,'route_receipts':[route],'meal_minutes':45,'reported_journey_minutes':2})
        self.assertEqual(out['data']['total_minutes'],56);self.assertEqual(out['data']['gap_minutes'],60)
        self.assertEqual(out['data']['remaining_minutes'],4);self.assertTrue(out['data']['journey_coverage_complete'])
        partial=await self.call('plan_calculate',{'event_handles':events,'route_receipts':[route],'meal_minutes':45})
        self.assertFalse(partial['data']['journey_coverage_complete']);self.assertEqual(partial['data']['unresolved_journey_legs'],1)
        with self.assertRaises(ToolError):await self.call('plan_calculate',{'event_handles':events,'reported_journey_minutes':7})

    async def test_unavailable_or_stale_route_cannot_be_a_zero_minute_leg(self):
        events=await self.planning_pair()
        for value in ({'state':'unavailable','options':[]},
            {'state':'available','options':[{'duration_minutes':9}],'observed_at':(self.f.a.now()-timedelta(minutes=16)).isoformat()}):
            route=self.state.handle('route',value)
            with self.assertRaises(ToolError):await self.call('plan_calculate',{'event_handles':events,'route_receipts':[route]})

    async def test_scoped_temperature_learning_control_does_not_change_home_state(self):
        service=SimpleNamespace(_CATEGORIES={'temperature'},handle=Mock(return_value={'status':'success','message':'Disabled'}))
        self.f.c.adaptive_preferences=service
        out=await self.call('assistant_settings',{'operation':'preview_change','setting':'adaptive_learning','category':'temperature','value':'off'})
        service.handle.assert_called_once_with('disable learning temperature','chat')
        self.assertEqual(out['receipt']['effect'],'assistant_policy_changed')

    async def test_typed_answer_report_attaches_actual_previous_answer_without_legacy_router(self):
        self.f.a.issues.handle=AsyncMock(side_effect=AssertionError('Legacy question routing reached'))
        self.state.last_answer={'request':'What should Mia bring?','answer':'Bring a flute.','focus_event_handles':[],
            'profile_revision':self.f.p._data['revision'],'clock':self.f.a.clock()}
        self.turn('That answer was wrong. Please investigate.')
        out=await self.call('issue_or_development',{'operation':'report','source_quote':self.state.turn['text'],
            'report_category':'unverified_report'})
        self.assertEqual(out['receipt']['effect'],'answer_problem_recorded')
        rows=self.f.a.issues.rows();self.assertEqual(rows[0]['answer'],'Bring a flute.')
        self.assertEqual(rows[0]['status'],'reported_unverified');self.f.a.issues.handle.assert_not_called()
        self.assertFalse(out['data']['tests_run'])

if __name__=='__main__':unittest.main()
