# Rotating a saved page

Open a page in the library. Under the corrected image, choose **Rotate** and
select **180°** for upside-down writing, **90°** for a clockwise quarter turn,
or **270°** for a counterclockwise quarter turn. The angle saves immediately.
Choose **0°** to restore the initial orientation of the current crop.

**Show original** displays the untouched image. **Adjust corners** also uses
that image, so mark the corners in the original orientation. The saved crop
keeps your rotation. The angle control appears only on the corrected view.
Draft text stays in the form during rotation. Use **Save changes** to keep it.

## Storage and suggestions

The image worker rotates the current corrected PNG by the difference between
the saved and requested angles. Quarter turns rearrange pixels without
interpolation. The worker writes a new PNG and thumbnail before updating the
database. Older libraries start at zero degrees. Previous image revisions
consume additional disk space until a retention policy is added.

An angle change supersedes pending suggestions and queues a fresh run when
AI is enabled. Saved manual metadata takes priority. The original upload,
normalized original, page ID, and corner coordinates stay unchanged.

## API and verification

Send an authenticated `PUT /api/pages/{page_id}/rotation` with JSON
`{"degrees":180}`. The response includes the page's absolute clockwise
`rotation` and image `generation`. Repeating the current angle creates no
additional revision or inference job. Unsupported angles return HTTP 422.

Run `uv run --locked pytest tests/test_laptop.py -k rotation` to verify
pixel orientation, recropping, reopening the library, and stale inference.
The browser smoke test also rotates a page with unsaved text and checks the
angle after recropping. Reading direction is still a manual choice.
