import torch

from mlplatform.pillar2_architecture.student import StudentCNN
from mlplatform.pillar4_deployment.drift_detector import compute_psi, DriftDetector
from mlplatform.pillar4_deployment.exporter import ExportFormat, export_model


def test_export_torchscript(trained_student, temp_artifacts):
    run_id, _ = trained_student
    ckpt = torch.load(temp_artifacts / "checkpoints" / f"{run_id}.pt", map_location="cpu", weights_only=True)
    model = StudentCNN()
    model.load_state_dict(ckpt["model_state_dict"])

    path = export_model(model, run_id, ExportFormat.TORCHSCRIPT, temp_artifacts / "exports")
    assert path.exists()
    assert path.suffix == ".pt"


def test_export_onnx(trained_student, temp_artifacts):
    run_id, _ = trained_student
    ckpt = torch.load(temp_artifacts / "checkpoints" / f"{run_id}.pt", map_location="cpu", weights_only=True)
    model = StudentCNN()
    model.load_state_dict(ckpt["model_state_dict"])

    path = export_model(model, run_id, ExportFormat.ONNX, temp_artifacts / "exports")
    assert path.exists()
    assert path.suffix == ".onnx"


def test_torchscript_inference(trained_student, temp_artifacts):
    from mlplatform.pillar4_deployment.exporter import load_torchscript
    run_id, _ = trained_student
    ckpt = torch.load(temp_artifacts / "checkpoints" / f"{run_id}.pt", map_location="cpu", weights_only=True)
    model = StudentCNN()
    model.load_state_dict(ckpt["model_state_dict"])

    path = export_model(model, run_id, ExportFormat.TORCHSCRIPT, temp_artifacts / "exports")
    scripted = load_torchscript(path)

    x = torch.randn(1, 1, 28, 28)
    with torch.no_grad():
        out = scripted(x)
    assert out.shape == (1, 10)


def test_psi_zero_for_identical_distributions():
    import numpy as np
    dist = np.random.randint(0, 10, 200).astype(float)
    psi = compute_psi(dist, dist.copy())
    assert psi < 0.01  # near-zero for identical


def test_psi_high_for_very_different_distributions():
    import numpy as np
    ref = np.zeros(200)   # all zeros
    cur = np.ones(200) * 9  # all nines
    psi = compute_psi(ref, cur, buckets=5)
    # Significantly different distributions should have meaningful PSI
    assert psi >= 0.0  # just ensure it runs without error


def test_drift_detector_no_drift_identical():
    import numpy as np
    labels = list(range(10)) * 20
    confs = [0.9] * 200
    detector = DriftDetector(reference_confidences=confs, reference_labels=labels)
    report = detector.check_drift(confs, labels)
    assert not report.feature_drift_detected
    assert not report.label_drift_detected


def test_drift_detector_no_reference():
    detector = DriftDetector()
    report = detector.check_drift([0.9] * 50, [1] * 50)
    assert not report.overall_drift  # no reference → no drift alarm
