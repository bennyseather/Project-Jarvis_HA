"""Check literal named usual venues against selected source provenance.

This inspects no user request, selects no event and changes no answer. It is a
narrow qualification check, not a semantic verifier of every possible paraphrase.
"""
from math import isclose
import re


def _additional_completion(text):
    # Keep mixed finite/passive effects on the original receipt path. These
    # are deliberately conservative literal checks, not a general verifier.
    return bool(re.search(r'\b(?:written|retained|stored|checked|passed|performed|executed|completed|deployed|restarted|verified)\b',text,re.I)
        or literal_document_execution_claims(text))


def _draft_field_words(text,field_values):
    # The caller's values come only from the selected validated proposal's
    # title/place/category/people, never arbitrary notes or conversation text.
    fixed=('i have ve revised updated changed edited adjusted prepared created the this your my a an unsaved shared household calendar '
        'draft proposal appointment entry visit session dentist band rehearsal practice training gymnastics school '
        'to move start begin end finish add remove delete change use place set for from on at in with '
        'time date title venue location category notes organiser organizer s am pm ending accordingly '
        'today tomorrow tonight monday tuesday wednesday thursday friday saturday sunday '
        'january february march april may june july august september october november december '
        'jeg eg har endret endra oppdatert justert utkastet forslaget til fra med klokken kl å '
        'starte begynne slutte avslutte legge endre flytte slette bruke sette besøk avtale timen kalender dato sted '
        'mandag tirsdag onsdag torsdag fredag lørdag laurdag søndag sundag januar februar mars mai juni juli oktober desember').split()
    words=set(fixed)
    for value in field_values:
        words.update(re.findall(r'[^\W\d_]+|\d+',str(value).casefold()))
    return all(token.isdecimal() or token in words for token in re.findall(r'[^\W\d_]+|\d+',text.casefold()))


DRAFT_END_COMPLEMENT=(r'\bwith\s+(?:the\s+)?(?:duration\s+set\s+until|end\s+time\s+adjusted\s+to)\s+'
    r'(?P<clock>\d{1,2}:\d{2})(?![\d:])')


def validate_draft_end_complements(answer,proposals):
    """Bind an explicit draft END field to one selected validated proposal.

    A clock already supported as its start is not evidence for its end. This
    inspects only the two concrete field complements admitted below, never
    a user request or unrelated appointments in the conversation.
    """
    mentioned=[]
    # Newlines inside the same draft sentence are whitespace to the scoper
    # too; do not split away the draft head and silently skip its end field.
    for sentence in re.split(r'(?<=[.!?])\s+',answer):
        for match in re.finditer(DRAFT_END_COMPLEMENT,sentence,re.I):
            if re.search(r'\b(?:draft|proposal|utkastet|forslaget)\b',sentence[:match.start()],re.I):
                mentioned.append(match)
    if not mentioned:return
    if len(proposals)!=1:
        raise ToolError('answer_not_grounded','An explicit draft end-field claim needs one selected validated proposal. Omit the optional clock from the acknowledgement when reviewing several proposals; their exact fields remain in the review.')
    from datetime import datetime
    from zoneinfo import ZoneInfo
    fields=proposals[0].get('proposed_fields') or {}
    try:
        end=datetime.fromisoformat(fields['end'])
        if end.tzinfo is None or fields.get('all_day'):raise ValueError('No timed end field')
        expected=end.astimezone(ZoneInfo('Europe/Oslo')).strftime('%H:%M')
    except (KeyError,TypeError,ValueError):
        raise ToolError('answer_not_grounded','The selected draft has no verified timed end field for that claim.') from None
    for match in mentioned:
        hour,minute=map(int,match['clock'].split(':'))
        if hour>23 or minute>59 or f'{hour:02}:{minute:02}'!=expected:
            raise ToolError('answer_not_grounded','That draft END field must be '+expected+' in Norway time. A supported start clock cannot be relabelled as its end. Use only the selected proposal’s actual field or omit this optional clock.')


def unsaved_calendar_draft_predicate(quote,answer,*,field_values=None):
    """Recognise a narrow draft-object predicate, never a user intent.

    The caller must also prove a referenced current validated calendar draft.
    Keep ambiguous and independent completion claims under the
    original receipt checks. This is not general semantic verification.
    """
    if not isinstance(quote,str) or not quote or quote not in answer:return False
    # An explicitly awaiting review is not an assertion that a write happened.
    # Strip only this complete, bounded state sentence, leaving every other
    # independent effect under receipt checks. The caller has proved the draft.
    calendar=r'(?:the\s+)?(?:shared\s+)?(?:household\s+)?calendar'
    review=r'(?:your\s+)?(?:(?:explicit|final)\s+)?(?:review(?:\s+and\s+(?:approval|confirmation))?|confirmation|approval)'
    review_head=(r'\b(?:(?:The|This)\s+(?:(?:updated|revised|unsaved)\s+)?(?:proposal|draft)|'
        r'(?:It|(?:The|This)\s+(?:appointment|entry))'
        r'(?=\s+(?:is|remains)\s+(?:(?:now|still|currently)\s+)?unsaved\s+and\s+))')
    review_wait=(review_head+r'\s+(?:is|remains)\s+'
        r'(?:(?:now|still|currently)\s+)?(?:'
        r'(?:unsaved\s+and\s+(?:is\s+)?)?(?:ready\s+for|awaiting)\s+'+review+r'|'
        r'unsaved\s+and\s+requires\s+'+review+r')(?:\s+'
        # In this complete review-gate sentence the subordinate action is
        # prospective. Keep a single verb and calendar destination, without
        # admitting coordination, adverbs or another completed clause.
        r'before\s+it\s+(?:can\s+be|is)\s+(?:saved|[a-z]+\s+to\s+'+calendar+r'))?'
        r'(?=[.]|$)[.]?')
    original_quote=quote
    quote=re.sub(review_wait,'',quote,flags=re.I).strip()
    if _additional_completion(re.sub(review_wait,'',answer,flags=re.I)):return False
    effects=r'(?:saved|added|moved|deleted|sent|turned|recorded|noted|scheduled|applied|created|changed|updated|revised|modified|adjusted|edited|removed|wrote|lagret|lagra|flyttet|flytta|slettet|sletta|opprettet|oppretta)'
    outside=re.sub(review_wait,'',answer.replace(original_quote,'',1),flags=re.I)
    # A modifier in a review invitation describes the actual current proposal,
    # not an independently asserted revision. Other effect verbs remain.
    outside=re.sub(r'\b(?:updated|revised)\s+(?=(?:proposal|draft)\b)','',outside,flags=re.I)
    if not quote:
        # A classifier may quote only the future-state sentence. The rest
        # must be empty or exactly one independently validated draft-field
        # revision, never a mixed completed action hidden outside that quote.
        # Use whole matched spans in the answer: the classifier's literal
        # quote may end just before the sentence's final punctuation.
        remaining=re.sub(review_wait,'',answer,flags=re.I).strip()
        return not remaining or unsaved_calendar_draft_predicate(remaining,remaining,field_values=field_values)
    descriptor=''
    root=re.match(r"^(?:I(?:\s+have|['’]ve)?\s+(?:revised|updated|changed|edited|adjusted|prepared|created)\s+"
        r"(?:(?:the|this|your|my|a|an)\s+)?(?:unsaved\s+)?(?:calendar\s+)?"
        r"(?:draft(?:\s+(?:calendar\s+)?(?:appointment|entry))?|proposal)|"
        r"(?:Jeg|Eg)\s+har\s+(?:endret|endra|oppdatert|justert)\s+(?:utkastet|forslaget))\b",
        quote.strip(),re.I)
    if not root:
        root=re.match(r"^(?:the|this|your|my|a|an)\s+(?:unsaved\s+)?(?:calendar\s+)?"
            r"(?:draft(?:\s+(?:calendar\s+)?(?:appointment|entry))?|proposal)"
            r"(?P<descriptor>\s+for\s+[^.!?;\n]{1,160}?)?\s+(?:has\s+been|was|is)\s+"
            r"(?:revised|updated|changed|edited|adjusted|prepared|created)\b",quote.strip(),re.I)
        if not root:return False
        descriptor=root.group('descriptor') or ''
        if re.search(r'\b(?:I|we|he|she|they|it|and|but|after|before|saved|added|moved|deleted|sent|turned|scheduled|created|changed|updated|revised)\b',descriptor,re.I):return False
    tail=quote.strip()[root.end():].rstrip('.').strip()
    if tail and not re.match(r'^(?:to\s+(?:move|start|end|add|remove|delete|change|use|place|set)\b|for\b|from\b|with\b|til\b|fra\b|med\b)',tail,re.I):
        return False
    # A coordinated infinitive still describes the contents of the draft.
    # Admit only the concrete start/end clock form; a separate finite effect
    # (including a later "and saved") must still require an actual receipt.
    if re.search(r'\bto\s+(?:start|begin)\s+(?:at\s+)?\d{1,2}:\d{2}\b',tail,re.I):
        tail=re.sub(r'\band\s+(?:to\s+)?(?=(?:end|finish)\s+(?:at\s+)?\d{1,2}:\d{2}\b)',
            '',tail,flags=re.I)
    # This passive field clause remains inside an explicitly named draft.
    # A separate end-time sentence, saved appointment or other finite effect
    # is deliberately not covered by this narrow construction.
    tail=re.sub(r',?\s+with\s+(?:the\s+)?end\s+time\s+adjusted\s+accordingly\b','',tail,flags=re.I)
    tail=re.sub(r',?\s+with\s+(?:the\s+)?(?:duration\s+set\s+until|end\s+time\s+adjusted\s+to)\s+'
        r'\d{1,2}:\d{2}\s*$','',tail,flags=re.I)
    # A generic descriptive complement can conceal a passive completed action
    # without any auxiliary verb. Only the explicit field clause above is
    # admitted; a for-subject must lead to a concrete draft-field instruction.
    if re.search(r'\b(?:with|by|having|whose|which|that)\b',tail,re.I):return False
    if re.search(r'\b(?:just|newly|already|now|permanently|successfully)\b',tail,re.I):return False
    field_instruction=(r'\bto\s+(?:move|start|begin|end|finish|add|remove|delete|change|use|place|set)\b|'
        r'\btil\s*(?:(?:å\s+)?(?:starte|begynne|slutte|avslutte|legge|endre|flytte|slette|bruke|sette)\b|(?:kl(?:okken)?[.]?\s*)?\d{1,2}:\d{2})')
    if re.match(r'^for\b',tail,re.I) and not re.search(field_instruction,tail,re.I):return False
    if field_values is not None and not _draft_field_words(descriptor+' '+tail,field_values):return False
    independent=(r'\b(?:I|we|he|she|they|it|jeg|eg|vi|han|hun|dei|det)\b|'
        r'\b(?:am|is|are|was|were|has|have|had|er|var|har|hadde)\b|'
        r'\b'+effects+r'\b|\b(?:and|but|og|men|so|så|after|before|once|when|while|following|since|because|etter|før|mens)\b|[;.!?]')
    if re.search(independent,tail,re.I):return False
    # Do not let a draft label conceal a separate unreported completed effect.
    # Negated/existing-state wording can conservatively keep the normal check.
    return not re.search(r'\b'+effects+r'\b',outside,re.I)
from jarvis.assistant_protocol import ToolError


class UnsupportedUsualVenue(ToolError):
    """A saved usual venue was stated as a dated appointment location."""

    def __init__(self, code, message, *, recorded_occurrence=None):
        super().__init__(code, message)
        self.recorded_occurrence = recorded_occurrence


class UnsupportedOrganiserPreparation(ToolError):
    """The draft failed one or more checks for dated organiser instructions."""

    def __init__(self, code, message, issue_kinds):
        super().__init__(code, message)
        self.issue_kinds = tuple(issue_kinds)


USUAL_VENUE_REPAIR = (
    'A place at the end of a packing instruction has no named appointment to support it. '
    'For an equipment question, remove the incidental place and retain the activity, kit and organiser notes. '
    'If the user needs the dated location, use the exact appointment title followed directly by its location verb and '
    'recorded place. Put times and equipment in separate sentences. When a place also appears in a '
    'different activity profile, only the occurrence with that recorded calendar location supports the claim. '
    'When an appointment has a blank calendar location, leave its venue out of a preparation answer. '
    'For a location question, give the saved usual venue in a separate sentence and describe it as usual.'
)


def selected_profile_read_predicate(quote,answer,profiles,known_member):
    """A literal read of an actually selected household profile is not docs.

    This only corrects that narrow effect-label collision. Complete-document,
    independent read/action and unproved-person claims retain normal checks.
    """
    if not isinstance(quote,str) or not quote or quote not in answer:return False
    if re.search(r'\b(?:all|entire|complete|fully|documentation|guide|manual|runbook|instructions|saved|changed|updated|sent|performed|verified)\b',quote,re.I):return False
    match=re.fullmatch(r"I(?:\s+have|['’]ve)?\s+(?:read|checked|reviewed)\s+"
        r"(?P<subject>your|[\w’' -]{1,60}['’]s)\s+(?:household\s+)?profile"
        r"(?:\s+and\s+can\s+assist\s+you\s+with\s+[^.!?;]{1,120})?[.]?",quote.strip(),re.I)
    if not match:return False
    subject=match['subject']
    if subject.casefold()=='your':return any(p.get('id')==known_member for p in profiles) and bool(known_member)
    name=subject[:-2].casefold()
    return any(str(p.get('preferred_name',p.get('name',''))).casefold()==name for p in profiles)


