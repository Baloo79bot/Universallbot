import html
from typing import Optional

SETTING_LABELS = {
    "milestone_500": "500 messaggi",
    "milestone_1000": "1.000 messaggi",
    "milestone_2000": "2.000 messaggi",
    "milestone_other": "Traguardi successivi",
    "compleanno_m": "Compleanno Universo_M",
    "compleanno_f": "Compleanno Universo_F",
    "gif_m": "GIF Universo_M",
    "gif_f": "GIF Universo_F",
    "classifica": "Classifica settimanale",
    "inattivi": "Utenti inattivi",
}

MEDIA_SETTING_KEYS = {"gif_m", "gif_f"}

DEFAULT_MESSAGES = {
    "milestone_500": "🔥 <b>500 MESSAGGI</b>\nSiamo solo ai preliminari…",
    "milestone_1000": "🥵 <b>1.000 MESSAGGI</b>\nLa temperatura sale, le inibizioni scendono.",
    "milestone_2000": "😈 <b>2.000 MESSAGGI</b>\nInsaziabili. Non ne avete mai abbastanza, vero?",
    "milestone_other": "😈 <b>{count} MESSAGGI</b>\nInsaziabili. Non ne avete mai abbastanza, vero?",
    "compleanno_m": (
        "<b>Buon compleanno, {tag}!</b> 😈\n\n"
        "Oggi ti concediamo un desiderio… ma qualcosa ci dice che non sia proprio innocente. "
        "Che tu possa spegnere le candeline, accendere qualche fantasia e concederti tutti i vizi che meriti.\n\n"
        "<b>Fai il bravo… anzi, non farlo affatto.</b> 🔥"
    ),
    "compleanno_f": (
        "<b>Buon compleanno, {tag}!</b> 😈\n\n"
        "Oggi sei ufficialmente autorizzata a essere ancora più irresistibile, provocante e pericolosamente tentatrice del solito. "
        "Che la giornata sia piena di desideri proibiti, peccati di gola e piacevoli indiscrezioni.\n\n"
        "<b>Spegni le candeline, ma lascia accesi i bollenti spiriti.</b> 💋"
    ),
    "classifica": (
        "🏆 <b>GLI INSAZIABILI DELLA SETTIMANA</b>\n\n"
        "C'è chi sa usare le dita, chi non riesce a tenere a freno la lingua e chi, evidentemente, non ne ha mai abbastanza.\n"
        "Ecco i <b>10 peccatori</b> che hanno tenuto alta la temperatura del gruppo questa settimana. 😈\n\n"
        "{lista}"
    ),
    "inattivi": (
        "🥶 <b>I PECCATORI IN ASTINENZA</b>\n\n"
        "Da almeno <b>7 giorni</b> non danno segni di eccitazione… pardon, di partecipazione.\n"
        "Che abbiano perso la voglia, trovato altri piaceri o bisogno di una stimolazione extra?\n"
        "Ecco chi non si concede al gruppo da troppo tempo. 👀\n\n"
        "{lista}"
    ),
}


def milestone_key(count: int) -> str:
    key = f"milestone_{count}"
    if key in DEFAULT_MESSAGES:
        return key
    return "milestone_other"


def format_template_html(template: str) -> str:
    rendered = html.escape(template)
    return rendered.replace("&lt;b&gt;", "<b>").replace("&lt;/b&gt;", "</b>")


def render_message(template: str, values: Optional[dict[str, str]] = None) -> str:
    values = values or {}
    rendered = format_template_html(template)
    for key, value in values.items():
        rendered = rendered.replace("{" + key + "}", value)
        rendered = rendered.replace("@" + key, value)
    if "{lista}" not in template and "lista" in values and values["lista"] not in rendered:
        rendered = rendered + "\n\n" + values["lista"]
    return rendered
