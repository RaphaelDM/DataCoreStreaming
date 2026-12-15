# Plan de mise en production Kafka — à finaliser avec les mesures du TP

## Architecture cible

- Trois brokers minimum répartis sur trois hôtes / zones de panne distinctes ; ne pas placer les trois copies sur le même serveur en production.
- Réplication 3, `min.insync.replicas=2`, producteurs `acks=all` et idempotence.
- Topics séparés par domaine et niveau de criticité ; partitions dimensionnées à partir du débit mesuré, pas choisies arbitrairement.
- Rétention initiale du topic de commandes : 7 jours dans le TP ; à valider selon capacité de rejeu et budget disque.
- Flink avec checkpoints sur un stockage durable partagé et supervisé.

## Dimensionnement à calculer

Pour chaque période, mesurer à partir des fichiers Olist le nombre d'événements/jour, puis calculer :

`volume_disque = événements_par_jour × taille_moyenne_message × jours_de_rétention × facteur_de_réplication`

Ajouter une marge pour les index, segments, pics de trafic et rééquilibrages. La taille moyenne doit être mesurée sur les événements JSON réellement publiés, et non déduite de la taille des CSV.

## Sécurité

- TLS entre clients et brokers.
- SASL/SCRAM ou OAuth selon l'annuaire retenu.
- ACL minimales par topic et groupe consommateur.
- Comptes techniques distincts pour la boutique, Flink, le consommateur CSV et l'interface d'administration.
- Secrets gérés par un coffre ou les secrets Docker/Kubernetes ; aucun secret dans Git.
- Filtrage des données personnelles dans les événements et contrôle de la durée de conservation.

## Supervision

Surveiller disponibilité des brokers, ISR, under-replicated partitions, débit, latence, lag par groupe, espace disque, GC, état et checkpoints Flink, watermark, backpressure, erreurs DLQ, nombre de fichiers en attente et temps de bout en bout.

## Valeurs à ne pas inventer

Le volume/jour normal, le pic du Black Friday 2017, la taille moyenne du message, le débit maximal, les latences et le volume disque final doivent être calculés ou mesurés. Les renseigner après exécution des scripts et des tests de charge.
