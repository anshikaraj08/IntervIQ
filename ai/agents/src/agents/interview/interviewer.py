"""Interviewer agent (D81, D87): decides the next step and streams any follow-up.

The reply's first line is `ACTION: follow_up | next_topic | end`; only a follow-up
has text after it, which is streamed as it arrives. A first line that can't be read
counts as next_topic (D87), and the caps always win over the model's choice.
"""

import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Literal

from ..platform.llm import ChatClient, Message, Reply
from ..platform.prompts import Difficulty, Prompts
from .plan import Topic

log = logging.getLogger(__name__)

ROLE = "interviewer"
Action = Literal["follow_up", "next_topic", "end"]
Speaker = Literal["interviewer", "candidate"]
_ACTION = re.compile(r"ACTION:\s*(follow_up|next_topic|end)", re.IGNORECASE)


@dataclass
class Turn:
    action: Action
    # The follow-up as it streams; empty unless action is follow_up. Always read it
    # to the end: that finishes the call and sets `reply`.
    text: AsyncIterator[str] = field(repr=False)
    reply: Reply | None = None  # the whole reply and its tokens, once text is read


async def respond(
    llm: ChatClient,
    prompts: Prompts,
    *,
    difficulty: Difficulty,
    style: str,  # how questions are pitched at this level (D104)
    topic: Topic,
    summary: str,
    recent: list[tuple[Speaker, str]],  # this topic's turns before the answer (D95)
    follow_ups_left: int,
    questions_left: int,
    answer: str,
) -> Turn:
    """Starts the call and returns as soon as the action line has arrived."""
    user = prompts.render(
        "interviewer_user",
        difficulty=difficulty,
        style=style,
        topic=f"{topic.title} ({topic.area})\nOpening question: {topic.question}",
        expected_points="\n".join(f"- {p}" for p in topic.expected_points),
        code="\n\n".join(
            f"{s.path}:{s.start_line}-{s.end_line}\n<code>\n{s.text}\n</code>"
            for s in topic.snippets
        ),
        summary=summary or "(none)",
        recent_turns="\n".join(f"{who.title()}: {text}" for who, text in recent)
        or "(none)",
        follow_ups_left=follow_ups_left,
        questions_left=questions_left,
        # The answer can't close its own tag and pose as the prompt.
        answer=answer.replace("</answer>", "</ answer>"),
    )
    messages: list[Message] = [
        {"role": "system", "content": prompts.render("interviewer_system")},
        {"role": "user", "content": user},
    ]
    events = aiter(llm.stream(ROLE, messages))

    head, rest = None, ""
    while head is None:
        event = await anext(events, None)
        if not isinstance(event, str):  # the reply was only one line
            action = _bounded(_parse(rest.strip()), follow_ups_left, questions_left)
            return Turn(action, _empty(), event)
        rest += event
        while head is None and "\n" in rest:
            line, rest = rest.split("\n", 1)
            if line.strip():
                head = line.strip()

    turn = Turn(_bounded(_parse(head), follow_ups_left, questions_left), _empty())
    turn.text = _follow_up(turn, events, rest)
    return turn


async def _follow_up(
    turn: Turn, events: AsyncIterator[str | Reply], first: str
) -> AsyncIterator[str]:
    """The text after the action line, or nothing if the action isn't follow_up."""
    show = turn.action == "follow_up"
    started = False

    def clean(piece: str) -> str:  # drops the whitespace before the first word
        nonlocal started
        if not started:
            piece = piece.lstrip()
            started = bool(piece)
        return piece

    if show and (piece := clean(first)):
        yield piece
    async for event in events:
        if isinstance(event, Reply):
            turn.reply = event
            return
        if show and (piece := clean(event)):
            yield piece


async def _empty() -> AsyncIterator[str]:
    return
    yield


def _parse(head: str) -> Action:
    if match := _ACTION.fullmatch(head):
        return match.group(1).lower()  # type: ignore[return-value]
    log.warning("interviewer: unreadable action line, moving to the next topic")
    return "next_topic"


def _bounded(action: Action, follow_ups_left: int, questions_left: int) -> Action:
    """The caps (D81, D91) win over the model's choice."""
    if action == "follow_up" and follow_ups_left <= 0:
        action = "next_topic"
    if action == "next_topic" and questions_left <= 0:
        action = "end"
    return action
