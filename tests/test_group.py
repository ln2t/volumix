import csv
import json
import tempfile
import unittest
from pathlib import Path

import volumix_group


ASEG = """\
# Measure BrainSeg, BrainSegVol, Brain Segmentation Volume, 1200.5, mm^3
# TableCol 3 Units mm^3
# TableCol 4 Units NA
# ColHeaders Index SegId Volume_mm3 StructName normMean
1 10 123.4 Left-Thalamus 85.3
2 49 125.0 Right-Thalamus 86.1
"""
APARC = """\
# TableCol 2 Units unitless
# TableCol 3 Units mm^2
# TableCol 4 Units mm
# ColHeaders StructName NumVert SurfArea ThickAvg
bankssts 125 67.2 2.4
"""


class GroupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.bids = self.root / "bids"
        self.fs = self.root / "freesurfer"
        self.output = self.root / "output"
        self.bids.mkdir()
        self.fs.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def subject(self, name, aseg=ASEG):
        stats = self.fs / name / "stats"
        stats.mkdir(parents=True)
        (stats / "aseg.stats").write_text(aseg)
        (stats / "lh.aparc.stats").write_text(APARC)
        return stats

    def run_group(self, **kwargs):
        volumix_group.run(self.bids, self.output, self.fs, kwargs.get("participants"),
                          kwargs.get("labels"), kwargs.get("overwrite", False))

    def table(self):
        with (self.output / "group/desc-volumix_summary.tsv").open(newline="") as stream:
            return list(csv.DictReader(stream, delimiter="\t"))

    def test_group_join_sessions_and_dictionary(self):
        self.subject("sub-001_ses-01")
        self.subject("sub-001/ses-02")
        self.subject("sub-002")
        (self.bids / "participants.tsv").write_text("participant_id\tage\nsub-001\t42\nsub-003\t50\n")
        (self.bids / "participants.json").write_text(json.dumps({"age": {"Units": "years"}}))
        self.run_group()
        rows = self.table()
        self.assertEqual([(r["participant_id"], r["session"]) for r in rows],
                         [("sub-001", "ses-02"), ("sub-001", "ses-01"), ("sub-002", "n/a")])
        self.assertEqual([r["age"] for r in rows], ["42", "42", "n/a"])
        self.assertEqual(rows[0]["fs__aseg.stats__measure__BrainSegVol"], "1200.5")
        self.assertEqual(rows[0]["fs__aseg.stats__roi__Left-Thalamus__Volume_mm3"], "123.4")
        self.assertEqual(rows[0]["fs__lh.aparc.stats__roi__bankssts__ThickAvg"], "2.4")
        sidecar = json.loads((self.output / "group/desc-volumix_summary.json").read_text())
        self.assertEqual(sidecar["age"]["Units"], "years")
        self.assertEqual(sidecar["fs__lh.aparc.stats__roi__bankssts__ThickAvg"]["Units"], "mm")
        self.assertNotIn("fs__aseg.stats__roi__Left-Thalamus__SegId", rows[0])

    def test_unsupported_recorded_and_missing_measure_is_na(self):
        stats = self.subject("sub-01")
        (stats / "unknown.stats").write_text("region 123\n")
        stats2 = self.subject("sub-02")
        (stats2 / "lh.aparc.stats").unlink()
        with self.assertLogs("volumix", level="WARNING") as logs:
            self.run_group()
        self.assertIn("Unsupported", logs.output[0])
        rows = self.table()
        self.assertEqual(rows[1]["fs__lh.aparc.stats__roi__bankssts__ThickAvg"], "n/a")
        provenance = json.loads((self.output / "group/desc-volumix_provenance.json").read_text())
        self.assertEqual(provenance["UnsupportedFilesRelativeToFreeSurferDirectory"], ["sub-01/stats/unknown.stats"])

    def test_duplicates_and_invalid_values_fail(self):
        self.subject("sub-01_ses-01")
        self.subject("sub-01/ses-01")
        with self.assertRaisesRegex(ValueError, "Multiple FreeSurfer"):
            self.run_group()

    def test_non_numeric_fails_without_outputs(self):
        self.subject("sub-01", ASEG.replace("123.4", "not-a-number"))
        with self.assertRaisesRegex(ValueError, "non-numeric"):
            self.run_group()
        self.assertFalse(self.output.exists())

    def test_nan_values_are_missing_and_auditable(self):
        stats = self.subject("sub-01", ASEG.replace("1200.5", "NaN").replace("123.4", "-nan"))
        (stats / "lh.w-g.pct.stats").write_text(
            "# ColHeaders StructName SNR\ncortex -nan\n")
        with self.assertLogs("volumix", level="WARNING") as logs:
            self.run_group()
        self.assertTrue(any("converted 2 NaN measurements" in line for line in logs.output))
        self.assertTrue(any("lh.w-g.pct.stats" in line for line in logs.output))
        row = self.table()[0]
        self.assertEqual(row["fs__aseg.stats__measure__BrainSegVol"], "n/a")
        self.assertEqual(row["fs__aseg.stats__roi__Left-Thalamus__Volume_mm3"], "n/a")
        self.assertEqual(row["fs__lh.w-g.pct.stats__roi__cortex__SNR"], "n/a")
        self.assertEqual(row["fs__aseg.stats__roi__Right-Thalamus__Volume_mm3"], "125.0")
        provenance = json.loads((self.output / "group/desc-volumix_provenance.json").read_text())
        self.assertEqual(provenance["NaNMeasurements"], [
            {"SourceFile": "sub-01/stats/aseg.stats",
             "Column": "fs__aseg.stats__measure__BrainSegVol", "OriginalValue": "NaN"},
            {"SourceFile": "sub-01/stats/aseg.stats",
             "Column": "fs__aseg.stats__roi__Left-Thalamus__Volume_mm3", "OriginalValue": "-nan"},
            {"SourceFile": "sub-01/stats/lh.w-g.pct.stats",
             "Column": "fs__lh.w-g.pct.stats__roi__cortex__SNR", "OriginalValue": "-nan"},
        ])

    def test_infinity_is_rejected(self):
        self.subject("sub-01", ASEG.replace("123.4", "-inf"))
        with self.assertRaisesRegex(ValueError, "non-finite"):
            self.run_group()
        self.assertFalse(self.output.exists())

    def test_duplicate_participants_rejected(self):
        self.subject("sub-01")
        (self.bids / "participants.tsv").write_text("participant_id\tage\nsub-01\t1\nsub-01\t2\n")
        with self.assertRaisesRegex(ValueError, "duplicate participant_id"):
            self.run_group()

    def test_selection_and_overwrite_guard(self):
        self.subject("sub-01")
        self.subject("sub-02")
        self.run_group(labels=["02"])
        self.assertEqual([r["participant_id"] for r in self.table()], ["sub-02"])
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.run_group()
        self.run_group(overwrite=True)
        self.assertEqual(len(self.table()), 2)

    def test_explicit_participants_and_missing_label(self):
        self.subject("sub-01")
        custom = self.root / "custom.tsv"
        custom.write_text("participant_id\tgroup\nsub-01\tcase\n")
        self.run_group(participants=custom)
        self.assertEqual(self.table()[0]["group"], "case")
        with self.assertRaisesRegex(ValueError, "selected participants"):
            self.run_group(labels=["99"])

    def test_invalid_paths_and_unrelated_derivative(self):
        self.subject("sub-01")
        with self.assertRaisesRegex(ValueError, "under derivatives"):
            volumix_group.run(self.bids, self.bids / "result", self.fs, None, None, False)
        with self.assertRaisesRegex(ValueError, "FreeSurfer input"):
            volumix_group.run(self.bids, self.fs / "result", self.fs, None, None, False)
        self.output.mkdir()
        (self.output / "dataset_description.json").write_text('{"GeneratedBy": [{"Name": "Other"}]}')
        with self.assertRaisesRegex(ValueError, "another derivative"):
            self.run_group(overwrite=True)

    def test_existing_unowned_output_is_not_overwritten(self):
        self.subject("sub-01")
        group = self.output / "group"
        group.mkdir(parents=True)
        path = group / "desc-volumix_summary.tsv"
        path.write_text("existing data\n")
        with self.assertRaisesRegex(ValueError, "without a Volumix dataset"):
            self.run_group(overwrite=True)
        self.assertEqual(path.read_text(), "existing data\n")

    def test_column_components_are_unambiguous(self):
        self.assertEqual(volumix_group._encoded("CC_Mid_Posterior"), "CC_Mid_Posterior")
        self.assertEqual(volumix_group._encoded("a__b"), "a%5F%5Fb")
        self.assertEqual(volumix_group._encoded("_a_"), "%5Fa%5F")
        self.assertNotEqual(volumix_group._encoded("a__b"), volumix_group._encoded("a%5F%5Fb"))

    def test_readable_names_are_consistent_in_table_sidecar_and_provenance(self):
        stats = self.subject("sub-01")
        (stats / "aseg.stats").write_text(
            "# ColHeaders StructName normMax\nCC_Mid_Posterior -nan\n")
        with self.assertLogs("volumix", level="WARNING"):
            self.run_group()
        name = "fs__aseg.stats__roi__CC_Mid_Posterior__normMax"
        self.assertEqual(self.table()[0][name], "n/a")
        sidecar = json.loads((self.output / "group/desc-volumix_summary.json").read_text())
        self.assertEqual(sidecar[name]["FreeSurferStructure"], "CC_Mid_Posterior")
        provenance = json.loads((self.output / "group/desc-volumix_provenance.json").read_text())
        self.assertEqual(provenance["NaNMeasurements"][0]["Column"], name)

    def test_no_session_column_without_sessions(self):
        self.subject("sub-01")
        self.run_group()
        self.assertNotIn("session", self.table()[0])
        sidecar = json.loads((self.output / "group/desc-volumix_summary.json").read_text())
        self.assertNotIn("session", sidecar)

    def test_bids_sessions_keep_column_when_freesurfer_session_is_unknown(self):
        self.subject("sub-01")
        (self.bids / "sub-01" / "ses-01").mkdir(parents=True)
        self.run_group()
        self.assertEqual(self.table()[0]["session"], "n/a")

    def test_unselected_freesurfer_session_keeps_column(self):
        self.subject("sub-01")
        self.subject("sub-02_ses-01")
        self.run_group(labels=["01"])
        self.assertEqual(self.table()[0]["session"], "n/a")

    def test_participant_session_column_is_preserved_if_no_sessions(self):
        self.subject("sub-01")
        (self.bids / "participants.tsv").write_text("participant_id\tsession\nsub-01\tbaseline\n")
        self.run_group()
        self.assertEqual(self.table()[0]["session"], "baseline")

    def test_participant_session_column_conflicts_when_sessions_detected(self):
        self.subject("sub-01_ses-01")
        (self.bids / "participants.tsv").write_text("participant_id\tsession\nsub-01\tbaseline\n")
        with self.assertRaisesRegex(ValueError, "conflicts with the output session"):
            self.run_group()

    def test_cli_reports_errors(self):
        self.assertEqual(volumix_group.main([str(self.bids), str(self.output), "group",
                                             "--freesurfer-dir", str(self.fs)]), 1)


if __name__ == "__main__":
    unittest.main()
