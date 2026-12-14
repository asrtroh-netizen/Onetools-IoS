from __future__ import annotations

import pathlib
import subprocess
import sys

import yaml

from tools.audit_cross_module_seams import run_all_checks

ROOT = pathlib.Path(__file__).resolve().parents[1]
STAGE_SCRIPT = ROOT / "scripts/ci/stage-onetools-unified.py"
SOURCE_PROJECT_YML = ROOT / "Clash-Client/apple/ClashClient/project.yml"
CI_WORKFLOW = ROOT / ".github/workflows/macos-ci.yml"
VERIFY_SCRIPT = ROOT / "scripts/ci/verify-onetools-ipa.sh"
BUILD_SCRIPT = ROOT / "scripts/ci/build-clash-onetools.sh"


def _make_mock_clash_repo(tmp_path: pathlib.Path) -> pathlib.Path:
    repo = tmp_path / "Clash-Client"
    spec_dst = repo / "apple" / "ClashClient" / "project.yml"
    spec_dst.parent.mkdir(parents=True, exist_ok=True)
    spec_dst.write_text(SOURCE_PROJECT_YML.read_text(encoding="utf-8"), encoding="utf-8")
    return repo


def _make_mock_embedded_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    embedded = tmp_path / "onetools-embedded"
    for rel in (
        "host-frameworks/SwiptUI.framework",
        "host-frameworks/FeatherUI.framework",
        "runtime-frameworks/LibSwipt.framework",
        "resources/EXConstants.bundle",
    ):
        (embedded / rel).mkdir(parents=True, exist_ok=True)
    return embedded


def _run_stage(repo: pathlib.Path, embedded: pathlib.Path | None = None, extra_env: dict[str, str] | None = None) -> dict:
    cmd = [sys.executable, str(STAGE_SCRIPT), str(repo)]
    if embedded is not None:
        cmd.append(str(embedded))
    env = None
    if extra_env:
        import os

        env = dict(os.environ)
        env.update(extra_env)
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, env=env)
    assert proc.returncode == 0, f"stage-onetools-unified.py failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    spec_path = repo / "apple" / "ClashClient" / "project.yml"
    return yaml.safe_load(spec_path.read_text(encoding="utf-8"))


def _flatten_conditions(val: object) -> list[str]:
    if val is None:
        return []
    if isinstance(val, str):
        return val.split()
    if isinstance(val, list):
        tokens: list[str] = []
        for item in val:
            tokens.extend(str(item).split())
        return tokens
    return str(val).split()


def test_t09_full_unified_project_disables_cloudkit_and_sets_v1_1_1_metadata(tmp_path: pathlib.Path):
    """T09: Full All-in-One generated project.yml strips iCloud entitlements, injects ONETOOLS_DISABLE_CLOUDKIT,
    preserves macOS/tvOS entitlements, and stamps 1.1.1 with incremented build version across app & iOS extensions."""
    repo = _make_mock_clash_repo(tmp_path)
    embedded = _make_mock_embedded_dir(tmp_path)

    doc = _run_stage(repo, embedded)
    clash_ios = doc["targets"]["ClashiOS"]

    ent_props = clash_ios["entitlements"]["properties"]
    for key in (
        "com.apple.developer.icloud-services",
        "com.apple.developer.icloud-container-identifiers",
        "com.apple.developer.ubiquity-container-identifiers",
    ):
        assert key not in ent_props, f"ClashiOS still declares stripped iCloud entitlement {key}"

    info_props = clash_ios["info"]["properties"]
    assert "NSUbiquitousContainers" not in info_props

    ios_settings = clash_ios["settings"]
    base_conds = _flatten_conditions(ios_settings.get("base", {}).get("SWIFT_ACTIVE_COMPILATION_CONDITIONS"))
    debug_conds = _flatten_conditions(ios_settings.get("configs", {}).get("Debug", {}).get("SWIFT_ACTIVE_COMPILATION_CONDITIONS"))
    release_conds = _flatten_conditions(ios_settings.get("configs", {}).get("Release", {}).get("SWIFT_ACTIVE_COMPILATION_CONDITIONS"))

    assert "ONETOOLS_DISABLE_CLOUDKIT" in base_conds
    assert "ONETOOLS_DISABLE_CLOUDKIT" in debug_conds
    assert "DEBUG" in debug_conds
    assert "ONETOOLS_DISABLE_CLOUDKIT" in release_conds

    # Upstream macOS and tvOS targets must NOT be disabled by OneTools iOS staging (T08 build-level)
    for platform_target in ("ClashmacOS", "ClashtvOS"):
        target = doc["targets"][platform_target]
        plat_conds = _flatten_conditions(target.get("settings", {}).get("base", {}).get("SWIFT_ACTIVE_COMPILATION_CONDITIONS"))
        assert "ONETOOLS_DISABLE_CLOUDKIT" not in plat_conds
        plat_ent = target["entitlements"]["properties"]
        assert "CloudKit" in plat_ent.get("com.apple.developer.icloud-services", [])

    # Version metadata must be 1.1.1 and build > 1 across ClashiOS and all iOS extensions
    assert str(doc["settings"]["base"]["MARKETING_VERSION"]) == "1.1.1"
    build_ver = int(str(doc["settings"]["base"]["CURRENT_PROJECT_VERSION"]))
    assert build_ver > 1, f"CURRENT_PROJECT_VERSION must increment beyond 1 (got {build_ver})"

    for ext_name in ("ClashiOSExtension", "ClashControlsExtension", "ClashShareExtension"):
        ext_info = doc["targets"][ext_name]["info"]["properties"]
        assert ext_info["CFBundleShortVersionString"] == "$(MARKETING_VERSION)", (
            f"{ext_name} CFBundleShortVersionString must track $(MARKETING_VERSION)"
        )
        assert ext_info["CFBundleVersion"] == "$(CURRENT_PROJECT_VERSION)", (
            f"{ext_name} CFBundleVersion must track $(CURRENT_PROJECT_VERSION)"
        )


