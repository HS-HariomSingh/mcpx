"""Non-destructive rolling conversation summarization."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcpx.database.models import ConversationSummary, Message
from mcpx.database.repositories.conversations import ConversationRepository


class ConversationSummarizer:
    """Generates non-destructive summaries of older conversation turns."""

    def __init__(
        self,
        session: AsyncSession,
        message_threshold: int = 20,
    ) -> None:
        self.session = session
        self.conv_repo = ConversationRepository(session)
        self.message_threshold = message_threshold

    async def summarize_if_needed(
        self,
        user_id: str,
        conversation_id: str,
        provider_name: str | None = None,
    ) -> ConversationSummary | None:
        """Create a summary if unsummarized messages exceed threshold; never deletes messages."""
        latest = await self.conv_repo.get_latest_summary(user_id, conversation_id)
        last_seq = latest.covered_until_seq if latest is not None else 0

        stmt = (
            select(Message)
            .where(
                Message.user_id == user_id,
                Message.conversation_id == conversation_id,
                Message.sequence_num > last_seq,
            )
            .order_by(Message.sequence_num.asc())
        )
        unsummarized = list((await self.session.execute(stmt)).scalars().all())
        if len(unsummarized) < self.message_threshold:
            return None

        # Keep the most recent 6 messages unsummarized as live short-term context
        to_summarize = unsummarized[:-6]
        if not to_summarize:
            return None

        bullets: list[str] = []
        if latest is not None:
            bullets.append(f"Prior summary: {latest.summary_text}")

        for msg in to_summarize:
            snippet = msg.content.strip().replace("\n", " ")
            if len(snippet) > 180:
                snippet = snippet[:177] + "..."
            bullets.append(f"- {msg.role}: {snippet}")

        summary_text = "\n".join(bullets)
        covered_until = to_summarize[-1].sequence_num

        return await self.conv_repo.add_summary(
            user_id=user_id,
            conversation_id=conversation_id,
            summary_text=summary_text,
            covered_until_seq=covered_until,
            generated_by_provider=provider_name or "local_extractive",
        )
