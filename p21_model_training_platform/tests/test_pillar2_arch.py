import torch

from mlplatform.pillar2_architecture.teacher import TeacherCNN
from mlplatform.pillar2_architecture.student import StudentCNN
from mlplatform.pillar2_architecture.inspector import count_parameters, get_weight_stats
from mlplatform.pillar2_architecture.weight_distributor import WeightDistributor


def test_teacher_forward_shape():
    model = TeacherCNN()
    x = torch.randn(4, 1, 28, 28)
    out = model(x)
    assert out.shape == (4, 10)


def test_student_forward_shape():
    model = StudentCNN()
    x = torch.randn(4, 1, 28, 28)
    out = model(x)
    assert out.shape == (4, 10)


def test_teacher_penultimate_shape():
    model = TeacherCNN()
    x = torch.randn(4, 1, 28, 28)
    feat = model.get_penultimate(x)
    assert feat.shape == (4, 256)


def test_student_smaller_than_teacher():
    teacher = TeacherCNN()
    student = StudentCNN()
    t_count = count_parameters(teacher)["total"]
    s_count = count_parameters(student)["total"]
    assert s_count < t_count


def test_weight_stats_returns_entries():
    model = StudentCNN()
    stats = get_weight_stats(model)
    assert len(stats) > 0
    for s in stats:
        assert s.l2_norm >= 0
        assert 0 <= s.sparsity_pct <= 100


def test_distributor_broadcast_syncs_weights():
    master = StudentCNN()
    shards = [StudentCNN(), StudentCNN()]
    # Modify master weight
    with torch.no_grad():
        for p in master.parameters():
            p.fill_(1.0)

    dist = WeightDistributor()
    dist.broadcast_weights(master, shards)

    for shard in shards:
        for mp, sp in zip(master.parameters(), shard.parameters()):
            assert torch.allclose(mp, sp)


def test_distributor_average_weights():
    shards = [StudentCNN(), StudentCNN()]
    with torch.no_grad():
        for p in shards[0].parameters():
            p.fill_(2.0)
        for p in shards[1].parameters():
            p.fill_(4.0)

    master = StudentCNN()
    dist = WeightDistributor()
    dist.average_weights(shards, master)

    for p in master.parameters():
        assert torch.allclose(p, torch.full_like(p, 3.0))


def test_single_trainer_runs(tiny_loaders, db_session, temp_artifacts):
    from mlplatform.pillar2_architecture.trainer import SingleTrainer
    train_loader, val_loader = tiny_loaders
    model = StudentCNN()
    trainer = SingleTrainer(model=model, epochs=1, lr=1e-3, db=db_session, model_type="student")
    result = trainer.train(train_loader, val_loader)
    assert result.run_id
    assert len(result.epochs) == 1
    assert result.checkpoint_path.exists()


def test_distributed_trainer_runs(tiny_loaders, db_session, temp_artifacts):
    from mlplatform.pillar2_architecture.trainer import DataParallelSimTrainer
    train_loader, val_loader = tiny_loaders
    model = StudentCNN()
    trainer = DataParallelSimTrainer(model=model, epochs=1, lr=1e-3, db=db_session, model_type="student", num_shards=2)
    result = trainer.train(train_loader, val_loader)
    assert result.run_id
    assert result.checkpoint_path.exists()
