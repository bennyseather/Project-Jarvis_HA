"""Distinct actual input families cannot replace each other's selected reads."""
from copy import deepcopy
from datetime import datetime,timezone
import unittest
from unittest.mock import AsyncMock,Mock
from jarvis import assistant_required_inputs as inputs,assistant_outcomes as outcomes
from jarvis.assistant_protocol import ToolError,validate
from test_assistant_outcomes import session,goal,record,answered,source
from test_assistant_migration import call
from jarvis import assistant_queries as queries
from jarvis.assistant_runtime import AssistantCoordinator
from jarvis.calendar_context import calendar_scope
from test_assistant_primary import provider
import test_assistant_issues as fixtures

BASE_INPUTS=['dated_calendar_content','weather_forecast','live_home_states']


class RequiredInputTests(unittest.TestCase):
    def setUp(self):
        self.state=session(goal('Check departure readiness'),goal('An independent weather question'))
        inputs.begin(self.state,[BASE_INPUTS,['weather_forecast']],calendar_read_permitted=True)

    def read(self,name,*,number=1,status='ok',error=None,source_read=True):
        value=self.state.evidence({'status':status,'data':{'fixture':'Current authored content',
            'source_tool':name,'reading_number':len(self.state.turn['outcome_observations'])},**({'error':error} if error else {})})
        record(self.state,value,[number],tool=name,read=source_read)
        return value['evidence_handle']

    def test_only_actual_owned_content_observations_count(self):
        for tool in ('sources_list','home_discover','docs_search','capabilities_list'):
            self.read(tool)
        self.read('weather_read',number=2)
        self.read('assistant_context',source_read=False)
        # A copied reader label/old packet is not the registered current read.
        old=self.state.evidence({'status':'ok','data':{'fixture':'Archived weather'}})
        self.state.evidence_reads[old['evidence_handle']]={'tool':'weather_read','arguments':{}}
        record(self.state,old,[1],tool='assistant_context',read=False)
        self.assertEqual([row['state'] for row in inputs.observations(self.state,1)],['pending']*3)
        self.assertFalse(inputs.complete(self.state,1))
        self.assertTrue(inputs.complete(self.state,2))

        self.state.turn['primary_focus_enabled']=True
        inputs.begin(self.state,[['booked_travel'],['booked_travel']],calendar_read_permitted=True)
        calendar=self.read('calendar_lookup')
        self.read('travel_read',number=2)
        self.assertEqual(inputs.pending_schema_names(self.state),['travel_read'])
        self.assertFalse(inputs.complete(self.state,1))
        travel=self.read('travel_read',status='ok_empty')
        self.assertTrue(inputs.complete(self.state,1))
        with self.assertRaises(ToolError):
            inputs.validate_proofs({'outcome_results':[answered(1,calendar)]},self.state)
        inputs.validate_proofs({'outcome_results':[answered(1,travel)]},self.state)
        inputs.begin(self.state,[['booked_travel'],[]],calendar_read_permitted=False)
        denied=inputs.observations(self.state,1)[0]
        self.assertEqual(denied['state'],'read_forbidden')
        self.assertEqual(denied['limitation'],'household_read_permission_denied')
        self.assertEqual(denied['proof_handles'],[])

    def test_home_history_cannot_substitute_for_current_home_states(self):
        old=self.state.evidence({'status':'ok','data':{'history':[{'state':'on'}]}})
        outcomes.record_call('home_read',{'entity_handles':['entity_fixture'],
            'history_start':'2026-11-01T00:00:00+01:00','history_end':'2026-11-02T00:00:00+01:00'},
            old,[1],self.state,source_read=True,effect='read')
        self.assertEqual(inputs.observations(self.state,1)[2]['state'],'pending')
        self.read('home_read')
        self.assertEqual(inputs.observations(self.state,1)[2]['state'],'observed')

    def test_retained_detail_recall_needs_the_selected_memory_search_proof(self):
        inputs.begin(self.state,[['retained_conversation_details'],[]],calendar_read_permitted=True)
        profile=self.read('household_read')
        self.read('memory_search',number=2)
        self.assertFalse(inputs.complete(self.state,1))
        memory=self.read('memory_search')
        self.assertTrue(inputs.complete(self.state,1))
        with self.assertRaises(ToolError):
            inputs.validate_proofs({'outcome_results':[answered(1,profile)]},self.state)
        inputs.validate_proofs({'outcome_results':[answered(1,memory)]},self.state)

    def test_case_status_needs_an_owned_read_of_a_current_case_reference(self):
        inputs.begin(self.state,[['development_case_status'],[]],calendar_read_permitted=True)
        self.state.turn['development_status_selected']=True
        self.read('calendar_lookup')
        overview=self.read('assistant_read')
        self.assertFalse(inputs.complete(self.state,1))
        case=self.state.handle('case',{'id':'Wfixture'})
        status=self.state.evidence({'status':'ok','data':{'id':'Wfixture','state':'selecting'}})
        outcomes.record_call('assistant_read',{'case_handle':case},status,[2],self.state,source_read=True,effect='read')
        self.assertFalse(inputs.complete(self.state,1))
        outcomes.record_call('assistant_read',{'case_handle':case},status,[1],self.state,source_read=True,effect='read')
        self.assertTrue(inputs.complete(self.state,1))
        self.assertFalse(inputs.case_status_ready(self.state))
        with self.assertRaises(ToolError):
            inputs.validate_proofs({'outcome_results':[answered(1,overview)]},self.state)
        inputs.validate_proofs({'outcome_results':[answered(1,status['evidence_handle'])]},self.state)

    def test_each_selected_family_needs_its_own_latest_actual_proof(self):
        calendar=self.read('calendar_lookup');weather=self.read('weather_read');home=self.read('home_read')
        self.assertTrue(inputs.complete(self.state,1))
        inputs.validate_proofs({'outcome_results':[answered(1,calendar,weather,home)]},self.state)
        for missing in (calendar,weather,home):
            with self.subTest(missing=missing),self.assertRaises(ToolError):
                inputs.validate_proofs({'outcome_results':[answered(1,*[ref for ref in (calendar,weather,home) if ref!=missing])]},self.state)
        newer=self.read('weather_read')
        with self.assertRaises(ToolError):inputs.validate_proofs({'outcome_results':[answered(1,calendar,weather,home)]},self.state)
        inputs.validate_proofs({'outcome_results':[answered(1,calendar,newer,home)]},self.state)

    def test_one_outage_does_not_block_unread_families(self):
        self.read('weather_read',status='unavailable',error={'code':'source_unavailable'})
        self.assertTrue(inputs.blocker(self.state,1))
        self.assertEqual(inputs.restrict_results(self.state,{1:['answered','blocked','needs_user']}),{1:[]})
        calendar=self.read('calendar_lookup');home=self.read('home_read')
        self.assertEqual(inputs.restrict_results(self.state,{1:['answered','blocked']}),{1:['blocked']})
        inputs.validate_proofs({'outcome_results':[answered(1,calendar,home,status='blocked')]},self.state)
        self.assertEqual(inputs.observations(self.state,2)[0]['state'],'pending')

    def test_invalid_arguments_are_not_source_outages_and_real_input_missing_is_scoped(self):
        self.read('weather_read',status='error',error={'code':'missing_argument','input_missing':True})
        self.assertEqual(inputs.observations(self.state,1)[1]['state'],'pending')
        self.read('home_read',status='needs_input',error={'code':'place_unclear','requires_user_answer':True})
        self.assertEqual(inputs.restrict_results(self.state,{1:['needs_user','blocked']}),{1:[]})
        self.state.turn['required_user_input']={'outcome_ids':[1]}
        self.assertEqual(inputs.restrict_results(self.state,{1:['needs_user','blocked']}),{1:['needs_user']})
        self.assertEqual(inputs.restrict_results(self.state,{2:['needs_user','blocked']}),{2:[]})

    def test_partial_read_is_labelled_partial_and_keeps_original_scope_validation_required(self):
        self.read('calendar_lookup',status='partial');self.read('weather_read');self.read('home_read')
        self.assertEqual(inputs.observations(self.state,1)[0]['state'],'observed_partial')
        self.assertTrue(inputs.complete(self.state,1))
        # This records the presence of a partial input only; query coverage,
        # date/location/person scope and claims remain the original validators.
        self.assertEqual(inputs.observations(self.state,2)[0]['state'],'pending')

    def test_empty_failed_partial_source_is_not_successful_input_coverage(self):
        failed=self.state.evidence({'status':'partial','data':{'forecasts':[]},
            'coverage':{'failures':[{'code':'TimeoutError'}]}})
        record(self.state,failed,[1],tool='weather_read')
        self.assertEqual(inputs.observations(self.state,1)[1]['state'],'unavailable')
        self.assertEqual(inputs.restrict_results(self.state,{1:['answered','blocked']}),{1:[]})
        partial=self.state.evidence({'status':'partial','data':{'forecasts':[{'condition':'cloudy'}]},
            'coverage':{'failures':[{'code':'TimeoutError'}]}})
        record(self.state,partial,[1],tool='weather_read')
        self.assertEqual(inputs.observations(self.state,1)[1]['state'],'observed_partial')

    def test_calendar_denial_cannot_cover_other_unattempted_inputs(self):
        inputs.begin(self.state,[BASE_INPUTS,['weather_forecast']],calendar_read_permitted=False)
        actual=inputs.observations(self.state,1)
        self.assertEqual([row['state'] for row in actual],['read_forbidden','pending','pending'])
        self.assertTrue(all(not row['source_read_attempted'] for row in actual))
        self.assertEqual(actual[0]['limitation'],'calendar_read_permission_denied')
        self.assertEqual(inputs.restrict_results(self.state,{1:['answered','blocked']}),{1:[]})
        self.read('weather_read');self.read('home_read')
        self.assertEqual(inputs.restrict_results(self.state,{1:['answered','blocked']}),{1:['blocked']})
        self.assertFalse(inputs.complete(self.state,1))
        self.assertTrue(inputs.blocker(self.state,1))

    def test_empty_or_invalid_declarations_grant_nothing_and_do_not_change_old_state(self):
        before=deepcopy(self.state.turn['primary_required_inputs'])
        for declaration in ([['weather_forecast','weather_forecast'],[]],[['made_up'],[]],[[]]):
            with self.subTest(declaration=declaration),self.assertRaises(ToolError):
                inputs.begin(self.state,declaration,calendar_read_permitted=True)
            self.assertEqual(self.state.turn['primary_required_inputs'],before)
        for evidence in ('conversation','general_knowledge','prior_answer','operation_results'):
            state=session(goal('No implicit fresh source',evidence=evidence,
                work='governed_operation' if evidence=='operation_results' else 'none'))
            inputs.begin(state,[[]],calendar_read_permitted=True)
            self.assertEqual(inputs.observations(state,1),[])
            with self.assertRaises(ToolError):inputs.begin(state,[['weather_forecast']],calendar_read_permitted=True)

    def test_calendar_family_has_one_authoritative_typed_query_choice(self):
        self.assertEqual(inputs.from_primary_choices([['weather_forecast','live_home_states']],
            [{'kind':'period','period':'tomorrow'}]),[BASE_INPUTS])
        self.assertEqual(inputs.from_primary_choices([[]],[{'kind':'none'}]),[[]])
        with self.assertRaises(ToolError):
            inputs.from_primary_choices([['dated_calendar_content']],[{'kind':'none'}])

    def test_real_outcome_progress_waits_for_each_input_and_final_requires_its_proof(self):
        calendar=self.read('calendar_lookup')
        self.assertFalse(outcomes.progress(self.state)[0]['ready'])
        self.assertFalse(outcomes.can_submit(self.state))
        weather=self.read('weather_read');home=self.read('home_read')
        self.read('weather_read',number=2)
        self.assertTrue(outcomes.progress(self.state)[0]['ready'])
        self.assertTrue(outcomes.can_submit(self.state))
        second=inputs.observations(self.state,2)[0]['proof_handles'][0]
        def arguments(first_refs):return {'answer':'Authored fixture answer.','clarification':False,
            'source_references':list(first_refs)+[second],
            'outcome_results':[answered(1,*first_refs),answered(2,second)]}
        outcomes.validate_final(arguments([calendar,weather,home]),self.state)
        with self.assertRaises(ToolError) as rejected:
            outcomes.validate_final(arguments([calendar]),self.state)
        self.assertEqual(rejected.exception.code,'required_input_proof_missing')

    def test_calendar_denial_preserves_other_families_reads_and_selected_proofs(self):
        inputs.begin(self.state,[BASE_INPUTS,['weather_forecast']],calendar_read_permitted=False)
        self.assertFalse(outcomes.can_submit(self.state))
        weather=self.read('weather_read');home=self.read('home_read');other=self.read('weather_read',number=2)
        self.assertTrue(outcomes.can_submit(self.state))
        observed=outcomes.progress(self.state)
        self.assertTrue(observed[0]['observed_blocker']);self.assertFalse(observed[0]['observed_source_ready'])
        self.assertFalse(observed[1]['observed_blocker']);self.assertTrue(observed[1]['observed_source_ready'])
        args={'answer':'Calendar permission is unavailable; the weather and home were checked.','clarification':False,
            'source_references':[weather,home,other],
            'outcome_results':[answered(1,weather,home,status='blocked'),answered(2,other)]}
        outcomes.validate_final(args,self.state)
        with self.assertRaises(ToolError):outcomes.validate_final({**args,
            'outcome_results':[answered(1,weather,status='blocked'),answered(2,other)]},self.state)

    def test_pending_reader_hints_are_technical_owned_metadata_without_source_credit(self):
        from jarvis.assistant_observations import render_tool_observation,ledger
        self.state.turn['primary_focus_enabled']=True
        calendar=self.read('calendar_lookup');weather=self.read('weather_read')
        hints=inputs.pending_reads(self.state)
        self.assertIn({'outcome_ids':[1],'family':'live_home_states','content_reader_tools':['home_read'],
            'discovery_tools':['home_discover']},hints)
        self.assertEqual(inputs.pending_schema_names(self.state),['home_discover'])
        self.state.handle('entity','binary_sensor.fixture_window')
        self.assertEqual(inputs.pending_schema_names(self.state),['home_discover','home_read'])
        value=self.state.handles[weather]['value'];book=ledger(self.state)
        entry=book.locate('weather_read',{},value,self.state);before=deepcopy(entry)
        view=render_tool_observation('weather_read',{},value,self.state,[])
        self.assertEqual(view['pending_required_inputs'],hints);self.assertEqual(entry,before)
        self.assertFalse(inputs.complete(self.state,1))
        self.assertEqual(inputs.observations(self.state,1)[2]['proof_handles'],[])
        self.assertTrue(calendar);self.assertFalse(self.state.receipts)


