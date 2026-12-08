"""Project knowledge engine: derived code knowledge plus curated providers."""
from core.intelligence.knowledge.project_knowledge import ProjectKnowledgeEngine, capabilities
from core.intelligence.knowledge.provider import InMemoryKnowledgeProvider, KnowledgeProvider
from core.intelligence.knowledge.views import AgentKnowledgeView, view_for

__all__ = [
    "AgentKnowledgeView",
    "InMemoryKnowledgeProvider",
    "KnowledgeProvider",
    "ProjectKnowledgeEngine",
    "capabilities",
    "view_for",
]