"""Source-bound measurement checks; no request classification or task selection.

The primary assistant supplies the answer and selected source references. These
checks reject novel quantities/times; they do not prove a prose claim's full
meaning or infer which information the user requested.
"""
from datetime import datetime
import re

from jarvis.assistant_protocol import ToolError


class UnsupportedMeasurements(ToolError):
    """The selected evidence does not support a claimed clock or duration."""

WORDS={'en':1,'ei':1,'ein':1,'eit':1,'ett':1,'to':2,'tre':3,'fire':4,'fem':5,
    'seks':6,'sju':7,'syv':7,'åtte':8,'ni':9,'ti':10,'elleve':11,'tolv':12,
    'tretten':13,'fjorten':14,'femten':15,'seksten':16,'sytten':17,'atten':18,
    'nitten':19,'tjue':20,'tretti':30,'førti':40,'femti':50,'seksti':60}
NORWEGIAN=re.compile(r'(?<![\w.])(?P<n>\d+(?:[.,]\d+)?|'+ '|'.join(WORDS)+
    r')[ -]*(?P<unit>minutters|minutter|minuttars|minuttar|minutts|minutt|min|timer|timar|time)\b',re.I)
CLOCK=re.compile(r'(?<!\d)(?P<h>\d{1,2}):(?P<m>\d{2})(?!\d)\s*(?P<suffix>a\.?m\.?|p\.?m\.?)?',re.I)
METADATA={'observed_at','recorded_on','created_at','updated_at','requested_at','expires','expires_at','valid_for','query_scope','school_context_scope','school_query_days'}


def durations(text):
    from jarvis.companion_routing import reported_duration,reported_duration_quotes
    normal=text.replace('-',' ')
    found={float(reported_duration(q)) for q in reported_duration_quotes(normal)}
    for match in NORWEGIAN.finditer(normal):
        number=match['n'].casefold()
        value=WORDS[number] if number in WORDS else float(number.replace(',','.'))
        found.add(value*(60 if match['unit'].casefold().startswith('tim') else 1))
    return found


def clock_occurrences(text):
    # Norwegian clock notation may use a dot after an explicit clock prefix;
    # a decimal price/quantity without that prefix is not a time.
    text=re.sub(r'\b(?:kl(?:okka)?\.?)\s*(\d{1,2})[.](\d{2})(?!\d)',
        lambda match:'kl '+match[1]+':'+match[2],text,flags=re.I)
    # An ISO timezone offset is metadata, not a second stated clock time.
    text=re.sub(r'(?<=\d)[+-]\d{2}:\d{2}\b','',text)
    result=[];matches=list(CLOCK.finditer(text))
    for index,match in enumerate(matches):
        hour,minute=int(match['h']),int(match['m'])
        suffix=(match['suffix'] or '').lower().replace('.','')
        if minute>59 or hour>23 or suffix and not 1<=hour<=12:continue
        if suffix:hour=hour%12+(12 if suffix=='pm' else 0)
        elif 1<=hour<=12 and index+1<len(matches):
            following=matches[index+1]
            meridiem=(following['suffix'] or '').lower().replace('.','')
            # A shared suffix in a conventional short clock range applies to
            # its start too (5:30–7:30 pm). Crossing noon/midnight is supported;
            # independently stated times never inherit a suffix.
            if meridiem and re.fullmatch(r'\s*(?:to|until|till|til|[-–—])\s*',text[match.end():following.start()],re.I):
                hour=hour%12+(12 if meridiem=='pm' else 0)
                end_hour=int(following['h'])%12+(12 if meridiem=='pm' else 0)
                if hour*60+minute>end_hour*60+int(following['m']):hour=(hour-12)%24
        ending=match.end() if match['suffix'] else match.end('m')
        result.append({'start':match.start(),'end':ending,'clock':f'{hour:02d}:{minute:02d}'})
    return text,result


def clocks(text):
    return {row['clock'] for row in clock_occurrences(text)[1]}


