"""Real coordinator/thread/slot controls with a fake blocking HTTP leaf."""
import asyncio
import logging
import threading
import unittest
from unittest.mock import patch

from jarvis.assistant_protocol import ToolError
from jarvis.assistant_runtime import AssistantCoordinator
from jarvis.assistant_native_scope import ACTIVE_NATIVE_REQUEST_GUARD
from jarvis.calendar_context import calendar_scope
from jarvis.providers.local_first_provider import LocalFirstReasoningProvider,LocalReasoningPolicy
from test_assistant_issues import HouseholdFixture


class TestNativeScope(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fixture=HouseholdFixture();self.fixture.setUp()
        self.provider=LocalFirstReasoningProvider(LocalReasoningPolicy(
            model='qwen3.5:9b-q4_K_M',context_tokens=16384,
            fallback_to_openai=False,assistant_profile='qwen9b_primary_v10'),logging.getLogger('native-scope-fixture'))
        self.fixture.a.provider=self.provider
        self.fixture.c.local_reasoning_provider=self.provider
        self.fixture.a.policy.data['conversation_mode']='qwen_assistant'
        self.runtime=AssistantCoordinator(self.fixture.a)

    async def asyncTearDown(self):
        await self.runtime.close();self.fixture.doCleanups()

    async def two_leg_process(self,change):
        entered=threading.Event();release=threading.Event();calls=[]
        original_wait_for=asyncio.wait_for;shortened=[];key='scope-fixture-'+change
        def leaf(path,payload,**kwargs):
            self.assertIsNotNone(ACTIVE_NATIVE_REQUEST_GUARD.get())
            calls.append(path)
            if len(calls)==1:
                entered.set();self.assertTrue(release.wait(3))
            return {'done':True,'model':self.provider.policy.model,
                'message':{'role':'assistant','content':'{}'}}
        self.provider._post_unchecked=leaf
        def declaration(**kwargs):
            self.provider._post('/api/chat',{},timeout_seconds=1)
            self.provider._post('/api/chat',{},timeout_seconds=1)
            raise ToolError('assistant_review_failed','The authored two-leg fixture ends here.',status='unavailable')
        self.provider.declare_user_goals=declaration
        async def unused():raise AssertionError('No old intent router may run')
        async def invoke():
            with calendar_scope({'actor':'fixture','read':True,'write':False}):
                return await self.runtime.process(unused(),'An authored harmless greeting.',key,'phone')
        async def bounded_wait_for(awaitable,timeout):
            if change=='timeout' and 50<timeout<=55:
                shortened.append(timeout)
                return await original_wait_for(awaitable,.05)
            return await original_wait_for(awaitable,timeout)
        with patch.object(asyncio,'wait_for',new=bounded_wait_for):
            task=asyncio.create_task(invoke());workers=[]
            try:
                for _ in range(400):
                    if entered.is_set():break
                    if task.done():self.fail('Process ended before the fake HTTP barrier: '+repr(task.result()))
                    await asyncio.sleep(.005)
                self.assertTrue(entered.is_set());workers=list(self.runtime.inferences)
                with calendar_scope({'actor':'fixture','read':True,'write':False}):
                    _,state=self.runtime.state(key,'phone');generation=state.generation
                    if change=='forget':self.runtime.invalidate_memory_context()
                    elif change=='binding':self.runtime.owner.container.proactive_allowed_entities=['changed-fixture-binding']
                    elif change=='stop':
                        stopped=await self.runtime.process(unused(),'stop',key,'phone')
                        self.assertEqual(stopped['status'],'cancelled')
                    elif change=='timeout':
                        early=await original_wait_for(asyncio.shield(task),1)
                        self.assertEqual(early['status'],'unavailable')
                        self.assertEqual(state.generation,generation)
                    else:self.assertEqual(change,'unchanged')
                release.set()
                out=await original_wait_for(task,3)
                await original_wait_for(asyncio.gather(*workers,return_exceptions=True),3)
                await asyncio.sleep(.01)
                self.assertEqual(len(calls),2 if change=='unchanged' else 1)
                self.assertIsNone(state.last_answer);self.assertFalse(state.effects)
                self.assertIsNone(ACTIVE_NATIVE_REQUEST_GUARD.get())
                self.assertEqual(self.runtime.inference_slots._value,1)
                if change=='timeout':self.assertEqual(len(shortened),1)
                return out
            finally:
                release.set();await asyncio.gather(task,*workers,return_exceptions=True)

    async def test_separate_HTTP_legs_are_allowed_in_current_scope(self):
        await self.two_leg_process('unchanged')

    async def test_forget_prevents_a_second_HTTP_leg(self):
        await self.two_leg_process('forget')

    async def test_stop_prevents_a_second_HTTP_leg(self):
        await self.two_leg_process('stop')

    async def test_binding_change_prevents_a_second_HTTP_leg(self):
        await self.two_leg_process('binding')

    async def test_actual_turn_timeout_closes_worker_without_generation_change(self):
        # Only this test shortens the real55s fence; no full55s timing claim.
        await self.two_leg_process('timeout')

    async def test_standalone_reply_ignores_retained_archive_during_request_sizing(self):
        from test_assistant_outcomes import goal

        captures = []

        def declaration(**kwargs):
            return (
                {'reply_language': 'en-GB', 'requested_presentation': 'none',
                 'goals': [goal('Explain the scope of calendar changes', evidence='conversation')]},
                {'primary_calendar_query_definitions': [{'kind': 'none'}],
                 'primary_required_input_families': [[]], 'primary_governed_choices': [None],
                 'primary_reply_work_contract': {'source_requirement': 'explain_calendar_series_scope'}},
            )

        def capture(**options):
            captures.append({tool['function']['name'] for tool in options['tools']})
            raise ToolError('fixture_stop', 'The native envelope has been captured.')

        self.provider.declare_user_goals = declaration
        self.provider.tool_chat = capture
        self.provider._post_unchecked = lambda *args, **kwargs: self.fail('Unexpected model request')
        archived = {'status': 'ok', 'data': {'fixture': 'A retained fictional page.'}}
        with calendar_scope({'actor': 'fixture', 'read': True, 'write': False}):
            _, state = self.runtime.state('archive-scope-fixture', 'phone')
            page = state.handle('page', archived)
            await self.runtime.process(None, 'What can you change across this series?',
                                       'archive-scope-fixture', 'phone')
            self.assertEqual(state.get(page, 'page'), archived)

        self.assertEqual(captures, [{'reply_with_sources'}])

    async def test_queued_call_cannot_start_after_knowledge_invalidation(self):
        calls=[];held=0;task=None
        try:
            await self.runtime.inference_slots.acquire()
            held=1
            task=asyncio.create_task(self.runtime.inference(lambda:calls.append('must-not-run')))
            await asyncio.sleep(.02);self.assertFalse(task.done())
            self.runtime.invalidate_memory_context()
            self.runtime.inference_slots.release();held-=1
            with self.assertRaises(ToolError) as caught:await asyncio.wait_for(task,2)
            self.assertEqual(caught.exception.code,'assistant_review_failed');self.assertFalse(calls)
        finally:
            if task is not None:await asyncio.gather(task,return_exceptions=True)
            for _ in range(held):self.runtime.inference_slots.release()


if __name__=='__main__':unittest.main()
