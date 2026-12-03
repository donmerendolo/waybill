import os
import sys

# Dirty hack to bring our own vendored dependencies without interfering with the host's Python environment
sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src", "vendor")
)

import json
import logging
import yaml
from dacite import Config, from_dict
from typing import Any, Mapping, Protocol, cast

from .src.types.plugins import Plugin as DispatcharrPlugin
from .src.types.plugins import PluginFieldType
from .src.types.config import WaybillConfig
from .src.pipeline import WaybillPipeline
from .src.plan import WaybillPlanFormatter
from .src.apply import WaybillApplier
from .src import scheduler
from .src import manifest_source


class WaybillError(Exception):
    """Base class for plugin runtime errors."""


class WaybillConfigurationError(WaybillError):
    """Raised when plugin configuration cannot be parsed or validated."""


class WaybillContextError(WaybillError):
    """Raised when runtime context is missing required contracts."""


class WaybillActionError(WaybillError):
    """Raised when an unsupported action is requested."""


class WaybillValidationError(WaybillError):
    """Raised when one or more fail-action validators are violated."""


class WaybillLogger(Protocol):
    def info(self, message: str) -> None: ...

    def warning(self, message: str) -> None: ...

    def error(self, message: str) -> None: ...


def _touch_reload_token() -> None:
    """Bump Dispatcharr's plugins/.reload_token (the plugins folder is ours' parent)."""
    plugins_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    token = os.path.join(plugins_dir, ".reload_token")
    try:
        with open(token, "a", encoding="utf-8"):
            pass
        os.utime(token, None)
    except OSError:
        logging.getLogger("plugins.waybill").debug(
            "waybill: could not touch the reload token", exc_info=True
        )


def _fail_count(plan: Any) -> int:
    return sum(
        1
        for profile in plan.profiles
        for group in profile.groups
        for member in group.members
        for v in member.violations
        if v.action == "fail"
    )