class CalendarVisibilityProofTests(unittest.TestCase):
    def test_health_for_another_calendar_cannot_explain_the_searched_window(self):
        state=session(goal('Explain the visibility of the fictional appointment'))
        inputs.begin(state,[['dated_calendar_content','dated_calendar_visibility']],calendar_read_permitted=True)
        def observed(entity):
            packet=state.evidence({'status':'ok','data':{'events':[],
                'query_scope':{'source_ids':['calendar.fixture_work']},
                'source_health':{'calendars':[{'entity_id':entity,'refresh_status':'failed'}]}}})
            record(state,packet,[1],tool='calendar_lookup')
            return packet['evidence_handle']
        observed('calendar.fixture_home')
        self.assertFalse(inputs.complete(state,1))
        self.assertEqual(inputs.observations(state,1)[1]['limitation'],'matching_calendar_sync_health_missing')
        proof=observed('calendar.fixture_work')
        self.assertTrue(inputs.complete(state,1))
        self.assertEqual(inputs.observations(state,1)[1]['proof_handles'],[proof])


class StandingsProofTests(unittest.TestCase):
    def setUp(self):
        self.state=session(goal('Show the whole league table'))
        self.state.turn['primary_focus_enabled']=True
        self.state.turn['request_plan']['requested_presentation']='table'
        inputs.begin(self.state,[['full_league_standings']],calendar_read_permitted=False)
        self.rows=[{'team':f'Fictional club {rank}','rank':rank,'points':21-rank,
            'supported_team':rank==8} for rank in range(1,21)]

    def football(self,topic,rows):
        value=self.state.evidence({'status':'ok','data':{'standings':rows}})
        outcomes.record_call('football_read',{'topic':topic},value,[1],self.state,source_read=True,effect='read')
        return value['evidence_handle']

    def test_brief_or_incomplete_rows_cannot_prove_the_full_table(self):
        self.football('update',self.rows)
        hint=inputs.pending_reads(self.state)[0]
        self.assertEqual(hint['required_reader_arguments'],{'topic':'table'})
        self.assertEqual(inputs.observations(self.state,1)[0]['state'],'pending')
        self.football('table',self.rows[:-1])
        seen=inputs.observations(self.state,1)[0]
        self.assertEqual(seen['state'],'unavailable')
        self.assertEqual(seen['limitation'],'incomplete_standings_rows')
        self.assertFalse(seen['proof_handles'])
        self.assertFalse(inputs.complete(self.state,1))

    def test_owned_table_read_renders_all_rows_without_a_duplicate_declaration(self):
        inputs.begin(self.state,[[]],calendar_read_permitted=False)
        proof=self.football('table',self.rows)
        args={'presentation':'table','clarification':False,'evidence_handles':[proof]}
        self.state.turn['accepted_outcome_results']=[answered(1)]
        self.assertEqual(inputs.render_selected_standings(self.state,args),'')
        self.state.turn['accepted_outcome_results']=[answered(1,proof)]
        self.assertEqual(len(inputs.render_selected_standings(self.state,args).splitlines()),20)
        inputs.begin(self.state,[['football_update']],calendar_read_permitted=False)
        self.assertFalse(inputs.complete(self.state,1))
        self.assertFalse(inputs.standings_labels(self.state))
        brief=self.football('update',[])
        self.assertEqual(inputs.observations(self.state,1)[0]['proof_handles'],[brief])

    def test_render_only_current_accepted_standings_proof_in_requested_table(self):
        old=self.football('table',self.rows)
        latest_rows=deepcopy(self.rows);latest_rows[7]['points']=12
        latest=self.football('table',latest_rows)
        args={'presentation':'table','clarification':False,'evidence_handles':[old]}
        self.state.turn['accepted_outcome_results']=[answered(1,old)]
        self.assertEqual(inputs.render_selected_standings(self.state,args),'')
        self.state.turn['accepted_outcome_results']=[answered(1,latest)]
        self.assertEqual(inputs.render_selected_standings(self.state,args),'')
        table=inputs.render_selected_standings(self.state,{**args,'evidence_handles':[latest]})
        self.assertEqual(len(table.splitlines()),20)
        self.assertEqual(table.splitlines()[7],'8. ★ Fictional club 8 — 12 pts')
        self.assertEqual(table.splitlines()[-1],'20. Fictional club 20 — 1 pt')
        self.assertEqual(inputs.render_selected_standings(self.state,{**args,'presentation':'none',
            'evidence_handles':[latest]}),'')
        displayed={**args,'evidence_handles':[latest]}
        labels=inputs.standings_labels(self.state)
        self.assertTrue(labels)
        self.assertEqual(inputs.standings_display(self.state,{**displayed,'answer':labels[0]}),table)
        for caption in (table,'Our club are 7th with 13 points.','Our club leads the league.',
                'The highlighted club is top of the league.'):
            with self.subTest(caption=caption[:30]),self.assertRaises(ToolError) as rejected:
                inputs.standings_display(self.state,{**displayed,'answer':caption})
            self.assertEqual(rejected.exception.code,'standings_caption_invalid')


