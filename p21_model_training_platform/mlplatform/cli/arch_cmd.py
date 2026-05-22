from typing import Optional

import typer
from rich.console import Console
from rich.table import Table
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TimeElapsedColumn

from mlplatform.config import settings
from mlplatform.database import init_db, SessionLocal

app = typer.Typer(help="Pillar 2: Model architecture and training commands")
console = Console()


def _get_db():
    init_db()
    return SessionLocal()


@app.command("train")
def train(
    model: str = typer.Option("teacher", help="Model type: teacher | student"),
    epochs: int = typer.Option(3, help="Number of training epochs"),
    lr: float = typer.Option(1e-3, help="Learning rate"),
    batch_size: int = typer.Option(64, help="Batch size"),
    distributed: bool = typer.Option(False, "--distributed", help="Use DataParallel simulation"),
    num_shards: int = typer.Option(2, help="Number of simulated shards (if distributed)"),
):
    """Train teacher or student CNN on MNIST."""
    from mlplatform.pillar1_data.dataset import get_mnist_loaders
    from mlplatform.pillar2_architecture.teacher import TeacherCNN
    from mlplatform.pillar2_architecture.student import StudentCNN
    from mlplatform.pillar2_architecture.trainer import SingleTrainer, DataParallelSimTrainer

    settings.ensure_dirs()
    console.print(f"[bold cyan]Training {model.upper()}CNN[/bold cyan]"
                  + (" [yellow](distributed sim)[/yellow]" if distributed else ""))

    train_loader, val_loader, _ = get_mnist_loaders(
        data_dir=settings.mnist_data_dir,
        batch_size=batch_size,
    )

    net = TeacherCNN() if model == "teacher" else StudentCNN()
    db = _get_db()

    try:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TimeElapsedColumn(),
            console=console,
        ) as progress:
            task = progress.add_task("Training...", total=epochs)

            # Monkey-patch to show epoch progress
            if distributed:
                trainer = DataParallelSimTrainer(
                    model=net, epochs=epochs, lr=lr, db=db,
                    model_type=model, num_shards=num_shards,
                )
            else:
                trainer = SingleTrainer(model=net, epochs=epochs, lr=lr, db=db, model_type=model)

            # Train epoch-by-epoch to show progress
            import torch.nn as nn
            from mlplatform.pillar2_architecture.trainer import TrainResult
            from datetime import datetime
            from mlplatform.models_db import Run, Metric
            import uuid

            run_id = str(uuid.uuid4())
            run = Run(id=run_id, status="running", config={"model_type": model, "epochs": epochs, "lr": lr, "distributed": distributed})
            db.add(run)
            db.commit()

            trainer.db = None  # We manage DB manually here
            epoch_results = []

            for epoch in range(1, epochs + 1):
                if distributed:
                    train_metrics = trainer._train_epoch_distributed(train_loader)
                else:
                    train_metrics = trainer._train_epoch(train_loader)
                val_metrics = trainer._evaluate(val_loader)
                epoch_results.append({**train_metrics, **val_metrics, "epoch": epoch})

                progress.advance(task)
                console.print(
                    f"  Epoch {epoch}/{epochs} | "
                    f"train_loss={train_metrics['train_loss']:.4f} | "
                    f"val_acc={val_metrics['val_acc']:.4f}"
                )

                for name, value in {**train_metrics, **val_metrics}.items():
                    db.add(Metric(run_id=run_id, name=name, value=value, step=epoch))
                db.commit()

            checkpoint_path = trainer._save_checkpoint(run_id)
            run = db.get(Run, run_id)
            run.status = "done"
            run.finished_at = datetime.utcnow()
            db.commit()

        result = TrainResult(run_id=run_id, epochs=epoch_results, checkpoint_path=checkpoint_path)

        table = Table(title=f"Training Complete — run_id: {result.run_id}", header_style="bold green")
        table.add_column("Epoch", justify="center")
        table.add_column("Train Loss", justify="right")
        table.add_column("Train Acc", justify="right")
        table.add_column("Val Acc", justify="right")
        for ep in result.epochs:
            table.add_row(
                str(ep["epoch"]),
                f"{ep['train_loss']:.4f}",
                f"{ep['train_acc']:.4f}",
                f"{ep['val_acc']:.4f}",
            )
        console.print(table)
        console.print(f"[green]Checkpoint:[/green] {result.checkpoint_path}")
        console.print(f"[bold]Run ID:[/bold] {result.run_id}")
    finally:
        db.close()


