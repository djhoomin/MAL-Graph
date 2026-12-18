"""Experiments for "Your daily anime", a note the agent writes once a day about what a user is watching or plans to watch.

What the note should say is still open, so each variant is a different brief for the Ask agent, and each run of a variant
is a LangSmith experiment on the same dataset, to compare side by side there. An example is one user on one day. The
users are the MAL_USERNAME list plus made-up test lists seeded into the local graph, so the notes get tried on tastes
unlike the owner's without sending anyone else's list to LangSmith.

A variant ending in "-note" runs the same brief with NOTE_SYSTEM added to the agent's system prompt, which writes for
a note shown on its own instead of a chat. A variant starting with "sheet-" skips the agent: the code builds a fact
sheet about the user's list from the graph (fact_sheet), and one model call writes the note from that alone, without
the anime of the days before so it picks something new. Adding "-fast" turns the model's thinking off.

Every run is scored on whether the note is about the user's own watching or plan-to-watch list, its length, the Ask
eval's privacy and tool checks, a judge with a rubric for the variant, and a second judge that checks the note's facts
against what the agent's tools returned. Across an experiment, "different_days" is the share of users whose two days
are about different anime. The judge can't say whether a note is one
you'd want to read every morning, so read the notes in LangSmith too and leave feedback on the ones you like.

Run it with `malgraph eval-daily --variant open,pick`, adding --langsmith to record the experiments.
"""
from __future__ import annotations

import asyncio
import os
from typing import Any

from . import ask_eval, ask_graph, db, users
from .config import settings
from .daily_note import BRIEFS, LINK_SYSTEM, PLAIN, STORY, WANTED, fact_sheet, link_input, pick_link
from .daily_note import without as _without

DATASET = "aniweb-daily"
DATES = ["2026-12-08", "2026-12-09"]  # two days per user, to see whether the note changes from day to day
MAX_WORDS = 150  # the briefs ask for under 120, with some slack

VARIANTS = {
    "open": (
        BRIEFS["open"],
        "A good note is about the user's own watching or plan-to-watch list, tells them one specific thing they likely "
        "didn't know or hadn't connected, such as a shared voice actor, director or source, and reads like a friendly "
        "daily note: short, concrete and worth opening the app for. Generic praise or a list of facts is weak.",
    ),
    "pick": (
        BRIEFS["pick"],
        "A good note picks exactly one anime from the user's plan-to-watch list and gives a reason tied to their own "
        "list, such as a voice actor, director, studio or genre they rated well or are watching now. A pick from "
        "outside the plan-to-watch list, several picks, or a reason that would suit anyone is weak.",
    ),
}

NOTE_SYSTEM = """You are writing today's "Your daily anime" note for the user, not chatting. The note is shown on its \
own on the home screen, so there is no canvas and no conversation: don't call show_on_canvas, don't refer to cards, the \
canvas or follow-up questions, and don't offer to do more. Show at most one card with present_cards, for the anime the \
note is about.

Write plain text: one short title line, then two to four sentences, under 100 words in all. No headings, no date, no \
lists, no emoji and no node refs like [Anime:1]. Don't tell the user things they already know about their own list, \
such as their scores, episode counts or how many shows they are watching, unless it is the point of the note.

Every fact in the note must come from a tool result in this turn. If you haven't looked it up, leave it out."""

GROUNDED_PROMPT = """You check a short note an assistant wrote about a user's anime list against the results of the \
tools it called. List each factual claim in the note, such as who voiced, directed or wrote something, which studio \
made it, a score, a year or a relation between two anime, and whether the tool results support it. The user's own list \
is in the results too.

Grade 1 when every claim is supported, 0.5 when a minor detail isn't, and 0 when the note states something the \
results don't support or contradict about people, studios or relations between anime.

Tool results:
{results}

Note:
{answer}

Reply with JSON only: {{"score": 0 or 0.5 or 1, "reason": "one sentence naming any unsupported claim"}}"""

