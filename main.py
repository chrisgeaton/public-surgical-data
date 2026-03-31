#!/usr/bin/env python
"""
Surgical Data Collection Pipeline - CLI Entry Point

Usage:
    python main.py collect <source>     # Collect data from a source
    python main.py status               # Show collection status
    python main.py list-sources         # List all sources
    python main.py test-connection <source>  # Test source connection

For more information:
    python main.py --help
"""
from surgical_data.cli import main

if __name__ == "__main__":
    main()
