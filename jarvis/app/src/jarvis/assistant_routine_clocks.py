"""Finite outgoing routine-clock qualification, never user-request parsing."""
import re,uuid
from jarvis.assistant_measurements import clock_occurrences

ADJ=r'(?:usual|normal|typical|vanlig(?:e)?|vanleg(?:e)?|typisk(?:e)?)'
ADV=r'(?:usually|normally|typically|vanligvis|vanlegvis|normalt|som\s+regel|som\s+vanlig|som\s+vanleg)'
POSSESSIVE=r'(?:(?:her|his|their|the|our|hennes|hans|deira|vår|den|det|en|ein|ei|et|eit)|[\wÆØÅæøå]+[’\x27]s?)'
NOUN=(r'(?:(?:school|work|bus|wake|bed|departure|arrival)\s+)?'
    r'(?:finish(?:\s+time)?|start(?:\s+time)?|end(?:\s+time)?|day|hours|times?|timetable|schedule|routine|bedtime|bus)'
    r'|(?:school|work|skolen?|skulen?|skole(?:tid|dag|slutt)|skule(?:tid|dag|slutt)|arbeids(?:tid|dag)|leggetid|vekke?tid|rutine|rutinen|timeplan)')
TIME_NOUN=r'(?:'+NOUN+r')'
VERB=(r'(?:starts?|finish(?:es)?|ends?|leaves?|begins?|wakes?(?:\s+up)?|gets?\s+up|go(?:es)?\s+to\s+bed|'
    r'gets?\s+out(?:\s+of\s+school)?|slutter|sluttar|slutte|slutta|starter|startar|starte|begynner|byrjar|'
    r'drar|reiser|står\s+opp|legg(?:er)?\s+seg|(?:er|is|are)\s+(?:'+ADV+r'\s+)?(?:ferdig|done|finished))')
PRED=re.compile(r'\b'+VERB+r'\b',re.I)
QUAL_PRED=re.compile(r'\b(?:'+ADV+r'\s+'+VERB+r'|'+VERB+r'\s+'+ADV+
    r'|pleier\s+å\s+'+VERB+r'|(?:er|is|are)\s+'+ADV+r'\s+(?:ferdig|done|finished))\b',re.I)
QUAL_NOUN=re.compile(r'\b'+ADJ+r'\s+'+TIME_NOUN+r'\s+(?:(?:is|are|er|har|at|kl)|'
    r'(?:(?:not|never|ikke|ikkje|aldri)\s+)?'+VERB+r')\b',re.I)
FRAME=re.compile(r'^\s*(?:(?:according\s+to|based\s+on|following|as\s+per|ifølge|ifølgje|etter)\s+'
    r'(?:'+POSSESSIVE+r'\s+)?'+ADJ+r'\s+'+TIME_NOUN+r'|as\s+(?:usual|normal)|'+ADV+r')\s*$',re.I)
HEADER=re.compile(r'^\s*(?:'+POSSESSIVE+r'\s+)?'+ADJ+r'\s+'+TIME_NOUN+r'\s*:\s*$',re.I)
WEEKDAY_NAMES=(('monday','mondays','mon','mandag','mandager','måndag','måndagar'),
    ('tuesday','tuesdays','tue','tirsdag','tirsdager','tysdag','tysdagar'),
    ('wednesday','wednesdays','wed','onsdag','onsdager','onsdagar'),
    ('thursday','thursdays','thu','torsdag','torsdager','torsdagar'),
    ('friday','fridays','fri','fredag','fredager','fredagar'),
    ('saturday','saturdays','sat','lørdag','lørdager','laurdag','laurdagar'),
    ('sunday','sundays','sun','søndag','søndager','sundag','sundagar'))
DAY=r'(?:'+'|'.join(name for day in WEEKDAY_NAMES for name in day)+r')'
LABEL=r'(?:'+DAY+r'|(?:(?:[\wÆØÅæøå]+[’\x27]s?|[\wÆØÅæøå]+)\s+)?'+TIME_NOUN+r')'


def _header_rows(text,occurrences):
    qualified=set();school_rows=[];active=None;offset=0
    for line in text.splitlines(keepends=True):
        content=line.strip()
        if HEADER.fullmatch(content):active=content
        elif active:
            local=[(number,row) for number,row in enumerate(occurrences) if offset<=row['start']<offset+len(line)]
            masked=line
            for _,row in reversed(local):masked=masked[:row['start']-offset]+' CLOCK '+masked[min(row['end']-offset,len(masked)):]
            pattern=r'\s*(?:[-*•]\s*)?'+LABEL+r'\s*:?\s*CLOCK(?:\s*(?:to|until|til|[-–—])\s*CLOCK)?\s*'
            if local and re.fullmatch(pattern,masked,re.I):
                qualified.update(number for number,_ in local)
                if re.search(r'\b(?:school|skole\w*|skule\w*)\b',active,re.I):school_rows.append(content)
            else:active=None
        offset+=len(line)
    return qualified,school_rows


