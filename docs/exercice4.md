# Exercice 4 — performances et résilience

> Ce document est un relevé d'essais. Ne pas renseigner de chiffres estimés : compléter les cellules après exécution sur la machine cible.

## Environnement de mesure

- CPU / RAM hôte :
- Version Docker / Docker Compose :
- RAM attribuée à Docker :
- Version des images :
- Débit robot fixe :
- Débit maximal observé :
- Date et durée de l'essai :

## Mesures de référence

| Mesure | Avant optimisation | Après optimisation | Méthode / commande |
|---|---:|---:|---|
| Débit producteur (msg/s) | À mesurer | À mesurer | `src/bench_producteur.py` à compléter |
| Latence médiane producteur (ms) | À mesurer | À mesurer | Mesure monotone autour de `produce` + confirmation |
| Latence p99 producteur (ms) | À mesurer | À mesurer | Percentile 99 des latences confirmées |
| Lag `olist-ecrivain-csv-v1` | À mesurer | À mesurer | `kafka-consumer-groups.sh --describe` |
| Débit source / opérateurs Flink | À mesurer | À mesurer | Flink Web UI |
| Durée / taille checkpoints | À mesurer | À mesurer | Flink Web UI |
| Temps de réponse commande | À mesurer | À mesurer | Navigateur ou test HTTP |
| Fichiers en attente | À mesurer | À mesurer | `find donnees/entrantes -maxdepth 1 -name 'commande_*.csv' | wc -l` |

## Essais de panne

| Panne | Résultat observé | Durée de reprise | Perte / doublon constaté |
|---|---|---:|---|
| Arrêt TaskManager 2 min | À tester | À mesurer | À vérifier |
| Arrêt d'un broker | À tester | À mesurer | À vérifier |
| Arrêt de deux brokers | Les écritures avec RF=3 et min ISR=2 doivent être refusées si moins de deux répliques synchronisées restent disponibles. Confirmer sur le cluster. | À mesurer | À vérifier |

## Diagnostic

| Goulot | Indicateur qui le prouve | Mesure avant | Action | Mesure après | Compromis |
|---|---|---:|---|---:|---|
| Boutique / Kafka / ecrivain-csv / Flink / PostgreSQL | À mesurer | À mesurer | À compléter | À mesurer | À compléter |

## Huit bonnes pratiques

À compléter uniquement à partir des mesures précédentes : chaque pratique doit citer une mesure avant/après réellement relevée.