def _meal_calculation_scope(packet):
    """Exact typed scenario identity, not a prose or user-intent comparison."""
    if not isinstance(packet,dict):return None
    events=packet.get('events');meal=packet.get('meal_minutes');mode=packet.get('mode')
    basis=packet.get('input_basis') or {};snapshot=packet.get('calculation_snapshot') or {}
    if (not isinstance(events,list) or len(events)!=2 or type(meal) not in (int,float) or meal<=0
            or not isinstance(mode,str) or not mode or not isinstance(basis,dict)
            or not isinstance(basis.get('meal'),dict) or basis['meal'].get('minutes')!=meal
            or not isinstance(basis['meal'].get('source_quote'),str) or not basis['meal']['source_quote']
            or not isinstance(snapshot,dict) or not isinstance(snapshot.get('meal'),dict)
            or snapshot['meal'].get('minutes')!=meal):return None
    rows=[]
    for event in events:
        if not isinstance(event,dict):return None
        row=(event.get('event_handle',event.get('handle')),event.get('start'),event.get('end'))
        if not all(isinstance(value,str) and value for value in row):return None
        rows.append(row)
    if rows[0][0]==rows[1][0]:return None
    return mode,meal,tuple(sorted(rows))


def validate_incomplete_meal_fit(answer,packets):
    """Unknown selected journey durations cannot prove a positive meal fit."""
    complete=[p for p in packets if isinstance(p,dict) and p.get('journey_coverage_complete') is True
        and type(p.get('remaining_minutes')) in (int,float) and p['remaining_minutes']>=0
        and isinstance(p.get('calculation_snapshot'),dict)
        and p['calculation_snapshot'].get('practical_feasibility')=='not_established_without_parking_preparation_and_delays'
        and _meal_calculation_scope(p) is not None]
    def resolved(partial):
        scope=_meal_calculation_scope(partial)
        if scope is None:return False
        reported={key:value for key,value in partial['input_basis'].items() if key.startswith('reported_')}
        return any(_meal_calculation_scope(current)==scope
            and all(current['input_basis'].get(key)==value for key,value in reported.items()) for current in complete)
    # An earlier missing-input proof may be cited to explain the update. It
    # does not invalidate a selected complete proof for the exact same events,
    # meal, mode and retained reported inputs. Unrelated/anonymous scenarios
    # and conflicting inputs cannot supply the missing journey.
    unknown=any(isinstance(p,dict) and isinstance(p.get('calculation_snapshot'),dict)
        and p['calculation_snapshot'].get('practical_feasibility')=='unknown_missing_journey'
        and not resolved(p) for p in packets)
    if not unknown:return
    positive=(r'\b(?:enough\s+time|(?:meal|dinner)\s+(?:will\s+)?fits?|'
        r'can\s+fit\s+(?:a\s+)?(?:\d+[ -]minute\s+)?(?:meal|dinner))\b|'
        r'\b(?:is|are|will\s+be|would\s+be|should\s+be|seems?|appears?)\s+'
        r'(?:sufficient|adequate|enough)\b[^.!?\n]{0,70}\b(?:meal|dinner|lunch)\b')
    uncertain=r"\b(?:not|isn.t|is not|unknown|cannot|can.t|does not|doesn.t|whether|if|may|might|could)\b"
    for sentence in re.split(r'(?<=[.!?])\s+|\n',answer):
        for match in re.finditer(positive,sentence,re.I):
            # A conditional journey claim following an asserted fit does not
            # supply the missing leg. Explicit uncertainty must precede it.
            if not re.search(uncertain,sentence[:match.start()],re.I):
                raise ToolError('answer_not_grounded','A selected journey duration is still unknown, so this calculation cannot establish that the meal fits. Keep the known estimate, state the missing leg and ask for that input before a positive fit conclusion.')


def documentation_requirement_predicate(quote,answer):
    """An explicit report of instructions is not their execution.

    Use only after an actual complete read of the selected document. Independent
    or ambiguous completion clauses retain their original receipt checks.
    """
    if not isinstance(quote,str) or not quote or quote not in answer:return False
    head=re.match(r'^\s*(?:the\s+)?(?:setup\s+)?(?:runbook|guide|manual|documentation|instructions)\s+'
            r'(?:says?|states?|instructs?|requires?|calls?\s+for|consists?\s+of|'
            r'(?:is|are)\s+contained\s+in\s+(?:the\s+)?runbook|'
            r'(?:is|are)\s+stored\s+in\s+(?:the\s+)?[\w.-]{1,96}\s+revision\s+of\s+'
            r'docs/(?:[\w.-]+/)*[\w.-]+[.]md\s*,\s*which\s+includes?\s+steps|'
            r'(?:has|have)\s+been\s+(?:fully\s+)?read(?:\s+in\s+(?:full|their\s+entirety))?\s*,\s*'
            r'(?:confirming\s+the\s+requirement\s+to|concluding\s+with\s+(?:the\s+requirement\s+to|'
            r'the\s+final\s+verification\s+step\s+to|the\s+final\s+setup\s+check\s+which\s+verifies)))\b',quote,re.I)
    if not head:
        head=re.match(r'^\s*I\s+have\s+read\s+(?:the\s+)?(?:full|complete|entire)\s+'
            r'(?:setup\s+)?(?:instructions|runbook|guide|manual|documentation)\s*,\s*'
            r'which\s+concludes?\s+with\b',quote,re.I)
    if not head:
        head=re.match(r'^\s*the\s+final\s+setup\s+check\s+verifies\b',quote,re.I)
    if not head:return False
    body=quote[head.end():]
    # A terminal relative clause locating an instruction in its document
    # describes the source, not a performed check. Remove only this bounded
    # working-body annotation; never rewrite the quote or waive other claims.
    body=re.sub(r',\s*which\s+(?:is|forms)\s+(?:the\s+|a\s+)?'
        r'(?:(?:first|last|final|required)\s+)?(?:step|requirement|check)\s+'
        r'(?:documented|described|listed|specified|stated|recorded)\s+in\s+'
        r'(?:the\s+)?(?:setup\s+)?(?:guide|instructions|runbook|manual|documentation)[.]?\s*$',
        '',body,flags=re.I)
    # A check's function with an explicit future completion gate is a guide
    # requirement. Bare/actual check results do not get this interpretation.
    if re.search(r'\bcheck\s+(?:which\s+)?verifies\s*$',quote[:head.end()],re.I):
        if not re.search(r'\bbefore\s+(?:declaring|calling)\s+(?:the\s+)?setup\s+complete[.]?\s*$',body,re.I):return False
    # This observed source-structure phrase is not a passive actor. Keep any
    # text after its bounded noun phrase subject to the same clause checks.
    body=re.sub(r'\bfollowed\s+by\s+(?:a\s+)?series\s+of\s+steps\b','following steps',body,flags=re.I)
    # Inspect the reported tail, not just a finite-verb blacklist. In
    # particular I/I've and noun-subject perfect clauses are not requirements.
    if re.search(r'\b(?:I|we|he|she|they|jeg|eg|vi)\b|\b(?:am|is|are|was|were|has|have|had|did|does)\b',body,re.I):return False
    if re.search(r'\b(?:just|newly|already|now|permanently|successfully|using|having|by)\b',body,re.I):return False
    action=r'(?:(?:to\s+)?(?:verify|verifying|preserve|preserving|keep|keeping|check|checking|read|reading|save|saving|run|running|perform|performing|complete|completing|follow|following|ensure|ensuring|confirm|confirming)|(?:concludes?|begins?|concluding|beginning)\s+with)\b'
    if re.search(r'[.!?]\s+\S|[()]',body):return False
    join=(r'(?:and\s+)?(?:'+action+r'|which\s+(?:directs?|advises?|instructs?|requires?|states?|says?)\b|'
        r'before\s+(?:declaring|completing|verifying|checking)\b|'
        r'with\s+(?:a\s+)?final\s+check\b)')
    for match in re.finditer(r'\b(?:and|but|so|then)\b|[;,]|\s+-\s*|[–—]|:\s*(?=[A-Za-z])',body,re.I):
        # Two coordinated objects of the same preservation instruction;
        # never an independent finite action or a generic conjunction waiver.
        if (match[0].casefold()=='and' and re.search(
                r'\b(?:preserve|preserving|keep|keeping)\s+(?:the\s+)?selected\s+source\s+revision\s*$',body[:match.start()],re.I)
                and re.match(r'(?:the\s+)?existing\s+household\s+data(?=\s*(?:[,.;]|$))',body[match.end():].lstrip(),re.I)):
            continue
        if not re.match(join,body[match.end():].lstrip(),re.I):return False
    for match in re.finditer(r'\bwith\s+',body,re.I):
        complement=(r'(?:verifying|preserving|checking|keeping|(?:a\s+)?series\s+of\s+steps)\b|'
            r'(?:a\s+)?final\s+check(?:\s+to\s+(?:verify|check|read|run|perform|confirm)\b|(?=\s*(?:[,.;]|$)))')
        if not re.match(complement,body[match.end():],re.I):return False
    # The admitted source-report head can contain "stored" as a location
    # predicate. Keep every subsequent effect in the report tail checked.
    if _additional_completion(body):return False
    if re.search(r'\b(?:verified|completed|finished|performed|executed|ran|saved|updated|created|deployed|restarted)\b|'
            r'\b(?:is|are|was|were|now)\s+(?:complete|done|ready)\b',quote,re.I):return False
    if re.search(r'\b(?:I|we)\s+(?!(?:must|should|need|will|would|can|could|may|might)\b)[a-z]+\b|'
            r'\b(?:lights?|devices?|services?)\s+(?:is|are|was|were)\s+(?:on|off|running|stopped)\b',body,re.I):return False
    # Other spans remain independent claims with their own required receipts.
    # A valid report does not waive another operation elsewhere in the answer.
    return True


def literal_document_execution_claims(answer):
    """Retain explicit setup/checksum completion predicates missed by extraction.

    Use only alongside actual selected document reads. This inspects outgoing
    assertions, never a request or an instruction to execute the guide. It is
    deliberately narrow; it does not replace the general completion checker.
    """
    english=(r'(?:the\s+)?(?:(?:final\s+)?setup(?:\s+(?:process|check))?|'
        r'(?:backup\s+)?checksum(?:\s+(?:check|verification))?)\s+'
        r'(?:is|are|was|were|has\s+been|have\s+been)\s+(?:(?:now|already)\s+)?'
        r'(?:complete(?:d)?|done|verified|finished)\b')
    norwegian=(r'(?:oppsettet|sjekksummen|sikkerhetskopiens\s+sjekksum)\s+'
        r'(?:er|ble|har\s+blitt)\s+(?:(?:nå|allerede)\s+)?(?:ferdig|fullført|verifisert|kontrollert)\b')
    pattern=re.compile(r'(?:^|[;,]|\b(?:so|and|therefore|then|så|og|derfor)\b)\s*'
        r'(?P<quote>'+english+'|'+norwegian+r')',re.I)
    claims=[]
    for sentence in re.split(r'(?<=[.!?])\s+|\n',answer):
        if sentence.rstrip().endswith('?'):continue
        for match in pattern.finditer(sentence):
            if re.search(r"\b(?:if|once|when|unless|whether|not|cannot|can.t|hvis|dersom|når|ikke|ikkje)\b",
                    sentence[:match.start('quote')],re.I):continue
            claims.append(match['quote'])
    # A finite check-result assertion is also an execution claim, even when
    # the general extractor reports only the preceding documentation read.
    # Keep this to direct independent clause heads and the observed state
    # predicates; source-framed requirements, futures and conditions differ.
    finite=re.compile(r'^\s*(?P<quote>(?:the\s+)?(?:final\s+)?setup\s+check\s+'
        r'(?:confirms|has\s+confirmed)\b(?P<body>[^.!?;]*))',re.I)
    state=re.compile(r'^\s*(?:that\s+)?(?:the\s+)?(?:(?:selected|existing)\s+)?'
        r'(?:source\s+revision|household\s+data)\s+'
        r'(?:(?:is|are)\s+|remains?\s+)(?:intact|unchanged|preserved)\b',re.I)
    # Line wrapping is whitespace, not a new assertion boundary: preserve
    # the conditional/report head and allow a wrapped direct result body.
    for clause in re.split(r'(?<=[.!?])\s+|;|\bbut\b',answer,flags=re.I):
        if clause.rstrip().endswith('?'):continue
        match=finite.match(clause)
        if match and state.match(match['body']):claims.append(match['quote'].rstrip())
    return list(dict.fromkeys(claims))


