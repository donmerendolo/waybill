import re
from dataclasses import dataclass, field
from enum import Enum as Enum
from typing import Any, Mapping, cast


SUPPORTED_CONFIG_KIND = "WaybillConfig"
SUPPORTED_CONFIG_VERSION = "v1alpha1"


def _empty_str_list() -> list[str]:
    return []


def _empty_str_any_dict() -> dict[str, Any]:
    return {}


def _empty_matchers() -> list["ConfigMatcher"]:
    return []


def _empty_transformers() -> list["ConfigTransformer"]:
    return []


def _empty_members() -> list["ConfigMember"]:
    return []


def _empty_validators() -> list["ConfigValidator"]:
    return []


def _empty_str_group_dict() -> dict[str, "ConfigGroup"]:
    return {}


def _empty_str_profile_dict() -> dict[str, "ConfigProfile"]:
    return {}


def _empty_variable_dict() -> dict[str, "ConfigVariable"]:
    return {}


def _require_mapping(item: Any, where: str) -> Mapping[str, Any]:
    """Reject empty or non-mapping manifest sections with a message naming them."""
    if item is None:
        raise ValueError(
            f"{where} is empty; check its indentation and that it has fields under it"
        )
    if not isinstance(item, Mapping):
        raise ValueError(
            f"{where} must be a mapping of fields, got {type(item).__name__}"
        )
    return cast(Mapping[str, Any], item)


class MatcherType(Enum):
    REGEX = "regex"
    HAS_PREFIX = "hasPrefix"
    CONTAINS_ANY = "containsAny"
    EXACT_MATCH = "exactMatch"


class MatcherAction(Enum):
    KEEP = "keep"
    DROP = "drop"


class TransformerType(Enum):
    CONVERT_CARDINAL_NUMBERS = "convertCardinalNumbers"
    REGEX = "regex"
    STRIP = "strip"
    NORMALIZE_UNICODE = "normalizeUnicode"
    SET = "set"
    SET_METADATA = "setMetadata"
    TEMPLATE = "template"


class CardinalOutputType(Enum):
    NUMBER = "number"
    WORD = "word"


class OrderStreamsBy(Enum):
    """Stream sort criteria. orderStreamsBy takes one of these or an ordered list."""

    PRIORITY = "priority"  # streamPriorities, highest first
    M3U = "m3u"  # position of the stream's M3U account in m3uOrder
    QUALITY = "quality"  # resolution, then bitrate, highest first


# Criteria applied when orderStreamsBy is absent, or is the single value "quality".
DEFAULT_STREAM_ORDER = (OrderStreamsBy.PRIORITY, OrderStreamsBy.M3U)
LEGACY_QUALITY_ORDER = (*DEFAULT_STREAM_ORDER, OrderStreamsBy.QUALITY)


def stream_sort_criteria(
    order: "OrderStreamsBy | list[OrderStreamsBy] | None",
) -> "tuple[OrderStreamsBy, ...]":
    """Resolve an orderStreamsBy value to the criteria to sort by, in order."""
    if order is None:
        return DEFAULT_STREAM_ORDER
    if order is OrderStreamsBy.QUALITY:
        return LEGACY_QUALITY_ORDER
    if isinstance(order, OrderStreamsBy):
        return (order,)
    return tuple(order)


class ValidatorType(Enum):
    COUNT = "count"
    REGEX_MATCH = "regexMatch"
    NON_EMPTY = "nonEmpty"


class ValidatorAction(Enum):
    WARN = "warn"
    FAIL = "fail"


class ValidatorOperator(Enum):
    GT = "gt"
    GTE = "gte"
    LT = "lt"
    LTE = "lte"
    EQ = "eq"
    NEQ = "neq"


class ValidatorScope(Enum):
    STREAM = "stream"
    CHANNEL = "channel"
    MEMBER = "member"


@dataclass(frozen=True)
class ConfigVariable:
    value: str
    mutable: bool = True


