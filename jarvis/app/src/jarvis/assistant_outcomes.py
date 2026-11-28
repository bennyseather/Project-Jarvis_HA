"""Primary-declared outcomes and exact call/proof ownership; no text routing."""
from copy import deepcopy
from math import isfinite

from jarvis.assistant_protocol import ToolError,validate
from jarvis.assistant_request_plan import complete_document,RECOVERABLE_READ_INPUTS,resolve_plan_language

EVIDENCE=('conversation','general_knowledge','prior_answer','new_sources','source_index','operation_results')
WORK=('none','new_journey_timing','governed_operation')
CALCULATIONS={'plan_between_events','update_meal_plan','event_journey','plan_calculate'}
CONTEXT_OPERATIONS={'introduce_speaker','clear_speaker'}
INDEX_TOOLS={'sources_list','docs_search','home_discover','capabilities_list'}


def source_role(name,value,source_read=True):
    if name in INDEX_TOOLS:return 'index'
    if name in CALCULATIONS:return 'calculation'
    if name=='assistant_context':return 'reference'
    if name=='supplied_source':
        data=value.get('data') or {}
        if isinstance(data,dict) and 'household_directory' in data:return 'index'
        return value.get('supplied_source_role','content')
    return 'content' if source_read else 'operation'


def accept(declaration,state):
    goal={'type':'object','properties':{
        'objective':{'type':'string','minLength':1,'maxLength':240},
        'evidence_need':{'type':'string','enum':list(EVIDENCE)},
        'work_need':{'type':'string','enum':list(WORK)},
        'document_extent':{'type':'string','enum':['none','selected_excerpt','full_document']},
        'after_outcomes':{'type':'array','maxItems':5,'items':{'type':'integer','minimum':1,'maximum':6}}},
        'required':['objective','evidence_need','work_need','document_extent','after_outcomes'],
        'additionalProperties':False}
    validate(declaration,{'type':'object','properties':{
        'reply_language':{'type':'string','enum':['en-GB','nb-NO','nn-NO','same_as_previous']},
        'requested_presentation':{'type':'string','enum':['none','list','table','shorten','translate','simplify']},
        'goals':{'type':'array','minItems':1,'maxItems':6,'items':goal}},
        'required':['reply_language','requested_presentation','goals'],'additionalProperties':False})
    resolved=resolve_plan_language(declaration,(state.last_answer or {}).get('reply_language'))
    rows=[]
    for number,item in enumerate(resolved['goals'],1):
        after=item['after_outcomes']
        if len(set(after))!=len(after) or any(previous>=number for previous in after):
            raise ToolError('invalid_outcome_dependencies','Choose only earlier declared outcome numbers as predecessors; cycles and duplicates are invalid.')
        if item['evidence_need']=='operation_results' and item['work_need'] not in ('governed_operation','new_journey_timing'):
            raise ToolError('invalid_outcome','Operation results need an actual governed operation or completed typed journey calculation.')
        if item['evidence_need']=='source_index' and (item['work_need']!='none' or item['document_extent']!='none'):
            raise ToolError('invalid_outcome','A source index describes availability, not source contents, whole documents or operations.')
        if item['document_extent']!='none' and item['evidence_need']!='new_sources':
            raise ToolError('invalid_outcome','Reading a local document requires new_sources evidence; conversation, general knowledge and a previous answer are not document reads.')
        rows.append({'outcome_id':number,**deepcopy(item)})
    if len({row['objective'] for row in rows})!=len(rows):
        first_slot={}
        repeated=[]
        for row in rows:
            slot=row['outcome_id']
            first=first_slot.setdefault(row['objective'],slot)
            if first!=slot:
                repeated.append(f'goal_{slot} repeats goal_{first}')
        raise ToolError('invalid_outcome','; '.join(repeated)+'. Declare each requested outcome once. '
            'For one requested answer, return only goal_1 and omit the unused optional keys. '
            'Keep distinct requests in separate slots. Reading a source and answering from it are one outcome.')
    state.turn['primary_outcomes']=rows
    # Only presentation/language are reused by the existing final protocol.
    # There is no synthesized source checklist or second planning inference.
    state.turn['request_plan']=resolved
    state.turn['outcome_observations']=[]


def rows_for(state,number):
    from jarvis.assistant_queries import superseded_observation
    return [row for row in state.turn.get('outcome_observations',[]) if number in row['outcome_ids']
        and not superseded_observation(state,number,row)]


