#!/usr/bin/env python3
"""Generate synthetic test images for object_remover.py, with known ground truth.

Two images are written to the output directory (default: examples/):

    coloured_shapes.png   coloured objects of many sizes on a light gray, slightly
                          uneven background, plus a ring and small coloured specks.
                          Meant for `--grayscale saturation`.

    size_ladder.png       dark gray objects on light "paper" with a brightness
                          gradient. The objects have deliberately chosen areas
                          (from 100 to 12 800 px, each step doubling), so changing
                          --min-area shows exactly where the cut-off falls.
                          Meant for `--grayscale luminance`.

For every image a CSV file with the ground truth is written next to it: one row
per object with its centroid, bounding box and area, measured on the exact mask
that was drawn (a ring counts with its hole, as object_remover.py fills holes).
Comparing that CSV with the program's table shows whether the program is right.

The images are generated from a fixed random seed, so every run produces the
same files.
"""

from __future__ import annotations

import argparse
import csv
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

# A drawing function receives the array to draw into and the colour to use.
# It is called twice: once on an empty mask (to learn the object's shape) and
# once on the image itself. cv2 drawing functions accept both.
Draw = Callable[[np.ndarray, tuple[int, ...]], None]

# Gap kept between any two objects, in pixels. Objects must not touch: two
# touching objects form one connected component and would be measured as one.
MIN_GAP_PX = 12


@dataclass(frozen=True)
class GroundTruth:
    """What the program should report for one object."""

    name: str
    centroid_x: float
    centroid_y: float
    left: int
    top: int
    width: int
    height: int
    area: int


class Canvas:
    """An image under construction plus a record of where objects already are."""

    def __init__(self, background: np.ndarray) -> None:
        self.background = background  # kept to restore ring holes
        self.image = background.copy()
        self.occupied = np.zeros(background.shape[:2], dtype=np.uint8)
        self.objects: list[GroundTruth] = []

    def shape_mask(self, draw: Draw) -> np.ndarray:
        """Draw the shape on an empty mask to find out which pixels it covers."""
        mask = np.zeros_like(self.occupied)
        draw(mask, (255,))
        return mask

    def fits(self, mask: np.ndarray) -> bool:
        """True if the shape stays MIN_GAP_PX away from every object drawn so far
        and does not touch the image border (a cut object has a different area)."""
        size = 2 * MIN_GAP_PX + 1
        keep_out = cv2.dilate(self.occupied, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size)))
        if np.any((mask > 0) & (keep_out > 0)):
            return False
        border = np.ones_like(mask, dtype=bool)
        border[2:-2, 2:-2] = False
        return not np.any(mask[border])

    def add(self, name: str, draw: Draw, colour: tuple[int, int, int], hole: Draw | None = None) -> bool:
        """Draw one object if it fits; record its ground truth. Returns whether it was drawn.

        `hole`, if given, is cut out of the object afterwards by restoring the
        background there (used for the ring). The ground truth area includes
        the hole, matching the hole filling done by object_remover.py.
        """
        mask = self.shape_mask(draw)
        if not self.fits(mask):
            return False

        draw(self.image, colour)
        if hole is not None:
            hole_mask = self.shape_mask(hole) > 0
            self.image[hole_mask] = self.background[hole_mask]

        self.occupied |= mask
        self.objects.append(measure(name, mask))
        return True


def measure(name: str, mask: np.ndarray) -> GroundTruth:
    """Centroid, bounding box and area of a single-object mask."""
    ys, xs = np.nonzero(mask)
    return GroundTruth(
        name=name,
        centroid_x=float(xs.mean()),
        centroid_y=float(ys.mean()),
        left=int(xs.min()),
        top=int(ys.min()),
        width=int(xs.max() - xs.min() + 1),
        height=int(ys.max() - ys.min() + 1),
        area=int(len(xs)),
    )


def gradient_background(height: int, width: int, base: float, x_slope: float, y_slope: float) -> np.ndarray:
    """A neutral (gray) background whose brightness changes linearly across the
    image, imitating uneven lighting."""
    ys, xs = np.mgrid[0:height, 0:width]
    level = base + x_slope * xs / width + y_slope * ys / height
    gray = np.clip(level, 0, 255).astype(np.uint8)
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)


def add_noise(image: np.ndarray, sigma: float, rng: np.random.Generator) -> np.ndarray:
    """Gaussian sensor noise, applied at the very end to the whole image."""
    noisy = image.astype(np.float32) + rng.normal(0, sigma, image.shape)
    return np.clip(noisy, 0, 255).astype(np.uint8)


def circle(centre: tuple[int, int], radius: int) -> Draw:
    return lambda target, colour: cv2.circle(target, centre, radius, colour, thickness=-1, lineType=cv2.LINE_8)


def rectangle(top_left: tuple[int, int], bottom_right: tuple[int, int]) -> Draw:
    return lambda target, colour: cv2.rectangle(target, top_left, bottom_right, colour, thickness=-1)


def ellipse(centre: tuple[int, int], axes: tuple[int, int], angle: float) -> Draw:
    return lambda target, colour: cv2.ellipse(target, centre, axes, angle, 0, 360, colour, thickness=-1)


def polygon(points: list[tuple[int, int]]) -> Draw:
    vertices = np.array(points, dtype=np.int32)
    return lambda target, colour: cv2.fillPoly(target, [vertices], colour)