def _to_variable_dict(
    raw: "dict[str, ConfigVariable | Mapping[str, Any]] | Any",
) -> "dict[str, ConfigVariable]":
    """Coerce a raw mapping (from YAML) into a dict of ConfigVariable instances."""
    if not isinstance(raw, dict):
        return {}
    result: dict[str, ConfigVariable] = {}
    for key, item in raw.items():
        if isinstance(item, ConfigVariable):
            result[str(key)] = item
        elif isinstance(item, dict):
            result[str(key)] = ConfigVariable(
                value=str(item.get("value", "")),
                mutable=bool(item.get("mutable", True)),
            )
        else:
            # Shorthand: just a scalar value, default mutable=True
            result[str(key)] = ConfigVariable(value=str(item), mutable=True)
    return result


@dataclass(frozen=True)
class ConfigMetadata:
    name: str
    description: str = ""


@dataclass(frozen=True)
class ConfigTransformer:
    type: TransformerType
    action: str = ""
    output_type: CardinalOutputType | str = ""
    pattern: str = ""
    replacement: str = ""
    prefix: str = ""
    suffix: str = ""
    value: str = ""
    name: str = ""
    logo_url: str = ""
    tvg_id: str = ""
    extra: dict[str, Any] = field(default_factory=_empty_str_any_dict)
    # NOTE: `field` must be last — it shadows the dataclasses.field() import after this line
    field: str = "name"


def _to_transformer(
    item: "ConfigTransformer | Mapping[str, Any]",
) -> "ConfigTransformer":
    """Coerce a raw mapping (from YAML) or an existing ConfigTransformer into a ConfigTransformer."""
    if isinstance(item, ConfigTransformer):
        return item

    raw_type = item.get("type", "")
    transformer_type = (
        raw_type
        if isinstance(raw_type, TransformerType)
        else TransformerType(str(raw_type))
    )

    raw_output_type = item.get("outputType", "")
    output_type: CardinalOutputType | str
    if isinstance(raw_output_type, CardinalOutputType):
        output_type = raw_output_type
    elif isinstance(raw_output_type, str) and raw_output_type:
        output_type = CardinalOutputType(raw_output_type)
    else:
        output_type = ""

    known_keys = {
        "type",
        "action",
        "outputType",
        "field",
        "pattern",
        "replacement",
        "prefix",
        "suffix",
        "value",
        "name",
        "logoUrl",
        "tvgId",
    }
    extra = {str(key): value for key, value in item.items() if key not in known_keys}

    return ConfigTransformer(
        type=transformer_type,
        action=str(item.get("action", "")),
        output_type=output_type,
        pattern=str(item.get("pattern", "")),
        replacement=str(item.get("replacement", "")),
        prefix=str(item.get("prefix", "")),
        suffix=str(item.get("suffix", "")),
        value=str(item.get("value", "")),
        name=str(item.get("name", "")),
        logo_url=str(item.get("logoUrl", "")),
        tvg_id=str(item.get("tvgId", "")),
        extra=extra,
        field=str(item.get("field", "name")),
    )


@dataclass
class ConfigMatcher:
    type: MatcherType
    action: MatcherAction = MatcherAction.KEEP
    pattern: str = ""
    prefixes: list[str] = field(default_factory=_empty_str_list)
    substrings: list[str] = field(default_factory=_empty_str_list)
    values: list[str] = field(default_factory=_empty_str_list)
    case_sensitive: bool = False
    transformers: list[ConfigTransformer] = field(default_factory=_empty_transformers)
    # NOTE: `field` must be last — it shadows the dataclasses.field() import after this line
    field: str = "name"

    def __post_init__(self) -> None:
        self.transformers = [_to_transformer(item) for item in self.transformers]


@dataclass(frozen=True)
class ConfigValidator:
    type: ValidatorType
    action: ValidatorAction = ValidatorAction.WARN
    operator: ValidatorOperator = ValidatorOperator.GT
    value: int = 0
    pattern: str = ""
    scope: ValidatorScope | None = None
    # NOTE: `field` must be last — it shadows the dataclasses.field() import after this line
    field: str = "name"