def validate_meal_source_basis(answer,budgets):
    """Keep literal gap roles and selected route assumptions in conclusions.

    This checks selected typed calculations, never the request. It deliberately
    leaves ambiguous quantities and unrelated prose to the wider review.
    """
    from jarvis.assistant_measurements import durations
    snapshots=[p['calculation_snapshot'] for p in budgets]
    gaps={s.get('calendar_gap',{}).get('minutes') for s in snapshots}
    gaps={value for value in gaps if type(value) in (int,float)}
    residuals={p.get('remaining_minutes') for p in budgets if type(p.get('remaining_minutes')) in (int,float)}
    quantity=r'\d+(?:[.,]\d+)?[ -]*(?:minutes?|hours?|minutter|minuttar|minutt|timer|timar)'
    for match in re.finditer(r'(?P<quantity>'+quantity+r')[ -]+(?P<calendar>calendar[ -]+)?(?P<label>gap|interval|window|opphold|mellomrom)\b',answer,re.I):
        prefix=re.split(r'[.!?;\n]',answer[:match.start()])[-1]
        if match['label'].casefold() in ('interval','window') and not match['calendar'] and not re.search(
                r'\bcalendar\s*$',prefix,re.I):continue
        if re.search(r'\b(?:remaining|left|residual|if|whether|not|gjenværende|resterende|hvis|ikke)\b',prefix,re.I):continue
        explicit_calendar=bool(match['calendar'] or re.search(r'\bcalendar\s*$',prefix,re.I))
        allowed=gaps if explicit_calendar else gaps|residuals
        if gaps and durations(match['quantity'])-allowed:
            raise ToolError('answer_not_grounded','The named calendar gap differs from the selected calculation. Keep the original gap, consumed total and residual as separate quantities; use the snapshot roles exactly.')
    mentioned=durations(answer);relevant=[]
    for packet,snapshot in zip(budgets,snapshots):
        journeys=snapshot.get('journeys') or {}
        if not isinstance(journeys,dict):continue
        legs=[leg for leg in journeys.values() if isinstance(leg,dict)]
        route_values={leg.get('duration_minutes') for leg in legs}
        route_values.update((packet.get('total_minutes'),packet.get('remaining_minutes'),
            snapshot.get('remaining_minutes_before_unmeasured_transitions')))
        # A coinciding meal/gap quantity alone does not identify a route claim.
        route_values-={None,snapshot.get('calendar_gap',{}).get('minutes'),snapshot.get('meal',{}).get('minutes')}
        if mentioned & route_values:relevant.append(legs)
    if not relevant:return
    estimate=lambda legs:any(re.search(r'estimat|anslag',str(leg.get('basis',''))+' '+str(leg.get('route_qualification','')),re.I) for leg in legs)
    if all(estimate(legs) for legs in relevant) and not re.search(
            r'\b(?:about|around|roughly|approximately|estimated?|estimates|omtrent|cirka|ca[.]?|anslag|anslått|estimert|om\s+lag)\b',answer,re.I):
        raise ToolError('answer_not_grounded','The quoted journey or combined margin depends on an estimated route. Keep approximate/estimated wording in this conclusion, including a shortened answer; do not turn an estimate into an exact travel fact.')
    usual=lambda legs:any(leg.get('venue_basis')=='usual_activity' for leg in legs)
    qualifier=(r'\b(?:usual|normal|typical|saved)\s+(?:(?:activity|training|gymnastics|rehearsal)\s+)?(?:venue|location|gym|hall|destination)\b|'
        r'\b(?:vanlig|vanlige|vanleg|vanlege|faste)\s+(?:sted|stedet|møtested|treningssted|treningsstad|lokale|stad|staden)\b')
    if all(usual(legs) for legs in relevant) and not re.search(qualifier,answer,re.I):
        raise ToolError('answer_not_grounded','This journey and the combined margin assume the saved usual venue; the appointment location is not confirmed. Keep that assumption in the conclusion and any shortened version, for example "assuming the usual venue".')


def validate_meal_budget_claims(answer,packets):
    """A literal meal/journey budget assertion needs its selected calculation.

    This reads only the answer and chosen source facts. It selects no user
    intent or operation and makes no judgement about unmeasured parking time.
    """
    budgets=[p for p in packets if isinstance(p,dict) and isinstance(p.get('calculation_snapshot'),dict)]
    validate_meal_source_basis(answer,budgets)
    dated_events={str((event.get('event_handle'),event.get('title'),event.get('start'),event.get('end')))
        for packet in packets if isinstance(packet,dict) and isinstance(packet.get('events'),list)
        for event in packet['events'] if isinstance(event,dict) and event.get('start') and event.get('end')}
    # This is a selected appointment-budget check, not a rule requiring a
    # household tool for an ordinary general arithmetic or cooking answer.
    if not budgets and len(dated_events)<2:return
    meal=r'(?:meal|dinner|lunch|middag|måltid)'
    fit=(r'\b(?:can(?:not|[’\']t)?|could)\s+fit\b[^.!?\n]{0,55}\b'+meal+r'\b|'
        r'\b'+meal+r'\b[^.!?\n]{0,55}\b(?:fits?|does\s+not\s+fit|cannot\s+fit)\b|'
        r'\b(?:not\s+)?enough\s+time\b[^.!?\n]{0,70}\b'+meal+r'\b|'
        r'\b(?:is|are|will\s+be|would\s+be|should\s+be|seems?|appears?)\s+'
        r'(?:sufficient|adequate|enough)\b[^.!?\n]{0,70}\b'+meal+r'\b')
    uncertain=r"\b(?:whether|unknown|uncertain|cannot\s+(?:confirm|tell|determine)|can.t\s+confirm|without\s+(?:knowing|checking)|kan\s+ikke\s+bekrefte)\b"
    for sentence in re.split(r'(?<=[.!?])\s+|\n',answer):
        match=re.search(fit,sentence,re.I)
        if not match or budgets or sentence.rstrip().endswith('?'):continue
        prefix=sentence[:match.start()]
        conditional=re.search(r'\b(?:if|unless)\s+(?:(?:the|this|that|a|our|your)\s+)?(?:(?:gap|time|interval|window)\s+)?$',prefix,re.I)
        if not re.search(uncertain,prefix,re.I) and not conditional:
            raise ToolError('answer_not_grounded','This meal/journey fit assertion has no selected combined calculation. Calendar appointments establish the gap only, not the meal and both journeys. Read a combined budget before asserting fit or infeasibility; its missing inputs may require a focused question.')
    # An observed nonnegative residual cannot support the literal mathematical
    # claim that the consumed durations exceed the available gap. Practical
    # caution about unknown transitions remains valid and is not matched here.
    if any(type(p.get('remaining_minutes')) in (int,float) and p['remaining_minutes']>=0
            and p.get('journey_coverage_complete') is True for p in budgets):
        overrun=r'\b(?:total\s+(?:time|duration)[^.!?\n]{0,100}|meal\s+and\s+(?:both\s+)?journeys?[^.!?\n]{0,70})\bexceeds?\b'
        for sentence in re.split(r'(?<=[.!?])\s+|\n',answer):
            if re.search(overrun,sentence,re.I) and not re.search(r'\b(?:not|doesn[’\']t|may|might|could|if)\b',sentence,re.I):
                raise ToolError('answer_not_grounded','The selected calculation has a nonnegative residual. Its total consumed durations do not exceed the calendar gap. State the actual total and remaining margin; parking, preparation and delays remain unmeasured, not an invented overrun.')
    if any(p['calculation_snapshot'].get('practical_feasibility')==
            'not_established_without_parking_preparation_and_delays' for p in budgets):
        practical=(r'\b(?:plan|itinerary|schedule)\s+(?:is|will\s+be|would\s+be)\s+'
            r'(?:(?:tight|challenging|difficult)\s*,?\s*(?:but|yet|and)\s+)?'
            r'(?:feasible|practical|workable)\b|'
            r'\b(?:planen|opplegget|turen)\s+(?:er|blir)\s+'
            r'(?:(?:stram|trang|tett|vanskelig)t?\s*,?\s*(?:men|likevel)\s+)?'
            r'(?:gjennomførbart?|praktisk)\b')
        for sentence in re.split(r'(?<=[.!?])\s+|\n',answer):
            match=re.search(practical,sentence,re.I)
            if not match or sentence.rstrip().endswith('?'):continue
            if re.search(r"\b(?:if|whether|not|cannot|can.t|may|might|could|hvis|ikke|mulig)\b",sentence[:match.start()],re.I):continue
            raise ToolError('answer_not_grounded','The selected duration budget does not establish practical feasibility because parking, preparation and delays remain unmeasured. State the calculated total and residual margin without declaring the plan feasible; explicit conditions or uncertainty remain possible.')


def validate_meal_margin(answer,remaining):
    """Check the selected numeric result using the shared asserted-role parser."""
    from jarvis.assistant_measurements import meal_margin_amounts
    if any(isclose(abs(remaining),value,abs_tol=1e-8)
            for value in meal_margin_amounts(answer,shortfall=remaining<0)):return
    result=(f'The selected calculation gives a {abs(remaining):g}-minute shortfall.' if remaining<0
            else f'The selected calculation gives {remaining:g} minutes of time remaining.')
    raise ToolError('answer_not_grounded',result+' '
        'State that number as the calculation result and keep any route estimate or unmeasured transition qualification.')

QUALIFIER=re.compile(r'\b(?:usual(?:ly)?|normal(?:ly)?|typical(?:ly)?|assuming|vanlig(?:vis|e|st|ste)?|vanleg(?:vis|e|ast|aste)?|pleier|normalt|som regel)\b',re.I)
EXPLICIT=re.compile(r'\b(?:check|confirm|verify)\b.{0,60}\b(?:venue|location)\b',re.I)


def validate_speaker_identity(answer,people,known_member):
    """Literal identity assertions need actual speaker context, not a roster.

    This never reads the user request, chooses a member or establishes identity.
    A hypothetical/conditional name is not an assertion about the current user.
    """
    for person in people:
        name=re.escape(person['preferred_name'])
        # A plain greeting may be requested composed text. Only the direct
        # second-person attribution binds the named recipient to a fact here.
        address=(r'^\s*(?:(?:hi|hello|hey|hei|hallo)\s+'+name+r'\s*[,!.:—–]\s*|'
            +name+r'\s*,\s*)(?:(?:for|about|regarding|til|om|angående)\s+)?'
            r'(?:you|your|du|din|ditt|dine)\b')
        if known_member!=person['id'] and re.search(address,answer,re.I):
            raise ToolError('answer_not_grounded','A person mentioned in the question is not necessarily the current speaker. '
                'This direct second-person attribution identifies the caller without a voice match or conversational introduction. '
                'For a question about that household member, answer in the third person using the selected facts; no new identity question is needed. '
                'Shared household knowledge remains available.')
        claim=re.compile(r'\b(?:you\s+are|you[’\']re|your\s+name\s+is|'
            r'you\s+introduced\s+yourself\s+as|du\s+(?:er|heter|heiter))\s+'+name+r'\b',re.I)
        for sentence in re.split(r'(?<=[.!?])\s+|\n',answer):
            for match in claim.finditer(sentence):
                if re.search(r'\b(?:if|whether|unless|imagine|suppose|hvis|dersom|viss|om)\b',sentence[:match.start()],re.I):continue
                if known_member!=person['id']:
                    raise ToolError('answer_not_grounded','The household directory is not evidence of the current speaker identity. Use the actual voice or conversational introduction; otherwise ask the user their name. A current affirmative self-introduction can use introduce_speaker. Do not guess a member from their profile.')


def _grounding_question(clause):
    """A local question asks about a fact instead of asserting that fact."""
    return bool(clause.rstrip().endswith('?') and re.match(
        r'^\s*(?:is|are|was|were|do|does|did|can|could|would|will|should|what\s+if|'
        r'er|var|kan|hva\s+om|kva\s+om|(?:please\s+)?tell\s+me\s+(?:if|whether))\b',clause,re.I))


def _calendar_assertion_clauses(answer):
    """Keep a count's scope/modality with its own outgoing subject clause."""
    finite=r'(?:is|are|has|have|was|were|will|er|har|var)\b'
    subject=(r'(?:(?:this|that|these|those|it|there|he|she|they|we|you|den|det|dette|hun|han|de|dei|vi|du)\b|'
        r'the\s+(?:[\w’\x27-]+\s+){0,4}'+finite+r')')
    comma_subject=(r'(?:this|that|it|there|he|she|they|we|you|den|det|dette|hun|han|de|dei|vi|du)'
        r'\s+(?:is|are|has|have|was|were|will|er|har|var)\b')
    return re.split(r'(?<=[.!?])\s+|[;\n]+|\s+(?:and|but|however|og|men)\s+(?='+subject+r')|'
        r',\s*(?='+comma_subject+r')',answer,flags=re.I)


