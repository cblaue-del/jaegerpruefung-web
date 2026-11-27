#!/usr/bin/env python3
"""GUI-unabhängige Quiz-Logik (Reihenfolge, Auswertung, Ergebnisliste).

Getrennt von der Tkinter-Oberfläche, damit sie sich ohne Display testen lässt.
"""
import hashlib
import json
import random
from datetime import datetime


def _normalisiere_text(s):
    """Für den Vergleich eingetippter Antworten: Groß-/Kleinschreibung und
    überflüssige/mehrfache Leerzeichen spielen keine Rolle."""
    return " ".join((s or "").strip().casefold().split())


class QuizSession:
    def __init__(self, questions, shuffle=True, rng=None):
        self.questions = list(questions)
        if shuffle:
            (rng or random).shuffle(self.questions)
        self.index = 0
        self.results = []

    @property
    def current(self):
        if self.finished:
            raise IndexError("Quiz ist bereits beendet.")
        return self.questions[self.index]

    @property
    def total(self):
        return len(self.questions)

    @property
    def position(self):
        """1-basierte Nummer der aktuellen Frage."""
        return self.index + 1

    @staticmethod
    def correct_letters(question):
        return {a["letter"] for a in question["antworten"] if a["is_correct"]}

    @staticmethod
    def correct_texts(question):
        """Text der richtigen Antwort(en) – nützlich für die Auswertung, da die
        Anzeigereihenfolge (und damit die sichtbare Beschriftung A–D) bei jeder
        Anzeige der Frage neu gemischt wird und die Buchstaben allein daher
        nicht mehr eindeutig auf die Anzeige verweisen."""
        return [a["text"] for a in question["antworten"] if a["is_correct"]]

    def is_multi(self, question=None):
        question = question or self.current
        return len(self.correct_letters(question)) > 1

    @staticmethod
    def is_text(question):
        """True, wenn die Antwort eingetippt statt ausgewählt wird
        (Fragetyp 'Text' in der Excel-Vorlage)."""
        return question.get("typ") == "text"

    def check(self, selected_letters):
        """Prüft die Auswahl für die aktuelle (Multiple-Choice-)Frage. Exaktes
        Match nötig (alle richtigen ausgewählt, keine falschen). Rückgabe: bool."""
        q = self.current
        correct = self.correct_letters(q)
        selected = set(selected_letters)
        is_correct = selected == correct

        self.results.append(
            {
                "question_id": q["id"],
                "frage": q["frage"],
                "erlaeuterung": q["erlaeuterung"],
                "correct": is_correct,
                "selected": selected,
                "correct_letters": correct,
                "correct_texts": self.correct_texts(q),
            }
        )
        return is_correct

    def check_text(self, eingabe):
        """Prüft eine eingetippte Antwort für die aktuelle Text-Frage. Richtig,
        wenn sie (nach Normalisierung) mit einer der als richtig markierten
        Antworten übereinstimmt. Rückgabe: bool."""
        q = self.current
        akzeptiert = {_normalisiere_text(t) for t in self.correct_texts(q)}
        eingabe_norm = _normalisiere_text(eingabe)
        is_correct = bool(eingabe_norm) and eingabe_norm in akzeptiert

        self.results.append(
            {
                "question_id": q["id"],
                "frage": q["frage"],
                "erlaeuterung": q["erlaeuterung"],
                "correct": is_correct,
                "selected": {eingabe},
                "correct_letters": self.correct_letters(q),
                "correct_texts": self.correct_texts(q),
            }
        )
        return is_correct

    def advance(self):
        self.index += 1

    @property
    def finished(self):
        return self.index >= self.total

    @property
    def score(self):
        richtig = sum(1 for r in self.results if r["correct"])
        return richtig, len(self.results)

    @property
    def wrong_results(self):
        return [r for r in self.results if not r["correct"]]


