from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from mlplatform.config import settings
from mlplatform.pillar1_data.dataset import get_mnist_loaders
from mlplatform.pillar1_data.profiler import profile_dataset

app = typer.Typer(help="Pillar 1: Training data pipeline commands")
console = Console()


@app.command("prepare")
def prepare(
    batch_size: int = typer.Option(64, help="DataLoader batch size"),
    val_split: float = typer.Option(0.1, help="Fraction of train set for validation"),
):
    """Download MNIST and prepare train/val/test splits."""
    console.print("[bold cyan]Downloading MNIST...[/bold cyan]")
    settings.ensure_dirs()
    train_loader, val_loader, test_loader = get_mnist_loaders(
        data_dir=settings.mnist_data_dir,
        batch_size=batch_size,
        val_split=val_split,
    )
    console.print(f"[green]Done.[/green] Train: {len(train_loader.dataset):,} | Val: {len(val_loader.dataset):,} | Test: {len(test_loader.dataset):,}")


@app.command("profile")
def profile(
    batch_size: int = typer.Option(256, help="Batch size for profiling"),
    as_json: bool = typer.Option(False, "--json", help="Output raw JSON"),
):
    """Show dataset statistics in a Rich table."""
    train_loader, _, _ = get_mnist_loaders(
        data_dir=settings.mnist_data_dir,
        batch_size=batch_size,
    )
    p = profile_dataset(train_loader)

    if as_json:
        import json
        console.print(json.dumps(p.to_dict(), indent=2))
        return

    table = Table(title="MNIST Dataset Profile", show_header=True, header_style="bold magenta")
    table.add_column("Metric", style="cyan")
    table.add_column("Value", style="green")

    table.add_row("Samples (train)", f"{p.num_samples:,}")
    table.add_row("Sample Shape", str(p.sample_shape))
    table.add_row("Pixel Mean", f"{p.pixel_mean:.4f}")
    table.add_row("Pixel Std", f"{p.pixel_std:.4f}")
    table.add_row("Gini Impurity", f"{p.class_balance_gini:.4f} (0=balanced)")

    console.print(table)

    class_table = Table(title="Class Distribution", show_header=True, header_style="bold blue")
    class_table.add_column("Digit", justify="center")
    class_table.add_column("Count", justify="right")
    class_table.add_column("Bar", style="green")

    total = sum(p.class_counts.values())
    for digit, count in sorted(p.class_counts.items()):
        pct = count / total if total > 0 else 0
        bar = "█" * int(pct * 40)
        class_table.add_row(str(digit), str(count), f"{bar} {pct:.1%}")

    console.print(class_table)


@app.command("sample")
def sample(
    n: int = typer.Option(4, help="Number of samples to display"),
):
    """Show n random MNIST samples (ASCII art preview)."""
    from torchvision.datasets import MNIST
    from mlplatform.pillar1_data.transforms import get_transform
    import random

    transform = get_transform("eval")
    dataset = MNIST(root=str(settings.mnist_data_dir), train=True, download=False, transform=transform)
    indices = random.sample(range(len(dataset)), min(n, len(dataset)))

    for idx in indices:
        image_tensor, label = dataset[idx]
        img = (image_tensor.squeeze() * 0.3081 + 0.1307).numpy()
        # ASCII art: 28x28 → every other row/col to fit terminal
        chars = " .:-=+*#@"
        console.print(f"\n[bold]Digit: {label}[/bold]")
        for row in range(0, 28, 2):
            line = ""
            for col in range(0, 28, 1):
                v = float(img[row, col])
                line += chars[min(int(v * len(chars)), len(chars) - 1)]
            console.print(line)
