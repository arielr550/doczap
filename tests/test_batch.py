from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from doczap.batch import Job, Result, format_summary, plan_jobs, run_jobs
from doczap.process import ConversionCancelled


def fake_convert(source, output, *, overwrite=False, replace_only=None, cancel=None):
    Path(output).write_bytes(b"%PDF")
    return Path(output)


class BatchTests(unittest.TestCase):
    def test_plan_jobs(self) -> None:
        sources = [Path("/a/one.docx"), Path("/b/two.docx")]
        self.assertEqual([job.output for job in plan_jobs(sources)], [Path("/a/one.pdf"), Path("/b/two.pdf")])
        self.assertEqual(
            [job.output for job in plan_jobs(sources, Path("/out"))],
            [Path("/out/one.pdf"), Path("/out/two.pdf")],
        )

    def test_failures_are_collected_and_the_rest_still_convert(self) -> None:
        def convert(source, output, *, overwrite=False, replace_only=None, cancel=None):
            if Path(source).name == "bad.docx":
                raise RuntimeError("LibreOffice could not read it")
            return fake_convert(source, output)

        with tempfile.TemporaryDirectory() as temp_dir:
            jobs = plan_jobs([Path(temp_dir) / "bad.docx", Path(temp_dir) / "good.docx"])
            with patch("doczap.batch.convert_document", side_effect=convert):
                result = run_jobs(jobs)

        self.assertEqual([job.source.name for job in result.converted], ["good.docx"])
        self.assertEqual(result.errors, ["bad.docx: LibreOffice could not read it"])

    def test_duplicate_outputs_in_one_folder_do_not_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            out = Path(temp_dir)
            cases = [
                ("exact", None, [Path("/a/report.docx"), Path("/b/report.docx")]),
                ("darwin-case", "darwin", [Path("/a/Report.docx"), Path("/b/report.docx")]),
                ("win32-case", "win32", [Path("/a/Report.docx"), Path("/b/report.docx")]),
            ]
            for label, platform_name, sources in cases:
                with self.subTest(case=label):
                    jobs = plan_jobs(sources, out)
                    with patch("doczap.batch.convert_document", side_effect=fake_convert) as convert:
                        if platform_name is None:
                            result = run_jobs(jobs)
                        else:
                            with patch("doczap.batch.sys.platform", platform_name):
                                result = run_jobs(jobs)
                    self.assertEqual(convert.call_count, 1)
                    self.assertEqual(len(result.converted), 1)
                    self.assertIn("already saved as report.pdf", result.errors[0])

    def test_replace_choice_is_passed_on(self) -> None:
        identity = (1, 2, 3, 4)
        job = Job(Path("/a/report.docx"), Path("/a/report.pdf"), replace_only=identity)
        with patch("doczap.batch.convert_document") as convert:
            run_jobs([job])
        convert.assert_called_once_with(
            job.source, job.output, overwrite=True, replace_only=identity, cancel=None
        )

    def test_cancellation_stops_remaining_jobs_and_keeps_completed_ones(self) -> None:
        # Pre-set cancel skips everything.
        cancel = threading.Event()
        cancel.set()
        with patch("doczap.batch.convert_document") as convert:
            result = run_jobs(plan_jobs([Path("a.docx")]), cancel=cancel)
        convert.assert_not_called()
        self.assertTrue(result.cancelled)
        self.assertEqual(result.errors, [])

        # Cancel mid-job aborts without error.
        cancel.clear()
        with patch("doczap.batch.convert_document", side_effect=ConversionCancelled()) as convert:
            result = run_jobs(plan_jobs([Path("a.docx"), Path("b.docx")]), cancel=cancel)
        self.assertEqual(convert.call_count, 1)
        self.assertTrue(result.cancelled)
        self.assertEqual((result.converted, result.errors), ([], []))

        # Cancel after first job preserves its success and skips the rest.
        def cancel_after_first(source, output, **kwargs):
            cancel.set()

        with patch("doczap.batch.convert_document", side_effect=cancel_after_first) as convert:
            result = run_jobs(plan_jobs([Path("a.docx"), Path("b.docx")]), cancel=cancel)
        self.assertEqual(convert.call_count, 1)
        self.assertEqual([job.source.name for job in result.converted], ["a.docx"])
        self.assertEqual(format_summary(result), "Created a.pdf. Conversion cancelled.")

    def test_format_summary(self) -> None:
        self.assertEqual(format_summary(Result()), "Nothing was converted.")
        single = Result(converted=[Job(Path("report.docx"), Path("report.pdf"))])
        self.assertEqual(format_summary(single), "Created report.pdf.")
        mixed = Result(
            converted=[Job(Path("a.docx"), Path("a.pdf")), Job(Path("b.docx"), Path("b.pdf"))],
            errors=["c.docx: broken"],
        )
        self.assertEqual(
            format_summary(mixed, skipped=1),
            "Created 2 PDFs. Skipped 1 existing PDF. 1 document could not be converted.",
        )


if __name__ == "__main__":
    unittest.main()