class RealQueryReadDenialTests(unittest.IsolatedAsyncioTestCase):
    async def test_departure_forecast_is_bound_to_the_current_local_day(self):
        fixture=fixtures.HouseholdFixture();fixture.setUp();self.addCleanup(fixture.doCleanups)
        fixture.a.provider=provider('qwen9b_primary_v10')
        runtime=AssistantCoordinator(fixture.a);self.addAsyncCleanup(runtime.close)
        state=session(goal('Check plans, forecast and current contacts'))
        state.turn.update(primary_focus_enabled=True,departure_readiness_selected=True)
        schema=runtime.tools.calendar_query_schema(state)
        initial={'kind':'date','date':'2026-10-25','member_ids':['mia']}
        queries.begin(state,[initial],schema)
        inputs.begin(state,[BASE_INPUTS],calendar_read_permitted=True)
        window={'start':'2026-10-25T00:00:00+02:00','end':'2026-10-26T00:00:00+01:00'}
        changed={'start':'2026-10-26T00:00:00+01:00','end':'2026-10-27T00:00:00+01:00'}
        unrelated={'start':'2026-10-24T00:00:00+02:00','end':window['start']}

        def calendar(reference,bounds):
            value=state.evidence({'status':'ok_empty','data':{'events':[],
                'query_scope':{'start':bounds['start'],'end_exclusive':bounds['end']}}})
            outcomes.record_call('calendar_lookup',{'query_reference':reference},value,[1],state,
                source_read=True,effect='read')

        def forecast(bounds,*,status='ok',forecasts=(),error=None,owners=(1,),session_state=state):
            packet={'status':status,'data':{'forecasts':list(forecasts)}}
            value=session_state.evidence(packet) if error is None else {**packet,'error':error}
            outcomes.record_call('weather_read',bounds,value,owners,session_state,source_read=True,effect='read')
            return value.get('evidence_handle')

        def offered():
            return runtime.tools.exposed('weather_read',state)['function']['parameters']

        validate(unrelated,offered())
        calendar(queries.required(state,1)[0],window)
        validate(window,offered())
        with self.assertRaises(ToolError):validate(unrelated,offered())
        forecast(unrelated,forecasts=[{'local_forecast_date':'2026-10-24','place_basis':'home-area forecast'}])
        self.assertEqual(inputs.observations(state,1,families=['weather_forecast'])[0]['state'],'pending')
        destination=state.handle('place',{'basis':'calendar_location'})
        forecast({**window,'place_handle':destination},status='unavailable',error={'code':'destination_weather_unavailable'})
        self.assertEqual(inputs.observations(state,1,families=['weather_forecast'])[0]['state'],'pending')
        forecast(window,status='unavailable',error={'code':'weather_fixture_timeout','retryable':True})
        self.assertIn('weather_read',runtime.tools.capability_names(state))
        forecast(window,status='unavailable',error={'code':'weather_unavailable','retryable':False})
        self.assertNotIn('weather_read',runtime.tools.capability_names(state))
        self.assertIn('home_discover',runtime.tools.capability_names(state))
        with self.assertRaisesRegex(ToolError,'recorded home forecast'):offered()
        self.assertEqual(inputs.observations(state,1,families=['weather_forecast'])[0]['limitation'],'weather_unavailable')

        reference=queries.revise(state,{**initial,'date':'2026-10-26'},queries.ReadInvocation.current(state,[1]),None)
        self.assertIn('weather_read',runtime.tools.capability_names(state))
        calendar(reference,changed)
        validate(changed,offered())
        self.assertEqual(inputs.observations(state,1,families=['weather_forecast'])[0]['state'],'pending')
        proof=forecast({'start':'2026-10-25T23:00:00Z','end':'2026-10-26T23:00:00Z'},
            forecasts=[{'local_forecast_date':'2026-10-26','place_basis':'home-area forecast'}])
        self.assertNotIn('weather_read',runtime.tools.capability_names(state))
        self.assertEqual(inputs.observations(state,1,families=['weather_forecast'])[0]['proof_handles'],[proof])

        independent=session(goal('Check one forecast'),goal('Check a different forecast'))
        independent.turn['primary_focus_enabled']=True
        inputs.begin(independent,[['weather_forecast'],['weather_forecast']],calendar_read_permitted=True)
        forecast(window,session_state=independent)
        self.assertEqual(inputs.observations(independent,2)[0]['state'],'pending')
        validate(unrelated,runtime.tools.exposed('weather_read',independent)['function']['parameters'])

    async def test_departure_forecast_result_releases_the_next_live_contact_read(self):
        from assistant_migration_extended import configure
        from jarvis.assistant_primary_focus import CALENDAR_SOURCE,DEPARTURE_SOURCE,READ
        for connected in (True,False):
            with self.subTest(connected=connected):
                fixture=fixtures.HouseholdFixture();fixture.setUp();self.addCleanup(fixture.doCleanups)
                fixture.a.now=lambda:datetime(2026,11,2,12,tzinfo=timezone.utc)
                model=provider('qwen9b_primary_v10');fixture.a.provider=model
                configure(fixture,'E13')
                if not connected:
                    fixture.client.get_states.return_value=[row for row in fixture.client.get_states.return_value
                        if not row['entity_id'].startswith('weather.')]
                runtime=AssistantCoordinator(fixture.a);self.addAsyncCleanup(runtime.close)
                model.declare_user_goals=Mock(return_value=({'reply_language':'en-GB','requested_presentation':'none',
                    'goals':[goal('Check plans, weather and current contacts')]},
                    {'primary_calendar_query_definitions':[{'kind':'period','period':'tomorrow','member_ids':[]}],
                     'primary_required_input_families':[BASE_INPUTS],'primary_governed_choices':[None],
                     'primary_departure_check_selected':True,
                     'primary_reply_work_contract':{'work_repertoire':READ,
                         'source_requirement':CALENDAR_SOURCE if connected else DEPARTURE_SOURCE}}))
                offered=[]

                def choose(**kwargs):
                    definitions={row['function']['name']:row['function']['parameters'] for row in kwargs['tools']}
                    offered.append(set(definitions))
                    if len(offered)==1:
                        ref=definitions['calendar_lookup']['properties']['query_reference']['enum'][0]
                        selected=call('calendar_lookup',{'query_reference':ref})
                    elif len(offered)==2:
                        selected=call('weather_read',{'start':'2026-11-03T00:00:00+01:00',
                            'end':'2026-11-04T00:00:00+01:00'})
                    elif len(offered)==3:
                        selected=call('home_discover',{'query':'master bedroom'})
                    elif len(offered)==4:
                        entity=definitions['home_read']['properties']['entity_handles']['items']['enum'][0]
                        selected=call('home_read',{'entity_handles':[entity]})
                    else:
                        raise ToolError('fixture_stop','The completed source scopes were inspected.')
                    selected['message']['tool_calls'][0]['outcome_ids']=[1]
                    return selected

                model.tool_chat=Mock(side_effect=choose)
                with calendar_scope({'actor':'fixture','read':True,'write':False}):
                    key='departure-weather-'+str(connected)
                    _,state=runtime.state(key,'phone')
                    await runtime.process(None,'What should we check before leaving tomorrow?',key,'phone')
                self.assertEqual(len(offered),5)
                self.assertTrue(all('calendar_lookup' not in names for names in offered[1:]))
                self.assertIn('weather_read',offered[1])
                self.assertTrue(all('weather_read' not in names for names in offered[2:]))
                self.assertIn('home_read',offered[3])
                self.assertEqual([row['state'] for row in inputs.observations(state,1)],
                    ['observed','observed' if connected else 'unavailable','observed'])
                self.assertEqual(sum(kind=='forecast' for kind,_ in fixture.fixture_calls),int(connected))
                self.assertFalse(state.receipts)

    async def test_empty_discovery_exposes_browse_without_crediting_current_state(self):
        fixture=fixtures.HouseholdFixture();fixture.setUp();self.addCleanup(fixture.doCleanups)
        fixture.a.provider=provider('qwen9b_primary_v10')
        allowed='binary_sensor.fixture_window'
        fixture.c.proactive_allowed_entities=(allowed,)
        fixture.client.get_states=AsyncMock(return_value=[
            {'entity_id':allowed,'state':'on',
                'attributes':{'friendly_name':'Fixture window','device_class':'window'}},
            {'entity_id':'binary_sensor.private_fixture','state':'off','attributes':{'device_class':'door'}},
        ])
        runtime=AssistantCoordinator(fixture.a);self.addAsyncCleanup(runtime.close)
        state=session(goal('Read the current contact states'))
        state.turn['primary_focus_enabled']=True
        inputs.begin(state,[['live_home_states']],calendar_read_permitted=True)
        discovery=runtime.tools.exposed('home_discover',state)
        schema=discovery['function']['parameters']
        mixed={'query':'contact','browse_catalogue':True}
        with self.assertRaises(ToolError):validate(mixed,schema)
        _,wire,_=fixture.a.provider._structured_envelope(
            messages=[{'role':'system','content':'Fixture tool contract.'}],
            tools=[discovery],outcome_ids=[1])
        call={'tool':'home_discover','arguments':mixed,'outcome_ids':[1]}
        with self.assertRaises(ToolError):validate({'calls':[call]},wire)
        for arguments in ({'query':'contact','domains':['binary_sensor']},
                {'browse_catalogue':True,'domains':['binary_sensor']}):
            validate({'calls':[{**call,'arguments':arguments}]},wire)
        foreign=state.handle('page',{'status':'ok','data':{}})
        with self.assertRaises(ToolError):
            validate({'calls':[{**call,'arguments':{'browse_catalogue':True,'cursor':foreign}}]},wire)
        cursor=state.handle('home_cursor',{'scope':'fixture','revision':'fixture','offset':30})
        continuation=runtime.tools.exposed('home_discover',state)
        _,continuation_wire,_=fixture.a.provider._structured_envelope(
            messages=[{'role':'system','content':'Fixture tool contract.'}],
            tools=[continuation],outcome_ids=[1])
        with self.assertRaises(ToolError):
            validate({'calls':[{**call,'arguments':{'browse_catalogue':True,'cursor':foreign}}]},continuation_wire)
        for arguments in ({'query':'contact','cursor':cursor},{'browse_catalogue':True,'cursor':cursor}):
            validate({'calls':[{**call,'arguments':arguments}]},continuation_wire)
        with self.assertRaisesRegex(ToolError,'Authenticated HA account context is required'):
            await runtime.tools.execute('home_discover',{'browse_catalogue':True},state)
        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            with self.assertRaisesRegex(ToolError,'Catalogue browsing omits the name query'):
                await runtime.tools.execute('home_discover',mixed,state)
            fixture.client.get_states.assert_not_awaited()
            empty=await runtime.tools.execute('home_discover',{'query':'contact','domains':['binary_sensor']},state)
            self.assertEqual(empty['status'],'ok_empty')
            self.assertEqual(empty['data']['entities'],[])
            self.assertFalse(any(row['kind']=='entity' for row in state.handles.values()))
            next_call=empty['data']['broader_discovery_call']
            self.assertEqual(next_call,{'tool':'home_discover','arguments':{'browse_catalogue':True}})
            self.assertEqual(fixture.client.get_states.await_count,1)
            browsed=await runtime.tools.execute(next_call['tool'],next_call['arguments'],state)
        self.assertEqual(fixture.client.get_states.await_count,2)
        self.assertEqual(browsed['status'],'ok')
        self.assertNotIn('broader_discovery_call',browsed['data'])
        rows=browsed['data']['entities']
        self.assertEqual([(row['entity_id'],row['device_class']) for row in rows],[(allowed,'window')])
        self.assertNotIn('state',rows[0])
        self.assertEqual(state.get(rows[0]['entity_handle'],'entity'),allowed)
        record(state,browsed,[1],tool='home_discover')
        self.assertEqual(inputs.observations(state,1)[0]['state'],'pending')
        self.assertFalse(state.receipts)

    async def test_empty_owned_device_search_offers_a_distinct_browse_in_generation(self):
        fixture=fixtures.HouseholdFixture();fixture.setUp();self.addCleanup(fixture.doCleanups)
        fixture.a.provider=provider('qwen9b_primary_v10')
        entity='binary_sensor.fixture_window'
        fixture.c.proactive_allowed_entities=(entity,)
        fixture.client.get_states=AsyncMock(return_value=[{
            'entity_id':entity,'state':'on','attributes':{'friendly_name':'Fixture window','device_class':'window'}}])
        runtime=AssistantCoordinator(fixture.a);self.addAsyncCleanup(runtime.close)
        state=session(goal('Check current contact state'),goal('Check an independent contact'))
        state.turn['primary_focus_enabled']=True
        inputs.begin(state,[['live_home_states'],['live_home_states']],calendar_read_permitted=True)
        filtered={'query':'door','domains':['binary_sensor']}
        browse={'browse_catalogue':True}

        def wire():
            definition=runtime.tools.exposed('home_discover',state)
            return fixture.a.provider._structured_envelope(
                messages=[{'role':'system','content':'Fixture device discovery.'}],tools=[definition],outcome_ids=[1,2])[1]

        def call(arguments,owners):
            return {'calls':[{'tool':'home_discover','arguments':arguments,'outcome_ids':owners}]}

        with calendar_scope({'actor':'fixture','read':True,'write':False}):
            validate(call(filtered,[1]),wire())
            empty=await runtime.tools.execute('home_discover',filtered,state)
            outcomes.record_call('home_discover',filtered,empty,[1],state,source_read=True,effect='read')
            recovery=wire()
            for rejected in (filtered,{'domains':['binary_sensor'],'browse_catalogue':True},{}):
                with self.subTest(rejected=rejected),self.assertRaises(ToolError):
                    validate(call(rejected,[1]),recovery)
            validate(call(browse,[1]),recovery)
            validate(call(filtered,[2]),recovery)
            self.assertEqual(inputs.observations(state,1)[0]['state'],'pending')
            self.assertEqual(fixture.client.get_states.await_count,1)

            available=await runtime.tools.execute('home_discover',browse,state)
            outcomes.record_call('home_discover',browse,available,[1],state,source_read=True,effect='read')
            self.assertEqual(fixture.client.get_states.await_count,2)
            self.assertEqual(available['data']['entities'][0]['entity_id'],entity)
            self.assertEqual(inputs.observations(state,1)[0]['proof_handles'],[])
            validate(call({'query':'window'},[1]),wire())
            with self.assertRaisesRegex(ToolError,'already returned'):
                outcomes.require_new_source_attempt('home_discover',browse,[1],state)

    async def test_calendar_denial_defers_real_query_without_read_or_proof_credit(self):
        fixture=fixtures.HouseholdFixture();fixture.setUp();self.addCleanup(fixture.doCleanups)
        fixture.a.provider=provider('qwen9b_primary_v10')
        runtime=AssistantCoordinator(fixture.a);self.addAsyncCleanup(runtime.close)
        state=session(goal('Check tomorrow departure calendar, weather and contacts'))
        queries.begin(state,[{'kind':'period','period':'tomorrow','member_ids':['mia']}],
            runtime.tools.calendar_query_schema(state))
        inputs.begin(state,[['dated_calendar_content']],calendar_read_permitted=False)
        self.assertFalse(queries.complete(state,1))
        self.assertEqual(state.turn['outcome_observations'],[])
        self.assertEqual(outcomes.possible_results(state),{1:['blocked']})
        self.assertTrue(outcomes.can_submit(state))
        blocked={'answer':'This actor cannot read those sources.','clarification':False,
            'source_references':[],'outcome_results':[answered(1,status='blocked')]}
        outcomes.validate_final(blocked,state)
        self.assertFalse(outcomes.progress(state)[0]['ready'])
        self.assertTrue(all(not row['source_read_attempted'] and not row['proof_handles']
            for row in inputs.observations(state,1)))
        self.assertFalse(state.receipts)
        with self.assertRaises(ToolError):
            outcomes.validate_final({**blocked,'outcome_results':[answered(1)]},state)
        # Source-specific unavailability is not actor-wide denial and cannot
        # defer an unrelated, still unread primary calendar query.
        inputs.begin(state,[BASE_INPUTS],calendar_read_permitted=True)
        weather=state.evidence({'status':'unavailable','error':{'code':'source_unavailable'}})
        record(state,weather,[1],tool='weather_read')
        self.assertEqual(outcomes.possible_results(state),{1:[]})
        self.assertFalse(outcomes.can_submit(state))
        with self.assertRaises(ToolError):outcomes.validate_final(blocked,state)

    async def test_primary_selected_home_input_loads_only_read_schemas_without_picking_entities(self):
        fixture=fixtures.HouseholdFixture();fixture.setUp();self.addCleanup(fixture.doCleanups)
        fixture.a.provider=provider('qwen9b_primary_v10')
        runtime=AssistantCoordinator(fixture.a);self.addAsyncCleanup(runtime.close)
        state=session(goal('Read the requested live contacts'))
        state.turn['primary_focus_enabled']=True
        inputs.begin(state,[['live_home_states']],calendar_read_permitted=False)
        names={row['function']['name'] for row in runtime.tools.initial(state)}
        self.assertIn('home_discover',names)
        self.assertNotIn('home_read',names)
        self.assertNotIn('home_read',runtime.tools.capability_names(state))
        entity=state.handle('entity','binary_sensor.fixture_window')
        definitions={row['function']['name']:row['function'] for row in runtime.tools.initial(state)}
        properties=definitions['home_read']['parameters']['properties']
        self.assertEqual(properties['entity_handles']['items']['enum'],[entity])
        self.assertFalse({'history_start','history_end'} & properties.keys())
        names=set(definitions)
        self.assertFalse({'home_control','action_confirm'}&names)
        self.assertEqual(state.turn['outcome_observations'],[])
        self.assertFalse(state.evidence_reads);self.assertFalse(state.receipts)
        self.assertEqual(inputs.observations(state,1)[0]['state'],'pending')
        state.turn['primary_focus_enabled']=False
        self.assertFalse({'home_discover','home_read'}&{
            row['function']['name'] for row in runtime.tools.initial(state)})

        departure=session(goal('Check one day of plans, forecast and current contacts'))
        departure.turn.update(primary_focus_enabled=True,departure_readiness_selected=True)
        queries.begin(departure,[{'kind':'period','period':'tomorrow','member_ids':['mia']}],
            runtime.tools.calendar_query_schema(departure))
        inputs.begin(departure,[BASE_INPUTS],calendar_read_permitted=True)
        names=set(runtime.tools.capability_names(departure))
        self.assertTrue({'calendar_lookup','weather_read','home_discover'} <= names)
        self.assertFalse({'capabilities_list','memory_search','home_read'} & names)
        entity=departure.handle('entity','binary_sensor.fixture_window')
        definitions={row['function']['name']:row['function'] for row in runtime.tools.initial(departure)}
        self.assertTrue({'calendar_lookup','weather_read','home_discover','home_read'} <= set(definitions))
        self.assertNotIn('capabilities_list',definitions)
        self.assertNotIn('home_control',definitions)
        self.assertEqual(definitions['home_read']['parameters']['properties']
            ['entity_handles']['items']['enum'],[entity])
        self.assertFalse(departure.evidence_reads)
        self.assertFalse(departure.receipts)

    async def test_home_schema_residency_respects_primary_dependencies_and_actual_missing_input(self):
        fixture=fixtures.HouseholdFixture();fixture.setUp();self.addCleanup(fixture.doCleanups)
        fixture.a.provider=provider('qwen9b_primary_v10')
        runtime=AssistantCoordinator(fixture.a);self.addAsyncCleanup(runtime.close)
        state=session(goal('Read selected guide',document='full_document'),goal('Read home contacts',after=[1]))
        state.turn['primary_focus_enabled']=True
        inputs.begin(state,[[],['live_home_states']],calendar_read_permitted=True)
        self.assertEqual(inputs.pending_schema_names(state),[])
        record(state,source(state,'guide.md'),[1])
        self.assertEqual(inputs.pending_schema_names(state),['home_discover'])
        state.handle('entity','binary_sensor.fixture_window')
        self.assertEqual(inputs.pending_schema_names(state),['home_discover','home_read'])
        properties=runtime.tools.exposed('home_read',state)['function']['parameters']['properties']
        self.assertTrue({'history_start','history_end'} <= properties.keys())
        state.turn['required_user_input']={'outcome_ids':[2]}
        self.assertEqual(inputs.pending_schema_names(state),[])
