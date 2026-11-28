"""Bind finite outgoing household-age assertions to dated profile facts.

This verifies answer prose; it does not interpret or route the user's request.
A calendar date, directory name or old age cannot stand in for a dated age read.
"""
from datetime import date,timedelta
import re

from jarvis.assistant_date_claims import MONTHS
from jarvis.assistant_protocol import ToolError


def _sentences(answer):
    start=0
    for boundary in re.finditer(r'[.!?;](?:\s+|$)',answer):
        if answer[boundary.start()]=='.':
            before=answer[:boundary.start()];after=answer[boundary.end():]
            last=re.search(r'(\w+)$',before)
            first=re.match(r'(\w+)',after)
            # A Norwegian day ordinal or an abbreviated month is not a new
            # sentence. Preserve its year/date beside the age assertion.
            if last and first and ((last[1].isdigit() and first[1].casefold() in MONTHS)
                    or (last[1].casefold() in MONTHS and re.fullmatch(r'\d{4}',first[1]))):
                continue
        yield answer[start:boundary.end()]
        start=boundary.end()
    if start<len(answer):yield answer[start:]


def _age_facts(packets,members):
    names={p['preferred_name'].casefold():p['id'] for p in members}
    ids={p['id'] for p in members};facts=set()
    for packet in packets:
        if not isinstance(packet,dict):continue
        rows=list(packet.get('household_profiles',[]))
        details=packet.get('approved_personal_details',{})
        if isinstance(details,dict):
            rows.extend({'id':names.get(name.casefold()),**value} for name,value in details.items()
                if isinstance(name,str) and isinstance(value,dict))
        for row in rows:
            if not isinstance(row,dict):continue
            member=row.get('id') or names.get(str(row.get('preferred_name','')).casefold())
            years=row.get('age_years');as_of=row.get('age_as_of')
            if member not in ids or type(years) is not int or not 0<=years<=150:continue
            try:checked=date.fromisoformat(as_of)
            except (ValueError,TypeError):continue
            facts.add((member,checked.isoformat(),years))
    return facts


def _nonasserted(prefix):
    """Finite conditional, unconfirmed and explicitly historical report heads."""
    if re.search(r'\b(?:if|whether|om)\s*["“‘\']?\s*$',prefix,re.I):return True
    if re.search(r'\b(?:cannot|can\x27t|do\s+not|did\s+not|kan\s+ikke|kan\s+ikkje)\s+'
            r'(?:confirm|verify|say|tell|know|bekrefte|stadfeste)\s+(?:(?:that|at)\s+)?["“‘\']?\s*$',prefix,re.I):return True
    return bool(re.search(r'\b(?:the\s+)?(?:old|earlier|previous|historical|gamle|tidligere|forrige)\s+'
        r'(?:note|answer|message|record|reply|notatet|svaret|meldingen)\s+'
        r'(?:says|said|claimed|reported|stated|sa|sier|hevdet)\s*[:"“‘\']?\s*$',prefix,re.I))


def _contexts(sentence,matches,people):
    subjects=r'(?:'+people+r'|you|du|she|he|hun|han|ho)'
    relative=r'(?:(?:today|tomorrow|yesterday|i\s+(?:morgen|dag|går|overmorgen))\s*,?\s+)?'
    finite=r'(?:is|are|was|were|will|er|var|blir|vil|has|have|had|har|hadde)\b'
    # A coordinated independent age clause owns its temporal qualifiers;
    # unrelated calendar prose in the same sentence cannot lend its date.
    independent=re.compile(r'\b(?:and|but|og|men)\s+(?=(?:'+relative+subjects+r'\s+'+finite+
        r'|(?:has|have|had|har|hadde)\b|i\s+(?:morgen|dag|går|overmorgen)\s+(?:er|blir|var)\s+'+subjects+r'\b))',re.I)
    clauses=[];begin=0
    for separator in independent.finditer(sentence):
        clauses.append((begin,separator.start()));begin=separator.end()
    clauses.append((begin,len(sentence)))
    cuts=[(0,0)]
    for first,second in zip(matches,matches[1:]):
        between=sentence[first.end():second.start()]
        separator=re.search(r'\b(?:and|but|og|men)\b',between,re.I)
        if not separator:
            commas=list(re.finditer(r'[,;]',between));separator=commas[-1] if commas else None
        cuts.append((first.end()+separator.start(),first.end()+separator.end())
            if separator else (second.start(),second.start()))
    cuts.append((len(sentence),len(sentence)))
    for number,match in enumerate(matches):
        start=cuts[number][1];end=cuts[number+1][0]
        clause_start,clause_end=next((a,b) for a,b in clauses if a<=match.start()<b)
        start=max(start,clause_start);end=min(end,clause_end)
        yield match,sentence[start:end],sentence[start:match.start()]