def _to_validator(
    item: "ConfigValidator | Mapping[str, Any]",
) -> "ConfigValidator":
    """Coerce a raw mapping (from YAML) or an existing ConfigValidator into a ConfigValidator."""
    if isinstance(item, ConfigValidator):
        return item

    raw_type = item.get("type", "")
    validator_type = (
        raw_type
        if isinstance(raw_type, ValidatorType)
        else ValidatorType(str(raw_type))
    )

    raw_action = item.get("action", ValidatorAction.WARN)
    validator_action: ValidatorAction
    if isinstance(raw_action, ValidatorAction):
        validator_action = raw_action
    else:
        validator_action = (
            ValidatorAction(str(raw_action)) if raw_action else ValidatorAction.WARN
        )

    raw_operator = item.get("operator", ValidatorOperator.GT)
    validator_operator: ValidatorOperator
    if isinstance(raw_operator, ValidatorOperator):
        validator_operator = raw_operator
    else:
        validator_operator = (
            ValidatorOperator(str(raw_operator))
            if raw_operator
            else ValidatorOperator.GT
        )

    raw_value = item.get("value", 0)
    try:
        validator_value = int(raw_value)
    except (TypeError, ValueError):
        validator_value = 0

    raw_scope = item.get("scope")
    validator_scope: ValidatorScope | None
    if raw_scope is None or raw_scope == "":
        validator_scope = None
    elif isinstance(raw_scope, ValidatorScope):
        validator_scope = raw_scope
    else:
        validator_scope = ValidatorScope(str(raw_scope))

    return ConfigValidator(
        type=validator_type,
        action=validator_action,
        operator=validator_operator,
        value=validator_value,
        pattern=str(item.get("pattern", "")),
        scope=validator_scope,
        field=str(item.get("field", "name")),
    )


def _to_channel_number(
    raw: Any, where: str, key: str = "startChannelNumber"
) -> "int | None":
    """Coerce a channel number setting to a positive int, or None if absent."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise ValueError(f"{where} {key} must be a positive integer")
    try:
        number = float(raw)
    except ValueError:
        raise ValueError(
            f"{where} {key} must be a positive integer, got {raw!r}"
        ) from None
    if number < 1 or not number.is_integer():
        raise ValueError(f"{where} {key} must be a positive integer, got {raw!r}")
    return int(number)


def _empty_str_int_dict() -> dict[str, int]:
    return {}


def _to_priorities(
    raw: Any, where: str, label: str = "streamPriorities", what: str = "stream id"
) -> dict[str, int]:
    """Coerce a mapping of key (stream hash / URL fragment, or M3U name) to an integer."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError(f"{where} {label} must be a mapping of {what} to priority")
    priorities: dict[str, int] = {}
    for key, value in cast(Mapping[Any, Any], raw).items():
        if not isinstance(key, str) or not key.strip():
            # Unquoted all-digit ids are parsed by YAML as numbers (losing leading zeros).
            raise ValueError(
                f"{where} {label} key {key!r} must be a non-empty string; "
                f"put {what}s in quotes"
            )
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(
                f"{where} {label}[{key!r}] must be an integer, got {value!r}"
            )
        priorities[key.strip()] = value
    return priorities


@dataclass(frozen=True)
class ConfigPriorities:
    """Priority points for streams; every scope's points add up (see `priorities`)."""

    # M3U account name -> points for every stream from that account (names ignore case)
    m3u: dict[str, int] = field(default_factory=_empty_str_int_dict)
    # Stream URL fragment (e.g. an AceStream id) or stream hash -> points
    streams: dict[str, int] = field(default_factory=_empty_str_int_dict)
    # Tag in the stream's original name (whole word, ignoring case, NFKC) -> points
    names: dict[str, int] = field(default_factory=_empty_str_int_dict)


def _to_priority_block(raw: Any, where: str) -> "ConfigPriorities | None":
    """Coerce `priorities: {m3u: {...}, streams: {...}, names: {...}}`; absent means None."""
    if raw is None:
        return None
    if isinstance(raw, ConfigPriorities):
        return raw
    if not isinstance(raw, Mapping):
        raise ValueError(
            f"{where} priorities must be a mapping with m3u, streams and/or names"
        )
    raw_map = cast(Mapping[Any, Any], raw)
    unknown = [str(k) for k in raw_map if k not in ("m3u", "streams", "names")]
    if unknown:
        raise ValueError(
            f"{where} priorities has unknown key(s) {unknown}; "
            "use m3u, streams and names"
        )
    m3u = _to_priorities(
        raw_map.get("m3u"), where, "priorities.m3u", "M3U account name"
    )
    names = _to_priorities(raw_map.get("names"), where, "priorities.names", "name tag")
    for label, mapping in (("m3u", m3u), ("names", names)):
        folded: dict[str, str] = {}
        for name in mapping:
            if name.casefold() in folded:
                raise ValueError(
                    f"{where} priorities.{label} lists {folded[name.casefold()]!r} "
                    f"and {name!r}; they ignore case"
                )
            folded[name.casefold()] = name
    return ConfigPriorities(
        m3u=m3u,
        streams=_to_priorities(raw_map.get("streams"), where, "priorities.streams"),
        names=names,
    )


