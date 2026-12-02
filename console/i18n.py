"""console i18n: a plain dict catalog, no gettext tooling.

Web UI only; kubusd stays English (SPEC §C). English is the default, Dutch
the other language; the choice is a cookie (`lf_lang`) set by the button in
the header. The keys ARE the English strings, so a string without an entry
still shows, in English. tests/test_i18n.py checks that every string the
templates, the app and the editor use has a Dutch entry.

Placeholders use str.format: "Pattern {title} published."
"""

LANGS = ("en", "nl")
DEFAULT_LANG = "en"
COOKIE = "lf_lang"

# English text shown for each primitive in the reference table (and the key
# of its translation below)
PRIMITIVE_DOCS = {
    "static": "One fixed color that stays on.",
    "rainbow": "Runs through all colors of the rainbow, again and again.",
    "huesweep": "The same color wheel, slow and calm.",
    "pulse": "Breathing: each color swells up from dark and fades again, then the next.",
    "fade": "Blends smoothly from one color into the next.",
    "sine": "Swings smoothly between two colors (red and blue by default).",
    "holiday": "A warm golden glow that breathes.",
    "fire": "A flickering orange-red glow, like a candle flame.",
    "random": "Jumps to a new random color at a steady pace.",
    "sparkle": "Mostly dark, with short flashes in random colors.",
    "strobe": "Your color hard on and off, at most 2.5 times per second.",
    "chase": "Your color lit a third of the time: stagger the cubes and the light "
             "runs along the stack.",
    "knight": "A short flash, lit a quarter of the time: stagger the cubes for a "
              "scanner effect.",
    "police": "Red and blue in turns, like an emergency light.",
    "off": "The cube is off.",
}

