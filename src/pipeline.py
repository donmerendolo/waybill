from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from copy import copy
from dataclasses import dataclass, field, replace
from datetime import datetime

from apps.channels.models import Stream
from django.db.models import Q

from ._jinja import extract_template_variables
from .matchers import build_matcher, build_q_filter
from .matchers.base import WaybillMatcherBase
from .schedule import EpgGuide
from .schedule import evaluate as evaluate_schedule
from .transformers import build_transformer
from .validators import build_validator
from .validators.base import (
    WaybillChannelValidatorBase,
    WaybillMemberValidatorBase,
    WaybillStreamValidatorBase,
)
from .types.config import (
    ConfigEpgSchedule,
    ConfigGroup,
    ConfigMember,
    ConfigPriorities,
    ConfigProfile,
    ConfigVariable,
    OrderStreamsBy,
    stream_sort_criteria,
    WaybillConfig,
)
from .plan import assemble_member_plan
from .types.plan import (
    ChannelPlan,
    GroupPlan,
    DroppedRecord,
    MemberPlan,
    ProfilePlan,
    StreamRecord,
    TransformStep,
    ValidatorViolation,
    VariableEvent,
    WaybillPlan,
)

CHUNK_SIZE = 1000


def active_accounts_q() -> "Q":
    """Streams of enabled M3U accounts, plus streams without an account.

    Dispatcharr leaves disabled accounts' streams in the database and hides
    them everywhere (``exclude(m3u_account__is_active=False)``); Waybill must
    not put them in channels either.
    """
    return Q(m3u_account__isnull=True) | Q(m3u_account__is_active=True)


class AllStreams:
    """Every stream, loaded once per plan and shared by unfiltered members.

    Members whose matchers cannot be pre-filtered in the database (for example
    ones with pre-transformers) need every stream. Loading the table once per
    plan instead of once per member keeps apply time flat as manifests grow.
    """

    def __init__(self, chunk_size: int = CHUNK_SIZE) -> None:
        self._chunk_size = chunk_size
        self._streams: "list[Stream] | None" = None

    def get(self) -> "list[Stream]":
        if self._streams is None:
            self._streams = list(
                Stream.objects.filter(
                    build_q_filter([]) & active_accounts_q()
                ).iterator(chunk_size=self._chunk_size)
            )
        return self._streams


class AccountNames:
    """M3U account id -> name, loaded once per plan when an m3uOrder is used."""

    def __init__(self) -> None:
        self._names: "dict[int, str] | None" = None

    def _load(self) -> "dict[int, str]":
        if self._names is None:
            from apps.m3u.models import M3UAccount

            self._names = dict(M3UAccount.objects.values_list("id", "name"))
        return self._names

    def name(self, account_id: "int | None") -> "str | None":
        if account_id is None:
            return None
        return self._load().get(account_id)

    def unknown(self, names: "list[str]") -> "list[str]":
        """Names (in the given order) that match no M3U account, ignoring case."""
        known = {n.casefold() for n in self._load().values()}
        return [n for n in names if n.casefold() not in known]


def _stream_key(keys: "Iterable[str]", stream: "Stream") -> "str | None":
    """First key (in manifest order) that is part of the stream's URL or equals its hash.

    Keys rank individual feeds, which can share a name, so names are deliberately
    not used; a key whose feed has gone away simply stops matching.
    """
    stream_hash = getattr(stream, "stream_hash", None) or ""
    url = getattr(stream, "url", None) or ""
    for key in keys:
        if key in url or key == stream_hash:
            return key
    return None


def _name_tag(
    patterns: "list[tuple[str, re.Pattern[str]]]", stream: "Stream"
) -> "str | None":
    """First tag (in manifest order) found as a whole word in the stream's
    original name, ignoring case and Unicode decoration (NFKC)."""
    name = unicodedata.normalize("NFKC", getattr(stream, "name", None) or "")
    for tag, pattern in patterns:
        if pattern.search(name):
            return tag
    return None


def _short(key: str) -> str:
    return key if len(key) <= 12 else key[:8] + "\u2026"


