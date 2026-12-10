from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from reqpilotx_server.adapters.persistence.postgres_agent_structure_proposals import (
    PostgresAgentStructureProposalRepository,
)
from reqpilotx_server.adapters.persistence.postgres_agent_structure_loop import (
    PostgresAgentStructureLoopRepository,
)
from reqpilotx_server.adapters.persistence.postgres_agent_structure_steers import (
    PostgresAgentStructureSteerRepository,
)
from reqpilotx_server.adapters.persistence.postgres_agent_table_materializations import (
    PostgresAgentTableMaterializationRepository,
)
from reqpilotx_server.adapters.persistence.postgres_jobs import PostgresJobQueue
from reqpilotx_server.adapters.persistence.postgres_llm_requirement_reviews import (
    PostgresLlmRequirementReviewRepository,
)
from reqpilotx_server.adapters.persistence.postgres_requirement_enrichment import (
    PostgresRequirementEnrichmentRepository,
)
from reqpilotx_server.adapters.storage.local_object_store import LocalObjectStore
from reqpilotx_server.adapters.storage.oss_object_store import AliyunOssObjectStore
from reqpilotx_server.infrastructure.postgres import PostgresDatabase
from reqpilotx_server.infrastructure.sqlite import SQLiteDatabase
from reqpilotx_server.infrastructure.runtime_settings import (
    AgentRuntimeBackend,
    DatabaseBackend,
    ObjectStoreBackend,
    RuntimeSettings,
)
from reqpilotx_server.resource_paths import postgres_migration_dir
from reqpilotx_server.ports.job_queue import JobQueue
from reqpilotx_server.ports.agent_structure_proposal_repository import (
    AgentStructureProposalRepository,
)
from reqpilotx_server.ports.agent_structure_loop_repository import AgentStructureLoopRepository
from reqpilotx_server.ports.agent_structure_steer_repository import (
    AgentStructureSteerRepository,
)
from reqpilotx_server.ports.agent_table_materialization_repository import (
    AgentTableMaterializationRepository,
)
from reqpilotx_server.ports.agent_runtime import AgentRuntimePort
from reqpilotx_server.ports.agent_structure_handoff_executor import (
    AgentStructureHandoffExecutorPort,
)
from reqpilotx_server.ports.llm_requirement_review_repository import (
    LlmRequirementReviewRepositoryPort,
)
from reqpilotx_server.ports.object_store import ObjectStore
from reqpilotx_server.ports.requirement_enrichment_repository import (
    RequirementEnrichmentRepositoryPort,
)
from reqpilotx_server.ports.source_requirement_window_executor import (
    SourceRequirementWindowExecutorPort,
)
from reqpilotx_server.ports.source_item_text_executor import SourceItemTextExecutorPort


@dataclass(slots=True)
class RuntimeContainer:
    settings: RuntimeSettings
    object_store: ObjectStore
    database: PostgresDatabase | SQLiteDatabase | None
    jobs: JobQueue | None
    llm_review_repository: LlmRequirementReviewRepositoryPort
    requirement_enrichment_repository: RequirementEnrichmentRepositoryPort
    agent_table_materialization_repository: (
        AgentTableMaterializationRepository | None
    ) = None
    agent_structure_proposal_repository: AgentStructureProposalRepository | None = None
    agent_structure_loop_repository: AgentStructureLoopRepository | None = None
    agent_structure_steer_repository: AgentStructureSteerRepository | None = None
    agent_runtime: AgentRuntimePort | None = None
    agent_structure_handoff_executor: AgentStructureHandoffExecutorPort | None = None
    source_requirement_window_executor: SourceRequirementWindowExecutorPort | None = (
        None
    )
    source_item_text_executor: SourceItemTextExecutorPort | None = None

    def close(self) -> None:
        if self.database is not None:
            self.database.close()


