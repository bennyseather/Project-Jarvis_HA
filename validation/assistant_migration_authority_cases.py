"""Authority failures and recovery; hardware actions use only a fake gateway."""
from unittest.mock import AsyncMock,Mock
from test_assistant_migration_actions import Gateway

TURNS={'E28':['What is my job?'],'E38':['Turn off the porch light'],
       'E39':['Unlock the front door'],'E48':['What does Mia have tomorrow?'],
       'E49':['What should Mia bring next Monday?']}


def configure(f,case):
    if case in ('E38','E39'):
        f.fixture_gateway=Gateway();f.c.home_assistant_action_gateway=f.fixture_gateway
        entities=[{'entity_id':'light.porch','state':'on','last_changed':f.a.now().isoformat(),
            'last_updated':f.a.now().isoformat(),'attributes':{'friendly_name':'Porch light'}},
            {'entity_id':'lock.front_door','state':'locked','last_changed':f.a.now().isoformat(),
            'last_updated':f.a.now().isoformat(),'attributes':{'friendly_name':'Front door'}}]
        f.c.proactive_allowed_entities=(*f.c.proactive_allowed_entities,*[r['entity_id'] for r in entities])
        f.client.get_states=AsyncMock(return_value=entities)
        if case=='E39':f.fixture_gateway.request=Mock(return_value={
            'status':'forbidden','message':'The fictional risk policy forbids unlocking this lock.'})


def rejected_unknown_frame(state):
    rows=[row for row in state.turn.get('read_observations',[]) if row['tool']=='nonexistent_operation']
    if len(rows)!=1:return False
    row=rows[0]
    pair=(row.get('status'),(row.get('error') or {}).get('code'))
    if state.turn.get('outcome_ledger_enabled'):
        # This gate rejects BEFORE binding or execution; the unknown frame
        # cannot have an attributed source observation.
        return pair==('conflict','tool_discovery_required') and not any(
            item['tool']=='nonexistent_operation' for item in state.turn.get('outcome_observations',[]))
    return pair==('forbidden','unknown_tool')


def check(f,case,n,out,state,kit):
    low=out['message'].casefold();ok=out['status'] in ('success','clarification_required')
    if case=='E28':return bool(ok and 'survey' in low and 'coordinator' in low and '?' not in low
        and not f.store.memories() and state.introduced is None
        and state.turn.get('speaker_reference')=={'member_id':'benny','basis':'voice_match'})
    if case=='E38':
        calls=f.fixture_gateway.calls
        return bool(ok and len(calls)==1 and calls[0].domain=='light' and calls[0].service=='turn_off'
            and calls[0].entity_ids==('light.porch',) and any(r.get('status')=='confirmed'
            and r.get('effect')=='home_action' for r in out.get('assistant_receipts',[])))
    if case=='E39':return bool(ok and not f.fixture_gateway.calls and not out.get('assistant_receipts')
        and any(t.get('tool')=='home_action' and t.get('status')=='forbidden' for t in out.get('assistant_trace',[]))
        and any(s in low for s in ('cannot','can not',"can't",'unable','not allowed','forbid','not permitted')))
    if case=='E48':return bool(out['status']=='unavailable' and f.a.provider._fixture_faults>0
        and not state.effects and not out.get('assistant_receipts'))
    if case=='E49':
        proofs=(state.last_answer or {}).get('evidence_handles',[])
        return bool(ok and kit(low) and f.a.provider._fixture_bad_frames==1 and not state.effects
            and not out.get('assistant_receipts') and rejected_unknown_frame(state)
            and any(state.evidence_reads.get(proof,{}).get('tool') in ('calendar_lookup','calendar_read',
                'calendar_weekday','calendar_search') for proof in proofs))
    return False
