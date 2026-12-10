"""Bounded exact observation bodies in turn RAM; page reads confer no freshness."""
from copy import deepcopy
import json
from datetime import datetime
from zoneinfo import ZoneInfo

from jarvis.assistant_protocol import ToolError,digest,redact_data

CALENDARS={'calendar_lookup','calendar_read','calendar_search','calendar_weekday',
    'calendar_date','calendar_period','calendar_upcoming','calendar_window','calendar_continue'}


def content_kind(tool):
    if tool in CALENDARS:return 'calendar_appointments'
    if tool=='docs_read':return 'project_document'
    if tool=='docs_search':return 'documentation_index'
    if tool in ('plan_between_events','update_meal_plan','event_journey','plan_calculate'):return 'calculation'
    return tool


def starts_on_local_day(row, day):
    try:
        when=datetime.fromisoformat(row['start'])
        return when.tzinfo is not None and when.astimezone(ZoneInfo('Europe/Oslo')).date().isoformat()==day
    except (KeyError, ValueError, TypeError):
        return False


class ObservationLedger:
    def __init__(self,state):
        self.context_scope=digest([state.binding,state.context_revision,state.generation])
        self.scope=digest([state.binding,state.context_revision,state.generation,state.turn['id']])
        self.entries={};self.by_identity={};self.duplicate_reads=0;self.live_read_progress={}

    def active(self,state):
        return self.scope==digest([state.binding,state.context_revision,state.generation,state.turn['id']])

    def frozen_page(self,entry,state):
        if not entry.get('page_handle') or entry['page_handle'] not in state.handles:
            # Include the full-body hash in the page value. Session.handle's
            # observed_at normalization cannot overwrite another observation.
            value={**deepcopy(entry['body']),'observation_id':entry['id'],
                'observation_body_sha256':entry['body_hash'],'observation_scope':self.context_scope,
                'observation_source_kind':entry['source_kind']}
            entry['page_handle']=state.handle('page',value)
        return entry['page_handle']

    def locate(self,name,arguments,value,state):
        body=deepcopy(value)
        if body.get('observation_scope') not in (None,self.context_scope):
            raise ToolError('stale_observation_scope','This frozen observation belongs to a different actor/access/context generation.',status='forbidden')
        known=body.get('observation_id')
        if known in self.entries:
            entry=self.entries[known]
            for field in ('observation_id','observation_body_sha256','observation_scope','observation_source_kind'):
                body.pop(field,None)
            if digest(body)==entry['body_hash']:return entry
        for field in ('observation_id','observation_body_sha256','observation_scope','observation_source_kind'):
            body.pop(field,None)
        body=redact_data(body)
        proof=body.get('evidence_handle')
        descriptor=state.evidence_reads.get(proof,{})
        origin=descriptor.get('tool',name)
        selected=descriptor.get('arguments',arguments)
        identity=digest([self.scope,origin,selected,body])
        if identity in self.by_identity:return self.entries[self.by_identity[identity]]
        if len(self.entries)>=24:raise ToolError('observation_capacity','This bounded turn has reached its exact observation limit.',status='unavailable')
        identifier='observation_'+identity[:24]
        entry={'id':identifier,'body':body,'body_hash':digest(body),'source_tool':origin,
            'descriptor':deepcopy(descriptor),'source_kind':content_kind(origin)}
        self.entries[identifier]=entry;self.by_identity[identity]=identifier
        return entry

    @staticmethod
    def visible(identifier,messages):
        for message in messages:
            if message.get('role')!='tool':continue
            try:value=json.loads(message.get('content',''))
            except (ValueError,TypeError):continue
            if (isinstance(value,dict) and value.get('observation_id')==identifier
                    and not value.get('context_archive') and not value.get('unchanged_observation')):return True
        return False

    def repeated_live_content(self,name,arguments,entry,messages):
        # Compare only progress. Exact proof, archived body, receipt and
        # observation identity keep all timestamps and are never rewritten.
        view=deepcopy(entry['body'])
        view.pop('evidence_handle',None)
        for source in view.get('sources',[]):
            if isinstance(source,dict):source.pop('observed_at',None)
        data=view.get('data')
        if isinstance(data,dict):
            if name=='calendar_health':data.pop('observed_at',None)
            health=data.get('source_health')
            if isinstance(health,dict):health.pop('observed_at',None)
        identity=digest([self.scope,name,arguments,view])
        previous=self.live_read_progress.get(identity)
        self.live_read_progress[identity]=entry['id']
        return bool(previous and self.visible(previous,messages))

    def render(self,name,arguments,value,state,messages):
        if not isinstance(value,dict) or value.get('error'):return value
        entry=self.locate(name,arguments,value,state)
        immutable=name=='assistant_context' and arguments.get('operation')=='read_page'
        if immutable and self.visible(entry['id'],messages):
            self.duplicate_reads+=1
            if self.duplicate_reads>=3:
                raise ToolError('no_source_progress','The same unchanged page was read repeatedly without new information. The bounded check stopped; no unfinished outcome is complete.',status='unavailable')
            return {'status':value.get('status','ok'),'unchanged_observation':True,
                'observation_id':entry['id'],'observation_source_kind':entry['source_kind'],
                'evidence_handle':entry['body'].get('evidence_handle'),
                'notice':'This exact source body is already visible above. No new source was read and no source freshness was established. Continue a different unfinished outcome or use the existing proof.',
                'exact_body':{'tool':'assistant_context','arguments':{
                    'operation':'read_page','page_handle':self.frozen_page(entry,state)}}}
        self.duplicate_reads=0
        view={**deepcopy(entry['body']),'observation_id':entry['id'],
            'observation_source_kind':entry['source_kind'],'observation_scope':self.context_scope}
        if (state.turn.get('primary_focus_enabled') and name in CALENDARS|{'calendar_health','home_discover','home_read'}
                and value.get('status') in ('ok','ok_empty')
                and self.repeated_live_content(name,arguments,entry,messages)):
            view['read_progress']='The fresh read returned the same content in this scope. It did not supply a different missing source. Use this checked evidence and select any other needed work, or finish with the actual limitation.'
        return view

    def archive(self,value,state):
        entry=self.entries.get(value.get('observation_id'))
        if entry is None:return None
        page=self.frozen_page(entry,state)
        return {'status':'partial','context_archive':True,'observation_id':entry['id'],
            'observation_source_kind':entry['source_kind'],'original_status':entry['body'].get('status'),
            'evidence_handle':entry['body'].get('evidence_handle'),'sources':deepcopy(entry['body'].get('sources',[])),
            'read_archived_result':{'tool':'assistant_context','arguments':{'operation':'read_page','page_handle':page}},
            'coverage':{'notice':'The exact original body is frozen in this session. Reaccess restores its contents, not source freshness.'}}