# key (English) -> Dutch
NL = {
    # ---- header ----
    "Switch language": "Taal wisselen",
    "Dark or light": "Donker of licht",
    "Patterns": "Patronen",
    "New pattern": "Nieuw patroon",
    "Admin": "Beheer",
    "Log out": "Uitloggen",
    # ---- login ----
    "Log in": "Inloggen",
    "Username": "Gebruikersnaam",
    "Password": "Wachtwoord",
    "Accounts are created by the makerspace admin.":
        "Accounts worden aangemaakt door de beheerder van de makerspace.",
    "Invalid credentials.": "Ongeldige inloggegevens.",
    "Account suspended.": "Dit account is geblokkeerd.",
    "Rate limit reached — try again in a minute.":
        "Te veel verzoeken: probeer het over een minuut opnieuw.",
    # ---- change password ----
    "Change password": "Wachtwoord wijzigen",
    "Choose your own password before you continue.":
        "Kies eerst je eigen wachtwoord voordat je verdergaat.",
    "Current password": "Huidig wachtwoord",
    "New password": "Nieuw wachtwoord",
    "Repeat new password": "Herhaal het nieuwe wachtwoord",
    "The current password is not correct.": "Het huidige wachtwoord klopt niet.",
    "Password must be 8 to 256 characters.":
        "Een wachtwoord heeft 8 tot 256 tekens.",
    "Passwords do not match.": "De wachtwoorden zijn niet gelijk.",
    "The new password must differ from the current one.":
        "Het nieuwe wachtwoord moet anders zijn dan het huidige.",
    "Password updated.": "Wachtwoord gewijzigd.",
    # ---- error pages ----
    "That request was not valid. Reload the page and try again.":
        "Dat verzoek was niet geldig. Laad de pagina opnieuw en probeer het nog eens.",
    "You are not allowed to do that.": "Dat mag je niet doen.",
    "That page does not exist.": "Die pagina bestaat niet.",
    "That is too much data.": "Dat is te veel data.",
    # ---- Pi status ----
    "No connection to the MQTT broker.": "Geen verbinding met de MQTT-broker.",
    "Nothing can be published until the connection is back.":
        "Er kan niets gepubliceerd worden tot de verbinding terug is.",
    "No status from the Pi yet.": "Nog geen status van de Pi ontvangen.",
    "Pi online": "Pi online",
    "Pi offline, last heard {age} ago": "Pi offline, laatste bericht {age} geleden",
    "Pi status of unknown age": "Pi-status van onbekende leeftijd",
    "showing: {pattern}": "toont: {pattern}",
    "the default show": "de standaardshow",
    "sign on": "bord aan",
    "sign off": "bord uit",
    "{n} s": "{n} s",
    "{n} min": "{n} min",
    "{n} h": "{n} uur",
    "{n} d": "{n} d",
    "The last message on the Pi's status topic ({age} ago) is in message format "
    "{theirs}; this console uses format {ours}. The Pi and the console probably run "
    "different releases: install the same release on both.":
        "Het laatste bericht op het statustopic van de Pi ({age} geleden) heeft "
        "berichtformaat {theirs}; deze console gebruikt formaat {ours}. De Pi en de "
        "console draaien waarschijnlijk verschillende releases: installeer op beide "
        "dezelfde release.",
    "The last message on the Pi's status topic ({age} ago) uses key id {theirs}; this "
    "console uses {ours}. If it is from the Pi, KEY_ID differs: it must be the same on "
    "both sides, with the same PAYLOAD_KEY.":
        "Het laatste bericht op het statustopic van de Pi ({age} geleden) gebruikt "
        "sleutel-id {theirs}; deze console gebruikt {ours}. Als het van de Pi komt, "
        "verschilt KEY_ID: die moet aan beide kanten gelijk zijn, met dezelfde "
        "PAYLOAD_KEY.",
    "The last message on the Pi's status topic ({age} ago) cannot be opened with this "
    "console's key. If it is from the Pi, PAYLOAD_KEY differs: it must be the same on "
    "both sides.":
        "Het laatste bericht op het statustopic van de Pi ({age} geleden) is niet te "
        "openen met de sleutel van deze console. Als het van de Pi komt, verschilt "
        "PAYLOAD_KEY: die moet aan beide kanten gelijk zijn.",
    "The Pi runs {pi}, this console {console}. Keep both on the same release.":
        "De Pi draait {pi}, deze console {console}. Houd beide op dezelfde release.",
    "The Pi is not showing what the console published last.":
        "De Pi toont niet wat de console het laatst heeft gepubliceerd.",
    "The LED driver ({driver}) is not responding.":
        "De led-aansturing ({driver}) reageert niet.",
    "The Pi refused a message on {topic}: {reason}":
        "De Pi heeft een bericht op {topic} geweigerd: {reason}",
    "The Pi cannot save its state (check the SD card).":
        "De Pi kan zijn toestand niet opslaan (controleer de SD-kaart).",
    "The Pi's clock is not set, so the sign schedule is not applied.":
        "De klok van de Pi staat niet goed, dus het bordschema wordt niet toegepast.",
    "The flash guard stepped in {n} times since the Pi started.":
        "De flitsbeveiliging heeft {n} keer ingegrepen sinds de Pi is gestart.",
    "Sign forced on for another {n} min.": "Bord nog {n} min geforceerd aan.",
    "Sign forced off for another {n} min.": "Bord nog {n} min geforceerd uit.",
    # ---- patterns page ----
    "All patterns": "Alle patronen",
    "My patterns": "Mijn patronen",
    "+ New pattern": "+ Nieuw patroon",
    "Title": "Titel",
    "Steps": "Stappen",
    "Creator": "Maker",
    "Created": "Aangemaakt",
    "Status": "Status",
    "active": "actief",
    "Activate": "Activeren",
    "Use as template": "Als sjabloon gebruiken",
    "Delete": "Verwijderen",
    "No patterns yet — create one.": "Nog geen patronen: maak er een.",
    "Revoke (back to the default show)": "Intrekken (terug naar de standaardshow)",
    "Pattern {title} published.": "Patroon {title} gepubliceerd.",
    "Pattern {title} activated.": "Patroon {title} geactiveerd.",
    "Pattern {title} deleted.": "Patroon {title} verwijderd.",
    "Pattern {title} is saved but could not be published ({e}). Use Activate to "
    "try again.":
        "Patroon {title} is opgeslagen maar kon niet gepubliceerd worden ({e}). "
        "Gebruik Activeren om het opnieuw te proberen.",
    "Pattern {title} is no longer valid and cannot be activated ({e}).":
        "Patroon {title} is niet meer geldig en kan niet geactiveerd worden ({e}).",
    "Publishing failed ({e}). Nothing changed.":
        "Publiceren is mislukt ({e}). Er is niets veranderd.",
    "no connection to the MQTT broker": "geen verbinding met de MQTT-broker",
    "the broker did not confirm in time": "de broker bevestigde niet op tijd",
    "The active pattern cannot be deleted: revoke it first.":
        "Het actieve patroon kan niet verwijderd worden: trek het eerst in.",
    "Revoked: the cubes are back on the default show.":
        "Ingetrokken: de kubussen tonen weer de standaardshow.",
    # ---- new pattern page ----
    "A pattern is a sequence of steps that repeats. Each step lasts for its "
    "duration, and each cube runs its own primitive. A cube set to (keep) carries "
    "on with what it showed in the step before; in the first step that means off. "
    "Publishing puts the pattern on the cubes at once.":
        "Een patroon is een reeks stappen die zich herhaalt. Elke stap duurt zo "
        "lang als zijn duur, en elke kubus draait zijn eigen primitief. Een kubus "
        "op (behoud) gaat door met wat hij in de vorige stap liet zien; in de "
        "eerste stap betekent dat uit. Publiceren zet het patroon meteen op de "
        "kubussen.",
    "e.g. Sinterklaas 2026": "bijv. Sinterklaas 2026",
    "Description": "Omschrijving",
    "What it looks like, when to use it": "Hoe het eruitziet, wanneer je het gebruikt",
    "+ Add step": "+ Stap toevoegen",
    "Publish": "Publiceren",
    "The pattern editor needs JavaScript.": "De patrooneditor heeft JavaScript nodig.",
    "LED sign board": "Ledbord",
    "anvil, always on": "aambeeld, altijd aan",
    "hammer raised": "hamer omhoog",
    "hammer mid-swing": "hamer halverwege de slag",
    "hammer on the anvil": "hamer op het aambeeld",
    "sparks": "vonken",
    "sign": "bord",
    "cube 1": "kubus 1",
    "cube 2": "kubus 2",
    "cube 3": "kubus 3",
    "cube 1 is the top tank": "kubus 1 is de bovenste tank",
    "Invalid pattern: {e}": "Ongeldig patroon: {e}",
    "Give the pattern a title (at most {n} characters).":
        "Geef het patroon een titel (hooguit {n} tekens).",
    "The description is too long (at most {n} characters).":
        "De omschrijving is te lang (hooguit {n} tekens).",
    "This pattern is too large for the Pi: use fewer steps or colors.":
        "Dit patroon is te groot voor de Pi: gebruik minder stappen of kleuren.",
    # editor (JavaScript, see JS_KEYS)
    "(keep)": "(behoud)",
    "Step {n}": "Stap {n}",
    "duration (s)": "duur (s)",
    "cube": "kubus",
    "Remove step": "Stap verwijderen",
    "steps: {n} · loop: {s} s": "stappen: {n} · ronde: {s} s",
    # ---- primitive reference ----
    "Primitive reference": "Overzicht van de primitieven",
    "primitive": "primitief",
    "what it does": "wat het doet",
    "color": "kleur",
    "brightness": "helderheid",
    "speed": "snelheid",
    "offset": "verschuiving",
    "yours": "eigen kleur",
    "built-in": "ingebouwd",
    "random": "willekeurig",
    "yes": "ja",
    "no": "nee",
    "color: the color picker works for primitives with one color of your choice; "
    "the others use their own palette.":
        "kleur: de kleurkiezer werkt bij primitieven met één kleur naar keuze; de "
        "andere gebruiken hun eigen palet.",
    "brightness: 0 is off, 1 is full.": "helderheid: 0 is uit, 1 is vol.",
    "speed: 1 is the normal pace, 2 twice as fast, 0.5 half as fast. At the top "
    "of the slider every primitive still stays under three flashes per second.":
        "snelheid: 1 is het normale tempo, 2 twee keer zo snel, 0,5 half zo snel. "
        "Ook helemaal bovenaan de schuif blijft elk primitief onder de drie "
        "flitsen per seconde.",
    "offset: shifts a cube within its cycle. 0 is in step, 0.5 is half a cycle "
    "apart. Give the cubes 0 / 0.33 / 0.66 and chase, knight or rainbow runs "
    "along the stack.":
        "verschuiving: verschuift een kubus binnen zijn cyclus. 0 is gelijk op, "
        "0,5 is een halve cyclus verschoven. Geef de kubussen 0 / 0,33 / 0,66 en "
        "chase, knight of rainbow loopt langs de stapel.",
    PRIMITIVE_DOCS["static"]: "Eén vaste kleur die aan blijft.",
    PRIMITIVE_DOCS["rainbow"]: "Loopt steeds opnieuw door alle kleuren van de regenboog.",
    PRIMITIVE_DOCS["huesweep"]: "Hetzelfde kleurenwiel, langzaam en rustig.",
    PRIMITIVE_DOCS["pulse"]:
        "Ademen: elke kleur zwelt op vanuit donker en dooft weer, dan de volgende.",
    PRIMITIVE_DOCS["fade"]: "Vloeit soepel van de ene kleur over in de volgende.",
    PRIMITIVE_DOCS["sine"]:
        "Beweegt vloeiend heen en weer tussen twee kleuren (standaard rood en blauw).",
    PRIMITIVE_DOCS["holiday"]: "Een warme gouden gloed die ademt.",
    PRIMITIVE_DOCS["fire"]: "Een flakkerende oranjerode gloed, als een kaarsvlam.",
    PRIMITIVE_DOCS["random"]:
        "Springt in een vast tempo naar een nieuwe willekeurige kleur.",
    PRIMITIVE_DOCS["sparkle"]: "Meestal donker, met korte flitsen in willekeurige kleuren.",
    PRIMITIVE_DOCS["strobe"]: "Je kleur hard aan en uit, hooguit 2,5 keer per seconde.",
    PRIMITIVE_DOCS["chase"]:
        "Je kleur een derde van de tijd aan: verschuif de kubussen ten opzichte "
        "van elkaar en het licht loopt langs de stapel.",
    PRIMITIVE_DOCS["knight"]:
        "Een korte flits, een kwart van de tijd aan: verschuif de kubussen voor "
        "een scannereffect.",
    PRIMITIVE_DOCS["police"]: "Om en om rood en blauw, als een zwaailicht.",
    PRIMITIVE_DOCS["off"]: "De kubus is uit.",
    # ---- admin page ----
    "Users": "Gebruikers",
    "Banned": "Geblokkeerd",
    "Actions": "Acties",
    "must choose a password": "moet nog een wachtwoord kiezen",
    "Unban": "Deblokkeren",
    "Ban": "Blokkeren",
    "Reset password": "Wachtwoord resetten",
    "Create user": "Gebruiker aanmaken",
    "First password (at least 8 characters)": "Eerste wachtwoord (minstens 8 tekens)",
    "A username is 1 to 32 letters, digits, dots, dashes or underscores.":
        "Een gebruikersnaam heeft 1 tot 32 letters, cijfers, punten, streepjes of "
        "underscores.",
    "User already exists.": "Die gebruiker bestaat al.",
    "User {username} created. They choose their own password at first login.":
        "Gebruiker {username} aangemaakt. Bij de eerste keer inloggen kiest die "
        "zelf een wachtwoord.",
    "Password of {username} reset. They choose a new one at next login.":
        "Wachtwoord van {username} gereset. Bij de volgende keer inloggen kiest "
        "die een nieuw wachtwoord.",
    "You cannot ban yourself.": "Je kunt jezelf niet blokkeren.",
    "User {username} banned.": "Gebruiker {username} geblokkeerd.",
    "User {username} unbanned.": "Gebruiker {username} gedeblokkeerd.",
    "Sign": "Bord",
    "The hammer sign runs around the clock unless a schedule is set. Forcing it "
    "on or off lasts one hour.":
        "Het hamerbord brandt dag en nacht, tenzij er een schema is ingesteld. "
        "Geforceerd aan of uit duurt een uur.",
    "Sign on": "Bord aan",
    "Sign off": "Bord uit",
    "Sign forced on for one hour.": "Bord een uur geforceerd aan.",
    "Sign forced off for one hour.": "Bord een uur geforceerd uit.",
    "Schedule": "Schema",
    "Start": "Begin",
    "Stop": "Einde",
    "Only light the sign between these times":
        "Het bord alleen tussen deze tijden laten branden",
    "Publish schedule": "Schema publiceren",
    "Invalid schedule: {e}": "Ongeldig schema: {e}",
    "Schedule published.": "Schema gepubliceerd.",
    "Audit log": "Auditlog",
    "Time": "Tijd",
    "Who": "Wie",
    "Action": "Actie",
    "Detail": "Detail",
}

# strings the editor script needs, handed to it with the page
JS_KEYS = (
    "(keep)", "Step {n}", "duration (s)", "cube", "primitive", "color",
    "brightness", "speed", "offset", "cube 1", "cube 2", "cube 3",
    "Remove step", "steps: {n} · loop: {s} s",
)


def current_lang() -> str:
    """The user's language: the `lf_lang` cookie if valid, else English."""
    from flask import request

    lang = request.cookies.get(COOKIE, DEFAULT_LANG)
    return lang if lang in LANGS else DEFAULT_LANG


def t(key: str, **params) -> str:
    """`key` (an English string) in the current language, with `params`
    filled in. Without an entry the English string itself is used."""
    text = NL.get(key, key) if current_lang() == "nl" else key
    return text.format(**params) if params else text


def js_strings() -> dict:
    return {key: t(key) for key in JS_KEYS}
