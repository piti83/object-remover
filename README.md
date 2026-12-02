# object-remover

Removes objects smaller than a given area from a colour image using
morphological operations, then counts the remaining objects and prints their
coordinates.

## Setup

Requires Python ≥ 3.10.

```sh
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Usage

```sh
python object_remover.py photo.jpg --min-area 400
python object_remover.py photo.jpg -a 400 -g luminance -o result.png --annotated objects.png --save-steps steps/
```

| Option | Default | Meaning |
| --- | --- | --- |
| `input` | — | colour image to process |
| `-a`, `--min-area PIXELS` | required | objects with fewer pixels are removed |
| `-g`, `--grayscale` | `saturation` | single-channel conversion: `saturation` (coloured objects on a neutral background) or `luminance` (objects darker/brighter than the background) |
| `-c`, `--connectivity` | `8` | `4` or `8`; with `8` pixels touching by a corner form one object |
| `-o`, `--output PATH` | — | write the image with the small objects removed |
| `--annotated PATH` | — | write the input with the remaining objects marked (box, centroid, number) |
| `--save-steps DIR` | — | write every intermediate image of the pipeline, plus `00_overview.png` with all steps in one grid |

The pipeline steps are described at the top of `object_remover.py`.

The program prints one line per step (Otsu threshold, object counts after
each cleaning step, how many objects were removed, …) followed by a table of
the remaining objects: centroid, bounding box and area.

## Test images

```sh
python make_test_images.py   # writes examples/*.png and examples/*_ground_truth.csv
```

`coloured_shapes.png` (use `-g saturation`) and `size_ladder.png` (use
`-g luminance`, object areas double from 100 to 12 800 px) are synthetic
images with known objects. The CSV next to each image lists every object's
centroid, bounding box and area, so the program's output can be checked:
with `--min-area A` it should keep exactly the rows with `area >= A`.

## Example runs

```sh
./run_examples.sh
```

Runs the program on the synthetic images and on the photos in `photos/` with
hand-picked configurations (method and minimum area) and writes each run to
`out/<image>-<method>-a<min area>/`: `result.png`, `annotated.png`,
`steps/` (with `00_overview.png`) and `report.txt`.
