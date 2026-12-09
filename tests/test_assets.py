"""版本推导、版本串补丁、归档结构与校验清单的单元测试。"""

import io
import json
import subprocess
import tarfile
import zipfile
from pathlib import Path

import pytest

from wuji_gray import cli
from wuji_gray.assets import GrayError, archive_member, derive_target, patch_bytes, repack, unpack, version_key
from wuji_gray.cli import GrayRelease


def test_year_is_replaced_by_default() -> None:
    assert derive_target("2026.10.26") == "2077.10.26"
    assert derive_target("2026.9.22") == "2077.9.22"
    assert len(derive_target("2026.9.22")) == len("2026.9.22")


def test_explicit_version_rules() -> None:
    assert derive_target("2026.10.26", "2077.12.31") == "2077.12.31"
    with pytest.raises(GrayError, match="长度不同"):
        derive_target("2026.10.26", "2077.9.22")
    with pytest.raises(GrayError, match="必须大于上游版本"):
        derive_target("2026.10.26", "2026.10.26")
    with pytest.raises(GrayError, match="不是合法 semver"):
        derive_target("latest")


def test_version_key_orders_numerically() -> None:
    assert version_key("2077.9.22") > version_key("2026.10.26")
    assert version_key("2026.9.9") < version_key("2026.10.1")


def test_patch_replaces_all_occurrences() -> None:
    data = b"A2026.10.26B2026.10.26C"
    patched, hits = patch_bytes(data, "2026.10.26", "2077.10.26")
    assert hits == 2
    assert b"2026.10.26" not in patched and len(patched) == len(data)


def test_patch_respects_boundaries() -> None:
    patched, hits = patch_bytes(b"2026.9.71 2026.9.7 12026.9.7", "2026.9.7", "2077.9.7")
    assert hits == 1
    assert b"2026.9.71" in patched and b"12026.9.7" in patched


def test_patch_rejects_length_change_and_misses() -> None:
    with pytest.raises(GrayError, match="长度不同"):
        patch_bytes(b"2026.10.26", "2026.10.26", "2077.9.22")
    with pytest.raises(GrayError, match="没有命中的版本串"):
        patch_bytes(b"nothing", "2026.10.26", "2077.10.26")


def test_archive_member_by_suffix(tmp_path: Path) -> None:
    assert archive_member(tmp_path / "a_aarch64-apple-darwin.tar.gz") == "wuji"
    assert archive_member(tmp_path / "a_x86_64-pc-windows-msvc.zip") == "wuji.exe"
    with pytest.raises(GrayError, match="不支持的归档类型"):
        archive_member(tmp_path / "a.txt")


@pytest.mark.parametrize("suffix,member", [(".tar.gz", "wuji"), (".zip", "wuji.exe")])
def test_unpack_repack_round_trip(tmp_path: Path, suffix: str, member: str) -> None:
    archive = tmp_path / f"asset{suffix}"
    if suffix == ".tar.gz":
        with tarfile.open(archive, "w:gz") as tar:
            info = tarfile.TarInfo(member)
            info.size = 8
            tar.addfile(info, io.BytesIO(b"original"))
    else:
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr(member, b"original")

    binary = tmp_path / "bin"
    unpack(archive, member, binary)
    assert binary.read_bytes() == b"original"

    binary.write_bytes(b"patched")
    repack(archive, member, binary)
    unpack(archive, member, tmp_path / "bin2")
    assert (tmp_path / "bin2").read_bytes() == b"patched"


def test_unpack_rejects_extra_members(tmp_path: Path) -> None:
    archive = tmp_path / "asset.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for name in ("wuji", "extra"):
            info = tarfile.TarInfo(name)
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(GrayError, match="要求必须只有 1 个"):
        unpack(archive, "wuji", tmp_path / "bin")


def _gray(tmp_path: Path):
    """只装配校验清单所需的字段，避免构造时探测 git 仓库。"""
    gray = object.__new__(GrayRelease)
    gray.work_dir = tmp_path
    gray.manifest = [
        {"name": "wuji_2077.9.1_x86_64-unknown-linux-gnu.tar.gz", "sha256": "b" * 64},
        {"name": "wuji_2077.9.1_aarch64-apple-darwin.tar.gz", "sha256": "a" * 64},
    ]
    return gray


def test_checksums_are_sorted_gnu_format_without_self(tmp_path: Path) -> None:
    path = _gray(tmp_path).write_checksums()
    assert path.read_text(encoding="ascii") == (
        f"{'a' * 64}  wuji_2077.9.1_aarch64-apple-darwin.tar.gz\n"
        f"{'b' * 64}  wuji_2077.9.1_x86_64-unknown-linux-gnu.tar.gz\n"
    )
    assert "SHA256SUMS" not in path.read_text(encoding="ascii")


def test_checksum_asset_is_not_treated_as_an_upstream_archive(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = json.dumps(
        {
            "tag_name": "v2026.12.7",
            "assets": [
                {"name": "wuji_2026.12.7_x86_64-unknown-linux-gnu.tar.gz"},
                {"name": "SHA256SUMS"},
            ],
        }
    )
    monkeypatch.setattr(cli, "run_cmd", lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, payload, ""))
    gray = object.__new__(GrayRelease)
    gray.upstream = "wuji-technology/wuji-cli"
    gray.explicit_version = None
    gray.resolve_versions()
    assert [asset["name"] for asset in gray.assets] == ["wuji_2026.12.7_x86_64-unknown-linux-gnu.tar.gz"]
