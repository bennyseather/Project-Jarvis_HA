"""Draft typed binding for the sole primary's declared governed work.

The host validates proposed tool shapes; it does not inspect user prose,
infer a kind, fetch an omitted source or select a tool.
"""
from copy import deepcopy
import re
from unicodedata import normalize

from jarvis.assistant_protocol import ToolError


DEVELOPMENT_WORK='answer_issue_or_development_work'
FORGET_CURRENT_SUMMARY='forget_current_conversation_summary'
KINDS=(
    'save_new_detail','replace_selected_detail','manage_retained_detail','forget_selected_detail','review_forget_all_details',
    FORGET_CURRENT_SUMMARY,
    'create_calendar_draft','revise_saved_calendar_occurrence_draft','remove_one_calendar_occurrence_draft',
    'revise_unsaved_calendar_draft','reminder_draft','home_command','confirm_reviewed_proposal',
    'cancel_pending_proposal','speaker_context','appointment_readiness_draft',
    'stewardship_change','assistant_settings_change','saved_home_goal_or_routine_work',
    DEVELOPMENT_WORK,'other_registered_governed_work')
MODES={f'change_{kind}':kind for kind in KINDS if kind!='reminder_draft'}
ABSOLUTE_REMINDER='change_review_reminder_at_user_supplied_clock'
RELATIVE_REMINDER='find_appointment_and_review_reminder_before_it'
REMOVE_ONE_OCCURRENCE='find_and_review_removal_of_one_calendar_occurrence'
APPOINTMENT_READINESS='find_appointment_and_review_readiness_report'
DATED_PREVIEWS={'calendar_change_preview','reminder_preview_before_event','preparation_report_preview'}
RETAINED_EDIT_FAMILIES={'save_new_detail','replace_selected_detail'}
CALENDAR_WRITE_SCOPE={'supported_edit':'one occurrence',
    'recurring_series_edit_supported':False,
    'scope_change_confirms_preview':False,
    'recurring_series_edit':'use the calendar app',
    'prior_review':'Changing scope does not confirm an earlier single-occurrence preview.',
    'reply_scope':'Write one concise capability reply. Jarvis can preview one occurrence at a time. '
        'Recurring-series changes belong in the calendar app. Name that unsupported recurring-series scope explicitly, '
        'distinguishing it from one occurrence even on a follow-up. Use these facts in your own words and '
        'omit dates, earlier proposals and claims of checking or editing an appointment.'}
MODES[ABSOLUTE_REMINDER]='reminder_draft'
DATED_TARGET_MODES={
    REMOVE_ONE_OCCURRENCE:'remove_one_calendar_occurrence_draft',
    'find_and_review_revision_of_one_calendar_occurrence':'revise_saved_calendar_occurrence_draft',
    RELATIVE_REMINDER:'reminder_draft',
    APPOINTMENT_READINESS:'appointment_readiness_draft',
}
DIRECT={
    'remember_detail':'save_new_detail','remember_household_detail':'save_new_detail',
    'correct_detail':'replace_selected_detail','forget_detail':'forget_selected_detail',
    'forget_all_learned_memories':'review_forget_all_details','calendar_preview_revise':'revise_unsaved_calendar_draft',
    'reminder_preview':'reminder_draft','reminder_preview_before_event':'reminder_draft',
    'preparation_report_preview':'appointment_readiness_draft',
    'stewardship':'stewardship_change',
    'home_goal_or_routine':'saved_home_goal_or_routine_work',
    'issue_or_development':DEVELOPMENT_WORK,
    'home_action':'home_command','action_confirm':'confirm_reviewed_proposal',
    'action_cancel':'cancel_pending_proposal','introduce_speaker':'speaker_context','clear_speaker':'speaker_context',
}
PARAMETERIZED={
    'memory_change':{'remember':'save_new_detail','correct':'replace_selected_detail','forget':'forget_selected_detail'},
    'assistant_settings':{'preview_change':'assistant_settings_change','pin_summary':'assistant_settings_change',
        'forget_summary':FORGET_CURRENT_SUMMARY,'snooze_suggestion':'assistant_settings_change',
        'suppress_suggestion':'assistant_settings_change'},
    'calendar_change_preview':{'create':'create_calendar_draft','update':'revise_saved_calendar_occurrence_draft',
        'delete':'remove_one_calendar_occurrence_draft'},
    'assistant_context':{'introduce':'speaker_context','clear_identity':'speaker_context'}
}


def calendar_write_scope(*,acknowledgement=False):
    if not acknowledgement:
        return CALENDAR_WRITE_SCOPE
    return {**CALENDAR_WRITE_SCOPE,'reply_scope':(
        'You chose to acknowledge or clarify the previous series limit. For an acknowledgement, briefly '
        'reaffirm the series limit. Name the recurring-series scope explicitly, keeping it distinct from one occurrence. '
        'For a question, explain the relevant capability from these facts. '
        'Use your own words and omit dates, earlier proposals and claims of checking or editing an appointment.')}


def expand_wire_modes(schema,directed=None):
    """Use explicit aliases in the change branch, keeping other modes intact."""
    value=deepcopy(schema)
    aliases={'change':tuple(MODES),'read_facts_and_change':tuple(DATED_TARGET_MODES)}
    if directed:
        mode,wire,_=directed
        aliases[mode]=(wire,)
    definitions=value.get('$defs',{})
    visited=set()
    def expand(mode):
        if '$ref' in mode:
            reference=mode['$ref']
            if not reference.startswith('#/$defs/') or reference in visited:return
            visited.add(reference)
            expand(definitions.get(reference.removeprefix('#/$defs/'),{}))
        if any(name in mode.get('enum',[]) for name in ('change','read_facts_and_change')):
            mode['enum']=[alias for name in mode['enum']
                for alias in aliases.get(name,(name,))]
    def visit(node):
        if isinstance(node,dict):
            expand(node.get('properties',{}).get('mode',{}))
            for child in node.values():visit(child)
        elif isinstance(node,list):
            for child in node:visit(child)
    visit(value)
    return value


