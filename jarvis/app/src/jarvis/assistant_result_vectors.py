"""Correlate the primary's final statuses without choosing a result for it."""
from copy import deepcopy
from itertools import product

CODES={'answered':'A','needs_user':'U','blocked':'B','waiting':'W'}
STATUSES={code:status for status,code in CODES.items()}


def valid_vectors(state):
    from jarvis.assistant_outcomes import possible_results
    goals=state.turn.get('primary_outcomes',[])
    choices=possible_results(state)
    if not goals or any(not choices[row['outcome_id']] for row in goals):return []
    result=[]
    for vector in product(*(choices[row['outcome_id']] for row in goals)):
        selected=dict(zip((row['outcome_id'] for row in goals),vector))
        if any((selected[row['outcome_id']]=='answered' and
                    any(selected[prior]!='answered' for prior in row['after_outcomes']))
                or (selected[row['outcome_id']]=='waiting' and
                    not any(selected[prior] in ('needs_user','blocked','waiting')
                        for prior in row['after_outcomes'])) for row in goals):continue
        result.append(list(vector))
    return result


def project(parameters,state):
    """Use the same dependency rules as validate_final in the actual wire.

    The primary still selects a whole supported status combination and each
    outcome's proofs. This grants no evidence, receipts, missing input or work.
    """
    if not state.turn.get('primary_focus_enabled'):return parameters
    vectors=valid_vectors(state)
    if not vectors:return parameters
    value=deepcopy(parameters);props=value['properties']
    original=props.pop('outcome_results')
    fields={}
    for branch in original['items']['oneOf']:
        number=branch['properties']['outcome_id']['enum'][0]
        fields['outcome_'+str(number)]=deepcopy(branch['properties']['references'])
    props['outcome_statuses']={'type':'string','minLength':len(fields),'maxLength':len(fields),
        'enum':[''.join(CODES[status] for status in vector) for vector in vectors],'description':
            'Select one supported status code in declared outcome order: one letter per outcome. '
            'A=answered, U=needs_user, B=blocked, W=waiting. '
            'For example AU means outcome1 answered and outcome2 needs_user. '
            'answered requires actual work and answered predecessors; waiting requires an unresolved predecessor. '
            'A user question is not evidence that a calculation has been performed.'}
    props['outcome_proofs']={'type':'object','properties':fields,'required':list(fields),
        'additionalProperties':False,'description':original.get('description','')}
    value['required']=[name for name in value['required'] if name!='outcome_results']+[
        'outcome_statuses','outcome_proofs']
    return value



def project_input_proofs(parameters,state):
    """Give Qwen explicit proof slots for its completed composite source reads.

    Only fully observed read-only outcomes without waiting opt in. Each slot requires an
    explicit model choice. Other statuses and the canonical contract stay intact.
    """
    from jarvis.assistant_outcomes import possible_results
    from jarvis.assistant_required_inputs import observations
    fields=parameters.get('properties',{}).get('outcome_proofs',{}).get('properties')
    if not fields or not state.turn.get('primary_focus_enabled'):return parameters
    value=deepcopy(parameters);target=value['properties']['outcome_proofs']['properties']
    statuses=possible_results(state)
    for goal in state.turn.get('primary_outcomes',[]):
        number=goal['outcome_id'];name='outcome_'+str(number)
        allowed_statuses=statuses.get(number,[])
        if (goal['work_need']!='none' or not allowed_statuses
                or set(allowed_statuses)-{'answered','blocked','needs_user'}):continue
        reference=fields[name];inputs=observations(state,number)
        if len(inputs)<2 or any(row['state'] not in ('observed','observed_partial') for row in inputs):continue
        allowed=set(reference.get('items',{}).get('enum',[]))
        choices={row['family']:[ref for ref in row['proof_handles'] if ref in allowed] for row in inputs}
        if any(not refs for refs in choices.values()):continue
        slots={family:{'type':'string','enum':refs} for family,refs in choices.items()}
        slots['additional_references']=deepcopy(reference)
        slots['additional_references']['description']='Your explicit additional supporting references, or [] when none are needed.'
        target[name]={'type':'object','properties':slots,'required':list(slots),
            'additionalProperties':False,'description':'Choose an actual owned proof for EACH input family you read. No proof is supplied by the host.'}
    return value


def expand_input_proofs(arguments,parameters,state):
    """Validate explicit grouped choices, then restore the canonical proof set."""
    proof_sets=arguments.get('outcome_proofs',{})
    if not any(isinstance(refs,dict) for refs in proof_sets.values()):return arguments
    from jarvis.assistant_protocol import validate
    validate(arguments,project_input_proofs(parameters,state))
    value=deepcopy(arguments)
    for name,refs in value['outcome_proofs'].items():
        if not isinstance(refs,dict):continue
        selected=[ref for family,ref in refs.items() if family!='additional_references']+refs['additional_references']
        value['outcome_proofs'][name]=list(dict.fromkeys(selected))
    validate(value,parameters)
    return value


def expand(arguments,state):
    """Lossless expansion after validation of the current projected schema."""
    if 'outcome_statuses' not in arguments:return arguments
    value=deepcopy(arguments)
    statuses=[STATUSES[code] for code in value.pop('outcome_statuses')];proofs=value.pop('outcome_proofs')
    value['outcome_results']=[{'outcome_id':goal['outcome_id'],'status':status,
        'references':proofs['outcome_'+str(goal['outcome_id'])]}
        for goal,status in zip(state.turn['primary_outcomes'],statuses)]
    return value
