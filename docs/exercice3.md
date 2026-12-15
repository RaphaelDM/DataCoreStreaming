# Exercice 3 — conception du temps réel

## Décisions

| Indicateur | Traitement | Justification |
|---|---|---|
| Commandes enrichies (état, segment, coordonnées) | Kafka + Flink | Information utile immédiatement pour le fil des commandes et la carte. |
| Commandes/minute, CA et panier moyen par état/segment | Fenêtre Flink d'une minute | L'agrégation minute donne une fraîcheur adaptée au pilotage opérationnel sans recalculer l'historique. |
| Commandes de montant supérieur à 1 000 R$ | Alerte Flink | Seuil pédagogique explicite, à remplacer par un seuil statistique validé sur l'historique. |
| RFM, tendances mensuelles, segmentation globale | PostgreSQL + Airflow | Ces indicateurs dépendent d'un historique consolidé et n'exigent pas une mise à jour à chaque événement. |

## Contrat événementiel

Chaque événement de commande contient `event_id`, `event_type`, `schema_version` et `event_time` UTC. La clé Kafka est `order_id`, ce qui conserve l'ordre des événements d'une commande dans une partition. Le topic de commandes a six partitions, une rétention de sept jours et une réplication de trois. Les messages invalides du consommateur CSV sont isolés dans `olist.commandes.dlq`.

Les événements ne contiennent ni adresse électronique, ni nom, ni mot de passe, ni adresse postale complète. Ils contiennent les identifiants techniques, l'état et le code postal nécessaires à l'enrichissement. Le cluster du TP n'a ni authentification ni ACL : ne pas exposer ces données sur un réseau non fiable.

## Fraîcheur et compromis

Le watermark est fixé à 30 secondes : il tolère les événements retardés de courte durée sans retarder excessivement l'affichage. Les fenêtres sont calculées sur `event_time`, et non sur l'heure de traitement. Un événement arrivant après la fermeture de sa fenêtre peut ne pas modifier l'agrégat déjà émis ; ce compromis doit être observé pendant le test des événements vieux de cinq minutes et de trente secondes.

Le cache JDBC est configuré à cinq minutes et 10 000 lignes. Il réduit la pression sur PostgreSQL, au prix d'une éventuelle obsolescence temporaire du segment ou de la géolocalisation. La position est recherchée d'abord par `customer_id` dans `public.client_geo`, puis par code postal dans `public.geo_code_postal` pour les nouveaux comptes boutique ; un client sans historique reçoit le segment `nouveau_client` jusqu'à sa segmentation batch. Pour le TP, cette durée est un compromis initial à mesurer, pas une valeur universellement optimale.

## Comparaison des technologies

- **Flink** : traitement continu, état géré, event time, watermarks, checkpoints et connecteurs. Adapté aux jointures de consultation et aux agrégations avec état ; demande une exploitation dédiée.
- **Kafka Streams** : bibliothèque intégrée à une application, traitement événementiel et état local adossé à Kafka. Déploiement souvent plus léger que Flink, mais l'application porte davantage la responsabilité de l'exploitation.
- **Spark Structured Streaming** : API déclarative intégrée à l'écosystème Spark, micro-batch par défaut selon le mode et les sources/sinks. Puissant pour unifier batch et streaming, mais souvent plus lourd pour un flux transactionnel à faible latence.
- **Consommateur Python simple** : facile à comprendre et à adapter, mais l'état, les reprises, les fenêtres, les jointures, la tolérance aux pannes et le parallélisme doivent être construits et testés explicitement.

## Limites de validation

La route SSE du dashboard, l'affichage des topics Flink dans le navigateur, les mesures de latence et les essais de panne doivent être validés en exécution. Le code SQL ne prouve pas à lui seul que le navigateur affiche les résultats en direct.
