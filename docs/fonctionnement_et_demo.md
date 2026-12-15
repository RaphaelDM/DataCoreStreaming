# Fonctionnement de la chaîne et scénario de démo

État : fin de la demi-journée 3 (boutique + Airflow). Kafka et Flink (journée 4) ne sont pas encore en place.

Légende : `[MANUEL]` = une personne le lance · `[AUTO]` = se déclenche tout seul

---

## 1. Schéma des flux : qui déclenche quoi

```
════════════════════ UNE FOIS, AU DÉMARRAGE DU PROJET ════════════════════

 [MANUEL] docker compose up -d --build
            → postgres, jupyter, boutique, airflow (+ airflow-init-db)

 [MANUEL] chargement initial des données Olist (depuis jupyter)
            src/pipeline.py      CSV Olist → bronze → silver → gold (fichiers parquet)
            src/chargement.py    parquet → PostgreSQL + modèle en étoile
            src/clustering.py    entraîne le modèle v1 → segments des 95 000 clients

 [MANUEL] DAG olist_verification   (bouton ▶ dans Airflow)
            vérifie qu'Airflow voit la base, le code, le modèle, les dossiers

 [MANUEL] activer les DAG dans Airflow (interrupteur à gauche de chaque DAG)


════════════════════ EN CONTINU : LA VIE D'UNE COMMANDE ════════════════════

 [MANUEL] un client (ou le robot) commande sur la boutique
            │
            ▼
 ┌─────────────────────── BOUTIQUE  localhost:8000 ───────────────────────┐
 │ • ligne dans boutique.orders, statut « processing »                    │
 │ • fichier CSV dans donnees/entrantes/                                  │
 │ → le client voit « en cours de traitement » dans Mon compte            │
 └───────────────────────────────┬────────────────────────────────────────┘
                                 │
                                 │ [AUTO] toutes les 2 minutes
                                 ▼
 ┌──────────────────── DAG olist_ingestion_commandes ─────────────────────┐
 │ lit les CSV → nettoie → charge dans silver → range le fichier          │
 │ → le client voit « approuvée »                                         │
 └───────────────────────────────┬────────────────────────────────────────┘
                                 │
                                 │ [AUTO] dès qu'un fichier est traité
                                 │        (asset « silver_commandes »)
                                 ▼
 ┌──────────────────── DAG olist_indicateurs_segments ────────────────────┐
 │ indicateurs du client → modèle en étoile → segment → heure de MAJ      │
 │ → la commande est sur le dashboard admin, le client a un segment       │
 └────────────────────────────────────────────────────────────────────────┘
                     ▲                                   │
                     │ utilise le modèle actif           │ lit
                     │                                   ▼
 ┌──────────── DAG olist_reentrainement ───────┐   ┌──── DASHBOARD ADMIN ────┐
 │ [AUTO] chaque semaine  ou  [MANUEL] ▶        │   │ localhost:8000/admin    │
 │ refait le modèle, ne le publie que s'il est  │   │ 20 dernières commandes  │
 │ meilleur et stable                           │   │ heure de MAJ, segments  │
 └──────────────────────────────────────────────┘   └─────────────────────────┘

 ┌──────────────────────── DAG olist_qualite ─────────────────────────────┐
 │ [AUTO] toutes les 10 minutes (ou [MANUEL] ▶)                           │
 │ 7 contrôles sur les données et les fichiers → rouge si un problème     │
 └────────────────────────────────────────────────────────────────────────┘
```

### Récapitulatif des déclenchements

