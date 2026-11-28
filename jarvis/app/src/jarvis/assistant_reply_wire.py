"""Lossless joint mode/status wire without duplicating full reply schemas.

The sampler chooses one supported pair. Existing Runtime and final validation
receive the original fields. No source, status, permission or proof is defaulted.
"""
from copy import deepcopy



def project_joint(parameters,state):
    props=parameters.get('properties',{})
    modes=props.get('response_type',{}).get('enum')
    vectors=props.get('outcome_statuses',{}).get('enum')
    if not isinstance(modes,list) or not isinstance(vectors,list):return parameters
    clarifying={mode for mode in modes if mode=='ask_user' or
        mode in ('shorten','translate','simplify') and bool((state.last_answer or {}).get('clarification'))}
    if not any('U' in vector for vector in vectors) or set(modes)<=clarifying:return parameters
    choices=[mode+':'+vector for vector in vectors for mode in modes if 'U' not in vector or mode in clarifying]
    if not choices:raise ValueError('No supported joint reply/status choice exists')
    value=deepcopy(parameters);fields=value['properties'];statuses=fields.pop('outcome_statuses')
    fields['response_type']={'type':'string','enum':choices,'description':
        'Choose ONE exact reply-mode:outcome-statuses pair. A needs_user (U) slot requires a clarification mode. '
        'An unavailable source is blocked (B), not user input. '+
        props['response_type'].get('description','')+' '+statuses.get('description','')}
    value['required']=[key for key in value['required'] if key!='outcome_statuses']
    return value


def from_wire(arguments):
    mode=arguments.get('response_type')
    if not isinstance(mode,str) or ':' not in mode:return arguments
    if 'outcome_statuses' in arguments:raise ValueError('Do not mix joint and canonical reply fields')
    parts=mode.split(':')
    if (len(parts)!=2 or parts[0] not in ('answer','ask_user','shorten','translate','simplify','list','table')
            or not 1<=len(parts[1])<=6 or set(parts[1])-set('AUBW')):
        raise ValueError('Malformed finite joint reply/status transport')
    return {**deepcopy(arguments),'response_type':parts[0],'outcome_statuses':parts[1]}


def to_wire(arguments,parameters):
    """Test/support encoder for an already explicit canonical pair; no default."""
    if 'outcome_statuses' in parameters.get('properties',{}):return deepcopy(arguments)
    pair=arguments['response_type']+':'+arguments['outcome_statuses']
    if pair not in parameters['properties']['response_type'].get('enum',[]):
        raise ValueError('That canonical pair was not offered by the current wire')
    value=deepcopy(arguments);value.pop('outcome_statuses');value['response_type']=pair
    return value
