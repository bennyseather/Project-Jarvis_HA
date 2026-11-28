"""One bounded declaration by the sole primary, without a prior work veto.

The primary chooses its own evidence/work modes and literal source selectors.
This adds no source reads, operations, permission, facts or completion credit.
"""
import json,math,time
from copy import deepcopy
from datetime import date,datetime,timedelta
from zoneinfo import ZoneInfo
from jarvis import assistant_primary as protocol
from jarvis.assistant_date_claims import WEEKDAYS,calendar_weekday_literals,explicit_next_weekday,weekday_occurrence_dates
from jarvis import assistant_primary_schema as shapes
from jarvis import assistant_queries as queries
from jarvis.assistant_protocol import ToolError

TRAVEL_MODES={
    'read_facts_and_calculate_journeys':'read_sources_and_calculate_driving_dinner_or_departure_time',
    'calculate_journeys':'calculate_or_update_driving_dinner_or_departure_time'}
FOCUSED_FACT_MODES={shapes.PROFILE:'read_profile_routines_documents_or_public_facts'}
SAVED_ROUTINE_MODE='read_saved_home_routines_or_goals'
DEPARTURE_CHECK_MODE='read_one_day_plans_forecast_and_current_contacts'
FOCUSED_QUERY_KINDS={'events':'reread_selected_appointments',
    'weekday':'one_occurrence_of_named_weekday','period':'relative_day_or_whole_period',
    'days_ahead':'upcoming_window_from_now'}
FOCUSED_WEEKDAY_OCCURRENCES={
    'upcoming_including_today':'bare_named_weekday_allow_today',
    'next':'explicit_next_weekday_strictly_after_today',
    'this_week':'explicit_current_week_weekday',
}
REOPEN_APPOINTMENT_WINDOW='reopen_previous_appointment_window'
CALENDAR_TARGET_CLARIFICATION_MODE='ask_for_the_unresolved_calendar_person_appointment_or_day'

CALENDAR_SCOPE_GUIDE='''CHECK YOUR CHOSEN CALENDAR SCOPE AGAINST THE LATEST REQUEST:
- "tomorrow" or "i morgen" selects relative_day_or_whole_period with period=tomorrow. "today" or "i dag" selects period=today. Use the host's date arithmetic, even when an earlier message discussed a weekday.
- For a newly resolved date, a bare named weekday such as "Monday" or "mandag" uses one_occurrence_of_named_weekday with bare_named_weekday_allow_today. Use explicit_next_weekday_strictly_after_today for "next Monday" or "neste mandag". If that weekday is today, the two choices differ by seven days. Use explicit_current_week_weekday only for a named day explicitly requested within the current week.
- previous_selected_reads records the previous reply's actual reads and any calendar window. Use it as context, never fresh proof. A bare person clarification such as "Mia's" keeps the earlier date while choosing whose plans. Use the exact earlier date/window if the current turn supplies only the person. A date-only follow-up changes the date of that topic and keeps the other applicable source needs. A new explicit date or subject takes precedence.
- A return to the same discussed rehearsal after another subject keeps its earlier date. Prefer reread_selected_appointments using the exact returned handles in prior_tasks. Use a new dated selector only if the newest request really changes the day. An explicit calendar date overrides the old occurrence.
- For preparation about an actual dated appointment, use read_dated_plans_or_event_preparation. A profile-only read supplies usual kit and personal facts, not an appointment. Do not drop a dated read because the early source choice named a profile.
- A dated calendar read is not a complete equipment checklist. Usual activity kit and clothing belong to household_profile. For what-to-bring or preparation, choose that additional input with the dated read when usual requirements are needed; keep current organiser instructions authoritative. A blank calendar description does not mean no equipment is needed.
- A weekend or whole-week question asks for that period. Keep one practical goal and all needed sources. Do not invent an extra goal for every read.
- member_ids selects whose appointments; source_handles selects calendar collections, not people. A named person can have appointments in a shared household calendar. Unless the user names a particular calendar, choose source_handles=[] for the available connected-calendar scope instead of assuming that person’s personal calendar is complete. An empty personal calendar does not establish absence from shared calendars.'''


def wire_contract(schema,*,focused=False,booked_travel=False):
    """Specific wire aliases; the host's original finite work modes remain."""
    value=deepcopy(schema)
    def visit(node):
        if isinstance(node,dict):
            mode=node.get('properties',{}).get('mode')
            if isinstance(mode,dict) and 'enum' in mode:
                mode['enum']=[FOCUSED_FACT_MODES.get(name,TRAVEL_MODES.get(name,name)) if focused
                    else TRAVEL_MODES.get(name,name) for name in mode['enum']]
                if focused and FOCUSED_FACT_MODES[shapes.PROFILE] in mode['enum']:
                    mode['enum'].append(shapes.RETAINED)
                    if booked_travel:mode['enum'].append(shapes.BOOKED_TRAVEL)
                mode['description']=('Driving/dinner/departure calculations only. Reading dates, birth dates, '
                    'current or future ages, school times, preparation or documents is information, not travel calculation.')
            kind=node.get('properties',{}).get('kind')
            if focused and isinstance(kind,dict) and 'enum' in kind:
                occurrence=node['properties'].get('occurrence')
                if 'weekday' in kind['enum'] and occurrence is not None:
                    occurrence['enum']=[FOCUSED_WEEKDAY_OCCURRENCES[name] for name in occurrence['enum']]
                kind['enum']=[FOCUSED_QUERY_KINDS.get(name,name) for name in kind['enum']]
            for child in node.values():visit(child)
        elif isinstance(node,list):
            for child in node:visit(child)
    visit(value)
    return value


