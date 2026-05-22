import time
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.live import Live
from rich.table import Table
from rich.panel import Panel
from rich.columns import Columns
from rich.text import Text

from mlplatform.config import settings
from mlplatform.database import init_db, SessionLocal

app = typer.Typer(help="Pillar 4: Model export, inference, and monitoring commands")
console = Console()


def _get_db():
    init_db()
    return SessionLocal()


@app.command("export")
def export(
    run_id: str = typer.Argument(..., help="Run ID to export"),
    fmt: str = typer.Option("torchscript", "--format", help="Export format: torchscript | onnx"),
):
    """Export a trained checkpoint to TorchScript or ONNX."""
    import torch
    from mlplatform.pillar2_architecture.teacher import TeacherCNN
    from mlplatform.pillar2_architecture.student import StudentCNN
    from mlplatform.pillar4_deployment.exporter import ExportFormat, export_model
    from mlplatform.models_db import DeployedModel

    ckpt_path = settings.artifacts_dir / "checkpoints" / f"{run_id}.pt"
    if not ckpt_path.exists():
        console.print(f"[red]Checkpoint not found:[/red] {ckpt_path}")
        raise typer.Exit(1)

    ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=True)
    model_type = ckpt.get("model_type", "student")
    model = TeacherCNN() if model_type == "teacher" else StudentCNN()
    model.load_state_dict(ckpt["model_state_dict"])

    export_path = export_model(
        model=model,
        run_id=run_id,
        fmt=ExportFormat(fmt),
        output_dir=settings.artifacts_dir / "exports",
    )

    db = _get_db()
    try:
        deployed = DeployedModel(run_id=run_id, format=fmt, path=str(export_path))
        db.add(deployed)
        db.commit()
        db.refresh(deployed)
        console.print(f"[green]Exported:[/green] {export_path}")
        console.print(f"[bold]Deployed Model ID:[/bold] {deployed.id}")
    finally:
        db.close()


@app.command("predict")
def predict(
    model_id: str = typer.Argument(..., help="Deployed model ID"),
    image_path: Path = typer.Argument(..., help="Path to grayscale image file"),
):
    """Run inference on an image file."""
    import torch
    from PIL import Image
    import torchvision.transforms as T
    from mlplatform.pillar4_deployment.predictor import Predictor
    from mlplatform.pillar4_deployment.monitor import MetricsCollector
    from mlplatform.models_db import DeployedModel

    if not image_path.exists():
        console.print(f"[red]Image not found:[/red] {image_path}")
        raise typer.Exit(1)

    db = _get_db()
    try:
        deployed = db.get(DeployedModel, model_id)
        if not deployed:
            console.print(f"[red]Deployed model not found:[/red] {model_id}")
            raise typer.Exit(1)

        pil_img = Image.open(image_path).convert("L").resize((28, 28))
        transform = T.Compose([T.ToTensor(), T.Normalize((0.1307,), (0.3081,))])
        image_tensor = transform(pil_img).unsqueeze(0)

        predictor = Predictor()
        response = predictor.predict(deployed.path, deployed.format, image_tensor)

        MetricsCollector(db).log_prediction(
            deployed_model_id=model_id,
            predicted_class=response.class_id,
            confidence=response.confidence,
            latency_ms=response.latency_ms,
        )

        console.print(f"[bold green]Prediction: {response.class_name}[/bold green] "
                      f"(confidence: {response.confidence:.2%}, latency: {response.latency_ms:.1f}ms)")
        console.print("[dim]Top 5:[/dim]")
        for t in response.top5:
            bar = "█" * int(t["prob"] * 30)
            console.print(f"  {t['class_name']}: {bar} {t['prob']:.4f}")
    finally:
        db.close()


@app.command("monitor")
def monitor_cmd(
    model_id: str = typer.Argument(..., help="Deployed model ID to monitor"),
    watch: bool = typer.Option(False, "--watch", help="Live refresh every 2 seconds"),
    refresh_interval: float = typer.Option(2.0, help="Refresh interval in seconds"),
):
    """Show inference monitoring dashboard."""
    from mlplatform.pillar4_deployment.monitor import MetricsCollector

    def build_panel() -> Panel:
        db = _get_db()
        try:
            collector = MetricsCollector(db)
            latency = collector.get_latency_stats(model_id)
            dist = collector.get_prediction_distribution(model_id)
        finally:
            db.close()

        # Latency table
        lat_table = Table(title="Latency (ms)", show_header=True, header_style="bold cyan")
        lat_table.add_column("Count")
        lat_table.add_column("Mean", justify="right")
        lat_table.add_column("p50", justify="right")
        lat_table.add_column("p95", justify="right")
        lat_table.add_column("p99", justify="right")
        lat_table.add_row(
            str(latency.get("count", 0)),
            str(latency.get("mean", 0)),
            str(latency.get("p50", 0)),
            str(latency.get("p95", 0)),
            str(latency.get("p99", 0)),
        )

        # Distribution table
        dist_table = Table(title="Prediction Distribution (last 500)", show_header=True, header_style="bold blue")
        dist_table.add_column("Digit")
        dist_table.add_column("Pct", justify="right")
        dist_table.add_column("Bar")
        for cls, pct in dist.items():
            bar = "█" * int(pct * 40)
            dist_table.add_row(str(cls), f"{pct:.1%}", bar)

        content = Columns([lat_table, dist_table])
        return Panel(content, title=f"[bold]Monitor: {model_id[:16]}...[/bold]", border_style="green")

    if watch:
        with Live(build_panel(), refresh_per_second=1, console=console) as live:
            while True:
                time.sleep(refresh_interval)
                live.update(build_panel())
    else:
        console.print(build_panel())


@app.command("drift")
def drift_cmd(
    model_id: str = typer.Argument(..., help="Deployed model ID"),
    window: int = typer.Option(500, help="Window size for drift comparison"),
):
    """Show PSI drift report for a deployed model."""
    from mlplatform.pillar4_deployment.monitor import MetricsCollector

    db = _get_db()
    try:
        collector = MetricsCollector(db)
        report = collector.get_drift_report(model_id, window=window)
    finally:
        db.close()

    if "error" in report:
        console.print(f"[yellow]{report['error']}[/yellow]")
        return

    color = "green" if not report.get("overall_drift") else "red"
    status = "NO DRIFT" if not report.get("overall_drift") else "DRIFT DETECTED"

    table = Table(title=f"Drift Report [{status}]", header_style=f"bold {color}")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", justify="right")
    table.add_row("Reference window", str(report["reference_window"]))
    table.add_row("Current window", str(report["current_window"]))
    table.add_row("Feature PSI (confidence)", f"{report['feature_psi']:.4f}")
    table.add_row("Label PSI (class dist)", f"{report['label_psi']:.4f}")
    table.add_row("PSI threshold", f"{report['psi_threshold']}")
    table.add_row("Feature drift", "[red]YES[/red]" if report["feature_drift_detected"] else "[green]NO[/green]")
    table.add_row("Label drift", "[red]YES[/red]" if report["label_drift_detected"] else "[green]NO[/green]")

    console.print(table)
