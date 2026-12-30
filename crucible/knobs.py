"""The CRUCIBLE_* settings a review reads, and the values each one means something for.

Most knobs used to parse loosely: CRUCIBLE_MENTIONS=true, CRUCIBLE_FIRST_PASS=singel or CRUCIBLE_SEATS=opus,sonnet (the
spelling two research notes use) all ran the default without a word. An eval arm built that way measures the default
under the arm's name. So a review checks every knob it reads before any model work and stops on a value outside the
set its parser gives a meaning to (the peer reviewer 12-06 note §3: "a bad value fails closed"). The sets are what each parser
already does, value for value: a value accepted here behaves exactly as before, and nothing that ran before changes
meaning. A CRUCIBLE_* name crucible doesn't read is only a warning: another tool (Atlassian's Crucible) uses the prefix.
"""
import math, os

from .util import MODELS

OFF = ("", "0", "false", "no", "off")
ON3 = ("1", "true", "yes")                         # the parsers that test `in ("1", "true", "yes")`: "on" is OFF there


def _set(*values, norm=True):
    return ("set", frozenset(values), norm)


# name -> rule. ("set", values, norm): norm=True compares v.strip().lower(), as the parser does; False compares the raw
# value (those parsers test `== "1"` / `!= "0"` on it, so "1 " is off there and is refused here).
KNOBS = {
    # on/off, parsed as `in ("1", "true", "yes")`
    "CRUCIBLE_NITS": _set(*ON3, *OFF), "CRUCIBLE_RECALL_FIRST": _set(*ON3, *OFF),
    "CRUCIBLE_VERIFY_BATCH": _set(*ON3, *OFF), "CRUCIBLE_ROUTE": _set(*ON3, *OFF),
    "CRUCIBLE_KEEP_PRE": _set(*ON3, "on", *OFF),   # default on (unset or ""); 0/false/no/off turn it off
    # on/off, parsed raw as `== "1"` or `!= "0"`
    "CRUCIBLE_MENTIONS": _set("", "0", "1", norm=False), "CRUCIBLE_RELEASE_NOTE": _set("", "0", "1", norm=False),
    "CRUCIBLE_NO_FIELD_READS": _set("", "0", "1", norm=False), "CRUCIBLE_NO_EXEC": _set("", "0", "1", norm=False),
    "CRUCIBLE_NO_TOOLS_CACHE": _set("", "0", "1", norm=False), "CRUCIBLE_CACHE_VERIFY": _set("", "0", "1", norm=False),
    "CRUCIBLE_PRIOR_OPEN": _set("", "0", "1", norm=False),
    "CRUCIBLE_SMALL_TIER": ("small_tier",),         # stripped, then "1" on, "0" off, "" the default
    # off-lists (anything else is on)
    "CRUCIBLE_TOOL_TRACE": _set(*OFF, "1", "true", "yes", "on"),
    "CRUCIBLE_CATALOG_DIGEST": _set(*OFF, "1", "true", "yes", "on"),
    # choices
    "CRUCIBLE_FIRST_PASS": _set("", "single", "chunked"),
    "CRUCIBLE_REVIEW_EFFORT": _set("", "low", "medium", "high"),
    "CRUCIBLE_NITS_SWEEP": _set("", "auto", *OFF, "1", "true", "yes", "on"),
    "CRUCIBLE_BUG_SWEEP": _set("", "auto", *OFF, "1", "true", "yes", "on"),
    "CRUCIBLE_NITS_DROP": _set("", "any", "sure"),
    "CRUCIBLE_NITS_MIN_CONFIDENCE": _set("", "high", "medium"),
    "CRUCIBLE_SEAT2_ORDER": _set("", "reversed", "same", "forward", "0", "off", "no"),
    "CRUCIBLE_AI_ATTRIBUTION": _set("", "expected", *OFF, "none"),
    # numbers
    "CRUCIBLE_SEATS": ("int",), "CRUCIBLE_PASS_JOBS": ("int",),
    "CRUCIBLE_NITS_MAX_USD": ("usd",), "CRUCIBLE_NITS_SWEEP_USD": ("usd",), "CRUCIBLE_BUG_SWEEP_USD": ("usd",),
    "CRUCIBLE_PASS_USD_EST": ("usd",), "CRUCIBLE_SEAT2_SHARE": ("share",),
    "CRUCIBLE_PROBE_TIMEOUT_S": ("seconds",),       # util.probe_env: a positive number, or OFF
    "CRUCIBLE_PROBE_NET": _set("", "on", "off"),     # util.probe_net_env: off = probes run with no network
    # models: what a blank value means depends on the parser. "raw": `get() or default` reads only the exact "" as the
    # default, and " " goes to the CLI as the model's name. "strip": the parser strips first, so a blank is the
    # default (or off). None: `get(..., default)` sends even "" to the CLI as the model
    "CRUCIBLE_REVIEW_MODEL": ("model", "raw"), "CRUCIBLE_VERIFY_MODEL": ("model", "raw"),
    "CRUCIBLE_SEAT2_MODEL": ("model", "raw"), "CRUCIBLE_VERIFY_CHEAP": ("model", "raw"),   # VERIFY_CHEAP "" is off
    "CRUCIBLE_DROP_AUDIT_MODEL": ("model", "strip"), "CRUCIBLE_FABLE_FALLBACK": ("model", "strip"),
    "CRUCIBLE_NITS_VERIFY_MODEL": ("model", None), "CRUCIBLE_ROUTE_DOCS_MODEL": ("model", None),
    "CRUCIBLE_ASSIST_MODEL": ("model", None),
}
# read, but any value is a path or a name
PLAIN = frozenset({"CRUCIBLE_HOME", "CRUCIBLE_CACHE", "CRUCIBLE_CLAUDE_DIR", "CRUCIBLE_GH_USER"})


