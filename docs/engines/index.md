# Référence des outils

Chaque moteur intégré dispose d'une fiche (voir le [modèle](template.md)).

!!! info "Aucun moteur intégré"
    En Phase 0, aucun moteur n'est intégré. Les moteurs déclarés dans
    `config/engines.yaml` sont au niveau `planned` : aucun adaptateur, aucune image, aucun
    test réel. Leur présence ne signifie pas qu'ils fonctionnent.

| Moteur | Worker prévu | Phase | État |
|---|---|---|---|
| Plaso / log2timeline | `worker-plaso` | 3 | planned |
| MFTECmd, PECmd, EvtxECmd, AmcacheParser, RECmd | `worker-specialized` | 4 | planned |
| Hayabusa, Chainsaw | `worker-specialized` | 4 | planned |
| forensic-webhistory | `worker-webhistory` | 4 | planned |
| Volatility 2.6 | `worker-volatility2` | 5 | planned |
| Volatility 3 | `worker-volatility3` | 5 | planned |

LECmd, JLECmd, SBECmd, SrumECmd et RegRipper seront évalués en Phase 4, selon les besoins
démontrés.
