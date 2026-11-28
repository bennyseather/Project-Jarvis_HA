"""Request lifetime and source composition for the isolated primary profile.

Ordinary method calls use this module; no runtime methods or global transports
are replaced. A cancelled thread retains its semaphore until it actually ends.
"""
import asyncio
from contextvars import ContextVar
from threading import Event
import time

from jarvis.assistant_protocol import ToolError

ACTIVE_NATIVE_SESSION=ContextVar('jarvis_current_native_session',default=None)
ACTIVE_NATIVE_REQUEST_GUARD=ContextVar('jarvis_native_request_guard',default=None)


def enabled(coordinator):
    return getattr(getattr(coordinator.provider,'policy',None),'assistant_profile',None)=='qwen9b_primary_v10'


async def run_turn(coordinator,original,text,key,source,state):
    if not enabled(coordinator):
        return await original(text,key,source,state)
    deadline=time.monotonic()+55.
    from jarvis.assistant_source_bridge import ACTIVE_TURN_DEADLINE
    session_token=ACTIVE_NATIVE_SESSION.set((coordinator,state,str(key),source))
    deadline_token=ACTIVE_TURN_DEADLINE.set(deadline)
    try:
        return await asyncio.wait_for(original(text,key,source,state),
            timeout=max(0.,deadline-time.monotonic()))
    finally:
        ACTIVE_TURN_DEADLINE.reset(deadline_token)
        ACTIVE_NATIVE_SESSION.reset(session_token)


async def run_inference(coordinator,original,method,**kwargs):
    if not enabled(coordinator):
        return await original(method,**kwargs)
    requests_closed=Event()
    epoch=coordinator.knowledge_generation
    active=ACTIVE_NATIVE_SESSION.get()
    native=active if active is not None and active[0] is coordinator else None
    if native is not None:
        _,state,key,source=native
        stamp=(state.generation,state.context_revision,coordinator.knowledge_generation,state.binding)
    def require_current():
        if requests_closed.is_set():
            raise ToolError('assistant_review_failed','The native inference has ended; no further requests are allowed.',status='unavailable')
        changed=epoch!=coordinator.knowledge_generation
        if native is not None:
            changed=changed or stamp!=(state.generation,state.context_revision,coordinator.knowledge_generation,state.binding)
            changed=changed or coordinator.binding(key,source)!=stamp[3]
        if changed:
            raise ToolError('assistant_review_failed','Conversation, knowledge or access changed during native inference.',status='unavailable')
    def guarded_method(**arguments):
        # The original inference runner admits this only AFTER its slot wait.
        require_current()
        token=ACTIVE_NATIVE_REQUEST_GUARD.set(require_current)
        try:
            result=method(**arguments)
            require_current()
            return result
        finally:
            ACTIVE_NATIVE_REQUEST_GUARD.reset(token)
    try:
        require_current()
        try:
            result=await original(guarded_method,**kwargs)
        except Exception:
            require_current()
            raise
        require_current()
        return result
    finally:
        # Cancellation does not stop to_thread. Its copied context holds this
        # shared Event, so a later HTTP leg is refused without an early release.
        requests_closed.set()


async def review_answer(coordinator,original,arguments,state):
    if not enabled(coordinator):
        return await original(arguments,state)
    key=state.turn.get('key');source=state.turn.get('source')
    if (not isinstance(key,str) or 'source' not in state.turn
            or source is not None and not isinstance(source,str)):
        raise ToolError('assistant_review_failed','A real current native turn scope is required.',status='unavailable')
    stamp=(state.generation,state.context_revision,coordinator.knowledge_generation,state.binding)
    def require_current():
        if (stamp!=(state.generation,state.context_revision,coordinator.knowledge_generation,state.binding)
                or coordinator.binding(key,source)!=stamp[3]):
            raise ToolError('assistant_review_failed','Conversation or access changed during native review.',status='unavailable')
    require_current()
    from jarvis.assistant_source_bridge import compose_review
    try:
        result=await compose_review(coordinator,original,arguments,state)
    except Exception:
        require_current()
        raise
    require_current()
    return result


def post(provider,original,path,payload,**kwargs):
    """Check each HTTP leg, including helpers inside one blocking method."""
    guard=ACTIVE_NATIVE_REQUEST_GUARD.get()
    if guard is not None:guard()
    from jarvis.assistant_source_composition import clamp_active_source_request
    try:
        result=clamp_active_source_request(provider,original,path,payload,**kwargs)
    except Exception:
        if guard is not None:guard()
        raise
    if guard is not None:guard()
    return result
