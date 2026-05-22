import torch

from mlplatform.pillar2_architecture.teacher import TeacherCNN
from mlplatform.pillar2_architecture.student import StudentCNN
from mlplatform.pillar3_distillation.kd_loss import KnowledgeDistillationLoss
from mlplatform.pillar3_distillation.lora import inject_lora, merge_lora, get_lora_param_count, LoRALayer


def test_kd_loss_returns_scalar():
    kd = KnowledgeDistillationLoss(temperature=4.0, alpha=0.7)
    student_logits = torch.randn(8, 10)
    teacher_logits = torch.randn(8, 10)
    labels = torch.randint(0, 10, (8,))
    loss, components = kd(student_logits, teacher_logits, labels)
    assert loss.ndim == 0  # scalar
    assert "kd_loss" in components
    assert "ce_loss" in components
    assert components["total"] > 0


def test_kd_loss_requires_grad_on_student():
    kd = KnowledgeDistillationLoss()
    s = torch.randn(4, 10, requires_grad=True)
    t = torch.randn(4, 10)
    labels = torch.randint(0, 10, (4,))
    loss, _ = kd(s, t, labels)
    loss.backward()
    assert s.grad is not None


def test_lora_inject_reduces_trainable_params():
    model = StudentCNN()
    total_before = sum(p.numel() for p in model.parameters())
    inject_lora(model, ["fc1", "fc2"], rank=4)
    lora_stats = get_lora_param_count(model)
    # Only LoRA A/B params should be trainable, much fewer than total
    assert lora_stats["lora_params"] < lora_stats["base_params"]
    assert lora_stats["trainable_ratio_pct"] < 10.0  # << 94%+ frozen, small LoRA adapters


def test_lora_forward_shape():
    model = StudentCNN()
    inject_lora(model, ["fc1", "fc2"], rank=4)
    x = torch.randn(4, 1, 28, 28)
    out = model(x)
    assert out.shape == (4, 10)


def test_lora_merge_restores_structure():
    model = StudentCNN()
    inject_lora(model, ["fc1", "fc2"], rank=4)
    # Verify LoRA layers exist
    assert isinstance(model.fc1, LoRALayer)
    model = merge_lora(model)
    # After merge, fc1 should be regular Linear
    import torch.nn as nn
    assert isinstance(model.fc1, nn.Linear)


def test_distillation_trainer_runs(tiny_loaders, db_session, temp_artifacts):
    from mlplatform.pillar3_distillation.distiller import DistillationTrainer
    train_loader, val_loader = tiny_loaders
    teacher = TeacherCNN()
    student = StudentCNN()
    trainer = DistillationTrainer(
        teacher=teacher, student=student,
        temperature=2.0, alpha=0.5, epochs=1, lr=1e-3, db=db_session,
    )
    result = trainer.distill(train_loader, val_loader)
    assert result.run_id
    assert result.checkpoint_path.exists()
    assert len(result.epochs) == 1
    assert "kd_loss" in result.epochs[0]


def test_fine_tuner_runs(trained_student, tiny_loaders, db_session, temp_artifacts):
    from mlplatform.pillar3_distillation.fine_tuner import FineTuner
    student_run_id, _ = trained_student
    train_loader, val_loader = tiny_loaders
    tuner = FineTuner(
        base_checkpoint=student_run_id,
        rank=2, alpha=8.0, epochs=1, lr=1e-3, merge_after=True, db=db_session,
    )
    result = tuner.fine_tune(train_loader, val_loader)
    assert result.run_id
    assert result.checkpoint_path.exists()
    assert result.lora_stats["trainable_ratio_pct"] < 10.0
