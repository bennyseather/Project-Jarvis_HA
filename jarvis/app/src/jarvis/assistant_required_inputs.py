"""Primary-selected special input coverage; never infer needs from user text.

These input domains cannot substitute for one another. They do not prove that
the primary chose every useful input, aligned its scopes or answered well.
"""
from copy import deepcopy
from datetime import datetime,timedelta
from itertools import combinations
import json
from zoneinfo import ZoneInfo
from jarvis.assistant_protocol import ToolError,validate

OSLO=ZoneInfo('Europe/Oslo')
FAMILIES=('dated_calendar_content','dated_calendar_visibility','retained_conversation_details',
    'weather_forecast','live_home_states','full_league_standings','household_profile',
    'public_web_research','football_update','booked_travel','saved_routine_state',
    'assistant_runtime_or_settings','development_case_status')
ADDITIONAL=('weather_forecast','live_home_states','full_league_standings')
PROFILE_ADDITIONAL=(*ADDITIONAL,'household_profile')
READERS={
    'dated_calendar_content':{'calendar_lookup','calendar_read','calendar_search','calendar_date',
        'calendar_weekday','calendar_period','calendar_upcoming','calendar_window','calendar_continue','preparation_read'},
    'dated_calendar_visibility':{'calendar_lookup'},
    'retained_conversation_details':{'memory_search'},
    'weather_forecast':{'weather_read'},'live_home_states':{'home_read'},'full_league_standings':{'football_read'},
    'household_profile':{'household_read'},'public_web_research':{'web_search','web_open'},
    'football_update':{'football_read'},'booked_travel':{'travel_read'},
    'saved_routine_state':{'home_goal_or_routine'},'assistant_runtime_or_settings':{'assistant_settings'},
    'development_case_status':{'assistant_read'}}


def schema(value, *, profile_input=False, no_additional_inputs=False, additional_choices=None):
    """Add the same primary's optional domain prerequisites to its MAIN wire."""
    selectable = PROFILE_ADDITIONAL if profile_input else ADDITIONAL
    if additional_choices is not None:
        selectable = additional_choices
    maximum=0 if no_additional_inputs else len(selectable)
    subsets=[list(row) for size in range(maximum+1) for row in combinations(selectable,size)]
    def visit(node):
        if isinstance(node,dict):
            result={key:visit(item) for key,item in node.items()}
            if 'mode' in result.get('properties',{}):
                modes=result['properties']['mode'].get('enum',[])
                no_sources={'change','calculate_or_update_driving_dinner_or_departure_time','reword_prior_reply',
                    'answer_from_dialogue_or_ask','general_knowledge','list_available_sources'}
                def branch(selected,supplied_only):
                    value=deepcopy(result);props=value['properties'];props['mode']['enum']=selected
                    props['additional_inputs']=({'type':'array','maxItems':0,'enum':[[]],
                        'items':{'type':'string','enum':list(selectable)}} if supplied_only else
                        {'$ref':'#/$defs/primary_special_inputs'})
                    value['required']=[*value['required'],'additional_inputs']
                    if supplied_only:
                        props['calendar_query']={'type':'object','properties':{'kind':{'type':'string','enum':['none']}},
                            'required':['kind'],'additionalProperties':False}
                    return value
                fresh=[mode for mode in modes if mode not in no_sources]
                supplied=[mode for mode in modes if mode in no_sources]
                if fresh and supplied:return {'oneOf':[branch(fresh,False),branch(supplied,True)]}
                return branch(supplied or fresh,bool(supplied))
            return result
        if isinstance(node,list):return [visit(item) for item in node]
        return node
    result=visit(deepcopy(value))
    definitions=result.setdefault('$defs',{})
    if 'primary_special_inputs' in definitions:raise ValueError('A special-input definition already exists')
    definitions['primary_special_inputs']={'type':'array','maxItems':maximum,'enum':subsets,
        'items':{'type':'string','enum':list(selectable)},'description':
            'Additional special fresh inputs needed for THIS outcome; all selected families are required. '
            'Your calendar_query already defines the calendar read; never declare it again here. '
            'Use [] for ordinary profile/memory/document/general facts and supplied operations. '
            'Calendar content, weather, live home states, household profiles and full league standings never replace each other. '
            'No fact, read, permission or completion credit is granted.'}
    # Work-witness slots repeat exact goal and field schemas. Share complete
    # identical shapes; different modes/dependency bounds remain distinct.
    variants={};counts={}
    literals={'enum','const','default','examples'}
    def key(node):
        return json.dumps(node,sort_keys=True,separators=(',',':'),ensure_ascii=False) if isinstance(node,dict) and (
            node.get('type') in ('object','array','string','integer','number','boolean','null')
            or isinstance(node.get('oneOf'),list)) else None
    def collect(node):
        token=key(node)
        if token is not None:counts[token]=counts.get(token,0)+1;variants[token]=node
        if isinstance(node,dict):
            for name,child in node.items():
                if name not in literals:collect(child)
        elif isinstance(node,list):
            for child in node:collect(child)
    collect(result)
    shared={token:'primary_input_slot_'+str(index) for index,token in enumerate(
        (token for token,count in counts.items() if count>1 and
            (count-1)*len(token.encode())>count*64+48),1)}
    def replace(node,skip=None):
        token=key(node)
        if token in shared and token!=skip:return {'$ref':'#/$defs/'+shared[token]}
        if isinstance(node,dict):return {name:deepcopy(child) if name in literals else replace(child)
            for name,child in node.items()}
        if isinstance(node,list):return [replace(child) for child in node]
        return node
    result=replace(result)
    for token,name in shared.items():
        if name in result['$defs']:raise ValueError('A shared input-slot definition already exists')
        result['$defs'][name]=replace(variants[token],skip=token)
    return result


