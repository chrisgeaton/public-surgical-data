"""
CLI interface for surgical data collection pipeline.

Commands:
    collect <source>  - Run collection for a specific data source
    status           - Show collection run history
    list-sources     - List all configured data sources
"""
import click
import importlib
from typing import Optional
from surgical_data.logger import setup_logging, get_logger
from surgical_data.database import get_session
from surgical_data.core.models import CollectionRun, DataSource
from surgical_data.config import config
from datetime import datetime
from sqlalchemy import select

# Initialize logging
setup_logging()
logger = get_logger(__name__)


@click.group()
@click.version_option(version=config.app_config['app']['version'])
def main():
    """Surgical Data Collection Pipeline - LiveData Healthcare Analytics"""
    pass


@main.command()
@click.argument('source')
@click.option('--force', is_flag=True, help='Force collection even if recently run')
def collect(source: str, force: bool):
    """
    Collect data from a specific source.

    SOURCE: Name of the data source (e.g., 'pos', 'cms_mpop')
    """
    logger.info(f"CLI: collect command invoked", source=source, force=force)

    # Check if source exists in config
    if source not in config.sources['sources']:
        click.echo(f"[X] Error: Source '{source}' not found in configuration", err=True)
        click.echo(f"\nAvailable sources:")
        for src_name in config.sources['sources'].keys():
            click.echo(f"  - {src_name}")
        return 1

    # Check if source is enabled
    source_config = config.sources['sources'][source]
    if not source_config.get('enabled', True):
        click.echo(f"[X] Error: Source '{source}' is disabled in configuration", err=True)
        click.echo(f"Enable it in config/sources.yaml to proceed")
        return 1

    click.echo(f"\n[*] Starting collection for: {source_config['name']}")
    click.echo(f"   Description: {source_config['description']}")
    click.echo(f"   Type: {source_config['source_type']}\n")

    try:
        # Dynamic import of collector module
        collector_module = importlib.import_module(f"surgical_data.collectors.{source}")
        collector_class = getattr(collector_module, "Collector")

        # Instantiate and run collector
        collector = collector_class(source_code=source)

        click.echo("Collecting data... (this may take a while)\n")
        rows = collector.collect()

        click.echo(f"\n[OK] Successfully collected {rows:,} rows from {source}")
        click.echo(f"  Run ID: {collector.run_id}")
        click.echo(f"  Completed at: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")

        return 0

    except ModuleNotFoundError:
        click.echo(f"[X] Error: Collector not found for source '{source}'", err=True)
        click.echo(f"  Expected file: surgical_data/collectors/{source}.py", err=True)
        click.echo(f"  Implement the collector class and try again.", err=True)
        logger.error(f"Collector module not found: {source}")
        return 1

    except AttributeError:
        click.echo(f"[X] Error: Collector class not found in module '{source}'", err=True)
        click.echo(f"  Each collector must have a class named 'Collector'", err=True)
        logger.error(f"Collector class not found in module: {source}")
        return 1

    except Exception as e:
        click.echo(f"\n[X] Collection failed: {str(e)}", err=True)
        logger.error(f"Collection failed for {source}", exc_info=True, error=str(e))
        return 1


