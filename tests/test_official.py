from __future__ import annotations

import io
import tarfile
import tempfile
import unittest
from pathlib import Path

from bintest.archives import unpack
from bintest.config import ConfigError, sha256_file, validate_team
from bintest.pack_official import subset
from bintest.planning import build_plan


class OfficialPackages(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_selected_package_is_reproducible_and_keeps_launcher_bytes(self):
        src = self.root / "source.tar.gz"
        fragments = {
            "bins/demo/bin/start": b"#!/bin/sh\nprintf '%s\\n' \"$@\"\n",
            "bins/demo/bin/data/player.conf": b"options\n",
            "bins/demo/Dockerfile": b"excluded\n",
            "bins/other/bin/start": b"excluded\n",
        }
        with tarfile.open(src, "w:gz") as archive:
            for name, content in fragments.items():
                member = tarfile.TarInfo(name)
                member.size, member.mode = len(content), 0o777
                archive.addfile(member, io.BytesIO(content))
        source = {
            "teams": [{"id": "demo", "rank": 1, "label": "Demo"}],
            "upstream": "official source", "archive": "official archive",
            "license": "license", "sha256": sha256_file(src),
        }
        first, second = self.root / "first", self.root / "second"
        subset(src, first, source)
        subset(src, second, source)
        self.assertEqual(sha256_file(first/"demo.tar.gz"), sha256_file(second/"demo.tar.gz"))
        dest = self.root / "runtime"
        unpack(first/"demo.tar.gz", dest)
        self.assertEqual((dest/"demo/bin/start").read_bytes(), fragments["bins/demo/bin/start"])
        self.assertTrue((dest/"demo/BIN-TEST-SOURCE.txt").is_file())
        self.assertFalse((dest/"demo/Dockerfile").exists())
        self.assertFalse((dest/"other").exists())

    def test_integrity_is_checked_before_creating_output(self):
        src = self.root/"archive.tar.gz"
        src.write_bytes(b"fixture")
        with self.assertRaises(ConfigError):
            subset(src, self.root/"output", {"sha256": "0"*64, "teams": []})
        self.assertFalse((self.root/"output").exists())

    def test_display_labels_select_canonical_names_and_keep_fixed_team_names(self):
        td = {
            "name": "TitasDaRobotica", "label": "Titas da Robotica",
            "archive": {"tag": "v", "asset": "titas.tar.gz"},
            "sha256": "b"*64, "start": "titas/bin/start", "release_confirmed": True,
            "launcher": "robocup_player",
        }
        catalog = {"titas": validate_team("titas", td), "demo": {"name": "Demo"}}
        settings = {"match_timeout": 870, "startup_timeout": 75}
        inputs = {"main_team": "Titas da Robotica", "opponent_1": "Demo",
                  "opponent_2": "بدون حریف", "opponent_3": "بدون حریف"}
        p = build_plan(inputs, catalog, settings)
        self.assertEqual(len(p["matches"]), 5)
        self.assertEqual(p["matches"][0]["name_left"], "TitasDaRobotica")
        with self.assertRaisesRegex(ConfigError, "official launcher"):
            build_plan(inputs | {"name_a": "NewName"}, catalog, settings)
