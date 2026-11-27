#!/usr/bin/env python3
"""Jägerprüfung – Fragentrainer (Web-Version)

Browserbasierte Variante des Fragentrainers, gebaut mit Streamlit.
Nutzt exakt dieselbe Quiz-Logik und Datenbankanbindung wie die
Windows-Version (quiz_logic.py, db.py) – hier nur mit einer
Weboberfläche statt Tkinter.

Die Fragendatenbank (jagdfragen.db, Ordner "bilder") wird zentral
gepflegt und zusammen mit dieser Datei ausgeliefert. Es gibt in dieser
Version bewusst KEINEN Import-Dialog für Endnutzer – die Fragen kommen
ausschließlich aus der mitgelieferten Datenbank, aktualisiert wird sie,
indem eine neue Version davon ins Repository hochgeladen wird (siehe
README_WEB.md).

Es gibt außerdem bewusst kein Login und keine zentrale Speicherung von
Fortschritt: jede Sitzung im Browser ist unabhängig. Der persönliche
Lernstand (welche Fragen richtig/falsch beantwortet wurden, Grundlage des
Lernmodus) lebt in der jeweiligen Browser-Sitzung und kann von jedem
Nutzer selbst als Datei gesichert und später wieder geladen werden.

Optional (wenn in den Streamlit-Secrets ein Abschnitt [supabase] mit url und
key eingetragen ist): Anmeldung mit Benutzername und PIN. Dann wird der
Lernstand automatisch in einer externen Supabase-Datenbank gespeichert und
beim Anmelden geladen (siehe lernstand_cloud.py und supabase_einrichtung.sql).
Ohne diese Einstellung verhält sich die App wie oben beschrieben. Die
Fragendatenbank selbst bleibt in jedem Fall schreibgeschützt.
"""
import base64
import os
import random
import sqlite3

import streamlit as st
from PIL import Image

import db
from lernstand_cloud import CloudFehler, LoginFehler, SupabaseLernstand
from quiz_logic import (
    QuizSession,
    frage_key,
    lernstand_aus_json,
    lernstand_zu_json,
    lernstand_zusammenfuehren,
    priorisiere,
    stat_aktualisiert,
    status_zaehler,
    zaehler_text,
)

APP_TITLE = "Jägerprüfung – Fragentrainer"

BILD_MAX_BREITE = 640
BILD_MAX_HOEHE = 300

COLOR_BG = "#f5f3ee"
COLOR_ACCENT = "#2F5233"

HIER = os.path.dirname(os.path.abspath(__file__))


# --------------------------------------------------------------- Pfade
def db_path():
    return os.path.join(HIER, db.DB_FILENAME)


def bilder_dir():
    return os.path.join(HIER, "bilder")


def audio_dir():
    return os.path.join(HIER, "audio")


def resource_path(name):
    return os.path.join(HIER, name)


