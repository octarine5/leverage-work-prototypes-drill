from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from mlplatform.config import settings
from mlplatform.database import init_db, SessionLocal

app = typer.Typer(help="Pillar 3: Knowledge distillation and fine-tuning commands")
console = Console()


def _get_db():
    init_db()
    return SessionLocal()


@app.command("run")
def distill(
    teacher_run: str = typer.Argument(..., help="Run ID of trained teacher checkpoint"),
    temp: float = typer.Option(4.0, "--temp", help="KD temperature"),
    alpha: float = typer.Option(0.7, help="Weight on soft labels (KD loss)"),
    epochs: int = typer.Option(3, help="Training epochs"),
    lr: float = typer.Option(1e-3, help="Learning rate"),
    batch_size: int = typer.Option(64, help="Batch size"),
):
    """Train student via knowledge distillation from a teacher checkpoint."""
    import torch
    from mlplatform.pillar1_data.dataset import get_mnist_loaders
    from mlplatform.pillar2_architecture.teacher import TeacherCNN
    from mlplatform.pillar2_architecture.student import StudentCNN
    from mlplatform.pillar3_distillation.distiller import DistillationTrainer

    teacher_path = settings.artifacts_dir / "checkpoints" / f"{teacher_run}.pt"
    if not teacher_path.exists():
        console.print(f"[red]Teacher checkpoint not found:[/red] {teacher_path}")
        raise typer.Exit(1)

    console.print(f"[bold cyan]Knowledge Distillation[/bold cyan] | T={temp} | alpha={alpha}")
    console.print(f"  Teacher: {teacher_run[:8]}...")

    ckpt = torch.load(teacher_path, map_location="cpu", weights_only=True)
    teacher = TeacherCNN()
    teacher.load_state_dict(ckpt["model_state_dict"])
    student = StudentCNN()

    train_loader, val_loader, _ = get_mnist_loaders(
        data_dir=settings.mnist_data_dir, batch_size=batch_size,
    )

    db = _get_db()
    try:
        trainer = DistillationTrainer(
            teacher=teacher, student=student,
            temperature=temp, alpha=alpha, epochs=epochs, lr=lr, db=db,
        )
        result = trainer.distill(train_loader, val_loader)

        table = Table(title=f"Distillation Complete — {result.run_id}", header_style="bold green")
        table.add_column("Epoch", justify="center")
        table.add_column("KD Loss", justify="right")
        table.add_column("CE Loss", justify="right")
        table.add_column("Total Loss", justify="right")
        table.add_column("Val Acc", justify="right")
        for ep in result.epochs:
            table.add_row(
                str(ep["epoch"]),
                f"{ep['kd_loss']:.4f}",
                f"{ep['ce_loss']:.4f}",
                f"{ep['total_loss']:.4f}",
                f"{ep['val_acc']:.4f}",
            )
        console.print(table)
        console.print(f"[bold]Run ID:[/bold] {result.run_id}")
    finally:
        db.close()


@app.command("finetune")
def finetune(
    base_run: str = typer.Argument(..., help="Run ID of student checkpoint to fine-tune"),
    rank: int = typer.Option(4, help="LoRA rank"),
    lora_alpha: float = typer.Option(16.0, "--lora-alpha", help="LoRA alpha scaling"),
    epochs: int = typer.Option(2, help="Fine-tuning epochs"),
    lr: float = typer.Option(5e-4, help="Learning rate"),
    classes: Optional[str] = typer.Option(None, help="Comma-separated digit classes, e.g. '0,1,2'"),
    no_merge: bool = typer.Option(False, "--no-merge", help="Skip merging LoRA weights after training"),
):
    """Fine-tune a student checkpoint using LoRA adapters."""
    from mlplatform.pillar1_data.dataset import get_mnist_loaders, get_subset_loaders
    from mlplatform.pillar3_distillation.fine_tuner import FineTuner

    subset_classes = None
    if classes:
        subset_classes = [int(c.strip()) for c in classes.split(",")]

    console.print(f"[bold cyan]LoRA Fine-tuning[/bold cyan] | rank={rank} | alpha={lora_alpha}")
    if subset_classes:
        console.print(f"  Subset classes: {subset_classes}")

    if subset_classes:
        train_loader, val_loader = get_subset_loaders(
            data_dir=settings.mnist_data_dir, classes=subset_classes,
        )
    else:
        train_loader, val_loader, _ = get_mnist_loaders(data_dir=settings.mnist_data_dir)

    db = _get_db()
    try:
        tuner = FineTuner(
            base_checkpoint=base_run,
            rank=rank, alpha=lora_alpha, epochs=epochs, lr=lr,
            merge_after=not no_merge, db=db,
        )
        result = tuner.fine_tune(train_loader, val_loader)

        console.print("\n[bold]LoRA Statistics:[/bold]")
        for k, v in result.lora_stats.items():
            console.print(f"  {k}: {v:,}" if isinstance(v, int) else f"  {k}: {v}")

        table = Table(title=f"Fine-tuning Complete — {result.run_id}", header_style="bold green")
        table.add_column("Epoch", justify="center")
        table.add_column("Train Loss", justify="right")
        table.add_column("Val Acc", justify="right")
        for ep in result.epochs:
            table.add_row(str(ep["epoch"]), f"{ep['train_loss']:.4f}", f"{ep['val_acc']:.4f}")
        console.print(table)
        console.print(f"[bold]Run ID:[/bold] {result.run_id}")
    finally:
        db.close()


