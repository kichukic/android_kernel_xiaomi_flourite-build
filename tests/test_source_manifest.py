#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Keep the public repo manifest aligned with the validated kernel inputs."""
import json
from pathlib import Path
import unittest
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]


class SourceManifestTest(unittest.TestCase):
    def setUp(self):
        self.lock = json.loads((ROOT / 'sources.json').read_text())
        self.manifest = ET.parse(ROOT / 'manifest.xml').getroot()
        self.projects = self.manifest.findall('project')

    def test_unique_checkout_paths(self):
        paths = [project.attrib['path'] for project in self.projects]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertEqual(len(paths), 4)

    def test_pinned_revisions_and_repositories(self):
        projects = {project.attrib['path']: project.attrib for project in self.projects}
        remotes = {remote.attrib['name']: remote.attrib['fetch'].rstrip('/')
                   for remote in self.manifest.findall('remote')}
        for name in ('kernel', 'modules', 'devicetrees'):
            with self.subTest(source=name):
                source = self.lock[name]
                path = 'kernel/xiaomi/' + Path(source['path']).name
                project = projects[path]
                self.assertRegex(source['revision'], r'^[0-9a-f]{40}$')
                self.assertEqual(project['revision'], source['revision'])
                self.assertEqual(project['upstream'], source['branch'])
                repository = source['repository'].removesuffix('.git')
                self.assertEqual(urlsplit(repository).scheme, 'https')
                self.assertEqual(remotes[project['remote']] + '/' + project['name'],
                                 repository)

    def test_recipe_uses_public_branch(self):
        recipe = next(project.attrib for project in self.projects
                      if project.attrib['path'] == 'kernel/xiaomi/flourite-build')
        self.assertEqual(recipe['name'], 'android_kernel_xiaomi_flourite-build')
        self.assertEqual(recipe['revision'], 'lineage-24.0')


if __name__ == '__main__':
    unittest.main()
