"""Turn-bound primary calendar reads, owner context and observed provenance.

Selectors are chosen by the primary. Registration is metadata, never a read,
permission or proof. Actual execution remains with the existing source tools.
"""
from copy import deepcopy
import re
from dataclasses import dataclass
from datetime import date,datetime,timedelta
from itertools import combinations
from zoneinfo import ZoneInfo

from jarvis.assistant_protocol import ToolError,validate
from jarvis import assistant_outcomes as outcomes

CALENDAR_READS=frozenset({'calendar_read','calendar_search','calendar_date','calendar_weekday',
    'calendar_period','calendar_upcoming','calendar_window','calendar_continue','preparation_read'})
REVISION_TOOL='calendar_revise_scope'
REVISION_KINDS=frozenset({'date','weekday','period','days_ahead','window'})
LOOKUP_UNAVAILABLE='No unread calendar lookup is currently available. Use the recorded result for a completed scope.'


@dataclass(frozen=True,slots=True)
class ReadInvocation:
    outcome_ids:tuple[int,...]
    turn_id:str
    generation:int

    @classmethod
    def current(cls,state,ids):return cls(tuple(ids),state.turn['id'],state.generation)


def active(state):return bool(state is not None and state.turn.get('primary_queries_enabled'))


def current_turn(state):
    return bool(active(state) and state.turn.get('primary_query_generation')==state.generation
        and state.turn.get('primary_query_turn_id')==state.turn['id'])


def declaration_schema(selector):
    """Project the real selector grammar; no relative-date interpretation."""
    branches=[]
    for original in selector['oneOf']:
        branch=deepcopy(original);props=branch['properties']
        if 'member_ids' in props and 'member_ids' not in branch['required']:branch['required'].append('member_ids')
        if props['kind']['enum']==['period'] and 'following_week' in props['period']['enum']:
            ordinary=deepcopy(branch);ordinary['properties']['period']['enum'].remove('following_week')
            ordinary['properties'].pop('task_handle',None)
            ordinary['required']=[key for key in ordinary['required'] if key!='task_handle']
            if ordinary['properties']['period']['enum']:branches.append(ordinary)
            if 'task_handle' not in props:continue
            props['period']['enum']=['following_week']
            if 'task_handle' not in branch['required']:branch['required'].append('task_handle')
        branches.append(branch)
    return {'oneOf':[{'type':'object','properties':{'kind':{'type':'string','enum':['none']}},
        'required':['kind'],'additionalProperties':False},*branches]}


def validate_literal(selector,range_check=None):
    """Check representations; never replace an intended person or date."""
    if selector['kind'] not in ('date','window'):return
    try:
        if selector['kind']=='date':
            day=date.fromisoformat(selector['date'])
            if day.isoformat()!=selector['date']:raise ValueError('Noncanonical date')
            begin=datetime(day.year,day.month,day.day,tzinfo=ZoneInfo('Europe/Oslo'))
            start,end=begin.isoformat(),(begin+timedelta(days=1)).isoformat()
        else:start,end=selector['start'],selector['end']
        if range_check is not None:range_check(start,end)
        else:
            a,b=(datetime.fromisoformat(value.replace('Z','+00:00')) for value in (start,end))
            if not a.tzinfo or not b.tzinfo or not 0<b.timestamp()-a.timestamp()<=32*86400+3600:raise ValueError('Invalid aware interval')
    except (ValueError,TypeError,ToolError):
        raise ToolError('invalid_value','The declared calendar query has an invalid literal date or bounded timezone-aware interval. Correct its representation for the original request; no read or action occurred.',status='conflict') from None


def begin(state,selectors,schema):
    if len(selectors)!=len(state.turn['primary_outcomes']):raise ValueError('Missing primary query definition')
    # Validate everything before enabling a registry or creating references.
    for selector in selectors:validate(selector,schema);validate_literal(selector)
    state.turn['primary_queries_enabled']=True
    state.turn['primary_query_generation']=state.generation
    state.turn['primary_query_turn_id']=state.turn['id']
    state.turn['primary_query_schema']=deepcopy(schema)
    state.turn['primary_queries']={};state.turn['primary_query_pages']={}
    state.turn.pop('primary_query_revision',None)
    state.turn.pop('primary_query_scope_feedback',None)
    for number,selector in enumerate(selectors,1):register(state,selector,[number])


