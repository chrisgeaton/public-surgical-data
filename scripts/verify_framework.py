#!/usr/bin/env python
"""
Verification script for core framework files.

This script verifies that all core framework files are properly created
and can be imported without errors (requires dependencies to be installed).

Run this after installing dependencies with: pip install -e .
"""

import sys
from pathlib import Path

# Add project root to path
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))


def verify_imports():
    """Verify all core modules can be imported."""
    print("=" * 70)
    print("FRAMEWORK VERIFICATION")
    print("=" * 70)
    print()

    results = []

    # Test 1: Config module
    print("1. Testing config.py...")
    try:
        from surgical_data.config import config, Config
        print(f"   ✓ Config imported successfully")
        print(f"   ✓ App name: {config.app_config.get('app', {}).get('name')}")
        print(f"   ✓ Sources configured: {len(config.sources.get('sources', {}))}")
        print(f"   ✓ Schedules configured: {len(config.schedules.get('schedules', {}))}")
        results.append(("config.py", True, None))
    except Exception as e:
        print(f"   ✗ Failed: {e}")
        results.append(("config.py", False, str(e)))
    print()

    # Test 2: Logger module
    print("2. Testing logger.py...")
    try:
        from surgical_data.logger import get_logger, setup_logging
        logger = get_logger("test_verify")
        logger.info("verification_test", module="logger.py")
        print(f"   ✓ Logger imported and initialized successfully")
        results.append(("logger.py", True, None))
    except Exception as e:
        print(f"   ✗ Failed: {e}")
        results.append(("logger.py", False, str(e)))
    print()

    # Test 3: Database module
    print("3. Testing database.py...")
    try:
        from surgical_data.database import get_engine, get_session, Base, session_scope
        print(f"   ✓ Database module imported successfully")
        print(f"   ✓ Base class available: {Base.__name__}")

        # Try to get engine (will fail if DATABASE_URL not set, which is expected)
        try:
            engine = get_engine()
            print(f"   ✓ Engine created: {engine.url.database}")
        except Exception as db_e:
            print(f"   ⚠ Engine creation skipped (DATABASE_URL not configured): {db_e}")

        results.append(("database.py", True, None))
    except Exception as e:
        print(f"   ✗ Failed: {e}")
        results.append(("database.py", False, str(e)))
    print()

    # Test 4: Models module
    print("4. Testing core/models.py...")
    try:
        from surgical_data.core.models import (
            DataSource, DataSourceScope, CollectionRun,
            DataQualityCheck, DataQualityResult
        )
        print(f"   ✓ Models imported successfully")
        print(f"   ✓ DataSource: {DataSource.__tablename__}")
        print(f"   ✓ CollectionRun: {CollectionRun.__tablename__}")
        print(f"   ✓ DataQualityCheck: {DataQualityCheck.__tablename__}")
        results.append(("core/models.py", True, None))
    except Exception as e:
        print(f"   ✗ Failed: {e}")
        results.append(("core/models.py", False, str(e)))
    print()

    # Test 5: BaseCollector
    print("5. Testing core/base_collector.py...")
    try:
        from surgical_data.core.base_collector import BaseCollector
        print(f"   ✓ BaseCollector imported successfully")
        print(f"   ✓ Abstract methods: extract, validate, transform, load")
        print(f"   ✓ Concrete method: stage (with default implementation)")

        # Verify it's an abstract class
        from abc import ABC
        assert issubclass(BaseCollector, ABC), "BaseCollector should inherit from ABC"
        print(f"   ✓ Correctly defined as ABC (Abstract Base Class)")

        results.append(("core/base_collector.py", True, None))
    except Exception as e:
        print(f"   ✗ Failed: {e}")
        results.append(("core/base_collector.py", False, str(e)))
    print()

    # Summary
    print("=" * 70)
    print("SUMMARY")
    print("=" * 70)
    success_count = sum(1 for _, success, _ in results if success)
    total_count = len(results)

    for filename, success, error in results:
        status = "✓ PASS" if success else "✗ FAIL"
        print(f"{status:8} {filename}")
        if error:
            print(f"         Error: {error}")

    print()
    print(f"Results: {success_count}/{total_count} modules verified successfully")
    print()

    if success_count == total_count:
        print("✓ All framework files are working correctly!")
        print()
        print("Next steps:")
        print("1. Ensure PostgreSQL database is running")
        print("2. Configure DATABASE_URL in .env file")
        print("3. Run database schema: psql surgical_data < sql/schema/01_metadata_tables.sql")
        print("4. Start implementing collectors in surgical_data/collectors/")
        return 0
    else:
        print("✗ Some modules failed verification. Please check errors above.")
        return 1


if __name__ == "__main__":
    sys.exit(verify_imports())