def from_primary_choices(additional,selectors,*,profile_input=False):
    """Calendar coverage derives only from the primary's actual typed query."""
    selectable = PROFILE_ADDITIONAL if profile_input else ADDITIONAL
    validate(additional,{'type':'array','minItems':len(selectors),'maxItems':len(selectors),
        'items':{'type':'array','maxItems':len(selectable),'items':{'type':'string','enum':list(selectable)}}})
    if any(len(row)!=len(set(row)) for row in additional):
        raise ToolError('invalid_required_inputs','Choose each additional input family only once.')
    return [(['dated_calendar_content'] if query['kind']!='none' else [])+list(extra)
        for query,extra in zip(selectors,additional)]


def validate_for_goals(goals,requirements):
    validate(requirements,{'type':'array','minItems':len(goals),'maxItems':len(goals),
        'items':{'type':'array','maxItems':len(FAMILIES),'items':{'type':'string','enum':list(FAMILIES)}}})
    for goal,inputs in zip(goals,requirements):
        if len(inputs)!=len(set(inputs)) or inputs and goal['evidence_need']!='new_sources':
            raise ToolError('invalid_required_inputs','Choose each special input family once, only for an actual new-source outcome. Supplied operations, general facts and wording edits use []. No operation ran.')
        if 'dated_calendar_visibility' in inputs and 'dated_calendar_content' not in inputs:
            raise ToolError('invalid_required_inputs','Calendar visibility needs a current dated search as well as matching source health.')


def begin(state,requirements,*,calendar_read_permitted):
    validate_for_goals(state.turn.get('primary_outcomes',[]),requirements)
    if type(calendar_read_permitted) is not bool:raise ToolError('invalid_required_inputs','The actual calendar read permission is required.')
    state.turn['primary_required_inputs']={
        'requirements':deepcopy(requirements),'calendar_read_denied':not calendar_read_permitted}