# =====================================================================
# Lernstand / Lernmodus
# =====================================================================
# Pro Frage wird ein kleiner Datensatz geführt ("stat"):
#   gezeigt        wie oft die Frage beantwortet wurde
#   richtig        wie oft davon richtig
#   serie          aktuelle Serie richtiger Antworten in Folge
#   zuletzt_falsch 1, wenn die letzte Antwort falsch war, sonst 0
#   zuletzt        Zeitpunkt der letzten Antwort (Text, lokale Zeit)
#
# Daraus ergibt sich der Lernstatus einer Frage:
#   neu        noch nie beantwortet
#   wackelig   zuletzt falsch oder weniger als die Hälfte richtig
#   im_aufbau  schon beantwortet, aber noch nicht sicher
#   gefestigt  mindestens SERIE_GEFESTIGT Mal in Folge richtig
# Im Lernmodus werden wackelige und neue Fragen bevorzugt gestellt,
# gefestigte nur noch gelegentlich zur Auffrischung.

SERIE_GEFESTIGT = 3

STATUS_NAMEN = {
    "neu": "neu",
    "wackelig": "wackelig",
    "im_aufbau": "im Aufbau",
    "gefestigt": "gefestigt",
}

_ZEIT_FORMAT = "%Y-%m-%d %H:%M:%S"


def frage_key(frage_text):
    """Stabiler, kurzer Schlüssel einer Frage (aus dem Fragetext). Unabhängig
    von Datenbank-IDs – wichtig für den Lernstand der Web-Version, der als
    Datei gesichert und später wieder geladen wird."""
    return hashlib.sha1((frage_text or "").strip().encode("utf-8")).hexdigest()[:12]


def leerer_stat():
    return {"gezeigt": 0, "richtig": 0, "serie": 0, "zuletzt_falsch": 0, "zuletzt": ""}


def stat_aktualisiert(alt, richtig, zeit=None):
    """Gibt den Datensatz nach einer weiteren Antwort zurück (ändert 'alt' nicht)."""
    s = leerer_stat()
    s.update(alt or {})
    s["gezeigt"] += 1
    if richtig:
        s["richtig"] += 1
        s["serie"] += 1
        s["zuletzt_falsch"] = 0
    else:
        s["serie"] = 0
        s["zuletzt_falsch"] = 1
    s["zuletzt"] = zeit or datetime.now().strftime(_ZEIT_FORMAT)
    return s


def lernstatus(stat):
    """'neu' | 'wackelig' | 'im_aufbau' | 'gefestigt'"""
    if not stat or stat.get("gezeigt", 0) <= 0:
        return "neu"
    if stat.get("serie", 0) >= SERIE_GEFESTIGT:
        return "gefestigt"
    quote = stat.get("richtig", 0) / stat["gezeigt"]
    if stat.get("zuletzt_falsch") or quote < 0.5:
        return "wackelig"
    return "im_aufbau"


def gewicht(stat):
    """Wie stark eine Frage im Lernmodus bevorzugt wird (größer = häufiger)."""
    status = lernstatus(stat)
    if status == "neu":
        return 3.0
    if status == "wackelig":
        falsch = stat["gezeigt"] - stat["richtig"]
        return 8.0 + 0.5 * min(falsch, 6)
    if status == "im_aufbau":
        return 2.0
    return 0.4  # gefestigt: nur gelegentlich zur Auffrischung


