from enum import Enum
from pathlib import Path

import torch
import torch.nn as nn


class ExportFormat(str, Enum):
    TORCHSCRIPT = "torchscript"
    ONNX = "onnx"


def export_model(
    model: nn.Module,
    run_id: str,
    fmt: ExportFormat,
    output_dir: Path,
    sample_input: torch.Tensor = None,
) -> Path:
    """
    Export a PyTorch model to TorchScript (.pt) or ONNX (.onnx).
    Returns the export file path.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    model.eval()

    if sample_input is None:
        sample_input = torch.zeros(1, 1, 28, 28)

    if fmt == ExportFormat.TORCHSCRIPT:
        path = output_dir / f"{run_id}.pt"
        scripted = torch.jit.trace(model, sample_input)
        scripted.save(str(path))
        return path

    elif fmt == ExportFormat.ONNX:
        path = output_dir / f"{run_id}.onnx"
        torch.onnx.export(
            model,
            sample_input,
            str(path),
            opset_version=14,
            input_names=["image"],
            output_names=["logits"],
            dynamic_axes={"image": {0: "batch"}, "logits": {0: "batch"}},
        )
        return path

    raise ValueError(f"Unknown format: {fmt}")


def load_torchscript(path: Path) -> torch.jit.ScriptModule:
    return torch.jit.load(str(path), map_location="cpu")


def load_onnx(path: Path):
    import onnxruntime as ort
    return ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
