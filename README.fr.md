# Open Blaster

[English](README.md) · [Compilation et tests](BUILD.md#français) · [Contribuer](CONTRIBUTING.md#français) · [Sécurité](SECURITY.md#français) · [Feuille de route](ROADMAP.md#français) · [Notes de version](CHANGELOG.md#français)

Open Blaster est un gestionnaire audio libre pour les cartes Creative Sound Blaster sous Linux. Il reprend la logique éprouvée de [SbAe9-SBC](https://github.com/3xHelix/SbAe9-SBC) et de [SbAe9-Kit](https://github.com/3xHelix/SbAe9-Kit), avec une interface GTK4 native et des adaptations pour le bureau Linux.

**0.2.0-alpha.3** · [Téléchargements](#installer-ou-essayer) · [Notes de version](CHANGELOG.md#020-alpha3-1)

## Notre vision

- Une interface audio native, claire et réactive, conçue en priorité pour Cinnamon, avec GNOME et Xfce comme autres cibles GTK. Les thèmes clair et sombre d’Open Blaster sont conservés. GTK4 reste notre choix, sans dépendance à Libadwaita ni Libadapta.
- Un fonctionnement cohérent avec le bureau : sélectionner casque ou enceintes, régler le volume et utiliser les effets sans avoir à jongler entre les outils. Les flux explicitement routés conservent leur destination.
- Des commandes fiables et adaptées à chaque carte : l’interface distingue les réglages demandés de ceux effectivement confirmés par le pilote. Un panneau peut rester visible mais inactif si la fonction n’est pas disponible.
- Une application légère : Python et GTK4 pour l’interface et la coordination, C pour le transport audio, l’inventaire PipeWire, les tests des enceintes, la réduction des crêtes et le calcul des courbes de l’égaliseur paramétrique. La compilation Meson/Ninja reste générique et reproductible.

## Fonctionnalités

Sur ZxR, Open Blaster vérifie la reprise de la lecture après une bascule entre DSP et RCA Direct. Le mélangeur permet de régler le volume et la sourdine de What U Hear et de l’entrée optique DBpro sur les trajets confirmés.

- Vue d’ensemble de la carte, de la connectique, des niveaux en direct et des applications qui jouent du son.
- Lecture : casque ou enceintes, configurations stéréo et multicanales selon le modèle, réglages audio, calibration et test des voies disponibles. Les ondes du plan des enceintes suivent les niveaux mesurés par voie.
- Enregistrement : sélection des entrées, niveaux, vumètres et effets microphone selon les capacités de la carte.
- Mélangeur : volumes et sourdines des applications et des trajets confirmés. Les sons système identifiés comme notifications ne sont pas affichés comme applications de lecture.
- Égaliseur, effets SBX, Scout Mode et encodeur optique selon le pilote et le mode actif. Les réglages non disponibles sont désarmés.
- Diagnostic, mode démonstration sans accès au matériel, interface française et anglaise, thèmes clair et sombre. Voir les [notes de la version 0.2.0-alpha.3](CHANGELOG.md#020-alpha3-1).

## Captures d’écran

Mode démonstration isolé, sans accès à la carte ni au bureau réel.

<a href="assets/screenshots/overview.png"><img src="assets/screenshots/overview.png" alt="Vue d’ensemble" width="30%"></a>
<a href="assets/screenshots/mixer.png"><img src="assets/screenshots/mixer.png" alt="Mélangeur" width="30%"></a>
<a href="assets/screenshots/sbx.png"><img src="assets/screenshots/sbx.png" alt="Effets SBX" width="30%"></a>

## Compatibilité

Linux Mint 27 Cinnamon est le bureau de référence. Ubuntu 26.04 LTS est également ciblé. Les tests isolés ne couvrent pas le bureau ni le matériel sous Ubuntu. La validation matérielle des trois cartes reste partielle.

| Carte | Lecture et mélangeur | Capture et vumètres | Traitement et limites |
| --- | --- | --- | --- |
| **Sound Blaster ZxR** | **Essais matériels.** Les parcours analogiques Enceintes et casque ACM sur PCM 0, RCA Direct stéréo sur PCM 1 et S/PDIF PCM stéréo sur PCM 4 ont été exercés au fil des séances matérielles. L’optique et les dernières corrections de bascule de profil disposent aussi d’essais isolés. | Le micro ACM et What U Hear ont été exercés. La mesure exige un trajet identifié. Les entrées DBpro, le multicanal, le passthrough et la lecture via l’encodeur restent à qualifier séparément. | Les bascules entre DSP ou SBX sur PCM 0 et Direct sur PCM 1 et certains effets sont couverts sur matériel ou en isolation selon l’opération. Les effets et dispositions d’enceintes dépendent du pilote et du profil. |
| **Sound Blaster AE-7** | **Validation matérielle partielle.** Le maître analogique stéréo, la sourdine et les commandes de mixage par flux ont été essayés sous Cinnamon. | Certains gains et sourdines d’entrée ont été testés sur la session réelle. Les vumètres de lecture et de capture disposent aussi de tests isolés. | Les transitions DSP, SBX et Direct disposent de régressions. La validation se limite aux trajets et réglages essayés. |
| **Sound Blaster AE-9** | **Validation partielle.** Sur l’AE-9 standard 0071, le maître analogique et la sourdine ont été essayés sur Cinnamon dans les profils stéréo et 5.1 qualifiés. La stabilisation de la version 0.1.0-alpha.3 a aussi exercé les bascules casque/enceintes, la synchronisation du volume dans les deux sens et les trois modes à 48 kHz sur le témoin matériel M6E. | Les chemins de capture PCM 0 et PCM 3 et le moniteur analogique ont fait l’objet d’observations sur la carte. Les autres trajets et états sont couverts par des tests isolés selon leur périmètre. | Les commandes exigent une identité et un trajet qualifiés. La validation matérielle des autres réglages, du multicanal à l’écoute et des transitions reste à poursuivre. L’AE-9PE est hors périmètre. |
| **Autres modèles** | Aucune commande prise en charge pour cette alpha. | Aucune qualification. | Voir la [feuille de route](ROADMAP.md#français). |

Les AE-7 et AE-9 exigent le pilote Creative stable de 3xHelix, série 0.x à partir de 0.15.2. La ZxR exige un fork ZxR numéroté fondé sur la version 0.15.2 ou ultérieure de cette série. Seule la ZxR accepte temporairement `0.15.1-zxr1`. Le module, l’identité PCI, l’état DMA et la réponse de la carte doivent aussi être confirmés. Une version inconnue, une préversion ou un pilote incompatible bloquent les écritures et les profils automatiques. Le pilote natif CA0132 et l’AE-5 sont exclus.

Sur AE-7, la lecture PCM en Direct à 44,1 ou 88,2 kHz peut coexister avec un flux optique PCM 4 confirmé. Le DSD64 natif bloque toujours la sélection optique. Sur AE-9, le retour microphone et la commande commune de volume du micro via ACP restent à qualifier avec le pilote 0.15.2.

En Direct sur ZxR, le casque ACM et les enceintes RCA partagent le volume logiciel. Leur sélection exige un profil ACP exposant les deux ports. Un halo bleu indique une route active sans certitude sur le branchement. Un pilote Sound Core3D compatible, les contrôles ALSA exposés et une route PipeWire/WirePlumber concordante déterminent les fonctions disponibles. Le pilote s’installe séparément. Le pilote Linux natif CA0132 est hors périmètre. Les essais matériels historiques ne constituent pas une qualification complète de ce candidat. Sur l’AE-9, DSP et SBX nécessitent un PCM compatible à 48 ou 96 kHz. Un PCM ouvert à 44,1 kHz en Direct peut devoir être libéré et rouvert avant confirmation du traitement. Toute modification d’horloge exige une demande confirmée séparément.

Sur la ZxR, les tests d’enceintes sont disponibles en stéréo analogique sur PCM 0 et RCA Direct sur PCM 1. Le volume et la sourdine de What U Hear et de l’entrée TOSLINK DBpro sont accessibles lorsque leur trajet est confirmé. Pour TOSLINK, une application externe doit capturer le signal en stéréo. L’entrée RCA DBpro reste en lecture seule.

## Installer ou essayer

[open-blaster_0.2.0.alpha.3_amd64.deb](https://github.com/s3boun3t/Open-Blaster/releases/download/v0.2.0-alpha.3/open-blaster_0.2.0.alpha.3_amd64.deb) · [SHA256SUMS](https://github.com/s3boun3t/Open-Blaster/releases/download/v0.2.0-alpha.3/SHA256SUMS)

Téléchargez les deux fichiers publiés dans le même dossier. Sur un système compatible amd64, vérifiez l’empreinte du paquet avant de l’installer.

```sh
grep -F "  open-blaster_0.2.0.alpha.3_amd64.deb" SHA256SUMS | sha256sum --check &&
  sudo apt install ./open-blaster_0.2.0.alpha.3_amd64.deb
open-blaster --version
open-blaster --demo
```

Le pilote Sound Core3D compatible s’installe séparément. La démo ne nécessite aucune carte. Pour retirer le paquet, utilisez `sudo apt remove open-blaster`.

**Diagnostic** indique le chemin et la version de l’application lancée et signale la coexistence des installations utilisateur et système. Consultez les [étapes de migration](BUILD.md#changer-de-mode-dinstallation) avant de changer de mode. Les deux installateurs préservent les préférences et laissent les fichiers de l’autre en place.

### Construire depuis les sources

Construisez avec Meson ≥ 1.10 et ninja-build. Utilisez Python système 3.14 ou ultérieur avec PyGObject, les typelibs GTK4, Pillow, les liaisons Cairo et libasound. La bibliothèque cliente PipeWire doit être en version 1.6.2 ou ultérieure. Les outils clients PipeWire (`pw-dump`, `pw-config`, `pw-record`) et WirePlumber (`wpctl`) servent à l’observation et à la mesure. Voir les [instructions de compilation](BUILD.md#français) pour le transport C, le catalogue français et les tests.

```sh
CC=gcc meson setup work/meson-release --wrap-mode=nodownload
meson compile -C work/meson-release
./open-blaster --version
./open-blaster --demo
./open-blaster --demo --releve
./open-blaster
```

Le lanceur du checkout vérifie le stage release avant démarrage. Utilisez `OPENBLASTER_BUILD_DIR` pour sélectionner un autre build Meson. `--version` donne la version applicative sans carte ni affichage. Les informations de diagnostic distinguent la version applicative de celle du module chargé. `--releve` produit du JSON sans ouvrir de fenêtre. `--debug` active les journaux de diagnostic détaillés. Le module natif contient le moteur PEQ obligatoire en double précision. S’il est absent, altéré ou incompatible, reconstruisez le stage vérifié ou réinstallez le paquet complet. Le français et l’anglais sont disponibles dans Paramètres. Le changement de langue prend effet au prochain lancement. Certains noms observés et messages de diagnostic conservent leur texte source.

`--demo` démarre sur une AE-9 simulée. Dans **Paramètres → Carte et routage → Carte simulée**, choisissez ZxR, AE-7 ou AE-9 pour mettre à jour toute l’interface immédiatement. Le choix reste actif jusqu’à la fermeture de la fenêtre. La démo laisse intacts le matériel audio, la session audio et les préférences enregistrées. `--demo --releve` décrit toujours le scénario initial AE-9.

Utilisez les [scripts d’installation et de désinstallation utilisateur](BUILD.md#installation-et-désinstallation-utilisateur) pour installer sans droits administrateur. La [construction Debian](BUILD.md#paquet-debian) produit un `.deb` natif hors de l’instantané source.

### Commandes Son autonomes

Lancez `open-blaster --sound` pour ouvrir la fenêtre GTK4 ou `open-blaster --sound --demo` pour une simulation. Si vous avez testé l’applet Cinnamon, retirez Open Blaster du tableau de bord dans **Applets** avec **−** avant la mise à jour.

## Commandes et signalements

- L’interface distingue la sortie par défaut, la destination réelle des flux et le PCM observé sur la carte. Les flux épinglés conservent leur route. Une identité incertaine ou la présence de plusieurs cartes Creative désarme les commandes matérielles.
- DSP utilise le trajet traité avec le maître SBX arrêté. SBX active les effets pris en charge. Direct contourne les traitements qui nécessitent le DSP. Le mode demandé peut différer du mode confirmé par relecture.
- Vérifiez la portée de chaque confirmation. La fréquence et le quantum peuvent affecter **tout le graphe PipeWire**. Une demande en attente peut être refusée si la cible ou la propriété du réglage change. Une route ambiguë laisse les commandes associées désarmées.
- Contactez le mainteneur via [GitHub Issues](https://github.com/s3boun3t/Open-Blaster/issues) pour vos questions et les bugs. Pour un bug, partez d’une reproduction simulée et ne partagez que des extraits expurgés des relevés réels. Voir les [éléments à fournir](CONTRIBUTING.md#poser-une-question-ou-signaler-un-bug).
- Utilisez le [canal privé de signalement des vulnérabilités](SECURITY.md#français) lorsque le mainteneur l’aura activé pour le dépôt.

[GPL-2.0-only](LICENSE) · [Sources et crédits](THIRD_PARTY_NOTICES.md)