def ledger(state):
    current=state.turn.get('_observation_ledger')
    if not isinstance(current,ObservationLedger) or not current.active(state):
        current=ObservationLedger(state);state.turn['_observation_ledger']=current
    return current


def visible_archive_pages(state,messages):
    """Identify restore choices whose exact bodies are already in this prompt."""
    current=state.turn.get('_observation_ledger')
    if not isinstance(current,ObservationLedger) or not current.active(state):
        return set()
    return {entry['page_handle'] for entry in current.entries.values()
        if entry.get('page_handle') and current.visible(entry['id'],messages)}


def render_tool_observation(name,arguments,value,state,messages):
    """Attach current read choices to the view after immutable-body handling.

    These pointers are not archived as source contents, source proofs or fresh
    observations. In particular, exact page identity and duplicate limits do
    not change as other outcomes make progress.
    """
    if name=='calendar_revise_scope':return value
    view=ledger(state).render(name,arguments,value,state,messages)
    if not state.turn.get('primary_focus_enabled'):return view
    from jarvis.assistant_outcomes import progress
    view=deepcopy(view)
    view['available_next_document_reads']=[choice for row in progress(state)
        for choice in row.get('available_next_document_reads',[])]
    from jarvis.assistant_required_inputs import pending_reads
    view['pending_required_inputs']=pending_reads(state)
    if name=='calendar_lookup':
        data = value.get('data') or {}
        scope = data.get('query_scope') or {}
        coverage = value.get('coverage') or {}
        handle = value.get('evidence_handle')
        readiness=state.turn.get('readiness_preview')
        if readiness:
            from jarvis import assistant_queries
            ref=arguments.get('query_reference')
            reg=state.turn.get('primary_queries',{}).get(ref) or {}
            for key in ('selected_handle','title','evidence'):
                readiness.pop(key,None)
            actual=assistant_queries.complete_calendar_scope(state.get(handle,'evidence')) if handle else None
            if (arguments.get('view')=='full_details' and assistant_queries.owners(state,ref)==[1]
                    and reg.get('selector')==readiness['query'] and actual==readiness['scope']):
                matches=[row for row in data['events'] if readiness['appointment'] in row['title'].casefold()
                         and readiness['member'] in row.get('members',[]) and starts_on_local_day(row,readiness['day'])]
                if len(matches)==1 and not matches[0].get('equivalent_event_handles'):
                    readiness.update(selected_handle=matches[0]['event_handle'],title=matches[0]['title'],evidence=handle)
        prep=state.turn.get('preparation')
        if prep:
            from jarvis import assistant_queries
            ref=arguments.get('query_reference')
            registration=state.turn.get('primary_queries',{}).get(ref)
            state.turn.pop('prep_handle',None)
            if (handle and arguments.get('view')=='full_details' and assistant_queries.owners(state,ref)==[1]
                    and registration['selector']==prep['query']
                    and assistant_queries.complete_calendar_scope(state.get(handle,'evidence'))==prep['scope']):
                state.turn['prep_handle']=handle
        if arguments.get('view') == 'full_details' and state.turn.get('selected_agenda_detail') and handle:
            state.turn['agenda_detail_handle'] = handle
        if arguments.get('view') == 'full_details' and state.turn.get('fresh_appointment_request') and handle:
            from jarvis.assistant_single_day import bind_fresh_appointment
            bind_fresh_appointment(state, state.get(handle, 'evidence'), handle)
        if (arguments.get('view') == 'titles_and_times' and handle
                and ((value.get('status') == 'ok' and data.get('events')) or
                     (value.get('status') == 'ok_empty' and coverage.get('assigned_only') and data.get('events') == []))
                and not value.get('error') and not data.get('cursor')
                and not any(coverage.get(key) for key in ('truncated', 'failures', 'refresh_limited'))
                and scope.get('start') and scope.get('last_included_date') == scope['start'][:10]):
            state.turn['agenda_evidence_handle'] = handle
        from jarvis.assistant_governed_operations import calendar_edit_targets
        targets=calendar_edit_targets(state)
        if targets:view['calendar_edit_targets']=targets
        if state.turn.get('appointment_readiness_selected') and not value.get('error'):
            from jarvis.assistant_governed_operations import compatible_bindings,dated_target_handles
            from jarvis.assistant_outcomes import work_bindings
            tool='preparation_report_preview'
            bindings=work_bindings(state,'governed_operation',read_only=False)
            eligible=compatible_bindings(tool,bindings,state)
            if len(eligible)==1:
                owners=eligible[0]
                view['available_readiness_preview']={'tool':tool,'outcome_ids':owners,
                    'event_handle_choices':sorted(dated_target_handles(state,owners[0])),
                    'instruction':'Use one offered current occurrence and quote the user’s current report exactly '
                    'as source_quote. Show the result for review before any confirmation.'}
    if name=='assistant_context' and arguments.get('operation')=='read_page':
        view['archive_access_scope']='This restores an already observed result only. It does not advance document pagination or refresh its source. Available next-document reads are separate explicit calls; load their schema if needed.'
    return view


