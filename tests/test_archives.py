import io
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
import zipfile

from bintest.archives import cache_archive, unpack
from bintest.config import ConfigError, sha256_file


class Archives(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def tar(self, mode, entries):
        path = self.root / ("package.tar." + mode)
        with tarfile.open(path, f"w:{mode}") as f:
            for name, value in entries:
                member = tarfile.TarInfo(name)
                if isinstance(value, str):
                    member.type = tarfile.SYMTYPE
                    member.linkname = value
                    f.addfile(member)
                else:
                    member.size = len(value)
                    member.mode = 0o755
                    f.addfile(member, io.BytesIO(value))
        return path

    def test_tar_variants_and_relative_library_links(self):
        for mode in ("gz", "xz"):
            path = self.tar(mode, [("./team/start.sh", b"#!/bin/sh\n"),
                                   ("team/lib/a.so.1.0", b"library"),
                                   ("team/lib/a.so.1", "a.so.1.0"),
                                   ("team/lib/a.so", "a.so.1")])
            dest = self.root / mode
            unpack(path, dest)
            self.assertTrue(os.access(dest / "team/start.sh", os.X_OK))
            self.assertEqual((dest / "team/lib/a.so").read_bytes(), b"library")

    def test_zip_nested_and_tar_rejection(self):
        path = self.root / "sample.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("robot/start.sh", "#!/bin/sh\n")
        unpack(path, self.root / "unzip")
        self.assertTrue((self.root / "unzip/robot/start.sh").is_file())
        for entries in [[("../bad", b"x")], [("/tmp/absolute-file", b"x")],
                        [("one", "../../outside")],
                        [("one", "two"), ("two", "one")],
                        [("a", "file"), ("a/file", b"x"), ("file", b"x")]]:
            with self.subTest(entries=entries), self.assertRaises((ConfigError, OSError)):
                unpack(self.tar("gz", entries), self.root / "reject")
            self.assertFalse((self.root / "reject").exists())

    def test_checksum_is_required(self):
        src = self.root / "teams/packages/t.tar.gz"
        src.parent.mkdir(parents=True)
        self.tar("gz", [("start", b"x")]).rename(src)
        spec = {"archive": {"path": "teams/packages/t.tar.gz"}, "sha256": sha256_file(src)}
        self.assertEqual(cache_archive(self.root, spec, self.root/"cache"), src)
        with self.assertRaises(ConfigError):
            cache_archive(self.root, spec | {"sha256": "f"*64}, self.root/"cache")