def field_guide(schema):
    """Show each shape once; the actual complete grammar stays authoritative."""
    def resolved(node,stack=()):
        if '$ref' not in node:return node
        name=node['$ref'].removeprefix('#/$defs/')
        if name in stack or name not in schema.get('$defs',{}):raise ValueError('Invalid host field-guide reference')
        return resolved(schema['$defs'][name],(*stack,name))
    def variants(node,stack=()):
        if '$ref' in node:
            name=node['$ref'].removeprefix('#/$defs/')
            if name in stack or name not in schema.get('$defs',{}):raise ValueError('Invalid host field-guide reference')
            yield from variants(schema['$defs'][name],(*stack,name))
        elif 'oneOf' in node:
            for branch in node['oneOf']:yield from variants(branch,stack)
        else:yield node
    branches=schema.get('oneOf',[schema]);languages=[];presentations=[];modes=[];extents=[];goal_shapes=[]
    first=None
    for branch in branches:
        props=branch['properties']
        languages.extend(props['reply_language']['enum']);presentations.extend(props['requested_presentation']['enum'])
        for goals in variants(props['goals']):
            goal_shapes.append(goals)
            for slot in goals['properties'].values():
                for variant in variants(slot):
                    fields=variant['properties']
                    if first is None:first=fields
                    modes.extend(resolved(fields['mode'])['enum']);extents.extend(resolved(fields['document_extent'])['enum'])
    if all(len(goal['properties'])==1 for goal in goal_shapes):
        goal_description='Object with only goal_1.'
    elif all('goal_2' in goal['required'] for goal in goal_shapes):
        goal_description='Require goal_1 and goal_2. Use later slots for additional distinct requested outcomes.'
    else:
        goal_description=('For one requested answer, finish the goals object after goal_1. Put all sources '
            'needed for that answer in the same goal. Add another slot only for a different requested result '
            'or a required source-read predecessor. Each slot must describe its own distinct objective.')
    guide={'reply_language':list(dict.fromkeys(languages)),
        'requested_presentation':list(dict.fromkeys(presentations)),
        'goals':goal_description,
        'each_goal':{'objective':deepcopy(resolved(first['objective'])),'mode':list(dict.fromkeys(modes)),
            'calendar_query':{'$ref':'#/$defs/primary_calendar_query'},
            'document_extent':list(dict.fromkeys(extents)),
            'after_outcomes':'goal_1 uses []; later goals may name only earlier slots that are actually supplied.'},
        'wording_only_edits':'shorten/translate/simplify has exactly goal_1 with mode reword_prior_reply, query kind none and extent none; no extra goals or actions.'}
    if 'additional_inputs' in first:guide['each_goal']['additional_inputs']=deepcopy(first['additional_inputs'])
    if shapes.BOOKED_TRAVEL in modes:
        guide['booked_trip_preparation']={
            'only_for_mode':shapes.BOOKED_TRAVEL,
            'scope':'Only an actual booked itinerary or airport preparation; not other appointment preparation.',
            'sources':'Read the booked trip. Personal transport preferences need actually retained information, not general knowledge.',
            'content':'Preserve supplied driving and public-transport alternatives and check-in conditions without inventing new clock times.'}
    if DEPARTURE_CHECK_MODE in modes:
        guide['departure_check']={'mode':DEPARTURE_CHECK_MODE,'calendar_query':{'$ref':'#/$defs/primary_departure_day_query'},
            'additional_inputs':[]}
    # The full wire is still passed to generation. Copy only definitions the
    # explanatory guide actually references, including its nested fields.
    definitions=schema.get('$defs',{})
    reachable=set()
    pending=[guide]
    while pending:
        node=pending.pop()
        if isinstance(node,dict):
            if ref:=node.get('$ref'):
                name=ref.removeprefix('#/$defs/')
                if name not in definitions:raise ValueError('Invalid host field-guide reference')
                if name not in reachable:
                    reachable.add(name)
                    pending.append(definitions[name])
            pending.extend(node.values())
        elif isinstance(node,list):
            pending.extend(node)
    guide['$defs']={name:deepcopy(row) for name,row in definitions.items() if name in reachable}
    return guide