def required(state,number):
    registry=state.turn.get('primary_required_inputs') or {}
    values=registry.get('requirements',[])
    return values[number-1] if 1<=number<=len(values) else []


def complete_league_standings(packet):
    """Verify the current provider's complete, ordered Premier League rows."""
    rows=packet.get('standings') if isinstance(packet,dict) else None
    return (isinstance(rows,list) and len(rows)==20 and
        all(isinstance(row,dict) and type(row.get('rank')) is int and type(row.get('points')) is int
            and isinstance(row.get('team'),str) and row['team'].strip() and type(row.get('supported_team')) is bool
            for row in rows) and [row['rank'] for row in rows]==list(range(1,21))
        and len({row['team'].strip().casefold() for row in rows})==20
        and sum(row['supported_team'] for row in rows)==1)


def standings_proof(state,number):
    """A selected table presentation can use its actual owned standings read."""
    if set(required(state,number))-{'full_league_standings'}:return None
    families=('full_league_standings',) if state.turn.get('primary_focus_enabled') else None
    return next((row for row in observations(state,number,families=families)
        if row['family']=='full_league_standings' and row['state'] in ('observed','observed_partial')),None)


def render_selected_standings(state,args):
    """Format exact rows only for the primary's selected standalone table."""
    outcomes=state.turn.get('accepted_outcome_results',[])
    if args.get('presentation')!='table' or args.get('clarification') or len(outcomes)!=1:return ''
    outcome=outcomes[0]
    if outcome['status']!='answered':return ''
    proof=standings_proof(state,outcome['outcome_id'])
    selected=set(outcome['references'])&set(args.get('evidence_handles',[]))
    if not proof or len(proof['proof_handles'])!=1 or proof['proof_handles'][0] not in selected:return ''
    data=state.get(proof['proof_handles'][0],'evidence')['data']
    if not complete_league_standings(data):return ''
    nor=(state.turn.get('request_plan') or {}).get('reply_language') in ('nb-NO','nn-NO')
    return '\n'.join(f"{row['rank']}. "+('★ ' if row['supported_team'] else '')+
        ' '.join(row['team'].split())+f" — {row['points']} "+('poeng' if nor else 'pt' if row['points']==1 else 'pts')
        for row in data['standings'])


def standings_display(state,args):
    """Only the natural introductory label may precede the exact rows."""
    rows=render_selected_standings(state,args)
    if rows and args['answer'].strip() not in standings_labels(state):
        raise ToolError('standings_caption_invalid',
            'Choose one of the display labels for this full league table. The current source supplies every exact row separately.')
    return rows


def standings_labels(state):
    """Presentation labels for a current proven table Qwen selected to display."""
    plan=state.turn.get('request_plan') or {}
    goals=state.turn.get('primary_outcomes',[])
    if plan.get('requested_presentation')!='table' or len(goals)!=1:return []
    if not standings_proof(state,goals[0]['outcome_id']):return []
    language=plan.get('reply_language')
    if language=='nb-NO':return ['Hele Premier League-tabellen','Her er hele Premier League-tabellen, med United markert.']
    if language=='nn-NO':return ['Heile Premier League-tabellen','Her er heile Premier League-tabellen, med United markert.']
    return ['Premier League — full table','Here is the full Premier League table, with United highlighted.']


def calendar_visibility_observed(packet):
    """A checked window needs actual refresh telemetry for its own sources."""
    scope=packet.get('query_scope') or {};health=packet.get('source_health') or {}
    if not isinstance(scope,dict) or not isinstance(health,dict):return False
    selected=set(scope.get('source_ids') or [])
    observed={row['entity_id'] for row in (health.get('calendars') or [])
        if isinstance(row,dict) and row.get('entity_id') and row.get('refresh_status')}
    return bool(selected & observed)


def current_case_read(row,state):
    handle=(row.get('arguments') or {}).get('case_handle')
    return isinstance(handle,str) and state.handles.get(handle,{}).get('kind')=='case'


