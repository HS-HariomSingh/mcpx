"""Conversation, Message, Summary, and Event repository."""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mcpx.database.models import (
    Conversation,
    ConversationEvent,
    ConversationSummary,
    Message,
)


class ConversationRepository:
    """User-isolated data access for canonical conversations and messages."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create_conversation(
        self,
        user_id: str,
        title: str | None = None,
        active_provider: str | None = None,
        active_model: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Conversation:
        conv = Conversation(
            user_id=user_id,
            title=title,
            active_provider=active_provider,
            active_model=active_model,
            metadata_json=metadata or {},
        )
        self.session.add(conv)
        await self.session.flush()
        return conv

    async def get_conversation(self, user_id: str, conversation_id: str) -> Conversation | None:
        stmt = select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.user_id == user_id,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_conversations(self, user_id: str, limit: int = 20) -> list[Conversation]:
        stmt = (
            select(Conversation)
            .where(Conversation.user_id == user_id)
            .order_by(Conversation.updated_at.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def update_active_provider(
        self,
        user_id: str,
        conversation_id: str,
        provider: str,
        model: str | None = None,
    ) -> Conversation | None:
        conv = await self.get_conversation(user_id, conversation_id)
        if conv is None:
            return None
        conv.active_provider = provider
        if model is not None:
            conv.active_model = model
        await self.session.flush()
        return conv

    async def get_by_request_id(
        self,
        user_id: str,
        conversation_id: str,
        request_id: str,
        role: str = "assistant",
    ) -> Message | None:
        stmt = select(Message).where(
            Message.user_id == user_id,
            Message.conversation_id == conversation_id,
            Message.request_id == request_id,
            Message.role == role,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def add_message(
        self,
        user_id: str,
        conversation_id: str,
        role: str,
        content: str,
        tool_calls: list[dict[str, Any]] | None = None,
        tool_call_id: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        request_id: str | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> Message:
        conv = await self.get_conversation(user_id, conversation_id)
        if conv is None:
            raise ValueError(f"Conversation {conversation_id!r} not found for user.")

        if request_id is not None:
            existing = await self.get_by_request_id(user_id, conversation_id, request_id, role)
            if existing is not None:
                return existing

        seq_stmt = select(func.coalesce(func.max(Message.sequence_num), 0)).where(
            Message.conversation_id == conversation_id
        )
        max_seq = (await self.session.execute(seq_stmt)).scalar_one()

        msg = Message(
            conversation_id=conversation_id,
            user_id=user_id,
            sequence_num=max_seq + 1,
            role=role,
            content=content,
            tool_calls_json=tool_calls,
            tool_call_id=tool_call_id,
            provider=provider,
            model=model,
            request_id=request_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
        self.session.add(msg)
        await self.session.flush()
        return msg

    async def get_recent_messages(
        self,
        user_id: str,
        conversation_id: str,
        limit: int = 20,
    ) -> list[Message]:
        stmt = (
            select(Message)
            .where(Message.user_id == user_id, Message.conversation_id == conversation_id)
            .order_by(Message.sequence_num.desc())
            .limit(limit)
        )
        result = await self.session.execute(stmt)
        rows = list(result.scalars().all())
        rows.reverse()
        return rows

    async def search_messages(
        self,
        user_id: str,
        query: str,
        conversation_id: str | None = None,
        limit: int = 10,
    ) -> list[Message]:
        pattern = f"%{query.strip()}%"
        stmt = select(Message).where(
            Message.user_id == user_id,
            Message.content.ilike(pattern),
        )
        if conversation_id is not None:
            stmt = stmt.where(Message.conversation_id == conversation_id)
        stmt = stmt.order_by(Message.created_at.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def add_summary(
        self,
        user_id: str,
        conversation_id: str,
        summary_text: str,
        covered_until_seq: int,
        generated_by_provider: str | None = None,
    ) -> ConversationSummary:
        summary = ConversationSummary(
            user_id=user_id,
            conversation_id=conversation_id,
            summary_text=summary_text,
            covered_until_seq=covered_until_seq,
            generated_by_provider=generated_by_provider,
        )
        self.session.add(summary)
        await self.session.flush()
        return summary

    async def get_latest_summary(
        self,
        user_id: str,
        conversation_id: str,
    ) -> ConversationSummary | None:
        stmt = (
            select(ConversationSummary)
            .where(
                ConversationSummary.user_id == user_id,
                ConversationSummary.conversation_id == conversation_id,
            )
            .order_by(ConversationSummary.covered_until_seq.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def add_event(
        self,
        user_id: str,
        conversation_id: str,
        event_type: str,
        description: str,
        payload: dict[str, Any] | None = None,
    ) -> ConversationEvent:
        event = ConversationEvent(
            user_id=user_id,
            conversation_id=conversation_id,
            event_type=event_type,
            description=description,
            payload_json=payload or {},
        )
        self.session.add(event)
        await self.session.flush()
        return event
