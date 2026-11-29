"""Guard the single-day optimisation at its provider and permission boundaries."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from jarvis import assistant_single_day as agenda


class SingleDayTests(unittest.TestCase):
    def test_profile_is_exact(self):
        settings = dict(assistant_profile='qwen9b_primary_v10', model='qwen3.5:9b-q4_K_M',
                        context_tokens=16384, fallback_to_openai=False)
        self.assertIs(agenda.provider_class(SimpleNamespace(**settings)), agenda.AgendaProvider)
        for key, value in [('context_tokens', 4096), ('model', 'qwen3:8b'),
                           ('fallback_to_openai', True), ('assistant_profile', 'native')]:
            with self.subTest(key=key):
                self.assertIs(agenda.provider_class(SimpleNamespace(**{**settings, key:value})),
                              agenda.LocalFirstReasoningProvider)

    def test_denied_classifier_sees_only_literal_request_and_shares_timeout(self):
        provider = object.__new__(agenda.AgendaProvider)
        token = agenda.fresh_read.set('denied')
        self.addCleanup(agenda.fresh_read.reset, token)
        context = {'current_user_request':'What is two plus two?', 'supplied_source_context':['secret']}
        with patch.object(agenda, 'monotonic', side_effect=[50, 54]), \
                patch.object(agenda, 'invoke', return_value=({'needed_source':'other','language':'en-GB'},None,0)) as ask, \
                patch.object(agenda.LocalFirstReasoningProvider, 'declare_user_goals') as ordinary:
            provider.declare_user_goals(context, {}, 16, 16384)
        self.assertEqual(ask.call_args.args[1][-1]['content'],context['current_user_request'])
        self.assertNotIn('secret', str(ask.call_args))
        self.assertEqual(ordinary.call_args.args[2], 12)

    def test_writer_cannot_restart_expired_timeout(self):
        provider = object.__new__(agenda.AgendaProvider)
        with patch.object(agenda, 'monotonic', side_effect=[50, 58]), \
                patch.object(agenda, 'invoke', side_effect=ValueError()), \
                patch.object(agenda.LocalFirstReasoningProvider, 'tool_chat') as ordinary:
            with self.assertRaises(TimeoutError):
                provider.tool_chat(messages=[{}, {}], tools=[{'function':{'name':'reply_with_sources','parameters':{}}}],
                                   agenda_limitation=('read_forbidden','en-GB'), timeout_seconds=6, context_tokens=16384)
        ordinary.assert_not_called()