def _to_m3u_order(raw: Any, where: str) -> "list[str] | None":
    """Coerce m3uOrder: a list of M3U account names. Absent means inherit."""
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ValueError(f"{where} m3uOrder must be a list of M3U account names")
    names: list[str] = []
    for item in cast(list[Any], raw):
        if not isinstance(item, str) or not item.strip():
            raise ValueError(
                f"{where} m3uOrder entries must be non-empty strings, got {item!r}"
            )
        names.append(item.strip())
    return names


def _to_bool(raw: Any, where: str, key: str) -> bool:
    """Coerce a YAML boolean setting; absent means False."""
    if raw is None:
        return False
    if not isinstance(raw, bool):
        raise ValueError(f"{where} {key} must be true or false, got {raw!r}")
    return raw


def _to_order_streams_by(raw: Any) -> "OrderStreamsBy | list[OrderStreamsBy] | None":
    """Coerce orderStreamsBy: a single criterion, an ordered list of them, or None.

    The single value "quality" keeps its original meaning (priority, then M3U
    account, then quality); a list states the exact order and omits nothing
    implicitly.
    """
    if raw is None or raw == "":
        return None
    if isinstance(raw, OrderStreamsBy):
        return raw
    if isinstance(raw, list):
        if not raw:
            raise ValueError("orderStreamsBy list must name at least one criterion")
        criteria = [
            c if isinstance(c, OrderStreamsBy) else OrderStreamsBy(str(c))
            for c in cast(list[Any], raw)
        ]
        if len(set(criteria)) != len(criteria):
            raise ValueError(
                f"orderStreamsBy lists a criterion twice: {[c.value for c in criteria]}"
            )
        return criteria
    return OrderStreamsBy(str(raw))


_DURATION_RE = re.compile(r"^\s*(?:(\d+)\s*h)?\s*(?:(\d+)\s*m(?:in)?)?\s*$", re.I)


def _to_minutes(raw: Any, where: str, key: str) -> int:
    """Coerce a duration to whole minutes: 45, "45m", "2h", "1h30m". Absent is 0."""
    if raw is None or raw == "":
        return 0
    if isinstance(raw, bool):
        raise ValueError(f"{where} {key} must be a duration such as 30m or 1h30m")
    if isinstance(raw, int):
        minutes = raw
    else:
        match = _DURATION_RE.match(str(raw))
        if not match or not any(match.groups()):
            raise ValueError(
                f"{where} {key} must be a duration such as 30m or 1h30m, got {raw!r}"
            )
        minutes = int(match.group(1) or 0) * 60 + int(match.group(2) or 0)
    if minutes < 0:
        raise ValueError(f"{where} {key} must not be negative, got {raw!r}")
    return minutes


@dataclass(frozen=True)
class ConfigEpgSchedule:
    """epgSchedule: enable a channel only around the programmes it is for.

    A programme matches when every matcher accepts it (no matchers: any
    programme). With action keep the matching programmes turn the channel on;
    with action drop the non-matching ones do (e.g. matchers describe filler).
    The channel is enabled from `before` minutes before such a programme starts
    until `after` minutes after it ends, and disabled otherwise.
    `active` is False for `epgSchedule: false`, which clears an inherited rule.
    """

    before: int = 0
    after: int = 0
    matchers: tuple[ConfigMatcher, ...] = ()
    action: MatcherAction = MatcherAction.KEEP
    active: bool = True


EPG_SCHEDULE_OFF = ConfigEpgSchedule(active=False)


