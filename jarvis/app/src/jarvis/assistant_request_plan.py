"""Primary-declared request obligations; no text parsing or source selection."""
from jarvis.assistant_protocol import ToolError
from copy import deepcopy
from datetime import datetime

LANGUAGES=('en-GB','nb-NO','nn-NO')
RECOVERABLE_READ_INPUTS={'unknown_handle','wrong_reference_type','section_ambiguous','invalid_cursor',
    'document_changed','invalid_interval','calendar_interval_required','appointment_discovery_required',
    'tool_schema_loaded','invalid_type','invalid_value','invalid_union','unknown_argument',
    'missing_argument','invalid_length','invalid_number','invalid_time','invalid_calendar_date','result_requires_narrowing'}


def resolve_plan_language(plan,previous_language):
    """Resolve only the primary's explicit keep-language selection."""
    resolved=deepcopy(plan)
    if resolved.get('reply_language')=='same_as_previous':
        if previous_language not in LANGUAGES:raise ToolError('previous_language_missing','No previous primary-selected reply language exists')
        resolved['reply_language']=previous_language
    return resolved


def reply_presentation_instruction(plan):
    """Render only the primary's explicit format choice, never parse a request."""
    value=plan.get('requested_presentation') if isinstance(plan,dict) else None
    rules={'none':'Use natural connected prose for this answer.',
        'table':'Deliver the requested complete table, with a separate row for every source record in scope. A highlights paragraph is not a full table.',
        'list':'Deliver the requested complete list; retain each distinct relevant item.',
        'shorten':'Substantially shorten the preceding reply; keep its necessary facts and source qualifications.',
        'translate':'Translate the preceding reply into your selected language; keep its facts and qualifications.',
        'simplify':'Explain the preceding reply in plainer language; preserve its facts and qualifications.'}
    return ('PRIMARY-SELECTED PRESENTATION '+value+': '+rules[value]) if value in rules else ''


def permitted_reply_types(plan,observations):
    presentation=plan.get('requested_presentation') if isinstance(plan,dict) else None
    if presentation is None:return ['answer','ask_user','shorten','translate','simplify','list','table']
    selected='answer' if presentation=='none' else presentation
    allowed=[selected,'ask_user']
    if any(row['read_status']=='blocked' for row in progress(plan,observations)) and 'answer' not in allowed:
        allowed.append('answer')
    return allowed


def reply_language_instruction(plan):
    """Render the primary's typed language choice; never classify user text."""
    language=plan.get('reply_language') if isinstance(plan,dict) else None
    instructions={'en-GB':'Write the final answer entirely in natural British English.',
        'nb-NO':'Write the final answer in natural written Norwegian Bokmål; use consistent Bokmål rather than mixing written standards.',
        'nn-NO':'Write the final answer in natural written Norwegian Nynorsk, as requested.'}
    if language not in instructions:return ''
    return ('PRIMARY-SELECTED REPLY LANGUAGE '+language+': '+instructions[language]+
        ' This is the language you chose for the current request. Preserve proper names. '
        'The language of source titles, translations and earlier answers does not change this selected reply language.')


def plan_schema(read_tools,previous_language=None,work_tools=None):
    objective={'type':'string','minLength':1,'maxLength':240,
        'description':'The user endpoint to answer or accomplish, preserving subject/date/context. Do not replace it with a lookup step: deciding whether dinner AND journeys fit is more than reading appointments. Source reads are steps towards the outcome.'}
    source_tools=[name for name in read_tools if name!='docs_read']
    alternatives={'type':'array','maxItems':8 if source_tools else 0,
        'items':{'type':'string',**({'enum':source_tools} if source_tools else {})},
        'description':'Alternative NEW source reads actually needed for this outcome. Use [] when supplied fresh context suffices. A format-only shortening/translation/simplification normally uses [] and the previous answer reference: its same sources are reread automatically. Do not declare speculative extra searches. A non-document source never requires a document extent.'}
    def part(tools,extent):
        row={'type':'object','properties':{'objective':objective,'read_tools':tools,
            'document_extent':{'type':'string','enum':extent}},
            'required':['objective','read_tools','document_extent'],'additionalProperties':False}
        if work_tools is not None:
            row['properties']['work_tools']={'type':'array','maxItems':6,
                'items':{'type':'string','enum':work_tools},
                'description':'Only required combined calculations or governed operations after reading. Source lookups belong in read_tools, not here. Choose [] when a read already supplies the complete answer, such as a saved travel brief. These are intended steps, not permission or automatic execution. Dinner feasibility needs plan_between_events or update_meal_plan; requested changes need their preview/action tool.'}
            row['required'].append('work_tools')
        return row
    branches=[part(alternatives,['none'])]
    if 'docs_read' in read_tools:
        branches.append(part({'type':'array','minItems':1,'maxItems':1,
            'items':{'type':'string','enum':['docs_read']},
            'description':'Read the requested document. Other outcomes belong in separate parts.'},
            ['selected_excerpt','full_document']))
    return {'type':'object','properties':{
        'reply_language':{'type':'string','enum':(['same_as_previous'] if previous_language in LANGUAGES else [])+list(LANGUAGES),
            'description':'Choose the language for the current reply. When available, choose same_as_previous for a format-only edit or a brief day/place/activity-name clarification, even if the activity title is Norwegian. English full questions use en-GB; Norwegian full questions use nb-NO unless Nynorsk is requested. Explicit translation wins. Never change language merely because source notes or a named title use Norwegian.'},
        'requested_presentation':{'type':'string','enum':['none','shorten','translate','simplify','list','table'],
            'description':'Choose the presentation for the CURRENT turn: none means conversational prose; table/full league table needs table, a requested list needs list. Shorten/translate/simplify mean the whole request only edits the unchanged previous reply. A changed input or a compound operational request uses none and can still be concise/translated. Do not inherit an old table format. This is your choice, never a host classification.'},
        'parts':{'type':'array','minItems':1,'maxItems':6,
            'items':{'oneOf':branches,'description':'One outcome. full_document is valid only with docs_read; a full football table is a non-document source outcome.'}}},
        'required':['reply_language','requested_presentation','parts'],'additionalProperties':False}


