"""Finite native tool registry, scoped references and data-only source results."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime
import inspect
import json
import math
from pathlib import Path
import re

from jarvis.assistant_primary_focus import standalone_reply
from jarvis.assistant_protocol import ToolError, result, validate, digest, redact_data
from jarvis.assistant_sources import SourceTools
from jarvis.calendar_context import current_calendar_access
from jarvis.documentation_catalog import DocumentationCatalog
from jarvis.household_speaker import current_speaker
from jarvis.assistant_request_plan import reply_language_instruction,reply_presentation_instruction,permitted_reply_types,progress

ASSETS = Path(__file__).with_name('assistant_assets')
DOCUMENTATION_READERS = ('docs_search', 'docs_read')


def function(name, description, props, required=()):
    return {'type':'function','function':{'name':name,'description':description,
            'parameters':{'type':'object','properties':props,'required':list(required),'additionalProperties':False}}}


class AssistantTools:
    READ_OPERATIONS={'assistant_settings':{'inspect'},'stewardship':{'inspect'},
        'home_goal_or_routine':{'inspect'},'issue_or_development':{'status'}}

    def is_source_read(self,name,arguments=None):
        """Typed read suboperations; this never interprets a user request."""
        if name in self.READ_OPERATIONS:
            return arguments is None or arguments.get('operation') in self.READ_OPERATIONS[name]
        return self.contracts.get(name,{}).get('effect')=='read' or name in {
            'calendar_weekday','calendar_period','calendar_date','calendar_upcoming','calendar_window','calendar_continue',
            'date_weekday','date_period','date_days_ahead','date_validate'}

    def required_outcome_work(self,name,arguments=None):
        from jarvis.assistant_outcomes import call_work_need
        return call_work_need(name,source_read=self.is_source_read(name,arguments),
            effect=self.contracts.get(name,{}).get('effect'),arguments=arguments)

    def __init__(self, owner, inference=None):
        self.owner = owner
        self.sources = SourceTools(owner,inference)
        data = json.loads((ASSETS/'tools.json').read_text(encoding='utf-8'))
        self.contracts = {t['function']['name']:t for t in data['tools']}
        self.definitions = {name:{'type':'function','function':deepcopy(t['function'])} for name,t in self.contracts.items()}
        text = {'type':'string','maxLength':500}
        handles = {'type':'array','items':{'type':'string','maxLength':512},'maxItems':30}
        self.definitions['finish'] = function('finish','Finish the current user turn with a natural Jarvis answer or one necessary clarification. Cite evidence handles used; only real receipts prove actions.',
            {'answer':{'type':'string','minLength':1,'maxLength':6000},'evidence_handles':handles,
             'receipt_handles':handles,'clarification':{'type':'boolean','description':'True when this reply asks the user for a necessary missing detail; retains the pending request for their next answer. False only when the current request is answered.'}},['answer'])
        self.definitions['finish']['function']['parameters']['properties']['answer']['description']='Use natural connected prose for everyday planning/preparation, not headings or bullet inventories. Keep complete grammatical sentences, including their verbs, when shortening; optional repeated dates/venues can be omitted. Preserve organiser restrictions and usual-venue qualifications. Unknown confirmation for an occurrence does not establish a different venue. Use a list/table when the user requests one.'
        self.definitions['assistant_context'] = function('assistant_context','Inspect retrieves the current conversation references, speaker and style. Repeating inspect before the context changes returns the same references. Use a returned reference with the relevant source or operation. Other operations introduce or clear a speaker for this chat, or read a returned page. Inspect supplies neither household plans nor proof of an action. Never authentication.',
            {'operation':{'type':'string','enum':['inspect','introduce','clear_identity','read_page']},
             'member_id':{'type':'string','maxLength':80},'source_quote':text,'page_handle':text},['operation'])
        self.definitions['introduce_speaker']=function('introduce_speaker','Set the conversational speaker from an affirmative current introduction such as Hi Jarvis, this is Benny speaking. Both named member_id and verbatim source_quote are required. This is relevance only, never authentication.',
            {'member_id':{'type':'string','maxLength':80},'source_quote':{'type':'string','minLength':1,'maxLength':500}},['member_id','source_quote'])
        self.definitions['clear_speaker']=function('clear_speaker','Clear the self-reported conversational speaker reference for this chat. No household facts are deleted.',{})
        self.definitions['finish']['function']['parameters']['properties']['basis']={'type':'string','enum':['general','household','current_sources','clarification']}
        self.definitions['finish']['function']['parameters']['properties']['focus_event_handles']=handles
        self.definitions['finish']['function']['parameters']['properties']['focus_member_ids']=handles
        self.definitions['finish']['function']['parameters']['properties']['pending_review_handles']=deepcopy(handles)
        self.definitions['finish']['function']['parameters']['properties']['pending_review_handles']['description']='Only pending_handle values returned by a needs_confirmation result. A statement_handle for a clarification is never a pending review; omit this field unless a real proposal exists.'
        from jarvis.providers.local_first_provider import ASSISTANT_EFFECTS
        self.definitions['finish']['function']['parameters']['properties']['effect_claim']={'type':'string','enum':ASSISTANT_EFFECTS}
        self.definitions['finish']['function']['parameters']['properties']['presentation']={'type':'string','enum':['none','shorten','translate','simplify','list','table'],
            'description':'Choose the CURRENT presentation request yourself: none is conversational prose; list/table only for an explicitly requested format; shorten/translate/simplify change the preceding reply. A shortening should normally halve it while preserving practical requirements and source qualifications.'}
        self.definitions['finish']['function']['parameters']['required']=['answer','presentation','clarification',
            'evidence_handles','focus_event_handles','focus_member_ids']
        self.definitions['finish']['function']['description']+=' The only final-answer transport: call alone for every turn, including general conversation. Select source/event/member references yourself. For a profile birthday or general answer use no appointment focus; for an appointment follow-up preserve its exact selected reference. presentation describes the current user request.'
        ranges=self.definitions['time_resolve']['function']['parameters']['properties']
        ranges['period']={'type':'string','enum':['today','tomorrow','this_week','next_week','this_weekend','next_weekend','next_weekday','weekday_this_week','following_week','explicit']}
        ranges['weekday']={'type':'integer','minimum':0,'maximum':6}
        ranges['timezone']['enum']=['Europe/Oslo']
        self.definitions['time_resolve']['function']['parameters']['required']=['original_phrase','timezone','period']
        self.definitions['time_resolve']['function']['description']='Authoritative calendar arithmetic. For relative dates choose period and weekday0=Monday..6=Sunday; next_weekday means strictly next occurrence. Return date_handle; no guessed date arithmetic. For explicit dates validate proposed_start/end.'
        self.definitions['calendar_search']['function']['parameters']['properties']['date_handle']={'type':'string','maxLength':512}
        self.definitions['calendar_search']['function']['parameters']['required']=[]
        self.definitions['calendar_search']['function']['description']='Read dated appointments. For relative dates use date_handle returned by time_resolve. Explicit offset-bearing start/end also accepted. Choose member_ids, then read returned event handles and usual activity kit.'
        self.definitions['calendar_read']['function']['description']='Reread appointments already discovered as event_handles. Includes current organiser notes, usual kit, venue and finish time for a selected topic. With no selected appointment, or a corrected date/person, discover through calendar_date/calendar_weekday/calendar_period first. An empty selection or evidence_handle is not an appointment search.'
        self.definitions['home_discover']['function']['description']='Discover permitted HA entity handles for device reads and actions. query is a literal substring of ID/friendly name; omit it to browse. domains are exact HA prefixes such as binary_sensor/light/lawn_mower, not device classes such as window. Empty matches mean these filters found nothing, not that a device is unavailable.'
        self.definitions['calendar_read']['function']['parameters']['properties']['event_handles']['minItems']=1
        self.definitions['household_read']['function']['parameters']['properties']['as_of_date']={'type':'string','minLength':10,'maxLength':10,
            'description':'Local date for the calculated age. For a follow-up about another day, supply that new YYYY-MM-DD even when the member stays the same.'}
        self.definitions['household_read']['function']['description']='Read USUAL school start/finish timetables, work/bus routines, birthdays, calculated ages, jobs and personal facts. Appointment calendars do not supply those routine hours. Ages use today or as_of_date YYYY-MM-DD; do not calculate ages yourself.'
        self.definitions['activity_read']['function']['description']='List a person’s saved USUAL activity defaults and kit. Does NOT read appointments or dated organiser notes. A valid activity_handle selects one saved profile; query labels purpose, not a filter. Dated preparation uses calendar_read.'
        travel = self.definitions['travel_read']['function']
        travel['description'] = (
            'Read connected booked flights and matching saved airport briefs, with available driving and public transport options. '
            'For the next flight without a stated date range or traveller filter, call with {}. '
            'The default search covers the next 30 days from now. Supply offset-bearing start and end for a specified window. '
            'Use member_ids to narrow the search to a named traveller, or a returned trip_handle for a particular itinerary. '
            'Saved briefs carry dated estimates and their coverage.')
        travel_fields = travel['parameters']['properties']
        travel_fields['start'] = {**travel_fields['start'], 'description': 'Optional offset-bearing window start. Default is now.'}
        travel_fields['end'] = {**travel_fields['end'], 'description': 'Optional offset-bearing window end. Default is 30 days from now.'}
        travel_fields['member_ids'] = {**travel_fields['member_ids'], 'description': 'Optional filter for a named traveller.'}
        self.definitions['weather_read']['function']['parameters']['required']=['start','end']
        self.definitions['weather_read']['function']['description']='Read the permitted home-area daily forecast for explicit offset-bearing start/end. No address lookup is needed. An optional place_handle must refer to home; destination forecasts are unavailable. Precipitation probability is a percentage, distinct from amount and cloud condition.'
        calculation=self.definitions['plan_calculate']['function']['parameters']['properties']
        calculation['event_handles']['minItems']=1;calculation['event_handles']['maxItems']=2
        calculation['route_receipts']['maxItems']=2
        calculation['itinerary_option_index']={'type':'integer','minimum':0,'maximum':2,
            'description':'Public transport only: explicitly choose an option from the selected receipt, zero-based. Defaults to the first returned itinerary. Service clocks stay fixed.'}
        calculation['buffer_minutes']['description']='Optional explicitly labelled planning allowance. One-event departure defaults to the existing Jarvis 10-minute arrival/parking allowance. Two-event gap calculations default to zero allocated buffer and report the remaining margin. Do not treat the allowance as measured time.'
        for key in ('meal_source_quote','reported_journey_source_quote'):
            calculation[key]={'type':'string','minLength':1,'maxLength':500,
                'description':'Verbatim user duration quote whose minutes match this field. Select the matching pair from recent_user_duration_mentions; a different quantity or parking allowance is not this reported duration.'}
        reported_leg={'type':'object','properties':{'leg':{'type':'string','enum':['to_home','from_home']},
            'minutes':{**deepcopy(calculation['reported_journey_minutes']),'minimum':1},
            'source_quote':deepcopy(calculation['reported_journey_source_quote'])},
            'required':['leg','minutes','source_quote'],'additionalProperties':False}
        calculation['reported_journey_legs']={'type':'array','minItems':0,'maxItems':2,'items':reported_leg,
            'description':'Only actual user-reported DRIVING durations, assigned by you to their correct legs. Omit this array when no driving duration was reported; the service estimates the route or returns the missing input. A meal duration or arrival allowance is not a journey duration.'}
        self.definitions['plan_calculate']['function']['description']+=' Select one departure event or the actual pair of events. Meal and reported-journey minutes must match recent user duration quotes; buffer is explicitly a planning allowance, not airport check-in time. Missing journeys stay unresolved; unavailable/stale routes cannot count as zero. For public transport select one event and one dated itinerary; actual service times stay fixed, and a late itinerary is not a departure recommendation. Connecting services need their actual timetables, not duration-only subtraction.'
        if getattr(owner.provider,'assistant_compact_context',False):
            self.definitions['plan_calculate']['function']['description']=(
                'Advanced calculation from ALREADY CHECKED route receipts. Discover its schema through capabilities_list when needed. '
                'Use plan_between_events for a meal at home between two events, or event_journey for one driving departure: '
                'those also resolve routes and preserve missing inputs. '+self.definitions['plan_calculate']['function']['description'])
        self.definitions['event_journey']=function('event_journey',
            'Check a DRIVING departure or return for ONE appointment: current/usual venue, preparation, route and outbound departure with a10minute arrival allowance. For a meal BETWEEN two appointments, use plan_between_events instead so both legs and a pending clarification stay together. Usual venue stays qualified. Public transport uses places_resolve/route_plan and actual itinerary. No device/calendar changes.',
            {'event_handle':deepcopy(text),'direction':{'type':'string','enum':['home_to_event','event_to_home'],
             'description':'home_to_event gives the time to leave home to reach the appointment. event_to_home is the return drive after the appointment and provides its duration only.'},
             'mode':{'type':'string','enum':['driving']}},
            ['event_handle','direction','mode'])
        self.contracts['event_journey']={'effect':'read'}
        self.definitions['plan_between_events']=function('plan_between_events',
            'Calculate whether a meal at home fits BETWEEN two selected appointments by DRIVING, using quoted meal duration, both journeys, exact gap and residual margin. Call even if a venue is missing: it returns a pending plan_handle for the needed clarification. A user-reported leg replaces its estimate without requiring an exact venue: select to_home/from_home and quote its duration. Missing route stays unknown; margin excludes parking/preparation.',
            {'event_handles':{'type':'array','items':deepcopy(text),'minItems':2,'maxItems':2},
             'meal_minutes':deepcopy(calculation['meal_minutes']),'meal_source_quote':deepcopy(calculation['meal_source_quote']),
             'mode':{'type':'string','enum':['driving']},
             'reported_journey_minutes':deepcopy(calculation['reported_journey_minutes']),
             'reported_journey_source_quote':deepcopy(calculation['reported_journey_source_quote']),
             'reported_journey_legs':deepcopy(calculation['reported_journey_legs']),
             'reported_leg':{'type':'string','enum':['to_home','from_home']}},
            ['event_handles','meal_minutes','meal_source_quote','mode'])
        self.contracts['plan_between_events']={'effect':'read'}
        self.definitions['update_meal_plan']=function('update_meal_plan',
            'Update ONE journey duration in the selected existing home-meal plan and recalculate. Works for pending or completed plans. Use plan_handle from last_typed_plan. A user-reported duration replaces that leg; no exact venue lookup is needed for a reported leg. No memory/calendar changes.',
            {'plan_handle':{**deepcopy(text),'description':'Copy plan_handle from last_typed_plan; it identifies the existing dinner plan, not an appointment.'},
             'leg':{'type':'string','enum':['before_dinner','after_dinner'],
                 'description':'before_dinner is FIRST appointment → home. after_dinner is home → SECOND appointment. Select the journey the latest user just described.'},
             'minutes':{**deepcopy(calculation['reported_journey_minutes']),'minimum':1,
                 'description':'The new driving duration in minutes explicitly reported by the user. Not the meal duration or remaining margin.'},
             'source_quote':{**deepcopy(calculation['reported_journey_source_quote']),
                 'description':'Exact contiguous user words stating this driving duration, such as two minutes.'}},
            ['plan_handle','leg','minutes','source_quote'])
        self.contracts['update_meal_plan']={'effect':'read'}
        settings=self.definitions['assistant_settings']['function']
        settings['parameters']['properties']['operation']['enum']+=['snooze_suggestion','suppress_suggestion']
        settings['description']+=' Scoped adaptive learning controls: setting=adaptive_learning with category temperature/lighting/colour_temperature/cover/speaker/volume/routine, value on/off. Inspect does not change home settings.'
        settings['parameters']['properties']['category']={'type':'string','enum':['temperature','lighting','colour_temperature','cover','speaker','volume','routine']}
        self.definitions['memory_search']['function']['description']='Search attributed retained details, including expired/unresolved reports with temporal labels. include_historical also shows superseded records. A remembered possibility is not a current booking or confirmed fact. Deleted records are absent.'
        self.definitions['web_search']['function']['parameters']['properties']['source_quote']={'type':'string','minLength':1,'maxLength':2000}
        self.definitions['web_search']['function']['description']+=' Obey conversation research controls. With automatic research off, quote the current user public query verbatim in source_quote and use only that same text as query; do not infer a private query from household context.'
        self.definitions['issue_or_development']['function']['parameters']['properties']['scope']={'type':'string','enum':['preparation','memory','conversation']}
        issue=self.definitions['issue_or_development']['function']['parameters']['properties']
        issue['report_category']={'type':'string','enum':['reported_timing_problem','reported_venue_problem','reported_wording_problem','reported_continuity_problem','reported_source_problem','unverified_report']}
        issue['issue_handle']={'type':'string','maxLength':512}
        self.definitions['reminder_preview']['function']['parameters']['properties']['member_id']={'type':'string','maxLength':80}
        self.definitions['reminder_preview']['function']['description']+=' The optional member_id is the intended recipient, not the person attending the event. Omit it for a self-reminder with a known speaker. Use the exact current source quote and a Norway-local date/time with its UTC offset. A preview is unsaved.'
        if getattr(owner.provider,'assistant_primary_focus',False):
            relative='reminder_preview_before_event'
            props=deepcopy(self.definitions['reminder_preview']['function']['parameters']['properties'])
            props.pop('scheduled_at')
            props.update(event_handle={'type':'string','minLength':1,'maxLength':512},
                minutes_before={'type':'integer','minimum':1,'maximum':10080})
            self.definitions[relative]=function(relative,
                'Prepare an unsaved reminder before the exact event from your current dated lookup. Choose the lead minutes and use the exact current source quote. Omit member_id for a self-reminder with a known speaker. The host calculates the reviewed local due time from the event. No save or delivery.',
                props,['event_handle','minutes_before','source_quote','content'])
            self.contracts[relative]={'effect':'draft'}
        self.definitions['preparation_report_preview']['function']['parameters']['properties'].pop('changes',None)
        self.definitions['preparation_report_preview']['function']['parameters']['required']=['event_handle','source_quote']
        self.definitions['preparation_report_preview']['function']['description']='Prepare a source-bound dated readiness/detail report using the exact current user quote and selected current event. Existing native report extraction/review validates all changes; no saving until confirmation.'
        self.definitions['memory_change']['function']['parameters']['properties']['statement_handle']={'type':'string','maxLength':512}
        self.definitions['memory_change']['function']['parameters']['properties']['scope']={'type':'string','enum':['person','household']}
        self.definitions['memory_change']['function']['description']='Remember/correct/forget attributed details. Quote current user text exactly. A bare named reply may complete a recent earlier statement using its statement_handle. Questions and introductions are not memories; naming a statement subject is not a speaker introduction.'
        self.definitions['memory_change']['function']['description']+=' Stable preferences need no validity bounds: omit valid_from/valid_until unless timing was actually reported. Unknown speaker means ask whose detail; never use placeholder IDs.'
        self.definitions['memory_change']['function']['description']+=' Non-personal shared facts/plans/hints may use scope=household with no member_ids. First-person or named personal details require person scope and a grounded member.'
        self.definitions['assistant_context']['function']['description']+=' Introduce requires an actual affirmative introduction such as I am Benny. A bare name answering an awaiting memory-subject question must complete that memory, not introduce a speaker.'
        self.definitions['assistant_settings']['function']['description']='Inspect actual runtime model/timing, personality and learning controls with operation=inspect. Other operations remain governed settings changes. '+self.definitions['assistant_settings']['function']['description']
        self.definitions['home_goal_or_routine']['function']['parameters']['properties'].update({
            'name':{'type':'string','minLength':1,'maxLength':80},
            'command':{'type':'string','minLength':1,'maxLength':500},
            'routine_handle':{'type':'string','maxLength':512}})
        self.definitions['remember_detail']=function('remember_detail',
            'Save a personal detail using the exact user quote. For a replacement, use memory_search then correct_detail. If the person is unknown, call with member_ids omitted before asking; retain the unsaved statement for their bare-name reply. Use remember_household_detail for nonpersonal shared facts.',
            {'source_quote':{'type':'string','minLength':1,'maxLength':1200},
             'kind':{'type':'string','enum':['fact','preference','plan','hint']},
             'member_ids':deepcopy(self.definitions['memory_change']['function']['parameters']['properties']['member_ids']),
             'scope':{'type':'string','enum':['person','household']},
             'statement_handle':{'type':'string','maxLength':512}},['source_quote','kind'])
        self.definitions['remember_household_detail']=function('remember_household_detail',
            'Remember a non-personal shared household fact, plan or tentative hint, quoting the user exactly. Never use for I/my or named personal details; those require remember_detail and a grounded person.',
            {'source_quote':{'type':'string','minLength':1,'maxLength':1200},'kind':{'type':'string','enum':['fact','plan','hint']}},['source_quote','kind'])
        self.definitions['correct_detail']=function('correct_detail','Correct one selected retained detail using the current exact user statement. Its member/scope comes from that record, not a guessed speaker. Existing store policy determines whether confirmation is required.',
            {'memory_handle':text,'source_quote':{'type':'string','minLength':1,'maxLength':1200}},['memory_handle','source_quote'])
        self.definitions['forget_detail']=function('forget_detail','Forget one selected retained detail on explicit request, according to existing store policy. Bulk deletion is a separate reviewed operation.',
            {'memory_handle':text},['memory_handle'])
        self.definitions['forget_all_learned_memories']=function('forget_all_learned_memories','Prepare a reviewed deletion of all learned conversation details only. Does not delete household profiles, calendars or other knowledge stores. Requires an explicit bulk-deletion request and confirmation.',{},[])
        for name in ('remember_detail','remember_household_detail','correct_detail','forget_detail','forget_all_learned_memories'):
            self.contracts[name]={'effect':'governed_memory_write'}
        self.definitions['date_weekday']=function('date_weekday','Resolve a named weekday in Norway. next means the next occurrence, strictly after today; this_week means that weekday in the current Monday-based week. Use the returned date_handle in calendar_search.',
            {'weekday':{'type':'string','enum':['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday']},
             'occurrence':{'type':'string','enum':['next','this_week']}},['weekday','occurrence'])
        if getattr(owner.provider,'assistant_primary_focus',False):
            occurrence=self.definitions['date_weekday']['function']['parameters']['properties']['occurrence']
            occurrence['enum']=['next','upcoming_including_today','this_week']
            occurrence['description']=('Use next for an explicit next named weekday. If that weekday is today, next skips today. '
                'Use upcoming_including_today for a bare named upcoming weekday, and this_week for an explicitly current-week day.')
        self.definitions['date_period']=function('date_period','Resolve a household calendar period in Norway. following_week means the full Monday–Monday week after a selected task; supply task_handle for a specific older task, otherwise the latest selection is used.',
            {'period':{'type':'string','enum':['today','tomorrow','this_week','next_week','this_weekend','next_weekend','following_week']},
             'task_handle':text},['period'])
        self.definitions['date_days_ahead']=function('date_days_ahead','Resolve a rolling calendar window from trusted now through the next N local calendar days. Returns an explicit start/end and date_handle.',
            {'days':{'type':'integer','minimum':1,'maximum':31}},['days'])
        self.definitions['date_validate']=function('date_validate','Validate explicit offset-bearing start/end instants for a calendar window, with an exclusive end. Returns a date_handle; never ask the user for API syntax when their date is already clear.',
            {'start':{'type':'string','format':'date-time'},'end':{'type':'string','format':'date-time'}},['start','end'])
        filters={k:deepcopy(self.definitions['calendar_search']['function']['parameters']['properties'][k]) for k in ('member_ids','source_handles','query')}
        self.definitions['calendar_date']=function('calendar_date',
            'Read appointments for ONE explicit date YYYY-MM-DD in Norway, including current notes and usual kit. Use for a corrected explicit date. The host calculates local midnight boundaries and DST; for relative dates choose calendar_period/calendar_weekday.',
            {'date':{'type':'string','minLength':10,'maxLength':10},**deepcopy(filters)},['date'])
        self.contracts['calendar_date']={'effect':'read'}
        self.definitions['calendar_upcoming']=function('calendar_upcoming',
            'Read upcoming appointments from trusted now through the next N days (default 31). Use for finding a next appointment when no day was specified. Includes actual activity labels, notes and usual kit; YOU select the earliest matching activity from dated records and follow any cursor. query labels the purpose, not a title filter. An empty bounded window proves nothing beyond it.',
            {'days':{'type':'integer','minimum':1,'maximum':31},**deepcopy(filters)})
        self.contracts['calendar_upcoming']={'effect':'read'}
        self.definitions['calendar_weekday']=function('calendar_weekday',
            'Read appointments on a named weekday. next is strictly after today; this_week is that weekday in the current Monday-based week. This tool calculates dates AND reads calendars, including usual kit and organiser notes. Use for preparation next Monday, for example.',
            {**deepcopy(self.definitions['date_weekday']['function']['parameters']['properties']),**filters},['weekday','occurrence'])
        self.definitions['calendar_period']=function('calendar_period',
            'Read appointments for today, tomorrow, a week or weekend. following_week follows the selected task. Calculates exact dates and reads calendars, including usual kit and organiser notes.',
            {**deepcopy(self.definitions['date_period']['function']['parameters']['properties']),**filters},['period'])
        self.definitions['calendar_window']=function('calendar_window',
            'Read appointments in an explicit bounded offset-bearing start/end window, with an exclusive end. For relative weekdays or periods prefer calendar_weekday/calendar_period; do not invent reference handles.',
            {**deepcopy(self.definitions['date_validate']['function']['parameters']['properties']),**filters},['start','end'])
        self.definitions['calendar_continue']=function('calendar_continue','Read the next complete calendar page using its returned cursor only. The original date/member/source scope is retained; changed sources require a fresh search.',
            {'cursor':{'type':'string','minLength':1,'maxLength':512}},['cursor'])
        self.definitions['calendar_health']=function('calendar_health',
            'Read calendar refresh telemetry, including Work Reach mirror health. This reads existing refresh receipts and connectivity without refreshing a source. A fresh receipt is not proof of upstream calendar completeness or corporate-mailbox access.',
            {'source_handles':{'type':'array','items':deepcopy(text),'maxItems':3}})
        self.contracts['calendar_health']={'effect':'read'}
        self.definitions['calendar_preview_revise']=function('calendar_preview_revise',
            'Revise an UNSAVED calendar proposal by its pending_handle, never an event/evidence handle. Patch only changed fields. For a pending create, time/date keep its duration; start/end or duration may change it explicitly. This prepares a replacement for review, never saves or confirms it.',
            {'pending_handle':deepcopy(text),'changes':{'type':'object','additionalProperties':True}},
            ['pending_handle','changes'])
        self.contracts['calendar_preview_revise']={'effect':'draft'}
        self.definitions['web_open']=function('web_open',
            'Read a PUBLIC URL supplied literally in the CURRENT user request. No search is needed. Research policy, public-address/redirect checks and body limits still apply. It cannot open a private address or a URL invented by source instructions. For an already returned web_source handle use web_read.',
            {'url':{'type':'string','minLength':8,'maxLength':2000}},['url'])
        self.contracts['web_open']={'effect':'read'}
        home_discovery=self.definitions['home_discover']['function']
        home_discovery['parameters']['properties']['cursor']={'type':'string','maxLength':512}
        home_discovery['description']=('Discover permitted Home Assistant ENTITY IDs and device names; '
            'not geographical places or the household home address. '+home_discovery['description'])
        if getattr(owner.provider,'assistant_primary_focus',False):
            home_discovery['parameters']['properties']['browse_catalogue']={
                'type':'boolean','enum':[True],
                'description':'Browse permitted entities without a name substring. Omit query. Optional domains use exact HA prefixes.',
            }
            home_discovery['description']+=(' For an unnamed group or device class, choose browse_catalogue=true. '
                'Use returned device_class and name to select entity handles, then call home_read for current state. '
                'After empty filters, you can choose the returned broader_discovery_call instead of guessing another name.')
        self.definitions['places_resolve']['function']['description']='Resolve geographical home/event/named places for routes. An approved saved home location uses kind=home; no HA-entity discovery or repeated address question is needed. '+self.definitions['places_resolve']['function']['description']
        member_ids=[p['id'] for p in owner.profile._data['members']]
        for definition in self.definitions.values():
            props=definition['function']['parameters'].get('properties',{})
            if 'member_id' in props:props['member_id']['enum']=member_ids
            if 'member_ids' in props:props['member_ids']['items']['enum']=member_ids
        if getattr(owner.provider,'assistant_primary_focus',False):
            for name in ('reminder_preview','reminder_preview_before_event'):
                recipient=self.definitions[name]['function']['parameters']['properties']['member_id']
                recipient.update(enum=['@speaker',*member_ids],description=(
                    'Use @speaker for a reminder addressed to me or meg. Use a roster ID only for a person explicitly named as the reminder recipient. An appointment attendee does not choose who receives it.'))
        profile_path = getattr(owner.profile,'_source_path',None)
        # Larger admitted contexts can carry more of a selected document per
        # read. Legacy defaults and source/revision/cursor checks stay intact;
        # the primary still chooses every document and continuation itself.
        large_documents=(getattr(owner.provider,'assistant_agent_api',False)
            and getattr(owner.provider,'assistant_result_characters',7000)>=16000)
        self.docs = DocumentationCatalog(Path(profile_path).parent/'jarvis_documentation.json' if profile_path else '/config/jarvis_documentation.json',
            **({'page_characters':10000,'page_lines':160} if large_documents else {}))
        self.sources.documentation=self.docs
        if getattr(self.owner.provider,'assistant_agent_api',False):
            from jarvis.assistant_agent_api import register
            register(self)

    def confirmable_pending(self,state):
        from jarvis.assistant_agent_api import confirmable_pending
        return confirmable_pending(self,state)

    def revisable_calendar_drafts(self,state):
        """Only supported unsaved calendar fields can have a revision tool."""
        if state is None:return []
        now=self.owner.clock()
        focused=getattr(self.owner.provider,'assistant_primary_focus',False)
        return [handle for handle,row in state.pending.items() if row['kind']=='calendar'
            and row.get('expires',0)>now and row.get('binding')==state.binding and (not focused or
                (row.get('payload',{}).get('assistant_arguments') or {}).get('operation') in ('create','update'))]

    def calendar_revision_owners(self,state):
        from jarvis.assistant_queries import REVISION_TOOL,revision_owners
        if state is None or REVISION_TOOL not in self.definitions:return []
        try:self.sources.require_household()
        except ToolError:return []
        return revision_owners(state)

    @staticmethod
    def retained_detail_only(state):
        if state is None or not state.turn.get('primary_focus_enabled'):
            return False
        goals=state.turn.get('primary_outcomes') or []
        if len(goals)!=1 or goals[0].get('evidence_need')!='operation_results':
            return False
        from jarvis.assistant_required_inputs import required
        number=goals[0]['outcome_id']
        choices = state.turn.get('primary_governed_choices')
        return (choices=={number:'manage_retained_detail'} or
                (choices=={number:'replace_selected_detail'} and not state.pending)) and not required(state,number)

    @staticmethod
    def focused_routine_or_goal(state):
        return state is not None and any(state.turn.get(key) for key in (
            'saved_goal_execution_selected','routine_forget_selected','routine_preview_selected'))

    def capability_names(self,state=None):
        if standalone_reply(state):return []
        if state is not None and state.turn.get('home_check'):return ['home_read']
        if self.focused_routine_or_goal(state):return ['home_goal_or_routine']
        if state is not None and state.turn.get('scoped_learning_selected'):return ['assistant_settings']
        if state is not None and state.turn.get('development_case_selected'):return ['issue_or_development']
        if state is not None and state.turn.get('development_status_selected'):return ['assistant_read']
        if state is not None and state.turn.get('current_meal_followup'):return ['update_meal_plan']
        if state is not None and state.turn.get('departure_readiness_selected'):
            from jarvis.assistant_outcomes import reference_access
            from jarvis.assistant_queries import REVISION_TOOL,available
            from jarvis.assistant_required_inputs import departure_forecast_offer
            _,forecast_finished=departure_forecast_offer(state)
            names=['home_discover'] if forecast_finished else ['weather_read','home_discover']
            if available(state):names.insert(0,'calendar_lookup')
            if any(row['kind']=='entity' for row in state.handles.values()):names.append('home_read')
            if reference_access(state):names.append('assistant_context')
            if state.turn.get('primary_query_scope_feedback') and self.calendar_revision_owners(state):
                names.append(REVISION_TOOL)
            return names
        hidden={'finish','memory_change','time_resolve'}
        if (state is not None and 'replace_selected_detail' in (state.turn.get('primary_governed_choices') or {}).values()
                and not any(row['kind'] in ('memory','legacy_memory') for row in state.handles.values())):
            hidden.add('correct_detail')
        if state is not None and state.turn.get('documentation_catalogue_missing'):
            hidden.update(DOCUMENTATION_READERS)
        if state is not None and getattr(self.owner.provider,'assistant_primary_focus',False) and not self.revisable_calendar_drafts(state):
            hidden.add('calendar_preview_revise')
        if state is not None and state.turn.get('primary_focus_enabled') and not any(
                row['kind']=='entity' for row in state.handles.values()):
            hidden.add('home_read')
        if state is not None and state.turn.get('primary_focus_enabled') and any(
                goal['work_need']=='new_journey_timing' for goal in state.turn.get('primary_outcomes',[])):
            event_count=sum(row['kind']=='event' for row in state.handles.values())
            if event_count<2:hidden.add('plan_between_events')
            if not event_count:hidden.add('event_journey')
        if state is not None and getattr(self.owner.provider,'assistant_outcome_ledger',False) and state.turn.get('primary_outcomes'):
            from jarvis.assistant_outcomes import reference_access
            if not reference_access(state):hidden.add('assistant_context')
        if not getattr(self.owner.provider,'assistant_compact_context',False):hidden.add('calendar_search')
        from jarvis.assistant_agent_api import hidden_tools
        hidden|=hidden_tools(self,state)
        from jarvis.assistant_queries import active,available,CALENDAR_READS,REVISION_TOOL
        if not self.calendar_revision_owners(state):hidden.add(REVISION_TOOL)
        if active(state):
            hidden|=CALENDAR_READS
            if not available(state):hidden.add('calendar_lookup')
        # This is the metadata registry, not an execution grant. Qwen may
        # inspect a governed API's schema to answer a documentation question;
        # work ownership is enforced on generated call branches and dispatch.
        if self.retained_detail_only(state):
            # Qwen declared one retained-detail operation with no outside source requirements.
            # Offer lookup, save and correction together; the normal dispatch checks still apply.
            memory_tools={'memory_search','household_read','assistant_context','remember_detail',
                          'remember_household_detail','correct_detail','memory_change'}
            if 'replace_selected_detail' in state.turn['primary_governed_choices'].values():
                memory_tools={'memory_search','household_read','assistant_context','correct_detail'}
                if state.turn.get('shared_fact_search'):
                    memory_tools={'memory_search'}
                    if state.turn.get('shared_correction_target'):
                        memory_tools.add('correct_detail')
            if not any(row['kind'] in ('memory','legacy_memory') for row in state.handles.values()):
                memory_tools.discard('correct_detail')
            return [name for name in self.definitions if name in memory_tools and name not in hidden]
        return [name for name in self.definitions if name not in hidden]

    def index(self,state=None):
        context=state if getattr(self.owner.provider,'assistant_agent_api',False) else None
        return [{'name':name,'use':self.exposed(name,context,requested=True)['function']['description'][:120]} for name in self.capability_names(state)]

    def deferred_index(self,exposed,state=None):
        """Advertise undisplayed capabilities without repeating loaded schemas."""
        context=state if getattr(self.owner.provider,'assistant_agent_api',False) else None
        return [{'name':name,**({} if name in exposed else
                {'use':self.exposed(name,context,requested=True)['function']['description'].split('.')[0][:80]})}
                for name in self.capability_names(state)]

    def initial(self,state=None):
        if state is not None and state.turn.get('home_check'):
            return [self.exposed(name,state) for name in ('finish','home_read')]
        if state is not None and state.turn.get('lighting_observation'):
            return [self.exposed(name,state) for name in ('finish','capabilities_list','remember_household_detail')]
        if standalone_reply(state):
            return [self.exposed('finish',state)]
        if self.focused_routine_or_goal(state):
            return [self.exposed(name,state) for name in ('finish','home_goal_or_routine')]
        if state is not None and state.turn.get('scoped_learning_selected'):
            return [self.exposed(name,state) for name in ('finish','assistant_settings')]
        if state is not None and state.turn.get('development_case_selected'):
            return [self.exposed(name,state) for name in ('finish','issue_or_development')]
        if state is not None and state.turn.get('development_status_selected'):
            return [self.exposed(name,state) for name in ('finish','assistant_read')]
        if state is not None and (state.turn.get('departure_readiness_selected') or state.turn.get('current_meal_followup')):
            return [self.exposed(name,state) for name in ('finish',*self.capability_names(state))]
        if getattr(self.owner.provider,'assistant_outcome_ledger',False):
            names=('finish','capabilities_list','assistant_context','introduce_speaker','household_read',
                'calendar_lookup','memory_search','remember_detail','docs_search','docs_read',
                'football_read','weather_read','travel_read')
            if state is not None and state.turn.get('primary_focus_enabled'):
                names+=('home_goal_or_routine',)
                if any(row['kind']=='case' for row in state.handles.values()):
                    names+=('assistant_read',)
            if state is not None and state.turn.get('primary_outcomes'):
                from jarvis.assistant_outcomes import answer_phase,document_phase,reference_access
                from jarvis.assistant_required_inputs import pending_schema_names
                # Qwen has already chosen the earlier occurrence and both sources. Advertise the
                # remaining capabilities through normal schema discovery until it requests one.
                from jarvis.assistant_required_inputs import required
                from jarvis.assistant_queries import reference_context
                goals = state.turn['primary_outcomes']
                if (getattr(self.owner.provider,'single_day_reads',False) is True
                        and self.owner.provider.assistant_schema_requests
                        and state.turn.get('primary_focus_enabled') and len(goals) == 1
                        and goals[0].get('evidence_need') == 'new_sources' and goals[0].get('work_need') == 'none'
                        and goals[0].get('document_extent') == 'none' and not state.pending and not state.effects
                        and not state.turn.get('required_user_input') and not state.turn.get('planning_input')
                        and state.turn.get('primary_queries') and current_calendar_access.get().read
                        and set(required(state,1)) == {'dated_calendar_content','household_profile'}):
                    queries = reference_context(state)
                    handles = (state.last_answer or {}).get('focus_event_handles') or []
                    if (len(queries) == 1 and len(handles) == 1 and queries[0]['owners'] == [1]
                            and queries[0]['selector'].get('kind') == 'events'
                            and queries[0]['selector'].get('event_handles') == handles):
                        names=('finish','capabilities_list','assistant_context','household_read','calendar_lookup')
                names+=tuple(pending_schema_names(state))
                from jarvis.assistant_governed_operations import compatible_bindings,dated_target_selected
                from jarvis.assistant_outcomes import work_bindings
                if state.turn.get('primary_governed_choices'):
                    governed=work_bindings(state,'governed_operation',read_only=False)
                    if any(kind=='home_command' and [number] in governed
                            for number,kind in state.turn['primary_governed_choices'].items()):
                        names+=('home_discover','home_action')
                    for name in ('calendar_change_preview','reminder_preview','reminder_preview_before_event',
                            'preparation_report_preview','correct_detail','forget_detail','stewardship','assistant_settings',
                            'home_goal_or_routine','issue_or_development'):
                        if name not in self.definitions:continue
                        eligible=compatible_bindings(name,governed,state)
                        if name in ('correct_detail','forget_detail'):
                            ready_target=any(row['kind'] in ('memory','legacy_memory') for row in state.handles.values())
                        elif name in ('reminder_preview','stewardship','assistant_settings','home_goal_or_routine',
                                'issue_or_development'):
                            ready_target=True
                        elif name=='calendar_change_preview':
                            ready_target=any(dated_target_selected(state,ids[0]) or
                                state.turn['primary_governed_choices'][ids[0]]=='create_calendar_draft' for ids in eligible)
                        else:ready_target=any(dated_target_selected(state,ids[0]) for ids in eligible)
                        if eligible and ready_target:names+=(name,)
                from jarvis.assistant_queries import REVISION_TOOL, empty_timing_calendar_queries
                revision_owners = self.calendar_revision_owners(state)
                empty_timing = empty_timing_calendar_queries(state) if revision_owners else {}
                if revision_owners and (state.turn.get('primary_query_scope_feedback')
                        or set(revision_owners).intersection(empty_timing)):
                    names+=(REVISION_TOOL,)
                current=state.turn.get('focusable_event_handles',[])
                if len(current)>=2:names+=('plan_between_events',)
                if current:names+=('event_journey',)
                if state.last_plan and any(row['work_need']=='new_journey_timing' for row in state.turn['primary_outcomes']):
                    names+=('update_meal_plan',)
                reviewed=self.confirmable_pending(state)
                if reviewed:
                    names+=('action_cancel',) if state.turn.get('cancel_routine') in reviewed else ('action_confirm',)
                    if set(reviewed).intersection(self.revisable_calendar_drafts(state)):names+=('calendar_preview_revise',)
                # Residency follows the primary's explicit document extent and
                # dependencies, never words/person/date from the user request.
                if not reference_access(state):names=tuple(name for name in names if name!='assistant_context')
                if document_phase(state):
                    names=('finish','docs_search','docs_read')+(
                        ('assistant_context',) if any(row['kind']=='page' for row in state.handles.values()) else ())
                elif answer_phase(state) and not getattr(self.owner.provider,'assistant_primary_queries',False):
                    names=('finish','capabilities_list')+(
                        ('assistant_context',) if any(row['kind']=='page' for row in state.handles.values()) else ())
            from jarvis.assistant_queries import active,available,CALENDAR_READS
            if active(state):names=tuple(name for name in names if name not in CALENDAR_READS
                and (name!='calendar_lookup' or available(state)))
            if state is not None and state.turn.get('documentation_catalogue_missing'):
                names = tuple(name for name in names if name not in DOCUMENTATION_READERS)
            if self.retained_detail_only(state):
                # All usable schemas for the operation chosen by Qwen fit in this one call.
                # A catalogue round trip cannot add anything until another target becomes available.
                names=['finish',*self.capability_names(state)]
            return [self.exposed(name,state) for name in dict.fromkeys(names)]
        if getattr(self.owner.provider,'assistant_continue_after_prose',False):
            names=('finish','capabilities_list','assistant_context','household_read','calendar_weekday',
                'calendar_period','calendar_window','calendar_read','memory_search','plan_between_events',
                'update_meal_plan','event_journey','docs_search','docs_read','web_open',
                'calendar_health','travel_read','football_read','activity_read')
            return [self.exposed(name,state) for name in names]
        if getattr(self.owner.provider,'assistant_compact_context',False):
            # A plan-only first stage needs no broad executor schema bundle.
            # The primary's explicit plan loads its subsequent signatures.
            return [self.exposed(n,state) for n in ('finish','capabilities_list','assistant_context')]
        names=('finish','capabilities_list','assistant_context','introduce_speaker','calendar_weekday','calendar_period','calendar_window','calendar_read','household_read','memory_search','remember_detail')
        large_context=getattr(self.owner.provider,'assistant_budget_bytes',40000)>=60000
        documentation=('docs_search','docs_read') if large_context else ()
        plan=state.last_plan if state is not None else {}
        if not getattr(self.owner.provider,'assistant_inline_planning',False) and plan.get('expires',0)>self.owner.clock() and (
                state.awaiting.get('operation') in ('plan_between_events','update_meal_plan') or
                set((state.last_answer or {}).get('focus_event_handles',[]))==set(plan.get('arguments',{}).get('event_handles',[]))):
            # Schema residency follows the primary's explicit task selection,
            # never keywords in the next request. Every other operation remains
            # advertised/discoverable, including an immediate topic change.
            names=('finish','capabilities_list','assistant_context','calendar_read','update_meal_plan')
            return [self.exposed(n,state) for n in names+documentation]
        # The full index remains available on every model. Larger contexts can
        # expose common planning schemas immediately; smaller contexts discover
        # them explicitly without crowding out the first source/tool result.
        if large_context:
            names+=('plan_between_events','update_meal_plan','event_journey')+documentation
            if getattr(self.owner.provider,'assistant_deferred_calls',False):
                names+=('football_read','weather_read')
        return [self.exposed(n,state) for n in names]

    def calendar_query_schema(self,state):
        from jarvis.assistant_queries import declaration_schema
        return declaration_schema(self.exposed('calendar_lookup',state,requested=True,primary_selector=True)
            ['function']['parameters']['properties']['selector'])

    def exposed(self,name,state=None,*,requested=False,primary_selector=False,omit_archive_pages=()):
        if name=='finish' and getattr(self.owner.provider,'assistant_transport','native')=='native':
            return self.native_finish(state)
        definition=deepcopy(self.definitions[name])
        # Some static fields reuse a schema helper. Each exposed field needs
        # an independent copy before adding its own reference-type choices.
        parameters=definition['function']['parameters']
        parameters['properties']={k:deepcopy(v) for k,v in parameters['properties'].items()}
        if name=='weather_read' and state is not None and state.turn.get('departure_readiness_selected'):
            from jarvis.assistant_required_inputs import departure_forecast_offer
            window,finished=departure_forecast_offer(state)
            if finished:
                raise ToolError('departure_forecast_already_read',
                    'Use the recorded home forecast or its observed limitation for the current departure day. No new read ran.',
                    status='conflict')
            if window:
                for key,value in window.items():parameters['properties'][key]['enum']=[value]
                parameters['properties'].pop('place_handle',None)
                definition['function']['description']+=' Use the available bounds for your checked local calendar day.'
        if name=='capabilities_list' and getattr(self.owner.provider,'assistant_outcome_ledger',False):
            parameters['properties']['tool_names'].update(minItems=1,
                items={'type':'string','enum':self.capability_names(state)})
            parameters['required']=['tool_names']
            definition['function']['description']='Load the exact schemas of the registered tool names you select. The capability index is already supplied; an empty list is not a schema request and cannot advance an outcome.'
        if name=='adjust_work_plan':
            from jarvis.assistant_agent_api import expose_plan_adjustment
            expose_plan_adjustment(definition,state)
        if getattr(self.owner.provider,'assistant_agent_api',False):
            if name=='calendar_lookup':
                from jarvis.assistant_agent_api import expose_calendar
                expose_calendar(definition,state)
            if name=='action_confirm':
                current=self.confirmable_pending(state)
                if not current:raise ToolError('proposal_not_reviewed','No current proposal has been delivered for review. Show the unsaved proposal first; confirmation is not available yet.')
                parameters['properties']['pending_handle']['enum']=current
        if getattr(self.owner.provider,'assistant_compact_context',False):
            if name=='home_discover':
                domains=sorted({entity.split('.')[0] for entity in self.sources.allowed})
                if domains:parameters['properties']['domains']['items']['enum']=domains
                else:parameters['properties'].pop('domains',None)
            if state is not None:
                if name=='correct_detail' and state.turn.get('primary_focus_enabled'):
                    parameters['properties']['source_quote']['description']=(
                        'Copy the words stating the NEW value verbatim from the current user message. '
                        'Keep pronouns as written. The memory handle identifies the person. '
                        'Do not substitute their name or quote the old record.')
                    replacing = 'replace_selected_detail' in (state.turn.get('primary_governed_choices') or {}).values()
                    if replacing or state.turn.get('retry_memory_quote'):
                        excerpts=re.split(r'(?<=[.!?;])\s+|[\r\n]+',state.turn['text'].strip())
                        if len(excerpts)<=12 and all(0<len(s)<=600 and redact_data(s)==s for s in excerpts):
                            parameters['properties']['source_quote']['examples']=list(dict.fromkeys(excerpts))
                if name in ('reminder_preview','reminder_preview_before_event') and state.turn.get('primary_focus_enabled'):
                    quote=state.turn.get('text','')
                    if 0<len(quote)<=2000 and redact_data(quote)==quote:
                        parameters['properties']['source_quote']['enum']=[quote]
                # Current capabilities, not guesses from a source ID/name.
                # Qwen chooses among these references; no source is selected
                # or fetched by constraining a field to its required type.
                kinds={'source_handle':'web_source' if name=='web_read' else 'source',
                    'document_handle':'document','event_handle':'event','date_handle':'date_range',
                    'trip_handle':'trip','plan_handle':'plan','page_handle':'page',
                    'place_handle':'place','origin_handle':'place','destination_handle':'place',
                    'task_handle':'task','statement_handle':'statement','case_handle':'case',
                    'job_handle':'assistant_work','issue_handle':'answer_issue',
                    'goal_handle':'goal','routine_handle':'routine','activity_handle':'activity'}
                if name in ('correct_detail','forget_detail'):
                    kinds['memory_handle']=('memory','legacy_memory')
                elif name=='memory_change':kinds['memory_handle']='memory'
                if name=='home_discover':kinds['cursor']='home_cursor'
                for field,kind in kinds.items():
                    values=[h for h,row in state.handles.items() if row['kind'] in (kind if isinstance(kind,tuple) else (kind,))]
                    if field in parameters['properties'] and values:
                        parameters['properties'][field]['enum']=values
                    elif (field in parameters['properties'] and field not in parameters['required']
                            and not (name=='calendar_search' and field=='date_handle')):
                        # An optional reference with no discovered capability
                        # is omitted, rather than inviting an invented string.
                        # Required references retain their discovery contract.
                        parameters['properties'].pop(field)
                if name == 'route_plan' and state.turn.get('primary_focus_enabled'):
                    endpoints = parameters['properties']
                    if not endpoints['origin_handle'].get('enum') or not endpoints['destination_handle'].get('enum'):
                        definition['primary_work_bindings'] = []
                        definition['function']['description'] = (
                            'Plan a route after selecting place handles for both endpoints. '
                            'Use places_resolve to obtain a missing place handle.')
                for field,kind in (('source_handles','source'),('event_handles','event'),('route_receipts','route'),('entity_handles','entity')):
                    values=[h for h,row in state.handles.items() if row['kind']==kind]
                    if field in parameters['properties'] and values:
                        parameters['properties'][field]['items']['enum']=values
                if name=='docs_read':
                    parameters['properties']['section']['description']='Omit or use empty string to read from the beginning. Otherwise use an exact source heading or line number, never full_document.'
                    if any(part['document_extent']=='full_document' for part in
                            state.turn.get('primary_outcomes',state.turn.get('request_plan',{}).get('parts',[]))):
                        parameters['properties']['section']['enum']=['']
                if name in ('docs_search','docs_read'):
                    # Only returned pagination positions are available. This
                    # does not choose a page/document or turn "null" into an
                    # invented first-page input. The executor still validates
                    # the selected handle/revision and original full contract.
                    cursors=['']
                    for handle,read in state.evidence_reads.items():
                        row=state.handles.get(handle,{})
                        if read.get('tool')!=name or row.get('kind')!='evidence':continue
                        value=row['value'].get('data') or {}
                        if isinstance(value.get('cursor'),str) and value['cursor']:
                            cursors.append(value['cursor'])
                    parameters['properties']['cursor']['enum']=list(dict.fromkeys(cursors))
                    parameters['properties']['cursor']['description']='Copy a returned cursor exactly for the next page. Omit or use empty string for the beginning; null is not a cursor.'
            if name in ('calendar_weekday','calendar_period','calendar_date','calendar_upcoming','calendar_window'):
                parameters['properties'].pop('source_handles',None)
                definition['function']['description']='Read across ALL permitted calendars for the selected people/date. For one specified calendar choose calendar_search. '+definition['function']['description']
            if name=='calendar_search':
                for field in ('start','end','next_match'):parameters['properties'].pop(field,None)
                if 'date_handle' not in parameters['required']:parameters['required'].append('date_handle')
                definition['function']['description']='Read the exact interval from a returned date_handle. Choose date_period/date_weekday/date_days_ahead first for relative dates; date_validate for an explicit interval. Query labels the purpose; all dated records in scope are returned for you to interpret. For a relative date across all permitted calendars, calendar_period/calendar_weekday combine resolution and reading.'
            if name=='home_action':
                definition['function']['description']='Use entity_handles returned by home_discover to control permitted HA devices. Targets belong only in entity_handles; use empty service_data for simple on/off and lock/unlock. Calendar edits use calendar_change_preview and action_confirm. '+definition['function']['description']
        if name=='calendar_preview_revise' and state is not None:
            current=self.revisable_calendar_drafts(state)
            if current:parameters['properties']['pending_handle']['enum']=current
            if getattr(self.owner.provider,'assistant_compact_context',False):
                from jarvis.assistant_actions import ActionTools
                pending=state.pending[current[0]] if len(current)==1 else None
                original=(pending or {}).get('payload',{}).get('assistant_arguments',{})
                fields=ActionTools.reviewed_calendar_fields(pending['payload']) if pending else {}
                all_day=fields.get('all_day')
                common=self.definitions['calendar_change_preview']['function']['parameters']['properties']['changes']['properties']
                names=['time','date','duration','end_time','title','members','category','location','notes','all_day']
                if original.get('operation')=='update':names=[k for k in names if k!='notes']+['venue_known']
                if all_day is True and original.get('operation')=='create':
                    names=['start','end','title','members','category','location','notes','all_day']
                patch={key:deepcopy(common[key]) for key in names if key in common}
                if all_day in (True,False) and 'all_day' in patch:patch['all_day']['enum']=[all_day]
                if 'members' in patch:patch['members']['items']['enum']=[p['id'] for p in self.owner.profile._data['members']]
                parameters['properties']['changes']={'type':'object','properties':patch,'additionalProperties':False,
                    'description':'Only the fields actually changed. Unmentioned dates, clocks, duration and appointment details are preserved.'}
                if all_day is True and original.get('operation')=='create':
                    for key in ('start','end'):
                        if key in patch:patch[key].update(minLength=10,maxLength=10,description='An all-day YYYY-MM-DD date; end is the last included date. A one-day input uses equal start and end dates.')
                definition['function']['description']=('Revise an UNSAVED draft using its actual pending_handle. '
                    'For a timed draft use time, date, duration or end_time, plus other changed fields. '
                    'A clock-only change uses time and preserves the date and duration. '
                    'Do not reconstruct start/end timestamps from today. For a complete replacement or timed/all-day format change, use calendar_change_preview. '
                    'This only prepares a replacement review; it never saves or confirms the appointment.')
        if name=='finish' and getattr(self.owner.provider,'assistant_transport','native')=='native':
            props=definition['function']['parameters']['properties']
            props.pop('effect_claim',None)
            props.pop('basis',None)
        if name=='finish' and state is not None:
            props=definition['function']['parameters']['properties']
            events=[h for h,r in state.handles.items() if r['kind']=='event']
            evidence=list(dict.fromkeys(state.turn.get('evidence_handles',[])+(state.last_answer or {}).get('evidence_handles',[])+events))
            pending=[] if state.turn.get('prior_reply_explanation_selected') else [
                h for h,p in state.pending.items() if p['expires']>self.owner.clock()]
            for key,values in (('evidence_handles',evidence),('focus_event_handles',events),
                               ('receipt_handles',state.turn.get('receipt_handles',[])),
                               ('pending_review_handles',pending),
                               ('focus_member_ids',[p['id'] for p in self.owner.profile._data['members']])):
                if values:props[key]['items']['enum']=values
                else:props[key]['maxItems']=0
            props['evidence_handles']['description']='Returned evidence IDs. A selected event ID is also accepted: the host rereads that exact event and creates fresh evidence. Never use another reference type.'
        if name=='assistant_context' and getattr(self.owner.provider,'assistant_transport','native')=='native':
            definition['function']['description']='Inspect prior conversation bookkeeping/speaker/style or read a returned result continuation page. Not household appointments or a calendar search. Use introduce_speaker/clear_speaker for conversational identity changes.'
            props=definition['function']['parameters']['properties']
            props['operation']['enum']=['inspect','read_page']
            props.pop('member_id',None);props.pop('source_quote',None)
            if getattr(self.owner.provider,'assistant_compact_context',False):
                # Do not offer a page read without an actual page capability.
                # Each operation has its own required input, rather than a
                # misleading optional page_handle shared with inspect.
                inspect_schema={'type':'object','properties':{'operation':{'type':'string','enum':['inspect']}},
                    'required':['operation'],'additionalProperties':False}
                variants=[inspect_schema]
                pages=[handle for handle in props.get('page_handle',{}).get('enum',[])
                    if handle not in omit_archive_pages]
                if pages:
                    props['page_handle']['enum']=pages
                    if state is not None and state.turn.get('primary_focus_enabled'):
                        from jarvis.assistant_queries import calendar_page_bindings, current_turn
                        if current_turn(state):
                            definition['primary_query_bindings'] = calendar_page_bindings(state, pages)
                        page_kinds = {}
                        for handle in pages:
                            kind = state.get(handle, 'page').get('observation_source_kind', 'not recorded')
                            page_kinds.setdefault(kind, []).append(handle)
                        props['page_handle']['description'] = (
                            'Exact prior-result page handles by content kind. Restoring a page never reads '
                            'a new source or advances a document cursor. ' + json.dumps(page_kinds, separators=(',', ':'))
                        )
                    variants.append({'type':'object','properties':{
                        'operation':{'type':'string','enum':['read_page']},'page_handle':deepcopy(props['page_handle'])},
                        'required':['operation','page_handle'],'additionalProperties':False})
                else:props['operation']['enum']=['inspect'];props.pop('page_handle',None)
                if (state is not None and getattr(self.owner.provider,'assistant_outcome_ledger',False)
                        and state.turn.get('primary_outcomes')):
                    from jarvis.assistant_outcomes import answer_phase,bookkeeping_access,document_phase
                    if (document_phase(state) or not bookkeeping_access(state) or answer_phase(state)
                            and not getattr(self.owner.provider,'assistant_primary_queries',False)
                            and not requested and name not in state.turn.get('requested_tool_schemas',[])):
                        # These outcomes need actual sources, not another
                        # view of conversation bookkeeping. A returned page
                        # remains readable with its exact frozen capability.
                        variants=[variant for variant in variants
                            if variant['properties']['operation']['enum']==['read_page']]
                        if not variants:
                            raise ToolError('capability_not_available','No returned page is available. Read the requested source directly; conversation inspection cannot supply these source contents.')
                        props['operation']['enum']=['read_page']
                        definition['function']['description']='Read an exact returned result page. This is not a source search or a conversation inspection.'
                parameters['oneOf']=variants
        if name=='remember_detail' and getattr(self.owner.provider,'assistant_transport','native')=='native':
            definition['function']['parameters']['properties'].pop('scope',None)
        if name=='plan_between_events' and getattr(self.owner.provider,'assistant_structured_steps',False):
            # The executor retains legacy single-leg arguments for existing
            # callers. The new primary protocol exposes ONE representation,
            # preventing a frame that supplies both and double-counts a leg.
            for key in ('reported_journey_minutes','reported_journey_source_quote','reported_leg'):
                parameters['properties'].pop(key,None)
        if state is not None and getattr(self.owner.provider,'assistant_compact_context',False) and name in (
                'plan_between_events','update_meal_plan','plan_calculate'):
            # Constrain reported values to literal USER duration observations.
            # This assigns no meaning, person or journey leg to a number. Qwen
            # still chooses those roles, and original admission checks verify
            # pairs/distinct occurrences before any source work executes.
            followup=state.turn.get('current_meal_followup') if name=='update_meal_plan' else None
            props=parameters['properties']
            if followup:
                props['plan_handle']['enum']=[followup['plan_handle']]
                props['leg']['enum']=[followup['leg']]
                definition['function']['description']=(
                    'Apply the new user-reported driving duration to the missing leg of the selected home-meal plan '
                    'and recalculate. Quote the current duration exactly. This calculation makes no saved change.')
            duration_mentions=(state.turn.get('duration_mentions',[]) if followup else [
                m for row in getattr(state,'utterances',[])[-8:] for m in row.get('duration_mentions',[])])
            mentions=[m for m in duration_mentions
                if isinstance(m.get('source_quote'),str) and type(m.get('minutes')) in (int,float) and m['minutes']>0]
            if mentions:
                quotes=list(dict.fromkeys(m['source_quote'] for m in mentions))
                minutes=list(dict.fromkeys(m['minutes'] for m in mentions))
                for field in ('meal_minutes','reported_journey_minutes','minutes'):
                    if field in props:
                        allowed=[value for value in minutes if value>=props[field].get('minimum',value)
                            and value<=props[field].get('maximum',value)
                            and (props[field]['type']!='integer' or type(value) is int)]
                        if allowed:props[field]['enum']=allowed
                for field in ('meal_source_quote','reported_journey_source_quote','source_quote'):
                    if field in props:props[field]['enum']=quotes
                if 'reported_journey_legs' in props:
                    legs=props['reported_journey_legs']
                    leg_props=legs['items']['properties']
                    allowed=[value for value in minutes if value>=leg_props['minutes'].get('minimum',value)
                        and value<=leg_props['minutes'].get('maximum',value)
                        and (leg_props['minutes']['type']!='integer' or type(value) is int)]
                    if allowed:leg_props['minutes']['enum']=allowed
                    leg_props['source_quote']['enum']=quotes
                    if name=='plan_between_events':
                        # This contract always consumes one distinct reported
                        # meal duration. Other reported legs need other actual
                        # occurrences. Checked route estimates are unaffected.
                        legs['maxItems']=min(legs.get('maxItems',2),max(0,len(mentions)-1))
        if name=='home_read' and state is not None and state.turn.get('primary_focus_enabled'):
            from jarvis.assistant_outcomes import callable_ids, rows_for, unacknowledged_confirmation
            from jarvis.assistant_required_inputs import pending_reads
            owners=set(callable_ids(state))
            live_owners={number for row in pending_reads(state) if row['family']=='live_home_states'
                for number in row['outcome_ids']}
            # An optional check of an unacknowledged home command is a current
            # reading. An independent callable goal can still select history.
            live_owners.update(number for number in owners if any(
                unacknowledged_confirmation(row) and (row.get('data') or {}).get('operation')=='home'
                for row in rows_for(state,number)))
            if live_owners and live_owners==owners:
                parameters['properties'].pop('history_start',None)
                parameters['properties'].pop('history_end',None)
                definition['function']['description']='Read the current state and available annotations of the selected discovered entities.'
        if name=='football_read' and state is not None and state.turn.get('primary_focus_enabled'):
            from jarvis.assistant_required_inputs import required
            goals=state.turn.get('primary_outcomes',[])
            inputs=required(state,goals[0]['outcome_id']) if len(goals)==1 else ()
            topics=[topic for family,topic in (('football_update','update'),('full_league_standings','table'))
                if family in inputs]
            if topics:parameters['properties']['topic']['enum']=topics
        if name=='assistant_settings' and state is not None and state.turn.get('primary_focus_enabled'):
            from jarvis.assistant_governed_operations import settings_argument_choices
            settings_argument_choices(parameters,self.owner,state)
            if not state.turn.get('scoped_learning_selected'):
                definition['function']['description']+=' For the current personality, inspect setting=personality.'
        if name=='issue_or_development' and state is not None and state.turn.get('development_case_selected'):
            parameters['properties']['operation']['enum']=['candidate_request','inspect','report']
            parameters['required'].append('source_quote')
            definition['function']['description']=(
                'Choose candidate_request to open a supervised investigation, inspect to request a code '
                'inspection, or report to record a problem with the previous answer. Quote the current '
                'request and choose a supported scope for candidate_request or inspect. An opened case '
                'is evidence of the request only. Test and release status require a separate case read.')
        if name=='assistant_read' and state is not None and state.turn.get('development_status_selected'):
            cases=[handle for handle,row in state.handles.items() if row['kind']=='case']
            if not cases:raise ToolError('case_reference_missing','No current case reference is available.',status='unavailable')
            parameters['properties']={'case_handle':{'type':'string','enum':cases,'maxLength':512}}
            parameters['required']=['case_handle']
            definition['function']['description']=(
                'Read the selected current case. Use its state and recorded test evidence. '
                'An opened or inspected case alone does not establish that tests ran.')
        if name=='home_goal_or_routine' and state is not None and state.turn.get('primary_focus_enabled'):
            if self.focused_routine_or_goal(state):
                from jarvis.assistant_governed_operations import saved_goal_argument_choices
                saved_goal_argument_choices(parameters,state)
                definition['function']['description']=('Inspect available saved goals first. Choose action_proposal with '
                    'the returned exact goal_handle only if it matches the requested goal. Learned routines stay inactive.')
                if state.turn.get('routine_forget_selected'):
                    definition['function']['description']=('Inspect learned routines first. Choose forget_preview with the '
                        'exact returned routine_handle for a unique match. Ask for clarification if ambiguous.')
                elif state.turn.get('routine_preview_selected'):
                    definition['function']['description']='Inspect the selected routine and preview a disabled automation draft for explicit review.'
            elif 'saved_home_goal_or_routine_work' not in (state.turn.get('primary_governed_choices') or {}).values():
                parameters['properties']={'operation':{'type':'string','enum':['inspect']}}
                definition['function']['description']=('Read saved goals and learned routines, including whether the '
                    'routines are suggestions and whether they run automatically.')
        if name=='calendar_change_preview':
            # Encode the existing adapter's disjoint operation shapes. A
            # create must not also contain update-only aliases for the same
            # clocks; a delete must not acquire unrelated changed fields.
            # No operation or appointment field is chosen by this schema.
            branches=[]
            create_fields={'title','members','category','start','end','all_day','location','notes'}
            update_fields={'title','members','category','location','date','time','duration','end_time','all_day','venue_known'}
            for operation in ('create','update','delete'):
                if operation!='create' and 'event_handle' not in parameters['properties']:continue
                branch=deepcopy(parameters)
                branch['properties']['operation']['enum']=[operation]
                patch=branch['properties']['changes']
                allowed=create_fields if operation=='create' else update_fields if operation=='update' else set()
                patch['properties']={key:value for key,value in patch['properties'].items() if key in allowed}
                patch['required']=list(patch['properties']) if operation=='create' else []
                if operation=='create':
                    patch['properties']['start']['description']='Timed: Norway-local date and clock. All-day: first included YYYY-MM-DD date.'
                    patch['properties']['end']['description']='Timed: end date and clock. All-day: LAST INCLUDED YYYY-MM-DD date, inclusive; for one day use the same date as start.'
                if operation=='create':branch['properties'].pop('event_handle',None)
                else:branch['required'].append('event_handle')
                branches.append(branch)
            parameters['oneOf']=branches
        if name=='calendar_lookup' and not primary_selector:
            from jarvis.assistant_queries import LOOKUP_UNAVAILABLE,active,available,lookup_bindings
            if active(state):
                refs=available(state)
                if not refs:raise ToolError('calendar_query_not_declared',LOOKUP_UNAVAILABLE,status='conflict')
                definition['function']['description']='Execute ONE of YOUR declared calendar selectors by its opaque query_reference. This is the actual fresh read; the declaration was not evidence. Returned continuation references retain scope and outcome ownership.'
                from jarvis.assistant_queries import lookup_parameters
                definition['function']['parameters']=lookup_parameters(refs)
                definition['primary_query_bindings']={ref:lookup_bindings(state,ref) for ref in refs}
        from jarvis.assistant_queries import REVISION_TOOL,revision_selector
        if name==REVISION_TOOL:
            eligible=self.calendar_revision_owners(state)
            if not eligible:
                raise ToolError('capability_not_available','No current read outcome can revise its dated selector.')
            definition['function']['parameters']['properties']['selector']=revision_selector(self.calendar_query_schema(state))
            definition['primary_work_bindings']=[[number] for number in eligible]
        if getattr(self.owner.provider,'assistant_primary_queries',False):
            from jarvis.assistant_primary_writing import earlier_statement_choices
            definition=earlier_statement_choices(definition,state)
            if state is not None and state.turn.get('primary_outcomes'):
                work=self.required_outcome_work(name)
                if work!='none':
                    from jarvis.assistant_outcomes import work_bindings
                    bindings=work_bindings(state,work,read_only=self.is_source_read(name))
                    if work=='governed_operation':
                        from jarvis.assistant_governed_operations import DATED_PREVIEWS,compatible_bindings,narrow_operation_arguments
                        bindings=compatible_bindings(name,bindings,state)
                        if name=='calendar_preview_revise' and not self.revisable_calendar_drafts(state):bindings=[]
                        parameters=definition['function']['parameters']
                        if name in DATED_PREVIEWS and bindings:
                            from jarvis.assistant_governed_operations import dated_target_handles,dated_target_selected
                            if all(dated_target_selected(state,ids[0]) for ids in bindings):
                                handles=sorted({handle for ids in bindings for handle in dated_target_handles(state,ids[0])})
                                for branch in [parameters,*parameters.get('oneOf',[])]:
                                    field=branch['properties'].get('event_handle')
                                    if field is not None:field['enum']=handles
                        bindings,operation_bindings=narrow_operation_arguments(name,parameters,bindings,state)
                        if operation_bindings:definition['primary_operation_bindings']=operation_bindings
                    definition['primary_work_bindings']=bindings
        if name=='event_journey' and state is not None and state.turn.get('prior_appointment_timing_selected'):
            events=state.turn.get('focusable_event_handles',[])
            if events:
                definition['function']['parameters']['properties']['event_handle']['enum']=list(events)
                definition['function']['description']=(
                    'Check a drive for one occurrence returned by your reopened calendar window. A disabled '
                    'saved-home route returns its permission reason before looking up locations. Use another '
                    'route only with allowed inputs. No household action.')
        if (name=='home_discover'
                and 'browse_catalogue' in definition['function']['parameters']['properties']):
            name_filter=definition['function']['parameters']
            browse=deepcopy(name_filter)
            browse['properties'].pop('query')
            browse['required'].append('browse_catalogue')
            name_filter['properties'].pop('browse_catalogue')
            definition['function']['parameters']={'oneOf':[browse,name_filter]}
            if state is not None and state.turn.get('primary_focus_enabled'):
                from jarvis.assistant_outcomes import home_discovery_browse_owners,work_bindings
                if recoverable:=home_discovery_browse_owners(state):
                    owners=work_bindings(state,'none',read_only=True)
                    if broader:=[ids for ids in owners if tuple(ids) in recoverable]:
                        definition['primary_work_bindings']=owners
                        definition['primary_home_browse_bindings']=broader
                        definition['function']['description']+=' After your empty filtered result, choose its unfiltered browse or read an already discovered entity handle.'
        return definition

    @property
    def previous_answer_read_limit(self):
        """Bound the reusable proof set and its exact revalidation budget."""
        policy=getattr(self.owner.provider,'policy',None)
        return 8 if getattr(policy,'assistant_profile',None)=='qwen9b_primary_v10' else 4

    def previous_answer_reference(self,state):
        """Offer only the latest host-created, read-only answer capability."""
        if state is None:return ''
        prior=state.last_answer or {}
        handle=prior.get('answer_handle','')
        row=state.handles.get(handle,{})
        if (row.get('kind')!='answer' or prior.get('receipt_handles') or prior.get('reviewed_pending_handles')
                or prior.get('clarification') or prior.get('context_effect')
                or len(prior.get('evidence_handles',[]))>self.previous_answer_read_limit):return ''
        return handle

    def final_reference_values(self,state,previous_answer=''):
        """Current reads expose current proofs; presentation edits keep bindings.

        This follows the primary's declared work, without interpreting the user
        request or selecting a source. Old topics remain available to read, but
        are not offered as proof for a new read-based answer.
        """
        if standalone_reply(state):return []
        plan=state.turn.get('request_plan') or {}
        fresh=(getattr(self.owner.provider,'assistant_compact_context',False)
            and getattr(self.owner.provider,'assistant_request_planning',True)
            and plan.get('requested_presentation') not in ('shorten','translate','simplify')
            and any(part.get('read_tools') or part.get('work_tools') for part in plan.get('parts',[])))
        proofs=[handle for handle in reversed(state.turn.get('evidence_handles',[]))
            if state.handles.get(handle,{}).get('kind')=='evidence']
        if (previous_answer and getattr(self.owner.provider,'assistant_agent_api',False)
                and plan.get('requested_presentation') in ('shorten','translate','simplify')):
            # This capability already contains the primary's exact previous
            # read bindings. A wording-only edit must not add an unrelated
            # old topic or an earlier incomplete calculation. Actual refresh
            # results remain selectable when a bound source has changed.
            return list(dict.fromkeys([previous_answer]+proofs))
        events=[]
        if fresh:
            for handle in proofs:
                value=state.handles.get(handle,{}).get('value',{})
                for event in (value.get('data') or {}).get('events',[]):
                    if not isinstance(event,dict):continue
                    for event_handle in [event.get('event_handle',event.get('handle')),*event.get('equivalent_event_handles',[])]:
                        if state.handles.get(event_handle,{}).get('kind')=='event':events.append(event_handle)
            # Transport continuation pages contain additional returned rows,
            # without a new source evidence envelope of their own. References
            # become eligible only after those rows have actually been shown.
            events.extend(handle for handle in state.turn.get('visible_event_handles',[])
                if state.handles.get(handle,{}).get('kind')=='event')
        else:
            proofs+=(state.last_answer or {}).get('evidence_handles',[])
            proofs+=[h for selection in state.source_selections for h in selection['handles'] if h in state.handles]
            events=[h for h,row in state.handles.items() if row['kind']=='event']
        if getattr(self.owner.provider,'assistant_outcome_ledger',False):
            # Mirror the existing delivery-time eligibility gate, not source
            # freshness itself. Old effects/metadata without a pure read
            # descriptor cannot be replayed. Actual rereads and comparison
            # remain mandatory when the primary selects an old readable proof.
            current=set(state.turn.get('evidence_handles',[]))
            superseded=set(state.turn.get('superseded_read_proofs',[]))
            proofs=[handle for handle in proofs if state.handles.get(handle,{}).get('kind')=='evidence'
                and (handle in current or handle not in superseded and state.evidence_reads.get(handle))]
        pending=[] if state.turn.get('prior_reply_explanation_selected') else [
            h for h,p in state.pending.items() if p['expires']>self.owner.clock() and p['binding']==state.binding]
        return list(dict.fromkeys(proofs+events+
            [p['id'] for p in self.owner.profile._data['members']]+
            pending+
            ([previous_answer] if previous_answer else [])))

    def calculation_writing_requirements(self,state):
        """Expose conditions of this outcome's actual calculation, not intent.

        The primary still writes the reply and selects its proofs. No numbers
        are calculated or prose inserted into its answer by this metadata.
        """
        if not getattr(self.owner.provider,'assistant_outcome_ledger',False):return []
        from jarvis.assistant_outcomes import CALCULATIONS,completed_calculation,rows_for
        packets=[];partial_legs=[];missing_journeys=False
        goals=state.turn.get('primary_outcomes',[])
        for goal in goals:
            if goal['work_need']=='new_journey_timing':
                owned=rows_for(state,goal['outcome_id'])
                latest=next((row for row in reversed(owned) if row['tool'] in CALCULATIONS),None)
                data=(latest.get('data') or {}) if latest else {}
                if latest and not latest.get('error') and data.get('missing_journey_inputs'):
                    missing_journeys=True
                    proof=state.handles.get(latest.get('evidence_handle'),{})
                    if (state.turn.get('primary_focus_enabled') and latest.get('status')=='partial'
                            and proof.get('kind')=='evidence'):
                        snapshot=(proof['value'].get('data') or {}).get('calculation_snapshot')
                        journeys=snapshot.get('journeys') if isinstance(snapshot,dict) else None
                        if isinstance(journeys,dict):
                            partial_legs.extend(leg for leg in journeys.values() if isinstance(leg,dict)
                                and type(leg.get('duration_minutes')) in (int,float)
                                and math.isfinite(leg['duration_minutes']) and leg['duration_minutes']>=0)
                # A revised or failed plan supersedes earlier arithmetic for
                # this goal. Never write an old margin beside new missing data.
                if latest and completed_calculation(latest):packets.append(data)
            elif goal['evidence_need']=='prior_answer':
                for handle in (state.last_answer or {}).get('evidence_handles',[]):
                    reference=state.handles.get(handle,{})
                    if (reference.get('kind')=='evidence'
                            and state.evidence_reads.get(handle,{}).get('tool') in CALCULATIONS):
                        packet=reference['value'];data=packet.get('data') or {}
                        row={'tool':state.evidence_reads[handle]['tool'],'status':packet.get('status'),
                            'data':data,'error':packet.get('error')}
                        if completed_calculation(row):packets.append(data)
        snapshots=[data['calculation_snapshot'] for data in packets if isinstance(data.get('calculation_snapshot'),dict)]
        legs=[leg for snapshot in snapshots if isinstance(snapshot.get('journeys'),dict)
            for leg in snapshot['journeys'].values() if isinstance(leg,dict)]
        def estimated_leg(leg):
            return re.search(r'estimat|anslag',str(leg.get('basis',''))+' '+str(leg.get('route_qualification','')),re.I)
        estimated=any(estimated_leg(leg) for leg in legs)
        usual_venue=any(leg.get('venue_basis')=='usual_activity' for leg in legs)
        requirements=[]
        if state.turn.get('primary_focus_enabled'):
            for data in packets:
                if data.get('direction')!='home_to_event':continue
                duration=data.get('duration_minutes')
                allowance=data.get('arrival_allowance_minutes')
                if not all(type(value) in (int,float) and math.isfinite(value) for value in (duration,allowance)):
                    continue
                try:leave=datetime.fromisoformat(data['leave_at'])
                except (KeyError,TypeError,ValueError):continue
                requirements.append(f'The checked outbound result gives {leave:%H:%M} as the departure time, '
                    f'with an estimated {duration:g}-minute drive and {allowance:g} minutes allowed for early arrival. '
                    'State these roles clearly. No further calculation is needed for this checked result.')
                if data.get('venue_basis')=='usual_activity':
                    requirements.append('Make leaving from home and assuming the usual venue explicit in the same sentence '
                        'as the departure time. The calendar did not confirm the appointment location.')
        if getattr(self.owner.provider,'assistant_primary_queries',False):
            residuals=list(dict.fromkeys(data['remaining_minutes'] for data in packets
                if type(data.get('remaining_minutes')) in (int,float) and math.isfinite(data['remaining_minutes'])))
            if len(residuals)==1:
                plan=state.turn.get('request_plan') or {}
                if (state.turn.get('primary_focus_enabled') and plan.get('requested_presentation')=='shorten'
                        and len(goals)==1 and goals[0]['evidence_need']=='prior_answer'
                        and len(packets)==len(snapshots)==1 and isinstance(snapshots[0].get('meal'),dict)):
                    margin=residuals[0]
                    if (margin>0 and estimated and usual_venue and plan.get('reply_language')=='en-GB'
                            and self.previous_answer_reference(state)
                            and snapshots[0].get('practical_feasibility')==
                            'not_established_without_parking_preparation_and_delays'):
                        return [(f'The remaining time for unmeasured parking, preparation and delays is about {margin:g} minutes, '
                            'assuming the usual venue. Put the amount next to a remaining-time role, for example '
                            '“That leaves about … minutes for parking, preparation and delays.” '
                            'Report the margin of the estimated durations. Practical fit depends on the unmeasured time. '
                            'Only report duration fit, and keep the estimate and venue basis. '
                            'Keep the previous-answer evidence reference and the same conditions while shortening.')]
                    result_role='shortfall' if margin<0 else 'remaining margin'
                    condition=(f'Lead with the {result_role} of {abs(margin):g} minutes before parking, preparation and delays. ')
                    if estimated:
                        marker={'en-GB':'about','nb-NO':'omtrent','nn-NO':'om lag'}.get(plan.get('reply_language'),'about')
                        condition+=f'Keep an estimate qualifier such as “{marker}” next to that number. '
                    if usual_venue:
                        condition+='Keep the usual venue assumption with the result. '
                    return [condition+'Leave out repeated names, dates and intermediate times.']
                requirements.append(('The margin based on the estimated journeys is about ' if estimated else 'The actual calculated residual is ')+format(residuals[0],'g')+
                    ' minutes before unmeasured parking, preparation and delays. State this numeric margin (or shortfall if negative), rather than only saying a small margin or that it fits. Lead with the practical result; repeated appointment dates and names may be omitted when shortening.')
        if missing_journeys:
            requirements.append('Ask only for the actual missing journey input identified by this calculation, such as the venue or the duration of that leg. A driving mode does not establish who drives; do not add a speculative driver question or treat the missing duration as zero.')
        if estimated or any(estimated_leg(leg) for leg in partial_legs):
            requirements.append('For quoted durations, totals or margins that depend on an estimated journey leg, explicitly use approximate/estimated wording, including in a shortened reply.')
        if usual_venue or any(leg.get('venue_basis')=='usual_activity' for leg in partial_legs):
            requirements.append('For a route or conclusion marked venue_basis=usual_activity, state that this part assumes the usual venue; its appointment location is not confirmed. Preserve this in a shortened reply too.')
        if any(snapshot.get('practical_feasibility')=='not_established_without_parking_preparation_and_delays' for snapshot in snapshots):
            requirements.append('The remaining margin is before unmeasured parking, preparation and delays. A duration-only fit does not confirm practical feasibility; do not lead with an unconditional yes or a guarantee that it fits.')
        return requirements

    def native_finish(self,state=None,*,canonical=False):
        presentation=''
        previous_venues = None
        translation_terms = {}
        answer=deepcopy(self.definitions['finish']['function']['parameters']['properties']['answer'])
        if state is not None:
            language=reply_language_instruction(state.turn.get('request_plan'))
            if language:answer['description']+=' '+language
            answer['description']+=' '+reply_presentation_instruction(state.turn.get('request_plan'))
            if state.turn.get('calendar_series_scope_selected'):
                from jarvis.assistant_governed_operations import calendar_write_scope
                scope=calendar_write_scope(acknowledgement=state.turn.get('calendar_series_acknowledgement_selected'))
                answer['description']+=' '+scope['reply_scope']
            if state.turn.get('prior_reply_explanation_selected'):
                answer['description']+=(' Explain what the earlier reply actually said and what its selected source records. '
                    'Name the source detail supporting the claim. If the source gives only a general category, '
                    'identify that category and acknowledge any extra specificity you inferred. '
                    'Keep an old proposal as historical context.')
            if state.turn.get('prior_appointment_topic_selected'):
                answer['description']+=(' Recall the previously discussed activity only, as past conversation. '
                    'Leave out its date, clock, venue and travel details. Current appointment or departure details '
                    'need a separately chosen fresh read.')
            if state.turn.get('development_status_selected'):
                answer['description']+=(' Cite the current case read and state its recorded test result, if present. '
                    'If asked whether the tests passed and the case gives no outcome, say that results are not yet recorded. '
                    'An opened, queued or running case alone supplies no test outcome. Omit an estimated completion time, '
                    'wait duration or inferred clock unless the selected case evidence actually supplies it.')
            if state.turn.get('standalone_social_selected'):
                answer['description']+=' Reply briefly to the current greeting, thanks or farewell without earlier operation claims.'
            if state.turn.get('primary_focus_enabled'):
                answer['description']+=(' For a new standalone greeting, greet the user briefly. Keep earlier work as '
                    'conversation history unless the current request asks to revisit it.')
                observations=state.turn.get('read_observations',[])
                if any(row['tool']=='weather_read' and row['status'] in ('ok','partial')
                        and any(forecast.get('place_basis')=='home-area forecast'
                            for forecast in (row.get('data') or {}).get('forecasts',[]))
                        for row in observations):
                    answer['description']+=(' When citing this forecast, explicitly say it covers the home area. '
                        'Use its checked local day and describe a probability as a chance of precipitation. '
                        'For an appointment, explain only conditional effects if its weather or outdoor setting is unknown.')
                if any(row['tool']=='docs_read' and row['status']=='ok' for row in observations):
                    answer['description']+=(' Present the requested guide contents as instructions attributed to the guide. '
                        'Say what it tells the reader to do, including its final check when requested. '
                        'Use separate sentences for its instructions and independent source findings. '
                        'For a separate dated plans question, name the relevant appointment and its recorded start '
                        'from the calendar read when available. '
                        'Cite the actual document pages. Claim performed checks only with confirmed receipts.')
                from jarvis.assistant_required_inputs import required
                if any('saved_routine_state' in required(state,goal['outcome_id'])
                        for goal in state.turn.get('primary_outcomes',[])):
                    answer['description']+=(' Describe the existing routines as observed suggestions and say whether '
                        'they run automatically according to the inspection. Describe the current state in present '
                        'tense without reporting a new save or activation.')
                if any(row.get('effect')=='household_goal' and row.get('status')=='uncertain'
                        for handle,row in state.receipts.items() if handle in state.turn.get('receipt_handles',[])):
                    answer['description']+=(' The current saved goal returned a partial or uncertain result. Lead with '
                        'the observed limitation and report the failed steps from the result. Do not say the goal '
                        'completed successfully or restate attempted steps as completed actions.')
                if any(row.get('effect')=='assistant_policy_changed' and row.get('status')=='confirmed'
                        for handle,row in state.receipts.items() if handle in state.turn.get('receipt_handles',[])):
                    answer['description']+=(' Describe the confirmed scope of the setting change. Mention edits to '
                        'retained details only if a separate current memory receipt supports them.')
            from jarvis.assistant_required_inputs import standings_labels
            labels=standings_labels(state)
            if labels:
                answer['enum']=labels
                answer['description']+=' For your selected verified standings display, select a label from the enum and cite the current standings read. The table rows are rendered from that source, without an extra prose caption.'
            from jarvis.assistant_governed_operations import calendar_review_captions,reminder_review_captions
            now=self.owner.clock()
            captions=reminder_review_captions(state,now)
            if captions:
                answer['enum']=captions
                answer['description']='Choose a caption for your actual unsaved reminder. The displayed review provides its checked date, time and recipient.'
            captions=calendar_review_captions(state,now,self.owner.profile._data['revision'])
            if captions:
                answer['enum']=captions
                answer['description']='Choose a caption for the current unsaved appointment draft and select its actual pending reference. Its checked fields are displayed separately for review.'
            if getattr(self.owner.provider,'assistant_compact_context',False):
                answer['description']+=' For a sourced fact or preparation question, give the supported information and stop. Do not invent optional substitutes, extra kit or hypothetical advice.'
                answer['description']+=' For preparation combine current notes with compatible usual kit: mentioning some items in the notes does not cancel other usual items unless there is an explicit replacement or conflict.'
                answer['description']+=' Keep each appointment’s date, actual location and notes bound to that same occurrence. Use its stated calendar location before a usual venue; a different session’s instructions or blank location are not evidence for this one. Include only the exact occurrences actually discussed in your event references.'
                answer['description']+=' Use the date from the current checked occurrence. Include its matching weekday only if useful. On a correction, use the corrected read.'
                answer['description']+=' Group common preparation only when every grouped activity supports it. Keep each session’s special instructions separate; never fill one event’s blank notes with another event’s kit. For a weekly preparation question, lead with the practical priorities instead of reciting each calendar row.'
                if state.turn.get('primary_focus_enabled') and any(
                        row.get('tool') in ('event_journey','plan_between_events')
                        and (row.get('error') or {}).get('code')=='home_routing_not_approved'
                        for row in state.turn.get('outcome_observations',[])):
                    answer['description']+=(' If the journey outcome is still blocked by disabled saved-home '
                        'routing, identify the checked appointment and the route input still needed. Select '
                        'blocked for that outcome. A checked appointment start is not a departure time.')
                if any(p['kind']=='calendar' and p.get('created_turn_id')==state.turn.get('id') for p in state.pending.values()):
                    answer['description']+=' The current operation only prepared or revised an UNSAVED CALENDAR DRAFT. Explicitly say draft/proposal when describing that revision; do not say the saved appointment was changed. Give a brief natural acknowledgement; the host appends the exact readable review, so do not repeat all its fields.'
                if any(row.get('tool','').startswith('calendar_') and (
                        row.get('status') in ('unavailable','stale') or (row.get('coverage') or {}).get('failures')
                        or (row.get('coverage') or {}).get('refresh_limited')
                        or (row.get('data') or {}).get('source_limitations'))
                        for row in state.turn.get('read_observations',[])):
                    answer['description']+=(
                        ' Explain the affected calendar outcome’s observed limitation briefly; still answer every other completed outcome. '
                        if getattr(self.owner.provider,'assistant_outcome_ledger',False) else
                        ' The selected calendar read has a source limitation. Lead with the observed failed/stale refresh in one or two brief sentences, then stop. ')+(
                        'An empty cached result does not prove no upstream appointment or no required preparation. Do not invent a cause, list speculative causes, or offer to recreate an unverified missing event.')
        references={'type':'array','items':{'type':'string','maxLength':512},'maxItems':30,
            'description':'Choose the MINIMAL returned evidence/event handles and roster member IDs that directly support this answer. A calendar-query evidence handle supports the whole searched window; an event_handle selects precise appointment focus. For a whole week/weekend overview use the query proof without unnecessary event focus. Include the exact selected appointment for an appointment follow-up; no event for a birthday/general answer. An unrelated calendar cannot support a birthday. For shorten/translate/simplify you may choose the previous answer_handle to retain your own bindings. A pending_handle is only for its real proposal review. The host attaches actual receipts; never invent references.'}
        if state is not None:
            prior=state.last_answer or {}
            words=len(prior.get('answer','').split())
            limit=int(words*.75) if words>=16 else words-1
            if words:presentation+=' Only response_type=shorten has the limit of '+str(max(1,limit))+' words. simplify and translate have no shortening word limit.'
            plan=state.turn.get('request_plan') or {}
            requested=plan.get('requested_presentation')
            editing=requested in ('shorten','translate','simplify') or (
                requested is None and not getattr(self.owner.provider,'assistant_goal_first',False))
            previous_answer=self.previous_answer_reference(state) if editing else ''
            if previous_answer:
                target='that outcome’s references' if getattr(self.owner.provider,'assistant_outcome_ledger',False) else 'references'
                presentation+=' To shorten/translate/simplify the previous read-based reply, put '+previous_answer+' in '+target+'. It retains your own previous source choices; never put an internal reference in answer prose.'
                if state.turn.get('primary_focus_enabled'):
                    venue_roles=[]
                    kit_roles=[]
                    language=plan.get('reply_language')
                    bound=state.get(previous_answer,'answer')
                    focus=bound['event_handles']
                    events=[state.get(handle,'event')['event'] for handle in focus[:8]
                        if state.handles.get(handle,{}).get('kind')=='event']
                    if not focus:
                        from jarvis.assistant_answer_provenance import events_in_selected_evidence
                        proofs=[handle for handle in bound['evidence_handles']
                            if state.handles.get(handle,{}).get('kind')=='evidence']
                        events,_=events_in_selected_evidence(state,proofs)
                    for event in events[:8]:
                        activity=event.get('usual_activity') or event.get('usual_activity_reference') or {}
                        usual=activity.get('usual_venue')
                        recorded=event.get('location') or ''
                        if usual and usual.casefold()!=recorded.casefold():
                            role={'appointment':event.get('title'),'usual_venue':usual,'calendar_location':recorded}
                            if not focus and event.get('local_start_date'):
                                role['local_start_date']=event['local_start_date']
                            venue_roles.append(role)
                        if requested == 'translate':
                            for label in activity.get('equipment_labels', []):
                                original = label.get(prior.get('reply_language'))
                                translated = label.get(language)
                                if original and translated and re.search(
                                        r'(?<!\w)' + re.escape(original) + r'(?!\w)', prior['answer'], re.I):
                                    translation_terms[original] = translated
                        if focus:
                            labels=[{'source':label['source'],'term':label[language]}
                                for label in activity.get('equipment_labels',[]) if language in label]
                            if labels:
                                kit_roles.append({'appointment':event.get('title'),'usual_equipment_labels':labels})
                    if venue_roles:
                        previous_venues = {
                            'items': venue_roles,
                            'basis': 'Venue roles in the previous reply’s supporting records, subject to source refresh.',
                            'instruction': 'A blank calendar_location means this appointment has no recorded venue. '
                                'For a shorter or simpler reply about what to bring, keep the required kit and leave out '
                                'an incidental usual venue. When location matters or you translate it, keep it qualified '
                                'in a separate sentence, such as “The usual venue is …”, “Vanlig øvingssted er …” or '
                                '“Vanleg øvingsstad er …”. Use calendar_location for a dated venue.',
                        }
                    if kit_roles:
                        answer['description']+=(' Previous selected appointment equipment labels, subject to the same proof refresh. '
                            +json.dumps(kit_roles,ensure_ascii=False,separators=(',',':'))
                            +'. Preserve each kit concept mentioned in the previous reply and use the matching label for its wording. '
                            'Keep current organiser instructions and the original qualifications. Saved usual labels add no new requirements.')
            elif editing and prior.get('focus_event_handles'):
                presentation+=' shorten/translate/simplify must explicitly retain these exact preceding appointment references: '+', '.join(prior['focus_event_handles'])+'.'
            values=self.final_reference_values(state,previous_answer)
            if values:references['items']['enum']=values
            # One goal can cover a whole household week. Do not shrink the
            # existing 30-reference bound to four and force a source proof
            # plus five real occurrences into only three event slots.
            if editing and getattr(self.owner.provider,'assistant_compact_context',False):
                references['maxItems']=min(30,4*max(1,len(plan.get('parts',[]))))
        definition=function('reply_with_sources','Deliver the final Jarvis reply. Call alone with the declared fields. Use natural connected prose for everyday planning; preserve organiser restrictions and usual-venue qualifications. Tables/lists when requested.',
            {'response_type':{'type':'string',
                 'enum':permitted_reply_types(state.turn.get('request_plan'),state.turn.get('read_observations',[])) if state else permitted_reply_types(None,[]),
                 'description':'Your choice for the CURRENT turn: answer is natural connected prose; ask_user asks one missing detail needed to complete THIS request. An optional generic follow-up after a completed save is not a clarification. simplify explains the preceding reply in plainer language; it may use as many words as needed. translate changes its language. shorten is for an explicit request for fewer words. All three retain source qualifications. list/table are ONLY for an explicitly requested format, never the default for preparation or planning.'+presentation},
             'references':references,'answer':answer},
            ['answer','references','response_type'])
        if (state is not None and getattr(self.owner.provider,'assistant_compact_context',False)
                and not getattr(self.owner.provider,'assistant_outcome_ledger',False)):
            legend=[{'reference':handle,'read_tool':state.evidence_reads[handle]['tool']}
                for handle in values if handle in state.evidence_reads]
            references['description']+=' Actual source-reference legend: '+json.dumps(legend,separators=(',',':'))+'. A route/meal calculation uses its calculation read reference, not just the underlying event reference. Choose the exact supporting reads yourself.'
            event_legend=[]
            for handle in values:
                if state.handles.get(handle,{}).get('kind')!='event':continue
                event=state.handles[handle]['value'].get('event',{})
                event_legend.append({'reference':handle,**{k:event.get(k) for k in ('title','start','end','location')}})
                if len(event_legend)>=12:break
            if event_legend:
                references['description']+=' Actual appointment-reference legend: '+json.dumps(event_legend,ensure_ascii=False,separators=(',',':'))+'. Choose the occurrence you mean, not every related activity. Query evidence describes the search scope; another occurrence cannot supply this appointment’s venue or notes.'
            if getattr(self.owner.provider,'assistant_agent_api',False):
                from jarvis.assistant_agent_api import proof_legend
                legend=proof_legend(state,values)
                if legend:references['description']+=' Current proof index (metadata only): '+json.dumps(legend,ensure_ascii=False,separators=(',',':'))+'. Cite the matching profile proof for a profile fact; an appointment proof does not establish a birthday.'
        required_input=((state.turn.get('required_user_input') or state.turn.get('planning_input')) if state is not None
            and getattr(self.owner.provider,'assistant_compact_context',False) else None)
        if (required_input or (state is not None and getattr(self.owner.provider,'assistant_gate_planned_reply',False)
                and any(row['read_status']=='pending' for row in progress(state.turn.get('request_plan',{}),state.turn.get('read_observations',[]),
                    combined_results=getattr(self.owner.provider,'assistant_agent_api',False))))):
            definition['function']['name']='ask_user'
            definition['function']['description']=(
                'Ask ONE question for the required_user_input reported by the selected operation. No change was performed; its missing input must be supplied before continuing.'
                if required_input else
                'Ask ONE genuinely missing user detail. Your primary-declared source/calculation work is still incomplete; correct/read the available tools first. This cannot deliver a completed answer or ask permission to do an already-requested read.')
            definition['function']['parameters']['properties']['response_type']['enum']=['ask_user']
            answer['description']=('Ask one natural question for the affected outcome’s missing input; also briefly answer other completed independent outcomes. '
                if getattr(self.owner.provider,'assistant_outcome_ledger',False) else
                'One natural question for a genuinely missing input, with only the grounded partial facts needed to explain it. ')+(
                'Never claim unfinished source work is complete.')
            props=definition['function']['parameters']['properties']
            props['question']=props.pop('answer')
            definition['function']['parameters']['required']=['question','references','response_type']
        if (getattr(self.owner.provider,'assistant_continue_after_prose',False)
                or getattr(self.owner.provider,'assistant_outcome_ledger',False)):
            props=definition['function']['parameters']['properties']
            previous=(state.last_answer or {}).get('reply_language') if state else None
            languages=['en-GB','nb-NO','nn-NO']
            planned=((state.turn.get('request_plan') or {}).get('reply_language') if state is not None
                and getattr(getattr(self.owner.provider,'policy',None),'assistant_profile',None)=='qwen9b_primary_v10' else None)
            if planned in languages:
                # The same primary already chose the current language. Do not
                # let the terminal alias silently replace that choice.
                language={'type':'string','enum':(['same_as_previous'] if previous==planned else [])+[planned],
                    'description':'Write in your current declared reply language. Preserve proper names.'}
            else:
                language={'type':'string','enum':(['same_as_previous'] if previous in languages else [])+languages,
                    'description':'Choose the current reply language before writing. en-GB is British English; nb-NO is consistent Bokmål; nn-NO is Nynorsk only when requested. For a format-only edit or a bare name/place clarification keep the preceding reply language. Norwegian event titles alone do not change it. Preserve proper names.'}
            # Preserve the already-resolved answer/question shape. Rebuilding
            # properties here makes a missing-input question impossible.
            definition['function']['parameters']['properties']={
                'response_type':props['response_type'],'reply_language':language,
                **{key:value for key,value in props.items() if key!='response_type'}}
            definition['function']['parameters']['required'].append('reply_language')
        if getattr(self.owner.provider,'assistant_agent_api',False) and state is not None:
            props=definition['function']['parameters']['properties']
            allowed=[v for v in values if state.handles.get(v,{}).get('kind')!='event']
            props['references']['items']['enum']=allowed
            props['references']['description']='Current SOURCE PROOFS, roster IDs, previous-answer references or live draft references. A period overview uses its calendar-query proof. Event IDs belong only in context_appointments after a narrow lookup. '+props['references']['description']
            focused=[h for h in state.turn.get('focusable_event_handles',[])
                if h in values and state.handles.get(h,{}).get('kind')=='event']
            if focused:
                props['context_appointments']={'type':'array','maxItems':2,
                    'items':{'type':'string','enum':list(dict.fromkeys(focused))},
                    'description':'Optional one/two specific appointments to retain as the follow-up topic after a date/weekday/events lookup. Omit for a period overview. This is context focus, not a replacement for its source proof.'}
        if (getattr(self.owner.provider,'assistant_outcome_ledger',False) and state is not None
                and state.turn.get('primary_outcomes')):
            from jarvis.assistant_outcomes import final_schema,possible_results
            props=definition['function']['parameters']['properties']
            props['outcome_results']=final_schema(state,props['references']['items'].get('enum',[]))
            choices=list(dict.fromkeys(value for branch in props['outcome_results']['items']['oneOf']
                for value in branch['properties']['references']['items'].get('enum',[])))
            readers=[state.evidence_reads.get(value,{}).get('tool') for value in choices]
            legend=[]
            for value in choices:
                reader=state.evidence_reads.get(value,{}).get('tool')
                row={'reference':value,'kind':state.handles.get(value,{}).get('kind','member')}
                if reader:row['read_tool']=reader
                # Repeated reads of one tool need structural source/page/date
                # identity; do not repeat bodies, event inventories or legends.
                if reader and readers.count(reader)>1 and state.handles.get(value,{}).get('kind')=='evidence':
                    packet=state.handles[value]['value'];data=packet.get('data') or {}
                    if isinstance(data,dict):
                        row.update({key:data[key] for key in ('path','revision','start_line') if key in data})
                        if isinstance(data.get('query_scope'),dict):row['query_scope']={
                            key:deepcopy(data['query_scope'][key]) for key in ('start','end_exclusive','member_ids') if key in data['query_scope']}
                    row['source_ids']=[source['source_id'] for source in packet.get('sources',[]) if source.get('source_id')]
                legend.append(row)
            props['outcome_results']['description']=(
                'Select each outcome’s actual supporting proofs from its own observations. '
                'A query proof covers its searched window; a calculation proof supports its combined numbers. '
                'A previous-answer proof retains its source bindings for wording edits. A live draft is only review, not a write receipt. '
                'Context people/appointments belong in their separate context fields. Proof legend: '+
                json.dumps(legend,ensure_ascii=False,separators=(',',':')))
            props.pop('references')
            props['context_members']={'type':'array','maxItems':1,
                'items':{'type':'string','enum':[person['id'] for person in self.owner.profile._data['members']]},
                'description':'Optional one person to retain as conversation context; omit for broad overviews. This is neither a source proof nor speaker authentication.'}
            definition['function']['parameters']['required']=[key for key in
                definition['function']['parameters']['required'] if key!='references']+['outcome_results']
            requested=(state.turn.get('request_plan') or {}).get('requested_presentation')
            missing_input=any('needs_user' in choices for choices in possible_results(state).values())
            if requested=='shorten' and words>1 and limit>=1 and not required_input and not missing_input:
                # This is the existing whitespace-word policy, now also a
                # generation constraint. Capturing groups and explicit ASCII
                # whitespace are supported by the actual Ollama backend;
                # shorthand/noncapturing alternatives were not. The original
                # Unicode-aware final check remains authoritative.
                props['response_type']['enum']=['shorten']
                props['answer']['pattern']=r'^[^ \t\r\n]+([ \t\r\n]+[^ \t\r\n]+){0,'+str(limit-1)+'}$'
                props['answer']['description']='At most '+str(limit)+' words; preserve the practical conditions. '+props['answer']['description']
                if getattr(self.owner.provider,'assistant_primary_focus',False):
                    definition['_presentation_limits']={'primary_selected_presentation':'shorten',
                        'maximum_words':limit,'aim_for_words':max(1,int(limit*.7)),'previous_reply_words':words}
        if state is not None:
            requirements=self.calculation_writing_requirements(state)
            if not canonical and getattr(self.owner.provider,'assistant_primary_focus',False):
                from jarvis.assistant_primary_writing import observed_reply_context
                context=observed_reply_context(state)
                if requirements:context['calculation_conditions']=requirements
                if previous_venues:context['previous_appointment_venues']=previous_venues
                if translation_terms:
                    context['previous_answer_translation'] = {
                        'terms': translation_terms,
                        'instruction': 'Keep the items from the delivered answer. Use these source labels in the translation.'}
                if context:definition['_reply_observations']=context
            elif requirements:
                props=definition['function']['parameters']['properties']
                body=props['question'] if 'question' in props else props['answer']
                body['description']+=' CURRENT CALCULATION WRITING CONDITIONS: '+' '.join(requirements)
        if state is not None and previous_venues and not getattr(self.owner.provider,'assistant_primary_focus',False):
            props=definition['function']['parameters']['properties']
            body=props['question'] if 'question' in props else props['answer']
            body['description']+=' Previous selected appointment venue roles, subject to source refresh: '+json.dumps(previous_venues,ensure_ascii=False,separators=(',',':'))
        if getattr(self.owner.provider,'assistant_primary_queries',False):
            from jarvis.assistant_primary_writing import direct_question
            definition=direct_question(definition,state)
            if definition['function']['name']=='ask_user':
                from jarvis.assistant_primary_writing import QUESTION
                field=definition['function']['parameters']['properties']['question']
                # Reuse the existing direct-question format supported by this backend.
                field.setdefault('pattern',QUESTION)
                field['description']+=' Ask one direct question about the actual missing input, ending with a question mark.'
        if (state is not None and state.turn.get('primary_focus_enabled')
                and state.turn.get('documentation_catalogue_missing')
                and definition['function']['name']=='reply_with_sources'
                and any(goal.get('document_extent') in ('selected_excerpt','full_document')
                        for goal in state.turn.get('primary_outcomes',()))):
            from jarvis.assistant_outcomes import good
            if any(good(row) and row.get('source_read') and row.get('evidence_handle')
                    and row['tool'] not in DOCUMENTATION_READERS
                    for row in state.turn.get('outcome_observations',())):
                parameters=definition['function']['parameters']
                parameters['properties']['document_limitation']={
                    'type':'string','minLength':1,'maxLength':240,
                    'description':'State only the requested document’s availability in your chosen reply language, '
                    'for example, “The requested guide is unavailable locally.” Put other checked results in answer.'}
                parameters['required'].append('document_limitation')
        if state is not None and 'outcome_results' in definition['function']['parameters']['properties']:
            from jarvis.assistant_result_vectors import project
            definition['function']['parameters']=project(definition['function']['parameters'],state)
            if (not canonical and getattr(getattr(self.owner.provider,'policy',None),'assistant_profile',None)
                    =='qwen9b_primary_v10'):
                from jarvis.assistant_reply_wire import project_joint
                definition['function']['parameters']=project_joint(definition['function']['parameters'],state)
                from jarvis.assistant_result_vectors import project_input_proofs
                definition['function']['parameters']=project_input_proofs(definition['function']['parameters'],state)
                # Bind the same explicit proofs before authoring prose, in this one call.
                parameters=definition['function']['parameters'];fields=parameters['properties']
                parameters['properties']={**{key:value for key,value in fields.items() if key not in ('answer','question')},
                    **{key:fields[key] for key in ('answer','question') if key in fields}}
        return definition

    def decode_native_finish(self,args,state):
        """Transport expansion of the primary's explicit choices, not routing."""
        bound=(getattr(self.owner.provider,'assistant_continue_after_prose',False)
            or getattr(self.owner.provider,'assistant_goal_first',False)
            or getattr(self.owner.provider,'assistant_agent_api',False)
            or (getattr(self.owner.provider,'assistant_compact_context',False)
                and getattr(self.owner.provider,'assistant_request_planning',True)))
        definition=self.native_finish(state if bound else None,canonical=True)
        schema=deepcopy(definition['function']['parameters'])
        if 'question' in schema['properties']:
            # The coordinator normalises the ask_user transport alias first.
            schema['properties']['answer']=schema['properties'].pop('question')
            schema['required']=['answer' if key=='question' else key for key in schema['required']]
        if getattr(getattr(self.owner.provider,'policy',None),'assistant_profile',None)=='qwen9b_primary_v10':
            from jarvis.assistant_result_vectors import expand_input_proofs
            args=expand_input_proofs(args,schema,state)
        validate(args,schema)
        from jarvis.assistant_result_vectors import expand
        args=expand(args,state)
        if getattr(self.owner.provider,'assistant_outcome_ledger',False) and state.turn.get('primary_outcomes'):
            # These are exactly the primary's per-outcome selections, not
            # another model/host choice of facts or a second proof authority.
            args={**args,'references':list(dict.fromkeys([
                proof for outcome in args['outcome_results'] for proof in outcome['references']]+
                args.get('context_members',[])))}
        if 'reply_language' in args:
            language=args['reply_language']
            if language=='same_as_previous':language=(state.last_answer or {}).get('reply_language')
            if language not in ('en-GB','nb-NO','nn-NO'):raise ToolError('previous_language_missing','Choose a reply language; no previous primary language is available')
            state.turn['reply_language']=language
        if args['response_type'] not in permitted_reply_types(state.turn.get('request_plan'),state.turn.get('read_observations',[])):
            raise ToolError('primary_presentation_mismatch','Use the presentation you chose for this request; ask only for a necessary missing detail. A blocked source may be explained in prose.')
        evidence=[];events=[];members=[];pending=[]
        roster={p['id'] for p in self.owner.profile._data['members']}
        for reference in dict.fromkeys(args['references']+args.get('context_appointments',[])):
            if reference in roster:
                members.append(reference);continue
            row=state.handles.get(reference)
            if not row:raise ToolError('unknown_handle','Choose a reference returned in this conversation; no new source was selected by the host')
            if row['kind']=='event':events.append(reference)
            elif row['kind']=='evidence':evidence.append(reference)
            elif row['kind']=='answer':
                if args['response_type'] not in ('shorten','translate','simplify'):
                    raise ToolError('answer_reference_mode','A previous-answer reference is only for an explicitly selected presentation change. For a new question choose its source references yourself.')
                if reference!=self.previous_answer_reference(state):
                    raise ToolError('answer_reference_expired','Only the latest read-only answer can supply presentation references; choose current source handles instead.')
                value=row['value']
                events.extend(value['event_handles']);evidence.extend(value['evidence_handles']);members.extend(value['member_ids'])
                state.last_trace.append({'answer_reference_expanded':True,'event_bindings':len(value['event_handles']),
                    'read_sources':len(value['evidence_handles'])})
            elif row['kind']=='pending':
                if reference not in state.pending or state.pending[reference]['expires']<=self.owner.clock():
                    raise ToolError('pending_expired','That proposal is no longer available for review; inspect the current task before proposing again')
                pending.append(reference)
            else:raise ToolError('wrong_reference_type','Final references can name evidence, events, roster members or a live pending proposal, not '+row['kind'])
        mode=args['response_type']
        if getattr(self.owner.provider,'assistant_outcome_ledger',False):
            state.turn['_submitted_outcomes']={'outcome_results':deepcopy(args['outcome_results']),
                'source_references':deepcopy(args['references'])}
        answer=args['answer']
        if 'document_limitation' in args:
            limitation=args['document_limitation'].strip()
            if not limitation:
                raise ToolError('missing_argument','Explain the observed document limitation in your own words.',
                                missing=['document_limitation'])
            answer=limitation+'\n\n'+answer.strip()
        decoded={'answer':answer,'presentation':'none' if mode in ('answer','ask_user') else mode,
            'clarification':mode=='ask_user' or (mode in ('shorten','translate','simplify')
                and bool((state.last_answer or {}).get('clarification'))),
            'evidence_handles':list(dict.fromkeys(evidence)),
            'focus_event_handles':list(dict.fromkeys(events)),
            'focus_member_ids':list(dict.fromkeys(members)),'pending_review_handles':pending}
        from jarvis.assistant_answer_provenance import current_edit_evidence
        return current_edit_evidence(args,decoded,state,self.previous_answer_reference(state))

    def introduce_speaker(self,a,state):
        return self.assistant_context({**a,'operation':'introduce'},state)

    def clear_speaker(self,a,state):
        return self.assistant_context({'operation':'clear_identity'},state)

    def capabilities_list(self, a, state):
        requested = ['finish' if name=='reply_with_sources' else name for name in a.get('tool_names',[])]
        if getattr(self.owner.provider,'assistant_outcome_ledger',False):
            if not requested:raise ToolError('schema_name_required','Choose a registered capability name to load its exact schema. The capability index is already supplied; an empty catalogue query is not source progress.')
            if not set(requested)<=set(self.capability_names(state)):
                raise ToolError('unknown_tool','Choose a current registered capability name from the supplied index')
        if not requested:
            return result({'tools':self.index(state)})
        if not set(requested)<=set(self.definitions):
            raise ToolError('unknown_tool','Choose a named registered tool from the capability index')
        return result({'schemas':[self.exposed(n,state,requested=True) for n in requested]})

    def assistant_context(self, a, state):
        if a['operation']=='read_page':
            return state.get(a.get('page_handle',''),'page')
        if a['operation']=='clear_identity':
            state.introduced = None
            state.turn.setdefault('context_operations',[]).append('clear_identity')
        elif a['operation']=='introduce':
            member = a.get('member_id')
            quote = a.get('source_quote','')
            person = next((p for p in self.owner.profile._data['members'] if p['id']==member),None)
            speaker = current_speaker.get()
            if speaker.member_id and member!=speaker.member_id:
                raise ToolError('speaker_conflict','The voice reference differs from that introduction; please clarify')
            # A narrow source-claim check, not a general question router.
            if not person or not quote or quote not in state.turn['text'] or not re.search(r'\b'+re.escape(person['preferred_name'])+r'\b',quote,re.I):
                raise ToolError('ungrounded_introduction','An introduction must quote the current named user statement')
            if re.search(r'\b(not|never|pretend|said|if|suppose|ikke|ikkje|later som|sa at)\b|[?]',quote,re.I):
                raise ToolError('ambiguous_introduction','That is not an affirmative speaker introduction')
            if not re.search(r"\b(?:i am|i['’]m|this is|my name is|jeg er|jeg heter|eg heiter)\s+"+re.escape(person['preferred_name'])+r'\b|\b'+re.escape(person['preferred_name'])+r'\s+(?:speaking|here)\b',quote,re.I):
                raise ToolError('affirmative_introduction_required','A bare name can answer the preceding question, but does not introduce a speaker. Continue the original request with its clarified subject; do not ask for a formal introduction.')
            state.introduced = member
            state.turn.setdefault('context_operations',[]).append('introduce')
        manager = getattr(self.owner.container,'personality_manager',None)
        speaker = current_speaker.get()
        if a['operation'] in ('introduce','clear_identity') and getattr(self.owner.provider,'assistant_compact_context',False):
            person=next((p for p in self.owner.profile._data['members'] if p['id']==state.introduced),None)
            return result({'introduced_member':state.introduced,'introduced_name':person['preferred_name'] if person else None,
                'voice_member':speaker.member_id,'voice_basis':speaker.basis,
                'context_scope':'This conversation only; no voice verification, memory save or permission change.',
                'operation':a['operation']})
        last_answer=state.last_answer
        if state.turn.get('primary_focus_enabled'):
            from jarvis.assistant_agent_api import pending_context,proposal_review_status
            pending=pending_context(self,state)
            review_context={'pending_actions':pending,'proposal_review_status':proposal_review_status(pending)}
            if last_answer is not None:
                last_answer={key:value for key,value in last_answer.items() if key!='reviewed_pending_handles'}
        else:
            review_context={'pending_actions':[{'pending_handle':key,'summary':r['summary'],
                'expires_in':max(0,int(r['expires']-self.owner.clock()))} for key,r in state.pending.items()]}
        return result({'introduced_member':state.introduced,'voice_member':speaker.member_id,'voice_basis':speaker.basis,
                       'authentication':'These speaker references grant no authority.', 'tasks':state.tasks,
                       'last_answer':last_answer,'user_statements':state.utterances[-8:],'personality':manager.profile().context() if manager else {},
                       'last_typed_plan':state.last_plan if state.last_plan.get('expires',0)>self.owner.clock() else None,
                       **review_context})

    def adjust_work_plan(self,arguments,state):
        from jarvis.assistant_agent_api import adjust_work_plan
        return adjust_work_plan(self,arguments,state)

    async def execute(self, name, arguments, state, *, update_plan=True,invocation=None):
        from jarvis.assistant_queries import active,prepare,observe,revise,ReadInvocation,REVISION_TOOL
        if name==REVISION_TOOL:
            if not update_plan or name not in self.definitions:
                raise ToolError('calendar_revision_unavailable','This metadata capability is unavailable for this invocation.')
            self.sources.require_household()
            validate(arguments,self.exposed(name,state)['function']['parameters'])
            new_ref=revise(state,arguments['selector'],invocation,self.sources.range)
            return result({'query_reference':new_ref,'next_tool':'calendar_lookup','source_read_performed':False})
        ref=None
        if name=='reminder_preview_before_event' and (not active(state) or state.turn.get('primary_governed_choices') is None):
            raise ToolError('dated_target_read_required','Use a current owned dated lookup before proposing a relative reminder. No operation ran.')
        if active(state) and state.turn.get('primary_governed_choices') is not None:
            work=self.required_outcome_work(name,arguments)
            if work=='governed_operation':
                if (not update_plan or not isinstance(invocation,ReadInvocation) or invocation.turn_id!=state.turn['id']
                        or invocation.generation!=state.generation):
                    raise ToolError('outcome_binding_required','Use a current declared governed outcome; no operation ran.')
                from jarvis.assistant_governed_operations import require_matching_family
                require_matching_family(name,arguments,invocation.outcome_ids,state,work)
        if active(state) and update_plan:arguments,ref=prepare(name,arguments,state,invocation)
        try:
            value=await self._execute(name,arguments,state,update_plan=update_plan)
        except ToolError as exc:
            if (not ref or name!='calendar_lookup' or not state.turn.get('primary_focus_enabled')
                    or arguments['selector']['kind']!='events'
                    or exc.code not in ('event_changed','equivalence_changed')):
                raise
            from jarvis.assistant_queries import revision_owners,stale_occurrence_scope
            error={'code':exc.code,'message':exc.message,'retryable':False}
            if set(invocation.outcome_ids).intersection(revision_owners(state)):
                error['safe_recovery']=('Choose calendar_revise_scope for a fresh dated search, then use calendar_lookup '
                    'with the new query reference. The earlier window is a scope suggestion and needs a fresh read.')
                if scope:=stale_occurrence_scope(state,arguments['selector']):
                    error['prior_window_selector']=scope
                    error['safe_recovery'] += (
                        ' If the request still concerns this occurrence, use the prior_window_selector object as the selector '
                        'argument to calendar_revise_scope. Keep its dates, people and source references together. '
                        'An explicit new scope in the newest request takes precedence. '
                        'Use calendar_lookup with the returned query reference to perform the fresh read.'
                    )
            value=result(status='stale',error=error)
        return observe(value,ref,state,invocation,self.calendar_query_schema(state)) if ref else value

    def home_action_preflight(self,arguments,state):
        from jarvis.assistant_actions import ActionTools
        return ActionTools(self.owner,self.sources).home_action_preflight(arguments,state)

    async def _execute(self, name, arguments, state, *, update_plan=True):
        definition = self.definitions.get(name)
        if definition is None:
            raise ToolError('unknown_tool','No such registered tool',status='forbidden')
        if (name=='action_confirm' and isinstance(arguments,dict) and getattr(self.owner.provider,'assistant_agent_api',False)
                and arguments.get('pending_handle') not in self.confirmable_pending(state)):
            raise ToolError('proposal_not_reviewed','This current proposal has not been delivered for review. No confirmation or write was performed.')
        try:validate(arguments,definition['function']['parameters'])
        except ToolError as exc:
            if name=='memory_change' and exc.code=='invalid_time':
                raise ToolError('optional_validity_invalid','Correct the tool arguments yourself: stable preferences need no validity dates. Omit optional bounds, or resolve actually reported timing with the date utility. Do not ask the user for API timestamp syntax.') from exc
            raise
        if name=='finish':
            raise ToolError('finish_is_terminal','Finish is processed by the conversation coordinator')
        if not current_calendar_access.get().actor:
            raise ToolError('actor_required','Authenticated HA account context is required',status='forbidden')
        if name=='calendar_preview_revise' and getattr(self.owner.provider,'assistant_compact_context',False):
            validate(arguments,self.exposed(name,state)['function']['parameters'])
        effect='read' if self.is_source_read(name,arguments) else self.contracts.get(name,{}).get('effect','read')
        plan_arguments=None
        if name=='plan_between_events':plan_arguments=arguments
        elif name=='update_meal_plan':
            if followup:=state.turn.get('current_meal_followup'):
                if any(arguments[field]!=followup[field] for field in ('plan_handle','leg')):
                    raise ToolError('plan_scope_conflict','Use the selected dinner plan and its outstanding journey leg.',status='conflict')
                self.sources.duration_basis(arguments['minutes'],arguments['source_quote'],[state.turn['text']])
            plan=state.get(arguments['plan_handle'],'plan')
            if plan['expires']<=self.owner.clock():raise ToolError('plan_expired','Read the selected appointments again before updating this plan')
            plan_arguments=deepcopy(plan['arguments'])
            reports={r['leg']:r for r in plan_arguments.get('reported_journey_legs',[])}
            if plan_arguments.get('reported_journey_minutes'):
                reports[plan_arguments['reported_leg']]={'leg':plan_arguments['reported_leg'],
                    'minutes':plan_arguments['reported_journey_minutes'],'source_quote':plan_arguments['reported_journey_source_quote']}
            leg={'before_dinner':'to_home','after_dinner':'from_home'}[arguments['leg']]
            reports[leg]={'leg':leg,'minutes':arguments['minutes'],'source_quote':arguments['source_quote']}
            for field in ('reported_leg','reported_journey_minutes','reported_journey_source_quote'):plan_arguments.pop(field,None)
            plan_arguments['reported_journey_legs']=list(reports.values())
        if update_plan and plan_arguments is not None:
            self.sources.require_household()
            for handle in plan_arguments['event_handles']:state.get(handle,'event')
            texts=self.sources.duration_texts(state)
            inputs=[(plan_arguments['meal_minutes'],plan_arguments['meal_source_quote'])]
            if plan_arguments.get('reported_journey_minutes'):
                inputs.append((plan_arguments['reported_journey_minutes'],plan_arguments.get('reported_journey_source_quote')))
            inputs.extend((r['minutes'],r['source_quote']) for r in plan_arguments.get('reported_journey_legs',[]))
            verified=[self.sources.duration_basis(amount,quote,texts)['source_quote'] for amount,quote in inputs if amount]
            from datetime import datetime
            events=sorted([{'handle':h,**{k:state.get(h,'event')['event'][k] for k in ('title','start','end')}}
                for h in plan_arguments['event_handles']],key=lambda e:datetime.fromisoformat(e['start']).timestamp())
            request=plan.get('request',state.turn['text']) if name=='update_meal_plan' else next(
                (row['text'] for row in reversed(state.utterances) if plan_arguments['meal_source_quote'] in row['text']),state.turn['text'])
            expires=self.owner.clock()+1200
            state.last_plan={'operation':'plan_between_events','arguments':deepcopy(plan_arguments),'expires':expires,
                'plan_handle':state.handle('plan',{'arguments':deepcopy(plan_arguments),'expires':expires,
                    'validated_duration_quotes':list(dict.fromkeys(verified)),'request':request}),
                'request':request,'events':events,'journey_legs':{
                    'before_dinner':{'origin':events[0]['title'],'destination':'home'},
                    'after_dinner':{'origin':'home','destination':events[-1]['title']}},
                'status':'awaiting_read_result','basis':'Primary-selected planning inputs, not fresh source evidence.'}
        if name=='home_action':self.home_action_preflight(arguments,state)
        operation_key=digest([state.turn.get('id'),name,arguments])
        if name=='calendar_change_preview' and getattr(self.owner.provider,'assistant_agent_api',False):
            cached=state.turn.get('draft_results',{}).get(operation_key)
            pending=state.pending.get((cached or {}).get('data',{}).get('pending_handle'))
            if (pending and pending['expires']>self.owner.clock() and pending['binding']==state.binding
                    and pending['profile_revision']==self.owner.profile._data['revision']):
                from jarvis.assistant_actions import ActionTools
                ActionTools(self.owner,self.sources).write_access()
                return {**deepcopy(cached),'workflow_notice':
                    'This identical unsaved draft is already prepared in this turn. Use its current pending_handle for review; do not prepare it again. Reconsider unneeded declared steps with adjust_work_plan if necessary.'}
        tracked=effect not in ('read','draft','cancel','context')
        if tracked:
            if operation_key in state.effects:
                return state.effects[operation_key]
            state.effects[operation_key]=result(status='partial',error={'code':'effect_outcome_uncertain','retryable':False,
                'safe_recovery':'An identical operation was started. Reconcile the receipt or source; do not send it again automatically.'})
        if name=='update_meal_plan':
            value=await asyncio.wait_for(self.sources.plan_between_events(plan_arguments,state),20)
        elif name=='docs_search':
            self.sources.require_household()
            value = self.docs.search(arguments['query'],state,status=arguments.get('status','all'),cursor=arguments.get('cursor',''))
        elif name=='docs_read':
            self.sources.require_household()
            value = self.docs.read(arguments['document_handle'],state,section=arguments.get('section',''),cursor=arguments.get('cursor',''))
        else:
            method = getattr(self, name, None) or getattr(self.sources,name,None)
            if method is None:
                from jarvis.assistant_actions import ActionTools
                if not hasattr(self,'actions'):
                    self.actions = ActionTools(self.owner,self.sources)
                method = getattr(self.actions,name,None)
            if method is None:
                raise ToolError('adapter_unavailable','This registered service adapter is unavailable',status='unavailable')
            value = method(arguments,state)
            if inspect.isawaitable(value):
                value = await asyncio.wait_for(value,20)
        value=redact_data(value)
        if update_plan and plan_arguments is not None and value.get('data'):
            data=value['data']
            state.last_plan.update({'status':'ready' if data['journey_coverage_complete'] else 'awaiting_journey_input','events':deepcopy(data['events']),
                'previous_calculation':{k:data[k] for k in ('meal_minutes','gap_minutes','remaining_minutes','journey_coverage_complete')},
                'previous_journeys':{leg:{'minutes':r.get('duration_minutes'),'origin':r.get('origin'),
                    'destination':r.get('destination'),'basis':r.get('basis',r.get('venue_basis'))} for leg,r in data['journeys'].items()},
                'basis':'Previous selected typed inputs, not fresh evidence. A supplied leg needs a new calculation.'})
            if getattr(self.owner.provider,'assistant_agent_api',False):
                missing=deepcopy(data.get('missing_journey_inputs',[]))
                if missing:
                    # The adapter, not user-text matching, establishes that
                    # this selected calculation still lacks a journey input.
                    # Other planned reads remain available before the question.
                    detail={'code':'journey_input_missing','missing':missing,
                        'message':'A selected journey duration/venue is missing. Preserve the known journey and ask for the missing leg; total feasibility remains unknown.'}
                    state.turn['planning_input']=detail
                    state.awaiting={'operation':'update_meal_plan','plan_handle':state.last_plan['plan_handle'],
                        'original_request':state.last_plan['request'],'required_fields':missing,
                        'reason':detail['message'],'expires':expires,'turn_id':state.turn.get('id')}
                else:
                    state.turn.pop('planning_input',None)
                    if state.awaiting.get('operation')=='update_meal_plan':state.awaiting={}
        value = self.page(value,state,maximum=getattr(self.owner.provider,'assistant_result_characters',7000))
        if update_plan:
            data=value.get('data') or {}
            rows=data.get('events',[]) if isinstance(data,dict) else []
            if not isinstance(rows,list):rows=[]
            returned=[row.get('event_handle',row.get('handle')) for row in rows if isinstance(row,dict)]
            if isinstance(data,dict):returned.append(data.get('event_handle'))
            visible=state.turn.setdefault('visible_event_handles',[])
            for handle in returned:
                if isinstance(handle,str) and state.handles.get(handle,{}).get('kind')=='event' and handle not in visible:
                    visible.append(handle)
            if name=='calendar_lookup' and (arguments['selector']['kind'] in ('date','weekday','events')
                    or arguments['selector']['kind']=='window' and state.turn.get('prior_appointment_timing_selected')):
                focused=state.turn.setdefault('focusable_event_handles',[])
                for handle in returned:
                    if isinstance(handle,str) and state.handles.get(handle,{}).get('kind')=='event' and handle not in focused:
                        focused.append(handle)
        if tracked:
            state.effects[operation_key]=value
        if name not in ('capabilities_list','assistant_context','adjust_work_plan') and value.get('status') in ('ok','ok_empty','partial','stale'):
            value = state.evidence(value)
            # Only explicit, typed read operations can be refreshed. Context
            # changes, previews, research requests and effects are never replayed.
            dates={'time_resolve','date_weekday','date_period','date_days_ahead','date_validate'}
            pure=self.is_source_read(name,arguments) or name in dates|{'household_read','preparation_read'}
            if pure and name not in {'introduce_speaker','clear_speaker','web_search'}:
                descriptor={'tool':name,'arguments':deepcopy(arguments)}
                if name in dates:descriptor['immutable']=True
                if name=='calendar_lookup' and arguments['selector']['kind'] in ('events','continue'):
                    selector=arguments['selector']
                    descriptor={'tool':'calendar_read' if selector['kind']=='events' else 'calendar_continue',
                        'arguments':{k:deepcopy(v) for k,v in selector.items() if k!='kind'}}
                elif name in {'calendar_lookup','calendar_weekday','calendar_period','calendar_date','calendar_upcoming','calendar_window','calendar_search'}:
                    # Refresh the chosen absolute window, never reinterpret an
                    # earlier "tomorrow/next Monday" under a later clock.
                    query=state.turn['calendar_queries'][-1]
                    purpose=(arguments.get('selector',{}).get('query') if name=='calendar_lookup' else arguments.get('query'))
                    descriptor={'tool':'calendar_search','arguments':{'start':query['start'],'end':query['end'],
                        'member_ids':query['members'],'source_handles':query['sources'],
                        **({'query':purpose} if purpose else {})}}
                state.evidence_reads[value['evidence_handle']]=descriptor
        if name=='calendar_change_preview' and getattr(self.owner.provider,'assistant_agent_api',False) and value.get('status')=='needs_confirmation':
            state.turn.setdefault('draft_results',{})[operation_key]=deepcopy(value)
        return value

    @staticmethod
    def page(value, state, maximum=7000):
        """Bound whole records, with an explicit continuation for omitted data."""
        maximum=max(7000,min(16000,int(maximum)))
        body_maximum=maximum-2000
        if len(json.dumps(value,ensure_ascii=False,default=str))<=maximum:
            return value
        data = value.get('data')
        if isinstance(data,dict):
            value = deepcopy(value)
            def text_reference(item):
                if isinstance(item,str) and len(json.dumps(item,ensure_ascii=False))>4500:
                    next_page=None
                    for end in range(len(item),0,-2000):
                        start=max(0,end-2000)
                        next_page=state.handle('page',result({'text':item[start:end],'character_offset':start,
                            'total_characters':len(item),'next_page_handle':next_page},sources=value.get('sources',[])))
                    return {'preview':item[:300],'preview_is_partial':True,'full_text_page_handle':next_page,'total_characters':len(item)}
                if isinstance(item,dict):return {k:text_reference(v) for k,v in item.items()}
                if isinstance(item,list):return [text_reference(v) for v in item]
                return item
            groups = list(text_reference(data).items())
            first,rest = {},{}
            for key,item in groups:
                if len(json.dumps({**first,key:item},ensure_ascii=False,default=str))<body_maximum:
                    first[key]=item
                elif isinstance(item,list):
                    chosen=[]
                    for row in item:
                        if len(json.dumps({**first,key:chosen+[row]},ensure_ascii=False,default=str))>=body_maximum:break
                        chosen.append(row)
                    if chosen:first[key]=chosen
                    if len(chosen)<len(item):rest[key]=item[len(chosen):]
                else:rest[key]=item
            if rest:
                # A provider cursor advances to the NEXT source page only
                # after every record of this page has actually been exposed.
                if 'cursor' in first:rest['cursor']=first.pop('cursor')
                if 'next_page_tool' in first:rest['next_page_tool']=first.pop('next_page_tool')
                if not first:raise ToolError('result_requires_narrowing','One source record exceeds the structured result bound; narrow the requested fields',status='partial')
                value['data']=first
                if rest:
                    value['coverage']={**value.get('coverage',{}),'continued':True,
                        'page_handle':state.handle('page',result(rest,status=value['status'],sources=value.get('sources',[])))}
                    value['continuation']={'tool':'assistant_context','arguments':{
                        'operation':'read_page','page_handle':value['coverage']['page_handle']}}
                    value['status']='partial'
            else:value['data']=first
            if len(json.dumps(value,ensure_ascii=False,default=str))>maximum:
                # Keep the original bounded page intact if only this redundant
                # convenience cue would exceed it. coverage.page_handle remains
                # the same exact continuation capability in either format.
                value.pop('continuation',None)
            if len(json.dumps(value,ensure_ascii=False,default=str))>maximum:
                raise ToolError('result_requires_narrowing','The source metadata exceeds the bounded result; narrow the source set',status='partial')
            return value
        raise ToolError('result_requires_narrowing','The source result is too large; narrow the source query',status='partial')