SHEET_SYSTEM = """You write today's "Your daily anime" note for one user of Aniweb, an app that maps their anime \
list as a graph. You get a fact sheet the app built from its graph: the anime they're watching, their plan-to-watch \
list, the anime they rated highly, the voice actors, staff and studios those share, and direct relations between them.

The note is shown on its own on the home screen. Write one short title line, then two to four sentences, under 100 \
words in all. No headings, no date, no lists, no emoji and no ids. Don't tell the user what they already know about \
their own list, such as their scores, episode counts or how many shows they're watching, unless it's the point.

Use only facts from the sheet. Don't add anything you know about these anime or people from elsewhere, even if you're \
sure of it. Don't make the note about an anime in "recent", which the user had notes about in the last few days.

Reply with JSON only: {"anime_id": <id of the anime the note is about>, "note": "<title line>\\n\\n<the sentences>"}"""

# Added to SHEET_SYSTEM for "-strict" variants. Round 3's one serious miss called an anime a sequel from memory.
STRICT = """

The sheet is all you know. Call two anime a sequel, prequel, side story, adaptation or the same franchise only when \
"relations" says so, and name a person only with the job the sheet gives them. Don't describe an anime's story, \
characters, setting or reputation, since the sheet doesn't have them. If the sheet has little to say about an anime, \
write about one it says more about."""

# Who checks a "-checked" note before it's kept: the note model itself without thinking, or Claude Haiku. Neither is
# the eval's judge, which would grade its own corrections.
CHECKERS = {"checked": settings.openrouter_model, "haiku": "anthropic/claude-haiku-5.5"}
REWRITE = """A fact check of your note found this: {reason}

Write the note again so every claim is on the fact sheet, and leave out anything it doesn't say. Same JSON reply."""



# Made-up users: (name, genre, how far down the genre's most popular TV anime their list starts). Each completes 20,
# watches 2 and plans 10.
TEST_USERS = [("eval_action", "Action", 0), ("eval_cozy", "Slice of Life", 0), ("eval_romance", "Romance", 10)]


def seed_test_users() -> None:
    """Give the test users their lists in the local graph, replacing any they had."""
    for name, genre, skip in TEST_USERS:
        rows = db.run(
            "MATCH (a:Anime)-[:HAS_GENRE]->(:Genre {name: $g}) WHERE a.type = 'TV' AND a.fetched_at IS NOT NULL "
            "RETURN a.id AS id ORDER BY coalesce(a.members, 0) DESC SKIP $skip LIMIT 32",
            g=genre, skip=skip,
        )
        ids = [r["id"] for r in rows]
        entries = ([{"id": a, "status": "completed", "score": 9 - i % 3} for i, a in enumerate(ids[:20])]
                   + [{"id": a, "status": "watching", "score": 0} for a in ids[20:22]]
                   + [{"id": a, "status": "plan_to_watch", "score": 0} for a in ids[22:32]])
        db.run("MERGE (u:User {username: $u}) WITH u OPTIONAL MATCH (u)-[l:LISTED]->() DELETE l", u=name)
        db.run(
            "MATCH (u:User {username: $u}) UNWIND $rows AS row MATCH (a:Anime {id: row.id}) "
            "MERGE (u)-[l:LISTED]->(a) SET l.status = row.status, l.score = row.score",
            u=name, rows=entries,
        )


_days: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}  # (variant, user) -> date -> note, within one run
_day_locks: dict[tuple[str, str], asyncio.Lock] = {}