def test_t10_lite_build_inherits_disabled_cloudkit_and_verify_script_audits_both_ipas(tmp_path: pathlib.Path):
    """T10: Lite build (and standalone staging mode) carries ONETOOLS_DISABLE_CLOUDKIT, zero iCloud entitlements,
    and verify-onetools-ipa.sh checks version + zero CloudKit entitlements on both Full and Lite apps."""
    repo = _make_mock_clash_repo(tmp_path)
    doc = _run_stage(repo, embedded=None)

    clash_ios = doc["targets"]["ClashiOS"]
    release_conds = _flatten_conditions(clash_ios["settings"]["configs"]["Release"].get("SWIFT_ACTIVE_COMPILATION_CONDITIONS"))
    assert "ONETOOLS_DISABLE_CLOUDKIT" in release_conds
    assert "com.apple.developer.icloud-services" not in clash_ios["entitlements"]["properties"]
    assert str(doc["settings"]["base"]["MARKETING_VERSION"]) == "1.1.1"

    build_text = BUILD_SCRIPT.read_text(encoding="utf-8")
    assert "stage-onetools-unified.py" in build_text
    assert "OneTools-AllInOne-Lite-unsigned.ipa" in build_text

    verify_text = VERIFY_SCRIPT.read_text(encoding="utf-8")
    assert "icloud-services" in verify_text, "verify-onetools-ipa.sh must verify iCloud entitlements are stripped"
    assert "CFBundleShortVersionString" in verify_text, "verify-onetools-ipa.sh must verify IPA version metadata"
    assert "shasum -a 256" in verify_text, "verify-onetools-ipa.sh must record SHA256 for built IPAs"


def test_t12_ci_audit_fails_on_cloudkit_entitlement_mismatch_regression(tmp_path: pathlib.Path):
    """T12: CI seam audit must pass on fixed repo and explicitly fail if someone strips iCloud entitlements
    while reintroducing unconditional iOS CloudKit initialization or dropping ONETOOLS_DISABLE_CLOUDKIT."""
    assert run_all_checks(ROOT) == []

    # Create a minimal mutated copy simulating the exact v1.1.0 regression
    mutated = tmp_path / "repo"
    required_files = [
        "Clash-Client/apple/ClashClient/Sources/ClashClientApp.swift",
        "Clash-Client/apple/ClashClient/Sources/ConfigUI/ICloudAutoBackup.swift",
        "Clash-Client/apple/ClashClient/Sources/ConfigUI/BackupRestoreView.swift",
        "Clash-Client/apple/ClashClient/Shared/ClashAppIdentifiers.swift",
        "Clash-Client/apple/ClashClient/Sources/ConfigStore/BackgroundRefresh.swift",
        "scripts/ci/stage-onetools-unified.py",
        "patches/Feather.patch",
        "patches/Swipt.patch",
        ".github/workflows/macos-ci.yml",
        "DESIGN.md",
        "OneUI/Sources/OneUI/Motion/OneMicroInteractions.swift",
    ]
    for rel in required_files:
        dst = mutated / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text((ROOT / rel).read_text(encoding="utf-8"), encoding="utf-8")

    # Regression A: stage-onetools-unified.py strips iCloud entitlements without ONETOOLS_DISABLE_CLOUDKIT
    stage_p = mutated / "scripts/ci/stage-onetools-unified.py"
    stage_p.write_text(stage_p.read_text(encoding="utf-8").replace("ONETOOLS_DISABLE_CLOUDKIT", "REMOVED_FLAG"), encoding="utf-8")
    errs_a = run_all_checks(mutated)
    assert any("ONETOOLS_DISABLE_CLOUDKIT" in e for e in errs_a), f"Expected ONETOOLS_DISABLE_CLOUDKIT error, got {errs_a}"

    # Restore stage script, then introduce Regression B: ICloudAutoBackup.swift unconditional `#else\n return true`
    stage_p.write_text((ROOT / "scripts/ci/stage-onetools-unified.py").read_text(encoding="utf-8"), encoding="utf-8")
    auto_p = mutated / "Clash-Client/apple/ClashClient/Sources/ConfigUI/ICloudAutoBackup.swift"
    auto_p.write_text(
        "static var processHasICloudEntitlement: Bool {\n#if os(macOS)\nreturn false\n#else\nreturn true\n#endif\n}\n",
        encoding="utf-8",
    )
    errs_b = run_all_checks(mutated)
    assert any("CloudKit" in e for e in errs_b), f"Expected CloudKit capability regression error, got {errs_b}"


def test_ci_workflow_does_not_overwrite_v1_1_0_release_on_ordinary_commits():
    """Verify .github/workflows/macos-ci.yml never publishes/overwrites v1.1.0 on ordinary push or default dispatch."""
    doc = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    on_block = doc.get("on", doc.get(True, {}))
    dispatch_inputs = on_block["workflow_dispatch"]["inputs"]
    assert dispatch_inputs["release_tag"].get("default", "") == ""
    assert dispatch_inputs["publish_release"].get("default") is False

    steps = doc["jobs"]["build-onetools-unified"]["steps"]
    publish_steps = [s for s in steps if "Publish" in s.get("name", "") and "Release" in s.get("name", "")]
    assert len(publish_steps) == 1
    pub = publish_steps[0]
    cond = str(pub.get("if", ""))
    assert "refs/tags/v" in cond
    assert "publish_release" in cond
    assert 'REL_TAG="v1.1.0"' not in pub.get("run", "")