def register(state,selector,owners,*,origin='primary_declaration',parent='',schema=None):
    if not current_turn(state):raise ValueError('The primary query turn expired before registration')
    validate(selector,schema if schema is not None else state.turn['primary_query_schema']);validate_literal(selector)
    if selector['kind']=='none':return ''
    known={row['outcome_id'] for row in state.turn['primary_outcomes']}
    if not owners or len(set(owners))!=len(owners) or any(type(number) is not int or number not in known for number in owners):
        raise ValueError('A query requires explicit current outcome owners')
    if parent and not current_row(state,state.turn['primary_queries'].get(parent)):raise ValueError('Unknown or expired query continuation parent')
    ref=state.handle('primary_query',{'turn_id':state.turn['id'],'generation':state.generation,'selector':deepcopy(selector),'parent':parent})
    row=state.turn['primary_queries'].setdefault(ref,{'selector':deepcopy(selector),'owners':[],
        'origin':origin,'parent':parent,'turn_id':state.turn['id'],'generation':state.generation})
    row['owners']=list(dict.fromkeys([*row['owners'],*owners]))
    return ref


def allowed_bindings(state,owners):
    values=[]
    for size in range(1,len(owners)+1):
        for subset in combinations(sorted(owners),size):
            try:outcomes.bind_call({'outcome_ids':list(subset)},state,read_only=True)
            except ToolError:continue
            values.append(list(subset))
    return values


def lookup_bindings(state,ref):
    bindings=allowed_bindings(state,owners(state,ref))
    if not state.turn.get('primary_focus_enabled'):return bindings
    unread=[]
    for ids in bindings:
        try:outcomes.require_new_source_attempt('calendar_lookup',{'query_reference':ref},ids,state)
        except ToolError as exc:
            if exc.code!='source_read_already_observed':raise
        else:unread.append(ids)
    return unread


def available(state):
    if not current_turn(state):return []
    eligible=set(outcomes.callable_ids(state))
    return [ref for ref,row in state.turn['primary_queries'].items()
        if current_row(state,row) and eligible.intersection(owners(state,ref)) and lookup_bindings(state,ref)]


def current_row(state,row):
    return bool(row and row.get('turn_id')==state.turn['id'] and row.get('generation')==state.generation)


def owners(state,ref):
    row=state.turn.get('primary_queries',{}).get(ref)
    if not current_row(state,row):return []
    revision=state.turn.get('primary_query_revision')
    if revision and revision['superseded'] and root(state,ref)==revision['superseded']:
        return [number for number in row['owners'] if number!=revision['owner']]
    return row['owners']


def reference_context(state):
    return [{'query_reference':ref,'selector':row['selector'],'owners':current,
        **({'parent':row['parent']} if row['parent'] else {})}
        for ref,row in state.turn['primary_queries'].items() if (current:=owners(state,ref))]


def revision_selector(schema):
    return {'oneOf':[deepcopy(branch) for branch in schema['oneOf']
        if set(branch['properties']['kind']['enum'])<=REVISION_KINDS]}


def complete_calendar_scope(packet):
    """Return comparable date, member and source fields of a complete calendar read."""
    data = packet.get('data') or {}
    coverage = packet.get('coverage') or {}
    scope = data.get('query_scope') or {}
    if (packet.get('status') not in ('ok', 'ok_empty') or packet.get('error')
            or coverage.get('failures') or coverage.get('truncated') or coverage.get('refresh_limited')
            or data.get('cursor') or data.get('source_limitations') or not isinstance(data.get('events'), list)):
        return None
    start, end = scope.get('start'), scope.get('end_exclusive')
    sources, members = scope.get('source_ids'), scope.get('member_ids')
    if not (isinstance(start, str) and isinstance(end, str) and isinstance(sources, list) and sources
            and isinstance(members, list) and members):
        return None
    returned = {row.get('source_id') for row in packet.get('sources', ())}
    if not set(sources) <= returned:
        return None
    return start, end, tuple(sorted(members)), tuple(sorted(sources))


