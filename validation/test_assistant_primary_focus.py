"""Same-primary reply/work focus narrows structure, never sources or authority."""
from copy import deepcopy
import json,unittest
from unittest.mock import Mock,patch
from jarvis import assistant_primary_focus as focus
from jarvis import assistant_primary_direct as direct
from jarvis import assistant_primary_schema as shapes
from jarvis import assistant_queries as queries
from jarvis.assistant_governed_operations import INSTRUCTIONS
from jarvis.assistant_protocol import ToolError
from jarvis.providers.local_first_provider import LocalReasoningPolicy
import test_assistant_primary as original


class FocusPrimaryTests(unittest.TestCase):
    def setUp(self):
        f=original.DeclarationTests();f.setUp();self.addCleanup(f.doCleanups)
        self.context=f.context;self.schema=f.schema;self.main=f.main
        self.p=original.provider('qwen9b_primary_v10')

    def reply(self,work=focus.READ,language='en-GB',presentation='none',source=focus.AUTO_SOURCE):
        return {'reply_language':language,'requested_presentation':presentation,'work_repertoire':work,
            'source_requirement':source}

    def wire_reply(self,choice,context=None):
        value=deepcopy(choice);presentation=value['requested_presentation']
        if presentation=='translate':
            aliases=focus.TRANSLATION_LANGUAGE
        elif presentation in ('shorten','simplify'):
            aliases=focus.EDIT_LANGUAGE
        else:
            aliases=focus.QUESTION_LANGUAGE if presentation in ('none','list','table') else {}
        value['reply_language']=aliases.get(value['reply_language'],value['reply_language'])
        if (value['work_repertoire'],value['source_requirement'])==(focus.READ,focus.AUTO_SOURCE):
            for scope,mode in focus.EDIT_SCOPES.items():
                if mode==presentation:return {'request_scope':scope,'reply_language':value['reply_language']}
        if value.get('read_answer_scope')==focus.ORDERED_DOCUMENT_SCOPE:
            return {'request_scope':focus.ORDERED_DOCUMENT_SCOPE,
                'requested_presentation':presentation,'reply_language':value['reply_language']}
        for scope,(work,source) in focus.DIRECT_SCOPES.items():
            if scope==focus.ORDERED_DOCUMENT_SCOPE:
                continue
            if (work,source)==(value['work_repertoire'],value['source_requirement']) and any(
                    scope in branch['properties']['request_scope']['enum']
                    for branch in focus.schema(context or self.context)['oneOf']) and not focus.independent_reads(value) and (
                    scope!=focus.PUBLIC_PAGE_ONLY_SCOPE or value.get('read_answer_scope')==scope):
                value['request_scope']=scope
                value.pop('read_answer_scope',None)
                value.pop('source_requirement')
                value.pop('work_repertoire')
                return value
        value['request_scope']=focus.ORDINARY_SCOPE
        if (value['work_repertoire']==focus.READ and presentation in ('none','list','table')
                and value['source_requirement']!=focus.FOOTBALL_TABLE_SOURCE):
            value.setdefault('read_answer_scope',focus.SINGLE_READ)
        value['work_repertoire']=focus.WORK_WIRE[value['work_repertoire']]
        value['source_requirement']=focus.SOURCE_WIRE[value['source_requirement']]
        return value

    def declare(self,choice=None,main=None,context=None):
        raw=deepcopy(main or self.main)
        for row in raw['goals'].values():
            row['mode']=direct.FOCUSED_FACT_MODES.get(row['mode'],direct.TRAVEL_MODES.get(row['mode'],row['mode']))
            query=row['calendar_query']
            if query['kind']=='weekday':
                query['occurrence']=direct.FOCUSED_WEEKDAY_OCCURRENCES[query['occurrence']]
            query['kind']=direct.FOCUSED_QUERY_KINDS.get(query['kind'],query['kind'])
            if row['mode']=='change':row['mode']='change_other_registered_governed_work'
            row.setdefault('additional_inputs',[])
        selected = choice or self.reply()
        responses = iter([original.response(self.wire_reply(selected,context)), original.response(raw)])
        def post(endpoint, payload, **options):
            if set(payload['format'].get('properties', {})) == {'reply_language'}:
                return original.response({'reply_language': selected['reply_language']})
            return next(responses)
        self.p._post = Mock(side_effect=post)
        return self.p.declare_user_goals(context or self.context,self.schema,12,16384)

    def test_slow_focus_uses_only_the_existing_shared_declaration_allowance(self):
        clock=[0.];costs=iter((9.,6.))
        head=self.wire_reply(self.reply(source=focus.PROFILE_SOURCE))
        main=deepcopy(self.main)
        for row in main['goals'].values():
            row['mode']=direct.FOCUSED_FACT_MODES.get(row['mode'],row['mode'])
            row['additional_inputs']=[]
        replies=iter((original.response(head),original.response(main)))
        def post(endpoint,payload,**options):
            cost=next(costs)
            self.assertLessEqual(cost,options['timeout_seconds'])
            clock[0]+=cost
            return next(replies)
        self.p._post=Mock(side_effect=post)
        with patch('jarvis.assistant_primary_direct.time.monotonic',side_effect=lambda:clock[0]):
            value,trace=self.p.declare_user_goals(self.context,self.schema,16,16384)
        self.assertEqual(value['goals'][0]['evidence_need'],'new_sources')
        self.assertEqual([call.kwargs['timeout_seconds'] for call in self.p._post.call_args_list],[12,7])
        self.assertEqual(trace['seconds'],15)
        self.assertEqual(trace['shared_declaration_seconds'],16)

    def test_followup_language_uses_current_question_after_either_previous_language(self):
        for previous, request, initial, expected in (
                ('en-GB', 'and her birthday?', 'nb-NO', 'en-GB'),
                ('nb-NO', 'and her birthday?', 'nb-NO', 'en-GB'),
                ('en-GB', 'og bursdagen hennes?', 'en-GB', 'nb-NO')):
            with self.subTest(previous=previous, request=request):
                context = {**self.context, 'previous_primary_reply_language': previous,
                           'current_user_request': request}
                choice = self.reply(language=initial, source=focus.PROFILE_SOURCE)
                self.p._post = Mock(side_effect=[
                    original.response(self.wire_reply(choice, context)),
                    original.response({'reply_language': expected}),
                ])
                answer, trace, _ = focus.choose(self.p, context, 12, 16384)
                self.assertEqual(answer, {**choice, 'reply_language': expected})
                self.assertTrue(trace['current_question_language_checked'])
                self.assertEqual(self.p._post.call_count, 2)
                last = self.p._post.call_args
                self.assertEqual(last.args[1]['messages'][-1], {'role': 'user', 'content': request})
                self.assertEqual(set(last.args[1]['format']['properties']), {'reply_language'})
                self.assertLessEqual(last.kwargs['timeout_seconds'], 3.5)

    def test_calendar_title_alone_preserves_the_contextual_model_language(self):
        title = 'Exercice ' + chr(0x1f4aa)
        for request, primary, recheck in (
                ('Exercice', 'en-GB', False), (title, 'nb-NO', False),
                ('Hvor er Exercice?', 'en-GB', True), ('Exercice 2', 'en-GB', True)):
            with self.subTest(request=request):
                context = {**self.context, 'current_user_request': request,
                           'previous_primary_reply_language': 'en-GB',
                           'prior_tasks': [{'events': [{'title': title}]}]}
                choice = self.reply(language=primary, source=focus.CALENDAR_SOURCE)
                self.p._post = Mock(return_value=original.response({'reply_language': 'nb-NO'}))
                selected, _, _ = focus.confirm_followup_language(self.p, context, choice, {}, 0, 12, 16384)
                self.assertEqual(self.p._post.call_count, int(recheck))
                self.assertEqual(selected['reply_language'], 'nb-NO' if recheck else primary)

    def test_followup_language_timeout_keeps_the_original_primary_choice(self):
        context = {**self.context, 'previous_primary_reply_language': 'en-GB',
                   'current_user_request': 'and her birthday?'}
        choice = self.reply(language='nb-NO', source=focus.PROFILE_SOURCE)
        self.p._post = Mock(side_effect=[
            original.response(self.wire_reply(choice, context)), TimeoutError('Fictional language deadline')])
        answer, _, _ = focus.choose(self.p, context, 12, 16384)
        self.assertEqual(answer, choice)

    def test_explicit_profile_keeps_model_cloud_context_and_previous_profiles_separate(self):
        self.assertTrue(self.p.assistant_primary_focus)
        for profile in ('native','qwen9b_primary_v8','qwen9b_primary_v9'):
            p=original.provider(profile) if profile!='native' else original.provider('native')
            self.assertFalse(p.assistant_primary_focus)
        for policy in ({},{'model':'qwen3.5:9b-q4_K_M','fallback_to_openai':True},
                {'model':'qwen3.5:9b-q4_K_M','fallback_to_openai':False,'context_tokens':4096}):
            with self.subTest(policy=policy),self.assertRaises(ValueError):
                LocalReasoningPolicy(assistant_profile='qwen9b_primary_v10',**policy)

    def test_two_calls_preserve_literal_dialogue_and_choose_no_sources_in_focus(self):
        before=deepcopy(self.context);value,trace=self.declare()
        self.assertEqual(value['goals'][0]['evidence_need'],'new_sources')
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'}])
        self.assertEqual(trace['focus_source_reads'],0);self.assertEqual(trace['focus_proof_credit'],0)
        self.assertEqual(trace['primary_reply_work_contract'],self.reply())
        self.assertEqual(self.p._post.call_count,2)
        first,second=self.p._post.call_args_list
        for call in (first,second):
            frames=call.args[1]['messages']
            self.assertEqual(frames[-1],{'role':'user','content':before['current_user_request']})
            self.assertEqual(frames[2:4],before['conversation'])
            self.assertEqual(call.args[1]['model'],'qwen3.5:9b-q4_K_M')
            self.assertEqual(call.args[1]['options']['num_ctx'],16384)
        self.assertEqual(first.kwargs['timeout_seconds'],8)
        self.assertLessEqual(second.kwargs['timeout_seconds'],12)
        self.assertNotIn(INSTRUCTIONS,second.args[1]['messages'][0]['content'])
        self.assertIn('source_requirement',json.dumps(first.args[1]['format']))
        self.assertNotIn('calendar_query',json.dumps(first.args[1]['format']))
        self.assertEqual(self.context,before)

    def test_preliminary_guide_shows_all_choices_in_the_original_validated_shape(self):
        context={**self.context,'last_answer':{'departure_readiness_selected':True},
            'previous_primary_reply_language':'en-GB'}
        self.declare(context=context)
        request=self.p._post.call_args_list[0].args[1]
        shape=request['format']
        self.assertEqual(shape,focus.schema(context))
        system=request['messages'][0]['content']
        direct_dated,dated,profile,*_=system.splitlines()
        self.assertIn(focus.DATED_APPOINTMENT_READ_SCOPE,direct_dated)
        self.assertIn(focus.SOURCE_WIRE[focus.CALENDAR_SOURCE],dated)
        self.assertIn(focus.SOURCE_WIRE[focus.PROFILE_SOURCE],profile)
        self.assertEqual(system.count(dated),1)
        self.assertEqual(system.count(profile),1)
        guide=system.split('\nOUTPUT CHOICES ',1)[1].splitlines()[0]
        self.assertLess(len(guide),len(json.dumps(shape,separators=(',',':'))))
        offered=json.loads(guide)
        expected=[{name:field['enum'] for name,field in branch['properties'].items()}
            for branch in shape['oneOf']]
        expanded=[]
        for group in offered:
            choices={key:value if isinstance(value,list) else [value] for key,value in group.items()}
            for scope in choices['request_scope']:
                expanded.append({**choices,'request_scope':[scope]})
        self.assertEqual(expanded,expected)
        self.assertLess(len(offered),len(expected))

    def test_focus_gets_admitted_source_names_without_claiming_a_read(self):
        directory={'entries':[{'entity_id':'lawn_mower.fixture_mower','domain':'lawn_mower'}]}
        documentation={'status':'available','search_tool':'docs_search','read_tool':'docs_read'}
        context={**self.context,'supplied_source_context':[
            {'data':{'household_directory':[{'preferred_name':'Alex'}]}},
            {'data':{'home_entity_directory':directory,'documentation':documentation}},
            {'data':{'retained_details':[{'quote':'Private fixture detail'}]}},
        ]}
        _,trace=self.declare(self.reply(source=focus.LIVE_HOME_SOURCE),context=context)
        first,second=self.p._post.call_args_list
        early=json.loads(first.args[1]['messages'][1]['content'].split('\n',1)[1])
        self.assertEqual(early['household_member_names'],['Alex'])
        self.assertEqual(early['permitted_home_entity_ids'],['lawn_mower.fixture_mower'])
        source_choices=first.args[1]['messages'][0]['content']
        self.assertIn('whether a door is shut',source_choices)
        self.assertIn('read_a_local_project_document',source_choices)
        self.assertEqual(early['local_document_catalogue_status'],'available')
        self.assertNotIn('Private fixture detail',json.dumps(early))
        main=json.loads(second.args[1]['messages'][1]['content'].split('\n',1)[1])
        self.assertIn({'home_entity_directory':directory,'documentation':documentation,'read_scope':{}},
            main['personal_reference_data'])
        self.assertEqual(trace['focus_source_reads'],0)
        self.assertEqual(trace['focus_proof_credit'],0)

    def test_query_token_guide_matches_wire_without_rewriting_literal_question_or_legacy(self):
        context={**self.context,'current_user_request':'Explain period and weekday in this question.'}
        self.declare(context=context)
        instructions=self.p._post.call_args_list[-1].args[1]['messages'][0]['content']
        original_line='Today/tomorrow use period; named weekdays use weekday and host clock arithmetic.'
        self.assertNotIn(original_line,instructions)
        self.assertIn('Today/tomorrow use '+direct.FOCUSED_QUERY_KINDS['period'],instructions)
        self.assertIn('named weekdays use '+direct.FOCUSED_QUERY_KINDS['weekday'],instructions)
        for call in self.p._post.call_args_list:
            self.assertEqual(call.args[1]['messages'][-1]['content'],context['current_user_request'])
        legacy=direct.frames(context,shapes.contract(self.schema,context['primary_calendar_query_schema'],
            bool(context.get('last_answer'))))[0]['content']
        self.assertIn(original_line,legacy)

    def test_focus_and_main_share_one_twelve_second_allowance(self):
        main=deepcopy(self.main)
        for row in main['goals'].values():
            row['additional_inputs']=[];row['mode']=direct.FOCUSED_FACT_MODES.get(row['mode'],row['mode'])
        self.p._post=Mock(side_effect=[original.response(self.wire_reply(self.reply())),original.response(main)])
        with patch.object(direct.time,'monotonic',side_effect=[100,107.5,108]):
            self.p.declare_user_goals(self.context,self.schema,12,16384)
        self.assertEqual(self.p._post.call_args_list[0].kwargs['timeout_seconds'],8)
        self.assertEqual(self.p._post.call_args_list[1].kwargs['timeout_seconds'],4.5)
        self.p._post=Mock(return_value=original.response(self.wire_reply(self.reply())))
        with patch.object(direct.time,'monotonic',side_effect=[100,112.1]):
            with self.assertRaises(TimeoutError):self.p.declare_user_goals(self.context,self.schema,12,16384)
        self.p._post.assert_called_once()
        self.p._post=Mock(side_effect=AssertionError('No valid minimum call allowance'))
        with self.assertRaises(TimeoutError):self.p.declare_user_goals(self.context,self.schema,.05,16384)
        self.assertFalse(self.p._post.called)

    def test_work_wire_is_closed_and_decodes_only_the_same_primary_choice(self):
        context={**self.context,'pending_actions':[{'kind':'calendar','calendar_operation':'create',
            'draft_fields_editable':True,'review_delivered':True}]}
        for work,wire in focus.WORK_WIRE.items():
            reply=self.wire_reply(self.reply(work),context)
            self.p._post=Mock(return_value=original.response(reply))
            choice,trace,_=focus.choose(self.p,context,4,16384)
            self.assertEqual(choice['work_repertoire'],work)
            self.assertEqual(trace['primary_work_wire_choice'],wire)
            self.assertEqual(self.p._post.call_count,1)
            self.p._post=Mock(return_value=original.response({**reply,'work_repertoire':work}))
            with self.subTest(work=work),self.assertRaises(ToolError):focus.choose(self.p,context,4,16384)

    def test_read_focus_cannot_invent_calculation_or_governed_work(self):
        for mode in ('calculate_journeys','change','read_facts_and_change'):
            main=deepcopy(self.main);main['goals']['goal_1']=original.slot(mode)
            with self.subTest(mode=mode),self.assertRaises(ToolError):self.declare(main=main)

    def test_main_can_refine_an_advisory_calendar_read_to_one_dated_journey(self):
        context=deepcopy(self.context)
        context['current_user_request']='What should Alex bring to rehearsal on 5 November, and when should we leave?'
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object','properties':{
            'kind':{'type':'string','enum':['date']},'date':{'type':'string'},
            'member_ids':{'type':'array','items':{'type':'string'}}},
            'required':['kind','date','member_ids'],'additionalProperties':False})
        choice=self.reply(source=focus.CALENDAR_SOURCE)
        query={'kind':'date','date':'2026-11-05','member_ids':['alex']}
        timing=original.slot(focus.DATED_JOURNEY_MODE,query=query,
            objective='Check rehearsal preparation and calculate when to leave')
        main={**self.main,'goals':{'goal_1':timing}}
        declaration,trace=self.declare(choice,main,context)
        self.assertEqual(declaration['goals'][0]['work_need'],'new_journey_timing')
        self.assertEqual(trace['primary_reply_work_contract'],choice)
        self.assertEqual(trace['primary_calendar_query_definitions'],[query])
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
        self.assertEqual(trace['primary_governed_choices'],[None])
        self.assertEqual(trace['operations_dispatched'],0)

        read=original.slot(shapes.CALENDAR,query=query,objective='Check rehearsal preparation')
        declaration,_=self.declare(choice,{**main,'goals':{'goal_1':read}},
            {**context,'current_user_request':'What should Alex bring to rehearsal on 5 November?'})
        self.assertEqual(declaration['goals'][0]['work_need'],'none')

        for changed in ({'calendar_query':{'kind':'none'}},{'document_extent':'full_document'},
                {'additional_inputs':['weather_forecast']},{'mode':'calculate_journeys'},
                {'mode':'change_speaker_context'}):
            with self.subTest(changed=changed),self.assertRaises(ToolError):
                self.declare(choice,{**main,'goals':{'goal_1':{**timing,**changed}}},context)
        with self.assertRaises(ToolError):
            self.declare(choice,{**main,'goals':{'goal_1':timing,'goal_2':read}},context)
        for other in (self.reply(source=focus.DEPARTURE_SOURCE),self.reply(source=focus.PROFILE_SOURCE),
                {**choice,'read_answer_scope':focus.SEPARATE_READS}):
            with self.subTest(other=other),self.assertRaises(ToolError):self.declare(other,main,context)

    def test_model_can_ask_one_missing_calendar_target_without_opening_a_read(self):
        context=deepcopy(self.context)
        context['current_user_request']='What should she bring?'
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object','properties':{
            'kind':{'type':'string','enum':['weekday']},'weekday':{'type':'string','enum':['Thursday']},
            'occurrence':{'type':'string','enum':list(direct.FOCUSED_WEEKDAY_OCCURRENCES)},
            'member_ids':{'type':'array','items':{'type':'string','enum':['alex','sam']}}},
            'required':['kind','weekday','occurrence','member_ids'],'additionalProperties':False})
        goal=original.slot(direct.CALENDAR_TARGET_CLARIFICATION_MODE,objective='Ask which appointment she means')
        for source in (focus.CALENDAR_SOURCE,focus.PROFILE_SOURCE):
            with self.subTest(source=source):
                choice=self.reply(source=source)
                main={**self.main,'goals':{'goal_1':goal}}
                declaration,trace=self.declare(choice,main,context)
                self.assertEqual(declaration['goals'][0]['evidence_need'],'conversation')
                self.assertEqual(declaration['goals'][0]['work_need'],'none')
                self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'}])
                self.assertEqual(trace['primary_required_input_families'],[[]])
                self.assertTrue(trace['primary_calendar_target_clarification_selected'])
                self.assertEqual(trace['operations_dispatched'],0)
                with self.assertRaises(ToolError):
                    self.declare(choice,{**main,'goals':{'goal_1':{**goal,'additional_inputs':['live_home_states']}}},context)
        with self.assertRaises(ToolError):
            self.declare(self.reply(source=focus.CALENDAR_SOURCE),{**self.main,'goals':{
                'goal_1':{**goal,'mode':'answer_from_dialogue_or_ask'}}},context)

    def test_model_selected_appointment_departure_requires_a_dated_read_and_calculation(self):
        context=deepcopy(self.context)
        context['current_user_request']='What should Alex bring on Thursday, and when should we leave?'
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object','properties':{
            'kind':{'type':'string','enum':['weekday']},'weekday':{'type':'string','enum':['Thursday']},
            'occurrence':{'type':'string','enum':list(direct.FOCUSED_WEEKDAY_OCCURRENCES)},
            'member_ids':{'type':'array','items':{'type':'string','enum':['alex']}}},
            'required':['kind','weekday','occurrence','member_ids'],'additionalProperties':False})
        choice=self.reply(focus.TIMING,source=focus.CALENDAR_SOURCE)
        query={'kind':'weekday','weekday':'Thursday','occurrence':'upcoming_including_today','member_ids':['alex']}
        timing=original.slot(focus.DATED_JOURNEY_MODE,query=query,
            objective='Check rehearsal preparation and calculate when to leave')
        main={**self.main,'goals':{'goal_1':timing}}
        declaration,trace=self.declare(choice,main,context)
        self.assertEqual(self.wire_reply(choice,context)['request_scope'],focus.APPOINTMENT_DEPARTURE_SCOPE)
        self.assertEqual(declaration['goals'][0]['work_need'],'new_journey_timing')
        self.assertEqual(trace['primary_calendar_query_definitions'],[query])
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
        self.assertEqual(trace['primary_governed_choices'],[None])
        self.assertEqual(trace['operations_dispatched'],0)
        for changed in ({'mode':shapes.CALENDAR},{'calendar_query':{'kind':'none'}}):
            with self.subTest(changed=changed),self.assertRaises(ToolError):
                self.declare(choice,{**main,'goals':{'goal_1':{**timing,**changed}}},context)

    def test_explicit_development_work_declares_its_own_operation_family(self):
        self.assertIn('development_case',focus.WORK_WIRE)
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot('change_answer_issue_or_development_work')
        declaration,trace=self.declare(self.reply(focus.DEVELOPMENT_CASE),main)
        self.assertEqual(declaration['goals'][0]['work_need'],'governed_operation')
        self.assertEqual(trace['primary_governed_choices'],['answer_issue_or_development_work'])
        main['goals']['goal_1']=original.slot('change_manage_retained_detail')
        with self.assertRaises(ToolError):self.declare(self.reply(focus.DEVELOPMENT_CASE),main)

    def test_case_compound_and_packing_are_direct_primary_choices(self):
        shape = focus.schema(self.context)['oneOf']
        scope_names = {branch['properties']['request_scope']['enum'][0] for branch in shape}
        generic_values = {value for branch in shape
                          for value in branch['properties'].get('work_repertoire', {}).get('enum', ())}
        for work in (focus.DEVELOPMENT_CASE, focus.FLEX, focus.REPORT_APPOINTMENT_READY):
            with self.subTest(work=work):
                token = focus.WORK_WIRE[work]
                self.assertIn(token, scope_names)
                self.assertNotIn(token, generic_values)
                self.assertEqual(self.wire_reply(self.reply(work))['request_scope'], token)
        self.assertIn(focus.SOURCE_WIRE[focus.NO_CURRENT_REVIEW], scope_names)
        main = deepcopy(self.main)
        main['goals'] = {
            'goal_1': original.slot('change_answer_issue_or_development_work'),
            'goal_2': original.slot('calculate_journeys'),
        }
        value, trace = self.declare(self.reply(focus.FLEX), main)
        self.assertEqual([goal['work_need'] for goal in value['goals']],
                         ['governed_operation', 'new_journey_timing'])
        self.assertEqual(trace['primary_governed_choices'], ['answer_issue_or_development_work', None])
        self.assertEqual(trace['operations_dispatched'], 0)

    def test_timing_and_governed_repertoires_require_their_own_actual_kind(self):
        for repertoire,mode,work in ((focus.TIMING,'calculate_journeys','new_journey_timing'),
                (focus.CHANGE,'change','governed_operation')):
            main=deepcopy(self.main);main['goals']['goal_1']=original.slot(mode)
            value,_=self.declare(self.reply(repertoire),main)
            self.assertEqual(value['goals'][0]['work_need'],work)
            with self.assertRaises(ToolError):self.declare(self.reply(repertoire),self.main)

    def test_only_a_delivered_single_leg_question_offers_the_dinner_continuation(self):
        choice=self.reply(focus.TIMING,source=focus.PRIOR_MEAL_INPUT)
        plan={'operation':'plan_between_events','plan_handle':'fixture-plan','status':'awaiting_journey_input'}
        waiting={'operation':'update_meal_plan','plan_handle':'fixture-plan',
            'question':'How long is the first drive?','required_fields':[{'leg':'before_dinner'}]}
        context={**self.context,'current_user_request':'It takes two minutes to get home.',
            'last_typed_plan':plan,'awaiting_user_detail':waiting,'last_answer':{'clarification':True}}
        calculation=original.slot('calculate_journeys',objective='Recalculate dinner with the reported drive')
        main={**self.main,'goals':{'goal_1':calculation}}
        declared,trace=self.declare(choice,main,context)
        self.assertEqual(declared['goals'][0]['evidence_need'],'operation_results')
        self.assertEqual(declared['goals'][0]['work_need'],'new_journey_timing')
        self.assertEqual(trace['primary_reply_work_contract'],choice)
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'}])
        self.assertEqual(trace['primary_required_input_families'],[[]])
        self.assertEqual(trace['operations_dispatched'],0)
        self.assertEqual(self.wire_reply(self.reply(focus.TIMING),context)['request_scope'],focus.ORDINARY_SCOPE)
        self.assertEqual(self.wire_reply(self.reply(presentation='shorten'),context)['request_scope'],
            'make_the_previous_reply_shorter')

        for changed in ({'last_typed_plan':None},{'awaiting_user_detail':None},{'last_answer':{'clarification':False}},
                {'awaiting_user_detail':{**waiting,'plan_handle':'different-plan'}},
                {'awaiting_user_detail':{**waiting,'question':''}},
                {'awaiting_user_detail':{**waiting,'required_fields':[{'leg':'before_dinner'},{'leg':'after_dinner'}]}}):
            unavailable={**context,**changed}
            self.assertIsNone(focus.pending_meal_followup(unavailable))
            with self.subTest(changed=changed),self.assertRaises(ToolError):self.declare(choice,main,unavailable)
        for changed in ({'mode':'read_facts_and_calculate_journeys'},{'additional_inputs':['weather_forecast']},
                {'document_extent':'full_document'},{'calendar_query':{'kind':'date','date':'2026-11-05','member_ids':[]}}):
            with self.subTest(changed=changed),self.assertRaises(ToolError):
                self.declare(choice,{**main,'goals':{'goal_1':{**calculation,**changed}}},context)

    def test_conversational_identity_read_and_speaker_update_have_separate_contracts(self):
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot('answer_from_dialogue_or_ask')
        identity=self.reply(source=focus.CONVERSATIONAL_IDENTITY)
        self.assertEqual(self.wire_reply(identity)['request_scope'],focus.ORDINARY_SCOPE)
        value,trace=self.declare(identity,main,{**self.context,'current_user_request':'Who am I?'})
        self.assertEqual(value['goals'][0]['evidence_need'],'conversation')
        self.assertEqual(trace['primary_governed_choices'],[None])
        with self.assertRaises(ToolError):self.declare(identity,self.main)
        introduction=self.reply(focus.UPDATE_CONVERSATIONAL_SPEAKER)
        self.assertEqual(self.wire_reply(introduction)['request_scope'],
            focus.WORK_WIRE[focus.UPDATE_CONVERSATIONAL_SPEAKER])
        main['goals']['goal_1']=original.slot('change_speaker_context')
        value,trace=self.declare(introduction,main,{**self.context,'current_user_request':'This is Alex speaking.'})
        self.assertEqual(value['goals'][0]['work_need'],'governed_operation')
        self.assertEqual(trace['primary_governed_choices'],['speaker_context'])
        self.assertEqual(trace['operations_dispatched'],0)
        main['goals']['goal_1']=original.slot('change_manage_retained_detail')
        with self.assertRaises(ToolError):self.declare(introduction,main)

    def test_standalone_social_choice_has_one_dialogue_goal(self):
        choice=self.reply(source=focus.STANDALONE_SOCIAL)
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot('answer_from_dialogue_or_ask',objective='Return the greeting')
        value,trace=self.declare(choice,main,{**self.context,'current_user_request':'Good morning'})
        self.assertEqual(value['goals'][0]['evidence_need'],'conversation')
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'}])
        self.assertEqual(trace['primary_governed_choices'],[None])
        with self.assertRaises(ToolError):self.declare(choice,self.main)
        main['goals']['goal_2']=original.slot('change_speaker_context')
        with self.assertRaises(ToolError):self.declare(choice,main)

    def test_completed_plan_promotes_edits_without_removing_choices(self):
        previous = {'answer': 'The calculation is complete.', 'clarification': False}
        def scopes(ctx):
            return [branch['properties']['request_scope']['enum'][0] for branch in focus.schema(ctx)['oneOf']]
        ordinary = scopes({'last_answer': previous})
        ready = scopes({'last_answer': previous, 'last_typed_plan': {'status': 'ready'}})
        clarification = scopes({'last_answer': {**previous, 'clarification': True},
                                'last_typed_plan': {'status': 'ready'}})
        shorten = 'make_the_previous_reply_shorter'
        self.assertCountEqual(ordinary, ready)
        self.assertEqual(ordinary, clarification)
        self.assertGreater(ordinary.index(shorten), ordinary.index(focus.ORDINARY_SCOPE))
        self.assertLess(ready.index(shorten), ready.index(focus.ORDINARY_SCOPE))

    def test_delivered_context_offers_specific_followup_choices_without_executing_them(self):
        options=(
            ({'last_answer':{'answer':'Use the calendar app.','calendar_series_scope_selected':True}},
                'acknowledge_or_clarify_the_previous_series_limit','OK',focus.READ,focus.CALENDAR_SERIES_SCOPE,
                'answer_from_dialogue_or_ask',[],None),
            ({'current_development_case_available':True},'read_test_or_inspection_status_for_current_development_case',
                'Did the tests pass?',focus.READ,'development_case_status',shapes.PROFILE,
                ['development_case_status'],None),
            ({'personality_settings_recently_read':True},'change_the_personality_setting_for_future_replies',
                'Use relaxed wording',focus.CHANGE_ASSISTANT_SETTING,focus.AUTO_SOURCE,
                'change_assistant_settings_change',[],'assistant_settings_change'),
            ({'last_answer':{'answer':'Vacation mode is active.','receipt_handles':['fixture-receipt']}},
                focus.SOURCE_WIRE[focus.STANDALONE_SOCIAL],'Good morning',focus.READ,focus.STANDALONE_SOCIAL,
                'answer_from_dialogue_or_ask',[],None),
        )
        for previous,scope,text,work,source,mode,required,family in options:
            with self.subTest(scope=scope):
                context={**self.context,**previous,'current_user_request':text}
                offered=[branch['properties'] for branch in focus.schema(context)['oneOf']]
                self.assertEqual(offered[0]['request_scope']['enum'],[scope])
                self.assertNotIn('work_repertoire',offered[0])
                self.assertTrue(any(focus.ORDINARY_SCOPE in row['request_scope']['enum'] for row in offered))
                absent=[branch['properties'] for branch in focus.schema(self.context)['oneOf']]
                self.assertFalse(any(scope in row['request_scope']['enum'] for row in absent))
                main=deepcopy(self.main)
                main['goals']['goal_1']=original.slot(mode)
                _,trace=self.declare(self.reply(work,source=source),main,context)
                self.assertEqual(trace['primary_required_input_families'],[required])
                self.assertEqual(trace['primary_governed_choices'],[family])
                self.assertEqual(trace['operations_dispatched'],0)

                if source==focus.CALENDAR_SERIES_SCOPE:
                    frames=self.p._post.call_args_list[-1].args[1]['messages']
                    reference=json.loads(frames[1]['content'].split('\n',1)[1])
                    self.assertNotIn('trusted_now',reference)
                    self.assertNotIn('clock_relative_days',reference)
                    self.assertTrue(reference['prior_series_explanation'])

    def test_focused_primary_declares_the_specific_memory_replacement_family(self):
        main=deepcopy(self.main);main['goals']={
            'goal_1':original.slot(shapes.PROFILE,objective='Read the selected retained preference'),
            'goal_2':original.slot('change_replace_selected_detail',after=[1],objective='Replace the selected detail')}
        value,trace=self.declare(self.reply(focus.CHANGE),main)
        self.assertEqual(trace['primary_governed_choices'],[None,'replace_selected_detail'])
        self.assertEqual(value['goals'][1]['work_need'],'governed_operation')
        self.assertEqual(value['goals'][1]['after_outcomes'],[1])
        active=self.p._post.call_args_list[-1].args[1]['messages'][0]['content']
        self.assertNotIn('Use change for an introduction',active)
        self.assertNotIn('is change with calendar_query none',active)
        self.assertNotIn('read_facts_and_change',active)
        self.assertIn('Use change_speaker_context for an introduction',active)
        self.assertIn(INSTRUCTIONS,active)
        legacy=direct.frames(self.context,shapes.contract(self.schema,self.context['primary_calendar_query_schema'],
            bool(self.context.get('last_answer'))))[0]['content']
        self.assertIn('Use change for an introduction',legacy)
        self.assertIn('read_facts_and_change',legacy)

    def test_flexible_repertoire_allows_either_work_without_inserting_the_other(self):
        for mode,work in (('calculate_journeys','new_journey_timing'),('change','governed_operation')):
            main=deepcopy(self.main);main['goals']['goal_1']=original.slot(mode)
            value,_=self.declare(self.reply(focus.FLEX),main)
            self.assertEqual([row['work_need'] for row in value['goals']],[work])
        with self.assertRaises(ToolError):self.declare(self.reply(focus.FLEX),self.main)

    def test_multiple_independent_read_change_pairs_keep_primary_dependencies_and_all_goals(self):
        main=deepcopy(self.main);main['goals']={
            'goal_1':original.slot(shapes.PROFILE,objective='Read the first selected record'),
            'goal_2':original.slot('change',after=[1],objective='Change the first record'),
            'goal_4':original.slot(shapes.PROFILE,objective='Read the independent second record'),
            'goal_6':original.slot('change',after=[4],objective='Change the second record')}
        value,_=self.declare(self.reply(focus.CHANGE),main)
        self.assertEqual(len(value['goals']),4)
        self.assertEqual([row['after_outcomes'] for row in value['goals']],[[],[1],[],[3]])
        self.assertEqual([row['work_need'] for row in value['goals']],['none','governed_operation','none','governed_operation'])

    def test_source_read_before_governed_work_remains_explicit_and_hybrid_is_rejected(self):
        main=deepcopy(self.main);main['goals']['goal_1']=original.slot('read_facts_and_change')
        with self.assertRaises(ToolError):self.declare(self.reply(focus.CHANGE),main)
        main['goals']['goal_1']=original.slot(shapes.PROFILE,extent='full_document',objective='Read the complete selected guide')
        main['goals']['goal_2']=original.slot('change',after=[1],objective='Perform the separate requested change')
        value,_=self.declare(self.reply(focus.CHANGE),main)
        self.assertEqual(value['goals'][0]['document_extent'],'full_document')
        self.assertEqual(value['goals'][1]['after_outcomes'],[1])
        self.assertEqual(value['goals'][1]['evidence_need'],'operation_results')

    def test_one_typed_calendar_change_can_own_its_dated_prerequisite(self):
        context=deepcopy(self.context)
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{'kind':{'type':'string','enum':['date']},'date':{'type':'string'}},
            'required':['kind','date'],'additionalProperties':False})
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot('find_and_review_removal_of_one_calendar_occurrence',
            query={'kind':'date','date':'2026-11-05'},objective='Locate one saved occurrence and review removal')
        value,trace=self.declare(self.reply(focus.CHANGE),main,context)
        self.assertEqual(len(value['goals']),1)
        self.assertEqual(value['goals'][0]['evidence_need'],'new_sources')
        self.assertEqual(value['goals'][0]['work_need'],'governed_operation')
        self.assertEqual(trace['primary_governed_choices'],['remove_one_calendar_occurrence_draft'])
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
        main['goals']['goal_1']['calendar_query']={'kind':'none'}
        with self.assertRaises(ToolError):self.declare(self.reply(focus.CHANGE),main,context)

    def test_visibility_mode_binds_calendar_content_and_sync_to_its_own_goal(self):
        context=deepcopy(self.context)
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{'kind':{'type':'string','enum':['date']},'date':{'type':'string'}},
            'required':['kind','date'],'additionalProperties':False})
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot(shapes.CALENDAR_VISIBILITY,
            query={'kind':'date','date':'2026-11-05'},objective='Check a missing appointment and the searched calendar sync')
        value,trace=self.declare(self.reply(focus.READ),main,context)
        self.assertEqual(value['goals'][0]['work_need'],'none')
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content','dated_calendar_visibility']])
        main['goals']['goal_1']['calendar_query']={'kind':'none'}
        with self.assertRaises(ToolError):self.declare(self.reply(focus.READ),main,context)

    def test_dated_planning_mode_needs_an_actual_selector_and_round_trips_upcoming(self):
        context=deepcopy(self.context)
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{'kind':{'type':'string','enum':['days_ahead']},'days':{'type':'integer'}},
            'required':['kind','days'],'additionalProperties':False})
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot(shapes.CALENDAR,query={'kind':'days_ahead','days':7})
        _,trace=self.declare(self.reply(focus.READ),main,context)
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'days_ahead','days':7}])
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
        main['goals']['goal_1']['calendar_query']={'kind':'none'}
        with self.assertRaises(ToolError):self.declare(self.reply(focus.READ),main,context)

    def test_calendar_admission_asks_about_actual_calendar_effect_even_for_a_reminder_request(self):
        request='Please show a reminder draft for 16:50.'
        self.p._post=Mock(return_value=original.response({'decision':'proposal_mismatch'}))
        result=self.p.admit_assistant_operation(request=request,operation='calendar_change_preview',proposal={'operation':'create'})
        self.assertEqual(result,{'allowed':False,'reason':'proposal_mismatch'})
        payload=self.p._post.call_args.args[1]
        self.assertEqual(json.loads(payload['messages'][-1]['content'])['current_user_request'],request)
        self.assertIn('does not request a calendar appointment',payload['messages'][0]['content'])
        self.assertEqual(payload['options']['num_ctx'],16384)

    def test_focused_admission_accepts_only_one_valid_decision_from_the_expected_model(self):
        for decision in ('requested','not_requested','ambiguous','proposal_mismatch','private_export'):
            with self.subTest(decision=decision):
                self.p._post=Mock(return_value=original.response({'decision':decision}))
                value=self.p.admit_assistant_operation(request='Fictional request',operation='reminder_preview_before_event',proposal={})
                self.assertEqual(value,{'allowed':decision=='requested','reason':decision})
        duplicate=original.response({'decision':'requested'})
        duplicate['message']['content']='{"decision":"ambiguous","decision":"requested"}'
        for response in (duplicate, original.response({'decision':'requested','allowed':True}),
                         original.response({'decision':'requested'},'wrong-model'),
                         {**original.response({'decision':'requested'}),'done':False}):
            with self.subTest(response=response),self.assertRaises((ToolError,ValueError)):
                self.p._post=Mock(return_value=response)
                self.p.admit_assistant_operation(request='Fictional request',operation='reminder_preview_before_event',proposal={})

    def test_saved_personality_admission_uses_the_literal_current_request_frame(self):
        request='Use relaxed wording'
        prior=[{'text':'Show personality','recorded_at':'2026-11-02T12:00:00+01:00'}]
        proposal={'operation':'preview_change','setting':'formality','value':'relaxed'}
        self.p._post=Mock(return_value=original.response({'decision':'requested'}))
        result=self.p.admit_assistant_operation(request=request,operation='assistant_settings',
            proposal=proposal,recent_user_statements=prior,operation_description='Broad settings catalogue')
        self.assertTrue(result['allowed'])
        messages=self.p._post.call_args.args[1]['messages']
        self.assertEqual(messages[-1],{'role':'user','content':request})
        evidence=json.loads(messages[-2]['content'])
        self.assertEqual(evidence['recent_user_statements'],prior)
        self.assertEqual(evidence['proposed_arguments'],proposal)
        self.assertNotIn('operation_contract',evidence)
        self.assertIn('one reply',messages[0]['content'])
        self.assertIn('hypothetical question',messages[0]['content'])

    def test_candidate_case_admission_checks_scope_without_personality_framing(self):
        request='What happens if I ask you to investigate a wrong answer?'
        self.p._post=Mock(return_value=original.response({'decision':'not_requested'}))
        result=self.p.admit_assistant_operation(request=request,operation='issue_or_development',
            proposal={'operation':'candidate_request','scope':'conversation','source_quote':request})
        self.assertEqual(result,{'allowed':False,'reason':'not_requested'})
        system,user=self.p._post.call_args.args[1]['messages']
        self.assertIn('supervised investigation',system['content'])
        self.assertEqual(json.loads(user['content'])['current_user_request'],request)

    def test_competing_calendar_occurrences_need_a_distinguishing_current_quote(self):
        short={'title':'Gruppe 1','source_name':'Household'}
        long={'title':'Trening gruppe 1','source_name':'Household'}
        for target,alternative,request,quote,allowed in (
            (short,long,'Delete the duplicate gymnastics appointment.','',False),
            (short,long,'Delete the duplicate gymnastics appointment.','Gruppe 1',False),
            (short,long,'Remove Trening gruppe 1.','gruppe 1',False),
            (long,short,'Remove Trening gruppe 1. Keep Gruppe 1.','Trening gruppe 1',True),
            (short,long,'Remove Gruppe 1. Keep Trening gruppe 1.','Gruppe 1',True),
            (short,short,'Remove Gruppe 1.','Gruppe 1',False),
            (short,{**short,'source_name':'Work'},'Remove the one on Household.','Household',True),
        ):
            with self.subTest(request=request,quote=quote):
                raw={'decision':'requested',**({'target_selection_quote':quote} if quote else {})}
                self.p._post=Mock(return_value=original.response(raw))
                result=self.p.admit_assistant_operation(request=request,operation='calendar_change_preview',
                    proposal={'operation':'delete','event_target':target,'other_occurrences_at_same_time':[alternative]})
                self.assertEqual(result,{'allowed':allowed,'reason':'requested' if allowed else 'ambiguous'})

    def test_replacement_admission_compares_the_exact_old_detail_with_the_user_statement(self):
        request='Remember that Rowan prefers a window seat on the bus.'
        previous={'quote':'Rowan prefers driving to the airport.','subjects':['rowan'],'kind':'preference'}
        self.p._post=Mock(return_value=original.response({'decision':'proposal_mismatch'}))
        result=self.p.admit_assistant_operation(request=request,operation='correct_detail',
            proposal={'memory_target':previous,'source_quote':request})
        self.assertEqual(result,{'allowed':False,'reason':'proposal_mismatch'})
        payload=self.p._post.call_args.args[1]
        self.assertEqual(json.loads(payload['messages'][-1]['content'])['proposed_arguments']['memory_target'],previous)
        self.assertIn('specific preference',payload['messages'][0]['content'])

    def test_replacement_admission_needs_the_users_quoted_new_value(self):
        request='Rowan now prefers public transport to the airport instead of driving.'
        previous={'quote':'Rowan prefers driving to the airport.','subjects':['rowan'],'kind':'preference'}
        for quote,source,allowed in (
                (None,request,False),
                ('a taxi',request,False),
                ('public transport','Rowan now prefers',False),
                ('public transport',request,True)):
            with self.subTest(quote=quote,source=source):
                raw={'decision':'requested'}
                if quote is not None:raw['replacement_value_quote']=quote
                self.p._post=Mock(return_value=original.response(raw))
                result=self.p.admit_assistant_operation(request=request,operation='correct_detail',
                    proposal={'memory_target':previous,'source_quote':source})
                self.assertEqual(result,{'allowed':allowed,'reason':'requested' if allowed else 'ambiguous'})
        forget='Forget that airport preference.'
        self.p._post=Mock(return_value=original.response({'decision':'requested'}))
        result=self.p.admit_assistant_operation(request=forget,operation='correct_detail',
            proposal={'memory_target':previous,'source_quote':forget})
        self.assertEqual(result,{'allowed':False,'reason':'ambiguous'})

    def test_completion_vocabulary_distinguishes_summary_from_saved_detail_deletion(self):
        self.p._post=Mock(return_value=original.response({'claims':[
            {'effect':'conversation_summary_forgotten','clause_id':'0','actor':'assistant','actor_span':[0,0]},
            {'effect':'memory_forgotten','clause_id':'1','actor':'assistant','actor_span':[0,0]},
        ]}))
        claims=self.p.extract_completion_claims('I cleared the summary of this chat. I deleted the saved preference.')
        self.assertEqual([claim['effect'] for claim in claims],
            ['conversation_summary_forgotten','memory_forgotten'])
        instructions=self.p._post.call_args.args[1]['messages'][0]['content']
        self.assertIn('I cleared the summary of this chat asserts conversation_summary_forgotten',instructions)
        self.assertIn('deleted one or more retained details',instructions)

    def test_completion_vocabulary_distinguishes_calendar_observation_from_change(self):
        self.p._post=Mock(return_value=original.response({'claims':[
            {'effect':'calendar_change','clause_id':'0','actor':'assistant','actor_span':[0,0]},
        ]}))
        claims=self.p.extract_completion_claims(
            'I deleted the rehearsal. The checked schedule has no listing for Friday’s rehearsal.')
        self.assertEqual([claim['effect'] for claim in claims],['calendar_change'])
        instructions=self.p._post.call_args.args[1]['messages'][0]['content']
        self.assertIn('“The checked schedule has no listing for Friday’s rehearsal” reports an observation',instructions)
        self.assertIn('Comparing two reads also describes their listings.',instructions)
        self.assertIn('Extract any separate assertion of a completed operation.',instructions)

    def test_relative_reminder_and_user_supplied_clock_have_distinct_modes(self):
        from jarvis.assistant_governed_operations import ABSOLUTE_REMINDER,RELATIVE_REMINDER
        context=deepcopy(self.context)
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{'kind':{'type':'string','enum':['date']},'date':{'type':'string'}},
            'required':['kind','date'],'additionalProperties':False})
        main=deepcopy(self.main)
        date={'kind':'date','date':'2026-11-05'}
        for mode,query in ((ABSOLUTE_REMINDER,{'kind':'none'}),(RELATIVE_REMINDER,date)):
            with self.subTest(mode=mode):
                main['goals']['goal_1']=original.slot(mode,query=query)
                _,trace=self.declare(self.reply(focus.CHANGE),main,context)
                self.assertEqual(trace['primary_governed_choices'],['reminder_draft'])
                self.assertEqual(trace['primary_calendar_query_definitions'],[query])
                main['goals']['goal_1']['calendar_query']=date if query['kind']=='none' else {'kind':'none'}
                with self.assertRaises(ToolError):self.declare(self.reply(focus.CHANGE),main,context)

    def test_exact_focus_retains_the_models_chosen_governed_work(self):
        from jarvis.assistant_governed_operations import ABSOLUTE_REMINDER,RELATIVE_REMINDER,REMOVE_ONE_OCCURRENCE
        context=deepcopy(self.context)
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{'kind':{'type':'string','enum':['date']},'date':{'type':'string'}},
            'required':['kind','date'],'additionalProperties':False})
        context['pending_actions']=[{'kind':'calendar','calendar_operation':'update','draft_fields_editable':True}]
        supplied=self.wire_reply(self.reply(focus.MANAGE_RETAINED_DETAIL),context)
        self.assertEqual(supplied['request_scope'],focus.WORK_WIRE[focus.MANAGE_RETAINED_DETAIL])
        for work in (focus.REPLACE_RETAINED_DETAIL,focus.FORGET_RETAINED_DETAIL,focus.FORGET_CURRENT_SUMMARY):
            self.assertEqual(self.wire_reply(self.reply(work),context)['request_scope'],focus.WORK_WIRE[work])
        branches=[branch['properties'] for branch in focus.schema(context)['oneOf']]
        for work in (focus.REMINDER_BEFORE_EVENT,focus.REMINDER_AT_CLOCK,focus.CREATE_CALENDAR_DRAFT,
                focus.REMOVE_CALENDAR_OCCURRENCE,focus.CHANGE_SCOPED_LEARNING,focus.CHANGE_STEWARDSHIP):
            with self.subTest(focused_operation=work):
                scope=focus.WORK_WIRE[work]
                self.assertEqual(self.wire_reply(self.reply(work),context)['request_scope'],scope)
                self.assertFalse(any(scope in fields.get('work_repertoire',{}).get('enum',[]) for fields in branches))
        recall=self.wire_reply(self.reply(source=focus.RETAINED_SOURCE),context)
        self.assertEqual(recall['request_scope'],focus.SOURCE_WIRE[focus.RETAINED_SOURCE])
        main=deepcopy(self.main)
        date={'kind':'date','date':'2026-11-05'}
        for work,wire,query,kind in (
                (focus.REMINDER_BEFORE_EVENT,RELATIVE_REMINDER,date,'reminder_draft'),
                (focus.REMINDER_AT_CLOCK,ABSOLUTE_REMINDER,{'kind':'none'},'reminder_draft'),
                (focus.MANAGE_RETAINED_DETAIL,'change_manage_retained_detail',{'kind':'none'},'manage_retained_detail'),
                (focus.REPLACE_RETAINED_DETAIL,'change_replace_selected_detail',{'kind':'none'},'replace_selected_detail'),
                (focus.FORGET_RETAINED_DETAIL,'change_forget_selected_detail',{'kind':'none'},'forget_selected_detail'),
                (focus.FORGET_CURRENT_SUMMARY,'change_forget_current_conversation_summary',{'kind':'none'},focus.FORGET_CURRENT_SUMMARY),
                (focus.CHANGE_SCOPED_LEARNING,'change_assistant_settings_change',{'kind':'none'},'assistant_settings_change'),
                (focus.CHANGE_STEWARDSHIP,'change_stewardship_change',{'kind':'none'},'stewardship_change'),
                (focus.CREATE_CALENDAR_DRAFT,'change_create_calendar_draft',{'kind':'none'},'create_calendar_draft'),
                (focus.REVISE_CALENDAR_DRAFT,'change_revise_unsaved_calendar_draft',{'kind':'none'},'revise_unsaved_calendar_draft'),
                (focus.REMOVE_CALENDAR_OCCURRENCE,REMOVE_ONE_OCCURRENCE,date,'remove_one_calendar_occurrence_draft')):
            with self.subTest(work=work):
                main['goals']['goal_1']=original.slot(wire,query=query)
                _,trace=self.declare(self.reply(work),main,context)
                self.assertEqual(trace['primary_governed_choices'],[kind])
                self.assertEqual(trace['primary_calendar_query_definitions'],[query])
                self.assertEqual(trace['direct_wire_modes'],[wire])
                self.assertEqual(trace['operations_dispatched'],0)
                main['goals']['goal_1']=original.slot('change_home_command')
                with self.assertRaises(ToolError):self.declare(self.reply(work),main,context)

    def test_confirmation_is_a_distinct_choice_only_for_a_delivered_review(self):
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot('change_confirm_reviewed_proposal')
        context={**self.context,'current_user_request':'Yes',
            'pending_actions':[{'review_delivered':False}]}
        with self.assertRaises(ToolError):
            self.declare(self.reply(focus.CONFIRM_REVIEWED_PROPOSAL),main,context)
        dialogue=deepcopy(self.main)
        dialogue['goals']['goal_1']=original.slot('answer_from_dialogue_or_ask',
            objective='Clarify which change the go-ahead refers to')
        unavailable=self.reply(source=focus.NO_CURRENT_REVIEW)
        for pending in ([],[{'review_delivered':False}]):
            with self.subTest(pending=pending):
                blank={**context,'pending_actions':pending}
                self.assertEqual(self.wire_reply(unavailable,blank)['request_scope'],
                    focus.SOURCE_WIRE[focus.NO_CURRENT_REVIEW])
                value,trace=self.declare(unavailable,dialogue,blank)
                self.assertEqual(value['goals'][0]['evidence_need'],'conversation')
                self.assertEqual(value['goals'][0]['work_need'],'none')
                self.assertEqual(trace['primary_governed_choices'],[None])
                self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'}])
        context['pending_actions'][0]['review_delivered']=True
        with self.assertRaises(ToolError):
            self.declare(unavailable,dialogue,context)
        choice=self.reply(focus.CONFIRM_REVIEWED_PROPOSAL)
        wire=self.wire_reply(choice,context)
        self.assertEqual(wire['request_scope'],focus.WORK_WIRE[focus.CONFIRM_REVIEWED_PROPOSAL])
        self.assertNotIn('work_repertoire',wire)
        _,trace=self.declare(choice,main,context)
        self.assertEqual(trace['primary_governed_choices'],['confirm_reviewed_proposal'])
        self.assertEqual(trace['operations_dispatched'],0)
        main['goals']['goal_1']=original.slot('change_create_calendar_draft')
        with self.assertRaises(ToolError):
            self.declare(self.reply(focus.CONFIRM_REVIEWED_PROPOSAL),main,context)

    def test_revision_choice_needs_a_current_editable_calendar_draft(self):
        choice=focus.WORK_WIRE[focus.REVISE_CALENDAR_DRAFT]
        confirm=focus.WORK_WIRE[focus.CONFIRM_REVIEWED_PROPOSAL]
        editable={'kind':'calendar','calendar_operation':'update','draft_fields_editable':True}
        for pending,available in (([],False),([editable],True),([{**editable,'review_delivered':True}],True),
                ([{**editable,'calendar_operation':'delete','draft_fields_editable':False}],False),
                ([{**editable,'kind':'reminder'}],False)):
            with self.subTest(pending=pending):
                context={**self.context,'pending_actions':pending}
                branches=[branch['properties'] for branch in focus.schema(context)['oneOf']]
                scopes=[fields['request_scope']['enum'][0] for fields in branches]
                self.assertEqual(choice in scopes,available)
                self.assertEqual(confirm in scopes,any(row.get('review_delivered') for row in pending))
                self.assertFalse(any(choice in fields.get('work_repertoire',{}).get('enum',[]) for fields in branches))

    def test_primary_source_choice_keeps_a_dated_topic_and_its_chosen_forecast_together(self):
        context=deepcopy(self.context)
        prior={'members':['mia'],'start':'2026-11-09','end':'2026-11-10',
            'events':[{'handle':'event_selected_monday','title':'Rehearsal'}]}
        context['prior_tasks']=[prior]
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{'kind':{'type':'string','enum':['events']},'event_handles':{'type':'array',
                'items':{'type':'string','enum':['event_selected_monday']}}},
            'required':['kind','event_handles'],'additionalProperties':False})
        query={'kind':'events','event_handles':['event_selected_monday']}
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot(shapes.CALENDAR,query=query)
        _,trace=self.declare(self.reply(source=focus.CALENDAR_WEATHER),main,context)
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content','weather_forecast']])
        self.assertEqual(trace['primary_calendar_query_definitions'],[query])
        self.assertIn('event_selected_monday',self.p._post.call_args_list[0].args[1]['messages'][1]['content'])
        main['goals']['goal_1']=original.slot(shapes.PROFILE)
        with self.assertRaises(ToolError):self.declare(self.reply(source=focus.CALENDAR_WEATHER),main,context)

    def test_departure_and_booked_flight_choices_keep_distinct_source_requirements(self):
        context=deepcopy(self.context)
        context['current_user_request']='And Sunday?'
        previous_reply='Check the open contact before you go on Tuesday.'
        context['conversation']=[
            {'role':'user','content':'What should we sort out before leaving tomorrow?'},
            {'role':'assistant','content':previous_reply},
        ]
        context['last_answer']={'answer':previous_reply,'departure_readiness_selected':True}
        context['previous_selected_reads']=[
            {'tool':'calendar_lookup','calendar_window':{'last_included_date':'2026-11-03'}},
            {'tool':'weather_read'},{'tool':'home_read'},
        ]
        query={'kind':'weekday','weekday':'Sunday','occurrence':'upcoming_including_today'}
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{key:{'type':'string','enum':['Sunday','Saturday'] if key=='weekday' else [value]}
                for key,value in query.items()},
            'required':list(query),'additionalProperties':False})
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{'kind':{'type':'string','enum':['period']},
                'period':{'type':'string','enum':['today','tomorrow','this_weekend','this_week']}},
            'required':['kind','period'],'additionalProperties':False})
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot(direct.DEPARTURE_CHECK_MODE,query=query)
        choice=self.reply(source=focus.DEPARTURE_SOURCE)
        _,trace=self.declare(choice,main,context)
        required=['dated_calendar_content','weather_forecast','live_home_states']
        self.assertEqual(trace['primary_calendar_query_definitions'],[query])
        self.assertEqual(trace['primary_required_input_families'],[required])
        self.assertTrue(trace['primary_departure_check_selected'])
        self.assertEqual(trace['operations_dispatched'],0)
        self.assertEqual(trace['focus_proof_credit'],0)
        frames=self.p._post.call_args_list[0].args[1]['messages']
        reference=json.loads(frames[1]['content'].split('\n',1)[1])
        early=self.wire_reply(choice,context)
        self.assertEqual(early['request_scope'],focus.ORDINARY_SCOPE)
        self.assertEqual(early['source_requirement'],focus.SOURCE_WIRE[focus.DEPARTURE_SOURCE])
        self.assertEqual(early['read_answer_scope'],focus.SINGLE_READ)
        self.assertEqual(reference['previous_read_topic'],focus.SOURCE_WIRE[focus.DEPARTURE_SOURCE])
        self.assertNotIn('answer',reference['last_answer'])
        self.assertEqual(frames[3]['content'],previous_reply)
        main_reference=self.p._post.call_args_list[1].args[1]['messages'][1]['content']
        self.assertEqual(json.loads(main_reference.split('\n',1)[1])['current_written_weekdays'],
            [{'text':'Sunday','weekday':'Sunday'}])
        continued={**choice,'read_answer_scope':focus.CONTINUE_DEPARTURE}
        _,continuation_trace=self.declare(continued,main,context)
        self.assertEqual(continuation_trace['primary_reply_work_contract'],continued)
        self.assertEqual(continuation_trace['primary_required_input_families'],[required])
        self.assertTrue(continuation_trace['primary_departure_check_selected'])
        calendar_only={**main,'goals':{'goal_1':original.slot(shapes.CALENDAR,query=query)}}
        with self.assertRaises(ToolError):self.declare(continued,calendar_only,context)
        with self.assertRaises(ToolError):self.declare(continued,main,{**context,'last_answer':None})
        unrelated=deepcopy(main)
        unrelated['goals']['goal_1']['additional_inputs']=['full_league_standings']
        with self.assertRaises(ToolError):self.declare(choice,unrelated,context)
        alternate=deepcopy(main)
        alternate['goals']['goal_1']['calendar_query']={'kind':'period','period':'this_weekend'}
        with self.assertRaises(ToolError):self.declare(choice,alternate,context)
        alternate['goals']['goal_1']['calendar_query']['period']='tomorrow'
        with self.assertRaises(ToolError):self.declare(choice,alternate,context)
        mixed_context={**context,'current_user_request':'What about Sunday or tomorrow?'}
        _,trace=self.declare(choice,alternate,mixed_context)
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'period','period':'tomorrow'}])
        alternate['goals']['goal_1']['calendar_query']={**query,'weekday':'Saturday'}
        with self.assertRaises(ToolError):self.declare(choice,alternate,context)

        calendar_choice=self.reply(source=focus.CALENDAR_SOURCE)
        _,corrected_trace=self.declare(calendar_choice,main,context)
        self.assertEqual(corrected_trace['primary_reply_work_contract'],calendar_choice)
        self.assertTrue(corrected_trace['primary_departure_check_selected'])
        self.assertEqual(corrected_trace['primary_required_input_families'],[required])
        with self.assertRaises(ToolError):
            self.declare(calendar_choice,main,{**context,'last_answer':None})

        weekly_query={'kind':'period','period':'this_week'}
        weekly={**main,'goals':{'goal_1':original.slot(shapes.CALENDAR,query=weekly_query)}}
        _,weekly_trace=self.declare(choice,weekly,{**context,'current_user_request':'What should we prepare for this week?'})
        self.assertFalse(weekly_trace['primary_departure_check_selected'])
        self.assertEqual(weekly_trace['primary_calendar_query_definitions'],[weekly_query])
        self.assertEqual(weekly_trace['primary_required_input_families'],[['dated_calendar_content']])

        flight_context={**context,'current_user_request':'What should we prepare for our booked flight?'}
        flight_choice=self.reply(source=focus.BOOKED_TRAVEL_SOURCE)
        flight_main={**main,'goals':{'goal_1':original.slot(shapes.BOOKED_TRAVEL)}}
        _,flight_trace=self.declare(flight_choice,flight_main,flight_context)
        flight_wire=focus.SOURCE_WIRE[focus.BOOKED_TRAVEL_SOURCE]
        early=self.wire_reply(flight_choice,flight_context)
        self.assertEqual(early['request_scope'],focus.ORDINARY_SCOPE)
        self.assertEqual(early['source_requirement'],flight_wire)
        scopes={scope for branch in focus.schema(flight_context)['oneOf']
            for scope in branch['properties']['request_scope']['enum']}
        self.assertNotIn(flight_wire,scopes)
        self.assertNotIn(focus.SOURCE_WIRE[focus.DEPARTURE_SOURCE],scopes)
        self.assertEqual(flight_trace['primary_required_input_families'],[['booked_travel']])
        self.assertEqual(flight_trace['operations_dispatched'],0)
        self.assertEqual(flight_trace['focus_proof_credit'],0)
        football_goal={**original.slot(shapes.PROFILE),'additional_inputs':['full_league_standings']}
        football_context={**context,'current_user_request':'Show me the full Premier League table.'}
        _,football_trace=self.declare(flight_choice,{**main,'goals':{'goal_1':football_goal}},football_context)
        self.assertEqual(football_trace['primary_required_input_families'],[['full_league_standings']])
        flight_main['goals']['goal_1']['calendar_query']=query
        with self.assertRaises(ToolError):self.declare(flight_choice,flight_main,flight_context)

        departure=original.slot(shapes.CALENDAR,query=query)
        departure['additional_inputs']=['weather_forecast']
        main['goals']={'goal_1':original.slot(shapes.PROFILE,extent='full_document'),'goal_2':departure}
        separate={**choice,'read_answer_scope':focus.SEPARATE_READS}
        with self.assertRaisesRegex(ToolError,'Keep the calendar, forecast and current contacts together'):
            self.declare(separate,main,context)
        departure['additional_inputs'].append('live_home_states')
        _,trace=self.declare(separate,main,context)
        self.assertEqual(trace['primary_required_input_families'],[[],required])
        standings=original.slot(shapes.PROFILE)
        standings['additional_inputs']=['full_league_standings']
        main['goals']['goal_1']=standings
        _,trace=self.declare(separate,main,context)
        self.assertEqual(trace['primary_required_input_families'],[['full_league_standings'],required])

    def test_deferred_source_choice_can_select_booked_travel_without_calendar_credit(self):
        context={**deepcopy(self.context),'current_user_request':'What should we do before our next flight?'}
        for separate in (False,True):
            with self.subTest(separate=separate):
                choice=self.reply(source=focus.AUTO_SOURCE)
                if separate:choice['read_answer_scope']=focus.SEPARATE_READS
                main={**deepcopy(self.main),'goals':{'goal_1':original.slot(shapes.BOOKED_TRAVEL)}}
                if separate:main['goals']['goal_2']=original.slot(shapes.PROFILE)
                _,trace=self.declare(choice,main,context)
                self.assertEqual(trace['primary_required_input_families'][0],['booked_travel'])
                self.assertEqual(trace['primary_calendar_query_definitions'][0],{'kind':'none'})
                self.assertEqual(trace['focus_proof_credit'],0)
                self.assertEqual(trace['operations_dispatched'],0)
                wrong=deepcopy(main)
                wrong['goals']['goal_1']['calendar_query']={'kind':'period','period':'tomorrow'}
                with self.assertRaises(ToolError):self.declare(choice,wrong,context)

    def test_ordinary_departure_read_can_refine_to_explicit_booked_travel(self):
        context = {**deepcopy(self.context), 'current_user_request': 'What should we prepare for our booked flight?'}
        period = {'type':'object','properties':{
            'kind':{'type':'string','enum':['period']},'period':{'type':'string','enum':['tomorrow']}},
            'required':['kind','period'],'additionalProperties':False}
        context['primary_calendar_query_schema']['oneOf'].append(period)
        choice = self.reply(source=focus.DEPARTURE_SOURCE)
        flight = {**self.main,'goals':{'goal_1':original.slot(shapes.BOOKED_TRAVEL)}}
        _, trace = self.declare(choice,flight,context)
        self.assertEqual(trace['primary_reply_work_contract'],choice)
        self.assertEqual(trace['direct_wire_modes'],[shapes.BOOKED_TRAVEL])
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'}])
        self.assertEqual(trace['primary_required_input_families'],[['booked_travel']])
        self.assertFalse(trace['primary_departure_check_selected'])
        self.assertEqual(trace['focus_proof_credit'],0)
        self.assertEqual(trace['operations_dispatched'],0)

        without_choice = {**flight,'goals':{'goal_1':original.slot(shapes.PROFILE)}}
        with self.assertRaises(ToolError):
            self.declare(choice,without_choice,context)
        wrong_query = {'kind':'period','period':'tomorrow'}
        with self.assertRaises(ToolError):
            self.declare(choice,{**flight,'goals':{
                'goal_1':original.slot(shapes.BOOKED_TRAVEL,query=wrong_query)}},context)

        continued = {**choice,'read_answer_scope':focus.CONTINUE_DEPARTURE}
        house_context = {**context,'last_answer':{'departure_readiness_selected':True}}
        with self.assertRaises(ToolError):
            self.declare(continued,flight,house_context)
        independent = {**choice,'read_answer_scope':focus.SEPARATE_READS}
        with self.assertRaises(ToolError):
            self.declare(independent,{**flight,'goals':{**flight['goals'],
                'goal_2':original.slot(shapes.CALENDAR,query=wrong_query)}},context)

    def test_latest_written_date_choices_preserve_the_primary_selection(self):
        context=deepcopy(self.context)
        context['trusted_now']='2026-11-02T12:00:00+01:00'
        context['current_user_request']='Jeg mener 2. november eller 2027-11-09. Hva skal hun ta med?'
        context['last_answer']={'answer':'Rehearsal is on 9 November.'}
        previous={'start':'2026-11-09T00:00:00+01:00','end_exclusive':'2026-11-10T00:00:00+01:00',
            'member_ids':['mia']}
        context['previous_selected_reads']=[{'tool':'calendar_search','calendar_window':previous}]
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{'kind':{'type':'string','enum':['date']},
                'date':{'type':'string','pattern':r'^\d{4}-\d{2}-\d{2}$'},
                'member_ids':{'type':'array','items':{'type':'string'}}},
            'required':['kind','date','member_ids'],'additionalProperties':False})
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{'kind':{'type':'string','enum':['window']},
                'start':{'type':'string'},'end':{'type':'string'},
                'member_ids':{'type':'array','items':{'type':'string'}}},
            'required':['kind','start','end','member_ids'],'additionalProperties':False})
        _,trace=self.declare(context=context)
        preliminary=self.p._post.call_args_list[0].args[1]['messages']
        focus_reference=json.loads(preliminary[1]['content'].split('\n',1)[1])
        self.assertEqual(focus_reference['previous_selected_reads'][0]['calendar_window'],previous)
        self.assertEqual(focus_reference['current_written_dates'],[
            {'text':'2. november','month':11,'day':2},{'text':'2027-11-09','month':11,'day':9,'year':2027}])
        self.assertEqual(preliminary[-1]['content'],context['current_user_request'])
        frames=self.p._post.call_args_list[1].args[1]['messages']
        reference=json.loads(frames[1]['content'].split('\n',1)[1])
        self.assertEqual(reference['current_written_dates'],{
            'date_1':{'text':'2. november','month':11,'day':2},
            'date_2':{'text':'2027-11-09','month':11,'day':9,'year':2027}})
        self.assertEqual(reference['clock_relative_days']['tomorrow'],'2026-11-03')
        self.assertEqual(frames[-1]['content'],context['current_user_request'])
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'}])
        self.assertEqual(trace['operations_dispatched'],0)

        choice=self.reply(language='nb-NO',source=focus.CALENDAR_SOURCE)
        main=deepcopy(self.main)
        main['reply_language']='nb-NO'
        goal=original.slot(shapes.CALENDAR,objective='Find the requested appointment preparation')
        main['goals']['goal_1']=goal
        for query,expected in (
            ({'kind':'written_date','date_reference':'date_1','year':2026},'2026-11-02'),
            ({'kind':'written_date','date_reference':'date_2'},'2027-11-09'),
            ({'kind':'date','date':'2026-11-03'},'2026-11-03'),
        ):
            with self.subTest(query=query):
                goal['calendar_query']={**query,'member_ids':['mia']}
                _,trace=self.declare(choice,main,context)
                self.assertEqual(trace['primary_calendar_query_definitions'],[
                    {'kind':'date','date':expected,'member_ids':['mia']}])
                self.assertEqual(trace['operations_dispatched'],0)
        for query in (
            {'date_reference':'date_3','year':2026},
            {'date_reference':'date_1'},
            {'date_reference':'date_2','year':2026},
        ):
            with self.subTest(invalid=query),self.assertRaises(ToolError):
                goal['calendar_query']={'kind':'written_date','member_ids':['mia'],**query}
                self.declare(choice,main,context)

    def test_retained_appointment_reference_declares_its_exact_window_for_a_fresh_read(self):
        context=deepcopy(self.context)
        context['current_user_request']='When should we leave for the rehearsal we discussed?'
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{'kind':{'type':'string','enum':['window']},
                'start':{'type':'string'},'end':{'type':'string'},
                'member_ids':{'type':'array','items':{'type':'string'}}},
            'required':['kind','start','end','member_ids'],'additionalProperties':False})
        start,end='2026-11-09T00:00:00+01:00','2026-11-10T00:00:00+01:00'
        context['prior_tasks']=[
            {'task_handle':'restored_task','members':['mia'],'start':start,'end':end,
                'references_only':True,'events':[{'title':'Rehearsal'}]},
            {'task_handle':'live_task','members':['mia'],'start':start,'end':end,
                'events':[{'title':'Another rehearsal','handle':'live_event'}]},
        ]
        goal=original.slot('read_facts_and_calculate_journeys',
            objective='Check the rehearsal and calculate when to leave.',
            query={'kind':'reopen_previous_appointment_window','task_handle':'restored_task'})
        main={**self.main,'goals':{'goal_1':goal}}
        choice=self.reply(focus.TIMING)
        value,trace=self.declare(choice,main,context)
        self.assertEqual(value['goals'][0]['work_need'],'new_journey_timing')
        self.assertEqual(trace['primary_calendar_query_definitions'],[
            {'kind':'window','member_ids':['mia'],'start':start,'end':end}])
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
        self.assertEqual(trace['operations_dispatched'],0)
        early={'request_scope':'calculate_when_to_leave_for_the_previously_discussed_appointment',
            'requested_presentation':'none','reply_language':focus.QUESTION_LANGUAGE['en-GB']}
        timing_goal={**goal,'mode':direct.TRAVEL_MODES['read_facts_and_calculate_journeys'],'additional_inputs':[]}
        timing={**main,'goals':{'goal_1':timing_goal}}
        self.p._post=Mock(side_effect=[original.response(early),original.response(timing)])
        value,trace=self.p.declare_user_goals(context,self.schema,12,16384)
        self.assertEqual(value['goals'][0]['work_need'],'new_journey_timing')
        self.assertEqual(trace['primary_calendar_query_definitions'],[
            {'kind':'window','member_ids':['mia'],'start':start,'end':end}])
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
        for invalid in ({**timing_goal,'mode':direct.TRAVEL_MODES['calculate_journeys']},
                {**timing_goal,'calendar_query':{'kind':'window','member_ids':['mia'],'start':start,'end':end}}):
            wire={**main,'goals':{'goal_1':invalid}}
            self.p._post=Mock(side_effect=[original.response(early),original.response(wire)])
            with self.assertRaises(ToolError):self.p.declare_user_goals(context,self.schema,12,16384)
        for handle in ('live_task','different_chat'):
            with self.subTest(handle=handle),self.assertRaises(ToolError):
                goal['calendar_query']['task_handle']=handle
                self.declare(choice,main,context)

    def test_recalled_appointment_topic_uses_only_same_chat_context(self):
        context={**self.context,'current_user_request':'What were we preparing for?',
            'conversation':[],'prior_tasks':[{'task_handle':'restored_task','members':['mia'],
                'start':'2026-11-09T00:00:00+01:00','end':'2026-11-10T00:00:00+01:00',
                'references_only':True,'events':[{'title':'Rehearsal'}]}]}
        early={'request_scope':'recall_what_we_were_preparing_for_in_this_chat',
            'requested_presentation':'none','reply_language':focus.QUESTION_LANGUAGE['en-GB']}
        goal=original.slot('answer_from_dialogue_or_ask',objective='Recall the previously discussed rehearsal.')
        main={**self.main,'goals':{'goal_1':{**goal,'additional_inputs':[]}}}
        self.p._post=Mock(side_effect=[original.response(early),original.response(main)])
        value,trace=self.p.declare_user_goals(context,self.schema,12,16384)
        self.assertEqual(value['goals'][0]['evidence_need'],'conversation')
        self.assertEqual(value['goals'][0]['work_need'],'none')
        self.assertEqual(trace['primary_required_input_families'],[[]])
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'}])
        self.assertEqual(trace['operations_dispatched'],0)
        context['prior_tasks']=[]
        self.p._post=Mock(return_value=original.response(early))
        with self.assertRaises(ToolError):
            self.p.declare_user_goals(context,self.schema,12,16384)
        self.p._post.assert_called_once()

    def test_dated_appointment_read_projects_the_existing_calendars_choice(self):
        context = deepcopy(self.context)
        context['current_user_request'] = 'What should I bring to the appointment tomorrow?'
        scope = focus.DATED_APPOINTMENT_READ_SCOPE
        source = focus.CALENDAR_SOURCE
        token = focus.SOURCE_WIRE[source]
        shape = focus.schema(context)
        direct_scope, = (branch['properties'] for branch in shape['oneOf']
                         if branch['properties']['request_scope']['enum'] == [scope])
        self.assertEqual(set(direct_scope), {'request_scope','requested_presentation','reply_language'})
        modes = {branch['properties']['read_answer_scope']['enum'][0]:
                 branch['properties']['source_requirement']['enum'] for branch in shape['oneOf']
                 if 'read_answer_scope' in branch['properties']}
        self.assertNotIn(token, modes[focus.SINGLE_READ])
        self.assertIn(token, modes[focus.SEPARATE_READS])
        choice = self.reply(source=source)
        self.assertEqual(self.wire_reply(choice,context)['request_scope'],scope)
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object','properties':{
            'kind':{'type':'string','enum':['date']},'date':{'type':'string','enum':['2026-11-03']}},
            'required':['kind','date'],'additionalProperties':False})
        main = deepcopy(self.main)
        query = {'kind':'date','date':'2026-11-03'}
        main['goals']['goal_1'] = original.slot(shapes.CALENDAR,query=query)
        _, trace = self.declare(choice,main,context)
        self.assertEqual(trace['primary_reply_work_contract'],choice)
        self.assertEqual(trace['primary_calendar_query_definitions'],[query])
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
        self.assertEqual(trace['operations_dispatched'],0)
        self.assertEqual(trace['focus_proof_credit'],0)

    def test_direct_document_scope_keeps_the_same_main_read_contract(self):
        context = {**self.context, 'current_user_request':'Open the project handbook.'}
        main = deepcopy(self.main)
        main['goals']['goal_1'] = original.slot(shapes.PROFILE,extent='selected_excerpt')
        choice = self.reply(source=focus.DOCUMENT_SOURCE)
        wire = self.wire_reply(choice,context)
        self.assertEqual(wire['request_scope'], focus.SOURCE_WIRE[focus.DOCUMENT_SOURCE])
        self.assertNotIn('source_requirement', wire)
        result, trace = self.declare(choice,main,context)
        self.assertEqual(result['goals'][0]['document_extent'],'selected_excerpt')
        self.assertEqual(trace['primary_reply_work_contract'],choice)
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'}])
        self.assertEqual(trace['operations_dispatched'],0)

    def test_main_preserves_independent_document_and_calendar_reads(self):
        context = deepcopy(self.context)
        context['current_user_request'] = 'Read all the setup instructions, then check plans on 9 November.'
        query = {'kind':'date','date':'2026-11-09'}
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{'kind':{'type':'string','enum':['date']},
                'date':{'type':'string','enum':['2026-11-09']}},
            'required':['kind','date'],'additionalProperties':False})
        main = deepcopy(self.main)
        main['goals'] = {
            'goal_1':original.slot(shapes.PROFILE,extent='full_document',objective='Read the entire setup guide'),
            'goal_2':original.slot(shapes.CALENDAR,query=query,after=[1],objective='Check the requested plans'),
        }
        for source in (focus.CALENDAR_SOURCE,focus.DOCUMENT_SOURCE):
            for read_scope in ({},{'read_answer_scope':focus.SEPARATE_READS}):
                with self.subTest(source=source,read_scope=read_scope):
                    choice={**self.reply(source=source),**read_scope}
                    value, trace = self.declare(choice,main,context)
                    self.assertEqual(trace['primary_reply_work_contract'],choice)
                    self.assertEqual(len(value['goals']),2)
                    self.assertEqual(value['goals'][0]['document_extent'],'full_document')
                    self.assertEqual(value['goals'][1]['after_outcomes'],[1])
                    self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'},query])
                    self.assertEqual(trace['primary_required_input_families'],[[],['dated_calendar_content']])
                    self.assertEqual(trace['operations_dispatched'],0)
        ordered = {**self.reply(), 'read_answer_scope':focus.ORDERED_DOCUMENT_SCOPE}
        wire = self.wire_reply(ordered,context)
        self.assertEqual(wire['request_scope'],focus.ORDERED_DOCUMENT_SCOPE)
        value, trace = self.declare(ordered,main,context)
        self.assertEqual(trace['primary_reply_work_contract']['read_answer_scope'],focus.SEPARATE_READS)
        self.assertEqual(trace['primary_reply_work_contract']['source_requirement'],focus.AUTO_SOURCE)
        self.assertEqual(value['goals'][0]['document_extent'],'full_document')
        self.assertEqual(value['goals'][1]['after_outcomes'],[1])
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'},query])
        self.assertEqual(trace['operations_dispatched'],0)
        no_date=deepcopy(main)
        no_date['goals']['goal_2']=original.slot(shapes.PROFILE,objective='Check the plans',after=[1])
        with self.assertRaises(ToolError):
            self.declare(ordered,no_date,context)
        unordered=deepcopy(main)
        unordered['goals']['goal_2']['after_outcomes']=[]
        with self.assertRaises(ToolError):
            self.declare(ordered,unordered,context)
        single_read=deepcopy(main)
        single_read['goals'].pop('goal_2')
        with self.assertRaises(ToolError):
            self.declare(ordered,single_read,context)
        with self.assertRaises(ToolError):
            self.declare({**self.reply(source=focus.CALENDAR_SOURCE),
                'read_answer_scope':focus.SEPARATE_READS},single_read,context)
        main['goals']['goal_1']['document_extent'] = 'none'
        with self.assertRaises(ToolError):
            self.declare(self.reply(source=focus.DOCUMENT_SOURCE),main,context)
        main['goals']['goal_1']['document_extent'] = 'full_document'
        main['goals']['goal_2']['additional_inputs'] = ['household_profile']
        _, trace = self.declare(self.reply(source=focus.CALENDAR_SOURCE),main,context)
        self.assertEqual(trace['primary_required_input_families'],
                         [[],['dated_calendar_content','household_profile']])
        self.assertEqual(trace['operations_dispatched'],0)
        main['goals']['goal_2']['additional_inputs'] = []
        main['goals']['goal_2']['calendar_query'] = {'kind':'none'}
        with self.assertRaises(ToolError):
            self.declare(self.reply(source=focus.CALENDAR_SOURCE),main,context)

    def test_main_preserves_selected_routine_read_with_independent_goals(self):
        choice={**self.reply(source=focus.ROUTINE_SOURCE),'read_answer_scope':focus.SEPARATE_READS}
        context={**self.context,'current_user_request':'Read the whole setup guide and show the learned routines.'}
        retained=original.slot(shapes.RETAINED,objective='Read retained conversational details')
        profile=original.slot(shapes.PROFILE,objective='Read household information')
        profile['additional_inputs']=['household_profile']
        main={**self.main,'goals':{'goal_1':retained,'goal_2':profile}}
        with self.assertRaises(ToolError):
            self.declare(choice,main,context)

        guide=original.slot(shapes.PROFILE,extent='full_document',objective='Read the entire setup guide')
        routine=original.slot(direct.SAVED_ROUTINE_MODE,objective='Inspect the saved routines')
        for first,second,expected in (
                (guide,routine,[[],['saved_routine_state']]),
                (routine,guide,[['saved_routine_state'],[]])):
            with self.subTest(first=first['mode']):
                main={**self.main,'goals':{'goal_1':first,'goal_2':second}}
                declaration,trace=self.declare(choice,main,context)
                self.assertEqual([goal['objective'] for goal in declaration['goals']],
                    [first['objective'],second['objective']])
                self.assertEqual(trace['primary_required_input_families'],expected)
                self.assertEqual(trace['operations_dispatched'],0)
        main['goals']['goal_1']={**routine,'document_extent':'full_document'}
        with self.assertRaises(ToolError):
            self.declare(choice,main,context)
        main['goals']['goal_1']=routine
        with self.assertRaises(ToolError):
            self.declare({**choice,'source_requirement':focus.DOCUMENT_SOURCE},main,context)


    def test_dated_primary_can_choose_profile_without_implicit_reads_or_proof_credit(self):
        from jarvis import assistant_required_inputs as inputs
        from test_assistant_outcomes import session,goal,record,answered
        context=deepcopy(self.context)
        context['current_user_request']='Back to the rehearsal, what equipment should she bring?'
        selected='event_selected_monday'
        context['prior_tasks']=[{'events':[{'handle':selected,'start':'2026-11-09T18:00:00+01:00'}]}]
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object','properties':{
            'kind':{'type':'string','enum':['events']},'event_handles':{'type':'array','minItems':1,'maxItems':1,
                'items':{'type':'string','enum':[selected]}}},
            'required':['kind','event_handles'],'additionalProperties':False})
        main=deepcopy(self.main)
        main['goals']={'goal_1':original.slot(shapes.CALENDAR,
            query={'kind':'events','event_handles':[selected]})}
        for source in (focus.CALENDAR_SOURCE,focus.PRIOR_APPOINTMENT_FACT):
            with self.subTest(source=source):
                chosen=self.reply(source=source)
                main['goals']['goal_1']['additional_inputs']=['household_profile']
                value,trace=self.declare(chosen,main,context)
                self.assertEqual(len(value['goals']),1)
                self.assertEqual(trace['primary_reply_work_contract'],chosen)
                self.assertEqual(trace['primary_required_input_families'],
                    [['dated_calendar_content','household_profile']])
                self.assertEqual(trace['operations_dispatched'],0)
                payload=self.p._post.call_args_list[-1].args[1]
                self.assertIn('household_profile',json.dumps(payload['format']))
                self.assertNotIn('household_profile_background',json.dumps(payload['messages']))
                # The actual decoded choice requires both owned current reads.
                state=session(value['goals'][0],goal('Another independent question'))
                inputs.begin(state,[trace['primary_required_input_families'][0],[]],
                    calendar_read_permitted=True)
                calendar=state.evidence({'status':'ok','data':{'fixture':'Current rehearsal'}})
                record(state,calendar,[1],tool='calendar_lookup')
                profile=state.evidence({'status':'ok','data':{'fixture':'Current kit'}})
                record(state,profile,[2],tool='household_read')
                self.assertFalse(inputs.complete(state,1))
                record(state,profile,[1],tool='household_read')
                self.assertTrue(inputs.complete(state,1))
                with self.assertRaises(ToolError):
                    inputs.validate_proofs({'outcome_results':[answered(1,calendar['evidence_handle'])]},state)
                inputs.validate_proofs({'outcome_results':[answered(1,calendar['evidence_handle'],
                    profile['evidence_handle'])]},state)
                # Omitting that optional choice never auto-adds a profile read.
                main['goals']['goal_1']['additional_inputs']=[]
                _,trace=self.declare(chosen,main,context)
                self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
                self.assertEqual(trace['operations_dispatched'],0)

    def test_main_can_choose_live_state_after_retained_or_profile_hint(self):
        context = {**self.context,'current_user_request':'Why is this device unavailable?'}
        main = deepcopy(self.main)
        main['goals']['goal_1'] = original.slot(shapes.PROFILE,objective='Read current device status')
        for source in (focus.RETAINED_SOURCE,focus.PROFILE_SOURCE):
            with self.subTest(source=source):
                main['goals']['goal_1']['additional_inputs'] = ['live_home_states']
                value, trace = self.declare(self.reply(source=source),main,context)
                self.assertEqual(value['goals'][0]['work_need'],'none')
                self.assertEqual(trace['primary_required_input_families'],[['live_home_states']])
                self.assertEqual(trace['operations_dispatched'],0)
        main['goals']['goal_1']['additional_inputs'] = ['live_home_states','household_profile']
        _, trace = self.declare(self.reply(source=focus.PROFILE_SOURCE),main,context)
        self.assertEqual(trace['primary_required_input_families'],[['live_home_states','household_profile']])
        with self.assertRaises(ToolError):
            self.declare(self.reply(source=focus.RETAINED_SOURCE),main,context)

    def test_delivered_answer_explanation_is_a_direct_same_primary_choice(self):
        choice = self.reply(source=focus.PRIOR_REPLY_SOURCE)
        scope = focus.SOURCE_WIRE[focus.PRIOR_REPLY_SOURCE]
        context = {**self.context, 'current_user_request': 'Why did you tell me to take a helmet?',
            'last_answer': {'request': 'What should I bring?', 'answer': 'Take a helmet.',
                            'reply_language': 'en-GB'}}
        main = deepcopy(self.main)
        main['goals']['goal_1'] = original.slot('answer_from_dialogue_or_ask',
                                               objective='Explain the basis of my delivered answer')
        wire_choice = self.wire_reply(choice, context)
        self.assertEqual(wire_choice, {'request_scope': scope, 'requested_presentation': 'none',
                                       'reply_language': focus.QUESTION_LANGUAGE['en-GB']})
        branches = focus.schema(context)['oneOf']
        self.assertEqual(sum(branch['properties']['request_scope']['enum'] == [scope]
                             for branch in branches), 1)
        self.assertFalse(any(scope in branch['properties'].get('source_requirement', {}).get('enum', ())
                             for branch in branches))
        without_delivered_answer = focus.schema(self.context)['oneOf']
        self.assertFalse(any(branch['properties']['request_scope']['enum'] == [scope]
                             for branch in without_delivered_answer))
        declaration, trace = self.declare(choice, main, context)
        self.assertEqual(declaration['goals'][0]['evidence_need'], 'conversation')
        self.assertEqual(declaration['goals'][0]['work_need'], 'none')
        self.assertEqual(trace['primary_reply_work_contract'], choice)
        self.assertEqual(trace['primary_required_input_families'], [[]])
        self.assertEqual(trace['primary_governed_choices'], [None])
        self.assertEqual(trace['operations_dispatched'], 0)


    def test_primary_source_choices_keep_other_information_families_distinct(self):
        for source,mode,extent,required in (
            (focus.PROFILE_SOURCE,shapes.PROFILE,'none',['household_profile']),
            (focus.RETAINED_SOURCE,shapes.RETAINED,'none',['retained_conversation_details']),
            (focus.LIVE_HOME_SOURCE,shapes.PROFILE,'none',['live_home_states']),
            (focus.DOCUMENT_SOURCE,shapes.PROFILE,'full_document',[]),
            (focus.PUBLIC_SOURCE,shapes.PROFILE,'none',['public_web_research']),
            (focus.FOOTBALL_UPDATE_SOURCE,shapes.PROFILE,'none',['football_update']),
            (focus.ROUTINE_SOURCE,shapes.PROFILE,'none',['saved_routine_state']),
            (focus.ASSISTANT_STATUS,shapes.PROFILE,'none',['assistant_runtime_or_settings']),
            (focus.PRIOR_REPLY_SOURCE,'answer_from_dialogue_or_ask','none',[]),
        ):
            with self.subTest(source=source):
                main=deepcopy(self.main)
                main['goals']['goal_1']=original.slot(mode,extent=extent)
                context=self.context
                if source==focus.PRIOR_REPLY_SOURCE:
                    context={**context,'last_answer':{'answer':'A helmet was mentioned.'}}
                _,trace=self.declare(self.reply(source=source),main,context)
                self.assertEqual(trace['primary_required_input_families'],[required])
                self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'}])
                self.assertEqual(trace['primary_governed_choices'],[None])
                if source==focus.FOOTBALL_UPDATE_SOURCE:
                    main['goals']['goal_1']['additional_inputs'] = ['household_profile']
                    with self.assertRaises(ToolError):
                        self.declare(self.reply(source=source),main)

        context={**self.context,'current_user_request':'Summarise only https://example.test/public.'}
        self.assertFalse(any(row['properties']['request_scope']['enum']==[focus.PUBLIC_PAGE_ONLY_SCOPE]
            for row in focus.schema(self.context)['oneOf']))
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot(shapes.PROFILE,objective='Read the requested public page')
        choice={**self.reply(source=focus.PUBLIC_SOURCE),'read_answer_scope':focus.PUBLIC_PAGE_ONLY_SCOPE}
        self.assertEqual(self.wire_reply(choice,context)['request_scope'],focus.PUBLIC_PAGE_ONLY_SCOPE)
        _,trace=self.declare(choice,main,context)
        self.assertEqual(trace['primary_required_input_families'],[['public_web_research']])
        main['goals']['goal_1']['additional_inputs']=['weather_forecast']
        with self.assertRaises(ToolError):
            self.declare(choice,main,context)
        _,trace=self.declare(self.reply(source=focus.PUBLIC_SOURCE),main)
        self.assertEqual(trace['primary_required_input_families'],[['weather_forecast','public_web_research']])

    def test_primary_can_refine_profile_to_a_dated_read_with_its_own_query(self):
        context=deepcopy(self.context)
        context['current_user_request']='What should Alex bring tomorrow?'
        context['trusted_now']='2026-10-24T23:30:00+02:00'
        query={'kind':'period','period':'tomorrow'}
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{'kind':{'type':'string','enum':['period']},
                'period':{'type':'string','enum':['tomorrow']}},
            'required':['kind','period'],'additionalProperties':False})
        choice=self.reply(source=focus.PROFILE_SOURCE)
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot(shapes.CALENDAR,query=query)
        value,trace=self.declare(choice,main,context)
        self.assertEqual(value['goals'][0]['evidence_need'],'new_sources')
        self.assertEqual(trace['primary_calendar_query_definitions'],[query])
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
        self.assertEqual(trace['operations_dispatched'],0)
        frames=self.p._post.call_args_list[-1].args[1]['messages']
        reference=json.loads(frames[1]['content'].split('\n',1)[1])
        self.assertEqual(reference['clock_relative_days'],{'today':'2026-10-24','tomorrow':'2026-10-25'})
        self.assertNotIn('clock_named_weekday',reference)
        self.assertNotIn('clock_named_weekday_candidates',reference)
        self.assertEqual(frames[-1]['content'],context['current_user_request'])
        for mode,selector in ((shapes.CALENDAR,None),(shapes.PROFILE,query),('change',None)):
            with self.subTest(mode=mode,query=selector),self.assertRaises(ToolError):
                main['goals']['goal_1']=original.slot(mode,query=selector)
                self.declare(choice,main,context)

    def test_named_weekday_wire_choices_decode_to_the_original_date_selectors(self):
        context=deepcopy(self.context)
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{'kind':{'type':'string','enum':['weekday']},
                'weekday':{'type':'string','enum':['Monday','Thursday','Friday','Sunday']},
                'occurrence':{'type':'string','enum':list(direct.FOCUSED_WEEKDAY_OCCURRENCES)}},
            'required':['kind','weekday','occurrence'],'additionalProperties':False})
        monday='2026-11-02T10:00:00+01:00'
        sunday='2026-10-25T09:00:00+01:00'
        for clock,question,day,occurrence,expected in (
                (monday,'What does Alex have on Monday?','Monday','upcoming_including_today',
                    ('2026-11-02','2026-11-09','2026-11-02')),
                (monday,'What does Alex have next Monday?','Monday','next',
                    ('2026-11-02','2026-11-09','2026-11-02')),
                (monday,'What does Alex have on Monday this week?','Monday','this_week',
                    ('2026-11-02','2026-11-09','2026-11-02')),
                (monday,'What should Alex prepare for Thursday?','Thursday','upcoming_including_today',
                    ('2026-11-05','2026-11-05','2026-11-05')),
                (monday,'Og fredag?','Friday','upcoming_including_today',
                    ('2026-11-06','2026-11-06','2026-11-06')),
                (sunday,'And next Sunday?','Sunday','next',
                    ('2026-10-25','2026-11-01','2026-10-25'))):
            with self.subTest(question=question):
                context['trusted_now']=clock
                context['current_user_request']=question
                query={'kind':'weekday','weekday':day,'occurrence':occurrence}
                main=deepcopy(self.main)
                main['goals']['goal_1']=original.slot(shapes.CALENDAR,query=query)
                _,trace=self.declare(self.reply(source=focus.CALENDAR_SOURCE),main,context)
                self.assertEqual(trace['primary_calendar_query_definitions'],[query])
                self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
                payload=self.p._post.call_args_list[-1].args[1]
                self.assertIn(direct.FOCUSED_WEEKDAY_OCCURRENCES[occurrence],json.dumps(payload['format']))
                self.assertEqual(payload['messages'][-1]['content'],question)
                reference=json.loads(payload['messages'][1]['content'].split('\n',1)[1])
                self.assertNotIn('clock_named_weekday',reference)
                choices=('upcoming_including_today','next','this_week')
                self.assertEqual(reference['clock_named_weekday_candidates'],[{
                    'weekday':day,**{direct.FOCUSED_WEEKDAY_OCCURRENCES[choice]:value
                        for choice,value in zip(choices,expected)}}])

        context['trusted_now'] = monday
        context['current_user_request'] = 'What does Alex have next Monday?'
        for day, occurrence in (('Monday', 'upcoming_including_today'), ('Monday', 'this_week'), ('Thursday', 'next')):
            with self.subTest(day=day, occurrence=occurrence), self.assertRaises(ToolError):
                query = {'kind': 'weekday', 'weekday': day, 'occurrence': occurrence}
                main['goals']['goal_1'] = original.slot(shapes.CALENDAR, query=query)
                self.declare(self.reply(source=focus.CALENDAR_SOURCE), main, context)

    def test_chosen_dated_read_survives_a_bare_person_followup(self):
        context=deepcopy(self.context)
        context['current_user_request']="Mia's"
        context['previous_selected_reads']=[
            {'tool':'calendar_lookup','calendar_window':{
                'start':'2026-11-02T00:00:00+01:00','end_exclusive':'2026-11-03T00:00:00+01:00',
                'last_included_date':'2026-11-02','member_ids':['mia','linda']}},
        ]
        context['declaration_validation_feedback']={
            'code':'invalid_outcome','message':'Keep the selected dated calendar lookup.',
            'rejected_declaration':{'objectives':['Unneeded in the early call']},
        }
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{'kind':{'type':'string','enum':['date']},'date':{'type':'string','enum':['2026-11-02']},
                'member_ids':{'type':'array','items':{'type':'string','enum':['mia','linda']}}},
            'required':['kind','date','member_ids'],'additionalProperties':False})
        choice=self.reply(source=focus.CALENDAR_SOURCE)
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot(shapes.PROFILE)
        with self.assertRaises(ToolError):
            self.declare(choice,main,context)
        wire=self.p._post.call_args_list[-1].args[1]['format']
        profile_only=deepcopy(main)
        profile_only['goals']['goal_1'].update(
            mode=direct.FOCUSED_FACT_MODES[shapes.PROFILE],additional_inputs=[])
        with self.assertRaises(ToolError):
            queries.validate_declaration(profile_only,wire)
        query={'kind':'date','date':'2026-11-02','member_ids':['mia']}
        main['goals']['goal_1']=original.slot(shapes.CALENDAR,query=query)
        _,trace=self.declare(choice,main,context)
        self.assertEqual(trace['primary_calendar_query_definitions'],[query])
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
        self.assertEqual(trace['focus_source_reads'],0)
        self.assertEqual(trace['focus_proof_credit'],0)
        self.assertEqual(trace['operations_dispatched'],0)
        for index,call in enumerate(self.p._post.call_args_list):
            frames=call.args[1]['messages']
            reference=json.loads(frames[1]['content'].split('\n',1)[1])
            self.assertEqual(reference['previous_selected_reads'],context['previous_selected_reads'])
            self.assertEqual(frames[-1]['content'],"Mia's")
            if index==0:
                self.assertEqual(reference['declaration_validation_feedback'],{
                    'code':'invalid_outcome','message':'Keep the selected dated calendar lookup.'})

    def test_calendar_person_correction_guidance_preserves_the_model_choices(self):
        calendar={'tool':'calendar_lookup','calendar_window':{'start':'2026-11-02T00:00:00+01:00',
            'end_exclusive':'2026-11-03T00:00:00+01:00','member_ids':['alex']}}
        context={**self.context,'previous_selected_reads':[calendar],'current_user_request':'Actually, I meant Rowan.'}
        fresh={**context,'previous_selected_reads':[{'tool':'household_read'}]}
        self.assertEqual(focus.schema(context),focus.schema(fresh))
        for item in (context,fresh):
            choice=self.reply(source=focus.CALENDAR_SOURCE)
            self.p._post=Mock(return_value=original.response(self.wire_reply(choice,item)))
            chosen,_,_=focus.choose(self.p,item,4,16384)
            self.assertEqual(chosen,choice)
            frames=self.p._post.call_args.args[1]['messages']
            self.assertEqual(frames[-1]['content'],item['current_user_request'])
            self.assertEqual('changes whose plans the previous question was about' in frames[0]['content'],item is context)
        saved=self.reply(focus.MANAGE_RETAINED_DETAIL)
        self.p._post=Mock(return_value=original.response(self.wire_reply(saved,context)))
        chosen,_,_=focus.choose(self.p,context,4,16384)
        self.assertEqual(chosen,saved)

    def test_model_selected_subject_correction_requires_a_fresh_read_of_the_checked_window(self):
        start='2026-11-02T00:00:00+01:00'
        end='2026-11-03T00:00:00+01:00'
        # The runtime retains the absolute calendar_search descriptor.
        prior={'tool':'calendar_search','calendar_window':{
            'start':start,'end_exclusive':end,'member_ids':['alex']}}
        context=deepcopy(self.context)
        context.update(current_user_request='Actually, I meant Rowan.',
            last_answer={'answer':'Alex has rehearsal on Monday.'},previous_selected_reads=[prior])
        context['primary_calendar_query_schema']['oneOf'].append({
            'type':'object','properties':{'kind':{'type':'string','enum':['window']},
                'start':{'type':'string'},'end':{'type':'string'},
                'member_ids':{'type':'array','items':{'type':'string','enum':['alex','rowan']}}},
            'required':['kind','start','end','member_ids'],'additionalProperties':False})
        choice=self.reply(source=focus.CALENDAR_SUBJECT_FOLLOWUP)
        query={'kind':'window','start':start,'end':end,'member_ids':['rowan']}
        main={**self.main,'goals':{'goal_1':original.slot(shapes.CALENDAR,query=query)}}
        declaration,trace=self.declare(choice,main,context)
        self.assertEqual(declaration['goals'][0]['work_need'],'none')
        self.assertEqual(trace['primary_calendar_query_definitions'],[query])
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
        self.assertEqual(trace['primary_governed_choices'],[None])
        self.assertEqual(trace['operations_dispatched'],0)
        for changed in ({'start':'2026-11-01T00:00:00+01:00'},{'member_ids':[]}):
            with self.subTest(changed=changed),self.assertRaises(ToolError):
                self.declare(choice,{**main,'goals':{'goal_1':original.slot(shapes.CALENDAR,
                    query={**query,**changed})}},context)
        scope=focus.SOURCE_WIRE[focus.CALENDAR_SUBJECT_FOLLOWUP]
        competing={'tool':'calendar_search','calendar_window':{
            'start':end,'end_exclusive':'2026-11-04T00:00:00+01:00'}}
        for reads in ([],[{'tool':'household_read'}],[prior,competing]):
            with self.subTest(reads=reads):
                other={**context,'previous_selected_reads':reads}
                self.assertNotIn(scope,json.dumps(focus.schema(other)))

    def test_delivered_calendar_comparison_reuses_only_the_exact_scope_qwen_selected(self):
        from jarvis.assistant_protocol import Session

        start='2026-11-09T00:00:00+01:00'
        end='2026-11-10T00:00:00+01:00'
        source='calendar.fixture'
        state=Session(('fixture','chat','phone'),0)
        handle=state.handle('source',{'entity':source})
        other=state.handle('source',{'entity':'calendar.other'})
        query={'kind':'window','start':start,'end':end,'member_ids':['alex'],'source_handles':[handle]}
        packet={'status':'ok','sources':[{'source_id':source}],'coverage':{'truncated':False},
            'data':{'query_scope':{'start':start,'end_exclusive':end,'member_ids':['alex'],'source_ids':[source]},
                'events':[{'title':'Fictional rehearsal'}]}}
        proof=state.handle('evidence',packet)
        state.evidence_reads[proof]={'tool':'calendar_search','arguments':{
            'start':start,'end':end,'member_ids':['alex'],'source_handles':[source]}}
        state.last_answer={'evidence_handles':[proof],'answer':'The earlier fixture has a rehearsal.'}
        context={**deepcopy(self.context),'last_answer':state.last_answer,
            'current_user_request':'What changed in the appointments we checked?'}
        window={'type':'object','properties':{'kind':{'type':'string','enum':['window']},
            'start':{'type':'string'},'end':{'type':'string'},
            'member_ids':{'type':'array','items':{'type':'string','enum':['alex','rowan']}},
            'source_handles':{'type':'array','items':{'type':'string','enum':[handle,other]}}},
            'required':['kind','start','end','member_ids'],'additionalProperties':False}
        schema=context['primary_calendar_query_schema']
        schema['oneOf'].append(window)
        exact=queries.previous_delivered_calendar_query(state,schema,{source,'calendar.other'})
        self.assertEqual(exact,query)
        self.assertIsNone(queries.previous_delivered_calendar_query(state,schema,{'calendar.other'}))
        context['previous_delivered_calendar_query']=exact

        scope=focus.SOURCE_WIRE[focus.PRIOR_CALENDAR_WINDOW]
        choices = [row['properties']['request_scope']['enum'][0] for row in focus.schema(context)['oneOf']]
        self.assertIn(scope, choices)
        self.assertEqual(choices.count(focus.DATED_APPOINTMENT_READ_SCOPE), 1)
        # The prior calendar supplies context without elevating a dated read above unrelated new topics.
        self.assertLess(choices.index(focus.ORDINARY_SCOPE), choices.index(focus.DATED_APPOINTMENT_READ_SCOPE))
        self.assertIn(focus.ORDINARY_SCOPE, choices)
        self.assertNotIn(scope,json.dumps(focus.schema({**context,'previous_delivered_calendar_query':None})))
        choice=self.reply(source=focus.PRIOR_CALENDAR_WINDOW)
        main={**self.main,'goals':{'goal_1':original.slot(shapes.CALENDAR,query=query)}}
        declaration,trace=self.declare(choice,main,context)
        self.assertEqual(declaration['goals'][0]['evidence_need'],'new_sources')
        self.assertEqual(declaration['goals'][0]['work_need'],'none')
        self.assertEqual(trace['primary_calendar_query_definitions'],[query])
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
        self.assertEqual(trace['operations_dispatched'],0)
        self.assertEqual(trace['focus_proof_credit'],0)
        self.assertEqual(self.p._post.call_count,2)

        wider=[{**query,'start':'2026-11-02T00:00:00+01:00'},
            {**query,'member_ids':['rowan']},{**query,'source_handles':[other]},
            {**query,'source_handles':[handle,other]},dict(query)]
        wider[-1].pop('source_handles')
        for changed in wider:
            changed_main={**main,'goals':{'goal_1':original.slot(shapes.CALENDAR,query=changed)}}
            with self.subTest(query=changed),self.assertRaises(ToolError):
                self.declare(choice,changed_main,context)

        partial=deepcopy(packet)
        partial['status']='partial'
        state.handles[proof]['value']=partial
        self.assertIsNone(queries.previous_delivered_calendar_query(state,schema,{source}))
        state.handles[proof]['value']=packet
        another=deepcopy(packet)
        another['data']['query_scope']={**packet['data']['query_scope'],'source_ids':['calendar.other']}
        second=state.handle('evidence',another)
        state.evidence_reads[second]={'tool':'calendar_search'}
        state.last_answer['evidence_handles'].append(second)
        self.assertIsNone(queries.previous_delivered_calendar_query(state,schema,{source,'calendar.other'}))

    def test_full_standings_choice_requires_table_presentation_and_its_actual_proof(self):
        main=deepcopy(self.main)
        main['requested_presentation']='table'
        main['goals']['goal_1']=original.slot(shapes.PROFILE)
        choice=self.reply(source=focus.FOOTBALL_TABLE_SOURCE,presentation='table')
        ordinary=self.wire_reply(choice)
        self.assertEqual(ordinary['request_scope'],focus.ORDINARY_SCOPE)
        _,trace=self.declare(choice,main)
        self.assertEqual(trace['primary_required_input_families'],[['full_league_standings']])
        with self.assertRaises(ToolError):
            self.declare(self.reply(source=focus.FOOTBALL_TABLE_SOURCE),main)
        for prior in ({'tool':'calendar_lookup'},{'tool':'football_read'},{'tool':'football_read','topic':'table'}):
            context={**self.context,'previous_selected_reads':[prior]}
            self.assertEqual(focus.schema(context),focus.schema(self.context))
            self.assertEqual(self.wire_reply(choice,context),ordinary)
        context={**self.context,'previous_selected_reads':[{'tool':'football_read','topic':'update'}]}
        self.assertEqual(self.wire_reply(choice,context),{
            'request_scope':focus.STANDINGS_FOLLOWUP_SCOPE,
            'requested_presentation':'table',
            'reply_language':focus.QUESTION_LANGUAGE['en-GB'],
        })
        _,trace=self.declare(choice,main,context)
        self.assertEqual(trace['primary_required_input_families'],[['full_league_standings']])
        update=self.reply(source=focus.FOOTBALL_UPDATE_SOURCE,presentation='table')
        self.assertEqual(self.wire_reply(update,context)['request_scope'],focus.ORDINARY_SCOPE)
        _,trace=self.declare(update,main,context)
        self.assertEqual(trace['primary_required_input_families'],[['football_update']])
        for source in ('weather_forecast','live_home_states','full_league_standings'):
            unrelated=deepcopy(main)
            unrelated['goals']['goal_1']['additional_inputs']=[source]
            with self.subTest(source=source),self.assertRaises(ToolError):
                self.declare(update,unrelated,context)

    def test_solo_reminder_has_one_goal_and_flexible_work_preserves_independent_reads(self):
        from jarvis.assistant_governed_operations import RELATIVE_REMINDER
        context=deepcopy(self.context)
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{'kind':{'type':'string','enum':['date']},'date':{'type':'string'}},
            'required':['kind','date'],'additionalProperties':False})
        main=deepcopy(self.main)
        query={'kind':'date','date':'2026-11-05'}
        main['goals']['goal_1']=original.slot(RELATIVE_REMINDER,query=query,objective='Show a reminder draft')
        value,_=self.declare(self.reply(focus.REMINDER_BEFORE_EVENT),main,context)
        self.assertEqual(len(value['goals']),1)
        main['goals']['goal_2']=original.slot(shapes.CALENDAR,query=query,objective='Answer the separately requested schedule')
        with self.assertRaises(ToolError):
            self.declare(self.reply(focus.REMINDER_BEFORE_EVENT),main,context)
        value,trace=self.declare(self.reply(focus.FLEX),main,context)
        self.assertEqual([row['work_need'] for row in value['goals']],['governed_operation','none'])
        self.assertEqual(trace['primary_calendar_query_definitions'],[query,query])

    def test_calendar_series_scope_has_one_dialogue_goal_without_a_read_or_effect(self):
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot('answer_from_dialogue_or_ask',objective='Explain the supported series scope')
        choice=self.reply(source=focus.CALENDAR_SERIES_SCOPE)
        value,trace=self.declare(choice,main)
        reference=json.loads(self.p._post.call_args_list[0].args[1]['messages'][1]['content'].split('\n',1)[1])
        self.assertEqual(reference['calendar_write_scope']['supported_edit'],'one occurrence')
        self.assertEqual(reference['calendar_write_scope']['recurring_series_edit'],'use the calendar app')
        series=focus.SOURCE_WIRE[focus.CALENDAR_SERIES_SCOPE]
        branches=[branch['properties'] for branch in self.p._post.call_args_list[0].args[1]['format']['oneOf']]
        self.assertFalse(any(series in fields['request_scope']['enum'] for fields in branches))
        self.assertEqual(sum(series in fields.get('source_requirement',{}).get('enum',[]) for fields in branches),1)
        self.assertIn(reference['calendar_write_scope']['reply_scope'],self.p._post.call_args_list[1].args[1]['messages'][0]['content'])
        self.assertEqual(trace['primary_reply_work_contract'],choice)
        self.assertEqual([row['work_need'] for row in value['goals']],['none'])
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'}])
        self.assertEqual(trace['primary_governed_choices'],[None])
        with self.assertRaises(ToolError):
            self.declare(self.reply(focus.REMOVE_CALENDAR_OCCURRENCE,source=focus.CALENDAR_SERIES_SCOPE),main)
        main['goals']['goal_1']=original.slot('change_create_calendar_draft')
        with self.assertRaises(ToolError):self.declare(choice,main)

    def test_early_series_choice_needs_an_occurrence_question_review_or_series_reply(self):
        series=focus.SOURCE_WIRE[focus.CALENDAR_SERIES_SCOPE]
        review={'kind':'calendar','calendar_operation':'delete','review_delivered':True}
        for pending,available in ((review,True),({**review,'calendar_operation':'update'},True),
                ({**review,'calendar_operation':'create'},False),({**review,'review_delivered':False},False),
                ({**review,'kind':'reminder'},False)):
            with self.subTest(pending=pending):
                context={**self.context,'pending_actions':[pending],'last_answer':None}
                branches=[branch['properties'] for branch in focus.schema(context)['oneOf']]
                early=[fields for fields in branches if series in fields['request_scope']['enum']]
                self.assertEqual(bool(early),available)
                if early:
                    self.assertEqual(list(early[0]),['request_scope','requested_presentation','reply_language'])
                    self.assertEqual(branches[0],early[0])
        question={'operation':'calendar_change_preview','arguments':{'operation':'delete'},
            'required_fields':['event_handle']}
        for pending,available in ((question,True),({**question,'required_fields':['date']},False),
                ({**question,'arguments':{'operation':'create'}},False)):
            with self.subTest(pending=pending):
                context={**self.context,'pending_actions':[],'last_answer':None,'awaiting_user_detail':pending}
                scopes=[row['properties']['request_scope']['enum'][0] for row in focus.schema(context)['oneOf']]
                self.assertEqual(series in scopes,available)
                self.assertNotIn(focus.WORK_WIRE[focus.CONFIRM_REVIEWED_PROPOSAL],scopes)
        context={**self.context,'pending_actions':[],'current_user_request':'Yes.',
            'last_answer':{'answer':'Series edits belong in the calendar app.','calendar_series_scope_selected':True}}
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot('answer_from_dialogue_or_ask',objective='Acknowledge the series scope')
        choice=self.reply(source=focus.CALENDAR_SERIES_SCOPE)
        _,trace=self.declare(choice,main,context)
        frames=self.p._post.call_args_list[0].args[1]['messages']
        reference=json.loads(frames[1]['content'].split('\n',1)[1])
        self.assertTrue(reference['last_answer']['calendar_series_scope_selected'])
        self.assertEqual(frames[-1]['content'],'Yes.')
        self.assertTrue(frames[0]['content'].startswith('FIRST CHECK THE NEWEST USER MESSAGE'))
        self.assertIn(focus.SERIES_ACK_SCOPE,frames[0]['content'].splitlines()[0])
        self.assertIn('fresh explicit request',frames[0]['content'].splitlines()[0])
        reply_contract={**choice,'read_answer_scope':focus.SERIES_ACK_SCOPE}
        self.assertEqual(trace['primary_reply_work_contract'],reply_contract)
        main_frames=self.p._post.call_args_list[1].args[1]['messages']
        main_reference=json.loads(main_frames[1]['content'].split('\n',1)[1])
        self.assertEqual(main_reference['current_reply_work_contract'],reply_contract)
        self.assertIn('acknowledge or clarify',main_reference['calendar_write_scope']['reply_scope'])
        self.assertNotIn('Write one concise capability reply',main_frames[0]['content'])

    def test_retained_details_are_a_primary_selected_source_need(self):
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot(shapes.RETAINED,objective='Recall a retained preference')
        value,trace=self.declare(self.reply(focus.READ),main)
        self.assertEqual(value['goals'][0]['work_need'],'none')
        self.assertEqual(trace['primary_required_input_families'],[['retained_conversation_details']])
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'}])

    def test_governed_source_or_document_cannot_be_hidden_in_a_change_only_goal(self):
        for options in ({'extent':'full_document'},{'query':{'kind':'date','date':'2026-11-09'}}):
            context=deepcopy(self.context)
            if 'query' in options:
                context['primary_calendar_query_schema']['oneOf'].append({'type':'object','properties':{
                    'kind':{'type':'string','enum':['date']},'date':{'type':'string'}},
                    'required':['kind','date'],'additionalProperties':False})
            main=deepcopy(self.main);main['goals']['goal_1']=original.slot('change',**options)
            with self.subTest(options=options),self.assertRaises(ToolError):self.declare(self.reply(focus.CHANGE),main,context)
            actual_wire=self.p._post.call_args_list[-1].args[1]['format']
            with self.assertRaises(ToolError):queries.validate_declaration(main,actual_wire)
            if 'query' in options:
                control=original.provider('qwen9b_primary_v9');control._post=Mock(return_value=original.response(main))
                _,metadata=control.declare_user_goals(context,self.schema,12,16384)
                self.assertEqual(metadata['primary_calendar_query_definitions'],[options['query']])

    def test_wording_edit_preserves_language_and_singleton_without_work(self):
        context={**self.context,'last_answer':{'answer':'A supported previous answer.'},'previous_primary_reply_language':'nb-NO'}
        main={'reply_language':'nb-NO','requested_presentation':'shorten',
            'goals':{'goal_1':original.slot('reword_prior_reply')}}
        value,_=self.declare(self.reply(focus.READ,'same_as_previous','shorten'),main,context)
        self.assertEqual(value['reply_language'],'nb-NO');self.assertEqual(value['requested_presentation'],'shorten')
        for work in (focus.TIMING,focus.CHANGE,focus.FLEX):
            with self.subTest(work=work),self.assertRaises(ToolError):self.declare(self.reply(work,'nb-NO','shorten'),main,context)

    def test_early_wording_scope_selects_the_requested_edit_before_language(self):
        context={**self.context,'current_user_request':'Maje that shorter.',
            'last_answer':{'answer':'A longer supported rehearsal answer.','reply_language':'en-GB'},
            'previous_primary_reply_language':'en-GB'}
        wire={'request_scope':'make_the_previous_reply_shorter',
            'reply_language':focus.EDIT_LANGUAGE['same_as_previous']}
        main={'reply_language':'en-GB','requested_presentation':'shorten',
            'goals':{'goal_1':{**original.slot('reword_prior_reply'),'additional_inputs':[]}}}
        self.p._post=Mock(side_effect=[original.response(wire),original.response(main)])
        value,trace=self.p.declare_user_goals(context,self.schema,12,16384)
        self.assertEqual(value['requested_presentation'],'shorten')
        self.assertEqual(trace['primary_reply_work_contract'],self.reply(presentation='shorten'))
        branches=self.p._post.call_args_list[0].args[1]['format']['oneOf']
        edit=next(branch['properties'] for branch in branches
            if branch['properties']['request_scope']['enum']==[wire['request_scope']])
        self.assertEqual(list(edit),['request_scope','reply_language'])
        self.assertNotIn(wire['request_scope'],json.dumps(focus.schema(self.context)))

    def test_main_primary_can_reconsider_early_edit_as_a_read_only_fact(self):
        context=deepcopy(self.context)
        context.update(current_user_request='What time does that finish?',
            last_answer={'answer':'Øvinga er 9. november.','reply_language':'nn-NO'},
            previous_primary_reply_language='nn-NO')
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object',
            'properties':{'kind':{'type':'string','enum':['date']},'date':{'type':'string'}},
            'required':['kind','date'],'additionalProperties':False})
        early=self.reply(focus.READ,'same_as_previous','shorten')
        query={'kind':'date','date':'2026-11-09'}
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot(shapes.CALENDAR,query=query,
            objective='Find the rehearsal finish time in the calendar.')
        value,trace=self.declare(early,main,context)
        self.assertEqual(value['reply_language'],'en-GB')
        self.assertEqual(value['requested_presentation'],'none')
        self.assertEqual(value['goals'][0]['evidence_need'],'new_sources')
        self.assertEqual(value['goals'][0]['work_need'],'none')
        self.assertEqual(trace['primary_calendar_query_definitions'],[query])
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
        self.assertEqual(self.p._post.call_count,2)
        payload=self.p._post.call_args_list[-1].args[1]
        for branch in payload['format']['oneOf']:
            self.assertEqual(list(branch['properties']),['goals','requested_presentation','reply_language'])
        self.assertNotIn(INSTRUCTIONS,payload['messages'][0]['content'])

        governed={**main,'goals':{'goal_1':original.slot('change')}}
        with self.assertRaises(ToolError):
            self.declare(early,governed,context)

    def test_main_primary_can_correct_translation_hint_to_shortening(self):
        context={**self.context,'current_user_request':'Maje that shorter.',
            'last_answer':{'answer':'A longer supported rehearsal answer.','reply_language':'en-GB'},
            'previous_primary_reply_language':'en-GB'}
        early=self.reply(focus.READ,'nb-NO','translate')
        main={'reply_language':'en-GB','requested_presentation':'shorten',
            'goals':{'goal_1':original.slot('reword_prior_reply')}}
        value,trace=self.declare(early,main,context)
        self.assertEqual(value['requested_presentation'],'shorten')
        self.assertEqual(value['reply_language'],'en-GB')
        self.assertEqual(value['goals'][0]['evidence_need'],'prior_answer')
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'none'}])
        self.assertEqual(self.p._post.call_count,2)

    def test_incomplete_wrong_model_or_duplicate_focus_stops_before_main(self):
        duplicate=original.response(self.reply());duplicate['message']['content']='{"reply_language":"en-GB","reply_language":"en-GB"}'
        for result in ({**original.response(self.reply()),'done':False},original.response(self.reply(),'wrong-model'),duplicate):
            with self.subTest(result=result):
                self.p._post=Mock(return_value=result)
                with self.assertRaises((ValueError,ToolError)):
                    self.p.declare_user_goals(self.context,self.schema,12,16384)
                self.p._post.assert_called_once()

    def test_wording_language_requires_keep_previous_or_an_explicit_target_choice(self):
        context={**self.context,'last_answer':{'answer':'Et tidligere svar.','reply_language':'nb-NO'},
            'previous_primary_reply_language':'nb-NO'}
        main={'reply_language':'nb-NO','requested_presentation':'shorten',
            'goals':{'goal_1':original.slot('reword_prior_reply')}}
        value,trace=self.declare(self.reply(focus.READ,'same_as_previous','shorten'),main,context)
        self.assertEqual(value['reply_language'],'nb-NO')
        self.assertEqual(trace['primary_reply_language_wire_choice'],focus.EDIT_LANGUAGE['same_as_previous'])
        # An ordinary English-labelled shortening is not an instruction to
        # translate. An actual requested target remains a primary choice.
        with self.assertRaises(ToolError):self.declare(self.reply(focus.READ,'en-GB','shorten'),main,context)
        value,trace=self.declare(self.reply(focus.READ,'explicitly_requested_en-GB','shorten'),
            {**main,'reply_language':'en-GB'},context)
        self.assertEqual(value['reply_language'],'en-GB')
        self.assertEqual(trace['primary_reply_language_wire_choice'],focus.EDIT_LANGUAGE['explicitly_requested_en-GB'])
        value,_=self.declare(self.reply(focus.READ,'en-GB'),self.main,context)
        self.assertEqual(value['reply_language'],'en-GB')

    def test_translation_target_is_selected_and_missing_previous_language_has_no_default(self):
        context={**self.context,'last_answer':{'answer':'A supported previous answer.'},
            'previous_primary_reply_language':'en-GB'}
        targets=[('en-GB','In English','translate_into_English_when_requested'),
            ('nb-NO','På norsk','translate_into_Bokmal_for_Norwegian_or_Bokmal'),
            ('nn-NO','På nynorsk','translate_into_Nynorsk_only_when_named')]
        for locale,request,wire in targets:
            with self.subTest(locale=locale):
                context['current_user_request']=request
                main={'reply_language':locale,'requested_presentation':'translate',
                    'goals':{'goal_1':original.slot('reword_prior_reply')}}
                choice=self.reply(focus.READ,locale,'translate')
                value,trace=self.declare(choice,main,context)
                self.assertEqual(value['requested_presentation'],'translate')
                self.assertEqual(value['reply_language'],locale)
                self.assertEqual(trace['primary_reply_language_wire_choice'],wire)
                scope='translate_the_previous_reply_into_the_requested_language'
                branches=self.p._post.call_args_list[0].args[1]['format']['oneOf']
                options=next(branch['properties']['reply_language']['enum'] for branch in branches
                    if branch['properties']['request_scope']['enum']==[scope])
                self.assertEqual(options,[target[2] for target in targets])
                frames=self.p._post.call_args_list[1].args[1]['messages']
                reference=json.loads(frames[1]['content'].split('\n',1)[1])
                self.assertEqual(reference['current_reply_work_contract'],choice)
        context.pop('previous_primary_reply_language')
        with self.assertRaises(ToolError):self.declare(self.reply(focus.READ,'same_as_previous','simplify'),main,context)

    def test_additional_inputs_are_explicit_and_non_source_modes_cannot_request_them(self):
        main=deepcopy(self.main)
        main['goals']['goal_1']['additional_inputs']=['weather_forecast','live_home_states']
        value,trace=self.declare(main=main)
        self.assertEqual(trace['primary_required_input_families'],[['weather_forecast','live_home_states']])
        self.assertEqual(len(value['goals']),1)
        self.assertEqual(trace['operations_dispatched'],0)
        for mode in ('change','reword_prior_reply','general_knowledge'):
            context=deepcopy(self.context);choice=self.reply(focus.CHANGE if mode=='change' else focus.READ)
            if mode=='reword_prior_reply':
                context.update(last_answer={'answer':'A previous answer.'},previous_primary_reply_language='en-GB')
                choice=self.reply(focus.READ,'same_as_previous','shorten')
            main={'reply_language':'en-GB','requested_presentation':'shorten' if mode=='reword_prior_reply' else 'none',
                'goals':{'goal_1':{**original.slot(mode),'additional_inputs':['weather_forecast']}}}
            with self.subTest(mode=mode),self.assertRaises(ToolError):self.declare(choice,main,context)

    def test_selected_appointment_wire_retains_actual_event_reference_and_original_calendar_api(self):
        context=deepcopy(self.context)
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object','properties':{
            'kind':{'type':'string','enum':['events']},'event_handles':{'type':'array','minItems':1,'maxItems':1,
                'items':{'type':'string','enum':['event_selected_monday']}}},
            'required':['kind','event_handles'],'additionalProperties':False})
        main=deepcopy(self.main);main['goals']['goal_1']=original.slot(shapes.CALENDAR,
            query={'kind':'events','event_handles':['event_selected_monday']})
        _,trace=self.declare(main=main,context=context)
        self.assertEqual(trace['primary_calendar_query_definitions'],[{
            'kind':'events','event_handles':['event_selected_monday']}])
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
        wire=self.p._post.call_args_list[-1].args[1]['format']
        self.assertIn('reread_selected_appointments',json.dumps(wire))
        # It is a closed alias of the existing API, never an inferred date,
        # chosen event, cached result or source read performed by the host.
        self.assertEqual(self.p._post.call_count,2)
        self.assertEqual(trace['operations_dispatched'],0)

    def test_factual_followup_rereads_only_an_available_previously_selected_occurrence(self):
        context=deepcopy(self.context)
        context['current_user_request']='What time does it finish?'
        selected='event_selected_monday'
        unrelated='event_other'
        expired='event_expired'
        utc_sunday='2026-11-08T23:30:00+00:00'
        context['prior_tasks']=[{'events':[{'handle':selected,'start':utc_sunday},
            {'handle':expired,'start':utc_sunday}]}]
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object','properties':{
            'kind':{'type':'string','enum':['events']},'event_handles':{'type':'array','minItems':1,'maxItems':8,
                'items':{'type':'string','enum':[selected,unrelated]}}},
            'required':['kind','event_handles'],'additionalProperties':False})
        for request,language in (('Trening','same_as_previous'),('Svar på norsk om treningen.','nb-NO')):
            with self.subTest(request=request):
                followup={**context,'current_user_request':request,'previous_primary_reply_language':'en-GB'}
                choice=self.reply(language=language,source=focus.PRIOR_APPOINTMENT_FACT)
                self.p._post=Mock(return_value=original.response(self.wire_reply(choice,followup)))
                answer,_,_=focus.choose(self.p,followup,12,16384)
                self.assertEqual(answer['reply_language'],'en-GB' if language=='same_as_previous' else language)
                self.assertEqual(answer['source_requirement'],focus.PRIOR_APPOINTMENT_FACT)
                self.p._post.assert_called_once()
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot(shapes.CALENDAR,query={'kind':'events','event_handles':[selected]})
        choice=self.reply(source=focus.PRIOR_APPOINTMENT_FACT)
        _,trace=self.declare(choice,main,context)
        frames=self.p._post.call_args.args[1]['messages']
        self.assertIn('Reread the exact selected occurrence',frames[0]['content'])
        self.assertIn('ONE-COPY FIELD GUIDE',frames[0]['content'])
        self.assertNotIn('full_league_standings for a request',frames[0]['content'])
        self.assertEqual(frames[-1]['content'],context['current_user_request'])
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'events','event_handles':[selected]}])
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
        self.assertEqual(trace['operations_dispatched'],0)
        wire=self.p._post.call_args.args[1]['format']
        self.assertIn('reread_selected_appointments',json.dumps(wire))
        weekday_context={**context,'current_user_request':'Back to the rehearsal on Monday, what should I bring?',
            'trusted_now':'2026-11-02T10:00:00+01:00'}
        for source in (focus.PRIOR_APPOINTMENT_FACT,focus.CALENDAR_SOURCE):
            with self.subTest(source=source):
                _,trace=self.declare(self.reply(source=source),main,weekday_context)
                reference=json.loads(self.p._post.call_args.args[1]['messages'][1]['content'].split('\n',1)[1])
                first=self.p._post.call_args_list[-2].args[1]['messages'][1]['content']
                candidates=json.loads(first.split('\n',1)[1])['weekday_dates_at_request_time']['Monday']
                self.assertEqual(candidates['upcoming_including_today'],'2026-11-02')
                self.assertEqual(candidates['next'],'2026-11-09')
                self.assertEqual(reference['prior_appointment_weekday_matches'],[{
                    'weekday':'Monday','local_date':'2026-11-09','event_handle':selected}])
                self.assertEqual(reference['clock_named_weekday_candidates'][0]['bare_named_weekday_allow_today'],
                    '2026-11-02')
                self.assertEqual(trace['operations_dispatched'],0)
        for rejected in (unrelated,expired):
            main['goals']['goal_1']['calendar_query']['event_handles']=[rejected]
            with self.subTest(rejected=rejected),self.assertRaises(ToolError):
                self.declare(choice,main,context)
        prior_wire=focus.SOURCE_WIRE[focus.PRIOR_APPOINTMENT_FACT]
        self.assertEqual(self.wire_reply(choice,context)['request_scope'],prior_wire)
        for request in ('And next Sunday?','Jeg mener 2. november.'):
            with self.subTest(request=request):
                context['current_user_request']=request
                contract=focus.schema(context)
                fresh=self.wire_reply(self.reply(source=focus.CALENDAR_SOURCE),context)
                prior=self.wire_reply(choice,context)
                self.assertEqual(fresh['request_scope'],focus.DATED_APPOINTMENT_READ_SCOPE)
                self.assertEqual(prior['request_scope'],focus.ORDINARY_SCOPE)
                self.assertEqual(prior['source_requirement'],prior_wire)
                focus.validate(fresh,contract)
                focus.validate(prior,contract)
                main['goals']['goal_1']['calendar_query']['event_handles']=[selected]
                _,trace=self.declare(choice,main,context)
                self.assertEqual(trace['primary_calendar_query_definitions'],[{
                    'kind':'events','event_handles':[selected]}])
                self.assertEqual(trace['operations_dispatched'],0)
                reference=json.loads(self.p._post.call_args.args[1]['messages'][1]['content'].split('\n',1)[1])
                self.assertNotIn('prior_appointment_weekday_matches',reference)
        context['prior_tasks'][0]['references_only']=True
        self.assertNotIn(prior_wire,json.dumps(focus.schema(context)))

    def test_contextual_packing_report_binds_one_previously_delivered_occurrence(self):
        context=deepcopy(self.context)
        selected,other='event_selected_monday','event_other'
        context.update(current_user_request='Her instrument is packed',
            last_answer={'focus_event_handles':[selected]},
            prior_tasks=[{'events':[{'handle':other}]}])
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object','properties':{
            'kind':{'type':'string','enum':['events']},'event_handles':{'type':'array','minItems':1,'maxItems':8,
                'items':{'type':'string','enum':[selected,other]}}},
            'required':['kind','event_handles'],'additionalProperties':False})
        followup={**context,'last_answer':{},'prior_tasks':[],
            'pending_actions':[{'kind':'planning_report','review_delivered':True,'event_handle':selected}]}
        self.assertEqual(focus.prior_appointment_handles(followup),[selected])
        offered=[branch['properties']['request_scope']['enum'] for branch in focus.schema(followup)['oneOf']]
        self.assertEqual(offered[0],[focus.PACKING_QUESTION_SCOPE])
        self.assertEqual(focus.DIRECT_SCOPES[focus.PACKING_QUESTION_SCOPE],(focus.READ,focus.PRIOR_APPOINTMENT_FACT))
        self.assertNotIn(focus.PACKING_QUESTION_SCOPE,json.dumps(focus.schema(context)))
        followup['pending_actions'][0]['event_handle']='expired_event'
        self.assertEqual(focus.prior_appointment_handles(followup),[])
        choice=self.reply(focus.REPORT_APPOINTMENT_READY,source=focus.PRIOR_APPOINTMENT_READINESS)
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot(focus.APPOINTMENT_READINESS,
            query={'kind':'events','event_handles':[selected]})
        _,trace=self.declare(choice,main,context)
        scope=focus.SOURCE_WIRE[focus.PRIOR_APPOINTMENT_READINESS]
        self.assertEqual(self.wire_reply(choice,context)['request_scope'],scope)
        self.assertEqual(trace['primary_calendar_query_definitions'],[{'kind':'events','event_handles':[selected]}])
        self.assertEqual(trace['primary_required_input_families'],[['dated_calendar_content']])
        self.assertEqual(trace['primary_governed_choices'],['appointment_readiness_draft'])
        self.assertEqual(trace['operations_dispatched'],0)
        main['goals']['goal_1']['calendar_query']['event_handles']=[other]
        with self.assertRaises(ToolError):self.declare(choice,main,context)
        for handles in ([],[other,'expired'],[selected,other],['expired']):
            missing={**context,'last_answer':{'focus_event_handles':handles}}
            self.assertNotIn(scope,json.dumps(focus.schema(missing)))

    def test_pure_calculation_wire_cannot_choose_fresh_query_or_special_inputs(self):
        context=deepcopy(self.context)
        context['primary_calendar_query_schema']['oneOf'].append({'type':'object','properties':{
            'kind':{'type':'string','enum':['date']},'date':{'type':'string','enum':['2026-11-05']},
            'member_ids':{'type':'array','items':{'type':'string','enum':['mia']}}},
            'required':['kind','date','member_ids'],'additionalProperties':False})
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot('calculate_journeys')
        choice=self.reply(focus.TIMING)
        value,trace=self.declare(choice,main,context)
        self.assertEqual(value['goals'][0]['evidence_need'],'operation_results')
        self.assertEqual(trace['primary_required_input_families'],[[]])
        wire=self.p._post.call_args.args[1]['format']
        raw=deepcopy(main)
        raw['goals']['goal_1']['mode']=direct.TRAVEL_MODES['calculate_journeys']
        raw['goals']['goal_1']['additional_inputs']=[]
        queries.validate_declaration(raw,wire)
        for query,extra in (({'kind':'date','date':'2026-11-05','member_ids':['mia']},[]),
                ({'kind':'none'},['weather_forecast'])):
            invalid=deepcopy(raw);invalid['goals']['goal_1'].update(calendar_query=query,additional_inputs=extra)
            with self.subTest(query=query,extra=extra),self.assertRaises(ToolError):
                queries.validate_declaration(invalid,wire)
        # A single calculation can read its dated event and keeps other source
        # families in the separately chosen outcome contract.
        fresh=deepcopy(raw);fresh['goals']['goal_1'].update(
            mode=direct.TRAVEL_MODES['read_facts_and_calculate_journeys'],
            calendar_query={'kind':'date','date':'2026-11-05','member_ids':['mia']},
            additional_inputs=[])
        queries.validate_declaration(fresh,wire)
        for family in ('weather_forecast','live_home_states'):
            fresh['goals']['goal_1']['additional_inputs']=[family]
            with self.subTest(family=family),self.assertRaises(ToolError):
                queries.validate_declaration(fresh,wire)
        self.assertEqual(trace['operations_dispatched'],0)

    def test_single_timing_choice_keeps_one_goal_and_flex_keeps_separate_requests(self):
        main=deepcopy(self.main)
        main['goals']['goal_1']=original.slot('calculate_journeys')
        choice=self.reply(focus.TIMING)
        value,trace=self.declare(choice,main)
        self.assertEqual([row['work_need'] for row in value['goals']],['new_journey_timing'])
        self.assertIn('Object with only goal_1.',self.p._post.call_args.args[1]['messages'][0]['content'])
        self.assertEqual(trace['operations_dispatched'],0)

        main['goals']['goal_2']=original.slot(shapes.PROFILE)
        main['goals']['goal_2']['additional_inputs']=['weather_forecast']
        with self.assertRaises(ToolError):
            self.declare(choice,main)
        value,trace=self.declare(self.reply(focus.FLEX),main)
        self.assertEqual([row['work_need'] for row in value['goals']],['new_journey_timing','none'])
        self.assertEqual(trace['primary_required_input_families'],[[],['weather_forecast']])
        self.assertEqual(trace['operations_dispatched'],0)

    def test_interleaved_focus_decisions_remain_local_to_each_actual_request(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        barrier=Barrier(2)
        questions={'What is my job?':'en-GB','Hva er jobben min?':'nb-NO'}
        def post(path,payload,**kwargs):
            question=payload['messages'][-1]['content'];language=questions[question]
            if 'work_repertoire' in json.dumps(payload['format']):
                barrier.wait(timeout=3)
                return original.response(self.wire_reply(self.reply(language=language)))
            main=deepcopy(self.main)
            for row in main['goals'].values():
                row['additional_inputs']=[];row['mode']=direct.FOCUSED_FACT_MODES.get(row['mode'],row['mode'])
            return original.response({**main,'reply_language':language})
        self.p._post=Mock(side_effect=post)
        with ThreadPoolExecutor(max_workers=2) as pool:
            values=list(pool.map(lambda text:self.p.declare_user_goals(
                {**self.context,'current_user_request':text},self.schema,12,16384),questions))
        self.assertEqual([value['reply_language'] for value,_ in values],list(questions.values()))
        self.assertEqual([trace['primary_reply_work_contract']['reply_language'] for _,trace in values],list(questions.values()))