def departure_day_window(state,number):
    """Read the verified local day of the primary's current departure query."""
    if not state.turn.get('departure_readiness_selected') or len(state.turn.get('primary_outcomes',[]))!=1:
        return None
    from jarvis.assistant_outcomes import good,rows_for
    from jarvis.assistant_queries import required as query_references
    refs=query_references(state,number)
    if len(refs)!=1:return None
    row=next((row for row in reversed(rows_for(state,number))
        if row['tool']=='calendar_lookup' and row.get('source_read') and good(row)
        and row['arguments'].get('query_reference')==refs[0]
        and state.handles.get(row.get('evidence_handle'),{}).get('kind')=='evidence'),None)
    if row is None:return None
    scope=(row.get('data') or {}).get('query_scope') or {}
    try:
        start,end=(datetime.fromisoformat(scope.get(key)) for key in ('start','end_exclusive'))
    except (TypeError,ValueError):
        return None
    if start.tzinfo is None or end.tzinfo is None:return None
    start,end=start.astimezone(OSLO),end.astimezone(OSLO)
    if start==start.replace(hour=0,minute=0,second=0,microsecond=0) and end==start+timedelta(days=1):
        return start,end
    return None


def forecast_matches_day(row,state,window):
    arguments=row['arguments']
    if place:=arguments.get('place_handle'):
        handle=state.handles.get(place,{})
        if handle.get('kind')!='place' or handle['value'].get('basis')!='saved_home':return False
    try:
        start,end=(datetime.fromisoformat(arguments.get(key)) for key in ('start','end'))
    except (TypeError,ValueError):
        return False
    day_start,day_end=window
    if start.tzinfo is None or end.tzinfo is None or not (start<day_end and day_start<end):return False
    forecasts=(row.get('data') or {}).get('forecasts') or []
    if forecasts:
        return any(forecast.get('local_forecast_date')==day_start.date().isoformat()
            and forecast.get('place_basis')=='home-area forecast' for forecast in forecasts)
    return start<=day_start and day_end<=end


def departure_forecast_offer(state):
    """Scope an offered forecast to the checked day and keep its actual result."""
    goals=state.turn.get('primary_outcomes',[])
    if len(goals)!=1:return None,False
    number=goals[0]['outcome_id']
    if 'weather_forecast' not in required(state,number) or not (window:=departure_day_window(state,number)):
        return None,False
    from jarvis.assistant_outcomes import rows_for,source_attempt_finished
    prior=next((row for row in reversed(rows_for(state,number)) if row['tool']=='weather_read'
        and row.get('source_read') and forecast_matches_day(row,state,window)),None)
    start,end=window
    return {'start':start.isoformat(),'end':end.isoformat()},bool(prior and source_attempt_finished(prior,state))


