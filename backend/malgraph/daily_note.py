"""Your daily anime: a short note, once a day per user, about one anime on their plan-to-watch or watching list.

The code builds a fact sheet of the user's list from the graph and picks one link from it, such as a voice actor or
studio shared with an anime they rated highly. One model call writes the note around that link and nothing else, so
it can't tie an anime to the wrong one. The kind of link turns with the date, and the anime of the last few days are
left out. daily_eval.py holds the experiments that chose this design, the brief and the model.

Notes are stored like the daily games' plays (games.update_play), so "Delete my data" removes them with the rest.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from typing import Any

from . import db, games
from .config import settings

log = logging.getLogger(__name__)

BRIEFS = {
    "open": "Today is {date}. Write my daily anime note for today. Look at what I'm watching and what I plan to watch, "
            "find the one thing about it you think I'd most enjoy hearing today, and tell me in under 120 words.",
    "pick": "Today is {date}. Write my daily anime note for today. Pick one anime from my plan-to-watch list for me to "
            "start today, and tell me why in under 120 words, drawing on what I'm watching now or have rated highly.",
}

KEY_POSITIONS = ["Director", "Original Creator", "Series Composition", "Character Design", "Music"]
WANTED = {"open": ["watching", "plan_to_watch"], "pick": ["plan_to_watch"]}

# The code picks the link and the model only writes around it. In the experiments, notes written from the whole fact
# sheet linked anime to the wrong ones, which a model can't do if it doesn't choose the link.
LINK_SYSTEM = """You write today's "Your daily anime" note for one user of Aniweb, an app that maps their anime list \
as a graph. The app has picked today's link between an anime on their list and one they rated highly, and gives you \
the link and what it knows about both anime. Make the link the point of the note, without calling it a link or \
saying the app picked it.

The note is shown on its own on the home screen. Write one short title line, then two to four sentences, under 100 \
words in all. No headings, no date, no lists, no emoji and no ids. Say that they rated the other anime highly or \
are watching it, since that's why the link matters, but don't repeat their exact scores. If they've already seen \
earlier parts of the anime's series, write it as the next part of a series they know.

Use only the link and the facts given. Don't add anything you know about these anime or people from elsewhere, and \
don't link either anime to any other show.

Reply with JSON only: {"note": "<title line>\\n\\n<the sentences>"}"""
# Round 7 found notes padded with genres and episode counts. A rule against it, and the anime's descriptions as
# something better to say, fixed that. STORY keeps the description from taking over the note.
PLAIN = """

Don't list the anime's genres or mention how many episodes it has. Say what makes it worth starting instead, from \
what you're given."""
STORY = """

Say what the anime is about in one sentence, in your own words, from its description. Don't retell the plot or reuse \
the description's wording, and keep the link as the point of the note."""
LINK_KINDS = ["voice actor", "staff", "studio"]


def pick_link(sheet: dict[str, Any], base: str, user: str, day: str) -> dict[str, Any] | None:
    """The day's link: a kind that turns with the date, then one link of it picked at random, seeded by user and day."""
    import datetime
    import random

    allowed = {r["id"] for k in WANTED[base] for r in sheet[k]}
    links = [link for link in sheet["shared"] if link["focus"] in allowed]
    turn = datetime.date.fromisoformat(day).toordinal()
    for i in range(len(LINK_KINDS)):
        kind = LINK_KINDS[(turn + i) % len(LINK_KINDS)]
        found = [link for link in links if link["kind"] == kind]
        if found:
            return random.Random(f"{user}-{day}").choice(found)
    return None



