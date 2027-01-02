# Changelog · Notes de version

[English](#english) · [Français](#français) · [README](README.md)

## English

### Unreleased

- **SbAe9-Kit 0.9.3.** AE-7 and AE-9 now require a stable Creative 0.x driver from 0.15.2. ZxR requires a compatible numbered fork, with a temporary exception for `0.15.1-zxr1` on ZxR only. Unconfirmed versions block writes and automatic profiles.
- **AE-7 optical output.** A confirmed PCM 4 output remains selectable during Direct PCM playback at 44.1 and 88.2 kHz. Native DSD still blocks selection. With driver 0.15.2, optical output may remain silent after DSD stops until the next PCM playback starts on PCM 0. Restarting PCM 4 alone does not clear the mute.

- **Diagnostics.** View each application's confirmed output separately from the default output. Filter changes and unconfirmed links, and copy the report. An in-memory PipeWire event journal tracks graph changes between snapshots.
- **ZxR.** Optional routing protection gives a matching stereo output up to 600 ms to appear before WirePlumber chooses a destination. It is off by default, requires confirmation and takes effect the next time WirePlumber starts. Explicit and saved destinations take precedence. The rule supports WirePlumber 0.5 from 0.5.13 and the 0.6 API. To update an earlier rule, turn the option off and back on.
- **AE-7 and AE-9.** Speaker tests use the confirmed channel layout. Playback shows the optical format and rate when ALSA and PipeWire agree.
- **AE-7.** The overview shows one plug status indicator beside each connector name. Connectors without detection show an unknown status.
- **ZxR clock.** Auto can restore the approved 96 kHz limit when returning to 2.1 or 5.1. In RCA Direct, Auto can release the forced rate while keeping the quantum. The clock display identifies the source of each setting.
- **Mixer.** Other independent streams with confirmed destinations keep updating while a volume command is pending. Moving a stream invalidates pending writes to its previous destination.
- **Recording.** Only inputs available on the detected card are shown. On AE-7, the shared mic and line jack shows the input selected by the driver.
- **Playback.** Speaker layouts follow the confirmed output profile. Shorter mixer labels help keep the layout stable on first display.

### 0.2.0-alpha.3

- **Sound controls.** Use `open-blaster --sound` for the standalone GTK4 window. The Cinnamon applet is deferred.
- **Playback.** The speaker map shows animated waves for measured channel levels and highlights the channel under test. The signal path distinguishes an unidentified application from an idle or unconfirmed output.
- **ZxR speaker tests.** Test stereo analog speakers on PCM 0 and RCA Direct on PCM 1. The test checks that the player consumed the audio blocks and distinguishes an interrupted test from a final check that could not confirm the output.
- **ZxR mixer.** Select or deselect an input for metering without changing the default source. What U Hear and DBpro TOSLINK input support volume and mute on confirmed routes. TOSLINK requires a linked external stereo capture client. DBpro RCA remains read-only.
- **Interface.** Keep mixer rows stable when streams change and improve layout when snapping the window. Reduce redraw work for the Scout dial with Cairo. Screen readers now identify the volume and mute targets, Help search and headphone PEQ fields.
- **Audio reliability.** Release the AE-9 microphone monitor on cleanup even if the player pipe breaks. After a failed wait, confirm the previous meter reader has exited before starting a replacement.
- **PipeWire.** Require client library version 1.6.2 or newer for builds, user installation and startup.
- **ZxR playback.** After a DSP ↔ RCA Direct switch, Open Blaster checks that the player returned to the expected PCM. It reports an unconfirmed restart if the link is missing. In RCA Direct, it releases an automatic rate limit it owns while preserving the quantum.
- **Display.** In 2.1, the subwoofer animation follows stereo activity without a separate measurement. Playback, Recording and Mixer keep their layout steadier during profile changes. The equalizer and X-Bass controls follow the current route.
- **Diagnostics.** The page shows the running application path and version and warns when both a user installation and a system package are detected.
- **Distribution.** The test suite checks stereo playback recovery with a private PipeWire graph. The release checks cover Debian installation, upgrade and removal, and validate both download instructions.

### 0.2.0-alpha.2

- **Creative drivers.** Open Blaster accepts 3xHelix 0.15.1 and the 0.15.1-zxr1 fork on AE-7 and AE-9. AE-7 rate settings accept stable 0.x releases from 0.13.1. On standard AE-9, releases from 0.15.0 use the single ACP port and ALSA output readback.
- **ZxR.** The 3xHelix 0.15.1 driver does not yet support this card. For drivers with separate PCM devices, Open Blaster requires at least 0.15.0-zxr5 and shows the minimum in the status bar when the driver is too old. Card identity, DMA state, ALSA controls and routing still require confirmation. This restores S/PDIF volume and metering on the newer fork when stereo PCM 4 playback is confirmed.
- **DBpro optical output.** In Playback, the Analog and S/PDIF buttons on the left select the default output after confirmation. The diagram follows the active stream even when the player stays connected to the other output. The Encoder page shows the confirmed optical stream’s codec and rate. PCM volume and metering remain disabled during AC-3 passthrough on PCM 5.
- **SbAe9-Kit 0.9.0.** Updated the card catalog and AE-7 speaker references.
- **Validation.** Isolated tests on Mint 27 cover both drivers in simulation. Hardware validation remains partial, particularly for the 0.15.1-zxr1 fork and passthrough.

### 0.2.0-alpha.1

#### User-facing changes

- **ZxR Direct.** Switch between RCA speakers and ACM headphones on PCM 1 when the driver and installed ACP profile expose both ports. The output shares one software volume. On ZxR5, a blue halo shows an active route when jack detection is uncertain. Green also requires reliable detection.
- **Playback and recording.** Redesigned signal paths show application icons, formats and the active route. The ZxR display separates PCM activity from SBX status and confirms successful SBX changes in green. Speaker calibration adapts to narrow windows.
- **Reliability.** Pending switches are cancelled if their target changes. Meter readers no longer overlap during rapid switches. Closing a window releases its observers. The equalizer handles card removal.
- **Drivers and audio.** Updated to SbAe9-Kit 0.8.3. Standard AE-9 output selection checks ALSA readback with driver 0.15.0. ZxR5 adds checks for Direct and processed routes and clearer 4.0/4.1 indications. A compatible dedicated driver and its profiles are installed separately.

#### Architecture and audio commands

- **Audio modules.** The `audio_core` modules separate ALSA readback, PipeWire graph decoding and target checks from operations on levels, routes, rates, effects and profiles. Gain and balance calculations and simulations for all three cards now have dedicated modules. Between releases, `audio.py` went from 5,864 to 1,205 lines while retaining the public `Snapshot` interface.
- **Command queue.** `CommandController` coalesces successive level requests, serializes writes and handles late results. A single executor and one `AudioWriter` run commands. GTK handles gestures, confirmations and rendering. Comparing 21 queue scenarios before and after the extraction reproduced the same sequence of 1,291 events.
- **GTK4 interface.** Meson compiles XML templates for the window frame, navigation, playback bar and shared panel. Python pages reuse these components and retain dynamic bindings, translations and model-specific rules.

#### Synchronization and safeguards

- **PipeWire inventory.** A read-only C client tracks the graph and can obtain a fresh route before a command. Python decodes the data and decides whether to allow writes. The application uses `pw-dump` when native access is restricted or no compatible writer is connected to the same socket.
- **Reconnection.** An incomplete response suspends graph publication. The reader waits up to three seconds before closing a stalled connection and starting a full inventory. Routine reconciliation preserves the session, balance and clock ownership.
- **ZxR switching.** A target change invalidates a pending confirmation or queued request. After a command, two separate observations must agree before the route is confirmed. On return to PCM 0, the application also checks the SBX master, speaker layout and clock. An interruption stops the sequence without automatic retries or rollback.
- **Kit and ALSA.** The SbAe9-Kit upgrade from 0.7.2 through 0.8.1 and 0.8.2 to 0.8.3 clears residual IEC958 data. If a TLV read buffer is too small, the mixer rechecks control identity and permissions before retrying with 4 KiB. The Kit looks for driver tools with the `ae-` prefix first, then `ae9-`.

#### Memory and native processing

- **Window cleanup.** Weak references and repeatable cleanup release observers, readers and GLib callbacks, including during interrupted initialization. In the dedicated window test, PSS growth after warm-up fell from about 24 MiB to 64 KiB per 30 open/close cycles. All 300 windows in the extended run were released within their own cycle without forcing garbage collection.
- **Meters.** A replacement reader waits for the previous one to exit without blocking GTK. Results from stale routes are discarded. A test with a 350 ms shutdown delay confirmed that only one reader remained active. Capture continues to use `pw-record`.
- **Speaker tests.** The native module generates per-channel tones in C with strict floating-point arithmetic. Python retains route and cancellation checks. All 288,060 blocks compared with the reference during integration matched bit for bit.

#### Build and validation

- The Debian builder now reads `readelf` output in a fixed locale to identify dependencies on French systems. CI checks its test plan against Meson and offers an optional run on the Ubuntu development image.
- On Mint 27, the GTK4 suite grew from 547 to 649 tests per configuration. All four English/French and Noto Sans/DejaVu Sans combinations passed, along with four private PipeWire benches and ten distribution tests. The French catalog contains 1,182 messages.
- [GitHub Actions run 34](https://github.com/s3boun3t/Open-Blaster/actions/runs/52051909516) passed for commit `52cc8ff`, including package and source distribution checks. The `dependency-review` and `compatibility` jobs did not run on this push. The memory figures above cover window lifetime. Performance and memory measurements for the latest PipeWire reader fixes are still pending.

Hardware coverage remains partial on ZxR, AE-7 and standard AE-9. Ubuntu desktop and hardware checks remain open. See [installation](README.md#install-or-try) and [compatibility](README.md#compatibility).

### 0.1.0-alpha.3 · Release candidate

This version includes the changes from the unpublished alpha.2, as well as the subsequent AE-9, performance and build improvements.

#### For users

- **AE-9 support extended:** standard AE-9 (0071) now offers model-specific playback, input selection (ACM microphone, RCA line-in, optical input and What U Hear), DSP/SBX/Direct modes, DAC settings, speaker calibration, equalizer, Scout and microphone effects where the driver and route permit them.
- **Desktop integration:** headphone/speaker selection is centralized in the bottom playback bar; volume and source changes are synchronized with the confirmed desktop route. Explicitly routed streams remain separate. System notification sounds are filtered from the application list.
- **Interface:** improved layout, connector labels, adaptive vertical signal paths, channel meters (including 5.1), and more consistent resizing. Hardware details are grouped in Diagnostics. The light and dark themes and native GTK4 interface are retained.
- **Performance:** audio state monitoring reacts to events instead of continuously rebuilding the full state. Meter drawing and Scout animation have been optimized, with the aim of reducing unnecessary CPU/GPU work while preserving useful feedback.
- **AE-9 mode transitions:** when an open Direct stream uses a rate incompatible with DSP or SBX, the interface explains that a compatible stream is required. No automatic clock change is made without a separate confirmed request.
- **Installation:** Meson/Ninja is the single production build system. A native Debian package and reproducible source archive can be built. See [build and installation](BUILD.md).

#### For developers

- ALSA read-only observation uses a persistent handle with event-based control invalidation, metadata refresh, identity checks and periodic reconciliation. PipeWire uses differential graph monitoring with renewal on ambiguous records or loss of connection. Commands retain independent identity, route, admission and readback checks.
- The mandatory C PEQ engine uses generic double-precision computation, with fast math and floating-point contraction disabled. Its ABI and stage fingerprint are checked; no Python runtime fallback. The independent Python reference remains in tests. Existing presets and import/export are preserved.
- Native peak reduction and batched Cairo meter drawing preserve peak indicators, themes and six-channel mapping. Unchanged confirmed snapshots avoid redundant GTK widget updates. Scout retains its optimized animation cadence.
- Meson/Ninja builds the native library, translations, runtime and isolated test tree. Producer receipts bind inputs to outputs; package/source reconstruction and tamper/stale-build checks protect distribution integrity. Builds target generic CPUs, not the developer’s processor.
- Local qualification: 4 × 547 GTK4 tests on each of Mint 27 and Ubuntu 26.04.1 (isolated); Kit 51/51, manifest 18/18 and four private PipeWire benches. The packages built on Mint and Ubuntu matched byte for byte with matching tools. Remote CI is pending for this candidate.

#### Compatibility and known limitations

- AE-9 standard, AE-7 and ZxR have partial hardware qualification; not all controls and routes have been physically tested with this version. AE-9PE and the native Linux CA0132 driver are outside the supported scope. A compatible dedicated Sound Core3D driver is installed separately.
- GNOME and Xfce are desktop targets, not fully qualified environments. Ubuntu desktop and hardware qualification remain separate from isolated build tests. See [compatibility](README.md#compatibility).

### 0.1.0-alpha.2 · Unreleased

- The Sound Blaster AE-9 ACM keeps all six connector labels and their indicators separate in compact layouts with either Noto Sans or DejaVu Sans. Text wraps using the active font's metrics. Connection panels keep a stable height by moving detailed PCM information to Diagnostics.
- The playback signal path switches to a vertical layout when the visible area narrows. The horizontal path keeps its 100/52 px heights, and resizing preserves the animation phase.
- GTK tests wait for actual allocation, reflow, painted nodes and animation progress. The four regression cases passed under Ubuntu 26.04.1 LTS with DejaVu Sans in a virtual machine without network or audio devices.
- CI uses Node.js 24 actions (Checkout v7, Cache v6, Upload Artifact v7, Download Artifact v8 and Dependency Review v5). Dependabot groups GitHub Actions updates. It still runs the isolated full GTK suite with both fonts and all four private PipeWire benches. Meson/Ninja builds one verified stage and test root for the matrix. Source archive reconstruction and GitHub Actions qualification are tracked separately.
- For the amd64 package, use `sudo apt install ./open-blaster_0.1.0~alpha.2_amd64.deb` on a compatible system. See [installation and dependencies](BUILD.md). Ubuntu desktop and hardware coverage remain separate. Hardware validation covers the documented ZxR paths and selected AE-7 functions. The standard AE-9 has partial hardware validation of the analog master, mute and qualified capture paths. Further hardware qualification remains open.

### 0.1.0-alpha.1

- Native GTK4 port of SbAe9-SBC with a persistent playback bar, route and PCM observation, a per-stream mixer, meters and model-aware controls.
- ZxR stereo and optical paths and existing AE-7 stereo controls where the card, driver and route qualify. AE-9 observation and simulated meters with hardware writes disabled. See the [compatibility matrix](README.md#compatibility).
- English and French interface and documentation, a demo mode with a ZxR, AE-7 or AE-9 selector, and optional JSON reports. Local building of the audio transport and the French catalog is documented in [Build and test](BUILD.md).
- Source candidate with the official Open Blaster icon, user installation and removal scripts, a separate Debian build and an isolated CI workflow.

#### Installation

- From the source snapshot, run `./install.sh` without administrator privileges. Try `"$HOME/.local/bin/open-blaster" --demo` and use `./uninstall.sh` to remove that installation. See [prerequisites and user installation](BUILD.md#user-installation-and-removal).
- Install the amd64 package with `sudo apt install ./open-blaster_0.1.0~alpha.1_amd64.deb` on a compatible system. Run `open-blaster --version` to check the application version and `sudo apt remove open-blaster` to uninstall it. Install a compatible Sound Core3D driver separately for hardware use.

#### Validation and limits

- In a clean Ubuntu 26.04.1 LTS amd64 virtual machine, APT installed and removed the test package. The application version, French and English launches, and all three demo cards were checked as an ordinary user. A separate user install, upgrade and removal preserved the existing preferences. Ubuntu desktop integration and physical audio remain to be tested.
- On Linux Mint 27, the source candidate used for packaging validation passed 364 isolated GTK4 tests and four private PipeWire benches. Hardware tests cover the ZxR paths documented in the compatibility matrix and selected AE-7 features. AE-9 observations and meters were checked in simulation. Its hardware writes remain disabled. Driver, profile and routing determine which hardware controls are available.
- Use [GitHub Issues](https://github.com/s3boun3t/Open-Blaster/issues) for questions and bugs. Use the private channel for vulnerabilities once enabled. See [Contributing](CONTRIBUTING.md) and [Security](SECURITY.md).

## Français

### À paraître

- **SbAe9-Kit 0.9.3.** Les AE-7 et AE-9 exigent désormais un pilote Creative stable de la série 0.x à partir de 0.15.2. La ZxR exige un fork numéroté compatible et bénéficie seule de l’exception temporaire `0.15.1-zxr1`. Une version non confirmée bloque les écritures et les profils automatiques.
- **Sortie optique AE-7.** La sortie PCM 4 confirmée reste sélectionnable en lecture PCM Direct à 44,1 et 88,2 kHz. Le DSD natif bloque toujours sa sélection. Avec le pilote 0.15.2, la sortie optique peut rester muette après l’arrêt du DSD jusqu’au prochain démarrage d’une lecture PCM sur PCM 0. Relancer PCM 4 seul ne lève pas la sourdine.

- **Diagnostic.** Consultez la sortie confirmée de chaque application séparément de la sortie par défaut. Filtrez les changements et les liaisons non confirmées, puis copiez le rapport. Un journal PipeWire en mémoire suit les changements du graphe entre deux relevés.
- **ZxR.** La protection facultative du routage laisse jusqu’à 600 ms à la sortie stéréo attendue pour apparaître avant le choix de WirePlumber. Désactivée par défaut, elle demande une confirmation et prend effet au prochain démarrage de WirePlumber. Les destinations explicites et enregistrées restent prioritaires. La règle prend en charge WirePlumber 0.5 dès la version 0.5.13 et l’API 0.6. Pour mettre à jour une ancienne règle, décochez puis recochez l’option.
- **AE-7 et AE-9.** Le test des enceintes tient compte de la disposition confirmée des canaux. La page Lecture affiche le format et la fréquence de la sortie optique lorsque les relevés ALSA et PipeWire concordent.
- **AE-7.** La Vue d’ensemble indique l’état de la fiche à côté du nom de chaque prise. L’état reste inconnu pour les prises sans détection.
- **Horloge ZxR.** Auto peut rétablir le plafond autorisé de 96 kHz au retour en 2.1 ou 5.1. En RCA Direct, Auto peut libérer la fréquence forcée tout en conservant le quantum. L’affichage de l’horloge indique l’origine de chaque consigne.
- **Mélangeur.** Les autres flux indépendants dont la destination est confirmée continuent de s’actualiser pendant une commande de volume. Le déplacement d’un flux invalide les écritures en attente vers sa destination précédente.
- **Enregistrement.** Seules les entrées disponibles sur la carte détectée sont proposées. Sur AE-7, la prise micro et ligne partagée indique l’entrée sélectionnée par le pilote.
- **Lecture.** La disposition des enceintes suit le profil de sortie confirmé. Des libellés plus courts stabilisent la mise en page du mélangeur dès le premier affichage.

### 0.2.0-alpha.3

- **Commandes Son.** La fenêtre GTK4 autonome reste accessible avec `open-blaster --sound`. L’applet Cinnamon est reportée.
- **Lecture.** Le plan des enceintes anime les ondes selon le niveau mesuré sur chaque voie et indique la voie en cours de test. Le trajet du signal distingue une application inconnue, une sortie au repos et une sortie non confirmée.
- **Tests d’enceintes ZxR.** Tester les enceintes en stéréo analogique sur PCM 0 et RCA Direct sur PCM 1. Le test vérifie que le lecteur a consommé les blocs audio et distingue une interruption d’une sortie non confirmée au contrôle final.
- **Mélangeur ZxR.** Sélectionner ou désélectionner une entrée pour la mesure sans changer la source par défaut. Le volume et la sourdine de What U Hear et de l’entrée TOSLINK DBpro sont disponibles sur les trajets confirmés. TOSLINK exige une capture stéréo externe active. L’entrée RCA DBpro reste en lecture seule.
- **Interface.** Stabilisation des fiches du Mélangeur lors des changements de flux et amélioration de l’ancrage de la fenêtre. Réduction du coût de rendu du cadran Scout avec Cairo. Les lecteurs d’écran identifient les cibles de volume et de sourdine, la recherche dans l’aide et les champs PEQ du casque.
- **Fiabilité audio.** Arrêt du retour micro AE-9 activé par Open Blaster même si le tube du lecteur se rompt à la fermeture. Après une erreur d’attente, la fin de l’ancien lecteur de vumètre doit être confirmée avant son remplacement.
- **PipeWire.** La compilation, l’installation utilisateur et le lancement exigent la bibliothèque cliente 1.6.2 ou ultérieure.
- **Lecture ZxR.** Après une bascule DSP ↔ RCA Direct, Open Blaster vérifie que le lecteur a rejoint le PCM attendu. Si le lien manque, il signale que la reprise reste à confirmer. En RCA Direct, l’application libère le plafond de fréquence automatique qu’elle a elle-même appliqué et conserve le quantum.
- **Affichage.** En 2.1, l’animation du caisson suit l’activité stéréo sans mesure séparée. Les panneaux de Lecture, Enregistrement et Mélangeur bougent moins pendant les changements de profil. Les commandes de l’égaliseur et de X-Bass suivent la sortie active.
- **Diagnostic.** La page affiche le chemin et la version de l’application lancée et signale la présence simultanée d’une installation utilisateur et d’un paquet système.
- **Distribution.** Le banc PipeWire privé vérifie la reprise en stéréo. Les contrôles de livraison couvrent l’installation, la mise à niveau et le retrait du paquet Debian ainsi que les instructions de téléchargement dans les deux langues.

### 0.2.0-alpha.2

- **Pilotes Creative.** Sur AE-7 et AE-9, Open Blaster accepte le pilote 0.15.1 de 3xHelix et le fork 0.15.1-zxr1. Sur AE-7, les réglages de fréquence acceptent les versions stables 0.x à partir de 0.13.1. Sur AE-9 standard, les versions à partir de 0.15.0 utilisent le port ACP unique et la relecture ALSA de la sortie.
- **ZxR.** Le pilote 0.15.1 de 3xHelix ne prend pas encore en charge cette carte. Pour les pilotes à PCM séparés, Open Blaster exige au minimum 0.15.0-zxr5 et affiche ce seuil dans le bandeau si la version est trop ancienne. La carte, l’état DMA, les contrôles ALSA et la route restent à confirmer. Cette correction rétablit l’accès au volume et au vumètre S/PDIF sur le fork récent lorsque le flux stéréo est confirmé sur PCM 4.
- **Sortie optique DBpro.** Dans Lecture, les boutons Analogique et S/PDIF du bandeau gauche sélectionnent la sortie par défaut après confirmation. Le schéma suit le flux actif même si le lecteur reste lié à l’autre sortie. La page Encodeur indique le codec et la fréquence du flux optique confirmé. En passthrough AC-3 sur PCM 5, le volume et le vumètre PCM restent désactivés.
- **SbAe9-Kit 0.9.0.** Mise à jour du catalogue des cartes et des références d’enceintes AE-7.
- **Validation.** Les tests isolés sur Mint 27 couvrent les deux pilotes en simulation. La validation matérielle reste partielle, notamment pour le fork 0.15.1-zxr1 et le passthrough.

### 0.2.0-alpha.1

#### Nouveautés et corrections

- **ZxR en Direct.** Basculez entre enceintes RCA et casque ACM sur PCM 1 lorsque le pilote et le profil ACP installé exposent les deux ports. Le volume logiciel est commun. Sur ZxR5, un halo bleu signale une route active si le branchement est incertain. Le vert exige aussi une détection fiable.
- **Lecture et enregistrement.** Les nouveaux chemins du signal indiquent les applications, les formats et la route active. Sur ZxR, l’affichage distingue l’activité PCM de l’état SBX et confirme en vert les bascules SBX réussies. Le calibrage des enceintes s’adapte aux fenêtres étroites.
- **Fiabilité.** Les bascules en attente sont annulées si leur cible change. Les lecteurs des vumètres ne se chevauchent plus lors de changements rapides. La fermeture de la fenêtre libère ses observateurs. L’égaliseur gère la disparition de la carte.
- **Pilotes et audio.** Passage à SbAe9-Kit 0.8.3. Sur AE-9 standard avec le pilote 0.15.0, l’application vérifie la sortie sélectionnée par relecture ALSA. Sur ZxR5, elle contrôle les routes Direct et traitées et précise les indications 4.0 et 4.1. Le pilote dédié compatible et ses profils s’installent séparément.

#### Architecture et commandes audio

- **Séparation du moteur audio.** Les modules de `audio_core` distinguent la lecture ALSA, le décodage du graphe PipeWire, la vérification des cibles et les opérations sur les niveaux, les routes, les fréquences, les effets et les profils. Les calculs de gain et de balance et les simulations des trois cartes sont isolés. Entre les deux versions, `audio.py` passe de 5 864 à 1 205 lignes et conserve l’interface publique de `Snapshot`.
- **File de commandes.** `CommandController` regroupe les demandes de niveau successives, sérialise les écritures et traite les résultats tardifs. Un seul exécutant et un seul `AudioWriter` assurent les commandes. GTK gère les gestes, les confirmations et l’affichage. La comparaison avant et après extraction a reproduit la même séquence de 1 291 événements sur 21 scénarios.
- **Interface GTK4.** Meson compile les modèles XML du cadre, de la navigation, de la barre de lecture et du panneau partagé. Les pages Python réutilisent ces composants et conservent les liaisons dynamiques, les traductions et les règles propres à chaque carte.

#### Synchronisation et protections

- **Inventaire PipeWire.** Un client C en lecture seule suit le graphe et permet de relire la route avant une commande. Python garde le décodage et la décision d’autoriser l’écriture. L’application utilise `pw-dump` si l’accès natif est restreint ou si aucune connexion d’écriture compatible n’est ouverte sur le même socket.
- **Reconnexion.** Une réponse incomplète suspend la publication du graphe. Le lecteur attend jusqu’à trois secondes avant de fermer une connexion bloquée et de repartir d’un inventaire complet. Une réconciliation normale conserve la session, la balance et la maîtrise de l’horloge.
- **Bascules ZxR.** Un changement de cible pendant une confirmation ou en file invalide la demande. Après la commande, deux observations distinctes doivent concorder pour confirmer la route. Au retour sur PCM 0, l’application vérifie aussi le maître SBX, la disposition des enceintes et l’horloge. Une interruption arrête la séquence sans réessai ni restauration automatique.
- **Kit et ALSA.** La migration de SbAe9-Kit 0.7.2 à 0.8.3 via 0.8.1 et 0.8.2 corrige les données résiduelles IEC958. Si le tampon de lecture TLV est trop petit, le mixeur revérifie l’identité et les droits du contrôle avant un second essai avec 4 Kio. Le Kit cherche les outils du pilote sous les préfixes `ae-` puis `ae9-`.

#### Mémoire et calcul natif

- **Fermeture des fenêtres.** Des références faibles et un nettoyage qui supporte plusieurs appels libèrent les observateurs, les lecteurs et les rappels GLib, y compris si l’initialisation est interrompue. Sur le banc consacré à ce correctif, la hausse de mémoire PSS après chauffe est passée d’environ 24 Mio à 64 Kio par série de 30 ouvertures et fermetures. Les 300 fenêtres du test prolongé ont été libérées dans leur cycle, sans forcer le ramasse-miettes.
- **Vumètres.** Le remplacement d’un lecteur attend la fin du précédent sans bloquer GTK. Les résultats d’une ancienne route sont écartés. Le test avec une fermeture retardée de 350 ms a confirmé qu’un seul lecteur restait actif. La capture conserve `pw-record`.
- **Test des enceintes.** Le module natif génère le signal de chaque canal en C avec une arithmétique flottante stricte. Python conserve le contrôle de la route et de l’annulation. Les 288 060 blocs comparés à la référence lors de l’intégration étaient identiques bit à bit.

#### Compilation et validation

- Le constructeur Debian lit désormais la sortie de `readelf` dans une langue fixe pour identifier les dépendances même sur un poste francophone. La CI compare son plan de tests à celui de Meson et propose un essai facultatif sur l’image de développement Ubuntu.
- Sous Mint 27, la suite GTK4 passe de 547 à 649 tests par configuration. Les quatre combinaisons français/anglais et Noto Sans/DejaVu Sans ont réussi, ainsi que les quatre bancs PipeWire privés et les dix tests de distribution. Le catalogue français contient 1 182 messages.
- [GitHub Actions nº 34](https://github.com/s3boun3t/Open-Blaster/actions/runs/52051909516) a validé le commit `52cc8ff`, y compris le paquet et la distribution source. Les tâches `dependency-review` et `compatibility` n’ont pas été exécutées sur ce push. Les mesures de mémoire ci-dessus concernent le cycle de vie des fenêtres. Les performances et la mémoire du lecteur PipeWire après ses derniers correctifs restent à mesurer.

La validation matérielle reste partielle sur ZxR, AE-7 et AE-9 standard. Le bureau et le matériel sous Ubuntu restent à qualifier. Voir [installation](README.fr.md#installer-ou-essayer) et [compatibilité](README.fr.md#compatibilité).

### 0.1.0-alpha.3 · Candidat à la publication

Cette version inclut les changements de l’alpha 2, non publiée, ainsi que les améliorations ultérieures du support AE-9, des performances et de la compilation.

#### Pour les utilisateurs

- **Support AE-9 étendu :** l’AE-9 standard (0071) dispose désormais de réglages de lecture adaptés, des entrées micro ACM, ligne RCA, optique et What U Hear, des modes DSP/SBX/Direct, des réglages DAC, du calibrage des enceintes, de l’égaliseur, de Scout et des effets microphone selon le pilote et le trajet disponibles.
- **Intégration au bureau :** la sélection casque/enceintes est centralisée dans la barre inférieure ; le volume et les changements de source suivent la route confirmée du bureau. Les flux routés explicitement restent distincts. Les sons de notification système sont filtrés de la liste des applications.
- **Interface :** disposition, libellés de connectique, chemins du signal verticaux adaptatifs, vumètres (dont le 5.1) et redimensionnement améliorés. Les détails matériels sont regroupés dans Diagnostic. GTK4 natif et les thèmes clair/sombre sont conservés.
- **Performances :** l’observation des états audio réagit aux événements plutôt que de reconstruire en permanence l’état complet. Le dessin des vumètres et l’animation Scout ont été optimisés pour limiter le travail CPU/GPU inutile sans perdre les retours utiles.
- **Bascules de mode AE-9 :** si un flux Direct ouvert utilise une fréquence incompatible avec DSP ou SBX, l’interface indique qu’un flux compatible est nécessaire. Aucun changement automatique d’horloge sans demande confirmée séparément.
- **Installation :** Meson/Ninja devient l’unique chaîne de construction de production. Un paquet Debian natif et une archive source reproductible peuvent être construits. Voir [compilation et installation](BUILD.md#français).

#### Pour les développeurs

- L’observation ALSA en lecture seule utilise un descripteur persistant : invalidation des contrôles sur événement, actualisation des métadonnées, vérification d’identité et réconciliation périodique. PipeWire utilise une surveillance différentielle du graphe, avec renouvellement en cas d’ambiguïté ou de perte de connexion. Les écritures gardent leurs propres contrôles d’identité, de route, d’admission et de relecture.
- Le moteur PEQ obligatoire en C utilise des calculs génériques en double précision, sans fast math ni contraction des opérations flottantes. Son ABI et l’empreinte du stage sont contrôlées ; aucun repli Python à l’exécution. Le témoin Python indépendant demeure dans les tests. Les profils et l’import/export sont conservés.
- La réduction native des crêtes et le regroupement des tracés Cairo préservent les repères de crête, les thèmes et l’association des six canaux. Les états confirmés inchangés évitent des mises à jour GTK redondantes. Scout conserve sa cadence d’animation optimisée.
- Meson/Ninja construit la bibliothèque native, les traductions, le runtime et l’arbre de tests isolés. Les reçus de compilation lient les entrées aux produits ; la reconstruction du paquet et des sources ainsi que les contrôles d’altération et de péremption protègent la distribution. La compilation cible des CPU génériques, pas celui du développeur.
- Qualification locale : 4 × 547 tests GTK4 sur chacune des distributions Mint 27 et Ubuntu 26.04.1 (isolée), Kit 51/51, manifeste 18/18 et quatre bancs PipeWire privés. Les paquets construits sous Mint et Ubuntu sont identiques octet pour octet à outils identiques. La CI distante de ce candidat reste à effectuer.

#### Compatibilité et limites connues

- L’AE-9 standard, l’AE-7 et la ZxR disposent d’une qualification matérielle partielle ; tous les réglages et trajets n’ont pas été essayés physiquement avec cette version. L’AE-9PE et le pilote Linux natif CA0132 sont hors périmètre. Un pilote Sound Core3D dédié compatible s’installe séparément.
- GNOME et Xfce sont des environnements cibles, pas des environnements intégralement qualifiés. Le bureau et le matériel sous Ubuntu restent à qualifier séparément des tests de construction isolés. Voir la [compatibilité](README.fr.md#compatibilité).

### 0.1.0-alpha.2 · Non publiée

- Sur le module ACM de la Sound Blaster AE-9, les six libellés de prises et leurs repères restent distincts en largeur compacte avec Noto Sans et DejaVu Sans. Les retours à la ligne s’adaptent aux métriques de la police chargée. Les panneaux Connectique conservent leur hauteur, avec les détails PCM dans Diagnostic.
- Le chemin du signal de Lecture se replie à la verticale lorsque la largeur visible diminue. Le tracé horizontal conserve ses hauteurs de 100 et 52 px, et le redimensionnement préserve la phase de l’animation.
- Les tests GTK attendent l’allocation, le changement de disposition, les nœuds peints et l’avancement de l’animation. Les quatre cas de régression sont passés sous Ubuntu 26.04.1 LTS avec DejaVu Sans dans une VM sans réseau ni périphérique audio.
- La CI utilise les actions Node.js 24 Checkout v7, Cache v6, Upload Artifact v7, Download Artifact v8 et Dependency Review v5. Dependabot regroupe les mises à jour des actions GitHub. Elle exécute toujours la suite GTK4 isolée avec les deux polices et les quatre bancs PipeWire privés. Meson/Ninja produit un stage et une racine de tests vérifiés pour la matrice. La reconstruction de l’archive source et la qualification GitHub Actions sont suivies séparément.
- Pour installer le paquet amd64 sur un système compatible, utilisez `sudo apt install ./open-blaster_0.1.0~alpha.2_amd64.deb`. Voir [l’installation et les dépendances](BUILD.md#français). La qualification du bureau et du matériel sous Ubuntu reste distincte. Les essais matériels couvrent les trajets ZxR documentés et certaines fonctions de l’AE-7. L’AE-9 standard dispose d’une validation matérielle partielle du maître analogique, de la sourdine et des trajets de capture qualifiés. Les autres essais matériels restent ouverts.

### 0.1.0-alpha.1

- Portage natif GTK4 de SbAe9-SBC avec barre de lecture permanente, observation des routes et PCM, mixage par flux, vumètres et commandes adaptées au modèle.
- Parcours ZxR stéréo et optique et commandes stéréo AE-7 existantes lorsque la carte, le pilote et le trajet sont qualifiés. Observation de l’AE-9 et vumètres simulés avec écritures matérielles désarmées. Voir la [matrice de compatibilité](README.fr.md#compatibilité).
- Interface et documentation en français et en anglais, mode démonstration avec sélecteur ZxR, AE-7 ou AE-9, et relevés JSON à la demande. La [procédure de compilation et de test](BUILD.md#français) couvre le transport audio et le catalogue français.
- Candidat distribué sous forme de sources avec l’icône officielle d’Open Blaster, scripts d’installation et de désinstallation utilisateur, construction Debian séparée et workflow CI isolé.

#### Installation depuis les sources ou le paquet

- Depuis l’instantané source, lancez `./install.sh` sans droits administrateur. Essayez `"$HOME/.local/bin/open-blaster" --demo` et retirez cette installation avec `./uninstall.sh`. Consultez les [prérequis et l’installation utilisateur](BUILD.md#installation-et-désinstallation-utilisateur).
- Installez le paquet amd64 avec `sudo apt install ./open-blaster_0.1.0~alpha.1_amd64.deb` sur un système compatible. Vérifiez la version applicative avec `open-blaster --version` et désinstallez avec `sudo apt remove open-blaster`. Installez séparément un pilote Sound Core3D compatible pour utiliser une carte réelle.

#### Validation et limites

- Dans une machine virtuelle Ubuntu 26.04.1 LTS amd64 propre, APT a installé puis retiré le paquet d’essai. La version applicative, les lancements en français et en anglais et les trois cartes en démo ont été vérifiés avec un compte ordinaire. Une installation utilisateur distincte, sa mise à jour et son retrait ont conservé les préférences existantes. L’intégration au bureau et l’audio sur matériel restent à tester sous Ubuntu.
- Sous Linux Mint 27, le candidat source final du lot d’empaquetage a passé 364 tests GTK4 isolés et quatre bancs PipeWire privés. La validation matérielle porte sur les trajets ZxR documentés dans la matrice de compatibilité et certaines fonctions de l’AE-7. L’AE-9 est couverte en simulation et ses écritures matérielles sont désarmées. Le pilote, le profil et le routage déterminent les commandes matérielles disponibles.
- Utilisez [GitHub Issues](https://github.com/s3boun3t/Open-Blaster/issues) pour vos questions et les bugs. Utilisez le canal privé pour les vulnérabilités après son activation. Voir [Contribuer](CONTRIBUTING.md#français) et [Sécurité](SECURITY.md#français).