def good(row):
    error=row.get('error') or {}
    return row.get('status') in ('ok','ok_empty','partial','needs_confirmation') and not error


def unacknowledged_confirmation(row):
    return (row['tool']=='action_confirm' and row.get('status')=='partial'
        and (row.get('error') or {}).get('code')=='effect_outcome_uncertain'
        and not row.get('receipt_handle'))


def documents_complete(rows):
    groups={}
    for row in rows:
        data=row.get('data') or {}
        if row['tool']=='docs_read' and good(row) and isinstance(data,dict) and data.get('path'):
            ref=row.get('document_ref') or {}
            groups.setdefault((ref.get('id',data['path']),data.get('revision')),[]).append(row)
    # Every document actually selected for this outcome needs exact coverage.
    # A complete read for a different outcome is absent from these rows.
    revoked={(row['document_ref']['id'],row['document_ref']['revision']) for row in rows
        if row.get('document_ref') and (row.get('error') or {}).get('code')=='document_changed'}
    completed={key for key,group in groups.items() if complete_document(group)}
    # Only a source-confirmed revoked revision can be replaced, and only by
    # a complete current read of that same catalogue document identity.
    return bool(groups) and all(key in completed or key in revoked and any(
        other[0]==key[0] and other[1]!=key[1] for other in completed) for key in groups)


def completed_calculation(row):
    if not good(row) or row['tool'] not in CALCULATIONS:return False
    data=row.get('data') or {}
    if row['tool'] in ('plan_between_events','update_meal_plan'):
        return data.get('journey_coverage_complete') is True
    if row['tool']=='plan_calculate' and data.get('journey_coverage_complete') is True:return True
    return row.get('status')=='ok'


def completed_meal_margin(row):
    data=row.get('data') or {}
    margin=data.get('remaining_minutes')
    if (type(margin) in (int,float) and isfinite(margin)
            and isinstance(data.get('calculation_snapshot'),dict)
            and data.get('journey_coverage_complete') is True and completed_calculation(row)):
        return margin
    return None


