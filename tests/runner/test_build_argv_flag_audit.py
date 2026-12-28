"""Flag-audit test: every CLI flag our wrapper emits must exist in real icloudpd --help.

When config_builder.build_argv starts emitting a flag that upstream icloudpd no
longer recognizes (or renames), this test fails at CI time with a clear pointer.

The REPRESENTATIVE_ICLOUDPD_CONFIG below mirrors the set of keys the frontend
can put into Policy.icloudpd. When the UI adds a new field, add it here too.
"""

from __future__ import annotations

import re
import shutil
import subprocess

import pytest

from icloudpd_web.runner.config_builder import build_argv
from icloudpd_web.store.models import Policy


# A value for every UI-exposed icloudpd field. Update when UI adds/removes fields.
REPRESENTATIVE_ICLOUDPD_CONFIG: dict[str, object] = {
    "domain": "com",
    "folder_structure": "{:%Y/%m/%d}",
    "size": ["original", "medium"],
    "size_video": ["original", "medium", "thumb"],
    "immich_stack_video": "original,medium",
    "immich_favorite_video": "original",
    "live_photo_size": "original",
    "force_size": True,
    "align_raw": "original",
    "keep_unicode_in_filenames": True,
    "ignore_indexing_state": True,
    # spmp fork options and the Immich plugin's
    "favorite_to_rating": 5,
    "process_existing_favorites": True,
    "until_skip_created_before": True,
    "plugin": "immich",
    "immich_server_url": "https://immich.example",
    "immich_api_key": "key",
    "immich_library_id": "library",
    "immich_album": "{:%Y}",
    "immich_process_existing": True,
    "immich_batch_process": "all",
    "immich_batch_log_file": "/tmp/batch.log",
    "immich_scan_timeout": 60,
    "immich_poll_interval": 2,
    "set_exif_datetime": True,
    "live_photo_mov_filename_policy": "suffix",
    "file_match_policy": "name-size-dedup-with-suffix",
    "xmp_sidecar": True,
    "use_os_locale": True,
    "album": "Favorites",
    "library": "PrimarySync",
    "recent": 10,
    "until_found": 5,
    "skip_videos": True,
    "skip_photos": True,
    "skip_live_photos": True,
    "auto_delete": True,
    "keep_icloud_recent_days": 30,
    "dry_run": True,
    "log_level": "info",
    "threads_num": 4,
    "skip_created_before": "2020-01-01",
    "skip_created_after": "2024-01-01",
}


_FLAG_RE = re.compile(r"(?:^|[\s,])(--[a-z0-9][a-z0-9-]*)")


@pytest.fixture(scope="session")
def real_icloudpd_flags() -> set[str]:
    bin_path = shutil.which("icloudpd")
    if not bin_path:
        pytest.skip("icloudpd not on PATH; cannot audit flags")
    result = subprocess.run([bin_path, "--help"], capture_output=True, text=True, timeout=30)
    flags = set(_FLAG_RE.findall(result.stdout))
    # The spmp fork's plugins (e.g. immich) list their own options with --plugin-help
    listed = subprocess.run(
        [bin_path, "--plugins-list"], capture_output=True, text=True, timeout=30
    )
    for name in re.findall(r"^  ([a-z0-9_-]+): ", listed.stdout, re.M):
        plugin_help = subprocess.run(
            [bin_path, "--plugin-help", name], capture_output=True, text=True, timeout=30
        )
        flags |= set(_FLAG_RE.findall(plugin_help.stdout))
    return flags


_ICLOUD_DELETION_KEYS = ("auto_delete", "delete_after_download", "keep_icloud_recent_days")


def _representative_argvs() -> list[list[str]]:
    """Every representative key reaches build_argv; ignore_indexing_state and the iCloud
    deletion options can't share one policy, so they go in two."""
    without_deletion = {
        k: v for k, v in REPRESENTATIVE_ICLOUDPD_CONFIG.items() if k not in _ICLOUD_DELETION_KEYS
    }
    without_ignore = {
        k: v for k, v in REPRESENTATIVE_ICLOUDPD_CONFIG.items() if k != "ignore_indexing_state"
    }
    return [
        build_argv(
            Policy(
                name="p",
                username="u@icloud.com",
                directory="/tmp/p",
                cron="0 * * * *",
                enabled=True,
                icloudpd=config,
            )
        )
        for config in (without_deletion, without_ignore)
    ]


