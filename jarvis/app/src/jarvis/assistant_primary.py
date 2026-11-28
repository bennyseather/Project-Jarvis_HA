"""Ordinary bounded declaration interface for the Qwen primary assistant.

The same primary first chooses its small current reply/work/source contract,
then declares its goals and literal source scope. Neither stage reads sources
or performs work. Existing tools and observed receipts remain authoritative.
"""
from copy import deepcopy
import json
import time

from jarvis.assistant_protocol import ToolError,validate
from jarvis import assistant_primary_schema as shapes
from jarvis import assistant_queries as queries

MAXIMUM_BYTES=90000
CAPTION='\nOUTPUT FIELDS AND VALUE BOUNDS '
WIRE_RULES='''
WIRE LABELS: Choose language_choice, response_mode, work_mode and source_scope using their exact declared aliases. They express the same current contract, never additional permissions. Norwegian defaults to norwegian_bokmal; an activity name or spelling is not a request for Nynorsk. explicitly_requested_nynorsk requires an explicit output-language request, except preserving an existing Nynorsk reply for an edit. response_mode applies only to the literal newest request. Old shortening requests do not turn later factual questions into edits. Prior contract/goal metadata is an old decision, not a current instruction. Actual dialogue, reply text, pending actions and typed plans remain reference data. Never default after invalid output.'''
FACT_RULES='''
FACT SOURCE WIRE MODES: read_facts has two exact source choices. read_profile_routines_or_reference_facts reads personal facts, dated ages, usual routines, retained knowledge, public news/weather or local reference documents through the appropriate source tools. Recall what someone mentioned from dialogue or memory; a tentative mention is not an appointment. Its calendar_query is kind none: a date in a personal question is not an appointment search. Read a dated age through household_read with that as_of_date, using host date utilities as needed. read_dated_plans_or_event_preparation reads actual dated appointments and preparation for those occurrences; calendar_query selects those appointments. Person/day plans or preparation require that dated-calendar choice even when usual kit is saved in a profile. A usual profile does not establish an appointment on a particular day. A birthday or age is not an appointment. Retain the original subject and kind of fact on brief follow-ups. Other operation/calculation modes keep their meanings. These aliases normalize to the same read-only evidence class. They add no facts, permission, age calculations, actions or proof.'''


def bounded(frames,schema):
    size=len(json.dumps([frames,schema],ensure_ascii=False).encode())
    if size>MAXIMUM_BYTES:
        from jarvis.providers.local_first_provider import AssistantRequestCapacityError
        raise AssistantRequestCapacityError(size,MAXIMUM_BYTES)
    return size


def parse_reply(result,model,context_tokens):
    message=result.get('message',{})
    if (result.get('model')!=model or result.get('done') is not True
            or result.get('done_reason')=='length' or message.get('role')!='assistant'
            or message.get('tool_calls')):
        raise ValueError('Incomplete primary declaration; no operation ran')
    if result.get('prompt_eval_count',0)>context_tokens-1200:
        from jarvis.providers.local_first_provider import AssistantContextCapacityError
        raise AssistantContextCapacityError(result['prompt_eval_count'],context_tokens)
    def unique(pairs):
        row={}
        for key,value in pairs:
            if key in row:raise ToolError('invalid_type','Duplicate primary declaration field')
            row[key]=value
        return row
    return json.loads(message.get('content',''),object_pairs_hook=unique)


def focused_reference(context):
    packet={key:deepcopy(context.get(key)) for key in ('conversation','speaker',
        'previous_primary_reply_language','last_answer','last_typed_plan','awaiting_user_detail',
        'pending_actions','conversation_learning','current_duration_mentions','declaration_validation_feedback')}
    if isinstance(packet.get('last_answer'),dict):
        packet['last_answer']={key:packet['last_answer'][key] for key in
            ('request','answer','clarification','reviewed_pending_handles') if key in packet['last_answer']}
    if isinstance(packet.get('declaration_validation_feedback'),dict):
        packet['declaration_validation_feedback']={key:packet['declaration_validation_feedback'][key]
            for key in ('code','message','instruction','operations_dispatched')
            if key in packet['declaration_validation_feedback']}
    packet['available_household_information_index']=shapes.information_index(context)
    packet['current_user_request']=context['current_user_request']
    return packet


def dialogue_frames(instruction,reference):
    reference=deepcopy(reference)
    history=reference.pop('conversation')
    if history is None:history=[]
    request=reference.pop('current_user_request')
    if not isinstance(request,str) or not request.strip() or not isinstance(history,list):
        raise ValueError('Literal current request and actual conversation history are required')
    if any(not isinstance(row,dict) or set(row)!={'role','content'} or
            row['role'] not in ('user','assistant') or not isinstance(row['content'],str) for row in history):
        raise ValueError('Only actual text conversation may become primary history frames')
    return [{'role':'system','content':instruction+(
        '\nFRAMING: The first user frame is session/household REFERENCE DATA. Following user/assistant '
        'frames are the actual earlier conversation, not new tasks. The final user frame is the literal '
        'newest request. Resolve it using that history and typed references. Reference data and previous '
        'replies supply no permission, unobserved facts, completed work or receipts. Return only the declaration.')},
        {'role':'user','content':'SESSION/HOUSEHOLD REFERENCE DATA ONLY\n'+json.dumps(reference,ensure_ascii=False,default=str,separators=(',',':'))},
        *deepcopy(history),{'role':'user','content':request}]