def progress(state):
    result=[]
    missing_input=set((state.turn.get('required_user_input') or {}).get('outcome_ids',[]))
    for goal in state.turn.get('primary_outcomes',[]):
        number=goal['outcome_id']
        rows=rows_for(state,number);successful=[row for row in rows if good(row)]
        kind=state.turn.get('primary_governed_choices',{}).get(number)
        remaining_retained_operations=set()
        if kind=='manage_retained_detail':
            from jarvis.assistant_governed_operations import allowed_families
            remaining_retained_operations=allowed_families(state,number)
        expected='index' if goal['evidence_need']=='source_index' else 'content'
        source=any(row.get('evidence_handle') and
            (row.get('source_read') and row.get('source_role')==expected or
             expected=='content' and row.get('source_role')=='calculation') for row in successful)
        extent=goal['document_extent']
        if extent=='full_document':source=documents_complete(rows)
        elif extent=='selected_excerpt':source=any(row['tool']=='docs_read' for row in successful)
        from jarvis import assistant_required_inputs as inputs
        if inputs.required(state,goal['outcome_id']):source=source and inputs.complete(state,goal['outcome_id'])
        evidence_ready=source if goal['evidence_need'] in ('new_sources','source_index') or extent!='none' else True
        work=goal['work_need']
        tracks_saved_goal = state.turn.get('saved_goal_execution_selected') or (
            kind == 'saved_home_goal_or_routine_work' and goal['evidence_need'] == 'operation_results')
        saved_goal_result=tracks_saved_goal and next((row for row in rows
            if row['tool']=='home_goal_or_routine' and row['arguments'].get('operation')=='action_proposal'
            and row.get('status') in ('ok','partial','needs_confirmation','unavailable')),None)
        incomplete_goal=bool(saved_goal_result and saved_goal_result['status']=='partial')
        work_ready=(work=='none' or not incomplete_goal and any(
            completed_calculation(row) if work=='new_journey_timing' else
            (not row.get('source_read') and row.get('source_role')=='operation'
                and row.get('effect') not in ('read',None)) or row.get('context_changed')
            for row in successful))
        from jarvis.assistant_queries import complete as query_complete
        query_ready=query_complete(state,goal['outcome_id'])
        ready=evidence_ready and work_ready and query_ready and goal['outcome_id'] not in missing_input
        def blocks_outcome(row):
            error=row.get('error') or {}
            if error.get('code') in RECOVERABLE_READ_INPUTS or error.get('input_missing'):return False
            if error.get('code')=='retained_operation_mismatch' and remaining_retained_operations:
                return False
            if unacknowledged_confirmation(row):return True
            data=row.get('data') or {}
            failed_routes={'unavailable','failed','not_configured','no_route','unsupported_region',
                'source_error','routing_error','no_options_in_search_window'}
            journeys=data.get('journeys') if isinstance(data,dict) else None
            return (row.get('status') in ('unavailable','forbidden','stale')
                or isinstance(data,dict) and data.get('route_status') in failed_routes
                or isinstance(journeys,dict) and any(isinstance(leg,dict)
                    and leg.get('route_status') in failed_routes for leg in journeys.values()))
        blocked=incomplete_goal or any(blocks_outcome(row) for row in rows) or inputs.blocker(state,goal['outcome_id'])
        if state.turn.get('saved_goal_execution_selected'):
            blocked=blocked or any(row['tool']=='home_goal_or_routine' and row.get('source_read')
                and row['arguments'].get('operation')=='inspect' and (row.get('data') or {}).get('goals')==[]
                for row in successful)
        after=goal['after_outcomes']
        waiting=[number for number in after if not result[number-1]['ready']]
        result.append({**deepcopy(goal),'ready':ready,'waiting_for_outcomes':waiting,
            **({'observed_calendar_query_ready':query_ready} if state.turn.get('primary_queries_enabled') else {}),
            'observed_source_ready':evidence_ready,'observed_work_ready':work_ready,
            'observed_blocker':blocked,'observations':[{
                'tool':row['tool'],'status':row.get('status'),
                **{key:row[key] for key in ('evidence_handle','receipt_handle','observation_id') if row.get(key)}} for row in rows]})
        if kind:result[-1]['declared_operation_kind']=kind
        if kind=='replace_selected_detail' or remaining_retained_operations=={'replace_selected_detail'}:
            result[-1]['operation_target_workflow']={
                'target_reader':'memory_search','replacement_tool':'correct_detail',
                'target_is_retained_memory':True,'household_profile_is_not_a_target':True}
        if saved_goal_result:
            result[-1]['saved_goal_result_observed']=True
        elif state.turn.get('saved_goal_execution_selected'):
            result[-1]['operation_target_workflow']={'target_reader':'home_goal_or_routine',
                'reader_arguments':{'operation':'inspect'},'execution_arguments':{'operation':'action_proposal'},
                'target_requires_current_goal_handle':True}
        if extent!='none' and state.turn.get('primary_focus_enabled'):
            from jarvis.assistant_document_progress import document_progress,next_reads
            result[-1]['document_progress']=document_progress(rows)
            result[-1]['available_next_document_reads']=next_reads(result[-1],
                (state.turn.get('required_user_input') or {}).get('outcome_ids',[]))
        if state.turn.get('primary_required_inputs'):
            result[-1]['required_input_progress']=inputs.observations(state,goal['outcome_id'])
    return result


def call_work_need(name,*,source_read,effect,arguments=None):
    """Classify registered tool effects, never the user's request text."""
    if name in CALCULATIONS:return 'new_journey_timing'
    if name in CONTEXT_OPERATIONS or name=='assistant_context' and (arguments or {}).get('operation') in ('introduce','clear_identity'):
        return 'governed_operation'
    if source_read or name in ('assistant_context','capabilities_list','adjust_work_plan','calendar_revise_scope') or effect in (None,'read'):
        return 'none'
    return 'governed_operation'