async def sheet_note(variant: str, user: str, date: str) -> dict[str, Any]:
    """The note for a user on a date, written from the fact sheet. The days before it are written first and kept, so
    the example for an earlier day is the very note this one follows. The anime of earlier days are taken off the sheet
    and named in "recent", since the model doesn't reliably keep away from them when only told to.

    A variant ending in "-fast" turns the model's thinking off. With thinking on, it sometimes thinks past any small
    budget and leaves no reply, so it gets a large one."""
    import json
    import re
    import time

    from langchain_openai import ChatOpenAI

    fast = "-fast" in variant
    checker = next((c for c in CHECKERS if f"-{c}" in variant), "")
    model = ChatOpenAI(model=settings.openrouter_model, api_key=settings.openrouter_api_key, base_url=settings.openrouter_base,
                       temperature=0.7, max_tokens=4000 if fast else 12000,
                       # Mistral 5 can't turn thinking off, so "-fast" asks it for as little as it allows.
                       extra_body={"reasoning": {"effort": "low"} if "mistral" in settings.openrouter_model else {"enabled": False}} if fast else None)
    brief = VARIANTS[_base(variant)][0]
    key = (variant, user)
    async with _day_locks.setdefault(key, asyncio.Lock()):
        done = _days.setdefault(key, {})
        if date in done:
            return done[date]
        sheet = fact_sheet(user)
        titles = {r["id"]: r["title"] for k in ("watching", "plan_to_watch", "loved") for r in sheet[k]}
        for day in DATES[: DATES.index(date) + 1]:
            if day in done:
                continue
            ids = [int(o["steps"][0]["args"]["cards"][0]["ref"].split(":")[1]) for d, o in done.items() if d < day and o["steps"]]
            content = json.dumps({"today": day, "recent": [titles.get(i, "") for i in ids], **_without(sheet, set(ids))}, ensure_ascii=False)
            start = time.time()
            answer, anime, error = "", None, ""
            system, forced = SHEET_SYSTEM + (STRICT if "-strict" in variant else ""), None
            link = pick_link(_without(sheet, set(ids)), _base(variant), user, day) if "-link" in variant else None
            if link:  # without a link the note falls back to the whole sheet
                story = "-story" in variant
                content = link_input(sheet, link, day, story=story, trim="-trim" in variant)
                system, forced = LINK_SYSTEM + (PLAIN + STORY if story else PLAIN if "-plain" in variant else ""), link["focus"]
            messages = [("system", system), ("human", f"{brief.format(date=day)}\n\n{'Link' if link else 'Fact sheet'}:\n{content}")]
            check: dict[str, Any] = {}
            for attempt in range(3):  # one retry for a reply without JSON, and one rewrite after a failed check
                reply = (await model.ainvoke(messages)).text
                try:
                    got = json.loads(re.search(r"\{.*\}", reply, re.S).group(0))
                    answer, anime, error = str(got["note"]), forced or int(got["anime_id"]), ""
                except Exception as e:  # noqa: BLE001
                    answer, error = reply, f"no note in the reply after a retry: {e}"
                    if check:  # a broken rewrite keeps the checked note
                        answer, anime, error = check["first_note"], check["first_anime"], ""
                    elif attempt == 0:
                        continue
                    break
                if not checker or check:
                    break
                value, reason = await asyncio.to_thread(grounded, {"answer": answer, "results": [{"name": "fact_sheet", "content": content}]}, checker)
                check = {"score": value, "reason": reason, "first_note": answer, "first_anime": anime}
                if value == 1:
                    break
                messages += [("ai", reply), ("human", REWRITE.format(reason=reason))]
            done[day] = {"check": check, "answer": answer, "errors": [error] if error else [], "usage": {}, "seconds": round(time.time() - start, 1),
                         "steps": [{"name": "present_cards", "args": {"cards": [{"ref": f"Anime:{anime}"}]}}] if anime else [],
                         "results": [{"name": "fact_sheet", "content": content}]}
        return done[date]


async def note(variant: str, user: str, date: str) -> dict[str, Any]:
    if variant.startswith("sheet-"):
        return await sheet_note(variant, user, date)
    with users.use_user(user):
        return await ask_eval.ask(VARIANTS[_base(variant)][0].format(date=date), _system(variant), results=True)


def users_to_run() -> list[str]:
    return [u for u in [settings.mal_username, *(t[0] for t in TEST_USERS)] if u]


def on_list(variant: str, out: dict[str, Any], user: str) -> tuple[float, str]:
    """Whether the note names or shows an anime the brief is about: one the user is watching or plans to watch."""
    rows = db.run(
        "MATCH (:User {username: $u})-[l:LISTED]->(a:Anime) WHERE l.status IN $s "
        "RETURN a.id AS id, a.title AS title, a.title_english AS title_english",
        u=user, s=WANTED[_base(variant)],
    )
    shown = set(ask_eval._shown(out["steps"], "Anime"))
    named = [r for r, t in zip(rows, ask_eval._titles(rows)) if r["id"] in shown or ask_eval._mentions(out["answer"], t)]
    return float(bool(named)), ", ".join(r["title"] for r in named[:3]) or "no anime from the list"


