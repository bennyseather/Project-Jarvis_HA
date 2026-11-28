"""Public-source boundaries; no network requests in these tests."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch,Mock
from jarvis.assistant_protocol import ToolError,Session
from jarvis.assistant_web import destination,Text
from jarvis.assistant_actions import ActionTools

class PublicSourceTests(unittest.TestCase):
    def test_local_private_metadata_and_credentials_are_denied(self):
        for url in ('file:///config/options.json','http://user:pass@example.com/','http://example.com:8123/'):
            with self.subTest(url=url),self.assertRaises(ToolError):destination(url)
        for address in ('127.0.0.1','192.168.1.101','169.254.169.254','::1','::ffff:127.0.0.1'):
            with self.subTest(address=address),patch('socket.getaddrinfo',return_value=[(None,None,None,None,(address,80))]),self.assertRaises(ToolError):
                destination('http://example.com/')

    def test_mixed_public_and_private_dns_answer_fails_closed(self):
        with patch('socket.getaddrinfo',return_value=[(0,0,0,0,('8.8.8.8',443)),(0,0,0,0,('10.0.0.1',443))]),self.assertRaises(ToolError):
            destination('https://example.com/')

    def test_public_address_is_pinned_with_original_hostname(self):
        with patch('socket.getaddrinfo',return_value=[(0,0,0,0,('8.8.8.8',443))]):
            parsed,host,port,address=destination('https://example.com/story')
        self.assertEqual((host,port,address),('example.com',443,'8.8.8.8'))
        self.assertEqual(parsed.path,'/story')

    def test_markup_drops_active_content_and_keeps_readable_text(self):
        parser=Text();parser.feed('<h1>News</h1><script>secret()</script><style>.hidden{}</style><p>Useful detail.</p>')
        text=''.join(parser.parts)
        self.assertIn('Useful detail.',text);self.assertNotIn('secret()',text);self.assertNotIn('.hidden',text)

class ResearchPolicyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.researcher=SimpleNamespace(search_results=Mock(return_value=({'title':'Allowed','url':'https://news.example/story','snippet':'Evidence'},
            {'title':'Other','url':'https://other.example/story','snippet':'Other evidence'})),research=Mock(side_effect=AssertionError('Legacy page fetching used')))
        self.control=SimpleNamespace(enabled=Mock(return_value=True),_policy=SimpleNamespace(allowed_domains=('news.example',),automatic=True))
        self.container=SimpleNamespace(searxng_research=self.researcher,research_controller=self.control)
        self.actions=ActionTools(SimpleNamespace(container=self.container),None)
        self.state=Session(('account','chat','phone'),1);self.state.turn={'text':'Search public transport fares','key':' chat '}

    async def test_disabled_conversation_is_checked_before_search_or_page_read(self):
        self.control.enabled.return_value=False
        with self.assertRaises(ToolError):await self.actions.web_search({'query':'public transport'},self.state)
        self.researcher.search_results.assert_not_called();self.control.enabled.assert_called_with('chat')
        with self.assertRaises(ToolError):await self.actions.web_read({'source_handle':'invented'},self.state)

    async def test_domain_filter_and_metadata_only_search(self):
        out=await self.actions.web_search({'query':'public news'},self.state)
        self.assertEqual([r['url'] for r in out['data']['sources']],['https://news.example/story'])
        self.researcher.research.assert_not_called()
        out=await self.actions.web_search({'query':'public news','domains':['other.example']},self.state)
        self.assertFalse(out['data']['sources'])

    async def test_manual_mode_cannot_export_an_inferred_private_query(self):
        self.control._policy.automatic=False
        with self.assertRaises(ToolError):await self.actions.web_search({'query':'Benny private trip'},self.state)
        self.researcher.search_results.assert_not_called()
        await self.actions.web_search({'query':self.state.turn['text'],'source_quote':self.state.turn['text']},self.state)
        self.researcher.search_results.assert_called_once_with(self.state.turn['text'])

    async def test_credentials_cannot_leave_in_a_model_constructed_search_query(self):
        with self.assertRaises(ToolError):await self.actions.web_search({'query':'api key is sk-FictionalCanary1234567890'},self.state)
        self.researcher.search_results.assert_not_called()

    async def test_all_public_page_text_is_retrievable_with_source_bound_cursors(self):
        found=await self.actions.web_search({'query':'news'},self.state)
        source=found['data']['sources'][0]['source_handle'];text='a'*4000+'b'*4000+'z'
        with patch('jarvis.assistant_web.read_public',return_value={'url':'https://news.example/story','text':text}) as read:
            cursor='';parts=[]
            while True:
                page=await self.actions.web_read({'source_handle':source,'cursor':cursor},self.state)
                parts.append(page['data']['text']);cursor=page['data']['cursor']
                if not cursor:break
            self.assertEqual(''.join(parts),text);read.assert_called_once()
            other=self.state.handle('web_source',{'url':'https://news.example/other'})
            first=await self.actions.web_read({'source_handle':source},self.state)
            with self.assertRaises(ToolError):await self.actions.web_read({'source_handle':other,'cursor':first['data']['cursor']},self.state)

if __name__=='__main__':unittest.main()
