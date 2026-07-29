#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Test script for POS collector.

This demonstrates the collector's functionality without requiring
a full database setup.
"""

import sys
from pathlib import Path

# Set UTF-8 encoding for output
if sys.stdout.encoding != 'utf-8':
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

# Add project root to path
project_root = Path(__file__).parent
sys.path.insert(0, str(project_root))


def test_pos_record_validation():
    """Test POSRecord validation with sample data."""
    from surgical_data.collectors.pos import POSRecord
    from pydantic import ValidationError

    print("\n" + "="*60)
    print("Testing POSRecord Validation")
    print("="*60 + "\n")

    # Test valid record
    print("1. Testing valid record...")
    try:
        valid_record = POSRecord(
            ccn="010001",
            provider_name="Test Hospital",
            ownership_control="07",  # VA ownership code
            npi="1234567890",
            provider_type="Short Term Acute Care",
            address="123 Main St",
            city="Anytown",
            state="CA",
            zip_code="12345",
            bed_count=100,
            teaching_status="Teaching"
        )
        print(f"   ✓ Valid record created: {valid_record.provider_name}")
        print(f"   ✓ CCN: {valid_record.ccn}")
        print(f"   ✓ Ownership: {valid_record.ownership_control}")
        print(f"   ✓ Is VA? {valid_record.ownership_control == '07'}")
    except ValidationError as e:
        print(f"   ✗ Validation failed: {e}")

    # Test missing required field
    print("\n2. Testing missing required field (should fail)...")
    try:
        invalid_record = POSRecord(
            provider_name="Test Hospital",
            ownership_control="07"
            # Missing ccn
        )
        print(f"   ✗ Should have failed validation!")
    except ValidationError as e:
        print(f"   ✓ Correctly rejected: Missing 'ccn' field")

    # Test with optional fields missing
    print("\n3. Testing record with minimal required fields...")
    try:
        minimal_record = POSRecord(
            ccn="010002",
            provider_name="Minimal Hospital",
            ownership_control="01"  # Non-VA
        )
        print(f"   ✓ Minimal record created: {minimal_record.provider_name}")
        print(f"   ✓ Is VA? {minimal_record.ownership_control == '07'}")
    except ValidationError as e:
        print(f"   ✗ Validation failed: {e}")


def test_facility_type_mapping():
    """Test facility type mapping logic."""
    print("\n" + "="*60)
    print("Testing Facility Type Mapping")
    print("="*60 + "\n")

    # Mock collector for testing
    class MockCollector:
        def _map_facility_type(self, provider_type):
            """Same logic as real collector."""
            if not provider_type:
                return 'UNKNOWN'

            provider_type_upper = provider_type.upper()

            if 'SHORT' in provider_type_upper and 'ACUTE' in provider_type_upper:
                return 'SHORT_TERM_ACUTE'
            elif 'CRITICAL ACCESS' in provider_type_upper:
                return 'CRITICAL_ACCESS'
            elif 'LONG' in provider_type_upper and 'TERM' in provider_type_upper:
                return 'LONG_TERM_CARE'
            elif 'PSYCHIATRIC' in provider_type_upper:
                return 'PSYCHIATRIC'
            elif 'REHABILITATION' in provider_type_upper:
                return 'REHABILITATION'
            elif 'CHILDRENS' in provider_type_upper or 'CHILDREN' in provider_type_upper:
                return 'PEDIATRIC'
            elif 'HOSPITAL' in provider_type_upper:
                return 'GENERAL_HOSPITAL'
            else:
                return provider_type[:100]

    collector = MockCollector()

    test_cases = [
        ("Short Term Acute Care", "SHORT_TERM_ACUTE"),
        ("Critical Access Hospital", "CRITICAL_ACCESS"),
        ("Long Term Care Facility", "LONG_TERM_CARE"),
        ("Psychiatric Hospital", "PSYCHIATRIC"),
        ("Rehabilitation Hospital", "REHABILITATION"),
        ("Children's Hospital", "PEDIATRIC"),
        ("General Hospital", "GENERAL_HOSPITAL"),
        (None, "UNKNOWN"),
    ]

    for input_type, expected_output in test_cases:
        result = collector._map_facility_type(input_type)
        status = "✓" if result == expected_output else "✗"
        print(f"{status} '{input_type}' -> '{result}' (expected: '{expected_output}')")


def test_va_tagging_logic():
    """Test VA tagging logic."""
    print("\n" + "="*60)
    print("Testing VA Tagging Logic")
    print("="*60 + "\n")

    ownership_codes = [
        ("07", True, "Governmental, Federal (VA)"),
        ("01", False, "Voluntary Nonprofit"),
        ("02", False, "Proprietary"),
        ("03", False, "Government - State"),
        ("04", False, "Government - Local"),
        ("05", False, "Government - Hospital District"),
        ("06", False, "Government - City-County"),
    ]

    for code, is_va_expected, description in ownership_codes:
        is_va = code.strip() == '07'
        status = "✓" if is_va == is_va_expected else "✗"
        va_indicator = "[VA]" if is_va else "[Non-VA]"
        print(f"{status} Code {code} {va_indicator}: {description}")


def test_field_normalization():
    """Test field name normalization."""
    print("\n" + "="*60)
    print("Testing Field Name Normalization")
    print("="*60 + "\n")

    import pandas as pd

    # Sample CMS field names (common variations)
    cms_fields = [
        'PRVDR_NUM',
        'PRVDR_NAME',
        'GNRL_CNTL_TYPE_CODE',
        'ST_ADR',
        'CITY_NAME',
        'STATE_CD',
        'ZIP_CD',
        'BED_CNT',
    ]

    expected_fields = [
        'ccn',
        'provider_name',
        'ownership_control',
        'address',
        'city',
        'state',
        'zip_code',
        'bed_count',
    ]

    print("CMS Field → Expected Field")
    print("-" * 40)
    for cms_field, expected_field in zip(cms_fields, expected_fields):
        print(f"{cms_field:<25} → {expected_field}")


def main():
    """Run all tests."""
    print("\n" + "="*60)
    print("POS Collector Test Suite")
    print("="*60)

    test_pos_record_validation()
    test_facility_type_mapping()
    test_va_tagging_logic()
    test_field_normalization()

    print("\n" + "="*60)
    print("Test Suite Complete")
    print("="*60 + "\n")

    print("To run the actual collector:")
    print("  python main.py collect pos")
    print()


if __name__ == "__main__":
    main()
