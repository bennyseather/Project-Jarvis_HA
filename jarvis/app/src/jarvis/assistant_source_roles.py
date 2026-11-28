"""Display the factual fields chosen by Qwen in its one source-selection call.

Qwen chooses the endpoint, exact source IDs and saved-venue display together.
This module applies that explicit field selection and preserves original bindings. It never reads a question,
chooses a person/date/tool, adds facts, or grants proof/permission authority.
"""
from copy import deepcopy
import json

from jarvis.assistant_source_facts import digest, selection_schema

ENDPOINTS = ('preparation', 'venue', 'after_school_schedule', 'schedule', 'other')


def joint_selection_schema(source_catalogue):
    schema = deepcopy(selection_schema(source_catalogue))
    schema['properties']['question_endpoint'] = {'type':'string', 'enum':list(ENDPOINTS)}
    schema['required'].append('question_endpoint')
    schema['properties']['saved_venue_names']={'type':'string',
        'enum':['omit','qualify_as_usual']}
    schema['required'].append('saved_venue_names')
    schema['properties']={key:schema['properties'][key] for key in
        ('question_endpoint','saved_venue_names','selected_fact_ids')}
    # These are the existing Qwen selector policy's supported pairs. The host
    # never classifies the user's request or inserts an omitted model choice.
    preparation=deepcopy(schema)
    preparation['properties']['question_endpoint']['enum']=['preparation']
    preparation['properties']['saved_venue_names']['enum']=['omit']
    other=deepcopy(schema)
    other['properties']['question_endpoint']['enum']=[name for name in ENDPOINTS if name!='preparation']
    return {'oneOf':[preparation,other]}


def selector_view(source_catalogue):
    return {'catalogue_revision':source_catalogue['catalogue_revision'],
        'facts':[{key:deepcopy(row[key]) for key in ('fact_id','kind','scope','values','source_roles')}
            for row in source_catalogue['facts']]}