def decode_wire_modes(value,choices):
    """Keep the exact Qwen choices alongside canonical outcome modes."""
    for key in sorted(value['goals'],key=lambda item:int(item.split('_')[-1])):
        row=value['goals'][key]
        dated=DATED_TARGET_MODES.get(row['mode'])
        kind=dated or MODES.get(row['mode'])
        choices.append(kind)
        if kind:row['mode']='read_facts_and_change' if dated else 'change'


def begin(state,choices):
    goals=state.turn.get('primary_outcomes',[])
    if not isinstance(choices,list) or len(choices)!=len(goals):
        raise ToolError('invalid_governed_choices','Use one typed operation kind for each governed outcome.')
    for goal,kind in zip(goals,choices):
        if goal['work_need']=='governed_operation':
            if kind not in KINDS:
                raise ToolError('invalid_governed_choices','Choose the exact registered operation family for the governed outcome.')
        elif kind is not None:
            raise ToolError('invalid_governed_choices','A reading or calculation outcome cannot declare a governed operation.')
    state.turn['primary_governed_choices']={goal['outcome_id']:kind for goal,kind in zip(goals,choices) if kind}


def family(tool,arguments):
    if tool in PARAMETERIZED:
        selected=PARAMETERIZED[tool].get(arguments.get('operation'))
        if selected is None:
            raise ToolError('untyped_governed_operation','Choose a registered typed operation; no operation ran.')
        if selected==FORGET_CURRENT_SUMMARY and arguments.get('setting') not in ('conversation','summary','summaries'):
            raise ToolError('summary_scope_invalid','Only this conversation’s summary can be deleted with this operation.')
        return selected
    return DIRECT.get(tool,'other_registered_governed_work')


def compatible_bindings(tool,bindings,state):
    """Restrict visible work to the primary's typed choice; never dispatch."""
    choices=state.turn.get('primary_governed_choices')
    if choices is None:return bindings
    possible=set(PARAMETERIZED[tool].values()) if tool in PARAMETERIZED else {family(tool,{})}
    return [ids for ids in bindings if len(ids)==1 and allowed_families(state,ids[0]) & possible
        and target_contract_ready(tool,state,ids[0])]


def allowed_families(state,number):
    selected=(state.turn.get('primary_governed_choices') or {}).get(number)
    if selected!='manage_retained_detail':return {selected} if selected else set()
    denied=(state.turn.get('retained_operation_denials') or {}).get(number,set())
    return RETAINED_EDIT_FAMILIES-denied


def retire_retained_proposal(state,number,tool,arguments):
    """Keep the same outcome open for Qwen's reconsideration after a denial."""
    selected=(state.turn.get('primary_governed_choices') or {}).get(number)
    rejected=family(tool,arguments)
    if selected=='manage_retained_detail' and rejected in RETAINED_EDIT_FAMILIES:
        state.turn.setdefault('retained_operation_denials',{}).setdefault(number,set()).add(rejected)


def inspected_goal_handles(state,number,kind='goal'):
    """Saved goal references from the current outcome's actual inspection."""
    from jarvis.assistant_outcomes import good,rows_for
    key=kind+'_handle'
    return list(dict.fromkeys(item[key] for row in rows_for(state,number)
        if row['tool']=='home_goal_or_routine' and row.get('source_read')
        and row['arguments'].get('operation')=='inspect' and good(row)
        for item in (row.get('data') or {}).get(kind+'s',[])
        if state.handles.get(item.get(key),{}).get('kind')==kind))


def saved_goal_argument_choices(parameters,state):
    """A model-selected saved goal can inspect, then use a current reference."""
    kind,operation=('routine','forget_preview') if state.turn.get('routine_forget_selected') else ('goal','action_proposal')
    if state.turn.get('routine_preview_selected'):
        kind,operation='routine','disabled_blueprint_preview'
    key=kind+'_handle'
    handles=inspected_goal_handles(state,state.turn['primary_outcomes'][0]['outcome_id'],kind)
    parameters['properties']={'operation':{'type':'string','enum':['inspect']}}
    parameters['required']=['operation']
    if not handles:
        return
    inspect=deepcopy(parameters)
    action=deepcopy(inspect)
    action['properties']['operation']['enum']=[operation]
    action['properties'][key]={'type':'string','enum':handles}
    action['required']=['operation',key]
    parameters['properties']['operation']['enum'].append(operation)
    parameters['properties'][key]=deepcopy(action['properties'][key])
    parameters['oneOf']=[inspect,action]


def dated_target_selected(state,number):
    return any(row['outcome_id']==number and row.get('evidence_need')=='new_sources'
        for row in state.turn.get('primary_outcomes',[]))


def dated_target_ready(state,number):
    """Keep a selected dated prerequisite ahead of its own preview."""
    if not dated_target_selected(state,number):return True
    from jarvis.assistant_queries import complete,required
    return bool(required(state,number)) and complete(state,number)


def dated_target_groups(state,number):
    """Exact occurrences and their equivalence groups from the current read."""
    from jarvis.assistant_outcomes import good,rows_for
    latest={row['arguments']['query_reference']:row for row in rows_for(state,number)
        if row['tool']=='calendar_lookup' and row.get('source_read')
        and (row.get('arguments') or {}).get('query_reference')}
    groups={}
    for row in latest.values():
        if not row.get('evidence_handle') or not good(row):continue
        for event in (row.get('data') or {}).get('events',[]):
            related=[handle for handle in [event.get('event_handle'),*event.get('equivalent_event_handles',[])] if handle]
            for handle in related:groups[handle]=[other for other in related if other!=handle]
    return groups


