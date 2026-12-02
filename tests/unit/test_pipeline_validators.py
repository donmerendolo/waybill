"""Pipeline-level regression tests for validator scoping.

These tests stub the minimal Django/Dispatcharr surfaces needed to exercise
MemberPipeline.process() without importing the full runtime.
"""

from __future__ import annotations

import sys
import types
from types import SimpleNamespace


class _Q:
    def __init__(self, **kwargs: object) -> None:
        self.kwargs = kwargs

    def __and__(self, other: "_Q") -> "_Q":
        return self

    def __or__(self, other: "_Q") -> "_Q":
        return self


class _StreamQuerySet:
    def __init__(self, streams: list[object]) -> None:
        self._streams = streams

    def only(self, *fields: object) -> "_StreamQuerySet":
        del fields
        return self

    def iterator(self, chunk_size: int = 1000):
        del chunk_size
        return iter(self._streams)


class _StreamManager:
    def __init__(self, streams: list[object]) -> None:
        self._streams = streams

    def filter(self, q_filter: object) -> _StreamQuerySet:
        del q_filter
        return _StreamQuerySet(self._streams)


class _StreamStub:
    objects = _StreamManager([])

    def __init__(
        self,
        *,
        pk: int,
        name: str,
        tvg_id: str | None = None,
        logo_url: str | None = None,
        stream_stats: dict | None = None,
        url: str | None = None,
        stream_hash: str | None = None,
    ) -> None:
        self.pk = pk
        self.name = name
        self.tvg_id = tvg_id
        self.logo_url = logo_url
        self.stream_stats = stream_stats
        self.url = url
        self.stream_hash = stream_hash


_channels_models = types.ModuleType("apps.channels.models")
_channels_models.Stream = _StreamStub  # type: ignore[attr-defined]

_django_models = types.ModuleType("django.db.models")
_django_models.Q = _Q  # type: ignore[attr-defined]

_num2words_mod = types.ModuleType("num2words")
_num2words_mod.num2words = lambda *args, **kwargs: ""  # type: ignore[attr-defined]

_w2n_mod = types.ModuleType("word2number")
_w2n_mod.w2n = SimpleNamespace(word_to_num=lambda s: int(s))  # type: ignore[attr-defined]

for _mod_name, _mod in (
    ("apps", types.ModuleType("apps")),
    ("apps.channels", types.ModuleType("apps.channels")),
    ("apps.channels.models", _channels_models),
    ("django", types.ModuleType("django")),
    ("django.db", types.ModuleType("django.db")),
    ("django.db.models", _django_models),
    ("num2words", _num2words_mod),
    ("word2number", _w2n_mod),
):
    sys.modules[_mod_name] = _mod

import src.pipeline as pipeline_module  # noqa: E402
from src.types.config import ConfigMember, ConfigPriorities, OrderStreamsBy  # noqa: E402

pipeline_module.Stream = _StreamStub
MemberPipeline = pipeline_module.MemberPipeline


def _set_streams(*streams: _StreamStub) -> None:
    pipeline_module.Stream = _StreamStub
    _StreamStub.objects = _StreamManager(list(streams))


def test_member_scope_count_violates_when_no_channels_are_built() -> None:
    _set_streams()
    member = ConfigMember(
        name="Arena Sports",
        validators=[
            {
                "type": "count",
                "operator": "gt",
                "value": 0,
                "scope": "member",
                "action": "warn",
            }
        ],
    )

    result = MemberPipeline(member).process()

    assert result.channels == []
    assert len(result.violations) == 1
    assert result.violations[0].scope == "member"
    assert result.violations[0].target == "Arena Sports"


def test_channel_scope_non_empty_uses_assembled_epg_id() -> None:
    _set_streams(
        _StreamStub(pk=1, name="NBS One", tvg_id="bbc.one"),
        _StreamStub(pk=2, name="NBS One", tvg_id="bbc.one"),
        _StreamStub(pk=3, name="NBS One", tvg_id=""),
    )
    member = ConfigMember(
        name="NBS One",
        validators=[
            {
                "type": "nonEmpty",
                "field": "tvg_id",
                "scope": "channel",
                "action": "warn",
            }
        ],
    )

    result = MemberPipeline(member).process()

    assert [channel.name for channel in result.channels] == ["NBS One"]
    assert result.channels[0].epg_id == "bbc.one"
    assert result.violations == []


