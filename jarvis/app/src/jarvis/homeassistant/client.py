"""
Home Assistant client for Project Jarvis.
"""

import asyncio
import json
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import websockets


class HomeAssistantClient:
    """
    Handles communication with Home Assistant.
    """

    def __init__(self, url: str, token: str, logger):
        self.url = url
        self.token = token
        self.logger = logger

        self.websocket = None
        self.next_message_id = 1
        self._background_tasks = set()

    async def get_home_location(self):
        """Read only the HA-configured home coordinates for opted-in planning."""
        def read():
            request=Request(self.url.rstrip('/')+'/api/config',headers={'Authorization':'Bearer '+self.token,'Accept':'application/json'})
            with urlopen(request,timeout=8) as response:
                raw=response.read(1024*1024+1)
                if len(raw)>1024*1024:raise ValueError('Home configuration response too large')
                data=json.loads(raw)
            from jarvis.companion_transport import coordinates
            return coordinates({'latitude':data.get('latitude'),'longitude':data.get('longitude')})
        return await asyncio.to_thread(read)

    async def send_json(self, data: dict):
        """
        Send a JSON message to Home Assistant.
        """
        await self.websocket.send(json.dumps(data))

    async def receive_json(self) -> dict:
        """
        Receive a JSON message from Home Assistant.
        """

        message = await self.websocket.recv()
        data = json.loads(message)

        message_type = data.get("type", "unknown")
        if message_type != "event":
            self.logger.info(f"Received message of type '{message_type}'")

        return data

    def get_next_message_id(self) -> int:
        """
        Return the next available Home Assistant message ID.
        """

        message_id = self.next_message_id
        self.next_message_id += 1

        return message_id

    async def connect(self):
        """
        Connect and authenticate with Home Assistant.
        """

        await self._connect_socket()
        return await self._get_states_once()

    async def _connect_socket(self):
        """Open and authenticate a fresh Home Assistant websocket."""
        if self.websocket:
            try:
                await self.websocket.close()
            except Exception:
                pass
        if self.url.rstrip("/") == "http://supervisor/core":
            ws_url = "ws://supervisor/core/websocket"
        else:
            ws_url = self.url.replace("http://", "ws://")
            ws_url = ws_url.replace("https://", "wss://")
            ws_url += "/api/websocket"

        self.logger.info(f"Connecting to {ws_url}")

        self.websocket = await websockets.connect(ws_url)

        self.logger.info("Connected successfully")

        # Receive the initial handshake
        response = await self.receive_json()

        if response["type"] != "auth_required":
            raise RuntimeError(
                f"Unexpected response from Home Assistant: {response}"
            )

        # Send authentication
        auth_message = {
            "type": "auth",
            "access_token": self.token,
        }

        await self.send_json(auth_message)

        self.logger.info("Authentication request sent")

        # Receive authentication result
        auth_response = await self.receive_json()

        if auth_response["type"] == "auth_ok":
            self.logger.info("Successfully authenticated with Home Assistant")
            return

        elif auth_response["type"] == "auth_invalid":
            raise RuntimeError(
                f"Authentication failed: {auth_response['message']}"
            )

        else:
            raise RuntimeError(
                f"Unexpected authentication response: {auth_response}"
            )

    async def get_states(self) -> list:
        """
        Retrieve all entity states from Home Assistant.
        """

        try:
            return await self._get_states_once()
        except Exception as error:
            self.logger.warning(
                f"Home Assistant state read failed; reconnecting: {error}"
            )
            await self._connect_socket()
            return await self._get_states_once()

    async def get_states_isolated(self) -> list:
        """A bounded read that cannot consume another request's socket response."""
        reader = HomeAssistantClient(self.url, self.token, self.logger)
        try:
            async with asyncio.timeout(5):
                await reader._connect_socket()
                return await reader._get_states_once()
        finally:
            await reader.disconnect()

    async def get_calendar_health(self,helpers):
        """Read only fixed calendar-refresh receipt helpers over bounded HA GETs."""
        from jarvis.calendar_freshness import SOURCES
        permitted={row[1] for row in SOURCES.values()}
        if not isinstance(helpers,list) or not set(helpers).issubset(permitted) or len(helpers)>3:raise ValueError('Invalid calendar health helpers')
        def read_state(entity,maximum):
            url=self.url.rstrip('/')+'/api/states/'+quote(entity,safe='')
            with urlopen(Request(url,headers={'Authorization':'Bearer '+self.token}),timeout=3) as response:
                raw=response.read(maximum+1)
            if len(raw)>maximum:raise ValueError('Unbounded calendar state')
            return json.loads(raw).get('state')
        calendars={row[1]:row[0] for row in SOURCES.values()}
        def fetch(entity):
            monitored=True
            try:record=read_state(entity,4096)
            except HTTPError as error:record=None;monitored=error.code!=404
            except Exception:record=None
            try:state=read_state(calendars[entity],65536)
            except Exception:state=None
            return entity,{'receipt':record,'source_state':state,'monitoring_enabled':monitored}
        return dict(await asyncio.gather(*(asyncio.to_thread(fetch,e) for e in helpers)))

    async def get_calendar_events(self,entity,start,end):
        """Bounded, isolated source read retaining event identity and description."""
        import re
        if not re.fullmatch(r'calendar\.[a-z0-9_]+',entity) or not 0<(end-start).total_seconds()<=32*86400+3600:raise ValueError('Invalid calendar read')
        url=self.url.rstrip('/')+'/api/calendars/'+quote(entity,safe='')+'?'+urlencode({'start':start.isoformat(),'end':end.isoformat()})
        def fetch():
            with urlopen(Request(url,headers={'Authorization':'Bearer '+self.token}),timeout=8) as response:
                raw=response.read(1500001)
            if len(raw)>1500000:raise ValueError('Unbounded calendar response')
            rows=json.loads(raw)
            if not isinstance(rows,list) or len(rows)>500:raise ValueError('Invalid calendar response')
            return rows
        return await asyncio.wait_for(asyncio.to_thread(fetch),9)

    async def get_household_operating_context(self):
        """Read only admitted seasonal labels from the existing Yoga config."""
        reader=HomeAssistantClient(self.url,self.token,self.logger)
        try:
            async with asyncio.timeout(8):
                await reader._connect_socket()
                await reader.send_json({'id':1,'type':'lovelace/config','url_path':'jarvis-yoga-test'})
                response=await reader.receive_json()
                if response.get('id')!=1 or not response.get('success'):raise RuntimeError('Operating context unavailable')
                found={}
                def walk(node):
                    if isinstance(node,list):
                        for child in node:walk(child)
                    elif isinstance(node,dict):
                        rules=node.get('seasonal_appliances',{})
                        if isinstance(rules,dict):
                            for entity,rule in rules.items():
                                if isinstance(entity,str) and isinstance(rule,dict) and type(rule.get('out_of_season')) is bool:
                                    found[entity]={'out_of_season':rule['out_of_season'],'basis':'Current Yoga dashboard configuration'}
                        for child in node.values():
                            if isinstance(child,(dict,list)):walk(child)
                walk(response['result'])
                return found
        finally:await reader.disconnect()

    async def get_targeted_history(self,entities,start,end,*,include_attributes=False):
        """One read-only bounded history window; callers enforce entity access."""
        import re
        if not entities or len(entities)>8 or any(not re.fullmatch(r'[a-z_]+\.[a-z0-9_]+',e) for e in entities):
            raise ValueError('Invalid targeted history entities')
        if not start.tzinfo or not end.tzinfo or not 0<(end-start).total_seconds()<=86400:
            raise ValueError('Invalid targeted history interval')
        url=self.url.rstrip('/')+'/api/history/period/'+quote(start.isoformat(),safe='')+'?'+urlencode({
            'end_time':end.isoformat(),'filter_entity_id':','.join(entities),
            **({} if include_attributes else {'minimal_response':'true'})})
        def fetch():
            with urlopen(Request(url,headers={'Authorization':'Bearer '+self.token}),timeout=8) as response:
                raw=response.read(2000001)
            if len(raw)>2000000:raise ValueError('History result exceeds its bound')
            rows=json.loads(raw)
            if not isinstance(rows,list) or len(rows)>len(entities) or any(not isinstance(r,list) or len(r)>2000 for r in rows):
                raise ValueError('Invalid targeted history response')
            return rows
        return await asyncio.wait_for(asyncio.to_thread(fetch),9)

    async def create_household_appointment(self,data):
        """One explicit planner create; isolated socket, never retried here."""
        if data.get('entity_id')!='calendar.familiekalender':raise ValueError('Wrong planner calendar')
        reader=HomeAssistantClient(self.url,self.token,self.logger)
        try:
            async with asyncio.timeout(11):
                await reader._connect_socket()
                await reader.send_json({'id':1,'type':'call_service','domain':'calendar','service':'create_event','service_data':data})
                response=await reader.receive_json()
                if response.get('id')!=1 or not response.get('success'):raise RuntimeError('Planner create not confirmed')
        finally:await reader.disconnect()

    async def manage_household_appointment(self,action,payload):
        """Fixed-calendar reviewed operation on its own socket; never retry writes."""
        if action not in ('inspect','prepare','commit'):raise ValueError('Unsupported calendar operation')
        reader=HomeAssistantClient(self.url,self.token,self.logger)
        try:
            async with asyncio.timeout(28):
                await reader._connect_socket()
                await reader.send_json({'id':1,'type':'jarvis_conversation/calendar_manage','action':action,'payload':payload})
                response=await reader.receive_json()
                if response.get('id')!=1 or not response.get('success'):
                    raise ValueError(response.get('error',{}).get('message','Calendar operation was not confirmed'))
                return response['result']
        finally:await reader.disconnect()

    async def get_household_today(self, period='today', *, start_date=None, end_date=None):
        """Use the dashboard's authenticated read-only command on a separate socket."""
        if period not in ('today','tomorrow','week_ahead','this_week','next_week','custom'):
            raise ValueError('Unsupported household period')
        bounds = {}
        if period=='custom':
            from jarvis.household_planning import validate_range, ZONE
            from datetime import datetime
            validate_range(start_date,end_date,datetime.now(ZONE).date().isoformat())
            bounds={'start_date':start_date,'end_date':end_date}
        elif start_date is not None or end_date is not None:
            raise ValueError('Dates require custom period')
        client = HomeAssistantClient(self.url, self.token, self.logger)
        try:
            async with asyncio.timeout(18):
                await client._connect_socket()
                await client.send_json({'id':1,'type':'jarvis_conversation/household',**({'period':period} if period!='today' else {}),**bounds})
                response = await client.receive_json()
                if response.get('id') != 1 or response.get('type') != 'result' or not response.get('success'):
                    raise RuntimeError('Shared daily overview unavailable')
                return response['result']
        finally:
            await client.disconnect()

    async def _get_states_once(self) -> list:
        """Retrieve entity states once on the current authenticated socket."""
        self.logger.info("Requesting entity states...")

        request = {
            "id": self.get_next_message_id(),
            "type": "get_states",
        }

        await self.send_json(request)

        response = await self.receive_json()

        if response["type"] != "result":
            raise RuntimeError(
                f"Unexpected response while retrieving states: {response}"
            )

        entities = response["result"]

        self.logger.info(f"Retrieved {len(entities)} entities.")

        return entities

    async def get_services(self) -> list:
        """Retrieve Home Assistant's available service descriptions read-only."""
        request = {"id": self.get_next_message_id(), "type": "get_services"}
        await self.send_json(request)
        response = await self.receive_json()
        if response["type"] != "result":
            raise RuntimeError(f"Unexpected response while retrieving services: {response}")
        return response["result"]

    async def get_registry(self, command: str):
        request = {"id": self.get_next_message_id(), "type": command}
        await self.send_json(request)
        response = await self.receive_json()
        if response["type"] != "result":
            raise RuntimeError(f"Unexpected response while retrieving {command}: {response}")
        return response["result"]

    async def call_service(
        self,
        domain: str,
        service: str,
        service_data: dict,
    ) -> bool:
        """
        Call a Home Assistant service.
        """

        self.logger.info(f"Calling service {domain}.{service}")

        request = {
            "id": self.get_next_message_id(),
            "type": "call_service",
            "domain": domain,
            "service": service,
            "service_data": service_data,
        }

        await self.send_json(request)

        response = await self.receive_json()

        if response["type"] != "result":
            raise RuntimeError(
                f"Unexpected response while calling service: {response}"
            )

        if not response.get("success", False):
            raise RuntimeError(
                f"Home Assistant reported a failed service call: {response}"
            )

        self.logger.info("Service call completed successfully.")

        return True

    async def call_service_response(
        self,
        domain: str,
        service: str,
        service_data: dict,
    ) -> dict:
        """Call a read-style service on an isolated socket and return its response.

        The primary socket is also used by periodic entity refreshes. A response
        service must not share that receive stream because either coroutine can
        otherwise consume the other's result.
        """
        reader = HomeAssistantClient(self.url, self.token, self.logger)
        await reader._connect_socket()
        try:
            return await reader._call_service_response_once(
                domain, service, service_data
            )
        finally:
            await reader.disconnect()

    async def _call_service_response_once(
        self,
        domain: str,
        service: str,
        service_data: dict,
    ) -> dict:
        request = {
            "id": self.get_next_message_id(),
            "type": "call_service",
            "domain": domain,
            "service": service,
            "service_data": service_data,
            "return_response": True,
        }
        await self.send_json(request)
        response = await self.receive_json()
        if response.get("type") != "result" or not response.get("success", False):
            raise RuntimeError(
                f"Home Assistant reported a failed service call: {response}"
            )
        result = response.get("result") or {}
        return result.get("response") or {}

    async def dispatch_service(
        self,
        domain: str,
        service: str,
        service_data: dict,
    ):
        """Send a service call on an isolated socket and return its result task."""

        dispatcher = HomeAssistantClient(self.url, self.token, self.logger)
        await dispatcher._connect_socket()
        request = {
            "id": dispatcher.get_next_message_id(),
            "type": "call_service",
            "domain": domain,
            "service": service,
            "service_data": service_data,
        }
        await dispatcher.send_json(request)
        task = asyncio.create_task(
            dispatcher._receive_dispatched_service_result()
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    async def dispatch_event(self, event_type: str, event_data: dict) -> bool:
        """Fire a bounded HA event through its local authenticated REST API."""
        return await asyncio.to_thread(self._dispatch_event, event_type, event_data)

    def _dispatch_event(self, event_type: str, event_data: dict) -> bool:
        request = Request(
            f"{self.url.rstrip('/')}/api/events/{quote(event_type, safe='')}",
            data=json.dumps(event_data).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urlopen(request, timeout=5) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError(
                    f"Home Assistant rejected event dispatch with HTTP {response.status}"
                )
        return True

    async def _receive_dispatched_service_result(self):
        try:
            response = await self.receive_json()
            if response.get("type") != "result" or not response.get(
                "success", False
            ):
                raise RuntimeError(
                    f"Home Assistant reported a failed service call: {response}"
                )
            return True
        finally:
            await self.disconnect()

    async def authenticate(self):
        """
        Reserved for future authentication refactoring.
        """
        pass

    async def disconnect(self):
        """
        Close the connection.
        """
        if self.websocket:
            await self.websocket.close()
        tasks = tuple(self._background_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