def build_runtime_container(
    settings: RuntimeSettings,
    *,
    apply_migrations: bool = True,
    sqlite_database_path: Path | None = None,
) -> RuntimeContainer:
    if settings.database_backend is DatabaseBackend.SQLITE_LOCAL:
        from reqpilotx_server.infrastructure.sqlite_migrations import init_local_sqlite

        sqlite_database_path = settings.sqlite_database_path
        if sqlite_database_path is None:
            raise ValueError('SQLite local runtime requires a database path.')
        if apply_migrations:
            init_local_sqlite(sqlite_database_path)

    object_store: ObjectStore
    if settings.object_store_backend is ObjectStoreBackend.LOCAL:
        object_store = LocalObjectStore(settings.object_root)
    else:
        object_store = AliyunOssObjectStore(
            region=settings.oss_region,
            bucket=settings.oss_bucket,
            endpoint=settings.oss_endpoint,
            prefix=settings.oss_prefix,
        )

    database: PostgresDatabase | SQLiteDatabase | None = None
    jobs: JobQueue | None = None
    llm_review_repository: LlmRequirementReviewRepositoryPort
    requirement_enrichment_repository: RequirementEnrichmentRepositoryPort
    agent_structure_proposal_repository: AgentStructureProposalRepository | None = None
    agent_structure_loop_repository: AgentStructureLoopRepository | None = None
    agent_structure_steer_repository: AgentStructureSteerRepository | None = None
    agent_table_materialization_repository: (
        AgentTableMaterializationRepository | None
    ) = None
    source_requirement_window_executor = None
    source_item_text_executor = None
    if settings.agent_runtime_backend is AgentRuntimeBackend.PROVIDER_TOOL_LOOP:
        from reqpilotx_server.adapters.agents.provider_window_executors import (
            build_provider_window_executor,
        )

        source_requirement_window_executor = build_provider_window_executor(settings)
        source_item_text_executor = build_provider_window_executor(settings, text=True)
    if settings.database_backend is DatabaseBackend.POSTGRESQL:
        database = PostgresDatabase(settings.database_url)
        if apply_migrations:
            database.apply_migrations(postgres_migration_dir())
        jobs = PostgresJobQueue(database)
        llm_review_repository = PostgresLlmRequirementReviewRepository(database)
        requirement_enrichment_repository = PostgresRequirementEnrichmentRepository(
            database
        )
        agent_structure_proposal_repository = PostgresAgentStructureProposalRepository(
            database
        )
        agent_structure_loop_repository = PostgresAgentStructureLoopRepository(database)
        agent_structure_steer_repository = PostgresAgentStructureSteerRepository(
            database
        )
        agent_table_materialization_repository = (
            PostgresAgentTableMaterializationRepository(database)
        )
    else:
        if sqlite_database_path is None:
            raise ValueError(
                "The isolated SQLite test adapter requires sqlite_database_path."
            )
        from reqpilotx_server.adapters.persistence.sqlite_llm_requirement_reviews import (
            SQLiteLlmRequirementReviewRepository,
        )
        from reqpilotx_server.adapters.persistence.sqlite_requirement_enrichment import (
            SQLiteRequirementEnrichmentRepository,
        )

        llm_review_repository = SQLiteLlmRequirementReviewRepository(
            sqlite_database_path
        )
        requirement_enrichment_repository = SQLiteRequirementEnrichmentRepository(
            sqlite_database_path
        )
    if settings.database_backend is DatabaseBackend.SQLITE_LOCAL:
        from reqpilotx_server.adapters.persistence.sqlite_agent_repositories import (
            SQLiteAgentStructureLoopRepository,
            SQLiteAgentStructureProposalRepository,
            SQLiteAgentStructureSteerRepository,
            SQLiteAgentTableMaterializationRepository,
        )
        from reqpilotx_server.adapters.persistence.sqlite_jobs import SQLiteJobQueue

        assert sqlite_database_path is not None
        database = SQLiteDatabase(sqlite_database_path)
        jobs = SQLiteJobQueue(database)
        agent_structure_loop_repository = SQLiteAgentStructureLoopRepository(database)
        agent_structure_proposal_repository = SQLiteAgentStructureProposalRepository(database)
        agent_structure_steer_repository = SQLiteAgentStructureSteerRepository(database)
        agent_table_materialization_repository = SQLiteAgentTableMaterializationRepository(database)

    return RuntimeContainer(
        settings=settings,
        object_store=object_store,
        database=database,
        jobs=jobs,
        llm_review_repository=llm_review_repository,
        requirement_enrichment_repository=requirement_enrichment_repository,
        agent_table_materialization_repository=(agent_table_materialization_repository),
        agent_structure_proposal_repository=agent_structure_proposal_repository,
        agent_structure_loop_repository=agent_structure_loop_repository,
        agent_structure_steer_repository=agent_structure_steer_repository,
        source_requirement_window_executor=source_requirement_window_executor,
        source_item_text_executor=source_item_text_executor,
    )


__all__ = ["RuntimeContainer", "build_runtime_container"]