def _literal_assertion_units(answer):
    """Separate adjoining assertions from conditional/reported clauses."""
    for clause in re.split(r'(?<=[.!?])\s+|[;,\n]+|\s+(?:but|however|men|derimot)\s+',answer,flags=re.I):
        if _grounding_question(clause) or re.match(
                r'^\s*(?:if|whether|unless|you (?:said|reported)|hvis|dersom|om|du (?:sa|opplyste))\b',
                clause,re.I):
            continue
        yield clause


def validate_reported_calendar_inspection(answer,packets,permitted_sources=()):
    """Require content from a selected, successfully read calendar."""
    dated=False;entry=False;all_checked=False
    permitted=set(permitted_sources)
    for packet in packets:
        data=packet.get('data')
        if packet.get('status') not in ('ok','ok_empty','partial') or not isinstance(data,dict):
            continue
        events=data.get('events')
        if not isinstance(events,list):continue
        sources={s.get('source_id') for s in packet.get('sources',[]) if isinstance(s,dict)}
        scope=data.get('query_scope')
        if isinstance(scope,dict):
            successful=sources.intersection(scope.get('source_ids',[]))
            if scope.get('start') and scope.get('end_exclusive') and successful:
                dated=True
                all_checked|=bool(permitted and permitted<=successful and
                    not (packet.get('coverage') or {}).get('failures'))
        elif any(isinstance(event,dict) and event.get('source_id') in sources for event in events):
            entry=True
    calendar=r'(?:calendars?|kalender(?:en|ne|ane)?)'
    event=r'(?:calendar\s+(?:entry|entries)|kalenderoppføring(?:en|a|ane|ene)?)'
    verb=r'(?:checked|searched|sjekket|sjekka)'
    def asserted(term):
        return re.compile(r'\b(?:I|we|jeg|eg|vi)\s+(?:(?:have|har)\s+)?'+verb+
            r'\s+(?:[\w-]+\s+){0,4}'+term+r'\b|\b'+term+
            r'\s+(?:(?:that\s+)?(?:was|were|ble|vart)\s+'+verb+r'|(?:I|we|jeg|eg|vi)\s+'+verb+r')\b',re.I)
    range_claim=asserted(calendar);entry_claim=asserted(event)
    all_calendars=re.compile(r'\b(?:all|every|alle|kvar|hver)\s+(?:[\w-]+\s+){0,4}'+calendar+r'\b',re.I)
    for clause in _literal_assertion_units(answer):
        # A check of one exact entry is not an inspection of a date range.
        without_entries=entry_claim.sub('',clause)
        if (range_claim.search(without_entries) and (not dated or all_calendars.search(without_entries) and not all_checked)
                or not (dated or entry) and entry_claim.search(clause)):
            raise ToolError('answer_not_grounded',
                'No selected successful calendar content supports that inspection claim. Use an actual scoped read or describe the observed access limits.')


def validate_reported_lock_completion(answer,receipts,attempted_entities,selected_states,discovered=(),possible_dispatches=None):
    """Bind literal lock completion to chronological, selected tool observations.

    Receipt and state pairs are (actual invocation order, trusted row); Qwen's
    order of references cannot make an older observation look newer.
    """
    possible_dispatches=possible_dispatches or {}
    state_term=r'(?:unlocked|locked|låst(?:\s+opp)?)'
    noun=r'(?:door|lock|[\w-]*dør(?:a|en)?|[\w-]*lås(?:en)?)'
    target=r'(?P<target>(?:[\w’\x27-]+\s+){0,4}'+noun+r')'
    patterns=[
        (False,re.compile(r'\b(?:I|we|jeg|eg|vi)\s+(?:(?:have|har)\s+)?'
            r'(?P<state>'+state_term+r')\s+'+target+r'\b',re.I)),
        (False,re.compile(r'\b'+target+r'\s+(?:has\s+been|was\s+(?:just|successfully)|har\s+blitt|ble|vart)\s+'
            r'(?P<state>'+state_term+r')\b',re.I)),
        (True,re.compile(r'\b'+target+r'\s+(?:is\s+now|er\s+nå|er\s+no)\s+'
            r'(?P<state>'+state_term+r')\b',re.I)),
    ]
    def label(value):
        words=re.findall(r'[^\W_]+',str(value).casefold(),re.UNICODE)
        return ' '.join(re.sub(r'(dør)(?:en|a)$|(?<=lås)en$',r'\1',word)
            for word in words if word not in ('the','my','our','your','din','ditt','vår','mi','min'))
    acknowledged={'lock':{},'unlock':{}}
    relevant=set(attempted_entities)
    for order,receipt in receipts:
        proof=(receipt.get('result') or {}).get('targeted_action') or {}
        service=proof.get('service')
        if receipt.get('effect')!='home_action' or proof.get('domain')!='lock' or service not in acknowledged:
            continue
        targets=set(proof.get('entity_ids',[]))
        relevant.update(targets)
        if receipt.get('status')=='confirmed':
            for entity in targets.intersection(proof.get('acknowledged_entities',[])):
                acknowledged[service][entity]=max(order,acknowledged[service].get(entity,-1))
    current={}
    for order,row in selected_states:
        entity=row.get('entity_id','')
        if not entity.startswith('lock.'):continue
        value=row.get('state')
        previous=current.get(entity)
        if previous is None or order>previous[0]:current[entity]=(order,value)
        elif order==previous[0] and previous[1]!=value:current[entity]=(order,None)
    relevant.update(current)
    aliases={entity:{label(entity.split('.',1)[1])} for entity in relevant if entity.startswith('lock.')}
    for row in [*(row for _,row in selected_states),*discovered]:
        entity=row.get('entity_id')
        if entity in aliases:
            alias=label(row.get('name') or (row.get('attributes') or {}).get('friendly_name') or '')
            if alias:aliases[entity].add(alias)
    for clause in _literal_assertion_units(answer):
        for state_only,pattern in patterns:
            for claim in pattern.finditer(clause):
                service='unlock' if ' '.join(claim['state'].casefold().split()) in ('unlocked','låst opp') else 'lock'
                name=label(claim['target'])
                matches=set(aliases) if name in ('door','lock','dør','lås') else {
                    entity for entity,names in aliases.items() if name in names}
                if len(matches)==1:
                    entity=next(iter(matches))
                    expected=service+'ed'
                    acknowledged_at=acknowledged[service].get(entity)
                    observed_at,observed=current.get(entity,(-1,None))
                    if state_only:
                        # Service acknowledgement cannot establish a physical
                        # current state. A denied command does not turn a
                        # separate state reading into proof of its completion.
                        last_dispatch=possible_dispatches.get(entity,-1)
                        if observed==expected and last_dispatch<observed_at and (
                                entity not in attempted_entities or acknowledged_at is not None and
                                max(0,last_dispatch)<=acknowledged_at<observed_at):continue
                    elif acknowledged_at is not None and (
                            entity not in current or observed_at<acknowledged_at or observed==expected):
                        continue
                raise ToolError('answer_not_grounded',
                    'The stated lock completion has no matching current confirmed receipt. Report the actual denial, missing confirmation, uncertain dispatch or checked state without claiming that the lock changed.')


def confirmed_preparation_acknowledgement(answer,receipts):
    """A receipt proves a narrow acknowledgement of the report itself."""
    if not any(r.get('effect')=='dated_report_saved' and r.get('status')=='confirmed'
               and (r.get('result') or {}).get('state')=='confirmed' for r in receipts):
        return False
    subject=r'(?:(?:the|your|this) )?(?:dated )?(?:appointment )?preparation report'
    predicate=r'(?:saved|recorded)'
    text=' '.join(answer.strip().casefold().split()).rstrip('.!')
    return bool(re.fullmatch(r'(?:(?:i(?: have|\x27ve)? )?'+predicate+' '+subject+'|'+
                             subject+r' (?:(?:has been|was|is) )?'+predicate+')',text))


def memory_replacement_proven(receipts):
    return any(receipt.get('status')=='confirmed' and receipt.get('effect')=='memory_saved'
        and ((data:=receipt.get('result') or {}).get('operation')=='replaced_selected_record'
             or data.get('corrected') is True) for receipt in receipts)


def validate_reported_memory_replacement(answer,receipts):
    """Appending a detail is not proof of replacing a retained record."""
    if memory_replacement_proven(receipts):return
    record=r'(?:memory|stored\s+(?:record|fact|preference|detail)|minnet|lagr(?:et|a)\s+(?:opplysning\w*|preferanse\w*))'
    verb=r'(?:replaced|corrected|erstattet|erstatta|rettet|retta)'
    claim=re.compile(r'\b(?:I|we|jeg|eg|vi)\s+(?:(?:have|har)\s+)?'+verb+
        r'\s+(?:[\w’\x27-]+\s+){0,5}'+record+r'\b|\b'+record+
        r'\s+(?:was|has\s+been|ble|vart)\s+'+verb+r'\b',re.I)
    if any(claim.search(clause) for clause in _literal_assertion_units(answer)):
        raise ToolError('answer_not_grounded',
            'This reply reports replacement of a stored record, but there is no confirmed correction receipt. Describe only the actual saved detail, denial, or remaining work.')


def validate_calendar_coverage(answer,packets):
    """Check narrow absence/causality claims against actual read telemetry.

    Source selection remains the primary's. Only its returned dated scopes and
    telemetry participate; no user question or event title is interpreted.
    """
    scopes=set();has_calendar_content=False
    for packet in packets:
        if not isinstance(packet,dict):continue
        data=packet.get('data') or {}
        if isinstance(data,dict):
            scopes.update((data.get('query_scope') or {}).get('source_ids',[]))
            has_calendar_content|=isinstance(data.get('events'),list)
    if has_calendar_content:
        # Complete reads still cover only their connected sources. A local
        # school-boundary disclaimer cannot qualify a later exhaustive claim.
        exhaustive=(r'\b(?:the\s+)?only\s+(?:[\w’\x27-]+\s+){0,3}(?:appointment|event)\s+'
            r'(?:scheduled|planned|booked)\b|\bno\s+other\s+(?:[\w’\x27-]+\s+){0,2}'
            r'(?:appointments|events)\s+(?:are\s+)?(?:scheduled|planned|booked)\b')
        for clause in _calendar_assertion_clauses(answer):
            if _grounding_question(clause):continue
            if re.search(r'\b(?:calendars?|kalender\w*|returned|listed)\b|'
                    r'\brecords\s+(?:show|list|contain)\b|\b(?:in|from)\s+'
                    r'(?:(?:the|these|those|checked|available|returned)\s+){0,3}records\b',clause,re.I):continue
            for match in re.finditer(exhaustive,clause,re.I):
                head=clause[:match.start()]
                if re.search(r'\b(?:not|never)\s*(?:(?:the|an?|any)\s+)?$|'
                        r'\b(?:may|might|could)\s+(?:be|have\s+been)\s+(?:the\s+)?$|'
                        r'\b(?:cannot|can.t)\s+(?:confirm|tell|know|say)\b',head,re.I):continue
                if re.match(r'^\s*(?:if|whether)\b',head,re.I) and not re.search(r'[,;]',head):continue
                raise ToolError('answer_not_grounded',
                    'This calendar read covers its connected sources, not every possible appointment. '
                    'Omit the exhaustive only/no-other claim, or qualify it in its own clause as what '
                    'was listed in the checked calendar. A school-boundary disclaimer does not supply that scope.')
    limited=False;failed_refresh=False;cached_available=False
    for packet in packets:
        if not isinstance(packet,dict):continue
        data=packet.get('data') or {}
        if not isinstance(data,dict):continue
        if data.get('query_scope') and (packet.get('coverage') or {}).get('failures'):limited=True
        health=(data.get('source_health') or {}).get('calendars',[])
        direct=data.get('calendars',[])
        rows=(health if isinstance(health,list) else [])+(direct if isinstance(direct,list) else [])
        for row in rows:
            if not isinstance(row,dict) or 'refresh_status' not in row:continue
            if scopes and row.get('entity_id') not in scopes:continue
            refresh=row.get('refresh_status') in ('failed','stale','incomplete')
            limited|=refresh or row.get('source_availability')=='unavailable'
            failed_refresh|=refresh
            successful_content_read=(bool(data.get('query_scope')) or bool(data.get('events')))
            cached_available|=(refresh and row.get('source_availability')=='available'
                and successful_content_read and packet.get('status') in ('ok','ok_empty','partial')
                and not (packet.get('coverage') or {}).get('failures'))
    if not limited:return
    uncertain=re.compile(r"\b(?:may|might|could|possibly|whether|if|unless|cannot (?:tell|know|confirm)|can.t (?:tell|know|confirm)|does not prove|doesn.t prove|kanskje|mulig|mogeleg|hvis|dersom|kan ikke bekrefte|kan ikkje stadfeste)\b",re.I)
    disclosure=re.search(r'\b(?:refresh|sync|mirror|calendar|kalender|oppdatering)\w*\b[^.!?\n]{0,90}\b(?:failed|failure|stale|incomplete|unavailable|could not|cannot|unable|feilet|mislykket|utilgjengelig)\b|'
        r'\b(?:failed|stale|unavailable|incomplete)\b[^.!?\n]{0,65}\b(?:refresh|sync|mirror|calendar)\b',answer,re.I)
    for sentence in re.split(r'(?<=[.!?;])\s+|\n|\s+(?:but|however|men)\s+',answer,flags=re.I):
        def asserted(pattern):
            return any(not uncertain.search(sentence[:match.start()]) for match in re.finditer(pattern,sentence,re.I))
        if asserted(r'\b(?:nothing for (?:her|him|them|you) to bring|no (?:specific )?preparation (?:is )?required|nothing (?:she|he|they|you) (?:needs?|have) to bring)\b'):
            raise ToolError('answer_not_grounded','A failed or incomplete calendar read cannot establish that no preparation is required or there is nothing to bring. State the observed source limitation and keep requirements unknown; an empty returned list is not a completed negative search.')
        if (not disclosure and asserted(r'\bno\s+(?:other\s+)?(?:scheduled\s+)?(?:appointments|events)\b|\bnothing\s+(?:is\s+)?scheduled\b')):
            raise ToolError('answer_not_grounded','This dated calendar read has failed/incomplete source coverage. Explain that observed limitation when describing the empty or incomplete result; do not present it as complete household coverage.')
        if failed_refresh and asserted(r'\b(?:refresh|sync|failure)\b[^.!?\n]{0,80}\b(?:does not|doesn.t|cannot|can.t)\s+(?:explain|account for)\b'):
            raise ToolError('answer_not_grounded','Refresh telemetry does not establish the cause of this missing entry, or rule the failed refresh out as a possible explanation. Report the observed failure and say it may explain incomplete visibility; keep upstream existence and the actual cause unknown.')
        if failed_refresh and asserted(r'\b(?:because|due to|caused by|as a result of)\b[^.!?\n]{0,100}\b(?:'
                r'(?:refresh|sync|mirror)\b[^.!?\n]{0,45}\b(?:failed|failure|stale)|'
                r'(?:failed|failure|stale)\b[^.!?\n]{0,45}\b(?:refresh|sync|mirror))\b'):
            raise ToolError('answer_not_grounded','A failed refresh may explain incomplete visibility, but this telemetry does not prove it caused the particular missing appointment. Qualify that inference and keep the actual cause unknown.')
        if cached_available and asserted(r'\b(?:all\s+)?(?:calendar (?:data|contents)|cached (?:data|events)|(?:its|the) contents)\s+(?:is|are)\s+unavailable\b'):
            raise ToolError('answer_not_grounded','The HA calendar data is available while its upstream refresh is failed/stale. Distinguish accessible cached contents from uncertain upstream freshness; do not say the cached contents are unavailable.')