def declaration_wire(schema,choice,context):
    if choice is None:return wire_contract(schema),{},{}
    from jarvis.assistant_date_claims import calendar_date_literals
    from jarvis.assistant_primary_focus import (
        AUTO_SOURCE,BOOKED_TRAVEL_SOURCE,CALENDAR_SUBJECT_FOLLOWUP,PRIOR_APPOINTMENT_READINESS,PRIOR_CALENDAR_WINDOW,READ,TIMING,
        historical_appointment_tasks,may_refine_departure_to_booked_travel,previous_calendar_window,
        previous_departure_check,prior_appointment_handles,wire as focus_wire)
    booked_travel = choice['source_requirement'] in (AUTO_SOURCE,BOOKED_TRAVEL_SOURCE) or may_refine_departure_to_booked_travel(choice)
    wire=wire_contract(schema,focused=True,booked_travel=booked_travel)
    branches=wire['$defs']['primary_calendar_query']['oneOf']
    exact=choice['source_requirement']==PRIOR_CALENDAR_WINDOW
    if exact or choice['source_requirement']==CALENDAR_SUBJECT_FOLLOWUP:
        window=(context.get('previous_delivered_calendar_query') if exact else previous_calendar_window(context))
        if not window:
            raise ToolError('invalid_outcome','Choose a calendar scope for the current request. No previous dated window is available.')
        selector=next(row for row in branches if row['properties']['kind']['enum']==['window'])
        properties=selector['properties']
        for key,value in window.items():
            properties[key]['enum']=[value]
        if exact:
            selector['description']='The preceding checked calendar window, with the same people and calendar scope.'
            selector['required']=list(window)
            selector['properties']={key:properties[key] for key in window}
        else:
            properties['member_ids']['minItems']=1
            if 'member_ids' not in selector['required']:
                selector['required'].append('member_ids')
            selector['description']='The earlier checked dates. Choose the person named in the current request for a fresh calendar read.'
        branches[:]=[selector]
        return focus_wire(wire,choice),{},{}
    for branch in branches:
        if source_field:=branch.get('properties',{}).get('source_handles'):
            source_field['description']=('Calendar collections, not people. The EMPTY array [] is a complete valid choice: '
                'it reads available connected calendars, including shared household appointments. member_ids already chooses '
                'whose appointments. Use [] when no particular calendar is requested. A nonempty array deliberately limits '
                'coverage to those collections and can miss the person’s shared-calendar appointments.')
    request_text=context['current_user_request']
    if next_day := explicit_next_weekday(request_text):
        next_occurrence = FOCUSED_WEEKDAY_OCCURRENCES['next']
        for branch in branches:
            props = branch['properties']
            if (props['kind']['enum'] == [FOCUSED_QUERY_KINDS['weekday']]
                    and next_day in props['weekday']['enum'] and next_occurrence in props['occurrence']['enum']):
                # A named-weekday query must keep the user's written modifier.
                props['weekday']['enum'] = [next_day]
                props['occurrence']['enum'] = [next_occurrence]
    written={f'date_{number}':literal for number,literal in enumerate(calendar_date_literals(request_text),1)}
    absolute=next((branch for branch in branches if branch['properties']['kind']['enum']==['date']),None)
    if absolute is None:
        written={}
    for year_supplied in (True,False):
        references=[key for key,literal in written.items() if ('year' in literal)==year_supplied]
        if not references:continue
        selector=deepcopy(absolute)
        props=selector['properties']
        props['kind']['enum']=['written_date']
        props.pop('date')
        props['date_reference']={'type':'string','enum':references}
        selector['required'].remove('date')
        selector['required'].append('date_reference')
        if not year_supplied:
            props['year']={'type':'integer','minimum':1,'maximum':9999}
            selector['required'].append('year')
        selector['description']='Choose a date from current_written_dates. Supply the year only when it is missing there.'
        branches.append(selector)
    retained={}
    if (choice['work_repertoire'] in (READ,TIMING)
            and any(branch['properties']['kind']['enum']==['window'] for branch in branches)):
        retained={task['task_handle']:{'member_ids':task['members'],'start':task['start'],'end':task['end']}
            for task in historical_appointment_tasks(context)}
        if retained:
            branches.append({'type':'object','properties':{
                'kind':{'type':'string','enum':[REOPEN_APPOINTMENT_WINDOW]},
                'task_handle':{'type':'string','enum':list(retained)}},
                'required':['kind','task_handle'],'additionalProperties':False})
    return focus_wire(wire,choice,request_text=request_text,
        prior_event_handles=prior_appointment_handles(context,
            delivered_only=choice['source_requirement']==PRIOR_APPOINTMENT_READINESS),
        previous_departure=previous_departure_check(context)),written,retained


def prior_weekday_matches(context,weekdays):
    """Show local dates for earlier appointments that the model can reread."""
    from jarvis.assistant_primary_focus import prior_appointment_handles
    available=set(prior_appointment_handles(context))
    if not available:return []
    names={WEEKDAYS[row['weekday'].casefold()]:row['weekday'] for row in weekdays}
    zone=ZoneInfo('Europe/Oslo')
    matches={}
    for task in (context.get('prior_tasks') or [])[-4:]:
        if task.get('references_only'):continue
        for event in task.get('events',()):
            handle=event.get('handle')
            if handle not in available:continue
            try:
                start=datetime.fromisoformat(event.get('start',''))
                if start.utcoffset() is None:continue
                day=start.astimezone(zone).date()
            except (TypeError,ValueError,OverflowError):
                continue
            if name:=names.get(day.weekday()):
                matches[handle]={'weekday':name,'local_date':day.isoformat(),'event_handle':handle}
    return list(matches.values())


def decode_modes(raw,wire,original,*,additional_inputs=None,governed_choices=None,written_dates=None,retained_windows=None):
    queries.validate_declaration(raw,wire)
    value=deepcopy(raw);reverse={alias:name for name,alias in TRAVEL_MODES.items()}
    if governed_choices is not None:
        from jarvis.assistant_governed_operations import decode_wire_modes
        decode_wire_modes(value,governed_choices)
    if additional_inputs is not None:
        for key in sorted(value['goals'],key=lambda item:int(item.split('_')[-1])):
            additional_inputs.append(value['goals'][key].pop('additional_inputs'))
        reverse.update({alias:name for name,alias in FOCUSED_FACT_MODES.items()})
        reverse[shapes.RETAINED]=shapes.PROFILE
        reverse[shapes.BOOKED_TRAVEL]=shapes.PROFILE
        reverse[SAVED_ROUTINE_MODE]=shapes.PROFILE
        reverse[shapes.CALENDAR_VISIBILITY]=shapes.CALENDAR
        reverse[DEPARTURE_CHECK_MODE]=shapes.CALENDAR
        reverse[CALENDAR_TARGET_CLARIFICATION_MODE]='answer_from_dialogue_or_ask'
        query_reverse={alias:name for name,alias in FOCUSED_QUERY_KINDS.items()}
        occurrence_reverse={alias:name for name,alias in FOCUSED_WEEKDAY_OCCURRENCES.items()}
        for item in value['goals'].values():
            query=item['calendar_query'];query['kind']=query_reverse.get(query['kind'],query['kind'])
            if query['kind']=='weekday' and 'occurrence' in query:
                query['occurrence']=occurrence_reverse[query['occurrence']]
            if query['kind']=='written_date':
                literal=written_dates[query.pop('date_reference')]
                year=literal['year'] if 'year' in literal else query.pop('year')
                try:query['date']=date(year,literal['month'],literal['day']).isoformat()
                except ValueError:
                    raise ToolError('invalid_value','The selected year does not contain the written day and month. '
                        'Choose a valid year for that date. No calendar read ran.',status='conflict') from None
                query['kind']='date'
            if query['kind']==REOPEN_APPOINTMENT_WINDOW:
                item['calendar_query']={'kind':'window',**deepcopy(retained_windows[query['task_handle']])}
    observed=[raw['goals'][key]['mode'] for key in sorted(value['goals'],key=lambda item:int(item.split('_')[-1]))]
    for item in value['goals'].values():
        item['mode']=reverse.get(item['mode'],item['mode'])
    normal,modes=shapes.normalize_fact_modes(value,original)
    return normal,modes,observed