@dataclass
class PriorityScope:
    """One scope's `priorities` (profile, group or member). Points from every
    scope that applies to a stream add up. `matched` collects the stream keys
    that fitted some stream, so keys that fit none can be reported."""

    where: str  # "profile", "group" or "member", for the plan's breakdown
    m3u: dict[str, int] = field(default_factory=dict)  # casefolded name -> points
    streams: dict[str, int] = field(default_factory=dict)
    names: dict[str, int] = field(default_factory=dict)
    matched: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        # Whole word: not inside a longer word, so HD does not fit FHD or UHD.
        self._name_patterns = [
            (
                tag,
                re.compile(
                    rf"(?<!\w){re.escape(unicodedata.normalize('NFKC', tag))}(?!\w)",
                    re.IGNORECASE,
                ),
            )
            for tag in self.names
        ]

    @classmethod
    def build(
        cls,
        where: str,
        block: "ConfigPriorities | None",
        legacy_streams: "dict[str, int] | None" = None,
    ) -> "PriorityScope | None":
        m3u = {k.casefold(): v for k, v in (block.m3u if block else {}).items()}
        streams = {**(block.streams if block else {}), **(legacy_streams or {})}
        names = dict(block.names) if block else {}
        if not m3u and not streams and not names:
            return None
        return cls(where=where, m3u=m3u, streams=streams, names=names)

    def points(
        self, account: "str | None", stream: "Stream"
    ) -> "list[tuple[int, str]]":
        """(points, label) contributions of this scope to the stream."""
        out: list[tuple[int, str]] = []
        if account and account.casefold() in self.m3u:
            out.append((self.m3u[account.casefold()], f"m3u {account}"))
        key = _stream_key(self.streams, stream) if self.streams else None
        if key is not None:
            self.matched.add(key)
            out.append((self.streams[key], f"stream {_short(key)}"))
        tag = _name_tag(self._name_patterns, stream) if self.names else None
        if tag is not None:
            out.append((self.names[tag], f"name {tag}"))
        return out


