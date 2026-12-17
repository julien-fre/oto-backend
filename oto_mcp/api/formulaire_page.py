"""La PAGE d'un formulaire public (`/f/{token}`) — rendue par le serveur, SANS script.

Le formulaire se poste nativement (`application/x-www-form-urlencoded`) vers la même
adresse ; la réponse est une autre page de ce module (merci, ou le formulaire réaffiché
avec ses fautes et les valeurs saisies). Aucun script, donc aucune empreinte à tenir :
la CSP (`entetes_securite.CSP_FORMULAIRE`) n'autorise que le style en ligne, les images
(le logo de l'org) et `form-action 'self'`.

Tout ce qui vient de l'org ou du répondant passe par `html.escape`. Le pot de miel
(`formulaires.HONEYPOT`) est un champ hors écran, sans libellé lisible.
"""
from __future__ import annotations

import html
from typing import Optional

from ..datastore import formulaires as fm

_T = {
    "fr": {"send": "Envoyer", "required": "obligatoire", "yes": "Oui",
           "choose": "Choisir…", "fix": "Merci de corriger les champs indiqués.",
           "thanks": "Merci", "closed": "Formulaire fermé", "gone": "Lien invalide",
           "busy": "Réessayez plus tard", "never_pw": "Ne saisissez jamais de mot de passe "
           "dans ce formulaire.", "by": "Formulaire envoyé à",
           "reasons": {"required": "obligatoire", "not a number": "un nombre est attendu",
                       "not an email address": "adresse e-mail invalide",
                       "not one of the proposed choices": "choix non proposé",
                       "not a web address": "adresse web invalide",
                       "not a yes/no value": "oui ou non",
                       "not a text value": "valeur invalide"}},
    "en": {"send": "Send", "required": "required", "yes": "Yes", "choose": "Choose…",
           "fix": "Please correct the highlighted fields.", "thanks": "Thank you",
           "closed": "Form closed", "gone": "Invalid link", "busy": "Try again later",
           "never_pw": "Never enter a password in this form.", "by": "Form sent to",
           "reasons": {}},
}

_INPUT = {"number": "text", "date": "date", "datetime": "datetime-local", "url": "url",
          "email": "email", "phone": "tel", "text": "text", "enum": "text"}

_STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f6f6f4;color:#1c1c1a;
font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;line-height:1.5}
.wrap{max-width:640px;margin:0 auto;padding:32px 18px 48px}
.org{display:flex;align-items:center;gap:10px;color:#666;font-size:14px;font-weight:600}
.org img{width:32px;height:32px;border-radius:8px;object-fit:cover}
h1{font-size:26px;line-height:1.2;margin:14px 0 6px}.intro{color:#444;white-space:pre-line}
.card{background:#fff;border:1px solid #e4e4df;border-radius:14px;padding:22px;margin-top:18px}
label{display:block;font-weight:600;font-size:15px;margin:16px 0 6px}
label:first-child{margin-top:0}.req{color:#b42318;font-weight:400;font-size:13px}
.help{color:#666;font-size:13px;margin:-2px 0 6px}
input,select,textarea{width:100%;font:inherit;padding:10px 12px;border:1px solid #cfcfc8;
border-radius:9px;background:#fff}textarea{min-height:110px}
input[type=checkbox]{width:auto;margin-right:8px}.chk{font-weight:400;display:flex;align-items:center}
.err{color:#b42318;font-size:13px;margin-top:4px}.bad input,.bad select,.bad textarea{border-color:#b42318}
.alert{background:#fef3f2;color:#b42318;border-radius:9px;padding:10px 12px;margin-bottom:8px}
button{margin-top:22px;width:100%;font:inherit;font-weight:600;padding:12px;border:0;
border-radius:10px;background:#1c1c1a;color:#fff;cursor:pointer}
.hp{position:absolute;left:-10000px;width:1px;height:1px;overflow:hidden}
footer{margin-top:22px;color:#888;font-size:12px}
"""


def langue(accept_language: Optional[str]) -> str:
    return "fr" if (accept_language or "fr").strip().lower()[:2] != "en" else "en"


def _shell(lang: str, titre: str, corps: str, org_name: Optional[str] = None,
           logo: Optional[str] = None) -> str:
    e = html.escape
    tete = ""
    if org_name:
        img = (f'<img src="{e(logo)}" alt="">' if logo and logo.startswith("https://")
               else "")
        tete = f'<div class=org>{img}<span>{e(org_name)}</span></div>'
    return (f"<!DOCTYPE html><html lang={lang}><head><meta charset=utf-8>"
            '<meta name=viewport content="width=device-width, initial-scale=1">'
            f"<meta name=robots content=noindex><title>{e(titre)}</title>"
            f"<style>{_STYLE}</style></head><body><div class=wrap>{tete}{corps}"
            f"<footer>{e(_T[lang]['never_pw'])}</footer></div></body></html>")


def _champ(c: dict, valeur, faute: Optional[str], t: dict) -> str:
    e = html.escape
    key, typ = c["key"], c["type"]
    nom = e(key)
    req = " required" if c.get("required") else ""
    marque = f' <span class=req>({t["required"]})</span>' if c.get("required") else ""
    aide = f'<div class=help>{e(c["help"])}</div>' if c.get("help") else ""
    v = "" if valeur is None else str(valeur)
    if typ == "bool":
        coche = " checked" if v.lower() in ("on", "true", "1", "yes", "oui") else ""
        ctrl = (f'<label class=chk><input type=checkbox name="{nom}"{coche}{req}>'
                f'{e(c["label"])}{marque}</label>')
        lib = ""
    else:
        lib = f'<label for="f-{nom}">{e(c["label"])}{marque}</label>'
        if c.get("options"):
            opts = "".join(
                f'<option value="{e(o)}"{" selected" if o == v else ""}>{e(o)}</option>'
                for o in c["options"])
            ctrl = (f'<select id="f-{nom}" name="{nom}"{req}><option value="">'
                    f'{e(t["choose"])}</option>{opts}</select>')
        elif c.get("multiline"):
            ctrl = (f'<textarea id="f-{nom}" name="{nom}" maxlength={fm.MAX_VALEUR}{req}>'
                    f'{e(v)}</textarea>')
        else:
            mode = ' inputmode=decimal' if typ == "number" else ""
            ctrl = (f'<input id="f-{nom}" name="{nom}" type={_INPUT.get(typ, "text")}{mode} '
                    f'maxlength={fm.MAX_VALEUR} value="{e(v)}"{req}>')
    err = ""
    if faute:
        err = f'<div class=err>{e(t["reasons"].get(faute, faute))}</div>'
    classe = ' class=bad' if faute else ""
    return f"<div{classe}>{lib}{aide}{ctrl}{err}</div>"


def formulaire(apercu: dict, lang: str, *, valeurs: Optional[dict] = None,
               fautes: Optional[dict] = None, alerte: Optional[str] = None) -> str:
    t, e = _T[lang], html.escape
    valeurs, fautes = valeurs or {}, fautes or {}
    champs = "".join(_champ(c, valeurs.get(c["key"]), fautes.get(c["key"]), t)
                     for c in apercu["fields"])
    tete = f'<div class=alert>{e(alerte)}</div>' if alerte else ""
    intro = f'<p class=intro>{e(apercu["intro"])}</p>' if apercu.get("intro") else ""
    pot = (f'<div class=hp aria-hidden=true><input name="{fm.HONEYPOT}" tabindex=-1 '
           'autocomplete=off></div>')
    corps = (f"<h1>{e(apercu['title'])}</h1>{intro}<form class=card method=post "
             f'accept-charset=utf-8>{tete}{champs}{pot}<button type=submit>{e(t["send"])}'
             "</button></form>")
    return _shell(lang, apercu["title"], corps, apercu.get("org_name"),
                  apercu.get("org_logo_url"))


def message(lang: str, titre_cle: str, texte: str, apercu: Optional[dict] = None) -> str:
    t, e = _T[lang], html.escape
    titre = t.get(titre_cle, titre_cle)
    corps = f'<h1>{e(titre)}</h1><div class=card><p>{e(texte)}</p></div>'
    return _shell(lang, titre, corps, (apercu or {}).get("org_name"),
                  (apercu or {}).get("org_logo_url"))