@main.command()
@click.option('--detailed', is_flag=True, help='Show detailed status for each source')
@click.option('--limit', default=10, help='Number of recent runs to show')
def status(detailed: bool, limit: int):
    """
    Show collection status and statistics.
    """
    session = get_session()

    try:
        if detailed:
            # Show detailed status from database
            click.echo("\n╔══════════════════════════════════════════════════════════════╗")
            click.echo("║       Surgical Data Collection - Detailed Status            ║")
            click.echo("╚══════════════════════════════════════════════════════════════╝\n")

            # Get all sources from database
            stmt = select(DataSource).order_by(DataSource.source_code)
            sources = session.execute(stmt).scalars().all()

            if not sources:
                click.echo("No data sources registered in database yet.")
                click.echo("Run collection for a source to register it.")
                return

            for source in sources:
                # Get most recent run for this source
                run_stmt = (select(CollectionRun)
                           .where(CollectionRun.source_id == source.source_id)
                           .order_by(CollectionRun.started_at.desc())
                           .limit(1))
                recent_run = session.execute(run_stmt).scalar_one_or_none()

                click.echo(f"Source: {source.source_name} ({source.source_code})")
                click.echo(f"  Type: {source.source_type}")
                click.echo(f"  Frequency: {source.update_frequency}")
                click.echo(f"  Active: {'Yes' if source.is_active else 'No'}")

                if recent_run:
                    click.echo(f"  Last Run: {recent_run.started_at.strftime('%Y-%m-%d %H:%M:%S')}")
                    click.echo(f"  Status: {recent_run.status}")
                    click.echo(f"  Records Loaded: {recent_run.records_loaded or 0:,}")
                    if recent_run.error_message:
                        click.echo(f"  Last Error: {recent_run.error_message[:100]}...")
                else:
                    click.echo(f"  Last Run: Never")

                click.echo()

        else:
            # Show summary of recent runs
            click.echo("\n== Recent collection runs:\n")

            stmt = (select(CollectionRun)
                   .order_by(CollectionRun.started_at.desc())
                   .limit(limit))
            recent_runs = session.execute(stmt).scalars().all()

            if not recent_runs:
                click.echo("No collection runs found in database.")
                click.echo("Run 'python main.py collect <source>' to start collecting data.")
                return

            # Header
            click.echo(f"{'Status':<8} {'Source':<30} {'Started':<20} {'Records':<12} {'Duration'}")
            click.echo("-" * 90)

            for run in recent_runs:
                status_icon = "[OK]" if run.status == "COMPLETED" else ("[X]" if run.status == "FAILED" else "[...]")
                source_name = run.source.source_code if run.source else "Unknown"
                started = run.started_at.strftime('%Y-%m-%d %H:%M') if run.started_at else "N/A"
                records = f"{run.records_loaded or 0:,}" if run.records_loaded else "0"

                if run.completed_at and run.started_at:
                    duration_seconds = (run.completed_at - run.started_at).total_seconds()
                    if duration_seconds < 60:
                        duration = f"{duration_seconds:.0f}s"
                    elif duration_seconds < 3600:
                        duration = f"{duration_seconds/60:.1f}m"
                    else:
                        duration = f"{duration_seconds/3600:.1f}h"
                else:
                    duration = "running..."

                click.echo(f"{status_icon:<8} {source_name:<30} {started:<20} {records:<12} {duration}")

            click.echo()

    except Exception as e:
        click.echo(f"[X] Error fetching status: {str(e)}", err=True)
        logger.error("Status command failed", exc_info=True)
        return 1
    finally:
        session.close()


@main.command(name='list-sources')
@click.option('--enabled-only', is_flag=True, help='Show only enabled sources')
def list_sources(enabled_only: bool):
    """
    List all configured data sources.
    """
    click.echo("\n== Configured data sources:\n")

    # Header
    click.echo(f"{'Status':<8} {'Source ID':<20} {'Name':<40} {'Type':<12} {'Scopes'}")
    click.echo("-" * 110)

    for source_id, source_config in config.sources['sources'].items():
        enabled = source_config.get('enabled', True)

        if enabled_only and not enabled:
            continue

        status_icon = "[OK]" if enabled else "[X]"
        name = source_config['name']
        source_type = source_config.get('source_type', 'UNKNOWN')
        scopes = ", ".join(source_config.get('scopes', []))

        click.echo(f"{status_icon:<8} {source_id:<20} {name:<40} {source_type:<12} {scopes}")

    click.echo()


@main.command()
@click.argument('source')
def test_connection(source: str):
    """
    Test connection to a data source without collecting data.

    SOURCE: Name of the data source (e.g., 'pos', 'cms_mpop')
    """
    # Check if source exists
    if source not in config.sources['sources']:
        click.echo(f"[X] Error: Source '{source}' not found in configuration", err=True)
        return 1

    source_config = config.sources['sources'][source]
    click.echo(f"\n[*] Testing connection to: {source_config['name']}")
    click.echo(f"   Base URL: {source_config.get('base_url', 'N/A')}")
    click.echo(f"   Type: {source_config['source_type']}\n")

    try:
        # Try to import collector
        collector_module = importlib.import_module(f"surgical_data.collectors.{source}")
        collector_class = getattr(collector_module, "Collector")

        click.echo("[OK] Collector module loaded successfully")

        # Instantiate (but don't run collect())
        collector = collector_class(source_code=source)
        click.echo("[OK] Collector instantiated successfully")

        # If collector has a test_connection method, call it
        if hasattr(collector, 'test_connection'):
            collector.test_connection()
            click.echo("[OK] Connection test passed")
        else:
            click.echo("[i] No test_connection() method defined in collector")

        click.echo("\n[OK] All checks passed!")
        return 0

    except Exception as e:
        click.echo(f"\n[X] Connection test failed: {str(e)}", err=True)
        logger.error(f"Connection test failed for {source}", exc_info=True)
        return 1


if __name__ == "__main__":
    main()
