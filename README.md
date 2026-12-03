# Volumix

Volumix collects existing FreeSurfer scalar statistics into a wide
participant-by-session TSV for statistical analysis. It performs no
segmentation, FreeSurfer processing, averaging, or quality control. The prior
participant-level fMRIPrep ROI tool is replaced; restore the separate backup if
that workflow is needed.

## Installation and usage

Requires Python 3.10 or later; no FreeSurfer installation or additional runtime
packages are required to read existing outputs.

```bash
python -m pip install .
volumix /data/bids /data/derivatives/volumix group \
  --freesurfer-dir /data/freesurfer
```

Alternatively run `python volumix.py ...` directly. If `--freesurfer-dir` is
omitted, the input is `BIDS_DIR/derivatives/freesurfer`. The input must be a
FreeSurfer `SUBJECTS_DIR` containing subject directories named `sub-01`,
`sub-01_ses-02`, or `sub-01/ses-02`, with their native `stats/*.stats`.
Non-BIDS subject directory names, including FreeSurfer longitudinal names,
are not guessed or mapped. Duplicate subject/session directories cause an
error. If your FreeSurfer subjects use other names, make a separately prepared
BIDS-named input directory with an independently verified mapping.

`--participant-label 01 02` selects subjects. An optional
`--participants-file /path/participants.tsv` takes precedence over
`BIDS_DIR/participants.tsv`; absent either, only FreeSurfer measures are
included. If present, `participants.json` next to that TSV supplies metadata
definitions. Participant IDs must be unique BIDS `sub-` IDs. The join is a
left join from processed subjects; participant metadata is repeated for each
session. Unmatched subjects have `n/a` metadata and generate a warning.
Rows are not created for participants without FreeSurfer output.

Outputs are protected against replacement unless `--overwrite` is specified.
Input data are never modified. The output must be separate from the FreeSurfer
input, and if inside the BIDS input it must be below `derivatives/`.

## Outputs

```text
OUTPUT_DIR/
  dataset_description.json
  group/
    desc-volumix_summary.tsv
    desc-volumix_summary.json
    desc-volumix_provenance.json
```

The table has `participant_id`, participant metadata columns, and one column
per statistic. A generated `session` column is included if any BIDS subject
has a `ses-*` directory or any FreeSurfer subject directory encodes a session,
even if that subject was not selected. Its value is `ses-...`, or `n/a` if
the FreeSurfer directory contains no session; it is not inferred from BIDS
directories. If neither source contains sessions, the generated column is
omitted. A participant metadata column named `session` is preserved when no
generated session column is needed, and otherwise causes a conflict error.
Missing values are `n/a`. Names beginning `fs__` identify the source filename,
record type, structure and field; single internal underscores remain readable
while ambiguous separators and special characters are percent-encoded. For
example, `fs__aseg.stats__roi__CC_Mid_Posterior__normMax`. These names differ
from older Volumix outputs that encoded every underscore. The JSON
sidecar describes individual columns and carries available source units and
participant data-dictionary entries. The provenance file records input paths,
source files, unsupported formats and available FreeSurfer build stamps.
Use the source processing logs to verify versions when build stamps are absent.

Volumix supports scalar `# Measure` records and tables with `# ColHeaders`
containing `StructName`, as used by typical `aseg.stats`, `wmparc.stats`, and
hemisphere aparc statistics. It copies numeric values as written, including
counts, rather than recalculating them. `Index` and `SegId` are identifiers,
not measurement columns. Files with other table formats are explicitly warned
about and listed in provenance; supported `# Measure` records in such files
are still included. A file with malformed values or conflicting definitions
causes an error. FreeSurfer NaN values (including signed NaNs) are written as
`n/a`, with warnings and the original values and columns recorded in
`NaNMeasurements` in the provenance file. These are missing measurements,
not zeros. Infinity remains an error. Images, vertex/voxel-level maps, and nonstandard statistic
formats are not aggregated; this is not a guarantee of collecting every
possible FreeSurfer output. Inspect the warnings and provenance before analysis.

The derivative dataset description and sidecar follow BIDS metadata
conventions. A cross-subject wide group summary is not a currently standardized
BIDS derivative type; its `group/` filename is a documented application
extension, not a claim of full BIDS-validator compliance. Validate the input
BIDS dataset independently. The summary inherits all limitations of the source
processing; successful aggregation does not establish anatomical or clinical
validity.

## Development

Run `python -m unittest discover -s tests -v`. Tests use synthetic data only.