def validate_household_ages(answer,packets,members,*,today,read_dates,
        focus_members=(),speaker_id=None,household_context=False):
    """Check named/copular ages and age-bearing pronouns in a bound context.

    The supported forms include English and Norwegian numeric 'years old/år'
    assertions and 'turns/fyller'. They exclude questions and negations. Other
    age paraphrases remain outside this finite literal check.
    """
    known={p['preferred_name'].casefold():p['id'] for p in members}
    if not known:return
    facts=_age_facts(packets,members)
    people='|'.join(re.escape(name) for name in sorted(known,key=len,reverse=True))
    subject=r'(?P<subject>'+people+r'|you|du|she|he|hun|han|ho)'
    copula=r'(?:is|are|was|were|will\s+(?:still\s+)?be|er|var|blir|vil\s+(?:fortsatt\s+)?(?:være|vere))'
    modifiers=r'(?:(?:still|now|currently|already|fortsatt|nå|no|framleis|allerede)\s+)*'
    age=r'(?P<age>\d{1,3})(?!\d)'
    old=r'(?:years?\s+old|år(?:\s+(?:gammel|gammal))?)\b'
    claims=re.compile(r'(?<!\w)'+subject+r'\s+(?:'+copula+r'\s+'+modifiers+age+r'\s+'+old+r')',re.I)
    birthday_tail=r'(?=\s*(?:[.,!?;:]|$|\b(?:years?|år|today|tomorrow|yesterday|on|next|i|den|and|og)\b))'
    birthdays=re.compile(r'(?<!\w)'+subject+r'\s+(?:turns|will\s+turn|fyller|vil\s+fylle)\s+'
        +age+r'(?:\s+'+old+r')?\b'+birthday_tail,re.I)
    inverted=re.compile(r'(?<!\w)(?:i\s+(?:morgen|dag|går|overmorgen))\s+(?:er|blir|var)\s+'
        +subject+r'\s+'+modifiers+age+r'\s+'+old,re.I)
    relative=(('day after tomorrow','i overmorgen',2),('tomorrow','i morgen',1),
        ('yesterday','i går',-1),('today','i dag',0))
    named=re.compile(r'(?<!\w)(?:'+people+r')(?!\w)',re.I)
    for sentence in _sentences(answer):
        if sentence.rstrip().endswith('?'):continue
        matches=sorted([*claims.finditer(sentence),*birthdays.finditer(sentence),*inverted.finditer(sentence)],key=lambda m:m.start())
        for match,context,prefix in _contexts(sentence,matches,people):
            if _nonasserted(prefix):continue
            name=match['subject'].casefold()
            if name in known:member=known[name]
            elif name in {'you','du'}:member=speaker_id
            else:
                selected=set(focus_members)
                if not selected:
                    selected={p for p,_,_ in facts}
                    mentioned={known[m[0].casefold()] for m in named.finditer(answer)}
                    if mentioned-selected:selected=set()
                member=next(iter(selected)) if len(selected)==1 else None
            if not member:
                if household_context or facts or focus_members:
                    raise ToolError('answer_age_not_grounded','This household age has no bound person or dated age evidence. Read the relevant household profile and state an unambiguous dated age; a calendar-only pronoun cannot supply it.')
                continue
            # An explicitly mentioned birth date is not the as-of date of
            # the age in the same sentence.
            context=re.split(r'\b(?:born|født|fødd)\b',context,flags=re.I)[0]
            member_dates={d for p,d,_ in facts if p==member}
            dates=read_dates(context,{today.isoformat(),*member_dates})
            offsets=set();relative_text=context.casefold()
            for english,norwegian,offset in relative:
                pattern=r'(?<!\w)(?:'+re.escape(english)+'|'+re.escape(norwegian)+r')(?!\w)'
                if re.search(pattern,relative_text):
                    offsets.add(offset);relative_text=re.sub(pattern,' ',relative_text)
            relative_dates={(today+timedelta(days=offset)).isoformat() for offset in offsets}
            if len(dates)>1 or len(relative_dates)>1 or (dates and relative_dates and dates!=relative_dates):
                raise ToolError('answer_age_not_grounded','Give each age its own unambiguous as-of date and dated household profile evidence. Calendar dates do not establish ages.')
            selected_dates=dates or relative_dates or member_dates
            if len(selected_dates)!=1:
                raise ToolError('answer_age_not_grounded','This age has no single dated profile scope. Select the relevant person/as_of_date, or state which of the selected dates each age describes. Never choose a date from its numeric age.')
            as_of=next(iter(selected_dates))
            wording=match[0].casefold()
            if not (dates or relative_dates) and (
                    re.search(r'\bwill\s+(?:still\s+)?be\b|\bvil\s+(?:fortsatt\s+)?(?:være|vere)\b',wording)
                    and as_of<=today.isoformat() or
                    re.search(r'\b(?:was|were|var)\b',wording) and as_of>=today.isoformat()):
                raise ToolError('answer_age_not_grounded','The selected age date does not support the past/future tense of this claim. Read the relevant dated profile rather than borrowing today’s age.')
            if (member,as_of,int(match['age'])) not in facts:
                raise ToolError('answer_age_not_grounded','This household age is not supported for '+as_of+
                    '. Read household_read with topics personal, the relevant member_ids and as_of_date '+as_of+
                    ', then use that dated age. A calendar or an age from another day cannot support it.')
