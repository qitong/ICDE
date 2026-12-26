"""LLM Service for managing multiple LLM providers."""

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
from typing import AsyncIterator, Dict, List, Optional, Type
from cryptography.fernet import Fernet
from sqlalchemy.orm import Session

from app.config import BASE_DIR
from app.harness.events import (
    classify_and_sanitize_chat_error,
    sanitize_diagnostic_message,
)
from app.models.chat import LLMSetting, Conversation, ChatMessage
from app.models.dataset import Dataset, DatasetFile
from app.models.reference import ReferenceDocument
from app.models.script import Script
from app.services.codebook_service import CodebookService
from app.services.reference_service import (
    ReferenceNotFoundInProjectError,
    format_citation_header,
    format_grounded_degraded_reference_reply,
    resolve_chat_reference_documents,
    retrieve_cited_clauses_for_chat,
)
from app.services.secret_scrubber import MAX_PAYLOAD_BYTES, SecretScrubber
from app.schemas.chat import (
    ChatContext,
    FileContext,
    MentionRef,
    ProviderConfig,
)
from app.services.llm_providers import (
    BaseLLMProvider,
    OpenAIProvider,
    ClaudeProvider,
    GeminiProvider,
    KimiProvider,
    LLMResponse,
)
from app.services.llm_providers.base import LLMMessage
from app.services.llm_url_guard import validate_llm_base_url

logger = logging.getLogger(__name__)

# Default persistent secret key file path when LLM_ENCRYPTION_KEY env var is not set
SECRET_KEY_FILE: Path = BASE_DIR / ".icde_secret_key"


def get_or_create_encryption_key(secret_key_file: Optional[Path] = None) -> bytes:
    """Resolve the Fernet encryption key from env or a persistent 0o600 local key file."""
    env_key = os.environ.get("LLM_ENCRYPTION_KEY", "").strip()
    if env_key:
        return env_key.encode()

    if secret_key_file is not None:
        key_path = Path(secret_key_file)
    elif os.environ.get("LLM_SECRET_KEY_FILE"):
        key_path = Path(os.environ["LLM_SECRET_KEY_FILE"])
    else:
        key_path = Path(SECRET_KEY_FILE)

    if key_path.exists():
        existing_key = key_path.read_text(encoding="utf-8").strip()
        if existing_key:
            try:
                os.chmod(key_path, 0o600)
            except OSError:
                pass
            key_bytes = existing_key.encode()
            Fernet(key_bytes)  # Validate key format
            return key_bytes

    new_key = Fernet.generate_key()
    key_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, new_key)
    finally:
        os.close(fd)
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    return new_key