def _to_epg_schedule(raw: Any, where: str) -> "ConfigEpgSchedule | None":
    """Coerce epgSchedule. Absent inherits (None); false clears an inherited rule."""
    if raw is None:
        return None
    if raw is False:
        return EPG_SCHEDULE_OFF
    if isinstance(raw, ConfigEpgSchedule):
        return raw
    item = _require_mapping(raw, f"{where} epgSchedule")
    unknown = set(item) - {"action", "before", "after", "matchers"}
    if unknown:
        raise ValueError(
            f"{where} epgSchedule has unknown keys: {', '.join(sorted(map(str, unknown)))}"
        )
    raw_matchers = item.get("matchers") or []
    if not isinstance(raw_matchers, (list, tuple)):
        raise ValueError(f"{where} epgSchedule matchers must be a list")
    matchers = tuple(
        ConfigMember._to_matcher(
            m
            if isinstance(m, ConfigMatcher)
            else _require_mapping(m, f"matcher #{i} of {where} epgSchedule")
        )
        for i, m in enumerate(cast(list[Any], raw_matchers), 1)
    )
    raw_action = item.get("action") or MatcherAction.KEEP.value
    try:
        action = MatcherAction(str(raw_action))
    except ValueError:
        raise ValueError(
            f"{where} epgSchedule action must be keep or drop, got {raw_action!r}"
        ) from None
    return ConfigEpgSchedule(
        action=action,
        before=_to_minutes(item.get("before"), f"{where} epgSchedule", "before"),
        after=_to_minutes(item.get("after"), f"{where} epgSchedule", "after"),
        matchers=matchers,
    )


def _to_tags(raw: Any, where: str) -> list[str]:
    """Coerce a tags list (a single string is one tag). Absent is []."""
    if raw is None:
        return []
    items = [raw] if isinstance(raw, str) else raw
    if not isinstance(items, list):
        raise ValueError(f"{where} tags must be a list of names, got {raw!r}")
    tags: list[str] = []
    for item in cast(list[Any], items):
        if (
            not isinstance(item, (str, int))
            or isinstance(item, bool)
            or not str(item).strip()
        ):
            raise ValueError(f"{where} tags must be non-empty names, got {item!r}")
        tags.append(str(item).strip())
    return tags


def _to_optional_bool(raw: Any, where: str, key: str) -> "bool | None":
    """Coerce an optional YAML boolean; absent (None) inherits."""
    if raw is None:
        return None
    if not isinstance(raw, bool):
        raise ValueError(f"{where} {key} must be true or false, got {raw!r}")
    return raw


@dataclass
class ConfigMember:
    name: str
    matchers: list[ConfigMatcher] = field(default_factory=_empty_matchers)
    transformers: list[ConfigTransformer] = field(default_factory=_empty_transformers)
    validators: list[ConfigValidator] = field(default_factory=_empty_validators)
    stream_profile: str | None = None
    order_streams_by: OrderStreamsBy | list[OrderStreamsBy] | None = None
    # None inherits from the enclosing scope; [] clears an inherited order.
    m3u_order: list[str] | None = None
    variables: dict[str, ConfigVariable] = field(default_factory=_empty_variable_dict)
    channel_number: int | None = None
    stream_priorities: dict[str, int] = field(default_factory=_empty_str_int_dict)
    # Points added to the group's and profile's (see ConfigPriorities).
    priorities: ConfigPriorities | None = None
    # None inherits from the enclosing scope; EPG_SCHEDULE_OFF clears it.
    epg_schedule: ConfigEpgSchedule | None = None
    # False keeps the channel managed but disabled in the profile; None inherits.
    enabled: bool | None = None
    tags: list[str] = field(default_factory=_empty_str_list)

    def __post_init__(self):
        where = f"member {self.name!r}"
        if self.priorities is not None:
            both = [k for k in self.stream_priorities if k in self.priorities.streams]
            if both:
                raise ValueError(
                    f"{where} lists {both} in both streamPriorities and "
                    "priorities.streams; keep one"
                )
        self.matchers = [
            self._to_matcher(
                item
                if isinstance(item, ConfigMatcher)
                else _require_mapping(item, f"matcher #{i} of {where}")
            )
            for i, item in enumerate(self.matchers, 1)
        ]
        self.transformers = [
            _to_transformer(
                item
                if isinstance(item, ConfigTransformer)
                else _require_mapping(item, f"transformer #{i} of {where}")
            )
            for i, item in enumerate(self.transformers, 1)
        ]
        self.validators = [
            _to_validator(
                item
                if isinstance(item, ConfigValidator)
                else _require_mapping(item, f"validator #{i} of {where}")
            )
            for i, item in enumerate(self.validators, 1)
        ]
        self.variables = _to_variable_dict(self.variables)

    @staticmethod
    def _to_matcher(item: ConfigMatcher | Mapping[str, Any]) -> ConfigMatcher:
        if isinstance(item, ConfigMatcher):
            return item

        raw_type = item.get("type", MatcherType.REGEX)
        matcher_type = (
            raw_type
            if isinstance(raw_type, MatcherType)
            else MatcherType(str(raw_type))
        )

        raw_action = item.get("action", MatcherAction.KEEP)
        matcher_action: MatcherAction
        if isinstance(raw_action, MatcherAction):
            matcher_action = raw_action
        else:
            matcher_action = (
                MatcherAction(str(raw_action)) if raw_action else MatcherAction.KEEP
            )

        raw_prefixes = item.get("prefixes", [])
        prefixes = (
            [str(p) for p in cast(list[Any], raw_prefixes)]
            if isinstance(raw_prefixes, list)
            else _empty_str_list()
        )

        raw_substrings = item.get("substrings", [])
        substrings = (
            [str(s) for s in cast(list[Any], raw_substrings)]
            if isinstance(raw_substrings, list)
            else _empty_str_list()
        )

        raw_values = item.get("values", [])
        values = (
            [str(v) for v in cast(list[Any], raw_values)]
            if isinstance(raw_values, list)
            else _empty_str_list()
        )

        case_sensitive = bool(item.get("caseSensitive", False))

        raw_transformers = item.get("transformers", [])
        transformers = (
            cast(list[ConfigTransformer], raw_transformers)
            if isinstance(raw_transformers, list)
            else _empty_transformers()
        )

        return ConfigMatcher(
            type=matcher_type,
            action=matcher_action,
            pattern=str(item.get("pattern", "")),
            prefixes=prefixes,
            substrings=substrings,
            values=values,
            case_sensitive=case_sensitive,
            transformers=transformers,
            field=str(item.get("field", "name")),
        )


