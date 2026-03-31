"""
Database connection management using SQLAlchemy.

Provides connection pooling and session management.
"""

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, Session, DeclarativeBase
from sqlalchemy.pool import QueuePool
from typing import Optional
from contextlib import contextmanager

# Will be imported by config, so avoid circular import
import os


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy models."""
    pass


# Global engine instance
_engine = None
_session_factory = None


def get_engine(database_url: Optional[str] = None):
    """Get or create SQLAlchemy engine with connection pooling.

    Args:
        database_url: PostgreSQL connection URL. If None, loads from environment.

    Returns:
        SQLAlchemy engine instance
    """
    global _engine

    if _engine is None:
        if database_url is None:
            database_url = os.getenv("DATABASE_URL")
            if not database_url:
                raise ValueError(
                    "DATABASE_URL environment variable is not set. "
                    "Please check your .env file."
                )

        # Load pool configuration from config if available
        try:
            from surgical_data.config import config
            db_config = config.app_config.get("database", {})
            pool_size = db_config.get("pool_size", 5)
            pool_recycle = db_config.get("pool_recycle", 3600)
            echo = db_config.get("echo", False)
        except (ImportError, Exception):
            # Fallback defaults if config not available
            pool_size = 5
            pool_recycle = 3600
            echo = False

        _engine = create_engine(
            database_url,
            poolclass=QueuePool,
            pool_size=pool_size,
            pool_recycle=pool_recycle,
            pool_pre_ping=True,  # Verify connections before using
            echo=echo,  # Log SQL queries if enabled
        )

        # Set up event listeners for better PostgreSQL support
        @event.listens_for(_engine, "connect")
        def receive_connect(dbapi_conn, connection_record):
            """Configure PostgreSQL connection on connect."""
            # Set timezone to UTC
            cursor = dbapi_conn.cursor()
            cursor.execute("SET timezone='UTC'")
            cursor.close()

    return _engine


def get_session_factory():
    """Get or create the session factory.

    Returns:
        SQLAlchemy sessionmaker instance
    """
    global _session_factory

    if _session_factory is None:
        engine = get_engine()
        _session_factory = sessionmaker(
            bind=engine,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False
        )

    return _session_factory


def get_session() -> Session:
    """Get a new database session.

    Returns:
        SQLAlchemy Session instance

    Usage:
        session = get_session()
        try:
            # Use session
            session.add(obj)
            session.commit()
        finally:
            session.close()

        Or use with context manager:
        with session_scope() as session:
            session.add(obj)
            # Automatically commits and closes
    """
    session_factory = get_session_factory()
    return session_factory()


@contextmanager
def session_scope():
    """Provide a transactional scope around a series of operations.

    Automatically commits on success and rolls back on error.

    Usage:
        with session_scope() as session:
            session.add(my_object)
            # Commit happens automatically
    """
    session = get_session()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def reset_engine():
    """Reset the global engine instance.

    Useful for testing or when switching databases.
    """
    global _engine, _session_factory

    if _engine is not None:
        _engine.dispose()
        _engine = None
        _session_factory = None
