# Danfoss-Ally-Homekit-integration
Integation de thermostat Danfoss Icon2 a Homekit a travers la brdige Danfoss Ally.
# danfoss_homekit : pont HomeKit pour thermostats Danfoss Ally / Icon2

Ce script expose dans l'app Maison d'Apple les thermostats Danfoss Icon2 connectés à une passerelle Danfoss Ally. Il interroge l'API cloud officielle de Danfoss et crée un pont HomeKit avec un thermostat par pièce. Il est écrit en Python avec la bibliothèque [HAP-python](https://github.com/ikalchev/HAP-python).

## Ce que HomeKit affiche

| Information | Source API Danfoss | Remarque |
|---|---|---|
| Température mesurée | `temp_current` | Pas de 0,1 °C. L'app Maison arrondit l'affichage à 0,5 °C, les automatisations utilisent la valeur exacte. |
| Consigne | Selon le mode en cours (voir plus bas) | Modifiable depuis HomeKit, par pas de 0,5 °C, entre 5 et 35 °C. |
| État « chauffage en cours » | `output_status` | `active` = en chauffe, `inactive` = au repos. |
| Humidité | `humidity_value` | Seulement si le thermostat la mesure. |

Un seul mode HomeKit est exposé : « Chauffage ». Le planning (présent, absent, pause, vacances) reste géré par Danfoss. Le script ne change pas le mode.

## Prérequis