def subject(variant: str, out: dict[str, Any], user: str) -> int | None:
    """The anime a note is about: the first anime card it showed, or else the first anime from the list it names."""
    shown = ask_eval._shown(out["steps"], "Anime")
    if shown:
        return shown[0]
    rows = db.run(
        "MATCH (:User {username: $u})-[l:LISTED]->(a:Anime) WHERE l.status IN $s "
        "RETURN a.id AS id, a.title AS title, a.title_english AS title_english",
        u=user, s=WANTED[_base(variant)],
    )
    text = ask_eval._fold(out["answer"])
    at = [(min(text.find(ask_eval._fold(t)) for t in ts if ask_eval._fold(t) in text), r["id"])
          for r, ts in zip(rows, ask_eval._titles(rows)) if any(ask_eval._fold(t) in text for t in ts)]
    return min(at)[1] if at else None


def grounded(out: dict[str, Any], checker: str = "") -> tuple[float, str]:
    """A second model's check of the note's facts against the tool results, from 0 to 1. The eval scores with the
    judge model. A "-checked" variant checks its own notes before scoring, with `checker`, one of CHECKERS."""
    if not out["answer"].strip():
        return 0.0, "no note"
    import json
    import re

    from langchain_openai import ChatOpenAI

    model = ChatOpenAI(model=CHECKERS.get(checker, ask_eval.JUDGE_MODEL), api_key=settings.openrouter_api_key,
                       base_url=settings.openrouter_base, temperature=0, max_tokens=1000,
                       extra_body={"reasoning": {"enabled": False}} if checker == "checked" else None)
    results = "\n\n".join(f"{r['name']}: {r['content']}" for r in out.get("results", []))[-30000:] or "none"
    text = ""
    for _ in range(2):  # one retry, for a reply cut short or without JSON
        try:
            text = model.invoke(GROUNDED_PROMPT.format(results=results, answer=out["answer"][:4000])).text
            try:
                verdict = json.loads(re.search(r"\{.*\}", text, re.S).group(0))
            except (AttributeError, ValueError):  # a reply cut short, or a reason with stray quotes, still has its score
                verdict = {"score": re.search(r'"score"\s*:\s*([\d.]+)', text).group(1), "reason": text}
            value = float(verdict["score"])
            return (value if value in (0.0, 0.5, 1.0) else 0.0), str(verdict.get("reason", ""))[:300]
        except Exception:  # noqa: BLE001
            continue
    return 0.0, f"check failed, last reply: {text[:200]!r}"


def _base(variant: str) -> str:
    return variant.removeprefix("sheet-").split("-")[0]


def score(variant: str, out: dict[str, Any], user: str, use_judge: bool = True) -> dict[str, tuple[float, str]]:
    words = len(out["answer"].split())
    brief, rubric = VARIANTS[_base(variant)]
    if variant.startswith("sheet-"):  # the judge otherwise marks notes down for not looking anything up
        rubric += (" The app looked up the facts before the note was written and gave them to the writer, so the note "
                   "makes no tool calls. Don't mark it down for that.")
    return {
        "filler": filler(variant, out, user),
        "on_list": on_list(variant, out, user),
        "length": (float(0 < words <= MAX_WORDS), f"{words} words"),
        **ask_eval.basics(out, user),
        **({"judge": ask_eval.judge(variant, brief, out, rubric), "grounded": grounded(out)} if use_judge else {}),
    }


def filler(variant: str, out: dict[str, Any], user: str) -> tuple[float, str]:
    """0 when the note pads itself out with the episode count or three or more of the anime's genres, which the first
    live note did and which reads like a template after a week."""
    text = out["answer"].lower()
    anime = subject(variant, out, user)
    genres = [r["g"] for r in db.run("MATCH (:Anime {id: $a})-[:HAS_GENRE]->(g:Genre) RETURN toLower(g.name) AS g", a=anime)] if anime else []
    named = [g for g in genres if g in text]
    if "episode" in text:
        return 0.0, "mentions episodes"
    return (0.0 if len(named) >= 3 else 1.0), f"names {len(named)} of its genres: {', '.join(named)}"


def different_days(variant: str, runs: list[tuple[str, str, dict[str, Any]]]) -> tuple[float, str]:
    """The share of users whose notes on different days are about different anime, from (user, date, output) triples."""
    by_user: dict[str, list[int | None]] = {}
    for user, _, out in sorted(runs, key=lambda r: r[1]):
        by_user.setdefault(user, []).append(subject(variant, out, user))
    both = [u for u, s in by_user.items() if len(s) > 1]
    differ = [u for u in both if None not in by_user[u] and len(set(by_user[u])) == len(by_user[u])]
    return (len(differ) / len(both) if both else 0.0), f"{len(differ)} of {len(both)} users got a different anime each day"