def dated_target_handles(state,number):
    """Only handles actually returned by this outcome's current calendar read."""
    return set(dated_target_groups(state,number))


def calendar_edit_targets(state,*,maximum_per_outcome=32):
    """Expose actual separate occurrences for the model's chosen edit owner."""
    from jarvis.assistant_protocol import redact_data
    targets=[]
    for number,kind in state.turn.get('primary_governed_choices',{}).items():
        if kind not in ('remove_one_calendar_occurrence_draft','revise_saved_calendar_occurrence_draft'):
            continue
        for handle,related in sorted(dated_target_groups(state,number).items())[:maximum_per_outcome]:
            try:ref=state.get(handle,'event')
            except ToolError:continue
            event=ref['event'];source=ref['entity']
            target={'outcome_id':number,'event_handle':handle,'source_id':source,
                'source_name':event.get('source',''),'title':event['title'],'start':event['start'],'end':event['end']}
            if related:target['equivalent_occurrence_handles']=related
            if source=='calendar.familiekalender':
                target['source_handle']=state.handle('source',{'entity':source,'name':'family'})
            targets.append(target)
    return redact_data(targets)


def simultaneous_edit_targets(state,handle):
    """Return separately observed records in the same owner's current scope."""
    rows=calendar_edit_targets(state,maximum_per_outcome=None)
    identities={(row['outcome_id'],row['start'],row['end']) for row in rows if row['event_handle']==handle}
    return [{key:row[key] for key in ('title','start','end','source_id','source_name')} for row in rows
        if row['event_handle']!=handle and (row['outcome_id'],row['start'],row['end']) in identities]


def calendar_target_quote_matches(request,quote,proposal):
    """Validate a model-selected identifying quote when visible occurrences compete."""
    if not quote or quote not in request:return False
    def folded(value):return ' '.join(normalize('NFC',value).casefold().split())
    def labels(row):
        return {folded(value) for key in ('title','source_name') if (value:=row.get(key))}
    selection=folded(quote)
    alternatives=set().union(*(labels(row) for row in proposal['other_occurrences_at_same_time']))
    if not selection or selection not in labels(proposal['event_target']) or selection in alternatives:return False
    text=folded(request)
    def spans(label):
        return [match.span() for match in re.finditer(r'(?<!\w)'+re.escape(label)+r'(?!\w)',text)]
    covered=[span for label in alternatives if selection in label for span in spans(label)]
    # A short label embedded in another known label is not an independent
    # mention. Permission and the direction of the change remain with Qwen.
    return any(not any(left<=start and end<=right for left,right in covered) for start,end in spans(selection))


def calendar_target_quotes(request,proposal):
    """Offer verbatim evidence for the proposed record, without choosing intent."""
    record=proposal['event_target']
    candidates=[]
    for key in ('title','source_name'):
        label=record.get(key,'').split()
        if not label:continue
        pattern=r'(?<!\w)'+r'\s+'.join(re.escape(part) for part in label)+r'(?!\w)'
        candidates.extend(match.group() for match in re.finditer(pattern,request,re.I)
            if calendar_target_quote_matches(request,match.group(),proposal))
    return list(dict.fromkeys(candidates))


def has_discovered_entity(state):
    return any(row['kind']=='entity' for row in state.handles.values())


def target_contract_ready(tool,state,number):
    if tool=='home_action' and not has_discovered_entity(state):return False
    dated=dated_target_selected(state,number)
    if tool in ('reminder_preview_before_event','preparation_report_preview') and not dated:return False
    if tool=='reminder_preview' and dated:return False
    return dated_target_ready(state,number) and (
        not dated or tool not in DATED_PREVIEWS
        or bool(dated_target_handles(state,number)))


def narrow_operation_arguments(tool,parameters,bindings,state):
    """Intersect executable argument shapes with their compatible owners.

    An existing calendar occurrence needs a discovered event reference. If
    no branch can name one, retain catalogue metadata but expose no binding.
    """
    choices=state.turn.get('primary_governed_choices')
    actions=PARAMETERIZED.get(tool)
    operation=parameters.get('properties',{}).get('operation')
    if choices is None or not actions or not bindings or not isinstance(operation,dict) or 'enum' not in operation:
        return bindings,{}
    variants=parameters.get('oneOf',[parameters])
    available={value for row in variants for value in row['properties']['operation'].get('enum',[])}
    owners={value:[ids for ids in bindings if actions.get(value) in allowed_families(state,ids[0])]
        for value in operation['enum'] if value in available}
    owners={value:ids for value,ids in owners.items() if ids}
    if not owners:return [],{}
    operation['enum']=list(owners)
    if 'oneOf' in parameters:
        kept=[]
        for row in variants:
            discriminator=row['properties']['operation']
            values=[value for value in discriminator['enum'] if value in owners]
            if values:
                discriminator['enum']=values;kept.append(row)
        parameters['oneOf']=kept
    return [ids for ids in bindings if any(ids in values for values in owners.values())],owners


