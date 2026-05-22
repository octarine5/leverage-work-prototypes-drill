import typer
from rich.console import Console

from mlplatform.cli import data_cmd

app = typer.Typer(
    name="platform",
    help="Model Training Platform — demo of 4 training pillars",
    no_args_is_help=True,
)
console = Console()

app.add_typer(data_cmd.app, name="data")

# Added progressively per commit
try:
    from mlplatform.cli import arch_cmd
    app.add_typer(arch_cmd.app, name="arch")
except ImportError:
    pass

try:
    from mlplatform.cli import distill_cmd
    app.add_typer(distill_cmd.app, name="distill")
except ImportError:
    pass

try:
    from mlplatform.cli import deploy_cmd
    app.add_typer(deploy_cmd.app, name="deploy")
except ImportError:
    pass


@app.command("server")
def server(
    host: str = typer.Option("0.0.0.0", help="Bind host"),
    port: int = typer.Option(8000, help="Bind port"),
    reload: bool = typer.Option(False, help="Auto-reload on code changes"),
):
    """Start the FastAPI server."""
    import uvicorn
    uvicorn.run("mlplatform.api.app:app", host=host, port=port, reload=reload)


@app.command("status")
def status():
    """Show DB record counts and artifact directory sizes."""
    from mlplatform.database import init_db, SessionLocal
    from mlplatform.models_db import Run, Metric, DeployedModel
    from mlplatform.config import settings

    init_db()
    db = SessionLocal()
    try:
        runs = db.query(Run).count()
        metrics = db.query(Metric).count()
        deployed = db.query(DeployedModel).count()
    finally:
        db.close()

    console.print(f"[bold]Runs:[/bold] {runs}")
    console.print(f"[bold]Metrics:[/bold] {metrics}")
    console.print(f"[bold]Deployed Models:[/bold] {deployed}")
    console.print(f"[bold]Artifacts:[/bold] {settings.artifacts_dir}")