DIRECT_RULES='''DIRECT PRIMARY DECLARATION:
Choose the current request's complete useful outcomes together. There is no earlier current_primary_contract, source_requirement or needed_work decision to obey. An old goal/contract is reference history, never a task or obligation now.
The two driving/dinner/departure mode names are literal: they only request real-world travel or meal scheduling. A future age, birthday, date calculation or guide/calendar read does not use either travel mode.
An objective names what the user wants established or done; it is not a completed-answer sentence and it does not assert that work has already happened. One practical information question normally needs one goal even when several sources are needed. Do not make extra birthday/identity/profile goals to answer a person's plans. A governed change that needs a source first has a separate typed read predecessor. Keep truly independent requests separate, including a full guide read followed by a calendar check.
Use source-reading modes for current household facts, actual appointments, current weather/news and requested local documents. Unknown prompt values and a field index do not establish absence or lack of access. Read the relevant source; the directory advertises fields rather than their values. A source-reading goal may combine calendar, profile, home and weather tools when relevant. Before-leaving advice should connect actual plans, current contacts and the requested forecast; a current open contact is not a prediction of its state tomorrow. A household-wide question includes all visible members; a clear single-person follow-up retains that person.
Use change for an introduction, a supplied preference save under the approved learning policy, a new appointment proposal, revision or explicit confirmation of its delivered unsaved review. Such supplied inputs do not by themselves require a separate source-reading goal. An unknown person can be established by the actual governed tool's missing-person question; a subsequent bare name continues that same purpose with the original statement. Recalling a preference is a fact read. A planning question or numerical input is not a preference to save.
For a new dinner-and-both-drives calculation use the timing mode, with source reading if appointments must be checked. A supplied missing duration continues the typed calculation using calculate_journeys. Neither asks for governed work. Do not add a change goal to a question merely because it concerns future plans. A separate explicitly requested save/action stays separate and subject to all permission and receipt checks.
Shorten/translate/simplify edits only the previous supported reply, using the single reword_prior_reply goal and no new action. A new factual follow-up requires a fresh appropriate read, even if an old answer contains the value. A named weekday is a weekday selector, not your converted literal date. Usual kit/routines do not prove an appointment on that date. A school-related boundary needs school routines as well as calendar facts; a weekend question must correct an after-school premise.
Choose language from the newest request: Norwegian is consistent Bokmal unless Nynorsk is explicitly requested; a wording-only edit or bare clarification keeps the previous language. A new English question returns to English. Return only the one finite declaration. No source read or operation happens in this step.'''


