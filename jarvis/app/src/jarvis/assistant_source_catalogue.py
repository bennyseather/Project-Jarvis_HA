"""ROOT catalogue for exact calendar queries and retained read-proof support.

Read descriptors are caller-owned provenance, not permission. Selection-only
reads never acquire an invented date window or household-absence coverage.
All original packets remain outside this view for the existing final review.
"""
from copy import deepcopy
import re

from jarvis.assistant_source_facts import digest
from jarvis.assistant_source_calendar import catalogue as calendar_catalogue,selected_values,selection_schema

SELECTED_READERS=frozenset(('calendar_read','preparation_read'))


def stable_read_revision(value):
    # Match the existing Session evidence identity: observed_at is our read
    # observation metadata, distinct from sensor last_updated/measurement time.
    if isinstance(value,dict):return {key:stable_read_revision(item) for key,item in value.items() if key!='observed_at'}
    if isinstance(value,list):return [stable_read_revision(item) for item in value]
    return value


def catalogue(packets):
    original={};calendar=[];support=[];selection_only=set()
    for supplied in packets:
        reference=supplied['source_reference']
        if reference in original:raise ValueError('Distinct source proof references required')
        original[reference]=supplied
        descriptor=supplied.get('read_descriptor') or {}
        reader=descriptor.get('tool')
        data=supplied['packet'].get('data')
        if isinstance(data,dict) and isinstance(data.get('events'),list):
            row=deepcopy(supplied)
            if not isinstance(data.get('query_scope'),dict):
                if reader not in SELECTED_READERS:
                    raise ValueError('Only an actual selected-occurrence reader may omit its dated query scope')
                selection_only.add(reference)
                row['packet']['data']['query_scope']={'read_extent':'selected_occurrences_only','absence_claim_supported':False}
            calendar.append(row)
        else:
            if not isinstance(reader,str) or not reader or not isinstance(data,(dict,list)):
                raise ValueError('Typed supporting read descriptor and literal data required')
            support.append(supplied)
    if not calendar:raise ValueError('At least one actual calendar proof required')
    result=calendar_catalogue(calendar)
    for row in result['facts']:
        reference=row['source_reference'];supplied=original[reference]
        descriptor=deepcopy(supplied.get('read_descriptor') or {})
        if reference in selection_only and row['kind']=='calendar_read_scope':
            row['scope']={'read_extent':'selected_occurrences_only'}
            row['values']={'query_scope':None,'actual_read_tool':descriptor['tool'],
                'coverage':deepcopy(supplied['packet']['coverage']),
                'more_pages_available':bool(supplied['packet']['data'].get('cursor')),
                'absence_claim_supported':False}
            row['source_field_paths']=['selected.read_descriptor.tool','coverage','data.events']
            row['source_roles']={'extent':'Only these exact selected occurrences were reread. No dated-window search, '
                'complete household coverage or negative appointment search is established.'}
        if reference in selection_only and row['kind']=='usual_routine_and_query_boundary':
            row['scope']={'read_extent':'selected_occurrences_only'}
        event_paths={match.group(1) for path in row['source_field_paths']
            if (match:=re.match(r'^data\.events\[([0-9]+)\]',path))}
        if event_paths:
            if len(event_paths)!=1:raise ValueError('A fact cannot span calendar records')
            index=int(next(iter(event_paths)));event=supplied['packet']['data']['events'][index]
            for name in ('start_weekday','timezone'):
                if name in event:
                    row['scope'][name]=deepcopy(event[name])
                    path='data.events['+str(index)+'].'+name
                    if path not in row['source_field_paths']:row['source_field_paths'].append(path)
        row.setdefault('source_binding',{})['actual_read_descriptor']=descriptor
        row['source_binding']['source_field_paths']=deepcopy(row['source_field_paths'])
        row['fact_id']='F'+digest({key:value for key,value in row.items() if key!='fact_id'})[:16]
    for supplied in support:
        row={'source_reference':supplied['source_reference'],'kind':'supporting_read_record',
            'scope':{'actual_read_tool':supplied['read_descriptor']['tool']},
            'values':{'data':deepcopy(supplied['packet']['data']),
                'coverage':deepcopy(supplied['packet'].get('coverage',{})),
                'source_revisions':[{key:deepcopy(source[key]) for key in ('source_id','revision') if key in source}
                    for source in supplied['packet'].get('sources',[])]},
            'source_field_paths':['data','coverage','sources.source_id','sources.revision'],
            'source_roles':{'extent':'Literal supporting READ data from the primary-selected proof. '
                'This is not an appointment, permission or proof of a newly completed action. '
                'Keep its own units, scope, qualifications and provenance; original final review remains authoritative.'},
            'source_binding':{'actual_read_descriptor':deepcopy(supplied['read_descriptor']),
                'original_packet_revision':digest(stable_read_revision(supplied['packet']))}}
        row={'fact_id':'F'+digest(row)[:16],**row}
        result['facts'].append(row)
    if len(result['facts'])>96:raise ValueError('Bounded source catalogue exceeded; never truncate')
    result['catalogue_revision']=digest(result['facts'])
    return result