def previous_delivered_calendar_proof(state):
    """Return the unique dated search proof selected for the last delivered reply."""
    handles = [handle for handle in dict.fromkeys((state.last_answer or {}).get('evidence_handles', ()))
        if state.evidence_reads.get(handle, {}).get('tool') == 'calendar_search'
        and state.handles.get(handle, {}).get('kind') == 'evidence']
    return handles[0] if len(handles) == 1 else None


def previous_delivered_calendar_query(state, schema, allowed_sources):
    """Prepare an available reread of one prior selected, complete calendar scope."""
    handle = previous_delivered_calendar_proof(state)
    if not handle:
        return None
    scope = complete_calendar_scope(state.get(handle,'evidence'))
    if scope is None:
        return None
    start, end, members, sources = scope
    if not set(sources) <= allowed_sources:
        return None
    handles = {row['value']['entity']: handle for handle, row in state.handles.items()
        if row['kind'] == 'source' and row['value'].get('entity') in sources}
    if len(handles) != len(sources):
        return None
    selector = {'kind':'window', 'start':start, 'end':end,
        'member_ids':list(members), 'source_handles':[handles[source] for source in sources]}
    try:
        validate(selector, schema)
        validate_literal(selector)
    except ToolError:
        return None
    return selector


def stale_occurrence_scope(state,selector):
    """Offer the prior checked window for one stale appointment, without a read."""
    handles=selector.get('event_handles',[])
    if len(handles)!=1:
        return None
    reference=state.get(handles[0],'event')
    members=(reference.get('event') or {}).get('members')
    source_handle=next((handle for handle,row in state.handles.items()
        if row['kind']=='source' and row['value'].get('entity')==reference['entity']),None)
    if not members or not source_handle:
        return None
    scope={'kind':'window','start':reference['start'],'end':reference['end'],
        'member_ids':members,'source_handles':[source_handle]}
    try:
        validate(scope,revision_selector(state.turn['primary_query_schema']))
        validate_literal(scope)
    except ToolError:
        return None
    return deepcopy(scope)


def empty_timing_calendar_queries(state):
    """Find a single empty calendar input for each unfinished timing outcome."""
    if not current_turn(state):
        return {}
    empty = {}
    for goal in state.turn['primary_outcomes']:
        if (goal['work_need'] != 'new_journey_timing' or goal['evidence_need'] != 'new_sources'
                or goal['document_extent'] != 'none'):
            continue
        number = goal['outcome_id']
        refs = required(state, number)
        if len(refs) != 1 or state.turn['primary_queries'][refs[0]]['selector']['kind'] not in REVISION_KINDS:
            continue
        rows = outcomes.rows_for(state, number)
        if any(outcomes.completed_calculation(row) for row in rows):
            continue
        for row in reversed(rows):
            if (row['tool'] == 'calendar_lookup' and row.get('source_read')
                    and row['arguments'].get('query_reference') == refs[0]):
                coverage, data = row.get('coverage') or {}, row.get('data') or {}
                if (row['status'] == 'ok_empty' and not row.get('error') and row.get('evidence_handle')
                        and data.get('events') == [] and not data.get('cursor')
                        and not data.get('source_limitations')
                        and not any(coverage.get(key) for key in ('failures', 'truncated', 'refresh_limited'))):
                    empty[number] = refs[0]
                break
    return empty


def revision_owners(state):
    """Offer one correction of a read scope without changing any goal."""
    if (not current_turn(state) or not state.turn.get('primary_focus_enabled')
            or outcomes.document_phase(state)
            or state.turn.get('primary_query_revision')
            or (state.turn.get('request_plan') or {}).get('requested_presentation') in ('shorten','translate','simplify')
            or state.turn.get('receipt_handles') or state.turn.get('context_operations')
            or any(row.get('created_turn_id')==state.turn['id'] for row in state.pending.values())):return []
    goals=state.turn['primary_outcomes'];observations=state.turn.get('outcome_observations',[])
    if any(row.get('effect') not in (None,'read','context') for row in observations):return []
    callable_now=outcomes.callable_ids(state);eligible=[]
    empty_timing = empty_timing_calendar_queries(state)
    from jarvis import assistant_required_inputs as inputs
    for goal in goals:
        number=goal['outcome_id']
        if (number not in callable_now or goal['document_extent']!='none'
                or goal['evidence_need'] not in ('new_sources','conversation')
                or (goal['work_need']!='none' and number not in empty_timing)):continue
        try:outcomes.bind_call({'outcome_ids':[number]},state)
        except ToolError:continue
        if not (required(state,number) or 'dated_calendar_content' in inputs.required(state,number)
                or state.turn.get('primary_query_scope_feedback')):continue
        downstream={number}
        for later in goals[number:]:
            if downstream.intersection(later['after_outcomes']):downstream.add(later['outcome_id'])
        downstream.remove(number)
        if any(downstream.intersection(row['outcome_ids']) and row['tool'] not in ('capabilities_list',REVISION_TOOL)
                for row in observations):continue
        eligible.append(number)
    return eligible