def require_matching_family(tool,arguments,outcome_ids,state,work):
    """Only an actual compatible governed goal can own this operation."""
    choices=state.turn.get('primary_governed_choices')
    if choices is None or work!='governed_operation':return
    kind=family(tool,arguments)
    if len(outcome_ids)!=1 or kind not in allowed_families(state,outcome_ids[0]):
        declared=sorted({choices[number] for number in outcome_ids if number in choices})
        raise ToolError('outcome_operation_kind_mismatch',
            'No operation ran. This tool would perform '+kind+' but the selected outcome declares '+
            (', '.join(declared) or 'no governed operation')+
            '. Bind one compatible outcome, use its exact typed tool, and obtain any target it requires.')
    number=outcome_ids[0]
    if (tool=='home_goal_or_routine' and arguments.get('operation') in ('forget_preview','disabled_blueprint_preview')
            and arguments.get('routine_handle') not in inspected_goal_handles(state,number,'routine')):
        raise ToolError('routine_read_required','Inspect routines and choose a current reference.')
    if (tool=='home_goal_or_routine' and arguments.get('operation')=='action_proposal'
            and arguments.get('goal_handle') not in inspected_goal_handles(state,number)):
        raise ToolError('saved_goal_read_required','Inspect the saved goals for this outcome and choose one of its returned goal references. No action ran.')
    if tool=='home_action' and not has_discovered_entity(state):
        raise ToolError('entity_discovery_required',
            'Use home_discover and choose a returned entity reference before requesting a device action. No action ran.',
            missing=['entity_handles'])
    if not target_contract_ready(tool,state,number):
        raise ToolError('dated_target_read_required','Read the current dated calendar query for this outcome before previewing the change. No operation ran.')
    if dated_target_selected(state,number) and tool in DATED_PREVIEWS and (
            arguments.get('event_handle') not in dated_target_handles(state,number)):
        raise ToolError('dated_target_not_owned','Choose the exact occurrence returned by this outcome’s current calendar lookup. No operation ran.')


def standalone_reminder_review(state,handle):
    """One actual reminder preview and only its own declared prerequisites."""
    choices=state.turn.get('primary_governed_choices',{})
    goals={row['outcome_id']:row for row in state.turn.get('primary_outcomes',[])}
    owners={number for row in state.turn.get('outcome_observations',[])
        if row['tool'] in ('reminder_preview','reminder_preview_before_event') and row['status']=='needs_confirmation'
        and (row.get('data') or {}).get('pending_handle')==handle
        for number in row['outcome_ids'] if choices.get(number)=='reminder_draft'}
    if len(owners)!=1:return False
    reachable=set();queue=list(owners)
    while queue:
        number=queue.pop()
        if number in reachable:continue
        if number not in goals:return False
        reachable.add(number);queue.extend(goals[number]['after_outcomes'])
    return reachable==set(goals)


def reminder_review_captions(state,now):
    """One actual current standalone draft gets a clock-free review caption."""
    if len(state.turn.get('primary_outcomes',[]))!=1 or state.turn.get('required_user_input') or state.turn.get('planning_input'):return []
    from jarvis.assistant_actions import ActionTools
    for handle,row in state.pending.items():
        if (row['kind']=='reminder' and row.get('created_turn_id')==state.turn.get('id')
                and row['binding']==state.binding and row['expires']>now and standalone_reminder_review(state,handle)
                and ActionTools.reviewed_reminder_fields(row['payload'])):
            language=(state.turn.get('request_plan') or {}).get('reply_language')
            return {'nb-NO':['Utkastet til påminnelse er klart for gjennomgang.','Se over forslaget til påminnelse.'],
                'nn-NO':['Utkastet til påminning er klart for gjennomgang.','Sjå over framlegget til påminning.']}.get(language,
                ['The reminder draft is ready for review.','Please review this reminder draft.'])
    return []


def calendar_review_captions(state,now,profile_revision):
    """A standalone current draft can use a caption without restating its fields."""
    goals=state.turn.get('primary_outcomes',[])
    if len(goals)!=1 or state.turn.get('required_user_input') or state.turn.get('planning_input'):return []
    number=goals[0]['outcome_id']
    kind=(state.turn.get('primary_governed_choices') or {}).get(number)
    if kind not in ('create_calendar_draft','revise_unsaved_calendar_draft'):return []
    from jarvis.assistant_actions import ActionTools
    from jarvis.assistant_outcomes import owned_references
    for handle in owned_references(state,number):
        row=state.pending.get(handle,{})
        if (row.get('kind')=='calendar' and row.get('created_turn_id')==state.turn.get('id')
                and row['binding']==state.binding and row['profile_revision']==profile_revision
                and row['expires']>now and ActionTools.reviewed_calendar_fields(row['payload'])):
            language=(state.turn.get('request_plan') or {}).get('reply_language')
            return {'nb-NO':['Se over utkastet til avtalen.','Utkastet er klart for gjennomgang.'],
                'nn-NO':['Sjå over utkastet til avtalen.','Utkastet er klart til gjennomgang.']}.get(language,
                ['Please review the appointment draft.','The appointment draft is ready to review.'])
    return []


TOGGLE_SETTINGS=('adaptive_learning','research','enabled','automatic_learning','automatic_travel')
SETTING_INSPECTIONS={
    'adaptive_learning':'adaptive_learning',
    'personality':'personality','style':'personality',
    'learning':'policy','assistant':'policy','travel_preparation':'policy',
    'diagnostics':'runtime','timing':'runtime','model':'runtime',
    'episodes':'summaries','summaries':'summaries',
    'research':'research','budget':'research',
}


def setting_proposal_key(setting,category,value):
    if setting in TOGGLE_SETTINGS:
        value={'false':'off','true':'on'}.get(value,value)
    return setting,category if setting=='adaptive_learning' else None,value


def retire_setting_proposal(state,arguments):
    """Retire a rejected proposal and allow one different same-turn choice."""
    denied=state.turn.setdefault('assistant_setting_denials',[])
    key=setting_proposal_key(arguments['setting'],arguments.get('category'),arguments.get('value'))
    if key not in denied and len(denied)<2:denied.append(key)
    return len(denied)<2


