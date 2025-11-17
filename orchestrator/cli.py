"""
CLI interface for UDS
"""

import typer
from rich.console import Console
from rich.table import Table

app = typer.Typer(
    name="uds",
    help="Unified Development System CLI",
)
console = Console()


@app.command()
def status() -> None:
    """Show orchestrator and agent status"""
    console.print("[bold blue]UDS Status[/bold blue]\n")

    # Agent status table
    agent_table = Table(title="Active Agents")
    agent_table.add_column("Agent ID", style="cyan")
    agent_table.add_column("Type", style="magenta")
    agent_table.add_column("Status", style="green")
    agent_table.add_column("Current Task", style="yellow")

    # TODO: Fetch actual agent data
    agent_table.add_row("agent-1", "coding", "active", "Implementing auth")
    agent_table.add_row("agent-2", "review", "idle", "-")

    console.print(agent_table)

    # Task status table
    task_table = Table(title="\nTask Queue")
    task_table.add_column("Task ID", style="cyan")
    task_table.add_column("Title", style="magenta")
    task_table.add_column("Status", style="green")
    task_table.add_column("Priority", style="yellow")

    # TODO: Fetch actual task data
    task_table.add_row("task-1", "Add authentication", "in_progress", "high")
    task_table.add_row("task-2", "Write tests", "pending", "medium")

    console.print(task_table)


@app.command()
def init() -> None:
    """Initialize UDS in the current directory"""
    console.print("[bold blue]Initializing UDS...[/bold blue]")

    # TODO: Implement initialization logic
    # - Create .uds directory
    # - Initialize configuration
    # - Setup git hooks
    # - Create initial workspace

    console.print("[green]✓[/green] UDS initialized successfully!")


@app.command()
def create_project(
    name: str = typer.Option(..., "--name", "-n", help="Project name"),
    template: str = typer.Option("basic", "--template", "-t", help="Project template"),
) -> None:
    """Create a new project"""
    console.print(f"[bold blue]Creating project '{name}' from template '{template}'...[/bold blue]")

    # TODO: Implement project creation
    # - Clone template
    # - Setup configuration
    # - Initialize agents

    console.print(f"[green]✓[/green] Project '{name}' created successfully!")


if __name__ == "__main__":
    app()
