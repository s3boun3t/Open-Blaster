# SPDX-License-Identifier: GPL-2.0-only
"""Cross-check the published baseline and the candidate without executing either."""
import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import re
import subprocess
import tarfile

BASELINE = "0.2.0-alpha.2"
RELEASES = "https://github.com/s3boun3t/Open-Blaster/releases/download"
ASSET = "open-blaster_0.2.0.alpha.2_amd64.deb"
DIGEST = "406e31f6816db4363f5db4971f4b1dacca217e44b46a3ec41b8aa6f9c44b2c0e"


def readmes():
    if Path("tools/public-alpha-readme.md").is_file():
        return [Path("tools/public-alpha-readme.md"), Path("tools/public-alpha-readme.fr.md")]
    return [Path("README.md"), Path("README.fr.md")]


def public_asset(version):
    return f"open-blaster_{version.replace('-', '.')}_amd64.deb"


def check_readmes(version, tag, documents):
    if tag and tag != "v" + version:
        raise ValueError(f"Tag {tag} differs from VERSION {version}")
    # The upgrade fixture stays pinned while the download instructions follow VERSION.
    asset = public_asset(version)
    release = f"{RELEASES}/v{version}"
    expected = [(asset, f"{release}/{asset}"), ("SHA256SUMS", f"{release}/SHA256SUMS")]
    commands = [f'grep -F "  {asset}" SHA256SUMS | sha256sum --check &&', f"sudo apt install ./{asset}"]
    slug = version.replace(".", "")
    notes = [f"[{version} release notes](CHANGELOG.md#{slug})",
             f"[notes de la version {version}](CHANGELOG.md#{slug}-1)"]
    for path, note in zip(documents, notes, strict=True):
        text = path.read_text()
        if f"**{version}**" not in text:
            raise ValueError(f"{path}: candidate version differs from VERSION")
        links = re.findall(r"\[([^\]]+)\]\((https://github\.com/s3boun3t/Open-Blaster/releases/download/[^)]+)\)", text)
        if links != expected:
            raise ValueError(f"{path}: release links differ from VERSION")
        if note not in text:
            raise ValueError(f"{path}: release notes label or anchor differs from VERSION")
        install = [line.strip() for line in text.splitlines()
                   if line.strip().startswith(("grep -F ", "sudo apt install "))]
        if install != commands:
            raise ValueError(f"{path}: installation commands differ from the download")


def check_package(path, version, *, reference=False):
    debian = version.replace("-", "~", 1)
    name = ASSET if reference else f"open-blaster_{debian}_amd64.deb"
    if path.name != name:
        raise ValueError(f"Expected {name}, got {path.name}")
    if reference and sha256(path.read_bytes()).hexdigest() != DIGEST:
        raise ValueError("Published DEB SHA256 mismatch")
    for field, expected in (("Package", "open-blaster"), ("Version", debian), ("Architecture", "amd64")):
        actual = subprocess.check_output(["dpkg-deb", "-f", path, field], text=True).strip()
        if actual != expected:
            raise ValueError(f"{name}: {field} {actual} differs from {expected}")
    print(f"{name}: {version} / {debian} verified")


def verified_bytes(path, manifest):
    if any(item.is_symlink() or not item.is_file() for item in (path, manifest)):
        raise ValueError(f"Expected regular files for {path}")
    data = path.read_bytes()
    if manifest.read_text(encoding="ascii").splitlines() != [f"{sha256(data).hexdigest()}  {path.name}"]:
        raise ValueError(f"Artifact SHA256 mismatch: {path}")
    return data


def prepare_delivery(version, archive, package, destination):
    """Use the verified CI inputs without renaming or rebuilding them."""
    source = verified_bytes(archive, archive.with_name(archive.name + ".sha256"))
    deb = verified_bytes(package, package.parent / "SHA256SUMS")
    check_package(package, version)
    # Reject a source archive from a different checkout even with a valid sidecar.
    documents = dict(zip(("README.md", "README.fr.md"), readmes(), strict=True))
    documents.update({"VERSION": Path("VERSION"), "CHANGELOG.md": Path("CHANGELOG.md")})
    with tarfile.open(fileobj=BytesIO(source), mode="r:gz") as tar:
        for name, path in documents.items():
            entry = tar.getmember(name)
            if not entry.isfile() or tar.extractfile(entry).read() != path.read_bytes():
                raise ValueError(f"Source archive differs from checkout: {name}")

    files = [(f"open-blaster-{version}.tar.gz", source), (public_asset(version), deb)]
    destination.mkdir()
    checksums = []
    for name, data in files:
        target = destination / name
        target.write_bytes(data)
        checksums.append(f"{sha256(target.read_bytes()).hexdigest()}  {name}\n")
    (destination / "SHA256SUMS").write_text("".join(checksums), encoding="ascii")
    print(f"Prepared delivery in {destination}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag")
    parser.add_argument("--package", type=Path)
    parser.add_argument("--archive", type=Path, help="CI source archive with its .sha256 sidecar")
    parser.add_argument("--prepare", type=Path, metavar="NEW_DIRECTORY", help="prepare local delivery files")
    reference = parser.add_mutually_exclusive_group()
    reference.add_argument("--reference", type=Path)
    reference.add_argument("--fetch-reference", type=Path, metavar="DIRECTORY")
    args = parser.parse_args()
    if args.prepare and (not args.archive or not args.package or args.reference or args.fetch_reference):
        parser.error("--prepare needs --archive and --package alone")
    if args.archive and not args.prepare:
        parser.error("--archive requires --prepare")
    version = Path("VERSION").read_text(encoding="ascii").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[a-z]+\.\d+)?", version):
        raise ValueError(f"Unexpected VERSION: {version}")
    check_readmes(version, args.tag, readmes())
    print(f"VERSION {version}, tag {args.tag or 'v' + version + ' (expected)'}, links verified")
    if args.fetch_reference:
        args.fetch_reference.mkdir()
        args.reference = args.fetch_reference / ASSET
        subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location", "--proto", "=https",
                        "--retry", "2", "--retry-delay", "2", "--retry-max-time", "60",
                        "--connect-timeout", "10", "--max-time", "30",
                        "--output", args.reference, f"{RELEASES}/v{BASELINE}/{ASSET}"], check=True)
    if args.reference:
        check_package(args.reference, BASELINE, reference=True)
    if args.prepare:
        try:
            prepare_delivery(version, args.archive, args.package, args.prepare)
        except (OSError, KeyError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as error:
            parser.exit(1, f"{error}\n")
    elif args.package:
        check_package(args.package, version)


if __name__ == "__main__":
    main()
