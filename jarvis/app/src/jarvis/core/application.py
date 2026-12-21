"""
Project Jarvis

Main application class.
"""

import asyncio
import os
from datetime import datetime, timezone
import time
import sqlite3
from jarvis.request_timing import LocalRecovery

from rich.console import Console
from rich.panel import Panel

from jarvis.core.assistant import Assistant
from jarvis.core.container import ServiceContainer
from jarvis.core.context_builder import ContextBuilder
from jarvis.homeassistant.client import HomeAssistantClient
from jarvis.homeassistant.weather_intelligence import LocalWeatherIntelligence
from jarvis.homeassistant.travel_calendar_intelligence import TravelCalendarIntelligence
from jarvis.current_information import (
    CurrentInformationIntelligence,
    CurrentInformationPolicy,
    fetch_official_document,
)
from jarvis.efficient_local_intelligence import (
    EfficientIntelligencePolicy,
    EfficientLocalIntelligence,
)
from jarvis.orchestration_registry import LocalFacts
from jarvis.adaptive_intelligence import AdaptiveLocalIntelligence
from jarvis.homeassistant.entity_resolver import EntityResolver
from jarvis.providers.openai_provider import OpenAIProvider
from jarvis.providers.local_first_provider import LocalReasoningPolicy
from jarvis.providers.local_knowledge_router import LocalKnowledgeRouter
from jarvis.core.assistant_factory import create_read_only_assistant
from jarvis.context.context_assembler import ContextAssembler
from jarvis.context.providers import MemoryContextProvider, KnowledgeContextProvider
from jarvis.memory.in_memory_store import InMemoryMemoryStore
from jarvis.memory.policy import ExplicitMemoryPolicy
from jarvis.memory.ranker import DeterministicMemoryRanker
from jarvis.memory.retriever import PolicyControlledMemoryRetriever
from jarvis.knowledge.in_memory_store import InMemoryKnowledgeStore
from jarvis.knowledge.policy import ExplicitKnowledgePolicy
from jarvis.knowledge.ranker import DeterministicKnowledgeRanker
from jarvis.knowledge.retriever import PolicyControlledKnowledgeRetriever
from jarvis.models.request import Request
from jarvis.models.request_context import RequestContext
from jarvis.homeassistant.capability_discovery import HomeAssistantCapabilityDiscovery
from jarvis.homeassistant.capability_gateway import HomeAssistantCapabilityGateway
from jarvis.homeassistant.risk_policy import HomeAssistantRiskPolicy
from jarvis.homeassistant.pending_actions import PendingActionStore
from jarvis.homeassistant.action_gateway import ConfirmedHomeAssistantActionGateway
from jarvis.homeassistant.entity_reference_resolver import EntityReferenceResolver
from jarvis.timeline.policy import EventTimelinePolicy
from jarvis.timeline.store import InMemoryTimelineStore
from jarvis.timeline.subscriber import HomeAssistantEventSubscriber
from jarvis.models.event_timeline import TimelineQuery
from jarvis.storage.sqlite_stores import SQLiteKnowledgeStore, SQLiteMemoryStore
from jarvis.storage.conversation_store import SQLiteConversationStore
from jarvis.memory.writer import PolicyControlledMemoryWriter
from jarvis.memory.manager import PolicyControlledMemoryManager
from jarvis.models.memory import MemoryRecordFactory
from jarvis.knowledge.writer import PolicyControlledKnowledgeWriter
from jarvis.models.knowledge import KnowledgeRecordFactory
from jarvis.management.console_commands import ExplicitDataConsole
from jarvis.homeassistant.capability_context import HomeAssistantCapabilityContext
from jarvis.homeassistant.enrollment import HomeAccessEnrollment
from jarvis.homeassistant.access_policy import resolve_device_services, resolve_entities
from jarvis.homeassistant.action_audit import SQLiteConfirmedActionAuditStore
from jarvis.homeassistant.home_references import build_home_references
from jarvis.memory.repeated_context import RepeatedContextExtractor, RepeatedContextLearner
from jarvis.management.natural_memory import NaturalMemoryController
from jarvis.persona import JarvisPersona
from jarvis.household_profile import HouseholdProfile
from jarvis.household_dialogue import HouseholdDialogue
from jarvis.household_calendar import HouseholdCalendar
from jarvis.household_stay import HouseholdStay
from jarvis.personality import PersonalityManager, PersonalityProfile
from jarvis.personality_presentation import PersonalityPresenter
from jarvis.reflection.manager import ReflectiveLearningManager
from jarvis.storage.reflection_store import SQLiteReflectionStore
from jarvis.proactive.controller import NaturalProactiveController
from jarvis.proactive.delivery import HomeAssistantProactiveDelivery
from jarvis.proactive.detector import ProactiveOpportunityDetector
from jarvis.proactive.manager import ProactiveAssistanceManager
from jarvis.proactive.policy import ProactiveAssistancePolicy
from jarvis.proactive.store import SQLiteProactiveStore
from jarvis.homeassistant.home_topology import HomeTopologyAssembler
from jarvis.homeassistant.situational_intelligence import (
    SituationalIntelligencePolicy,
    WholeHomeSituationalIntelligence,
)
from jarvis.homeassistant.compound_orchestration import (
    CompoundHomeOrchestrator,
    CompoundOrchestrationPolicy,
)
from jarvis.homeassistant.contextual_goals import ContextualGoalManager
from jarvis.research import GeneralResearchProvider, ResearchController, ResearchPolicy
from jarvis.ai_budget import AIBudgetPolicy, SQLiteAIUsageLedger
from jarvis.hybrid_research import (
    HybridResearchPolicy,
    HybridResearchProvider,
    SearXNGResearchClient,
)
from jarvis.episodic_memory import EpisodicMemoryManager, EpisodicPolicy
from jarvis.homeassistant.stewardship import (
    SQLiteStewardshipStore,
    StewardshipController,
    StewardshipPolicy,
)
from jarvis.learning.adaptive_preferences import (
    AdaptiveLearningPolicy,
    AdaptivePreferenceController,
    SQLiteAdaptivePreferenceStore,
)
from jarvis.learning.contextual_routines import (
    ContextualRoutineController,
    RoutineLearningPolicy,
    SQLiteRoutineLearningStore,
)
from jarvis.homeassistant.blueprint_planner import BlueprintPlanner
from jarvis.rss import RSSIntelligence, RSSPolicy
from jarvis.responsive_orchestration import (
    ResponsiveVoiceCoordinator,
    ResponsiveVoicePolicy,
)


class ObservedRecovery(LocalRecovery):
    """Measure the approved monitor without changing its decisions or its source reference."""
    observation = None
    observed_window = None
    last_comparison = None
    wording_approval = None
    wording_review = None

    async def watch(self, container):
        # Administrator input at add-on startup only. Never read approval from conversation.
        from pathlib import Path
        import json
        try:
            options = json.loads(Path('/data/options.json').read_bytes())
            value = options.get('startup_wording_approval')
            self.wording_approval = value if isinstance(value, str) else None
            review = options.get('startup_wording_review')
            self.wording_review = review if isinstance(review, str) else None
        except (OSError, ValueError, AttributeError):
            self.wording_approval = None
            self.wording_review = None
        await super().watch(container)

    async def check(self, busy=False, container=None):
        await super().check(busy=busy, container=container)
        if not busy and self.status == 'ready' and self.clock()-self.window >= 90:
            owner = getattr(container, 'companion', None)
            coordinator = getattr(owner, 'coordinator', None)
            if coordinator and hasattr(coordinator, 'inspect_when_idle'):
                coordinator.inspect_when_idle()

    def next_check(self):
        delay = super().next_check()
        try:
            self._observe(delay)
        except sqlite3.Error:
            # Diagnostics can never change the timer or interrupt the readiness check.
            self.observation = None
        return delay

    def _observe(self, delay):
        now = self.clock()
        if self.observed_window is None:
            self.store.interrupt_observations()
            self.observed_window = -1
        if self.observation is not None:
            key, started, window, poll = self.observation
            interrupted = window != self.window or now >= window + 90
            ready = self.status == 'ready' and (poll == 30 or self.trial == 'verified')
            failed = self.status not in ('offline', 'checking', 'empty', 'ready')
            if interrupted or ready or failed or (poll == 10 and self.trial == 'rolled_back'):
                self.store.finish_observation(key, ready and not interrupted, now-started)
                self.observation = None
                self.last_comparison = self.store.recovery_comparison(self.patch_ref, time.time())
        if (self.status == 'offline' and 0 <= now-self.window < 60
                and self.window != self.observed_window and self.trial != 'rolled_back'):
            self.observed_window = self.window
            key = self.store.start_observation(time.time(), self.phase, delay, self.patch_ref)
            self.observation = key, now, self.window, delay