class MemberPipeline:
    """Encapsulates matcher and transformer instances for a single ConfigMember."""

    def __init__(
        self,
        member: ConfigMember,
        inherited_stream_profile: "str | None" = None,
        inherited_order_streams_by: "OrderStreamsBy | list[OrderStreamsBy] | None" = None,
        inherited_variables: "dict[str, ConfigVariable] | None" = None,
        inherited_m3u_order: "list[str] | None" = None,
        inherited_priorities: "list[PriorityScope] | None" = None,
    ) -> None:
        self._member = member
        own = PriorityScope.build("member", member.priorities, member.stream_priorities)
        self._own_priorities = own
        self._priority_scopes: list[PriorityScope] = [
            *(inherited_priorities or []),
            *([own] if own is not None else []),
        ]
        self._m3u_order: list[str] = (
            member.m3u_order if member.m3u_order is not None else inherited_m3u_order
        ) or []
        self._m3u_rank: dict[str, int] = {}
        for i, account in enumerate(self._m3u_order):
            self._m3u_rank.setdefault(account.casefold(), i)
        self._effective_stream_profile: str | None = (
            member.stream_profile or inherited_stream_profile
        )
        self._effective_order_streams_by: (
            OrderStreamsBy | list[OrderStreamsBy] | None
        ) = member.order_streams_by or inherited_order_streams_by
        # Outer scope variables; shadowed by member-level definitions.
        self._predefined_vars_config: dict[str, ConfigVariable] = {
            **(inherited_variables or {}),
            **member.variables,
        }
        self._matchers: list[WaybillMatcherBase] = [
            build_matcher(cfg) for cfg in member.matchers
        ]
        self._transformers = [build_transformer(cfg) for cfg in member.transformers]
        # Fields actually needed by matchers and their pre-transformers — drives .only() to keep ORM objects lean
        self._required_fields: set[str] = (
            {cfg.field for cfg in member.matchers}
            | {t.field for cfg in member.matchers for t in cfg.transformers}
            | {"id", "name", "tvg_id", "logo_url"}
        )
        if OrderStreamsBy.QUALITY in stream_sort_criteria(
            self._effective_order_streams_by
        ):
            self._required_fields.add("stream_stats")
        self._needs_account = bool(self._m3u_order) or any(
            scope.m3u for scope in self._priority_scopes
        )
        if self._needs_account:
            self._required_fields.add("m3u_account")
        if any(scope.streams for scope in self._priority_scopes):
            self._required_fields |= {"stream_hash", "url"}
        self._matcher_descs: list[str] = [m.describe() for m in self._matchers]
        self._transformer_descs: list[str] = [t.describe() for t in self._transformers]

        _all_validators = [build_validator(cfg) for cfg in member.validators]
        self._validator_descs: list[str] = [v.describe() for v in _all_validators]
        # Partition into stream-level and channel-level, preserving 1-based original indices
        self._stream_validator_pairs: list[
            tuple[WaybillStreamValidatorBase, str, int]
        ] = [
            (v, self._validator_descs[i], i + 1)
            for i, v in enumerate(_all_validators)
            if isinstance(v, WaybillStreamValidatorBase)
        ]
        self._channel_validator_pairs: list[
            tuple[WaybillChannelValidatorBase, str, int]
        ] = [
            (v, self._validator_descs[i], i + 1)
            for i, v in enumerate(_all_validators)
            if isinstance(v, WaybillChannelValidatorBase)
        ]
        self._member_validator_pairs: list[
            tuple[WaybillMemberValidatorBase, str, int]
        ] = [
            (v, self._validator_descs[i], i + 1)
            for i, v in enumerate(_all_validators)
            if isinstance(v, WaybillMemberValidatorBase)
        ]

    def required_fields(self) -> set[str]:
        return self._required_fields

    def _match_and_collect_captures(
        self,
        stream: "Stream",
        predefined_values: "dict[str, str]",
        matcher_descs: "list[str]",
    ) -> "tuple[bool, dict[str, str], dict[str, str], list[VariableEvent]]":
        """Run all matchers against *stream*, collecting named capture groups.

        Returns ``(True, declared_vars, acc_vars, events)`` when all matchers
        accept the stream.

        - ``declared_vars`` contains only captures whose group name matches a
          key declared in the member's resolved variables block (profile/group/
          member scope).  This is the dict passed to main transformers.
        - ``acc_vars`` is the full accumulated scope (predefined + **all**
          captures regardless of declaration).  It is threaded through
          subsequent matcher ``match_and_capture`` calls so pre-transformers
          can reference any earlier capture.
        - ``events`` is a list of :class:`VariableEvent` records for plan logging.

        Returns ``(False, {}, {}, [])`` as soon as any matcher rejects the
        stream.

        Raises ``ValueError`` if a capture group name collides with an
        immutable predefined variable.
        """
        events: list[VariableEvent] = []

        # Emit init events for all predefined variables.
        for name, value in predefined_values.items():
            events.append(
                VariableEvent(
                    name=name,
                    event_type="init",
                    value=value,
                    source="predefined",
                )
            )

        acc_vars: dict[str, str] = dict(predefined_values)

        for idx, matcher in enumerate(self._matchers, 1):
            accepted, captures = matcher.match_and_capture(stream, variables=acc_vars)
            if not accepted:
                return False, {}, {}, []
            for name, value in captures.items():
                existing = self._predefined_vars_config.get(name)
                if existing is not None and not existing.mutable:
                    raise ValueError(
                        f"Named capture group {name!r} conflicts with immutable "
                        f"predefined variable in member {self._member.name!r}"
                    )
                desc = (
                    matcher_descs[idx - 1]
                    if idx - 1 < len(matcher_descs)
                    else f"matcher #{idx}"
                )
                if name in self._predefined_vars_config:
                    events.append(
                        VariableEvent(
                            name=name,
                            event_type="capture_override",
                            value=value,
                            old_value=acc_vars.get(name),
                            source=f"matcher #{idx} ({desc})",
                        )
                    )
                else:
                    events.append(
                        VariableEvent(
                            name=name,
                            event_type="capture_discarded",
                            value=value,
                            source=f"matcher #{idx} ({desc})",
                        )
                    )
                acc_vars[name] = value

        # Only captures whose group name is declared in a variables block at any
        # scope level (profile/group/member) are forwarded to main transformers.
        declared_vars: dict[str, str] = {
            k: v for k, v in acc_vars.items() if k in self._predefined_vars_config
        }
        return True, declared_vars, acc_vars, events

    def matches(self, stream: "Stream") -> bool:
        """Return True only if ALL matchers accept the stream."""
        return all(m.match(stream) for m in self._matchers)

    def process(
        self,
        chunk_size: int = CHUNK_SIZE,
        all_streams: "AllStreams | None" = None,
        accounts: "AccountNames | None" = None,
    ) -> MemberPlan:
        """
        Query, match, and transform streams for this member.

        Uses an ORM pre-filter (iregex) to reduce the result set before
        applying Python matchers for precise correctness. Streams are consumed
        via an iterator to avoid loading the full queryset into memory. When
        the matchers cannot narrow the query at all, the plan-wide
        *all_streams* cache is used instead of re-reading the whole table.
        Each transformer step is recorded for verbose plan output.
        """
        if self._own_priorities is not None:
            self._own_priorities.matched.clear()
        q_filter = build_q_filter(self._member.matchers)
        qs: "Iterable[Stream]"
        if all_streams is not None and not q_filter:
            qs = all_streams.get()
        else:
            qs = (
                Stream.objects.filter(q_filter & active_accounts_q())
                .only(*self._required_fields)
                .iterator(chunk_size=chunk_size)
            )

        # Each group holds (stream_stats, StreamRecord); stream_stats is a raw dict captured
        # while the ORM object is still in scope and passed to the plan assembler.
        groups: defaultdict[str, list[tuple["dict | None", StreamRecord]]] = (
            defaultdict(list)
        )
        dropped_records: list[DroppedRecord] = []
        all_violations: list[ValidatorViolation] = []

        transformer_pairs = list(
            zip(
                self._transformers,
                self._transformer_descs,
                range(1, len(self._transformers) + 1),
            )
        )

        # Resolve predefined variable values once per process() call.
        predefined_values: dict[str, str] = {
            name: var.value for name, var in self._predefined_vars_config.items()
        }

        for stream in qs:
            # Precise Python match — guards against ORM iregex false positives.
            # _match_and_collect_captures also builds the per-stream variable context.
            matched, declared_vars, _acc_vars, var_events = (
                self._match_and_collect_captures(
                    stream, predefined_values, self._matcher_descs
                )
            )
            if not matched:
                continue

            original_name = stream.name
            # Work on a shallow copy so transformers can mutate .name freely
            working = copy(stream)
            steps: list[TransformStep] = []
            was_dropped = False

            for transformer, desc, idx in transformer_pairs:
                # Emit template_read events for variables referenced in this transformer's
                # template fields, using the current declared_vars snapshot.
                for field_context, template_str in transformer.template_field_strings():
                    for var_name in extract_template_variables(template_str):
                        if var_name in declared_vars:
                            var_events.append(
                                VariableEvent(
                                    name=var_name,
                                    event_type="template_read",
                                    value=declared_vars[var_name],
                                    source=f"transformer #{idx} ({field_context})",
                                )
                            )

                name_in = working.name
                result = transformer.transform(working, variables=declared_vars)
                if result is None:
                    steps.append(
                        TransformStep(
                            transformer_index=idx,
                            transformer_desc=desc,
                            name_in=name_in,
                            name_out=None,
                        )
                    )
                    dropped_records.append(
                        DroppedRecord(original_name=original_name, steps=steps)
                    )
                    was_dropped = True
                    break
                steps.append(
                    TransformStep(
                        transformer_index=idx,
                        transformer_desc=desc,
                        name_in=name_in,
                        name_out=result.name,
                    )
                )
                working = result

            if not was_dropped:
                stream_stats = getattr(stream, "stream_stats", None)
                account_name = self._account_name(stream, accounts)
                m3u_account, m3u_rank = self._m3u_position(account_name)
                priority, priority_parts = self._priority(account_name, stream)
                groups[working.name].append(
                    (
                        stream_stats,
                        StreamRecord(
                            id=stream.pk,
                            original_name=original_name,
                            transformed_name=working.name,
                            # Use the transformed copy so setMetadata / set
                            # overrides of tvg_id and logo_url reach the channel.
                            tvg_id=working.tvg_id,
                            logo_url=working.logo_url,
                            priority=priority,
                            priority_parts=priority_parts,
                            m3u_account=m3u_account,
                            m3u_rank=m3u_rank,
                            captures=declared_vars,
                            steps=steps,
                            variable_events=var_events,
                        ),
                    )
                )
                # Stream-level validators run after transformation; violations are observational
                for sv, desc, idx in self._stream_validator_pairs:
                    if not sv.validate(working):
                        all_violations.append(
                            ValidatorViolation(
                                validator_index=idx,
                                validator_desc=desc,
                                action=sv.action,
                                scope="stream",
                                target=working.name,
                            )
                        )

        member_plan = assemble_member_plan(
            member_name=self._member.name,
            matcher_descs=self._matcher_descs,
            transformer_descs=self._transformer_descs,
            raw_groups=groups,
            dropped=dropped_records,
            effective_stream_profile=self._effective_stream_profile,
            effective_order_streams_by=self._effective_order_streams_by,
        )

        # Channel-level validators run post-assembly against each assembled channel
        for cv, desc, idx in self._channel_validator_pairs:
            for channel in member_plan.channels:
                if not cv.validate(channel):
                    all_violations.append(
                        ValidatorViolation(
                            validator_index=idx,
                            validator_desc=desc,
                            action=cv.action,
                            scope="channel",
                            target=channel.name,
                        )
                    )

        # Member-level validators run once per member, including when 0 channels were assembled.
        for mv, desc, idx in self._member_validator_pairs:
            if not mv.validate(member_plan):
                all_violations.append(
                    ValidatorViolation(
                        validator_index=idx,
                        validator_desc=desc,
                        action=mv.action,
                        scope="member",
                        target=member_plan.member_name,
                    )
                )

        return replace(
            member_plan,
            validator_descs=self._validator_descs,
            violations=all_violations,
            unmatched_priorities=(
                [
                    key
                    for key in self._own_priorities.streams
                    if key not in self._own_priorities.matched
                ]
                if self._own_priorities is not None
                else []
            ),
        )

    def _account_name(
        self, stream: "Stream", accounts: "AccountNames | None"
    ) -> "str | None":
        """The stream's M3U account name, when an m3uOrder or m3u priority needs it."""
        if not self._needs_account:
            return None
        account_id = getattr(stream, "m3u_account_id", None)
        return (accounts or AccountNames()).name(account_id) if account_id else None

    def _m3u_position(self, name: "str | None") -> "tuple[str | None, int]":
        """(account name, rank in m3uOrder) for this stream; (None, 0) without an order."""
        if not self._m3u_order:
            return None, 0
        unlisted = len(self._m3u_order)
        rank = self._m3u_rank.get(name.casefold(), unlisted) if name else unlisted
        return name or "?", rank

    def _priority(
        self, account: "str | None", stream: "Stream"
    ) -> "tuple[int, tuple[str, ...]]":
        """Total priority (the sum over every scope) and where its points came from."""
        parts: list[str] = []
        total = 0
        for scope in self._priority_scopes:
            for points, label in scope.points(account, stream):
                total += points
                parts.append(
                    f"{points:+d} {label}"
                    + ("" if scope.where == "member" else f" ({scope.where})")
                )
        return total, tuple(parts)


