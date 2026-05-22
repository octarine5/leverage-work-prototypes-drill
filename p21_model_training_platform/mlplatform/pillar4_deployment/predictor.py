import time
from pathlib import Path

import torch
import torch.nn.functional as F

from mlplatform.pillar4_deployment.exporter import ExportFormat, load_torchscript, load_onnx


MNIST_CLASSES = [str(i) for i in range(10)]


class PredictResponse:
    def __init__(self, class_id: int, class_name: str, confidence: float, top5: list[dict], latency_ms: float):
        self.class_id = class_id
        self.class_name = class_name
        self.confidence = confidence
        self.top5 = top5
        self.latency_ms = latency_ms

    def to_dict(self) -> dict:
        return {
            "class_id": self.class_id,
            "class_name": self.class_name,
            "confidence": self.confidence,
            "top5": self.top5,
            "latency_ms": self.latency_ms,
        }


class Predictor:
    """
    Stateful inference engine with in-memory model cache.
    Supports TorchScript (.pt) and ONNX backends.
    """

    _cache: dict = {}

    def _load(self, path: str, fmt: str):
        if path in self._cache:
            return self._cache[path]
        p = Path(path)
        if fmt == ExportFormat.TORCHSCRIPT:
            model = load_torchscript(p)
        else:
            model = load_onnx(p)
        self._cache[path] = (model, fmt)
        return self._cache[path]

    def predict(self, path: str, fmt: str, image_tensor: torch.Tensor) -> PredictResponse:
        model, fmt = self._load(path, fmt)
        t0 = time.perf_counter()

        if fmt == ExportFormat.TORCHSCRIPT:
            with torch.no_grad():
                logits = model(image_tensor)
        else:
            import numpy as np
            inp = image_tensor.numpy()
            ort_out = model.run(None, {"image": inp})
            logits = torch.tensor(ort_out[0])

        latency_ms = (time.perf_counter() - t0) * 1000
        probs = F.softmax(logits[0], dim=0)
        class_id = int(probs.argmax().item())
        top5_indices = probs.topk(5).indices.tolist()
        top5 = [{"class_id": i, "class_name": MNIST_CLASSES[i], "prob": round(probs[i].item(), 4)} for i in top5_indices]

        return PredictResponse(
            class_id=class_id,
            class_name=MNIST_CLASSES[class_id],
            confidence=round(probs[class_id].item(), 4),
            top5=top5,
            latency_ms=round(latency_ms, 3),
        )