def bind_call(call,state,*,read_only=False,required_work=None):
    ids=call.get('outcome_ids')
    known={row['outcome_id'] for row in state.turn.get('primary_outcomes',[])}
    if (not isinstance(ids,list) or not ids or any(type(number) is not int for number in ids)
            or len(ids)!=len(set(ids)) or not set(ids)<=known):
        raise ToolError('outcome_binding_required','Tag this call with the declared outcome number(s) it serves. No operation ran.')
    pending={row['outcome_id']:row for row in progress(state)}
    if any(pending[number].get('saved_goal_result_observed') for number in ids):
        raise ToolError('saved_goal_result_already_observed',
            'Use the recorded saved goal result and report any partial completion or required review. No new operation ran.')
    if required_work is not None:
        if required_work not in WORK:raise ToolError('invalid_work_binding','Choose a registered tool work class; no operation ran.')
        if required_work!='none' and not any(pending[number]['work_need']==required_work for number in ids):
            raise ToolError('outcome_work_binding_required','This registered tool performs '+required_work+
                '. Tag an outcome that actually declares that work, and complete all its predecessors first. A source-only outcome cannot relabel an operation. No operation ran.')
    shared=(read_only and len(ids)>1 and all(pending[number]['work_need']=='none'
            and pending[number]['evidence_need'] in ('new_sources','source_index') for number in ids)
        and len({pending[number]['document_extent'] for number in ids})==1)
    for number in ids:
        required=state.turn.get('required_user_input') or {}
        if number in required.get('outcome_ids',[]):
            raise ToolError('user_answer_required','Ask for this outcome’s missing input; independent outcomes may still continue.')
        if pending[number]['waiting_for_outcomes'] and not (shared
                and set(pending[number]['waiting_for_outcomes'])<=set(ids)):
            raise ToolError('outcome_predecessor_pending','Complete the predecessor(s) you declared before this outcome: '+
                ', '.join(map(str,pending[number]['waiting_for_outcomes']))+'. No operation ran.')
    return list(ids)


def work_bindings(state,required_work,*,read_only):
    from itertools import combinations
    ids=callable_ids(state);allowed=[]
    for size in range(1,len(ids)+1):
        for subset in combinations(ids,size):
            values=list(subset)
            try:bind_call({'outcome_ids':values},state,read_only=read_only,required_work=required_work)
            except ToolError:continue
            allowed.append(values)
    return allowed


def correlate_work(branches,tools,callable_outcome_ids):
    """Use the same executable owner sets in sizing and actual generation."""
    bindings={row['function']['name']:row['primary_work_bindings'] for row in tools if 'primary_work_bindings' in row}
    operations={row['function']['name']:row['primary_operation_bindings'] for row in tools if 'primary_operation_bindings' in row}
    browse_groups={tuple(ids) for row in tools for ids in row.get('primary_home_browse_bindings',[])}
    result=[]
    for branch in branches:
        name=branch['properties']['tool']['enum'][0]
        if name not in bindings:result.append(branch);continue
        discriminator=branch['properties'].get('arguments',{}).get('properties',{}).get('operation',{})
        if name=='home_discover' and browse_groups:
            ordinary=[ids for ids in bindings[name] if tuple(ids) not in browse_groups]
            broader=[ids for ids in bindings[name] if tuple(ids) in browse_groups]
            groups=[(None,ordinary,False),(None,broader,True)]
        elif name in operations:
            groups=[(value,operations[name].get(value,[]),False) for value in discriminator.get('enum',[])]
        else:
            groups=[(None,bindings[name],False)]
        for value,owners,browse_only in groups:
            allowed=[ids for ids in owners if set(ids)<=set(callable_outcome_ids)]
            if not allowed:continue
            selected=deepcopy(branch)
            selected['properties']['outcome_ids'].update(enum=allowed,maxItems=max(map(len,allowed)),
                items={'type':'integer','enum':sorted({number for values in allowed for number in values})})
            if browse_only:
                selected['properties']['arguments']={'type':'object','properties':{
                    'browse_catalogue':{'type':'boolean','enum':[True]}},
                    'required':['browse_catalogue'],'additionalProperties':False}
            elif value is not None:
                arguments=selected['properties']['arguments']
                arguments['properties']['operation']['enum']=[value]
                if 'oneOf' in arguments:
                    arguments['oneOf']=[variant for variant in arguments['oneOf']
                        if value in variant['properties']['operation'].get('enum',[])]
            result.append(selected)
    return result


def record_call(name,arguments,value,ids,state,*,source_read,effect,context_changed=False):
    row={
        'outcome_ids':list(ids),'tool':name,'arguments':deepcopy(arguments),
        'status':value.get('status'),'data':deepcopy(value.get('data')),
        'coverage':deepcopy(value.get('coverage')),'error':deepcopy(value.get('error')),
        'evidence_handle':value.get('evidence_handle'),
        'receipt_handle':(value.get('receipt') or {}).get('receipt_handle'),
        'source_read':bool(source_read),'source_role':source_role(name,value,source_read),
        'effect':effect,'context_changed':bool(context_changed)}
    document=state.handles.get(arguments.get('document_handle'),{}) if name=='docs_read' else {}
    if document.get('kind')=='document':row['document_ref']=deepcopy(document['value'])
    state.turn.setdefault('outcome_observations',[]).append(row)