class GroupPipeline:
    """Encapsulates processing for a single ConfigGroup (→ Dispatcharr ChannelGroup)."""

    def __init__(
        self,
        key: str,
        name: str,
        members: list[ConfigMember],
        inherited_stream_profile: "str | None" = None,
        group_stream_profile: "str | None" = None,
        inherited_order_streams_by: "OrderStreamsBy | list[OrderStreamsBy] | None" = None,
        group_order_streams_by: "OrderStreamsBy | list[OrderStreamsBy] | None" = None,
        inherited_variables: "dict[str, ConfigVariable] | None" = None,
        group_variables: "dict[str, ConfigVariable] | None" = None,
        inherited_m3u_order: "list[str] | None" = None,
        group_m3u_order: "list[str] | None" = None,
        inherited_priorities: "list[PriorityScope] | None" = None,
        group_priorities: "ConfigPriorities | None" = None,
    ) -> None:
        self._key = key
        own = PriorityScope.build("group", group_priorities)
        self.priority_scope = own
        scopes = [*(inherited_priorities or []), *([own] if own is not None else [])]
        self._name = name
        effective_sp = group_stream_profile or inherited_stream_profile
        effective_osb = group_order_streams_by or inherited_order_streams_by
        # Merge in precedence order: outer scope first, group-level shadows it.
        effective_variables: dict[str, ConfigVariable] = {
            **(inherited_variables or {}),
            **(group_variables or {}),
        }
        self._pipelines = [
            MemberPipeline(
                m,
                inherited_stream_profile=effective_sp,
                inherited_order_streams_by=effective_osb,
                inherited_variables=effective_variables,
                inherited_m3u_order=(
                    group_m3u_order
                    if group_m3u_order is not None
                    else inherited_m3u_order
                ),
                inherited_priorities=scopes,
            )
            for m in members
        ]

    def process(
        self,
        chunk_size: int = CHUNK_SIZE,
        all_streams: "AllStreams | None" = None,
        accounts: "AccountNames | None" = None,
    ) -> GroupPlan:
        return GroupPlan(
            key=self._key,
            name=self._name,
            members=[
                p.process(
                    chunk_size=chunk_size, all_streams=all_streams, accounts=accounts
                )
                for p in self._pipelines
            ],
        )