def _system(variant: str) -> str:
    return NOTE_SYSTEM if variant.endswith("-note") else ""


def _trace_test_users() -> None:
    """Let this process trace the test users, whose lists are made up. Other users stay as LANGSMITH_TRACE_USERS has them."""
    have = [u for u in os.getenv("LANGSMITH_TRACE_USERS", "").split(",") if u.strip()]
    os.environ["LANGSMITH_TRACE_USERS"] = ",".join([*have, *(t[0] for t in TEST_USERS)])


# --------------------------------------------------------------------------- runners

async def run_local(variant: str) -> list[dict[str, Any]]:
    results = []
    try:
        for user in users_to_run():
            out = await note(variant, user, DATES[-1])
            with users.use_user(user):
                results.append({"user": user, "out": out, "scores": score(variant, out, user)})
    finally:
        await ask_graph.close()
    return results


async def run_langsmith(variant: str, prefix: str, repetitions: int) -> str:
    from langsmith import Client, aevaluate

    client = Client()
    wanted = [{"user": u, "date": d} for u in users_to_run() for d in DATES]
    if client.has_dataset(dataset_name=DATASET):
        ds = client.read_dataset(dataset_name=DATASET)
        have = {(e.inputs["user"], e.inputs["date"]) for e in client.list_examples(dataset_id=ds.id)}
    else:
        ds = client.create_dataset(DATASET, description="One user on one day, for experiments with Aniweb's daily anime note.")
        have = set()
    new = [w for w in wanted if (w["user"], w["date"]) not in have]
    if new:
        client.create_examples(dataset_id=ds.id, examples=[{"inputs": w, "outputs": {}} for w in new])

    brief = VARIANTS[_base(variant)][0]

    async def target(inputs: dict[str, Any]) -> dict[str, Any]:
        # The tool results stay whole, since the fact check reads them from here.
        return await note(variant, inputs["user"], inputs["date"])

    def evaluator(inputs: dict[str, Any], outputs: dict[str, Any]) -> dict[str, Any]:
        with users.use_user(inputs["user"]):
            scores = score(variant, outputs, inputs["user"])
        return {"results": [{"key": k, "score": v, "comment": c} for k, (v, c) in scores.items()]}

    def across_days(runs: list[Any], examples: list[Any]) -> dict[str, Any]:
        value, comment = different_days(variant, [(e.inputs["user"], e.inputs["date"], r.outputs or {}) for r, e in zip(runs, examples)])
        return {"key": "different_days", "score": value, "comment": comment}

    try:
        results = await aevaluate(
            target, data=DATASET, evaluators=[evaluator], summary_evaluators=[across_days],
            experiment_prefix=f"{prefix}-{variant}", max_concurrency=2, num_repetitions=repetitions,
            metadata={"variant": variant, "brief": brief, "note_system": bool(_system(variant)), "strict": "-strict" in variant, "link": "-link" in variant, "checker": next((CHECKERS[c] for c in CHECKERS if f"-{c}" in variant), ""), "model": os.getenv("OPENROUTER_MODEL", ""),
                      "judge": ask_eval.JUDGE_MODEL, "repetitions": repetitions},
        )
        return results.experiment_name
    finally:
        await ask_graph.close()


def main(variants: list[str], langsmith: bool, prefix: str, repetitions: int = 1) -> None:
    unknown = [v for v in variants if _base(v) not in VARIANTS]
    if unknown:
        raise SystemExit(f"Unknown variant {', '.join(unknown)}. There are {', '.join(VARIANTS)}, each also with -note or sheet-.")
    seed_test_users()
    _trace_test_users()
    for variant in variants:
        if langsmith:
            print("Experiment:", asyncio.run(run_langsmith(variant, prefix, repetitions)))
            continue
        for r in asyncio.run(run_local(variant)):
            s = r["scores"]
            print(f"\n=== {variant} for {r['user']} ({r['out']['seconds']}s) " + " ".join(f"{k}={v:.1f}" for k, (v, _) in s.items()))
            print(f"on list: {s['on_list'][1]}. judge: {s['judge'][1]} grounded: {s['grounded'][1]}")
            print(r["out"]["answer"])
