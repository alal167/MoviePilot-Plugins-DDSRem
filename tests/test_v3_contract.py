"""Validate the dedicated MoviePilot V3 plugin release contract."""

from __future__ import annotations

import ast
import json
import re
import tomllib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
V3_ROOT = ROOT / "plugins.v3"
HOST_ROOT = ROOT.parent / "MoviePilot"
LEGACY_IMPORT_PREFIXES = ("app.core", "app.helper", "app.utils")
LEGACY_ID_KEYWORDS = {
    "anilist_id",
    "anilistid",
    "bangumi_id",
    "bangumiid",
    "douban_id",
    "doubanid",
    "imdb_id",
    "imdbid",
    "tmdb_id",
    "tmdbid",
    "tvdb_id",
    "tvdbid",
}
GENERIC_MEDIA_CALLS = {
    "add",
    "get_by_media_identity",
    "get_by_type_tmdbid",
    "recognize_media",
    "search_by_id",
}


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _semantic_version(value: object) -> tuple[int, ...]:
    match = re.fullmatch(r"v?(\d+(?:\.\d+)*)", str(value))
    assert match, f"Invalid semantic version: {value}"
    return tuple(int(part) for part in match.group(1).split("."))


def _normalized_version(value: object, width: int = 4) -> tuple[int, ...]:
    parsed = _semantic_version(value)
    return parsed + (0,) * (width - len(parsed))


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    if isinstance(node.func, ast.Name):
        return node.func.id
    return ""


def test_v3_index_and_versions() -> None:
    package_v2 = _load_json(ROOT / "package.v2.json")
    package_v3 = _load_json(ROOT / "package.v3.json")
    assert set(package_v3) == set(package_v2)

    for plugin_id, metadata in package_v3.items():
        assert (V3_ROOT / plugin_id.lower() / "__init__.py").is_file()
        assert metadata["system_version"] == ">=3.0.0"
        assert package_v2[plugin_id]["v3"] is False
        assert _semantic_version(metadata["version"])[0] == (
            _semantic_version(package_v2[plugin_id]["version"])[0] + 1
        )
        history_versions = list(metadata["history"])
        assert _normalized_version(history_versions[0]) == _normalized_version(
            metadata["version"]
        )
        assert [_normalized_version(item) for item in history_versions] == sorted(
            (_normalized_version(item) for item in history_versions), reverse=True
        )


def test_v3_sources_use_sdk_and_unified_media_identity() -> None:
    violations = []
    for source_file in sorted(V3_ROOT.rglob("*.py")):
        source = source_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(source_file))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                modules = []
                if isinstance(node, ast.ImportFrom) and node.module:
                    modules.append(node.module)
                elif isinstance(node, ast.Import):
                    modules.extend(alias.name for alias in node.names)
                for module in modules:
                    if module.startswith(LEGACY_IMPORT_PREFIXES):
                        violations.append(f"{source_file}:{node.lineno}: {module}")
            if not isinstance(node, ast.Call) or _call_name(node) not in GENERIC_MEDIA_CALLS:
                if isinstance(node, ast.Call) and any(
                    isinstance(part, ast.Name) and part.id == "MediaInfo"
                    for part in ast.walk(node.func)
                ) and any(keyword.arg == "source" for keyword in node.keywords):
                    violations.append(f"{source_file}:{node.lineno}: MediaInfo(source=...)")
                continue
            legacy_args = sorted(
                keyword.arg
                for keyword in node.keywords
                if keyword.arg in LEGACY_ID_KEYWORDS
            )
            if legacy_args:
                violations.append(f"{source_file}:{node.lineno}: {legacy_args}")
    assert not violations, "\n".join(violations)


def test_discover_plugins_declare_v3_media_sources() -> None:
    discover_plugins = {
        "bangumidailydiscover",
        "bilibilidiscover",
        "cctvdiscover",
        "mangguodiscover",
        "migudiscover",
        "tencentvideodiscover",
    }
    for plugin_id in discover_plugins:
        source = (V3_ROOT / plugin_id / "__init__.py").read_text(encoding="utf-8")
        assert "media_source=" in source
        assert '"response_model": List[schemas.MediaInfo]' in source


def test_v3_dependencies_use_modern_manifests() -> None:
    assert not list(V3_ROOT.glob("*/requirements.txt"))
    manifests = sorted(V3_ROOT.glob("*/pyproject.toml"))
    assert manifests
    for manifest in manifests:
        project = tomllib.loads(manifest.read_text(encoding="utf-8"))["project"]
        assert project["name"] == f"moviepilot-plugin-{manifest.parent.name}"
        assert project["dynamic"] == ["version"]
        assert project["requires-python"] == ">=3.12"
        assert isinstance(project["dependencies"], list)


def test_sdk_imports_are_publicly_exported_by_moviepilot() -> None:
    sdk_exports = {}
    for sdk_file in (HOST_ROOT / "app/sdk").glob("*.py"):
        tree = ast.parse(sdk_file.read_text(encoding="utf-8"), filename=str(sdk_file))
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            if not any(isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets):
                continue
            sdk_exports[f"app.sdk.{sdk_file.stem}"] = set(ast.literal_eval(node.value))

    violations = []
    for source_file in V3_ROOT.rglob("*.py"):
        tree = ast.parse(source_file.read_text(encoding="utf-8"), filename=str(source_file))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            if node.module not in sdk_exports:
                continue
            for alias in node.names:
                if alias.name != "*" and alias.name not in sdk_exports[node.module]:
                    violations.append(
                        f"{source_file}:{node.lineno}: {node.module}.{alias.name}"
                    )
    assert not violations, "\n".join(violations)
