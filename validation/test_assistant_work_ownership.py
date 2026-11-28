"""Registered work types cannot borrow a source-only owner to skip ordering."""
from copy import deepcopy
import json,logging,unittest
from unittest.mock import Mock,AsyncMock

from jarvis import assistant_outcomes as outcomes
from jarvis import assistant_queries as queries
from jarvis.assistant_protocol import ToolError,validate
from jarvis.assistant_queries import ReadInvocation
from jarvis.assistant_runtime import AssistantCoordinator
from jarvis.calendar_context import calendar_scope
from test_assistant_outcomes import goal,session
from test_assistant_primary import provider
from test_assistant_migration import call
import test_assistant_issues as fixtures


class TypedWorkTests(unittest.TestCase):
    def test_manual_household_fixture_executes_registered_resource_and_patch_cleanup(self):
        from pathlib import Path
        from assistant_migration_fixtures import configure
        import jarvis.companion_transport as transport
        original=transport.EnturTransport
        fixture=fixtures.HouseholdFixture();fixture.setUp()
        folder=Path(fixture.temp.name)
        try:
            configure(fixture,'E11')
            self.assertIsNot(transport.EnturTransport,original)
        finally:self.assertTrue(fixture.doCleanups())
        self.assertIs(transport.EnturTransport,original)
        self.assertFalse(folder.exists())

    def test_source_only_owner_cannot_relabel_governed_or_calculation_work(self):
        for work in ('governed_operation','new_journey_timing'):
            state=session(goal('Read the prerequisite'),goal('Perform requested work',
                work=work,evidence='operation_results',after=[1]))
            with self.subTest(work=work):
                with self.assertRaisesRegex(ToolError,'source-only outcome'):
                    outcomes.bind_call({'outcome_ids':[1]},state,read_only=work=='new_journey_timing',required_work=work)
                with self.assertRaisesRegex(ToolError,'predecessor'):
                    outcomes.bind_call({'outcome_ids':[2]},state,read_only=work=='new_journey_timing',required_work=work)
                with self.assertRaisesRegex(ToolError,'predecessor'):
                    outcomes.bind_call({'outcome_ids':[1,2]},state,read_only=work=='new_journey_timing',required_work=work)

    def test_ordinary_reads_can_serve_hybrid_work_and_all_tagged_dependencies_still_apply(self):
        state=session(goal('Read and change',work='governed_operation'))
        self.assertEqual(outcomes.bind_call({'outcome_ids':[1]},state,read_only=True,required_work='none'),[1])
        # Omitted work type preserves existing callers; v8 explicitly supplies it.
        self.assertEqual(outcomes.bind_call({'outcome_ids':[1]},state,read_only=True),[1])
        with self.assertRaises(ToolError):outcomes.bind_call({'outcome_ids':[1]},state,required_work='invented')

    def test_call_class_comes_from_registered_typed_effects_not_user_words(self):
        self.assertEqual(outcomes.call_work_need('plan_between_events',source_read=True,effect='read'),'new_journey_timing')
        self.assertEqual(outcomes.call_work_need('remember_detail',source_read=False,effect='memory'),'governed_operation')
        self.assertEqual(outcomes.call_work_need('introduce_speaker',source_read=False,effect='context'),'governed_operation')
        for name in ('household_read','calendar_lookup','date_weekday','capabilities_list','assistant_context'):
            self.assertEqual(outcomes.call_work_need(name,source_read=name!='assistant_context',effect='read'),'none')


class RealWorkOwnerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.f=fixtures.HouseholdFixture();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.f.a.policy.data.update(enabled=True,automatic_learning=True)
        self.f.a.provider=provider();self.f.a.provider._post=Mock(side_effect=AssertionError('No model calls'))
        self.runtime=AssistantCoordinator(self.f.a);self.addAsyncCleanup(self.runtime.close)
        self.quote='Benny prefers high fidelity when listening to music.'
        self.state=session(goal('Read the profile before saving'),goal('Save the supplied preference',
            work='governed_operation',evidence='operation_results',after=[1]))
        self.state.turn.update(text='Read the profile before saving. '+self.quote)
        self.arguments={'source_quote':self.quote,'kind':'preference','member_ids':['benny']}

    async def test_real_save_cannot_skip_source_predecessor_by_retagging_as_a_read(self):
        tools=self.runtime.tools;state=self.state
        queries.begin(state,[{'kind':'none'},{'kind':'none'}],tools.calendar_query_schema(state))
        work=tools.required_outcome_work('remember_detail',self.arguments)
        with calendar_scope({'actor':'fictional-fixture','read':True,'write':True}):
            for ids in ([1],[2],[1,2]):
                with self.subTest(ids=ids),self.assertRaises(ToolError):
                    owners=outcomes.bind_call({'outcome_ids':ids},state,read_only=False,required_work=work)
                    await tools.execute('remember_detail',self.arguments,state,invocation=ReadInvocation.current(state,owners))
            self.assertFalse(self.f.store.memories());self.assertFalse(state.receipts)
            profile_args={'topics':['personal'],'member_ids':['benny']}
            profile=await tools.execute('household_read',profile_args,state)
            outcomes.record_call('household_read',profile_args,profile,[1],state,source_read=True,effect='read')
            owners=outcomes.bind_call({'outcome_ids':[2]},state,read_only=False,required_work=work)
            saved=await tools.execute('remember_detail',self.arguments,state,invocation=ReadInvocation.current(state,owners))
            outcomes.record_call('remember_detail',self.arguments,saved,owners,state,source_read=False,
                effect=tools.contracts['remember_detail']['effect'])
            self.assertEqual(saved['receipt']['effect'],'memory_saved')
            self.assertEqual(saved['receipt']['status'],'confirmed')
            self.assertEqual(self.f.store.memories()[0]['quote'],self.quote)
            self.assertTrue(outcomes.progress(state)[1]['observed_work_ready'])
            self.assertTrue(outcomes.bookkeeping_access(state))
            validate({'operation':'inspect'},tools.exposed('assistant_context',state)['function']['parameters'])
            self.assertFalse(self.f.a.provider._post.called)

    async def test_wire_and_measurement_use_the_same_eligible_work_owner_arrays(self):
        tools=self.runtime.tools;state=self.state;p=self.f.a.provider
        with calendar_scope({'actor':'fictional-fixture','read':True,'write':True}):
            remember=tools.exposed('remember_detail',state)
            self.assertEqual(remember['primary_work_bindings'],[])
            query={'messages':[{'role':'system','content':'Authored fixture'}],
                'tools':[remember,tools.exposed('household_read',state)],'outcome_ids':outcomes.callable_ids(state)}
            frames,schema,_=p._structured_envelope(**query)
            self.assertEqual(p.structured_request_bytes(**query),len(json.dumps([frames,schema],ensure_ascii=False).encode()))
            wrong={'calls':[{'tool':'remember_detail','arguments':self.arguments,'outcome_ids':[1]}]}
            with self.assertRaises(ToolError):validate(wrong,schema)
            value=state.evidence({'status':'ok','data':{'member':'benny'}})
            outcomes.record_call('household_read',{},value,[1],state,source_read=True,effect='read')
            query['tools']=[tools.exposed('remember_detail',state)];query['outcome_ids']=outcomes.callable_ids(state)
            _,schema,_=p._structured_envelope(**query)
            validate({'calls':[{**wrong['calls'][0],'outcome_ids':[2]}]},schema)
            with self.assertRaises(ToolError):validate(wrong,schema)
            # A held schema is not permission to use an owner that became
            # blocked while another outcome remained callable.
            cached=deepcopy(query['tools'][0])
            state.turn['required_user_input']={'outcome_ids':[2]}
            current={'messages':query['messages'],'tools':[cached,tools.exposed('household_read',state)],
                'outcome_ids':outcomes.callable_ids(state)}
            self.assertEqual(current['outcome_ids'],[1])
            _,schema,_=p._structured_envelope(**current)
            with self.assertRaises(ToolError):validate({'calls':[{**wrong['calls'][0],'outcome_ids':[2]}]},schema)

    async def test_actual_coordinator_rejects_mislabeled_write_before_admission_or_execution(self):
        declaration={'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Read first'),goal('Save later',work='governed_operation',evidence='operation_results',after=[1])]}
        p=self.f.a.provider;p.declare_user_goals=Mock(return_value=(declaration,
            {'primary_calendar_query_definitions':[{'kind':'none'},{'kind':'none'}]}))
        bad=call('remember_detail',self.arguments);bad['message']['tool_calls'][0]['outcome_ids']=[1]
        p.tool_chat=Mock(side_effect=[bad,ToolError('fixture_stop','Inspection complete')])
        self.runtime.admit_tool=AsyncMock()
        with calendar_scope({'actor':'fictional-fixture','read':True,'write':True}):
            await self.runtime.process(None,'Read the profile before saving. '+self.quote,'typed-work','phone')
        self.runtime.admit_tool.assert_not_called();self.assertFalse(self.f.store.memories())
        observations=[json.loads(row['content']) for row in p.tool_chat.call_args_list[-1].kwargs['messages'] if row.get('role')=='tool']
        self.assertEqual(observations[-1]['error']['code'],'outcome_work_binding_required')

    async def test_mixed_inspect_write_tool_preserves_actual_read_suboperation(self):
        tools=self.runtime.tools
        self.assertEqual(tools.required_outcome_work('assistant_settings',{'operation':'inspect'}),'none')
        self.assertEqual(tools.required_outcome_work('assistant_settings',{'operation':'update'}),'governed_operation')
        self.assertEqual(outcomes.bind_call({'outcome_ids':[1]},self.state,read_only=True,
            required_work=tools.required_outcome_work('assistant_settings',{'operation':'inspect'})),[1])

    async def test_governed_schema_documentation_is_available_without_governed_execution(self):
        tools=self.runtime.tools;state=session(goal('Describe the memory API',evidence='conversation'))
        queries.begin(state,[{'kind':'none'}],tools.calendar_query_schema(state))
        with calendar_scope({'actor':'fictional-fixture','read':True,'write':False}):
            args={'tool_names':['remember_detail']}
            validate(args,tools.exposed('capabilities_list',state)['function']['parameters'])
            described=tools.capabilities_list(args,state)['data']['schemas'][0]
            self.assertEqual(described['function']['name'],'remember_detail')
            self.assertIn('source_quote',described['function']['parameters']['properties'])
            _,wire,_=self.f.a.provider._structured_envelope(messages=[{'role':'system','content':'Authored API documentation fixture'}],
                tools=[described,tools.exposed('household_read',state)],outcome_ids=outcomes.callable_ids(state))
            with self.assertRaises(ToolError):validate({'calls':[{
                'tool':'remember_detail','arguments':self.arguments,'outcome_ids':[1]}]},wire)
        self.assertFalse(state.turn['outcome_observations']);self.assertFalse(self.f.store.memories())

    def test_route_schema_waits_for_a_resolved_place(self):
        tools = self.runtime.tools
        state = session(goal('Find a route between two places'))
        state.turn['primary_focus_enabled'] = True
        queries.begin(state, [{'kind': 'none'}], tools.calendar_query_schema(state))
        provider = self.f.a.provider
        discovered = tools.capabilities_list({'tool_names': ['route_plan']}, state)['data']['schemas'][0]
        self.assertIn('places_resolve', discovered['function']['description'])
        self.assertEqual(discovered['primary_work_bindings'], [])

        def route_frame(route):
            _, schema, _ = provider._structured_envelope(
                messages=[{'role': 'system', 'content': 'Fictional route fixture'}],
                tools=[route, tools.exposed('places_resolve', state)],
                outcome_ids=outcomes.callable_ids(state),
            )
            return schema

        request = {'calls': [{'tool': 'route_plan', 'outcome_ids': [1], 'arguments': {
            'origin_handle': 'guessed origin', 'destination_handle': 'guessed destination',
            'mode': 'driving', 'arrive_by': '2026-11-05T16:50:00+01:00',
        }}]}
        with self.assertRaises(ToolError):
            validate(request, route_frame(discovered))

        origin = state.handle('place', {'label': 'Fictional origin'})
        destination = state.handle('place', {'label': 'Fictional destination'})
        ready = tools.exposed('route_plan', state)
        route_schema = route_frame(ready)
        with self.assertRaises(ToolError):
            validate(request, route_schema)
        request['calls'][0]['arguments'].update(origin_handle=origin, destination_handle=destination)
        validate(request, route_schema)
        self.assertFalse(self.f.a.provider._post.called)

    async def test_blocked_governed_goal_does_not_expose_inspect_but_exact_pages_remain_readable(self):
        tools=self.runtime.tools;state=self.state
        queries.begin(state,[{'kind':'none'},{'kind':'none'}],tools.calendar_query_schema(state))
        self.assertFalse(outcomes.bookkeeping_access(state))
        with self.assertRaises(ToolError):tools.exposed('assistant_context',state,requested=True)
        value={'status':'ok','data':{'lines':['Exact fictional continuation.']}}
        page=state.handle('page',value)
        schema=tools.exposed('assistant_context',state,requested=True)['function']['parameters']
        validate({'operation':'read_page','page_handle':page},schema)
        with self.assertRaises(ToolError):validate({'operation':'inspect'},schema)
        with calendar_scope({'actor':'fictional-fixture','read':True,'write':False}):
            actual=await tools.execute('assistant_context',{'operation':'read_page','page_handle':page},state)
        self.assertEqual(actual,value)
        self.assertFalse(outcomes.progress(state)[1]['observed_work_ready'])
        proof=state.evidence({'status':'ok','data':{'member':'benny'}})
        outcomes.record_call('household_read',{},proof,[1],state,source_read=True,effect='read')
        self.assertTrue(outcomes.bookkeeping_access(state))
        validate({'operation':'inspect'},tools.exposed('assistant_context',state)['function']['parameters'])
        state.turn['required_user_input']={'outcome_ids':[2]}
        self.assertFalse(outcomes.bookkeeping_access(state))

    async def test_source_ready_primary_can_choose_more_sources_in_actual_coordinator(self):
        p=self.f.a.provider
        p.declare_user_goals=Mock(return_value=({'reply_language':'en-GB','requested_presentation':'none',
            'goals':[goal('Prepare a departure briefing')]},
            {'primary_calendar_query_definitions':[{'kind':'none'}]}))
        first=call('household_read',{'topics':['personal'],'member_ids':['benny']})
        first['message']['tool_calls'][0]['outcome_ids']=[1]
        captures=[]
        def inspect_second(**kwargs):
            captures.append(kwargs)
            names={row['function']['name'] for row in kwargs['tools']}
            self.assertIn('weather_read',names)
            self.assertIn('home_read',kwargs['deferred_tool_names'])
            self.assertIn('home_read',kwargs['messages'][0]['content'])
            self.assertIn('reply_with_sources',names)
            raise ToolError('fixture_stop','Remaining source palette checked')
        def chat(**kwargs):
            if not captures and chat.count==0:
                chat.count+=1;return first
            return inspect_second(**kwargs)
        chat.count=0;p.tool_chat=Mock(side_effect=chat)
        with calendar_scope({'actor':'fictional-fixture','read':True,'write':False}):
            await self.runtime.process(None,'What should we sort out before leaving?', 'source-palette','phone')
        self.assertEqual(len(captures),1);self.assertFalse(p._post.called)
        self.assertFalse(self.f.store.memories())

    async def test_legacy_ready_source_palette_stays_narrow_and_document_extent_stays_enforced(self):
        tools=self.runtime.tools;state=session(goal('Read a household fact'))
        proof=state.evidence({'status':'ok','data':{'member':'benny'}})
        outcomes.record_call('household_read',{},proof,[1],state,source_read=True,effect='read')
        self.f.a.provider=provider('qwen9b_outcomes_v7')
        self.assertNotIn('weather_read',{row['function']['name'] for row in tools.initial(state)})
        self.f.a.provider=self.runtime.provider
        state=session(goal('Read the whole selected guide',document='full_document'))
        queries.begin(state,[{'kind':'none'}],tools.calendar_query_schema(state))
        names={row['function']['name'] for row in tools.initial(state)}
        self.assertEqual(names,{'reply_with_sources','docs_search','docs_read'})
        self.assertFalse(outcomes.progress(state)[0]['ready'])

    async def test_numeric_margin_tracks_current_owned_calculation_and_wording_edit_only(self):
        tools=self.runtime.tools;state=session(goal('Calculate dinner and both journeys',
            work='new_journey_timing',evidence='operation_results'))
        queries.begin(state,[{'kind':'none'}],tools.calendar_query_schema(state))
        packet={'status':'ok','data':{'journey_coverage_complete':True,'remaining_minutes':4,
            'calculation_snapshot':{'journeys':{'from_home':{'venue_basis':'usual_activity',
                'route_qualification':'Planning estimate'}},
                'practical_feasibility':'not_established_without_parking_preparation_and_delays'}}}
        value=state.evidence(packet);handle=value['evidence_handle']
        state.evidence_reads[handle]={'tool':'update_meal_plan','arguments':{}}
        outcomes.record_call('update_meal_plan',{},value,[1],state,source_read=True,effect='read')
        conditions=tools.calculation_writing_requirements(state)
        self.assertIn('about 4 minutes',' '.join(conditions))
        self.assertIn('estimated journeys',' '.join(conditions))
        self.assertIn('usual venue',' '.join(conditions));self.assertIn('unmeasured parking',' '.join(conditions))
        state.last_answer={'evidence_handles':[handle]}
        state.turn={'id':'wording-edit','text':'Make that shorter'}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'shorten',
            'goals':[goal('Shorten the previous answer',evidence='prior_answer')]},state)
        self.assertEqual(tools.calculation_writing_requirements(state),conditions)
        state.turn={'id':'birthday','text':'And her birthday?'}
        outcomes.accept({'reply_language':'en-GB','requested_presentation':'none','goals':[goal('Read birthday')]},state)
        self.assertEqual(tools.calculation_writing_requirements(state),[])

    async def test_later_incomplete_or_failed_calculation_cannot_reuse_earlier_margin(self):
        tools=self.runtime.tools
        for current in ({'status':'partial','data':{'journey_coverage_complete':False,
                'missing_journey_inputs':[{'leg':'before_dinner'}]}},
                {'status':'unavailable','error':{'code':'routing_error'},'data':{}}):
            with self.subTest(current=current):
                state=session(goal('Revise the dinner plan',work='new_journey_timing',evidence='operation_results'))
                old=state.evidence({'status':'ok','data':{'journey_coverage_complete':True,'remaining_minutes':4}})
                outcomes.record_call('update_meal_plan',{},old,[1],state,source_read=True,effect='read')
                outcomes.record_call('update_meal_plan',{},current,[1],state,source_read=True,effect='read')
                conditions=tools.calculation_writing_requirements(state)
                self.assertNotIn('residual',' '.join(conditions))
                self.assertNotIn('4 minutes',' '.join(conditions))
                self.assertEqual(bool(conditions),current['status']=='partial')
