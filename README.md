# Open Blaster

[Français](README.fr.md) · [Build and test](BUILD.md) · [Contribute](CONTRIBUTING.md) · [Security](SECURITY.md) · [Roadmap](ROADMAP.md) · [Release notes](CHANGELOG.md)

Open Blaster is a free and open-source audio manager for Creative Sound Blaster cards on Linux. It builds on the proven logic of [SbAe9-SBC](https://github.com/3xHelix/SbAe9-SBC) and [SbAe9-Kit](https://github.com/3xHelix/SbAe9-Kit), with a native GTK4 interface and adaptations for the Linux desktop.

**0.2.0-alpha.3** · [Downloads](#install-or-try) · [Release notes](CHANGELOG.md#020-alpha3)

## Project vision

- A native, clear and responsive audio interface designed for Cinnamon first, with GNOME and Xfce as additional GTK desktop targets. Open Blaster retains its own light and dark themes. GTK4 remains our choice, without a Libadwaita or Libadapta dependency.
- Consistent desktop integration: select headphones or speakers, adjust volume and use effects without switching between tools. Explicitly routed streams retain their own destination.
- Reliable, model-aware controls: the interface distinguishes requested settings from settings actually confirmed by the driver. A panel may remain visible but disabled when its feature is unavailable.
- A lightweight application: Python and GTK4 for the interface and coordination, C for audio transport, PipeWire inventory, channel tests, peak reduction and parametric equalizer curve calculations. Meson/Ninja builds remain generic and reproducible.

## Features

On ZxR, Open Blaster checks whether playback resumes after switching between DSP and RCA Direct. The mixer can adjust volume and mute for What U Hear and DBpro optical input on confirmed routes.

- Overview of the card, connectors, live levels and applications playing audio.
- Playback: headphones or speakers, stereo and multichannel layouts depending on the model, audio settings, calibration and channel tests where available. Animated waves on the speaker map follow the measured level of each channel.
- Recording: input selection, levels, meters and microphone effects according to card capabilities.
- Mixer: volume and mute for applications and confirmed routes. Identified system notification sounds are not shown as playback applications.
- Equalizer, SBX effects, Scout Mode and optical encoder according to the driver and active mode. Unavailable controls are disabled.
- Diagnostics, hardware-free demo mode, English and French interface, light and dark themes. See the [0.2.0-alpha.3 release notes](CHANGELOG.md#020-alpha3).

## Screenshots

Isolated demonstration mode without access to the actual desktop or audio hardware.

<a href="assets/screenshots/overview.png"><img src="assets/screenshots/overview.png" alt="Overview" width="30%"></a>
<a href="assets/screenshots/mixer.png"><img src="assets/screenshots/mixer.png" alt="Mixer" width="30%"></a>
<a href="assets/screenshots/sbx.png"><img src="assets/screenshots/sbx.png" alt="SBX effects" width="30%"></a>

## Compatibility

Linux Mint 27 Cinnamon is the reference desktop. Ubuntu 26.04 LTS is also targeted. Isolated tests do not cover the Ubuntu desktop or physical hardware. Hardware qualification remains partial for all three cards.

| Card | Playback and mixing | Capture and meters | Processing and limits |
| --- | --- | --- | --- |
| **Sound Blaster ZxR** | **Hardware tested.** Analog speaker and ACM headphone paths on PCM 0, RCA Direct stereo on PCM 1 and S/PDIF stereo PCM on PCM 4 have been exercised across hardware sessions. Optics and the latest profile-transition fixes also have isolated tests. | The ACM microphone and What U Hear have been exercised. Metering requires an identified route. DBpro input coverage, surround, passthrough and encoder playback still need separate qualification. | Switches between DSP or SBX on PCM 0 and Direct on PCM 1 and selected effects have hardware or isolated coverage, depending on the operation. Available effects and speaker layouts depend on the driver and profile. |
| **Sound Blaster AE-7** | **Partial hardware validation.** The stereo analog master, mute and per-stream mixer controls were tested on Cinnamon. | Selected input gains and mutes were tested in a live session. Capture and playback metering also have isolated tests. | DSP, SBX and Direct transitions have regression tests. Validation is limited to the tested routes and settings. |
| **Sound Blaster AE-9** | **Partial hardware validation.** The analog master and mute of the standard AE-9 0071 were exercised on Cinnamon in qualified stereo and 5.1 profiles. During 0.1.0-alpha.3 stabilization, headphone/speaker changes, bidirectional volume synchronization and the three processing modes at 48 kHz were also exercised on the M6E hardware witness. | The analog monitor and PCM 0 and PCM 3 capture paths were observed on hardware. Other paths and states have isolated test coverage within their tested scope. | Commands require a qualified identity and route. Other settings, multichannel listening and transitions still need further hardware validation. AE-9PE is outside this scope. |
| **Other models** | No control support for this alpha. | No qualification. | See the [roadmap](ROADMAP.md). |

AE-7 and AE-9 require a stable 3xHelix Creative driver in the 0.x series, starting at 0.15.2. ZxR requires a numbered ZxR fork based on 0.15.2 or later in that series. Only ZxR temporarily accepts `0.15.1-zxr1`. The module, PCI identity, DMA state and card response must also match. An unknown, prerelease or incompatible driver blocks writes and automatic profiles. The native CA0132 driver and AE-5 are unsupported.

On AE-7, Direct PCM playback at 44.1 or 88.2 kHz can coexist with a confirmed optical PCM 4 stream. Native DSD64 still blocks optical selection. On AE-9, microphone monitoring and the shared ACP microphone volume still need qualification with 0.15.2.

In ZxR Direct mode, ACM headphones and RCA speakers share the software volume. Switching requires an ACP profile exposing both ports. A blue halo indicates an active route with uncertain jack detection. A compatible Sound Core3D driver, the actual ALSA controls and a matching PipeWire/WirePlumber route determine what is available. The driver is installed separately. The native Linux CA0132 driver is outside the supported scope. Historical hardware checks do not constitute full qualification of this candidate. On the AE-9, DSP and SBX require a compatible 48 or 96 kHz PCM. A 44.1 kHz PCM previously opened in Direct mode may need to close and reopen before processing can be confirmed. No clock change is made without a separately confirmed request.

On the ZxR, speaker tests cover analog stereo on PCM 0 and RCA Direct on PCM 1. Volume and mute are available for What U Hear and DBpro TOSLINK input when the route is confirmed. TOSLINK requires an external application capturing stereo audio. DBpro RCA input remains read-only.

## Install or try

[open-blaster_0.2.0.alpha.3_amd64.deb](https://github.com/s3boun3t/Open-Blaster/releases/download/v0.2.0-alpha.3/open-blaster_0.2.0.alpha.3_amd64.deb) · [SHA256SUMS](https://github.com/s3boun3t/Open-Blaster/releases/download/v0.2.0-alpha.3/SHA256SUMS)

Download both release files into the same folder. On a compatible amd64 system, verify the package checksum before installing.

```sh
grep -F "  open-blaster_0.2.0.alpha.3_amd64.deb" SHA256SUMS | sha256sum --check &&
  sudo apt install ./open-blaster_0.2.0.alpha.3_amd64.deb
open-blaster --version
open-blaster --demo
```

Install a compatible Sound Core3D driver separately. Demo mode requires no card. Remove the package with `sudo apt remove open-blaster`.

**Diagnostic** shows the running application path and version and flags simultaneous user and system installations. Check the [migration steps](BUILD.md#switching-between-installations) before switching. The two installers preserve preferences and leave each other’s files in place.

### Build from source

Build with Meson 1.10 or later and ninja-build. Use system Python 3.14 or newer with PyGObject, GTK4 typelibs, Pillow, Cairo bindings and libasound. The PipeWire client library must be version 1.6.2 or newer. Install PipeWire client tools (`pw-dump`, `pw-config`, `pw-record`) and WirePlumber (`wpctl`) for session observation and metering. See [build instructions](BUILD.md) for the C transport, French catalog and test dependencies.

```sh
CC=gcc meson setup work/meson-release --wrap-mode=nodownload
meson compile -C work/meson-release
./open-blaster --version
./open-blaster --demo
./open-blaster --demo --releve
./open-blaster
```

The checkout launcher verifies the release stage before starting. Set `OPENBLASTER_BUILD_DIR` to select another Meson build. `--version` reports the application version without a card or display. Diagnostics distinguish the application version from the loaded module version. `--releve` emits JSON without opening the window. `--debug` enables detailed diagnostic logging. The native module includes the mandatory double-precision PEQ engine. If it is missing, invalid or incompatible, rebuild the verified stage or reinstall the complete package. French and English are available in Settings. A language change takes effect after a restart. Some observed names and diagnostic messages retain their source wording.

`--demo` starts with a simulated AE-9. In **Settings → Card and routing → Simulated card**, choose ZxR, AE-7 or AE-9 to update the entire interface immediately. The choice lasts until you close the window. Demo mode leaves audio hardware, the audio session and saved preferences untouched. `--demo --releve` always reports the initial AE-9 scenario.

Use the [user installer and uninstaller](BUILD.md#user-installation-and-removal) for an installation without administrator privileges. The [Debian build](BUILD.md#debian-package) produces a native `.deb` outside the source snapshot.

### Standalone sound controls

Run `open-blaster --sound` for the GTK4 window or `open-blaster --sound --demo` for a simulation. If you tested the Cinnamon applet, remove Open Blaster from the panel in **Applets** with **−** before upgrading.

## Controls and reports

- The interface distinguishes the default output, each stream's actual destination and the PCM observed on the card. Pinned streams keep their own routing. Unclear identity or several Creative cards disable hardware commands.
- DSP uses the processed path with the SBX master off. SBX enables supported effects. Direct bypasses processing that requires the DSP path. The requested mode can differ from the mode confirmed by readback.
- Review the scope of each confirmation. Frequency and quantum settings can affect the **entire PipeWire graph**. A pending setting can be refused if the target or ownership changes. An ambiguous route leaves the related commands disabled.
- Contact the maintainer through [GitHub Issues](https://github.com/s3boun3t/Open-Blaster/issues) for questions and bugs. For a bug, start with a simulated reproduction and share only redacted excerpts of any live report. See the [report checklist](CONTRIBUTING.md#ask-a-question-or-report-a-bug).
- Use [private vulnerability reporting](SECURITY.md) once the maintainer enables it for the repository.

[GPL-2.0-only](LICENSE) · [Sources and credits](THIRD_PARTY_NOTICES.md)