def observations(state,number,*,families=None):
    """Use the current outcome's actual content reads and scoped access limits."""
    from jarvis.assistant_outcomes import home_discovery_scope,rows_for
    owned_reads=[row for row in rows_for(state,number) if row.get('source_read')]
    rows=[row for row in owned_reads if row.get('source_role')=='content']
    result=[]
    calendar_denied=(state.turn.get('primary_required_inputs') or {}).get('calendar_read_denied',False)
    from jarvis.assistant_request_plan import RECOVERABLE_READ_INPUTS
    for family in required(state,number) if families is None else families:
        # CalendarAccess governs household/calendar knowledge. Home/forecast
        # adapters retain their existing permitted-entity admission controls;
        # this calendar flag cannot invent an actor-wide source denial.
        household_family=family in ('retained_conversation_details','household_profile',
            'development_case_status','booked_travel')
        denied=calendar_denied and (household_family or family in ('dated_calendar_content','dated_calendar_visibility'))
        relevant=[row for row in rows if row['tool'] in READERS[family]
            and (family!='development_case_status' or current_case_read(row,state))
            and not (family=='football_update' and (row.get('arguments') or {}).get('topic') not in ('update','brief'))
            and not (family=='full_league_standings' and
                (row.get('arguments') or {}).get('topic') not in ('table','standings'))
            and not (family=='live_home_states' and
                ((row.get('arguments') or {}).get('history_start') or
                 (row.get('arguments') or {}).get('history_end') or
                 isinstance(row.get('data'),dict) and 'history' in row['data']))]
        if family=='weather_forecast' and (window:=departure_day_window(state,number)):
            relevant=[row for row in relevant if forecast_matches_day(row,state,window)]
        attempted=[]
        for row in relevant:
            error=row.get('error') or {}
            if error.get('code') in RECOVERABLE_READ_INPUTS and not error.get('requires_user_answer'):continue
            attempted.append(row)
        latest=attempted[-1] if attempted else None
        proofs=[];status='pending'
        if denied:status='read_forbidden'
        elif latest is not None:
            error=latest.get('error') or {}
            data=latest.get('data') if isinstance(latest.get('data'),dict) else {}
            coverage=latest.get('coverage') if isinstance(latest.get('coverage'),dict) else {}
            records=data.get('forecasts') if family=='weather_forecast' else data.get('events') if family=='dated_calendar_content' else None
            empty_failure=(latest.get('status')=='partial' and records==[] and
                (coverage.get('failures') or family=='dated_calendar_content' and
                    (data.get('source_limitations') or coverage.get('refresh_limited'))))
            if error.get('requires_user_answer'):status='needs_user'
            elif empty_failure:status='unavailable'
            elif family=='development_case_status' and error.get('code')=='case_missing':status='unavailable'
            elif family=='full_league_standings' and not complete_league_standings(data):
                status='unavailable'
            elif family=='dated_calendar_visibility' and not calendar_visibility_observed(data):
                status='unavailable'
            elif latest.get('status') in ('ok','ok_empty','partial') and not error and latest.get('evidence_handle'):
                status='observed_partial' if latest['status']=='partial' else 'observed'
                proofs=[latest['evidence_handle']]
            elif latest.get('status') in ('unavailable','forbidden','stale'):
                status='unavailable'
        limitation=None
        if denied:limitation=('household_read_permission_denied' if household_family
            else 'calendar_read_permission_denied')
        elif latest and status not in ('observed','observed_partial'):
            limitation=(latest.get('error') or {}).get('code')
            if status=='unavailable' and not limitation:
                limitation=('incomplete_standings_rows' if family=='full_league_standings' else
                    'matching_calendar_sync_health_missing' if family=='dated_calendar_visibility' else
                    'partial_source_failure_no_records' if latest.get('status')=='partial' else 'source_'+str(latest.get('status')))
        elif family=='live_home_states' and not latest:
            discovery=next((row for row in reversed(owned_reads) if row['tool']=='home_discover'
                and row.get('status') in ('ok','ok_empty')),None)
            if (discovery and discovery['status']=='ok_empty' and not any(home_discovery_scope(discovery['arguments']))
                    and (discovery.get('coverage') or {}).get('total')==0):
                status='unavailable'
                limitation='no_permitted_entities_returned_by_catalogue'
        result.append({'family':family,'state':status,'proof_handles':proofs,
            'source_read_attempted':bool(attempted),
            'limitation':limitation,
            'content_reader_tools':(['calendar_lookup'] if family=='dated_calendar_content'
                and state.turn.get('primary_queries_enabled') else sorted(READERS[family])),
            **({'discovery_tools':['home_discover']} if family=='live_home_states' else {}),
            **({'required_reader_arguments':{'operation':'inspect'}} if family in (
                'saved_routine_state','assistant_runtime_or_settings') else {}),
            **({'required_reader_arguments':{'topic':'table'}} if family=='full_league_standings' else {}),
            **({'required_reader_arguments':{'topic':'update'}} if family=='football_update' else {})})
    return result