def fact_sheet(user: str) -> dict[str, Any]:
    """What the graph knows about a user's list that a note could use, by anime id. "focus" anime are the ones they're
    watching or plan to watch, "loved" ones they completed and scored 8 or more. Links between anime in the same
    franchise are left out, since a sequel sharing its cast tells nobody anything."""
    rows = db.run(
        "MATCH (:User {username: $u})-[l:LISTED]->(a:Anime) "
        "WHERE l.status IN ['watching', 'plan_to_watch'] OR (l.status = 'completed' AND l.score >= 8) "
        "OPTIONAL MATCH (a)-[:PRODUCED_BY]->(s:Studio) OPTIONAL MATCH (a)-[:HAS_GENRE]->(g:Genre) WHERE g.kind IN ['genre', 'theme'] "
        "RETURN a.id AS id, " + db.title("a") + " AS title, a.year AS year, a.season AS season, a.type AS type, "
        "a.episodes AS episodes, a.score AS site_score, a.source AS source, l.status AS status, l.score AS my_score, "
        "coalesce(a.members, 0) AS members, a.status = 'Not yet aired' AND coalesce(a.aired_from, '9') > $now AS unaired, "
        "collect(DISTINCT s.name) AS studios, collect(DISTINCT g.name)[..5] AS genres",
        u=user, now=games.today(),
    )
    rows = [r for r in rows if not r["unaired"]]  # a note shouldn't suggest starting something that isn't out yet
    rows.sort(key=lambda r: -(r["my_score"] or 0) * 1e9 - r["members"])
    watching = [r for r in rows if r["status"] == "watching"]
    plan = [r for r in rows if r["status"] == "plan_to_watch"][:40]
    loved = [r for r in rows if r["status"] == "completed"][:30]
    focus_ids = [r["id"] for r in watching + plan]
    loved_ids = [r["id"] for r in loved]
    franchise = games.recent_franchises()
    same = lambda f, g: franchise.get(f, f) == franchise.get(g, g)  # noqa: E731

    def strip(r: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in r.items() if v not in (None, [], 0) and k not in ("status", "members", "unaired")}

    voices = db.run(
        "MATCH (f:Anime)-[:HAS_CHARACTER {role: 'Main'}]->(c1:Character)<-[v1:VOICES {language: 'Japanese'}]-(p:Person)"
        "-[v2:VOICES {language: 'Japanese'}]->(c2:Character)<-[:HAS_CHARACTER {role: 'Main'}]-(g:Anime) "
        "WHERE f.id IN $focus AND g.id IN $loved AND f.id <> g.id "
        "RETURN f.id AS focus, p.id AS pid, p.name AS person, c1.name AS role_here, g.id AS loved, c2.name AS role_there, "
        "c1.id AS c1, c2.id AS c2, coalesce(v1.rank, 0) AS r1, coalesce(v2.rank, 0) AS r2",
        focus=focus_ids, loved=loved_ids,
    )
    # Only each character's first Japanese voice, since the others are often the character as a child.
    first = {r["c"]: r["rank"] for r in db.run(
        "MATCH (c:Character)<-[v:VOICES {language: 'Japanese'}]-() WHERE c.id IN $ids RETURN c.id AS c, min(coalesce(v.rank, 0)) AS rank",
        ids=list({r[k] for r in voices for k in ("c1", "c2")}),
    )}
    voices = [r for r in voices if r["r1"] == first[r["c1"]] and r["r2"] == first[r["c2"]]]
    staff = db.run(
        "MATCH (f:Anime)<-[w1:WORKED_ON]-(p:Person)-[w2:WORKED_ON]->(g:Anime) WHERE f.id IN $focus AND g.id IN $loved AND f.id <> g.id "
        "WITH f, g, p, [x IN w1.positions WHERE x IN $keys] AS here, [x IN w2.positions WHERE x IN $keys] AS there "
        "WHERE size(here) > 0 AND size(there) > 0 "
        "RETURN f.id AS focus, p.id AS pid, p.name AS person, here AS job_here, g.id AS loved, there AS job_there",
        focus=focus_ids, loved=loved_ids, keys=KEY_POSITIONS,
    )
    studios = db.run(
        "MATCH (f:Anime)-[:PRODUCED_BY]->(s:Studio)<-[:PRODUCED_BY]-(g:Anime) WHERE f.id IN $focus AND g.id IN $loved AND f.id <> g.id "
        "RETURN f.id AS focus, s.id AS sid, s.name AS studio, g.id AS loved",
        focus=focus_ids, loved=loved_ids,
    )
    relations = db.run(
        "MATCH (f:Anime)-[r:RELATED_TO]->(g:Anime)<-[:LISTED]-(:User {username: $u}) WHERE f.id IN $focus "
        "RETURN f.id AS focus, r.relation AS relation, " + db.title("f") + " AS f, " + db.title("g") + " AS g",
        focus=focus_ids, u=user,
    )
    # As a sentence, since round 4's notes read a bare "Prequel" between two ids the wrong way round.
    relations = [{"focus": r["focus"], "fact": f"{r['g']} is the {r['relation'].lower()} of {r['f']}"} for r in relations]
    titles = {r["id"]: r["title"] for r in rows}

    def said(kind: str, r: dict[str, Any]) -> str:
        """A link as a sentence with titles, since the model joins bare ids to the wrong anime."""
        here, there = titles[r["focus"]], titles[r["loved"]]
        if kind == "voice actor":
            return f"{games.natural(r['person'])} voices {games.natural(r['role_here'])} in {here} and {games.natural(r['role_there'])} in {there}"
        if kind == "staff":
            return f"{games.natural(r['person'])} did {', '.join(r['job_here'])} on {here} and {', '.join(r['job_there'])} on {there}"
        return f"{r['studio']} made {here} and {there}"

    shared: list[dict[str, Any]] = []
    for kind, found, cap in (("voice actor", voices, 50), ("staff", staff, 40), ("studio", studios, 30)):
        seen: set[tuple[Any, ...]] = set()
        picked = []
        for r in found:  # one link per person or studio and franchise, as later seasons repeat the first
            key = (r["focus"], r.get("person") or r.get("studio"), franchise.get(r["loved"], r["loved"]))
            if not same(r["focus"], r["loved"]) and key not in seen:
                seen.add(key)
                picked.append({"focus": r["focus"], "loved": r["loved"], "kind": kind, "fact": said(kind, r),
                               # the nodes that draw the link: a voice actor reaches the anime through its characters
                               "refs": [f"Studio:{r['sid']}"] if kind == "studio" else [f"Person:{r['pid']}"]
                               + ([f"Character:{r['c1']}", f"Character:{r['c2']}"] if kind == "voice actor" else [])})
        shared += picked[:cap]
    return {"user": user,
        "watching": [strip(r) for r in watching],
        "plan_to_watch": [strip(r) for r in plan],
        "loved": [strip(r) for r in loved],
        "shared": shared,
        "relations": relations[:40],
    }