def _qualified_clock(part,match,inherited):
    before=part[:match.start()];after=part[match.end():]
    predicates=list(PRED.finditer(before));latest=predicates[-1] if predicates else None
    if latest:
        if any(row.start()<=latest.start()<row.end() for row in QUAL_PRED.finditer(before)):return True
        if any(row.end()>=latest.end() for row in QUAL_NOUN.finditer(before)):return True
        # A shared predicate inherits only into the immediately following
        # predicate, never a later because/so/new-subject clause in that part.
        if inherited and len(predicates)==1:return True
    elif QUAL_NOUN.search(before):return True
    # A nominal timetable/routine can give a range without a finish verb.
    if re.search(r'\b'+ADJ+r'\s+'+TIME_NOUN+r'\s*(?::|is|are|er|har|from|fra)\s*$',before,re.I):return True
    if re.match(r'\s*(?:is|er)\s+(?:'+POSSESSIVE+r'\s+)?'+ADJ+r'\s+'+TIME_NOUN+r'\b',after,re.I):return True
    if re.match(r'\s*(?:as\s+usual|som\s+(?:vanlig|vanleg))\b',after,re.I):return True
    if not predicates and re.fullmatch(r'\s*'+ADV+r'\s*(?:at|kl(?:okka)?)?\s*',before,re.I):return True
    return inherited and bool(re.match(r'^\s*(?:at|until|to|til|kl(?:okka)?\.?)?\s*$',before,re.I))


def routine_clock_scope(answer,required):
    """Return unqualified occurrences and explicitly school-labelled rows.

    Clock normalization/range suffixes come from the same measurement parser.
    Whitespace wrapping is not a new clause. Only an explicit timetable header
    applies to contiguous literal clock-list rows, never subsequent prose.
    """
    if not required:return [],[]
    text,occurrences=clock_occurrences(answer)
    headers,school_rows=_header_rows(text,occurrences)
    nonce='CLOCK'+uuid.uuid4().hex+'Z'
    while nonce in text:nonce='CLOCK'+uuid.uuid4().hex+'Z'
    marker=re.compile(re.escape(nonce)+r'(\d+)Z')
    marked=text
    for number,row in reversed(list(enumerate(occurrences))):
        suffix='.' if (text[row['end']-1:row['end']]=='.' and re.match(r'\s+[A-ZÆØÅ]',text[row['end']:])) else ''
        marked=marked[:row['start']]+' '+nonce+str(number)+'Z '+suffix+marked[row['end']:]
    marked=re.sub(r'\b(kl(?:okka)?)\.\s*(?='+re.escape(nonce)+r')',r'\1 ',marked,flags=re.I)
    unqualified=[]
    for sentence in re.split(r'[.!?;](?:\s+|$)',marked):
        inherited=False;frame=False
        parts=re.split(r'\s*(,|\b(?:and|og|but|while|whereas|however|men|mens|før|etter|before|after|because|so(?!\s+(?:early|late)\b)|therefore|since|fordi|så(?!\s+(?:tidlig|tidleg|sent|seint)\b)|derfor|siden)\b)\s*',sentence,flags=re.I)
        for index in range(0,len(parts),2):
            part=parts[index];boundary=parts[index-1].casefold() if index else ''
            shared=bool(re.match(r'^\s*(?:'+VERB+r'|(?:at|until|to|til|kl(?:okka)?\.?)?\s*'+re.escape(nonce)+r')',part,re.I))
            carry=(frame and boundary==',') or (inherited and boundary in (',','and','og','before','after','før','etter') and shared)
            checks=[];previous=None
            for match in marker.finditer(part):
                number=int(match[1]);row=occurrences[number]
                qualified=number in headers or _qualified_clock(part,match,carry)
                if (previous and checks[-1] and re.fullmatch(r'\s*(?:to|until|til|[-–—])\s*',
                        part[previous.end():match.start()],re.I)):qualified=True
                checks.append(qualified)
                previous=match
                if row['clock'] in required:
                    if not qualified:unqualified.append(row['clock'])
            inherited=bool(checks) and all(checks)
            # A degree phrase may postpone its clock until a comma: "usually
            # finishes so early, at12:50". Carry only that bounded predicate,
            # not arbitrary prose with no observed clock or temporal frame.
            if (not checks and re.search(r'\b(?:so\s+(?:early|late)|så\s+(?:tidlig|tidleg|sent|seint))(?:\s+som)?\s*$',part,re.I)):
                inherited=_qualified_clock(part,re.search(r'$',part),carry)
            frame=not marker.search(part) and bool(FRAME.fullmatch(part))
    return unqualified,school_rows
