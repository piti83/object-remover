#!/usr/bin/env python3
"""Remove objects smaller than a given area from a colour image using morphology.

The program reads a colour image, finds the objects in it, removes every object
whose area (in pixels) is smaller than the value given by the user, and then
counts the objects that are left and prints their coordinates.

The processing is split into eight steps. Each step is one function below,
marked with a "Step N" banner, and they are called in order by `run_pipeline`:

    1. load        read the colour image from disk
    2. channel     reduce the colour image to one channel (luminance or saturation)
    3. smooth      Gaussian blur, so that noise does not survive thresholding
    4. binarise    Otsu's threshold; objects become white (255), background black (0)
    5. clean       morphological closing + hole filling by reconstruction
    6. filter      area opening: drop every object smaller than A_min pixels
    7. remove      paint the dropped objects with the background colour
    8. analyse     count the remaining objects, measure centroid and bounding box

Example:

    python object_remover.py photo.jpg --min-area 400 --grayscale saturation \\
        --output result.png --annotated objects.png --save-steps steps/
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

# Type alias for readability: every image in this program is a NumPy array.
# Colour images have shape (height, width, 3) in OpenCV's BGR channel order,
# single-channel images and masks have shape (height, width); all are uint8.
Image = np.ndarray

# --------------------------------------------------------------------------- #
# Fixed parameters of the pipeline                                            #
# --------------------------------------------------------------------------- #

# Size of the Gaussian kernel used in step 3. 5x5 removes pixel-level noise but
# is small enough not to merge objects that lie a few pixels apart.
BLUR_KERNEL_SIZE = (5, 5)

# Size of the structuring element of the closing in step 5. 3x3 only bridges
# one-pixel cracks in an object's outline; it must stay small, otherwise
# neighbouring objects would be glued into one (and their areas summed).
CLOSING_KERNEL_SIZE = (3, 3)

# Extra margin (in pixels) painted around each removed object in step 7. Edge
# pixels are a blend of object and background colour and are often just
# outside the mask; without the margin a faint outline would stay visible.
REMOVAL_MARGIN_PX = 2

# Width (in pixels) of the ring of background around each removed object from
# which its fill colour is taken in step 7. Wide enough to give a stable median
# (hundreds of pixels even for a tiny speck), narrow enough to stay "local", so
# that on a background with a brightness gradient the colour matches the spot.
SAMPLE_RING_PX = 5

# Gap (in pixels) left between a removed object and its sampling ring. The
# pixels right next to an object are often not real background: the object's
# shadow, its blurred edge, light reflected from it. Skipping them keeps the
# fill colour from coming out too dark (shadow) or tinted (reflection).
SAMPLE_GAP_PX = 6

# Value used for "on" pixels in binary masks. OpenCV's convention is 0 / 255.
FOREGROUND = 255


# --------------------------------------------------------------------------- #
# Step 1 - load the image                                                     #
# --------------------------------------------------------------------------- #


def load_image(path: Path) -> Image:
    """Read a colour image from `path` and return it as a BGR array.

    `cv2.imread` silently returns None on errors and cannot open paths with
    non-ASCII characters on Windows, so the file is read as raw bytes with
    NumPy and decoded with `cv2.imdecode` instead.
    """
    try:
        raw_bytes = np.fromfile(path, dtype=np.uint8)
    except OSError as error:
        raise ValueError(f"cannot read '{path}': {error.strerror}") from error

    # IMREAD_COLOR always yields three channels: grayscale inputs are expanded
    # and an alpha channel, if present, is dropped.
    image = cv2.imdecode(raw_bytes, cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError(f"'{path}' is not an image format OpenCV can decode")
    return image


# --------------------------------------------------------------------------- #
# Step 2 - reduce the colour image to one channel                             #
# --------------------------------------------------------------------------- #
#
# Thresholding (step 4) needs a single number per pixel. Which number we pick
# decides what "object" means, so the user chooses the method on the command
# line. Every method is a function `colour image -> single-channel image`; to
# add a new one, write the function and register it in GRAYSCALE_METHODS.


def luminance(image: Image) -> Image:
    """Classic grayscale: perceived brightness, Y = 0.299 R + 0.587 G + 0.114 B.

    Works when objects are clearly darker or brighter than the background,
    whatever their colour (e.g. dark items on a white sheet, real photos).
    """
    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


def saturation(image: Image) -> Image:
    """The S channel of HSV: how "colourful" a pixel is, from gray (0) to pure colour (255).

    Works when coloured objects lie on a neutral (white / gray) background:
    the background is close to 0 regardless of lighting, and every object is
    high regardless of its hue - even a yellow object that is almost as bright
    as the background and would disappear in the luminance channel.
    """
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    return hsv[:, :, 1]


# Name used on the command line -> function implementing the method.
GRAYSCALE_METHODS: dict[str, Callable[[Image], Image]] = {
    "luminance": luminance,
    "saturation": saturation,
}


def to_single_channel(image: Image, method: str) -> Image:
    """Apply the grayscale conversion method selected by name."""
    return GRAYSCALE_METHODS[method](image)


# --------------------------------------------------------------------------- #
# Step 3 - smooth                                                             #
# --------------------------------------------------------------------------- #


def smooth(channel: Image) -> Image:
    """Blur with a small Gaussian kernel.

    Without blurring, sensor noise makes individual background pixels cross the
    threshold and turn into one-pixel "objects", and makes object outlines
    ragged. The blur averages each pixel with its neighbours, which pulls those
    outliers back towards the local mean. Sigma 0 lets OpenCV derive it from
    the kernel size.
    """
    return cv2.GaussianBlur(channel, BLUR_KERNEL_SIZE, sigmaX=0)


# --------------------------------------------------------------------------- #
# Step 4 - binarise                                                           #
# --------------------------------------------------------------------------- #


def binarise(channel: Image) -> tuple[float, Image, bool]:
    """Split pixels into object (255) and background (0) with Otsu's method.

    Otsu's method looks at the histogram of the channel and picks the threshold
    that best separates it into two groups (it maximises the variance between
    the groups' means). No manual threshold is needed.

    Which side of the threshold is "object" depends on the channel: in the
    saturation channel objects are bright, in the luminance channel of a light
    background they are dark. We assume that objects cover less than half of
    the image, so if more than half of the pixels came out white the mask is
    inverted.

    Returns the threshold chosen by Otsu, the mask, and whether it was inverted.
    """
    threshold, mask = cv2.threshold(channel, 0, FOREGROUND, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    inverted = cv2.countNonZero(mask) > mask.size // 2
    if inverted:
        mask = cv2.bitwise_not(mask)
    return threshold, mask, inverted


# --------------------------------------------------------------------------- #
# Step 5 - clean the mask                                                     #
# --------------------------------------------------------------------------- #
#
# After thresholding an object is not always one solid blob: its outline can
# have small cracks and its inside can have holes (highlights, a different
# colour, or a real hole like in a ring). Both would make the measured area
# smaller than the object really is, and a crack could even split one object
# into two smaller ones - which step 6 might then wrongly remove.


def reconstruct(marker: Image, mask: Image, kernel: Image) -> Image:
    """Morphological reconstruction by dilation of `marker` under `mask`.

    Starting from the marker, we repeatedly
        1. dilate it by one step with `kernel` (grow by one pixel), and
        2. take the pixel-wise minimum with `mask` (never grow outside it),
    until nothing changes any more. This is called geodesic dilation: the
    marker "floods" every connected region of the mask it touches and nothing
    else. The result is exactly the regions of `mask` that contain at least
    one marker pixel.

    The number of iterations equals the longest path the flood has to travel,
    so for large images this simple loop can take up to a few seconds.
    """
    while True:
        grown = cv2.min(cv2.dilate(marker, kernel), mask)
        if np.array_equal(grown, marker):
            return grown
        marker = grown


def fill_holes(mask: Image, connectivity: int) -> Image:
    """Fill every hole inside the objects of a binary mask.

    A hole is a part of the background that is completely enclosed by an
    object, i.e. it cannot be reached from the image border. So:
        1. take the background (inverted mask),
        2. use the background pixels on the image border as the marker,
        3. reconstruct: this floods the background reachable from the border,
        4. everything NOT reached is object or hole -> that is the filled mask.

    The background must be flooded with the connectivity complementary to the
    objects' one: with 8-connected objects a diagonal gap in an outline does
    not let the background through, so the flood must move only in 4
    directions (cross-shaped kernel), and vice versa.
    """
    background = cv2.bitwise_not(mask)

    marker = np.zeros_like(background)
    marker[0, :] = background[0, :]
    marker[-1, :] = background[-1, :]
    marker[:, 0] = background[:, 0]
    marker[:, -1] = background[:, -1]

    background_shape = cv2.MORPH_CROSS if connectivity == 8 else cv2.MORPH_RECT
    kernel = cv2.getStructuringElement(background_shape, (3, 3))

    reachable_background = reconstruct(marker, background, kernel)
    return cv2.bitwise_not(reachable_background)


def close_cracks(mask: Image) -> Image:
    """Morphological closing (dilation followed by erosion) with a small disc.

    The dilation bridges gaps narrower than the structuring element, the
    erosion then shrinks the objects back to their original size; gaps that
    were bridged stay closed.
    """
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, CLOSING_KERNEL_SIZE)
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)


# --------------------------------------------------------------------------- #
# Step 6 - area opening                                                       #
# --------------------------------------------------------------------------- #


def area_opening(mask: Image, min_area: int, connectivity: int) -> Image:
    """Remove every connected object whose area is smaller than `min_area`.

    This is the morphological *area opening*. By definition it is the union of
    openings of the mask with every connected structuring element of area
    `min_area`: a pixel survives if some connected shape of `min_area` pixels
    fits entirely inside the object and covers that pixel. Such a shape fits
    into an object exactly when the object has at least `min_area` pixels
    (the object itself is a connected shape that large), so for a binary image
    the area opening keeps whole objects with area >= `min_area` and removes
    the rest completely - shapes of the kept objects are not changed at all.

    Trying every possible structuring element is computationally impossible,
    so we compute the same result directly:
        1. label the connected components (each object gets its own number),
        2. read the area (pixel count) of each component,
        3. keep the components whose area is at least `min_area`.
    """
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=connectivity)

    # areas[k] is the number of pixels with label k. Label 0 is the background.
    areas = stats[:, cv2.CC_STAT_AREA]
    keep = areas >= min_area
    keep[0] = False

    # keep[labels] looks up, for every pixel, whether its component is kept.
    return np.where(keep[labels], FOREGROUND, 0).astype(np.uint8)


# --------------------------------------------------------------------------- #
# Step 7 - remove the small objects from the colour image                     #
# --------------------------------------------------------------------------- #


def remove_objects(image: Image, clean_mask: Image, final_mask: Image) -> tuple[Image, Image, int]:
    """Paint over the objects that the area opening removed, each with the
    colour of the background right around it.

    Only the removed objects are touched; kept objects and the background stay
    exactly as in the input image.
        1. removed = objects before step 6 AND NOT objects after step 6,
        2. grow that region by REMOVAL_MARGIN_PX to cover the blurry edges,
           without ever reaching into a kept object,
        3. split it into separate patches (connected components) and, for each
           patch, take a ring of background SAMPLE_RING_PX wide, starting
           SAMPLE_GAP_PX away from the patch (a large dilation of the patch
           minus a smaller one, background pixels only), and fill the patch
           with the median colour of that ring.

    Why a local colour: real backgrounds are rarely uniform (light falls off,
    paper is warmer in one corner). One global background colour would leave a
    visibly lighter or darker blot wherever the local background differs from
    the average; the ring's colour matches the spot. The median rather than the
    mean keeps a few odd pixels in the ring (a shadow, a highlight) from
    shifting the colour.

    Returns the cleaned image, the mask of painted pixels and the number of
    patches painted.
    """
    removed = cv2.bitwise_and(clean_mask, cv2.bitwise_not(final_mask))

    if REMOVAL_MARGIN_PX > 0:
        size = 2 * REMOVAL_MARGIN_PX + 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
        removed = cv2.dilate(removed, kernel)
        removed[final_mask > 0] = 0

    # Pixels that may be used as colour samples: background according to the
    # mask, and not part of any patch (the margin pixels are background in the
    # mask but still carry object colour on their blurred edge).
    clean_background = (clean_mask == 0) & (removed == 0)

    # Fallback for a patch whose ring contains no clean background at all
    # (e.g. a speck squeezed between kept objects): median of all background.
    background_pixels = image[clean_background]
    if len(background_pixels) == 0:  # degenerate case: no background at all
        background_pixels = image.reshape(-1, 3)
    fallback_colour = np.median(background_pixels, axis=0)

    # The ring is "grown by gap + ring width" minus "grown by gap": two
    # dilations of the patch with discs of those radii.
    outer_radius = SAMPLE_GAP_PX + SAMPLE_RING_PX
    outer_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * outer_radius + 1, 2 * outer_radius + 1))
    inner_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * SAMPLE_GAP_PX + 1, 2 * SAMPLE_GAP_PX + 1))

    patch_count, labels, stats, _ = cv2.connectedComponentsWithStats(removed, connectivity=8)
    image_height, image_width = removed.shape
    result = image.copy()

    for label in range(1, patch_count):  # label 0 is everything else
        # Work in a window around the patch that is just big enough to hold
        # its ring, instead of dilating a full-size mask once per patch.
        left = int(stats[label, cv2.CC_STAT_LEFT])
        top = int(stats[label, cv2.CC_STAT_TOP])
        right = left + int(stats[label, cv2.CC_STAT_WIDTH])
        bottom = top + int(stats[label, cv2.CC_STAT_HEIGHT])
        rows = slice(max(top - outer_radius, 0), min(bottom + outer_radius, image_height))
        cols = slice(max(left - outer_radius, 0), min(right + outer_radius, image_width))

        patch = labels[rows, cols] == label
        patch_u8 = patch.astype(np.uint8)
        outer = cv2.dilate(patch_u8, outer_kernel) > 0
        inner = cv2.dilate(patch_u8, inner_kernel) > 0
        ring = outer & ~inner & clean_background[rows, cols]

        ring_pixels = image[rows, cols][ring]
        colour = np.median(ring_pixels, axis=0) if len(ring_pixels) > 0 else fallback_colour
        result[rows, cols][patch] = colour.astype(np.uint8)

    return result, removed, patch_count - 1


# --------------------------------------------------------------------------- #
# Step 8 - count the remaining objects and measure them                       #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class DetectedObject:
    """One object that survived the filtering. All coordinates are in pixels,
    with the origin in the top-left corner, x to the right and y downwards."""

    number: int  # 1-based index, as printed and drawn on the annotated image
    centroid_x: float  # centre of mass: mean x of the object's pixels
    centroid_y: float  # centre of mass: mean y of the object's pixels
    left: int  # bounding box: leftmost column
    top: int  # bounding box: topmost row
    width: int  # bounding box width
    height: int  # bounding box height
    area: int  # number of pixels


def analyse(mask: Image, connectivity: int) -> list[DetectedObject]:
    """Label the objects of the final mask and measure each of them.

    `connectedComponentsWithStats` returns, per component, its bounding box
    and area, and its centroid - the average of the x and y coordinates of all
    its pixels (image moments m10/m00 and m01/m00). For a ring the centroid
    lies in the hole, which is correct: it is the centre of mass.
    """
    count, _, stats, centroids = cv2.connectedComponentsWithStats(mask, connectivity=connectivity)
    return [
        DetectedObject(
            number=label,
            centroid_x=float(centroids[label][0]),
            centroid_y=float(centroids[label][1]),
            left=int(stats[label, cv2.CC_STAT_LEFT]),
            top=int(stats[label, cv2.CC_STAT_TOP]),
            width=int(stats[label, cv2.CC_STAT_WIDTH]),
            height=int(stats[label, cv2.CC_STAT_HEIGHT]),
            area=int(stats[label, cv2.CC_STAT_AREA]),
        )
        for label in range(1, count)  # label 0 is the background
    ]


def count_objects(mask: Image, connectivity: int) -> int:
    """Number of connected objects in a mask (background not counted)."""
    count, _ = cv2.connectedComponents(mask, connectivity=connectivity)
    return count - 1


# --------------------------------------------------------------------------- #
# Pipeline                                                                    #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class PipelineResult:
    """Every intermediate image and number, so that each step can be inspected or saved."""

    image: Image  # step 1
    channel: Image  # step 2
    smoothed: Image  # step 3
    otsu_threshold: float  # step 4
    otsu_inverted: bool  # step 4
    binary: Image  # step 4
    closed: Image  # step 5a
    clean_mask: Image  # step 5b
    final_mask: Image  # step 6
    result: Image  # step 7
    removed_region: Image  # step 7
    patch_count: int  # step 7
    objects: list[DetectedObject]  # step 8


def run_pipeline(image: Image, min_area: int, grayscale: str, connectivity: int) -> PipelineResult:
    """Run steps 2-8 on an already loaded image."""
    channel = to_single_channel(image, grayscale)
    smoothed = smooth(channel)
    otsu_threshold, binary, otsu_inverted = binarise(smoothed)
    closed = close_cracks(binary)
    clean_mask = fill_holes(closed, connectivity)
    final_mask = area_opening(clean_mask, min_area, connectivity)
    result, removed_region, patch_count = remove_objects(image, clean_mask, final_mask)
    objects = analyse(final_mask, connectivity)
    return PipelineResult(
        image=image,
        channel=channel,
        smoothed=smoothed,
        otsu_threshold=otsu_threshold,
        otsu_inverted=otsu_inverted,
        binary=binary,
        closed=closed,
        clean_mask=clean_mask,
        final_mask=final_mask,
        result=result,
        removed_region=removed_region,
        patch_count=patch_count,
        objects=objects,
    )


# --------------------------------------------------------------------------- #
# Output: report, annotated image, files                                      #
# --------------------------------------------------------------------------- #


def percent_on(mask: Image) -> str:
    """Share of "on" pixels in a mask, formatted as a percentage."""
    return f"{100 * cv2.countNonZero(mask) / mask.size:.1f}%"


def format_steps(outcome: PipelineResult, min_area: int, grayscale: str, connectivity: int) -> str:
    """One line per step with the numbers that show what the step did."""
    height, width = outcome.image.shape[:2]
    objects_after_otsu = count_objects(outcome.binary, connectivity)
    objects_after_closing = count_objects(outcome.closed, connectivity)
    objects_before_filter = count_objects(outcome.clean_mask, connectivity)
    kept = len(outcome.objects)
    filled_pixels = cv2.countNonZero(outcome.clean_mask) - cv2.countNonZero(outcome.closed)
    lines = [
        f"[1/8] load      {width} x {height} px",
        f"[2/8] channel   {grayscale}: values {outcome.channel.min()}..{outcome.channel.max()}, "
        f"mean {outcome.channel.mean():.0f}",
        f"[3/8] smooth    Gaussian {BLUR_KERNEL_SIZE[0]}x{BLUR_KERNEL_SIZE[1]}",
        f"[4/8] binarise  Otsu threshold {outcome.otsu_threshold:.0f}"
        f"{', mask inverted' if outcome.otsu_inverted else ''}: "
        f"{percent_on(outcome.binary)} of pixels are objects, {objects_after_otsu} objects",
        f"[5/8] clean     closing {CLOSING_KERNEL_SIZE[0]}x{CLOSING_KERNEL_SIZE[1]} -> {objects_after_closing} objects; "
        f"hole filling added {filled_pixels} px -> {objects_before_filter} objects",
        f"[6/8] filter    area opening, A_min = {min_area} px, {connectivity}-connectivity: "
        f"kept {kept}, removed {objects_before_filter - kept}",
        f"[7/8] remove    painted {outcome.patch_count} patches ({cv2.countNonZero(outcome.removed_region)} px), "
        f"each with the median colour of a background ring {SAMPLE_GAP_PX} px away from it",
        f"[8/8] analyse   {kept} objects remaining",
    ]
    return "\n".join(lines)


def format_objects(objects: list[DetectedObject]) -> str:
    """Table of the remaining objects: centroid, bounding box and area."""
    lines = [
        f"{'#':>3}  {'centroid x':>10}  {'centroid y':>10}  {'left':>5}  {'top':>5}  {'width':>5}  {'height':>6}  {'area':>7}"
    ]
    for obj in objects:
        lines.append(f"{obj.number:>3}  {obj.centroid_x:>10.1f}  {obj.centroid_y:>10.1f}  {obj.left:>5}  "
                     f"{obj.top:>5}  {obj.width:>5}  {obj.height:>6}  {obj.area:>7}")
    return "\n".join(lines)


def annotate(image: Image, objects: list[DetectedObject]) -> Image:
    """Draw each object's bounding box (green), centroid (red cross) and number."""
    green, red, black = (0, 170, 0), (0, 0, 255), (0, 0, 0)
    annotated = image.copy()
    for obj in objects:
        top_left = (obj.left, obj.top)
        bottom_right = (obj.left + obj.width - 1, obj.top + obj.height - 1)
        cv2.rectangle(annotated, top_left, bottom_right, green, thickness=2)

        centre = (round(obj.centroid_x), round(obj.centroid_y))
        cv2.drawMarker(annotated, centre, red, cv2.MARKER_CROSS, markerSize=12, thickness=2)

        label_position = (obj.left, max(obj.top - 6, 14))  # above the box, but inside the image
        cv2.putText(annotated, str(obj.number), label_position, cv2.FONT_HERSHEY_SIMPLEX, 0.6, black, 2)
    return annotated


def write_image(path: Path, image: Image) -> None:
    """Save an image; the format follows the file extension (.png, .jpg, ...).

    Encoded with `cv2.imencode` and written by NumPy for the same reason as in
    `load_image`: to get real errors and support any path.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, encoded = cv2.imencode(path.suffix or ".png", image)
    if not ok:
        raise ValueError(f"cannot encode an image as '{path.suffix}'")
    encoded.tofile(path)


def make_overview(panels: list[tuple[str, Image]], columns: int = 3, tile_width: int = 600) -> Image:
    """Put captioned, downscaled copies of several images into one grid image.

    Masks and single-channel images are converted to BGR so that every tile
    can be stacked into the same colour array.
    """
    caption_height = 36
    tiles = []
    for caption, image in panels:
        if image.ndim == 2:
            image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        scale = tile_width / image.shape[1]
        tile_height = round(image.shape[0] * scale)
        scaled = cv2.resize(image, (tile_width, tile_height), interpolation=cv2.INTER_AREA)

        caption_bar = np.full((caption_height, tile_width, 3), 255, dtype=np.uint8)
        cv2.putText(caption_bar, caption, (10, 25), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 0, 0), 2)
        tiles.append(np.vstack([caption_bar, scaled]))

    # Pad the last row with white tiles so that every row has `columns` tiles.
    blank = np.full_like(tiles[0], 255)
    tiles += [blank] * (-len(tiles) % columns)
    rows = [np.hstack(tiles[i : i + columns]) for i in range(0, len(tiles), columns)]
    return np.vstack(rows)


def save_steps(directory: Path, outcome: PipelineResult, grayscale: str) -> None:
    """Write every intermediate image into `directory`, numbered by step, plus
    `00_overview.png` showing all of them side by side."""
    annotated = annotate(outcome.image, outcome.objects)
    steps = {
        "01_input.png": outcome.image,
        f"02_channel_{grayscale}.png": outcome.channel,
        "03_smoothed.png": outcome.smoothed,
        "04_otsu.png": outcome.binary,
        "05a_closed.png": outcome.closed,
        "05b_holes_filled.png": outcome.clean_mask,
        "06_area_opening.png": outcome.final_mask,
        "07a_removed_region.png": outcome.removed_region,
        "07b_result.png": outcome.result,
        "08_annotated.png": annotated,
    }
    for name, image in steps.items():
        write_image(directory / name, image)

    overview = make_overview([
        ("1. input", outcome.image),
        (f"2. channel: {grayscale}", outcome.channel),
        ("3. Gaussian blur", outcome.smoothed),
        (f"4. Otsu (threshold {outcome.otsu_threshold:.0f})", outcome.binary),
        ("5a. closing", outcome.closed),
        ("5b. holes filled", outcome.clean_mask),
        ("6. area opening", outcome.final_mask),
        ("7. small objects removed", outcome.result),
        (f"8. {len(outcome.objects)} objects remaining", annotated),
    ])
    write_image(directory / "00_overview.png", overview)


# --------------------------------------------------------------------------- #
# Command line                                                                #
# --------------------------------------------------------------------------- #


def positive_int(text: str) -> int:
    """argparse type: an integer >= 1."""
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be a positive integer, got {value}")
    return value


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Remove objects smaller than a given area from a colour image, "
        "then count the remaining objects and print their coordinates.",
    )
    parser.add_argument("input", type=Path, help="colour image to process (PNG, JPEG, BMP, ...)")
    parser.add_argument(
        "-a", "--min-area", type=positive_int, required=True, metavar="PIXELS",
        help="objects with fewer pixels than this are removed",
    )
    parser.add_argument(
        "-g", "--grayscale", choices=GRAYSCALE_METHODS, default="saturation",
        help="how the colour image is reduced to one channel before thresholding: "
        "'saturation' for coloured objects on a neutral background, "
        "'luminance' for objects darker/brighter than the background (default: %(default)s)",
    )
    parser.add_argument(
        "-c", "--connectivity", type=int, choices=(4, 8), default=8,
        help="pixels touching only by a corner belong to the same object with 8, not with 4 (default: %(default)s)",
    )
    parser.add_argument("-o", "--output", type=Path, help="write the image with small objects removed here")
    parser.add_argument("--annotated", type=Path, help="write the input image with the remaining objects marked here")
    parser.add_argument("--save-steps", type=Path, metavar="DIR", help="write every intermediate image into DIR")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_arguments(argv)

    try:
        image = load_image(args.input)  # step 1
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    outcome = run_pipeline(image, args.min_area, args.grayscale, args.connectivity)  # steps 2-8
    print(format_steps(outcome, args.min_area, args.grayscale, args.connectivity))
    print()
    print(format_objects(outcome.objects))

    try:
        if args.output:
            write_image(args.output, outcome.result)
        if args.annotated:
            write_image(args.annotated, annotate(outcome.image, outcome.objects))
        if args.save_steps:
            save_steps(args.save_steps, outcome, args.grayscale)
    except (OSError, ValueError) as error:
        print(f"error: cannot write output: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