def complete_document(observations):
    """Exact contiguous line/character coverage, never a summary claim."""
    documents={}
    for observation in observations:
        if observation['tool']!='docs_read' or observation['status']!='ok':continue
        data=observation.get('data') or {};coverage=observation.get('coverage') or {}
        if (not isinstance(data.get('lines'),list) or any(not isinstance(line,str) for line in data['lines'])
                or not data.get('path')):continue
        key=(data['path'],data.get('revision'));row=documents.setdefault(key,{'pages':[],'total':0})
        row['total']=max(row['total'],coverage.get('total_lines',0))
        row['pages'].append((data.get('start_line',1)-1,data.get('line_character_offset',0),
                             data['lines'],data.get('cursor','')))
    for row in documents.values():
        line=0;offset=0
        for start,character,lines,cursor in sorted(row['pages'],key=lambda p:(p[0],p[1])):
            if (start,character)!=(line,offset):continue
            # Character-split source pages return one continued line, with a
            # character cursor. All other pages end at a line boundary.
            if ':' in cursor:
                next_line,next_character=cursor.split(':')
                line,offset=int(next_line),int(next_character)
            else:
                line=start+len(lines);offset=0
            if row['total'] and line>=row['total'] and offset==0:return True
    return False


def progress(plan,observations,*,combined_results=False):
    rows=[]
    for number,part in enumerate(plan.get('parts',[]),1):
        # These APIs return the same typed dated-event records. Choosing a
        # convenience wrapper instead of a two-call date/search sequence does
        # not leave a declared calendar read unfinished. This maps contracts,
        # never words in the user's request or the selected member/date.
        calendars={'calendar_lookup','calendar_search','calendar_read','calendar_weekday','calendar_period','calendar_date','calendar_upcoming','calendar_window','calendar_continue','preparation_read'}
        names=set(part['read_tools'])
        if names & calendars:names|=calendars
        relevant=[r for r in observations if r['tool'] in names]
        status='pending' if part['read_tools'] and not relevant else 'ready'
        def recoverable(row):
            error=row.get('error') or {}
            return error.get('input_missing') or error.get('code') in RECOVERABLE_READ_INPUTS
        if relevant and not any(r['status'] in ('ok','ok_empty','partial') and not recoverable(r) for r in relevant):
            # Invalid references/arguments do not establish a source outage or
            # discharge a read obligation. Actual inaccessible sources still
            # allow a truthful, specific limitation instead of endless retries.
            status='pending' if all(recoverable(r) for r in relevant) else 'blocked'
        if part['document_extent']=='full_document' and status!='blocked' and not complete_document(relevant):status='pending'
        def attempted(name):
            return any(r['tool']==name and not recoverable(r) for r in observations)
        missing=[name for name in part.get('work_tools',[]) if not attempted(name)]
        dates={'date_weekday','date_period','date_days_ahead','date_validate','time_resolve'}
        def dated_calendar(row):
            if (row['tool'] not in calendars or row.get('status') not in ('ok','ok_empty','partial')
                    or row.get('error')):return False
            data=row.get('data')
            if not isinstance(data,dict):return False
            scope=data.get('query_scope') or {}
            if not isinstance(scope,dict):scope={}
            def interval(start,end):
                try:
                    start=datetime.fromisoformat(start);end=datetime.fromisoformat(end)
                    return start.tzinfo is not None and end.tzinfo is not None and start<end
                except (TypeError,ValueError):return False
            if interval(scope.get('start'),scope.get('end_exclusive')):return True
            # A reread by actual selected event references has no search
            # window, but its returned occurrences still resolve their dates.
            events=data.get('events')
            return isinstance(events,list) and bool(events) and all(isinstance(event,dict)
                and interval(event.get('start'),event.get('end')) for event in events)
        # A successful dated content lookup has already resolved its selected
        # interval. Do not require a second date-only call for that same read.
        # This credits a returned contract, never chooses a date or source.
        supplied_dates=bool(combined_results and part['document_extent']=='none'
            and set(part['read_tools']) & calendars and set(missing) & dates
            and any(dated_calendar(row) for row in relevant))
        def usual_routine(row):
            if (row['tool']!='household_read' or row.get('status') not in ('ok','ok_empty','partial')
                    or row.get('error')):return False
            data=row.get('data')
            if not isinstance(data,dict):return False
            scope=data.get('profile_read_scope') or {}
            if not isinstance(scope,dict):return False
            sections=scope.get('requested_sections') or []
            return (isinstance(sections,list) and all(isinstance(item,str) for item in sections)
                and bool(set(sections) & {'school','work','routines'}))
        # Usual weekday clocks are profile facts, not a dated booking. A date
        # helper cannot improve that completed routine read. Keep independent
        # date-only outcomes and every real calculation/operation mandatory.
        routine_dates_unneeded=bool(combined_results and part['document_extent']=='none'
            and 'household_read' in part['read_tools'] and set(missing) & dates
            and any(usual_routine(row) for row in relevant))
        if supplied_dates or routine_dates_unneeded:missing=[name for name in missing if name not in dates]
        if status!='blocked' and missing:
            status='pending'
        combined=False
        if combined_results and part['document_extent']=='none':
            main=set(part.get('work_tools',[]))-dates
            # These operations return the selected user outcome, including
            # their own validated inputs/source checks. Extra alternative
            # reads/date steps are not separate user goals. Keep every actual
            # operation mandatory, and never substitute for a document read.
            complete_results={'calendar_change_preview','calendar_preview_revise','action_confirm',
                'plan_between_events','update_meal_plan','event_journey'}
            combined=bool(main and main<=complete_results and all(any(
                row['tool']==name and row.get('status') in ('ok','ok_empty','partial','needs_confirmation')
                and not row.get('error') and not recoverable(row) for row in observations) for name in main))
            def saved_detail(row,name):
                data=row.get('data')
                if (row['tool']!=name or row.get('status')!='ok' or row.get('error')
                        or not isinstance(data,dict)):return False
                members=data.get('members')
                return (type(data.get('saved_count')) is int and data['saved_count']>0
                    and isinstance(data.get('quote'),str) and bool(data['quote'].strip())
                    and isinstance(members,list) and all(isinstance(member,str) and member for member in members)
                    and (name=='remember_household_detail' or bool(members)))
            # A real new-detail save returns the stored quote and attribution.
            # Its own optional profile/memory pre-read need not be repeated
            # after that result. This does not read an unrelated source,
            # resolve a separate date or execute any other declared operation.
            memory_result=bool(main and main<={'remember_detail','remember_household_detail'}
                and not missing and set(part['read_tools'])<={'memory_search','household_read'}
                and all(any(saved_detail(row,name) for row in observations) for name in main))
            combined=combined or memory_result
            if combined:status='ready';missing=[]
        rows.append({'part':number,**part,'read_status':status,
            **({'pending_work_tools':missing} if missing else {}),
            **({'date_steps_supplied_by_calendar_read':True} if supplied_dates else {}),
            **({'date_helpers_unneeded_for_usual_routine':True} if routine_dates_unneeded else {}),
            **({'outcome_result_observed':True,'alternative_reads_supplied_by_outcome':True} if combined else {})})
    return rows


def require_attempts(plan,observations,*,combined_results=False):
    pending=[r for r in progress(plan,observations,combined_results=combined_results) if r['read_status']=='pending']
    if pending:
        raise ToolError('request_parts_pending','Your own request plan still has unfinished source work: '+
            '; '.join(r['objective']+(' [missing operations: '+', '.join(r['pending_work_tools'])+']' if r.get('pending_work_tools') else '') for r in pending)+'. Complete that declared work before finishing; '
            'use their actual errors for a specific limitation. No tool was selected or run by the host.')