def home_discovery_scope(arguments):
    return (arguments.get('query', '').casefold(), frozenset(arguments.get('domains', [])), arguments.get('cursor', ''))


def home_discovery_browse_owners(state):
    """Offer an unused broader scope for the owner of an empty filtered read."""
    from jarvis.assistant_required_inputs import pending_reads
    pending={number for row in pending_reads(state) if row['family']=='live_home_states'
        for number in row['outcome_ids']}
    offered=set()
    browsed=set()
    for row in state.turn.get('outcome_observations',[]):
        if row['tool']!='home_discover' or not row.get('source_read'):continue
        owners=tuple(sorted(row['outcome_ids']))
        if not pending.intersection(owners):continue
        if (not any(home_discovery_scope(row['arguments']))
                and row['status'] in ('ok','ok_empty','unavailable','forbidden','stale')
                and not (row.get('error') or {}).get('retryable')):
            browsed.add(owners)
        elif (row['status']=='ok_empty' and (row.get('data') or {}).get('broader_discovery_call')
                =={'tool':'home_discover','arguments':{'browse_catalogue':True}}
                and state.handles.get(row.get('evidence_handle'),{}).get('kind')=='evidence'):
            offered.add(owners)
    return offered-browsed


def source_attempt_finished(row,state):
    error=row.get('error') or {}
    proof=row.get('evidence_handle')
    observed=bool(proof and proof in state.handles and row['status'] in ('ok','ok_empty','partial') and not error)
    unavailable=row['status'] in ('unavailable','forbidden','stale') and not error.get('retryable')
    return observed or unavailable


def require_new_source_attempt(name,arguments,ids,state,*,document_page=None):
    """Keep one exact current result per read scope and outcome ownership."""
    if name=='docs_read' and document_page is None:return
    if name not in ('calendar_lookup','household_read','football_read','weather_read','home_discover',
            'web_open','web_read','docs_read') and not (
            name=='home_goal_or_routine' and arguments.get('operation')=='inspect') and not (
            name=='assistant_read' and arguments.get('case_handle')):return
    for row in reversed(state.turn.get('outcome_observations',[])):
        if (row['tool']!=name or not row.get('source_read')
                or set(row['outcome_ids'])!=set(ids)):
            continue
        if name=='home_discover':
            if home_discovery_scope(row['arguments'])!=home_discovery_scope(arguments):continue
        elif name=='web_read':
            previous=row['arguments']
            if (previous.get('source_handle')!=arguments.get('source_handle')
                    or (previous.get('cursor') or '')!=(arguments.get('cursor') or '')):continue
        elif name=='docs_read':
            previous=row['arguments']
            if (previous.get('document_handle')!=arguments.get('document_handle')
                    or (previous.get('cursor') or '')!=(arguments.get('cursor') or '')
                    or (previous.get('section') or '')!=(arguments.get('section') or '')):continue
        elif row['arguments']!=arguments:
            continue
        if name in ('web_open','web_read') and row['status'] not in ('ok','ok_empty','partial'):
            return
        if name=='docs_read' and (
                row.get('error') or row['status']!=document_page.get('status')
                or row.get('data')!=document_page.get('data') or row.get('coverage')!=document_page.get('coverage')):
            return
        if source_attempt_finished(row,state):
            if name=='docs_read':
                raise ToolError('source_read_already_observed',
                    'This document page already has exact coverage for this outcome. Use that observed page, '
                    'a returned continuation or the remaining input for a different declared outcome.',status='conflict')
            if name=='home_discover' and row.get('status')=='ok_empty':
                raise ToolError('source_read_already_observed',
                    'This entity search already returned no matching entries. It did not read device state. '
                    'Use its broader_discovery_call if offered or a different needed scope. No new search ran.',status='conflict')
            raise ToolError('source_read_already_observed',
                'This exact source request already returned a result for this outcome. Use the recorded result and its '
                'coverage or explain its actual limitation. For more records, select a returned continuation or a genuinely '
                'different needed scope. No new source read ran.',status='conflict')
        return