def test_set_metadata_tvg_id_and_logo_reach_channel_plan() -> None:
    _set_streams(
        _StreamStub(pk=1, name="CANAL+ SPORT", tvg_id="", logo_url=""),
        _StreamStub(pk=2, name="CANAL+ SPORT 3", tvg_id=None, logo_url=None),
    )
    member = ConfigMember(
        name="Canal+ Sport",
        transformers=[
            {
                "type": "setMetadata",
                "name": "Canal+ Sport",
                "tvgId": "canal.sport",
                "logoUrl": "https://example.com/canal-sport.png",
            }
        ],
    )

    result = MemberPipeline(member).process()

    assert [channel.name for channel in result.channels] == ["Canal+ Sport"]
    assert result.channels[0].epg_id == "canal.sport"
    assert result.channels[0].logo_url == "https://example.com/canal-sport.png"
    assert [s.tvg_id for s in result.channels[0].streams] == [
        "canal.sport",
        "canal.sport",
    ]


def test_stream_metadata_used_when_not_overridden() -> None:
    _set_streams(
        _StreamStub(pk=1, name="DAZN 1 FHD", tvg_id="DAZN 1 HD", logo_url="a.png"),
    )
    member = ConfigMember(
        name="DAZN 1",
        transformers=[{"type": "setMetadata", "name": "DAZN 1"}],
    )

    result = MemberPipeline(member).process()

    assert result.channels[0].epg_id == "DAZN 1 HD"
    assert result.channels[0].logo_url == "a.png"


def _numbering_config(start: object) -> "object":
    from src.types.config import WaybillConfig

    return WaybillConfig(
        kind="WaybillConfig",
        version="v1alpha1",
        metadata={"name": "numbering"},
        spec={
            "profiles": {
                "todo": {
                    "name": "Todo",
                    "startChannelNumber": start,
                    "groups": {
                        "dazn": {
                            "name": "DAZN",
                            "members": [
                                {
                                    "name": "DAZN F1",
                                    "matchers": [
                                        {"type": "exactMatch", "values": ["DAZN F1"]}
                                    ],
                                },
                                {
                                    "name": "DAZN 1",
                                    "matchers": [
                                        {"type": "exactMatch", "values": ["DAZN 1"]}
                                    ],
                                },
                            ],
                        },
                        "movistar": {
                            "name": "Movistar",
                            "members": [
                                {
                                    "name": "M+ LaLiga",
                                    "matchers": [
                                        {"type": "exactMatch", "values": ["M+ LaLiga"]}
                                    ],
                                },
                            ],
                        },
                    },
                }
            }
        },
    )


def _numbered_channels(start: object) -> "list[tuple[str, int | None]]":
    # Deliberately not in manifest order, to prove numbering follows the manifest.
    _set_streams(
        _StreamStub(pk=1, name="M+ LaLiga"),
        _StreamStub(pk=2, name="DAZN 1"),
        _StreamStub(pk=3, name="DAZN F1"),
    )
    plan = pipeline_module.WaybillPipeline(_numbering_config(start)).compute_plan()
    return [
        (channel.name, channel.channel_number)
        for group in plan.profiles[0].groups
        for member in group.members
        for channel in member.channels
    ]


def test_start_channel_number_numbers_channels_in_manifest_order() -> None:
    assert _numbered_channels(100) == [
        ("DAZN F1", 100),
        ("DAZN 1", 101),
        ("M+ LaLiga", 102),
    ]


def test_channels_unnumbered_without_start_channel_number() -> None:
    assert [n for _, n in _numbered_channels(None)] == [None, None, None]