class ProfilePipeline:
    """Encapsulates processing for a single ConfigProfile."""

    def __init__(self, key: str, profile: ConfigProfile) -> None:
        self._key = key
        self._name = profile.name
        self._profile = profile
        self.priority_scope = PriorityScope.build("profile", profile.priorities)
        self._pipelines = [
            GroupPipeline(
                key=cat_key,
                name=cat.name,
                members=cat.members,
                inherited_stream_profile=profile.stream_profile,
                group_stream_profile=cat.stream_profile,
                inherited_order_streams_by=profile.order_streams_by,
                group_order_streams_by=cat.order_streams_by,
                inherited_variables=profile.variables,
                group_variables=cat.variables,
                inherited_m3u_order=profile.m3u_order,
                group_m3u_order=cat.m3u_order,
                inherited_priorities=(
                    [self.priority_scope] if self.priority_scope is not None else []
                ),
                group_priorities=cat.priorities,
            )
            for cat_key, cat in profile.groups.items()
        ]

    def unmatched_priorities(self) -> "list[str]":
        """Profile and group priorities.streams keys that fitted no stream."""
        out: list[str] = []
        scopes = [("profile", self._key, self.priority_scope)] + [
            ("group", g._key, g.priority_scope) for g in self._pipelines
        ]
        for where, key, scope in scopes:
            if scope is None:
                continue
            for stream_key in scope.streams:
                if stream_key not in scope.matched:
                    out.append(
                        f'{where} "{key}" priorities.streams entry matched no stream: '
                        f'"{stream_key}"'
                    )
        return out

    def process(
        self,
        chunk_size: int = CHUNK_SIZE,
        all_streams: "AllStreams | None" = None,
        accounts: "AccountNames | None" = None,
        guide: "EpgGuide | None" = None,
    ) -> ProfilePlan:
        for scope in [
            self.priority_scope,
            *(g.priority_scope for g in self._pipelines),
        ]:
            if scope is not None:
                scope.matched.clear()
        groups = [
            c.process(chunk_size=chunk_size, all_streams=all_streams, accounts=accounts)
            for c in self._pipelines
        ]
        groups = _finalise_channels(groups, self._profile, guide)
        return ProfilePlan(key=self._key, name=self._name, groups=groups)