class JarvisApplication:
    """
    Main application for Project Jarvis.
    """

    def __init__(self):
        """
        Create a new Jarvis application.
        """
        self.console = Console()
        self.container = ServiceContainer()
        self.general = None
        self.status = "Stopped"
        self.debug_mode = True
        self._pending_action_payloads: dict[
            str, tuple[str, dict[str, object]]
        ] = {}
        self._request_locks: dict[str, asyncio.Lock] = {}

    async def run(self):
        """
        Start Jarvis.
        """
        self.load_configuration()
        self.initialize_services()
        try:
            await self.connect_services()
            await self.startup_checks()
        except Exception:
            self.status = "Unavailable"
            self.container.logger.error("Startup checks failed; Home Assistant is unavailable.")
            self.console.print("[red]Jarvis could not start because Home Assistant is unavailable.[/red]")
            await self.container.home_assistant.disconnect()
            return

        self.status = "Running"

        self.show_banner()

        self.console.print("[green]✓ Jarvis started successfully[/green]")

        if self.debug_mode:
            self.console.print("[magenta]Debug mode is enabled[/magenta]")

            current_status = self.get_status()
            status_message = f"Current status: {current_status}"

            startup_steps = [
                "Configuration loaded",
                "Home Assistant connected",
                "OpenAI connected",
                "Conversation test completed",
                "Banner displayed",
                "Application running",
            ]

            self.console.print(f"[cyan]{status_message}[/cyan]")

            for step in startup_steps:
                self.console.print(f"[blue]Startup step: {step}[/blue]")

            project = self.general["project"]

            self.console.print(
                f"[green]Project name: {project['name']}[/green]"
            )

            self.console.print(
                f"[green]Project version: {project['version']}[/green]"
            )

        if self.get_status() == "Running":
            try:
                await self.keep_running()
            finally:
                if task := getattr(self.container, "recovery_task", None):
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                if self.container.timeline_task is not None:
                    self.container.timeline_task.cancel()
                if self.container.proactive_task is not None:
                    self.container.proactive_task.cancel()
                if self.container.stewardship_task is not None:
                    self.container.stewardship_task.cancel()
                reminder_task = getattr(self.container, 'personal_reminder_task', None)
                if reminder_task is not None:
                    reminder_task.cancel()
                    await asyncio.gather(reminder_task, return_exceptions=True)
                if self.container.timeline_client is not None:
                    await self.container.timeline_client.disconnect()
                if self.container.proactive_client is not None:
                    await self.container.proactive_client.disconnect()
                companion = getattr(self.container, 'companion', None)
                if companion is not None:
                    await companion.close()
                await self.container.home_assistant.disconnect()
                self.container.memory_store.close()
                self.container.knowledge_store.close()
                self.container.conversation_store.close()
                self.container.reflection_store.close()
                self.container.proactive_store.close()
                self.container.stewardship_store.close()
                self.container.adaptive_preference_store.close()
                self.container.routine_learning_store.close()
                self.container.confirmed_action_audit_store.close()
                self.container.ai_usage_ledger.close()
        else:
            self.console.print("[red]Jarvis is not running.[/red]")

    def load_configuration(self):
        """
        Load the application configuration.
        """
        self.general = self.container.config_loader.load()
        storage_path = os.environ.get("JARVIS_STORAGE_PATH")
        if storage_path:
            self.general.setdefault("storage", {})["database_path"] = storage_path

        self.container.logger.info("Configuration loaded")

        self.container.event_bus.publish("ApplicationStarted")

    def initialize_services(self):
        """
        Create shared services.
        """

        ha_config = self.general["home_assistant"]
        self._validate_home_assistant_policy(ha_config)
        storage_config = self.general.get("storage", {})
        database_path = storage_config.get("database_path", "data/jarvis.sqlite3")
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("storage.database_path must be a non-empty string")
        database_file = self.container.config_loader.project_root / database_path
        conversation_config = self.general.get("conversation", {})
        reflection_config = self.general.get("reflection", {})
        if not isinstance(reflection_config, dict):
            raise ValueError("reflection must be a mapping")
        reflection_context_limit = reflection_config.get("context_limit", 5)
        if (
            not isinstance(reflection_context_limit, int)
            or isinstance(reflection_context_limit, bool)
            or not 0 <= reflection_context_limit <= 10
        ):
            raise ValueError(
                "reflection.context_limit must be an integer between 0 and 10"
            )
        household_path = self.general.get("household_profile_path")
        if household_path is not None and (not isinstance(household_path, str) or not household_path.strip()):
            raise ValueError("household_profile_path must be a nonempty path or null")
        self.container.household_profile = (
            HouseholdProfile.load(self.container.config_loader.config_folder / household_path)
            if household_path else None
        )
        persona_config = self.general.get("persona", {})
        if not isinstance(persona_config, dict):
            raise ValueError("persona must be a mapping")
        persona_name = persona_config.get("name", "Jarvis")
        dry_wit = persona_config.get("dry_wit", True)
        if not isinstance(persona_name, str) or not persona_name.strip():
            raise ValueError("persona.name must be a non-empty string")
        if not isinstance(dry_wit, bool):
            raise ValueError("persona.dry_wit must be a boolean")
        personality_defaults = {
            "humour": persona_config.get("humour", "subtle"),
            "warmth": persona_config.get("warmth", "balanced"),
            "formality": persona_config.get("formality", "refined"),
            "verbosity": persona_config.get("verbosity", "concise"),
            "proactivity": persona_config.get("proactivity", "balanced"),
        }
        for setting, value in personality_defaults.items():
            if value not in PersonalityManager.OPTIONS[setting]:
                choices = "|".join(sorted(PersonalityManager.OPTIONS[setting]))
                raise ValueError(f"persona.{setting} must be one of {choices}")
        preferred_address = persona_config.get("preferred_address", "")
        if not isinstance(preferred_address, str) or len(preferred_address) > 60:
            raise ValueError("persona.preferred_address must be a string of 60 characters or fewer")
        default_personality = PersonalityProfile(
            address=preferred_address.strip(), **personality_defaults
        )
        self.container.default_personality = default_personality
        persona = JarvisPersona(persona_name.strip(), dry_wit)
        context_messages = conversation_config.get("context_messages", 20)
        maximum_conversations = conversation_config.get("maximum_conversations", 20)
        retention_days = conversation_config.get("retention_days", 3)
        maximum_messages = conversation_config.get("maximum_messages_per_conversation", 100)
        for name, value, minimum, maximum in (
            ("context_messages", context_messages, 2, 50),
            ("maximum_conversations", maximum_conversations, 1, 100),
            ("retention_days", retention_days, 1, 30),
            ("maximum_messages_per_conversation", maximum_messages, 2, 500),
        ):
            if not isinstance(value, int) or isinstance(value, bool) or not minimum <= value <= maximum:
                raise ValueError(f"conversation.{name} must be an integer between {minimum} and {maximum}")
        if context_messages > maximum_messages:
            raise ValueError("conversation.context_messages cannot exceed maximum_messages_per_conversation")

        self.container.home_assistant = HomeAssistantClient(
            url=ha_config["url"],
            token=ha_config["token"],
            logger=self.container.logger,
        )

        self.container.context_builder = ContextBuilder()
        clock = lambda: datetime.now(timezone.utc)
        self.container.ai_budget_policy = AIBudgetPolicy.from_config(
            self.general.get("ai_budget", {})
        )
        self.container.ai_usage_ledger = SQLiteAIUsageLedger(
            database_file, self.container.ai_budget_policy, clock=clock
        )
        self.container.hybrid_research_policy = HybridResearchPolicy.from_config(
            self.general.get("hybrid_research", {})
        )
        self.container.current_information_policy = CurrentInformationPolicy.from_config(
            self.general.get("current_information", {})
        )
        self.container.responsive_voice_policy = ResponsiveVoicePolicy.from_config(
            self.general.get("responsive_voice", {})
        )
        self.container.responsive_voice = ResponsiveVoiceCoordinator(
            self.container.responsive_voice_policy,
            client=self.container.home_assistant,
            logger=self.container.logger,
        )
        self.container.efficient_intelligence_policy = EfficientIntelligencePolicy.from_config(
            self.general.get("efficient_intelligence", {})
        )
        self.container.efficient_intelligence = EfficientLocalIntelligence(
            self.container.efficient_intelligence_policy,
            logger=self.container.logger,
        )
        self.container.local_facts = LocalFacts(
            self.container.current_information_policy.time_zone
        )
        self.container.adaptive_intelligence = AdaptiveLocalIntelligence()
        self.container.openai = OpenAIProvider(
            api_key=self.general["openai"]["api_key"],
            logger=self.container.logger,
            default_model=self.container.hybrid_research_policy.normal_model,
            usage_ledger=self.container.ai_usage_ledger,
        )
        self.container.memory_store = SQLiteMemoryStore(database_file)
        self.container.knowledge_store = SQLiteKnowledgeStore(database_file)
        self.container.conversation_store = SQLiteConversationStore(
            database_file,
            maximum_conversations=maximum_conversations,
            retention_days=retention_days,
            maximum_messages=maximum_messages,
        )
        self.container.reflection_store = SQLiteReflectionStore(database_file)
        self.container.reflective_learning_manager = ReflectiveLearningManager(
            self.container.memory_store,
            self.container.reflection_store,
            clock,
        )
        self.container.reflection_context_limit = reflection_context_limit
        self.container.proactive_policy = ProactiveAssistancePolicy.from_config(
            self.general.get("proactive", {})
        )
        self.container.episodic_policy = EpisodicPolicy.from_config(
            self.general.get("episodic_memory", {})
        )
        self.container.episodic_manager = EpisodicMemoryManager(
            self.container.memory_store,
            self.container.conversation_store,
            self.container.episodic_policy,
            reasoning=self.container.openai,
            clock=clock,
        )
        self.container.research_policy = ResearchPolicy.from_config(
            self.general.get("research", {})
        )
        self.container.proactive_store = SQLiteProactiveStore(database_file)
        self.container.proactive_manager = ProactiveAssistanceManager(
            self.container.proactive_store,
            self.container.proactive_policy,
            ProactiveOpportunityDetector(
                low_battery_threshold=(
                    self.container.proactive_policy.low_battery_threshold
                ),
                routine_repeat_threshold=(
                    self.container.proactive_policy.routine_repeat_threshold
                ),
            ),
            clock=clock,
        )
        self.container.proactive_controller = NaturalProactiveController(
            self.container.proactive_manager
        )
        self.container.proactive_delivery = HomeAssistantProactiveDelivery(
            self.container.proactive_manager,
            self.container.proactive_policy,
            clock,
        )
        self.container.situational_policy = (
            SituationalIntelligencePolicy.from_config(
                self.general.get("situational_intelligence", {})
            )
        )
        self.container.compound_orchestration_policy = (
            CompoundOrchestrationPolicy.from_config(
                self.general.get("compound_orchestration", {})
            )
        )
        self.container.local_reasoning_policy = LocalReasoningPolicy.from_config(
            self.general.get("local_reasoning", {})
        )
        if self.container.local_reasoning_policy.enabled:
            from jarvis.assistant_single_day import provider_class
            provider = provider_class(self.container.local_reasoning_policy)
            self.container.local_reasoning_provider = provider(
                self.container.local_reasoning_policy, self.container.logger,
                fallback=self.container.openai,
            )
            self.container.openai = self.container.local_reasoning_provider
            self.container.local_knowledge_router = LocalKnowledgeRouter(
                self.container.openai
            )
        self.container.adaptive_learning_policy = AdaptiveLearningPolicy.from_config(
            self.general.get("adaptive_learning", {})
        )
        self.container.adaptive_preference_store = SQLiteAdaptivePreferenceStore(
            database_file,
            audit_limit=self.container.adaptive_learning_policy.audit_limit,
        )
        self.container.adaptive_preferences = AdaptivePreferenceController(
            self.container.adaptive_preference_store,
            self.container.adaptive_learning_policy,
            clock=clock,
        )
        self.container.routine_learning_policy = RoutineLearningPolicy.from_config(
            self.general.get("routine_learning", {})
        )
        self.container.routine_learning_store = SQLiteRoutineLearningStore(
            database_file, self.container.routine_learning_policy
        )
        self.container.contextual_routines = ContextualRoutineController(
            self.container.routine_learning_store,
            self.container.routine_learning_policy,
            blueprint_root=os.environ.get("JARVIS_BLUEPRINT_ROOT"),
            clock=clock,
        )
        self.container.stewardship_policy = StewardshipPolicy.from_config(
            self.general.get("stewardship", {})
        )
        self.container.stewardship_store = SQLiteStewardshipStore(
            database_file, audit_limit=self.container.stewardship_policy.audit_limit
        )
        self.container.blueprint_planner = BlueprintPlanner(
            os.environ.get("JARVIS_BLUEPRINT_ROOT")
        )
        self.container.rss_policy = RSSPolicy.from_config(self.general.get("rss", {}))
        self.container.rss_intelligence = RSSIntelligence(self.container.rss_policy)
        self.container.conversation_context_messages = context_messages
        self.container.confirmed_action_audit_store = SQLiteConfirmedActionAuditStore(database_file)
        self.container.runtime_context_assembler = ContextAssembler((
            MemoryContextProvider(PolicyControlledMemoryRetriever(
                self.container.memory_store, ExplicitMemoryPolicy(),
                DeterministicMemoryRanker(), lambda: datetime.now(timezone.utc),
            )),
            KnowledgeContextProvider(PolicyControlledKnowledgeRetriever(
                self.container.knowledge_store, ExplicitKnowledgePolicy(),
                DeterministicKnowledgeRanker(),
            )),
        ))
        self.container.memory_writer = PolicyControlledMemoryWriter(
            self.container.memory_store, ExplicitMemoryPolicy(), MemoryRecordFactory(timestamp_factory=clock), clock
        )
        self.container.memory_manager = PolicyControlledMemoryManager(
            self.container.memory_store, ExplicitMemoryPolicy()
        )
        self.container.knowledge_writer = PolicyControlledKnowledgeWriter(
            self.container.knowledge_store, ExplicitKnowledgePolicy(), KnowledgeRecordFactory(timestamp_factory=clock), clock
        )
        self.container.explicit_data_console = ExplicitDataConsole(
            self.container.memory_writer, self.container.memory_manager,
            self.container.knowledge_writer, self.container.knowledge_store,
        )
        self.container.repeated_context_learner = RepeatedContextLearner(
            self.container.conversation_store,
            self.container.memory_store,
            self.container.memory_writer,
            RepeatedContextExtractor(self.container.openai),
            self.container.reflective_learning_manager,
        )
        self.container.natural_memory_controller = NaturalMemoryController(
            self.container.memory_store,
            self.container.memory_writer,
            self.container.conversation_store,
            self.container.repeated_context_learner,
            self.container.reflective_learning_manager,
            self.container.episodic_manager,
        )
        self.container.searxng_research = SearXNGResearchClient(
            self.container.hybrid_research_policy,
            self.container.logger,
        )
        self.container.current_information = CurrentInformationIntelligence(
            self.container.searxng_research,
            self.container.openai,
            self.container.current_information_policy,
            self.container.logger,
            official_fetcher=fetch_official_document,
        )
        self.container.research_provider = HybridResearchProvider(
            self.container.openai,
            self.container.searxng_research,
            self.container.hybrid_research_policy,
            self.container.ai_usage_ledger,
        )
        self.container.research_controller = ResearchController(
            self.container.research_policy,
            self.container.memory_store,
            self.container.memory_writer,
            self.container.ai_usage_ledger,
        )
        self.container.reflective_learning_manager.refresh()

        self.container.assistant = Assistant(
            openai=self.container.openai,
            context_builder=self.container.context_builder,
        )

        self.container.entity_resolver = EntityResolver(
            self.container.entity_registry
        )
        allowed_read_entities = frozenset(
            ha_config.get("allowed_read_entities", ())
        )
        resolver = EntityReferenceResolver(
            allowed_read_entities | frozenset(ha_config.get("action_policy", {}).get("allowed_entities", ())),
            ha_config.get("entity_aliases", {}),
        )
        self.container.read_only_assistant = create_read_only_assistant(
            self.container.openai,
            self.container.home_assistant,
            allowed_read_entities,
            resolver,
            persona,
            self.container.research_provider,
        )
        timeline_config = self.general.get("event_timeline", {})
        self._validate_timeline_config(timeline_config)
        self.container.timeline_store = InMemoryTimelineStore(timeline_config.get("max_events", 50))
        self.container.timeline_policy = EventTimelinePolicy(
            timeline_config.get("enabled", False),
            timeline_config.get("allowed_event_types", ()),
            timeline_config.get("allowed_entities", ()),
        )


    async def connect_services(self):
        """
        Connect external services.
        """

        entities = await self.container.home_assistant.connect()

        self.container.entity_registry.load(entities)

        catalog = await HomeAssistantCapabilityDiscovery(
            self.container.home_assistant
        ).discover()
        try:
            areas = await self.container.home_assistant.get_registry("config/area_registry/list")
            display = await self.container.home_assistant.get_registry("config/entity_registry/list_for_display")
            registry = display.get("entities", ())
            devices = await self.container.home_assistant.get_registry("config/device_registry/list")
        except Exception:
            areas, registry, devices = [], [], []
        try:
            floors = await self.container.home_assistant.get_registry(
                "config/floor_registry/list"
            )
        except Exception:
            floors = []
        action_config = self.general.get("home_assistant", {}).get("action_policy", {})
        ha_config = self.general["home_assistant"]
        allowed_reads = resolve_entities(
            catalog, ha_config.get("allowed_read_entities", ()), ha_config.get("allowed_read_domains", ()),
            ha_config.get("excluded_entities", ()), all_entities=ha_config.get("all_entities", False),
        )
        allowed_actions = resolve_entities(
            catalog, action_config.get("allowed_entities", ()), action_config.get("allowed_domains", ()),
            tuple(ha_config.get("excluded_entities", ())) + tuple(action_config.get("excluded_entities", ())),
            all_entities=action_config.get("all_entities", False),
        )
        allowed_services = resolve_device_services(
            catalog, action_config.get("all_device_services", False),
            tuple(action_config.get("confirm_required", ())) + tuple(action_config.get("high_impact", ())),
        )
        permitted = allowed_reads | allowed_actions
        names, area_members, groups = build_home_references(
            entities, areas, registry, devices, permitted
        )
        self.container.home_topology_assembler = HomeTopologyAssembler(
            areas,
            floors,
            registry,
            devices,
            allowed_reads,
            allowed_actions,
            groups,
            maximum_entities=(
                self.container.situational_policy.maximum_entities
            ),
        )
        floor_members = self.container.home_topology_assembler.floor_references
        self.container.read_only_assistant._allowed_entity_ids = allowed_reads
        reference_resolver = EntityReferenceResolver(
            permitted,
            ha_config.get("entity_aliases", {}),
            names,
            area_members,
            groups,
            floor_members,
        )
        self.container.read_only_assistant._resolver = reference_resolver
        self.container.adaptive_preferences.set_area_references(
            area_members,
            ha_config.get("area_aliases", {}),
        )
        self.container.contextual_routines.set_home_references(
            area_members,
            {
                item.get("entity_id"): item.get("attributes", {}).get("friendly_name", item.get("entity_id"))
                for item in entities if isinstance(item, dict) and item.get("entity_id")
            },
        )
        self.container.home_assistant_capability_context = HomeAssistantCapabilityContext(
            catalog,
            allowed_reads,
            allowed_actions,
            allowed_services,
            self.general["home_assistant"].get("entity_aliases", {}),
        )
        self.container.home_reference_context = {
            "friendly_names": tuple(sorted(names)[:500]),
            "areas": tuple(sorted(area_members)[:100]),
            "groups": tuple(sorted(groups)[:100]),
            "floors": tuple(sorted(floor_members)[:50]),
        }
        self.container.home_access_enrollment = HomeAccessEnrollment(
            os.environ.get("JARVIS_HOME_POLICY_PATH", str(self.container.config_loader.config_folder / "general.yaml")), catalog
        )
        self.container.home_assistant_action_gateway = ConfirmedHomeAssistantActionGateway(
            HomeAssistantCapabilityGateway(catalog),
            HomeAssistantRiskPolicy(
                action_config.get("confirm_required", ()),
                action_config.get("high_impact", ()),
                allowed_actions,
                allowed_services,
            ),
            PendingActionStore(),
            self.container.home_assistant,
            self.container.confirmed_action_audit_store,
        )
        self.container.read_only_assistant.set_action_gateway(
            self.container.home_assistant_action_gateway
        )
        self.container.proactive_manager.set_action_gateway(
            self.container.home_assistant_action_gateway
        )
        self.container.situational_intelligence = (
            WholeHomeSituationalIntelligence(
                self.container.home_assistant,
                self.container.home_topology_assembler,
                self.container.timeline_store,
                self.container.home_assistant_action_gateway,
                self.container.situational_policy,
            )
        )
        self.container.compound_orchestration = CompoundHomeOrchestrator(
            self.container.home_assistant,
            self.container.home_topology_assembler,
            self.container.home_assistant_action_gateway,
            self.container.compound_orchestration_policy,
        )
        self.container.stewardship = StewardshipController(
            self.container.home_assistant,
            self.container.home_topology_assembler,
            self.container.home_assistant_action_gateway,
            self.container.stewardship_store,
            self.container.stewardship_policy,
        )
        self.container.contextual_goals = ContextualGoalManager(
            self.container.knowledge_store,
            self.container.compound_orchestration,
        )
        self.container.personality_manager = PersonalityManager(
            self.container.knowledge_store,
            default_profile=self.container.default_personality,
        )
        self.container.personality_presenter = PersonalityPresenter(
            self.container.personality_manager
        )
        self.container.proactive_allowed_entities = allowed_reads
        profile = getattr(self.container, "household_profile", None)
        self.container.household_calendar = (
            HouseholdCalendar(profile, self.container.home_assistant, allowed_reads)
            if profile is not None else None
        )
        self.container.household_stay = HouseholdStay(self.container.home_assistant, profile) if profile is not None else None
        self.container.weather_intelligence = LocalWeatherIntelligence(
            self.container.home_assistant,
            self.container.entity_registry,
            allowed_reads,
        )
        travel_config = self.general.get("travel_calendar", {})
        self.container.travel_calendar_intelligence = TravelCalendarIntelligence(
            self.container.home_assistant,
            self.container.entity_registry,
            allowed_reads,
            entity_id=travel_config.get("entity_id", "calendar.jarvis_travels"),
            lookahead_days=travel_config.get("lookahead_days", 180),
            reasoning=self.container.local_reasoning_provider,
        )
        if profile is not None and getattr(profile, '_source_path', None):
            from jarvis.personal_reminders import PersonalReminders, IsolatedReminderDelivery
            from jarvis.planning_preparation import PlanningPreparation
            self.container.personal_reminders = PersonalReminders(
                profile, profile._source_path.with_name('personal_reminders.json'),
                IsolatedReminderDelivery(self.container.home_assistant))
            self.container.planning_preparation = PlanningPreparation(
                profile, self.container.home_assistant, self.container.entity_registry, allowed_reads,
                reminders=self.container.personal_reminders,
                travel=self.container.travel_calendar_intelligence)
            from jarvis.household_thinking import HouseholdThinking
            self.container.household_thinking = HouseholdThinking(profile,self.container.home_assistant,
                allowed_reads,self.container.local_reasoning_provider,
                weather=self.container.planning_preparation.weather,reminders=self.container.personal_reminders)
            from jarvis.companion import create_companion
            self.container.companion = create_companion(self.container)
            if self.container.companion is not None:
                self.container.companion.start()
            self.container.personal_reminder_task = asyncio.create_task(self.container.personal_reminders.run())
        timeline_config = self.general.get("event_timeline", {})
        if (
            self.container.timeline_policy.enabled
            and not timeline_config.get("allowed_entities")
        ):
            self.container.timeline_policy.authorize_permitted_entities(
                allowed_reads
            )
        if self.container.timeline_policy.enabled:
            ha_config = self.general["home_assistant"]
            self.container.timeline_client = HomeAssistantClient(
                ha_config["url"], ha_config["token"], self.container.logger
            )
            self.container.timeline_subscriber = HomeAssistantEventSubscriber(
                self.container.timeline_client,
                self.container.timeline_policy,
                self.container.timeline_store,
                observers=(self.container.contextual_routines.observe_event,),
            )
            self.container.timeline_task = asyncio.create_task(
                self.container.timeline_subscriber.run()
            )
        if self.container.proactive_policy.enabled:
            self.container.proactive_client = HomeAssistantClient(
                ha_config["url"], ha_config["token"], self.container.logger
            )
            self.container.proactive_task = asyncio.create_task(
                self._run_proactive_loop()
            )
        if self.container.stewardship_policy.enabled:
            self.container.stewardship_task = asyncio.create_task(
                self._run_stewardship_loop()
            )

        self.container.logger.info(
            f"Loaded {self.container.entity_registry.count()} entities into registry."
        )
        self.container.logger.info(
            f"Home policy ready: {len(allowed_reads)} read entities, {len(allowed_actions)} action entities."
        )

    async def startup_checks(self):
        """
        Run startup verification checks.
        """

        capabilities = self.container.home_assistant_capability_context.as_context()
        self.container.logger.info(
            f"Home Assistant ready with {self.container.entity_registry.count()} discovered entities, "
            f"{len(capabilities['read_entities'])} effective allowed reads, and "
            f"{len(capabilities['action_entities'])} effective allowed action entities."
        )
        self.container.logger.info(
            "Home policy source is the configured durable policy file; bridge runtime is ready."
        )

        self.container.logger.info("Provider startup checks are connectivity-only.")
        # Calendar validation also applies on direct connections without a recovery task.
        import json
        from pathlib import Path
        try:
            options = json.loads(Path('/data/options.json').read_bytes())
            self.container.calendar_line_check = options.get('calendar_line_check', True) is True
        except FileNotFoundError:
            self.container.calendar_line_check = True
        except (OSError, ValueError, AttributeError):
            self.container.calendar_line_check = False
        local_provider = self.container.local_reasoning_provider
        if local_provider is not None:
            policy = getattr(local_provider, "policy", None)
            primary = getattr(policy, "assistant_profile", None) == "qwen9b_primary_v10"
            if primary and (policy.token or policy.url.rstrip("/").endswith(":10550")):
                if getattr(self.container, "recovery_task", None) is None:
                    coordinator = getattr(getattr(self.container, "companion", None), "coordinator", None)
                    recovery = ObservedRecovery(local_provider, self.container.proactive_store,
                                             slots=getattr(coordinator, "inference_slots", None))
                    local_provider.recovery_slots = recovery.slots
                    self.container.local_recovery = recovery
                    local_provider._supervised_recovery = True
                    self.container.recovery_task = asyncio.create_task(recovery.watch(self.container))
            elif primary:
                # The bridge starts after this bounded local check. Avoid racing its
                # first request against the model load. No user query is replayed.
                await asyncio.to_thread(local_provider.warm)
            else:
                asyncio.create_task(asyncio.to_thread(local_provider.warm))

    async def handle_request(
        self,
        text: str,
        conversation_id: str | None = None,
        *,
        voice_mode: bool = False,
        source_id: str | None = None,
    ) -> dict[str, object]:
        """Route one user request through the configured safe assistant slice."""

        profile = getattr(self.container, "household_profile", None)
        from jarvis.companion_agent import coded_backend_only
        if coded_backend_only.get():profile = None
        if profile is not None:
            if hasattr(profile,'_source_path') and hasattr(getattr(self.container,'home_assistant',None),'get_calendar_events'):
                from jarvis.household_planner import get_planner
                planner=get_planner(self.container)
                from jarvis.calendar_conversation import CalendarConversation
                dialogue=getattr(self.container,'calendar_conversation',None)
                if dialogue is None:
                    dialogue=CalendarConversation(planner,getattr(self.container,'local_reasoning_provider',None))
                    self.container.calendar_conversation=dialogue
                preparation=getattr(self.container,'event_preparation',None)
                prior=getattr(preparation,'sessions',{}).get(str(conversation_id))
                if prior and (prior['expires']<=preparation.clock() or
                              not preparation.scope_valid(prior,conversation_id,preparation.allowed)):
                    prior=None
                calendar_result=await dialogue.handle(text,conversation_id,source_id,prior)
                if calendar_result is not None:
                    for name in (() if calendar_result.get('calendar_read') else ('event_preparation','connected_understanding','household_thinking','planning_preparation','household_briefing','household_dialogue','household_reasoning')):
                        previous=getattr(self.container,name,None)
                        if previous is not None:previous.clear(conversation_id)
                    if calendar_result.get('calendar_read') and calendar_result.get('subject'):
                        from jarvis.household_reasoning import HouseholdReasoning
                        reasoning=getattr(self.container,'household_reasoning',None)
                        if reasoning is None:
                            reasoning=HouseholdReasoning(profile,getattr(self.container,'local_reasoning_provider',None));self.container.household_reasoning=reasoning
                        person=next((p for p in profile._data['members'] if p['id']==calendar_result['subject']),None)
                        if person:reasoning.resolve('Tell me about '+person['preferred_name'],conversation_id)
                    edits=getattr(profile,'_edits',None)
                    if edits is not None:edits.observe_turn('calendar appointment conversation',conversation_id)
                    return calendar_result
            if hasattr(profile,'_data'):
                from jarvis import household_activities as activities
                if activities.is_request(text):
                    activity_result=activities.view(text,profile)
                    if activity_result is None:
                        activity_result=await asyncio.to_thread(profile.edit_request,text,conversation_id)
                    else:profile._edits.observe_turn('activity profile read-only question',conversation_id)
                    for name in ('event_preparation','connected_understanding','household_thinking','planning_preparation','household_briefing','household_dialogue','household_reasoning'):
                        prior=getattr(self.container,name,None)
                        if prior is not None:prior.clear(conversation_id)
                    return activity_result
            if hasattr(profile, '_data') and getattr(self.container, 'home_assistant', None) is not None:
                from jarvis.event_preparation import EventPreparation
                event_preparation = getattr(self.container, 'event_preparation', None)
                if event_preparation is None:
                    event_preparation = EventPreparation(profile, self.container.home_assistant,
                        getattr(self.container, 'proactive_allowed_entities', ()),
                        getattr(self.container, 'local_reasoning_provider', None))
                    self.container.event_preparation = event_preparation
                event_result = await event_preparation.handle(text, conversation_id)
                if event_result is not None:
                    for name in ('connected_understanding','household_thinking','planning_preparation','household_briefing','household_dialogue','household_reasoning'):
                        prior = getattr(self.container, name, None)
                        if prior is not None: prior.clear(conversation_id)
                    edits = getattr(profile, '_edits', None)
                    if edits is not None: edits.observe_turn('event preparation read-only question', conversation_id)
                    if event_result.get('status') in ('success','clarification_required') and event_result.get('subject'):
                        from jarvis.household_reasoning import HouseholdReasoning
                        reasoning = getattr(self.container, 'household_reasoning', None)
                        if reasoning is None:
                            reasoning = HouseholdReasoning(profile, getattr(self.container, 'local_reasoning_provider', None))
                            self.container.household_reasoning = reasoning
                        person = next((p for p in profile._data['members'] if p['id'] == event_result['subject']), None)
                        if person: reasoning.resolve('Tell me about '+person['preferred_name'], conversation_id)
                    return event_result
            if hasattr(profile, '_data'):
                from jarvis.connected_understanding import ConnectedUnderstanding
                connected = getattr(self.container, 'connected_understanding', None)
                if connected is None:
                    preparation = getattr(self.container, 'planning_preparation', None)
                    research = getattr(self.container, 'research_controller', None)
                    store = getattr(self.container, 'conversation_store', None)
                    public_enabled = (lambda key: research.enabled(store.normalize_conversation_id(key))) if research is not None and store is not None else None
                    connected = ConnectedUnderstanding(profile, getattr(self.container, 'local_reasoning_provider', None),
                        getattr(self.container, 'home_assistant', None), getattr(self.container, 'entity_registry', None),
                        getattr(self.container, 'proactive_allowed_entities', ()), weather=getattr(preparation, 'weather', None),
                        weather_evidence=getattr(preparation, 'weather_evidence', None),
                        travel=getattr(self.container, 'travel_calendar_intelligence', None), public=getattr(self.container, 'current_information', None),
                        public_enabled=public_enabled)
                    self.container.connected_understanding = connected
                connected_result = await connected.handle(text, conversation_id)
                if connected_result is not None:
                    for name in ('household_thinking','planning_preparation','household_briefing','household_dialogue'):
                        prior = getattr(self.container, name, None)
                        if prior is not None: prior.clear(conversation_id)
                    from jarvis.household_reasoning import HouseholdReasoning
                    reasoning = getattr(self.container, 'household_reasoning', None)
                    if reasoning is None:
                        reasoning = HouseholdReasoning(profile, getattr(self.container, 'local_reasoning_provider', None))
                        self.container.household_reasoning = reasoning
                    reasoning.clear(conversation_id)
                    subject = connected_result.get('subject')
                    person = next((p for p in profile._data['members'] if p['id'] == subject), None)
                    if connected_result.get('status') == 'success' and person:
                        reasoning.resolve('Tell me about '+person['preferred_name'], conversation_id)
                    edits = getattr(profile, '_edits', None)
                    if edits is not None: edits.observe_turn('connected read-only question', conversation_id)
                    return connected_result
            if hasattr(profile, '_data'):
                from jarvis.household_understanding import HouseholdUnderstanding
                understanding = getattr(self.container, 'household_understanding', None)
                if understanding is None:
                    understanding = HouseholdUnderstanding(profile)
                    self.container.household_understanding = understanding
                text, understood = understanding.process(text, conversation_id)
                if understood is not None:
                    thinking = getattr(self.container, 'household_thinking', None)
                    if thinking is not None: thinking.clear(conversation_id)
                    preparation = getattr(self.container, 'planning_preparation', None)
                    if preparation is not None: preparation.clear(conversation_id)
                    reminders = getattr(self.container, 'personal_reminders', None)
                    if reminders is not None: reminders.clear(conversation_id)
                    edits = getattr(profile, '_edits', None)
                    if edits is not None: edits.observe_turn('question clarification', conversation_id)
                    return understood
                from jarvis.household_reasoning import HouseholdReasoning
                from jarvis.household_speaker import shared_knowledge_enabled
                if shared_knowledge_enabled(profile._data):
                    household_reasoning = getattr(self.container, 'household_reasoning', None)
                    if household_reasoning is None:
                        household_reasoning = HouseholdReasoning(profile, getattr(self.container, 'local_reasoning_provider', None))
                        self.container.household_reasoning = household_reasoning
                    text, clarification = household_reasoning.resolve(text, conversation_id)
                    if clarification is not None:
                        edits = getattr(profile, '_edits', None)
                        if edits is not None: edits.observe_turn('household question clarification', conversation_id)
                        return clarification
                    # A next-birthday question can contain "on", which the
                    # legacy calendar gate treats as an event request. Resolve
                    # this explicit profile calculation before that older gate.
                    if household_reasoning.compound(text) or household_reasoning.next_birthday(text):
                        combined = await household_reasoning.handle(text, conversation_id,
                            calendar=getattr(self.container, 'household_thinking', None))
                        if combined is not None:
                            edits = getattr(profile, '_edits', None)
                            if edits is not None: edits.observe_turn('combined household question', conversation_id)
                            return combined
            reminders = getattr(self.container, 'personal_reminders', None)
            if reminders is not None:
                reminder_result = reminders.handle(text, conversation_id)
                if reminder_result is not None:
                    thinking = getattr(self.container, 'household_thinking', None)
                    if thinking is not None: thinking.clear(conversation_id)
                    preparation = getattr(self.container, 'planning_preparation', None)
                    if preparation is not None: preparation.clear(conversation_id)
                    edits = getattr(profile, '_edits', None)
                    if edits is not None: edits.observe_turn('reminder request', conversation_id)
                    briefing = getattr(self.container, 'household_briefing', None)
                    if briefing is not None: briefing.clear(conversation_id)
                    return reminder_result
            edits = getattr(profile, '_edits', None)
            if edits is not None:
                edits.observe_turn(text, conversation_id)
            from jarvis.household_memory import memory_question
            memory_result = memory_question(text, profile)
            if memory_result is not None:
                thinking = getattr(self.container, 'household_thinking', None)
                if thinking is not None: thinking.clear(conversation_id)
                preparation = getattr(self.container, 'planning_preparation', None)
                if preparation is not None: preparation.clear(conversation_id)
                briefing = getattr(self.container, 'household_briefing', None)
                if briefing is not None: briefing.clear(conversation_id)
                return memory_result
            client = getattr(self.container, 'home_assistant', None)
            thinking = getattr(self.container, 'household_thinking', None)
            if thinking is not None:
                thought = await thinking.handle(text, conversation_id)
                if thought is not None:
                    preparation = getattr(self.container, 'planning_preparation', None)
                    if preparation is not None: preparation.clear(conversation_id)
                    briefing = getattr(self.container, 'household_briefing', None)
                    if briefing is not None: briefing.clear(conversation_id)
                    return thought
            preparation = getattr(self.container, 'planning_preparation', None)
            if preparation is not None:
                prepared = await preparation.handle(text, conversation_id)
                if prepared is not None:
                    return prepared
            if client is not None and hasattr(profile, '_data'):
                from jarvis.household_briefing import HouseholdBriefing
                briefing = getattr(self.container, 'household_briefing', None)
                if briefing is None:
                    briefing = HouseholdBriefing(profile, client, getattr(self.container, 'proactive_allowed_entities', ()),
                                                reminders=getattr(self.container, 'personal_reminders', None))
                    self.container.household_briefing = briefing
                brief_result = await briefing.handle(text, conversation_id)
                if brief_result is not None:
                    return brief_result
            from jarvis.household_speaker import resolve_question, travel_subject, employment_answer, birthday_answer
            text, speaker_result = resolve_question(text, getattr(profile, '_data', {}))
            if speaker_result is not None:
                return speaker_result
            fact = employment_answer(text, getattr(profile, '_data', {})) or birthday_answer(text, getattr(profile, '_data', {}))
            if fact is not None:
                return fact
            calendar = getattr(self.container, 'household_calendar', None)
            if calendar is not None and hasattr(calendar, 'handle_shared_owner'):
                personal_calendar = await calendar.handle_shared_owner(text)
                if personal_calendar is not None:
                    return personal_calendar
            today = getattr(self.container, 'household_today_dialogue', None)
            client = getattr(self.container, 'home_assistant', None)
            if today is None and client is not None:
                from jarvis.household_planning import HouseholdConversation
                today = HouseholdConversation(client.get_household_today, getattr(self.container, 'local_reasoning_provider', None))
                self.container.household_today_dialogue = today
            if today is not None:
                today_result = await today.handle(text, conversation_id)
                if today_result is not None:
                    previous = getattr(self.container, 'household_dialogue', None)
                    if previous is not None:
                        previous.clear(conversation_id)
                    return today_result
            identity = profile.identity_answer(text)
            if identity is not None:
                return identity
            edit_result = await asyncio.to_thread(profile.edit_request, text, conversation_id)
            if edit_result is not None:
                previous = getattr(self.container, 'household_dialogue', None)
                if previous is not None:
                    previous.clear(conversation_id)
                return edit_result
            routine_result = profile.routine_answer(text)
            if routine_result is not None:
                dialogue = getattr(self.container, 'household_dialogue', None)
                if dialogue is not None:
                    dialogue.clear(conversation_id)
                return routine_result
            calendar = getattr(self.container, "household_calendar", None)
            stay = getattr(self.container, 'household_stay', None)
            if stay is not None:
                stay_result = await stay.handle(text, conversation_id)
                if stay_result is not None:
                    previous = getattr(self.container, 'household_dialogue', None)
                    if previous is not None:
                        previous.clear(conversation_id)
                    return stay_result
            if calendar is not None:
                calendar_result = await calendar.handle(text)
                if calendar_result is not None:
                    previous = getattr(self.container, 'household_dialogue', None)
                    if previous is not None:
                        previous.clear(conversation_id)
                    return calendar_result
            # Preserve the established travel route before sticky household
            # dialogue. Results stay outside global household history/cache.
            approval = profile._data.get('sharing_policy', {}).get('additional_category_approval', {})
            travel = getattr(self.container, 'travel_calendar_intelligence', None)
            if travel is not None and approval.get('source') and approval.get('recorded_on') and 'benny_travel_details' in approval.get('categories', []):
                travel_text, travel_missing = travel_subject(text, getattr(profile, '_data', {}))
                if travel_missing is not None:
                    return travel_missing
                travel_result = await travel.handle(travel_text, conversation_id=conversation_id)
                if travel_result is not None:
                    previous = getattr(self.container, 'household_dialogue', None)
                    if previous is not None:
                        previous.clear(conversation_id)
                    return {**travel_result, 'cacheable': False}
            household_reasoning = getattr(self.container, 'household_reasoning', None)
            if household_reasoning is not None:
                reasoned = await household_reasoning.handle(text, conversation_id,
                    calendar=getattr(self.container, 'household_thinking', None))
                if reasoned is not None:
                    previous = getattr(self.container, 'household_dialogue', None)
                    if previous is not None: previous.clear(conversation_id)
                    return reasoned
            dialogue = getattr(self.container, "household_dialogue", None)
            if dialogue is None:
                dialogue = HouseholdDialogue(profile, self.container.local_reasoning_provider)
                self.container.household_dialogue = dialogue
            household_result = await asyncio.to_thread(dialogue.handle, text, conversation_id)
            if household_result is not None:
                return household_result

        started = time.monotonic()
        lock_key = self.container.conversation_store.normalize_conversation_id(
            conversation_id
        )
        route = self.container.efficient_intelligence.classify(text)
        response_plan = self.container.adaptive_intelligence.plan(
            text,
            route=route,
            voice_mode=voice_mode,
            metrics=self.container.efficient_intelligence.metrics(),
        )
        request_lock = (
            asyncio.Lock()
            if route in {"general_reasoning", "current_information"} and not lock_key.startswith("jarvis-voice-v3:")
            else self._request_locks.setdefault(lock_key, asyncio.Lock())
        )
        async with request_lock:
            result = await self._handle_request(
                text, conversation_id, voice_mode, source_id, response_plan
            )
            identifier = self.container.conversation_store.normalize_conversation_id(
                conversation_id
            )
            if " ".join(text.casefold().strip(" .?!").split()) == "clear conversation history":
                self.container.conversation_store.clear()
                self.container.adaptive_intelligence.clear()
                self.container.travel_calendar_intelligence.clear_context()
            if " ".join(text.casefold().strip(" .?!").split()) in {
                "clear my recent conversations", "clear recent conversations",
                "forget my recent conversations",
            }:
                self.container.travel_calendar_intelligence.clear_context()
            if not self.container.episodic_manager.is_command(text):
                self.container.episodic_manager.observe(identifier)
            presented = self.container.personality_presenter.present(
                {**result, "voice_sentence_limit": response_plan.voice_sentence_limit,
                 "response_plan": response_plan.tier},
                text,
                identifier,
                voice_mode=voice_mode,
            )
            self.container.logger.info(
                "Request completed in "
                f"{round((time.monotonic() - started) * 1000)}ms "
                f"(status={presented.get('status')}, "
                f"provider={presented.get('provider', 'deterministic')}, "
                f"voice={voice_mode})"
            )
            return presented

    async def _handle_request(
        self,
        text: str,
        conversation_id: str | None,
        voice_mode: bool,
        source_id: str | None,
        response_plan,
    ) -> dict[str, object]:
        conversation_store = self.container.conversation_store
        identifier = conversation_store.normalize_conversation_id(conversation_id)
        user_message = conversation_store.add_message(identifier, "user", text)
        self.container.read_only_assistant.activate_conversation(identifier)

        household_profile = getattr(self.container, "household_profile", None)
        identity_result = household_profile.identity_answer(text) if household_profile else None
        if identity_result is not None:
            conversation_store.add_message(identifier, "assistant", self._user_message(identity_result))
            return identity_result

        personality_result = self.container.personality_manager.handle(
            text, identifier
        )
        if personality_result is not None:
            conversation_store.add_message(
                identifier, "assistant", self._user_message(personality_result)
            )
            return personality_result
        # Resolve narrowly gated personal calendar questions before broad
        # memory/goal/routine controllers can interpret "When am I going...".
        travel_result = await self.container.travel_calendar_intelligence.handle(text, conversation_id=identifier)
        if travel_result is not None:
            travel_result["cacheable"] = False
            conversation_store.add_message(
                identifier, "assistant", self._user_message(travel_result)
            )
            return travel_result
        blueprint_result = self.container.blueprint_planner.handle(text, identifier)
        if blueprint_result is not None:
            conversation_store.add_message(identifier, "assistant", self._user_message(blueprint_result))
            return blueprint_result
        research_control = self.container.research_controller.handle(text, identifier)
        if research_control is not None:
            conversation_store.add_message(
                identifier, "assistant", self._user_message(research_control)
            )
            return research_control
        goal_management = self.container.contextual_goals.manage(text, identifier)
        if goal_management is not None:
            conversation_store.add_message(
                identifier, "assistant", self._user_message(goal_management)
            )
            return goal_management
        routine_result = self.container.contextual_routines.handle(text, identifier)
        if routine_result is not None:
            conversation_store.add_message(identifier, "assistant", self._user_message(routine_result))
            return routine_result
        situational_checked = False
        if self.container.situational_intelligence.is_temperature_question(text):
            situational_checked = True
            temperature_result = await self.container.situational_intelligence.handle(
                text,
                identifier,
                voice_mode=voice_mode,
                source_id=source_id,
            )
            if temperature_result is not None:
                conversation_store.add_message(
                    identifier,
                    "assistant",
                    self._user_message(temperature_result),
                )
                return temperature_result
        adaptive_result = self.container.adaptive_preferences.handle(text, identifier)
        if adaptive_result is not None:
            normalized_learning = " ".join(text.casefold().strip(" .?!").split())
            if normalized_learning in {
                "what have you learned", "what have you learned about me"
            }:
                natural_result = self.container.natural_memory_controller.handle(
                    text, identifier
                )
                if natural_result is not None:
                    adaptive_result = dict(adaptive_result)
                    adaptive_result["message"] = (
                        self._user_message(natural_result).rstrip(". ")
                        + ". "
                        + self._user_message(adaptive_result)
                    )
            conversation_store.add_message(identifier, "assistant", self._user_message(adaptive_result))
            return adaptive_result
        natural_result = self.container.natural_memory_controller.handle(text, identifier)
        if natural_result is not None:
            conversation_store.add_message(identifier, "assistant", self._user_message(natural_result))
            return natural_result
        stewardship_result = await self.container.stewardship.handle(text, identifier)
        if stewardship_result is not None:
            conversation_store.add_message(identifier, "assistant", self._user_message(stewardship_result))
            return stewardship_result
        weather_result = await self.container.weather_intelligence.handle(text)
        if weather_result is not None:
            conversation_store.add_message(
                identifier, "assistant", self._user_message(weather_result)
            )
            return weather_result
        local_fact_result = self.container.local_facts.handle(text)
        if local_fact_result is not None:
            conversation_store.add_message(
                identifier, "assistant", self._user_message(local_fact_result)
            )
            return local_fact_result
        current_result = await self.container.current_information.handle(
            text, voice_mode=voice_mode
        )
        if current_result is not None and not current_result.get("fallback_reason"):
            self.container.research_controller.record(identifier, current_result)
            conversation_store.add_message(
                identifier, "assistant", self._user_message(current_result)
            )
            if current_result.get("sources") and not voice_mode:
                current_result = dict(current_result)
                current_result["message"] = (
                    str(current_result.get("message", "")).rstrip()
                    + "\n\nSources:\n"
                    + "\n".join(
                        f"- {source['title']} — {source['url']}"
                        for source in current_result["sources"]
                    )
                )
            return current_result
        rss_result = self.container.rss_intelligence.handle(
            text, identifier, voice_mode=voice_mode
        )
        if rss_result is not None:
            conversation_store.add_message(identifier, "assistant", self._user_message(rss_result))
            return rss_result
        home_result = self._handle_home_access_command(text)
        if home_result is not None:
            conversation_store.add_message(identifier, "assistant", self._user_message(home_result))
            return home_result
        management_result = self.container.explicit_data_console.handle(text)
        if management_result is not None:
            conversation_store.add_message(identifier, "assistant", self._user_message(management_result))
            return management_result
        self._refresh_proactive()
        proactive_result = await self.container.proactive_controller.handle(
            text, identifier
        )
        if proactive_result is not None:
            conversation_store.add_message(
                identifier, "assistant", self._user_message(proactive_result)
            )
            return proactive_result
        goal_result = await self.container.contextual_goals.handle(
            text, identifier
        )
        if goal_result is not None:
            conversation_store.add_message(
                identifier, "assistant", self._user_message(goal_result)
            )
            return goal_result
        compound_result = await self.container.compound_orchestration.handle(
            text, identifier
        )
        if compound_result is not None:
            conversation_store.add_message(
                identifier,
                "assistant",
                self._user_message(compound_result),
            )
            return compound_result
        situational_result = None
        if not situational_checked:
            situational_result = await self.container.situational_intelligence.handle(
                text,
                identifier,
                voice_mode=voice_mode,
                source_id=source_id,
            )
        if situational_result is not None:
            conversation_store.add_message(
                identifier,
                "assistant",
                self._user_message(situational_result),
            )
            return situational_result
        if not hasattr(self.container, "read_only_assistant"):
            return {"status": "not_supported", "message": "Assistant runtime is unavailable."}
        promotion_result = self.container.repeated_context_learner.observe(user_message)
        if promotion_result is not None:
            conversation_store.add_message(identifier, "assistant", self._user_message(promotion_result))
            return promotion_result
        request_context = RequestContext(Request(text))
        self.container.reflective_learning_manager.refresh()
        package = self.container.runtime_context_assembler.assemble(request_context)
        history = conversation_store.history(
            identifier,
            self.container.conversation_context_messages,
        )
        context = {
            "memory": self._context_items(
                package.memory,
                episode_limit=self.container.episodic_policy.context_limit,
            ),
            "knowledge": self._context_items(package.knowledge),
            "conversation": tuple(message.to_openai() for message in history[:-1]),
            "conversation_id": identifier,
            "interaction": {"voice": voice_mode, "response_plan": response_plan.context()},
            "personality": self.container.personality_manager.profile().context(),
            "research": self.container.research_policy.context(
                self.container.research_controller.enabled(identifier)
            ),
            "reflection": self.container.reflective_learning_manager.context_for(
                text, self.container.reflection_context_limit
            ),
            "approved_preferences": self.container.adaptive_preferences.context(),
            "approved_routines": tuple(
                item.description for item in self.container.routine_learning_store.list("approved")
            ),
            "proactive": self.container.proactive_manager.context_for(text),
            "home_assistant": self.container.home_assistant_capability_context.as_context(),
        }
        context["home_assistant"]["references"] = (
            self.container.efficient_intelligence.context_for(
                text, self.container.home_reference_context
            )
        )
        if identifier.startswith("jarvis-voice-v3:"):
            from jarvis.voice_turns import is_follow_up
            # Explicit new questions do not inherit unrelated model answers.
            # Follow-ups receive the last completed exchange, never a cue.
            history = history[-3:] if is_follow_up(text) else history[-1:]
        context["home_assistant"]["situational"] = (
            self.container.situational_intelligence.context(identifier)
        )
        context["conversation_subject"] = (
            self.container.adaptive_intelligence.subject_context(text, identifier)
        )
        if identifier.startswith("jarvis-voice-v3:"):
            context["conversation_subject"] = {"subject": "", "is_follow_up": is_follow_up(text), "instruction": ""}
        if (
            self.container.local_knowledge_router is not None
            and self.container.local_knowledge_router.requires_live_research(text)
            and self.container.research_controller.enabled(identifier)
        ):
            research_result = await asyncio.to_thread(
                self.container.research_provider.answer,
                text,
                context,
                force_search=True,
            )
            self.container.research_controller.record(identifier, research_result)
            message = self._user_message(research_result)
            if message:
                conversation_store.add_message(identifier, "assistant", message)
            if research_result.get("sources") and not voice_mode:
                research_result = dict(research_result)
                research_result["message"] = (
                    str(research_result.get("message", "")).rstrip()
                    + "\n\nSources:\n"
                    + "\n".join(
                        f"- {source['title']} — {source['url']}"
                        for source in research_result["sources"]
                    )
                )
            return research_result
        if self.container.local_knowledge_router is not None:
            # Only the local reasoning pass receives household knowledge.
            # Do not attach it to public research or cloud-capable tool proposals.
            local_context = dict(context)
            profile = getattr(self.container, 'household_profile', None)
            if profile is not None:
                local_context['household'] = profile.reasoning_context(text)
            local_result = await asyncio.to_thread(
                self.container.local_knowledge_router.handle,
                text,
                local_context,
                voice_mode=voice_mode,
                response_plan=response_plan,
            )
            if local_result is not None:
                message = self._user_message(local_result)
                if message:
                    conversation_store.add_message(identifier, "assistant", message)
                return local_result
        result = await self.container.read_only_assistant.handle(text, context)
        learned_suggestion = self.container.adaptive_preferences.observe_outcome(
            text, result, identifier
        )
        if learned_suggestion is not None:
            result = learned_suggestion
        if result.get("sources") and not voice_mode:
            result = dict(result)
            result["message"] = (
                str(result.get("message", "")).rstrip()
                + "\n\nSources:\n"
                + "\n".join(
                    f"- {source['title']} — {source['url']}"
                    for source in result["sources"]
                )
            )
        self.container.research_controller.record(identifier, result)
        message = self._user_message(result)
        if message:
            conversation_store.add_message(identifier, "assistant", message)
        return result

    def _refresh_proactive(self, states=None) -> None:
        """Refresh bounded suggestions from permitted runtime inputs."""
        if not self.container.proactive_policy.enabled:
            return
        available = (
            self.container.entity_registry.all()
            if states is None
            else states
        )
        permitted = tuple(
            state for state in available
            if (
                state.get("entity_id") if isinstance(state, dict)
                else getattr(state, "entity_id", None)
            ) in self.container.proactive_allowed_entities
        )
        events = self.container.timeline_store.retrieve(
            TimelineQuery(maximum_results=50)
        )
        extra = {}
        if states is not None:
            extra["lighting"] = None
            home = getattr(self.container, "situational_intelligence", None)
            if home and home.policy.enabled and getattr(self.container, "stewardship", None):
                try:
                    extra["lighting"]=self.container.stewardship.lighting_notice(
                        home,permitted,self.container.proactive_allowed_entities,
                        self.container.contextual_routines,self.container.adaptive_preferences)
                except Exception as error:
                    self.container.logger.warning(f"Skipped lighting suggestion: {type(error).__name__}")
        self.container.proactive_manager.refresh(
            states=permitted,
            timeline_events=events,
            reflections=self.container.reflective_learning_manager.records(),
            **extra,
        )

    async def _run_proactive_loop(self) -> None:
        """Periodically evaluate and deliver bounded Home Assistant suggestions."""
        client = self.container.proactive_client
        recovery_delay = 2
        while True:
            try:
                states = await client.connect()
                recovery_delay = 2
                while True:
                    self._refresh_proactive(states)
                    try:
                        await self.container.proactive_manager.review_windows(self.container,states)
                    except Exception as error:
                        self.container.logger.warning(f"Skipped window suggestion: {type(error).__name__}")
                    try:
                        await self.container.proactive_delivery.deliver(client)
                    except Exception as error:
                        self.container.logger.warning(
                            f"Proactive delivery failed safely: {error}"
                        )
                    await asyncio.sleep(
                        self.container.proactive_policy.scan_interval_seconds
                    )
                    states = await client.get_states()
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self.container.logger.warning(
                    f"Proactive connection unavailable; retrying in {recovery_delay}s: {error}"
                )
                await asyncio.sleep(recovery_delay)
                recovery_delay = min(60, recovery_delay * 2)

    async def _run_stewardship_loop(self) -> None:
        try:
            while True:
                await self.container.stewardship.reconcile()
                await asyncio.sleep(
                    self.container.stewardship_policy.reconciliation_seconds
                )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.container.logger.error(f"Stewardship reconciliation stopped safely: {error}")

    @staticmethod
    def _user_message(result: dict[str, object]) -> str:
        """Return a stable, safe console response for every runtime outcome."""
        explicit = str(result.get("message", "")).strip()
        if explicit:
            return explicit
        reason = str(result.get("reason_code", ""))
        forbidden = {
            "invalid_confirmation": "That confirmation is invalid or has expired. Please repeat the request to create a new confirmation.",
            "unknown_entity": "I cannot access that entity because Home Assistant has not exposed it to Jarvis. Please expose or enrol the entity and try again.",
            "unknown_service": "Home Assistant does not expose that service to Jarvis. Please check the integration and Jarvis service permissions.",
            "too_many_entities": "That request affects too many entities at once. Please narrow it to 20 or fewer devices.",
            "immediate_action_not_authorized": "That action requires authorization. Please review the Jarvis Home Assistant action policy.",
        }
        messages = {
            "success": "Action completed.",
            "clarification_required": "Please specify the exact configured entity you mean.",
            "not_supported": "That capability is not configured yet. Please check the Jarvis integration and add-on configuration.",
            "unavailable": "A required service is unavailable. Please check the Jarvis add-on log and the relevant Home Assistant integration.",
            "forbidden": forbidden.get(reason, "Home Assistant has not authorised that action. Please review the Jarvis entity and service permissions."),
            "requires_confirmation": "Confirmation is required before this action can run.",
        }
        return messages.get(str(result.get("status")), str(result.get("message", "Request could not be completed.")))

    @staticmethod
    def _context_items(section, *, episode_limit=None) -> tuple[dict[str, object], ...]:
        if section is None:
            return ()
        items = []
        episode_count = 0
        for match in section.matches:
            typed_value = getattr(
                match, "memory_type", getattr(match, "knowledge_type", "")
            )
            memory_type = str(getattr(typed_value, "value", typed_value))
            if memory_type in {"episodic", "conversation_summary"}:
                if episode_limit is not None and episode_count >= episode_limit:
                    continue
                episode_count += 1
            items.append({
                "content": match.content,
                "title": getattr(match, "title", None),
                "type": memory_type,
                "tags": match.tags,
                "score": match.retrieval_score,
            })
        return tuple(items)

    async def keep_running(self):
        """Run the first minimal interactive request loop."""

        self.console.print("[green]Jarvis is ready. Type 'quit' to exit.[/green]")
        while True:
            text = await asyncio.to_thread(input, "You: ")
            if text.strip().casefold() in {"quit", "exit"}:
                return
            if not text.strip():
                continue
            enrollment_result = self._handle_home_access_command(text)
            if enrollment_result is not None:
                self.console.print(f"Jarvis [{enrollment_result['status']}]: {enrollment_result.get('message', '')}")
                if enrollment_result.get("entities"):
                    self.console.print("Entities: " + ", ".join(enrollment_result["entities"]))
                if enrollment_result.get("services"):
                    self.console.print("Services: " + ", ".join(enrollment_result["services"]))
                continue
            management_result = self.container.explicit_data_console.handle(text)
            if management_result is not None:
                self.console.print(f"Jarvis [{management_result['status']}]: {management_result['message']}")
                if management_result.get("id"):
                    self.console.print(f"ID: {management_result['id']}")
                if management_result.get("token"):
                    command = management_result.get("confirmation_command", "memory confirm")
                    self.console.print(f"Confirm: {command} {management_result['token']}")
                continue
            if text.strip().casefold().startswith("timeline"):
                parts = text.strip().split(maxsplit=1)
                entity_id = parts[1] if len(parts) == 2 else None
                events = self.container.timeline_store.retrieve(TimelineQuery(entity_id=entity_id))
                if not events:
                    self.console.print("Jarvis [success]: No configured recent events are available.")
                else:
                    for event in events:
                        state = "" if event.state is None else f" → {event.state}"
                        self.console.print(f"{event.occurred_at.isoformat()} {event.entity_id}{state}")
                continue
            if text.strip().startswith("confirm "):
                token = text.strip().split(maxsplit=1)[1]
                pending = self._pending_action_payloads.pop(token, None)
                payload = None if pending is None else pending[1]
                try:
                    if payload is None:
                        result = {
                            "status": "forbidden",
                            "message": "Confirmation is invalid.",
                        }
                    elif payload.get("kind") == "compound_plan":
                        result = await self.container.compound_orchestration.confirm(
                            token, payload
                        )
                    elif payload.get("kind") == "stewardship_mode":
                        result = await self.container.stewardship.confirm(token, payload)
                    elif payload.get("kind") == "adaptive_preference":
                        result = self.container.adaptive_preferences.confirm(token, payload)
                    elif payload.get("kind") == "routine_automation":
                        result = self.container.contextual_routines.confirm(token, payload)
                    elif payload.get("kind") == "blueprint_install":
                        result = self.container.blueprint_planner.confirm(token, payload)
                    else:
                        result = await self.container.read_only_assistant.confirm_action(
                            token, payload
                        )
                except Exception:
                    result = {"status": "unavailable"}
                message = self._user_message(result)
                self.container.conversation_store.add_message("local-default", "assistant", message)
                self.console.print(f"Jarvis [{result['status']}]: {message}")
                continue
            result = await self.handle_request(text)
            if result.get("status") == "requires_confirmation":
                token = result.get("token")
                payload = result.pop("action_payload", None)
                if token and payload:
                    self._pending_action_payloads[token] = ("local-default", payload)
                    self.console.print(f"Confirm action: {result.get('summary', '')}. Type: confirm {token}")
                    continue
            self.console.print(f"Jarvis [{result['status']}]: {self._user_message(result)}")

    def _handle_home_access_command(self, text: str) -> dict[str, object] | None:
        """Handle explicit enrollment commands before the model request path."""
        parts = text.strip().split()
        if not parts or parts[0] != "home":
            return None
        enrollment = self.container.home_access_enrollment
        if len(parts) in {2, 3} and parts[1] == "discover":
            return enrollment.discover(parts[2] if len(parts) == 3 else None)
        if len(parts) == 4 and parts[1:3] == ["enroll", "read"]:
            return enrollment.enroll_read(parts[3])
        if len(parts) in {5, 6} and parts[1:3] == ["enroll", "action"]:
            return enrollment.enroll_action(parts[3], parts[4], parts[5] if len(parts) == 6 else "normal")
        if len(parts) == 4 and parts[1] == "alias":
            return enrollment.set_alias(parts[2], parts[3])
        if len(parts) == 2 and parts[1] == "review": return enrollment.review()
        if len(parts) == 3 and parts[1] == "exclude": return enrollment.exclude(parts[2])
        if len(parts) in {2, 3} and parts[1] == "audit":
            try:
                limit = 10 if len(parts) == 2 else int(parts[2])
                records = self.container.confirmed_action_audit_store.recent(limit)
            except ValueError:
                return {"status": "not_supported", "message": "Use: home audit [1-50]."}
            if not records:
                return {"status": "success", "message": "No device actions have been recorded."}
            entries = "; ".join(
                f"{record.occurred_at.isoformat(timespec='seconds')} {record.domain}.{record.service} "
                f"{', '.join(record.entity_ids)}: {record.outcome}"
                for record in records
            )
            return {"status": "success", "message": f"Recent device actions: {entries}"}
        return {"status":"not_supported","message":"Use: home discover [domain], home enroll read <entity>, home enroll action <entity> <service> [normal|high], home alias <name> <entity>, home review, home exclude <entity>, or home audit [1-50]."}

    def show_banner(self):
        """
        Display the startup banner.
        """

        title = (
            f"[bold cyan]{self.general['project']['name']}[/bold cyan]\n"
            "[white]AI-powered Home Assistant Companion[/white]"
        )

        panel = Panel(
            title,
            expand=False,
            border_style="cyan",
        )

        self.console.print()
        self.console.print(panel)
        self.console.print()

        self.console.print(
            f"[green]Version : {self.general['project']['version']}[/green]"
        )

        self.console.print(
            f"[yellow]Status  : {self.status}[/yellow]"
        )

        self.console.print()

    def say_goodbye(self, message):
        """
        Display a shutdown message.
        """

        self.console.print(f"[blue]{message}[/blue]")

    def get_status(self):
        """
        Return the current application status.
        """

        return self.status

    @staticmethod
    def _validate_home_assistant_policy(config: dict) -> None:
        """Reject malformed read/action authorization configuration at startup."""
        policy = config.get("action_policy", {})
        for name, values in {
            "allowed_read_entities": config.get("allowed_read_entities", ()),
            "allowed_read_domains": config.get("allowed_read_domains", ()),
            "excluded_entities": config.get("excluded_entities", ()),
            "confirm_required": policy.get("confirm_required", ()),
            "high_impact": policy.get("high_impact", ()),
            "allowed_entities": policy.get("allowed_entities", ()),
            "allowed_domains": policy.get("allowed_domains", ()),
            "action_excluded_entities": policy.get("excluded_entities", ()),
        }.items():
            if not isinstance(values, (list, tuple)) or any(
                not isinstance(value, str) or not value.strip() for value in values
            ):
                raise ValueError(f"home_assistant.{name} must be a list of non-empty strings.")
        for name, value in {
            "all_entities": config.get("all_entities", False),
            "action_policy.all_entities": policy.get("all_entities", False),
            "action_policy.all_device_services": policy.get("all_device_services", False),
        }.items():
            if not isinstance(value, bool):
                raise ValueError(f"home_assistant.{name} must be a boolean.")
        aliases = config.get("entity_aliases", {})
        if not isinstance(aliases, dict) or any(
            not isinstance(alias, str) or not alias.strip() or not isinstance(entity, str) or not entity.strip()
            for alias, entity in aliases.items()
        ):
            raise ValueError("home_assistant.entity_aliases must map non-empty strings to non-empty strings.")

    @staticmethod
    def _validate_timeline_config(config: dict) -> None:
        if not isinstance(config, dict) or not isinstance(config.get("enabled", False), bool):
            raise ValueError("event_timeline.enabled must be a boolean")
        for name in ("allowed_event_types", "allowed_entities"):
            values = config.get(name, ())
            if not isinstance(values, (list, tuple)) or any(not isinstance(value, str) or not value.strip() for value in values):
                raise ValueError(f"event_timeline.{name} must be a list of non-empty strings.")
        max_events = config.get("max_events", 50)
        if not isinstance(max_events, int) or isinstance(max_events, bool) or not 1 <= max_events <= 500:
            raise ValueError("event_timeline.max_events must be an integer between 1 and 500")