def test_build_argv_emits_only_real_flags(real_icloudpd_flags: set[str]) -> None:
    emitted = {a for argv in _representative_argvs() for a in argv if a.startswith("--")}
    invalid = emitted - real_icloudpd_flags
    assert not invalid, (
        f"build_argv emits flags that real icloudpd does not recognize: "
        f"{sorted(invalid)}. Either the UI field is a dead remnant, or "
        f"icloudpd has renamed/removed the flag upstream."
    )


def test_filters_do_not_leak_into_build_argv() -> None:
    """Confirm that policy.filters fields are NOT emitted as CLI flags."""
    from icloudpd_web.store.models import Filters

    # Filters + iCloud-side deletion is rejected at validation, so strip the
    # deletion keys for this argv-shape check.
    config = {
        k: v
        for k, v in REPRESENTATIVE_ICLOUDPD_CONFIG.items()
        if k not in ("delete_after_download", "keep_icloud_recent_days", "ignore_indexing_state")
    }
    policy = Policy(
        name="p",
        username="u@icloud.com",
        directory="/tmp/p",
        cron="0 * * * *",
        enabled=True,
        icloudpd=config,
        filters=Filters(
            file_suffixes=[".heic"],
            match_patterns=["^IMG_"],
            device_makes=["Apple"],
            device_models=["iPhone 15 Pro"],
        ),
    )
    argv = build_argv(policy)
    filter_keys = {"file_suffixes", "match_patterns", "device_makes", "device_models", "filters"}
    emitted_flags = {a[2:].replace("-", "_") for a in argv if a.startswith("--")}
    leaked = emitted_flags & filter_keys
    assert not leaked, f"Filter fields leaked into build_argv: {sorted(leaked)}"


def test_representative_config_is_comprehensive() -> None:
    """Drift tripwire: if defaultFormPolicy in web/src/lib/policyMapping.ts adds
    a new icloudpd-bound field, add it to REPRESENTATIVE_ICLOUDPD_CONFIG above.
    Detection heuristic: re-read policyMapping.ts and extract keys whose names
    are not in the non-icloudpd/new-backend-extras sets, then assert the set
    matches REPRESENTATIVE_ICLOUDPD_CONFIG's keys.
    """
    import re as _re
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "web" / "src" / "lib" / "policyMapping.ts"
    src = path.read_text()

    def _block(name: str) -> set[str]:
        m = _re.search(rf"const {name} = new Set\(\[(.*?)\]\)", src, _re.DOTALL)
        assert m, f"{name} not found"
        return set(_re.findall(r'"([^"]+)"', m.group(1)))

    non_ic = _block("NON_ICLOUDPD_OLD_FIELDS")
    extras = _block("NEW_BACKEND_EXTRAS")

    default_block = _re.search(
        r"export function defaultFormPolicy\(\): FormPolicy \{.*?return \{(.*?)\};",
        src,
        _re.DOTALL,
    )
    assert default_block is not None
    keys = set(_re.findall(r"^\s*([a-z_]+):", default_block.group(1), _re.MULTILINE))

    ic_fields = keys - non_ic - extras
    expected = set(REPRESENTATIVE_ICLOUDPD_CONFIG.keys())
    missing = ic_fields - expected
    # fields mapped by hand in toBackendPolicy (e.g. size_video) are listed as non-icloudpd
    # there, yet still reach icloudpd; the audit may cover them
    extra = expected - ic_fields - non_ic
    assert not missing, (
        f"defaultFormPolicy has icloudpd-bound fields not in REPRESENTATIVE_ICLOUDPD_CONFIG: "
        f"{sorted(missing)}. Add them (with a representative value) to keep the audit tight."
    )
    assert not extra, (
        f"REPRESENTATIVE_ICLOUDPD_CONFIG has fields no longer in defaultFormPolicy: "
        f"{sorted(extra)}. Remove them from the test."
    )