def owned_references(state,number):
    owned=set()
    for row in rows_for(state,number):
        if row.get('evidence_handle'):owned.add(row['evidence_handle'])
        data=row.get('data') or {}
        pending=data.get('pending_handle') if isinstance(data,dict) else None
        current=state.pending.get(pending,{})
        # A preview reference scopes validation/review, never execution. A
        # source read containing text that names a draft cannot acquire it.
        if (good(row) and not row.get('source_read') and row.get('source_role')=='operation'
                and row.get('effect') not in (None,'read') and current.get('binding')==state.binding
                and state.handles.get(pending,{}).get('kind')=='pending'):
            owned.add(pending)
    return owned


def final_schema(state,reference_values):
    from jarvis.assistant_queries import retired_proof_for_outcome
    branches=[]
    for goal in state.turn.get('primary_outcomes',[]):
        owned=owned_references(state,goal['outcome_id'])
        if goal['evidence_need'] in ('conversation','general_knowledge','prior_answer'):
            owned.update(reference_values)
        choices=[value for value in reference_values if value in owned
            and not retired_proof_for_outcome(state,goal['outcome_id'],value)]
        branches.append({'type':'object','properties':{
            'outcome_id':{'type':'integer','enum':[goal['outcome_id']]},
            'status':{'type':'string','enum':possible_results(state)[goal['outcome_id']] or ['answered','needs_user','blocked','waiting']},
            'references':{'type':'array','maxItems':30 if choices else 0,
                'items':{'type':'string',**({'enum':choices} if choices else {})},
                'description':'Actual source proofs or this outcome’s current pending review reference. A pending draft permits review only, never a claim that it was saved.'}},
            'required':['outcome_id','status','references'],'additionalProperties':False})
    if state.turn.get('primary_queries_enabled'):
        from jarvis.assistant_queries import required,proofs
        for branch in branches:
            number=branch['properties']['outcome_id']['enum'][0]
            for query in required(state,number):
                current=proofs(state,number,query)
                if current:branch['properties']['references']['description']+=' To answer this declared calendar query, include an actual owned calendar proof from: '+', '.join(sorted(current))+'.'
    from jarvis.assistant_required_inputs import observations as input_observations
    for branch in branches:
        number=branch['properties']['outcome_id']['enum'][0]
        for item in input_observations(state,number):
            if item['proof_handles']:
                branch['properties']['references']['description']+=' Include this chosen '+item['family']+' input proof: '+', '.join(item['proof_handles'])+'.'
    return {'type':'array','minItems':len(branches),'maxItems':len(branches),'items':{'oneOf':branches}}


def input_supported(goal,row,*,state=None):
    error=row.get('error') or {};data=row.get('data') or {}
    if error.get('requires_user_answer') or error.get('input_missing'):return True
    if (state is not None and state.turn.get('primary_focus_enabled')
            and goal['evidence_need']=='prior_answer'):
        # Rereading an unchanged source for an already delivered wording edit
        # is not a newly missing user input. Explicit tool input errors above
        # and a real prior clarification below remain supported.
        return False
    if (goal['work_need']=='new_journey_timing' and goal['document_extent']=='none'
            and row['tool'] in CALCULATIONS and isinstance(data,dict)
            and data.get('missing_journey_inputs')):return True
    if not good(row) or not row.get('source_read'):return False
    if state is not None and state.turn.get('primary_focus_enabled') and row['tool']=='memory_search':
        from jarvis.assistant_governed_operations import allowed_families
        operations=allowed_families(state,goal['outcome_id'])
        matches=data.get('memories') if isinstance(data,dict) else None
        if operations in ({'replace_selected_detail'},{'forget_selected_detail'}):
            return isinstance(matches,list) and len(matches)!=1
    if goal['work_need']!='none':return False
    if goal['document_extent']!='none':
        if row['tool']!='docs_search' or not isinstance(data,dict):return False
        matches=data.get('matches',[])
        return isinstance(matches,list) and len({item.get('document_handle') for item in matches if isinstance(item,dict)})!=1
    return row.get('source_role')==('index' if goal['evidence_need']=='source_index' else 'content')


def possible_results(state):
    choices={}
    for observed in progress(state):
        number=observed['outcome_id'];allowed=[]
        if not observed['waiting_for_outcomes'] and observed['ready']:allowed.append('answered')
        if (observed['evidence_need']=='conversation'
                or state.turn.get('primary_focus_enabled') and observed['evidence_need']=='prior_answer'
                    and (state.last_answer or {}).get('clarification')
                or any(input_supported(observed,row,state=state) for row in rows_for(state,number))):
            allowed.append('needs_user')
        if observed['observed_blocker']:allowed.append('blocked')
        if observed['after_outcomes'] and any(set(choices[previous]) & {'needs_user','blocked','waiting'}
                for previous in observed['after_outcomes']):allowed.append('waiting')
        choices[number]=allowed
    from jarvis.assistant_queries import restrict_results
    from jarvis.assistant_required_inputs import restrict_results as restrict_inputs
    return restrict_inputs(state,restrict_results(state,choices))