def revise(state,selector,invocation,range_check):
    """Register an explicitly chosen replacement; no source or effect runs."""
    eligible=revision_owners(state)
    if not eligible or not isinstance(invocation,ReadInvocation) or len(invocation.outcome_ids)!=1:
        raise ToolError('calendar_revision_unavailable','Only one current read outcome can revise its dated calendar selector; no source was read.')
    owned_invocation(state,invocation,eligible)
    number=invocation.outcome_ids[0]
    validate(selector,revision_selector(state.turn['primary_query_schema']))
    validate_literal(selector,range_check)
    previous=required(state,number)
    if len(previous)>1 or any(state.turn['primary_queries'][ref]['selector']==selector for ref in previous):
        raise ToolError('calendar_revision_unchanged','Choose a different dated scope for the original outcome; no source was read.')
    ref=register(state,selector,[number])
    state.turn['primary_query_revision']={'owner':number,'superseded':previous[0] if previous else '', 'current':ref}
    return ref


def owned_invocation(state,invocation,owners):
    if (not current_turn(state) or not isinstance(invocation,ReadInvocation) or invocation.turn_id!=state.turn['id']
            or invocation.generation!=state.generation or not invocation.outcome_ids
            or not set(invocation.outcome_ids)<=set(owners)
            or len(set(invocation.outcome_ids))!=len(invocation.outcome_ids)
            or sorted(invocation.outcome_ids) not in allowed_bindings(state,owners)):
        raise ToolError('query_outcome_mismatch','Use an actual current invocation bound only to the outcomes owning this query. No source was read.',status='conflict')


def calendar_page_owners(state, handle):
    """Return the current owner restriction for an already observed calendar page."""
    held = state.turn.get('primary_query_pages', {}).get(handle)
    if held:
        ref = held['query_reference']
        return set(held['owners']) & set(owners(state, ref)), ref
    if state.turn.get('primary_focus_enabled'):
        page = state.handles.get(handle, {})
        if page.get('kind') == 'page':
            origins = calendar_proof_origins(state, page['value'].get('evidence_handle'))
            if origins:
                return set().union(*(set(row['outcome_ids']) & set(owners(state, ref))
                                     for row, ref in origins)), None
    return None, None


def calendar_page_bindings(state, pages):
    """Publish the same current calendar page-owner restriction used by dispatch."""
    bindings = {}
    for handle in pages:
        restricted, _ = calendar_page_owners(state, handle)
        if restricted is not None:
            bindings[handle] = allowed_bindings(state, restricted)
    return bindings


def lookup_parameters(refs):
    return {'type':'object','properties':{
        'query_reference':{'type':'string','enum':refs,'maxLength':512},
        'view':{'type':'string','enum':['titles_and_times','full_details'],
                'description':'For a schedule overview (what is planned, what is on, or when), choose titles_and_times. Choose full_details when the question asks for information beyond appointment names and start times, such as location or preparation.'}},
        'required':['query_reference'],'additionalProperties':False}