def without(sheet: dict[str, Any], ids: set[int]) -> dict[str, Any]:
    """The sheet without these anime as watching or plan-to-watch, or as the start of a link, so a note can't be about them."""
    return {**sheet,
            "watching": [r for r in sheet["watching"] if r["id"] not in ids],
            "plan_to_watch": [r for r in sheet["plan_to_watch"] if r["id"] not in ids],
            "shared": [r for r in sheet["shared"] if r["focus"] not in ids],
            "relations": [r for r in sheet["relations"] if r["focus"] not in ids]}




RECENT_DAYS = 3  # anime of a user's notes this many days back are left out of today's
_locks: dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()


def _recent(username: str, day: str) -> set[int]:
    import datetime

    start = datetime.date.fromisoformat(day)
    ids = set()
    for n in range(1, RECENT_DAYS + 1):
        old = (games.my_play("note", (start - datetime.timedelta(days=n)).isoformat(), username) or {}).get("note")
        if old:
            ids.add(old["anime"])
    return ids


def _description(text: str | None) -> str:
    """A synopsis without its source credit, cut to about 800 characters at a sentence end."""
    text = re.sub(r"\s*[\[(](Written by|Source:)[^\])]*[\])]\s*$", "", (text or "").strip())
    if len(text) <= 800:
        return text
    cut = text[:800]
    return cut[: cut.rfind(". ") + 1] or cut


