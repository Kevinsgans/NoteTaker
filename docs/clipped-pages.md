# Straightening photos with missing corners

A close-up can show all four paper edges while a corner falls outside the photo.
That breaks the closed outline the original scanner looked for. New uploads and
manual captures now get a second detection pass when the outline search fails.

## What you will see

Open the page and use **Show original** to compare it with the estimated crop.
A message below the preview flags estimated corners. White triangles represent
areas outside the photo. If any writing is missing, retake the photo with a
margin of desk visible on all sides. **Adjust corners** lets you select a
smaller area within the original.

Existing pages keep their saved crops. Upload the original as a new page to try
the detector again. Retrying metadata alone only reruns the model.

## How it works

The fallback runs OpenCV's line segment detector on the same grayscale image
used for outline detection, capped at 1,000 pixels on the longest side. Each
edge must span at least 15% of its axis and lie near the matching frame border.
At least nine of fifteen samples must show brighter paper inside the edge.
The longest qualifying segment on each side supplies a line.

The scanner intersects adjacent lines and uses the resulting four corners for
perspective correction. It rejects estimates extending more than 12% beyond
the frame or covering less than 65% or more than 115% of the frame area.
At least one estimated corner must be outside the frame. The saved quality
measurements include `estimated_corners` for review.

Preview and automatic capture still require a closed outline. This keeps line
detection out of the preview loop and avoids automatically saving incomplete
pages. Manual corner edits remain restricted to visible pixels.

## Evidence and limits

The previous detector returned no page on two local photos of the same
worksheet. The new fallback produced a crop that passed the existing blur and
exposure checks on both. Visual inspection showed less desk around the page.
One image remained upside down. These observations cover one worksheet and
do not establish a general accuracy rate. No personal photos are included.

Run `uv run --locked pytest tests/test_vision.py -q` to check the synthetic
page at four rotations, rejection with only two edges, manual bounds, and
the strict automatic path. A long bright border on a desk can still look like
paper. Curved sheets, strong shadows, and large rotations can defeat the fit.

Use [page rotation](page-rotation.md) to fix upside-down scans.
Future improvements worth testing include a crop preview before saving
and lighting correction that preserves pencil
and colored ink. Compare each against annotated pages from separate lectures.