def frames(context,schema,choice=None):
    wire,written_dates,retained_windows=declaration_wire(shapes.fact_schema(shapes.prompt_contract(schema)),
        choice,context)
    from jarvis.assistant_native_wording import DEPENDENCIES
    rules=shapes.INSTRUCTION+'\n'+DIRECT_RULES+protocol.FACT_RULES+DEPENDENCIES
    # These are fixed technical mode tokens in our authored instructions,
    # never transformations or classifications of user/source text.
    for semantic,alias in sorted(TRAVEL_MODES.items(),key=lambda item:len(item[0]),reverse=True):
        rules=rules.replace(semantic,alias)
    if choice is not None:
        for semantic,alias in FOCUSED_FACT_MODES.items():rules=rules.replace(semantic,alias)
        rules=rules.replace('Today/tomorrow use period; named weekdays use weekday and host clock arithmetic.',
            'Today/tomorrow use '+FOCUSED_QUERY_KINDS['period']+'; named weekdays use '+
            FOCUSED_QUERY_KINDS['weekday']+' and host clock arithmetic.')
        rules=rules.replace('date is only an explicit date, never your conversion of relative words.',
            'Use date for an explicit date or the exact earlier checked date the current request continues. '
            'Use the named weekday or period selectors for current relative words.')
    reference=shapes.reference(context,include_documentation=choice is not None)
    reconsider=False
    if choice is not None:
        from jarvis.assistant_primary_focus import (
            ALLOWED,AUTO_SOURCE,BOOKED_TRAVEL_SOURCE,CALENDAR_SERIES_SCOPE,CALENDAR_SOURCE,CALENDAR_SUBJECT_FOLLOWUP,CONVERSATIONAL_IDENTITY,
            DATED_SOURCES,DEPARTURE_SOURCE,DIRECTED,DOCUMENT_SOURCE,NO_CURRENT_REVIEW,TIMING,
            PRIOR_APPOINTMENT_FACT,PRIOR_APPOINTMENT_READINESS,PRIOR_APPOINTMENT_TIMING,PRIOR_APPOINTMENT_TOPIC,
            PRIOR_CALENDAR_WINDOW,PRIOR_MEAL_INPUT,PRIOR_REPLY_SOURCE,PROFILE_SOURCE,READ,ROUTINE_SOURCE,SERIES_ACK_SCOPE,STANDALONE_SOCIAL,
            advisory_read_source,continues_departure_check,independent_reads,may_choose_departure_check,
            may_clarify_calendar_target,may_refine_calendar_journey,may_refine_departure_to_booked_travel,
            pending_meal_followup,previous_departure_check,SOURCE_WIRE,
            read_only_rewrite_hint,
        )
        work=choice['work_repertoire']
        source=choice['source_requirement']
        contract=deepcopy(choice)
        reconsider=read_only_rewrite_hint(choice)
        if may_clarify_calendar_target(choice):
            rules=('When the current calendar question leaves a necessary person, appointment or day genuinely '
                'unresolved, choose '+CALENDAR_TARGET_CLARIFICATION_MODE+' for one question, with calendar_query kind '
                'none and additional_inputs=[]. If two prior appointments plausibly match the reference, ask which '
                'one. Keep the target when it is clear. A request to find the next occurrence uses a dated read. ')+rules
        if reconsider:
            rules+=(' The current_reply_work_contract records your own wording goal and language for the literal newest '
                'request. Keep that choice when it matches. A request such as “på norsk” asks for translate with the chosen '
                'Norwegian target. Use shorten for fewer words and simplify for plainer wording. Keep the delivered reply’s '
                'language for those edits unless a target was requested. You can revise your choice if the literal newest '
                'request has a different goal. A question about when an appointment ends needs its dated calendar fact '
                'and the current question’s language.')
        else:
            rules+=(' Your small current_reply_work_contract is your own current language/presentation/work choice, '
                'not a source requirement, fact or permission.')
        reference['current_reply_work_contract']=contract
        rules+=(' Declare the actual requested goals in its available slots. '
            'The flexible work repertoire never obliges you to invent both kinds. '
            'To locate a saved appointment for a preview or a reminder, select its specific find_* mode with a dated '
            'calendar_query in the same goal. Supplied preferences, introductions and pending revisions use change_* '
            'with query kind none. Use document extent none for a change. '
            'Where additional inputs are offered, select them in this SAME declaration for each outcome. Choose weather_forecast or live_home_states '
            'when needed. Current home state needs home_read with a discovered entity handle and no history bounds. '
            'Select full_league_standings for a request for the full league table, '
            'including a standings follow-up after a team update, and choose table presentation. Use the no-appointment '
            'read_profile_routines_documents_or_public_facts mode for football too, with calendar_query kind none. '
            'It needs football_read topic=table; a match/news briefing cannot supply the full table. Use [] for ordinary personal/memory/document/general facts, wording edits '
            'and supplied operations. The calendar_query itself already chooses required calendar content; never duplicate '
            'that choice in additional_inputs. A house check before leaving combines plans, live contacts and the '
            'target-day forecast. A follow-up about what is still needed for the discussed appointment uses its '
            'preparation facts and reported readiness. Use extra sources only if the new request needs them. '
            'To explain weather impact on a person’s appointment, select both its real calendar query and weather_forecast. '
            'A prior answer is conversation context, not a fresh appointment/weather/home read. Current contacts are current '
            'readings, not predictions for tomorrow; local weather does not establish destination weather or outdoor activity. '
            'If an individual person or relevant day is genuinely unresolved, use a '
            'dialogue clarification; do not substitute today or all members. '
            'When the user supplies only the missing person, including a possessive name, retain the day already supplied. '
            'Plans this weekend or the following week are dated calendar reads even after a usual school-hours answer. '
            'For a next upcoming appointment without a stated date, use upcoming_window_from_now so later today is included. '
            'An after-school scheduling question needs dated appointments as well as the usual school boundary; a profile '
            'read alone cannot establish whether anything is scheduled. '
            'Why a named expected appointment is missing on a date uses check_expected_appointment_and_calendar_sync. '
            'Choose the actual date and calendar lookup. State the relevant mirror refresh result separately from '
            'the events returned in Home Assistant, and keep the upstream cause unknown. '
            'What someone mentioned or currently prefers uses read_retained_conversation_details and a matching memory_search. '
            'A profile directory is not a search of retained conversation. '
            'Opening the literal public URL uses web_open, with no web search when asked to use only that page. '
            'Inspect saved goals or learned routines with home_goal_or_routine operation=inspect. If asked to use a saved goal, '
            'select its actual returned goal_handle for action_proposal. A personal profile cannot supply that handle. '
            'These choices add no reads or permissions. You must choose and execute the actual reads and select their proofs.')
        if work in DIRECTED:
            rules+=(' Your standalone operation has one goal. Any needed dated lookup belongs to that goal. '
                'Do not turn discovery, choosing the target or reviewing the draft into separate user outcomes.')
        if source==PRIOR_MEAL_INPUT:
            reference['current_meal_followup']=pending_meal_followup(context)
            rules+=(' Continue the unfinished dinner calculation with the missing journey duration the user just gave. '
                'Use one '+TRAVEL_MODES['calculate_journeys']+' goal, calendar_query kind none and '
                'additional_inputs=[]. Use update_meal_plan with the current plan handle, the missing leg and the '
                'user’s exact duration quote. No separate appointment search or stored change is requested.')
        elif work==TIMING:
            rules+=(' Preparation and departure timing for the same appointment are one practical outcome. '
                'Use one timing goal and one calendar query for that appointment. The same calendar read '
                'supplies its preparation and the event for the journey calculation. Use the calendar member '
                'the user named. The single calculation uses additional_inputs=[]. For an independently requested '
                'forecast or home check, choose the separate-outcomes work contract.')
        elif may_refine_calendar_journey(choice):
            rules+=(' Your earlier dated calendar choice is provisional about timing. If the user also asks '
                'when to leave for that appointment or whether the meal and drives fit, choose '
                'read_sources_and_calculate_driving_dinner_or_departure_time on one goal with the dated '
                'calendar query and additional_inputs=[]. For preparation alone, reading the appointment time '
                'or checking what is ready before leaving, use the ordinary dated read.')
        if independent_reads(choice) and source==ROUTINE_SOURCE:
            rules+=(' Keep the chosen routine inspection on its own '+SAVED_ROUTINE_MODE+' goal. '
                'Give each other independently requested answer its own source choices and preserve their requested order.')
        elif independent_reads(choice):
            rules+=(' Your read_answer_scope requests separate answers. Give each requested read its own goal and '
                'source selectors, regardless of your early source hint. For a complete guide followed by a dated '
                'plans check, the guide goal has full_document and no calendar query. The plans goal uses '
                +shapes.CALENDAR+' with the requested day and person, document_extent none and after_outcomes [1]. '
                'A calendar health check reports connectivity only.')
        elif advisory_read_source(choice):
            if source!=CALENDAR_SOURCE:
                rules+=' Your first informational source choice was a hint. Reconsider it against the whole newest request.'
            rules+=(' A single requested update has one objective, including when its answer contains several facts. '
                'Use multiple goals when the user asks for independent results, such as both a complete guide '
                'and a separate calendar check. Choose the sources needed for the actual request.')
        elif source==DOCUMENT_SOURCE and work==READ:
            rules+=(' Use the selected document and its requested extent in one goal. Keep any other independent '
                'requested reads as separate goals with their own source selectors.')
        elif source!=AUTO_SOURCE:
            rules+=(' Your chosen source_requirement belongs to one requested outcome. Select its actual scope '
                'using the earlier appointment references when relevant, and add genuinely needed complementary inputs.')
        if source in DATED_SOURCES:
            rules+=(' You selected an actual dated calendar read. Keep its calendar query on the relevant outcome, '
                'including when the same answer also needs weather or current contacts. A profile-only read cannot '
                'supply a dated appointment or its preparation.')
        prior_departure=previous_departure_check(context)
        if continues_departure_check(choice):
            reference['previous_read_topic']=SOURCE_WIRE[DEPARTURE_SOURCE]
            rules+=(' You selected a continuation of the prior house check. Choose '+DEPARTURE_CHECK_MODE+
                ' for the one newly requested day. That choice keeps the calendar, forecast and current contacts '
                'together. Reread those sources and use additional_inputs=[].')
        elif may_choose_departure_check(choice,prior_departure):
            rules+=(' The preliminary source choice is advisory. Choose '+DEPARTURE_CHECK_MODE+
                ' for a house check before leaving on one day. It selects that day’s calendar, home-area forecast '
                'and current contacts together, so use additional_inputs=[]. A whole-week agenda or preparation '
                'for an appointment uses the ordinary dated calendar mode and its actual selector.')
            if may_refine_departure_to_booked_travel(choice):
                rules = ('For the current declaration, treat the preliminary house-check choice as a hint. '
                    'A booked itinerary or its airport briefing uses '+shapes.BOOKED_TRAVEL+
                    ' with calendar_query kind none. Choose the actual scope of the newest request. ')+rules
            if prior_departure:
                reference['previous_read_topic']=SOURCE_WIRE[DEPARTURE_SOURCE]
                rules+=(' When a short follow-up only names a new day for the previous house check, keep its '
                    'three source needs and select that one new day. Reread the current sources. When the '
                    'newest request changes the topic, choose the appropriate ordinary read.')
        elif source==DEPARTURE_SOURCE:
            rules+=(' Keep the dated calendar, forecast for that date and current contacts together in the '
                'departure outcome. A named day on this topic selects its one weekday occurrence, not a week '
                'window or a previously checked day. '
                'If this is one of several independent answers, select weather_forecast and live_home_states '
                'as additional inputs on that dated outcome. Use current contact state as a check before leaving, '
                'not a prediction of its state on the departure date.')
        if source==CALENDAR_SERIES_SCOPE:
            from jarvis.assistant_governed_operations import calendar_write_scope
            acknowledgement=choice.get('read_answer_scope')==SERIES_ACK_SCOPE
            write_scope=calendar_write_scope(acknowledgement=acknowledgement)
            reference={'current_user_request':context['current_user_request'],'conversation':[],
                'current_reply_work_contract':deepcopy(choice),'calendar_write_scope':write_scope,
                'prior_series_explanation':(context.get('last_answer') or {}).get('calendar_series_scope_selected') is True}
            rules+=(' Your scope explanation is a dialogue goal with no source query, preview or confirmation. '
                +write_scope['reply_scope'])
        elif source==PRIOR_REPLY_SOURCE:
            rules+=(' Explain the delivered reply and its actual basis. A question about why you said something is '
                'not a search for a newly retained preference or instruction to repair anything.')
        elif source==PRIOR_APPOINTMENT_TOPIC:
            rules+=(' Use one dialogue goal for the historical appointment topic in this chat. Use the selected '
                'prior_tasks as historical context or inspect them with assistant_context if needed. The task can '
                'establish what you were preparing for. It supplies no current calendar, venue or travel proof.')
        elif source==PRIOR_APPOINTMENT_TIMING:
            rules+=(' Reopen the exact selected appointment window and use a returned occurrence to calculate '
                'the departure time. A read of the calendar alone cannot calculate when to leave. Ask only for '
                'a missing route input if the fresh evidence cannot support that calculation.')
        elif source==PRIOR_APPOINTMENT_FACT:
            # Focus already established a read of a selected occurrence. The
            # full declaration grammar and source references still apply.
            rules=('You are Jarvis. Declare the outcomes requested in the newest user message. '
                'Use the conversation to resolve its references and keep your selected language and presentation. '
                'Combine facts needed for one practical answer in one goal. Choose its supporting sources '
                'and any complementary inputs yourself. A declaration alone performs no read or operation. '
                'Use the actual organiser notes for this occurrence and only compatible household defaults. '
                'A different person or newly requested date needs its own current calendar query. '
                'Reread the exact selected occurrence for the requested fact. Select its returned event '
                'reference even if the preceding reply was shortened. Keep the occurrence’s original date.')
        elif source==PRIOR_CALENDAR_WINDOW:
            rules+=(' Recheck the exact previous people, calendar sources and dates. Compare the earlier listing '
                'with the result of the fresh calendar lookup. A missing entry alone establishes no cancellation or cause.')
        elif source==CALENDAR_SUBJECT_FOLLOWUP:
            rules+=(' Read the previous checked calendar window for the person or people the user now names. '
                'Use the offered start and end, choose their member IDs, and run calendar_lookup for fresh proof. '
                'The previous person’s appointments and preparation details do not carry over.')
        elif source==PRIOR_APPOINTMENT_READINESS:
            rules+=(' Your readiness report is for the occurrence selected in the last delivered reply. '
                'Use the offered reread_selected_appointments reference in the readiness review goal. '
                'Reread that occurrence before previewing the reported item. Review does not confirm or save it.')
        elif source==CONVERSATIONAL_IDENTITY:
            rules+=(' Use only the current conversational speaker evidence. If neither a voice match nor an '
                'introduction identifies the speaker, ask their name. This does not grant authority.')
        elif source==STANDALONE_SOCIAL:
            reference={'current_user_request':context['current_user_request'],'conversation':[],
                'current_reply_work_contract':deepcopy(choice)}
            rules+=(' Declare one dialogue goal for the current greeting, thanks or farewell, without a source or operation.')
        elif source==NO_CURRENT_REVIEW:
            reference={'current_user_request':context['current_user_request'],'conversation':[],
                'current_reply_work_contract':deepcopy(choice)}
            rules+=(' Declare one dialogue goal to explain the current proposal review status or clarify the go-ahead. '
                'Use calendar query kind none and no operation.')
        elif source==PROFILE_SOURCE:
            rules+=(' Your earlier profile choice is provisional between usual information and actual dated plans. '
                'Choose the final fact mode from the current request. A new date, relative day or a reference to a '
                'discussed appointment can require the dated calendar mode and its exact selector. '
                'Select household_profile as an additional input only for personal or routine facts alongside another required source.')
    if choice is not None and source in (AUTO_SOURCE,BOOKED_TRAVEL_SOURCE):
        rules+=(' Select '+shapes.BOOKED_TRAVEL+' for a requested booked itinerary or its airport preparation, '
            'with calendar_query kind none. For other questions, choose the facts or dialogue the user asked for. '
            'A football update uses the update reader, and a full standings input is for a requested table.')
    if choice is not None and not reconsider:
        from jarvis.assistant_governed_operations import INSTRUCTIONS
        # These substitutions are only within the authored model guidance.
        rules=rules.replace('A governed change that needs a source first has a separate typed read predecessor.',
            'A find_* appointment preview keeps its required dated lookup in the same goal.')
        rules=rules.replace('change requests a stored action','A specific change_* mode requests a stored action')
        rules=rules.replace('uses change under that already approved policy','uses change_save_new_detail under that already approved policy')
        rules=rules.replace('Revising it uses change','Revising it uses change_revise_unsaved_calendar_draft')
        rules=rules.replace('its delivered review is also change','its delivered review uses change_confirm_reviewed_proposal')
        rules=rules.replace(
            'Use change for an introduction, a supplied preference save under the approved learning policy, a new appointment proposal, revision or explicit confirmation of its delivered unsaved review.',
            'Use change_speaker_context for an introduction, change_save_new_detail for a supplied new preference, '
            'change_create_calendar_draft for a new proposal, change_revise_unsaved_calendar_draft for an unsaved revision, '
            'and change_confirm_reviewed_proposal for explicit confirmation of its delivered review.')
        rules=rules.replace(
            'Creating a supplied new appointment or revising a pending draft is change with calendar_query none.',
            'Creating a supplied new appointment uses change_create_calendar_draft; revising a pending draft uses '
            'change_revise_unsaved_calendar_draft. Both use calendar_query none.')
        rules=rules.replace(
            'read_facts_and_change needs an actual new source read before that change.',
            'The selected find_* mode requires its actual dated source read before the preview.')
        rules=rules.replace(
            'Finding an unknown SAVED appointment to modify can need read_facts_and_change plus a calendar query.',
            'Use the specific find_* mode and its dated calendar query for a saved appointment preview. '
            'Choose the exact occurrence returned by that read.')
        if 'governed_operation' in ALLOWED[work]:
            rules+=INSTRUCTIONS
    feedback=context.get('declaration_validation_feedback') or {}
    if feedback.get('code')=='invalid_outcome':
        rules='Repair the preceding declaration: '+str(feedback.get('message',''))+'\n'+rules
    instruction=(rules+
        '\nONE-COPY FIELD GUIDE (the supplied response grammar enforces the complete bounds) '+
        json.dumps(field_guide(wire),ensure_ascii=False,separators=(',',':')))
    if choice is not None and source not in (CALENDAR_SERIES_SCOPE,STANDALONE_SOCIAL):
        today=None
        if clock:=context.get('trusted_now'):
            today=datetime.fromisoformat(clock).date()
            tomorrow=today+timedelta(days=1)
            reference['clock_relative_days']={'today':today.isoformat(),'tomorrow':tomorrow.isoformat()}
        if written_dates:
            reference['current_written_dates']=written_dates
            instruction+=(' To search the date written in the newest request, choose kind written_date and its '
                'date_reference from current_written_dates. Supply an unstated year from context. A correction '
                'uses the newly selected date reference. The date selector remains for a resolved day from other context.')
        if retained_windows:
            instruction+=(' For an appointment in prior_tasks marked references_only, choose kind '
                'reopen_previous_appointment_window with its task_handle to check the same dated window and members. '
                'Use that choice for an implicit return to the discussed appointment, not when the user specifies a new '
                'person or date. The historical task cannot supply current facts or event handles. Execute the fresh '
                'calendar_lookup; use its actual appointment in any requested journey calculation. A new departure time '
                'for this restored appointment uses read_sources_and_calculate_driving_dinner_or_departure_time with '
                'that window in the same goal.')
        if weekdays:=calendar_weekday_literals(context['current_user_request']):
            reference['current_written_weekdays']=weekdays
            if today is not None:
                reference['clock_named_weekday_candidates']=[
                    {'weekday':row['weekday'],**{
                        FOCUSED_WEEKDAY_OCCURRENCES[occurrence]:day
                        for occurrence,day in weekday_occurrence_dates(today,row['weekday']).items()}}
                    for row in weekdays]
            if source in (CALENDAR_SOURCE,PRIOR_APPOINTMENT_FACT) and (earlier:=prior_weekday_matches(context,weekdays)):
                reference['prior_appointment_weekday_matches']=earlier
                instruction+=(' If the newest request returns to one of prior_appointment_weekday_matches, '
                    'choose reread_selected_appointments with its event handle. These are earlier dates. '
                    'If the request changes the day, use the new date choice and make a fresh dated read.')
            instruction+=(' When resolving a new date from a written weekday, copy the weekday from '
                'current_written_weekdays and select its occurrence in the weekday query. The clock weekday '
                'candidates show the calculated dates for those choices. For a return '
                'to an earlier appointment, a matching weekday can describe its existing date.')
        instruction+='\n'+CALENDAR_SCOPE_GUIDE
    return protocol.dialogue_frames(instruction,reference)