@dataclass
class ConfigGroup:
    name: str
    members: list[ConfigMember] = field(default_factory=_empty_members)
    stream_profile: str | None = None
    order_streams_by: OrderStreamsBy | list[OrderStreamsBy] | None = None
    # None inherits from the enclosing scope; [] clears an inherited order.
    m3u_order: list[str] | None = None
    variables: dict[str, ConfigVariable] = field(default_factory=_empty_variable_dict)
    epg_schedule: ConfigEpgSchedule | None = None
    # Points added to the profile's and to each member's (see ConfigPriorities).
    priorities: ConfigPriorities | None = None
    enabled: bool | None = None
    tags: list[str] = field(default_factory=_empty_str_list)

    def __post_init__(self):
        self.members = [
            self._to_member(
                _require_mapping(item, f"member #{i} of group {self.name!r}")
                if not isinstance(item, ConfigMember)
                else item
            )
            for i, item in enumerate(self.members, 1)
        ]
        self.variables = _to_variable_dict(self.variables)

    @staticmethod
    def _to_member(item: ConfigMember | Mapping[str, Any]) -> ConfigMember:
        if isinstance(item, ConfigMember):
            return item

        raw_matchers = item.get("matchers", [])
        raw_transformers = item.get("transformers", [])

        matchers = (
            cast(list[ConfigMatcher], raw_matchers)
            if isinstance(raw_matchers, list)
            else _empty_matchers()
        )
        transformers = (
            cast(list[ConfigTransformer], raw_transformers)
            if isinstance(raw_transformers, list)
            else _empty_transformers()
        )

        raw_validators = item.get("validators", [])
        validators = (
            cast(list[ConfigValidator], raw_validators)
            if isinstance(raw_validators, list)
            else _empty_validators()
        )

        raw_variables = item.get("variables", {})
        variables = (
            cast(dict[str, ConfigVariable], raw_variables)
            if isinstance(raw_variables, dict)
            else _empty_variable_dict()
        )

        return ConfigMember(
            name=str(item.get("name", "")),
            matchers=matchers,
            transformers=transformers,
            validators=validators,
            stream_profile=item.get("streamProfile") or None,
            order_streams_by=_to_order_streams_by(item.get("orderStreamsBy")),
            m3u_order=_to_m3u_order(item.get("m3uOrder"), f"{item.get('name', '')!r}"),
            variables=variables,
            channel_number=_to_channel_number(
                item.get("channelNumber"),
                f"member {item.get('name', '')!r}",
                "channelNumber",
            ),
            stream_priorities=_to_priorities(
                item.get("streamPriorities"),
                f"member {item.get('name', '')!r}",
            ),
            priorities=_to_priority_block(
                item.get("priorities"), f"member {item.get('name', '')!r}"
            ),
            epg_schedule=_to_epg_schedule(
                item.get("epgSchedule"), f"member {item.get('name', '')!r}"
            ),
            enabled=_to_optional_bool(
                item.get("enabled"), f"member {item.get('name', '')!r}", "enabled"
            ),
            tags=_to_tags(item.get("tags"), f"member {item.get('name', '')!r}"),
        )


