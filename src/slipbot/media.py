from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageFilter, ImageStat


class MediaError(RuntimeError):
    pass


@dataclass(frozen=True)
class Frame:
    path: Path
    fingerprint: str
    sharpness: float


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sharpness_score(path: Path) -> float:
    with Image.open(path) as image:
        edges = image.convert("L").filter(ImageFilter.FIND_EDGES)
        return float(ImageStat.Stat(edges).var[0])


class MediaProcessor:
    def __init__(self, work_dir: Path, max_image_pixels: int = 40_000_000) -> None:
        self.work_dir = work_dir
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.max_image_pixels = max_image_pixels

    def prepare_images(self, paths: list[Path]) -> list[Frame]:
        for path in paths:
            self._validate_image(path)
        frames = [
            Frame(
                path=path,
                # Uploaded screenshots must only deduplicate when their bytes are
                # identical. Sportsbook screens share so much layout that a coarse
                # perceptual hash can hide distinct wagers.
                fingerprint=sha256_file(path),
                sharpness=sharpness_score(path),
            )
            for path in paths
        ]
        return self._dedupe(frames)

    def _validate_image(self, path: Path) -> None:
        try:
            with Image.open(path) as image:
                width, height = image.size
                if width <= 0 or height <= 0 or width * height > self.max_image_pixels:
                    raise MediaError(
                        f"Image exceeds the {self.max_image_pixels:,}-pixel limit."
                    )
                image.verify()
        except MediaError:
            raise
        except Exception as exc:
            raise MediaError(f"Unreadable image: {path.name}") from exc

    def cleanup_batch(self, batch_id: str) -> None:
        directory = self.work_dir / batch_id
        if directory.is_dir():
            shutil.rmtree(directory)

    @staticmethod
    def _dedupe(frames: list[Frame]) -> list[Frame]:
        kept: list[Frame] = []
        for frame in sorted(frames, key=lambda item: item.sharpness, reverse=True):
            if all(frame.fingerprint != prior.fingerprint for prior in kept):
                kept.append(frame)
        order = {frame.path: index for index, frame in enumerate(frames)}
        return sorted(kept, key=lambda frame: order[frame.path])
