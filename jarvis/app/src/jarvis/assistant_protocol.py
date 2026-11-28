"""Data and authority contracts for the Qwen-led assistant; no language routing."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import math
import secrets
import re


class ToolError(ValueError):
    def __init__(self, code, message, *, status='conflict', missing=(), retryable=False,needs_user=False):
        self.code, self.message, self.status = code, message, status
        self.missing, self.retryable = list(missing), retryable
        self.needs_user=needs_user
        super().__init__(message)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def validate(value, schema, path='arguments'):
    """Validate exactly the finite JSON-schema subset in our registered tools."""
    if 'oneOf' in schema:
        branches=schema['oneOf']
        if not isinstance(branches,list) or not 1<=len(branches)<=64:
            raise ToolError('invalid_union_schema','Unsupported union contract')
        matches=0
        for branch in branches:
            try:validate(value,branch,path)
            except ToolError:continue
            matches+=1
        if matches!=1:raise ToolError('invalid_union',path+' must match exactly one supported contract')
        # Apply any shared finite constraints as well. Our request-plan unions
        # use full disjoint object contracts and only a common description.
        common={k:v for k,v in schema.items() if k!='oneOf'}
        if 'type' in common:validate(value,common,path)
        return
    kind = schema.get('type')
    tests = {'object': isinstance(value, dict), 'array': isinstance(value, list),
             'string': isinstance(value, str), 'integer': type(value) is int,
             'boolean': type(value) is bool, 'number': type(value) in (int, float) and math.isfinite(value)}
    if kind not in tests or not tests[kind]:
        raise ToolError('invalid_type', path + ' must be ' + str(kind))
    if 'enum' in schema and value not in schema['enum']:
        raise ToolError('invalid_value', path + ' must be one of '+json.dumps(schema['enum'],ensure_ascii=False))
    if kind == 'object':
        props = schema.get('properties', {})
        if schema.get('additionalProperties') is False and set(value) - set(props):
            raise ToolError('unknown_argument', 'Unknown fields: ' + ', '.join(sorted(set(value)-set(props))))
        missing = set(schema.get('required', [])) - set(value)
        if missing:
            raise ToolError('missing_argument', 'Required tool fields are missing', missing=sorted(missing))
        for name, item in value.items():
            if name in props:
                validate(item, props[name], path+'.'+name)
        if len(json.dumps(value, ensure_ascii=False)) > 16000:
            raise ToolError('argument_too_large', 'Tool arguments exceed their bound')
    elif kind == 'array':
        if not schema.get('minItems', 0) <= len(value) <= schema.get('maxItems', 100):
            raise ToolError('invalid_length', path + ' has too many or too few entries')
        for item in value:
            validate(item, schema.get('items', {'type': 'object'}), path+'[]')
    elif kind == 'string':
        if not schema.get('minLength', 0) <= len(value) <= schema.get('maxLength', 4000):
            raise ToolError('invalid_length', path + ' exceeds its text bound')
        if schema.get('format') == 'date-time':
            try:
                stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
                if stamp.tzinfo is None:
                    raise ValueError()
            except ValueError:
                raise ToolError('invalid_time', path + ' needs a valid explicit UTC offset')
    elif kind in ('integer', 'number'):
        if not schema.get('minimum', -1e20) <= value <= schema.get('maximum', 1e20):
            raise ToolError('invalid_number', path + ' is outside the supported range')


def result(data=None, *, status='ok', sources=(), coverage=None, error=None, receipt=None):
    return {'status': status, 'data': data, 'sources': list(sources),
            'coverage': coverage or {}, 'error': error, 'receipt': receipt}


def redact_data(value):
    """Credentials are operational assets, not shared household information."""
    if isinstance(value,dict):
        return {k:('[credential redacted]' if re.search(r'(?i)(?:^|_)(?:password|api_key|access_token|refresh_token|private_key|authorization|token)$',str(k)) else redact_data(v)) for k,v in value.items()}
    if isinstance(value,list):
        return [redact_data(v) for v in value]
    if isinstance(value,tuple):
        return [redact_data(v) for v in value]
    if isinstance(value,str):
        value=re.sub(r'-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----','[private key redacted]',value,flags=re.S)
        value=re.sub(r'\b(?:sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{15,})\b','[credential redacted]',value)
        value=re.sub(r'\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b','[credential redacted]',value)
        value=re.sub(r'(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{12,}','Bearer [credential redacted]',value)
        value=re.sub(r'(https?://)[^/\s:@]+:[^/\s@]+@',r'\1[credentials redacted]@',value)
        return value
    return value


@dataclass
class Session:
    binding: tuple
    accessed: float
    messages: list = field(default_factory=list)
    tasks: list = field(default_factory=list)
    handles: dict = field(default_factory=dict)
    pending: dict = field(default_factory=dict)
    receipts: dict = field(default_factory=dict)
    introduced: str | None = None
    last_answer: dict | None = None
    generation: int = 0
    last_trace: list = field(default_factory=list)
    turn: dict = field(default_factory=dict)
    restored: bool = False
    effects: dict = field(default_factory=dict)
    calendar_observations: list = field(default_factory=list)
    utterances: list = field(default_factory=list)
    context_revision: int = 0
    awaiting: dict = field(default_factory=dict)
    evidence_reads: dict = field(default_factory=dict)
    last_plan: dict = field(default_factory=dict)
    source_selections: list = field(default_factory=list)

    def handle(self, kind, value):
        def stable(v):
            if isinstance(v,dict):return {k:stable(x) for k,x in v.items() if k!='observed_at'}
            if isinstance(v,list):return [stable(x) for x in v]
            return v
        identity=({k:value[k] for k in ('entity','key','revision')} if kind=='event' else
                  {k:value[k] for k in ('start','end')} if kind=='date_range' else stable(value))
        fingerprint = digest([kind, identity])
        for key, row in self.handles.items():
            if row['kind'] == kind and row['fingerprint'] == fingerprint:
                row['value']=value
                return key
        if len(self.handles) >= 500:
            raise ToolError('handle_capacity', 'This conversation needs a fresh source lookup window')
        key = kind + '_' + secrets.token_hex(6)
        self.handles[key] = {'kind': kind, 'value': value, 'fingerprint': fingerprint}
        return key

    def get(self, handle, kind):
        row = self.handles.get(handle)
        if row and row['kind']!=kind:
            raise ToolError('wrong_reference_type','That is a '+row['kind']+' reference; this field requires '+kind+' references from the returned source data')
        if not row:
            raise ToolError('unknown_handle', 'That reference is not available in this conversation; discover/read it again')
        return row['value']

    def compact_handles(self):
        if len(self.handles)<=350:return
        keep=set()
        def visit(value):
            if isinstance(value,str) and value in self.handles:
                if value in keep:return
                keep.add(value);visit(self.handles[value]['value']);visit(self.evidence_reads.get(value,{}))
            elif isinstance(value,dict):
                for key,item in value.items():visit(key);visit(item)
            elif isinstance(value,(list,tuple)):
                for item in value:visit(item)
        for root in (self.tasks,self.pending,self.last_answer,self.utterances[-16:],self.awaiting,self.last_plan,self.source_selections):visit(root)
        # Active task/evidence/proposal chains remain intact. Older orphaned
        # references are disposable; their source data stays in its real store.
        for handle in reversed(self.handles):
            if len(keep)>=300:break
            keep.add(handle)
        self.handles={h:r for h,r in self.handles.items() if h in keep}
        self.receipts={h:r for h,r in self.receipts.items() if h in self.handles}
        self.evidence_reads={h:r for h,r in self.evidence_reads.items() if h in self.handles}

    def evidence(self, value):
        handle = self.handle('evidence', value)
        current=self.turn.setdefault('evidence_handles',[])
        if handle not in current:current.append(handle)
        return {**value, 'evidence_handle': handle}