- Des thermostats Danfoss Icon2 reliés à une passerelle Danfoss Ally, visibles dans l'app Danfoss Ally.
- Une clé et un secret API, créés sur [developer.danfoss.com](https://developer.danfoss.com).
- Une machine toujours allumée sur le même réseau local que l'iPhone, avec Docker (par exemple un NAS Synology) ou Python 3.
- Un hub HomeKit (Apple TV ou HomePod) pour l'accès à distance et les automatisations.

## Fichiers

| Fichier | Rôle |
|---|---|
| `danfoss_homekit.py` | Le pont. |
| `Dockerfile` | Image Python avec HAP-python et requests. |
| `docker-compose.yml` | Conteneur en réseau « host », avec les identifiants et le dossier `data`. |
| `.env` | Clé et secret API (à créer, ne jamais partager). |
| `data/` | Contient `danfoss_homekit.state`, l'appairage HomeKit (créé au premier lancement). |

## Configuration des identifiants

Le script lit les identifiants dans cet ordre :

1. les variables d'environnement `DANFOSS_API_KEY` et `DANFOSS_API_SECRET` ;
2. sinon le fichier `~/.danfoss_env`.

Avec Docker Compose, créez un fichier `.env` à côté de `docker-compose.yml` :

```
DANFOSS_API_KEY=votre_cle
DANFOSS_API_SECRET=votre_secret
```

Écrivez les valeurs sans guillemets et sans espace autour du `=`. Le script retire les espaces et les guillemets parasites, mais mieux vaut un fichier propre. Protégez-le avec `chmod 600 .env`.

## Déploiement avec Docker (Synology)

1. Créez un dossier, par exemple `/volume1/docker/danfoss_homekit`, et placez-y `danfoss_homekit.py`, `Dockerfile`, `docker-compose.yml` et `.env`.
2. Créez le dossier de données (Docker ne le crée pas sur Synology) :
   ```
   mkdir -p /volume1/docker/danfoss_homekit/data
   ```
3. Construisez et démarrez le conteneur :
   ```
   cd /volume1/docker/danfoss_homekit
   sudo docker compose up -d --build
   ```
4. Ouvrez le journal :
   ```
   sudo docker logs --tail 50 danfoss-homekit
   ```
   Il doit afficher « Thermostat detecte » pour chaque pièce, puis un code d'appairage.

Le réseau « host » est obligatoire : HomeKit découvre le pont par mDNS (multicast). Le port 51826 doit être libre, et l'iPhone doit être sur le même réseau local que le NAS (pas de réseau invité ni de VLAN séparé).

## Ajouter le pont dans l'app Maison

1. Dans l'app Maison : « Ajouter un accessoire », puis « Plus d'options » (ou « Je n'ai pas de code »).
2. Choisissez « Danfoss ».
3. Saisissez le code affiché dans le journal, au format `123-45-678`.

Le code est généré aléatoirement quand le fichier d'appairage est neuf. Il reste le même tant que `data/danfoss_homekit.state` existe. Le QR code du journal de Container Manager est difficile à scanner : la saisie manuelle est plus fiable.

Attribuez ensuite chaque thermostat à sa pièce dans l'app Maison.

## Fonctionnement

### Consigne selon le mode

Chaque thermostat Ally a un mode en cours (`mode`) et une consigne par mode. La valeur `temp_set` ne suit pas le mode : elle peut afficher 21 °C alors que la pièce vise 18 °C. Le script lit donc la consigne du mode en cours :

| `mode` | Consigne lue et écrite |
|---|---|
| `at_home` | `at_home_setting` |
| `leaving_home` | `leaving_home_setting` |
| `pause` | `pause_setting` |
| `holiday` | `holiday_setting` |
| `manual` | `manual_mode_fast` |

Si le mode n'est pas reconnu, le script revient à `temp_set`.

Une consigne modifiée depuis HomeKit change la consigne du mode en cours, de façon durable. Par exemple, en mode `leaving_home`, vous modifiez `leaving_home_setting`, et la nouvelle valeur s'applique à toutes les périodes d'absence.

### Interrogation de l'API

- Au démarrage, une lecture par appareil, espacée de 1,5 seconde.
- Ensuite, une lecture toutes les 120 secondes, avec 1 seconde entre deux appareils.
- La passerelle est ignorée, ainsi que tout appareil qui ne renvoie pas `temp_current` (le contrôleur Icon2 lui-même, par exemple).
- Les températures arrivent en dixièmes de degré et sont converties.
- En cas d'erreur 401, le jeton est renouvelé une fois. En cas d'erreur 429, 500, 502, 503 ou 504, le script réessaie deux fois, avec au moins 20 secondes d'attente pour une erreur 429.
- Si aucun thermostat n'est trouvé au démarrage, le script attend 5 minutes avant de s'arrêter, pour éviter une boucle de redémarrages qui aggraverait le blocage de l'API.

### Paramètres modifiables

Ils se trouvent en haut de `danfoss_homekit.py` :

| Constante | Valeur | Rôle |
|---|---|---|
| `POLL_SECONDS` | 120 | Intervalle entre deux lectures. |
| `MIN_T`, `MAX_T` | 5,0 et 35,0 | Bornes de la consigne dans HomeKit. |
| `PORT` | 51826 | Port HomeKit du pont. |
| `STATE_FILE` | `danfoss_homekit.state` | Fichier d'appairage. |
| `MODE_SETTING` | voir plus haut | Correspondance mode, consigne. |
| `HUMIDITY_CODES` | `humidity_value`, … | Codes d'humidité essayés, dans l'ordre. |

## Mettre à jour le script

Le script est copié dans l'image Docker au moment de la construction. Un simple redémarrage garde l'ancienne version.

1. Remplacez `danfoss_homekit.py` dans le dossier du projet.
2. Reconstruisez et recréez le conteneur :
   ```
   cd /volume1/docker/danfoss_homekit
   sudo docker compose build --no-cache
   sudo docker compose up -d --force-recreate
   ```
3. Vérifiez la version en cours, par exemple avec un mot présent uniquement dans la nouvelle version :
   ```
   sudo docker exec danfoss-homekit grep -c MODE_SETTING /app/danfoss_homekit.py
   ```
   Un résultat de 1 ou plus confirme la nouvelle version. Avec 0, c'est l'ancienne.

Choisissez une seule méthode de gestion, SSH ou Container Manager. En alternant, vous risquez un conflit de nom de conteneur ou une image ancienne qui reste utilisée. Dans ce cas, supprimez le conteneur avec `sudo docker rm -f danfoss-homekit`, puis relancez la commande de l'étape 2.

## Sauvegarde

Sauvegardez le dossier `data` (avec Hyper Backup, par exemple). Il contient l'appairage HomeKit. Sans lui, il faut retirer et rajouter le pont, et refaire les pièces et les automatisations.

## Dépannage

| Symptôme | Cause probable et remède |
|---|---|
| `Bind mount failed ... does not exist` | Le dossier `data` n'existe pas : `mkdir -p .../data`. |
| `permission denied ... docker.sock` | Sur Synology, ajoutez `sudo` devant les commandes Docker. |
| `container name "/danfoss-homekit" is already in use` | Un autre conteneur porte déjà ce nom : `sudo docker rm -f danfoss-homekit`, puis recréez-le. |
| Erreur 401 au démarrage | Clé ou secret refusés. Vérifiez le `.env` (`cat -A .env` ne doit montrer ni `^M` ni guillemets) et comparez avec vos identifiants sur le portail Danfoss. Testez-les avec curl hors Docker. |
| Erreurs 429 dans le journal | Limite de requêtes de l'API. Attendez 10 à 15 minutes sans relancer le conteneur ni la collecte. Quelques échecs par heure sont normaux et sans gravité. |
| Le démarrage prend plusieurs minutes | Les erreurs 429 retardent les lectures. Attendez que le journal affiche « Thermostat detecte » pour chaque pièce. |
| Le pont n'apparaît pas dans l'app Maison | Le réseau « host » est-il activé ? L'iPhone est-il sur le même réseau que le NAS ? Fermez et rouvrez l'app Maison. |
| Le pont affiche « Ne répond pas » après un redémarrage | Attendez une à deux minutes. Si cela dure, regardez le journal. |
| L'app Maison affiche 20,5 au lieu de 20,3 | C'est un arrondi d'affichage de l'app. Une app tierce comme Eve montre la valeur exacte. |
| Une tuile refuse de changer de pièce | Défaut côté app Maison, pas côté script. Si rien n'y fait, retirez le pont, supprimez `data/danfoss_homekit.state` **après avoir arrêté le conteneur** (`sudo docker compose stop`), puis redémarrez et ajoutez à nouveau le pont. |

## Limites connues

- **Documentation Danfoss** : les codes d'état (`mode`, `*_setting`, `output_status`, …) ne sont pas tous documentés officiellement. Ceux de ce script viennent de l'observation des appareils.
- **Écriture des consignes** : le script envoie `POST /ally/devices/{id}/commands`. Vérifiez dans l'app Danfoss que la valeur change bien, pour chacun des cinq modes.
- **Identifiants HomeKit** : les accessoires sont numérotés dans l'ordre de leur ajout au démarrage. À ma connaissance, si un thermostat est ignoré au démarrage (erreur 429), les suivants changent de numéro, ce qui peut mélanger les pièces. Avant d'ajouter le pont, vérifiez que le journal liste toutes les pièces.
- **Mode** : le script ne lit ni ne change le mode (présent, absent, pause, vacances).
- **Chauffage au sol** : l'état « en chauffe » peut rester actif longtemps après un changement de consigne. C'est le comportement normal de ce type de chauffage.

## Sécurité

- Le fichier `.env` contient vos identifiants API. Ne le partagez pas et ne le collez pas dans une conversation.
- Si un identifiant a été exposé, régénérez la clé et le secret sur le portail Danfoss, puis mettez-les à jour dans `.env` et dans tout autre script qui les utilise.
- Le pont n'a aucune authentification en dehors du code d'appairage HomeKit. Gardez-le sur votre réseau local.