@dataclass
class ConfigProfile:
    name: str = ""
    groups: dict[str, ConfigGroup] = field(default_factory=_empty_str_group_dict)
    stream_profile: str | None = None
    order_streams_by: OrderStreamsBy | list[OrderStreamsBy] | None = None
    # None inherits from the enclosing scope; [] clears an inherited order.
    m3u_order: list[str] | None = None
    variables: dict[str, ConfigVariable] = field(default_factory=_empty_variable_dict)
    start_channel_number: int | None = None
    keep_empty_channels: bool = False
    epg_schedule: ConfigEpgSchedule | None = None
    # Points for every channel's streams; groups and members add theirs.
    priorities: ConfigPriorities | None = None
    # Channels tagged with any of these are disabled in this profile.
    exclude_tags: list[str] = field(default_factory=_empty_str_list)
    # When set, only channels tagged with one of these are enabled in this profile.
    include_tags: list[str] | None = None
    # Key of the profile this one copied its settings and groups from ("from").
    from_profile: str | None = None

    def __post_init__(self):
        self.groups = {
            name: self._to_group(
                _require_mapping(value, f"group {name!r}")
                if not isinstance(value, ConfigGroup)
                else value
            )
            for name, value in self.groups.items()
        }
        self.variables = _to_variable_dict(self.variables)

    @staticmethod
    def _to_group(item: ConfigGroup | Mapping[str, Any]) -> ConfigGroup:
        if isinstance(item, ConfigGroup):
            return item

        raw_members = item.get("members", [])
        members = (
            cast(list[ConfigMember], raw_members)
            if isinstance(raw_members, list)
            else _empty_members()
        )

        raw_variables = item.get("variables", {})
        variables = (
            cast(dict[str, ConfigVariable], raw_variables)
            if isinstance(raw_variables, dict)
            else _empty_variable_dict()
        )

        return ConfigGroup(
            name=str(item.get("name", "")),
            members=members,
            stream_profile=item.get("streamProfile") or None,
            order_streams_by=_to_order_streams_by(item.get("orderStreamsBy")),
            m3u_order=_to_m3u_order(item.get("m3uOrder"), f"{item.get('name', '')!r}"),
            variables=variables,
            epg_schedule=_to_epg_schedule(
                item.get("epgSchedule"), f"group {item.get('name', '')!r}"
            ),
            priorities=_to_priority_block(
                item.get("priorities"), f"group {item.get('name', '')!r}"
            ),
            enabled=_to_optional_bool(
                item.get("enabled"), f"group {item.get('name', '')!r}", "enabled"
            ),
            tags=_to_tags(item.get("tags"), f"group {item.get('name', '')!r}"),
        )


def _resolve_from(
    name: str,
    profiles: "Mapping[str, ConfigProfile | Mapping[str, Any]]",
    seen: "tuple[str, ...]" = (),
) -> "ConfigProfile | Mapping[str, Any]":
    """Apply `from: <profile>`: start from that profile's settings and groups
    (recursively), then let this profile's own keys replace them."""
    item = profiles[name]
    if isinstance(item, ConfigProfile) or not item.get("from"):
        return item
    source = str(item["from"])
    if source in seen + (name,):
        raise ValueError(
            f"profile {name!r} from: loops ({' -> '.join(seen + (name, source))})"
        )
    if source not in profiles:
        raise ValueError(f"profile {name!r} from: unknown profile {source!r}")
    base = _resolve_from(source, profiles, seen + (name,))
    if isinstance(base, ConfigProfile):
        raise ValueError(
            f"profile {name!r} from: {source!r} must be a manifest mapping"
        )
    merged = {k: v for k, v in base.items() if k not in ("from", "name")}
    merged.update(item)
    return merged