@app.command("inspect-lora")
def inspect_lora(
    run_id: str = typer.Argument(..., help="Run ID to inspect"),
):
    """Show LoRA adapter shapes and trainable parameter ratio."""
    import torch
    from mlplatform.pillar2_architecture.student import StudentCNN
    from mlplatform.pillar3_distillation.lora import inject_lora, get_lora_param_count
    from mlplatform.models_db import Run

    db = _get_db()
    try:
        run = db.get(Run, run_id)
        config = run.config if run else {}
    finally:
        db.close()

    ckpt_path = settings.artifacts_dir / "checkpoints" / f"{run_id}.pt"
    if not ckpt_path.exists():
        console.print(f"[red]Checkpoint not found:[/red] {ckpt_path}")
        raise typer.Exit(1)

    ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=True)
    model = StudentCNN()
    model.load_state_dict(ckpt["model_state_dict"])

    target_modules = config.get("target_modules", ["fc1", "fc2"])
    rank = config.get("rank", 4)
    alpha_scale = config.get("alpha", 16.0)
    inject_lora(model, target_modules, rank=rank, alpha=alpha_scale)
    stats = get_lora_param_count(model)

    table = Table(title="LoRA Parameter Analysis", header_style="bold magenta")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", justify="right", style="green")
    for k, v in stats.items():
        table.add_row(k, f"{v:,}" if isinstance(v, int) else f"{v}%")
    console.print(table)


@app.command("merge-lora")
def merge_lora_cmd(
    run_id: str = typer.Argument(..., help="Run ID of LoRA fine-tuned checkpoint"),
):
    """Merge LoRA adapters into base weights and save clean checkpoint."""
    import torch
    import uuid as _uuid
    from mlplatform.pillar2_architecture.student import StudentCNN
    from mlplatform.pillar3_distillation.lora import inject_lora, merge_lora
    from mlplatform.models_db import Run

    db = _get_db()
    try:
        run = db.get(Run, run_id)
        config = run.config if run else {}
    finally:
        db.close()

    ckpt_path = settings.artifacts_dir / "checkpoints" / f"{run_id}.pt"
    ckpt = torch.load(ckpt_path, map_location="cpu", weights_only=True)
    model = StudentCNN()
    model.load_state_dict(ckpt["model_state_dict"])

    target_modules = config.get("target_modules", ["fc1", "fc2"])
    rank = config.get("rank", 4)
    alpha_scale = config.get("alpha", 16.0)
    inject_lora(model, target_modules, rank=rank, alpha=alpha_scale)
    model = merge_lora(model)

    new_id = str(_uuid.uuid4())
    out_path = settings.artifacts_dir / "checkpoints" / f"{new_id}.pt"
    torch.save({"model_type": "student", "merged": True, "model_state_dict": model.state_dict()}, out_path)

    console.print(f"[green]Merged checkpoint saved.[/green]")
    console.print(f"[bold]New Run ID:[/bold] {new_id}")
    console.print(f"[bold]Path:[/bold] {out_path}")
