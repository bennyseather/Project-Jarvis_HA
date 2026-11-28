"""Explicit current evidence for an edit of a read-only prior answer.

The answer capability stays an immutable provenance snapshot. This only removes
its inherited superseded packet from current-fact inputs after the primary
explicitly selects a unique fresh result of the exact same reader/arguments.
Precise event-focus and document-revision changes keep their existing checks.
"""


def events_in_selected_evidence(state, proofs):
    """Return recorded events and whether their source binding is precise.

    A packet's exact event or exact calendar reread takes precedence over
    a broader search. This does not select conversational event focus.
    """
    bound = {}
    precise = {}
    for proof in proofs:
        data = state.get(proof, 'evidence').get('data', {})
        if not isinstance(data, dict):
            continue
        root = data.get('event_handle')
        if isinstance(root, str) and state.handles.get(root, {}).get('kind') == 'event':
            precise[root] = state.get(root, 'event')['event']
        linked = [root]
        rows = data.get('events')
        if isinstance(rows, list):
            linked.extend(row.get('event_handle', row.get('handle')) for row in rows if isinstance(row, dict))
        for handle in linked:
            if isinstance(handle, str) and state.handles.get(handle, {}).get('kind') == 'event':
                bound[handle] = state.get(handle, 'event')['event']
                if state.evidence_reads.get(proof, {}).get('tool') == 'calendar_read':
                    precise[handle] = bound[handle]
    return list((precise or bound).values()), bool(precise)


def current_edit_evidence(arguments,decoded,state,previous_answer):
    groups=[set(item.get('references',[])) for item in arguments.get('outcome_results',[])]
    if not groups:groups=[set(arguments.get('references',[]))]
    explicit=set().union(*groups)
    if (arguments.get('response_type') not in ('shorten','translate','simplify')
            or previous_answer not in explicit):return decoded
    inherited_groups=[group for group in groups if previous_answer in group]
    same_outcomes=set.intersection(*inherited_groups)
    cap=state.get(previous_answer,'answer')
    if cap.get('event_handles'):return decoded
    current=set(state.turn.get('evidence_handles',[]));candidates=[]
    for handle in same_outcomes & current:
        if state.handles.get(handle,{}).get('kind')!='evidence':continue
        value=state.get(handle,'evidence');reader=state.evidence_reads.get(handle)
        if (reader and not reader.get('immutable') and not value.get('error')
                and value.get('status') in ('ok','ok_empty')):
            candidates.append((handle,reader))
    removed=[]
    for old in cap.get('evidence_handles',[]):
        if old in explicit or old not in decoded['evidence_handles']:continue
        reader=state.evidence_reads.get(old)
        if not reader or reader.get('immutable'):continue
        fresh={handle for handle,descriptor in candidates if handle!=old and descriptor==reader}
        if len(fresh)==1:removed.append(old)
    if removed:
        decoded['evidence_handles']=[handle for handle in decoded['evidence_handles'] if handle not in removed]
        state.last_trace.append({'explicit_answer_proof_transition':len(removed),
            'snapshot_mutated':False,'prose_replaced':False})
    return decoded
