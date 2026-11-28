"""Literal calendar components and finite outgoing date assertions."""
from datetime import date, timedelta
import re

from jarvis.assistant_protocol import ToolError


class CalendarWeekdayMismatch(ToolError):
    """The written weekday and calendar date cannot describe the same day."""

    def __init__(self, message):
        super().__init__('answer_date_mismatch', message)


MONTH_NAMES=(('january','januar','jan'),('february','februar','feb'),('march','mars','mar'),
    ('april','apr'),('may','mai'),('june','juni','jun'),('july','juli','jul'),('august','aug'),
    ('september','sep','sept'),('october','oktober','oct','okt'),('november','nov'),('december','desember','dec','des'))
WEEKDAY_NAMES=(('monday','mandag','måndag'),('tuesday','tirsdag','tysdag'),
    ('wednesday','onsdag'),('thursday','torsdag'),('friday','fredag'),('saturday','lørdag','laurdag'),('sunday','søndag','sundag'))
MONTHS={word:n for n,names in enumerate(MONTH_NAMES,1) for word in names}
WEEKDAYS={word:n for n,names in enumerate(WEEKDAY_NAMES) for word in names}
WEEKDAY_PERIODS={'upcoming_including_today':'upcoming_weekday','next':'next_weekday','this_week':'weekday_this_week'}


def weekday_occurrence_start(day, weekday, period):
    """Calculate a selected weekday in local time for a supported period."""
    delta = weekday - day.weekday()
    if period == 'weekday_this_week':
        return day + timedelta(days=delta)
    delta %= 7
    if period == 'next_weekday' and delta == 0:
        delta = 7
    return day + timedelta(days=delta)


def weekday_occurrence_dates(day, weekday):
    """Describe the supported dates without choosing the intended occurrence."""
    number = WEEKDAYS[weekday.casefold()]
    return {occurrence: weekday_occurrence_start(day, number, period).isoformat()
        for occurrence, period in WEEKDAY_PERIODS.items()}


def weekday_name(day, language):
    index = {'nb-NO': 1, 'nn-NO': -1}.get(language, 0)
    return WEEKDAY_NAMES[day.weekday()][index]


_month='(?:'+'|'.join(sorted(MONTHS,key=len,reverse=True))+')'
_weekday='(?:(?:'+'|'.join(WEEKDAYS)+r')\s*,?\s*)?'
_day=r'\d{1,2}(?!\d)(?:st|nd|rd|th|\.)?'
_year=r'(?:(?:\s*,\s*|\s+)\d{4}(?!\d))?'
_date=(_weekday+r'(?:\d{4}-\d{2}-\d{2}|'+_day+r'\s+'+_month+r'\b[.]?'+_year+'|'+
    _month+r'[.]?\s+'+_day+_year+')')
_clock=re.compile(r'(?P<boundary>^\s*|(?<=[.!?])\s+)'
    r'(?P<clause>(?:Today\s+is|I\s+dag\s+er(?:\s+det)?|Dagens\s+dato\s+er)\s+'
    r'(?P<date>'+_date+r')(?:[.](?=\s|$)|$))',re.I)
_literal=re.compile(r'(?<![\w-])(?:(?P<iso>\d{4}-\d{2}-\d{2})(?![\w-])|'
    r'(?:(?P<day_first>'+_day+r')\s+(?P<month_last>'+_month+r')\b[.]?|'
    r'(?P<month_first>'+_month+r')\b[.]?\s+(?P<day_last>'+_day+r'))'
    r'(?:(?:\s*,\s*|\s+)(?P<year>\d{4})(?![\d-]))?(?!\w))',re.I)
_literal_weekday=re.compile(r'\b(?:'+'|'.join(WEEKDAYS)+r')\b',re.I)
_other_day_reference=re.compile(r'\b(?:today|tomorrow|yesterday|same day|samme dag|'
    r'idag|imorgen|igår|overmorgen|i\s+(?:dag|morgen|går)|'
    r'(?:before|after|following|før|etter)\s+(?:(?:the|this|next|neste)\s+)?(?:'
    +'|'.join(WEEKDAYS)+r'))\b',re.I)


def calendar_weekday_literals(text):
    """Supply weekday names present in the request, without choosing a date."""
    values={}
    for match in _literal_weekday.finditer(text):
        day=WEEKDAYS.get(match[0].casefold())
        if day is None:continue
        values.setdefault(day,{'text':match[0],'weekday':WEEKDAY_NAMES[day][0].capitalize()})
    return list(values.values())


def calendar_weekday_options(text):
    """Return literal weekday values when the text supplies no other day anchor."""
    days=calendar_weekday_literals(text)
    if not days or _other_day_reference.search(text) or calendar_date_literals(text):
        return ()
    return tuple(row['weekday'] for row in days)


def explicit_next_weekday(text):
    """Read one written 'next' weekday with no competing date anchor."""
    options = calendar_weekday_options(text)
    if len(options) != 1:
        return None
    named_day = _literal_weekday.search(text)
    prefix = text[:named_day.start()]
    if _literal_weekday.search(text, named_day.end()) or not re.search(r'\b(?:next|neste)\s+\Z', prefix, re.I):
        return None
    return options[0]


def calendar_date_literals(text):
    """Project written date components. The model chooses scope and missing years."""
    values=[]
    for match in _literal.finditer(text):
        try:
            if match['iso']:
                parsed=date.fromisoformat(match['iso'])
                day,month,year=parsed.day,parsed.month,parsed.year
            else:
                day=int(re.match(r'\d+',match['day_first'] or match['day_last'])[0])
                month=MONTHS[(match['month_first'] or match['month_last']).casefold()]
                year=int(match['year']) if match['year'] else None
                date(2000 if year is None else year,month,day)
        except (KeyError,ValueError):
            continue
        row={'text':match[0].rstrip('.'),'month':month,'day':day}
        if year is not None:row['year']=year
        if row not in values:values.append(row)
        if len(values)==6:break
    return values


def without_verified_clock_clauses(answer,today,read_dates):
    """Remove only complete clock statements verified against trusted today.

    A clock date cannot support another calendar claim, even elsewhere in the
    same sentence/answer. Combined or ambiguous clock/calendar clauses are not
    exempted. Relative-only claims and other date roles remain outside this
    narrow literal check.
    """
    expected={today.isoformat()}
    def verify(match):
        # An explicit year/ISO date is already a complete clock assertion;
        # the next independent sentence may start with another date. A
        # yearless candidate cannot consume only an abbreviated-month prefix
        # and leave an apparent year behind. A following full ISO date is an
        # independent date, not a year suffix.
        if (not re.search(r'(?<!\d)\d{4}(?!\d)',match['date'])
                and re.match(r'\s*(?!\d{4}-\d{2}-\d{2}\b)\d{4}',answer[match.end():])):
            raise ToolError('answer_date_mismatch','The clock date has an ambiguous year suffix. State its complete date before another sentence.')
        if read_dates(match['date'],expected)!=expected:
            raise ToolError('answer_date_mismatch','A stated current clock date must match trusted Norway time. It cannot be borrowed from an appointment or searched window.')
        return match['boundary']
    return _clock.sub(verify,answer)