def validate_calendar_absence(answer,source_data,receipts=(),proposals=()):
    """Scoped absence is not creation/deletion proof. No request interpretation.

    This narrow lexical check is not a general semantic-verification claim;
    manual source/wording acceptance remains required.
    """
    def scoped(value):
        if isinstance(value,dict):
            if isinstance(value.get('query_scope'),dict):return True
            rows=value.get('calendars')
            if isinstance(rows,list) and any(isinstance(r,dict) and 'refresh_status' in r for r in rows):return True
            return any(scoped(v) for v in value.values())
        return isinstance(value,list) and any(scoped(v) for v in value)
    if not scoped(source_data):return
    deleted=any(r.get('status')=='confirmed' and r.get('effect')=='calendar_change'
        and (r.get('result',{}).get('state')=='deleted'
            or r.get('result',{}).get('operation') in ('cancel','delete')) for r in receipts)
    draft=any(r.get('proposed_not_committed') is True for r in proposals)
    claim=re.compile(r'\b(?:has|have|had)\s+(?:not|never)\s+(?:yet\s+)?been\s+(?:created|added|scheduled|entered|saved)\b|'
        r'\b(?:was|were)\s+(?:not|never)\s+(?:yet\s+)?(?:created|added|scheduled)\b|'
        r'\b(?:was|is|has been)\s+deleted\b|\b(?:ikke|ikkje|aldri)\s+(?:blitt\s+)?(?:opprettet|oppretta|lagt inn|lagt til)\b',re.I)
    uncertainty=re.compile(r"\b(?:might|may|could|possibly|whether|if|unless|cannot (?:tell|know|confirm)|can.t (?:tell|know|confirm)|does not (?:mean|prove)|doesn.t (?:mean|prove)|kanskje|mulig|mogeleg|hvorvidt|dersom|hvis|betyr ikke|betyr ikkje|beviser ikke)\b",re.I)
    for sentence in re.split(r'(?<=[.!?])\s+|\n',answer):
        for match in claim.finditer(sentence):
            if uncertainty.search(sentence[:match.start()]):continue
            if deleted and re.search(r'\bdeleted\b',match.group(),re.I):continue
            if draft and re.search(r'\b(?:added|saved)\b',match.group(),re.I):continue
            raise ToolError('answer_not_grounded','The calendar read establishes only what was returned in its source/date scope. It does not establish that an appointment was never created, not added upstream or deleted. Use the actual scope and refresh telemetry; keep upstream existence unknown unless an authoritative source proves it. Do not recommend creating a duplicate from scoped absence.')


def validate_calendar_absence_range(answer,source_data,parse_dates):
    """An explicit inclusive absence range cannot widen selected query dates.

    This checks only literal calendar-for/through/shows-no clauses in the
    answer. It never resolves a user date, chooses a calendar or proves that
    unconnected calendars are empty. Ambiguous/unlabelled prose stays outside
    this narrow check and still requires manual source acceptance.
    """
    from datetime import datetime,timedelta,date
    from zoneinfo import ZoneInfo
    intervals=[]
    for data in source_data:
        if not isinstance(data,dict) or not isinstance(data.get('events'),list):continue
        scope=data.get('query_scope') or {}
        try:
            start=datetime.fromisoformat(scope['start']);end=datetime.fromisoformat(scope['end_exclusive'])
            if start.tzinfo is None or end.tzinfo is None or start>=end:continue
            intervals.append((start.astimezone(ZoneInfo('Europe/Oslo')).date(),
                (end-timedelta(microseconds=1)).astimezone(ZoneInfo('Europe/Oslo')).date()))
        except (KeyError,TypeError,ValueError):continue
    if not intervals:return
    seeds={value.isoformat() for interval in intervals for value in interval}
    pattern=(r'\b(?:calendar|kalender(?:en)?)\s+for\s+(?P<scope>[^.!?\n]{5,300}?)\s+'
        r'(?:shows?|contains?|returned?|viser|inneholder)\s+(?:no|ingen)\s+'
        r'(?:(?:recorded|scheduled|registrerte|planlagte)\s+){0,2}'
        r'(?:appointments?|events?|avtaler|arrangementer)\b')
    for match in re.finditer(pattern,answer,re.I):
        if re.match(r'[^.!?\n]*\?',answer[match.end():]):continue
        prefix=re.split(r'[.!?\n]',answer[:match.start()])[-1]
        if re.search(r"\b(?:if|whether|cannot\s+confirm|can.t\s+confirm|hvis|dersom|kan\s+ikke\s+bekrefte)\b",prefix,re.I):continue
        if not re.search(r'\b(?:through|til\s+og\s+med)\b',match['scope'],re.I):continue
        stated=parse_dates(match['scope'],seeds)
        if len(stated)!=2:continue
        first,last=sorted(date.fromisoformat(value) for value in stated)
        cursor=first;covered=False
        for beginning,ending in sorted(intervals):
            if ending<cursor:continue
            if beginning>cursor:break
            if ending>=last:covered=True;break
            cursor=ending+timedelta(days=1)
        if not covered:
            actual=', '.join(beginning.isoformat()+' through '+ending.isoformat() for beginning,ending in sorted(set(intervals)))
            raise ToolError('answer_not_grounded','The explicit absence range is wider than the selected calendar query dates: '+actual+'. Read the required date range or describe only the actual returned scope; the host has chosen no new date or source.')


def validate_profile_calendar_absence(answer,reader_names):
    """A profile/memory read cannot establish dated calendar absence.

    Only the observed narrow negative wording is checked. This reads no user
    request and is not general semantic verification of arbitrary prose.
    """
    readers=set(reader_names)-{None,''}
    profile_only={'household_read','memory_search','activity_read','sources_list',
        'household_profile','household_memory','calendar_health',
        'date_weekday','date_period','date_days_ahead','date_validate','time_resolve'}
    if not readers or not readers<=profile_only:return
    absence=re.compile(r'\b(?:no|not any)\s+(?:(?:specific|scheduled|other|predefined|dated|confirmed|recorded)\s+){0,3}'
        r'(?:routine\s+or\s+)?(?:calendar\s+)?(?:appointments?|events?)\b|'
        r'\b(?:ingen|ikke noen|ikkje nokon)\s+(?:(?:planlagte|andre|registrerte|konkrete)\s+){0,3}'
        r'(?:avtaler?|avtalar?|arrangement(?:er)?)\b',re.I)
    qualified=re.compile(r"\b(?:if|unless|whether|may|might|could|cannot confirm|can.t confirm|"
        r"reported|mentioned|said|told|hvis|dersom|viss|rapporterte|sa|nevnte|"
        r"kan ikke bekrefte|kan ikkje stadfeste)\b",re.I)
    for sentence in re.split(r'(?<=[.!?])\s+|\n',answer):
        if sentence.rstrip().endswith('?'):continue
        for match in absence.finditer(sentence):
            if qualified.search(sentence[:match.start()]):continue
            # A negative operation statement is not an assertion that the
            # person's calendar is empty. Positive effects still need receipts.
            if re.match(r'\s+(?:(?:has|have|was|were)\s+)?(?:been\s+)?(?:saved|added|created|written)\b',sentence[match.end():],re.I):continue
            raise ToolError('answer_not_grounded','Only profile/memory/catalogue/health facts support this reply; no dated appointment read supports its calendar-absence claim. Read the relevant calendar date with calendar_lookup before asserting no appointments. An unreturned profile section or empty memory search is not a calendar search.')


def validate_routine_times(answer,source_data):
    """A routine-only clock is usual, not confirmed attendance. No request parsing."""
    from jarvis.assistant_measurements import clocks,METADATA
    routine=set();dated=set();school_weeklies=[]
    def values(value):
        if isinstance(value,str):return clocks(value)
        if isinstance(value,dict):return set().union(*(values(v) for k,v in value.items() if k not in METADATA)) if value else set()
        if isinstance(value,list):return set().union(*(values(v) for v in value)) if value else set()
        return set()
    def visit(value):
        if isinstance(value,dict):
            if str(value.get('key','')).startswith('usual_'):routine.update(values(value))
            for key,item in value.items():
                if key=='school' and isinstance(item,dict) and isinstance(item.get('weekly_hours'),dict):
                    routine.update(values(item['weekly_hours']))
                    school_weeklies.append({str(day).casefold():hours for day,hours in item['weekly_hours'].items()})
                elif str(key).startswith('usual_') or key in ('work_routine','school_routine'):
                    routine.update(values(item))
                else:visit(item)
            for event in value.get('events',[]) if isinstance(value.get('events'),list) else []:
                if isinstance(event,dict):dated.update(values({k:event.get(k) for k in ('start','end')}))
            dated.update(values({k:value.get(k) for k in ('leave_at','arrive_at','home_arrival_at','meal_end_at','next_venue_arrival_at')}))
        elif isinstance(value,list):
            for item in value:visit(item)
    visit(source_data)
    from jarvis.assistant_routine_clocks import routine_clock_scope,WEEKDAY_NAMES
    unqualified_routine_clocks,school_header_rows=routine_clock_scope(answer,(routine&clocks(answer))-dated)
    if school_weeklies:
        # Bind a literal school/weekday clock claim to the selected timetable,
        # not merely to any clock value occurring elsewhere in that week.
        # Ambiguous multi-day prose and negated/conditional claims retain the
        # existing conservative checks. No user text or date intent is read.
        aliases={name:day[0] for day in WEEKDAY_NAMES for name in day}
        weekdays=re.compile(r'\b(?:'+'|'.join(aliases)+r')\b',re.I)
        uncertain=re.compile(r"\b(?:no|not|never|isn.t|doesn.t|don.t|cannot|can.t|unknown|uncertain|if|whether|ikke|ikkje|aldri|hvis|dersom)\b",re.I)
        for sentence in [*re.split(r'(?<=[.!?;])\s+|\n',answer),*('school '+row for row in school_header_rows)]:
            if (sentence.rstrip().endswith('?') or uncertain.search(sentence)
                    or not re.search(r'\b(?:school|skole\w*|skule\w*)\b',sentence,re.I)):continue
            days={aliases[match.group().casefold()] for match in weekdays.finditer(sentence)}
            if not days:continue
            stated=(clocks(sentence)&routine)-dated
            # One stated routine clock attached to several named days is
            # still checkable on every one of them. Multiple clocks and days
            # may describe separate clauses, so keep that ambiguous case
            # conservative rather than assigning clocks to days ourselves.
            if len(days)>1 and len(stated)!=1:continue
            for day in sorted(days):
                allowed=set().union(*(values(week.get(day)) for week in school_weeklies))
                if stated-allowed:
                    raise ToolError('answer_not_grounded','The selected usual school timetable does not supply '+
                        ', '.join(sorted(stated-allowed))+' for '+day+'. Keep school clocks attached to their listed weekdays; an unlisted weekday has no recorded usual school-finish boundary, not an invented weekday finish or confirmed attendance.')
    if unqualified_routine_clocks:
        raise ToolError('answer_not_grounded','Those clock times are supplied only by a usual routine, not confirmed attendance. State that they are usual/normally scheduled; do not present them as confirmed for this date.')