def problem(name, value):
    """-> why `value` means nothing to knob `name`, or None when it is one of the values its parser distinguishes."""
    rule = KNOBS.get(name)
    if rule is None:
        return None
    kind = rule[0]
    v = value.strip()
    if kind == "set":
        _, ok, norm = rule
        if (v.lower() if norm else value) in ok:
            return None
        shown = sorted(x for x in ok if x)
        return f"use one of {', '.join(shown)} (or leave it unset)" + ("" if norm else "; no spaces")
    if kind == "small_tier":
        return None if v in ("", "0", "1") else "use 1 or 0 (or leave it unset)"
    if kind == "seconds":
        if v.lower() in OFF:
            return None
        try:
            x = float(v)
        except ValueError:
            x = math.nan
        return None if math.isfinite(x) and x > 0 else "use a positive number of seconds, or 0/off"
    if kind in ("int", "usd", "share") and not v:
        return None                                 # every number knob reads "" as its default
    # numbers: the parsers clamp what is out of range (SEATS=0 is one seat, a negative USD is 0, a share of 1.5 is 1), so
    # those keep their meaning. Refused: what doesn't parse as a number (the parsers fell back to the default), NaN,
    # and inf in USD: a cap of inf without --budget reaches the CLI as `--max-budget-usd inf`, which it rejects (every
    # nit batch failed), and PASS_USD_EST=inf made the forecast say "--budget nan". A share of inf is clamped to 1.
    if kind == "int":
        try:
            int(v)
            return None
        except ValueError:
            return "use a whole number"
    if kind in ("usd", "share"):
        try:
            x = float(v)
        except ValueError:
            x = math.nan
        return None if math.isfinite(x) or (kind == "share" and not math.isnan(x)) else "use a finite number"
    if kind == "model":
        # model names are an open set (aliases like opus[1m], Bedrock and Vertex ids), and the CLI refuses an unknown
        # one loudly, so only a blank the parser would pass on as the model's name is caught here
        blank_ok = {"raw": value == "", "strip": True, None: False}[rule[1]]
        if v or blank_ok:
            return None
        return f"blank: name a model (a family name such as {', '.join(MODELS)}, or a model id) or leave it unset"
    return None


def check(env=None):
    """-> (errors, warnings): one line per set knob whose value means nothing, and one per unknown CRUCIBLE_* name."""
    env = os.environ if env is None else env
    errors, warnings = [], []
    for name in sorted(k for k in env if k.startswith("CRUCIBLE_")):
        if name in KNOBS:
            why = problem(name, env[name])
            if why:
                errors.append(f"{name}={env[name]!r}: {why}")
        elif name not in PLAIN:
            warnings.append(f"{name} is not a setting crucible reads (ignored)")
    return errors, warnings