def _effective_epg_schedule(
    *scopes: "ConfigEpgSchedule | None",
) -> "ConfigEpgSchedule | None":
    """The most specific epgSchedule set (member, group, profile); None if off or unset."""
    for rule in scopes:
        if rule is not None:
            return rule if rule.active else None
    return None


def _profile_disables(
    group_key: str,
    group_cfg: "ConfigGroup",
    member_cfg: ConfigMember,
    profile: ConfigProfile,
) -> "str | None":
    """Why this profile disables the member's channels, or None to keep them.

    `enabled: false` on the member (or its group) disables them; a member's own
    `enabled` wins over its group's. Tags are the member's and its group's, plus
    the group key. excludeTags disables a channel with any of them; includeTags,
    when set, keeps only channels with one of them.
    """
    enabled = (
        member_cfg.enabled if member_cfg.enabled is not None else group_cfg.enabled
    )
    if enabled is False:
        return "enabled: false"
    tags = {group_key, *group_cfg.tags, *member_cfg.tags}
    excluded = [t for t in profile.exclude_tags if t in tags]
    if excluded:
        return f"excludeTags: {', '.join(excluded)}"
    if profile.include_tags is not None and not tags.intersection(profile.include_tags):
        return "not in includeTags"
    return None


def _finalise_channels(
    groups: list[GroupPlan],
    profile: ConfigProfile,
    guide: "EpgGuide | None" = None,
) -> list[GroupPlan]:
    """Add keepEmptyChannels placeholders, apply the profile's enabled/tag rules
    and epgSchedule, and assign channel numbers in manifest order.

    Numbering runs over groups, then members, then channels. A member's
    channelNumber pins its first channel to that number and numbering continues
    from there; startChannelNumber seeds the counter for members before any pin.
    Without either, channels stay unnumbered.
    """
    number = profile.start_channel_number
    finalised: list[GroupPlan] = []
    for group, (group_key, group_cfg) in zip(groups, profile.groups.items()):
        members = []
        for member, member_cfg in zip(group.members, group_cfg.members):
            channels = member.channels
            if not channels and profile.keep_empty_channels:
                channels = [ChannelPlan(name=member_cfg.name, placeholder=True)]
            if member_cfg.channel_number is not None:
                number = member_cfg.channel_number
            rule = _effective_epg_schedule(
                member_cfg.epg_schedule, group_cfg.epg_schedule, profile.epg_schedule
            )
            disabled_by = _profile_disables(group_key, group_cfg, member_cfg, profile)
            numbered = []
            for channel in channels:
                if disabled_by is not None:
                    channel = replace(channel, enabled=False, disabled_by=disabled_by)
                elif rule is not None and not channel.placeholder:
                    if guide is None:
                        guide = EpgGuide()
                    decision = evaluate_schedule(rule, guide, channel.epg_id)
                    channel = replace(
                        channel, enabled=decision.enabled, schedule=decision.reason
                    )
                numbered.append(replace(channel, channel_number=number))
                if number is not None:
                    number += 1
            members.append(replace(member, channels=numbered))
        finalised.append(replace(group, members=members))
    return finalised