def validate_measurements(answer,events,evidence,user_statements):
    allowed_minutes=set();allowed_clocks=set()
    def visit(value,key=''):
        if key in METADATA:return
        if isinstance(value,dict):
            for name,item in value.items():visit(item,name)
        elif isinstance(value,list):
            for item in value:visit(item,key)
        elif type(value) in (int,float) and key.endswith('minutes'):
            allowed_minutes.add(abs(float(value)))
        elif isinstance(value,str):
            allowed_minutes.update(durations(value))
            try:
                # datetime.fromisoformat accepts a date alone and fills in
                # midnight. A calendar day or birthday supplies no such clock.
                if not re.match(r'^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}',value):raise ValueError('No explicit time')
                instant=datetime.fromisoformat(value)
                allowed_clocks.add(instant.strftime('%H:%M'))
            except ValueError:allowed_clocks.update(clocks(value))
    visit(evidence);visit(events)
    for text in user_statements:allowed_minutes.update(durations(text))
    ordered=sorted(events,key=lambda row:datetime.fromisoformat(row['start']).timestamp())
    for row in ordered:
        allowed_minutes.add(abs((datetime.fromisoformat(row['end']).timestamp()-datetime.fromisoformat(row['start']).timestamp())/60))
    for first,second in zip(ordered,ordered[1:]):
        allowed_minutes.add(abs((datetime.fromisoformat(second['start']).timestamp()-datetime.fromisoformat(first['end']).timestamp())/60))
    unknown_minutes=durations(answer)-allowed_minutes
    unknown_clocks=clocks(answer)-allowed_clocks
    if unknown_minutes or unknown_clocks:
        raise UnsupportedMeasurements('answer_not_grounded',
            'The selected sources do not support these duration claims '+str(sorted(unknown_minutes))+
            ' or clock times '+str(sorted(unknown_clocks))+
            '. Read and cite the actual supporting source: appointment clocks use dated calendar evidence (calendar_lookup); usual timetable clocks use qualified household_read facts; journey/meal totals use actual typed calculation results. Choose the source appropriate to this answer. Do not reuse unsupported numbers or do mental itinerary arithmetic. A reported journey leg can update its existing meal plan through update_meal_plan.')

def meal_margin_amounts(answer, *, shortfall=False):
    """Parse asserted residual-time amounts; no goal, source or wording choice."""
    quantity=(r'(?<![\w.,+-])(?P<amount>\d+(?:[.,]\d+)?|[^\W\d_]+(?:[ -][^\W\d_]+)?)'
              r'[ -]?(?P<unit>minutes?|mins?|minutter|minuttar|minutt|min|hours?|timer|timar|time)\b')
    qualifier=r'(?:(?:about|around|roughly|approximately|only|just|ca\.?|cirka|omtrent|om\s+lag|bare|berre)\s+){0,3}'
    if shortfall:
        before=r'(?:shortfall of|overrun of|over by|short by|mangler|manglar)'
        after=r'(?:short|shortfall|over|overrun|for lite|for mye|for mykje|i manko)'
    else:
        before=(r'(?:leave|leaves|leaving|would leave)(?:\s+(?:you|her|him|them)(?:\s+with)?)?|'
                r'(?:margin|buffer|cushion|time left|time remaining|remaining time)\s+(?:of|is|på|er)')
        after=(r'(?:left|remains?|remaining|to spare|spare|margin|buffer|cushion|for parking|before parking|'
               r'igjen|att|til overs|til parkering)')
    patterns=(rf'\b(?:{before})\s+{qualifier}{quantity}',
              rf'{quantity}\s*(?:[’\']\s*)?(?:of\s+)?{after}\b')
    amounts=set()
    for clause in re.split(r'[!?;]|\.(?!\d)',answer):
        if re.search(r'\bif\s+there\s+(?:were|had been)\b',clause,re.I):continue
        for pattern in patterns:
            for match in re.finditer(pattern,clause,re.I):
                amount=match['amount'].casefold()
                prefix=clause[max(0,match.start()-65):match.start()]
                if (re.search(r"\b(?:not|no|never|without|isn[’']t|wasn[’']t|doesn[’']t|don[’']t|wouldn[’']t|cannot|can[’']t|ikke|ikkje)\s+(?:(?:a|an|any|the|estimated|approximate)\s+){0,3}$",prefix,re.I)
                        or amount.split()[0] in ('not','no','never','without','ikke','ikkje')):continue
                # An explicitly reserved arrival allowance is not residual time.
                if (re.search(r'\bbuffer\b',match[0],re.I)
                        and re.search(r'\b(?:arrival|reserved|added)\s*$',prefix,re.I)):continue
                if amount[0].isdigit():
                    value=float(amount.replace(',','.'))
                    if match['unit'].casefold().startswith(('hour','tim')):value*=60
                    amounts.add(value)
                else:
                    amounts.update(durations(match[0]))
                    if amount in ('zero','null'):amounts.add(0)
        if not shortfall and re.search(r'\b(?:no (?:time|minutes) (?:left|to spare)|'
                r'nothing left|ingen (?:tid|minutter|minutt) (?:igjen|att|til overs))\b',clause,re.I):
            if not re.search(r'\b(?:not|ikke|ikkje)\s+(?:no|nothing|ingen)\b',clause,re.I):amounts.add(0)
    return amounts

