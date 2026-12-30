"""ActiveTask (Working Memory) repository."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcpx.database.models import ActiveTask


class TaskRepository:
    """User-isolated data access for active working tasks."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_active_task(
        self,
        user_id: str,
        conversation_id: str | None = None,
    ) -> ActiveTask | None:
        base = select(ActiveTask).where(
            ActiveTask.user_id == user_id,
            ActiveTask.status.in_(["pending", "in_progress", "blocked"]),
        )
        if conversation_id is not None:
            conv_stmt = (
                base.where(ActiveTask.conversation_id == conversation_id)
                .order_by(ActiveTask.updated_at.desc())
                .limit(1)
            )
            conv_task = (await self.session.execute(conv_stmt)).scalar_one_or_none()
            if conv_task is not None:
                return conv_task

        global_stmt = base.order_by(ActiveTask.updated_at.desc()).limit(1)
        result = await self.session.execute(global_stmt)
        return result.scalar_one_or_none()

    async def get_by_id(self, user_id: str, task_id: str) -> ActiveTask | None:
        stmt = select(ActiveTask).where(
            ActiveTask.id == task_id,
            ActiveTask.user_id == user_id,
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def create_or_update(
        self,
        user_id: str,
        task_id: str | None = None,
        conversation_id: str | None = None,
        title: str | None = None,
        status: str | None = None,
        objective: str | None = None,
        intermediate_results: dict[str, Any] | None = None,
    ) -> ActiveTask:
        if task_id is not None:
            existing = await self.get_by_id(user_id, task_id)
            if existing is None:
                raise ValueError(f"Task {task_id!r} not found for user.")
            if title is not None:
                existing.title = title
            if status is not None:
                existing.status = status
            if objective is not None:
                existing.objective = objective
            if intermediate_results is not None:
                existing.intermediate_results_json = intermediate_results
            await self.session.flush()
            return existing

        task = ActiveTask(
            user_id=user_id,
            conversation_id=conversation_id,
            title=title or "Active Task",
            status=status or "in_progress",
            objective=objective or "",
            intermediate_results_json=intermediate_results or {},
        )
        self.session.add(task)
        await self.session.flush()
        return task
