import torch.nn as nn
from torch import Tensor


class StudentCNN(nn.Module):
    """
    2-layer CNN for MNIST.
    ~110k params (87% fewer than teacher).
    Standalone target: ~97% test accuracy.
    After KD: ~98.5%.
    LoRA injection targets: fc1, fc2.
    """

    def __init__(self):
        super().__init__()
        self.block1 = nn.Sequential(
            nn.Conv2d(1, 16, kernel_size=3, padding=1),
            nn.ReLU(),
            nn.MaxPool2d(2),  # 14x14
        )
        self.block2 = nn.Sequential(
            nn.Conv2d(16, 32, kernel_size=3, padding=1),
            nn.ReLU(),
            nn.MaxPool2d(2),  # 7x7
        )
        self.flatten = nn.Flatten()
        self.fc1 = nn.Linear(32 * 7 * 7, 64)  # LoRA target
        self.relu = nn.ReLU()
        self.fc2 = nn.Linear(64, 10)  # LoRA target

    def forward(self, x: Tensor) -> Tensor:
        x = self.block1(x)
        x = self.block2(x)
        x = self.flatten(x)
        x = self.relu(self.fc1(x))
        return self.fc2(x)
