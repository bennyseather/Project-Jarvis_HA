"""ROOT-only closed calendar fact bundles; no question parsing or model call.

This limited component projection is not a general source/completeness proof.
The original source handles and full-source final validator stay authoritative.
"""
from copy import deepcopy
import hashlib,json

def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()

def catalogue(packets):
    rows=[]
    def add(reference,kind,scope,values,paths,roles):
        row={'source_reference':reference,'kind':kind,'scope':deepcopy(scope),
            'values':deepcopy(values),'source_field_paths':list(paths),'source_roles':deepcopy(roles)}
        row={'fact_id':'F'+digest(row)[:16],**row}
        if not any(old['fact_id']==row['fact_id'] for old in rows):rows.append(row)
    for selected in packets:
        reference=selected['source_reference'];packet=selected['packet'];data=packet.get('data')
        if not isinstance(reference,str) or not reference or not isinstance(data,dict) or not isinstance(data.get('events'),list):
            raise ValueError('This experimental component supports selected calendar content only')
        scope={'query_scope':deepcopy(data['query_scope'])}
        add(reference,'calendar_read_scope',scope,{'query_scope':data['query_scope'],
            'coverage':packet['coverage'],'more_pages_available':bool(data.get('cursor'))},
            ['data.query_scope','coverage','data.cursor'],
            {'extent':'Only these connected sources and this interval were read; a cursor means incomplete contents.'})
        for index,event in enumerate(data['events']):
            if not isinstance(event,dict):raise ValueError('Invalid event record')
            path='data.events['+str(index)+']'
            profile_key=('usual_activity' if event.get('usual_activity') else
                'usual_activity_reference' if event.get('usual_activity_reference') else '')
            profile=event[profile_key] if profile_key else {}
            if not isinstance(profile,dict):raise ValueError('Activity profile must be an actual supplied record')
            scope={key:deepcopy(event[key]) for key in ('members','title','local_start_date') if key in event}
            if profile.get('activity'):scope['usual_activity_name']=deepcopy(profile['activity'])
            add(reference,'recorded_appointment_time',scope,
                {key:event[key] for key in ('start','end','all_day')},
                [path+'.'+key for key in ('start','end','all_day')],
                {'time':'Dated appointment clocks; they do not establish attendance or arrival home.'})
            # These two roles are inseparable. A place name alone is never a
            # fact bundle, and a profile place cannot become an occurrence.
            add(reference,'venue_with_calendar_and_usual_roles',scope,
                {'calendar_location':event['location'],
                 **({'usual_activity_venue':profile['usual_venue']} if 'usual_venue' in profile else {})},
                [path+'.location']+([path+'.'+profile_key+'.usual_venue'] if 'usual_venue' in profile else []),
                {'calendar_location':'The actual recorded location; blank means not supplied in this calendar.',
                 'usual_activity_venue':'Saved USUAL venue only; never a scheduled/confirmed occurrence location.'})
            if profile or event.get('notes') or event.get('reported_preparation'):
                # Clothing alternatives, prohibitions and UNTIL conditions
                # remain together with compatible usual kit, never free leaves.
                add(reference,'dated_preparation_bundle',scope,
                    {**{'usual_'+key:profile[key] for key in ('equipment','equipment_labels','preparation') if key in profile},
                     **{'organiser_notes':event['notes']},
                     **{key:event[key] for key in ('organiser_translation','qualifications','reported_preparation') if key in event}},
                    [path+'.'+profile_key+'.'+key for key in ('equipment','equipment_labels','preparation') if key in profile]+
                    [path+'.notes']+[path+'.'+key for key in ('organiser_translation','qualifications','reported_preparation') if key in event],
                    {'usual':'Saved equipment/preparation defaults, not a report that items are packed.',
                     'organiser_notes':'Current notes for THIS dated activity. Preserve alternatives, prohibitions and timing conditions. '
                        'Incompatible organiser clothing alternatives replace usual clothing defaults.',
                     'blank_notes':'No additional notes recorded; not proof that no other preparation is needed.',
                     'organiser_translation':'Existing checked same-model explanation only; original notes remain authoritative.',
                     'reported_preparation':'Only actual dated reports establish readiness.'})
        if data.get('approved_personal_details') or data.get('confirmed_routine_overrides') or data.get('school_query_days'):
            add(reference,'usual_routine_and_query_boundary',{'query_scope':data.get('query_scope',{})},
                {key:data.get(key) for key in ('approved_personal_details','confirmed_routine_overrides',
                    'school_context_scope','school_query_days') if key in data},
                ['data.'+key for key in ('approved_personal_details','confirmed_routine_overrides',
                    'school_context_scope','school_query_days') if key in data],
                {'routine':'Usual timetable only; an absent weekday/finish is unknown, not confirmed no-school/attendance.',
                 'exception':'Only an actual dated no-school exception establishes that exception.',
                 'metadata':'Query-day metadata describes scope; it is not independent measurement/attendance proof.'})
    if not rows or len(rows)>96:raise ValueError('Experimental closed bundle catalogue outside its bound; do not truncate')
    return {'catalogue_revision':digest(rows),'facts':rows}

def selected_values(catalogue,selected_ids):
    rows=catalogue.get('facts',[])
    if catalogue.get('catalogue_revision')!=digest(rows):raise ValueError('Catalogue changed after construction')
    by_id={row['fact_id']:row for row in rows}
    if len(by_id)!=len(rows) or any(row['fact_id']!='F'+digest({key:value for key,value in row.items()
            if key!='fact_id'})[:16] for row in rows):raise ValueError('Fact identity/value binding changed')
    if (not isinstance(selected_ids,list) or len(selected_ids)>32
            or any(not isinstance(value,str) for value in selected_ids)
            or len(set(selected_ids))!=len(selected_ids) or any(value not in by_id for value in selected_ids)):
        raise ValueError('Only distinct closed actual fact IDs are selectable')
    # No IDs, handles or paths enter the prose writer. They remain in the
    # separate native/source bindings and original source validator.
    return [{key:deepcopy(by_id[value][key]) for key in ('kind','scope','values','source_roles')}
        for value in selected_ids]

def selection_schema(catalogue):
    return {'type':'object','properties':{'selected_fact_ids':{'type':'array','minItems':0,'maxItems':32,
        'items':{'type':'string','enum':[row['fact_id'] for row in catalogue['facts']]}}},
        'required':['selected_fact_ids'],'additionalProperties':False}
