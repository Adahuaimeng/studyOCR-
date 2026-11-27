"""Reversible OCR preparation with coordinate mapping to the untouched page."""

from dataclasses import dataclass
from math import ceil, floor, isfinite

import cv2
import numpy as np
from PIL import Image

from ocr_core import Rect


@dataclass(frozen=True)
class Preprocessing:
    angle: float = 0
    shadow: bool = False
    crop: Rect | None = None

    def __post_init__(self):
        if (type(self.angle) not in (float, int) or not isfinite(self.angle)
                or not -20 <= self.angle <= 20 or type(self.shadow) is not bool):
            raise ValueError("纠偏角度请填写 -20 到 20 度。")

    @property
    def enabled(self):
        return bool(self.angle or self.shadow or self.crop)


@dataclass(frozen=True)
class PreparedPage:
    image: Image.Image
    area: Rect
    inverse: np.ndarray

    def source_bounds(self, bounds):
        corners = np.array([[bounds.left, bounds.top, 1], [bounds.right, bounds.top, 1],
                            [bounds.left, bounds.bottom, 1], [bounds.right, bounds.bottom, 1]])
        xs, ys = self.inverse @ corners.T
        source = Rect(floor(xs.min() + 1e-7), floor(ys.min() + 1e-7),
                      ceil(xs.max() - 1e-7), ceil(ys.max() - 1e-7))
        return source.translated(self.area.left, self.area.top).intersection(self.area)


def normalize_shadows(rgb):
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    h, w = gray.shape
    ratio = min(1, 160 / max(w, h))
    tiny = cv2.resize(gray, (max(1, round(w * ratio)), max(1, round(h * ratio))),
                      interpolation=cv2.INTER_AREA)
    background = cv2.morphologyEx(tiny, cv2.MORPH_CLOSE,
                                 cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)))
    background = cv2.GaussianBlur(background, (0, 0), 4)
    light = cv2.resize(background, (w, h), interpolation=cv2.INTER_LINEAR)
    gain = np.clip(245 / np.maximum(light, 1).astype(np.float32), 0.95, 2.15)
    return np.clip(rgb * gain[:, :, None], 0, 255).astype(np.uint8)


def prepare_page(image, area, settings):
    """Generate only the pixels needed for recognition and a map back to the page."""
    source = area.crop(image)
    source.thumbnail((3400, 3400), Image.Resampling.LANCZOS)
    w, h = source.size
    transform = np.array([[w / area.width, 0, 0], [0, h / area.height, 0], [0, 0, 1]])
    if settings.shadow or settings.angle:
        pixels = np.asarray(source)
        if settings.shadow:
            pixels = normalize_shadows(pixels)
        if settings.angle:
            turn = cv2.getRotationMatrix2D((w / 2, h / 2), settings.angle, 1)
            cos_angle, sin_angle = abs(turn[0, 0]), abs(turn[0, 1])
            out_w = ceil(w * cos_angle + h * sin_angle)
            out_h = ceil(h * cos_angle + w * sin_angle)
            turn[:, 2] += ((out_w - w) / 2, (out_h - h) / 2)
            pixels = cv2.warpAffine(pixels, turn, (out_w, out_h), flags=cv2.INTER_CUBIC,
                                    borderMode=cv2.BORDER_CONSTANT, borderValue=(255, 255, 255))
            transform = np.vstack((turn, [0, 0, 1])) @ transform
        source = Image.fromarray(pixels)
    return PreparedPage(source, area, cv2.invertAffineTransform(transform[:2]))