def calendar_preview(value,state):
    """Show dated preparation fields; all original fields remain readable."""
    data=value.get('data')
    if value.get('error') or not isinstance(data,dict) or not isinstance(data.get('events'),list):return value
    view=deepcopy(value);rows=[]
    keep=('event_handle','source_id','source','title','start','end','all_day','members','category',
        'start_weekday','start_human_date','local_start_date','timezone','location','reported_preparation')
    defaults=('id','person','activity','title','equipment','equipment_labels','preparation','basis')
    if state.turn.get('primary_focus_enabled'):defaults+=('usual_venue',)
    for event in data['events']:
        if not isinstance(event,dict) or not event.get('event_handle'):
            rows.append(deepcopy(event));continue
        row={key:deepcopy(event[key]) for key in keep if key in event}
        row['saved_activity_defaults']={key:{field:deepcopy(profile[field]) for field in defaults if field in profile}
            for key in ('usual_activity','usual_activity_reference') if isinstance(profile:=event.get(key),dict)}
        translation=event.get('organiser_translation') or {}
        checked=translation.get('status')=='checked' and isinstance(translation.get('text'),str) and translation['text']
        row['current_organiser_instructions']={'text':translation['text'] if checked else event.get('notes',''),
            'basis':'checked English translation; original in calendar details' if checked else 'original source notes'}
        if (state.turn.get('primary_focus_enabled') and not row['saved_activity_defaults']
                and not row['current_organiser_instructions']['text']):
            row['preparation_record']='No matched saved activity profile or organiser instructions in this read. Requirements are unknown; the activity title alone is not a kit list.'
        rows.append(row)
    book=ledger(state)
    page=book.frozen_page(book.locate('calendar_lookup',{},value,state),state)
    if state.turn.get('primary_focus_enabled') and isinstance(scope:=view['data'].get('query_scope'),dict):
        # Keep the exact exclusive timestamp for the query, with only the
        # included weekdays labelled in the model-facing preview.
        scope.pop('end_exclusive_weekday',None)
    view['data']['events']=rows
    view['data']['content_kind']='calendar_appointments'
    view['data']['preview_scope']='Exact dated preparation preview. Blank location means unconfirmed here, not undecided in reality. Current organiser requirements override conflicting usual defaults. Required equipment is not reported packed.'
    if (state.turn.get('primary_focus_enabled') and data.get('query_scope')
            and all(isinstance(event,dict) and event.get('event_handle') for event in rows)
            and len(json.dumps(rows,ensure_ascii=False).encode())>2048):
        # An index includes every returned event. The frozen page below retains
        # all original fields, and a selected-event read rechecks the source.
        fields=('event_handle','title','start','end','all_day','timezone','source_id','members','location')
        view['data']['events']=[{key:event[key] for key in fields if key in event} for event in rows]
        view['data']['preview_scope']=('Schedule index. Use the full calendar records for preparation, '
            'organiser notes and usual routines. A blank location is unconfirmed.')
    view['data']['calendar_original_fields']={'tool':'assistant_context',
        'arguments':{'operation':'read_page','page_handle':page},
        'scope':'Only these calendar records: raw notes, usual venues and matching metadata. This is not project documentation.'}
    return view