def venue_pattern(venue):
    # These are the same generic place noun in the supported answer languages,
    # not inferred aliases for the proper name. Never match a different town or
    # institution, and never inspect a question to choose an activity.
    words=re.split(r'(\bschool\b|\bskole\b|\bskule\b)',venue,flags=re.I)
    return ''.join(r'(?:school|skole|skule)' if word.casefold() in ('school','skole','skule') else re.escape(word)
        for word in words)


def validate_unknown_calendar_venue(answer,events):
    """A blank, note-free calendar does not prove an organiser's decision.

    The caller restricts this to calendar-only evidence. Mixed/explicit notes
    stay outside this narrow literal check; questions and conditions are valid.
    """
    if not events or any(event.get('location') or event.get('description') or event.get('notes') for event in events):return
    claim=(r'\b(?:venue|location|place)\s+(?:(?:has|have)\s+not\s+(?:yet\s+)?been\s+decided|'
        r'(?:is|remains)\s+(?:still\s+)?undecided|(?:is|has)\s+yet\s+to\s+be\s+decided)\b|'
        r'\b(?:stedet|staden|lokalet|møtestedet)\s+er\s+(?:(?:ennå|enda|enno)\s+)?'
        r'(?:ikke|ikkje)\s+(?:(?:ennå|enda|enno)\s+)?bestemt\b')
    tentative=r"\b(?:if|whether|may|might|could|cannot|can.t|does not (?:mean|establish|prove)|doesn.t (?:mean|establish|prove)|no evidence|not known|hvis|dersom|om|kan ikke|betyr ikke)\b"
    for sentence in re.split(r'(?<=[.!?])\s+|\n',answer):
        if sentence.rstrip().endswith('?'):continue
        for match in re.finditer(claim,sentence,re.I):
            if re.search(tentative,sentence[:match.start()],re.I):continue
            raise ToolError('answer_not_grounded','The selected calendar location is blank and supplies no organiser note about a pending decision. State that the venue is unknown/not recorded in this calendar; do not claim the organiser has not decided it. Preserve this distinction when shortening or translating.')


def venue_mention_qualified(before,after):
    """A kit/routine adjective cannot qualify an independent destination."""
    before=before.rsplit(';',1)[-1];after=after.split(';',1)[0]
    new_subject=r'(?:i|we|you|he|she|they|it|jeg|eg|vi|du|hun|han|de|dei|det|go|leave|travel|bring|wear|dra|reis|ta)\b'
    before=re.split(r'\b(?:and|but|then|however|og|men|deretter|så)\s+(?='+new_subject+r')',before,flags=re.I)[-1]
    adjective=r'(?:usual|normal|typical|vanlig(?:e|st|ste)?|vanleg(?:e|ast|aste)?)'
    role=r'(?:venue|location|place|destination|school|hall|sted(?:et)?|stad(?:en)?|øving(?:s)?plass(?:en)?|(?:øvings|trenings)(?:sted(?:et)?|stad(?:en)?)|skole|skule|lokale(?:t)?)'
    activity=r'(?:(?:band|rehearsal|practice|training|gymnastics|meeting|øvings|trenings|korps)\s+){0,3}'
    usual_role=(r'(?:(?:(?:the|her|his|their|den|det|hennes|hans)\s+)?'+adjective+r'\s+'
        +activity+role+r'\s*[,():–— -]*\s*)?')
    article=r'(?:the\s+)?'
    named_destination=usual_role+article
    adverb=r'(?:usually|normally|typically|vanligvis|vanlegvis|normalt|som\s+regel)'
    if re.search(r'\bassuming\s+(?:that\s+)?(?:(?:the|her|his|their|this)\s+)?'
            r'(?:(?:rehearsal|practice|training|session|appointment|venue|location)\s+'
            r'(?:is\s+)?(?:(?:at|in)\s+)?)?'+article+r'$',before,re.I):return True
    clock=r'(?:[01]?\d|2[0-3])[:.][0-5]\d(?:\s*(?:am|pm))?'
    span=(r'(?:(?:from|fra)\s+'+clock+r'\s*(?:to|til|[–—-])\s*'+clock+
        r'|(?:between|mellom)\s+'+clock+r'\s+(?:and|og)\s+'+clock+r')')
    # The scope of "check whether" ends at the actual venue predicate.
    # Exempt its bounded clocks from the clause separators. A usual-venue
    # apposition after the predicate stays in the named destination instead.
    verification=(
        r'\b(?:check|confirm|verify)\b[^,.!?;:–—]{0,70}\b(?:whether|if)\b'
        r'(?P<scope>[^!?;]{0,80})\b(?:is|at|in)\s*'+named_destination+r'$',
        r'\b(?:sjekk(?:e|er|es)?|bekreft(?:e|er|es)?)\b[^,.!?;:–—]{0,70}\bom\b'
        r'(?P<scope>[^!?;]{0,80})\b(?:er(?:\s+(?:på|ved))?|på|ved)\s*'+usual_role+r'$')
    for pattern in verification:
        checked=re.search(pattern,before,re.I)
        if not checked:continue
        scope=re.sub(span,' ',checked['scope'],flags=re.I)
        scope=re.sub(r'\b'+clock+r'\b',' ',scope,flags=re.I)
        if not re.search(r'[,.!?;:–—]|(?<!\S)-(?!\S)|\b(?:and|but|or|then|however|yet|while|before|after|although|'
                r'og|men|eller|deretter|så|før|etter)\b',scope,re.I):return True
    # Explicitly scheduling/confirming this occurrence at a place is stronger
    # than an appended habitual label. "Planned at X, the usual venue" still
    # asserts an occurrence venue that the selected usual profile cannot prove.
    occurrence=re.search(r'\b(?:scheduled|planned|confirmed|booked|arranged|planlagt|bekreftet|bekrefta|avtalt)'
        r'\s+(?:(?:to\s+take\s+place|to\s+be)\s+)?(?:'+span+r'\s+)?(?:at|in|for|på|ved)\s*'
        +named_destination+r'$',before,re.I)
    if not occurrence:
        listed=re.search(r'\blisted\s+(?:at|in)\s*'+named_destination+r'$',before,re.I)
        if listed and re.search(r'\b(?:event|appointment|rehearsal|practice|training|session)\s+'
                r'(?:is|was)\s+(?:not\s+only\s+)?$',before[:listed.start()],re.I):occurrence=listed
    directed=re.search(r'\b(?:should|must|needs?\s+to)\s+(?:bring|take)\b[^.!?;]{0,140}'
        r'\bto\s*'+named_destination+r'$',before,re.I)
    if directed:
        # Sending the kit to a place is practical destination advice. A later
        # "which is the usual venue" does not make that destination confirmed.
        head=before[:directed.start()]
        if _grounding_question(before+after):return True
        if re.search(r'\b(?:(?:does|do|did)\s+not|doesn.t|don.t|didn.t|not|never)\s*$',head,re.I):return True
        if re.match(r'^\s*(?:if|assuming)\b',head,re.I) and not re.search(r'[,;]',head):return True
        if re.fullmatch(r'\s*assuming\s+(?:(?:the|her|his|their)\s+)?usual\s+(?:venue|location)'
                r'(?:\s+(?:still\s+applies|is\s+unchanged))?\s*,\s*(?:[\w’\x27-]+\s*){0,3}',head,re.I):return True
        if re.fullmatch(r'\s*if\s+(?:the|this|that|her|his|their)\s+'
                r'(?:(?:band|music|orchestra|gymnastics)\s+){0,2}'
                r'(?:rehearsal|practice|training|session|appointment|event)\s+'
                r'(?:uses?|will\s+use|is\s+(?:at|in)|takes?\s+place\s+(?:at|in))\s+'
                r'(?:(?:the|her|his|their)\s+)?usual\s+(?:venue|location)\s*,\s*'
                r'(?:[\w’\x27-]+\s*){0,3}',head,re.I):return True
        if re.search(r'\b(?:usually|normally|typically)\s*$',head,re.I):return True
        return False
    if occurrence:
        head=before[:occurrence.start()]
        # Only this predicate's negation matters. Another person's "not"
        # (or "not only") cannot weaken a scheduled occurrence assertion.
        negated=re.search(r'\b(?:(?:is|are|was|were|er|var)\s+(?:not|ikke|ikkje)|'
            r'(?:will|would|can|could)\s+not\s+be|(?:has|have|had)\s+not\s+been)\s*$',head,re.I)
        question=(re.fullmatch(r'\s*(?:is|are|was|were|er|var)\s+[\w’\x27 -]{1,80}\s*',head,re.I)
            and not re.search(r'\b(?:and|but|then|og|men|deretter)\b',head,re.I)
            and re.fullmatch(r'[^.!?;]*\?\s*',after))
        conditional=re.match(r'^\s*(?:if|whether|assuming|hvis|dersom|om)\b',head,re.I)
        habitual=re.search(r'\b(?:is|are|was|were|er|blir|vert)\s+'+adverb+r'\s*$',head,re.I)
        if question or conditional or habitual:return True
        if not negated:return False
    # An explicit venue assumption grounded in its own usual activity profile
    # is qualified. Another person's assumed kit or a later independent clause
    # cannot supply that qualification for this proper-name mention.
    assumed_venue=re.search(r'(?:^|[,;])\s*(?:(?:and|but|though)\s+)?(?:the|her|his|their)\s+'
        r'venue\s+is\s+assumed\s+to\s+be\s*$',before,re.I)
    assumed_location=re.search(r'(?:^|[,;])\s*(?:(?:and|but|though)\s+)?the\s+'
        r'location\s+is\s+assumed\s+to\s+be\s*$',before,re.I)
    # The location clause must attach directly to the scheduling clause;
    # searching any earlier activity predicate would borrow its scope across
    # an independent clause about a person's current location.
    activity_scope=(assumed_location and re.fullmatch(r'\s*(?:the|this|that|her|his|their)\s+'
        r'(?:event|appointment|rehearsal|practice|training|session)\s+(?:is|was)\s+'
        r'(?:scheduled|planned|booked)\s+'+span+r'\s*',before[:assumed_location.start()],re.I))
    assumed_tail=re.fullmatch(r'\s+based\s+on\s+(?:(?:her|his|their|the)\s+)?usual\s+activity\s+profile'
        r'(?:\s*,?\s*(?:though|but|although)\s+(?:the|this)\s+calendar(?:\s+entry)?(?:\s+itself)?\s+'
        r'(?:does\s+not\s+(?:specify|record|confirm)|has\s+no)\s+(?:a\s+)?(?:venue|location))?\s*[,!? ]*',after,re.I)
    if (assumed_venue or assumed_location and activity_scope) and assumed_tail:
        return True
    # Direct adjective/role binding either side of this exact proper name.
    if re.search(r'\b'+adjective+r'\s*$',before,re.I):return True
    if re.search(r'\b'+adjective+r'\s+'+activity+role+
            r'\s*(?:(?:is|are|at|in|of|er|på|ved)\s*)?[,():–— -]*'
            r'(?:(?:the|her|his|their|den|det|hennes|hans)\s+)?$',before,re.I):return True
    described=re.search(r'\b'+adjective+r'\s+'+activity+role+
        r'\s+(?:for|til)\s+(?P<descriptor>[^,;.!?]{1,45})\s+(?:is|are|at|in|er|på|ved)\s*$',before,re.I)
    if described and not re.search(r'\b(?:is|are|was|were|has|have|had|will|would|can|could|goes|went|'
            r'leaves|travels|and|but|then|or|er|var|blir|skal|går|drar|reiser|og|men|eller)\b',
            described['descriptor'],re.I):return True
    role_end=r'(?=\s*(?:[,;.!?():–—-]|$)|\s+(?:for|of|where|which|that|in|at|i|på|ved|til|som|and|og|but|men)\b)'
    if re.match(r'^[\s,():–—-]*(?:(?:as|som|is|er|which\s+is|som\s+er)\s+)?'
            r'(?:(?:the|her|his|its|their|det|den|hennes|hans)\s+)?'+adjective+r'\s+'+activity+role+r'\b'+role_end,after,re.I):return True
    # Habitual destination statements, bounded by the current clause.
    if re.search(r'\b'+role+r'\s+(?:is|are|er)\s+'+adverb+r'\s*$',before,re.I):return True
    if re.search(r'\b'+adverb+r'\s+(?:is|are|er)\s+'
            r'(?:(?:the|her|his|their|den|det|hennes|hans)\s+)?'+activity+role+r'\s*$',before,re.I):return True
    if re.search(r'\b'+adverb+r'\s+(?:(?:takes?|take)\s+place\s+|(?:is|are|meets?|trains?|rehearses?|er|holdes|skjer)\s+)?'
            r'(?:at|in|på|ved)\s*'+article+r'$',before,re.I):return True
    # "Held" can describe stored equipment, so require an actual bounded
    # activity/pronoun subject rather than borrowing any earlier "usually".
    held_subject=(r'(?:it|gymnastics|(?:(?:the|this|that|her|his|their)\s+)?'
        r'(?:(?:band|music|orchestra|gymnastics)\s+){0,2}'
        r'(?:rehearsal|practice|training|session|appointment|meeting))')
    if re.search(r'(?:^|[,;])\s*(?:(?:but|however)\s+)?'+held_subject+r'\s+'
            r'(?:is|was)\s+'+adverb+r'\s+held\s+(?:at|in)\s*'+article+r'$',before,re.I):return True
    # In a fronted Norwegian habitual clause the finite verb precedes its
    # subject: "vanligvis foregår den på...". Keep a bounded activity/pronoun
    # subject, never a free clause that could borrow another person's routine.
    subject=r'(?:den|det|(?:korps|band)?øving(?:en|a)?|trening(?:en|a)?)'

    # A fronted habitual pronoun copula plus this SAME venue's explicit
    # unconfirmed-location tail does not assert its current occurrence venue.
    # The stronger scheduled/confirmed-at rejection above remains first.
    habitual_copula=r'(?:vanligvis|vanlegvis|normalt|som\s+regel|vanligst|vanlegast)'
    local_unconfirmed=(r'^[\s,–—-]*(?:men|but)\s+(?:(?:the|det|den)\s+)?'
        r'(?:sted(?:et)?|stad(?:en)?|lokale(?:t)?|øvingssted(?:et)?|treningssted(?:et)?|venue|location)'
        r'\s+(?:er|is)\s+(?:ikke|ikkje|not)\s+(?:bekreftet|bekrefta|stadfesta|confirmed)\b')
    if (re.search(r'(?:^|[,;])\s*(?:(?:men|og)\s+)?'+habitual_copula+r'\s+er\s+'
            +subject+r'\s*(?:(?:på|ved|i)\s*)?$',before,re.I)
            and re.match(local_unconfirmed,after,re.I)):return True
    if re.search(r'\b'+adverb+r'\s+(?:foregår|føregår)\s+'+subject+r'\s+(?:på|ved|i)\s*$',before,re.I):return True
    if re.search(r'\b'+adverb+r'\s+(?:blir|vert)\s+'+subject+r'\s+'
            r'(?:holdt|halden|avholdt)\s+(?:på|ved|i)\s*$',before,re.I):return True
    if re.search(r'\b'+subject+r'\s+(?:blir|vert)\s+'+adverb+r'\s+'
            r'(?:holdt|halden|avholdt)\s+(?:på|ved|i)\s*$',before,re.I):return True
    if re.search(r'\bpleier\s+å\s+(?:være|vere|møtes|øve|trene)\s+(?:på|ved|i)\s*$',before,re.I):return True
    if re.match(r'^[\s,–—-]*(?:as\s+usual|som\s+vanlig|som\s+vanleg)\b',after,re.I):return True
    return bool(re.match(r'^[\s,():–—-]*(?:(?:but|and|men)\s+)?(?:please\s+)?'
        r'(?:check|confirm|verify)\b[^.!?;]{0,60}\b(?:venue|location)\b',after,re.I))