def declare(provider,context,schema,timeout_seconds,context_tokens):
    if not isinstance(context,dict) or not isinstance(context.get('current_user_request'),str):
        raise ValueError('The literal primary request context is required')
    if type(context_tokens) is not int or context_tokens!=16384:
        raise ValueError('The direct primary request requires its approved 16K context')
    if type(timeout_seconds) not in (int,float) or not math.isfinite(timeout_seconds) or timeout_seconds<=0:
        raise ValueError('A finite positive declaration allowance is required')
    started=time.monotonic()
    output=shapes.contract(schema,context['primary_calendar_query_schema'],bool(context.get('last_answer')))
    choice=None;first={};focus_bytes=None
    if getattr(provider,'assistant_primary_focus',False):
        from jarvis import assistant_primary_focus as focus
        if timeout_seconds<=.1:raise TimeoutError('No focus allowance remains')
        choice,first,focus_bytes=focus.choose(provider,context,timeout_seconds,context_tokens)
        output=focus.restrict(output,choice,previous_language=context.get('previous_primary_reply_language'))
    remaining=timeout_seconds-(time.monotonic()-started)
    if remaining<=.1:raise TimeoutError('The shared declaration allowance expired')
    original=shapes.fact_schema(output)
    wire,written_dates,retained_windows=declaration_wire(original,choice,context)
    if choice is not None:
        from jarvis.assistant_required_inputs import from_primary_choices
    raw,result,size=protocol.invoke(provider,frames(context,output,choice),wire,
        seconds=min(12,remaining),tokens=700,context_tokens=context_tokens)
    additional=[] if choice is not None else None
    governed=[] if choice is not None else None
    normal,modes,wire_modes=decode_modes(raw,wire,original,additional_inputs=additional,
        governed_choices=governed,written_dates=written_dates,retained_windows=retained_windows)
    declaration,selectors=shapes.normalize(normal,output,context['primary_query_validator'])
    departure_selected=DEPARTURE_CHECK_MODE in wire_modes
    calendar_target_clarification=CALENDAR_TARGET_CLARIFICATION_MODE in wire_modes
    if choice is not None:
        focus.check(declaration,selectors,choice,governed,
            clarifying_calendar_target=calendar_target_clarification,
            booked_travel_selected=shapes.BOOKED_TRAVEL in wire_modes)
    if choice is not None:
        from jarvis.assistant_primary_focus import DEPARTURE_SOURCE,PROFILE_SOURCE,ROUTINE_SOURCE,SOURCE_INPUTS,advisory_read_source,independent_reads
        from jarvis.assistant_required_inputs import validate_for_goals
        source=choice['source_requirement']
        bind_source=not independent_reads(choice)
        required_inputs=from_primary_choices(additional,selectors,profile_input=focus.may_select_profile_input(choice))
        for mode,required in zip(wire_modes,required_inputs):
            if mode==shapes.CALENDAR_VISIBILITY:required.append('dated_calendar_visibility')
            if mode==shapes.RETAINED:required.append('retained_conversation_details')
            if mode==shapes.BOOKED_TRAVEL:required.append('booked_travel')
            if mode==SAVED_ROUTINE_MODE:required.append(ROUTINE_SOURCE)
            if mode==DEPARTURE_CHECK_MODE:required.extend(SOURCE_INPUTS[DEPARTURE_SOURCE])
        selected_inputs=SOURCE_INPUTS.get(source,()) if bind_source and source!=DEPARTURE_SOURCE else ()
        if selected_inputs and source==PROFILE_SOURCE:
            # The generic fact mode can inherit the profile hint. An explicit
            # main source, document extent or dialogue choice supersedes it.
            profile_mode = FOCUSED_FACT_MODES[shapes.PROFILE]
            first_goal = declaration['goals'][0]
            if selectors[0]['kind']!='none' or (advisory_read_source(choice) and (
                    wire_modes[0]!=profile_mode or required_inputs[0] or first_goal['document_extent']!='none')):
                selected_inputs=()
        required_inputs[0].extend(family for family in selected_inputs if family not in required_inputs[0])
        if source==DEPARTURE_SOURCE and not bind_source:
            needed={'dated_calendar_content',*SOURCE_INPUTS[DEPARTURE_SOURCE]}
            if not any(needed<=set(families) for families in required_inputs):
                raise ToolError('invalid_required_inputs','Keep the calendar, forecast and current contacts together '
                    'on your selected departure outcome. No read ran.')
        if source==ROUTINE_SOURCE and not any(ROUTINE_SOURCE in families for families in required_inputs):
            raise ToolError('invalid_required_inputs','Keep the selected saved-routine inspection on a source-reading goal. No read ran.')
        validate_for_goals(declaration['goals'],required_inputs)
    return declaration,{'same_primary':True,'declaration_kind':'reply_work_focused_primary' if choice else 'direct_single_primary',
        'goals':len(declaration['goals']),'seconds':round(time.monotonic()-started,4),
        'prompt_tokens':first.get('prompt_eval_count',0)+result.get('prompt_eval_count',0),
        'output_tokens':first.get('eval_count',0)+result.get('eval_count',0),
        'operations_dispatched':0,'primary_calendar_query_definitions':selectors,
        'fact_source_wire_modes':modes,'direct_wire_modes':wire_modes,'declaration_envelope_bytes':size,
        **({'primary_reply_work_contract':choice,'focus_envelope_bytes':focus_bytes,'focus_source_reads':0,
            'focus_proof_credit':0,'primary_reply_language_wire_choice':first['primary_reply_language_wire_choice'],
            'primary_required_input_families':required_inputs,'primary_governed_choices':governed,
            'primary_calendar_target_clarification_selected':calendar_target_clarification,
            'primary_departure_check_selected':departure_selected} if choice is not None else {}),
        'extra_inferences_for_scope':0,'shared_declaration_seconds':timeout_seconds,
        'native_primary_history_messages':len(context.get('conversation') or [])}