def settings_argument_choices(parameters,owner,state):
    """Expose only the settings and values the existing change adapter accepts."""
    if selection:=state.turn.get('suggestion_call'):
        parameters['properties']={key:{'type':'string','enum':[value]} for key,value in selection.items()}
        parameters['required']=list(selection)
        return
    scoped=state.turn.get('scoped_learning_selected')
    governed=state.turn.get('primary_governed_choices')
    research=getattr(owner.container,'research_controller',None)
    inspection=deepcopy(parameters)
    inspection['properties']['operation']['enum']=['inspect']
    inspection['properties']['setting']['enum']=(['adaptive_learning'] if scoped else
        [name for name,kind in SETTING_INSPECTIONS.items() if kind!='research' or research])
    branches=[inspection]
    if not scoped:
        summary_operations=deepcopy(parameters)
        operations=summary_operations['properties']['operation']['enum']
        separate={'inspect','preview_change','snooze_suggestion','suppress_suggestion'}
        if governed is not None:separate.add('forget_summary')
        summary_operations['properties']['operation']['enum']=[value for value in operations
            if value not in separate]
        branches.append(summary_operations)
    manager=getattr(owner.container,'personality_manager',None)
    toggles=['off','on','false','true']
    options={**getattr(manager,'OPTIONS',{}),
        **{key:toggles for key in TOGGLE_SETTINGS}}
    if scoped:options={'adaptive_learning':toggles}
    denied=state.turn.get('assistant_setting_denials',[])
    if len(denied)<2:
        adaptive=getattr(owner.container,'adaptive_preferences',None)
        offered=parameters['properties']['category']['enum']
        configured=getattr(adaptive,'_CATEGORIES',offered)
        for setting,values in options.items():
            categories=[item for item in offered if item in configured] if setting=='adaptive_learning' else [None]
            groups={}
            for category in categories:
                valid=tuple(value for value in values if setting_proposal_key(setting,category,value) not in denied)
                if valid:groups.setdefault(valid,[]).append(category)
            for allowed,categories in groups.items():
                branch=deepcopy(parameters)
                properties=branch['properties']
                properties['operation']['enum']=['preview_change']
                properties['setting']['enum']=[setting]
                properties['value']['enum']=list(allowed)
                branch['required'].append('value')
                if setting=='adaptive_learning':
                    properties['category']['enum']=categories
                    branch['required'].append('category')
                else:
                    properties.pop('category',None)
                branches.append(branch)
    if scoped and len(branches)>1 and not state.turn.get('receipt_handles'):
        # A declared category change already has the allowed category and
        # value choices. Keep inspection available for older unbound scopes.
        change_declared='assistant_settings_change' in (governed or {}).values()
        inspected=any(row['tool']=='assistant_settings' and row.get('source_read') and row['status']=='ok'
            and (row.get('arguments') or {}).get('setting')=='adaptive_learning'
            for row in state.turn.get('outcome_observations',[]))
        if change_declared or inspected:
            branches=branches[1:]
    if FORGET_CURRENT_SUMMARY in (governed or {}).values():
        forget=deepcopy(parameters)
        forget['properties']={'operation':{'type':'string','enum':['forget_summary']},
            'setting':{'type':'string','enum':['conversation']}}
        branches=[forget] if len(state.turn['primary_outcomes'])==1 else [forget,*branches]
    parameters['properties']['operation']['enum']=list(dict.fromkeys(
        value for branch in branches for value in branch['properties']['operation']['enum']))
    parameters['oneOf']=branches


def is_personality_proposal(operation,proposal):
    from jarvis.personality import PersonalityManager
    return (operation=='assistant_settings' and proposal.get('operation')=='preview_change'
        and proposal.get('setting') in PersonalityManager.OPTIONS)


def is_retained_replacement(operation,proposal):
    return operation=='correct_detail' or operation=='memory_change' and proposal.get('operation')=='correct'