def case_status_ready(state):
    """A standalone status answer can use the model's own current case read."""
    goals = state.turn.get('primary_outcomes', [])
    if (not state.turn.get('development_status_selected') or len(goals) != 1
            or state.turn.get('required_user_input')):
        return False
    goal = goals[0]
    number = goal['outcome_id']
    if (goal['work_need'] != 'none' or goal['evidence_need'] != 'new_sources'
            or required(state, number) != ['development_case_status']):
        return False
    observation, = observations(state, number)
    return observation['state'] == 'observed' and any(
        state.handles.get(handle, {}).get('kind') == 'evidence'
        for handle in observation['proof_handles'])


def pending_reads(state):
    """Show APIs for the primary's own still-unread eligible input choices."""
    if not state.turn.get('primary_focus_enabled'):return []
    from jarvis.assistant_outcomes import callable_ids
    eligible=set(callable_ids(state))
    return [{'outcome_ids':[goal['outcome_id']],**{key:row[key]
                for key in ('family','content_reader_tools','discovery_tools','required_reader_arguments') if key in row}}
        for goal in state.turn.get('primary_outcomes',[]) if goal['outcome_id'] in eligible
        for row in observations(state,goal['outcome_id']) if row['state']=='pending']


def pending_schema_names(state):
    """Schema availability only; no entity, source call or permission chosen."""
    home_schemas=('home_discover','home_read') if any(row['kind']=='entity' for row in state.handles.values()) else ('home_discover',)
    schema_names={'live_home_states':home_schemas,'booked_travel':('travel_read',),
        'public_web_research':('web_open','web_search'),'saved_routine_state':('home_goal_or_routine',),
        'assistant_runtime_or_settings':('assistant_settings',),'development_case_status':('assistant_read',)}
    return list(dict.fromkeys(name for row in pending_reads(state)
        for name in schema_names.get(row['family'],())))


def complete(state,number):
    return all(row['state'] in ('observed','observed_partial') for row in observations(state,number))


def blocker(state,number):
    return any(row['state'] in ('unavailable','read_forbidden') for row in observations(state,number))


def restrict_results(state,choices):
    value=deepcopy(choices)
    actual_input=set((state.turn.get('required_user_input') or {}).get('outcome_ids',[]))
    for number,allowed in value.items():
        inputs=observations(state,number)
        if not inputs:continue
        if not all(row['state'] in ('observed','observed_partial') for row in inputs):allowed[:]=[status for status in allowed if status!='answered']
        if any(row['state']=='pending' for row in inputs):
            # A single source outage cannot finish a composite whose other
            # selected inputs have not even been checked. A genuine required
            # user answer can defer its still unavailable calls explicitly.
            allowed[:]=[status for status in allowed if status not in ('blocked','needs_user')
                or status=='needs_user' and number in actual_input and any(row['state']=='needs_user' for row in inputs)]
    return value


def validate_proofs(arguments,state):
    for item in arguments.get('outcome_results',[]):
        if item['status'] not in ('answered','blocked','needs_user'):continue
        inputs=observations(state,item['outcome_id'])
        if not inputs:continue
        allowed=restrict_results(state,{item['outcome_id']:[item['status']]})[item['outcome_id']]
        if not allowed:raise ToolError('required_input_pending','A chosen input family is still unread. Continue its actual read, or report only a genuine scoped blocker/missing input; another family cannot complete it.')
        selected=set(item['references'])
        for row in inputs:
            if row['state'] in ('observed','observed_partial') and not selected & set(row['proof_handles']):
                raise ToolError('required_input_proof_missing','Outcome '+str(item['outcome_id'])+
                    ' needs its observed '+row['family']+' proof. Choose at least one of '+
                    ', '.join(row['proof_handles'])+' in that outcome’s references, alongside its other required families. '+
                    'Another family, catalogue or archived body cannot replace that read.')
