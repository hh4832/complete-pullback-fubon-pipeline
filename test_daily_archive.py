import contextlib
import fnmatch
import io
import json
import os
import sys
import unittest
import zipfile
from pathlib import PurePosixPath
from types import SimpleNamespace
from unittest.mock import patch

import archive_fubon_daily_reports as archive
import send_pipeline_email as email


def workbook_bytes(label):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as book:
        book.writestr("[Content_Types].xml", label)
        book.writestr("xl/workbook.xml", "fixture")
    return out.getvalue()


SELECTOR = "output_selector/pullback_macdonly_day35_exit15_daily_selector_20261231.xlsx"
INTEGRATED = "output_integrated_stock/integrated_stock_report_20261231_20270101_003000.xlsx"
ROOT = "gdrive:Quant_Research/complete-pullback-fubon-pipeline"
DEST = ROOT + "/reports/2026-12"
SELECTOR_NAME = SELECTOR.rsplit("/", 1)[-1]
INTEGRATED_NAME = "integrated_stock_report_20261231.xlsx"
REAL_ZIP = zipfile.ZipFile


class FakePath:
    def __init__(self, name, files):
        self.namepath = str(PurePosixPath(name))
        self.files = files

    def __truediv__(self, name):
        return FakePath(PurePosixPath(self.namepath) / name, self.files)

    def __str__(self):
        return self.namepath

    def __lt__(self, other):
        return self.namepath < other.namepath

    @property
    def name(self):
        return PurePosixPath(self.namepath).name

    def is_file(self):
        return self.namepath in self.files

    def glob(self, pattern):
        return [FakePath(name, self.files) for name in self.files
                if str(PurePosixPath(name).parent) == self.namepath
                and fnmatch.fnmatch(PurePosixPath(name).name, pattern)]

    def read_bytes(self):
        return self.files[self.namepath]


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.files = {SELECTOR: workbook_bytes("selector"), INTEGRATED: workbook_bytes("integrated")}
        self.remote = {}
        self.calls = []
        self.corrupt = False
        self.extra = []

    def fake_zip(self, path):
        return REAL_ZIP(io.BytesIO(path.read_bytes()))

    def command(self, cmd, *args, **kwargs):
        assert cmd[:3] == ["rclone", "--config", "/tmp/rclone.conf"]
        a = cmd[3:]
        self.calls.append(a)
        action = a[0]
        if action == "mkdir":
            assert a[1] == DEST
            out = b""
        elif action == "lsjson":
            out = json.dumps([{"Name": name} for name in self.remote]
                             + [{"Name": name} for name in self.extra]).encode()
        elif action == "cat":
            out = self.remote[a[1].rsplit("/", 1)[-1]]
        elif action == "copyto":
            assert a[-2:] == ["--immutable", "--checksum"]
            name = a[2].rsplit("/", 1)[-1]
            assert name not in self.remote
            self.remote[name] = b"bad bytes" if self.corrupt else self.files[a[1]]
            out = b""
        else:
            raise AssertionError(a)
        return SimpleNamespace(stdout=out)

    def entry(self, args=None):
        env = {"AS_OF_DATE": "2026-12-31", "QUANT_RESEARCH_REMOTE_ROOT": ROOT,
               "RUN_REMOTE": DEST, "RUNNER_TEMP": "/tmp"}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(sys, "argv", ["archive_fubon_daily_reports.py", *(args or [])]), \
                patch.object(archive, "Path", lambda p: FakePath(p, self.files)), \
                patch.object(zipfile, "ZipFile", self.fake_zip), \
                patch("subprocess.run", self.command), contextlib.redirect_stdout(io.StringIO()) as stdout:
            archive.main()
            return stdout.getvalue()

    def test_month_rollover_cli(self):
        self.assertEqual(self.entry(["--print-path"]).strip(), DEST)
        self.assertEqual(archive.month_destination(ROOT, "2027-01-01"), ROOT + "/reports/2027-01")
        self.assertEqual(self.calls, [])

    def test_two_workbooks_and_identical_duplicate_date(self):
        self.entry()
        self.assertEqual(set(self.remote), {SELECTOR_NAME, INTEGRATED_NAME})
        self.assertEqual(self.remote[INTEGRATED_NAME], self.files[INTEGRATED])
        self.calls.clear()
        self.entry()
        self.assertFalse(any(a[0] == "copyto" for a in self.calls))

    def test_missing_second(self):
        del self.files[INTEGRATED]
        with self.assertRaises(RuntimeError):
            self.entry()
        self.assertEqual(self.calls, [])

    def test_distinct_duplicate_preflights_before_upload(self):
        self.remote[INTEGRATED_NAME] = b"historical different"
        with self.assertRaises(RuntimeError):
            self.entry()
        self.assertFalse(any(a[0] == "copyto" for a in self.calls))
        self.assertEqual(self.remote[INTEGRATED_NAME], b"historical different")

    def test_duplicate_remote_names(self):
        self.remote[INTEGRATED_NAME] = self.files[INTEGRATED]
        self.extra.append(INTEGRATED_NAME)
        with self.assertRaises(RuntimeError):
            self.entry()
        self.assertFalse(any(a[0] == "copyto" for a in self.calls))

    def test_corruption_detected(self):
        self.corrupt = True
        with self.assertRaises(RuntimeError):
            self.entry()

    def test_invalid_xlsx(self):
        self.files[INTEGRATED] = b"invalid"
        with self.assertRaises(zipfile.BadZipFile):
            self.entry()
        self.assertEqual(self.calls, [])

    def test_ambiguous_integrated(self):
        self.files[INTEGRATED.replace("003000", "003001")] = self.files[INTEGRATED]
        with self.assertRaises(RuntimeError):
            self.entry()
        self.assertEqual(self.calls, [])


class FakeZip:
    name = "fixture.zip"

    def stat(self):
        return SimpleNamespace(st_size=10)

    def read_bytes(self):
        return b"fixture"


class FakeSMTP:
    sent = None

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def login(self, *args):
        pass

    def send_message(self, message):
        FakeSMTP.sent = message


class EmailTests(unittest.TestCase):
    def test_archive_status_and_path(self):
        monthly = "Quant_Research/complete-pullback-fubon-pipeline/reports/2026-12"
        for archived, complete, pipeline, status, location in [
                ("success", "success", "0", "SUCCESS", monthly),
                ("failure", "skipped", "0", "FAILED", "Archive not verified"),
                ("success", "failure", "0", "FAILED", monthly),
                ("skipped", "skipped", "", "FAILED", "Archive not verified")]:
            with self.subTest(archived=archived, complete=complete, pipeline=pipeline):
                env = {"SMTP_USERNAME": "sender@example.com", "SMTP_APP_PASSWORD": "dummy",
                       "EMAIL_TO": "recipient@example.com", "RUN_DATE": "20261231",
                       "DAILY_ARCHIVE_STATUS": archived, "COMPLETION_STATUS": complete,
                       "PIPELINE_EXIT_CODE": pipeline, "RUN_REMOTE": DEST}
                with patch.dict(os.environ, env, clear=True), \
                        patch.object(email, "build_output_zip", lambda _: (FakeZip(), ["a", "b"])), \
                        patch("smtplib.SMTP_SSL", FakeSMTP), contextlib.redirect_stdout(io.StringIO()):
                    email.main()
                self.assertTrue(FakeSMTP.sent["Subject"].endswith(status))
                self.assertIn(location, FakeSMTP.sent.get_body(preferencelist=("plain",)).get_content())


if __name__ == "__main__":
    unittest.main()
