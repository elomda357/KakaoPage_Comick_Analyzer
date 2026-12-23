"""Execution lifecycle, checkpoint creation/resumption, and unique output folders."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from src.core.config import AppConfig
from src.core.logger import get_logger
from src.database.database import AnalyzerDatabase
from src.database.models import ExecutionRecord

logger = get_logger("core.checkpoint")


class CheckpointManager:
    """Manages execution IDs, timestamped output directories, and resumable state."""

    def __init__(self, db: AnalyzerDatabase, config: AppConfig) -> None:
        self.db = db
        self.config = config

    def allocate_execution_dir(self, execution_id: Optional[str] = None) -> tuple[str, Path]:
        """Create a guaranteed-unique timestamped execution directory (never overwrites)."""
        outputs_root = self.config.paths.resolve_outputs_dir() / "executions"
        outputs_root.mkdir(parents=True, exist_ok=True)

        base_id = execution_id or self.config.now().strftime("%Y-%m-%d_%H%M%S")
        candidate_id = base_id
        candidate_dir = outputs_root / candidate_id
        suffix = 1
        while candidate_dir.exists():
            candidate_id = f"{base_id}_{suffix:02d}"
            candidate_dir = outputs_root / candidate_id
            suffix += 1

        candidate_dir.mkdir(parents=True, exist_ok=False)
        return candidate_id, candidate_dir

    async def start_or_resume_execution(
        self,
        selected_categories: list[str],
        excluded_categories: list[str],
        *,
        resume: bool = True,
        fresh: bool = False,
    ) -> tuple[ExecutionRecord, Path, bool]:
        """Start a brand-new execution or resume the latest interrupted matching run.

        Returns (execution_record, output_dir, resumed_flag).
        """
        if resume and not fresh:
            existing = await self.db.get_latest_incomplete_execution(
                selected_categories=selected_categories,
                excluded_categories=excluded_categories,
            )
            if existing is not None:
                out_dir = Path(existing.output_dir) if existing.output_dir else None
                if out_dir is None or not out_dir.exists():
                    _, out_dir = self.allocate_execution_dir(f"{existing.execution_id}_resumed")
                await self.db.update_execution(
                    existing.execution_id,
                    status="running",
                    output_dir=str(out_dir),
                )
                existing.status = "running"
                existing.output_dir = str(out_dir)
                logger.info(
                    f"Resuming previous execution {existing.execution_id} -> {out_dir}",
                    extra={"structured": {"execution_id": existing.execution_id, "resumed": True}},
                )
                return existing, out_dir, True

        exec_id, out_dir = self.allocate_execution_dir()
        record = ExecutionRecord(
            execution_id=exec_id,
            start_time=self.config.now().isoformat(),
            selected_categories=list(selected_categories),
            excluded_categories=list(excluded_categories),
            total_titles=0,
            status="running",
            output_dir=str(out_dir),
        )
        await self.db.create_execution(record)
        logger.info(
            f"Started new execution {exec_id} -> {out_dir}",
            extra={"structured": {"execution_id": exec_id, "resumed": False}},
        )
        return record, out_dir, False

    async def finalize_execution(
        self,
        execution_id: str,
        *,
        total_titles: int,
        status: str,
        notes: Optional[str] = None,
    ) -> None:
        await self.db.update_execution(
            execution_id,
            end_time=self.config.now().isoformat(),
            total_titles=total_titles,
            status=status,
            notes=notes,
        )
