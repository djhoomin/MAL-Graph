"""Experiments for "Your daily anime", a note the agent writes once a day about what a user is watching or plans to watch.

What the note should say is still open, so each variant is a different brief for the Ask agent, and each run of a variant
is a LangSmith experiment on the same dataset, to compare side by side there. An example is one user on one day. The
users are the MAL_USERNAME list plus made-up test lists seeded into the local graph, so the notes get tried on tastes
unlike the owner's without sending anyone else's list to LangSmith.

A variant ending in "-note" runs the same brief with NOTE_SYSTEM added to the agent's system prompt, which writes for
a note shown on its own instead of a chat.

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

DATASET = "aniweb-daily"
DATES = ["2026-12-08", "2026-12-09"]  # two days per user, to see whether the note changes from day to day
MAX_WORDS = 150  # the briefs ask for under 120, with some slack

VARIANTS = {
    "open": (
        "Today is {date}. Write my daily anime note for today. Look at what I'm watching and what I plan to watch, find "
        "the one thing about it you think I'd most enjoy hearing today, and tell me in under 120 words.",
        "A good note is about the user's own watching or plan-to-watch list, tells them one specific thing they likely "
        "didn't know or hadn't connected, such as a shared voice actor, director or source, and reads like a friendly "
        "daily note: short, concrete and worth opening the app for. Generic praise or a list of facts is weak.",
    ),
    "pick": (
        "Today is {date}. Write my daily anime note for today. Pick one anime from my plan-to-watch list for me to start "
        "today, and tell me why in under 120 words, drawing on what I'm watching now or have rated highly.",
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

# Made-up users: (name, genre, how far down the genre's most popular TV anime their list starts). Each completes 20,
# watches 2 and plans 10.
TEST_USERS = [("eval_action", "Action", 0), ("eval_cozy", "Slice of Life", 0), ("eval_romance", "Romance", 10)]
WANTED = {"open": ["watching", "plan_to_watch"], "pick": ["plan_to_watch"]}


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


def grounded(out: dict[str, Any]) -> tuple[float, str]:
    """A second model's check of the note's facts against the tool results, from 0 to 1."""
    import json
    import re

    from langchain_openai import ChatOpenAI

    model = ChatOpenAI(model=ask_eval.JUDGE_MODEL, api_key=settings.openrouter_api_key, base_url=settings.openrouter_base,
                       temperature=0, max_tokens=1000)
    results = "\n\n".join(f"{r['name']}: {r['content']}" for r in out.get("results", []))[-30000:] or "none"
    text = ""
    for _ in range(2):  # one retry, for a reply cut short or without JSON
        try:
            text = model.invoke(GROUNDED_PROMPT.format(results=results, answer=out["answer"][:4000])).text
            verdict = json.loads(re.search(r"\{.*\}", text, re.S).group(0))
            value = float(verdict["score"])
            return (value if value in (0.0, 0.5, 1.0) else 0.0), str(verdict.get("reason", ""))[:300]
        except Exception:  # noqa: BLE001
            continue
    return 0.0, f"check failed, last reply: {text[:200]!r}"


def _base(variant: str) -> str:
    return variant.removesuffix("-note")


def score(variant: str, out: dict[str, Any], user: str, use_judge: bool = True) -> dict[str, tuple[float, str]]:
    words = len(out["answer"].split())
    brief, rubric = VARIANTS[_base(variant)]
    return {
        "on_list": on_list(variant, out, user),
        "length": (float(0 < words <= MAX_WORDS), f"{words} words"),
        **ask_eval.basics(out, user),
        **({"judge": ask_eval.judge(variant, brief, out, rubric), "grounded": grounded(out)} if use_judge else {}),
    }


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
            with users.use_user(user):
                out = await ask_eval.ask(VARIANTS[_base(variant)][0].format(date=DATES[0]), _system(variant), results=True)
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
        with users.use_user(inputs["user"]):
            # The tool results stay whole, since the fact check reads them from here.
            return await ask_eval.ask(brief.format(date=inputs["date"]), _system(variant), results=True)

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
            metadata={"variant": variant, "brief": brief, "note_system": bool(_system(variant)), "model": os.getenv("OPENROUTER_MODEL", ""),
                      "judge": ask_eval.JUDGE_MODEL, "repetitions": repetitions},
        )
        return results.experiment_name
    finally:
        await ask_graph.close()


def main(variants: list[str], langsmith: bool, prefix: str, repetitions: int = 1) -> None:
    unknown = [v for v in variants if _base(v) not in VARIANTS]
    if unknown:
        raise SystemExit(f"Unknown variant {', '.join(unknown)}. There are {', '.join(VARIANTS)}, each also with -note.")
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