def prepare(name,arguments,state,invocation):
    """Return a literal selected read and provenance for host dispatch."""
    if not current_turn(state):raise ToolError('query_expired','The primary query turn expired. No source was read.',status='conflict')
    if name in CALENDAR_READS:
        raise ToolError('declared_query_reference_required','Use calendar_lookup with your own declared query reference. No calendar source was read.',status='conflict')
    if name=='calendar_lookup':
        refs=available(state)
        if not refs:raise ToolError('calendar_query_not_declared',LOOKUP_UNAVAILABLE,status='conflict')
        validate(arguments,lookup_parameters(refs))
        ref=arguments['query_reference'];row=state.turn['primary_queries'][ref]
        if not current_row(state,row):
            raise ToolError('query_expired','The query belongs to an earlier turn or generation. No source was read.',status='conflict')
        owned_invocation(state,invocation,owners(state,ref))
        if state.turn.get('primary_focus_enabled'):
            outcomes.require_new_source_attempt(name,arguments,invocation.outcome_ids,state)
        return {'selector':deepcopy(row['selector'])},ref
    if name=='assistant_context' and arguments.get('operation')=='read_page':
        restricted, ref = calendar_page_owners(state, arguments.get('page_handle'))
        if ref and not current_row(state, state.turn['primary_queries'].get(ref)):
            raise ToolError('query_expired','The result page belongs to an earlier query generation. No source was read.',status='conflict')
        if restricted is not None:
            owned_invocation(state, invocation, restricted)
            return arguments, ref
    return arguments,None


def observe(value,ref,state,invocation,continuation_schema):
    if not ref:return value
    row=state.turn['primary_queries'][ref]
    if not current_row(state,row):raise ToolError('query_expired','The query changed while its read was running. No current proof was recorded.',status='conflict')
    owned_invocation(state,invocation,owners(state,ref))
    page=value.get('coverage',{}).get('page_handle')
    if page and not value.get('error'):
        held=state.turn['primary_query_pages'].setdefault(page,{'query_reference':ref,'owners':[]})
        held['owners']=list(dict.fromkeys([*held['owners'],*invocation.outcome_ids]))
    cursor=(value.get('data') or {}).get('cursor')
    if cursor and not value.get('error'):
        continuation=register(state,{'kind':'continue','cursor':cursor},invocation.outcome_ids,
            origin='returned_continuation',parent=ref,schema=continuation_schema)
        value=deepcopy(value)
        value['data'].update(next_query_reference=continuation,next_page_tool='calendar_lookup',
            next_page_arguments={'query_reference':continuation})
    return value


def required(state,number):
    return [ref for ref,row in state.turn.get('primary_queries',{}).items()
        if row['origin']=='primary_declaration' and number in owners(state,ref)]


def complete(state,number):
    if not active(state):return True
    if not current_turn(state):return False
    return all(any(row['tool']=='calendar_lookup' and row.get('source_read') and outcomes.good(row)
        and row.get('evidence_handle') and (row.get('arguments') or {}).get('query_reference')==ref
        for row in outcomes.rows_for(state,number)) for ref in required(state,number))


def blocker(state,number):
    if not current_turn(state):return False
    from jarvis import assistant_required_inputs as inputs
    if ('dated_calendar_content' in inputs.required(state,number)
            and (state.turn.get('primary_required_inputs') or {}).get('calendar_read_denied') is True):
        # Actual calendar denial prevents the declared read. This is only
        # a blocker, never a completed query or a source/proof observation.
        return True
    refs=set(required(state,number));goal=state.turn['primary_outcomes'][number-1]
    for row in outcomes.rows_for(state,number):
        error=row.get('error') or {}
        if (row.get('status') not in ('unavailable','forbidden','stale')
                or error.get('code') in outcomes.RECOVERABLE_READ_INPUTS or error.get('input_missing')):continue
        if row['tool']=='calendar_lookup' and (row.get('arguments') or {}).get('query_reference') in refs:return True
        if goal['work_need']=='new_journey_timing' and row['tool'] in outcomes.CALCULATIONS:return True
        if (goal['work_need']=='governed_operation' and row.get('source_role')=='operation'
                and row.get('effect') not in (None,'read')):return True
    return False


def root(state,ref):
    rows=state.turn.get('primary_queries',{});seen=set()
    while ref in rows and ref not in seen:
        seen.add(ref);row=rows[ref]
        if not current_row(state,row):return None
        if not row['parent']:return ref
        ref=row['parent']
    return None


def observation_root(state,row):
    args=row.get('arguments') or {}
    if row['tool']=='calendar_lookup':return root(state,args.get('query_reference'))
    if row['tool']=='assistant_context' and args.get('operation')=='read_page':
        held=state.turn.get('primary_query_pages',{}).get(args.get('page_handle'),{})
        return root(state,held.get('query_reference'))
    return None


