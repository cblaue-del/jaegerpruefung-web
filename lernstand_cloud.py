#!/usr/bin/env python3
"""Online-Speicher für den persönlichen Lernstand (Supabase / PostgREST).

Wird nur von der Web-Version genutzt. Es werden nur zwei kleine Tabellen
angesprochen (siehe supabase_einrichtung.sql):

  lern_benutzer   Benutzername, PIN-Hash (mit Salt), Fehlversuche, Sperre
  lern_stand      pro Benutzer und Frage ein Lernstand-Datensatz

Der Zugriff erfolgt ausschließlich vom Server der App aus mit dem geheimen
Schlüssel ('Secret key' bzw. alter 'service_role key'), der in den Streamlit-
Secrets steht – nie im Repository und nie im Browser. Die Tabellen sind per
Row Level Security für den öffentlichen Schlüssel gesperrt.

Es wird nur 'requests' benötigt (bei Streamlit ohnehin installiert).
"""
import hashlib
import hmac
import os
import re
from datetime import datetime, timedelta, timezone

import requests

TABELLE_BENUTZER = "lern_benutzer"
TABELLE_STAND = "lern_stand"

MAX_FEHLVERSUCHE = 5
SPERRE_MINUTEN = 10
PBKDF2_RUNDEN = 200_000
NAME_MUSTER = re.compile(r"^[a-z0-9_.-]{3,24}$")
PIN_MIN, PIN_MAX = 4, 64
SEITE = 1000

LOGIN_GENERISCH = "Benutzername oder PIN ist falsch."


class CloudFehler(Exception):
    """Technisches Problem (Verbindung, Serverfehler). Text ist anzeigbar."""


class LoginFehler(Exception):
    """Fehler des Benutzers (falscher PIN, Name vergeben …). Text ist anzeigbar."""


def normalisiere_name(name):
    n = (name or "").strip().lower()
    if not NAME_MUSTER.match(n):
        raise LoginFehler(
            "Der Benutzername muss 3–24 Zeichen lang sein und darf nur Buchstaben "
            "(ohne Umlaute), Ziffern sowie _ - . enthalten."
        )
    return n


def pruefe_pin(pin):
    if not isinstance(pin, str) or not (PIN_MIN <= len(pin) <= PIN_MAX):
        raise LoginFehler(f"Der PIN muss mindestens {PIN_MIN} Zeichen lang sein.")
    return pin


def _hash(pin, salt_hex):
    return hashlib.pbkdf2_hmac(
        "sha256", pin.encode("utf-8"), bytes.fromhex(salt_hex), PBKDF2_RUNDEN
    ).hex()


def _parse_zeit(text):
    if not text:
        return None
    try:
        z = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return z if z.tzinfo else z.replace(tzinfo=timezone.utc)