@app.command("inspect")
def inspect(
    run_id: str = typer.Argument(..., help="Run ID to inspect"),
):
    """Show per-layer weight statistics for a checkpoint."""
    import torch
    from mlplatform.pillar2_architecture.teacher import TeacherCNN
    from mlplatform.pillar2_architecture.student import StudentCNN
    from mlplatform.pillar2_architecture.inspector import get_weight_stats, count_parameters

    checkpoint_path = settings.artifacts_dir / "checkpoints" / f"{run_id}.pt"
    if not checkpoint_path.exists():
        console.print(f"[red]Checkpoint not found:[/red] {checkpoint_path}")
        raise typer.Exit(1)

    ckpt = torch.load(checkpoint_path, map_location="cpu", weights_only=True)
    model_type = ckpt.get("model_type", "teacher")
    model = TeacherCNN() if model_type == "teacher" else StudentCNN()
    model.load_state_dict(ckpt["model_state_dict"])

    counts = count_parameters(model)
    console.print(f"[bold]{model_type.upper()}CNN[/bold] | Total params: {counts['total']:,} | Trainable: {counts['trainable']:,}")

    stats = get_weight_stats(model)
    table = Table(title="Weight Statistics", header_style="bold magenta")
    table.add_column("Layer", style="cyan")
    table.add_column("Shape")
    table.add_column("L2 Norm", justify="right")
    table.add_column("Mean", justify="right")
    table.add_column("Std", justify="right")
    table.add_column("Sparsity %", justify="right")

    for s in stats:
        table.add_row(
            s.layer,
            str(s.shape),
            f"{s.l2_norm:.4f}",
            f"{s.mean:.4f}",
            f"{s.std:.4f}",
            f"{s.sparsity_pct:.1f}%",
        )
    console.print(table)


@app.command("list")
def list_runs():
    """List all training runs."""
    from mlplatform.models_db import Run, Metric

    db = _get_db()
    try:
        runs = db.query(Run).all()
        if not runs:
            console.print("[yellow]No runs found.[/yellow]")
            return

        table = Table(title="Training Runs", header_style="bold blue")
        table.add_column("Run ID")
        table.add_column("Model")
        table.add_column("Status")
        table.add_column("Epochs")
        table.add_column("Final Val Acc", justify="right")

        for run in runs:
            config = run.config or {}
            last_acc = db.query(Metric).filter(
                Metric.run_id == run.id, Metric.name == "val_acc"
            ).order_by(Metric.step.desc()).first()
            table.add_row(
                run.id[:8] + "...",
                config.get("model_type", "?"),
                run.status,
                str(config.get("epochs", "?")),
                f"{last_acc.value:.4f}" if last_acc else "—",
            )
        console.print(table)
    finally:
        db.close()


@app.command("compare")
def compare(
    run_a: str = typer.Argument(..., help="First run ID"),
    run_b: str = typer.Argument(..., help="Second run ID"),
):
    """Compare two runs side-by-side."""
    from mlplatform.models_db import Run, Metric

    db = _get_db()
    try:
        def get_summary(rid: str) -> dict:
            run = db.get(Run, rid)
            if not run:
                return {}
            metrics = db.query(Metric).filter(Metric.run_id == rid).all()
            by_name: dict = {}
            for m in metrics:
                by_name.setdefault(m.name, []).append(m.value)
            return {"config": run.config, "final": {k: v[-1] for k, v in by_name.items()}}

        a, b = get_summary(run_a), get_summary(run_b)

        table = Table(title="Run Comparison", header_style="bold cyan")
        table.add_column("Metric")
        table.add_column(f"Run A ({run_a[:8]})")
        table.add_column(f"Run B ({run_b[:8]})")

        all_keys = set((a.get("final") or {}).keys()) | set((b.get("final") or {}).keys())
        for k in sorted(all_keys):
            av = a.get("final", {}).get(k, "—")
            bv = b.get("final", {}).get(k, "—")
            table.add_row(k, f"{av:.4f}" if isinstance(av, float) else str(av),
                          f"{bv:.4f}" if isinstance(bv, float) else str(bv))
        console.print(table)
    finally:
        db.close()