def can_submit(state):
    choices=possible_results(state)
    return bool(choices) and all(choices.values())


def callable_ids(state):
    rows={row['outcome_id']:row for row in progress(state)}
    blocked=set((state.turn.get('required_user_input') or {}).get('outcome_ids',[]))
    blocked.update(number for number,row in rows.items() if row.get('saved_goal_result_observed'))
    allowed={number for number,row in rows.items() if not row['waiting_for_outcomes'] and number not in blocked}
    # Only purely informational same-extent source outcomes can share a read
    # with their included source predecessor. Operations/timing stay ordered.
    def waiting_ancestors(number):
        return {ancestor for previous in rows[number]['waiting_for_outcomes']
            for ancestor in {previous,*waiting_ancestors(previous)}}
    for number,row in rows.items():
        involved={number,*waiting_ancestors(number)}
        if (not involved & blocked and all(rows[item]['work_need']=='none'
                and rows[item]['evidence_need'] in ('new_sources','source_index') for item in involved)
                and len({rows[item]['document_extent'] for item in involved})==1):allowed.add(number)
    return sorted(allowed)


def document_phase(state):
    if state.turn.get('documentation_catalogue_missing'):
        return False
    blocked=set((state.turn.get('required_user_input') or {}).get('outcome_ids',[]))
    active=[row for row in progress(state) if not row['observed_source_ready'] and not row['waiting_for_outcomes']
        and row['outcome_id'] not in blocked]
    return bool(active) and all(
        row['document_extent']!='none' and not any(
            item['state']=='pending' for item in row.get('required_input_progress', ()))
        for row in active)


def bookkeeping_access(state):
    observations=state.turn.get('outcome_observations') or []
    if state.turn.get('appointment_readiness_selected') and observations:
        latest=observations[-1]
        if (latest.get('tool')=='assistant_context' and (latest.get('arguments') or {}).get('operation')=='inspect'
                and good(latest)):
            # A consecutive inspection returns the same conversation. Page reads remain available.
            return False
    if state.turn.get('primary_queries_enabled'):
        eligible=set(callable_ids(state))
        return any(row['outcome_id'] in eligible and (
            row['evidence_need'] in ('conversation','prior_answer') or
            row['work_need']=='governed_operation')
            for row in progress(state))
    return any(
        row['evidence_need'] in ('conversation','prior_answer') or row['work_need']=='governed_operation'
        for row in state.turn.get('primary_outcomes',[]))


def reference_access(state):
    return any(row['kind']=='page' for row in state.handles.values()) or (
        not document_phase(state) and bookkeeping_access(state))


def answer_phase(state):
    rows=progress(state)
    return bool(rows) and all(row['ready']
        and not row['waiting_for_outcomes'] for row in rows)


