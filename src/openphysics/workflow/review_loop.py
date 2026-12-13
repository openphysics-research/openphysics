"""Dispatch on one target revision, from its briefs, reports and present staffing."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from functools import cached_property

from ..store.communications import brief_payload_is_abandoned


def blessing(brief):
    """Only a complete portable mark can supersede other reads."""
    mark = brief["payload"].get("loop_blessing")
    if (isinstance(mark, dict) and isinstance(mark.get("id"), str) and mark["id"]
            and isinstance(mark.get("supersedes"), list)
            and all(isinstance(bid, str) and bid for bid in mark["supersedes"])):
        return mark
    return None


@dataclass(frozen=True)
class Member:
    roles: frozenset[str]
    critic_roles: frozenset[str]  # The Critic an author induces.
    critic: bool
    analyst: bool
    main: bool

    @property
    def reviewed(self) -> bool:
        return bool(self.critic_roles) or self.critic


@dataclass
class BriefWrite:
    payload: dict = field(default_factory=dict)
    refusal: str | None = None
    reuse: dict | None = None
    warning: str | None = None


@dataclass
class Dispatch:
    state: str
    side: str | None
    round: int | None
    keys: tuple[str, ...] = ()
    brief_ids: tuple[str, ...] = ()
    required_tool: str | None = None
    refusal_id: str | None = None
    predecessors: dict[str, dict[str, str]] = field(default_factory=dict)

    rounds: dict[str, int] = field(default_factory=dict)
    required_tools: dict[str, str] = field(default_factory=dict)
    can_request_blessing: bool = False

    @classmethod
    def for_keys(cls, side, rounds):
        keys = tuple(rounds)
        numbers = set(rounds.values())
        common = next(iter(numbers)) if len(numbers) == 1 else None
        return cls("dispatch" if len(keys) == 1 else "choose", side, common, keys,
                   rounds=rounds if common is None else {})

    @property
    def proposal(self) -> dict | None:
        if self.state == "dispatch" and len(self.keys) == 1:
            return {"role_set": self.keys[0], "round": self.round}
        return None

    @property
    def continues(self) -> bool:
        return self.state in {"dispatch", "choose", "open"}


@dataclass
class ReviewLoop:
    members: dict[str, Member]
    grants: dict[str, frozenset[str] | None]
    briefs: list[dict]
    reports: list[dict]
    reported: list[tuple[str, int]]
    review_off: bool
    pending_kinds: set[str] = field(default_factory=set)
    author_ids: set[str] = field(init=False)
    read_ids: set[str] = field(init=False)
    core: frozenset[str] | None = field(init=False)
    contested: bool = field(init=False)

    def __post_init__(self):
        answered = {r["brief_id"] for r in self.reports}
        self.all_open = []
        self.open = []
        self.read_ids = set()
        self.by_id = {b["id"]: b for b in self.briefs}
        self.abandoned = set()
        self._fingerprint_rows = []
        for b in self.briefs:
            bid, key, payload = b["id"], b["role_set"], b["payload"]
            abandoned = brief_payload_is_abandoned(payload)
            if abandoned:
                self.abandoned.add(bid)
            member = self.members.get(key)
            if not abandoned and bid not in answered:
                self.all_open.append(b)
                if not (member and member.analyst):
                    self.open.append(b)
            if member and member.analyst:
                continue
            read = bid in answered or (
                payload.get("read_before_abandonment") is True if abandoned
                else payload.get("resolved_success_criteria") is not None
            )
            if read and member and member.reviewed:
                self.read_ids.add(bid)
            self._fingerprint_rows.append((bid, key, b["round"], abandoned, read, payload))
        self.reports = [r for r in self.reports if r["brief_id"] not in self.abandoned]
        # Report updates (including re-reporting a slot) invalidate an outstanding decision.
        self._fingerprint_rows.extend(
            (r["id"], r["role_set"], r["round"], r["payload"])
            for r in self.reports if not self.is_analyst(r["role_set"])
        )
        resets = {bid: mark for bid in self.read_ids if (mark := blessing(self.by_id[bid]))}
        superseded = {old for mark in resets.values() for old in mark.get("supersedes", [])}
        self.active = self.read_ids - superseded
        self.author_ids = {bid for bid in self.active if not self.member_for(bid).critic}
        self.core = None
        for bid in self.author_ids:
            roles = self.member_for(bid).roles
            self.core = roles if self.core is None else self.core & roles
        self.critic_first = {self.member_for(bid).roles for bid in self.active
                             if self.member_for(bid).critic and not self.author_ids}
        self.blessed_ids = resets.keys() - superseded
        author_projections = {self.member_for(bid).critic_roles for bid in self.author_ids}
        conflicting_critic = any(
            self.member_for(bid).critic and self.member_for(bid).roles not in author_projections
            for bid in self.blessed_ids
        )
        self.contested = (self.core == frozenset() or len(self.blessed_ids) > 1
                          or len(self.critic_first) > 1 or bool(self.author_ids and conflicting_critic))
        self.history_reports = [
            r for r in self.reports if r["brief_id"] not in superseded
            and not self.is_analyst(r["role_set"])
        ]
        reviewed = [r for r in self.history_reports if r["role_set"] not in self.members
                    or self.members[r["role_set"]].reviewed]
        self.history_reports = sorted(reviewed or self.history_reports, key=self.report_order)
        self.live_reports = [r for r in self.history_reports if r["role_set"] in self.members]

    @cached_property
    def fingerprint(self) -> str:
        # Only a refusal or a recorded request needs a digest.
        rows = sorted(self._fingerprint_rows, key=lambda row: row[0])
        return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def member_for(self, bid):
        return self.members[self.by_id[bid]["role_set"]]

    def is_analyst(self, key):
        member = self.members.get(key)
        return bool(member and member.analyst)

    def report_order(self, report):
        member = self.members.get(report["role_set"])
        return (report["round"] if report["round"] is not None else -1,
                bool(member and member.critic), report["created_at"], report["id"])

    def newest(self, critic):
        return next((r for r in reversed(self.live_reports)
                     if self.members[r["role_set"]].critic == critic), None)

    def author_score(self, key):
        member = self.members[key]
        if member.main or member.critic or member.analyst or self.contested:
            return 0
        if self.critic_first and self.critic_first != {member.critic_roles}:
            return 0
        if self.core is not None:
            return len(member.roles & self.core) if member.reviewed else 0
        return 1

    def scores(self, side: str) -> dict[str, int]:
        author = self.newest(False)
        scores = {}
        critics = {self.members[key].roles: key for key in self.grants
                   if key in self.members and self.members[key].critic}
        for key in self.grants:
            if key not in self.members or not (score := self.author_score(key)):
                continue
            member = self.members[key]
            if (author and not self.members[author["role_set"]].reviewed
                    and not member.reviewed and key != author["role_set"]):
                continue
            if side == "author":
                scores[key] = score
            elif critic := critics.get(member.critic_roles):
                scores[critic] = max(score, scores.get(critic, 0))
        if side == "critic" and author and not self.contested:
            paired = critics.get(self.members[author["role_set"]].critic_roles)
            if paired and (not self.critic_first or self.members[paired].roles in self.critic_first):
                scores[paired] = max(scores.values(), default=0) + 1
        return scores

    @cached_property
    def open_briefs_allow_loop_change(self):
        return all((peer := self.members.get(b["role_set"])) and peer.reviewed for b in self.open)

    def changes_loop(self, key, ordinary):
        member = self.members.get(key)
        if not member or not member.reviewed or ordinary.state == "settled":
            return False
        if not self.open_briefs_allow_loop_change:
            return False
        side = "critic" if member.critic else "author"
        return ordinary.state == "blessing" or key not in self.scores(side)

    def previous_closed_critic_round(self):
        closed = {}
        judged = set(self.reported)
        for report in self.reports:
            key, number = report["role_set"], report["round"]
            member = self.members.get(key)
            if number is not None and (member.critic if member else (key, number) in judged):
                closed[number] = max(closed.get(number, ""), report["created_at"])
        numbers = sorted(closed, reverse=True)
        return (numbers[1], closed[numbers[1]]) if len(numbers) > 1 else None

    def tool_needed(self, key: str) -> str | None:
        grant = self.grants[key]
        if grant is None:
            return None
        critic = self.members[key].critic
        if "prenode" in self.pending_kinds:
            tool = "comm.judge_prenode" if critic else "graph.store_prenode"
            if tool not in grant:
                return tool
        if critic and self.pending_kinds & {"file", "directory"} and "comm.judge_file" not in grant:
            return "comm.judge_file"
        if critic and "target_completion" in self.pending_kinds and "comm.judge_target_completion" not in grant:
            return "comm.judge_target_completion"
        return None

    def round_taken(self, key, number):
        member = self.members[key]
        for other, value in self.reported:
            if value > number:
                return True
            if value == number and other != key:
                author = self.members.get(other)
                if not (member.critic and author and member.roles == author.critic_roles):
                    return True
        return False

    def next_round(self, key):
        highest = max((n for _, n in self.reported), default=-1)
        author = self.newest(False)
        if self.members[key].critic and author is not None:
            number = max(highest, author["round"] or 0)
            if not self.round_taken(key, number) and not any(
                r["role_set"] == key and r["round"] == number for r in self.reports
            ):
                return number
        latest = max((r["round"] for r in self.live_reports if r["round"] is not None), default=-1)
        return max(highest, latest) + 1

    def links(self, key):
        member = self.members[key]
        if member.analyst:
            return {}
        author, critic = self.newest(False), self.newest(True)
        if member.critic:
            return {"author_report_id": author["id"]} if author else {}
        links = {"critic_report_id": critic["id"]} if critic and member.reviewed else {}
        if author and ((member.reviewed and self.review_off)
                       or (not member.reviewed and key == author["role_set"])):
            links["prior_report_id"] = author["id"]
        return links

    def takeover(self, key, stale):
        """The writable slot, survivor and exact retirements for this allowance."""
        number = self.next_round(key)
        peers = [b for b in self.open if (m := self.members.get(b["role_set"])) and m.reviewed]
        # Never overwrite a fetched brief. Advance beyond the work being replaced.
        pinned = [b["round"] for b in peers if b["id"] in self.read_ids and b["round"] is not None]
        same_rounds = {b["round"] for b in peers if b["role_set"] == key and b["id"] not in stale}
        reserved = next(iter(same_rounds)) if len(same_rounds) == 1 else None
        if reserved is not None and not self.round_taken(key, reserved):
            number = reserved
        elif pinned:
            number = max(number, max(pinned) + 1)
        if stale:
            number = max(number, max(n for _, n in self.reported) + 1)
        same = sorted(b["id"] for b in peers if b["role_set"] == key and b["round"] == number)
        survivor = same[0] if same else None
        retired = {b["id"] for b in peers if b["role_set"] != key or b["id"] in same[1:]
                   or b["id"] in stale}
        return number, survivor, retired

    def occupied_slot(self, key, number, retire):
        """The write's own open brief and the first other brief that would still occupy the loop."""
        occupied = [b for b in self.open if b["id"] not in retire]
        own = next((b for b in occupied if b["role_set"] == key and b["round"] == number), None)
        return own, next((b for b in occupied if b is not own), None)

    def open_action(self, brief):
        key = brief["role_set"]
        member = self.members.get(key)
        return Dispatch("open", "critic" if member and member.critic else "author", brief["round"],
                        (key,), (brief["id"],))

    def with_requests(self, ordinary: Dispatch, requests: dict, stale: set[str]) -> Dispatch:
        if not requests:
            return ordinary
        allowed = tuple(key for key, request in requests.items() if request["status"] == "allowed")
        if not allowed:
            ordinary.refusal_id = next(iter(requests.values()))["id"]
            if ordinary.continues or ordinary.state == "fresh":
                return ordinary
            return Dispatch("blessing", None, None, refusal_id=ordinary.refusal_id)

        staffed = [key for key in allowed if key in self.grants and key in self.members]
        rounds = {}
        required_tools = {}
        blocking_brief = None
        for key in staffed:
            number, _, retire = self.takeover(key, stale)
            _, other = self.occupied_slot(key, number, retire)
            if other is not None:
                if blocking_brief is None:
                    blocking_brief = other
            elif needed := self.tool_needed(key):
                required_tools[key] = needed
            else:
                rounds[key] = number
        sides = {requests[key]["side"] for key in rounds or allowed}
        side = next(iter(sides)) if len(sides) == 1 else None
        if rounds:
            return Dispatch.for_keys(side, rounds)
        if blocking_brief is not None:
            return self.open_action(blocking_brief)
        if ordinary.continues or ordinary.state == "fresh":
            return ordinary
        return Dispatch("restaff", side, None, allowed,
                        required_tool=next(iter(required_tools.values()), None),
                        required_tools=required_tools)

    def decision(self, stale: set[str]) -> Dispatch:
        author, critic = self.newest(False), self.newest(True)
        reserved = [b for b in self.open if b["id"] not in stale]
        # An unread blessed replacement still reserves its slot while its
        # predecessors are contested. Its reset begins only when it is read.
        if len(reserved) > 1 or (self.contested and not (reserved and blessing(reserved[0]))):
            action = Dispatch("blessing", None, None, brief_ids=tuple(b["id"] for b in reserved))
            action.can_request_blessing = any(self.changes_loop(key, action) for key in self.grants)
            return action
        if reserved:
            return self.open_action(reserved[0])
        if not (author or critic or self.read_ids or stale):
            return Dispatch("fresh", "author", max((n+1 for _, n in self.reported), default=0))
        side = "author"
        if stale or (author and self.members[author["role_set"]].reviewed and not self.review_off
                     and (not critic or (author["round"] or 0) > (critic["round"] or 0))):
            side = "critic"
        scores = self.scores(side)
        if author and not self.members[author["role_set"]].reviewed and not self.author_ids:
            scores = {k: v for k, v in scores.items() if k == author["role_set"]}
        workable = {key: score for key, score in scores.items() if not self.tool_needed(key)}
        if not workable:
            tool = next((self.tool_needed(key) for key in scores), None)
            return Dispatch("restaff", side, None, required_tool=tool)
        highest_score = max(workable.values())
        best = tuple(sorted(k for k in workable if workable[k] == highest_score))
        floor = max((n for _, n in self.reported), default=-1) + 1
        return Dispatch.for_keys(side, {k: floor if stale else self.next_round(k) for k in best})
