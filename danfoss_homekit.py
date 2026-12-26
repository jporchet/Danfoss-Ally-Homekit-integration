#!/usr/bin/env python3
"""Pont HomeKit pour thermostats Danfoss Ally / Icon2 (API cloud officielle).

Reprend l'authentification et les conventions de danfoss_heating.py :
  - identifiants DANFOSS_API_KEY / DANFOSS_API_SECRET ou ~/.danfoss_env
  - lecture via GET /ally/devices puis GET /ally/devices/{id}/status
  - temperatures en dixiemes de degre

Installation :
    pip install "HAP-python[QRCode]" requests

Lancement :
    python3 danfoss_homekit.py

Puis dans l'app Maison : Ajouter un accessoire > scanner le QR code affiche
(ou PIN 123-45-678). Sur Synology / Docker : reseau "host" (mDNS requis).
"""
import asyncio
import base64
import logging
import os
import signal
import sys
import time

import requests
from pyhap.accessory import Accessory, Bridge
from pyhap.accessory_driver import AccessoryDriver
from pyhap.const import CATEGORY_THERMOSTAT

BASE_URL = "https://api.danfoss.com"
TOKEN_URL = f"{BASE_URL}/oauth2/token"
DEVICES_URL = f"{BASE_URL}/ally/devices"

CODE_CURRENT = "temp_current"
CODE_TARGET = "temp_set"
# Consigne effective selon le mode Ally : mode -> code de la consigne du mode
# (seul "leaving_home" est confirme par vos donnees ; les autres noms de mode
# sont des hypotheses, avec repli sur temp_set si le mode est inconnu)
MODE_SETTING = {
    "at_home": "at_home_setting",
    "leaving_home": "leaving_home_setting",
    "pause": "pause_setting",
    "holiday": "holiday_setting",
    "manual": "manual_mode_fast",
}


def target_code(st):
    code = MODE_SETTING.get(str(st.get("mode", "")).lower())
    return code if code and isinstance(st.get(code), (int, float)) else CODE_TARGET
# Codes d'humidite possibles selon l'appareil (le premier present est utilise)
HUMIDITY_CODES = ("humidity_value", "humidity", "relative_humidity")


def find_humidity_code(st):
    for code in HUMIDITY_CODES:
        if isinstance(st.get(code), (int, float)) and not isinstance(st.get(code), bool):
            return code
    return None
POLL_SECONDS = 120          # 1 appel /status par appareil a chaque cycle
MIN_T, MAX_T = 5.0, 35.0
PORT = 51826
STATE_FILE = "danfoss_homekit.state"

log = logging.getLogger("danfoss-homekit")


def load_credentials():
    def clean(v):
        # enleve espaces, retours chariot (\r) et guillemets parasites
        return v.strip().strip('"').strip("'").strip() if v else v

    key = clean(os.environ.get("DANFOSS_API_KEY"))
    secret = clean(os.environ.get("DANFOSS_API_SECRET"))
    if key and secret:
        return key, secret
    path = os.path.expanduser("~/.danfoss_env")
    if os.path.exists(path):
        vals = {}
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    vals[k.strip()] = v.strip().strip('"').strip("'")
        key, secret = vals.get("DANFOSS_API_KEY"), vals.get("DANFOSS_API_SECRET")
        if key and secret:
            return key, secret
    sys.exit("Identifiants manquants : DANFOSS_API_KEY / DANFOSS_API_SECRET "
             "ou ~/.danfoss_env.")


class DanfossClient:
    def __init__(self, key, secret):
        self.key, self.secret = key, secret
        self.token = None

    def _auth(self):
        creds = base64.b64encode(f"{self.key}:{self.secret}".encode()).decode()
        r = requests.post(
            TOKEN_URL, timeout=30,
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "Accept": "application/json",
                     "Authorization": f"Basic {creds}"},
            data={"grant_type": "client_credentials"},
        )
        r.raise_for_status()
        self.token = r.json()["access_token"]

    def _request(self, method, url, retries=3, **kw):
        if not self.token:
            self._auth()
        reauthed = False
        last = None
        for attempt in range(retries):
            try:
                r = requests.request(
                    method, url, timeout=30,
                    headers={"Accept": "application/json",
                             "Authorization": f"Bearer {self.token}"},
                    **kw)
                if r.status_code == 401 and not reauthed:
                    self._auth()           # jeton expire
                    reauthed = True
                    continue
                if r.status_code in (429, 500, 502, 503, 504):
                    raise requests.HTTPError(f"HTTP {r.status_code}", response=r)
                r.raise_for_status()
                return r.json() if r.content else {}
            except requests.RequestException as e:
                last = e
                if attempt < retries - 1:
                    wait = 2 ** attempt * 2
                    resp = getattr(e, "response", None)
                    if resp is not None and resp.status_code == 429:
                        # limite de requetes : on attend plus longtemps
                        try:
                            wait = max(wait, int(resp.headers.get("Retry-After", 0)))
                        except ValueError:
                            pass
                        wait = max(wait, 20)
                    time.sleep(wait)
        raise last

    def devices(self):
        return self._request("GET", DEVICES_URL).get("result", [])

    def status(self, dev_id):
        items = self._request("GET", f"{DEVICES_URL}/{dev_id}/status").get("result", [])
        return {i["code"]: i.get("value") for i in items if i.get("code")}

    def set_target(self, dev_id, celsius, code=CODE_TARGET):
        body = {"commands": [{"code": code, "value": int(round(celsius * 10))}]}
        self._request("POST", f"{DEVICES_URL}/{dev_id}/commands", json=body)