class LLMService:
    """Service for managing LLM providers and chat completions."""

    # Registry of available providers
    PROVIDERS: Dict[str, Type[BaseLLMProvider]] = {
        "openai": OpenAIProvider,
        "claude": ClaudeProvider,
        "gemini": GeminiProvider,
        "kimi": KimiProvider,
    }

    # Default provider configurations
    DEFAULT_CONFIGS = {
        "openai": {
            "display_name": "OpenAI",
            "model": "gpt-4o",
        },
        "claude": {
            "display_name": "Claude",
            "model": "claude-sonnet-4-20250514",
        },
        "gemini": {
            "display_name": "Gemini",
            "model": "gemini-2.0-flash",
        },
        "kimi": {
            "display_name": "Kimi",
            "model": "moonshot-v1-32k",
        },
    }

    def __init__(self, db: Session, secret_key_file: Optional[Path] = None):
        self.db = db
        self._fernet = Fernet(get_or_create_encryption_key(secret_key_file=secret_key_file))

    # ============== Encryption ==============

    def _encrypt_api_key(self, api_key: str) -> str:
        """Encrypt an API key for storage."""
        return self._fernet.encrypt(api_key.encode()).decode()

    def _decrypt_api_key(self, encrypted_key: str) -> str:
        """Decrypt an API key from storage."""
        return self._fernet.decrypt(encrypted_key.encode()).decode()

    # ============== Settings Management ==============

    def initialize_default_settings(self) -> None:
        """Initialize default LLM settings if they don't exist."""
        for provider_name, config in self.DEFAULT_CONFIGS.items():
            existing = self.db.query(LLMSetting).filter(LLMSetting.provider == provider_name).first()
            if not existing:
                setting = LLMSetting(
                    provider=provider_name,
                    display_name=config["display_name"],
                    model=config["model"],
                    enabled=True,
                    is_default=(provider_name == "openai"),
                )
                self.db.add(setting)
        self.db.commit()

    def get_all_settings(self) -> List[ProviderConfig]:
        """Get all LLM provider settings."""
        settings = self.db.query(LLMSetting).all()

        # Initialize if empty
        if not settings:
            self.initialize_default_settings()
            settings = self.db.query(LLMSetting).all()

        result = []
        for setting in settings:
            provider_class = self.PROVIDERS.get(setting.provider)
            available_models = provider_class.available_models if provider_class else []

            result.append(ProviderConfig(
                provider=setting.provider,
                display_name=setting.display_name,
                api_key=None,  # Never return actual API key
                api_key_set=bool(setting.api_key_encrypted),
                api_base_url=setting.api_base_url,
                model=setting.model,
                enabled=setting.enabled,
                is_default=setting.is_default,
                available_models=available_models,
            ))

        return result

    def get_default_provider(self) -> Optional[str]:
        """Get the default provider name."""
        setting = self.db.query(LLMSetting).filter(LLMSetting.is_default == True).first()
        return setting.provider if setting else None

    def update_setting(
        self,
        provider: str,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        enabled: Optional[bool] = None,
        is_default: Optional[bool] = None,
        api_base_url: Optional[str] = None,
    ) -> ProviderConfig:
        """Update settings for a specific provider."""
        if provider not in self.PROVIDERS:
            raise ValueError(f"Unknown provider: {provider}")
        if api_base_url is not None:
            api_base_url = validate_llm_base_url(api_base_url)
        setting = self.db.query(LLMSetting).filter(LLMSetting.provider == provider).first()

        if not setting:
            # Create new setting
            config = self.DEFAULT_CONFIGS.get(provider, {})
            setting = LLMSetting(
                provider=provider,
                display_name=config.get("display_name", provider.title()),
                model=model or config.get("model", ""),
                enabled=enabled if enabled is not None else True,
            )
            self.db.add(setting)

        # Update fields
        if api_key is not None:
            setting.api_key_encrypted = self._encrypt_api_key(api_key) if api_key else None

        if model is not None:
            setting.model = model

        if enabled is not None:
            setting.enabled = enabled

        if api_base_url is not None:
            setting.api_base_url = api_base_url or None

        if is_default is not None:
            if is_default:
                # Clear other defaults first
                self.db.query(LLMSetting).filter(LLMSetting.provider != provider).update({"is_default": False})
                setting.is_default = True
            else:
                setting.is_default = False

        self.db.commit()
        self.db.refresh(setting)

        provider_class = self.PROVIDERS.get(setting.provider)
        available_models = provider_class.available_models if provider_class else []

        return ProviderConfig(
            provider=setting.provider,
            display_name=setting.display_name,
            api_key=None,
            api_key_set=bool(setting.api_key_encrypted),
            api_base_url=setting.api_base_url,
            model=setting.model,
            enabled=setting.enabled,
            is_default=setting.is_default,
            available_models=available_models,
        )

    # ============== Provider Instantiation ==============

    def get_provider(self, provider_name: Optional[str] = None) -> BaseLLMProvider:
        """Get an instantiated provider with API key."""
        # Use default if not specified
        if not provider_name:
            provider_name = self.get_default_provider() or "openai"

        setting = self.db.query(LLMSetting).filter(LLMSetting.provider == provider_name).first()

        if not setting or not setting.api_key_encrypted:
            raise ValueError(f"API key not configured for provider: {provider_name}")

        if not setting.enabled:
            raise ValueError(f"Provider is disabled: {provider_name}")

        provider_class = self.PROVIDERS.get(provider_name)
        if not provider_class:
            raise ValueError(f"Unknown provider: {provider_name}")

        api_key = self._decrypt_api_key(setting.api_key_encrypted)

        if setting.api_base_url:
            validate_llm_base_url(setting.api_base_url)
        return provider_class(
            api_key=api_key,
            model=setting.model,
            api_base_url=setting.api_base_url,
        )

    # ============== Context Building ==============

    def build_context(
        self,
        project_id: Optional[str] = None,
        mentions: List[MentionRef] = None,
        *,
        user_message: Optional[str] = None,
    ) -> ChatContext:
        """Build context information for the LLM strictly confined to mandatory `project_id`."""
        normalized_project_id = (project_id or "").strip()
        if not normalized_project_id:
            raise ValueError(
                "PROJECT_SCOPE_REQUIRED: Explicit project_id is required to build LLM context"
            )

        mentions = mentions or []
        context = ChatContext(project_id=normalized_project_id)

        # Get project info
        from app.models.project import Project
        project = self.db.query(Project).filter(Project.id == normalized_project_id).first()
        if project:
            context.project_name = project.name

        # Get available datasets strictly in `normalized_project_id` (NEVER NULL or other projects)
        datasets = (
            self.db.query(Dataset)
            .filter(Dataset.project_id == normalized_project_id)
            .all()
        )

        for ds in datasets:
            context.available_datasets.append({
                "id": ds.id,
                "name": ds.name,
                "study_name": ds.study_name,
                "version_name": ds.version_name,
                "row_count": ds.row_count,
                "column_count": ds.column_count,
                "type": ds.type.value if ds.type else None,
            })

        # Get available scripts strictly in `normalized_project_id` (NEVER NULL or other projects)
        scripts = (
            self.db.query(Script)
            .filter(Script.project_id == normalized_project_id)
            .all()
        )
        for script in scripts:
            context.available_scripts.append({
                "id": script.id,
                "name": script.name,
                "display_name": script.display_name,
                "description": script.description,
                "language": script.language,
            })

        # Get available Protocol/SAP references strictly in `normalized_project_id`
        references = (
            self.db.query(ReferenceDocument)
            .filter(ReferenceDocument.project_id == normalized_project_id)
            .order_by(ReferenceDocument.created_at.desc(), ReferenceDocument.id.asc())
            .all()
        )
        for ref_doc in references:
            context.available_references.append({
                "id": ref_doc.id,
                "filename": ref_doc.filename,
                "title": ref_doc.title,
                "file_type": ref_doc.file_type,
                "page_count": ref_doc.page_count,
                "section_count": ref_doc.section_count,
                "has_text_layer": bool(ref_doc.has_text_layer),
                "parse_status": ref_doc.parse_status,
            })

        # Process mentions to get detailed file context
        for mention in mentions:
            file_context = self._get_file_context(mention, project_id=normalized_project_id)
            if file_context:
                context.mentioned_files.append(file_context)

        # Resolve any `@references/<filename>` or MentionRef(type='reference') via pure local Okapi BM25
        has_ref_mention = any(getattr(m, "type", None) == "reference" for m in mentions) or (
            bool(user_message) and "@references/" in (user_message or "").lower()
        )
        if has_ref_mention:
            ref_docs = resolve_chat_reference_documents(
                self.db,
                project_id=normalized_project_id,
                message=user_message or "",
                mentions=mentions,
            )
            if ref_docs:
                hits, degraded_warnings = retrieve_cited_clauses_for_chat(
                    self.db,
                    project_id=normalized_project_id,
                    message=user_message or "",
                    reference_docs=ref_docs,
                )
                context.cited_reference_clauses = [
                    {
                        "citation": format_citation_header(hit),
                        "filename": hit.filename,
                        "section_path": hit.section_path,
                        "page_start": hit.page_start,
                        "page_end": hit.page_end,
                        "score": hit.score,
                        "excerpt": hit.excerpt,
                    }
                    for hit in hits
                ]
                context.reference_warnings = list(degraded_warnings)

        return context

    def _get_file_context(
        self,
        mention: MentionRef,
        project_id: Optional[str] = None,
    ) -> Optional[FileContext]:
        """Get detailed context for a mentioned file, strictly guarded by mandatory `project_id`."""
        normalized_project_id = (project_id or "").strip()
        if not normalized_project_id:
            raise ValueError(
                "PROJECT_SCOPE_REQUIRED: Explicit project_id is required to resolve mention context"
            )

        if mention.type == "dataset":
            dataset = self.db.query(Dataset).filter(Dataset.id == mention.id).first()
            if dataset:
                if dataset.project_id != normalized_project_id:
                    return None
                # Merge clinical codebook overlay and apply Q2 sample_values redaction
                columns = None
                tabular_files = CodebookService.canonical_tabular_files(self.db, dataset)
                target_file = tabular_files[0] if tabular_files else (
                    dataset.files[0] if dataset.files else None
                )
                if target_file is not None:
                    columns = CodebookService.build_llm_safe_columns(
                        self.db,
                        dataset,
                        target_file,
                    )

                return FileContext(
                    type="dataset",
                    id=dataset.id,
                    name=dataset.name,
                    path=mention.path,
                    study_name=dataset.study_name,
                    version_name=dataset.version_name,
                    row_count=dataset.row_count,
                    column_count=dataset.column_count,
                    columns=columns,
                )

        elif mention.type == "file":
            # Parse file ID (could be "dataset_id:file_id")
            parts = mention.id.split(":")
            if len(parts) == 2:
                file_id = parts[1]
            else:
                file_id = mention.id

            file = self.db.query(DatasetFile).filter(DatasetFile.id == file_id).first()
            if file:
                if not file.dataset or file.dataset.project_id != normalized_project_id:
                    return None
                columns = CodebookService.build_llm_safe_columns(
                    self.db,
                    file.dataset,
                    file,
                )

                return FileContext(
                    type="file",
                    id=file.id,
                    name=file.original_name or file.file_name,
                    path=mention.path,
                    row_count=file.row_count,
                    column_count=file.column_count,
                    columns=columns,
                    file_type=file.file_type,
                    file_size=file.file_size,
                )

        elif mention.type == "script":
            script = self.db.query(Script).filter(Script.id == mention.id).first()
            if script:
                if script.project_id != normalized_project_id:
                    return None
                params_schema = None
                if script.parameters_schema:
                    try:
                        params_schema = json.loads(script.parameters_schema)
                    except json.JSONDecodeError:
                        pass

                return FileContext(
                    type="script",
                    id=script.id,
                    name=script.name,
                    path=mention.path,
                    language=script.language,
                    description=script.description,
                    parameters_schema=params_schema,
                )

        elif mention.type == "reference":
            ref_doc = self.db.query(ReferenceDocument).filter(ReferenceDocument.id == mention.id).first()
            if ref_doc and ref_doc.project_id == normalized_project_id:
                return FileContext(
                    type="reference",
                    id=ref_doc.id,
                    name=ref_doc.filename,
                    path=mention.path or f"@references/{ref_doc.filename}",
                    description=ref_doc.title,
                    file_type=ref_doc.file_type,
                    file_size=ref_doc.file_size,
                )

        return None

    def _build_system_prompt(self, context: ChatContext) -> str:
        """Build the system prompt with context information."""
        parts = [
            "You are an AI assistant helping with clinical data analysis and management.",
            "You have access to the following information about the current project:",
        ]

        if context.project_name:
            parts.append(f"\nProject: {context.project_name}")

        if context.available_datasets:
            parts.append("\n\nAvailable Datasets:")
            for ds in context.available_datasets:
                parts.append(f"  - {ds['name']} ({ds.get('study_name', 'N/A')}/{ds.get('version_name', 'N/A')}): "
                           f"{ds.get('row_count', '?')} rows, {ds.get('column_count', '?')} columns")

        if context.available_scripts:
            parts.append("\n\nAvailable Scripts:")
            for script in context.available_scripts:
                parts.append(f"  - {script['display_name'] or script['name']}: {script.get('description', 'No description')[:100]}")

        if context.available_references:
            parts.append("\n\nAvailable Protocol & SAP References:")
            for ref_item in context.available_references:
                status_tag = "text-layer" if ref_item.get("has_text_layer") else "no-text-layer"
                parts.append(
                    f"  - @references/{ref_item['filename']} ({ref_item.get('title', '')}, "
                    f"{ref_item.get('file_type', '').upper()}, {status_tag}, "
                    f"{ref_item.get('section_count', 0)} sections)"
                )

        if context.mentioned_files:
            parts.append("\n\nUser is referencing these specific files:")
            for file in context.mentioned_files:
                parts.append(f"\n  [{file.type.upper()}] {file.name}")
                if file.columns:
                    parts.append("    Clinical Variable Codebook (Q2 sample_values redacted):")
                    for col in file.columns[:50]:
                        parts.append(f"      - {CodebookService.format_column_for_prompt(col)}")
                    if len(file.columns) > 50:
                        parts.append(f"      ... and {len(file.columns) - 50} more columns")
                if file.description:
                    parts.append(f"    Description: {file.description}")

        if context.reference_warnings or context.cited_reference_clauses:
            parts.append(
                "\n\nCited Clinical Protocol & SAP Clauses (Retrieved via Pure Local Okapi BM25):"
            )
            for warn in context.reference_warnings:
                parts.append(f"\n  [WARNING] {warn}")
            for clause in context.cited_reference_clauses:
                parts.append(f"\n  {clause['citation']}\n  {clause['excerpt']}")
            parts.append(
                "\nGround clinical criteria, population definitions, and endpoints strictly in the "
                "cited clauses above and cite the `[Reference: ... | Section: ...]` header."
            )

        parts.append("\n\nProvide helpful, accurate responses based on this context.")

        return "\n".join(parts)

    # ============== Chat Completion ==============

    async def chat(
        self,
        message: str,
        conversation_id: Optional[str] = None,
        project_id: Optional[str] = None,
        mentions: List[MentionRef] = None,
        provider_name: Optional[str] = None,
        *,
        execution_mode: Optional[str] = None,
        degraded_reason: Optional[str] = None,
    ) -> tuple[LLMResponse, str, str]:
        """
        Send a chat message and get a response.

        Returns:
            Tuple of (LLMResponse, conversation_id, message_id)
        """
        normalized_project_id = (project_id or "").strip()
        if not normalized_project_id:
            raise ValueError(
                "PROJECT_SCOPE_REQUIRED: Explicit project_id is required for chat"
            )

        mentions = mentions or []

        # Build context BEFORE mutating Conversation/ChatMessage so missing/cross-project @references fail closed
        context = self.build_context(
            normalized_project_id,
            mentions,
            user_message=message,
        )

        # Get or create conversation
        conversation = None
        if conversation_id:
            conversation = self.db.query(Conversation).filter(Conversation.id == conversation_id).first()
            if conversation and conversation.project_id != normalized_project_id:
                raise PermissionError(
                    "CONVERSATION_PROJECT_MISMATCH: Conversation project_id does not match request project_id"
                )

        if not conversation:
            conversation = Conversation(project_id=normalized_project_id)
            self.db.add(conversation)
            self.db.commit()
            self.db.refresh(conversation)

        # Get conversation history
        history_messages = (
            self.db.query(ChatMessage)
            .filter(ChatMessage.conversation_id == conversation.id)
            .order_by(ChatMessage.created_at)
            .all()
        )

        # Build messages for LLM
        messages = [LLMMessage(role="system", content=self._build_system_prompt(context))]

        for hist_msg in history_messages:
            messages.append(LLMMessage(role=hist_msg.role, content=hist_msg.content))

        messages.append(LLMMessage(role="user", content=message))

        # Save user message
        user_msg = ChatMessage(
            conversation_id=conversation.id,
            role="user",
            content=SecretScrubber.scrub_text_with_limit(
                message,
                max_bytes=MAX_PAYLOAD_BYTES,
            ).text,
            mentions=(
                SecretScrubber.scrub_json_with_limit(
                    [m.model_dump() for m in mentions],
                    max_bytes=MAX_PAYLOAD_BYTES,
                ).text
                if mentions
                else None
            ),
        )
        self.db.add(user_msg)
        self.db.commit()

        safe_degraded_reason = (
            sanitize_diagnostic_message(degraded_reason)
            if degraded_reason
            else None
        )

        has_explicit_ref_citation = bool(
            context.cited_reference_clauses or context.reference_warnings
        ) or any(getattr(m, "type", None) == "reference" for m in mentions) or (
            "@references/" in message.lower()
        )

        # Get provider and make request; if @references is cited and no cloud LLM API key is configured,
        # return deterministic local BM25 grounded clause citations (zero fabricated clinical statistics).
        try:
            provider = self.get_provider(provider_name)
            response = await provider.chat(messages)
        except ValueError as cfg_exc:
            if has_explicit_ref_citation and "API key not configured" in str(cfg_exc):
                ref_docs = resolve_chat_reference_documents(
                    self.db,
                    project_id=normalized_project_id,
                    message=message,
                    mentions=mentions,
                )
                hits, warnings = retrieve_cited_clauses_for_chat(
                    self.db,
                    project_id=normalized_project_id,
                    message=message,
                    reference_docs=ref_docs,
                )
                grounded_text = format_grounded_degraded_reference_reply(hits, warnings)
                response = LLMResponse(
                    content=grounded_text,
                    provider="local_bm25",
                    model="okapi-bm25-local",
                    usage=None,
                    error=None,
                )
            else:
                err_code, safe_err = classify_and_sanitize_chat_error(cfg_exc)
                failed_msg = ChatMessage(
                    conversation_id=conversation.id,
                    role="assistant",
                    content="",
                    provider=provider_name,
                    status="error",
                    error_code=err_code,
                    error_message=safe_err,
                    execution_mode=execution_mode,
                    degraded_reason=safe_degraded_reason,
                )
                self.db.add(failed_msg)
                self.db.commit()
                raise
        except Exception as exc:
            err_code, safe_err = classify_and_sanitize_chat_error(exc)
            failed_msg = ChatMessage(
                conversation_id=conversation.id,
                role="assistant",
                content="",
                provider=provider_name,
                status="error",
                error_code=err_code,
                error_message=safe_err,
                execution_mode=execution_mode,
                degraded_reason=safe_degraded_reason,
            )
            self.db.add(failed_msg)
            self.db.commit()
            raise

        sanitized_resp_err: Optional[str] = None
        resp_err_code: Optional[str] = None
        if response.error:
            resp_err_code, sanitized_resp_err = classify_and_sanitize_chat_error(
                response.error
            )
            response.error = sanitized_resp_err

        # Save assistant message
        safe_resp_content = SecretScrubber.scrub_text_with_limit(
            response.content,
            max_bytes=MAX_PAYLOAD_BYTES,
        ).text
        assistant_msg = ChatMessage(
            conversation_id=conversation.id,
            role="assistant",
            content=safe_resp_content,
            provider=response.provider,
            model=response.model,
            tokens_used=response.usage.get("total_tokens") if response.usage else None,
            status="error" if sanitized_resp_err else "success",
            error_code=resp_err_code,
            error_message=sanitized_resp_err,
            execution_mode=execution_mode,
            degraded_reason=safe_degraded_reason,
        )
        self.db.add(assistant_msg)

        # Update conversation title from first message
        if not conversation.title and len(history_messages) == 0:
            safe_title_src = SecretScrubber.scrub_string(message)
            conversation.title = safe_title_src[:50] + (
                "..." if len(safe_title_src) > 50 else ""
            )
        conversation.updated_at = datetime.now(timezone.utc)

        self.db.commit()

        return response, conversation.id, assistant_msg.id

    async def stream_chat(
        self,
        message: str,
        conversation_id: Optional[str] = None,
        project_id: Optional[str] = None,
        mentions: List[MentionRef] = None,
        provider_name: Optional[str] = None,
        *,
        execution_mode: Optional[str] = None,
        degraded_reason: Optional[str] = None,
    ) -> AsyncIterator[tuple[str, str, str]]:
        """
        Stream a chat response.

        Yields:
            Tuples of (content_chunk, conversation_id, message_id)
        """
        normalized_project_id = (project_id or "").strip()
        if not normalized_project_id:
            raise ValueError(
                "PROJECT_SCOPE_REQUIRED: Explicit project_id is required for chat"
            )

        mentions = mentions or []

        # Build context BEFORE mutating Conversation/ChatMessage so missing/cross-project @references fail closed
        context = self.build_context(
            normalized_project_id,
            mentions,
            user_message=message,
        )

        # Get or create conversation
        conversation = None
        if conversation_id:
            conversation = self.db.query(Conversation).filter(Conversation.id == conversation_id).first()
            if conversation and conversation.project_id != normalized_project_id:
                raise PermissionError(
                    "CONVERSATION_PROJECT_MISMATCH: Conversation project_id does not match request project_id"
                )

        if not conversation:
            conversation = Conversation(project_id=normalized_project_id)
            self.db.add(conversation)
            self.db.commit()
            self.db.refresh(conversation)

        # Get conversation history
        history_messages = (
            self.db.query(ChatMessage)
            .filter(ChatMessage.conversation_id == conversation.id)
            .order_by(ChatMessage.created_at)
            .all()
        )

        # Build messages for LLM
        messages = [LLMMessage(role="system", content=self._build_system_prompt(context))]

        for hist_msg in history_messages:
            messages.append(LLMMessage(role=hist_msg.role, content=hist_msg.content))

        messages.append(LLMMessage(role="user", content=message))

        # Save user message
        user_msg = ChatMessage(
            conversation_id=conversation.id,
            role="user",
            content=SecretScrubber.scrub_text_with_limit(
                message,
                max_bytes=MAX_PAYLOAD_BYTES,
            ).text,
            mentions=(
                SecretScrubber.scrub_json_with_limit(
                    [m.model_dump() for m in mentions],
                    max_bytes=MAX_PAYLOAD_BYTES,
                ).text
                if mentions
                else None
            ),
        )
        self.db.add(user_msg)
        self.db.commit()

        safe_degraded_reason = (
            sanitize_diagnostic_message(degraded_reason)
            if degraded_reason
            else None
        )

        # Create placeholder for assistant message
        assistant_msg = ChatMessage(
            conversation_id=conversation.id,
            role="assistant",
            content="",
            provider=provider_name,
            execution_mode=execution_mode,
            degraded_reason=safe_degraded_reason,
        )
        self.db.add(assistant_msg)
        self.db.commit()
        self.db.refresh(assistant_msg)

        # Get provider and stream (inside try so missing-key / provider errors mark assistant_msg)
        full_content = ""
        has_explicit_ref_citation = bool(
            context.cited_reference_clauses or context.reference_warnings
        ) or any(getattr(m, "type", None) == "reference" for m in mentions) or (
            "@references/" in message.lower()
        )

        try:
            try:
                provider = self.get_provider(provider_name)
                active_model_name = provider.model
                async for chunk in provider.stream_chat(messages):
                    full_content += chunk
                    yield chunk, conversation.id, assistant_msg.id
            except ValueError as cfg_exc:
                if has_explicit_ref_citation and "API key not configured" in str(cfg_exc):
                    ref_docs = resolve_chat_reference_documents(
                        self.db,
                        project_id=normalized_project_id,
                        message=message,
                        mentions=mentions,
                    )
                    hits, warnings = retrieve_cited_clauses_for_chat(
                        self.db,
                        project_id=normalized_project_id,
                        message=message,
                        reference_docs=ref_docs,
                    )
                    grounded_text = format_grounded_degraded_reference_reply(hits, warnings)
                    full_content = grounded_text
                    active_model_name = "okapi-bm25-local"
                    yield grounded_text, conversation.id, assistant_msg.id
                else:
                    raise

            # Update assistant message with full joined scrubbed content
            assistant_msg.content = SecretScrubber.scrub_text_with_limit(
                full_content,
                max_bytes=MAX_PAYLOAD_BYTES,
            ).text
            assistant_msg.status = "success"
            assistant_msg.model = active_model_name

            # Update conversation title from first message
            if not conversation.title and len(history_messages) == 0:
                safe_title_src = SecretScrubber.scrub_string(message)
                conversation.title = safe_title_src[:50] + (
                    "..." if len(safe_title_src) > 50 else ""
                )
            conversation.updated_at = datetime.now(timezone.utc)

            self.db.commit()

        except Exception as e:
            err_code, safe_err = classify_and_sanitize_chat_error(e)
            assistant_msg.status = "error"
            assistant_msg.error_code = err_code
            assistant_msg.error_message = safe_err
            self.db.commit()
            raise

    # ============== Conversation Management ==============

    def get_conversation(self, conversation_id: str) -> Optional[Conversation]:
        """Get a conversation by ID."""
        return self.db.query(Conversation).filter(Conversation.id == conversation_id).first()

    def get_conversation_messages(self, conversation_id: str) -> List[ChatMessage]:
        """Get all messages in a conversation."""
        return (
            self.db.query(ChatMessage)
            .filter(ChatMessage.conversation_id == conversation_id)
            .order_by(ChatMessage.created_at)
            .all()
        )

    def list_conversations(self, project_id: Optional[str] = None, limit: int = 50) -> List[Conversation]:
        """List recent conversations strictly confined to mandatory `project_id`."""
        normalized_project_id = (project_id or "").strip()
        if not normalized_project_id:
            raise ValueError(
                "PROJECT_SCOPE_REQUIRED: Explicit project_id is required to list conversations"
            )
        return (
            self.db.query(Conversation)
            .filter(Conversation.project_id == normalized_project_id)
            .order_by(Conversation.updated_at.desc())
            .limit(limit)
            .all()
        )

    def delete_conversation(self, conversation_id: str) -> bool:
        """Delete a conversation and all its messages."""
        conversation = self.db.query(Conversation).filter(Conversation.id == conversation_id).first()
        if conversation:
            self.db.delete(conversation)
            self.db.commit()
            return True
        return False