def priorisiere(fragen, stat_fn, anzahl=0, rng=None):
    """Wählt und ordnet Fragen nach Lernbedarf (mit Zufallsanteil).

    - Gewichtete Zufallsreihenfolge ohne Zurücklegen: wackelige Fragen haben
      das höchste Gewicht, dann neue, dann solche im Aufbau, gefestigte nur
      noch gelegentlich. Garantiert ist die Reihenfolge nicht, so bleibt es
      abwechslungsreich.
    - Bei begrenzter Anzahl (z. B. 20) werden bis zur Hälfte der Runde mit
      wackeligen Fragen reserviert, sofern es so viele gibt – sonst gingen
      einzelne schwache Fragen in einem großen Pool neuer Fragen unter.

    anzahl=0 bedeutet alle Fragen. stat_fn(frage) -> Datensatz (dict) oder None."""
    rng = rng or random
    bewertet = []  # (Schlüssel, laufende Nr., Frage, Status)
    for idx, f in enumerate(fragen):
        stat = stat_fn(f)
        u = max(rng.random(), 1e-12)
        bewertet.append((u ** (1.0 / gewicht(stat)), idx, f, lernstatus(stat)))
    bewertet.sort(key=lambda t: t[0], reverse=True)

    if not anzahl or anzahl >= len(bewertet):
        return [t[2] for t in bewertet]

    reserviert = max(1, anzahl // 2)
    gewaehlt = [t for t in bewertet if t[3] == "wackelig"][:reserviert]
    belegt = {t[1] for t in gewaehlt}
    for t in bewertet:
        if len(gewaehlt) >= anzahl:
            break
        if t[1] not in belegt:
            gewaehlt.append(t)
            belegt.add(t[1])
    gewaehlt.sort(key=lambda t: t[0], reverse=True)
    return [t[2] for t in gewaehlt]


def status_zaehler(items, stat_fn):
    """Zählt, wie viele Fragen in welchem Lernstatus sind."""
    z = {k: 0 for k in STATUS_NAMEN}
    for it in items:
        z[lernstatus(stat_fn(it))] += 1
    return z


def zaehler_text(z):
    return (
        f"{z['neu']} neu  ·  {z['wackelig']} wackelig  ·  "
        f"{z['im_aufbau']} im Aufbau  ·  {z['gefestigt']} gefestigt"
    )


# ---------------------------------------------- Lernstand als Datei (Web)
def lernstand_zu_json(lernstand):
    return json.dumps(
        {
            "version": 1,
            "stand": datetime.now().strftime(_ZEIT_FORMAT),
            "fragen": lernstand,
        },
        ensure_ascii=False,
        indent=1,
    )


def _zahl(v, maximum=1_000_000):
    z = int(v)
    if z < 0 or z > maximum:
        raise ValueError("Zahl außerhalb des erlaubten Bereichs")
    return z


def lernstand_aus_json(text):
    """Liest eine gesicherte Lernstand-Datei ein und prüft sie. Wirft
    ValueError bei ungültigem Inhalt (die Datei kommt vom Benutzer und wird
    deshalb nicht blind übernommen)."""
    try:
        daten = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError("keine gültige JSON-Datei") from e
    if not isinstance(daten, dict) or not isinstance(daten.get("fragen"), dict):
        raise ValueError("unbekanntes Dateiformat")
    if len(daten["fragen"]) > 20000:
        raise ValueError("zu viele Einträge")
    ergebnis = {}
    for key, wert in daten["fragen"].items():
        if not isinstance(key, str) or len(key) > 64 or not isinstance(wert, dict):
            continue
        try:
            gezeigt = _zahl(wert.get("gezeigt", 0))
            richtig = min(_zahl(wert.get("richtig", 0)), gezeigt)
            serie = min(_zahl(wert.get("serie", 0)), richtig)
            zuletzt_falsch = 1 if wert.get("zuletzt_falsch") else 0
        except (TypeError, ValueError):
            continue
        zuletzt = wert.get("zuletzt", "")
        try:
            datetime.strptime(zuletzt, _ZEIT_FORMAT)
        except (TypeError, ValueError):
            zuletzt = ""
        ergebnis[key] = {
            "gezeigt": gezeigt, "richtig": richtig, "serie": serie,
            "zuletzt_falsch": zuletzt_falsch, "zuletzt": zuletzt,
        }
    return ergebnis


def lernstand_zusammenfuehren(aktuell, geladen):
    """Führt zwei Lernstände zusammen: Bei Fragen, die in beiden vorkommen,
    gilt der Eintrag mit mehr Antworten (bei Gleichstand der neuere)."""
    neu = dict(aktuell)
    for key, g in geladen.items():
        a = neu.get(key)
        if a is None or (g["gezeigt"], g["zuletzt"]) > (a["gezeigt"], a["zuletzt"]):
            neu[key] = g
    return neu
