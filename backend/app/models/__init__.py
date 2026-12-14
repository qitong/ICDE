from .base import Base
from .dataset import Dataset, DatasetFile, DatasetType
from .dataset_variable import DatasetVariable
from .lineage import DatasetLineage
from .project import Project
from .script import Script, ScriptRevision
from .chat import Conversation, ChatMessage, LLMSetting

# Ensure ORM lifecycle hooks for immutable script revisions & lineage version locking are registered
from ..services.script_revision_service import register_script_revision_orm_listeners

register_script_revision_orm_listeners()

__all__ = [
    "Base",
    "Dataset",
    "DatasetFile",
    "DatasetLineage",
    "DatasetType",
    "DatasetVariable",
    "Project",
    "Script",
    "ScriptRevision",
    "Conversation",
    "ChatMessage",
    "LLMSetting",
]
