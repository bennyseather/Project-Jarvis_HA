"""Bounded public page retrieval. Pin validated DNS addresses per connection."""
from __future__ import annotations

import http.client
from html.parser import HTMLParser
import ipaddress
import socket
import ssl
import time
from urllib.parse import urlsplit,urljoin

from jarvis.assistant_protocol import ToolError


def destination(url):
    try:
        parsed=urlsplit(url)
        port=parsed.port or (443 if parsed.scheme=='https' else 80)
        if parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username or parsed.password or port not in (80,443):
            raise ValueError()
        host=parsed.hostname.encode('idna').decode('ascii')
        addresses={r[4][0] for r in socket.getaddrinfo(host,port,type=socket.SOCK_STREAM)}
        if not addresses or any(not ipaddress.ip_address(ip).is_global for ip in addresses):raise ValueError()
        return parsed,host,port,sorted(addresses)[0]
    except (ValueError,UnicodeError,OSError):
        raise ToolError('public_url_required','This source must resolve only to public HTTP(S) addresses',status='forbidden')


class Text(HTMLParser):
    def __init__(self):super().__init__();self.parts=[];self.hidden=0
    def handle_starttag(self,tag,attrs):
        if tag in ('script','style','noscript'):self.hidden+=1
        if tag in ('p','br','div','li','h1','h2','h3'):self.parts.append('\n')
    def handle_endtag(self,tag):
        if tag in ('script','style','noscript'):self.hidden=max(0,self.hidden-1)
    def handle_data(self,data):
        if not self.hidden:self.parts.append(data)


def read_public(url,*,allowed_domains=()):
    deadline=time.monotonic()+12
    for hop in range(4):
        parsed,host,port,address=destination(url)
        if allowed_domains and not any(host.casefold()==d.casefold().strip('.') or host.casefold().endswith('.'+d.casefold().strip('.')) for d in allowed_domains):
            raise ToolError('public_domain_forbidden','This source or redirect is outside the configured research domains',status='forbidden')
        remaining=deadline-time.monotonic()
        if remaining<=0:raise TimeoutError('Public source deadline')
        conn=http.client.HTTPConnection(host,port,timeout=min(5,remaining))
        try:
            # Do not let HTTPConnection resolve again after validation. TLS
            # retains hostname validation/SNI while connecting to the pinned IP.
            sock=socket.create_connection((address,port),timeout=min(5,remaining))
            conn.sock=sock
            if parsed.scheme=='https':sock=ssl.create_default_context().wrap_socket(sock,server_hostname=host)
            conn.sock=sock
            target=parsed.path or '/'
            if parsed.query:target+='?'+parsed.query
            conn.request('GET',target,headers={'Host':host,'User-Agent':'Jarvis/0.45 public source reader',
                'Accept':'text/html,text/plain','Accept-Encoding':'identity','Connection':'close'})
            response=conn.getresponse()
            if response.status in (301,302,303,307,308):
                location=response.getheader('Location')
                if not location or hop==3:raise ToolError('redirect_limit','The public source redirected too many times',status='unavailable')
                url=urljoin(url,location);continue
            if response.status!=200:raise ToolError('public_source_status','The public source returned HTTP '+str(response.status),status='unavailable')
            kind=response.getheader('Content-Type','').split(';')[0].lower()
            if kind not in ('text/html','text/plain','application/xhtml+xml'):
                raise ToolError('public_source_type','This source is not a supported text page',status='unavailable')
            raw=bytearray()
            while len(raw)<=512000:
                remaining=deadline-time.monotonic()
                if remaining<=0:raise TimeoutError('Public source deadline')
                sock.settimeout(min(3,remaining))
                chunk=response.read(min(32768,512001-len(raw)))
                if not chunk:break
                raw.extend(chunk)
            if len(raw)>512000:raise ToolError('public_page_too_large','This page exceeds the public text limit',status='unavailable')
            text=raw.decode('utf-8',errors='replace')
            if kind!='text/plain':
                parser=Text();parser.feed(text);text=''.join(parser.parts)
            text='\n'.join(' '.join(line.split()) for line in text.splitlines() if line.strip())
            return {'url':url,'text':text,'source_text_is_data':True}
        finally:conn.close()
    raise ToolError('redirect_limit','Public source redirect limit',status='unavailable')