# ------------------------------------------------------ Datenbank/Cache
@st.cache_resource
def get_connection():
    """Eine gemeinsame, nur lesend genutzte Verbindung für alle Browser-
    Sitzungen. check_same_thread=False ist hier unbedenklich, da diese
    Web-Version nie in die Datenbank schreibt (kein Login/Fortschritt,
    siehe Moduldoku)."""
    conn = sqlite3.connect(db_path(), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    db.init_db(conn)
    return conn


@st.cache_resource
def get_cloud():
    """Verbindung zum Online-Speicher für den Lernstand, falls in den
    Streamlit-Secrets konfiguriert ([supabase] url, key), sonst None."""
    try:
        cfg = st.secrets["supabase"]
        return SupabaseLernstand(cfg["url"], cfg["key"])
    except Exception:
        return None


@st.cache_data
def logo_base64(dateiname):
    pfad = resource_path(dateiname)
    try:
        with open(pfad, "rb") as f:
            return base64.b64encode(f.read()).decode("ascii")
    except OSError:
        return ""


def page_icon():
    pfad = resource_path("logo_icon.png")
    if os.path.isfile(pfad):
        return Image.open(pfad)
    return "🦌"


# ---------------------------------------------------------- Session-State
def init_state():
    ss = st.session_state
    ss.setdefault("screen", "start")
    ss.setdefault("session", None)
    ss.setdefault("revealed", False)
    ss.setdefault("checked", False)
    ss.setdefault("last_correct", None)
    ss.setdefault("selected_letters", set())
    ss.setdefault("selected_text", "")
    ss.setdefault("pruef_hinweis", None)
    ss.setdefault("answer_order", {})  # question_id -> gemischte Antwortliste
    ss.setdefault("lernstand", {})  # frage_key -> Lernstand-Datensatz (nur diese Sitzung)
    ss.setdefault("lernstand_meldung", None)
    ss.setdefault("benutzer", None)  # angemeldeter Benutzername (nur mit Online-Speicher)
    ss.setdefault("cloud_offen", set())  # Fragen, die noch nicht online gespeichert sind
    ss.setdefault("cloud_warnung", None)


def _reset_question_state():
    st.session_state.revealed = False
    st.session_state.checked = False
    st.session_state.last_correct = None
    st.session_state.selected_letters = set()
    st.session_state.selected_text = ""
    st.session_state.pruef_hinweis = None


# ------------------------------------------------------------- Kopfzeile
def render_header():
    logo = logo_base64("logo_header.png")
    logo_html = (
        f'<img src="data:image/png;base64,{logo}" style="height:42px;" />'
        if logo
        else ""
    )
    st.markdown(
        f"""
        <div style="background-color:{COLOR_ACCENT};padding:14px 20px;
                    border-radius:8px;display:flex;align-items:center;
                    gap:14px;margin-bottom:24px;">
          {logo_html}
          <span style="color:white;font-size:21px;font-weight:600;">
            {APP_TITLE}
          </span>
        </div>
        """,
        unsafe_allow_html=True,
    )


# ------------------------------------------------------------- Lernstand
def _stat_von(frage):
    return st.session_state.lernstand.get(frage_key(frage["frage"]))


def _cloud_speichern(keys):
    """Speichert die angegebenen Fragen online (nur wenn angemeldet). Schlägt
    das fehl, werden sie vorgemerkt und beim nächsten Mal mitgespeichert."""
    ss = st.session_state
    cloud = get_cloud()
    if cloud is None or not ss.benutzer:
        return
    offen = set(ss.cloud_offen) | set(keys)
    try:
        cloud.speichern(ss.benutzer, {k: ss.lernstand[k] for k in offen if k in ss.lernstand})
        ss.cloud_offen = set()
        ss.cloud_warnung = None
    except CloudFehler:
        ss.cloud_offen = offen
        ss.cloud_warnung = (
            "Dein Lernstand konnte gerade nicht online gespeichert werden. "
            "Es wird beim nächsten Mal erneut versucht."
        )


def _lernstand_buchen(frage, richtig):
    ls = st.session_state.lernstand
    key = frage_key(frage["frage"])
    ls[key] = stat_aktualisiert(ls.get(key), richtig)
    _cloud_speichern([key])


def _lernstand_laden():
    datei = st.session_state.get("lernstand_upload")
    if datei is None:
        return
    try:
        geladen = lernstand_aus_json(datei.getvalue().decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        st.session_state.lernstand_meldung = ("error", "Die Datei konnte nicht gelesen werden.")
        return
    st.session_state.lernstand = lernstand_zusammenfuehren(st.session_state.lernstand, geladen)
    _cloud_speichern(list(geladen))
    st.session_state.lernstand_meldung = (
        "success", f"Lernstand geladen ({len(geladen)} Fragen)."
    )


def _lernstand_sichern_button(key):
    if not st.session_state.lernstand:
        return
    st.download_button(
        "Lernstand sichern (Datei)",
        data=lernstand_zu_json(st.session_state.lernstand),
        file_name="lernstand_jaegerpruefung.json",
        mime="application/json",
        key=key,
        help="Speichert deinen Lernstand als Datei auf deinem Gerät. Beim nächsten "
        "Besuch kannst du sie wieder laden.",
    )


# ----------------------------------------------------------------- Konto
def _abmelden():
    ss = st.session_state
    ss.benutzer = None
    ss.lernstand = {}  # auf gemeinsam genutzten Geräten nichts zurücklassen
    ss.cloud_offen = set()
    ss.cloud_warnung = None


def _anmeldung(cloud, aktion, name, pin):
    """Meldet an bzw. registriert; lädt den Online-Lernstand und führt ihn mit
    dem der aktuellen Sitzung zusammen. Gibt True bei Erfolg zurück."""
    ss = st.session_state
    try:
        if aktion == "registrieren":
            benutzer = cloud.registrieren(name, pin)
            online = {}
        else:
            benutzer = cloud.anmelden(name, pin)
            online = cloud.laden(benutzer)
    except (LoginFehler, CloudFehler) as e:
        st.error(str(e))
        return False
    ss.benutzer = benutzer
    ss.lernstand = lernstand_zusammenfuehren(online, ss.lernstand)
    ss.cloud_offen = set()
    unterschied = [k for k, v in ss.lernstand.items() if online.get(k) != v]
    if unterschied:
        _cloud_speichern(unterschied)
    return True


def _konto_bereich():
    cloud = get_cloud()
    if cloud is None:
        return
    ss = st.session_state

    if ss.benutzer:
        links, rechts = st.columns([3, 1])
        with links:
            st.caption(
                f"👤 Angemeldet als **{ss.benutzer}** – dein Lernstand wird automatisch gespeichert."
            )
        with rechts:
            st.button("Abmelden", on_click=_abmelden)
        with st.expander("Konto löschen"):
            st.caption(
                "Löscht deinen Benutzer und deinen gesamten Lernstand online. "
                "Das lässt sich nicht rückgängig machen."
            )
            with st.form("konto_loeschen_form"):
                pin = st.text_input("PIN zur Bestätigung", type="password")
                loeschen = st.form_submit_button("Konto endgültig löschen")
            if loeschen:
                try:
                    cloud.konto_loeschen(ss.benutzer, pin)
                except (LoginFehler, CloudFehler) as e:
                    st.error(str(e))
                else:
                    _abmelden()
                    st.rerun()
        return

    with st.expander("Anmelden – damit dein Lernstand automatisch gespeichert wird"):
        st.caption(
            "Wähle einen Benutzernamen (am besten ein Pseudonym, kein Klarname) und einen "
            "PIN. Dein Lernstand wird dann online gespeichert und beim Anmelden wieder "
            "geladen – auf jedem Gerät. Gespeichert werden nur Benutzername, PIN (als "
            "Hash) und pro Frage, wie oft du sie richtig/falsch beantwortet hast."
        )
        tab_login, tab_neu = st.tabs(["Anmelden", "Neu registrieren"])
        erfolg = False
        with tab_login:
            with st.form("login_form"):
                name = st.text_input("Benutzername", key="login_name")
                pin = st.text_input("PIN", type="password", key="login_pin")
                absenden = st.form_submit_button("Anmelden", type="primary")
            if absenden:
                erfolg = _anmeldung(cloud, "anmelden", name, pin)
        with tab_neu:
            with st.form("registrieren_form"):
                name2 = st.text_input("Benutzername wählen", key="reg_name")
                pin2 = st.text_input("PIN wählen (mindestens 4 Zeichen)", type="password", key="reg_pin")
                pin3 = st.text_input("PIN wiederholen", type="password", key="reg_pin2")
                absenden2 = st.form_submit_button("Registrieren", type="primary")
            if absenden2:
                if pin2 != pin3:
                    st.error("Die beiden PIN-Eingaben stimmen nicht überein.")
                else:
                    erfolg = _anmeldung(cloud, "registrieren", name2, pin2)
        if erfolg:
            st.rerun()


# --------------------------------------------------------- Startbildschirm
def show_start_screen(conn):
    render_header()
    st.subheader("Bereit zum Üben?")

    total = db.question_count(conn)
    if total == 0:
        st.warning(
            "Es sind noch keine Fragen in der Datenbank hinterlegt. "
            "Bitte an den Betreiber der Seite wenden."
        )
        return

    stand = db.format_db_stand(conn)
    st.caption(f"{total} Fragen in der Datenbank" + (f"  ·  Stand: {stand}" if stand else ""))

    _konto_bereich()

    kategorien = db.list_categories(conn)
    gewaehlte_kategorien = st.multiselect(
        "Kategorie(n)", kategorien, key="start_kategorien",
        help="Keine Auswahl = alle Kategorien. Es können auch mehrere gleichzeitig gewählt werden.",
    )

    auswahl_fragen = db.get_questions(conn, kategorie=gewaehlte_kategorien)
    st.caption(f"{len(auswahl_fragen)} Fragen in dieser Auswahl")
    st.caption(
        "Dein Lernstand in dieser Auswahl:  "
        + zaehler_text(status_zaehler(auswahl_fragen, _stat_von))
    )

    lernmodus = st.checkbox(
        "Lernmodus: neue und oft falsche Fragen bevorzugen",
        value=False,
        key="start_lernmodus",
        help="Fragen, die du noch nicht kennst oder häufig falsch beantwortet hast, "
        "werden bevorzugt gestellt; sicher beherrschte nur noch gelegentlich. "
        "Die Reihenfolge ist dann nach Lernbedarf gewichtet.",
    )
    shuffle = st.checkbox("Zufällige Reihenfolge", value=True, key="start_shuffle",
                          disabled=lernmodus)
    limit = st.number_input(
        "Maximale Anzahl Fragen (0 = alle)",
        min_value=0,
        max_value=total,
        value=0,
        step=1,
        key="start_limit",
        help="Für eine kurze Runde die Anzahl begrenzen – es wird dann eine "
        "zufällige Auswahl aus der gewählten Kategorie/Kategorien gezogen.",
    )

    st.button(
        "Start", type="primary", on_click=_start_quiz,
        args=(conn, gewaehlte_kategorien, shuffle, limit, lernmodus),
    )

    with st.expander("Lernstand sichern / laden"):
        st.caption(
            "Ohne Anmeldung wird dein Lernstand nicht gespeichert und ist nur für dich "
            "sichtbar. Er gilt, solange diese Seite geöffnet ist. Wenn du ihn behalten "
            "willst, sichere ihn als Datei und lade ihn beim nächsten Mal wieder "
            "(mit Anmeldung geschieht das automatisch)."
        )
        meldung = st.session_state.lernstand_meldung
        if meldung:
            getattr(st, meldung[0])(meldung[1])
        _lernstand_sichern_button("sichern_start")
        st.file_uploader(
            "Gesicherten Lernstand laden", type="json", key="lernstand_upload",
            on_change=_lernstand_laden,
        )


def _start_quiz(conn, kategorien, shuffle, limit, lernmodus=False):
    fragen = db.get_questions(conn, kategorie=kategorien)
    if not fragen:
        st.session_state.pruef_hinweis = None
        st.session_state.screen = "start"
        st.toast("Für diese Auswahl sind keine Fragen vorhanden.")
        return
    if lernmodus:
        # nach Lernbedarf gewichtete Reihenfolge (neue/oft falsche zuerst)
        fragen = priorisiere(fragen, _stat_von, anzahl=int(limit or 0))
        shuffle = False
    elif limit and 0 < limit < len(fragen):
        fragen = random.sample(fragen, limit)
        if not shuffle:
            fragen.sort(key=lambda f: f["id"])
    st.session_state.session = QuizSession(fragen, shuffle=shuffle)
    st.session_state.answer_order = {}
    st.session_state.screen = "quiz"
    _reset_question_state()


def _neue_runde():
    st.session_state.screen = "start"
    st.session_state.session = None
    _reset_question_state()


def _nochmal_falsche(fragen):
    st.session_state.session = QuizSession(fragen, shuffle=True)
    st.session_state.answer_order = {}
    st.session_state.screen = "quiz"
    _reset_question_state()


# ----------------------------------------------------------- Fragebildschirm
def _zeige_bild(dateiname):
    pfad = os.path.join(bilder_dir(), dateiname)
    if not os.path.isfile(pfad):
        st.caption(f"(Bild nicht gefunden: {dateiname})")
        return
    try:
        img = Image.open(pfad)
        img.thumbnail((BILD_MAX_BREITE, BILD_MAX_HOEHE), Image.LANCZOS)
        st.image(img)
    except Exception:
        st.caption(f"(Bild konnte nicht geladen werden: {dateiname})")


def _spiele_audio(dateiname):
    pfad = os.path.join(audio_dir(), dateiname)
    if not os.path.isfile(pfad):
        st.caption(f"(Audio nicht gefunden: {dateiname})")
        return
    st.audio(pfad, format="audio/mp3")


def _antwort_label(position, antwort, correct_letters, selected_letters, checked):
    letter = antwort["letter"]
    label = f"{chr(65 + position)}) {antwort['text']}"
    if not checked:
        return label
    ist_richtig = letter in correct_letters
    ist_ausgewaehlt = letter in selected_letters
    if ist_richtig and ist_ausgewaehlt:
        return label + "  ✅"
    if ist_richtig and not ist_ausgewaehlt:
        return label + "  ⚠️ (richtige Antwort)"
    if not ist_richtig and ist_ausgewaehlt:
        return label + "  ❌"
    return label


def _reveal():
    st.session_state.revealed = True


def _pruefe_antwort():
    session = st.session_state.session
    q = session.current
    qid = q["id"]
    ist_text = QuizSession.is_text(q)

    if ist_text:
        eingabe = st.session_state.get(f"text_{qid}", "").strip()
        if not eingabe:
            st.session_state.pruef_hinweis = "Bitte gib eine Antwort ein."
            return
        is_correct = session.check_text(eingabe)
        st.session_state.selected_text = eingabe
    else:
        # Immer Mehrfachauswahl (Checkboxen), auch wenn nur eine Antwort
        # richtig ist – so verrät die Bedienung nicht, wie viele gesucht sind.
        selected = {
            a["letter"]
            for a in q["antworten"]
            if st.session_state.get(f"cb_{qid}_{a['letter']}", False)
        }
        if not selected:
            st.session_state.pruef_hinweis = "Bitte wähle mindestens eine Antwort aus."
            return
        is_correct = session.check(selected)
        st.session_state.selected_letters = selected

    _lernstand_buchen(q, is_correct)
    st.session_state.checked = True
    st.session_state.last_correct = is_correct
    st.session_state.pruef_hinweis = None


def _weiter():
    session = st.session_state.session
    session.advance()
    if session.finished:
        st.session_state.screen = "result"
    _reset_question_state()


def show_question_screen(conn):
    render_header()
    session = st.session_state.session
    q = session.current
    qid = q["id"]

    richtig, beantwortet = session.score
    kopf_text = (
        f"Frage {session.position} von {session.total}"
        f"  ·  ✅ {richtig} richtig  ·  ❌ {beantwortet - richtig} falsch"
    )
    if db.hat_erlaeuterung(q):
        kopf_text += "  ·  💡 Erläuterung vorhanden"

    kopf_links, kopf_rechts = st.columns([4, 1])
    with kopf_links:
        st.caption(kopf_text)
    with kopf_rechts:
        if q["kategorie"]:
            st.caption(q["kategorie"])

    if st.session_state.cloud_warnung:
        st.warning(st.session_state.cloud_warnung)

    st.markdown(f"### {q['frage']}")

    if q.get("bild"):
        _zeige_bild(q["bild"])

    if q.get("audio"):
        _spiele_audio(q["audio"])

    if not st.session_state.revealed:
        st.button("Antworten anzeigen", type="primary", on_click=_reveal)
        return

    ist_text = QuizSession.is_text(q)

    if ist_text:
        st.caption("(Antwort bitte eintippen)")
    else:
        st.caption("(Es können eine oder mehrere Antworten richtig sein)")

    if qid not in st.session_state.answer_order:
        geordnet = list(q["antworten"])
        random.shuffle(geordnet)
        st.session_state.answer_order[qid] = geordnet
    antworten = st.session_state.answer_order[qid]

    checked = st.session_state.checked
    correct_letters = QuizSession.correct_letters(q)
    selected_letters = st.session_state.selected_letters

    if ist_text:
        st.text_input("Deine Antwort", key=f"text_{qid}", disabled=checked)
    else:
        for pos, antwort in enumerate(antworten):
            letter = antwort["letter"]
            label = _antwort_label(pos, antwort, correct_letters, selected_letters, checked)
            st.checkbox(label, key=f"cb_{qid}_{letter}", disabled=checked)

    if st.session_state.pruef_hinweis:
        st.warning(st.session_state.pruef_hinweis)

    if checked:
        if st.session_state.last_correct:
            st.success("Richtig!")
        else:
            st.error("Leider nicht ganz richtig.")
            if ist_text:
                richtige = ", ".join(QuizSession.correct_texts(q))
                st.markdown(f"**Richtige Antwort:** {richtige}")

    with st.expander("Erläuterung anzeigen"):
        st.write(q["erlaeuterung"] or "Keine Erläuterung hinterlegt.")

    knopf_links, knopf_mitte, knopf_rechts = st.columns([1, 1, 1])
    with knopf_links:
        st.button("Antwort prüfen", type="primary", disabled=checked, on_click=_pruefe_antwort)
    with knopf_rechts:
        st.button("Weiter →", disabled=not checked, on_click=_weiter)


# ------------------------------------------------------------- Ergebnis
def show_result_screen(conn):
    render_header()
    session = st.session_state.session
    richtig, gesamt = session.score

    st.subheader("Ergebnis")
    quote = (
        f"{richtig} von {gesamt} richtig ({round(100 * richtig / gesamt)} %)"
        if gesamt
        else "-"
    )
    st.markdown(f"#### {quote}")

    wrong = session.wrong_results
    if wrong:
        st.markdown("**Falsch beantwortete Fragen:**")
        for r in wrong:
            with st.container(border=True):
                st.markdown(f"• {r['frage']}")
                richtige_text = ", ".join(r["correct_texts"])
                st.markdown(f":green[Richtig gewesen wäre: {richtige_text}]")

        wrong_ids = {r["question_id"] for r in wrong}
        fragen_wiederholen = [f for f in session.questions if f["id"] in wrong_ids]
        st.button(
            "Falsch beantwortete nochmal üben",
            on_click=_nochmal_falsche,
            args=(fragen_wiederholen,),
        )
    else:
        st.success("Alle Fragen richtig beantwortet – stark!")

    st.button("Neue Runde", type="primary", on_click=_neue_runde)
    _lernstand_sichern_button("sichern_ergebnis")


# ------------------------------------------------------------------ main
def main():
    st.set_page_config(page_title=APP_TITLE, page_icon=page_icon(), layout="centered")
    init_state()
    conn = get_connection()

    screen = st.session_state.screen
    if screen == "quiz" and st.session_state.session is not None:
        show_question_screen(conn)
    elif screen == "result" and st.session_state.session is not None:
        show_result_screen(conn)
    else:
        show_start_screen(conn)


if __name__ == "__main__":
    main()