@dataclass
class ConfigSpec:
    profiles: dict[str, ConfigProfile] = field(default_factory=_empty_str_profile_dict)

    def __post_init__(self):
        raw = {
            name: (
                value
                if isinstance(value, ConfigProfile)
                else _require_mapping(value, f"profile {name!r}")
            )
            for name, value in self.profiles.items()
        }
        self.profiles = {
            name: self._to_profile(_resolve_from(name, raw)) for name in raw
        }

    @staticmethod
    def _to_profile(item: ConfigProfile | Mapping[str, Any]) -> ConfigProfile:
        if isinstance(item, ConfigProfile):
            return item

        raw_groups = item.get("groups", {})
        groups = (
            cast(dict[str, ConfigGroup], raw_groups)
            if isinstance(raw_groups, dict)
            else _empty_str_group_dict()
        )

        raw_variables = item.get("variables", {})
        variables = (
            cast(dict[str, ConfigVariable], raw_variables)
            if isinstance(raw_variables, dict)
            else _empty_variable_dict()
        )

        return ConfigProfile(
            name=str(item.get("name", "")),
            groups=groups,
            stream_profile=item.get("streamProfile") or None,
            order_streams_by=_to_order_streams_by(item.get("orderStreamsBy")),
            m3u_order=_to_m3u_order(item.get("m3uOrder"), f"{item.get('name', '')!r}"),
            variables=variables,
            start_channel_number=_to_channel_number(
                item.get("startChannelNumber"),
                f"profile {item.get('name', '')!r}",
            ),
            keep_empty_channels=_to_bool(
                item.get("keepEmptyChannels"),
                f"profile {item.get('name', '')!r}",
                "keepEmptyChannels",
            ),
            epg_schedule=_to_epg_schedule(
                item.get("epgSchedule"), f"profile {item.get('name', '')!r}"
            ),
            priorities=_to_priority_block(
                item.get("priorities"), f"profile {item.get('name', '')!r}"
            ),
            exclude_tags=_to_tags(
                item.get("excludeTags"), f"profile {item.get('name', '')!r} excludeTags"
            ),
            include_tags=(
                None
                if item.get("includeTags") is None
                else _to_tags(
                    item.get("includeTags"),
                    f"profile {item.get('name', '')!r} includeTags",
                )
            ),
            from_profile=(str(item["from"]) if item.get("from") else None),
        )


@dataclass
class WaybillConfig:
    kind: str
    version: str
    metadata: ConfigMetadata
    spec: ConfigSpec = field(default_factory=ConfigSpec)

    def __post_init__(self):
        if not isinstance(self.metadata, ConfigMetadata):
            self.metadata = self._to_metadata(
                _require_mapping(self.metadata, "metadata")
            )
        if not isinstance(self.spec, ConfigSpec):
            self.spec = self._to_spec(_require_mapping(self.spec, "spec"))
        if self.kind != SUPPORTED_CONFIG_KIND:
            raise ValueError(
                f"Unsupported config kind {self.kind!r}; expected {SUPPORTED_CONFIG_KIND!r}"
            )
        if self.version != SUPPORTED_CONFIG_VERSION:
            raise ValueError(
                f"Unsupported config version {self.version!r}; expected {SUPPORTED_CONFIG_VERSION!r}"
            )
        if not self.metadata.name.strip():
            raise ValueError("metadata.name must be a non-empty string")

    @staticmethod
    def _to_metadata(item: ConfigMetadata | Mapping[str, Any]) -> ConfigMetadata:
        if isinstance(item, ConfigMetadata):
            return item

        return ConfigMetadata(
            name=str(item.get("name", "")),
            description=str(item.get("description", "")),
        )

    @staticmethod
    def _to_spec(item: ConfigSpec | Mapping[str, Any]) -> ConfigSpec:
        if isinstance(item, ConfigSpec):
            return item

        raw_profiles = item.get("profiles", {})
        profiles = (
            cast(dict[str, ConfigProfile], raw_profiles)
            if isinstance(raw_profiles, dict)
            else _empty_str_profile_dict()
        )

        return ConfigSpec(profiles=profiles)