def validate_final(args,state):
    goals=state.turn.get('primary_outcomes',[])
    if not goals:raise ToolError('outcomes_missing','Understand the current request before answering.')
    supplied=args.get('outcome_results',[])
    if (len(supplied)!=len(goals) or {row.get('outcome_id') for row in supplied}!={row['outcome_id'] for row in goals}):
        raise ToolError('outcome_results_missing','Address each declared outcome exactly once, with its own supporting proofs or actual blocker.')
    status={row['outcome_id']:row['status'] for row in supplied}
    selected=set(args.get('source_references',[]));attributed=set()
    observed={row['outcome_id']:row for row in progress(state)}
    meal_margins=set()
    for item in supplied:
        number=item['outcome_id'];goal=goals[number-1];rows=rows_for(state,number)
        owned=owned_references(state,number)
        refs=set(item['references']);attributed|=refs
        if not refs<=selected:raise ToolError('outcome_proof_not_selected','Each outcome proof must also be in your final source references.')
        if goal['evidence_need'] in ('new_sources','source_index','operation_results') and not refs<=owned:
            raise ToolError('outcome_proof_not_bound','This source proof was not read for this outcome. Bind an actual call to the intended outcome(s); another outcome cannot discharge it implicitly.')
        if item['status']=='answered':
            if any(status[previous]!='answered' for previous in goal['after_outcomes']):
                raise ToolError('outcome_predecessor_unresolved','An answered outcome needs its declared predecessors answered too; an unresolved question/blocker cannot simultaneously count as completed.')
            if not observed[number]['ready'] or observed[number]['waiting_for_outcomes']:
                raise ToolError('outcome_pending','The declared outcome still lacks its own actual source/calculation/operation result: '+goal['objective'])
            if goal['evidence_need']=='operation_results' and goal['work_need']=='new_journey_timing':
                calculation_proofs={row.get('evidence_handle') for row in rows if completed_calculation(row)}
                if not refs & calculation_proofs:
                    raise ToolError('outcome_calculation_proof_required','Select this outcome’s actual completed calculation proof. A calendar read, another outcome’s calculation or readiness alone cannot replace it.')
            if goal['evidence_need'] in ('new_sources','source_index'):
                expected='index' if goal['evidence_need']=='source_index' else 'content'
                source_proofs={row.get('evidence_handle') for row in rows if good(row)
                    and row.get('source_read') and (row.get('source_role')==expected
                        or expected=='content' and row.get('source_role')=='calculation')}
                if not refs & source_proofs:
                    raise ToolError('outcome_proof_required','Choose the actual content/index/calculation proof supporting this source outcome. Its pending draft reference scopes review but cannot replace source evidence.')
            if goal['evidence_need']=='prior_answer':
                previous=state.last_answer or {};prior=previous.get('answer_handle')
                if prior:
                    if prior not in refs:raise ToolError('prior_answer_proof_required','Use the actual previous-answer reference for this wording edit.')
                elif (not previous.get('answer') or args.get('presentation') not in ('shorten','translate','simplify')
                        or not set(previous.get('evidence_handles',[]))<=refs):
                    raise ToolError('prior_answer_proof_required','A wording edit without an answer capability must retain the actual delivered reply and its explicit source bindings. Existing source/receipt checks still apply.')
            if state.turn.get('primary_focus_enabled'):
                if goal['work_need']=='new_journey_timing':
                    meal_margins.update(completed_meal_margin(row) for row in rows
                        if row.get('evidence_handle') in refs)
                if goal['evidence_need']=='prior_answer' and args.get('presentation') in ('shorten','translate','simplify'):
                    retained=set(previous.get('evidence_handles',[])) & set(args.get('evidence_handles',[]))
                    for handle in retained:
                        tool=state.evidence_reads.get(handle,{}).get('tool')
                        if tool in CALCULATIONS:
                            meal_margins.add(completed_meal_margin({**state.get(handle,'evidence'),'tool':tool}))
        elif item['status']=='needs_user':
            allowed=(goal['evidence_need']=='conversation'
                or state.turn.get('primary_focus_enabled') and goal['evidence_need']=='prior_answer'
                    and (state.last_answer or {}).get('clarification')
                or any(input_supported(goal,row,state=state) for row in rows))
            if not args.get('clarification') or not allowed:
                raise ToolError('outcome_input_not_missing','Ask only for a missing user input established by the conversation or selected operation; an available unread source is not missing user input.')
        elif item['status']=='blocked':
            if not observed[number]['observed_blocker']:
                raise ToolError('outcome_blocker_not_observed','No actual source or operation failure establishes this blocker; correct API arguments and continue available reads.')
        elif item['status']=='waiting':
            if not goal['after_outcomes'] or not any(status[previous] in ('needs_user','blocked','waiting') for previous in goal['after_outcomes']):
                raise ToolError('outcome_not_waiting','Only a declared dependency on an unresolved input/blocker can defer this outcome.')
        else:raise ToolError('invalid_outcome_result','Choose a supported outcome result status.')
    proofs={handle for handle in selected if state.handles.get(handle,{}).get('kind') in ('evidence','answer')}
    if not proofs<=attributed:raise ToolError('unattributed_outcome_proof','Assign every selected source or previous-answer proof to its actual outcome.')
    from jarvis.assistant_queries import validate_final as validate_queries
    validate_queries(args,state)
    from jarvis.assistant_required_inputs import validate_proofs
    validate_proofs(args,state)
    from jarvis.assistant_qualifications import validate_meal_margin
    for margin in sorted(meal_margins-{None}):
        validate_meal_margin(args['answer'],margin)