def admission_focus(operation,proposal):
    """Give Qwen the criteria for the operation it already selected."""
    if operation=='stewardship' and proposal.get('preview_only'):
        if proposal.get('operation')=='cancel':
            return ('Use requested for an explicit request to end, cancel or stop the named active mode, '
                    'including when accompanied by a return greeting. Only a proposal. Reject greetings alone, '
                    'other modes, hypothetical requests, conditions and uncertainty.')
        return ('A trip or weekend away warrants offering a vacation plan for approval. An explicit request '
                'for away mode warrants offering an away plan. Lights off and monitoring are suggestions only. '
                'Use requested for an appropriate offer. No activation. Explicit temperatures or durations '
                'must match, without a precise duration propose until cancelled. Reject hypothetical, '
                'negated or conditional instructions, conflicting exceptions or extra tasks.')
    if operation=='action_cancel' and proposal.get('reviewed_kind')=='stewardship':
        return ('The user was just asked for approval of the only pending mode plan. A standalone No or '
                'an explicit rejection means requested for discarding this proposal. This is a refusal of approval, '
                'not negation of cancellation. No device change. Reject conditions, questions or revisions.')
    if operation=='household_suggestion' and proposal.get('preview_only'):
        if proposal.get('period')=='tonight':
            return ('A temporary exclusion only. Use requested if the user asks for this device to stay on or '
                    'be left alone tonight or just this time. A leaving plan requires explicit departure from home. '
                    'Bedtime is the default for tonight. Reject switching on, another time, extra tasks, '
                    'different devices, uncertainty, conditions and recurring requests. Nothing is executed.')
        if proposal.get('period'):
            return ('Check only the device and recurring days in this preview. Use requested when the user wants '
                    'leave_on to stay on for the proposed period. For example "Only keep the desk lamp on during '
                    'weekdays" requests leave_on Desk lamp, period weekdays. These day restrictions are explicit '
                    'instructions. Reject other days, devices, extra tasks, one-off dates, negation or uncertainty. '
                    'Nothing changes until separate approval.')
        if proposal.get('review_unfinished_devices'):
            return ('A fresh check was just offered for unfinished devices. An unconditional yes, request to '
                    'recheck or retry the unfinished items means requested. No device will change. Reject '
                    'other targets, negation, conditions, unrelated questions and additional tasks.')
        if proposal.get('leave_on'):
            return ('Check only whether the user wants the device in leave_on to stay on. '
                    'For example "Yes but keep the desk lamp on" means requested for Desk lamp. '
                    'Reject ambiguity, different devices, conditions, extra actions or multiple exclusions. '
                    'Nothing runs until separate approval.')
        return ('A preview only. A current statement of going to bed or leaving home now requests a suggestion '
                'for this goal even without a device command. Approval comes later. Reject a status question, '
                'a named room, exclusions, conditions, hypothetical, future, negative or unrelated requests.')
    if operation=='home_action' and proposal.get('preview_only') and proposal.get('heating_room'):
        return ('One heating plan with a three-night comparison was just offered. Require a direct request '
                'to preview or apply that plan, including by reference. Separate approval follows. '
                'Reject a different room, different target, conditional, negative, unrelated or mixed requests.')
    if operation=='action_cancel' and proposal.get('reviewed_kind')=='heat':
        return ('The user was just asked for approval of one heating preview. A standalone No or '
                'an explicit rejection means requested for discarding this proposal. This is a refusal of approval, '
                'not negation of cancellation. No device change. Reject conditions, questions or revisions.')
    if operation=='home_action' and proposal.get('preview_only') and proposal.get('reported_lights_to_turn_off'):
        return ('The user has just seen these lights reported on. Match a direct request to switch them off. '
                'A reference to ones or those can select the reported lights by room or floor. Require every '
                'listed light to match the requested location. Reject different targets, exclusions, conditions, '
                'negation, questions or other actions. This only offers a preview for separate approval.')
    if operation=='lighting_suggestion' and proposal.get('preview_only'):
        return ('Only a conversational suggestion. Use requested for a present movie, relaxation or bedtime goal in the '
                'specified room or a request for room lighting ideas. The user need not ask for lighting or give '
                'a number when stating such a goal. No action or change will occur. '
                'For a revision require an explicit replacement percentage. Reject other rooms, hypothetical, '
                'negative, conditional, future or unrelated requests. Approval is a separate turn.')
    if operation=='assistant_settings' and proposal.get('setting')=='pending_suggestions':
        return ('Only unqualified feedback on the displayed suggestion is supported. Return proposal_mismatch if the '
                'current user request itself names a location or device, a clock time, date or delay amount. '
                'Ignore names and times in the proposal when checking for explicit words. Reject conditions, quotes and questions. '+
                ('The only supported deferral is snooze_minutes. Reject any different duration or date. '
                 'Require a request to postpone this suggestion temporarily. Not now means the default duration.'
                 if proposal.get('operation')=='snooze_suggestion' else
                 'Require an explicit request to permanently stop this exact suggestion. Never accept temporary deferral.'))
    if operation=='remember_household_detail' and proposal.get('lighting_observation'):
        if proposal['lighting_observation'].get('correction'):
            return ('Allow only an explicit correction of the usual household lighting level in this room. '
                    'The proposed percentage must be the NEW value. This resets the evidence count to one. '
                    'Deny personal or temporary choices, questions, examples, conditions, and device operations.')
        return ('This records one observation toward a learned preference. Allow a direct statement that the '
                'household likes the proposed brightness in that room. Repeated mentions are evidence. '
                'Require the stated percentage, area and household scope. Reject a personal or guest preference, '
                'a conflicted or corrected value, an example, an instruction to set the lights, or a refusal to retain it.')
    if operation=='action_cancel' and proposal.get('reviewed_kind')=='household_followup':
        return ('The household has just seen one shared notification setting preview. A direct no or explicit '
                'refusal means cancel that preview only. No settings change. Reject conditions, revisions, '
                'hypothetical or unrelated requests and negated cancellation.')
    if operation=='action_cancel' and proposal.get('reviewed_kind') in ('plan_preference','electricity_alerts'):
        return ('An explicit no to remembering the displayed preference discards only that suggestion. '
                'No device changes. Reject unrelated, hypothetical or conditional instructions.')
    if operation=='action_cancel' and proposal.get('reviewed_kind')=='light_review':
        return ('The user just saw one lighting preview. No or an explicit rejection means discard that '
                'pending preview only. No lights will change. Reject unrelated, hypothetical or conditional instructions.')
    if operation=='action_cancel' and proposal.get('reviewed_kind')=='routine_draft':
        return ('The user just saw one pending automation draft request. Explicit rejection or a request '
                'to cancel it asks to discard that pending request. Nothing is run, removed or changed in the home. '
                'Reject questions, different targets and hypothetical or conditional instructions.')
    if operation=='action_confirm' and proposal.get('reviewed_kind')=='routine_forget':
        return ('The last review offered to forget one learned sequence. Compare the prior removal request '
                'with the displayed sequence. An explicit, unconditional approval refers to that exact review. '
                'For a match choose requested. No new device or automation changes are involved. Reject a '
                'different target, uncertainty, conditions, quotation, refusal or a request for information.')
    if operation=='action_confirm' and proposal.get('reviewed_kind')=='routine_draft':
        return ('The user just reviewed a disabled automation draft. An unconditional yes approves saving '
                'only that exact draft for review. Reject requests to enable it, other changes, questions, '
                'quoted or conditional approval, and cancellation.')
    if operation=='action_confirm' and proposal.get('reviewed_kind')=='planning_report':
        return ('A dated preparation report has been displayed. Accept an explicit current approval to save '
                'that exact report. Reject revisions, questions, quotations, different targets and conditional approvals.')
    if operation=='home_goal_or_routine' and proposal.get('operation')=='disabled_blueprint_preview':
        return ('This asks to preview a disabled automation draft for the selected routine. Require an explicit '
                'request to automate that pattern. A reference like that may refer to the single explained routine. '
                'Deny questions, different targets, conditional requests or immediate activation.')
    if operation=='home_goal_or_routine' and proposal.get('operation')=='forget_preview':
        return ('Require an explicit request to forget the exact learned sequence identified by routine_sequence. '
                'Reject ambiguity, questions, conditional requests, disabling devices or changing automations.')
    if operation=='home_goal_or_routine' and proposal.get('operation')=='action_proposal':
        return ('The selected goal_name identifies one existing saved goal. Check whether the current request '
            'asks to use that exact goal. Asking to show or inspect a goal or learned routine does not request execution.')
    if operation=='issue_or_development' and proposal.get('operation')=='candidate_request':
        return ('The proposed effect opens a supervised investigation of a previous Jarvis answer. '
            'It does not edit, test, publish or deploy a change. Match the selected conversation '
            'scope to a request to investigate or repair the earlier reported answer problem. '
            'A current follow-up such as Please investigate and fix it can refer to a specific '
            'problem in recent user words. Asking why an answer was given, asking for the status '
            'of a case or asking whether tests passed is a read, and does not open another case.')
    if is_personality_proposal(operation,proposal):
        return ('The proposed effect changes a saved assistant setting. Match the exact setting and value. '
            'After asking about Jarvis personality, Use relaxed wording requests formality=relaxed. '
            'A different value or setting does not match. Asking to inspect settings or to change '
            'the wording of a single reply does not request a saved change.')
    if operation=='assistant_settings' and proposal.get('operation')=='preview_change':
        if proposal.get('setting')=='household_followup':
            if proposal.get('value') in ('plan_gpu_repair','plan_service_repair','plan_resource_repair'):
                return ('Require an explicit request for a repair PLAN or preview, not just the problem. '
                        'Reject investigate why, what is wrong, status, cause and verification questions. '
                        'GPU covers NVIDIA or missing graphics readings. Service covers local listeners. '
                        'Resource covers high load or capacity. Require a matching target. '
                        'It is only a preview. A request to leave the system unchanged is compatible. '
                        'Reject immediate changes, device instructions, approvals, unrelated or cancelled requests.')
            if proposal.get('shared_overnight_subject'):
                if proposal.get('value')=='dispute_advice':
                    return ('The proposed effect is only an offer to review corrective feedback about the last '
                            'overnight recommendation. The user rejects the explanation by saying a suggested '
                            'cause was wrong or did not explain the observation. This is affirmative feedback '
                            'even when the sentence is negative. Use requested for that disagreement about '
                            'the same subject. Reject a command not to correct, different subjects, '
                            'questions, quotes, uncertainty and device requests. No change without a separate yes.')
                return ('Preview only for the selected subject of the preceding shared overnight report. '
                        'Allow dispute_advice for a correction rejecting that explanation. Forget_comparison '
                        'requires a request to forget the saved comparison. Pause_learning or resume_learning '
                        'requires an explicit request to stop or resume learning about it. Reject another target, '
                        'negated commands, mixed requests, device changes, questions and private memories.')
            if proposal.get('value')=='stop_comparison':
                return 'Preview stopping the active overnight comparison only on explicit request to cancel it.'
            if proposal.get('value') in ('compare_below','compare_above','compare_import'):
                return ('Preview a three-night follow-up only. Require an adjustment reported today and a request '
                        'to compare the next three nights with previous nights using the specified threshold. '
                        'The adjustment field describes the reported change, never a device command. '
                        'Require a matching category when named. Reject private-only requests. '
                        'Degrees default to Celsius. compare_import means above a kWh limit. Reject incompatible '
                        'times, directions, units or targets, mere questions about the past and requests to change devices.')
            if proposal.get('value') in ('overnight_above','overnight_below','stop_overnight'):
                if proposal['value']=='stop_overnight':
                    return 'The proposed effect is to stop an existing overnight temperature watch. Accept an explicit command to stop monitoring this room temperature. Reject new watches, device changes or unrelated cancellations.'
                direction=proposal['value'].split('_')[1]
                return (f'Preview monitoring the named room tonight for temperatures {direction} the specified number '
                        'of degrees. Keeping an eye on it to see whether it crosses that limit is one monitoring request. '
                        'Degrees default to Celsius. Reject other units, times, repeated tasks, mixed requests, '
                        'past or current status questions, negation and device changes.')
            if proposal.get('value') in ('skip_return_tips','include_return_tips'):
                return ('Preview only. Require an explicit request to omit future return briefing tips for '
                        'skip_return_tips or to include them for include_return_tips. Reject temporary requests, '
                        'opinions alone, questions, opposite polarity, alert changes and mixed requests.')
            if proposal.get('value') in ('try_quieter','restore_advice'):
                change='a quieter seven-day trial' if proposal['value']=='try_quieter' else 'restoring normal priority'
                return (f'The assistant offered to preview {change}. Accept a direct request to preview '
                        'this change. No settings change yet. Reject negation, other durations or targets, '
                        'disabling warnings, device changes and mixed requests.')
            if proposal.get('value') in ('useful_notice','unhelpful_notice'):
                return ('Only a proposal to record feedback on a recent notification. Allow explicit feedback '
                        'that the suggestion was useful for useful_notice, or NOT helpful for unhelpful_notice. '
                        'Reject uncertainty, other topics, different polarity or an instruction to disable alerts.')
            return ('Preview only. watch_window requires an explicit request to keep an eye on a window or '
                    'monitor it until closed. stop_watch requires an explicit request to stop monitoring. '
                    'Reject status questions, device operations, other conditions, durations and mixed requests.')
        if proposal.get('setting')=='electricity_alerts':
            return ('Check a preview only. No change without separate approval. Significant means the user '
                    'wants electricity notifications only for substantial savings or big rate drops. Standard '
                    'requires asking to restore normal electricity alerts. Require this direction and topic. '
                    'Reject questions, uncertainty, specific numeric limits, complete suppression, temporary '
                    'snoozing, device actions and changes to unrelated settings.')
        return ('Match the setting, scope and direction to the current request. Turning learning off for one named '
            'category calls for adaptive_learning for that category and value off or false. A global setting does not '
            'stand in for a category. A question about current settings does not request a change.')
    if operation=='calendar_change_preview':
        return ('This is a preview of a change to a calendar appointment. A request for a reminder or alert, '
            'including a reminder draft at a clock time, does not request a calendar appointment. '
            'For a change to a saved occurrence, match the action, target, date, calendar and single-occurrence scope. '
            'Other records at the same time are comparison data only. If the user says to remove a duplicate and has not '
            'identified which record to remove, deny as ambiguous. If they specify a title to remove and a title to keep, '
            'allow only the record they explicitly chose to remove. A series request does not authorise one occurrence.')
    if operation in ('reminder_preview','reminder_preview_before_event'):
        return ('This is a proposed unsaved reminder. A request to remind me or remind myself requires the resolved recipient '
            'to match the known conversational speaker. The person attending an appointment may be different. '
            'Match the requested reminder content, event and supplied clock or lead time. If the request is relative to an '
            'appointment, require its checked event-relative clock. A suggested earlier clock may be offered for review if '
            'no exact lead was supplied. Never treat preview as permission to save or deliver.')
    if is_retained_replacement(operation,proposal):
        return ('Replacement requires a new factual value stated by the user for the exact active detail in memory_target. '
            'First check whether the user supplies that new value. An instruction to forget, remove or stop retaining '
            'a detail, by itself, provides no new value and requires proposal_mismatch. The selected record cannot supply '
            'the replacement. Compare the old and new claims at the level of the specific preference. An independent, '
            'compatible detail calls for different_retained_operation. If the selected target is wrong use proposal_mismatch. '
            'If the old record or intended replacement is unclear, deny as ambiguous.')
    if operation=='forget_detail' or operation=='memory_change' and proposal.get('operation')=='forget':
        return ('This deletes only the selected active retained detail in memory_target. Allow a clear user request '
            'to forget that exact detail. A correction with a new value, a recall question, or clearing this conversation '
            'summary calls for a different operation. Ask for the target when the intended record is unclear.')
    if operation=='assistant_settings' and proposal.get('operation')=='forget_summary':
        return ('This erases the summary and derived context of the current conversation. Allow only an explicit '
            'request to clear this conversation summary. A request about a specific saved fact, a different chat or '
            'all retained knowledge does not authorise this operation.')
    if proposal.get('related_active_details') and (operation in ('remember_detail','remember_household_detail')
            or operation=='memory_change' and proposal.get('operation')=='remember'):
        return ('This proposed operation appends a new retained detail. Compare the active same-subject records in '
            'related_active_details to the user statement. When it changes or replaces a prior fact or preference, '
            'choose different_retained_operation. For example, preferring X now instead of the retained Y replaces Y. '
            'A preference about a seat when on a bus is compatible with generally choosing to travel by car. It is not '
            'a change of travel mode. Compare the exact claims and their conditions. A question, hypothetical or introduction '
            'does not supply a retained fact. A declarative fact can be retained under the existing learning policy.')
    return ''


