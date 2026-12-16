"""Project Jarvis custom integration."""
from homeassistant.const import Platform


# The frontend module contains no data. Answers travel only over authenticated
# requests after rechecking the user's current permissions.
_RESULT_MODULE = r"""
(() => {
  if (window.jarvisResultMonitor) return;
  window.jarvisResultMonitor = true;
  const current = () => document.querySelector("home-assistant")?.hass;
  let client, user, unsubscribe, timer, busy = false, ack = null, panel;
  function clear() {
    panel?.remove();
    panel = null;
  }
  function show(message) {
    if (!panel) {
      panel = document.createElement("section");
      panel.setAttribute("role","status");
      panel.style.cssText="position:fixed;right:16px;bottom:76px;z-index:10000;width:min(380px,calc(100vw - 64px));max-height:45vh;overflow:auto;padding:16px;border-radius:14px;color:var(--primary-text-color,#142435);background:var(--card-background-color,#fff);box-shadow:0 4px 28px #0004;white-space:pre-wrap;overflow-wrap:anywhere";
      const close = document.createElement("button");
      close.textContent = "×";
      close.setAttribute("aria-label","Dismiss Jarvis");
      close.style.cssText="float:right;font-size:22px;background:none;color:inherit;border:0;cursor:pointer";
      close.onclick = clear;
      const heading = document.createElement("strong");
      heading.textContent = "Jarvis";
      panel.append(close, heading);
      document.body.append(panel);
      const card = panel;
      setTimeout(() => { if (panel === card) clear(); }, 120000);
    }
    const line = document.createElement("p");
    line.textContent = message;
    panel.append(line);
  }
  function wake(delay=0) {
    clearTimeout(timer);
    timer=setTimeout(read,delay);
  }
  async function read() {
    const ha=current();
    if (!client || document.hidden || client!==ha?.connection || user!==ha?.user?.id) return;
    if (busy) return wake(750);
    const owner=user, original=client;
    busy=true;
    try {
      const result=await ha.callWS({type:"jarvis_conversation/results",ack:ack||""});
      if (document.hidden || owner!==user || original!==client ||
          original!==current()?.connection || owner!==current()?.user?.id) return;
      ack=null;
      if (result.receipt && typeof result.message==="string") {
        show(result.message);
        ack=result.receipt;
      }
      if (ack || result.pending) wake(ack?100:1500);
    } catch { wake(10000); }
    finally { busy=false; }
  }
  async function connect() {
    const ha=current();
    if (client===ha?.connection && user===ha?.user?.id) return;
    clear();
    ack=null;
    if (unsubscribe) { unsubscribe().catch(()=>{}); unsubscribe=null; }
    client=ha?.connection;
    user=ha?.user?.id;
    if (!client || !user) return;
    const owner=user, original=client;
    try {
      const off=await client.subscribeMessage(()=>wake(),{type:"jarvis_conversation/watch_results"});
      if (client!==original || user!==owner) return off();
      unsubscribe=off;
      wake();
    } catch { if (client===original && user===owner) client=null; }
  }
  document.addEventListener("visibilitychange",()=>{ if (!document.hidden) wake(); });
  window.addEventListener("pagehide",clear);
  setInterval(connect,1500);
  connect();
})();
"""


async def async_setup(hass, config):
    from aiohttp import web, ClientTimeout
    import voluptuous as vol
    from homeassistant.components import websocket_api
    from homeassistant.components.http import HomeAssistantView
    from homeassistant.components.frontend import add_extra_js_url
    from homeassistant.helpers.aiohttp_client import async_get_clientsession
    from types import SimpleNamespace

    class Module(HomeAssistantView):
        url = '/jarvis-assist-results-205.js'
        name = 'jarvis_conversation:results_module'
        requires_auth = False

        async def get(self, request):
            return web.Response(text=_RESULT_MODULE,content_type='application/javascript')

    subscribers=hass.data.setdefault('jarvis_result_subscribers',{})

    @websocket_api.websocket_command({vol.Required('type'):'jarvis_conversation/watch_results'})
    @websocket_api.async_response
    async def watch(hass, connection, msg):
        actor=connection.user.id
        def wake():
            connection.send_message(websocket_api.event_message(msg['id'],{}))
        def remove():
            subscribers.get(actor,set()).discard(wake)
            if not subscribers.get(actor):
                subscribers.pop(actor,None)
        subscribers.setdefault(actor,set()).add(wake)
        connection.subscriptions[msg['id']]=remove
        connection.send_result(msg['id'])
        wake()

    @websocket_api.websocket_command({vol.Required('type'):'jarvis_conversation/results',
                                      vol.Optional('ack',default=''):vol.All(str,vol.Length(max=32))})
    @websocket_api.async_response
    async def results(hass, connection, msg):
        caller=SimpleNamespace(context=SimpleNamespace(user_id=connection.user.id))
        entries=hass.config_entries.async_entries('jarvis_conversation')
        check=hass.data.get('jarvis_result_access',{}).get(entries[0].entry_id) if len(entries)==1 else None
        access=await check(caller) if check else {}
        if not access.get('read') or not connection.user.is_active:
            connection.send_result(msg['id'],{})
            return
        config=entries[0].data
        try:
            async with async_get_clientsession(hass).post(
                    config['bridge_url'].rstrip('/')+'/v1/assistant-results',
                    headers={'Authorization':'Bearer '+config['api_key']},
                    json={'calendar_context':access,'ack':msg['ack'] or None},
                    timeout=ClientTimeout(total=6)) as response:
                response.raise_for_status()
                data=await response.json()
            if connection.user.id!=access['actor'] or access!=await check(caller):
                data={}
            connection.send_result(msg['id'],data)
        except Exception:
            connection.send_error(msg['id'],'unavailable','Jarvis results temporarily unavailable.')

    hass.http.register_view(Module)
    add_extra_js_url(hass,Module.url)
    websocket_api.async_register_command(hass,watch)
    websocket_api.async_register_command(hass,results)
    return True


async def async_setup_entry(hass, entry):
    from homeassistant.components import websocket_api
    from .listening import listen
    from .household import household
    from .planner import planner
    from .calendar_manage import calendar_manage
    from homeassistant.components.frontend import add_extra_js_url, remove_extra_js_url
    planner_url = '/local/jarvis/jarvis-household.js?v=045108'
    add_extra_js_url(hass, planner_url)
    entry.async_on_unload(lambda: remove_extra_js_url(hass, planner_url))
    websocket_api.async_register_command(hass, listen)
    websocket_api.async_register_command(hass, household)
    websocket_api.async_register_command(hass, planner)
    websocket_api.async_register_command(hass, calendar_manage)
    from .speaker_bridge import register as register_speaker
    await register_speaker(hass)
    await hass.config_entries.async_forward_entry_setups(entry, [Platform.CONVERSATION, Platform.SENSOR])
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True

async def async_unload_entry(hass, entry):
    unloaded = await hass.config_entries.async_unload_platforms(entry, [Platform.CONVERSATION, Platform.SENSOR])
    if unloaded:
        domain = hass.data.get('jarvis_conversation', {})
        bridge = domain.pop('speaker_bridge', None)
        domain.pop('speaker_capture_factory', None)
        if bridge:
            await bridge.close()
    return unloaded


async def async_migrate_entry(hass, entry):
    """Advance existing bridge-only entries to the voice-capable schema."""
    if entry.version < 3:
        hass.config_entries.async_update_entry(entry, version=3)
    return True


async def _async_update_listener(hass, entry):
    """Reload Jarvis when its voice-routing options change."""
    await hass.config_entries.async_reload(entry.entry_id)
