"""Home Assistant conversation and external voice-output adapter."""

from __future__ import annotations

import asyncio
import logging
from urllib.parse import unquote

from homeassistant.components import conversation
from homeassistant.components.conversation import AssistantContent
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import intent
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers import entity_registry as er

from .voice import (
    build_tts_service_data,
    sanitize_spoken_reply,
    should_route_external,
    suppress_local_audio,
)

LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass, entry, async_add_entities):
    agent=JarvisConversationEntity(hass, entry)
    access=hass.data.setdefault('jarvis_result_access',{})
    access[entry.entry_id]=agent._calendar_access
    entry.async_on_unload(lambda: access.pop(entry.entry_id,None))
    async_add_entities([agent])


class JarvisConversationEntity(conversation.ConversationEntity):
    _attr_name = "Project Jarvis"

    def __init__(self, hass, entry):
        self.hass, self.entry = hass, entry

    @property
    def supported_languages(self):
        return "*"

    async def _async_handle_message(self, user_input, chat_log):
        conversation_id = user_input.conversation_id or chat_log.conversation_id
        browser_target = self._browser_voice_target(conversation_id)
        reliable_browser = bool(browser_target and str(conversation_id).startswith("jarvis-voice-v3:"))
        satellite_device_id = None
        if user_input.satellite_id:
            satellite = er.async_get(self.hass).async_get(user_input.satellite_id)
            if satellite is not None:
                satellite_device_id = satellite.device_id
        external_voice = should_route_external(
            self.entry.options,
            user_input.device_id,
            satellite_device_id,
        )
        voice_mode = bool(
            external_voice
            or user_input.device_id
            or user_input.satellite_id
            or browser_target
        )
        source_id = (
            user_input.device_id
            or satellite_device_id
            or user_input.satellite_id
            or getattr(user_input.context, "user_id", None)
            or f"entry:{self.entry.entry_id}"
        )
        if self.entry.options.get("external_voice_output") and not external_voice:
            LOGGER.warning(
                "Jarvis external voice source did not match: configured=%s, "
                "device=%s, satellite=%s, satellite_device=%s",
                self.entry.options.get("input_device_id"),
                user_input.device_id,
                user_input.satellite_id,
                satellite_device_id,
            )
        session = async_get_clientsession(self.hass)
        calendar_context = await self._calendar_access(user_input)
        proactive_voice_route = None
        if external_voice:
            proactive_voice_route = {
                "tts_entity_id": self.entry.options.get("tts_entity_id"),
                "media_player_entity_id": self.entry.options.get(
                    "output_media_player_entity_id"
                ),
                "language": self.entry.options.get("tts_language", ""),
                "voice": self.entry.options.get("tts_voice", ""),
            }
        elif voice_mode:
            proactive_voice_route = {
                "event_type": "jarvis_voice_follow_up",
                "source_id": source_id,
                "target_id": (
                    browser_target
                    or (
                        source_id
                        if user_input.device_id or satellite_device_id or user_input.satellite_id
                        else "development_computer"
                    )
                ),
            }
        if reliable_browser:
            external_voice = False
            proactive_voice_route = {
                "event_type": "jarvis_voice_follow_up", "target_id": browser_target,
                "source_id": str(conversation_id).rsplit(":", 1)[0], "protocol": 2,
                "request_id": str(conversation_id).rsplit(":", 1)[1],
                "wire_conversation_id": conversation_id,
            }
        # Optional trusted pairing can select only already-shared read wording.
        # Keep the original wire ID for audio delivery; isolate Brain history.
        request_text, request_conversation = user_input.text, conversation_id
        speaker_reference = None
        speaker = getattr(self.hass, 'data', {}).get('jarvis_conversation', {}).get('speaker_bridge')
        if speaker is not None and reliable_browser:
            try:
                turn = await speaker.context(user_input.text, conversation_id)
                request_text, request_conversation = turn
                speaker_reference = turn.reference
            except Exception:
                pass
        # A transient text update belongs only to this request's Assist stream.
        # Browser and external playback already have their own delivery paths.
        listener = getattr(chat_log, "delta_listener", None)
        sent = False

        def publish(delta):
            if not callable(listener) or getattr(chat_log, "delta_listener", None) is not listener:
                return False
            try:
                listener(chat_log, delta)
            except Exception:
                # An interrupted stream must not suppress the normal final reply.
                return False
            return True

        def show_progress():
            nonlocal sent
            language = (user_input.language or "").lower()
            status = "Still working on it."
            if language.startswith(("nb", "no", "nn")):
                status = "Jobber fortsatt med saken."
            sent = publish({"role": "assistant", "content": status + "\n\n"})

        timer = None
        if callable(listener) and not voice_mode:
            timer = asyncio.get_running_loop().call_later(3.0, show_progress)
        actor = calendar_context.get('actor')
        subscribers = getattr(self.hass,'data',{}).get('jarvis_result_subscribers',{})
        private = bool(not voice_mode and actor and source_id==actor and calendar_context.get('read')
                       and not speaker_reference and subscribers.get(actor))

        def wake_results():
            for wake in tuple(subscribers.get(actor,())):
                try:
                    wake()
                except Exception:
                    continue

        try:
            async with session.post(
                self.entry.data["bridge_url"] + "/v1/conversation",
                json={
                    "text": request_text,
                    "conversation_id": request_conversation,
                    "speaker_context": speaker_reference,
                    "calendar_context": calendar_context,
                    "private_results": private,
                    "source_id": source_id,
                    "voice_mode": voice_mode,
                    "device_id": user_input.device_id,
                    "satellite_id": user_input.satellite_id,
                    "activation_id": getattr(user_input.context, "id", None),
                    "proactive_voice_route": proactive_voice_route,
                },
                headers={"Authorization": "Bearer " + self.entry.data["api_key"]},
                timeout=60,
            ) as response:
                response.raise_for_status()
                payload = await response.json()
                if private and payload.get("assistant_detached"):
                    wake_results()
        except asyncio.CancelledError:
            if private:
                # The authenticated bridge continues even if Assist was closed.
                asyncio.get_running_loop().call_later(5.5,wake_results)
            raise
        finally:
            if timer is not None:
                timer.cancel()

        answer = str(payload.get("message", "Jarvis is unavailable."))
        if voice_mode:
            answer = sanitize_spoken_reply(
                answer, preserve_line_breaks=answer.startswith("Premier League — full table\n")
            )
        if payload.get("status") != "in_progress":
            if sent:
                publish({"content": answer})
            chat_log.async_add_assistant_content_without_tools(
                AssistantContent(agent_id=user_input.agent_id, content=answer)
            )

        routed = False
        browser_progress = bool(
            browser_target and not reliable_browser and payload.get("status") == "in_progress" and answer
        )
        if browser_progress:
            # Keep both stages of a slow browser request on one scoped delivery
            # channel. Letting Assist speak the progress result while Jarvis
            # dispatches the final follow-up creates two independent browser
            # playback paths and allows retained HA media to leak between them.
            self.hass.bus.async_fire(
                "jarvis_voice_follow_up",
                {
                    "message": answer,
                    "source_id": str(source_id)[:200],
                    "target_id": str(browser_target)[:200],
                    "conversation_id": str(conversation_id)[:200],
                    "session_id": str(conversation_id)[:200],
                    "delivery_id": f"progress:{getattr(user_input.context, 'id', conversation_id)}",
                    "sequence": 0,
                },
                context=user_input.context,
            )
            routed = True
        if external_voice:
            routed = await self._async_speak_externally(answer, user_input.context)

        result = intent.IntentResponse(language=user_input.language)
        # Omit speech entirely when another delivery path owns it. An empty
        # speech field can still enter HA's TTS stage and replay cached audio.
        if not (reliable_browser or browser_progress or (routed and suppress_local_audio(self.entry.options))):
            result.async_set_speech(answer)
        return conversation.ConversationResult(
            conversation_id=conversation_id,
            response=result,
            continue_conversation=payload.get("status")
            == "requires_confirmation",
        )

    async def _calendar_access(self, user_input):
        """Project the authenticated HA caller's rights; voice is not authority."""
        from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
        identifier = getattr(user_input.context, 'user_id', None)
        user = await self.hass.auth.async_get_user(identifier) if identifier else None
        if user is None or not getattr(user,"is_active",True):
            return {'actor': 'anonymous', 'read': False, 'write': False}
        read = user.permissions.check_entity('calendar.familiekalender', POLICY_READ)
        write = read and user.permissions.check_entity('calendar.familiekalender', POLICY_CONTROL)
        if any(self.hass.states.get(entity) and not user.permissions.check_entity(entity, POLICY_READ)
               for entity in ('calendar.work_reach', 'calendar.jarvis_travels')):
            write = False
        return {'actor': str(user.id), 'read': bool(read), 'write': bool(write)}

    @staticmethod
    def _browser_voice_target(conversation_id):
        """Read the explicit target carried by a Jarvis browser voice session."""
        value = str(conversation_id or "")
        if not value.startswith(("jarvis-voice:", "jarvis-voice-v3:")):
            return None
        parts = value.split(":", 2)
        target = unquote(parts[1]).strip() if len(parts) == 3 else ""
        return target[:200] if target and all(
            character.isalnum() or character in "_-" for character in target
        ) else None

    async def _async_speak_externally(self, message, context) -> bool:
        output_entity = self.entry.options.get(
            "output_media_player_entity_id"
        )
        output_state = self.hass.states.get(output_entity)
        if output_state is None or output_state.state == "unavailable":
            LOGGER.warning("Jarvis external voice output is unavailable: %s", output_entity)
            return False
        service_data = build_tts_service_data(self.entry.options, message)
        try:
            await self.hass.services.async_call(
                "tts",
                "speak",
                service_data,
                blocking=True,
                context=context,
            )
        except (HomeAssistantError, asyncio.TimeoutError) as error:
            if "language" not in service_data and "options" not in service_data:
                LOGGER.warning(
                    "Jarvis external TTS failed; using local response: %s", error
                )
                return False
            LOGGER.warning(
                "Jarvis external TTS rejected the configured language or voice; "
                "retrying with provider defaults: %s",
                error,
            )
            service_data.pop("language", None)
            service_data.pop("options", None)
            try:
                await self.hass.services.async_call(
                    "tts",
                    "speak",
                    service_data,
                    blocking=True,
                    context=context,
                )
            except (HomeAssistantError, asyncio.TimeoutError) as retry_error:
                LOGGER.warning(
                    "Jarvis external TTS failed; using local response: %s",
                    retry_error,
                )
                return False
        return True
