"""
Main entry point for UDS Orchestrator
"""

import asyncio
import logging
import signal
import sys
from pathlib import Path
from typing import Optional

import structlog
import typer
from rich.console import Console
from rich.logging import RichHandler

from orchestrator.config import load_config
from orchestrator.core.communication_bus import get_communication_bus
from orchestrator.core.file_lock_manager import get_lock_manager
from orchestrator.core.task_scheduler import get_task_scheduler

app = typer.Typer(
    name="uds-orchestrator",
    help="Unified Development System - Multi-Agent Orchestration Platform",
)
console = Console()

# Global orchestrator instance
orchestrator_instance: Optional["Orchestrator"] = None


class Orchestrator:
    """Main orchestrator class"""

    def __init__(self, config_path: Optional[Path] = None, dev_mode: bool = False) -> None:
        self.config = load_config(config_path)
        self.dev_mode = dev_mode
        self.running = False

        # Initialize components
        self.comm_bus = None
        self.lock_manager = None
        self.task_scheduler = None

        # Setup logging
        self._setup_logging()

        self.logger = structlog.get_logger(__name__)

    def _setup_logging(self) -> None:
        """Setup structured logging"""
        log_level = self.config.get("logging", {}).get("level", "INFO")

        # Configure structlog
        structlog.configure(
            processors=[
                structlog.stdlib.filter_by_level,
                structlog.stdlib.add_logger_name,
                structlog.stdlib.add_log_level,
                structlog.stdlib.PositionalArgumentsFormatter(),
                structlog.processors.TimeStamper(fmt="iso"),
                structlog.processors.StackInfoRenderer(),
                structlog.processors.format_exc_info,
                structlog.processors.UnicodeDecoder(),
                structlog.processors.JSONRenderer()
                if not self.dev_mode
                else structlog.dev.ConsoleRenderer(),
            ],
            context_class=dict,
            logger_factory=structlog.stdlib.LoggerFactory(),
            cache_logger_on_first_use=True,
        )

        # Configure standard logging
        logging.basicConfig(
            level=log_level,
            format="%(message)s",
            handlers=[RichHandler(console=console, rich_tracebacks=True)]
            if self.dev_mode
            else [logging.StreamHandler()],
        )

    async def initialize(self) -> None:
        """Initialize orchestrator components"""
        self.logger.info("Initializing UDS Orchestrator...")

        # Connect to communication bus
        redis_config = self.config.get("communication", {}).get("redis", {})
        redis_url = f"redis://{redis_config.get('host', 'localhost')}:{redis_config.get('port', 6379)}"

        self.comm_bus = await get_communication_bus(redis_url=redis_url)
        self.logger.info("Communication bus connected")

        # Connect to file lock manager
        self.lock_manager = await get_lock_manager(redis_url=redis_url)
        self.logger.info("File lock manager connected")

        # Initialize task scheduler
        max_concurrent = self.config.get("orchestrator", {}).get("max_concurrent_agents", 10)
        self.task_scheduler = get_task_scheduler()
        self.logger.info(f"Task scheduler initialized (max concurrent: {max_concurrent})")

        # Start communication bus listener
        self.comm_bus.start_listener_task()
        self.logger.info("Communication bus listener started")

        self.logger.info("UDS Orchestrator initialized successfully")

    async def start(self) -> None:
        """Start the orchestrator"""
        self.logger.info("Starting UDS Orchestrator...")
        self.running = True

        # Initialize components
        await self.initialize()

        # Display banner
        self._display_banner()

        # Main orchestration loop
        try:
            while self.running:
                # Get ready tasks
                ready_tasks = self.task_scheduler.get_ready_tasks()

                if ready_tasks:
                    self.logger.info(f"Found {len(ready_tasks)} ready tasks")
                    # TODO: Assign tasks to agents

                # Check system health
                await self._health_check()

                # Sleep before next iteration
                await asyncio.sleep(1)

        except KeyboardInterrupt:
            self.logger.info("Received shutdown signal")
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        """Shutdown the orchestrator"""
        self.logger.info("Shutting down UDS Orchestrator...")
        self.running = False

        # Disconnect components
        if self.comm_bus:
            await self.comm_bus.disconnect()

        if self.lock_manager:
            await self.lock_manager.disconnect()

        self.logger.info("UDS Orchestrator shut down successfully")

    async def _health_check(self) -> None:
        """Perform system health check"""
        # Get statistics
        comm_stats = await self.comm_bus.get_message_stats() if self.comm_bus else {}
        lock_stats = await self.lock_manager.get_stats() if self.lock_manager else {}
        task_stats = self.task_scheduler.get_stats() if self.task_scheduler else {}

        # Log statistics in dev mode
        if self.dev_mode:
            self.logger.debug(
                "System health",
                comm_bus=comm_stats,
                locks=lock_stats,
                tasks=task_stats,
            )

    def _display_banner(self) -> None:
        """Display startup banner"""
        banner = """
╔══════════════════════════════════════════════════════════════════╗
║                                                                  ║
║           Unified Development System (UDS)                       ║
║           Multi-Agent AI Orchestration Platform                  ║
║                                                                  ║
║           Version: 0.1.0                                         ║
║           Environment: {env:<45}║
║                                                                  ║
╚══════════════════════════════════════════════════════════════════╝
        """.format(
            env=self.config.get("orchestrator", {}).get("environment", "development")
        )

        if self.dev_mode:
            console.print(banner, style="bold blue")
        else:
            print(banner)


def handle_shutdown(signum, frame) -> None:
    """Handle shutdown signals"""
    global orchestrator_instance
    if orchestrator_instance:
        console.print("\n[yellow]Received shutdown signal, cleaning up...[/yellow]")
        asyncio.create_task(orchestrator_instance.shutdown())
    sys.exit(0)


@app.command()
def main(
    dev: bool = typer.Option(
        False,
        "--dev",
        help="Run in development mode with enhanced logging",
    ),
    config: Optional[Path] = typer.Option(
        None,
        "--config",
        "-c",
        help="Path to configuration file",
    ),
    log_level: Optional[str] = typer.Option(
        None,
        "--log-level",
        help="Override log level (DEBUG, INFO, WARNING, ERROR, CRITICAL)",
    ),
) -> None:
    """Start the UDS Orchestrator"""
    global orchestrator_instance

    # Setup signal handlers
    signal.signal(signal.SIGINT, handle_shutdown)
    signal.signal(signal.SIGTERM, handle_shutdown)

    # Create and start orchestrator
    orchestrator_instance = Orchestrator(config_path=config, dev_mode=dev)

    # Override log level if specified
    if log_level:
        logging.getLogger().setLevel(log_level.upper())

    # Run the orchestrator
    try:
        asyncio.run(orchestrator_instance.start())
    except KeyboardInterrupt:
        console.print("\n[yellow]Orchestrator stopped by user[/yellow]")
    except Exception as e:
        console.print(f"\n[red]Error: {e}[/red]")
        raise


if __name__ == "__main__":
    app()