class Plugin(DispatcharrPlugin):
    def __init__(self, path: str = "plugin.json") -> None:
        # Keep the plugin manifest as source of truth for metadata.
        plugin_dir = os.path.dirname(os.path.abspath(__file__))
        manifest_path = os.path.join(plugin_dir, path)
        plugin = self._load_manifest(manifest_path)
        with open(manifest_path, "r", encoding="utf-8") as f:
            self._raw_fields: list[dict[str, Any]] = json.load(f).get("fields", [])
        super().__init__(
            name=plugin.name,
            version=plugin.version,
            description=plugin.description,
            author=plugin.author,
            fields=plugin.fields,
            actions=plugin.actions,
        )
        # Dispatcharr < 0.34 reads this attribute when it loads the plugin (it
        # has no get_fields); the record then comes from the Django cache.
        self.fields = self.get_fields({})  # type: ignore[assignment]
        self._ensure_schedule()

        return None

    @staticmethod
    def _ensure_schedule() -> None:
        """Make sure the auto-apply Celery beat schedule exists (inside Dispatcharr).

        Also called on every action, in case the database was not ready when
        the plugin loaded.
        """
        try:
            import apps.plugins.loader  # noqa: F401  (only present in Dispatcharr)
        except ImportError:
            return
        try:
            scheduler.ensure_schedule()
        except Exception:  # noqa: BLE001 - e.g. before migrations; retried on the next action
            logging.getLogger("plugins.waybill").debug(
                "waybill: could not create the auto-apply schedule", exc_info=True
            )

    def get_fields(self, context: Mapping[str, Any]) -> list[dict[str, Any]]:
        """plugin.json's fields, headed by what the last Apply applied.

        Dispatcharr calls this when it loads or reloads the plugin; Apply asks
        for a reload when the applied manifest changed.
        """
        record = manifest_source.load_applied(context.get("data_dir"))
        info = {
            "id": "last_applied",
            "label": "Last applied manifest",
            "type": "info",
            "description": manifest_source.describe_applied(record),
        }
        return [info, *self._raw_fields]

    def _load_manifest(self, path: str) -> DispatcharrPlugin:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)

        return from_dict(
            data_class=DispatcharrPlugin,
            data=raw,
            config=Config(cast=[PluginFieldType]),
        )

    def _require_logger(self, context: Mapping[str, Any]) -> WaybillLogger:
        logger = context.get("logger")
        if logger is None:
            raise WaybillContextError("Runtime context is missing a logger")

        for method in ("info", "warning", "error"):
            if not callable(getattr(logger, method, None)):
                raise WaybillContextError(
                    f"Runtime logger is missing required method {method!r}"
                )

        return cast(WaybillLogger, logger)

    def _load_configuration(
        self, context: Mapping[str, Any], logger: "WaybillLogger | None" = None
    ) -> None:
        config_data_raw = context.get("settings", {})
        if not isinstance(config_data_raw, dict):
            raise WaybillConfigurationError("Configuration settings must be a mapping")
        config_data = cast(dict[str, Any], config_data_raw)

        try:
            source = manifest_source.resolve(config_data)
        except manifest_source.ManifestSourceError as e:
            raise WaybillConfigurationError(f"{e} — nothing was changed") from e
        if logger is not None:
            logger.info(source.describe())
        self._source = source

        manifest_value = source.text
        if not manifest_value.strip():
            raise WaybillConfigurationError(
                "Configuration manifest is empty or missing"
            )

        try:
            parsed = yaml.safe_load(manifest_value)
        except yaml.YAMLError as e:
            raise WaybillConfigurationError(
                f"Configuration manifest is not valid YAML: {e}"
            ) from e

        if not isinstance(parsed, dict):
            raise WaybillConfigurationError(
                "Configuration manifest did not parse to a mapping "
                f"(got {type(parsed).__name__})"
            )
        parsed_dict = cast(dict[Any, Any], parsed)
        parsed_mapping: dict[str, Any] = {str(k): v for k, v in parsed_dict.items()}

        try:
            self.configuration = WaybillConfig(**parsed_mapping)
        except TypeError as e:
            raise WaybillConfigurationError(
                f"Configuration manifest shape is invalid: {e}"
            ) from e
        except ValueError as e:
            raise WaybillConfigurationError(
                f"Configuration manifest failed invariant checks: {e}"
            ) from e

        return None

    def _run_plan(self, logger: WaybillLogger) -> None:
        pipeline = WaybillPipeline(self.configuration)
        plan = pipeline.compute_plan()
        formatter = WaybillPlanFormatter()
        for line in formatter.format(plan):
            logger.info(line)
        if plan.has_failures():
            fail_count = _fail_count(plan)
            raise WaybillValidationError(
                f"Validation failed: {fail_count} fail violation(s) detected"
            )

    def _run_apply(
        self,
        logger: WaybillLogger,
        params: Mapping[str, Any],
        context: Mapping[str, Any],
    ) -> "dict[str, Any] | None":
        settings = context.get("settings", {})
        apply_mode: Any = None
        if isinstance(settings, dict):
            settings_dict = cast(dict[str, Any], settings)
            apply_mode = settings_dict.get("apply_mode")
        param_mode = params.get("mode")
        mode = (
            (param_mode if isinstance(param_mode, str) and param_mode else None)
            or (apply_mode if isinstance(apply_mode, str) and apply_mode else None)
            or "upsert"
        )
        pipeline = WaybillPipeline(self.configuration)
        plan = pipeline.compute_plan()
        if plan.has_failures():
            fail_count = _fail_count(plan)
            formatter = WaybillPlanFormatter()
            for line in formatter.format(plan):
                logger.error(line)
            raise WaybillValidationError(
                f"Validation failed: {fail_count} fail violation(s) detected — database not modified"
            )
        applier = WaybillApplier(plan, mode, logger)
        with scheduler.apply_lock():
            applier.apply()
        data_dir = context.get("data_dir")
        try:
            changed = manifest_source.record_applied(data_dir, self._source)
        except Exception as e:  # noqa: BLE001 - the apply succeeded; only the record is lost
            logger.warning(f"[apply] Could not record the applied manifest: {e}")
            return None
        if not changed:
            return None
        if not data_dir:
            # Dispatcharr < 0.34: no reload directive. Touching the shared reload
            # token makes every worker reload plugins on its next plugin listing.
            _touch_reload_token()
            return None
        # Reload so the settings page shows the new "Last applied manifest".
        return {"status": "ok", "_dispatcharr": {"refresh": "plugin"}}

    def run(
        self, action: str, params: dict[str, Any], context: dict[str, Any]
    ) -> "dict[str, Any] | None":
        self._ensure_schedule()
        logger = self._require_logger(context)
        self._load_configuration(context, logger)

        if action == "plan":
            self._run_plan(logger)
            return None

        if action == "apply":
            return self._run_apply(logger, params, context)

        logger.warning(f"Unknown action: {action!r}")
        raise WaybillActionError(f"Unknown action: {action!r}")