def _pinned_config(keep_empty: bool) -> "object":
    from src.types.config import WaybillConfig

    def member(name: str, number: int) -> dict:
        return {
            "name": name,
            "channelNumber": number,
            "matchers": [{"type": "exactMatch", "values": [name]}],
        }

    return WaybillConfig(
        kind="WaybillConfig",
        version="v1alpha1",
        metadata={"name": "pinned"},
        spec={
            "profiles": {
                "todo": {
                    "keepEmptyChannels": keep_empty,
                    "groups": {
                        "g": {
                            "name": "G",
                            # Channel 2 was deleted from the manifest: no renumbering.
                            "members": [
                                member("One", 1),
                                member("Three", 3),
                                member("Four", 4),
                            ],
                        }
                    },
                }
            }
        },
    )


def _plan_channels(config: object) -> "list[tuple[str, int | None, bool, int]]":
    plan = pipeline_module.WaybillPipeline(config).compute_plan()
    return [
        (c.name, c.channel_number, c.placeholder, len(c.streams))
        for g in plan.profiles[0].groups
        for m in g.members
        for c in m.channels
    ]


def test_pinned_channel_numbers_leave_gaps_and_do_not_shift() -> None:
    _set_streams(
        _StreamStub(pk=1, name="One"),
        _StreamStub(pk=3, name="Three"),
        _StreamStub(pk=4, name="Four"),
    )

    assert _plan_channels(_pinned_config(False)) == [
        ("One", 1, False, 1),
        ("Three", 3, False, 1),
        ("Four", 4, False, 1),
    ]


def test_keep_empty_channels_keeps_numbered_placeholder() -> None:
    _set_streams(_StreamStub(pk=1, name="One"), _StreamStub(pk=4, name="Four"))

    assert _plan_channels(_pinned_config(True)) == [
        ("One", 1, False, 1),
        ("Three", 3, True, 0),
        ("Four", 4, False, 1),
    ]


def test_empty_member_dropped_without_keep_empty_channels() -> None:
    _set_streams(_StreamStub(pk=1, name="One"), _StreamStub(pk=4, name="Four"))

    assert [name for name, *_ in _plan_channels(_pinned_config(False))] == [
        "One",
        "Four",
    ]


def test_channel_number_pin_continues_sequence() -> None:
    from src.types.config import WaybillConfig

    _set_streams(*(_StreamStub(pk=i, name=n) for i, n in enumerate("ABCD", 1)))
    config = WaybillConfig(
        kind="WaybillConfig",
        version="v1alpha1",
        metadata={"name": "mixed"},
        spec={
            "profiles": {
                "p": {
                    "startChannelNumber": 1,
                    "groups": {
                        "g": {
                            "name": "G",
                            "members": [
                                {
                                    "name": "A",
                                    "matchers": [
                                        {"type": "exactMatch", "values": ["A"]}
                                    ],
                                },
                                {
                                    "name": "B",
                                    "channelNumber": 10,
                                    "matchers": [
                                        {"type": "exactMatch", "values": ["B"]}
                                    ],
                                },
                                {
                                    "name": "C",
                                    "matchers": [
                                        {"type": "exactMatch", "values": ["C"]}
                                    ],
                                },
                            ],
                        }
                    },
                }
            }
        },
    )

    assert [(n, num) for n, num, *_ in _plan_channels(config)] == [
        ("A", 1),
        ("B", 10),
        ("C", 11),
    ]


def _hd(height: int) -> dict:
    return {"resolution": f"1920x{height}", "video_bitrate": 1000}


def _priority_member(priorities: dict[str, int], quality: bool = True) -> ConfigMember:

    return ConfigMember(
        name="DAZN 1",
        matchers=[{"type": "exactMatch", "values": ["DAZN 1"]}],
        stream_priorities=priorities,
        order_streams_by=OrderStreamsBy.QUALITY if quality else None,
    )


def _ordered(member: ConfigMember) -> "tuple[list[int], list[str | None], list[str]]":
    result = MemberPipeline(member).process()
    streams = result.channels[0].streams
    return (
        [s.id for s in streams],
        [s.order_reason for s in streams],
        result.unmatched_priorities,
    )


def _ace(pk: int, ace_id: str, height: int) -> _StreamStub:
    return _StreamStub(
        pk=pk,
        name="DAZN 1",
        url=f"http://x/ace/getstream?id={ace_id}",
        stream_stats=_hd(height),
    )


