import torch
import torch.nn as nn
import torch.nn.functional as F
from torch import Tensor


class KnowledgeDistillationLoss(nn.Module):
    """
    Combined KD loss (Hinton et al. 2015):

        L = alpha * T^2 * KL(softmax(student/T) || softmax(teacher/T))
          + (1 - alpha) * CrossEntropy(student_logits, hard_labels)

    T (temperature) softens the teacher distribution to expose inter-class
    similarity (e.g. '4' resembles '9' more than '0').
    The T^2 factor rescales gradients to be comparable regardless of T.
    """

    def __init__(self, temperature: float = 4.0, alpha: float = 0.7):
        super().__init__()
        self.T = temperature
        self.alpha = alpha

    def forward(
        self,
        student_logits: Tensor,
        teacher_logits: Tensor,
        hard_labels: Tensor,
    ) -> tuple[Tensor, dict[str, float]]:
        """
        Returns:
            total_loss: scalar tensor
            components: {"kd_loss", "ce_loss", "total"}
        """
        # Soft label KD loss
        soft_student = F.log_softmax(student_logits / self.T, dim=1)
        soft_teacher = F.softmax(teacher_logits / self.T, dim=1)
        kd_loss = F.kl_div(soft_student, soft_teacher, reduction="batchmean") * (self.T ** 2)

        # Hard label CE loss
        ce_loss = F.cross_entropy(student_logits, hard_labels)

        total = self.alpha * kd_loss + (1 - self.alpha) * ce_loss

        return total, {
            "kd_loss": kd_loss.item(),
            "ce_loss": ce_loss.item(),
            "total": total.item(),
        }
