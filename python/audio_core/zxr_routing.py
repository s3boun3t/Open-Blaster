# SPDX-License-Identifier: GPL-2.0-only
"""Optional user configuration for the ZxR. Never start or restart WirePlumber."""
from dataclasses import dataclass
import fcntl
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import re
import stat

from rate_preferences import publish, stamp


FRAGMENT = (
    "wireplumber.components = [ { name = openblaster-zxr.lua, type = script/lua, "
    "provides = hooks.openblaster.zxr-routing } "
    "{ type = virtual, provides = openblaster.zxr-routing, wants = [ hooks.openblaster.zxr-routing ] } ]\n"
    "wireplumber.profiles = { main = { openblaster.zxr-routing = required } }\n"
)
PROFILES = {"output:direct-stereo+input:stereo-fallback", "output:stereo-fallback+input:stereo-fallback"}
PCI = r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]"
# Only these exact previous templates, normalized to @PCI@, may be removed.
# Keep the digest of each released template when changing the hook.
# If FRAGMENT changes, keep the exact previous fragment alongside its template.
PREVIOUS_TEMPLATES = frozenset({
    "ac23235dca72152b0b43a8dd1de1d85cd2a99211d436eafc4c94b1c37c91d9e0",
    "38daaaf03f15a6ac7884796ff2b7cb3cff5b5bd43d993cc6626f7f11729a8a7e",
    "5cb9b0db2e3e0748103614cfc541cdd90eab78cfbce260b96b65686b139de0c0",
    "2b356858dd421aee15ba8a65feb7e62a5cad41e476b8b0d2599ea5bcc925e1b5",
})


def supports_wireplumber(version):
    """Match the Lua guard for the 0.5 and 0.6 policy APIs."""
    if not isinstance(version, str):
        return False
    match = re.fullmatch(r"0\.([56])\.(0|[1-9][0-9]{0,8})", version)
    return bool(match and (match[1] == "6" or int(match[2]) >= 13))


def matches_device(pci, device, node):
    """Keep admission in step with the Lua hook's identity checks."""
    profile = node.get("device.profile.name")
    if profile not in ("stereo-fallback", "direct-stereo"):
        return False
    pcm = "1" if profile == "direct-stereo" else "0"
    index = str(device.get("api.alsa.card"))
    return (index.isdecimal() and device.get("device.bus-path") == f"pci-{pci}"
            and device.get("device.vendor.id") == "0x1102" and device.get("device.product.id") == "0x0012"
            and device.get("device.product.name") == "Sound Blaster ZxR"
            and all(props.get("device.api") == "alsa" and props.get("alsa.id") == "ZxR"
                    and props.get("alsa.driver_name") == "snd_hda_codec_creative_ae9" for props in (device, node))
            and node.get("node.name") == f"alsa_output.pci-{pci.replace(':', '_')}.{profile}"
            and str(node.get("alsa.card")) == index and str(node.get("alsa.device")) == pcm
            and node.get("api.alsa.path") == f"hw:{index},{pcm}" and node.get("api.alsa.pcm.stream") == "playback")


@dataclass(frozen=True)
class RoutingPolicy:
    # This describes the files on disk, never the running WirePlumber process.
    enabled: bool = False
    available: bool = False
    conflict: bool = False
    files: tuple[Path, ...] = ()
    revision: tuple = ()
    pci: str = ""
    outdated: bool = False


def _paths():
    def root(key, default):
        path = Path(os.environ.get(key) or Path.home() / default)
        if not path.is_absolute() or ".." in path.parts:
            raise OSError
        return path

    data = root("XDG_DATA_HOME", ".local/share")
    config = root("XDG_CONFIG_HOME", ".config")
    if any(os.environ.get(name) for name in ("WIREPLUMBER_CONFIG_DIR", "WIREPLUMBER_DATA_DIR")):
        raise OSError
    return (data / "wireplumber/scripts/openblaster-zxr.lua",
            config / "wireplumber/wireplumber.conf.d/90-openblaster-zxr.conf")


@lru_cache(maxsize=1)
def _template():
    return Path(__file__).with_suffix(".lua").read_text(encoding="utf-8")


def _read(path):
    if any(parent.is_symlink() for parent in path.parents):
        raise OSError
    revision = stamp(path)
    if revision is None:
        return None, None
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o022 or info.st_size > 16384):
        raise OSError
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
        content = stream.read(16385)
        if len(content) != info.st_size or stamp(path) != revision:
            raise OSError
    return tuple(revision), content.decode("utf-8")


def _outdated(script, pci):
    template = _template()
    if script is None or script == template.replace("@PCI@", pci):
        return False
    match = re.search(rf'(?m)^local pci = "pci-({PCI})"$', script)
    if not match:
        raise OSError
    normalized = script[:match.start(1)] + "@PCI@" + script[match.end(1):]
    if normalized != template and hashlib.sha256(normalized.encode()).hexdigest() not in PREVIOUS_TEMPLATES:
        raise OSError
    return True


def read_policy(snapshot):
    card, session = snapshot.card, snapshot.session
    if snapshot.simulated or not card or card.key != "zxr" or not card.pci:
        return RoutingPolicy()
    pci = card.pci
    if not re.fullmatch(PCI, pci):
        return RoutingPolicy()
    try:
        script, fragment = _paths()
        script_rev, script_text = _read(script)
        fragment_rev, fragment_text = _read(fragment)
        if (script_rev is None) != (fragment_rev is None) or (fragment_rev and fragment_text != FRAGMENT):
            raise OSError
        outdated = _outdated(script_text, pci)
    except (OSError, ValueError):
        return RoutingPolicy(conflict=True)
    target = snapshot.playback_target()
    available = bool(target and target.model == "zxr" and target.alsa == "ZxR"
                     and session.zxr_routing_identity and session.wireplumber_seen
                     and supports_wireplumber(session.wireplumber_version)
                     and session.channels == 2 and session.analog_pcm in ("0", "1")
                     and {target.route.profile_name, target.route.alternate_profile_name} == PROFILES)
    return RoutingPolicy(bool(script_rev), available, False, (script, fragment), (script_rev, fragment_rev),
                         pci, outdated)


def apply(snapshot, expected, enabled):
    """Serialize cooperating instances and publish the loading fragment last."""
    if type(enabled) is not bool or expected.enabled == enabled or (enabled and not expected.available):
        raise OSError
    if read_policy(snapshot) != expected:
        raise OSError
    script, fragment = expected.files
    if enabled:
        fragment.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory = os.open(fragment.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if read_policy(snapshot) != expected:
            raise OSError
        if enabled:
            publish(script, _template().replace("@PCI@", expected.pci), create=True)
            created = stamp(script)
            try:
                publish(fragment, FRAGMENT, create=True)
            except OSError:
                if stamp(script) == created:
                    script.unlink()
                raise
        else:
            fragment.unlink()
            if stamp(script) != list(expected.revision[0]):
                raise OSError
            script.unlink()
    finally:
        os.close(directory)