def test_priority_beats_quality_and_negative_sinks_to_bottom() -> None:
    _set_streams(
        _ace(1, "aaa", 1080),  # unlisted: priority 0
        _ace(2, "bbb", 480),  # trusted but low quality
        _ace(3, "ccc", 2160),  # best quality but unreliable
        _ace(4, "ddd", 720),  # unlisted: priority 0
    )

    ids, reasons, unmatched = _ordered(_priority_member({"bbb": 5, "ccc": -1}))

    # 5 first; the two 0s by quality; -1 last despite being 4K.
    assert ids == [2, 1, 4, 3]
    assert reasons[0] == "priority 5, quality: 480p, 1000kbps"
    assert reasons[-1] == "priority -1, quality: 2160p, 1000kbps"
    assert unmatched == []


def test_equal_priorities_fall_back_to_quality() -> None:
    _set_streams(_ace(1, "aaa", 720), _ace(2, "bbb", 1080))

    ids, _, _ = _ordered(_priority_member({"aaa": 3, "bbb": 3}))

    assert ids == [2, 1]


def test_priorities_without_quality_keep_pipeline_order_on_ties() -> None:
    _set_streams(_ace(1, "aaa", 0), _ace(2, "bbb", 0), _ace(3, "ccc", 0))

    ids, reasons, _ = _ordered(_priority_member({"ccc": 1}, quality=False))

    assert ids == [3, 1, 2]
    assert reasons == ["priority 1", None, None]


def test_priority_matches_stream_hash_exactly() -> None:
    _set_streams(
        _StreamStub(pk=1, name="DAZN 1", url="http://x/1", stream_hash="h1"),
        _StreamStub(pk=2, name="DAZN 1", url="http://x/2", stream_hash="h2"),
    )

    ids, _, _ = _ordered(_priority_member({"h2": 1}, quality=False))

    assert ids == [2, 1]


def test_first_matching_priority_key_wins() -> None:
    _set_streams(_ace(1, "abc123", 0), _ace(2, "zzz", 0))

    # Both keys match stream 1's URL; the first listed (-5) applies.
    ids, reasons, unmatched = _ordered(
        _priority_member({"abc": -5, "abc123": 9}, quality=False)
    )

    assert ids == [2, 1]
    assert reasons == [None, "priority -5"]
    assert unmatched == ["abc123"]


def test_priority_keys_matching_nothing_are_reported() -> None:
    _set_streams(_ace(1, "aaa", 0))

    _, _, unmatched = _ordered(_priority_member({"zzz": 1, "aaa": 1}, quality=False))

    assert unmatched == ["zzz"]


def test_without_priorities_order_is_unchanged() -> None:
    _set_streams(_ace(1, "aaa", 720), _ace(2, "bbb", 1080))

    ids, reasons, unmatched = _ordered(_priority_member({}))

    assert ids == [2, 1]
    assert reasons == ["quality: 1080p, 1000kbps", "quality: 720p, 1000kbps"]
    assert unmatched == []


def test_priority_keys_do_not_match_stream_names() -> None:
    # Feeds share names, so priorities target URLs; a name key matches nothing.
    _set_streams(
        _ace(1, "aaa", 1080),
        _ace(2, "bbb", 720),
    )

    ids, reasons, unmatched = _ordered(_priority_member({"DAZN 1": 5}))

    assert ids == [1, 2]
    assert all(r is not None and not r.startswith("priority") for r in reasons)
    assert unmatched == ["DAZN 1"]


def test_priority_key_never_adds_a_stream_to_a_channel() -> None:
    _set_streams(
        _StreamStub(pk=1, name="DAZN 1", url="http://x/ace/getstream?id=aaa"),
        _StreamStub(pk=2, name="DAZN 2", url="http://x/ace/getstream?id=bbb"),
    )
    member = ConfigMember(
        name="DAZN 1",
        matchers=[{"type": "exactMatch", "values": ["DAZN 1"]}],
        stream_priorities={"bbb": 99},
    )

    ids, _, unmatched = _ordered(member)

    # "bbb" is DAZN 2's feed: it is not pulled into DAZN 1, just reported.
    assert ids == [1]
    assert unmatched == ["bbb"]