class Thermostat(Accessory):
    category = CATEGORY_THERMOSTAT

    def __init__(self, driver, name, dev_id, client, hum_code=None):
        super().__init__(driver, name)
        self.dev_id, self.client = dev_id, client
        self.hum_code = hum_code
        self.target_code = CODE_TARGET

        extra = ["CurrentRelativeHumidity"] if hum_code else None
        serv = self.add_preload_service("Thermostat", chars=extra)
        self.c_hum = (serv.get_characteristic("CurrentRelativeHumidity")
                      if hum_code else None)
        self.c_cur = serv.get_characteristic("CurrentTemperature")
        self.c_tgt = serv.get_characteristic("TargetTemperature")
        self.c_state = serv.get_characteristic("CurrentHeatingCoolingState")
        c_mode = serv.get_characteristic("TargetHeatingCoolingState")

        self.c_cur.override_properties(
            properties={"minValue": -20, "maxValue": 60, "minStep": 0.1})
        self.c_tgt.override_properties(
            properties={"minValue": MIN_T, "maxValue": MAX_T, "minStep": 0.5})
        # Seul "Chauffage" est expose : le planning reste gere par Danfoss
        c_mode.override_properties(valid_values={"Heat": 1})
        c_mode.set_value(1)
        self.c_state.override_properties(valid_values={"Off": 0, "Heat": 1})
        self.c_tgt.setter_callback = self._on_target

    def _on_target(self, value):
        self.driver.add_job(self._push, round(value * 2) / 2)

    def _push(self, value):
        try:
            self.client.set_target(self.dev_id, value, self.target_code)
            log.info("%s : consigne (%s) -> %.1f",
                     self.display_name, self.target_code, value)
        except Exception:
            log.exception("Echec envoi consigne pour %s", self.display_name)

    def refresh(self, st):
        self.target_code = target_code(st)
        cur, tgt = st.get(CODE_CURRENT), st.get(self.target_code)
        if self.c_hum is not None:
            hum = st.get(self.hum_code)
            if isinstance(hum, (int, float)) and not isinstance(hum, bool):
                if hum > 100:      # au cas ou l'API renverrait des dixiemes de %
                    hum = hum / 10
                self.c_hum.set_value(min(max(float(hum), 0.0), 100.0))
        if isinstance(cur, (int, float)):
            self.c_cur.set_value(cur / 10)
        if isinstance(tgt, (int, float)):
            self.c_tgt.set_value(min(max(tgt / 10, MIN_T), MAX_T))
        out = st.get("output_status")
        if out is not None:
            # "active" = en chauffe, "inactive" = au repos
            self.c_state.set_value(1 if str(out).lower() == "active" else 0)
        elif isinstance(cur, (int, float)) and isinstance(tgt, (int, float)):
            # Repli si output_status est absent : piece sous la consigne
            self.c_state.set_value(1 if cur < tgt - 3 else 0)


class DanfossBridge(Bridge):
    def __init__(self, driver, name, client):
        super().__init__(driver, name)
        self.client = client
        self.by_id = {}

    def add_thermostat(self, dev_id, acc):
        self.by_id[dev_id] = acc
        self.add_accessory(acc)

    def _poll(self):
        out = {}
        for dev_id in self.by_id:
            try:
                out[dev_id] = self.client.status(dev_id)
                time.sleep(1)  # espace les appels pour menager la limite de l'API
            except Exception:
                log.exception("Echec lecture %s", dev_id)
        return out

    @Accessory.run_at_interval(POLL_SECONDS)
    async def run(self):
        data = await asyncio.get_running_loop().run_in_executor(None, self._poll)
        for dev_id, st in data.items():
            self.by_id[dev_id].refresh(st)


def main():
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    key, secret = load_credentials()
    client = DanfossClient(key, secret)

    driver = AccessoryDriver(port=PORT, persist_file=STATE_FILE)
    bridge = DanfossBridge(driver, "Danfoss", client)

    devices = sorted(client.devices(), key=lambda d: str(d.get("id")))
    for dev in devices:
        dev_id = dev.get("id")
        name = str(dev.get("name") or dev_id)
        if "gateway" in name.lower():
            continue  # la passerelle n'a pas de mesures (HTTP 500)
        time.sleep(1.5)  # espace les appels au demarrage (limite de l'API)
        try:
            st = client.status(dev_id)
        except Exception:
            log.exception("Appareil ignore (statut illisible) : %s", name)
            continue
        if CODE_CURRENT not in st:
            log.info("Appareil ignore (pas de %s) : %s", CODE_CURRENT, name)
            continue
        hum_code = find_humidity_code(st)
        log.info("Thermostat detecte : %s (%s) humidite : %s",
                 name, dev_id, hum_code or "non disponible")
        acc = Thermostat(driver, name[:60], dev_id, client, hum_code)
        acc.refresh(st)
        bridge.add_thermostat(dev_id, acc)

    if not bridge.by_id:
        log.error("Aucun thermostat exploitable (limite de requetes ?). "
                  "Nouvelle tentative dans 5 minutes.")
        time.sleep(300)  # evite une boucle de redemarrages qui aggrave le blocage
        sys.exit(1)

    driver.add_accessory(accessory=bridge)
    signal.signal(signal.SIGTERM, driver.signal_handler)
    driver.start()


if __name__ == "__main__":
    main()