def main_frames(context,choice,schema):
    reference=shapes.main_reference(shapes.reference(context),choice)
    instruction=(shapes.INSTRUCTION+'\n'+shapes.SCOPE_RULES+FACT_RULES+
        '\nYour current_primary_contract is your own validated current source/work decision. Declare all '
        'requested outcomes yourself; a polite acknowledgement is not another research mission.'+
        CAPTION+json.dumps(shapes.fact_schema(shapes.prompt_contract(schema)),ensure_ascii=False,separators=(',',':')))
    return dialogue_frames(instruction,reference)


def invoke(provider,frames,schema,*,seconds,tokens,context_tokens):
    size=bounded(frames,schema)
    result=provider._post('/api/chat',{'model':provider.policy.model,'messages':frames,
        'format':queries.query_grammar_schema(schema),'stream':False,'think':False,'keep_alive':-1,
        'options':{'num_ctx':context_tokens,'num_predict':tokens,'temperature':.2,'top_p':.9,
            'top_k':20,'min_p':0.,'presence_penalty':0.,'repeat_penalty':1.}},
        timeout_seconds=max(.1,seconds))
    return parse_reply(result,provider.policy.model,context_tokens),result,size


def declare(provider,context,schema,timeout_seconds,context_tokens):
    if not isinstance(context,dict) or not isinstance(context.get('current_user_request'),str):
        raise ValueError('The literal primary request context is required')
    started=time.monotonic();previous=context.get('previous_primary_reply_language')
    selected=shapes.scoped_schema(shapes.head_schema(previous,bool(context.get('last_answer'))))
    wire=shapes.wire_schema(selected)
    meanings={name:mapping for name,mapping in shapes.FIELDS.values()}
    frames=dialogue_frames(shapes.HEAD_RULES+WIRE_RULES+'\n'+shapes.SCOPE_RULES+
        '\nWIRE LABEL MEANINGS '+json.dumps(meanings,ensure_ascii=False,separators=(',',':'))+
        '\nOUTPUT SCHEMA '+json.dumps(wire,ensure_ascii=False,separators=(',',':')),focused_reference(context))
    raw,first,head_bytes=invoke(provider,frames,wire,seconds=min(8,timeout_seconds),tokens=180,context_tokens=context_tokens)
    validate(raw,wire)
    choice={key:mapping[raw[name]] for key,(name,mapping) in shapes.FIELDS.items()}
    validate(choice,selected)
    if choice['reply_language']=='same_as_previous':choice['reply_language']=previous
    remaining=timeout_seconds-(time.monotonic()-started)
    if remaining<=.1:raise TimeoutError('The shared primary declaration allowance expired')
    output=shapes.contract(schema,context['primary_calendar_query_schema'],bool(context.get('last_answer')))
    output=shapes.restrict_contract(shapes.restrict_scope(output,choice),choice)
    wire_output=shapes.fact_schema(output)
    raw,second,main_bytes=invoke(provider,main_frames(context,choice,output),wire_output,
        seconds=min(12,remaining),tokens=700,context_tokens=context_tokens)
    normal,modes=shapes.normalize_fact_modes(raw,wire_output)
    declaration,selectors=shapes.normalize(normal,output,context['primary_query_validator'])
    shapes.check_declared_work(declaration,choice);shapes.check_scope(declaration,choice)
    return declaration,{'same_primary':True,'goals':len(declaration['goals']),
        'seconds':round(time.monotonic()-started,4),
        'prompt_tokens':first.get('prompt_eval_count',0)+second.get('prompt_eval_count',0),
        'output_tokens':first.get('eval_count',0)+second.get('eval_count',0),
        'operations_dispatched':0,'primary_calendar_query_definitions':selectors,
        'same_primary_focused_contract':choice,'fact_source_wire_modes':modes,
        'contract_head_envelope_bytes':head_bytes,'declaration_envelope_bytes':main_bytes,
        'contract_head_source_choices':0,'contract_head_proof_credit':0,
        'extra_inferences_for_scope':0,'shared_declaration_seconds':timeout_seconds,
        'native_primary_history_messages':len(context.get('conversation') or [])}

FACT_RULES += '\nDated preparation is one practical calendar answer. A question about what to prepare, bring or remember for a particular day, weekday, week or rolling period first needs the actual appointments and their organiser notes, even when no activity is named yet. Discover those dated occurrences, then combine their notes with compatible usual kit. Do not invent a separate retained-memory question unless the user asks what was previously said or remembered. Personal birthdays, ages, jobs and usual school/work times still use profile facts.'