def test_unfiltered_members_share_one_full_stream_load(monkeypatch) -> None:
    from src.types.config import WaybillConfig

    # Behave like django.db.models.Q: an empty Q means "no restriction", and
    # combining Qs keeps every condition (case-insensitive exactMatch ORs onto Q()).
    monkeypatch.setattr(_Q, "__bool__", lambda self: bool(self.kwargs), raising=False)
    monkeypatch.setattr(_Q, "__invert__", lambda self: self, raising=False)
    monkeypatch.setattr(
        _Q, "__or__", lambda self, other: _Q(**self.kwargs, **other.kwargs)
    )
    monkeypatch.setattr(
        _Q, "__and__", lambda self, other: _Q(**self.kwargs, **other.kwargs)
    )
    # The pipeline and matchers may have been imported with Django's real Q by
    # another test in this process; use the stub in both.
    import src.matchers as matchers_module

    monkeypatch.setattr(pipeline_module, "Q", _Q)
    monkeypatch.setattr(matchers_module, "Q", _Q)

    calls: list[object] = []

    class CountingManager(_StreamManager):
        def filter(self, q_filter: object) -> _StreamQuerySet:
            calls.append(q_filter)
            return super().filter(q_filter)

    pipeline_module.Stream = _StreamStub
    _StreamStub.objects = CountingManager(
        [
            _StreamStub(pk=1, name="DAZN 1 BAR FHD"),
            _StreamStub(pk=2, name="DAZN 2 BAR FHD"),
            _StreamStub(pk=3, name="DAZN 1"),
        ]
    )
    clean = [
        {"type": "regex", "action": "replace", "pattern": " FHD$", "replacement": ""}
    ]

    def cleaned(name: str, value: str) -> dict:
        return {
            "name": name,
            "matchers": [
                {"type": "exactMatch", "values": [value], "transformers": clean}
            ],
        }

    config = WaybillConfig(
        kind="WaybillConfig",
        version="v1alpha1",
        metadata={"name": "shared"},
        spec={
            "profiles": {
                "p": {
                    "groups": {
                        "g": {
                            "name": "G",
                            "members": [
                                cleaned("DAZN 1 Bar", "DAZN 1 BAR"),
                                cleaned("DAZN 2 Bar", "DAZN 2 BAR"),
                                {
                                    "name": "DAZN 1",
                                    "matchers": [
                                        {"type": "exactMatch", "values": ["DAZN 1"]}
                                    ],
                                },
                            ],
                        }
                    }
                }
            }
        },
    )

    plan = pipeline_module.WaybillPipeline(config).compute_plan()

    channels = {
        c.name: [s.id for s in c.streams]
        for m in plan.profiles[0].groups[0].members
        for c in m.channels
    }
    # Pre-transformers only affect matching, so channels keep the stream names.
    assert channels == {"DAZN 1 BAR FHD": [1], "DAZN 2 BAR FHD": [2], "DAZN 1": [3]}
    # One shared load for both unfiltered members, plus the filtered member's
    # own database query. Both skip streams of disabled M3U accounts; only the
    # member's query also filters by name.
    active = {"m3u_account__isnull", "m3u_account__is_active"}
    assert [bool(set(q.kwargs) - active) for q in calls] == [False, True]
    assert all(active <= set(q.kwargs) for q in calls)


class _AccountManager:
    def __init__(self, rows: "list[tuple[int, str]]") -> None:
        self._rows = rows

    def values_list(self, *fields: str) -> "list[tuple[int, str]]":
        assert fields == ("id", "name")
        return list(self._rows)


def _install_accounts(monkeypatch, rows: "list[tuple[int, str]]") -> None:
    m3u_models = types.ModuleType("apps.m3u.models")
    m3u_models.M3UAccount = SimpleNamespace(objects=_AccountManager(rows))  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "apps.m3u", types.ModuleType("apps.m3u"))
    monkeypatch.setitem(sys.modules, "apps.m3u.models", m3u_models)