INSTRUCTIONS=(
    ' Choose a specific change_* mode for governed work. A newly stated standalone preference is save_new_detail. '
    'Replacing a prior preference, including a new choice instead of the old one, uses replace_selected_detail. '
    'For a standalone retained fact, manage_retained_detail lets you choose a new compatible record or a correction '
    'to the same record using the actual evidence. A requested deletion uses forget_selected_detail and forget_detail. '
    'A replacement uses correct_detail with the new user-supplied value. Locate the exact existing record with '
    'memory_search when its handle is not known. Ask one necessary question if the target cannot be determined. '
    'A request to clear this conversation summary uses forget_current_conversation_summary and assistant_settings '
    'with operation=forget_summary and setting=conversation. It is separate from deleting a saved detail. '
    f'To locate and remove an existing calendar occurrence, use {REMOVE_ONE_OCCURRENCE} '
    'with the actual dated calendar selector in the SAME goal. Use find_and_review_revision_of_one_calendar_occurrence '
    'for moving or editing a saved occurrence. Execute calendar_lookup before proposing the change. '
    'If an activity label may differ from its calendar title, choose the bounded day without a guessed literal title filter. '
    'Inspect calendar_edit_targets. Equivalent occurrence handles refer to distinct records of the same activity. '
    'Use the title and source to distinguish them. If it is unclear which to keep, ask rather than guessing. '
    'Read the actual matching occurrence before preview; remove uses delete with empty changes, never create or a series change. '
    'If the user changes a proposed single removal to all following occurrences, explain that the recurring series '
    'must be changed in the calendar app. That request does not authorise the single-occurrence draft. '
    f'“Show a reminder draft for 16:50” uses {ABSOLUTE_REMINDER}. A reminder draft is different from creating a calendar appointment. '
    f'Only an actual user-supplied due clock uses {ABSOLUTE_REMINDER}. A reminder before an appointment uses '
    f'{RELATIVE_REMINDER}, even with no date or lead time in the user words. Use an earlier selected event if '
    'appropriate. If no specific day is supplied, read a short upcoming window starting now, including later today, '
    'then choose the nearest matching future occurrence. Do not invent a weekday from the activity. '
    'When only a reminder preview was requested, its dated lookup belongs to that same goal. '
    'Do not add a second calendar information goal or rediscover a tool whose full schema is already supplied. '
    'For a reminder before the appointment, use reminder_preview_before_event with its actual handle and lead minutes. '
    'Select @speaker as member_id for a reminder addressed to me or meg. The appointment attendee does not choose the recipient. '
    'If the user did not specify a lead time, offer a clearly suggested time for '
    'review, or ask how long before when needed. A proposed time has not been agreed, saved or delivered. Confirm only an actual '
    'reviewed proposal with confirm_reviewed_proposal. Other governed work cannot stand in for any listed family. '
    'These choices give no additional permission, scope, confirmation or evidence.')
