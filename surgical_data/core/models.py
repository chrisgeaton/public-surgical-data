"""
SQLAlchemy ORM models for metadata and tracking tables.

Models correspond to tables defined in sql/schema/01_metadata_tables.sql
"""

from sqlalchemy import (
    Column, Integer, String, Boolean, Text, TIMESTAMP,
    Numeric, ForeignKey, ARRAY
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func
from datetime import datetime
from typing import Optional

from surgical_data.database import Base


class DataSource(Base):
    """Registry of all data sources.

    Tracks configuration and metadata for each external data source.
    """
    __tablename__ = "data_sources"

    source_id = Column(Integer, primary_key=True, autoincrement=True)
    source_code = Column(String(50), unique=True, nullable=False, index=True)
    source_name = Column(String(255), nullable=False)
    source_type = Column(String(50), nullable=False)  # 'API', 'DOWNLOAD', 'FTP'
    base_url = Column(Text)
    description = Column(Text)
    update_frequency = Column(String(50))  # 'MONTHLY', 'QUARTERLY', 'ANNUAL'
    is_active = Column(Boolean, default=True)
    metadata_ = Column('metadata', JSONB)
    created_at = Column(TIMESTAMP, default=func.now())
    updated_at = Column(TIMESTAMP, default=func.now(), onupdate=func.now())

    def __repr__(self) -> str:
        return f"<DataSource(source_code='{self.source_code}', name='{self.source_name}')>"


class DataSourceScope(Base):
    """Many-to-many mapping of data sources to scope areas.

    Links sources to the analytical scopes they support
    (OR_UTILIZATION, CASE_VOLUME, COMPLICATIONS, COST, WORKFORCE).
    """
    __tablename__ = "data_source_scopes"

    source_id = Column(Integer, ForeignKey("data_sources.source_id"), primary_key=True)
    scope_area = Column(String(100), nullable=False, primary_key=True)
    is_primary = Column(Boolean, default=False)

    def __repr__(self) -> str:
        return f"<DataSourceScope(source_id={self.source_id}, scope='{self.scope_area}')>"


class CollectionRun(Base):
    """Track every ETL execution.

    Records the status, timing, and statistics for each collection run.
    """
    __tablename__ = "collection_runs"

    run_id = Column(Integer, primary_key=True, autoincrement=True)
    source_id = Column(Integer, ForeignKey("data_sources.source_id"))
    run_type = Column(String(50), nullable=False)  # 'FULL_REFRESH', 'INCREMENTAL'
    status = Column(String(50), nullable=False)  # 'STARTED', 'RUNNING', 'COMPLETED', 'FAILED'
    started_at = Column(TIMESTAMP, nullable=False, index=True)
    completed_at = Column(TIMESTAMP)
    records_extracted = Column(Integer)
    records_staged = Column(Integer)
    records_loaded = Column(Integer)
    records_rejected = Column(Integer)
    error_message = Column(Text)
    metadata_ = Column('metadata', JSONB)
    created_by = Column(String(100))

    def __repr__(self) -> str:
        return (
            f"<CollectionRun(run_id={self.run_id}, source_id={self.source_id}, "
            f"status='{self.status}', started_at='{self.started_at}')>"
        )

    @property
    def duration_seconds(self) -> Optional[float]:
        """Calculate run duration in seconds.

        Returns:
            Duration in seconds if completed, None otherwise
        """
        if self.completed_at and self.started_at:
            delta = self.completed_at - self.started_at
            return delta.total_seconds()
        return None


class DataQualityCheck(Base):
    """Catalog of data quality rules.

    Defines validation checks to be run during ETL processes.
    """
    __tablename__ = "data_quality_checks"

    check_id = Column(Integer, primary_key=True, autoincrement=True)
    check_code = Column(String(100), unique=True, nullable=False)
    check_name = Column(String(255), nullable=False)
    check_type = Column(String(50), nullable=False)  # 'COMPLETENESS', 'VALIDITY', 'CONSISTENCY'
    severity = Column(String(20), nullable=False)  # 'CRITICAL', 'WARNING', 'INFO'
    description = Column(Text)
    sql_query = Column(Text)
    threshold_value = Column(Numeric)
    is_active = Column(Boolean, default=True)
    applies_to_sources = Column(ARRAY(Integer))  # Array of source_ids

    def __repr__(self) -> str:
        return f"<DataQualityCheck(code='{self.check_code}', type='{self.check_type}')>"


class DataQualityResult(Base):
    """Data quality check results per collection run.

    Stores the outcome of DQ checks for auditing and monitoring.
    """
    __tablename__ = "data_quality_results"

    result_id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(Integer, ForeignKey("collection_runs.run_id", ondelete="CASCADE"), index=True)
    check_id = Column(Integer, ForeignKey("data_quality_checks.check_id"))
    passed = Column(Boolean, nullable=False)
    records_checked = Column(Integer)
    records_failed = Column(Integer)
    failure_rate = Column(Numeric(5, 2))
    result_details = Column(JSONB)
    checked_at = Column(TIMESTAMP, default=func.now())

    def __repr__(self) -> str:
        return (
            f"<DataQualityResult(result_id={self.result_id}, run_id={self.run_id}, "
            f"passed={self.passed})>"
        )