_ACCOUNTS = [(1, "ipfs"), (2, "vacaionesenelmar.xo.je")]


def _acct(pk: int, account_id: int, height: int, ace: str = "") -> _StreamStub:
    s = _StreamStub(
        pk=pk,
        name="DAZN 1",
        url=f"http://x/ace/getstream?id={ace or pk}",
        stream_stats=_hd(height),
    )
    s.m3u_account_id = account_id  # type: ignore[attr-defined]
    return s


def _m3u_plan(
    profile_extra: dict,
    member_extra: "dict | None" = None,
    group_extra: "dict | None" = None,
):
    from src.types.config import WaybillConfig

    member = {
        "name": "DAZN 1",
        "matchers": [{"type": "exactMatch", "values": ["DAZN 1"]}],
        **(member_extra or {}),
    }
    config = WaybillConfig(
        kind="WaybillConfig",
        version="v1alpha1",
        metadata={"name": "m3u"},
        spec={
            "profiles": {
                "p": {
                    "orderStreamsBy": "quality",
                    **profile_extra,
                    "groups": {
                        "g": {"name": "G", **(group_extra or {}), "members": [member]}
                    },
                }
            }
        },
    )
    return pipeline_module.WaybillPipeline(config).compute_plan()


def _order(plan) -> "list[int]":
    return [s.id for s in plan.profiles[0].groups[0].members[0].channels[0].streams]


def test_m3u_order_breaks_ties_between_equal_priorities(monkeypatch) -> None:
    _install_accounts(monkeypatch, _ACCOUNTS)
    _set_streams(
        _acct(1, account_id=2, height=2160),  # vacaiones, 4K
        _acct(2, account_id=1, height=720),  # ipfs, 720p
        _acct(3, account_id=1, height=1080),  # ipfs, 1080p
        _acct(4, account_id=2, height=480, ace="trusted"),  # vacaiones, prioritised
    )

    plan = _m3u_plan(
        {"m3uOrder": ["ipfs", "vacaionesenelmar.xo.je"]},
        {"streamPriorities": {"trusted": 5}},
    )

    # Priority first; then ipfs before vacaiones; quality only within an account.
    assert _order(plan) == [4, 3, 2, 1]
    streams = plan.profiles[0].groups[0].members[0].channels[0].streams
    assert streams[1].order_reason == "m3u: ipfs, quality: 1080p, 1000kbps"
    assert plan.warnings == []


def test_m3u_order_is_case_insensitive_and_unlisted_accounts_go_last(
    monkeypatch,
) -> None:
    _install_accounts(monkeypatch, [*_ACCOUNTS, (3, "other")])
    _set_streams(
        _acct(1, account_id=3, height=2160),  # unlisted account
        _acct(2, account_id=2, height=720),
    )

    plan = _m3u_plan({"m3uOrder": ["VACAIONESENELMAR.XO.JE"]})

    assert _order(plan) == [2, 1]


def test_m3u_order_inherits_and_can_be_overridden_or_cleared(monkeypatch) -> None:
    _install_accounts(monkeypatch, _ACCOUNTS)
    streams = [_acct(1, account_id=1, height=720), _acct(2, account_id=2, height=1080)]

    _set_streams(*streams)
    assert _order(_m3u_plan({"m3uOrder": ["ipfs"]})) == [1, 2]

    _set_streams(*streams)
    group_override = _m3u_plan(
        {"m3uOrder": ["ipfs"]}, group_extra={"m3uOrder": ["vacaionesenelmar.xo.je"]}
    )
    assert _order(group_override) == [2, 1]

    _set_streams(*streams)
    cleared = _m3u_plan({"m3uOrder": ["ipfs"]}, member_extra={"m3uOrder": []})
    assert _order(cleared) == [2, 1]  # quality only


def test_unknown_m3u_names_are_reported_once(monkeypatch) -> None:
    _install_accounts(monkeypatch, _ACCOUNTS)
    _set_streams(_acct(1, account_id=1, height=720))

    plan = _m3u_plan(
        {"m3uOrder": ["ipfs", "typo-account"]},
        member_extra={"m3uOrder": ["Typo-Account"]},
    )

    assert plan.warnings == [
        'm3uOrder / priorities.m3u entry matches no M3U account: "typo-account"'
    ]