def scatter_specks(canvas: Canvas, count: int, radii: tuple[int, int], colours: list[tuple[int, int, int]],
                   rng: np.random.Generator) -> None:
    """Place `count` small discs at random free positions."""
    height, width = canvas.occupied.shape
    placed = 0
    while placed < count:
        centre = (int(rng.integers(10, width - 10)), int(rng.integers(10, height - 10)))
        radius = int(rng.integers(*radii))
        colour = colours[int(rng.integers(len(colours)))]
        if canvas.add(f"speck_{placed + 1}", circle(centre, radius), colour):
            placed += 1


# --------------------------------------------------------------------------- #
# Image 1 - coloured shapes on a light neutral background                     #
# --------------------------------------------------------------------------- #

RED, BLUE, GREEN, PURPLE, ORANGE, TEAL = (40, 40, 200), (200, 80, 30), (30, 160, 60), (160, 40, 160), (20, 140, 230), (150, 150, 20)


def coloured_shapes(rng: np.random.Generator) -> Canvas:
    canvas = Canvas(gradient_background(600, 900, base=225, x_slope=15, y_slope=-10))

    # Large objects (thousands of pixels): should survive any reasonable A_min.
    canvas.add("circle_large", circle((130, 130), 70), RED)
    canvas.add("rectangle_large", rectangle((300, 60), (460, 190)), GREEN)
    canvas.add("ellipse_large", ellipse((420, 420), (110, 55), 25), PURPLE)
    canvas.add("triangle_large", polygon([(700, 330), (850, 560), (600, 540)]), BLUE)
    canvas.add("ring", circle((720, 130), 70), ORANGE, hole=circle((720, 130), 35))

    # Medium objects (hundreds of pixels): the interesting range for A_min.
    canvas.add("circle_medium", circle((560, 230), 18), RED)  # ~1000 px
    canvas.add("square_medium", rectangle((150, 480), (179, 509)), TEAL)  # 900 px
    canvas.add("bar_thin", rectangle((60, 330), (260, 337)), BLUE)  # 1608 px, but only 8 px thick
    canvas.add("circle_small", circle((250, 250), 10), GREEN)  # ~300 px

    # Many tiny specks (10-150 px): what the program is meant to remove.
    scatter_specks(canvas, 30, radii=(2, 7), colours=[RED, BLUE, GREEN, PURPLE, ORANGE, TEAL], rng=rng)

    canvas.image = add_noise(canvas.image, sigma=5, rng=rng)
    return canvas


# --------------------------------------------------------------------------- #
# Image 2 - dark objects of doubling area on light paper                      #
# --------------------------------------------------------------------------- #


def size_ladder(rng: np.random.Generator) -> Canvas:
    canvas = Canvas(gradient_background(560, 960, base=215, x_slope=25, y_slope=10))
    areas = [100, 200, 400, 800, 1600, 3200, 6400, 12800]
    grays = [(60, 60, 60), (30, 30, 30), (90, 90, 90), (45, 45, 45)]

    # Top row: discs; bottom row: squares; both of the same areas. The dark
    # shades vary so that the objects are not all equally contrasted.
    x = 40
    for index, area in enumerate(areas):
        radius = round(np.sqrt(area / np.pi))
        side = round(np.sqrt(area))
        column_width = 2 * radius
        canvas.add(f"disc_{area}", circle((x + radius, 140), radius), grays[index % len(grays)])
        canvas.add(f"square_{area}", rectangle((x + radius - side // 2, 330), (x + radius - side // 2 + side - 1,
                                                                             330 + side - 1)),
                   grays[(index + 1) % len(grays)])
        x += column_width + 40

    scatter_specks(canvas, 15, radii=(2, 5), colours=grays, rng=rng)
    canvas.image = add_noise(canvas.image, sigma=6, rng=rng)
    return canvas


# --------------------------------------------------------------------------- #
# Output                                                                      #
# --------------------------------------------------------------------------- #


def write_ground_truth(path: Path, objects: list[GroundTruth]) -> None:
    """CSV sorted by area (largest first), so the A_min cut-off is easy to read."""
    with path.open("w", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["name", "centroid_x", "centroid_y", "left", "top", "width", "height", "area"])
        for obj in sorted(objects, key=lambda o: o.area, reverse=True):
            writer.writerow([obj.name, f"{obj.centroid_x:.1f}", f"{obj.centroid_y:.1f}",
                             obj.left, obj.top, obj.width, obj.height, obj.area])


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate synthetic test images with ground truth.")
    parser.add_argument("--out", type=Path, default=Path("examples"), help="output directory (default: %(default)s)")
    parser.add_argument("--seed", type=int, default=7, help="random seed (default: %(default)s)")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    rng = np.random.default_rng(args.seed)
    for name, build in (("coloured_shapes", coloured_shapes), ("size_ladder", size_ladder)):
        canvas = build(rng)
        cv2.imwrite(str(args.out / f"{name}.png"), canvas.image)
        write_ground_truth(args.out / f"{name}_ground_truth.csv", canvas.objects)
        areas = sorted((obj.area for obj in canvas.objects), reverse=True)
        print(f"{name}.png: {len(areas)} objects, areas {areas[-1]}..{areas[0]} px")


if __name__ == "__main__":
    main()
