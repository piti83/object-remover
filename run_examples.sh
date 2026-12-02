#!/usr/bin/env bash
# Run object_remover.py on the synthetic test images and the photos in photos/
# with a set of hand-picked configurations. Each run gets its own directory in
# out/<image>-<method>-a<min area>/ with result.png, annotated.png, steps/ and
# the program's text output in report.txt.
#
# The minimum areas were chosen by looking at the object areas each photo
# produces (run with -a 1 to list them all), so that every configuration
# visibly removes something.
#
# Usage: ./run_examples.sh            (run from the repository root)

set -euo pipefail
cd "$(dirname "$0")"

PYTHON=${PYTHON:-.venv/bin/python}

# run <image path> <grayscale method> <min area> [comment]
run() {
    local image=$1 method=$2 min_area=$3 comment=${4:-}
    local name
    name=$(basename "${image%.*}")
    local dir="out/${name}-${method}-a${min_area}"
    mkdir -p "$dir"
    "$PYTHON" object_remover.py "$image" --grayscale "$method" --min-area "$min_area" \
        --output "$dir/result.png" --annotated "$dir/annotated.png" --save-steps "$dir/steps" > "$dir/report.txt"
    printf '%-45s %s\n' "$dir" "$(grep -o '[0-9]* objects remaining' "$dir/report.txt")  ${comment}"
}

# --------------------------------------------------------------------------- synthetic images
"$PYTHON" make_test_images.py > /dev/null

run examples/coloured_shapes.png saturation 50    "only the tiniest specks go"
run examples/coloured_shapes.png saturation 500   "all specks and the small circle go"
run examples/coloured_shapes.png saturation 1200  "medium objects go too, the thin bar stays (1608 px)"
run examples/coloured_shapes.png saturation 20000 "only the two largest shapes stay"
run examples/coloured_shapes.png luminance  500   "same result with the other channel"

run examples/size_ladder.png luminance  150  "everything from 200 px up stays"
run examples/size_ladder.png luminance  1000 "cut-off between 800 and 1600 px"
run examples/size_ladder.png luminance  5000 "only the two largest pairs stay"
run examples/size_ladder.png saturation 1000 "WRONG METHOD: gray objects have no saturation"

# --------------------------------------------------------------------------- photos
# Peppers on paper (4000x3000). Two peppers touch by a stem and are measured as one.
run photos/fruits.jpg luminance  1000   "noise removed, all peppers stay"
run photos/fruits.jpg luminance  200000 "the smallest pepper and a loose stem go"
run photos/fruits.jpg luminance  350000 "only the two largest objects stay"
run photos/fruits.jpg saturation 1000   "LIMITATION: dark peppers have low saturation, masks break up"

# Coffee beans around a cup. Touching beans merge; the cup is one big object.
run photos/coffee.jpg luminance 300   "coffee grounds removed, single beans stay"
run photos/coffee.jpg luminance 1500  "single beans removed, clusters and the cup stay"
run photos/coffee.jpg luminance 10000 "only the cup (with touching beans) and the largest bean cluster stay"

# Screws (small image, 282x272). Overlapping screws form one cluster.
run photos/screws.png luminance 200  "the two smallest screws go"
run photos/screws.png luminance 600  "the short separate screws go"
run photos/screws.png luminance 1000 "only the big cluster and the longest screw stay"

# Coins on white. LIMITATION: shiny coins are as bright as the background, so
# their masks break into pieces; the run still shows what happens.
run photos/coins.png luminance 500   "debris removed, coins partly segmented"
run photos/coins.png luminance 20000 "only the best segmented coins stay"