def test_without_m3u_order_accounts_are_never_loaded(monkeypatch) -> None:
    class Exploding:
        def values_list(self, *fields: str):
            raise AssertionError("M3U accounts should not be queried")

    m3u_models = types.ModuleType("apps.m3u.models")
    m3u_models.M3UAccount = SimpleNamespace(objects=Exploding())  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "apps.m3u.models", m3u_models)
    _set_streams(_acct(1, account_id=1, height=720))

    plan = _m3u_plan({})

    assert _order(plan) == [1]
    assert plan.warnings == []


def _four_accounts_streams() -> None:
    _set_streams(
        _acct(1, account_id=2, height=2160),  # vacaiones, 4K
        _acct(2, account_id=1, height=720),  # ipfs, 720p
        _acct(3, account_id=1, height=1080),  # ipfs, 1080p
        _acct(4, account_id=2, height=480, ace="trusted"),  # vacaiones, prioritised
    )


def test_order_streams_by_list_puts_quality_before_m3u(monkeypatch) -> None:
    _install_accounts(monkeypatch, _ACCOUNTS)
    _four_accounts_streams()

    plan = _m3u_plan(
        {
            "orderStreamsBy": ["priority", "quality", "m3u"],
            "m3uOrder": ["ipfs", "vacaionesenelmar.xo.je"],
        },
        {"streamPriorities": {"trusted": 5}},
    )

    # Priority, then quality; the account only decides between equal quality.
    assert _order(plan) == [4, 1, 3, 2]
    first = plan.profiles[0].groups[0].members[0].channels[0].streams[0]
    assert first.order_reason == (
        "priority 5, quality: 480p, 1000kbps, m3u: vacaionesenelmar.xo.je"
    )


def test_order_streams_by_list_ignores_criteria_it_omits(monkeypatch) -> None:
    _install_accounts(monkeypatch, _ACCOUNTS)
    _four_accounts_streams()

    plan = _m3u_plan(
        {"orderStreamsBy": ["quality"], "m3uOrder": ["ipfs"]},
        {"streamPriorities": {"trusted": 5}},
    )

    # Neither the priority nor the account is used: pure quality order.
    assert _order(plan) == [1, 3, 2, 4]


def test_legacy_quality_value_keeps_priority_then_m3u_then_quality(monkeypatch) -> None:
    _install_accounts(monkeypatch, _ACCOUNTS)
    _four_accounts_streams()

    plan = _m3u_plan(
        {"orderStreamsBy": "quality", "m3uOrder": ["ipfs", "vacaionesenelmar.xo.je"]},
        {"streamPriorities": {"trusted": 5}},
    )

    assert _order(plan) == [4, 3, 2, 1]


# ── priorities: points from every scope add up ──────────────────────────────


def test_priorities_add_up_across_profile_group_and_member(monkeypatch) -> None:
    _install_accounts(monkeypatch, _ACCOUNTS)
    _set_streams(
        _acct(1, account_id=1, height=2160),  # ipfs
        _acct(2, account_id=2, height=480),  # vacaiones
        _acct(3, account_id=2, height=720, ace="trusted"),  # vacaiones, trusted
    )

    plan = _m3u_plan(
        {
            "orderStreamsBy": ["priority", "quality"],
            "priorities": {"m3u": {"ipfs": 30, "VACAIONESENELMAR.XO.JE": 50}},
        },
        member_extra={"priorities": {"streams": {"trusted": 200}}},
        group_extra={"priorities": {"m3u": {"ipfs": 40}}},
    )

    # 3: 50 + 200 = 250; 1: 30 + 40 = 70; 2: 50.
    assert _order(plan) == [3, 1, 2]
    streams = plan.profiles[0].groups[0].members[0].channels[0].streams
    assert [s.priority for s in streams] == [250, 70, 50]
    assert streams[0].order_reason == (
        "priority 250 (+50 m3u vacaionesenelmar.xo.je (profile), +200 stream trusted), "
        "quality: 720p, 1000kbps"
    )
    assert streams[1].order_reason == (
        "priority 70 (+30 m3u ipfs (profile), +40 m3u ipfs (group)), "
        "quality: 2160p, 1000kbps"
    )
    assert plan.warnings == []