def calendar_proof_origins(state,handle):
    if not handle:return []
    return [(row,ref) for row in state.turn.get('outcome_observations',[])
        if row['tool']=='calendar_lookup' and row.get('source_read') and row.get('evidence_handle')==handle
        and (ref:=(row.get('arguments') or {}).get('query_reference')) and root(state,ref)]


def retired_proof_for_outcome(state,number,handle):
    """No outcome can borrow a retired calendar read through a loose reply slot."""
    revision=state.turn.get('primary_query_revision')
    if not revision or not revision['superseded']:return False
    origins=calendar_proof_origins(state,handle)
    if not any(root(state,ref)==revision['superseded'] for _,ref in origins):return False
    # The exact handle can still be supported by a fresh read of the new
    # root or by a genuinely still-owned original read for a sibling.
    return not any(outcomes.good(row) and number in row['outcome_ids'] and number in owners(state,ref)
        for row,ref in origins)


def superseded_observation(state,number,row):
    revision=state.turn.get('primary_query_revision')
    if not revision or not revision['superseded'] or revision['owner']!=number:return False
    if observation_root(state,row)==revision['superseded']:return True
    if row['tool']!='assistant_context' or (row.get('arguments') or {}).get('operation')!='read_page':return False
    roots={root(state,ref) for original,ref in calendar_proof_origins(state,row.get('evidence_handle'))
        if number in original['outcome_ids']}
    return revision['superseded'] in roots and revision['current'] not in roots


def appointment_handles(data):
    return {row['event_handle'] for row in data.get('events',[]) if isinstance(row,dict) and row.get('event_handle')} if isinstance(data,dict) else set()


def proofs(state,number,query):
    values=set()
    if not current_turn(state) or not current_row(state,state.turn.get('primary_queries',{}).get(query)):return values
    for row in outcomes.rows_for(state,number):
        if not outcomes.good(row) or not row.get('evidence_handle'):continue
        args=row.get('arguments') or {};ref=None
        if row['tool']=='calendar_lookup':ref=args.get('query_reference')
        elif row['tool']=='assistant_context' and args.get('operation')=='read_page':
            held=state.turn.get('primary_query_pages',{}).get(args.get('page_handle'),{})
            if number in held.get('owners',[]):ref=held.get('query_reference')
        if ref and root(state,ref)==query:values.add(row['evidence_handle'])
    return values


def validate_final(args,state):
    if not active(state):return
    if not current_turn(state):raise ToolError('query_expired','The primary query turn changed before final proof validation.',status='conflict')
    for item in args.get('outcome_results',[]):
        number=item['outcome_id']
        if any(retired_proof_for_outcome(state,number,handle) for handle in item['references']):
            raise ToolError('superseded_calendar_proof','Choose current, owned calendar proof for this outcome; the retired read cannot support it.')
        retired=[row for row in state.turn.get('outcome_observations',[]) if number in row['outcome_ids']
            and superseded_observation(state,number,row)]
        if retired:
            old={row.get('evidence_handle') for row in retired}
            revision=state.turn['primary_query_revision']
            current=proofs(state,number,revision['current'])
            old_events=set().union(*(appointment_handles(row.get('data')) for row in retired))
            independent=set().union(*(set(outcome['references']) & proofs(state,outcome['outcome_id'],revision['superseded'])
                for outcome in args['outcome_results'] if outcome['outcome_id']!=number and outcome['status']=='answered'))
            current_events=set().union(*(appointment_handles(state.get(proof,'evidence').get('data'))
                for proof in args.get('evidence_handles',[]) if proof in current or proof in independent or proof not in old))
            if set(args.get('focus_event_handles',[])) & (old_events-current_events):
                raise ToolError('superseded_calendar_focus','Choose appointment focus from the current selected reads after correcting the calendar scope.')
        if item['status'] in ('needs_user','blocked') and not complete(state,number):
            if item['status'] not in outcomes.possible_results(state).get(number,[]):
                raise ToolError('outcome_query_unread','The declared query remains unread. Only an actual owned operation missing-input result or observed blocker can defer it.')
        if item['status']=='answered':
            for query in required(state,number):
                if not set(item['references']) & proofs(state,number,query):
                    raise ToolError('outcome_calendar_proof_required','Choose this outcome’s actual declared calendar proof or its own continuation proof. A profile read is not a calendar proof.')


