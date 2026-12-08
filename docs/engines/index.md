# Référence des outils

Chaque moteur intégré dispose d'une fiche (voir le [modèle](template.md)).

## Intégré

| Outil | Worker | Rôle | Fiche |
|---|---|---|---|
| GNU `sha256sum` (`integrity_check`) | `worker-core` | Vérification d'intégrité des preuves, **pas un parseur** | [integrity_check](integrity_check.md) |
| py7zr, pyzipper, zipfile, tarfile, libmagic (`ingest`) | `worker-ingest` | Identification et extraction sûre des archives, inventaire, **pas un parseur** | [ingest](ingest.md) |
| Plaso / log2timeline 20261027 (`plaso`) | `worker-plaso` | Timeline : stockage `.plaso`, exports JSONL et CSV | [plaso](plaso.md) |

## Moteurs forensic prévus

!!! info "Moteurs pas encore intégrés"
    Les moteurs ci-dessous sont déclarés dans `config/engines.yaml` au niveau `planned` :
    aucun adaptateur, aucune image, aucun test réel. Leur présence ne signifie pas qu'ils
    fonctionnent. Un profil qui les cite produit un job `partial` si l'inventaire contient des
    artefacts qu'ils auraient traités, et le plan d'exécution indique « engine disabled » ;
    sinon ils sont `not_applicable`. Aucun traitement de remplacement n'est inventé
    (ADR-0014).

| Moteur | Worker prévu | Phase | État |
|---|---|---|---|
| MFTECmd, PECmd, EvtxECmd, AmcacheParser, RECmd | `worker-specialized` | 4 | planned |
| Hayabusa, Chainsaw | `worker-specialized` | 4 | planned |
| forensic-webhistory | `worker-webhistory` | 4 | planned |
| Volatility 2.6 | `worker-volatility2` | 5 | planned |
| Volatility 3 | `worker-volatility3` | 5 | planned |

LECmd, JLECmd, SBECmd, SrumECmd et RegRipper seront évalués en Phase 4, selon les besoins
démontrés.
