from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PLATFORM_", env_file=".env")

    # Paths
    artifacts_dir: Path = Path("artifacts")
    db_url: str = "sqlite:///artifacts/platform.db"
    mnist_data_dir: Path = Path("artifacts/data")

    # Training defaults
    teacher_epochs: int = 3
    student_epochs: int = 3
    distill_epochs: int = 3
    batch_size: int = 64
    learning_rate: float = 1e-3

    # Knowledge distillation
    kd_temperature: float = 4.0
    kd_alpha: float = 0.7

    # LoRA
    lora_rank: int = 4
    lora_alpha_scale: float = 16.0

    # Distributed simulation
    num_shards: int = 2

    def ensure_dirs(self) -> None:
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self.mnist_data_dir.mkdir(parents=True, exist_ok=True)
        (self.artifacts_dir / "checkpoints").mkdir(exist_ok=True)
        (self.artifacts_dir / "exports").mkdir(exist_ok=True)


settings = Settings()
