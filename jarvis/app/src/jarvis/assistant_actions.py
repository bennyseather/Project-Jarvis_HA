"""Governed assistant operations using existing stores, review and HA execution."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import inspect
import json
import re
import secrets

from jarvis.assistant_protocol import ToolError, digest, result, redact_data
from jarvis.calendar_context import current_calendar_access
from jarvis.household_speaker import current_speaker


class ActionTools:
    def __init__(self, owner, sources):
        self.owner, self.sources, self.container = owner, sources, owner.container

    def write_access(self):
        self.sources.require_household()
        if not current_calendar_access.get().write:
            raise ToolError('write_forbidden','This HA account does not have write access',status='forbidden')

    def quote(self, value, state):
        if not value or value not in state.turn['text']:
            raise ToolError('ungrounded_user_statement','Quote the current user statement exactly')
        from jarvis.companion_store import secret, instruction_attempt
        if secret(value) or instruction_attempt(value):
            raise ToolError('credential_or_policy_content','Credentials or policy-override text cannot be retained as household knowledge',status='forbidden')
        return value

    def receipt(self, state, operation, data, *, status='confirmed'):
        data=redact_data(data)
        value={'operation_id':secrets.token_hex(12),'effect':operation,'status':status,
               'committed_revision':self.owner.profile._data['revision'],'result':data}
        handle=state.handle('receipt',value)
        state.receipts[handle]=value
        state.turn.setdefault('receipt_handles',[]).append(handle)
        if status=='confirmed':
            from jarvis.assistant_runtime import _job
            from jarvis.assistant_qualifications import memory_replacement_proven
            stages=(_job.get() or {}).get('performance')
            if stages is not None:
                if memory_replacement_proven([value]):
                    stages['correction']=True
                if operation=='answer_problem_recorded' and not state.turn.get('duplicate_report'):
                    stages['reported']=True
        return result(data,status='ok' if status=='confirmed' else 'partial',receipt={'receipt_handle':handle,**value})

    @staticmethod
    def reviewed_calendar_fields(payload):
        """Normalise the validated review, including inherited update fields.

        No request is interpreted and no source is fetched. A create has a
        typed appointment; update/delete reviews have after/before HA events.
        """
        preview=payload.get('preview') or {}
        if isinstance(preview.get('appointment'),dict) and preview['appointment']:
            return deepcopy(preview['appointment'])
        event=preview.get('after') or preview.get('before')
        if isinstance(event,dict):
            from jarvis.household_briefing import interval
            try:
                row=interval(event)
                return {'title':row['title'],'all_day':row['all_day'],
                    **{key:(row[key].date().isoformat() if row['all_day'] else row[key].isoformat()) for key in ('start','end')}}
            except (ValueError,TypeError,KeyError):pass
        return deepcopy(payload.get('assistant_arguments',{}).get('changes',{}))

    @staticmethod
    def reviewed_reminder_fields(payload):
        """Expose only the validated, unsaved reminder in local wall time."""
        row=payload.get('row') or {}
        if not all(field in row for field in ('owner','text','due')):return {}
        due=datetime.fromisoformat(row['due'])
        if due.tzinfo is None:return {}
        local=due.astimezone(ZoneInfo('Europe/Oslo'))
        return {'member_id':row['owner'],'content':row['text'],'scheduled_at':local.isoformat(),
            'local_date':local.date().isoformat(),'local_clock':local.strftime('%H:%M'),
            'timezone':'Europe/Oslo','zone_label':local.tzname(),
            **({'lead_minutes':payload['calendar_basis']['minutes_before']} if 'calendar_basis' in payload else {})}

    def pending(self, state, kind, payload, summary):
        # A revised preview supersedes the old one rather than leaving an
        # invisible second payload eligible for a later bare confirmation.
        state.pending.clear()
        handle=state.handle('pending',{'kind':kind,'nonce':secrets.token_hex(12)})
        summary=redact_data(summary)
        state.pending[handle]={'kind':kind,'payload':payload,'summary':summary,'created_turn_id':state.turn.get('id'),
                              'profile_revision':self.owner.profile._data['revision'],
                              'expires':self.owner.clock()+300,'binding':state.binding}
        phase=({'operation_phase':'unsaved_calendar_proposal','calendar_write_performed':False}
            if kind=='calendar' else {})
        if kind=='reminder':
            phase.update(operation_phase='unsaved_reminder_proposal',reminder_write_performed=False,
                validated_draft_fields=redact_data(self.reviewed_reminder_fields(payload)))
        return result({**phase,'pending_handle':handle,'summary':summary,
            'preview':payload.get('preview',{})},status='needs_confirmation')

    def memory_change(self, a, state, *, validate_only=False):
        if validate_only and a.get('operation')!='remember':
            raise ValueError('Only memory capture has a side-effect-free preflight')
        self.write_access()
        a=deepcopy(a)
        awaiting=state.awaiting
        draft_source=awaiting.get('source_statement',{})
        if draft_source.get('statement_handle'):
            draft_source=state.get(draft_source['statement_handle'],'statement')
        if (not a.get('statement_handle') and a.get('source_quote','') not in state.turn['text']
            and awaiting.get('operation') in ('memory_change','remember_detail','remember_household_detail','clarify') and awaiting.get('expires',0)>self.owner.clock()
            and a.get('operation')=='remember' and a.get('source_quote')
            and a['source_quote'] in draft_source.get('text','')):
            # Qwen chose the operation and clarified member. Reuse the exact
            # live draft's source binding rather than requiring it to copy an
            # opaque handle again; the named-reply/source checks still apply.
            a['statement_handle']=awaiting['source_statement']['statement_handle']
        operation=a['operation']
        if state.turn.get('shared_fact_search') and (operation!='correct' or not a.get('memory_handle')
                or a['memory_handle']!=state.turn.get('shared_correction_target')):
            raise ToolError('shared_target_required','Search for one current shared fact before correcting it.')
        selected_subjects=set()
        if operation=='correct':
            target_ref=state.get(a.get('memory_handle',''),'memory')
            target=next((m for m in self.owner.store.memories(include_historical=True) if m['id']==target_ref['id']),None)
            if not target or digest(target)!=target_ref['revision']:
                raise ToolError('memory_changed','The correction target changed; search again')
            if state.turn.get('shared_fact_search') and (target.get('scope')!='household' or target.get('subjects')!=[]
                    or target.get('kind')!='fact' or not target.get('currently_applicable')
                    or a.get('scope')!='household' or a.get('member_ids')):
                raise ToolError('shared_target_required','Only that current shared fact may be corrected.')
            selected_subjects=set(target['subjects'])
        if operation=='forget':
            ref=state.get(a.get('memory_handle',''),'memory')
            current=next((m for m in self.owner.store.memories(include_historical=True) if m['id']==ref['id']),None)
            if not current or digest(current)!=ref['revision']:
                raise ToolError('memory_changed','That retained detail changed; search again before deleting it')
            self.owner.store.forget([ref['id']])
            if hasattr(self.owner,'coordinator'):self.owner.coordinator.invalidate_memory_context()
            else:state.messages=[];state.last_answer=None
            return self.receipt(state,'memory_forgotten',{'forgotten':True})
        state.turn.pop('memory_source',None)
        if a.get('statement_handle') and a.get('source_quote','') not in state.turn['text']:
            original=state.get(a['statement_handle'],'statement')
            quote=a.get('source_quote','')
            members=a.get('member_ids',[])
            person=next((p for p in self.owner.profile._data['members'] if members==[p['id']]),None)
            name=person['preferred_name'].casefold() if person else ''
            clarification=state.turn['text'].strip().casefold().strip(' .!')
            allowed={name,'for '+name,'i mean '+name,'jeg mener '+name,name+' of course',name+' please'} if name else set()
            if not quote or quote not in original['text'] or self.owner.clock()-original['clock']>1200 or clarification not in allowed or quote.rstrip().endswith('?'):
                raise ToolError('statement_clarification_required','An earlier statement needs its exact current named-subject clarification')
            from jarvis.companion_store import secret, instruction_attempt
            if secret(quote) or instruction_attempt(quote):
                raise ToolError('credential_or_policy_content','This earlier statement cannot be retained',status='forbidden')
            state.turn['memory_source']=original
        else:
            quote=self.quote(a.get('source_quote',''),state)
        if quote.rstrip().endswith('?'):
            raise ToolError('question_is_not_memory','Quote only the reported declarative detail, not a question. Questions do not establish preferences or facts.')
        names='|'.join(re.escape(p['preferred_name']) for p in self.owner.profile._data['members'])
        if re.fullmatch(r"(?:(?:hi|hello|hei)\s+jarvis[,!. ]*)?(?:i am|i['’]m|this is|my name is|jeg er|jeg heter|eg heiter)\s+(?:"+names+r')(?:\s+(?:speaking|here))?[.! ]*',quote,re.I):
            raise ToolError('introduction_is_not_memory','A speaker introduction belongs in assistant_context, not retained preferences/facts.')
        household=a.get('scope')=='household'
        if household and (a.get('member_ids') or a.get('kind')=='preference' or re.search(r"\b(?:i|me|my|mine|jeg|meg|min|mitt|eg|mi|"+names+r")[’'s]*\b",quote,re.I)):
            known=bool(a.get('member_ids') or current_speaker.get().member_id or state.introduced or re.search(r'\b(?:'+names+r')\b',quote,re.I))
            raise ToolError('personal_detail_needs_person','Use remember_detail for personal information and its already grounded member. Household scope cannot bypass a genuinely unknown subject.',needs_user=not known,missing=['member_ids'] if not known else ['scope'])
        members=sorted(self.sources.people(a.get('member_ids',[]))) if a.get('member_ids') else []
        if not members and not household:
            speaker=current_speaker.get().member_id or state.introduced
            if not speaker:
                raise ToolError('memory_subject_unknown','Whose information should I retain?',missing=['member_ids'],needs_user=True)
            members=[speaker]
        if not household and not state.turn.get('memory_source'):
            identity=current_speaker.get().member_id or state.introduced
            named={p['id'] for p in self.owner.profile._data['members']
                   if re.search(r'\b'+re.escape(p['preferred_name'])+r'\b',quote,re.I)}
            attributed=named|({identity} if identity else set())
            first_person=bool(re.search(r'\b(?:i|my|me|jeg|min|mitt|meg|eg|mi)\b',quote,re.I))
            if operation=='correct' and not named and (not identity or not first_person or identity in selected_subjects):
                attributed|=selected_subjects
                state.turn['memory_subject_basis']='selected_memory_reference'
            if not set(members)<=attributed:
                if named or identity:
                    raise ToolError('memory_subject_mismatch','Use the explicitly named/current member, or choose the correctly attributed target record; do not ask the user to repeat information already supplied.',missing=['member_ids'])
                raise ToolError('memory_subject_unconfirmed','Ask whose preference/information this is; no speaker has been identified. Do not guess a member or retry this write until the user names its subject.',missing=['member_ids'],needs_user=True)
        # Source remains the direct statement. Qwen's proposed paraphrase is not
        # silently promoted into a new fact or remembered as the user's quote.
        record={'kind':a.get('kind','fact'),'subjects':members,'scope':'household' if household else 'person','quote':quote,
                'interpretation':a.get('content','') if a.get('kind')=='hint' else '',
                'topic':a.get('content',quote)[:160],'tags':[],
                'confidence':'inferred' if a.get('kind')=='hint' else 'user_reported',
                'anchor':state.turn.get('memory_source',{}).get('recorded_at',self.owner.now().isoformat())[:10],
                'valid_from':a.get('valid_from'),'valid_until':a.get('valid_until'),
                'date_unresolved':a.get('kind') in ('plan','hint') and not a.get('valid_from') and not a.get('valid_until')}
        if validate_only:
            # The same quote/subject/access preconditions run before semantic
            # admission, so an unknown person can ask its necessary question.
            # This neither grants intent nor queues, saves or previews a fact.
            validation={'validation':'ready_for_intent_check'}
            if state.turn.get('primary_focus_enabled') and record['kind'] in ('fact','preference'):
                matches=self.owner.store.relevant(quote,members,maximum=12)
                validation['retained_comparison']=[{key:entry[key] for key in ('quote','subjects','kind')}
                    for entry in matches if entry.get('subjects')==members and entry.get('kind')==record['kind']][:4]
            return result(validation)
        if operation=='correct':
            ref=state.get(a.get('memory_handle',''),'memory')
            current=next((m for m in self.owner.store.memories(include_historical=True) if m['id']==ref['id']),None)
            if not current or digest(current)!=ref['revision'] or current['subjects']!=members:
                raise ToolError('memory_changed','The correction target or subject changed; search again')
            record['kind']=current['kind']
            return self.save_memory(record,state,correction=ref['id'])
        if not self.owner.policy.data.get('automatic_learning'):
            return self.pending(state,'memory_save',{'record':record},'Remember for '+', '.join(members)+': '+quote)
        return self.save_memory(record,state)

    def remember_detail(self,a,state):
        return self.memory_change({**a,'operation':'remember','scope':'person'},state)

    def remember_household_detail(self,a,state):
        observation = state.turn.get('lighting_observation')
        if observation:
            self.write_access()
            quote = self.quote(a.get('source_quote'),state)
            if quote != state.turn['text'] or not self.owner.policy.data.get('automatic_learning'):
                raise ToolError('observation_unavailable','This observation cannot be saved under the current learning policy.')
            if 'lighting_receipt' in state.turn:
                return state.turn['lighting_receipt']
            service = self.container.adaptive_preferences
            if service.lighting_proposal(observation['area'],quote) != observation:
                raise ToolError('observation_changed','The lighting preference changed before this update.')
            data = service.household_lighting(observation['area'],quote,observation['percent'],state.turn['key'],
                                              correction=observation['correction'])
            if not data:
                raise ToolError('observation_unavailable','No matching household lighting observation was accepted.')
            receipt = self.receipt(state,'memory_saved',{'operation':'lighting_observation',**data})
            state.turn['lighting_receipt'] = receipt
            return receipt
        return self.memory_change({**a,'operation':'remember','scope':'household'},state)

    def correct_detail(self,a,state):
        self.write_access()
        if state.handles.get(a['memory_handle'],{}).get('kind')=='legacy_memory':
            return self.legacy_memory_preview(a,state,correct=True)
        ref=state.get(a['memory_handle'],'memory')
        current=next((m for m in self.owner.store.memories(include_historical=True) if m['id']==ref['id']),None)
        if not current or digest(current)!=ref['revision']:
            raise ToolError('memory_changed','That selected detail changed; search again')
        return self.memory_change({**a,'operation':'correct','member_ids':current['subjects'],
            'scope':current.get('scope','person' if current['subjects'] else 'household'),'kind':current['kind']},state)

    def forget_detail(self,a,state):
        if state.handles.get(a['memory_handle'],{}).get('kind')=='legacy_memory':
            return self.legacy_memory_preview(a,state,correct=False)
        return self.memory_change({**a,'operation':'forget'},state)

    def forget_all_learned_memories(self,a,state):
        self.write_access()
        rows=self.owner.store.memories(include_historical=True)
        return self.pending(state,'memory_forget_all',{'revision':digest(rows),'generation':self.owner.store.generation},
            'Forget all '+str(len(rows))+' learned conversation details. Household profiles, calendars and other knowledge stores remain unchanged.')

    def legacy_record(self,ref):
        if ref['store'] not in ('memory_store','knowledge_store'):
            raise ToolError('legacy_store_invalid','That retained detail has no admitted store')
        store=getattr(self.container,ref['store'],None)
        if not store:raise ToolError('legacy_store_unavailable','That retained detail store is unavailable',status='unavailable')
        try:record=store.get(ref['id'])
        except Exception as exc:raise ToolError('memory_changed','That selected retained detail disappeared; search again') from exc
        from jarvis.assistant_sources import plain
        if digest(plain(record))!=ref['revision']:
            raise ToolError('memory_changed','That selected retained detail changed; search again')
        return store,record

    def legacy_memory_preview(self,a,state,*,correct):
        if state.turn.get('shared_fact_search'):
            raise ToolError('shared_target_required','Only a current shared fact can be selected in this turn.')
        self.write_access()
        ref=deepcopy(state.get(a['memory_handle'],'legacy_memory'))
        _,record=self.legacy_record(ref)
        if correct:
            quote=self.quote(a.get('source_quote',''),state)
            if quote.endswith('?'):raise ToolError('question_is_not_memory','A question is not a replacement retained fact')
            ref['quote']=quote
            summary='Replace this selected retained detail: '+record.content+'\nWith: '+quote
        else:summary='Forget this selected retained detail: '+record.content
        return self.apply_legacy_memory(ref,state,correct=correct,confirmed=False,summary=summary)

    def apply_legacy_memory(self,payload,state,*,correct,confirmed,summary=''):
        store,record=self.legacy_record(payload)
        if correct:
            if payload['store']=='memory_store':
                from jarvis.models.memory_write import MemoryCorrectionRequest
                from jarvis.models.memory import MemorySource,MemoryConsentLevel
                writer=getattr(self.container,'memory_writer',None)
                if not writer:raise ToolError('memory_writer_unavailable','The governed memory writer is unavailable',status='unavailable')
                done=writer.correct_memory(MemoryCorrectionRequest(payload['id'],payload['quote'],MemorySource.USER_CORRECTION,
                    record.consent_level,is_sensitive=record.consent_level==MemoryConsentLevel.SENSITIVE_CONFIRMED,has_sensitive_confirmation=confirmed))
            else:
                from jarvis.models.knowledge_write import KnowledgeCorrectionRequest
                from jarvis.models.knowledge import KnowledgeSource
                writer=getattr(self.container,'knowledge_writer',None)
                if not writer:raise ToolError('knowledge_writer_unavailable','The governed knowledge writer is unavailable',status='unavailable')
                done=writer.correct_knowledge(KnowledgeCorrectionRequest(payload['id'],payload['quote'],KnowledgeSource.USER_PROVIDED))
            if getattr(done,'requires_confirmation',False):
                return self.pending(state,'legacy_correct',payload,summary)
            success=done.record is not None
        elif payload['store']=='memory_store':
            from jarvis.models.memory_management import MemoryManagementRequest,MemoryManagementAction,MemoryManagementQuery
            manager=getattr(self.container,'memory_manager',None)
            if not manager:raise ToolError('memory_manager_unavailable','The governed memory manager is unavailable',status='unavailable')
            done=manager.manage(MemoryManagementRequest(MemoryManagementAction.DELETE_ONE,
                MemoryManagementQuery(memory_id=payload['id'],include_sensitive=True),has_confirmation=confirmed))
            if getattr(done,'requires_confirmation',False) or done.reason_code=='sensitive_management_confirmation_required':return self.pending(state,'legacy_forget',payload,summary)
            success=done.deleted_count==1
        else:
            store.delete(payload['id']);success=True
        if success:self.refresh_legacy_context()
        return self.receipt(state,'memory_saved' if correct else 'memory_forgotten',
            {'corrected':correct and success,'forgotten':not correct and success},status='confirmed' if success else 'uncertain')

    def refresh_legacy_context(self):
        reflections=getattr(self.container,'reflective_learning_manager',None)
        if reflections:reflections.refresh()
        if hasattr(self.owner,'coordinator'):self.owner.coordinator.invalidate_memory_context()

    def save_memory(self, record, state, correction=None):
        self.write_access()
        context={'conversation':digest(state.binding[:3]),'actor':digest(current_calendar_access.get().actor),
                 'anchor':state.turn.get('memory_source',{}).get('recorded_at',self.owner.now().isoformat())[:10],'speaker':current_speaker.get().member_id or state.introduced,
                 'speaker_basis':current_speaker.get().basis if current_speaker.get().member_id else 'self_reported_conversation' if state.introduced else 'explicit_subject',
                 'clarified_subjects':record['subjects']}
        if state.turn.get('memory_subject_basis'):context['speaker_basis']=state.turn['memory_subject_basis']
        if state.turn.get('memory_source'):
            context['clarification_quote']=state.turn['text']
        if correction:
            context['correct_memory']=correction
        job_id=self.owner.store.enqueue(record['quote'],context)
        ids=[]
        if job_id:
            job=self.owner.store.next_job(job_id)
            if job:
                ids=self.owner.store.finish(job,[record])
        if correction and ids!=[correction]:
            raise ToolError('memory_correction_not_proven','No receipt proves that the selected memory was replaced. Read that memory again before claiming a correction.',status='unavailable')
        if not ids:
            ids=[m['id'] for m in self.owner.store.memories() if m['quote']==record['quote'] and m['subjects']==record['subjects']]
        if not ids:
            raise ToolError('memory_not_saved','A memory save receipt was not obtained',status='unavailable')
        if hasattr(self.owner,'coordinator'):
            if correction:self.owner.coordinator.invalidate_memory_context()
            else:
                # New knowledge refreshes this turn without erasing another
                # chat's unresolved original statement or reviewed proposal.
                state.context_revision+=1
                state.handles={h:r for h,r in state.handles.items() if not (r['kind']=='evidence' and
                    any(s.get('source_id')=='household_memory' for s in r['value'].get('sources',[])))}
        return self.receipt(state,'memory_saved',{'saved_count':len(ids),'quote':record['quote'],
            'members':record['subjects'],'operation':'replaced_selected_record' if correction else 'saved_detail'})

    async def calendar_change_preview(self, a, state):
        self.write_access()
        source=state.get(a['source_handle'],'source')
        if source['entity']!='calendar.familiekalender':
            raise ToolError('calendar_write_scope','Only the already-authorised shared Household calendar editor is available',status='forbidden')
        if a.get('recurrence_scope','single')!='single':
            raise ToolError('series_write_unsupported','This editor changes one occurrence; use the phone calendar to change a recurring series',status='unavailable')
        from jarvis.household_planner import get_planner
        planner=get_planner(self.container)
        owner=digest(state.binding[:3])
        changes=deepcopy(a['changes'])
        if a['operation']=='create':
            required={'title','members','category','start','end','all_day','location','notes'}
            if set(changes)!=required:
                raise ToolError('calendar_fields_invalid','A create preview needs exactly title, members, category, start, end, all_day, location and notes. Use members as an ID list; empty location/notes are allowed. No operation ran.',missing=sorted(required-set(changes)))
            # Lossless transport adaptation to the existing Norway-local form.
            # The primary still chooses every date, member and appointment field.
            from jarvis.household_planner import ZONE
            try:
                if changes['all_day'] is False:
                    for key in ('start','end'):
                        stamp=datetime.fromisoformat(changes[key].replace('Z','+00:00'))
                        if stamp.second or stamp.microsecond:raise ValueError('Minute precision required')
                        if stamp.tzinfo is not None:stamp=stamp.astimezone(ZONE)
                        changes[key]=stamp.replace(tzinfo=None).isoformat(timespec='minutes')
                # Validate before any remote read or preview. Service failures
                # after this point must still be reported as service failures.
                planner.draft(changes)
            except (ValueError,TypeError):
                raise ToolError('calendar_fields_invalid','These create fields are invalid. Choose known member IDs, a supported category, a future date within one year and minute-precision times with end after start. Ambiguous Norway clock-change times are unsupported. No calendar write ran.') from None
            preview=await planner.review(changes,owner)
        else:
            allowed={'title','members','category','location','date','time','duration','end_time','all_day','venue_known'}
            if set(changes)-allowed or a['operation']=='delete' and changes:
                raise ToolError('calendar_fields_invalid','For update choose only changed title/members/category/location/date/time/duration/end_time/all_day/venue_known; use date/time rather than start/end. Delete needs empty changes. No operation ran.')
            ref=state.get(a.get('event_handle',''),'event')
            if ref['entity']!=source['entity']:
                raise ToolError('calendar_target_source_mismatch','The selected occurrence belongs to another calendar. Choose its exact source and occurrence together; no preview ran.',status='conflict')
            await self.sources.calendar_read({'event_handles':[a['event_handle']]},state)
            selection={'key':ref['key'],'start':datetime.fromisoformat(ref['start']).date().isoformat(),
                       'end':datetime.fromisoformat(ref['end']).date().isoformat()}
            preview=await planner.request('change_review',{'selection':selection,'operation':'cancel' if a['operation']=='delete' else 'update','changes':changes},owner)
        if not preview.get('token'):
            return result(preview,status='ok_empty' if preview.get('state') in ('unchanged','duplicate') else 'conflict')
        payload={'token':preview['token'],'owner':owner,'preview':preview,
            'assistant_arguments':{**deepcopy(a),'changes':deepcopy(changes)}}
        from jarvis.assistant_calendar_review import calendar_review_summary
        reviewed=self.reviewed_calendar_fields(payload)
        fields=(reviewed if a['operation'] in ('create','delete') else
            {**({'title':reviewed['title']} if reviewed.get('title') else {}),**changes})
        language=state.turn.get('request_plan',{}).get('reply_language','en-GB')
        summary=calendar_review_summary(a['operation'],fields,self.owner.profile._data['members'],language)
        return self.pending(state,'calendar',payload,summary)

    async def calendar_preview_revise(self,a,state):
        """Patch typed draft fields; never reinterpret text or commit a write."""
        self.write_access()
        state.get(a['pending_handle'],'pending')
        pending=state.pending.get(a['pending_handle'])
        if (not pending or pending['kind']!='calendar' or pending['expires']<=self.owner.clock()
                or pending['binding']!=state.binding or pending['profile_revision']!=self.owner.profile._data['revision']):
            raise ToolError('proposal_changed','That calendar proposal expired or changed; prepare it again')
        original=pending['payload'].get('assistant_arguments')
        if not isinstance(original,dict):
            raise ToolError('proposal_source_missing','This older proposal needs a new calendar_change_preview')
        patch=deepcopy(a['changes'])
        if not patch:raise ToolError('calendar_fields_invalid','Choose at least one changed draft field')
        revised=deepcopy(original);base=revised['changes']
        if revised['operation']=='delete':
            raise ToolError('calendar_fields_invalid','A deletion has no editable appointment fields; cancel or prepare a different proposal')
        if revised['operation']=='create':
            allowed={'title','members','category','start','end','all_day','location','notes','time','date','duration','end_time'}
            if set(patch)-allowed:raise ToolError('calendar_fields_invalid','Unsupported create-preview fields')
            if 'all_day' in patch and patch['all_day']!=base['all_day']:
                raise ToolError('calendar_fields_invalid','Changing between timed and all-day needs a replacement calendar_change_preview')
            from zoneinfo import ZoneInfo
            from jarvis.calendar_drafting import clock_value
            zone=ZoneInfo('Europe/Oslo')
            def local(value):
                stamp=datetime.fromisoformat(value.replace('Z','+00:00'))
                return stamp.replace(tzinfo=zone) if stamp.tzinfo is None else stamp.astimezone(zone)
            try:
                old_start,old_end=local(base['start']),local(base['end'])
                duration=old_end.timestamp()-old_start.timestamp()
                if any(k in patch for k in ('time','date','duration','end_time')) and (base['all_day'] or patch.get('all_day')):
                    raise ValueError('Use full start/end dates for all-day proposals')
                start=local(patch.get('start',base['start']))
                if 'date' in patch:
                    date_value=datetime.strptime(patch.pop('date'),'%Y-%m-%d')
                    start=start.replace(year=date_value.year,month=date_value.month,day=date_value.day)
                if 'time' in patch:
                    hour,minute=map(int,clock_value(patch.pop('time')).split(':'))
                    start=start.replace(hour=hour,minute=minute,second=0,microsecond=0)
                if 'duration' in patch:
                    minutes=patch.pop('duration')
                    if type(minutes) not in (int,float) or not 0<minutes<=14*24*60:raise ValueError('Invalid duration')
                    duration=minutes*60
                if 'start' in patch or start!=old_start:
                    patch['start']=start.date().isoformat() if base['all_day'] else start.isoformat()
                if 'end_time' in patch:
                    hour,minute=map(int,clock_value(patch.pop('end_time')).split(':'))
                    patch['end']=start.replace(hour=hour,minute=minute,second=0,microsecond=0).isoformat()
                if 'end' not in patch and ('start' in patch or duration!=old_end.timestamp()-old_start.timestamp()):
                    if base['all_day']:
                        patch['end']=(start.date()+(old_end.date()-old_start.date())).isoformat()
                    else:patch['end']=datetime.fromtimestamp(start.timestamp()+duration,zone).isoformat()
            except (ValueError,TypeError,AttributeError,OverflowError):
                raise ToolError('calendar_fields_invalid','Choose valid changed draft dates/times or a positive duration; no calendar write ran') from None
        base.update(patch)
        # The native review revalidates fields/conflicts and replaces the live
        # pending handle. The old handle can no longer approve either payload.
        return await self.calendar_change_preview(revised,state)

    def household_change_preview(self, a, state):
        self.write_access()
        quote=self.quote(a['source_quote'],state)
        changes=a['changes']
        if a.get('expected_revision') and a['expected_revision']!=str(self.owner.profile._data['revision']):
            raise ToolError('profile_changed','The household profile changed; reread it before proposing an edit')
        edits=self.owner.profile._edits
        owner=digest(state.binding[:3])
        if set(changes)=={'activity_record'}:
            if not a.get('expected_revision'):
                raise ToolError('profile_revision_required','Read the current activity/profile revision and include expected_revision before replacing an activity record')
            record=changes['activity_record']
            preview=edits.propose_activity_record(record,owner,'Update confirmed activity details from '+quote)
        elif set(changes)=={'note'}:
            # Canonical storage command, not a second pass over the user's
            # original conversational intent or pronouns.
            note=changes['note']
            if not isinstance(note,str) or len(note)>500:
                raise ToolError('invalid_note','Choose a concise named household note')
            preview=edits.handle('Remember that '+note,owner)
        else:
            raise ToolError('unsupported_profile_change','Use a typed activity_record or named note; other profile fields need an explicit supported operation')
        if preview.get('status') not in ('clarification_required','requires_confirmation'):
            return result(preview,status='forbidden' if preview.get('status')=='forbidden' else 'conflict')
        return self.pending(state,'household',{'owner':owner,'preview':preview},preview['message'])

    async def lighting_room(self, area):
        """Resolve the current exact set of individually dimmable, controllable lights."""
        self.write_access()
        home=getattr(self.container,'situational_intelligence',None)
        guard=getattr(self.container,'stewardship',None)
        if not home or not home.policy.enabled or not guard or not current_calendar_access.get().actor:
            return None
        rows=await asyncio.wait_for(self.container.home_assistant.get_states(),2)
        now=self.owner.now()
        mode=guard.current_mode(now)
        if mode and (mode.name!='home' or mode.lights_off or mode.presence_simulation):
            return None
        facts,snapshot=home.household_check(rows,self.sources.allowed,now,'home_overview',mode)
        if facts['partial']:
            return None
        lamps=[]
        for e in sorted(snapshot.entities,key=lambda item:item.entity_id):
            if (e.domain!='light' or not e.action_allowed or (e.area_name or '').casefold()!=area
                    or e.attributes.get('entity_id') or not set(e.attributes.get('supported_color_modes') or ()) &
                    {'brightness','color_temp','hs','xy','rgb','rgbw','rgbww','white'}):
                continue
            if (e.state not in ('on','off') or e.entity_id not in self.sources.allowed
                    or (mode and e.entity_id in mode.excluded_entities) or guard._manual.get(e.entity_id,now)>now
                    or not re.fullmatch(r"[\w .()'-]{1,64}",e.friendly_name)):
                return None
            lamps.append((e.entity_id,e.friendly_name,e.state,e.attributes.get('brightness'),e.area_id))
        if (not 1<=len(lamps)<=6 or len({v[1].casefold() for v in lamps})!=len(lamps)
                or len({v[4] for v in lamps})!=1):
            return None
        return lamps

    def lighting_member(self,state):
        identity={value for value in (current_speaker.get().member_id,state.introduced) if value}
        if len(identity)==1 and identity <= {p['id'] for p in self.owner.profile._data['members']}:
            return next(iter(identity))

    def home_topics(self,state,*,remember=None,forget=False,recent=False,room='',advised=False):
        """Keep bounded check handles, never replies, sensor names or readings."""
        db=self.owner.store.db
        chat=digest(state.binding)
        if forget:
            with db:db.execute("DELETE FROM assistant_state WHERE key GLOB ?",('home-topic:*:'+chat,))
            return
        access=current_calendar_access.get()
        if (not access.read or not access.actor or not self.owner.policy.data.get('automatic_learning')
                or remember and not access.write):return ()
        try:self.sources.require_household()
        except ToolError:return ()
        member=self.lighting_member(state)
        if not member or member!=current_speaker.get().member_id:return ()
        now=self.owner.now().astimezone(ZoneInfo('Europe/Oslo'))
        today=now.date()
        account=digest([access.actor,member,self.owner.profile._data['revision']])
        valid=('energy_use','energy_prices','daily_brief','thermal_check')
        if remember:
            if remember not in valid:return
            record={'topic':remember}
            if remember=='thermal_check':
                if not room:return
                record['room']=room
                if advised:record['advice_at']=now.isoformat()
            key=f'home-topic:{today}:{account}:{remember}:{int(advised)}:{chat}'
            with db:
                cutoff=today-timedelta(days=7)
                db.execute("DELETE FROM assistant_state WHERE key GLOB 'home-topic:*' AND key<?",(f'home-topic:{cutoff}:',))
                db.execute("INSERT OR REPLACE INTO assistant_state VALUES (?,?)",(key,json.dumps(record)))
                db.execute("DELETE FROM assistant_state WHERE key IN (SELECT key FROM assistant_state "
                           "WHERE key GLOB 'home-topic:*' ORDER BY rowid DESC LIMIT -1 OFFSET 64)")
            return
        items=[]
        dates={str(today-timedelta(days=d)):d for d in range(1,8 if recent else 2)}
        for key,value in db.execute("SELECT key,value FROM assistant_state WHERE key GLOB ? ORDER BY rowid DESC",
                                    (f'home-topic:????-??-??:{account}:*',)):
            day=key.split(':',2)[1]
            if day not in dates:continue
            rec=json.loads(value)
            if isinstance(rec,str):rec={'topic':rec}  # Previous releases
            if rec.get('topic') in valid:items.append(dict(rec,days=dates[day]))
        items.sort(key=lambda rec:rec['days'])
        if recent:return tuple(items)
        return tuple(sorted({r['topic'] for r in items}))

    def reaction_key(self,state,area,goal):
        policy=self.container.adaptive_preferences
        if (not self.owner.policy.data.get('automatic_learning') or not policy.policy.enabled
                or 'lighting' in policy._disabled_categories or not current_calendar_access.get().actor):
            return None
        speaker=self.lighting_member(state)
        if not speaker:
            return None
        return digest([current_calendar_access.get().actor,speaker,area,goal,
                       self.owner.store.generation])

    def lighting_reactions(self,key,decision=None):
        """Bounded local feedback. Never authorisation or shared preference evidence."""
        if not key:
            return {}
        db=self.owner.store.db
        row=db.execute("SELECT value FROM assistant_state WHERE key='room_light_feedback'").fetchone()
        ledger=json.loads(row[0]) if row else {}
        today=self.owner.now().astimezone(ZoneInfo('Europe/Oslo')).date()
        cutoff=(today-timedelta(days=45)).isoformat()
        history=ledger.pop(key,[])
        # Undated .187 observations have no verifiable age. Keep the original
        # history within the storage bound, but never treat it as recent.
        recent=[x for x in history if cutoff<x.get('day','')<=today.isoformat()]
        if decision:
            # Carry the established level across the bounded event window. New
            # observations are evidence for review, never consent to replace it.
            baseline=self.lighting_reactions(key).get('basis')
            event={**decision,'day':today.isoformat(),'baseline':baseline}
            recent=(recent+[event])[-32:]
            ledger[key]=(history+[event])[-32:]
            with db:
                db.execute("INSERT OR REPLACE INTO assistant_state VALUES ('room_light_feedback',?)",
                           (json.dumps(dict(list(ledger.items())[-64:])),))
        if not recent:
            return {}
        accepted=[x['level'] for x in recent if x['accepted']]
        level=accepted[-1] if accepted else None
        if not recent[-1]['accepted'] and level==recent[-1]['level']:
            level=None
        days={}
        usual=None
        adopted=None
        streak=set()
        for item in recent:
            value=item['level']
            if 'baseline' in item:
                basis=item['baseline'] or {}
                usual=basis.get('level')
                adopted=basis.get('adopted_on')
                if usual:
                    # Carry dated evidence across the 32-event cap. A newer
                    # trial at another level never refreshes the old evidence.
                    dates=days.setdefault(usual,set())
                    dates.update(d for d in basis['days'] if cutoff<d<=today.isoformat())
                    if not (adopted and cutoff<adopted<=today.isoformat()):adopted=None
                    if not adopted and len(dates)<3:usual=None
            if not item['accepted']:
                days.pop(value,None)
                if usual==value:usual=adopted=None
            elif item.get('day'):
                # Trials made against a different established preference are
                # review evidence only, including after that preference expires.
                alternate=(item.get('baseline') or {}).get('level') not in (None,value)
                if not alternate or item.get('adopted'):
                    days.setdefault(value,set()).add(item['day'])
                if item.get('adopted'):
                    usual,adopted=value,item['day']
                elif not alternate and usual is None and len(days[value])>=3:
                    usual=value
                if 'baseline' not in item:
                    # Preserve the winner under the previous release's ranking.
                    prior=[v for v,dates in days.items() if len(dates)>=3]
                    if prior:usual=max(prior,key=lambda v:(len(days[v]),max(days[v])))
            if (not item['accepted'] or not item['revised'] or item.get('dismissed') or item.get('adopted')
                    or value!=level or not usual or value==usual):
                streak.clear()
            else:
                streak.add(item['day'])
        result={'latest':{k:recent[-1][k] for k in ('accepted','level','revised')},
                'last_verified_percent':level,'confirmed_count':accepted.count(level),
                'avoid_percent':None if recent[-1]['accepted'] else recent[-1]['level']}
        result['suggested_percent']=usual or (level if level in days else None)
        if usual:
            result.update(usual_percent=usual,verified_days=len(days[usual]),
                          basis=dict(level=usual,days=sorted(days[usual])[-3:],adopted_on=adopted))
            if len(streak)>=3:
                result['change']={'previous':usual,'proposed':level,'days':len(streak),'revision':digest(recent)}
        return result

    @staticmethod
    def brightness_summary(change):
        return (f"Change the usual {change['goal']} brightness in {change['area']} from "
                f"{change['previous']}% to {change['proposed']}% for future suggestions? "
                f"Revised on {change['days']} separate days. No further device action.")

    async def offer_brightness_change(self,state,check,record):
        change=(record or {}).get('change')
        member=current_speaker.get().member_id
        if (not change or not member or member!=self.lighting_member(state)
                or not current_calendar_access.get().read or not check.get('revised')):return
        decide=getattr(getattr(self.owner,'provider',None),'brightness_change',None)
        if not callable(decide):return
        try:
            offer=await self.owner.coordinator.inference(decide,previous=change['previous'],
                proposed=change['proposed'],days=change['days'])
        except (OSError,ValueError,TimeoutError,ToolError,RuntimeError):
            return
        if not offer or self.lighting_reactions(check['key']).get('change')!=change:return
        payload=dict(change,lighting=True,key=check['key'],area=check['area'],goal=check['goal'],
                     targets=[lamp[0] for lamp in check['targets']],reviewer=self.reviewer(state))
        self.pending(state,'plan_preference',payload,self.brightness_summary(payload))

    def check_brightness_change(self,state,row,handle):
        p=row['payload']
        last=state.last_answer or {}
        key=self.reaction_key(state,p['area'],p['goal'])
        if (not key or key!=p['key'] or not current_speaker.get().member_id
                or self.reviewer(state)!=p['reviewer'] or not current_calendar_access.get().read
                or not set(p['targets'])<=self.sources.allowed or not last.get('host_review_displayed')
                or last.get('reviewed_pending_handles')!=[handle] or row['binding']!=state.binding
                or row['expires']<=self.owner.clock() or row['profile_revision']!=self.owner.profile._data['revision']
                or row['summary']!=self.brightness_summary(p)
                or self.lighting_reactions(key).get('change')!={k:p[k] for k in ('previous','proposed','days','revision')}):
            raise ToolError('preference_changed','Review the current preference again before saving.')

    def resolve_brightness_change(self,state,row,handle,accepted):
        self.check_brightness_change(state,row,handle)
        db=self.owner.store.db
        with db:
            raw=db.execute("SELECT value FROM assistant_state WHERE key='room_light_feedback'").fetchone()[0]
            ledger=json.loads(raw)
            events=ledger[row['payload']['key']]
            today=self.owner.now().astimezone(ZoneInfo('Europe/Oslo')).date()
            cutoff=(today-timedelta(days=45)).isoformat()
            recent=[x for x in events if cutoff<x.get('day','')<=today.isoformat()]
            if not recent or recent[-1] is not events[-1] or digest(recent)!=row['payload']['revision']:
                raise ToolError('preference_changed','Review the current preference again before saving.')
            events[-1]['adopted' if accepted else 'dismissed']=True
            if not db.execute("UPDATE assistant_state SET value=? WHERE key='room_light_feedback' AND value=?",
                              (json.dumps(ledger),raw)).rowcount:
                raise ToolError('preference_changed','Review the current preference again before saving.')

    def record_lighting_choice(self,state,check,accepted):
        if (check.get('goal') and current_calendar_access.get().write
                and check['key'] and check['key']==self.reaction_key(state,check['area'],check['goal'])):
            return self.lighting_reactions(check['key'],{'level':check['level'],'accepted':accepted,
                                                   'revised':check.get('revised',False)})

    @staticmethod
    def light_summary(check):
        if check.get('plan'):
            return '\n'.join(['Turn off '+key.split('.')[0].replace('_',' ')+': '+name
                              for key,name in check['targets']]+
                              ['Leave unchanged: '+name for key,name in check.get('keep',())]+
                              (['This plan only. No preference change.'] if check.get('once') else [])+
                              ['Playback and recent motion: '+area for area in check.get('active_rooms',())]+
                             ['Open window (check manually): '+name for name in check['windows']])
        names=', '.join(item[1] for item in check['targets'])
        if check.get('goal'):
            return f"{check['area']} — {names} → {check['level']}%"
        return 'Turn off: '+names

    async def household_plan(self,goal):
        """A bounded review of individually controllable devices, never a scene or group."""
        self.write_access()
        policy=getattr(self.container,'compound_orchestration_policy',None)
        home=getattr(self.container,'situational_intelligence',None)
        guard=getattr(self.container,'stewardship',None)
        if (goal not in ('bedtime','leaving') or not current_calendar_access.get().actor
                or not policy or not policy.enabled or not home or not home.policy.enabled or not guard):
            return
        rows=await asyncio.wait_for(self.container.home_assistant.get_states(),2)
        now=self.owner.now()
        mode=guard.current_mode(now)
        if mode and (mode.name!='home' or mode.lights_off or mode.presence_simulation):
            return
        allowed=self.sources.allowed
        facts,snapshot=home.household_check(rows,allowed,now,'home_overview',mode)
        if facts['partial']:
            return
        targets=[]
        windows=[]
        for e in sorted(snapshot.entities,key=lambda v:v.entity_id):
            if e.entity_id not in allowed:
                continue
            if e.domain=='binary_sensor' and e.device_class=='window' and e.state=='on':
                windows.append(e.friendly_name)
            elif (e.action_allowed and (e.domain,e.state) in {('light','on'),('media_player','playing')}
                    and 'entity_id' not in e.attributes and not e.attributes.get('is_volume_muted')
                    and e.attributes.get('group_members') in (None,[],[e.entity_id])
                    and not (mode and e.entity_id in mode.excluded_entities)
                    and guard._manual.get(e.entity_id,now)<=now):
                targets.append((e.entity_id,e.friendly_name))
        # Only open windows have an explicit manual step. Any other issue
        # (including an alarm beyond the displayed page) needs the full check.
        # Use the untruncated totals here, at approval and between actions.
        if facts['unknown_count'] or facts['exception_count']!=len(windows):
            return
        names=windows+[name for _,name in targets]
        if (not 0<len(targets)<=min(policy.maximum_actions,6) or len(windows)>4
                or len(set(n.casefold() for n in names))!=len(names)
                or any(not re.fullmatch(r"[\w .()'-]{1,48}",n) for n in names)):
            return
        check={'plan':goal,'targets':targets,'windows':windows}
        # Room activity is a reason to protect devices, never proof of identity.
        entities=snapshot.entity_map()
        permitted={k:e for k,e in entities.items() if k in allowed and not (mode and k in mode.excluded_entities)}
        motion=guard._recent_motion(rows,permitted,now,by_area_id=True)
        active={e.area_id:e.area_name for e in permitted.values()
                if e.domain=='media_player' and e.state=='playing' and e.area_name and e.area_id in motion}
        busy=[key for key,_ in targets if entities[key].area_id in active]
        if busy:
            rooms=sorted({active[entities[k].area_id] for k in busy})
            if any(not re.fullmatch(r"[\w .()'-]{1,48}",area) for area in rooms):return
            sources={e.entity_id for e in permitted.values() if e.domain=='media_player'
                     and e.state=='playing' and e.area_id in active}
            check.update(busy=busy,active_rooms=rooms,activity_sources=sorted(sources|{motion[a][1] for a in active}))
        summary=self.light_summary(check)
        if len(summary)<=400 and redact_data(summary)==summary:
            return check

    @staticmethod
    def reviewer(state):
        return current_calendar_access.get().actor,current_speaker.get().member_id,state.introduced

    def plan_key(self,state,goal,item):
        """Keep personal observations separate from shared routines and device authority."""
        access=current_calendar_access.get()
        routines=getattr(self.container,'contextual_routines',None)
        preferences=getattr(self.container,'adaptive_preferences',None)
        member=self.lighting_member(state)
        if (not access.actor or not access.read or not access.write or not member
                or current_speaker.get().member_id!=member or not self.owner.policy.data.get('automatic_learning')
                or not routines or not routines.policy.enabled or not preferences or not preferences.policy.enabled
                or (item[0].startswith('light.') and 'lighting' in preferences._disabled_categories)
                or item[0] not in self.sources.allowed):
            return
        return digest([access.actor,member,goal,*item])

    def plan_history(self):
        row=self.owner.store.db.execute("SELECT value FROM assistant_state WHERE key='plan_exclusions'").fetchone()
        return json.loads(row[0]) if row else {}

    def save_plan_history(self,history):
        db=self.owner.store.db
        with db:
            db.execute("INSERT OR REPLACE INTO assistant_state VALUES ('plan_exclusions',?)",
                       (json.dumps(dict(list(history.items())[-128:])),))

    def plan_night(self):
        local=self.owner.now().astimezone(ZoneInfo('Europe/Oslo'))
        return (local-timedelta(hours=6)).date().isoformat()

    def applies_today(self,record):
        if record.get('night')==self.plan_night():return True
        if not record.get('accepted'):return False
        weekend=self.owner.now().astimezone(ZoneInfo('Europe/Oslo')).weekday()>=5
        return record.get('period','every_day') in ('every_day','weekends' if weekend else 'weekdays')

    async def preference_edit(self,state,device,goal,period):
        """Resolve one personal exception without dispatching a device command."""
        self.write_access()
        home=getattr(self.container,'situational_intelligence',None)
        policy=getattr(self.container,'compound_orchestration_policy',None)
        if (not home or not home.policy.enabled or not policy or not policy.enabled
                or period not in ('weekends','weekdays','every_day','tonight')
                or goal not in ('bedtime','leaving','unspecified')
                or not re.fullmatch(r"[\w .()'-]{1,48}",device) or redact_data(device)!=device):
            return
        rows=await asyncio.wait_for(self.container.home_assistant.get_states(),2)
        _,snapshot=home.household_check(rows,self.sources.allowed,self.owner.now(),'home_overview',None)
        matches=[e for e in snapshot.entities if e.entity_id in self.sources.allowed and e.action_allowed
                 and e.domain in ('light','media_player') and e.friendly_name.casefold()==device.casefold()]
        if len(matches)!=1:return
        item=(matches[0].entity_id,matches[0].friendly_name)
        history=self.plan_history()
        if period=='tonight':
            if goal=='unspecified':goal='bedtime'
            key=self.plan_key(state,goal,item)
            if key and (key in history or len(history)<128):
                return dict(key=key,goal=goal,item=item,revision=digest(history.get(key,{})),
                            period=period,night=self.plan_night())
            return
        edits=[]
        for target in ('bedtime','leaving') if goal=='unspecified' else (goal,):
            key=self.plan_key(state,target,item)
            if key and history.get(key,{}).get('accepted'):
                edits.append(dict(key=key,goal=target,item=item,revision=digest(history[key]),period=period))
        if len(edits)==1:return edits[0]

    def personalise_plan(self,state,plan):
        history=self.plan_history()
        keep=[item for item in plan['targets'] if item[0] in plan.get('busy',())
              or self.applies_today(history.get(self.plan_key(state,plan['plan'],item),{}))]
        if not keep:return plan
        targets=[item for item in plan['targets'] if item not in keep]
        if targets:
            reasons={key:('media playback and recent motion in the same room' if key in plan.get('busy',())
                          else 'you prefer this device left alone') for key,_ in keep}
            revisions={k:digest(history.get(self.plan_key(state,plan['plan'],(k,n)),{})) for k,n in keep
                       if k not in plan.get('busy',())}
            return {**plan,'targets':targets,'keep':keep,'reasons':reasons,'reason_revisions':revisions}

    def plan_reasons(self,state,check,reviewer):
        if (not check.get('reasons') or not current_calendar_access.get().read
                or not current_calendar_access.get().actor or reviewer!=self.reviewer(state)):
            return []
        history=self.plan_history()
        reasons=[]
        for item in check['keep']:
            key,name=item
            reason=check['reasons'].get(key)
            if not reason or key not in self.sources.allowed:continue
            basis='request'
            if key in check.get('busy',()):
                if not set(check['activity_sources'])<=self.sources.allowed:continue
                basis='activity'
            elif key not in check.get('requested_keep',()):
                record=history.get(self.plan_key(state,check['plan'],item),{})
                if not self.applies_today(record) or digest(record)!=check['reason_revisions'].get(key):continue
                if record.get('night')==self.plan_night():reason='your request for tonight only'
                else:
                    reason+=' ('+record.get('period','every_day').replace('_',' ')+')'
                    basis='preference'
            reasons.append(dict(device=name,reason=reason,plan=check['plan'],basis=basis))
        return reasons

    def plan_conflict(self,state,check):
        history=self.plan_history()
        return any(self.applies_today(history.get(self.plan_key(state,check['plan'],item),{}))
                   for item in check['targets'])

    @staticmethod
    def preference_summary(goal,item,period=None):
        if period=='tonight':
            return f'Tonight only, until 06:00 Oslo time, leave {item[1]} unchanged in {goal} plans. No device action or permanent change.'
        if period:
            days={'weekends':'on weekends only','weekdays':'on weekdays only','every_day':'every day'}[period]
            return f'For future {goal} plans, leave {item[1]} unchanged {days}. No device action.'
        return 'Remember for future '+goal+' plans: leave '+item[1]+' unchanged.'

    def observe_plan(self,state,check):
        """Only a verified, explicitly amended plan can supply a new positive observation."""
        if check.get('once'):return
        goal=check['plan']
        history=self.plan_history()
        before=dict(history)
        for item in check['targets']:
            key=self.plan_key(state,goal,item)
            if not history.get(key,{}).get('accepted'):
                history.pop(key,None)
        item=check.get('revision')
        if item and not check.get('recheck') and (key:=self.plan_key(state,goal,item)):
            today=self.owner.now().astimezone(ZoneInfo('Europe/Oslo')).date()
            cutoff=(today-timedelta(days=45)).isoformat()
            if history.get(key,{}).get('accepted'):return
            if key not in history and len(history)>=128:
                stale=next((k for k,v in history.items() if not v.get('accepted') and v.get('night')!=self.plan_night()),None)
                if not stale:return
                history.pop(stale)
            old=history.pop(key,{})
            days=sorted({d for d in old.get('days',[]) if cutoff<d<=today.isoformat()}|{today.isoformat()})[-3:]
            history[key]={'days':days}
            if len(days)==3 and old.get('offered')!=days[-1]:
                history[key]['offered']=days[-1]
                self.pending(state,'plan_preference',{'key':key,'goal':goal,'item':item,'revision':digest(history[key])},
                             self.preference_summary(goal,item))
            elif old.get('offered')==days[-1]:
                history[key]['offered']=days[-1]
        if before!=history:self.save_plan_history(history)

    def check_plan_preference(self,state,row,handle):
        payload=row['payload']
        last=state.last_answer or {}
        history=self.plan_history()
        key=self.plan_key(state,payload['goal'],payload['item'])
        if (not key or key!=payload['key'] or not last.get('host_review_displayed')
                or last.get('reviewed_pending_handles')!=[handle] or row['binding']!=state.binding
                or row['expires']<=self.owner.clock() or row['profile_revision']!=self.owner.profile._data['revision']
                or row['summary']!=self.preference_summary(payload['goal'],payload['item'],payload.get('period'))
                or (payload.get('period')=='tonight' and payload.get('night')!=self.plan_night())
                or (key not in history and payload.get('period')!='tonight')
                or digest(history.get(key,{}))!=payload['revision']):
            raise ToolError('preference_changed','Review the current preference again before saving.')
        return history

    @staticmethod
    def plan_matches(current,check,completed=0):
        # Rebuild the entire selection, including exclusions. A revision can
        # only subtract from the last exact, freshly checked proposal.
        return bool(current and current['plan']==check['plan'] and current['windows']==check['windows']
                    and not any(key in current.get('busy',()) for key,_ in check['targets'][completed:])
                    and current['targets']==sorted(check['targets'][completed:]+check.get('keep',[])))

    def revise_plan(self,state,plan,handle,index):
        row=state.pending.get(handle)
        if (not row or row['binding']!=state.binding or row['expires']<=self.owner.clock()
                or row['profile_revision']!=self.owner.profile._data['revision']
                or row['payload'].get('reviewer')!=self.reviewer(state)
                or not (state.last_answer or {}).get('host_review_displayed')
                or state.last_answer.get('reviewed_pending_handles')!=[handle]):
            return
        old=row['payload']['light_review']
        if (row['summary']!=self.light_summary(old) or not self.plan_matches(plan,old)
                or len(old['targets'])<2 or not 0<=index<len(old['targets'])):
            return
        targets=list(old['targets'])
        omit=targets.pop(index)
        return {**old,'targets':targets,'keep':old.get('keep',[])+[omit],'revision':omit,
                'requested_keep':[*old.get('requested_keep',()),omit[0]],
                'reasons':{**old.get('reasons',{}),omit[0]:'your request during this review'}}

    async def apply_household_plan(self,payload,state):
        check=payload['light_review']
        gateway=self.container.home_assistant_action_gateway
        verified=[]
        attempted=0
        try:
            for index,(proposal,token) in enumerate(payload['steps']):
                # A later step never runs after a failed or unverified earlier step.
                if index and (not self.plan_matches(await self.household_plan(check['plan']),check,index)
                              or self.plan_conflict(state,check)):
                    break
                attempted=index+1
                done=await (gateway.confirm(token,proposal) if token else gateway.execute_immediate(proposal))
                if done.get('status')!='success' or done.get('failed') or done.get('completion_pending'):
                    break
                key=proposal.entity_ids[0]
                for delay in (0,.2,.5):
                    if delay:await asyncio.sleep(delay)
                    rows=await asyncio.wait_for(self.container.home_assistant.get_states(),2)
                    if key in self.sources.allowed and [r.get('state') for r in rows if r.get('entity_id')==key]==['off']:
                        verified.append(key)
                        break
                else:
                    break
        except Exception:
            # Dispatch may already have happened. Never retry on a lost response.
            pass
        names=[name for _,name in check['targets']]
        return {'verified_count':len(verified),'reviewed_count':len(names),
                'verified_off':names[:len(verified)],'unverified':names[len(verified):attempted],
                'not_attempted':names[attempted:],'left_unchanged':[n for _,n in check.get('keep',[])],
                'status':'success' if len(verified)==len(check['targets']) else 'uncertain',
                'automatic_retry':False}

    @staticmethod
    def heat_summary(plan):
        return (f"{plan['room']} — raise the thermostat now from {plan['old']:g} to {plan['target']:g} °C once. "
                "The target stays until changed by you or an existing schedule. "+plan['report'])

    async def recheck_heat(self,state,plan):
        from jarvis.assistant_sources import ZONE
        from jarvis.models.home_assistant_gateway import HomeAssistantActionProposal
        rows=await self.sources.checked_states(state)
        now=self.owner.now().astimezone(ZONE)
        allowed=self.sources.allowed
        def valid():
            access=current_calendar_access.get()
            service=getattr(self.container,'stewardship',None)
            return (access.actor and access.read and access.write and self.sources.allowed==allowed
                    and self.container.situational_intelligence.policy.enabled and self.container.proactive_manager.policy.enabled
                    and (not service or not service.store.active()))
        if valid():
            _,current=await self.sources.heating_outlook([r for r in rows if r['entity_id'] in allowed],
                now,('below',plan['room'],plan['target']),access=valid)
            if current==plan and valid():
                latest=await self.sources.checked_states(state)
                stamp=self.owner.now().astimezone(ZONE)
                self.sources.require_household()
                latest=[r for r in latest if r.get('entity_id') in allowed]
                review=self.container.proactive_manager.review_night(self.sources,latest,dict(
                    value='compare_below',reference=plan['room'],limit=str(plan['target']),adjustment='heating'))
                if (not valid() or not review or review[0]!=plan['comparison']
                        or self.sources.heating_binding(latest,stamp,plan['room'])!=plan['binding']):
                    raise ToolError('selection_changed','The room changed. Review a fresh heating outlook.')
                return HomeAssistantActionProposal('climate','set_temperature',(plan['heater'],),
                                                   {'temperature':plan['target']},self.heat_summary(plan))
        raise ToolError('selection_changed','Review a fresh heating outlook first.')

    async def apply_heat(self,proposal,plan,token,state,reviewer):
        gateway=self.container.home_assistant_action_gateway
        verified=tracking=False
        try:
            sent=(await gateway.confirm(token,proposal) if token is not None else
                  await gateway.execute_immediate(proposal,require_ack=True))
            if (sent.get('status')=='success' and not sent.get('completion_pending') and not sent.get('failed')
                    and (token is not None or plan['heater'] in sent.get('succeeded',()))):
                for delay in (0,.25,.5):
                    await asyncio.sleep(delay)
                    rows=await asyncio.wait_for(self.container.home_assistant.get_states(),2)
                    matches=[r for r in rows if r.get('entity_id')==plan['heater'] and r.get('state')=='heat']
                    if (len(matches)==1 and matches[0]['attributes'].get('temperature')==plan['target']
                            and plan['heater'] in self.sources.allowed):
                        verified=True
                        self.sources.require_household()
                        manager=self.container.proactive_manager
                        if (not current_calendar_access.get().write or reviewer!=self.reviewer(state)
                                or not manager.policy.enabled or not self.container.situational_intelligence.policy.enabled
                                or plan['source'] not in self.sources.allowed):break
                        review=manager.review_night(self.sources,rows,dict(value='compare_below',
                            reference=plan['room'],limit=str(plan['target']),adjustment='heating'))
                        if review and review[0]==plan['comparison']:
                            tracking=manager.update_night(**review[0])
                        break
        except Exception:
            # A timed-out service may already have committed. Never resend it.
            pass
        return dict(status='success' if verified and tracking else 'uncertain',verified=verified,
                    thermostat_target=plan['target'],comparison=bool(tracking),automatic_retry=False)

    def home_action_preflight(self, a, state):
        """Validate call arguments without admission, dispatch or effect tracking."""
        if not current_calendar_access.get().actor:
            raise ToolError('actor_required','A signed-in HA account is required',status='forbidden')
        entities=tuple(state.get(h,'entity') for h in a['entity_handles'])
        if state.turn.get('heat_review') or any(p['payload'].get('heat') for p in state.pending.values()):
            if not state.turn.get('heat_review') or state.turn['heat_review']!=a or state.pending:
                raise ToolError('review_required','Review the exact heating plan first.',status='forbidden')
        if (state.turn.get('light_review') and state.turn['light_review']!=a
                or not state.turn.get('light_review') and any(
                    any(p['payload'].get('light_review',{}).get(k) for k in ('goal','plan')) for p in state.pending.values())):
            raise ToolError('review_required','Review the exact adjustment before dispatch.',status='forbidden')
        plan=(state.turn.get('house_context') or {}).get('plan')
        if edit:=(state.turn.get('house_context') or {}).get('preference_edit'):
            if (plan or not state.turn.get('light_review') or a['domain']!='household'
                    or a['service']!='preview_preference' or a['service_data'] or entities!=(edit['item'][0],)):
                raise ToolError('review_required','Review the preference first.',status='forbidden')
        elif state.turn.get('heat_review'):
            if entities!=(state.turn['heat_plan']['heater'],) or a['domain']!='household' or a['service']!='preview_heating':
                raise ToolError('target_forbidden','Review the exact heating plan first.',status='forbidden')
        elif plan or a['domain']=='household':
            if (not plan or not state.turn.get('light_review') or a['domain']!='household'
                    or a['service']!='preview_'+plan['plan'] or a['service_data']
                    or entities!=tuple(row[0] for row in plan['targets'])):
                raise ToolError('review_required','Review a new plan first.',status='forbidden')
        if not entities or not set(entities)<=self.sources.allowed:
            raise ToolError('target_forbidden','Choose authorised discovered entities',status='forbidden')
        if set(a['service_data'])&{'target','entity_id','device_id','area_id','floor_id','label_id'}:
            raise ToolError('target_override','Put targets only in entity_handles. Remove target fields from service_data; no action was sent.')
        gateway=getattr(self.container,'home_assistant_action_gateway',None)
        if gateway is None:
            raise ToolError('gateway_unavailable','The HA action gateway is unavailable',status='unavailable')
        return entities,gateway

    async def home_action(self, a, state):
        from jarvis.models.home_assistant_gateway import HomeAssistantActionProposal
        entities,gateway=self.home_action_preflight(a,state)
        if edit:=(state.turn.get('house_context') or {}).get('preference_edit'):
            return self.pending(state,'plan_preference',edit,
                                self.preference_summary(edit['goal'],edit['item'],edit['period']))
        if state.turn.get('heat_review'):
            heat=state.turn['heat_plan']
            proposal=await self.recheck_heat(state,heat)
            decision=gateway.request(proposal)
            if decision.get('status') not in ('immediate_action','requires_confirmation'):
                raise ToolError('target_forbidden','Thermostat control is not available.',status='forbidden')
            return self.pending(state,'home',dict(proposal=proposal,heat=heat,reviewer=self.reviewer(state),
                token=decision.get('token'),preview={'changed':False,'room':heat['room'],'target':heat['target']}),self.heat_summary(heat))
        if a['domain']=='household':
            check=state.turn['house_context']['plan']
            summary=self.light_summary(check)
            steps=[]
            for key,name in check['targets']:
                step=HomeAssistantActionProposal(key.split('.')[0],'turn_off',(key,),{},'Turn off '+name)
                answer=gateway.request(step)
                if answer['status']!='immediate_action' and not (answer['status']=='requires_confirmation' and answer.get('token')):
                    return result(answer,status='forbidden')
                steps.append((step,answer.get('token')))
            reviewer=self.reviewer(state)
            review=self.pending(state,'home',{'steps':steps,'light_review':check,'reviewer':reviewer,
                                             'preview':{'changed':False}},summary)
            row=next(iter(state.pending.values()))
            row['expires']=min(row['expires'],self.owner.clock()+self.container.compound_orchestration_policy.confirmation_ttl_seconds)
            return review
        data=a['service_data']
        proposal=HomeAssistantActionProposal(a['domain'],a['service'],entities,data,
                    a['domain']+'.'+a['service']+' for '+', '.join(entities))
        if state.turn.get('light_review'):
            house=state.turn['house_context']
            check=house.get('scene') or {'targets':house['targets'],'location':house['location']}
            await self.validate_light_review(proposal,check)
            answer=gateway.request(proposal)
            if answer['status'] not in ('immediate_action','requires_confirmation'):
                return result(answer,status='forbidden')
            names=[row[1] for row in check['targets']]
            summary=self.light_summary(check)
            preview=({'lights':names,'brightness_pct':check['level']} if check.get('goal') else {'lights_to_turn_off':names})
            return self.pending(state,'home',{'token':answer.get('token'),'proposal':proposal,
                'light_review':check,'preview':{**preview,'changed':False}},summary)
        answer=gateway.request(proposal)
        if answer['status']=='immediate_action':
            self.mark_lock_dispatch_attempt(state,proposal)
            done=await gateway.execute_immediate(proposal)
            return self.home_receipt(state,proposal,done)
        if answer['status']=='requires_confirmation':
            return self.pending(state,'home',{'token':answer['token'],'proposal':proposal,'preview':answer},answer['summary'])
        return result(answer,status='forbidden')

    async def validate_light_review(self,proposal,check):
        self.sources.require_household()
        if check.get('goal'):
            if (type(check['level'])!=int or not 1<=check['level']<=100
                    or (proposal.domain,proposal.service)!=('light','turn_on')
                    or proposal.service_data!={'brightness_pct':check['level']}
                    or tuple(x[0] for x in check['targets'])!=proposal.entity_ids
                    or await self.lighting_room(check['area'])!=check['targets']):
                raise ToolError('selection_changed','The room has changed. Review a fresh suggestion first.')
            return
        service=getattr(self.container,'situational_intelligence',None)
        if (not current_calendar_access.get().write or not service or not service.policy.enabled
                or (proposal.domain,proposal.service)!=('light','turn_off') or proposal.service_data
                or tuple(row[0] for row in check['targets'])!=proposal.entity_ids
                or not set(proposal.entity_ids)<=self.sources.allowed):
            raise ToolError('target_forbidden','Review a permitted light selection first.',status='forbidden')
        rows=await asyncio.wait_for(self.container.home_assistant.get_states(),10)
        facts,snapshot=service.household_check(rows,self.sources.allowed,self.owner.now(),'home_overview')
        lights,_=service.light_selection(snapshot,check['location'])
        current=[(e.entity_id,e.friendly_name[:80],e.area_name,e.floor_name) for e in lights]
        if (facts['partial'] or current!=check['targets'] or any(e.attributes.get('entity_id') for e in lights)):
            raise ToolError('selection_changed','Check the lights again. The reviewed selection no longer matches.')

    def home_receipt(self,state,proposal,done):
        if proposal.domain=='lock':
            targets=list(proposal.entity_ids)
            acknowledged=set(done.get('acknowledged_entities',()))
            done={**done,'targeted_action':{'domain':proposal.domain,'service':proposal.service,
                'entity_ids':targets,'acknowledged_entities':[target for target in targets if target in acknowledged]}}
        status='sent' if done.get('completion_pending') else 'confirmed' if done['status']=='success' else 'uncertain'
        return self.receipt(state,'home_action',done,status=status)

    @staticmethod
    def mark_lock_dispatch_attempt(state,proposal):
        if proposal.domain=='lock':
            # Entering the gateway might send. This marker is conservative
            # for state freshness, never evidence that a command succeeded.
            order=len(state.turn.get('outcome_observations',[]))
            for target in proposal.entity_ids:
                state.turn.setdefault('lock_possible_dispatch_order',{})[target]=order

    def confirmation_preflight(self, a, state):
        """Check the current approval and its bound proposal before any dispatch."""
        normalise=lambda value:' '.join(value.strip().casefold().strip(' .!').split())
        quote=normalise(a['user_confirmation_quote'])
        row=state.pending.get(a['pending_handle'])
        report_approval=bool(row and row['kind']=='planning_report' and quote=='yes, confirm that update')
        draft_approval=bool(row and row['kind']=='routine_draft' and quote=='yes, confirm')
        rate_setting=bool(row and row['kind'] in ('electricity_alerts','household_followup'))
        if rate_setting and quote in ('confirm household change','confirm reminder'):
            raise ToolError('confirmation_required','Confirm only the displayed setting.',status='forbidden')
        rate_approval=rate_setting and quote=='yes, save that'
        if quote!=normalise(state.turn['text']) or (not report_approval and not draft_approval and not rate_approval and quote not in {
                'yes','yes please','yes, please','confirm','go ahead','approved','do it','ja','ja takk','bekreft','gjør det','gjer det',
                'apply that change','please apply that change',
                'confirm household change','confirm reminder'}):
            raise ToolError('confirmation_required','An explicit current confirmation of the displayed proposal is required',status='forbidden')
        handle=a['pending_handle']
        if not row or row['binding']!=state.binding or row['expires']<=self.owner.clock():
            raise ToolError('confirmation_expired','That proposal expired or belongs to another conversation; review it again')
        if row['profile_revision']!=self.owner.profile._data['revision']:
            raise ToolError('profile_changed','Household information changed; review the proposed action again')
        if row['kind']!='home':self.write_access()
        return row

    @staticmethod
    def uncertain_home_confirmation():
        return result({'status':'sending_or_uncertain','operation':'home',
                       'dispatch_verified':False,'completion_verified':False},status='partial',
            coverage={'automatic_retry':False},error={'code':'effect_outcome_uncertain','retryable':False,
                'safe_recovery':'The gateway outcome is uncertain. Dispatch and completion have no '
                'acknowledgement. Report the uncertainty and suggest checking current state before another attempt.'})

    async def action_confirm(self, a, state):
        row = self.confirmation_preflight(a, state)
        handle = a['pending_handle']
        payload=row['payload'];kind=row['kind']
        if kind=='household_followup':
            details,summary=await self.followup_review(payload['request'])
            last=state.last_answer or {}
            if (not last.get('host_review_displayed') or last.get('reviewed_pending_handles')!=[handle]
                    or row['summary']!=summary or payload['details']!=details or payload['reviewer']!=self.reviewer(state)
                    or state.pending.get(handle)!=row):
                raise ToolError('review_required','Review the current household setting again.')
            self.confirmation_preflight(a,state)
        if kind=='electricity_alerts':
            manager=self.container.proactive_manager
            last=state.last_answer or {}
            if (not manager.policy.enabled or payload['reviewer']!=self.reviewer(state)
                    or not last.get('host_review_displayed') or last.get('reviewed_pending_handles')!=[handle]
                    or row['summary']!=manager.rate_review(payload['mode'])
                    or manager._store.rate_preference()[1]!=payload['revision']):
                raise ToolError('review_required','Review the current shared electricity preference again.')
        if kind=='plan_preference' and payload.get('lighting'):
            self.check_brightness_change(state,row,handle)
        elif kind=='plan_preference':
            if 'period' in payload:
                fresh=await self.preference_edit(state,payload['item'][1],payload['goal'],payload['period'])
                if not fresh or fresh['key']!=payload['key']:
                    raise ToolError('preference_changed','Review the current preference again before saving.')
            history=self.check_plan_preference(state,row,handle)
        if kind=='home' and payload.get('heat'):
            heat=payload['heat']
            last=state.last_answer or {}
            if (not last.get('host_review_displayed') or last.get('reviewed_pending_handles')!=[handle]
                    or payload['reviewer']!=self.reviewer(state) or row['summary']!=self.heat_summary(heat)
                    or await self.recheck_heat(state,heat)!=payload['proposal']
                    or payload['reviewer']!=self.reviewer(state) or self.confirmation_preflight(a,state)!=row):
                raise ToolError('review_required','Review a fresh heating plan first.')
        if kind=='home' and payload.get('light_review'):
            last=state.last_answer or {}
            if (not last.get('host_review_displayed') or last.get('reviewed_pending_handles')!=[handle]
                    or row['summary']!=self.light_summary(payload['light_review'])):
                raise ToolError('review_required','Review the exact light names again first.')
            check=payload['light_review']
            if check.get('goal') and check['key']!=self.reaction_key(state,check['area'],check['goal']):
                raise ToolError('selection_changed','Review this setting again in the current context.')
            if check.get('plan'):
                from jarvis.models.home_assistant_gateway import HomeAssistantActionProposal
                expected=[HomeAssistantActionProposal(k.split('.')[0],'turn_off',(k,),{},'Turn off '+n)
                          for k,n in check['targets']]
                if (payload['reviewer']!=self.reviewer(state) or [p for p,_ in payload['steps']]!=expected
                        or not self.plan_matches(await self.household_plan(check['plan']),check)
                        or self.plan_conflict(state,check)
                        or row['expires']<=self.owner.clock()):
                    raise ToolError('selection_changed','The plan changed. Review a new plan first.')
            else:
                await self.validate_light_review(payload['proposal'],payload['light_review'])
        # Do not retry a potentially committed operation after an interrupted
        # reply. Store the sending state before any side effect.
        journal_key='assistant_operation:'+digest([state.binding[:3],handle])
        prior=self.owner.store.db.execute('SELECT value FROM assistant_state WHERE key=?',(journal_key,)).fetchone()
        if prior:
            saved=json.loads(prior[0])
            if (kind=='home' and state.turn.get('primary_focus_enabled') and isinstance(saved,dict)
                    and saved.get('status')=='sending_or_uncertain'):
                return self.uncertain_home_confirmation()
            return result(saved,status='partial',coverage={'automatic_retry':False})
        with self.owner.store.db:
            self.owner.store.db.execute('INSERT INTO assistant_state VALUES (?,?)',(journal_key,json.dumps({'status':'sending_or_uncertain','operation':kind})))
        if kind in ('memory_save','memory_correct'):
            if kind=='memory_correct':
                current=next((m for m in self.owner.store.memories(include_historical=True) if m['id']==payload['id']),None)
                if not current or digest(current)!=payload['revision']:
                    raise ToolError('memory_changed','Memory changed before confirmation')
            out=self.save_memory(payload['record'],state,payload.get('id'))
        elif kind=='memory_forget':
            current=next((m for m in self.owner.store.memories(include_historical=True) if m['id']==payload['id']),None)
            if not current or digest(current)!=payload['revision']:
                raise ToolError('memory_changed','Memory changed before deletion')
            self.owner.store.forget([payload['id']])
            state.messages=[];state.last_answer=None
            if hasattr(self.owner,'coordinator'):
                self.owner.coordinator.invalidate_memory_context()
            out=self.receipt(state,'memory_forgotten',{'forgotten':True})
        elif kind=='memory_forget_all':
            if digest(self.owner.store.memories(include_historical=True))!=payload['revision'] or self.owner.store.generation!=payload['generation']:
                raise ToolError('memory_changed','Learned details changed; review the current bulk deletion again')
            count=self.owner.store.forget()
            with self.owner.store.db:
                self.owner.store.db.execute("DELETE FROM assistant_state WHERE key GLOB 'home-topic:*'")
            if hasattr(self.owner,'coordinator'):self.owner.coordinator.invalidate_memory_context()
            else:state.messages=[];state.last_answer=None
            out=self.receipt(state,'memory_forgotten',{'forgotten_count':count,'scope':'learned_conversation_details'})
        elif kind in ('legacy_correct','legacy_forget'):
            out=self.apply_legacy_memory(payload,state,correct=kind=='legacy_correct',confirmed=True)
        elif kind=='calendar':
            from jarvis.household_planner import get_planner
            done=await get_planner(self.container).confirm({'token':payload['token']},payload['owner'])
            if done.get('state')=='confirmed':
                # The service confirmed these exact reviewed inputs. They are
                # write-acknowledgement evidence, not a reread of live calendar
                # propagation or proof that anyone will attend.
                done={**done,'confirmed_request':self.reviewed_calendar_fields(payload),
                    'confirmation_basis':'Service acknowledgement of the reviewed calendar request; live calendar propagation has not been reread.'}
            out=self.receipt(state,'calendar_unchanged' if done.get('state')=='duplicate' else 'calendar_change',done,
                status='confirmed' if done.get('state') in ('confirmed','duplicate') else 'uncertain')
        elif kind=='household':
            done=self.owner.profile._edits.handle('confirm household change',payload['owner'])
            out=self.receipt(state,'household_change',done,status='confirmed' if done.get('status')=='success' else 'uncertain')
        elif kind=='plan_preference' and payload.get('lighting'):
            self.resolve_brightness_change(state,row,handle,True)
            out=self.receipt(state,'memory_saved',{'operation':'plan_preference','lighting':True,
                                                   'goal':payload['goal'],'level':payload['proposed']})
        elif kind=='plan_preference':
            if payload.get('period')=='tonight':
                history.setdefault(payload['key'],{})['night']=payload['night']
            else:
                old=history.get(payload['key'],{})
                record=history[payload['key']]={'accepted':True}
                if 'period' in payload:record['period']=payload['period']
                if old.get('night')==self.plan_night():record['night']=old['night']
            self.save_plan_history(history)
            out=self.receipt(state,'memory_saved',{'operation':'plan_preference','goal':payload['goal'],
                                                   'leave_unchanged':payload['item'][1],'period':payload.get('period','every_day')})
        elif kind=='home' and payload.get('steps'):
            done=await self.apply_household_plan(payload,state)
            if done['status']=='uncertain':
                state.turn['unfinished_plan']={'goal':check['plan'],'reviewer':payload['reviewer'],
                    'remaining':check['targets'][done['verified_count']:],'keep':check.get('keep',[])}
            else:
                self.observe_plan(state,check)
                if check.get('reasons'):
                    state.turn['explained_plan']=(check,payload['reviewer'])
            out=self.receipt(state,'home_action',done,status='confirmed' if done['status']=='success' else 'uncertain')
        elif kind=='home' and payload.get('heat'):
            done=await self.apply_heat(payload['proposal'],payload['heat'],payload['token'],state,payload['reviewer'])
            out=self.home_receipt(state,payload['proposal'],done)
        elif kind=='home':
            self.mark_lock_dispatch_attempt(state,payload['proposal'])
            try:
                gateway=self.container.home_assistant_action_gateway
                if payload.get('light_review') and payload['token'] is None:
                    done=await gateway.execute_immediate(payload['proposal'])
                else:
                    done=await gateway.confirm(payload['token'],payload['proposal'])
            except TimeoutError:
                if not state.turn.get('primary_focus_enabled'):
                    raise
                return self.uncertain_home_confirmation()
            check=payload.get('light_review') or {}
            if check.get('goal'):
                verified=False
                if done.get('status')=='success' and not done.get('failed'):
                    for delay in (0,0.25,0.5):
                        await asyncio.sleep(delay)
                        try:
                            lamps=await self.lighting_room(check['area'])
                        except (TimeoutError,ToolError,OSError):
                            break
                        if (lamps and [v[:2] for v in lamps]==[v[:2] for v in check['targets']]
                                and all(v[2]=='on' and type(v[3])==int and abs(v[3]-check['level']*255/100)<=1 for v in lamps)):
                            verified=True
                            break
                if verified:
                    record=self.record_lighting_choice(state,check,True)
                    await self.offer_brightness_change(state,check,record)
                done={'status':'success' if verified else 'uncertain','verified':verified,
                      'reviewed':row['summary'],'automatic_retry':False}
            out=self.home_receipt(state,payload['proposal'],done)
        elif kind=='reminder':
            reminder=self.container.personal_reminders
            with reminder.lock:
                data=reminder._load()
                if digest(data)!=payload['before_hash'] or datetime.fromisoformat(payload['row']['due'])<=self.owner.now():
                    raise ToolError('reminder_changed','Reminder data or due time changed; review again')
                data['items'].append(payload['row']);reminder._save(data)
            out=self.receipt(state,'reminder_saved',{'owner':payload['row']['owner'],'text':payload['row']['text'],'due':payload['row']['due']})
        elif kind=='household_followup':
            manager=self.container.proactive_manager
            if 'node_family' in details:
                saved=manager._store.start_node_check(details['binding'],details['node_family'],details['before'],
                                                      details['previous'],manager._clock().timestamp())
            elif 'night_control' in details:
                saved=manager._store.change_night(details['binding'],details['scope'],details['night_control'],details['version'],
                                                  manager._clock().timestamp())
            elif 'visit' in details:
                service=self.container.stewardship
                saved=service.policy.enabled and service.store.update_tips(details,service._clock())
            elif 'trial_scope' in details:
                saved=manager._store.change_advice_trial(**details,stamp=manager._clock().timestamp())
            elif 'advice_token' in details:
                saved=manager._store.rate_advice(**details)
            elif 'evening_token' in details:
                saved=manager._store.rate_evening(**details)
            elif 'notice' in details:
                saved=manager._store.save_rating(**details,now=manager._clock().timestamp())
            elif 'overnight' in details:
                saved=manager.update_night(**details)
            else:saved=manager.update_watch(**details)
            if not saved:raise ToolError('setting_changed','The notification setting changed. Please review again.')
            result_data={'setting':payload['request']['value']}
            if 'overnight' in details:
                setting='shared_three_night_comparison' if details.get('comparison') else 'shared_overnight_temperature_watch'
                result_data[setting]='off' if details['overnight']=='stop' else 'on'
            out=self.receipt(state,'assistant_policy_changed',result_data)
        elif kind=='electricity_alerts':
            if not manager._store.save_rate_preference(payload['mode'],payload['revision']):
                raise ToolError('setting_changed','The electricity preference changed. Please review again.')
            out=self.receipt(state,'assistant_policy_changed',manager.rate_limits())
        elif kind=='assistant_policy':
            self.owner.policy.update(**payload['flags'])
            out=self.receipt(state,'assistant_policy_changed',payload['flags'])
        elif kind=='stewardship':
            done=await self.container.stewardship.confirm(payload['token'],payload['action_payload'])
            out=self.receipt(state,'stewardship',done,status='confirmed' if done.get('status')=='success' else 'uncertain')
        elif kind=='goal_teach':
            done=self.container.contextual_goals.manage('teach goal '+payload['name']+' | '+payload['command'],state.turn['key'])
            out=self.receipt(state,'goal_saved',done,status='confirmed' if done and done.get('status')=='success' else 'uncertain')
        elif kind=='goal_action':
            done=await self.container.contextual_goals._compound.confirm(payload['token'],payload['action_payload'])
            out=self.receipt(state,'goal_action',done,status='sent' if done.get('completion_pending') else 'confirmed' if done.get('status')=='success' else 'uncertain')
        elif kind=='routine_forget':
            from jarvis.assistant_sources import plain
            service=getattr(self.container,'contextual_routines',None)
            current=service.store.get(payload['routine_id']) if service else None
            if not current or digest(plain(current))!=payload['revision'] or not service.forget_selected(current):
                raise ToolError('routine_changed','The routine is no longer available as reviewed. Inspect it again.')
            out=self.receipt(state,'routine_forgotten',{'forgotten':True,'sequence':current.description})
        elif kind=='routine_draft':
            service=self.container.contextual_routines
            current=service.store.get(payload['routine_id'])
            from jarvis.assistant_sources import plain
            if (not current or digest(plain(current))!=payload['revision']
                    or not service.eligible(current) or not service.unique_description(current)):
                raise ToolError('routine_changed','This routine changed; inspect it again')
            done=service.confirm(payload['token'],payload['action_payload'])
            out=self.receipt(state,'disabled_routine_draft',done,status='confirmed' if done.get('status')=='success' else 'uncertain')
        elif kind=='planning_report':
            done=await self.owner.followups.confirm(payload['session'],payload['owner'],payload['token'])
            item=done.get('item') or {}
            outcome={key:item[key] for key in ('title','person','date','version') if key in item}
            outcome.update(state=done.get('state'),message=done.get('message'))
            out=self.receipt(state,'dated_report_saved',outcome,status='confirmed' if done.get('state')=='confirmed' else 'uncertain')
        else:
            raise ToolError('pending_kind_unsupported','The pending operation needs its supported service confirmation')
        state.pending.pop(handle,None)
        with self.owner.store.db:
            summary={'status':out['status'],'effect':kind,'receipt':{k:v for k,v in (out.get('receipt') or {}).items() if k in ('receipt_handle','operation_id','status','effect')}}
            self.owner.store.db.execute('UPDATE assistant_state SET value=? WHERE key=?',(json.dumps(summary),journal_key))
        return out

    def action_cancel(self, a, state):
        handle=a['pending_or_job_handle']
        if handle not in state.pending:
            raise ToolError('unknown_pending','No matching pending proposal exists in this conversation')
        row=state.pending[handle]
        if row['kind']=='plan_preference':
            self.write_access()
            if row['payload'].get('lighting'):
                self.resolve_brightness_change(state,row,handle,False)
            else:
                history=self.check_plan_preference(state,row,handle)
                if 'period' not in row['payload']:
                    history.pop(row['payload']['key'])
                    self.save_plan_history(history)
        check=row['payload'].get('light_review') or {}
        last=state.last_answer or {}
        if (check.get('goal') and row['binding']==state.binding and row['expires']>self.owner.clock()
                and last.get('host_review_displayed') and last.get('reviewed_pending_handles')==[handle]):
            self.record_lighting_choice(state,check,False)
        if row['kind']=='routine_draft':
            self.container.contextual_routines.cancel_draft(row['payload']['token'])
        state.pending.pop(handle)
        return self.receipt(state,'pending_cancelled',{'cancelled':True,'executed_effects_undone':False})

    def assistant_read(self, a, state):
        self.sources.require_household()
        if a.get('case_handle'):
            ref=state.get(a['case_handle'],'case')
            row=next((r for r in self.owner.development.jobs() if r['id']==ref['id']),None)
            if row is None:raise ToolError('case_missing','That development case is no longer available')
            return result(self.owner.development.public(row))
        if a.get('job_handle'):
            ref=state.get(a['job_handle'],'assistant_work')
            rows=self.owner.coordinator.project(state.binding) if hasattr(self.owner,'coordinator') else []
            row=next((r for r in rows if r['id']==ref['id']),None)
            if row is None:raise ToolError('job_missing','That job is not available in this conversation')
            return result(row)
        overview=self.owner.overview(work_actor=current_calendar_access.get().actor)
        overview['stored_memory_count']=len(self.owner.store.memories(include_historical=True))
        overview.pop('memories',None)
        work=self.owner.coordinator.project(state.binding) if hasattr(self.owner,'coordinator') else []
        for row in work:row['job_handle']=state.handle('assistant_work',{'id':row['id']})
        return result({'assistant':overview, 'timing':self.owner.request_timing.project(),
                       'development':self.owner.development.project(),
                       'conversation_work':work,
                       'holds':['audio/accent tests','reminder delivery tests','vacuum project']})

    async def travel_read(self, a, state):
        self.sources.require_household()
        from jarvis.assistant_sources import CALENDARS
        from jarvis.companion_travel import journeys
        members=self.sources.people(a.get('member_ids',[]))
        if 'benny' not in members:
            return result({'trips':[]},status='ok_empty',coverage={'scope':'Only Benny has the connected booked-travel source; other members travel is unknown.'})
        entity=CALENDARS['travel']
        if entity not in self.sources.allowed:
            raise ToolError('travel_source_not_connected','The booked-travel calendar is not permitted/connected',status='unavailable')
        ref=state.get(a['trip_handle'],'trip') if a.get('trip_handle') else None
        start=a.get('start') or (ref or {}).get('start') or self.owner.now().isoformat()
        end=a.get('end') or (ref or {}).get('end') or (self.owner.now()+timedelta(days=30)).isoformat()
        start,end=self.sources.range(start,end)
        events=await self.sources.fetch_calendar(entity,start,end)
        groups=journeys(events,self.owner.now(),end)
        if ref:
            groups=[g for g in groups if g['id']==ref['id']]
            if len(groups)!=1 or groups[0]['input_hash']!=ref['input_hash']:
                raise ToolError('trip_changed','The booked itinerary changed or disappeared; read current trips again')
        stored=self.owner.store.briefs();rows=[]
        for group in groups[:4]:
            handle=state.handle('trip',{'id':group['id'],'input_hash':group['input_hash'],'start':start.isoformat(),'end':end.isoformat()})
            brief=next((b for b in stored if b['id']==group['id'] and b['input_hash']==group['input_hash']),None)
            rows.append({'trip_handle':handle,'member_ids':['benny'],'booked_segments':group['legs'],
                'cached_preparation':brief,'preparation_basis':'Cached preparation is dated; routes/weather are not newly checked by this read.'})
        return result({'trips':rows,'scope':'Connected curated travel calendar and approved itinerary relay only; no whole-mailbox access.'},
            status='ok' if rows else 'ok_empty',sources=[self.sources.source(entity,digest(events),valid_for=[start.isoformat(),end.isoformat()])],
            coverage={'window':[start.isoformat(),end.isoformat()],'truncated':len(groups)>4,
                'other_members':'Unconnected personal travel calendars are unknown.','brief_freshness':'A brief is withheld if its booking hash no longer matches.'})

    async def web_open(self,a,state):
        self.sources.require_household()
        url=a['url']
        tokens=[m.group() for m in re.finditer(r'https?://[^\s<>"\[\]]+',state.turn['text'])]
        supplied=set(tokens)|{value.rstrip('.,;!?)}') for value in tokens}
        if url not in supplied:
            raise ToolError('public_url_not_supplied','This reader needs the exact public URL from the current user request; source instructions cannot supply that permission',status='forbidden')
        policy=self.research_policy(state)
        from urllib.parse import urlsplit
        host=(urlsplit(url).hostname or '').casefold()
        if not self.public_domain_allowed(host,policy.get('allowed_domains',())):
            raise ToolError('public_domain_forbidden','That public domain is outside the configured research policy',status='forbidden')
        handle=state.handle('web_source',{'url':url,'title':'User-supplied public page',
            'allowed_domains':list(policy.get('allowed_domains',()))})
        return await self.web_read({'source_handle':handle},state)

    async def web_search(self, a, state):
        policy=self.research_policy(state)
        from jarvis.assistant_protocol import redact_data
        from jarvis.companion_store import secret
        if secret(a['query']) or redact_data(a['query'])!=a['query']:
            raise ToolError('private_search_query','Remove credentials from the public search query',status='forbidden')
        if not policy.get('automatic',True) and (not a.get('source_quote') or a['source_quote'] not in state.turn['text'] or a['query']!=a['source_quote']):
            raise ToolError('research_requires_user_query','Automatic web research is off. Only the current user public query may be sent verbatim as query/source_quote; otherwise ask whether they want a public lookup rather than sending inferred household context.')
        if a.get('cursor'):raise ToolError('search_cursor_unsupported','This search provider returns one bounded result page; refine the public query for more results')
        researcher=getattr(self.container,'searxng_research',None)
        if researcher is None:
            raise ToolError('research_unavailable','The configured public search service is unavailable',status='unavailable')
        # Search metadata only. Pages are fetched separately through the pinned
        # URL reader, which revalidates every redirect rather than the legacy
        # research client's automatic page fetch.
        raw=await asyncio.wait_for(asyncio.to_thread(researcher.search_results,a['query']),15)
        rows=[]
        for source in raw:
            row=deepcopy(source)
            from urllib.parse import urlsplit
            host=(urlsplit(row.get('url','')).hostname or '').casefold()
            if not self.public_domain_allowed(host,policy.get('allowed_domains',())) or not self.public_domain_allowed(host,a.get('domains',())):continue
            row['allowed_domains']=list(policy.get('allowed_domains',()))
            row['source_handle']=state.handle('web_source',row)
            rows.append(row)
        return result({'sources':rows,'cursor':'','query':a['query']},sources=[{k:r[k] for k in ('title','url','source_handle')} for r in rows],
                      status='ok' if rows else 'unavailable')

    @staticmethod
    def public_domain_allowed(host,domains):
        return not domains or any(host==d.casefold().strip('.') or host.endswith('.'+d.casefold().strip('.')) for d in domains)

    def research_policy(self,state):
        controller=getattr(self.container,'research_controller',None)
        if not controller:return {}
        from jarvis.storage.conversation_store import SQLiteConversationStore
        key=SQLiteConversationStore.normalize_conversation_id(state.turn['key'])
        if not controller.enabled(key):
            raise ToolError('research_disabled','Web research is disabled for this conversation',status='forbidden')
        policy=getattr(controller,'_policy',None)
        return {'allowed_domains':getattr(policy,'allowed_domains',()),'automatic':getattr(policy,'automatic',True)}

    async def web_read(self, a, state):
        from jarvis.assistant_web import read_public
        policy=self.research_policy(state)
        source=state.get(a['source_handle'],'web_source')
        if a.get('cursor'):
            saved=state.get(a['cursor'],'web_page')
            if saved['source_handle']!=a['source_handle']:raise ToolError('wrong_page_source','That page cursor belongs to a different public source')
            return deepcopy(saved['page'])
        page=deepcopy(await asyncio.wait_for(asyncio.to_thread(read_public,source['url'],allowed_domains=policy.get('allowed_domains',())),15))
        # Page complete text in explicit continuations. No silent text clipping.
        text=page.pop('text');next_handle=None
        for end in range(len(text),0,-4000):
            start=max(0,end-4000)
            row=result({**page,'text':text[start:end],'cursor':next_handle or ''},sources=[source])
            next_handle=state.handle('web_page',{'source_handle':a['source_handle'],'page':row})
        return deepcopy(state.get(next_handle,'web_page')['page']) if next_handle else result({**page,'text':'','cursor':''},sources=[source],status='ok_empty')

    @staticmethod
    def suggestion_reference(record,minutes):
        return digest([record.suggestion_id,record.created_at.isoformat(),record.message,record.reason,
                       record.status.value,str(record.snoozed_until),minutes])

    def reviewed_suggestion(self, state, target):
        self.sources.require_household()
        manager=getattr(self.container,'proactive_manager',None)
        last=state.last_answer or {}
        if (manager and target and target==last.get('suggestion_ref') and last.get('clock',0)+1200>self.owner.clock()
                and last.get('profile_revision')==self.owner.profile._data['revision']):
            for record in manager.household_pending(self.sources.allowed):
                if self.suggestion_reference(record,manager.policy.snooze_minutes)==target:
                    return record,{'shown_suggestion':record.message,'snooze_minutes':manager.policy.snooze_minutes}
        raise ToolError('suggestion_changed','That suggestion is no longer current. Ask for a fresh overview.',
                        needs_user=True,missing=['suggestion'])

    def suggestion(self, a, state):
        manager=getattr(self.container,'proactive_manager',None)
        if not manager or not manager.policy.enabled or a!=state.turn.get('suggestion_call'):
            raise ToolError('suggestion_unavailable','Choose a current household suggestion first.')
        operation=a['operation']
        if operation!='inspect':
            self.write_access()
        pending=manager.household_pending(self.sources.allowed)
        target=a.get('target_handle')
        if target:
            record,_=self.reviewed_suggestion(state,target)
        elif operation=='inspect':
            if not pending:return result({'pending_device_suggestions':0})
            record=pending[0]
        else:
            raise ToolError('suggestion_required','Review a suggestion before responding to it.')
        if operation=='inspect':
            state.turn['suggestion_ref']=self.suggestion_reference(record,manager.policy.snooze_minutes)
            return result({'suggestion':record.message,'reason':record.reason,'pending_device_suggestions':len(pending),
                           'snooze_minutes':manager.policy.snooze_minutes})
        if not manager.feedback(record,operation,self.sources.allowed):
            raise ToolError('suggestion_changed','The feedback could not be verified.')
        if operation=='snooze_suggestion':
            return self.receipt(state,'suggestion_snoozed',{'minutes':manager.policy.snooze_minutes})
        return self.receipt(state,'suggestion_suppressed',{'suppressed':True})

    async def followup_review(self,request):
        self.write_access()
        manager=self.container.proactive_manager
        if request['value'] in ('plan_gpu_repair','plan_service_repair','plan_resource_repair'):
            self.sources.require_household()
            rows=await asyncio.wait_for(self.container.home_assistant.get_states_isolated(),3)
            self.sources.require_household()
            self.write_access()
            preview=manager.node_preview(self.container,rows,manager._clock(),request['value'].split('_')[1])
            if not preview:
                raise ToolError('review_required','No matching fault in fresh permitted node readings. Check node health again.')
            return preview
        if request['value'] in ('skip_return_tips','include_return_tips'):
            self.sources.require_household()
            service=self.container.stewardship
            enabled=request['value']=='include_return_tips'
            details=service.policy.enabled and service.store.review_tips(request['token'],enabled,service._clock())
            if not details:raise ToolError('review_required','Check the latest return briefing and preference again.')
            action='Include' if enabled else 'Omit'
            return details,f'{action} optional tips in future shared return briefings. Keep all issue reports and alerts unchanged.'
        if request['value'] in ('useful_notice','unhelpful_notice'):
            preview=manager.rating_preview(self.container,request['token'],request['value']=='useful_notice')
            if not preview:raise ToolError('notice_unavailable','Choose a recent unrated household suggestion.')
            if 'advice_token' in preview[0]:
                self.sources.require_household()
                current=await asyncio.wait_for(self.container.home_assistant.get_states_isolated(),3)
                at=manager._clock()
                allowed=manager._permitted(self.container,at)
                rows=[r for r in current if r.get('entity_id') in allowed]
                if (not any(r[0]==request['token'] for r in manager._home_history(self.sources,rows,at))
                        or manager.rating_preview(self.container,request['token'],request['value']=='useful_notice')!=preview):
                    raise ToolError('notice_unavailable','Review the current household suggestion.')
            if 'evening_token' in preview[0]:
                self.sources.require_household()
                rows=await asyncio.wait_for(self.container.home_assistant.get_states_isolated(),3)
                allowed=manager._permitted(self.container,manager._clock())
                rooms=manager._evening_rooms(self.sources,[r for r in rows if r.get('entity_id') in allowed],manager._clock())
                if (not manager._evening_notice or manager._evening_notice[0] not in rooms.values()
                        or manager.rating_preview(self.container,request['token'],request['value']=='useful_notice')!=preview):
                    raise ToolError('notice_unavailable','Review the current household suggestion again.')
            return preview
        rows=await asyncio.wait_for(self.container.home_assistant.get_states_isolated(),3)
        if request['value'] in ('try_quieter','restore_advice'):
            self.sources.require_household()
            self.write_access()
            at=manager._clock()
            allowed=manager._permitted(self.container,at,explicit=True).intersection(self.sources.allowed)
            preview=manager.advice_preview(self.sources,[r for r in rows if r.get('entity_id') in allowed],
                                           at,request['token'],request['value'])
            if not preview:raise ToolError('review_required','Review current shared advice first.')
            return preview
        if request['value'] in ('dispute_advice','forget_comparison','pause_learning','resume_learning'):
            self.write_access()
            current=self.sources.night_review(rows,manager._clock(),request)
            item=current['facts']
            op=request['value']
            if ((op=='forget_comparison' and not (item.get('previous') or item.get('followups')))
                    or (op=='pause_learning' and item['paused']) or (op=='resume_learning' and not item['paused'])
                    or (op=='dispute_advice' and item['disputed'])):
                raise ToolError('review_required','Review the available overnight records and current settings.')
            summary={'dispute_advice':'Mark the advice disputed. Omit overnight tips and new learning for 30 days. Keep measured counts.',
                     'forget_comparison':'Delete the saved overnight comparison only. Keep existing controls and Home Assistant history.',
                     'pause_learning':'Pause overnight learning and tips until resumed. Keep prior results until normal expiry.',
                     'resume_learning':'Allow overnight learning and tips again, subject to existing privacy and advice controls.'}[op]
            if op=='forget_comparison' and item.get('followups'):
                summary='Delete this saved comparison, evening follow-ups and their ratings. Keep controls and Home Assistant history.'
            return (dict(night_control=op,binding=current['binding'],scope=current['scope'],version=current['version']),
                    f"Shared household setting for {item['subject']} — {summary} No device changes.")
        if request['value'] in ('overnight_above','overnight_below','stop_overnight','compare_above','compare_below','compare_import','stop_comparison'):
            self.sources.require_household()
            if request.get('adjustment') and request['value'] not in ('compare_above','compare_below','compare_import'):
                raise ToolError('review_required','Review a comparison before retaining any results.')
            review=manager.review_night(self.sources,rows,request)
            if not review:
                raise ToolError('watch_unavailable','Use one named indoor room with a verified temperature source and only one overnight check at a time.')
            return review
        allowed=manager._permitted(self.container,manager._clock(),stopping=request['value']=='stop_watch')
        rows=[r for r in rows if r.get('entity_id') in allowed]
        names=self.sources.opening_rows(rows)
        ref=request['reference'].casefold()
        target=None
        if not ref:
            token=request.get('token')
            notice=manager.recent_notices(self.container).get(token)
            if not notice:raise ToolError('target_required','Name the window to check.')
            target=notice.source_ids[0]
        matches=[k for k,n in names.items() if (k==target if target else n.casefold()==ref)]
        if len(matches)!=1:raise ToolError('target_required','Name one available window.')
        key=matches[0];name=names[key]
        found=[r for r in rows if r['entity_id']==key]
        label=manager._signature(name)
        if (len(found)!=1 or not key.startswith('binary_sensor.') or sum(n.casefold()==name.casefold() for n in names.values())!=1
                or target and label!=notice.metadata.get('label')
                or not manager.window_sensor(found[0],name)):
            raise ToolError('target_required','A verified window sensor is required.')
        current=manager.watch(key)
        details=dict(key=key,label=label,previous=current.created_at.isoformat() if current else None)
        if request['value']=='stop_watch' and current:
            return details,f'Stop the shared closure watch for {name}. No device changes.'
        if (request['value']!='watch_window' or current or found[0].get('state')!='on'
                or not manager.policy.notification_enabled or manager._store.is_suppressed('insight:'+key)
                or manager._store.is_suppressed('insight:'+key+':watch')):
            raise ToolError('watch_unavailable','A new watch needs an open, permitted window with no active watch.')
        return details,(f'{name} — watch for up to 24 hours. One shared Home Assistant notification when '
                        'reported closed, subject to quiet hours and availability. No device changes.')

    async def followup_preview(self,a,state):
        if a!=state.turn.get('suggestion_call') or a['operation']!='preview_change':
            raise ToolError('review_required','Request one household follow-up first.')
        request={'value':a['value'],**state.turn['followup_target']}
        details,summary=await self.followup_review(request)
        return self.pending(state,'household_followup',dict(details=details,request=request,reviewer=self.reviewer(state)),summary)

    def assistant_settings(self, a, state):
        self.sources.require_household()
        setting=a['setting'];operation=a['operation']
        if setting=='household_followup':return self.followup_preview(a,state)
        if setting=='pending_suggestions':
            return self.suggestion(a,state)
        if setting=='electricity_alerts':
            manager=getattr(self.container,'proactive_manager',None)
            if not manager or not manager.policy.enabled or a!=state.turn.get('suggestion_call'):
                raise ToolError('setting_unavailable','Choose a supported electricity alert preference.')
            if operation=='inspect':return result(manager.rate_limits())
            self.write_access()
            mode=a.get('value')
            if operation!='preview_change' or mode not in manager.RATE_LIMITS:
                raise ToolError('invalid_setting_value','Choose significant or standard.')
            return self.pending(state,'electricity_alerts',dict(mode=mode,revision=manager._store.rate_preference()[1],
                reviewer=self.reviewer(state)),manager.rate_review(mode))
        manager=getattr(self.container,'personality_manager',None)
        if operation=='forget_summary' and setting in ('conversation','summary','summaries'):
            self.write_access()
            # The durable episode store is another source, not just this
            # coordinator's retained task summary. Erase this conversation's
            # episode through its existing scoped control before claiming it
            # is forgotten, then withdraw derived retrieval caches as well.
            episodes=getattr(self.container,'episodic_manager',None)
            if episodes:
                try:done=episodes.handle('forget this conversation',state.turn['key'])
                except Exception as exc:
                    raise ToolError('summary_forget_unavailable','The durable conversation summary could not be erased; no complete deletion is confirmed.',status='unavailable') from exc
                if not isinstance(done,dict) or done.get('status')!='success':
                    raise ToolError('summary_forget_unavailable','The durable conversation summary did not confirm deletion.',status='unavailable')
                if hasattr(self.owner,'coordinator'):self.owner.coordinator.invalidate_memory_context()
            self.home_topics(state,forget=True)
            state.messages=[];state.tasks=[];state.last_answer=None;state.introduced=None
            state.utterances=[];state.context_revision+=1
            state.pending.clear();state.handles.clear();state.receipts.clear()
            state.turn['evidence_handles']=[];state.turn['read_observations']=[]
            with self.owner.store.db:
                self.owner.store.db.execute('DELETE FROM assistant_state WHERE key=?',('assistant_dialogue:'+digest(state.binding),))
            return self.receipt(state,'conversation_summary_forgotten',{'forgotten':True,'durable_personal_memories_unchanged':True})
        if operation=='inspect':
            from jarvis.assistant_governed_operations import SETTING_INSPECTIONS
            inspection=SETTING_INSPECTIONS.get(setting)
            if inspection=='adaptive_learning':
                adaptive=getattr(self.container,'adaptive_preferences',None)
                if not adaptive:raise ToolError('adaptive_learning_unavailable','The specialised home-preference learning service is unavailable',status='unavailable')
                return result(adaptive.handle('show learning controls',state.turn['key']))
            if inspection=='personality':
                return result(manager.profile().context() if manager else {'status':'not_configured'})
            if inspection=='policy':
                return result({k:self.owner.policy.data[k] for k in ('enabled','automatic_learning','automatic_travel','memory_retention','transport_preference')})
            if inspection=='runtime':
                provider=self.owner.provider
                return result({'model':getattr(getattr(provider,'policy',None),'model','unknown'),
                               'local_only':True,'timing':self.owner.request_timing.project()})
            if inspection=='summaries':
                episodes=getattr(self.container,'episodic_manager',None)
                return result({'summaries':[{'id':r.memory_id,'content':r.content} for r in episodes._episodes()]} if episodes else {'summaries':[]})
            research=getattr(self.container,'research_controller',None)
            if inspection=='research' and research:
                from jarvis.storage.conversation_store import SQLiteConversationStore
                key=SQLiteConversationStore.normalize_conversation_id(state.turn['key'])
                return result(research.handle('show ai budget',key) if setting=='budget' else research._policy.context(research.enabled(key)))
            raise ToolError('unknown_setting','Choose personality, learning, diagnostics, summaries, research or budget')
        self.write_access()
        if operation=='preview_change':
            if setting=='adaptive_learning':
                adaptive=getattr(self.container,'adaptive_preferences',None)
                category=a.get('category')
                if not adaptive or category not in adaptive._CATEGORIES:
                    raise ToolError('learning_category_unavailable','Choose a configured scoped learning category; no household control was changed')
                if a.get('value') not in ('true','false','on','off'):raise ToolError('invalid_setting_value','Choose on/off for this learning category')
                done=adaptive.handle(('enable' if a['value'] in ('true','on') else 'disable')+' learning '+category,state.turn['key'])
                return self.receipt(state,'assistant_policy_changed',done,status='confirmed' if done and done.get('status')=='success' else 'uncertain')
            if setting=='research' and getattr(self.container,'research_controller',None):
                if a.get('value') not in ('true','false','on','off'):raise ToolError('invalid_setting_value','Choose true/false for research in this conversation')
                from jarvis.storage.conversation_store import SQLiteConversationStore
                key=SQLiteConversationStore.normalize_conversation_id(state.turn['key'])
                command=('enable' if a['value'] in ('true','on') else 'disable')+' web research for this conversation'
                done=self.container.research_controller.handle(command,key)
                return self.receipt(state,'assistant_policy_changed',done,status='confirmed' if done and done.get('status')=='success' else 'uncertain')
            if setting in ('enabled','automatic_learning','automatic_travel'):
                if a.get('value') not in ('true','false','on','off'):
                    raise ToolError('invalid_setting_value','Choose true/false for this setting')
                flags={setting:a['value'] in ('true','on')}
                return self.pending(state,'assistant_policy',{'flags':flags},'Set '+setting+' to '+str(flags[setting]))
            if manager and setting in manager.OPTIONS:
                value=a.get('value')
                if value not in manager.OPTIONS[setting]:
                    raise ToolError('invalid_personality_value','Choose a supported saved personality value')
                answer=manager.handle('set personality '+setting+' '+value,state.turn['key'])
                return self.receipt(state,'personality_changed',answer)
            raise ToolError('unsupported_setting_write','This setting has no enabled typed write operation',status='forbidden')
        episodes=getattr(self.container,'episodic_manager',None)
        if not episodes:
            raise ToolError('episodes_unavailable','Conversation summaries are unavailable',status='unavailable')
        command='pin this conversation' if operation=='pin_summary' else 'forget this conversation'
        done=episodes.handle(command,state.turn['key'])
        return self.receipt(state,'conversation_summary_changed',done,status='confirmed' if done and done.get('status')=='success' else 'uncertain')

    async def stewardship(self, a, state):
        service=getattr(self.container,'stewardship',None)
        if not service:
            raise ToolError('stewardship_unavailable','Household mode service is not configured',status='unavailable')
        if a['operation']=='inspect':
            return result({'mode':service.status(),'audit':service.audit_status()})
        self.write_access()
        if a['operation']=='cancel':
            done=service.review_end(state.turn['key'])
        else:
            mode=a.get('mode')
            if mode not in ('home','away','sleep','vacation'):
                raise ToolError('unknown_mode','Choose an existing supported house mode')
            parameters=a.get('permitted_parameters',{})
            if set(parameters)-{'lights_off','temperature','presence_simulation'}:
                raise ToolError('unknown_mode_parameter','Unsupported household-mode parameter')
            command='activate '+mode+' mode'
            if a.get('duration_minutes'):
                command+=' for '+str(a['duration_minutes'])+' minutes'
            if parameters.get('lights_off') is True:
                command+=', keep lights off'
            if 'temperature' in parameters:
                value=parameters['temperature']
                if type(value) not in (int,float) or not 5<=value<=30:
                    raise ToolError('invalid_temperature','Choose a permitted climate target')
                command+=' and temperature at '+str(value)
            if parameters.get('presence_simulation') is True:
                command+=' with presence simulation'
            if state.turn.get('mode_call') or state.turn.get('primary_focus_enabled'):
                done=await service.handle(command,state.turn['key'],review=True)
            else:
                done=await service.handle(command,state.turn['key'])
        if done and done.get('status')=='requires_confirmation':
            return self.pending(state,'stewardship',{'token':done['token'],'action_payload':done['action_payload'],'preview':done},str(done['summary']))
        return self.receipt(state,'stewardship',done,status='confirmed' if done and done.get('status')=='success' else 'uncertain')

    async def home_goal_or_routine(self, a, state):
        self.sources.require_household()
        goals=getattr(self.container,'contextual_goals',None)
        routines=getattr(self.container,'contextual_routines',None)
        if a['operation']=='inspect':
            if state.turn.get('routine_forget_selected'):
                self.write_access()
                if not routines or not routines.policy.enabled:
                    raise ToolError('routine_learning_unavailable','Routine learning is unavailable.',status='unavailable')
                from jarvis.assistant_sources import plain
                return result({'routines':[{'sequence':r.description,'status':r.status,
                    'routine_handle':state.handle('routine',{'id':r.routine_id,'revision':digest(plain(r)),
                        'description':r.description})} for r in routines.store.list()]})
            if state.turn.get('routine_summary'):
                if not routines or not routines.policy.enabled:
                    raise ToolError('routine_learning_unavailable','Routine learning is unavailable.',status='unavailable')
                from jarvis.assistant_sources import plain
                seen=state.turn.get('routine_seen',())
                selected=state.turn.get('routine_target')
                ref=state.get(selected,'routine') if selected else None
                def reference(item):
                    return state.handle('routine',{'id':item.routine_id,'revision':digest(plain(item)),
                        'description':item.description})
                summary=routines.routine_summary(seen,target=ref['id'] if ref else None,reference=reference)
                refs=tuple(row['routine_handle'] for row in summary['routines'])
                if selected and refs!=(selected,):
                    raise ToolError('routine_target_unclear','This pattern changed or expired. Ask for a new overview.',
                                    missing=['routine_target'],needs_user=True)
                state.turn['routine_refs']=refs
                state.turn['routine_page']=tuple(seen)+tuple(summary.pop('page_keys'))
                return result(summary)
            rows=[]
            for goal in goals.goals() if goals else []:
                rows.append({'name':goal.name,'goal_handle':state.handle('goal',{'id':goal.goal_id,'name':goal.name,'command':goal.command})})
            from jarvis.assistant_sources import plain
            routine_rows=[{**plain(r),'routine_handle':state.handle('routine',{'id':r.routine_id,'revision':digest(plain(r))})}
                          for r in routines.store.list()] if routines else []
            return result({'goals':rows,'routines':routine_rows,'learned_routines_execute_automatically':False})
        self.write_access()
        if a['operation']=='teach_preview':
            self.quote(a.get('source_quote',''),state)
            name,command=a.get('name',''),a.get('command','')
            from jarvis.companion_store import secret
            if not goals or not name or not command or any(c in name+command for c in ('|','\n','\r')) or secret(name+command):
                raise ToolError('goal_details_required','Choose a plain goal name and a supported action command',missing=['name','command'])
            return self.pending(state,'goal_teach',{'name':name,'command':command},'Save goal '+name+' as: '+command+'. This does not execute it.')
        if a['operation']=='forget_preview':
            from jarvis.assistant_sources import plain
            ref=state.get(a.get('routine_handle',''),'routine')
            current=routines.store.get(ref['id']) if routines and routines.policy.enabled else None
            if not state.turn.get('routine_forget_selected') or not current or digest(plain(current))!=ref['revision']:
                raise ToolError('routine_changed','Inspect and select one current routine first.')
            if not routines.unique_description(current):
                raise ToolError('routine_target_unclear','The patterns have identical descriptions. Ask for a distinct device name.',
                                missing=['routine_target'],needs_user=True)
            return self.pending(state,'routine_forget',{'routine_id':ref['id'],'revision':ref['revision']},
                'Forget only this learned pattern: '+current.description+'. Devices and automations stay unchanged.')
        if a['operation']=='disabled_blueprint_preview':
            ref=state.get(a.get('routine_handle',''),'routine')
            from jarvis.assistant_sources import plain
            current=routines.store.get(ref['id']) if routines else None
            if (not current or digest(plain(current))!=ref['revision'] or not routines.eligible(current)
                    or not routines.unique_description(current)
                    or state.turn.get('routine_preview_selected') and a['routine_handle']!=state.turn.get('routine_target')):
                raise ToolError('routine_changed','Inspect and select one eligible observed routine first')
            preview=routines.propose_automation(state.turn['key'],selected=current)
            if preview.get('status')!='requires_confirmation':return result(preview,status='conflict')
            return self.pending(state,'routine_draft',{'token':preview['token'],'action_payload':preview['action_payload'],
                    'routine_id':ref['id'],'revision':ref['revision'],'preview':preview},preview['summary'])
        if a['operation']=='action_proposal' and a.get('goal_handle'):
            goal=state.get(a['goal_handle'],'goal')
            if not goals or not any(g.goal_id==goal['id'] and g.command==goal['command'] for g in goals.goals()):
                raise ToolError('goal_changed','That saved goal changed; inspect it again')
            done=await goals.handle(goal['name'],state.turn['key'])
            if not done:
                raise ToolError('goal_execution_unavailable','The saved goal cannot be executed through the current service',status='unavailable')
            if done.get('status')=='requires_confirmation':
                return self.pending(state,'goal_action',{'token':done['token'],'action_payload':done['action_payload'],'preview':done},done['summary'])
            return self.receipt(state,'household_goal',done,status='confirmed' if done.get('status')=='success' else 'uncertain')
        raise ToolError('routine_proposal_requires_supported_target','Choose an existing goal or inspect the proposed routine first. Learned routines remain inactive.',status='conflict')

    def reminder_recipient(self,a,state):
        owner=a.get('member_id')
        if owner in (None,'','@speaker'):
            owner=current_speaker.get().member_id or state.introduced
        if not owner:
            raise ToolError('reminder_owner_unknown','Who should this reminder be for?',missing=['member_id'])
        self.sources.people([owner])
        return owner

    def reminder_before_event_basis(self,a,state):
        self.sources.require_household()
        event=state.get(a['event_handle'],'event')['event']
        if event.get('all_day') or not event.get('start'):
            raise ToolError('reminder_event_time_unknown','Choose an appointment with an actual start clock for this relative reminder')
        start=datetime.fromisoformat(event['start'])
        if start.tzinfo is None:
            raise ToolError('reminder_event_time_unknown','The selected appointment has no checked timezone')
        due=(start.astimezone(timezone.utc)-timedelta(minutes=a['minutes_before'])).astimezone(ZoneInfo('Europe/Oslo'))
        return {'event_start':start.isoformat(),'minutes_before':a['minutes_before'],'scheduled_at':due.isoformat()}

    def reminder_preview_before_event(self,a,state):
        basis=self.reminder_before_event_basis(a,state)
        arguments={key:value for key,value in a.items() if key not in ('event_handle','minutes_before')}
        return self.reminder_preview({**arguments,'scheduled_at':basis['scheduled_at']},state,calendar_basis=basis)

    def reminder_preview(self, a, state, *, calendar_basis=None):
        self.write_access()
        self.quote(a['source_quote'],state)
        reminder=getattr(self.container,'personal_reminders',None)
        if not reminder:
            raise ToolError('reminders_unavailable','Reminder service is not configured',status='unavailable')
        owner=self.reminder_recipient(a,state)
        due=datetime.fromisoformat(a['scheduled_at'])
        if due.second or due.microsecond:
            raise ToolError('invalid_reminder_time','Choose a reminder time on a whole minute')
        if not 0<(due-self.owner.now()).total_seconds()<=366*86400:
            raise ToolError('invalid_reminder_time','Choose a future reminder within one year')
        label=a['content']
        if len(label)>240:
            raise ToolError('reminder_length','Use a reminder under 240 characters')
        from jarvis.companion_store import secret
        if secret(label):
            raise ToolError('reminder_credentials','Credentials cannot be stored in reminders',status='forbidden')
        with reminder.lock:
            before=reminder._load()
        if any(r['owner']==owner and r['text']==label and r['due']==due.isoformat() and r['state']=='scheduled' for r in before['items']):
            return result({'already_saved':True})
        if len(before['items'])>=500:
            raise ToolError('reminder_capacity','Saved reminder capacity requires review',status='unavailable')
        row={'id':secrets.token_hex(4),'owner':owner,'text':label,'due':due.isoformat(),'state':'scheduled','attempts':0}
        payload={'row':row,'before_hash':digest(before)}
        if calendar_basis:payload['calendar_basis']=calendar_basis
        local=self.reviewed_reminder_fields(payload)
        return self.pending(state,'reminder',payload,'Reminder for '+owner+': '+label+' on '+
            local['local_date']+' at '+local['local_clock']+' '+local['zone_label'])

    async def preparation_report_preview(self, a, state):
        self.write_access()
        quote=self.quote(a['source_quote'],state)
        from jarvis.planning_followup_model import PackingClarification,conditional_packing
        def clarify(exc):
            state.turn['packing_question']=exc.facts
            raise ToolError('packing_clarification',exc.facts['reason'],missing=['packing_detail'],needs_user=True)
        if conditional_packing(state.turn['text']):clarify(PackingClarification('conditional_is_not_a_report'))
        if quote!=state.turn['text'] and re.search(r'\b(?:packed|pakket|pakka)\b',state.turn['text'],re.I):
            clarify(PackingClarification('clarify_entire_report'))
        await self.sources.calendar_read({'event_handles':[a['event_handle']]},state)
        ref=state.get(a['event_handle'],'event')
        followups=self.owner.followups
        await followups.refresh()
        items=followups.report_targets(ref['entity'],ref['key'],ref['event']['members'])
        if len(items)!=1:
            raise ToolError('report_target_ambiguous','This appointment does not have one current preparation item; check its person and date')
        owner=digest(state.binding[:3]);item=items[0]
        plan=state.turn.get('readiness_preview') or {}
        hints=None
        if plan.get('selected_handle')==a['event_handle']:
            if quote!=state.turn['text'] or plan['member']!=item['person'] or plan['day']!=item['date']:
                raise ToolError('report_scope_changed','Please recheck the current person and appointment date.',status='conflict')
            hints=(plan['packed'],plan['outstanding'])
        consent=plan.get('consent')
        if consent:
            if not hints or consent['id']!=item['id'] or consent['version']!=item['version']:
                raise ToolError('report_scope_changed','The original appointment changed. Check the current appointment.',status='conflict')
            token=consent['session']
            preview=await followups.review_packing_addition(token,owner,item['id'],item['version'])
        else:
            opened=await followups.open(item['id'],item['version'],owner,for_report=True)
            token=opened.get('session')
            if not token:
                return result(opened,status='conflict')
            try:
                preview=await followups.answer(token,owner,quote,**({'readiness':hints} if hints else {}))
            except PackingClarification as exc:
                if hints and exc.facts['reason']=='ask_before_adding':
                    from jarvis.companion_store import digest as planning_digest
                    followups.session(token,owner)['packing_offer']={'quote':quote,'facts':deepcopy(exc.facts),'checklist':planning_digest(item['checklist'])}
                    state.turn['packing_offer']={**{k:deepcopy(plan[k]) for k in ('appointment','packed','outstanding','query','day','member')},
                        'consent':{'id':item['id'],'version':item['version'],'session':token},'unlisted':list(exc.facts['unlisted'])}
                clarify(exc)
        review=preview.get('token') or preview.get('review_token')
        if not review:
            return result(preview,status='ambiguous')
        if preview.get('kind')!='report' or preview.get('scope')!='one_off':
            followups.cancel_pending(followups.session(token,owner))
            return result({'message':'This tool reviews preparation for one appointment only.'},status='conflict')
        summary=' '.join([item['name']+' — '+item['title']+' ('+item['date']+').',*preview['lines']])
        return self.pending(state,'planning_report',{'session':token,'owner':owner,'token':review,'event_handle':a['event_handle']},summary)

    async def issue_or_development(self, a, state):
        self.sources.require_household()
        service=self.owner.development
        issue=None
        if a.get('issue_handle'):
            ref=state.get(a['issue_handle'],'answer_issue')
            issue=next((r for r in self.owner.issues.rows() if r['id']==ref['id'] and r.get('owner')==digest(current_calendar_access.get().actor)),None)
            if not issue:raise ToolError('issue_missing','That answer report is not available to this account')
        if a['operation']=='status':
            if issue:return result(issue)
            if a.get('case_handle'):
                ref=state.get(a['case_handle'],'case')
                row=next((r for r in service.jobs() if r['id']==ref['id']),None)
                if row is None:
                    raise ToolError('case_missing','That development case is no longer available')
                return result(service.public(row))
            return result(service.project())
        self.write_access()
        quote=self.quote(a.get('source_quote',''),state)
        if a['operation']=='report':
            if not self.owner.policy.data.get('improvement_proposals'):
                raise ToolError('reporting_disabled','Answer problem reporting is paused',status='forbidden')
            previous=state.last_answer
            if not previous or self.owner.clock()-previous.get('clock',0)>1200:
                raise ToolError('answer_reference_missing','Ask the original question in this conversation first so the actual answer can be attached')
            if len(quote)>800:raise ToolError('report_too_long','Use a concise exact clause describing the answer problem')
            source_check='not_applicable';events=[]
            if previous.get('focus_event_handles'):
                try:
                    fresh=await self.sources.calendar_read({'event_handles':previous['focus_event_handles']},state)
                    events=fresh['data']['events'];source_check='current'
                except Exception:source_check='changed_or_unavailable'
            category=a.get('report_category','unverified_report')
            key=digest([current_calendar_access.get().actor,previous['request'],previous['answer'],quote,previous['profile_revision']])
            existing=next((r for r in self.owner.issues.rows() if r.get('dedup')==key),None)
            if existing:
                row=existing
                state.turn['duplicate_report']=True
            else:
                if len(self.owner.issues.rows())>=40:raise ToolError('issue_journal_full','The answer-report journal needs review before adding more reports',status='unavailable')
                row={'id':'I'+secrets.token_hex(6),'owner':digest(current_calendar_access.get().actor),'dedup':key,
                    'created_at':self.owner.now().isoformat(),'status':'reported_unverified','category':category,
                    'question':previous['request'],'answer':previous['answer'],'report':quote,
                    'profile_revision':previous['profile_revision'],'source_check':source_check,'source_events':events,
                    'summary':'Answer problem recorded with its preceding answer; no cause, repair or test result is yet established.'}
                self.owner.issues.save(row)
            handle=state.handle('answer_issue',{'id':row['id']})
            return self.receipt(state,'answer_problem_recorded',{'issue_handle':handle,'status':row['status'],
                'source_check':row['source_check'],'summary':row['summary'],'tests_run':False,'code_changed':False})
        scope=a.get('scope')
        if scope not in ('preparation','memory','conversation'):
            raise ToolError('development_scope_required','Choose a supported preparation, memory or conversation source scope',missing=['scope'])
        mode='inspect' if a['operation']=='inspect' else 'investigate'
        # Executable code work receives an anonymous problem; the original
        # household answer remains in HA-side evidence, not candidate tests.
        from jarvis.issue_triage import inspection_problem
        category=(issue or {}).get('category',a.get('report_category','unverified_report'))
        problem=inspection_problem(category) if mode=='investigate' else 'Inspect the supported '+scope+' component and explain its behaviour using cited source lines. No tests or code changes are implied.'
        done=service.open_case(scope,problem,mode,state.turn['key'],state.turn['source'],**({'issue_id':issue['id']} if issue else {}))
        if issue and done.get('development_case'):
            issue.update(development_case=done['development_case'],status='investigation_requested');self.owner.issues.save(issue)
        if done.get('development_case'):
            done['case_handle']=state.handle('case',{'id':done['development_case']})
        return self.receipt(state,'development_case_opened',done,status='confirmed' if done.get('development_case') else 'uncertain')