def link_input(sheet: dict[str, Any], link: dict[str, Any], day: str, story: bool = False, trim: bool = False) -> str:
    """What the model gets: the link, and what the sheet knows about both anime. `trim` leaves out genres and episode
    counts, and `story` adds each anime's description."""
    rows = {r["id"]: r for k in ("watching", "plan_to_watch", "loved") for r in sheet[k]}
    told = {}
    if story:
        told = {r["id"]: _description(r["s"]) for r in db.run(
            "MATCH (a:Anime) WHERE a.id IN $ids RETURN a.id AS id, a.synopsis AS s", ids=[link["focus"], link["loved"]])}

    def about(i: int) -> dict[str, Any]:
        row = {k: v for k, v in rows[i].items() if not (trim and k in ("genres", "episodes"))}
        return {**row, "description": told[i]} if told.get(i) else row

    status = "watching" if any(r["id"] == link["focus"] for r in sheet["watching"]) else "plan to watch"
    anime = {**about(link["focus"]), "on_my_list_as": status}
    franchise = games.recent_franchises()
    root = franchise.get(link["focus"], link["focus"])
    seen = [r["title"] for r in db.run(
        "MATCH (:User {username: $u})-[l:LISTED]->(a:Anime) WHERE l.status = 'completed' AND a.id IN $ids "
        "RETURN " + db.title("a") + " AS title ORDER BY coalesce(a.aired_from, '') ",
        u=sheet["user"], ids=[i for i, r in franchise.items() if r == root and i != link["focus"]])]
    if seen:  # without this a later season reads as a new show (a "Start Beastars Final Season" note)
        anime["already_seen_from_this_series"] = seen
    return json.dumps({"today": day, "link": link["fact"], "anime": anime,
                       "loved": about(link["loved"])}, ensure_ascii=False)


def write(username: str, day: str) -> dict[str, Any] | None:
    """Today's note from the model, or None when the list has no link to write about. Raises RuntimeError when the
    model fails twice."""
    from langchain_openai import ChatOpenAI

    sheet = without(fact_sheet(username), _recent(username, day))
    brief, link = "pick", pick_link(sheet, "pick", username, day)
    if not link:  # nothing on the plan-to-watch list links to a loved anime, so try the watching list too
        brief, link = "open", pick_link(sheet, "open", username, day)
    if not link:
        return None
    content = link_input(sheet, link, day, story=True)
    model = ChatOpenAI(model=settings.daily_note_model, api_key=settings.openrouter_api_key, base_url=settings.openrouter_base,
                       temperature=0.7, max_tokens=4000,
                       # Mistral 5 can't turn thinking off, so it gets as little as it allows.
                       extra_body={"reasoning": {"effort": "low"} if "mistral" in settings.daily_note_model else {"enabled": False}})
    messages = [("system", LINK_SYSTEM + PLAIN + STORY), ("human", f"{BRIEFS[brief].format(date=day)}\n\nLink:\n{content}")]
    for _ in range(2):  # one retry, for a reply without JSON
        try:
            reply = model.invoke(messages).text
            text = str(json.loads(re.search(r"\{.*\}", reply, re.S).group(0))["note"]).strip()
        except Exception as e:  # noqa: BLE001 - a failed note is retried on the next visit
            log.warning("daily note failed: %s", type(e).__name__)
            continue
        if text:
            title, _, body = text.partition("\n")
            return {"title": title.strip(), "text": body.strip(), "anime": link["focus"],
                    "refs": [*link["refs"], f"Anime:{link['focus']}", f"Anime:{link['loved']}"]}
    raise RuntimeError("no note from the model")


def today(username: str) -> dict[str, Any] | None:
    """The user's note for today, written on their first visit of the day and kept, including "no note" for a list
    with nothing to link. A failed model call isn't kept, so the next visit tries again."""
    day = games.today()
    with _locks_lock:
        lock = _locks.setdefault(username.lower(), threading.Lock())
    with lock:  # two tabs opening at once write one note
        play = games.my_play("note", day, username)
        if play is None:
            try:
                play = {"note": write(username, day)}
            except RuntimeError:
                return None
            games.update_play("note", day, username, lambda _: play)
        return play["note"]