def test_member_can_subtract_from_inherited_points(monkeypatch) -> None:
    _install_accounts(monkeypatch, _ACCOUNTS)
    _set_streams(_acct(1, account_id=1, height=720), _acct(2, account_id=2, height=720))

    plan = _m3u_plan(
        {"orderStreamsBy": ["priority"], "priorities": {"m3u": {"ipfs": 50}}},
        member_extra={"priorities": {"m3u": {"ipfs": -60}}},
    )

    assert _order(plan) == [2, 1]  # ipfs: 50 - 60 = -10 < 0
    assert plan.profiles[0].groups[0].members[0].channels[0].streams[1].priority == -10


def test_stream_priorities_count_as_member_points(monkeypatch) -> None:
    _install_accounts(monkeypatch, _ACCOUNTS)
    _set_streams(
        _acct(1, account_id=1, height=720),
        _acct(2, account_id=2, height=720, ace="trusted"),
    )

    plan = _m3u_plan(
        {"orderStreamsBy": ["priority"], "priorities": {"m3u": {"ipfs": 10}}},
        member_extra={"streamPriorities": {"trusted": 5}},
    )

    # 10 (ipfs) beats 5 (trusted)
    assert _order(plan) == [1, 2]


def test_unmatched_inherited_stream_keys_and_unknown_m3u_are_warned(
    monkeypatch,
) -> None:
    _install_accounts(monkeypatch, _ACCOUNTS)
    _set_streams(_acct(1, account_id=1, height=720, ace="trusted"))

    plan = _m3u_plan(
        {"priorities": {"m3u": {"typo": 1}, "streams": {"gone": 5, "trusted": 1}}},
        group_extra={"priorities": {"streams": {"gone-too": 1}}},
        member_extra={"priorities": {"streams": {"member-gone": 1}}},
    )

    assert plan.warnings == [
        'm3uOrder / priorities.m3u entry matches no M3U account: "typo"',
        'profile "p" priorities.streams entry matched no stream: "gone"',
        'group "g" priorities.streams entry matched no stream: "gone-too"',
    ]
    member = plan.profiles[0].groups[0].members[0]
    assert member.unmatched_priorities == ["member-gone"]


def test_priority_m3u_points_load_accounts_without_m3u_order(monkeypatch) -> None:
    _install_accounts(monkeypatch, _ACCOUNTS)
    _set_streams(
        _acct(1, account_id=1, height=720), _acct(2, account_id=2, height=1080)
    )

    plan = _m3u_plan({"priorities": {"m3u": {"ipfs": 1}}})

    assert _order(plan) == [1, 2]


def test_name_tags_order_streams_by_first_tag_found() -> None:
    names = [
        "DAZN 1 SD",
        "DAZN 1",
        "🄳🄰🅉🄽 1 🄵🄷🄳",
        "DAZN 1 UHD",
        "DAZN 1 720p",
        "DAZN 1 FHD 1080p",
    ]
    _set_streams(
        *(
            _StreamStub(pk=i, name=n, url=f"http://x/{i}")
            for i, n in enumerate(names, 1)
        )
    )
    member = ConfigMember(
        name="DAZN 1",
        matchers=[{"type": "containsAny", "substrings": ["1"]}],
        transformers=[{"type": "setMetadata", "name": "DAZN 1"}],
        priorities=ConfigPriorities(
            names={"FHD": 2, "1080p": 2, "HD": 1, "720p": 1, "UHD": -1, "SD": -2}
        ),
    )

    ids, reasons, unmatched = _ordered(member)

    # FHD (decorated or not) +2 once, 720p +1, no tag 0, UHD -1 (HD not inside it), SD -2.
    assert ids == [3, 6, 5, 2, 4, 1]
    assert reasons[0] == "priority 2 (+2 name FHD)"
    assert reasons[3] is None
    assert unmatched == []