| Quoi | Déclenchement | Fréquence |
|---|---|---|
| Chargement initial (`pipeline.py`, `chargement.py`, `clustering.py`) | MANUEL | une fois |
| `olist_verification` | MANUEL | une fois, pour tester l'installation |
| Commande sur la boutique | MANUEL (client ou robot) | à chaque achat |
| `olist_ingestion_commandes` | AUTO (horaire) | toutes les 2 min |
| `olist_indicateurs_segments` | AUTO (asset, juste après l'ingestion) | quand de nouvelles commandes sont chargées |
| `olist_qualite` | AUTO (horaire) | toutes les 10 min |
| `olist_reentrainement` | AUTO (horaire) ou MANUEL | chaque semaine ; à la main pendant le TP |
| Seuil des rejets (`qualite_seuil_rejets_heure`) | MANUEL (Admin › Variables) | quand on veut le changer |

⚠ Ne pas relancer `src/chargement.py` une fois la boutique en route : il recrée silver depuis l'historique et efface les commandes déjà ingérées.

---

## 2. Chaque job en mode simple

### `olist_verification` : le test de l'installation
- **Rôle** : vérifier qu'Airflow est bien branché.
- **Ce qu'il fait** : il teste la connexion à la base, l'import de notre code, le chargement du modèle et l'accès aux dossiers.
- **Résultat** : 4 tâches vertes = l'installation est bonne. On ne s'en sert plus ensuite.

### `olist_ingestion_commandes` : le ramasseur de commandes
- **Rôle** : faire entrer les commandes de la boutique dans la base.
- **Ce qu'il fait** :
  1. il liste les CSV qui attendent dans `donnees/entrantes/` ;
  2. pour chaque fichier, une tâche le lit, le nettoie avec les mêmes règles que l'historique et le charge dans silver, tout ou rien ;
  3. le fichier part dans `traitees/`, ou dans `rejetees/` avec la raison ;
  4. un compte rendu est écrit (fichiers traités et rejetés, lignes, durée).
- **Résultat** : la commande est en base, le client la voit « approuvée ».

### `olist_indicateurs_segments` : la mise à jour de l'analyse
- **Rôle** : mettre à jour tout ce qui dépend des nouvelles commandes, pour les seuls clients concernés.
- **Ce qu'il fait** :
  1. il calcule les indicateurs des clients qui viennent de commander (nombre de commandes, montant, récence…) ;
  2. il ajoute leurs ventes dans le modèle en étoile : d'abord les dimensions, puis les faits ;
  3. il donne un segment à ces clients avec le modèle actif, sans réentraîner ;
  4. il met à jour l'heure affichée en haut du dashboard.
- **Résultat** : la commande est sur le dashboard, le client a un segment.

### `olist_reentrainement` : la mise à jour du modèle
- **Rôle** : refaire le modèle de segmentation, qui vieillit.
- **Ce qu'il fait** :
  1. il entraîne un nouveau modèle avec le même nombre de segments ;
  2. il le compare à l'actuel : est-il meilleur, et combien de clients changeraient de segment ?
  3. s'il est meilleur et que moins de 30 % des clients changent, il est publié ; sinon on garde l'ancien et une alerte est écrite.
- **Résultat** : une ligne de plus dans `gold.historique_modeles`, et éventuellement un nouveau modèle actif.

### `olist_qualite` : le contrôleur
- **Rôle** : prévenir quand quelque chose cloche.
- **Ce qu'il fait** : il lance 7 contrôles en parallèle :
  - commandes sans article ;
  - montants négatifs ;
  - clients sans position ;
  - paiements différents du total des articles ;
  - fichier bloqué dans `entrantes/` depuis plus de 10 min ;
  - trop de fichiers rejetés sur la dernière heure ;
  - modèle en étoile incohérent.
- **Résultat** : vert si tout va bien, rouge sur le contrôle en défaut. Les mesures sont gardées dans `public.journal_qualite`.

---

## 3. Scénario de démo (5 minutes)

### Avant la soutenance (préparation)
- [ ] `docker compose up -d`, et tous les services sont démarrés.
- [ ] Dans Airflow (http://localhost:8081), `olist_ingestion_commandes`, `olist_indicateurs_segments` et `olist_qualite` sont **activés**, et le dernier passage de qualité est vert.
- [ ] `donnees/entrantes/` est vide.
- [ ] Quatre onglets ouverts :
  - ① la boutique, http://localhost:8000 ;
  - ② l'admin, http://localhost:8000/admin/connexion (déjà connecté) ;
  - ③ Airflow, liste des DAG ;
  - ④ Airflow, menu **Assets**.
- [ ] Une adresse e-mail neuve prête pour l'inscription.

### Le déroulé en schéma

```
 temps     ÉCRAN                         CE QU'ON MONTRE / CE QU'ON DIT
 ─────     ─────                         ──────────────────────────────
 0:00      ① boutique        inscription d'un nouveau client
                             « mot de passe haché, ville et État vérifiés »
   │
 0:45      ① boutique        catalogue → 2 produits au panier → paiement par carte
                             en 3 fois → « Commander »
   │
 1:15      ① Mon compte      la commande est « en cours de traitement »
                             « la boutique a seulement écrit un CSV,
                               elle ne touche pas aux tables d'analyse »
   │
 1:30      ③ Airflow         olist_ingestion_commandes : passage toutes les 2 min
                             → une tâche par fichier, verte
   │         (attente : 0 à 2 min, on explique le schéma de la partie 1)
   │
 ~3:00     ④ Assets          l'ingestion a mis à jour l'asset
                             → olist_indicateurs_segments démarre tout seul
   │
 ~3:30     ① Mon compte      la commande est « approuvée »
   │
 ~3:45     ② admin           dashboard : la commande dans les 20 dernières,
                             l'heure de mise à jour vient de changer
   │
 ~4:15     ② admin           Clients : le nouveau client a un segment
   │
 ~4:30     ③ Airflow         olist_qualite vert ; dire en une phrase : délai mesuré
                             70 s en moyenne, dont 73 % d'attente du passage
 5:00      fin               « le direct (moins d'une seconde) arrive avec
                               Kafka et Flink en journée 4 »
```

### Le déroulé en étapes

1. **Inscription** (onglet ①) : créer un compte client avec une ville brésilienne et son État.
   - À dire : mot de passe haché en Argon2, ville et État vérifiés, session dans un cookie signé.
2. **Commande** (onglet ①) : ajouter 2 produits au panier, choisir la carte en 3 fois, puis « Commander ».
   - À dire : la boutique écrit un fichier CSV dans `entrantes/`, de façon atomique (nom temporaire puis renommage).
3. **Statut provisoire** (onglet ①, Mon compte) : la commande affiche « en cours de traitement ».
   - À dire : la commande n'est pas encore dans silver, donc la boutique affiche son propre statut.
4. **Ingestion** (onglet ③) : ouvrir `olist_ingestion_commandes` et montrer la dernière exécution, avec une tâche `traiter_fichier` par fichier.
   - À dire : passage toutes les 2 min, mêmes règles de nettoyage que l'historique, chargement tout ou rien, sans doublon.
   - Pendant l'attente (0 à 2 min) : montrer le schéma de la partie 1.
5. **Déclenchement par l'asset** (onglet ④) : montrer le lien entre l'ingestion et `olist_indicateurs_segments`, puis l'exécution de type « asset triggered ».
   - À dire : pas d'horaire, il se lance dès que de nouvelles commandes sont chargées.
6. **Statut réel** (onglet ①, recharger Mon compte) : la commande est « approuvée ».
7. **Dashboard** (onglet ②, recharger) : la commande est dans les 20 dernières, et l'heure de mise à jour en haut de page vient de changer.
8. **Segment** (onglet ②, Clients) : le nouveau client a un segment.
   - À dire : calculé avec le modèle actif, sans réentraîner ; si le segment change un jour, l'historique est gardé.
9. **Qualité** (onglet ③) : `olist_qualite` est vert.
   - À dire : 7 contrôles toutes les 10 min ; une panne d'ingestion de 15 min a été détectée pendant nos tests.
10. **Conclusion** : 70 s en moyenne entre le clic et le dashboard, dont 51 s d'attente du passage planifié. Le direct arrive avec Kafka et Flink.

### Plan B si quelque chose bloque
- **La commande reste « en cours de traitement » plus de 3 min** :
  - vérifier que `olist_ingestion_commandes` est activé ;
  - le lancer à la main avec ▶.
- **Le dashboard n'affiche pas la commande** : lancer `olist_indicateurs_segments` à la main avec ▶. Il rattrape tout ce qui manque.
- **Pas le temps d'attendre** : lancer l'ingestion à la main avec ▶ juste après le clic « Commander ». Tout s'enchaîne en environ 30 s.
- **Pour montrer le réentraînement** : ▶ sur `olist_reentrainement`. Dans la vue Graph, une seule des branches `publier` ou `garder_ancien` est verte. Le log de `choisir` donne la raison.
