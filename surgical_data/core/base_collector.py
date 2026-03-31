"""
Abstract base class for all data collectors.

Defines the ETL pattern that all collectors must follow:
Extract → Validate → Stage → Transform → Load
"""

from abc import ABC, abstractmethod
from typing import Any, Optional, Dict, List
from datetime import datetime
import traceback

from surgical_data.logger import get_logger
from surgical_data.database import get_session, session_scope
from surgical_data.core.models import CollectionRun, DataSource


class BaseCollector(ABC):
    """Abstract base class for all data collectors.

    Provides a consistent ETL framework with automatic tracking,
    error handling, and logging.

    Subclasses must implement:
    - extract(): Pull data from source
    - validate(): Validate extracted data
    - transform(): Transform to target schema
    - load(): Load into database

    Optional to override:
    - stage(): Store in staging tables (has default implementation)
    """

    def __init__(
        self,
        source_code: Optional[str] = None,
        run_type: str = "FULL_REFRESH"
    ):
        """Initialize the collector.

        Args:
            source_code: Data source identifier. If None, derived from class name.
            run_type: Type of collection run ('FULL_REFRESH' or 'INCREMENTAL')
        """
        # Derive source_code from module name if not provided
        if source_code is None:
            # e.g., surgical_data.collectors.cms_mpop -> cms_mpop
            module_parts = self.__class__.__module__.split('.')
            self.source_code = module_parts[-1] if module_parts else "unknown"
        else:
            self.source_code = source_code

        self.run_type = run_type
        self.logger = get_logger(__name__).bind(
            source=self.source_code,
            collector=self.__class__.__name__
        )

        # Database session (use with caution; prefer session_scope for transactions)
        self.session = get_session()

        # Collection run tracking
        self.run_id: Optional[int] = None
        self.source_id: Optional[int] = None

        # Statistics
        self.stats = {
            "extracted": 0,
            "validated": 0,
            "staged": 0,
            "transformed": 0,
            "loaded": 0,
            "rejected": 0
        }

    def collect(self) -> int:
        """Main ETL orchestration method.

        Executes the full ETL pipeline:
        1. Creates collection_run record
        2. Calls extract() → validate() → stage() → transform() → load()
        3. Updates collection_run with results
        4. Handles errors and logging

        Returns:
            Number of records successfully loaded

        Raises:
            Exception: Re-raises any exception after logging and updating run status
        """
        self.logger.info("collection_started", run_type=self.run_type)
        started_at = datetime.utcnow()

        # Look up or create data source record
        self._initialize_source()

        # Create collection_run record
        collection_run = CollectionRun(
            source_id=self.source_id,
            run_type=self.run_type,
            status="STARTED",
            started_at=started_at,
            created_by="system"
        )

        try:
            with session_scope() as session:
                session.add(collection_run)
                session.flush()  # Get the run_id
                self.run_id = collection_run.run_id

            self.logger = self.logger.bind(run_id=self.run_id)
            self.logger.info("collection_run_created")

            # ETL Pipeline stages
            self.logger.info("stage_extract_started")
            raw_data = self.extract()
            self.stats["extracted"] = self._count_records(raw_data)
            self.logger.info("stage_extract_completed", records=self.stats["extracted"])

            self.logger.info("stage_validate_started")
            validated_data = self.validate(raw_data)
            self.stats["validated"] = self._count_records(validated_data)
            self.stats["rejected"] = self.stats["extracted"] - self.stats["validated"]
            self.logger.info(
                "stage_validate_completed",
                validated=self.stats["validated"],
                rejected=self.stats["rejected"]
            )

            self.logger.info("stage_stage_started")
            staged_data = self.stage(validated_data)
            self.stats["staged"] = self._count_records(staged_data)
            self.logger.info("stage_stage_completed", records=self.stats["staged"])

            self.logger.info("stage_transform_started")
            transformed_data = self.transform(staged_data)
            self.stats["transformed"] = self._count_records(transformed_data)
            self.logger.info("stage_transform_completed", records=self.stats["transformed"])

            self.logger.info("stage_load_started")
            rows_loaded = self.load(transformed_data)
            self.stats["loaded"] = rows_loaded
            self.logger.info("stage_load_completed", records=self.stats["loaded"])

            # Update collection_run record with success
            with session_scope() as session:
                run = session.query(CollectionRun).filter_by(run_id=self.run_id).first()
                if run:
                    run.status = "COMPLETED"
                    run.completed_at = datetime.utcnow()
                    run.records_extracted = self.stats["extracted"]
                    run.records_staged = self.stats["staged"]
                    run.records_loaded = self.stats["loaded"]
                    run.records_rejected = self.stats["rejected"]

            self.logger.info("collection_completed", **self.stats)
            return self.stats["loaded"]

        except Exception as e:
            # Log error with full traceback
            error_msg = str(e)
            error_trace = traceback.format_exc()
            self.logger.error(
                "collection_failed",
                error=error_msg,
                traceback=error_trace,
                **self.stats
            )

            # Update collection_run record with failure
            try:
                with session_scope() as session:
                    run = session.query(CollectionRun).filter_by(run_id=self.run_id).first()
                    if run:
                        run.status = "FAILED"
                        run.completed_at = datetime.utcnow()
                        run.error_message = f"{error_msg}\n\n{error_trace}"
                        run.records_extracted = self.stats["extracted"]
                        run.records_staged = self.stats["staged"]
                        run.records_loaded = self.stats["loaded"]
                        run.records_rejected = self.stats["rejected"]
            except Exception as update_error:
                self.logger.error(
                    "failed_to_update_run_status",
                    error=str(update_error)
                )

            # Re-raise the original exception
            raise

        finally:
            # Clean up session
            if self.session:
                self.session.close()

    def _initialize_source(self) -> None:
        """Look up or create the data source record.

        Sets self.source_id from the database.
        """
        with session_scope() as session:
            source = session.query(DataSource).filter_by(
                source_code=self.source_code
            ).first()

            if not source:
                # Create source if it doesn't exist
                source = DataSource(
                    source_code=self.source_code,
                    source_name=self.source_code.replace('_', ' ').title(),
                    source_type="UNKNOWN",
                    is_active=True
                )
                session.add(source)
                session.flush()
                self.logger.warning("data_source_created", source_code=self.source_code)

            self.source_id = source.source_id

    def _count_records(self, data: Any) -> int:
        """Count records in various data structures.

        Args:
            data: Data to count (list, dict, or other)

        Returns:
            Number of records
        """
        if isinstance(data, list):
            return len(data)
        elif isinstance(data, dict):
            return len(data)
        elif hasattr(data, '__len__'):
            return len(data)
        else:
            return 0

    # Abstract methods that must be implemented by subclasses

    @abstractmethod
    def extract(self) -> Any:
        """Extract raw data from the source.

        Returns:
            Raw data (typically list of dicts, DataFrame, or raw response)

        Raises:
            NotImplementedError: If not implemented by subclass
        """
        raise NotImplementedError("Subclass must implement extract()")

    @abstractmethod
    def validate(self, data: Any) -> Any:
        """Validate extracted data using Pydantic models or custom logic.

        Args:
            data: Raw extracted data

        Returns:
            Validated data (usually filtered list with invalid records removed)

        Raises:
            NotImplementedError: If not implemented by subclass
        """
        raise NotImplementedError("Subclass must implement validate()")

    @abstractmethod
    def transform(self, data: Any) -> Any:
        """Transform staged data to target schema.

        Args:
            data: Staged/validated data

        Returns:
            Transformed data ready for loading

        Raises:
            NotImplementedError: If not implemented by subclass
        """
        raise NotImplementedError("Subclass must implement transform()")

    @abstractmethod
    def load(self, data: Any) -> int:
        """Load transformed data into core tables.

        Args:
            data: Transformed data

        Returns:
            Number of records loaded

        Raises:
            NotImplementedError: If not implemented by subclass
        """
        raise NotImplementedError("Subclass must implement load()")

    # Optional method with default implementation

    def stage(self, data: Any) -> Any:
        """Stage validated data in staging.raw_extracts table.

        This is a default implementation that can be overridden.
        By default, it just passes through the data.

        For production use, consider implementing actual staging:
        - Insert records into staging.raw_extracts as JSONB
        - Track run_id and source_id
        - Set validation_status

        Args:
            data: Validated data

        Returns:
            Staged data (or reference to staged records)
        """
        # Default implementation: pass through
        # Subclasses can override to implement actual staging to database
        self.logger.debug("stage_default_passthrough")
        return data