class WaybillPipeline:
    """Top-level pipeline that processes all profiles in the manifest."""

    def __init__(self, config: WaybillConfig) -> None:
        self._config = config
        self._profiles = [
            ProfilePipeline(key=prof_key, profile=prof)
            for prof_key, prof in config.spec.profiles.items()
        ]

    def compute_plan(
        self, chunk_size: int = CHUNK_SIZE, now: "datetime | None" = None
    ) -> WaybillPlan:
        all_streams = AllStreams(chunk_size=chunk_size)
        accounts = AccountNames()
        # One "now" and one programme cache for the whole plan; only queried
        # when a member has an epgSchedule rule.
        guide = EpgGuide(now=now)
        profiles = [
            p.process(
                chunk_size=chunk_size,
                all_streams=all_streams,
                accounts=accounts,
                guide=guide,
            )
            for p in self._profiles
        ]
        warnings = [
            f'm3uOrder / priorities.m3u entry matches no M3U account: "{name}"'
            for name in self._unknown_m3u_names(accounts)
        ]
        for p in self._profiles:
            warnings.extend(p.unmatched_priorities())
        return WaybillPlan(
            manifest_name=self._config.metadata.name,
            profiles=profiles,
            warnings=warnings,
        )

    def _unknown_m3u_names(self, accounts: AccountNames) -> list[str]:
        """Every distinct m3uOrder name in the manifest that no M3U account has."""
        names: dict[str, str] = {}
        for profile in self._config.spec.profiles.values():
            orders = [profile.m3u_order, _priority_m3u_names(profile.priorities)]
            for group in profile.groups.values():
                orders.append(group.m3u_order)
                orders.append(_priority_m3u_names(group.priorities))
                for member in group.members:
                    orders.append(member.m3u_order)
                    orders.append(_priority_m3u_names(member.priorities))
            for order in orders:
                for name in order or []:
                    names.setdefault(name.casefold(), name)
        if not names:
            return []
        return accounts.unknown(list(names.values()))


def _priority_m3u_names(block: "ConfigPriorities | None") -> "list[str]":
    return list(block.m3u) if block is not None else []