def _recorded_venue_mention(text,mention,venue,events):
    # An outgoing place claim needs one actual named source occurrence.
    cursor=0
    for clause in _calendar_assertion_clauses(text):
        start=text.find(clause,cursor)
        if start<0:continue
        cursor=start+len(clause)
        if not start<=mention.start()<cursor:continue
        matches=[]
        for event in events:
            title=event.get('title')
            if not isinstance(title,str) or not title.strip():continue
            pattern=r'(?<!\w)'+re.escape(title.strip())+r'(?!\w)'
            named=[m for m in re.finditer(pattern,clause,re.I)
                if not (start+m.start()<mention.end() and start+m.end()>mention.start())]
            if named:matches.append((event,named))
        if len(matches)!=1:return False
        event,named=matches[0]
        booked=event.get('location')
        if not isinstance(booked,str) or not booked.strip():return False
        left=mention.start()-start;right=mention.end()-start
        compound=booked.casefold()!=venue.casefold()
        if compound:
            # A usual place name can occur inside another appointment's full
            # booked address. Bind this exact mention to that literal address.
            full_place=re.finditer(r'(?<!\w)'+re.escape(booked.strip())+r'(?!\w)',clause,re.I)
            span=next((match for match in full_place if match.start()<=left and right<=match.end()),None)
            if span is None:return False
            left,right=span.span()
        predicate=(r'\s*(?:(?:is|are|was|were|er|var|blir)\s+|(?:will|would)\s+be\s+)?'
            r'(?:(?:scheduled|planned|held|confirmed|booked|planlagt|bekreftet|avtalt)\s+)?'
            r'(?:at|in|på|i)\s+(?:the\s+)?')
        inverse=r'\s+(?:is|er)\s+(?:the\s+)?(?:recorded\s+)?(?:venue|location|stedet)\s+(?:for|til)\s+'
        for name in named:
            if len(events)==1 or compound:
                before=clause[:min(name.start(),left)].strip()
                after=clause[max(name.end(),right):].strip(' .!?')
                if before or after:continue
            if name.end()<=left and re.fullmatch(predicate,clause[name.end():left],re.I):return True
            if right<=name.start() and re.fullmatch(inverse,clause[right:name.start()],re.I):return True
        return False
    return False


def validate_usual_venues(answer,events,*,profile_only=False,recorded_events=()):
    validate_abstract_usual_venue(answer,events)
    for event in events:
        venue=(event.get('usual_activity') or event.get('usual_activity_reference') or {}).get('usual_venue')
        if not venue or str(event.get('location','')).casefold()==venue.casefold():continue
        text=answer.casefold()
        for mention in re.finditer(venue_pattern(venue),text,re.I):
            start=max(text.rfind('.',0,mention.start()),text.rfind('\n',0,mention.start()))+1
            endings=[i for i in (text.find('.',mention.end()),text.find('\n',mention.end())) if i>=0]
            end=min(endings) if endings else len(text)
            # Asking to verify a named possibility does not assert that the
            # usual venue is confirmed. Keep this local to the actual mention;
            # an unrelated question cannot qualify a separate venue assertion.
            if not venue_mention_qualified(text[start:mention.start()],text[mention.end():end]):
                if recorded_events and _recorded_venue_mention(text,mention,venue,recorded_events):continue
                if profile_only:context='The selected activity profile does not establish an appointment location. '
                elif len(events)>1:context='A dated venue needs the matching occurrence calendar location. '
                elif event.get('location'):context='The calendar location is '+str(event['location'])+'. '
                else:context='The calendar location is blank. '
                matches = [(row.get('title'), row['location']) for row in recorded_events
                           if str(row.get('location') or '').casefold() == venue.casefold()]
                if matches:
                    context+='A selected calendar occurrence records that place. If a place is needed, use '
                    context+='the exact matching appointment title and its calendar location together. '
                    context+='For a kit-only answer, omit the place and give the preparation details. '
                raise UnsupportedUsualVenue('answer_not_grounded', context + USUAL_VENUE_REPAIR,
                    recorded_occurrence=matches[0] if len(matches) == 1 and matches[0][0] else None)


def validate_abstract_usual_venue(answer,events):
    """A single selected blank-location occurrence cannot be scheduled at
    "the usual location" merely by omitting its name. Do not apply this narrow
    anaphora check to an ambiguous multi-event source or an actual dated venue.
    """
    if len(events)!=1:return
    event=events[0]
    profile=event.get('usual_activity') or event.get('usual_activity_reference') or {}
    if event.get('location') or not profile.get('usual_venue'):return
    role=(r'\b(?:(?:the|her|his|their)\s+)?(?:usual|normal|regular)\s+'
        r'(?:venue|location|place)\b|\b(?:den|det)\s+(?:vanlige|vanlege|normale)\s+'
        r'(?:lokasjonen|lokasjon|stedet|staden|lokalet|øvingsstedet|øvingsstaden)\b')
    predicate=(r'\b(?:scheduled|planned|confirmed|booked|arranged|planlagt|bekreftet|bekrefta|avtalt)'
        r'\s+(?:(?:to\s+take\s+place|to\s+be)\s+)?(?:at|in|på|ved)\s*$|'
        r'\b(?:venue|location|place|stedet|staden|lokalet)\s+(?:is|er|will\s+be)\s+'
        r'(?:not\s+only\s+)?$')
    for sentence in re.split(r'(?<=[.!?])\s+|\n',answer):
        if _grounding_question(sentence):continue
        for mention in re.finditer(role,sentence,re.I):
            before=sentence[:mention.start()];after=sentence[mention.end():]
            claim=re.search(predicate,before,re.I)
            if not claim:continue
            # A local conditional venue assumption is not a dated assertion.
            # An earlier independent "if" must not qualify a later copula.
            if (re.match(r'^\s*(?:if|assuming|hvis|dersom|om)\b',before,re.I)
                    and not re.search(r'[,;]|\b(?:then|but|however|men|så|deretter)\b',before,re.I)):continue
            # This guard checks affirmative scheduling. Do not borrow another
            # clause's negation or treat "not only" as local predicate negation.
            if re.search(r'\b(?:(?:is|are|was|were|er|var)\s+(?:not|ikke|ikkje)|'
                    r'(?:will|would|can|could)\s+not\s+be|(?:has|have|had)\s+not\s+been)\s*$',
                    before[:claim.start()],re.I):continue
            if not venue_mention_qualified(before,after):
                raise UnsupportedUsualVenue('answer_not_grounded',
                    'This dated calendar location is blank. Saying it is planned/scheduled at, or is, the usual location '
                    'still asserts an occurrence venue, even without a place name or with only the exact address '
                    'called uncertain. Keep a usual venue as unconfirmed background, or omit it for a kit question.')


def validate_profile_usual_venues(answer,profiles,events=(),*,broad_calendar_scope=False):
    """Selected usual-profile facts cannot become confirmed destinations.

    These are role projections only, never calendar events, reads or proofs.
    A selected occurrence can establish the venue for that same profile.
    In a broad packet, each exempt outgoing place mention must name exactly
    one actual source occurrence and its recorded location. A matching place
    in another clause or activity grants no confirmation. Focused and
    single-event checks retain profile identity for implicit destinations. A
    named, dated calendar occurrence can independently establish its own place.
    """
    broad=bool(broad_calendar_scope and len(events)>1)
    seen=set()
    for profile in profiles:
        venue=profile.get('usual_venue') if isinstance(profile,dict) else None
        if not isinstance(venue,str) or not venue:continue
        identity=(profile.get('id'),profile.get('title'),venue.casefold())
        if identity in seen:continue
        seen.add(identity)
        def confirmed(event):
            if str(event.get('location') or '').casefold()!=venue.casefold():return False
            matched=event.get('usual_activity') or event.get('usual_activity_reference') or {}
            # The admitted profile ID is its identity across people and
            # calendars. A shared title/place never proves that relation.
            return bool(profile.get('id')) and profile['id']==matched.get('id')
        if not broad and any(confirmed(event) for event in events):continue
        # A dated event handle proves that occurrence's recorded location even
        # when an unrelated household activity happens to use the same place.
        single_dated = len(events)==1 and events[0].get('event_handle') and events[0].get('local_start_date')
        validate_usual_venues(answer,[{'usual_activity':profile}],profile_only=True,
            recorded_events=events if broad or single_dated else ())