def restrict_results(state,choices):
    if not active(state):return choices
    if not current_turn(state):return {number:[] for number in choices}
    for number,values in choices.items():
        if complete(state,number):continue
        goal=state.turn['primary_outcomes'][number-1]
        explicit_input=any((row.get('error') or {}).get('requires_user_answer')
            or (row.get('error') or {}).get('input_missing')
            or (goal['work_need']=='new_journey_timing' and row['tool'] in outcomes.CALCULATIONS
                and isinstance(row.get('data'),dict) and row['data'].get('missing_journey_inputs'))
            for row in outcomes.rows_for(state,number))
        choices[number]=[value for value in values if value!='answered'
            and (value!='needs_user' or explicit_input) and (value!='blocked' or blocker(state,number))]
    return choices


def validate_declaration(value,schema,path='arguments'):
    # Compact one trusted repeated definition for the sampler. Expand that
    # exact host-owned ref before the unchanged finite protocol validator.
    # No general/model-provided reference resolver or untyped arguments.
    definitions=schema.get('$defs',{})
    def expand(node,stack=()):
        if isinstance(node,dict):
            if '$ref' in node:
                ref=node['$ref'];name=ref.removeprefix('#/$defs/') if isinstance(ref,str) else ''
                if (set(node)!={'$ref'} or not isinstance(ref,str) or not ref.startswith('#/$defs/')
                        or name not in definitions or name in stack
                        or not (name in ('primary_calendar_query','primary_dated_target_query',
                            'primary_departure_day_query','primary_special_inputs')
                            or re.fullmatch(r'(?:work_slot|primary_input_slot)_\d+',name))):
                    raise ValueError('Unsupported host schema reference')
                return expand(deepcopy(definitions[name]),(*stack,name))
            return {key:expand(item,stack) for key,item in node.items()}
        if isinstance(node,list):return [expand(item,stack) for item in node]
        return node
    validate(value,expand(schema),path)

def query_grammar_schema(node):
    # Same installed-backend compatibility as the public structured turn.
    # Full original bounds stay in the prompt and finite host validator.
    if isinstance(node,dict):
        return {key:query_grammar_schema(item) for key,item in node.items()
            if not (key=='maxLength' and isinstance(item,int) and item>=2000)}
    if isinstance(node,list):return [query_grammar_schema(item) for item in node]
    return node


def correlate(branches, tools, callable_ids):
    """Offer only the owner sets that can use a query or restore its page."""
    metadata = {row['function']['name']: row.get('primary_query_bindings', {}) for row in tools}
    callable_ids = set(callable_ids)
    result = []
    for branch in branches:
        props = branch['properties']
        name = props['tool']['enum'][0]
        bindings = metadata.get(name)
        arguments = props.get('arguments')
        if not bindings or not arguments:
            result.append(branch)
            continue
        field = 'query_reference' if name == 'calendar_lookup' else 'page_handle'
        for variant in arguments.get('oneOf', [arguments]):
            values = variant['properties'].get(field, {}).get('enum', [])
            if not values:
                selected = deepcopy(branch)
                selected['properties']['arguments'] = deepcopy(variant)
                result.append(selected)
                continue
            groups = {}
            for value in values:
                if value not in bindings:
                    groups.setdefault(None, []).append(value)
                    continue
                allowed = tuple(tuple(ids) for ids in bindings[value] if set(ids) <= callable_ids)
                if allowed:
                    groups.setdefault(allowed, []).append(value)
            for allowed, refs in groups.items():
                selected = deepcopy(branch)
                selected['properties']['arguments'] = deepcopy(variant)
                selected['properties']['arguments']['properties'][field]['enum'] = refs
                if allowed is not None:
                    selected['properties']['outcome_ids'].update(
                        enum=[list(ids) for ids in allowed], maxItems=max(map(len, allowed)),
                        items={'type': 'integer', 'enum': sorted({number for ids in allowed for number in ids})})
                result.append(selected)
    return result