def project_selected(selected, question_endpoint, *, saved_venue_names='qualify_as_usual'):
    if saved_venue_names not in ('omit','qualify_as_usual'):
        raise ValueError('Only the Qwen-selected saved-venue field use is valid')
    if question_endpoint not in ENDPOINTS:
        raise ValueError('Only the model-selected closed endpoint is valid')
    if not isinstance(selected,list) or not 1 <= len(selected) <= 32:
        raise ValueError('Bounded original selected facts are required')
    if len(json.dumps(selected,ensure_ascii=False).encode()) > 64000:
        raise ValueError('Selected original facts exceed the original bound')
    facts=[]; boundaries=[]
    for original in selected:
        fact={key:deepcopy(original[key]) for key in ('kind','scope','values','source_roles')}
        if fact['kind']=='venue_with_calendar_and_usual_roles':
            values=fact['values'];scope=fact['scope'];roles=fact['source_roles']
            if set(values)-{'calendar_location','usual_activity_venue'}:
                raise ValueError('Never silently drop an unrecognised venue source field')
            if not isinstance(values.get('calendar_location'),str):
                raise ValueError('The calendar location must remain its literal string, including blank')
            calendar_record={'kind':'dated_calendar_venue_record','scope':deepcopy(scope),
                'values':{'calendar_location':values['calendar_location']},
                'source_roles':{'calendar_location':roles['calendar_location']}}
            paired={'calendar_record':calendar_record}
            if 'usual_activity_venue' in values:
                if not isinstance(values['usual_activity_venue'],str):
                    raise ValueError('A supplied usual venue must remain its literal string')
            if 'usual_activity_venue' in values and saved_venue_names=='qualify_as_usual':
                profile_scope={key:deepcopy(scope[key]) for key in
                    ('members','usual_activity_name','profile_id','profile_revision',
                     'supplied_usual_profile_reference','calendar_source_name') if key in scope}
                if 'title' in scope:profile_scope['calendar_activity_title_reference']=deepcopy(scope['title'])
                paired['saved_profile_background']={
                    'kind':'saved_usual_activity_venue_profile','scope':profile_scope,
                    'values':{'usual_activity_venue':values['usual_activity_venue']},
                    'source_roles':{'usual_activity_venue':roles['usual_activity_venue'],
                        'extent':'Saved usual background only. Its occurrence location is a separate calendar field.'}}
            fact={'kind':'calendar_venue_with_separate_usual_profile_background',
                'scope':deepcopy(scope),'values':paired,
                'source_roles':{'pairing':'Literal fields from this selected source; no venue-use or omission decision was made. '
                    'A blank calendar location stays blank; a saved usual venue is not a confirmed occurrence venue.'}}
        elif fact['kind']=='usual_routine_and_query_boundary':
            for day in fact['values'].get('school_query_days',[]):
                status=day.get('boundary_status');finish=day.get('usual_finish')
                if status not in ('recorded_usual_finish','no_recorded_usual_finish','recorded_no_school_exception'):
                    raise ValueError('Keep the literal school-query boundary status')
                if status=='recorded_usual_finish' and not isinstance(finish,str):
                    raise ValueError('A recorded finish must retain its clock')
                if status=='no_recorded_usual_finish' and finish is not None:
                    raise ValueError('A missing-finish status cannot supply a clock')
                boundaries.append({'query_scope':deepcopy(fact['scope']),
                    'literal_query_day':deepcopy(day),'chosen_application':status})
        if (saved_venue_names=='omit' and fact['kind']=='supporting_read_record'
                and fact['scope'].get('actual_read_tool')=='household_read'):
            def fields(value):
                if isinstance(value,dict):return {key:fields(item) for key,item in value.items()
                    if key not in ('usual_venue','usual_activity_venue')}
                if isinstance(value,list):return [fields(item) for item in value]
                return deepcopy(value)
            fact['values']['data']=fields(fact['values']['data'])
        if fact['kind'] == 'recorded_appointment_time':
            from jarvis.assistant_primary_writing import local_appointment_start
            start = local_appointment_start(fact['values'])
            if start is not None:
                day, clock = start
                fact['local_start'] = {'date': day.isoformat(), 'clock': clock}
        if fact['kind'] == 'dated_preparation_bundle':
            from jarvis.assistant_qualifications import organiser_preparation_restrictions
            conditions = organiser_preparation_restrictions(fact['values'].get('organiser_notes'))
            if conditions:
                fact['recognised_organiser_conditions'] = list(conditions)
        facts.append(fact)
    return {'selected_source_fact_bundles':facts,
        'question_endpoint':question_endpoint,'saved_venue_names':saved_venue_names,
        'boundary_decisions':boundaries,
        'selected_source_revision':digest(selected),
        'source_role_projection_authority':'Literal source-role separation only; endpoint, selected IDs and saved-venue display came from Qwen. '
            'No new fact, permission, read, action or occurrence confirmation.'}

def weekly_preparation_records(catalogue, selected_ids, projection):
    """Group the selected factual fields by their original calendar array entry."""
    from datetime import date
    records = {}
    supporting = []
    originals = {fact['fact_id']: fact for fact in catalogue['facts']}
    for fact_id, fact in zip(selected_ids, projection['selected_source_fact_bundles'], strict=True):
        source = originals[fact_id]
        kind = source['kind']
        if kind not in ('venue_with_calendar_and_usual_roles', 'dated_preparation_bundle', 'recorded_appointment_time'):
            supporting.append(fact)
            continue
        scope = fact['scope']
        try:
            day = date.fromisoformat(scope.get('local_start_date'))
        except (ValueError, TypeError):
            return None
        if not scope.get('title'):
            return None
        entry = source['source_field_paths'][0].partition('].')[0]
        key = source['source_reference'], entry
        record = records.setdefault(key, {'date': day.isoformat(), 'calendar_title': scope['title']})
        additional_scope = {name: value for name, value in scope.items() if name not in ('title', 'local_start_date')}
        if additional_scope:
            record.setdefault('scope', {}).update(additional_scope)
        if kind == 'venue_with_calendar_and_usual_roles':
            if projection['saved_venue_names'] != 'omit':
                return None
            record['calendar_location'] = fact['values']['calendar_record']['values']['calendar_location']
        elif kind == 'dated_preparation_bundle':
            record['preparation'] = fact['values']
            if fact.get('recognised_organiser_conditions'):
                record['organiser_conditions'] = fact['recognised_organiser_conditions']
        else:
            record['recorded_time'] = fact['values']
    if not 2 <= len({record['date'] for record in records.values()}) <= 7:
        return None
    return sorted(records.values(), key=lambda record: (record['date'], record.get('recorded_time', {}).get('start') or '')), supporting
