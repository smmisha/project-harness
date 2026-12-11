"""Public, standard-library checks that the installable Skill is internally consistent."""

from __future__ import annotations

import hashlib
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
PACKAGE_DIRECTORIES = ("agents", "assets", "references", "schemas", "scripts")
PACKAGE_ROOT_FILES = ("LICENSE", "SKILL.md", "VERSION")
ALLOWED_FRONTMATTER = {"name", "description", "license", "allowed-tools", "metadata"}
SKILL_BODY_WORD_LIMIT = 2500
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


def manifest_entries() -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in (ROOT / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines():
        digest, relative = line.split("  ", 1)
        entries[relative] = digest
    return entries


def packaged_files() -> set[str]:
    files = {name for name in PACKAGE_ROOT_FILES if (ROOT / name).is_file()}
    for directory in PACKAGE_DIRECTORIES:
        for path in (ROOT / directory).rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                files.add(path.relative_to(ROOT).as_posix())
    return files


def frontmatter(text: str) -> dict[str, str]:
    match = re.match(r"^---\n(.*?)\n---(?:\n|$)", text, re.DOTALL)
    if not match:
        raise AssertionError("SKILL.md has no YAML frontmatter")
    values: dict[str, str] = {}
    for line in match.group(1).splitlines():
        if not line.strip() or line.startswith((" ", "\t", "-", "#")):
            continue
        key, value = line.split(":", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


class PackageConsistencyTests(unittest.TestCase):
    def test_version_is_a_release_number(self) -> None:
        self.assertRegex(VERSION, r"^\d+\.\d+\.\d+$")

    def test_manifest_lists_exactly_the_packaged_files_with_current_hashes(self) -> None:
        entries = manifest_entries()
        self.assertEqual(list(entries), sorted(entries))
        self.assertEqual(set(entries), packaged_files())
        for relative, digest in entries.items():
            with self.subTest(path=relative):
                self.assertEqual(hashlib.sha256((ROOT / relative).read_bytes()).hexdigest(), digest)

    def test_readme_names_the_current_version_and_archive(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"installable `{VERSION}` Skill", readme)
        self.assertIn(f"release/project-harness-{VERSION}.zip", readme)
        self.assertIn(f"--skill-version {VERSION}", readme)
        self.assertTrue((ROOT / "release" / f"project-harness-{VERSION}.zip").is_file())
        self.assertTrue((ROOT / "release" / f"validation-report-{VERSION}.json").is_file())
        self.assertTrue((ROOT / "release" / f"compatibility-matrix-{VERSION}.md").is_file())

    def test_skill_frontmatter_uses_only_allowed_keys(self) -> None:
        values = frontmatter((ROOT / "SKILL.md").read_text(encoding="utf-8"))
        self.assertEqual(set(values) - ALLOWED_FRONTMATTER, set())
        self.assertEqual(values.get("name"), "project-harness")
        self.assertTrue(values.get("description"))

    def test_skill_body_stays_within_word_limit(self) -> None:
        body = (ROOT / "SKILL.md").read_text(encoding="utf-8").split("---", 2)[2]
        self.assertLessEqual(len(body.split()), SKILL_BODY_WORD_LIMIT)

    def test_local_markdown_links_resolve(self) -> None:
        documents = [ROOT / "README.md", ROOT / "SKILL.md", *sorted((ROOT / "references").glob("*.md"))]
        documents += sorted((ROOT / "release").glob("*.md"))
        for document in documents:
            text = document.read_text(encoding="utf-8")
            for target in LINK_RE.findall(text):
                if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.IGNORECASE) or target.startswith("#"):
                    continue
                local = target.split("#", 1)[0]
                with self.subTest(document=document.name, link=target):
                    self.assertTrue((document.parent / local).exists(), f"broken link in {document.name}: {target}")


if __name__ == "__main__":
    unittest.main()