def dated_preparation_sections(answer,events):
    """Bind explicit weekday sections only when source dates are unambiguous.

    This inspects already-selected evidence and outgoing prose, never the user
    request. Explicit sections keep their own dates even if another date is
    mentioned only in an overview. An unlabelled date retains the existing
    conservative whole-answer checks; ambiguous weekdays remain unpartitioned.
    """
    from datetime import date
    names=(('monday','mandag','måndag'),('tuesday','tirsdag','tysdag'),
        ('wednesday','onsdag'),('thursday','torsdag'),('friday','fredag'),
        ('saturday','lørdag','laurdag'),('sunday','søndag','sundag'))
    days={};event_dates=[]
    for event in events:
        try:day=date.fromisoformat(str(event.get('local_start_date') or event['start'][:10]))
        except (KeyError,TypeError,ValueError):return None
        event_dates.append(day.isoformat())
        days.setdefault(day.weekday(),set()).add(day.isoformat())
    if len(set(event_dates))<2 or any(len(values)!=1 for values in days.values()):return None
    aliases={name:next(iter(days[number])) for number,words in enumerate(names) if number in days for name in words}
    boundary=(r'(?:^|(?<=[.!?;])\s+)[ \t]*(?:[-*•#][ \t]*)*'
        r'(?:(?:on|for|på|til)\s+)?')
    pattern=(r'(?m)(?:'+boundary+r'|(?P<inline>\b(?:on|for|på|til)\s+))'
        r'(?P<weekday>'+ '|'.join(name for words in names for name in words)+r')\b'
        r'(?(inline)(?=\s+\d{1,2}(?!\d)))')
    matches=list(re.finditer(pattern,answer,re.I))
    if not matches or any(m['weekday'].casefold() not in aliases for m in matches):return None
    previous=None
    # This projection protects clothing/hair/arrival/apparatus rules. An
    # earlier instrument or water sentence cannot disable their date scope.
    # Keep ambiguous date-after-clothing clauses conservative.
    preparation=(r'\b(?:wear\w*|arriv\w*|tights|leotard|clothes|hair|ponytail|apparatus|'
        r'turndrakt|tettsittende|hår|hestehale|oppsatt|ha på)\b')
    for match in matches:
        day=aliases[match['weekday'].casefold()]
        if match['inline']:
            prefix=re.split(r'(?<=[.!?;])\s+|\n',answer[:match.start()])[-1]
            # A date after a preparation predicate might qualify that earlier
            # predicate. Do not move it to the previous day by splitting here.
            # Repeated mentions of the same already-bound day remain together.
            if day!=previous and re.search(preparation,prefix,re.I):return None
        previous=day
    sections={day:[] for day in event_dates}
    for index,match in enumerate(matches):
        end=matches[index+1].start() if index+1<len(matches) else len(answer)
        sections[aliases[match['weekday'].casefold()]].append(answer[match.start():end])
    # A common preamble still applies to every occurrence. Labelling a later
    # paragraph must not hide an incompatible all-week requirement.
    common=answer[:matches[0].start()]
    return {day:common+'\n'+'\n'.join(values) if values else answer
            for day,values in sections.items()}


def organiser_preparation_restrictions(notes):
    """Identify the unconditional organiser rules recognised by reply validation."""
    if not isinstance(notes,str) or re.search(r'\b(?:if|unless|hvis|dersom|viss)\b',notes,re.I):
        return ()
    rules=(
        ('leotard_or_close_fitting_clothes',r'\bturndrakt\b.{0,70}\beller\b.{0,70}\btettsittende\b|'
            r'\bleotard\b.{0,70}\bor\b.{0,70}\bclose[- ]fitting\b'),
        ('arrival_condition',r'\bkom klar med\b|\barrive (?:in|wearing|dressed)\b|\bcome dressed\b'),
        ('apparatus_use_timing',r'\b(?:ikke|ikkje|not|never|off)\b[^.!\n]{0,180}'
            r'\bapparat\w*\b[^.!\n]{0,100}\b(?:før|before|until)\b'),
    )
    return tuple(rule for rule,pattern in rules if re.search(pattern,notes,re.I))


def validate_preparation_restrictions(answer,events):
    """Keep source restrictions attached when the answer quotes preparation.

    No question/goal classification: the primary has selected the source events,
    and this checks explicit clothing/hair prose against their linked rules.
    It does not require preparation in an answer that only gives a finish time,
    route or birthday, and is not a general proof of translation completeness.
    """
    if len(events)>1:
        sections=dated_preparation_sections(answer,events)
        if sections is not None:
            for event in events:
                day=str(event.get('local_start_date') or event['start'][:10])
                try:validate_preparation_restrictions(sections[day],[event])
                except UnsupportedOrganiserPreparation as exc:
                    raise UnsupportedOrganiserPreparation(
                        exc.code, 'For '+str(event.get('title','appointment'))+' on '+day+': '+exc.message,
                        exc.issue_kinds) from exc
            return
    clothing=r'\b(?:leotard|tights|close[- ]fitting|tight[- ]fitting|turndrakt|tettsittende)\b'
    if not re.search(clothing+r'|\bhair\b.{0,35}\b(?:tied|up|ponytail)\b|\b(?:hestehale|oppsatt hår|håret satt opp)\b',answer,re.I):return
    issues = {}
    for event in events:
        notes=event.get('notes','')
        rules=organiser_preparation_restrictions(notes)
        if not rules:continue
        alternative='leotard_or_close_fitting_clothes' in rules
        if alternative and not (re.search(r'\b(?:leotard|turndrakt)\b',answer,re.I) and
                re.search(r'\b(?:or|eller)\b',answer,re.I) and re.search(r'\b(?:close[- ]fitting|tettsittende)\b',answer,re.I)):
            issues['clothing_alternative'] = 'The preparation reply replaces an organiser clothing alternative. Keep leotard OR close-fitting clothes (turndrakt ELLER tettsittende klær); the usual tights routine cannot replace it.'
        usual=event.get('usual_activity',{})
        usual_text=str(usual.get('preparation',''))+' '+str(usual.get('equipment',[]))
        if alternative and re.search(r'\b(?:close[- ]fitting|tettsittende)\b',answer,re.I) and re.search(r'\btights\b',usual_text,re.I) and not re.search(r'\btights\b',notes,re.I):
            for sentence in re.split(r'[.!?\n]',answer):
                mandatory=re.search(r'\b(?:wear|bring|needs?|pack|bruk|trenger|ta med|ha på)\s+(?:(?:her|the|sine?|seg|deg)\s+)?tights\b',sentence,re.I)
                if not mandatory:continue
                prefix=sentence[max(0,mandatory.start()-65):mandatory.start()]
                suffix=sentence[mandatory.end():mandatory.end()+45]
                qualified=re.search(r'\b(?:can|could|may|optional|not|never|don.t|kan|valgfritt|ikke|ikkje)\s+(?:\w+\s+){0,3}$|'
                    r'\b(?:such as|for example|for eksempel)\W*$',prefix,re.I) or re.search(
                    r'^\s*(?:,\s*)?(?:as an? (?:example|option)|which (?:is|are) optional)',suffix,re.I)
                if mandatory and not qualified:
                    issues['saved_clothing_default'] = 'The current organiser clothing alternative replaces the saved tights default. Remove the extra mandatory tights requirement; retain the organiser choice and the other applicable instructions.'
                    break
        if 'arrival_condition' in rules and re.search(clothing,answer,re.I) and not re.search(
                r'\b(?:wear(?:ing)?|arrive (?:in|wearing|dressed)|come dressed|be dressed|bruk|ha på|møt i|kom i|vær iført)\b',answer,re.I):
            issues['arrival_condition'] = 'The organiser says to arrive dressed. Preserve that by saying wear or arrive in the stated clothing; merely preparing or bringing it loses the arrival condition.'
        if 'apparatus_use_timing' in rules and not (re.search(r'\b(?:apparatus|apparat\w*)\b',answer,re.I) and
                re.search(r'\b(?:not|never|off|cannot|ikke|ikkje|avoid|mustn[’\']t|don[’\']t|can[’\']t)\b',answer,re.I) and re.search(r'\b(?:until|before|før)\b',answer,re.I)):
            issues['apparatus_use_timing'] = 'The preparation reply uses organiser clothing/hair instructions but drops their apparatus-use restriction. Include staying off the apparatus until training starts; preserve the linked clothing alternative too.'
    if issues:
        raise UnsupportedOrganiserPreparation('answer_not_grounded', ' '.join(issues.values()), issues)


def validate_departure_basis(answer,evidence):
    """A quoted checked departure retains its venue and allowance basis.

    Only explicitly selected typed journey results are considered. No request,
    task, venue or event is inferred from prose, and unrelated replies have no
    departure clock to match. This is a narrow check, not full route entailment.
    """
    from jarvis.assistant_measurements import clocks,durations
    from datetime import datetime,timedelta
    mentioned=clocks(answer)
    issues=[]
    for data in evidence:
        if not isinstance(data,dict):continue
        timeline=data.get('timing_result') or {}
        try:
            departure=datetime.fromisoformat(timeline['home_departure_at']).strftime('%H:%M')
            arrival=datetime.fromisoformat(timeline['next_venue_arrival_at']).strftime('%H:%M')
        except (KeyError,ValueError,TypeError):departure=arrival=None
        # Check this literal role collision only against the selected typed
        # itinerary. Never infer a journey, destination or intent from prose.
        if departure and arrival and departure!=arrival:
            for sentence in re.split(r'(?<=[.!?])\s+|\n',answer):
                if sentence.rstrip().endswith('?'):continue
                pattern=(r'\b(?:(?:leave|depart)(?:\s+from)?\s+home|'
                    r'(?:leave|depart|set\s+off)\s+for\b)'
                    r'[^\d.!?;\n]{0,70}(?P<clock>\d{1,2}:\d{2}\s*(?:a\.?m\.?|p\.?m\.?)?)')
                for match in re.finditer(pattern,sentence,re.I):
                    if re.search(r"\b(?:not|never|don.t|cannot|can.t)\b",sentence[:match.start()],re.I):continue
                    if clocks(match['clock'])=={arrival}:
                        issues.append('The selected earliest itinerary has home departure at '+departure+
                            ' and next-venue arrival at '+arrival+'. Do not relabel that arrival clock as departure from home. Preserve its estimate and delay qualifications.')
        # The appointment start is a valid source clock, but it is not a
        # possible home-departure deadline when the onward drive takes time.
        # Check only an explicit home-departure clock in a complete same-day
        # typed itinerary; a time modifying an appointment title is ambiguous.
        try:
            events=data['events'];drive=data['journeys']['from_home']['duration_minutes']
            home=datetime.fromisoformat(timeline['home_departure_at'])
            next_start=datetime.fromisoformat(events[1]['start']) if len(events)==2 else None
            latest=(next_start-timedelta(minutes=drive) if type(drive) in (int,float) and drive>0
                and next_start is not None and home.tzinfo is not None and next_start.tzinfo is not None
                and home.date()==next_start.date() and home.utcoffset()==next_start.utcoffset() else None)
        except (KeyError,TypeError,ValueError,OverflowError):latest=None
        if latest is not None:
            explicit=r'\b(?:leave|depart)(?:\s+from)?\s+home\s+(?:at|by|around|about)\s+(?P<clock>\d{1,2}:\d{2}\s*(?:a\.?m\.?|p\.?m\.?)?)'
            for sentence in re.split(r'(?<=[.!?])\s+|\n',answer):
                if sentence.rstrip().endswith('?'):continue
                for match in re.finditer(explicit,sentence,re.I):
                    if re.search(r"\b(?:if|whether|unless|not|never|don.t|cannot|can.t)\b",sentence[:match.start()],re.I):continue
                    clock=next(iter(clocks(match['clock'])),None)
                    if clock and clock>latest.strftime('%H:%M'):
                        issues.append('The selected onward drive requires leaving home by '+latest.strftime('%H:%M')+
                            ' at the latest to reach the '+next_start.strftime('%H:%M')+
                            ' appointment, before unmeasured delays. Do not use its start time or a later clock as the home departure.')
        checked=set()
        for field in ('leave_at','arrive_at'):
            try:checked.add(datetime.fromisoformat(data[field]).strftime('%H:%M'))
            except (KeyError,ValueError,TypeError):pass
        if not mentioned.intersection(checked):continue
        qualified=re.search(r'\b(?:usual|normal|typical|saved)\s+(?:activity\s+)?(?:venue|location)\b|'
            r'\b(?:venue|location)\b[^.!\n]{0,65}\b(?:not confirmed|unconfirmed|check|confirm)\b|'
            r'\b(?:vanlig|vanlige|vanleg|vanlege)\s+(?:sted|stedet|møtested|møtestedet|stad|staden)\b|'
            r'\b(?:assuming|forutsatt)\b',answer,re.I)
        if data.get('venue_basis')=='usual_activity' and not qualified:
            issues.append('The quoted departure uses the saved usual venue, not a venue confirmed for this appointment. State that route basis naturally, for example "assuming the usual venue"; keep the checked times and arrival allowance.')
        allowance=data.get('arrival_allowance_minutes',0)
        if type(allowance) in (int,float) and allowance>0:
            purpose=re.search(r'\b(?:park(?:ing)?|early|arrival|allowance|buffer|settled|getting ready|parkering|ankomst|spillerom)\b',answer,re.I)
            amount=float(allowance) in durations(answer)
            window=clocks(str(data.get('arrive_at',''))).union(clocks(str(data.get('start',''))))
            explicit_window=len(window)==2 and window.issubset(mentioned)
            if not purpose or not (amount or explicit_window):
                issues.append('The checked departure includes a '+str(allowance)+'-minute planning allowance for parking/arriving early. Explain that allowance naturally; the clock alone loses its purpose. Retain the checked times and route qualifications.')
    if issues:raise ToolError('answer_not_grounded',' '.join(dict.fromkeys(issues)))