class SupabaseLernstand:
    def __init__(self, url, key, session=None, timeout=10, jetzt=None):
        self.basis = url.rstrip("/") + "/rest/v1"
        self.session = session or requests.Session()
        self.timeout = timeout
        self.jetzt = jetzt or (lambda: datetime.now(timezone.utc))
        self.header = {"apikey": key, "Content-Type": "application/json"}
        # Neue Schlüssel (sb_secret_...) gehören NUR in den apikey-Header; alte
        # JWT-Schlüssel (service_role) zusätzlich als Bearer-Token.
        if not key.startswith("sb_"):
            self.header["Authorization"] = f"Bearer {key}"

    # ------------------------------------------------------------ HTTP
    def _anfrage(self, methode, tabelle, params=None, daten=None, prefer=None, ok=(200, 201, 204)):
        header = dict(self.header)
        if prefer:
            header["Prefer"] = prefer
        try:
            r = self.session.request(
                methode, f"{self.basis}/{tabelle}", params=params, json=daten,
                headers=header, timeout=self.timeout,
            )
        except requests.RequestException as e:
            raise CloudFehler("Der Online-Speicher ist gerade nicht erreichbar.") from e
        if r.status_code not in ok:
            raise CloudFehler(f"Der Online-Speicher meldet einen Fehler ({r.status_code}).")
        return r

    # ------------------------------------------------------- Benutzer
    def _benutzer_holen(self, name):
        r = self._anfrage(
            "GET", TABELLE_BENUTZER,
            params={"name": f"eq.{name}", "select": "name,pin_salt,pin_hash,versuche,gesperrt_bis"},
        )
        zeilen = r.json()
        return zeilen[0] if zeilen else None

    def registrieren(self, name, pin):
        name = normalisiere_name(name)
        pruefe_pin(pin)
        salt = os.urandom(16).hex()
        r = self._anfrage(
            "POST", TABELLE_BENUTZER,
            daten={"name": name, "pin_salt": salt, "pin_hash": _hash(pin, salt)},
            prefer="return=minimal", ok=(200, 201, 204, 409),
        )
        if r.status_code == 409:
            raise LoginFehler("Dieser Benutzername ist schon vergeben. Bitte wähle einen anderen.")
        return name

    def anmelden(self, name, pin):
        try:
            name = normalisiere_name(name)
        except LoginFehler:
            raise LoginFehler(LOGIN_GENERISCH)
        u = self._benutzer_holen(name)
        if u is None:
            raise LoginFehler(LOGIN_GENERISCH)

        jetzt = self.jetzt()
        gesperrt_bis = _parse_zeit(u.get("gesperrt_bis"))
        if gesperrt_bis and gesperrt_bis > jetzt:
            minuten = int((gesperrt_bis - jetzt).total_seconds() // 60) + 1
            raise LoginFehler(
                f"Zu viele Fehlversuche. Bitte in etwa {minuten} Minute(n) erneut versuchen."
            )

        if not isinstance(pin, str) or not hmac.compare_digest(
            _hash(pin, u["pin_salt"]), u["pin_hash"]
        ):
            versuche = int(u.get("versuche") or 0) + 1
            if versuche >= MAX_FEHLVERSUCHE:
                aenderung = {
                    "versuche": 0,
                    "gesperrt_bis": (jetzt + timedelta(minutes=SPERRE_MINUTEN)).isoformat(),
                }
            else:
                aenderung = {"versuche": versuche}
            self._anfrage(
                "PATCH", TABELLE_BENUTZER, params={"name": f"eq.{name}"},
                daten=aenderung, prefer="return=minimal",
            )
            raise LoginFehler(LOGIN_GENERISCH)

        if u.get("versuche") or u.get("gesperrt_bis"):
            self._anfrage(
                "PATCH", TABELLE_BENUTZER, params={"name": f"eq.{name}"},
                daten={"versuche": 0, "gesperrt_bis": None}, prefer="return=minimal",
            )
        return name

    def konto_loeschen(self, name, pin):
        """Löscht Benutzer und Lernstand (PIN zur Bestätigung nötig)."""
        name = self.anmelden(name, pin)
        self._anfrage(
            "DELETE", TABELLE_BENUTZER, params={"name": f"eq.{name}"}, prefer="return=minimal"
        )

    # -------------------------------------------------------- Lernstand
    def laden(self, name):
        """Gibt {frage_key: Lernstand-Datensatz} des Benutzers zurück."""
        ergebnis, offset = {}, 0
        while offset < 20000:
            r = self._anfrage(
                "GET", TABELLE_STAND,
                params={
                    "benutzer": f"eq.{name}",
                    "select": "frage_key,gezeigt,richtig,serie,zuletzt_falsch,zuletzt",
                    "order": "frage_key", "limit": SEITE, "offset": offset,
                },
            )
            zeilen = r.json()
            for z in zeilen:
                ergebnis[z["frage_key"]] = {
                    "gezeigt": int(z["gezeigt"]), "richtig": int(z["richtig"]),
                    "serie": int(z["serie"]), "zuletzt_falsch": int(z["zuletzt_falsch"]),
                    "zuletzt": z.get("zuletzt") or "",
                }
            if len(zeilen) < SEITE:
                break
            offset += SEITE
        return ergebnis

    def speichern(self, name, eintraege):
        """Schreibt (oder aktualisiert) Lernstand-Datensätze {frage_key: stat}."""
        zeilen = [
            {
                "benutzer": name, "frage_key": key,
                "gezeigt": s["gezeigt"], "richtig": s["richtig"], "serie": s["serie"],
                "zuletzt_falsch": s["zuletzt_falsch"], "zuletzt": s.get("zuletzt", ""),
            }
            for key, s in eintraege.items()
        ]
        for i in range(0, len(zeilen), 500):
            self._anfrage(
                "POST", TABELLE_STAND, params={"on_conflict": "benutzer,frage_key"},
                daten=zeilen[i:i + 500],
                prefer="resolution=merge-duplicates,return=minimal",
            )
