from torchvision import transforms


def get_transform(preset: str = "train") -> transforms.Compose:
    """
    preset: "train" | "eval" | "augmented"
    """
    normalize = transforms.Normalize((0.1307,), (0.3081,))

    if preset == "augmented":
        return transforms.Compose([
            transforms.RandomCrop(28, padding=2),
            transforms.RandomRotation(10),
            transforms.ToTensor(),
            normalize,
        ])
    else:
        # "train" and "eval" both use basic normalize for reproducibility
        return transforms.Compose([
            transforms.ToTensor(),
            normalize,
        ])
